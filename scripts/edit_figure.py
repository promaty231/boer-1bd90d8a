#!/usr/bin/env python3
"""Step 2C: Source-preserving surgical editor for scientific figures (SVG or Spec mode).

Guarantees:
1. Raw input files (source CSV/XLSX/PDF and input SVG/spec) are NEVER modified in place.
2. In 'svg' mode: applies targeted XML edits (text/label fixes, entity corrections, palette swaps,
   font upgrades, label nudges, annotations, viewBox padding) while proving geometric invariance
   of untouched data paths/shapes in edit_diff.json.
3. In 'spec' mode: patches a declarative chart/schematic spec, re-renders SVG/PDF/PNG, and
   verifies numerical invariance against the original provenance_map.json.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

os.environ.setdefault("MPLBACKEND", "Agg")

SCRIPT_DIR = Path(__file__).resolve().parent
SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"

ET.register_namespace("", SVG_NS)
ET.register_namespace("xlink", XLINK_NS)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def parse_style(style_str: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for part in style_str.split(";"):
        if ":" in part:
            k, v = part.split(":", 1)
            out[k.strip()] = v.strip()
    return out


def dump_style(style_dict: Dict[str, str]) -> str:
    return "; ".join(f"{k}: {v}" for k, v in style_dict.items() if v != "")


def geometry_fingerprint(root: ET.Element) -> List[Tuple[str, str, Tuple[Tuple[str, str], ...]]]:
    geo_tags = {"path", "rect", "circle", "ellipse", "polygon", "polyline", "line"}
    geo_attrs = ("d", "x", "y", "width", "height", "cx", "cy", "r", "rx", "ry", "points", "x1", "y1", "x2", "y2")
    fp = []
    for elem in root.iter():
        t = strip_ns(elem.tag)
        if t in geo_tags:
            eid = elem.attrib.get("id", "")
            vals = tuple((a, elem.attrib.get(a, "")) for a in geo_attrs if a in elem.attrib)
            fp.append((t, eid, vals))
    return fp


def normalize_hex(c: str) -> str:
    s = c.strip().lower()
    if re.fullmatch(r"#[0-9a-f]{3}", s):
        return "#" + "".join(ch * 2 for ch in s[1:])
    return s


def iter_scoped(root: ET.Element, scope_id: Optional[str]):
    if not scope_id:
        yield from root.iter()
        return
    for elem in root.iter():
        if elem.attrib.get("id") == scope_id:
            yield from elem.iter()
            return


def apply_svg_ops(svg_path: Path, ops: List[Dict[str, Any]], out_svg: Path) -> Dict[str, Any]:
    if svg_path.resolve() == out_svg.resolve():
        raise ValueError("Refusing to overwrite input SVG in place! Write edited SVG to a separate output path.")

    tree = ET.parse(str(svg_path))
    root = tree.getroot()

    before_hash = sha256_file(svg_path)
    before_geo = geometry_fingerprint(root)
    parent_map = {child: parent for parent in root.iter() for child in parent}

    op_logs: List[Dict[str, Any]] = []
    for idx, op_cfg in enumerate(ops):
        op_name = str(op_cfg.get("op", "")).lower()
        log_entry: Dict[str, Any] = {"step": idx + 1, "op": op_name, "matched_count": 0, "changes": []}

        if op_name == "replace_text":
            old = str(op_cfg["old"])
            new = str(op_cfg["new"])
            exact = bool(op_cfg.get("exact", False))
            use_regex = bool(op_cfg.get("regex", False))
            scope_id = op_cfg.get("id") or op_cfg.get("scope_id")

            for elem in iter_scoped(root, scope_id):
                if strip_ns(elem.tag) not in {"text", "tspan"}:
                    continue
                if elem.text:
                    orig = elem.text
                    if use_regex:
                        updated = re.sub(old, new, orig)
                    elif exact:
                        updated = new if orig.strip() == old.strip() else orig
                    else:
                        updated = orig.replace(old, new)
                    if updated != orig:
                        elem.text = updated
                        log_entry["matched_count"] += 1
                        log_entry["changes"].append({"id": elem.attrib.get("id"), "old": orig, "new": updated})

        elif op_name == "recolor":
            raw_map = op_cfg.get("color_map") or {}
            cmap = {normalize_hex(k): v for k, v in raw_map.items()}
            scope_id = op_cfg.get("scope_id")
            for elem in iter_scoped(root, scope_id):
                changed = False
                for attr in ("fill", "stroke"):
                    val = elem.attrib.get(attr)
                    if val and normalize_hex(val) in cmap:
                        new_c = cmap[normalize_hex(val)]
                        elem.attrib[attr] = new_c
                        changed = True
                        log_entry["changes"].append({"id": elem.attrib.get("id"), "attr": attr, "old": val, "new": new_c})
                if "style" in elem.attrib:
                    sd = parse_style(elem.attrib["style"])
                    st_changed = False
                    for prop in ("fill", "stroke"):
                        if prop in sd and normalize_hex(sd[prop]) in cmap:
                            old_c = sd[prop]
                            sd[prop] = cmap[normalize_hex(old_c)]
                            st_changed = True
                            changed = True
                            log_entry["changes"].append({"id": elem.attrib.get("id"), "style_prop": prop, "old": old_c, "new": sd[prop]})
                    if st_changed:
                        elem.attrib["style"] = dump_style(sd)
                if changed:
                    log_entry["matched_count"] += 1

        elif op_name == "update_font":
            new_font = str(op_cfg["font_family"])
            scope_id = op_cfg.get("scope_id")
            for elem in iter_scoped(root, scope_id):
                t = strip_ns(elem.tag)
                if t in {"text", "tspan"} or "font-family" in elem.attrib or "font-family" in elem.attrib.get("style", ""):
                    changed = False
                    if "font-family" in elem.attrib:
                        elem.attrib["font-family"] = new_font
                        changed = True
                    if "style" in elem.attrib:
                        sd = parse_style(elem.attrib["style"])
                        if "font-family" in sd or t == "text":
                            sd["font-family"] = new_font
                            elem.attrib["style"] = dump_style(sd)
                            changed = True
                    elif t == "text" and not changed:
                        elem.attrib["font-family"] = new_font
                        changed = True
                    if changed:
                        log_entry["matched_count"] += 1

        elif op_name == "set_style":
            sel = op_cfg.get("selector") or {}
            attrs = op_cfg.get("attrs") or {}
            for elem in root.iter():
                if sel.get("id") and elem.attrib.get("id") != sel["id"]:
                    continue
                if sel.get("tag") and strip_ns(elem.tag) != sel["tag"]:
                    continue
                if sel.get("contains_text") and sel["contains_text"] not in "".join(elem.itertext()):
                    continue
                for k, v in attrs.items():
                    if "style" in elem.attrib and k in parse_style(elem.attrib["style"]):
                        sd = parse_style(elem.attrib["style"])
                        sd[k] = str(v)
                        elem.attrib["style"] = dump_style(sd)
                    else:
                        elem.attrib[k] = str(v)
                log_entry["matched_count"] += 1
                log_entry["changes"].append({"id": elem.attrib.get("id"), "tag": strip_ns(elem.tag), "attrs": attrs})

        elif op_name == "translate":
            target_id = str(op_cfg["id"])
            dx, dy = float(op_cfg.get("dx", 0.0)), float(op_cfg.get("dy", 0.0))
            for elem in root.iter():
                if elem.attrib.get("id") == target_id:
                    prev = elem.attrib.get("transform", "").strip()
                    add = f"translate({dx:g}, {dy:g})"
                    elem.attrib["transform"] = f"{prev} {add}".strip()
                    log_entry["matched_count"] += 1
                    log_entry["changes"].append({"id": target_id, "transform": elem.attrib["transform"]})

        elif op_name == "add_text":
            edit_layer = None
            for elem in root:
                if strip_ns(elem.tag) == "g" and elem.attrib.get("id") == "layer-surgical-edits":
                    edit_layer = elem
                    break
            if edit_layer is None:
                edit_layer = ET.SubElement(root, f"{{{SVG_NS}}}g", {"id": "layer-surgical-edits"})
            txt_attrs = {
                "id": str(op_cfg.get("id", f"edit-text-{idx}")),
                "x": str(op_cfg["x"]),
                "y": str(op_cfg["y"]),
                "font-size": str(op_cfg.get("font_size", 11)),
                "font-family": str(op_cfg.get("font_family", "Arial, Helvetica, sans-serif")),
                "fill": str(op_cfg.get("fill", "#111111")),
                "text-anchor": str(op_cfg.get("anchor", "start")),
            }
            if op_cfg.get("font_weight"):
                txt_attrs["font-weight"] = str(op_cfg["font_weight"])
            te = ET.SubElement(edit_layer, f"{{{SVG_NS}}}text", txt_attrs)
            te.text = str(op_cfg["text"])
            log_entry["matched_count"] = 1
            log_entry["changes"].append({"added_id": txt_attrs["id"], "text": te.text})

        elif op_name == "pad_viewbox":
            vb = root.attrib.get("viewBox")
            if vb:
                parts = [float(p) for p in re.split(r"[\s,]+", vb.strip()) if p]
                if len(parts) == 4:
                    vx, vy, vw, vh = parts
                    pl = float(op_cfg.get("left", 0))
                    pr = float(op_cfg.get("right", 0))
                    pt = float(op_cfg.get("top", 0))
                    pb = float(op_cfg.get("bottom", 0))
                    new_vb = f"{vx - pl:g} {vy - pt:g} {vw + pl + pr:g} {vh + pt + pb:g}"
                    root.attrib["viewBox"] = new_vb
                    log_entry["matched_count"] = 1
                    log_entry["changes"].append({"old_viewBox": vb, "new_viewBox": new_vb})

        elif op_name == "remove_by_id":
            target_id = str(op_cfg["id"])
            for elem in list(root.iter()):
                if elem.attrib.get("id") == target_id and elem in parent_map:
                    parent_map[elem].remove(elem)
                    log_entry["matched_count"] += 1
                    log_entry["changes"].append({"removed_id": target_id})

        else:
            raise ValueError(f"Unsupported SVG edit operation: '{op_name}'")

        if log_entry["matched_count"] == 0:
            log_entry["warning"] = "no_elements_matched_selector"
        op_logs.append(log_entry)

    after_geo = geometry_fingerprint(root)
    geo_preserved = (before_geo == after_geo)

    out_svg.parent.mkdir(parents=True, exist_ok=True)
    tree.write(str(out_svg), encoding="utf-8", xml_declaration=True)
    after_hash = sha256_file(out_svg)

    return {
        "mode": "svg",
        "source_svg": str(svg_path.resolve()),
        "source_svg_sha256_before": before_hash,
        "source_svg_sha256_after": sha256_file(svg_path),
        "raw_source_untouched": (before_hash == sha256_file(svg_path)),
        "edited_svg": str(out_svg.resolve()),
        "edited_svg_sha256": after_hash,
        "geometry_elements_before": len(before_geo),
        "geometry_elements_after": len(after_geo),
        "data_geometry_preserved": geo_preserved,
        "operations_applied": op_logs,
        "unmatched_operations": [x["step"] for x in op_logs if x["matched_count"] == 0],
    }


def deep_replace_str(obj: Any, old: str, new: str) -> Tuple[Any, int]:
    if isinstance(obj, str):
        if old in obj:
            return obj.replace(old, new), 1
        return obj, 0
    if isinstance(obj, list):
        total = 0
        out = []
        for item in obj:
            ni, c = deep_replace_str(item, old, new)
            out.append(ni)
            total += c
        return out, total
    if isinstance(obj, dict):
        total = 0
        out = {}
        for k, v in obj.items():
            # Never mutate file paths inside 'data' blocks during text replacement
            if k in {"file", "path", "source_file"}:
                out[k] = v
            else:
                nv, c = deep_replace_str(v, old, new)
                out[k] = nv
                total += c
        return out, total
    return obj, 0


def set_dotted_path(obj: Dict[str, Any], dotted: str, value: Any) -> None:
    parts = dotted.split(".")
    cur: Any = obj
    for p in parts[:-1]:
        if isinstance(cur, list):
            cur = cur[int(p)]
        else:
            if p not in cur or not isinstance(cur[p], (dict, list)):
                cur[p] = {}
            cur = cur[p]
    last = parts[-1]
    if isinstance(cur, list):
        cur[int(last)] = value
    else:
        cur[last] = value


def extract_plotted_values(prov: Dict[str, Any]) -> Dict[str, float]:
    out: Dict[str, float] = {}
    for p in prov.get("panels") or []:
        for g in p.get("glyphs") or []:
            if "plotted_value" in g and g["plotted_value"] is not None:
                out[g["glyph_id"]] = float(g["plotted_value"])
    return out


def apply_spec_ops(
    spec_path: Path,
    ops: List[Dict[str, Any]],
    out_dir: Path,
    builder: str,
    orig_prov_path: Optional[Path],
) -> Dict[str, Any]:
    orig_spec = json.loads(spec_path.read_text(encoding="utf-8"))
    orig_hash = sha256_file(spec_path)
    edited_spec = copy.deepcopy(orig_spec)

    # Resolve any relative data file paths against the original spec directory so moving spec to out_dir still finds raw data
    orig_dir = spec_path.resolve().parent
    panels_list = edited_spec.get("panels") or ([edited_spec] if "data" in edited_spec else [])
    raw_data_hashes_before: Dict[str, str] = {}
    for p_cfg in panels_list:
        d = p_cfg.get("data")
        if isinstance(d, dict) and (d.get("file") or d.get("path")):
            raw_p = Path(d.get("file") or d.get("path"))
            if not raw_p.is_absolute():
                raw_p = (orig_dir / raw_p).resolve()
            d["file"] = str(raw_p)
            if raw_p.exists():
                raw_data_hashes_before[str(raw_p)] = sha256_file(raw_p)

    op_logs: List[Dict[str, Any]] = []
    for idx, op_cfg in enumerate(ops):
        op_name = str(op_cfg.get("op", "")).lower()
        log_entry: Dict[str, Any] = {"step": idx + 1, "op": op_name, "matched_count": 0}
        if op_name == "set_style_preset":
            edited_spec["style_preset"] = op_cfg["preset"]
            log_entry["matched_count"] = 1
            log_entry["new_value"] = op_cfg["preset"]
        elif op_name == "set_palette":
            edited_spec["palette"] = op_cfg["palette"]
            log_entry["matched_count"] = 1
            log_entry["new_value"] = op_cfg["palette"]
        elif op_name == "set_field":
            set_dotted_path(edited_spec, str(op_cfg["path"]), op_cfg["value"])
            log_entry["matched_count"] = 1
            log_entry["path"] = op_cfg["path"]
            log_entry["new_value"] = op_cfg["value"]
        elif op_name == "replace_text":
            edited_spec, cnt = deep_replace_str(edited_spec, str(op_cfg["old"]), str(op_cfg["new"]))
            log_entry["matched_count"] = cnt
            log_entry["old"] = op_cfg["old"]
            log_entry["new"] = op_cfg["new"]
        elif op_name == "set_output_stem":
            edited_spec["output_stem"] = str(op_cfg["stem"])
            log_entry["matched_count"] = 1
        else:
            raise ValueError(f"Unsupported spec edit operation: '{op_name}'")
        op_logs.append(log_entry)

    out_dir.mkdir(parents=True, exist_ok=True)
    edited_spec_path = out_dir / f"{edited_spec.get('output_stem', 'figure_edited')}_input_spec.json"
    edited_spec_path.write_text(json.dumps(edited_spec, indent=2, ensure_ascii=False), encoding="utf-8")

    builder_script = SCRIPT_DIR / ("build_schematic_svg.py" if builder == "schematic" else "build_data_chart.py")
    proc = subprocess.run(
        [sys.executable, "-B", str(builder_script), "--spec", str(edited_spec_path), "--out-dir", str(out_dir)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Builder failed after spec edit:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")

    raw_data_untouched = all(sha256_file(Path(p)) == h for p, h in raw_data_hashes_before.items())

    numeric_invariance = None
    new_prov_path = out_dir / "provenance_map.json"
    if orig_prov_path and orig_prov_path.exists() and new_prov_path.exists():
        old_vals = extract_plotted_values(json.loads(orig_prov_path.read_text(encoding="utf-8")))
        new_vals = extract_plotted_values(json.loads(new_prov_path.read_text(encoding="utf-8")))
        diffs = []
        for k, ov in old_vals.items():
            nv = new_vals.get(k)
            if nv is None or abs(ov - nv) > 1e-9:
                diffs.append({"glyph_id": k, "before": ov, "after": nv})
        numeric_invariance = {
            "checked_glyph_count": len(old_vals),
            "drift_count": len(diffs),
            "all_plotted_values_preserved": len(diffs) == 0,
            "diffs": diffs[:20],
        }

    return {
        "mode": "spec",
        "builder": builder,
        "source_spec": str(spec_path.resolve()),
        "source_spec_untouched": (orig_hash == sha256_file(spec_path)),
        "raw_data_files_checked": len(raw_data_hashes_before),
        "raw_data_untouched": raw_data_untouched,
        "edited_spec_path": str(edited_spec_path.resolve()),
        "numeric_invariance": numeric_invariance,
        "operations_applied": op_logs,
        "builder_stdout": proc.stdout.strip(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Apply source-preserving surgical edits to an SVG or figure spec.")
    parser.add_argument("--mode", choices=["svg", "spec"], required=True, help="Edit an existing SVG directly or patch a declarative spec")
    parser.add_argument("--svg", help="Input SVG path (required when --mode svg)")
    parser.add_argument("--spec", help="Input spec JSON path (required when --mode spec)")
    parser.add_argument("--orig-provenance", help="Optional original provenance_map.json for numeric invariance proof (--mode spec)")
    parser.add_argument("--builder", choices=["data_chart", "schematic"], default="data_chart", help="Builder script for --mode spec")
    parser.add_argument("--ops", required=True, help="JSON file containing edit operations list (or {'operations': [...]})")
    parser.add_argument("--out-dir", default="/app/output", help="Output directory for edited artifacts")
    parser.add_argument("--output-stem", default="figure_edited", help="Output stem when --mode svg")
    parser.add_argument("--dpi", type=int, default=300, help="PNG preview DPI when --mode svg")
    args = parser.parse_args()

    ops_raw = json.loads(Path(args.ops).read_text(encoding="utf-8"))
    ops_list = ops_raw["operations"] if isinstance(ops_raw, dict) and "operations" in ops_raw else ops_raw
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.mode == "svg":
        if not args.svg:
            raise ValueError("--svg is required when --mode svg")
        out_svg = out_dir / f"{args.output_stem}.svg"
        report = apply_svg_ops(Path(args.svg), ops_list, out_svg)
        # Attempt to render PDF & PNG previews of the edited SVG
        sys.path.insert(0, str(SCRIPT_DIR))
        from build_schematic_svg import render_svg_via_external_tools  # type: ignore

        out_pdf = out_dir / f"{args.output_stem}.pdf"
        out_png = out_dir / f"{args.output_stem}.png"
        backend = render_svg_via_external_tools(out_svg, out_pdf, out_png, args.dpi)
        report["preview_render_backend"] = backend or "none_external_svg_renderer_available"
        if backend:
            report["exported_pdf"] = str(out_pdf.resolve())
            report["exported_png"] = str(out_png.resolve())
    else:
        if not args.spec:
            raise ValueError("--spec is required when --mode spec")
        orig_prov = Path(args.orig_provenance) if args.orig_provenance else None
        report = apply_spec_ops(Path(args.spec), ops_list, out_dir, args.builder, orig_prov)

    diff_path = out_dir / "edit_diff.json"
    diff_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[edit_figure] mode={report['mode']} | diff={diff_path}")
    if report["mode"] == "svg":
        print(f"  edited_svg={report['edited_svg']} | data_geometry_preserved={report['data_geometry_preserved']} | unmatched_ops={report['unmatched_operations']}")
    else:
        ni = report.get("numeric_invariance") or {}
        print(f"  raw_data_untouched={report['raw_data_untouched']} | numeric_invariance_ok={ni.get('all_plotted_values_preserved', 'not_checked')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
