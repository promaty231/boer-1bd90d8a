#!/usr/bin/env python3
"""Step 1: Inspect Harbor /input case directory, primary source files, fonts, and renderers.

Outputs a compact, ground-truth JSON manifest (default: /app/work/case_manifest.json)
so the agent works strictly from verified files instead of guessing schemas or labels.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional

os.environ.setdefault("MPLBACKEND", "Agg")


CJK_FONT_CANDIDATES = [
    "Noto Sans CJK SC",
    "Noto Sans SC",
    "Source Han Sans SC",
    "WenQuanYi Micro Hei",
    "WenQuanYi Zen Hei",
    "Microsoft YaHei",
    "SimHei",
    "PingFang SC",
    "STHeiti",
    "Arial Unicode MS",
    "Droid Sans Fallback",
    "Noto Serif CJK SC",
]

LATIN_FONT_CANDIDATES = [
    "Arial",
    "Helvetica",
    "Liberation Sans",
    "Noto Sans",
    "DejaVu Sans",
    "Times New Roman",
    "Liberation Serif",
    "DejaVu Serif",
]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def try_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    s = str(val).strip()
    if not s or s.lower() in {"na", "nan", "null", "none", "-", "n/a", "nd"}:
        return None
    s = s.replace(",", "")
    try:
        v = float(s)
        if v != v:  # NaN
            return None
        return v
    except ValueError:
        return None


def summarize_table_rows(headers: List[str], rows: List[List[Any]]) -> Dict[str, Any]:
    col_stats = []
    for idx, col in enumerate(headers):
        vals = [r[idx] if idx < len(r) else None for r in rows]
        non_empty = [v for v in vals if v is not None and str(v).strip() != ""]
        nums = [try_float(v) for v in non_empty]
        valid_nums = [x for x in nums if x is not None]
        null_count = len(rows) - len(non_empty)
        stat: Dict[str, Any] = {
            "column": col,
            "non_empty": len(non_empty),
            "null_count": null_count,
        }
        if non_empty and len(valid_nums) >= 0.8 * len(non_empty):
            stat["inferred_type"] = "numeric"
            stat["min"] = min(valid_nums)
            stat["max"] = max(valid_nums)
            stat["mean"] = round(sum(valid_nums) / len(valid_nums), 6)
            if len(valid_nums) < len(non_empty):
                stat["non_numeric_entries"] = len(non_empty) - len(valid_nums)
        else:
            stat["inferred_type"] = "categorical"
            uniq = []
            for v in non_empty:
                sv = str(v).strip()
                if sv not in uniq:
                    uniq.append(sv)
            stat["unique_count"] = len(uniq)
            stat["sample_values"] = uniq[:8]
        col_stats.append(stat)
    sample_dicts = []
    for r in rows[:5]:
        sample_dicts.append({headers[i]: (r[i] if i < len(r) else None) for i in range(len(headers))})
    return {
        "row_count": len(rows),
        "column_count": len(headers),
        "headers": headers,
        "columns": col_stats,
        "sample_rows": sample_dicts,
    }


def inspect_csv(path: Path) -> Dict[str, Any]:
    delimiter = "\t" if path.suffix.lower() == ".tsv" else ","
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    lines = [ln for ln in text.splitlines() if ln.strip() != ""]
    if not lines:
        return {"error": "empty_file"}
    if path.suffix.lower() != ".tsv":
        try:
            dialect = csv.Sniffer().sniff("\n".join(lines[:10]), delimiters=",\t;|")
            delimiter = dialect.delimiter
        except csv.Error:
            delimiter = ","
    reader = csv.reader(lines, delimiter=delimiter)
    all_rows = list(reader)
    if not all_rows:
        return {"error": "no_rows"}
    headers = [h.strip() for h in all_rows[0]]
    data_rows = all_rows[1:]
    info = summarize_table_rows(headers, data_rows)
    info["delimiter"] = repr(delimiter)
    return info


def inspect_xlsx(path: Path) -> Dict[str, Any]:
    try:
        import openpyxl  # type: ignore
    except ImportError:
        return {"warning": "openpyxl_not_installed", "hint": "Install openpyxl or convert xlsx to csv"}
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    sheets_out: Dict[str, Any] = {}
    for name in wb.sheetnames:
        ws = wb[name]
        raw_rows = []
        for idx, row in enumerate(ws.iter_rows(values_only=True)):
            if idx >= 5000:
                break
            if any(c is not None and str(c).strip() != "" for c in row):
                raw_rows.append(list(row))
        if not raw_rows:
            sheets_out[name] = {"empty": True}
            continue
        headers = [str(c).strip() if c is not None else f"col_{i}" for i, c in enumerate(raw_rows[0])]
        sheets_out[name] = summarize_table_rows(headers, raw_rows[1:])
    wb.close()
    return {"sheet_names": list(sheets_out.keys()), "sheets": sheets_out}


def inspect_json(path: Path) -> Dict[str, Any]:
    try:
        obj = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except Exception as exc:
        return {"error": f"json_parse_failed: {exc}"}
    if isinstance(obj, dict):
        return {
            "json_type": "object",
            "top_keys": list(obj.keys())[:40],
            "key_count": len(obj),
        }
    if isinstance(obj, list):
        preview = obj[:3]
        return {
            "json_type": "array",
            "length": len(obj),
            "item_keys": list(obj[0].keys())[:30] if obj and isinstance(obj[0], dict) else None,
            "sample_items": preview if len(json.dumps(preview, ensure_ascii=False)) < 1500 else None,
        }
    return {"json_type": type(obj).__name__}


def inspect_pdf(path: Path, max_pages: int = 8) -> Dict[str, Any]:
    pages_preview: List[Dict[str, Any]] = []
    page_count = 0
    extractor = None

    try:
        import pymupdf  # type: ignore

        doc = pymupdf.open(str(path))
        page_count = len(doc)
        extractor = "pymupdf"
        for i in range(min(page_count, max_pages)):
            txt = doc[i].get_text("text") or ""
            pages_preview.append({
                "page": i + 1,
                "char_count": len(txt.strip()),
                "snippet": re.sub(r"\s+", " ", txt.strip())[:450],
            })
        doc.close()
    except Exception:
        try:
            from pypdf import PdfReader  # type: ignore

            reader = PdfReader(str(path))
            page_count = len(reader.pages)
            extractor = "pypdf"
            for i in range(min(page_count, max_pages)):
                txt = reader.pages[i].extract_text() or ""
                pages_preview.append({
                    "page": i + 1,
                    "char_count": len(txt.strip()),
                    "snippet": re.sub(r"\s+", " ", txt.strip())[:450],
                })
        except Exception:
            pdftotext = shutil.which("pdftotext")
            if pdftotext:
                proc = subprocess.run(
                    [pdftotext, str(path), "-"],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                if proc.returncode == 0:
                    extractor = "pdftotext"
                    txt = proc.stdout or ""
                    pages = txt.split("\x0c")
                    page_count = max(1, len([p for p in pages if p.strip()]))
                    for i, p in enumerate(pages[:max_pages]):
                        pages_preview.append({
                            "page": i + 1,
                            "char_count": len(p.strip()),
                            "snippet": re.sub(r"\s+", " ", p.strip())[:450],
                        })

    total_chars = sum(p["char_count"] for p in pages_preview)
    likely_scanned = page_count > 0 and total_chars < 80
    return {
        "extractor": extractor or "none_available",
        "page_count": page_count,
        "previewed_pages": len(pages_preview),
        "likely_scanned_no_text_layer": likely_scanned,
        "pages": pages_preview,
    }


def strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def inspect_svg(path: Path) -> Dict[str, Any]:
    try:
        tree = ET.parse(str(path))
        root = tree.getroot()
    except Exception as exc:
        return {"error": f"svg_parse_failed: {exc}"}

    layer_ids: List[str] = []
    text_samples: List[str] = []
    fonts: List[str] = []
    colors: List[str] = []
    tag_counts: Dict[str, int] = {}

    for elem in root.iter():
        t = strip_ns(elem.tag)
        tag_counts[t] = tag_counts.get(t, 0) + 1
        if t == "g" and elem.attrib.get("id"):
            layer_ids.append(elem.attrib["id"])
        if t == "text":
            full_text = "".join(elem.itertext()).strip()
            if full_text and len(text_samples) < 40:
                text_samples.append(full_text)
        style = elem.attrib.get("style", "")
        for attr in ("fill", "stroke"):
            val = elem.attrib.get(attr)
            if val and val.startswith("#") and val not in colors and len(colors) < 25:
                colors.append(val)
        for m in re.finditer(r"(?:fill|stroke)\s*:\s*(#[0-9a-fA-F]{3,8})", style):
            c = m.group(1)
            if c not in colors and len(colors) < 25:
                colors.append(c)
        ff = elem.attrib.get("font-family")
        if ff and ff not in fonts:
            fonts.append(ff)
        m_ff = re.search(r"font-family\s*:\s*([^;]+)", style)
        if m_ff:
            ff2 = m_ff.group(1).strip()
            if ff2 not in fonts:
                fonts.append(ff2)

    text_count = tag_counts.get("text", 0)
    path_count = tag_counts.get("path", 0)
    outlined_warning = (text_count == 0 and path_count > 30)
    return {
        "width": root.attrib.get("width"),
        "height": root.attrib.get("height"),
        "viewBox": root.attrib.get("viewBox"),
        "tag_counts": tag_counts,
        "text_editable": text_count > 0,
        "possible_outlined_text_warning": outlined_warning,
        "layer_ids_sample": layer_ids[:40],
        "fonts_used": fonts[:20],
        "hex_colors_sample": colors,
        "text_samples": text_samples,
    }


def inspect_text_file(path: Path) -> Dict[str, Any]:
    txt = path.read_text(encoding="utf-8", errors="replace")
    lines = txt.splitlines()
    return {
        "line_count": len(lines),
        "char_count": len(txt),
        "head_preview": "\n".join(lines[:20])[:1200],
    }


def probe_environment() -> Dict[str, Any]:
    py_mods = {}
    for mod in ("matplotlib", "numpy", "scipy", "pandas", "PIL", "openpyxl", "pymupdf", "pypdf", "cairosvg", "pptx", "yaml"):
        try:
            m = __import__(mod)
            py_mods[mod] = getattr(m, "__version__", "installed")
        except Exception:
            py_mods[mod] = None

    cli_tools = {}
    for tool in (
        "rsvg-convert",
        "inkscape",
        "libreoffice",
        "soffice",
        "chromium",
        "chromium-browser",
        "google-chrome",
        "pdftotext",
        "pdftoppm",
        "tesseract",
        "fc-list",
    ):
        cli_tools[tool] = shutil.which(tool)

    available_cjk_fonts: List[str] = []
    available_latin_fonts: List[str] = []
    all_font_count = 0
    try:
        from matplotlib import font_manager

        names = {f.name for f in font_manager.fontManager.ttflist}
        all_font_count = len(names)
        for cand in CJK_FONT_CANDIDATES:
            if cand in names:
                available_cjk_fonts.append(cand)
        if not available_cjk_fonts:
            # Fuzzy search for any CJK-named font family
            for n in sorted(names):
                low = n.lower()
                if any(k in low for k in ("cjk", "han", "hei", "song", "kai", "yahei", "pingfang", "wenquanyi", "noto sans sc", "noto serif sc")):
                    available_cjk_fonts.append(n)
                    if len(available_cjk_fonts) >= 8:
                        break
        for cand in LATIN_FONT_CANDIDATES:
            if cand in names:
                available_latin_fonts.append(cand)
    except Exception:
        pass

    return {
        "python_version": sys.version.split()[0],
        "python_packages": py_mods,
        "cli_tools": cli_tools,
        "matplotlib_font_families_count": all_font_count,
        "recommended_latin_fonts": available_latin_fonts,
        "recommended_cjk_fonts": available_cjk_fonts,
    }


def extract_contract_info(case_obj: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "case_id": case_obj.get("case_id") or case_obj.get("id") or "unknown_case",
        "top_level_keys": list(case_obj.keys()),
        "output_contract": case_obj.get("output_contract"),
    }
    if out["output_contract"] is None:
        for k in ("contract", "expected_output", "output_schema", "deliverables"):
            if k in case_obj:
                out["output_contract"] = case_obj[k]
                out["output_contract_source_key"] = k
                break
    return out


def inspect_directory(input_dir: Path) -> Dict[str, Any]:
    files_meta: List[Dict[str, Any]] = []
    case_info: Dict[str, Any] = {}
    task_md_text: Optional[str] = None

    if not input_dir.exists():
        raise FileNotFoundError(f"Input directory does not exist: {input_dir}")

    for path in sorted(input_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(input_dir).as_posix()
        ext = path.suffix.lower()
        size = path.stat().st_size
        entry: Dict[str, Any] = {
            "relative_path": rel,
            "absolute_path": str(path.resolve()),
            "extension": ext,
            "size_bytes": size,
            "sha256": sha256_file(path) if size <= 100 * 1024 * 1024 else "skipped_over_100mb",
        }
        if rel == "case.json":
            try:
                case_obj = json.loads(path.read_text(encoding="utf-8", errors="replace"))
                if isinstance(case_obj, dict):
                    case_info = extract_contract_info(case_obj)
                    entry["role"] = "case_metadata"
            except Exception as exc:
                case_info = {"error": f"case_json_parse_failed: {exc}"}
        elif rel == "task.md":
            task_md_text = path.read_text(encoding="utf-8", errors="replace")
            entry["role"] = "task_instructions"
            entry["summary"] = inspect_text_file(path)
        elif ext in {".csv", ".tsv"}:
            entry["role"] = "tabular_data"
            entry["summary"] = inspect_csv(path)
        elif ext in {".xlsx", ".xlsm"}:
            entry["role"] = "spreadsheet_data"
            entry["summary"] = inspect_xlsx(path)
        elif ext == ".json":
            entry["role"] = "json_data"
            entry["summary"] = inspect_json(path)
        elif ext == ".pdf":
            entry["role"] = "pdf_document"
            entry["summary"] = inspect_pdf(path)
        elif ext == ".svg":
            entry["role"] = "editable_svg"
            entry["summary"] = inspect_svg(path)
        elif ext in {".txt", ".md", ".py", ".yaml", ".yml", ".tex"}:
            entry["role"] = "text_resource"
            entry["summary"] = inspect_text_file(path)
        elif ext in {".png", ".jpg", ".jpeg", ".tif", ".tiff"}:
            entry["role"] = "raster_image"
            try:
                from PIL import Image  # type: ignore

                with Image.open(path) as im:
                    entry["summary"] = {
                        "width_px": im.width,
                        "height_px": im.height,
                        "mode": im.mode,
                        "dpi": im.info.get("dpi"),
                    }
            except Exception:
                entry["summary"] = {"note": "PIL unavailable or unreadable"}
        else:
            entry["role"] = "other"
        files_meta.append(entry)

    return {
        "input_dir": str(input_dir.resolve()),
        "case_info": case_info,
        "task_md_preview": (task_md_text[:2000] if task_md_text else None),
        "file_count": len(files_meta),
        "files": files_meta,
        "environment": probe_environment(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect scientific figure case inputs and environment.")
    parser.add_argument("--input-dir", default="/input", help="Directory containing case.json, task.md, and source files")
    parser.add_argument("--out", default="/app/work/case_manifest.json", help="Output manifest JSON path")
    args = parser.parse_args()

    manifest = inspect_directory(Path(args.input_dir))
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")

    # Print concise summary for agent context efficiency
    ci = manifest.get("case_info", {})
    env = manifest.get("environment", {})
    print(f"[inspect_case] case_id={ci.get('case_id', 'unknown')} | files={manifest['file_count']} | out={out_path}")
    print(f"[inspect_case] latin_fonts={env.get('recommended_latin_fonts', [])[:4]} | cjk_fonts={env.get('recommended_cjk_fonts', [])[:4]}")
    for f in manifest["files"]:
        print(f"  - {f['relative_path']} ({f['role']}, {f['size_bytes']} B, sha256={f['sha256'][:12]}...)")
    if ci.get("output_contract"):
        print(f"[inspect_case] output_contract detected: {json.dumps(ci['output_contract'], ensure_ascii=False)[:400]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
