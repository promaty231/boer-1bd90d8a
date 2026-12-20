#!/usr/bin/env python3
"""Step 3: Deterministic 6-checkpoint auditor for scientific figures (SVG/PDF/PNG + provenance).

Verifies:
1. scientific_entities   - Exact case-sensitive presence of scientific entity names in SVG <text>
2. spatial_relations     - SVG viewBox bounds, text overlap heuristics, PNG border-clipping & blank check
3. data_encoding         - Re-reads raw source file, checks SHA-256 & recomputes plotted values vs provenance & SVG IDs
4. legend_and_annotations- Axis labels, units, series legend labels, error bar definition completeness
5. editable_source       - Valid SVG XML, real <text> nodes (not pathified/outlined), CJK font & encoding safety
6. export_format         - SVG + vector PDF + high-DPI PNG integrity, DPI/resolution, color mode
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
CJK_FONT_HINTS = ("cjk", "han", "hei", "song", "kai", "yahei", "pingfang", "wenquanyi", "noto sans sc", "noto serif sc", "unicode", "fallback")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def to_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return None if (math.isnan(float(val)) or math.isinf(float(val))) else float(val)
    s = str(val).strip().replace(",", "")
    if not s or s.lower() in {"na", "nan", "null", "none", "-", "n/a", "nd"}:
        return None
    try:
        v = float(s)
        return None if (math.isnan(v) or math.isinf(v)) else v
    except ValueError:
        return None


def strip_mathtext(s: str) -> str:
    """Convert simple matplotlib mathtext like $\\it{E.\\ coli}$ or H$_2$O$_2$ to plain searchable text."""
    t = str(s)
    t = re.sub(r"\\it\{([^}]*)\}", r"\1", t)
    t = re.sub(r"\\rm\{([^}]*)\}", r"\1", t)
    t = re.sub(r"\\bf\{([^}]*)\}", r"\1", t)
    t = t.replace("\\ ", " ").replace("$", "").replace("{", "").replace("}", "").replace("_", "").replace("^", "")
    return re.sub(r"\s+", " ", t).strip()


def load_source_row_map(source_meta: Dict[str, Any]) -> Optional[Dict[int, Dict[str, Any]]]:
    sfile = source_meta.get("source_file")
    stype = source_meta.get("source_type")
    if not sfile or stype == "inline_bound_values":
        return None
    p = Path(sfile)
    if not p.exists():
        return None
    ext = p.suffix.lower()
    row_map: Dict[int, Dict[str, Any]] = {}
    if ext in {".csv", ".tsv"}:
        text = p.read_text(encoding="utf-8-sig", errors="replace")
        lines = [ln for ln in text.splitlines() if ln.strip() != ""]
        delim = "\t" if ext == ".tsv" else ","
        if ext != ".tsv":
            try:
                delim = csv.Sniffer().sniff("\n".join(lines[:10]), delimiters=",\t;|").delimiter
            except csv.Error:
                delim = ","
        all_rows = list(csv.reader(lines, delimiter=delim))
        headers = [h.strip() for h in all_rows[0]]
        for r_idx, vals in enumerate(all_rows[1:], start=2):
            row_map[r_idx] = {headers[i]: (vals[i].strip() if i < len(vals) else "") for i in range(len(headers))}
        return row_map
    if ext in {".xlsx", ".xlsm"}:
        try:
            import openpyxl  # type: ignore

            wb = openpyxl.load_workbook(p, data_only=True, read_only=True)
            sheet = source_meta.get("sheet") or wb.sheetnames[0]
            ws = wb[sheet]
            raw_all = list(ws.iter_rows(values_only=True))
            wb.close()
            headers = [str(c).strip() if c is not None else f"col_{i}" for i, c in enumerate(raw_all[0])]
            for r_idx, vals in enumerate(raw_all[1:], start=2):
                row_map[r_idx] = {headers[i]: (vals[i] if i < len(vals) else None) for i in range(len(headers))}
            return row_map
        except Exception:
            return None
    if ext == ".json":
        obj = json.loads(p.read_text(encoding="utf-8", errors="replace"))
        if isinstance(obj, list):
            for idx, item in enumerate(obj, start=1):
                if isinstance(item, dict):
                    row_map[idx] = item
            return row_map
    return None


def parse_svg_details(svg_path: Path) -> Dict[str, Any]:
    tree = ET.parse(str(svg_path))
    root = tree.getroot()

    vb_str = root.attrib.get("viewBox", "")
    vb_parts = [float(x) for x in re.split(r"[\s,]+", vb_str.strip()) if x] if vb_str else []
    viewbox = tuple(vb_parts) if len(vb_parts) == 4 else None

    all_ids = set()
    text_nodes: List[Dict[str, Any]] = []
    fonts_seen: List[str] = []
    path_count = 0
    outlined_text_groups = 0

    for elem in root.iter():
        t = strip_ns(elem.tag)
        eid = elem.attrib.get("id")
        if eid:
            all_ids.add(eid)
        if t == "path":
            path_count += 1
        if t == "g" and eid and eid.startswith("text_"):
            # Matplotlib writes <g id="text_1"><text>...</text></g> when svg.fonttype='none',
            # and <g id="text_1"><g><use .../></g></g> when outlined as paths!
            has_text_child = any(strip_ns(c.tag) == "text" for c in elem.iter())
            has_use_or_path = any(strip_ns(c.tag) in {"use", "path"} for c in elem.iter())
            if not has_text_child and has_use_or_path:
                outlined_text_groups += 1
        if t == "text":
            full_text = "".join(elem.itertext()).strip()
            style = elem.attrib.get("style", "")
            ff = elem.attrib.get("font-family")
            if not ff:
                m = re.search(r"font-family\s*:\s*([^;]+)", style)
                if m:
                    ff = m.group(1).strip()
            if ff and ff not in fonts_seen:
                fonts_seen.append(ff)

            fs = 10.0
            m_fs = re.search(r"font-size\s*:\s*([0-9.]+)", style)
            if m_fs:
                fs = float(m_fs.group(1))
            elif elem.attrib.get("font-size"):
                try:
                    fs = float(re.sub(r"[^0-9.]", "", elem.attrib["font-size"]))
                except ValueError:
                    fs = 10.0

            x_val = to_float(elem.attrib.get("x"))
            y_val = to_float(elem.attrib.get("y"))
            tr = elem.attrib.get("transform", "")
            if (x_val is None or y_val is None) and "translate" in tr:
                m_tr = re.search(r"translate\(\s*([-0-9.]+)(?:[\s,]+([-0-9.]+))?", tr)
                if m_tr:
                    x_val = float(m_tr.group(1))
                    y_val = float(m_tr.group(2)) if m_tr.group(2) else 0.0

            text_nodes.append({
                "id": eid,
                "text": full_text,
                "x": x_val,
                "y": y_val,
                "font_size": fs,
                "font_family": ff or "",
                "transform": tr,
            })

    return {
        "viewbox": viewbox,
        "width": root.attrib.get("width"),
        "height": root.attrib.get("height"),
        "all_ids": all_ids,
        "text_nodes": text_nodes,
        "text_count": len(text_nodes),
        "path_count": path_count,
        "outlined_text_groups": outlined_text_groups,
        "fonts_seen": fonts_seen,
    }


def check_text_overlaps_and_bounds(svg_info: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Conservative heuristic for direct text-box overlap and out-of-viewBox text clipping."""
    vb = svg_info.get("viewbox")
    overlaps: List[Dict[str, Any]] = []
    out_of_bounds: List[Dict[str, Any]] = []
    boxes: List[Tuple[str, float, float, float, float]] = []

    for tn in svg_info["text_nodes"]:
        txt = tn["text"]
        if not txt or tn["x"] is None or tn["y"] is None:
            continue
        # Skip rotated labels for simple axis-aligned overlap check (avoid false positives)
        if "rotate" in (tn.get("transform") or ""):
            continue
        x, y, fs = float(tn["x"]), float(tn["y"]), float(tn["font_size"])
        has_cjk = bool(CJK_RE.search(txt))
        est_w = max(fs * 0.6, len(txt) * fs * (0.85 if has_cjk else 0.48))
        est_h = fs * 0.95
        x0, y0, x1, y1 = x - est_w * 0.25, y - est_h * 0.85, x + est_w * 0.75, y + est_h * 0.15
        boxes.append((txt, x0, y0, x1, y1))

        if vb:
            vx, vy, vw, vh = vb
            if x < vx - 5 or x > vx + vw + 5 or y < vy - 5 or y > vy + vh + 5:
                out_of_bounds.append({"text": txt, "x": x, "y": y, "viewBox": vb})

    for i in range(len(boxes)):
        t1, ax0, ay0, ax1, ay1 = boxes[i]
        for j in range(i + 1, len(boxes)):
            t2, bx0, by0, bx1, by1 = boxes[j]
            ix = min(ax1, bx1) - max(ax0, bx0)
            iy = min(ay1, by1) - max(ay0, by0)
            if ix > 4.0 and iy > 4.0:
                area_i = max((ax1 - ax0) * (ay1 - ay0), 1.0)
                area_j = max((bx1 - bx0) * (by1 - by0), 1.0)
                ratio = (ix * iy) / min(area_i, area_j)
                if ratio > 0.45:
                    overlaps.append({"text_a": t1, "text_b": t2, "overlap_ratio": round(ratio, 2)})
                    if len(overlaps) >= 10:
                        return overlaps, out_of_bounds
    return overlaps, out_of_bounds


def inspect_png(png_path: Path) -> Dict[str, Any]:
    if not png_path.exists():
        return {"exists": False, "error": "png_missing"}
    info: Dict[str, Any] = {"exists": True, "size_bytes": png_path.stat().st_size}
    try:
        from PIL import Image  # type: ignore
        import numpy as np

        with Image.open(png_path) as im:
            info["width_px"] = im.width
            info["height_px"] = im.height
            info["mode"] = im.mode
            dpi = im.info.get("dpi")
            info["dpi"] = [round(float(d), 1) for d in dpi] if isinstance(dpi, tuple) else dpi

            rgb = im.convert("RGB")
            arr = np.asarray(rgb, dtype=np.uint8)
            std_val = float(arr.std())
            info["pixel_std"] = round(std_val, 2)
            info["likely_blank"] = std_val < 2.0

            # Border clipping heuristic: compare 1-pixel outer edge vs corner background pixel
            bg = arr[0, 0].astype(int)
            top = np.abs(arr[0, :, :].astype(int) - bg).max(axis=1) > 25
            bot = np.abs(arr[-1, :, :].astype(int) - bg).max(axis=1) > 25
            left = np.abs(arr[:, 0, :].astype(int) - bg).max(axis=1) > 25
            right = np.abs(arr[:, -1, :].astype(int) - bg).max(axis=1) > 25
            edge_fracs = {
                "top": round(float(top.mean()), 4),
                "bottom": round(float(bot.mean()), 4),
                "left": round(float(left.mean()), 4),
                "right": round(float(right.mean()), 4),
            }
            info["edge_non_bg_fraction"] = edge_fracs
            info["possible_edge_clipping"] = any(v > 0.08 for v in edge_fracs.values())
    except Exception as exc:
        info["inspection_warning"] = f"PIL inspection skipped: {exc}"
    return info


def inspect_pdf(pdf_path: Path) -> Dict[str, Any]:
    if not pdf_path.exists():
        return {"exists": False, "error": "pdf_missing"}
    raw_head = pdf_path.read_bytes()[:8]
    info: Dict[str, Any] = {
        "exists": True,
        "size_bytes": pdf_path.stat().st_size,
        "valid_pdf_header": raw_head.startswith(b"%PDF-"),
    }
    try:
        import pymupdf  # type: ignore

        doc = pymupdf.open(str(pdf_path))
        info["page_count"] = len(doc)
        txt = doc[0].get_text("text") if len(doc) > 0 else ""
        info["searchable_text_chars"] = len(txt.strip())
        doc.close()
    except Exception:
        try:
            from pypdf import PdfReader  # type: ignore

            reader = PdfReader(str(pdf_path))
            info["page_count"] = len(reader.pages)
            txt = reader.pages[0].extract_text() or "" if reader.pages else ""
            info["searchable_text_chars"] = len(txt.strip())
        except Exception:
            info["note"] = "pdf text probe skipped"
    return info


def audit(
    svg_path: Path,
    pdf_path: Optional[Path],
    png_path: Optional[Path],
    prov_path: Optional[Path],
    extra_entities: List[str],
) -> Dict[str, Any]:
    errors: List[str] = []
    warnings: List[str] = []

    prov: Dict[str, Any] = {}
    if prov_path and prov_path.exists():
        prov = json.loads(prov_path.read_text(encoding="utf-8"))

    if not svg_path.exists():
        raise FileNotFoundError(f"SVG file not found: {svg_path}")

    svg_info = parse_svg_details(svg_path)
    full_svg_text = "\n".join(n["text"] for n in svg_info["text_nodes"])
    full_svg_text_norm = strip_mathtext(full_svg_text)

    # Checkpoint 1: scientific_entities
    entities = list(prov.get("scientific_entities") or []) + list(extra_entities)
    missing_entities = []
    for ent in entities:
        e_clean = strip_mathtext(ent)
        if e_clean and (e_clean not in full_svg_text and e_clean not in full_svg_text_norm):
            missing_entities.append(ent)
    if missing_entities:
        errors.append(f"Missing or mismatched scientific entities in SVG text: {missing_entities}")
    cp1 = {
        "status": "fail" if missing_entities else "pass",
        "checked_entities": len(entities),
        "missing_entities": missing_entities,
    }

    # Checkpoint 2: spatial_relations
    overlaps, oob = check_text_overlaps_and_bounds(svg_info)
    png_info = inspect_png(png_path) if png_path else {"exists": False}
    if oob:
        errors.append(f"{len(oob)} text elements fall outside SVG viewBox bounds.")
    if overlaps:
        warnings.append(f"{len(overlaps)} potential text bounding-box overlaps detected in SVG.")
    if png_info.get("likely_blank"):
        errors.append("Rendered PNG appears nearly blank (pixel_std < 2.0).")
    if png_info.get("possible_edge_clipping"):
        warnings.append(f"Possible PNG edge clipping detected: {png_info.get('edge_non_bg_fraction')}")
    cp2 = {
        "status": "fail" if (oob or png_info.get("likely_blank")) else ("warn" if (overlaps or png_info.get("possible_edge_clipping")) else "pass"),
        "viewbox": svg_info["viewbox"],
        "out_of_bounds_texts": oob,
        "potential_text_overlaps": overlaps,
        "png_edge_check": png_info.get("edge_non_bg_fraction"),
    }

    # Checkpoint 3: data_encoding
    data_mismatches: List[Dict[str, Any]] = []
    missing_glyph_ids: List[str] = []
    source_hash_mismatches: List[str] = []
    checked_glyphs = 0

    for panel in prov.get("panels") or []:
        src = panel.get("source") or {}
        sfile = src.get("source_file")
        expected_hash = src.get("sha256")
        if sfile and expected_hash and Path(sfile).exists():
            actual_hash = sha256_file(Path(sfile))
            if actual_hash != expected_hash:
                source_hash_mismatches.append(f"{sfile}: expected {expected_hash[:12]} != actual {actual_hash[:12]}")
        row_map = load_source_row_map(src)

        for g in panel.get("glyphs") or []:
            checked_glyphs += 1
            gid = g.get("glyph_id")
            # For bars/heatmaps/boxes, gid is directly on the SVG element; for line/scatter points, series line/scatter gid exists
            if gid and "__bar-" in gid and gid not in svg_info["all_ids"]:
                missing_glyph_ids.append(gid)
            if row_map is not None and g.get("source_rows") and g.get("source_columns"):
                y_col = g["source_columns"][1] if len(g["source_columns"]) >= 2 else g["source_columns"][0]
                if panel.get("chart_type") == "heatmap" and len(g["source_columns"]) >= 3:
                    y_col = g["source_columns"][2]
                raw_recomputed = []
                for rn in g["source_rows"]:
                    if rn in row_map:
                        fv = to_float(row_map[rn].get(y_col))
                        if fv is not None:
                            raw_recomputed.append(fv)
                if raw_recomputed:
                    agg = g.get("aggregation", "direct")
                    if agg == "median_iqr":
                        s_vals = sorted(raw_recomputed)
                        mid = len(s_vals) // 2
                        exp_val = s_vals[mid] if len(s_vals) % 2 == 1 else 0.5 * (s_vals[mid - 1] + s_vals[mid])
                    else:
                        exp_val = sum(raw_recomputed) / len(raw_recomputed)
                    plotted = g.get("plotted_value")
                    if plotted is not None and abs(float(plotted) - exp_val) > 1e-5 * max(1.0, abs(exp_val)):
                        data_mismatches.append({
                            "glyph_id": gid,
                            "expected_from_source": exp_val,
                            "plotted_value": plotted,
                            "source_rows": g["source_rows"],
                        })

    # For schematics, verify entity & interaction IDs exist in SVG
    sch = prov.get("schematic_elements") or {}
    for item in (sch.get("entities") or []) + (sch.get("interactions") or []) + (sch.get("compartments") or []):
        checked_glyphs += 1
        gid = item.get("glyph_id")
        if gid and gid not in svg_info["all_ids"]:
            missing_glyph_ids.append(gid)

    if source_hash_mismatches:
        errors.append(f"Raw source file hash changed since build: {source_hash_mismatches}")
    if data_mismatches:
        errors.append(f"{len(data_mismatches)} plotted values disagree with raw source data!")
    if missing_glyph_ids:
        errors.append(f"{len(missing_glyph_ids)} expected provenance glyph IDs missing in SVG: {missing_glyph_ids[:5]}")

    cp3 = {
        "status": "fail" if (source_hash_mismatches or data_mismatches or missing_glyph_ids) else "pass",
        "checked_glyphs": checked_glyphs,
        "source_hash_mismatches": source_hash_mismatches,
        "data_mismatches": data_mismatches[:20],
        "missing_glyph_ids": missing_glyph_ids[:20],
    }

    # Checkpoint 4: legend_and_annotations
    missing_annotations: List[str] = []
    missing_error_defs: List[str] = []
    for panel in prov.get("panels") or []:
        for key in ("xlabel", "ylabel", "title"):
            val = panel.get(key)
            if val:
                clean = strip_mathtext(val)
                if clean and clean not in full_svg_text and clean not in full_svg_text_norm:
                    missing_annotations.append(f"panel {panel.get('panel_id')} {key}: '{val}'")
        series_map = panel.get("series_legend_map") or []
        if len(series_map) > 1:
            for s in series_map:
                sname = strip_mathtext(s["series"])
                if sname and sname not in full_svg_text and sname not in full_svg_text_norm:
                    missing_annotations.append(f"legend series '{s['series']}'")
        has_err = any(g.get("plotted_error") is not None for g in panel.get("glyphs") or [])
        if has_err and not panel.get("error_bar_definition") and "SD" not in full_svg_text and "SEM" not in full_svg_text and "CI" not in full_svg_text and "误差" not in full_svg_text:
            missing_error_defs.append(f"panel {panel.get('panel_id')} plots error bars without stating SD/SEM/CI meaning")

    for req_tok in prov.get("required_text_tokens") or []:
        rt = strip_mathtext(req_tok)
        if rt and rt not in full_svg_text and rt not in full_svg_text_norm:
            missing_annotations.append(f"required token '{req_tok}'")

    if missing_annotations:
        errors.append(f"Missing expected labels/legend entries in SVG: {missing_annotations}")
    if missing_error_defs:
        warnings.append("; ".join(missing_error_defs))

    cp4 = {
        "status": "fail" if missing_annotations else ("warn" if missing_error_defs else "pass"),
        "missing_annotations": missing_annotations,
        "error_bar_definition_warnings": missing_error_defs,
    }

    # Checkpoint 5: editable_source
    has_replacement_char = "\ufffd" in full_svg_text
    has_cjk_text = bool(CJK_RE.search(full_svg_text))
    fonts_joined = " ".join(svg_info["fonts_seen"]).lower()
    has_cjk_font = any(h in fonts_joined for h in CJK_FONT_HINTS)
    cjk_font_risk = has_cjk_text and not has_cjk_font

    if svg_info["text_count"] == 0:
        errors.append("SVG contains ZERO editable <text> elements (text may be converted to paths or missing).")
    if svg_info["outlined_text_groups"] > 0:
        errors.append(f"Detected {svg_info['outlined_text_groups']} outlined/pathified Matplotlib text groups (set svg.fonttype='none').")
    if has_replacement_char:
        errors.append("Detected Unicode replacement character (\\ufffd) in SVG text (garbled encoding).")
    if cjk_font_risk:
        warnings.append(f"CJK characters detected in SVG, but declared fonts ({svg_info['fonts_seen']}) do not list a CJK font family.")

    cp5 = {
        "status": "fail" if (svg_info["text_count"] == 0 or svg_info["outlined_text_groups"] > 0 or has_replacement_char) else ("warn" if cjk_font_risk else "pass"),
        "editable_text_node_count": svg_info["text_count"],
        "outlined_text_groups": svg_info["outlined_text_groups"],
        "path_count": svg_info["path_count"],
        "fonts_declared": svg_info["fonts_seen"],
        "cjk_text_present": has_cjk_text,
        "cjk_font_declared": has_cjk_font,
    }

    # Checkpoint 6: export_format
    pdf_info = inspect_pdf(pdf_path) if pdf_path else {"exists": False}
    export_fails: List[str] = []
    export_warns: List[str] = []
    if svg_path.stat().st_size < 200:
        export_fails.append("SVG file is suspiciously small (<200 bytes).")
    if pdf_path:
        if not pdf_info.get("exists") or not pdf_info.get("valid_pdf_header"):
            export_fails.append("PDF export missing or invalid header.")
    else:
        export_warns.append("PDF export path not provided for audit.")
    if png_path:
        if not png_info.get("exists") or png_info.get("size_bytes", 0) < 500:
            export_fails.append("PNG export missing or empty.")
        else:
            dpi_val = png_info.get("dpi")
            if isinstance(dpi_val, list) and dpi_val and dpi_val[0] < 250:
                export_warns.append(f"PNG DPI metadata is {dpi_val[0]} (< 300 DPI publication target).")
            if png_info.get("width_px", 1000) < 600:
                export_warns.append(f"PNG width is only {png_info.get('width_px')} px (< 600 px).")
    else:
        export_warns.append("PNG export path not provided for audit.")

    errors.extend(export_fails)
    warnings.extend(export_warns)

    cp6 = {
        "status": "fail" if export_fails else ("warn" if export_warns else "pass"),
        "svg_bytes": svg_path.stat().st_size,
        "pdf": pdf_info,
        "png": png_info,
    }

    overall_pass = len(errors) == 0
    return {
        "schema_version": "1.0.0",
        "overall_pass": overall_pass,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
        "six_checkpoints": {
            "scientific_entities": cp1,
            "spatial_relations": cp2,
            "data_encoding": cp3,
            "legend_and_annotations": cp4,
            "editable_source": cp5,
            "export_format": cp6,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run 6-checkpoint deterministic audit on generated/edited scientific figure.")
    parser.add_argument("--svg", required=True, help="Path to editable SVG file")
    parser.add_argument("--pdf", help="Path to exported PDF file (optional; auto-detected next to SVG if omitted)")
    parser.add_argument("--png", help="Path to exported PNG file (optional; auto-detected next to SVG if omitted)")
    parser.add_argument("--provenance", help="Path to provenance_map.json (optional; auto-detected in SVG dir if omitted)")
    parser.add_argument("--entities", nargs="*", default=[], help="Additional required scientific entity names to check")
    parser.add_argument("--out", default="/app/output/audit_report.json", help="Output audit report JSON path")
    parser.add_argument("--strict", action="store_true", help="Exit with code 2 if any hard audit errors occur")
    args = parser.parse_args()

    svg_p = Path(args.svg)
    pdf_p = Path(args.pdf) if args.pdf else (svg_p.with_suffix(".pdf") if svg_p.with_suffix(".pdf").exists() else None)
    png_p = Path(args.png) if args.png else (svg_p.with_suffix(".png") if svg_p.with_suffix(".png").exists() else None)
    prov_p = Path(args.provenance) if args.provenance else (svg_p.parent / "provenance_map.json" if (svg_p.parent / "provenance_map.json").exists() else None)

    report = audit(svg_p, pdf_p, png_p, prov_p, args.entities)
    out_p = Path(args.out)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    cps = report["six_checkpoints"]
    summary_str = " | ".join(f"{k}={v['status']}" for k, v in cps.items())
    print(f"[audit_figure] overall_pass={report['overall_pass']} | errors={report['error_count']} | warnings={report['warning_count']}")
    print(f"  {summary_str}")
    for e in report["errors"]:
        print(f"  [ERROR] {e}")
    for w in report["warnings"]:
        print(f"  [WARN]  {w}")

    if args.strict and not report["overall_pass"]:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
