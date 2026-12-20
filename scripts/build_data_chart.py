#!/usr/bin/env python3
"""Step 2A: Spec-driven, source-bound scientific data chart builder.

Generates publication-ready multi-panel or single-panel scientific charts:
- Editable SVG (svg.fonttype='none' -> real <text> elements + semantic gid attributes)
- Vector PDF (pdf.fonttype=42 -> TrueType fonts embedded)
- High-DPI PNG (>=300 DPI)
- Bidirectional provenance_map.json (glyph <-> source file/sheet/row/column + SHA-256)
- Standalone reproduction script reproduce_<stem>.py

Zero hard dependency on pandas or seaborn; uses stdlib + numpy + matplotlib (+ optional openpyxl).
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import re
import textwrap
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

os.environ.setdefault("MPLBACKEND", "Agg")

import matplotlib
import matplotlib.pyplot as plt
import numpy as np
from matplotlib import font_manager


SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
DEFAULT_STYLES_PATH = SKILL_ROOT / "templates" / "journal_styles.json"

CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3000-\u303f\uff00-\uffef]")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def contains_cjk(obj: Any) -> bool:
    if isinstance(obj, str):
        return bool(CJK_RE.search(obj))
    if isinstance(obj, dict):
        return any(contains_cjk(v) for v in obj.values())
    if isinstance(obj, list):
        return any(contains_cjk(v) for v in obj)
    return False


def to_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        if math.isnan(float(val)) or math.isinf(float(val)):
            return None
        return float(val)
    s = str(val).strip()
    if not s or s.lower() in {"na", "nan", "null", "none", "-", "n/a", "nd"}:
        return None
    s = s.replace(",", "")
    try:
        v = float(s)
        if math.isnan(v) or math.isinf(v):
            return None
        return v
    except ValueError:
        return None


def slugify(text: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(text).strip())
    return s.strip("_") or "item"


def load_styles(styles_path: Path) -> Dict[str, Any]:
    if styles_path.exists():
        return json.loads(styles_path.read_text(encoding="utf-8"))
    raise FileNotFoundError(f"Style presets file not found: {styles_path}")


def resolve_font_stack(styles: Dict[str, Any], family_kind: str, need_cjk: bool) -> Tuple[List[str], Dict[str, Any]]:
    installed = {f.name for f in font_manager.fontManager.ttflist}
    chains = styles.get("font_fallback_chains", {})
    base_chain = chains.get("latin_serif" if family_kind == "serif" else "latin_sans", ["Arial", "DejaVu Sans"])
    cjk_chain = chains.get("cjk_sans", [])

    chosen_latin = [f for f in base_chain if f in installed]
    chosen_cjk = [f for f in cjk_chain if f in installed]
    if need_cjk and not chosen_cjk:
        for n in sorted(installed):
            low = n.lower()
            if any(k in low for k in ("cjk", "han", "hei", "song", "yahei", "pingfang", "wenquanyi", "noto sans sc")):
                chosen_cjk.append(n)
                if len(chosen_cjk) >= 4:
                    break

    if need_cjk:
        # Put installed CJK fonts first so mixed Chinese/Latin renders cleanly without tofu boxes
        stack = chosen_cjk + chosen_latin + ["DejaVu Sans"]
    else:
        stack = chosen_latin + chosen_cjk + ["DejaVu Sans"]

    dedup: List[str] = []
    for f in stack:
        if f not in dedup:
            dedup.append(f)

    font_report = {
        "cjk_text_detected": need_cjk,
        "installed_latin_matched": chosen_latin,
        "installed_cjk_matched": chosen_cjk,
        "active_font_stack": dedup,
        "cjk_font_warning": (need_cjk and len(chosen_cjk) == 0),
    }
    return dedup, font_report


def load_tabular_source(
    source_cfg: Dict[str, Any],
    base_dir: Path,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Load rows with explicit 1-based source row numbers for exact provenance."""
    if "inline_records" in source_cfg:
        recs = source_cfg["inline_records"]
        rows = []
        for idx, rec in enumerate(recs, start=1):
            r = dict(rec)
            r["__row_num__"] = rec.get("__row_num__", idx)
            rows.append(r)
        meta = {
            "source_type": "inline_bound_values",
            "source_file": source_cfg.get("source_file", "inline"),
            "source_ref": source_cfg.get("source_ref", "unspecified"),
            "sha256": None,
            "sheet": None,
            "total_rows": len(rows),
        }
        src_file = source_cfg.get("source_file")
        if src_file:
            p = Path(src_file)
            if not p.is_absolute():
                p = (base_dir / p).resolve()
            if p.exists():
                meta["source_file"] = str(p)
                meta["sha256"] = sha256_file(p)
        return rows, meta

    raw_path = source_cfg.get("file") or source_cfg.get("path")
    if not raw_path:
        raise ValueError("Data source must specify 'file' (or 'inline_records').")
    p = Path(raw_path)
    if not p.is_absolute():
        p = (base_dir / p).resolve()
    if not p.exists():
        raise FileNotFoundError(f"Source data file not found: {p}")

    ext = p.suffix.lower()
    file_hash = sha256_file(p)
    sheet_used: Optional[str] = None
    rows: List[Dict[str, Any]] = []

    if ext in {".csv", ".tsv"}:
        delim = source_cfg.get("delimiter") or ("\t" if ext == ".tsv" else None)
        text = p.read_text(encoding="utf-8-sig", errors="replace")
        lines = [ln for ln in text.splitlines() if ln.strip() != ""]
        if not lines:
            raise ValueError(f"CSV/TSV file is empty: {p}")
        if delim is None:
            try:
                delim = csv.Sniffer().sniff("\n".join(lines[:10]), delimiters=",\t;|").delimiter
            except csv.Error:
                delim = ","
        reader = csv.reader(lines, delimiter=delim)
        all_rows = list(reader)
        headers = [h.strip() for h in all_rows[0]]
        for r_idx, vals in enumerate(all_rows[1:], start=2):  # 1-based with header=1
            rec = {headers[i]: (vals[i].strip() if i < len(vals) else "") for i in range(len(headers))}
            rec["__row_num__"] = r_idx
            rows.append(rec)
    elif ext in {".xlsx", ".xlsm"}:
        import openpyxl  # type: ignore

        wb = openpyxl.load_workbook(p, data_only=True, read_only=True)
        sheet_used = source_cfg.get("sheet") or wb.sheetnames[0]
        if sheet_used not in wb.sheetnames:
            wb.close()
            raise ValueError(f"Sheet '{sheet_used}' not in {p.name}; available: {wb.sheetnames}")
        ws = wb[sheet_used]
        raw_all = list(ws.iter_rows(values_only=True))
        wb.close()
        header_row_idx = int(source_cfg.get("header_row", 1)) - 1
        headers = [str(c).strip() if c is not None else f"col_{i}" for i, c in enumerate(raw_all[header_row_idx])]
        for offset, vals in enumerate(raw_all[header_row_idx + 1 :], start=header_row_idx + 2):
            if not any(v is not None and str(v).strip() != "" for v in vals):
                continue
            rec = {headers[i]: (vals[i] if i < len(vals) else None) for i in range(len(headers))}
            rec["__row_num__"] = offset
            rows.append(rec)
    elif ext == ".json":
        obj = json.loads(p.read_text(encoding="utf-8", errors="replace"))
        if isinstance(obj, dict) and source_cfg.get("records_key"):
            obj = obj[source_cfg["records_key"]]
        if not isinstance(obj, list):
            raise ValueError(f"JSON data source must be a list of records (or provide 'records_key'): {p}")
        for idx, item in enumerate(obj, start=1):
            rec = dict(item)
            rec["__row_num__"] = idx
            rows.append(rec)
    else:
        raise ValueError(f"Unsupported tabular file extension '{ext}' for {p}")

    # Optional row filters: {"column": "val"} or {"column": ["v1", "v2"]}
    filters = source_cfg.get("filter") or {}
    if filters:
        filtered = []
        for r in rows:
            ok = True
            for col, expected in filters.items():
                if col not in r:
                    raise KeyError(f"Filter column '{col}' missing in {p.name}. Available: {[k for k in r if k != '__row_num__']}")
                val_str = str(r[col]).strip()
                if isinstance(expected, list):
                    if val_str not in {str(e).strip() for e in expected}:
                        ok = False
                        break
                else:
                    if val_str != str(expected).strip():
                        ok = False
                        break
            if ok:
                filtered.append(r)
        rows = filtered

    meta = {
        "source_type": ext.lstrip("."),
        "source_file": str(p),
        "sha256": file_hash,
        "sheet": sheet_used,
        "filters": filters,
        "total_rows": len(rows),
    }
    return rows, meta


def assert_columns(rows: List[Dict[str, Any]], cols: List[Optional[str]], context: str) -> None:
    if not rows:
        raise ValueError(f"No data rows available after loading/filtering for {context}.")
    avail = [k for k in rows[0].keys() if k != "__row_num__"]
    for c in cols:
        if c and c not in rows[0]:
            raise KeyError(f"Column '{c}' not found in {context}. Available columns: {avail}")


def aggregate_values(vals: List[float], mode: str) -> Tuple[float, Optional[float]]:
    arr = np.asarray(vals, dtype=float)
    n = len(arr)
    if n == 0:
        raise ValueError("Cannot aggregate empty numeric list.")
    if mode == "mean_sd":
        err = float(np.std(arr, ddof=1)) if n > 1 else 0.0
        return float(np.mean(arr)), err
    if mode == "mean_sem":
        err = float(np.std(arr, ddof=1) / math.sqrt(n)) if n > 1 else 0.0
        return float(np.mean(arr)), err
    if mode == "mean_ci95":
        err = float(1.96 * np.std(arr, ddof=1) / math.sqrt(n)) if n > 1 else 0.0
        return float(np.mean(arr)), err
    if mode == "median_iqr":
        med = float(np.median(arr))
        iqr = float(np.percentile(arr, 75) - np.percentile(arr, 25))
        return med, iqr / 2.0
    return float(np.mean(arr)), None


def format_tick_label(label: str, wrap_width: int = 16) -> str:
    s = str(label)
    if len(s) <= wrap_width or "\n" in s or "$" in s:
        return s
    return "\n".join(textwrap.wrap(s, width=wrap_width, break_long_words=False))


def set_errorbar_gid(eb: Any, base_gid: str) -> None:
    if eb.lines[0] is not None:
        eb.lines[0].set_gid(base_gid)
    for idx, cap in enumerate(eb.lines[1] or ()):
        if cap is not None:
            cap.set_gid(f"{base_gid}__cap-{idx}")
    for idx, col in enumerate(eb.lines[2] or ()):
        if col is not None:
            col.set_gid(f"{base_gid}__bar-{idx}")


def draw_significance_brackets(
    ax: plt.Axes,
    brackets: List[Dict[str, Any]],
    x_map: Dict[str, float],
    base_y: float,
    y_span: float,
    font_size: float,
    line_width: float,
    panel_gid: str,
) -> float:
    top_y = base_y
    step = max(y_span * 0.08, 1e-6)
    h = step * 0.35
    for idx, br in enumerate(brackets):
        x1_raw, x2_raw = br["x1"], br["x2"]
        x1 = float(x1_raw) if isinstance(x1_raw, (int, float)) else x_map.get(str(x1_raw), 0.0)
        x2 = float(x2_raw) if isinstance(x2_raw, (int, float)) else x_map.get(str(x2_raw), 1.0)
        y = float(br["y"]) if br.get("y") is not None else (base_y + (idx + 1) * step)
        label = str(br.get("label", "*"))
        line, = ax.plot([x1, x1, x2, x2], [y, y + h, y + h, y], color="#222222", lw=max(0.8, line_width * 0.75))
        line.set_gid(f"{panel_gid}__sig_bracket_{idx}")
        txt = ax.text(
            0.5 * (x1 + x2),
            y + h + step * 0.12,
            label,
            ha="center",
            va="bottom",
            fontsize=font_size,
            color="#111111",
        )
        txt.set_gid(f"{panel_gid}__sig_label_{idx}")
        top_y = max(top_y, y + h + step * 0.85)
    return top_y


def plot_panel(
    ax: plt.Axes,
    panel_spec: Dict[str, Any],
    preset: Dict[str, Any],
    palette: List[str],
    base_dir: Path,
    panel_index: int,
) -> Dict[str, Any]:
    panel_id = str(panel_spec.get("panel_label") or panel_spec.get("id") or chr(ord("A") + panel_index))
    panel_gid = f"panel-{slugify(panel_id)}"
    chart_type = str(panel_spec.get("type", "bar")).lower()
    rows, src_meta = load_tabular_source(panel_spec["data"], base_dir)

    glyph_records: List[Dict[str, Any]] = []
    series_legend_map: List[Dict[str, Any]] = []
    dropped_rows: List[Dict[str, Any]] = []
    x_lookup: Dict[str, float] = {}
    y_max_seen: Optional[float] = None
    y_min_seen: Optional[float] = None

    def track_y(val: float) -> None:
        nonlocal y_max_seen, y_min_seen
        y_max_seen = val if y_max_seen is None else max(y_max_seen, val)
        y_min_seen = val if y_min_seen is None else min(y_min_seen, val)

    colors_override = panel_spec.get("colors") or {}
    lw = float(preset["line_width"])
    ms = float(preset["marker_size"])
    err_lw = float(preset["error_linewidth"])
    capsize = float(preset["error_capsize"])
    ann_size = float(preset["annotation_size"])
    markers_cycle = ["o", "s", "^", "D", "v", "P", "X", "*"]

    if chart_type in {"bar", "grouped_bar", "stacked_bar", "horizontal_bar"}:
        x_col = panel_spec["x_col"]
        y_col = panel_spec["y_col"]
        err_col = panel_spec.get("error_col")
        group_col = panel_spec.get("group_col")
        agg_mode = str(panel_spec.get("aggregation", "none")).lower()
        assert_columns(rows, [x_col, y_col, err_col, group_col], f"panel {panel_id}")

        x_order = panel_spec.get("x_order") or []
        if not x_order:
            for r in rows:
                xv = str(r[x_col]).strip()
                if xv not in x_order:
                    x_order.append(xv)

        if group_col:
            groups = panel_spec.get("group_order") or []
            if not groups:
                for r in rows:
                    gv = str(r[group_col]).strip()
                    if gv not in groups:
                        groups.append(gv)
        else:
            groups = [panel_spec.get("series_label") or y_col]

        n_groups = len(groups)
        x_pos = np.arange(len(x_order), dtype=float)
        for i, xv in enumerate(x_order):
            x_lookup[xv] = float(x_pos[i])

        total_width = float(panel_spec.get("bar_group_width", 0.76))
        bar_w = total_width if chart_type == "stacked_bar" else (total_width / max(n_groups, 1))
        bottoms = np.zeros(len(x_order), dtype=float)

        rng = np.random.default_rng(42)
        for g_idx, g_name in enumerate(groups):
            color = colors_override.get(g_name, palette[g_idx % len(palette)])
            series_legend_map.append({"series": g_name, "color": color, "encoding": chart_type})
            heights: List[float] = []
            errors: List[Optional[float]] = []
            g_meta_per_x: List[Dict[str, Any]] = []

            for x_idx, xv in enumerate(x_order):
                matched = [
                    r for r in rows
                    if str(r[x_col]).strip() == xv and (not group_col or str(r[group_col]).strip() == g_name)
                ]
                valid_vals: List[float] = []
                valid_rows: List[int] = []
                explicit_errs: List[float] = []
                for r in matched:
                    yv = to_float(r.get(y_col))
                    if yv is None:
                        dropped_rows.append({"row": r["__row_num__"], "reason": f"non_numeric_{y_col}", "raw": r.get(y_col)})
                        continue
                    valid_vals.append(yv)
                    valid_rows.append(int(r["__row_num__"]))
                    if err_col:
                        ev = to_float(r.get(err_col))
                        if ev is not None:
                            explicit_errs.append(ev)

                if not valid_vals:
                    heights.append(0.0)
                    errors.append(None)
                    g_meta_per_x.append({"rows": [], "raw_values": [], "plotted_y": 0.0, "plotted_err": None, "n": 0})
                    continue

                if agg_mode != "none" and not err_col:
                    y_plot, e_plot = aggregate_values(valid_vals, agg_mode)
                else:
                    y_plot = valid_vals[0] if len(valid_vals) == 1 else float(np.mean(valid_vals))
                    e_plot = explicit_errs[0] if explicit_errs else None

                heights.append(y_plot)
                errors.append(e_plot)
                g_meta_per_x.append({
                    "rows": valid_rows,
                    "raw_values": valid_vals,
                    "plotted_y": y_plot,
                    "plotted_err": e_plot,
                    "n": len(valid_vals),
                })

            offsets = x_pos if chart_type == "stacked_bar" else (x_pos - total_width / 2.0 + (g_idx + 0.5) * bar_w)
            has_err = any(e is not None for e in errors)
            err_arr = [0.0 if e is None else e for e in errors] if has_err else None

            if chart_type == "horizontal_bar":
                bars = ax.barh(
                    offsets,
                    heights,
                    height=bar_w * 0.92,
                    color=color,
                    edgecolor="#222222",
                    linewidth=0.6,
                    label=g_name if group_col or panel_spec.get("show_legend") else None,
                )
                if has_err and err_arr is not None:
                    eb = ax.errorbar(
                        heights,
                        offsets,
                        xerr=err_arr,
                        fmt="none",
                        ecolor="#222222",
                        elinewidth=err_lw,
                        capsize=capsize,
                        zorder=4,
                    )
                    set_errorbar_gid(eb, f"{panel_gid}__series-{slugify(g_name)}__err")
            else:
                bars = ax.bar(
                    offsets,
                    heights,
                    width=bar_w * 0.92,
                    bottom=bottoms if chart_type == "stacked_bar" else None,
                    color=color,
                    edgecolor="#222222",
                    linewidth=0.6,
                    label=g_name if group_col or panel_spec.get("show_legend") else None,
                    zorder=3,
                )
                if has_err and err_arr is not None:
                    y_err_base = (bottoms + np.asarray(heights)) if chart_type == "stacked_bar" else np.asarray(heights)
                    eb = ax.errorbar(
                        offsets,
                        y_err_base,
                        yerr=err_arr,
                        fmt="none",
                        ecolor="#222222",
                        elinewidth=err_lw,
                        capsize=capsize,
                        zorder=4,
                    )
                    set_errorbar_gid(eb, f"{panel_gid}__series-{slugify(g_name)}__err")

            for x_idx, (bar_patch, gm) in enumerate(zip(bars, g_meta_per_x)):
                gid = f"{panel_gid}__series-{slugify(g_name)}__bar-{x_idx}"
                bar_patch.set_gid(gid)
                y_top = (bottoms[x_idx] if chart_type == "stacked_bar" else 0.0) + gm["plotted_y"] + (gm["plotted_err"] or 0.0)
                track_y(y_top)
                track_y(gm["plotted_y"])
                if panel_spec.get("show_points") and len(gm["raw_values"]) > 1 and chart_type != "horizontal_bar":
                    jitter = rng.uniform(-bar_w * 0.22, bar_w * 0.22, size=len(gm["raw_values"]))
                    pts = ax.scatter(
                        offsets[x_idx] + jitter,
                        gm["raw_values"],
                        s=max(10.0, ms * 3.2),
                        color="#111111",
                        alpha=0.72,
                        zorder=5,
                        edgecolors="#FFFFFF",
                        linewidths=0.4,
                    )
                    pts.set_gid(f"{gid}__replicates")
                    for rv in gm["raw_values"]:
                        track_y(rv)
                if panel_spec.get("show_values") and gm["n"] > 0 and chart_type != "horizontal_bar":
                    val_fmt = panel_spec.get("value_format", "{:.2g}")
                    lbl = ax.text(
                        offsets[x_idx],
                        y_top + (abs(y_top) * 0.02 + 1e-4),
                        val_fmt.format(gm["plotted_y"]),
                        ha="center",
                        va="bottom",
                        fontsize=max(6.0, ann_size - 0.5),
                        color="#222222",
                    )
                    lbl.set_gid(f"{gid}__val_label")

                glyph_records.append({
                    "glyph_id": gid,
                    "panel": panel_id,
                    "series": g_name,
                    "category": x_order[x_idx],
                    "source_rows": gm["rows"],
                    "source_columns": [c for c in (x_col, y_col, err_col, group_col) if c],
                    "raw_values": gm["raw_values"],
                    "aggregation": agg_mode if (agg_mode != "none" and not err_col) else "direct",
                    "plotted_value": gm["plotted_y"],
                    "plotted_error": gm["plotted_err"],
                    "sample_size_n": gm["n"],
                })

            if chart_type == "stacked_bar":
                bottoms = bottoms + np.asarray(heights, dtype=float)

        wrap_w = int(panel_spec.get("tick_wrap_width", 14))
        formatted_x = [format_tick_label(x, wrap_w) for x in x_order]
        if chart_type == "horizontal_bar":
            ax.set_yticks(x_pos)
            ax.set_yticklabels(formatted_x)
        else:
            ax.set_xticks(x_pos)
            rot = panel_spec.get("x_tick_rotation")
            if rot is None and (len(x_order) > 6 or any(len(str(x)) > 16 for x in x_order)):
                rot = 30
            ax.set_xticklabels(formatted_x, rotation=rot or 0, ha="right" if rot else "center")

    elif chart_type in {"line", "multi_line"}:
        x_col = panel_spec["x_col"]
        y_col = panel_spec["y_col"]
        err_col = panel_spec.get("error_col")
        group_col = panel_spec.get("group_col")
        agg_mode = str(panel_spec.get("aggregation", "none")).lower()
        assert_columns(rows, [x_col, y_col, err_col, group_col], f"panel {panel_id}")

        groups = panel_spec.get("group_order") or []
        if group_col:
            if not groups:
                for r in rows:
                    gv = str(r[group_col]).strip()
                    if gv not in groups:
                        groups.append(gv)
        else:
            groups = [panel_spec.get("series_label") or y_col]

        # Check if x is numeric or categorical
        x_nums = [to_float(r.get(x_col)) for r in rows]
        x_is_numeric = all(v is not None for v in x_nums) and len(x_nums) > 0
        cat_order: List[str] = []
        if not x_is_numeric:
            cat_order = panel_spec.get("x_order") or []
            if not cat_order:
                for r in rows:
                    sv = str(r[x_col]).strip()
                    if sv not in cat_order:
                        cat_order.append(sv)
            for idx, sv in enumerate(cat_order):
                x_lookup[sv] = float(idx)

        for g_idx, g_name in enumerate(groups):
            color = colors_override.get(g_name, palette[g_idx % len(palette)])
            marker = markers_cycle[g_idx % len(markers_cycle)]
            series_legend_map.append({"series": g_name, "color": color, "marker": marker, "encoding": "line"})

            matched = [r for r in rows if (not group_col or str(r[group_col]).strip() == g_name)]
            # Group by x value
            by_x: Dict[Any, List[Dict[str, Any]]] = {}
            for r in matched:
                xkey = to_float(r[x_col]) if x_is_numeric else str(r[x_col]).strip()
                if xkey is None:
                    dropped_rows.append({"row": r["__row_num__"], "reason": f"non_numeric_{x_col}", "raw": r.get(x_col)})
                    continue
                by_x.setdefault(xkey, []).append(r)

            ordered_keys = sorted(by_x.keys()) if x_is_numeric else [k for k in cat_order if k in by_x]
            xs_plot: List[float] = []
            ys_plot: List[float] = []
            errs_plot: List[Optional[float]] = []

            for pt_idx, xk in enumerate(ordered_keys):
                sub = by_x[xk]
                valid_vals: List[float] = []
                valid_rows: List[int] = []
                exp_errs: List[float] = []
                for r in sub:
                    yv = to_float(r.get(y_col))
                    if yv is None:
                        dropped_rows.append({"row": r["__row_num__"], "reason": f"non_numeric_{y_col}", "raw": r.get(y_col)})
                        continue
                    valid_vals.append(yv)
                    valid_rows.append(int(r["__row_num__"]))
                    if err_col:
                        ev = to_float(r.get(err_col))
                        if ev is not None:
                            exp_errs.append(ev)
                if not valid_vals:
                    continue
                if agg_mode != "none" and not err_col:
                    yp, ep = aggregate_values(valid_vals, agg_mode)
                else:
                    yp = valid_vals[0] if len(valid_vals) == 1 else float(np.mean(valid_vals))
                    ep = exp_errs[0] if exp_errs else None
                xp = float(xk) if x_is_numeric else x_lookup[str(xk)]
                xs_plot.append(xp)
                ys_plot.append(yp)
                errs_plot.append(ep)
                track_y(yp + (ep or 0.0))
                track_y(yp - (ep or 0.0))
                glyph_records.append({
                    "glyph_id": f"{panel_gid}__series-{slugify(g_name)}__pt-{pt_idx}",
                    "panel": panel_id,
                    "series": g_name,
                    "x_value": xk,
                    "source_rows": valid_rows,
                    "source_columns": [c for c in (x_col, y_col, err_col, group_col) if c],
                    "raw_values": valid_vals,
                    "aggregation": agg_mode if (agg_mode != "none" and not err_col) else "direct",
                    "plotted_x": xp,
                    "plotted_value": yp,
                    "plotted_error": ep,
                    "sample_size_n": len(valid_vals),
                })

            line_obj, = ax.plot(
                xs_plot,
                ys_plot,
                color=color,
                linewidth=lw,
                marker=marker if panel_spec.get("show_markers", True) else None,
                markersize=ms,
                label=g_name,
                zorder=3,
            )
            line_obj.set_gid(f"{panel_gid}__series-{slugify(g_name)}__line")

            has_err = any(e is not None for e in errs_plot)
            if has_err:
                e_arr = np.asarray([0.0 if e is None else e for e in errs_plot], dtype=float)
                y_arr = np.asarray(ys_plot, dtype=float)
                if panel_spec.get("shaded_error", False):
                    poly = ax.fill_between(xs_plot, y_arr - e_arr, y_arr + e_arr, color=color, alpha=0.18, zorder=2)
                    poly.set_gid(f"{panel_gid}__series-{slugify(g_name)}__ribbon")
                else:
                    eb = ax.errorbar(
                        xs_plot,
                        ys_plot,
                        yerr=e_arr,
                        fmt="none",
                        ecolor=color,
                        elinewidth=err_lw,
                        capsize=capsize,
                        zorder=4,
                    )
                    set_errorbar_gid(eb, f"{panel_gid}__series-{slugify(g_name)}__err")

        if not x_is_numeric:
            ax.set_xticks(np.arange(len(cat_order), dtype=float))
            ax.set_xticklabels([format_tick_label(c) for c in cat_order])

    elif chart_type in {"scatter", "volcano"}:
        x_col = panel_spec["x_col"]
        y_col = panel_spec["y_col"]
        group_col = panel_spec.get("group_col")
        size_col = panel_spec.get("size_col")
        label_col = panel_spec.get("label_col")
        highlight_labels = set(panel_spec.get("highlight_labels") or [])
        assert_columns(rows, [x_col, y_col, group_col, size_col, label_col], f"panel {panel_id}")

        groups = panel_spec.get("group_order") or []
        if group_col:
            if not groups:
                for r in rows:
                    gv = str(r[group_col]).strip()
                    if gv not in groups:
                        groups.append(gv)
        else:
            groups = [panel_spec.get("series_label") or "Data"]

        for g_idx, g_name in enumerate(groups):
            color = colors_override.get(g_name, palette[g_idx % len(palette)])
            marker = markers_cycle[g_idx % len(markers_cycle)]
            series_legend_map.append({"series": g_name, "color": color, "marker": marker, "encoding": "scatter"})
            xs, ys, ss = [], [], []
            matched = [r for r in rows if (not group_col or str(r[group_col]).strip() == g_name)]
            for idx, r in enumerate(matched):
                xv = to_float(r.get(x_col))
                yv = to_float(r.get(y_col))
                if xv is None or yv is None:
                    dropped_rows.append({"row": r["__row_num__"], "reason": "non_numeric_xy"})
                    continue
                sv = to_float(r.get(size_col)) if size_col else None
                xs.append(xv)
                ys.append(yv)
                ss.append((sv * 15.0 + 18.0) if sv is not None else max(18.0, ms * ms * 1.4))
                track_y(yv)
                gid = f"{panel_gid}__series-{slugify(g_name)}__pt-{idx}"
                glyph_records.append({
                    "glyph_id": gid,
                    "panel": panel_id,
                    "series": g_name,
                    "label": str(r[label_col]).strip() if label_col else None,
                    "source_rows": [int(r["__row_num__"])],
                    "source_columns": [c for c in (x_col, y_col, group_col, size_col, label_col) if c],
                    "raw_values": [yv],
                    "plotted_x": xv,
                    "plotted_value": yv,
                    "sample_size_n": 1,
                })
                if label_col:
                    lbl_txt = str(r[label_col]).strip()
                    if lbl_txt and (not highlight_labels or lbl_txt in highlight_labels):
                        ann = ax.annotate(
                            lbl_txt,
                            (xv, yv),
                            xytext=(4, 4),
                            textcoords="offset points",
                            fontsize=max(6.5, ann_size - 0.5),
                            color="#1A1A1A",
                        )
                        ann.set_gid(f"{gid}__label")
            sc = ax.scatter(
                xs,
                ys,
                s=ss,
                color=color,
                marker=marker,
                alpha=float(panel_spec.get("alpha", 0.82)),
                edgecolors="#FFFFFF",
                linewidths=0.4,
                label=g_name if group_col or panel_spec.get("show_legend") else None,
                zorder=3,
            )
            sc.set_gid(f"{panel_gid}__series-{slugify(g_name)}__scatter")

    elif chart_type in {"boxplot", "violin"}:
        x_col = panel_spec["x_col"]
        y_col = panel_spec["y_col"]
        assert_columns(rows, [x_col, y_col], f"panel {panel_id}")
        groups = panel_spec.get("x_order") or []
        if not groups:
            for r in rows:
                gv = str(r[x_col]).strip()
                if gv not in groups:
                    groups.append(gv)

        grouped_data: List[List[float]] = []
        rng = np.random.default_rng(42)
        for g_idx, g_name in enumerate(groups):
            x_lookup[g_name] = float(g_idx + 1)
            vals, rnums = [], []
            for r in rows:
                if str(r[x_col]).strip() == g_name:
                    yv = to_float(r.get(y_col))
                    if yv is None:
                        dropped_rows.append({"row": r["__row_num__"], "reason": f"non_numeric_{y_col}"})
                    else:
                        vals.append(yv)
                        rnums.append(int(r["__row_num__"]))
            grouped_data.append(vals)
            for v in vals:
                track_y(v)
            color = colors_override.get(g_name, palette[g_idx % len(palette)])
            series_legend_map.append({"series": g_name, "color": color, "encoding": chart_type})
            med = float(np.median(vals)) if vals else 0.0
            q1 = float(np.percentile(vals, 25)) if vals else 0.0
            q3 = float(np.percentile(vals, 75)) if vals else 0.0
            glyph_records.append({
                "glyph_id": f"{panel_gid}__group-{slugify(g_name)}__dist",
                "panel": panel_id,
                "series": g_name,
                "source_rows": rnums,
                "source_columns": [x_col, y_col],
                "raw_values": vals,
                "aggregation": "median_iqr",
                "plotted_value": med,
                "plotted_q1": q1,
                "plotted_q3": q3,
                "sample_size_n": len(vals),
            })

        positions = np.arange(1, len(groups) + 1, dtype=float)
        if chart_type == "boxplot":
            bp = ax.boxplot(
                grouped_data,
                positions=positions,
                widths=0.55,
                patch_artist=True,
                showfliers=not bool(panel_spec.get("show_points", True)),
                medianprops={"color": "#111111", "linewidth": 1.4},
                whiskerprops={"color": "#333333", "linewidth": 1.0},
                capprops={"color": "#333333", "linewidth": 1.0},
            )
            for g_idx, box in enumerate(bp["boxes"]):
                color = colors_override.get(groups[g_idx], palette[g_idx % len(palette)])
                box.set_facecolor(color)
                box.set_alpha(0.72)
                box.set_edgecolor("#222222")
                box.set_gid(f"{panel_gid}__group-{slugify(groups[g_idx])}__dist")
        else:
            vp = ax.violinplot(grouped_data, positions=positions, showmedians=True, widths=0.65)
            for g_idx, body in enumerate(vp["bodies"]):
                color = colors_override.get(groups[g_idx], palette[g_idx % len(palette)])
                body.set_facecolor(color)
                body.set_alpha(0.68)
                body.set_edgecolor("#222222")
                body.set_gid(f"{panel_gid}__group-{slugify(groups[g_idx])}__dist")

        if panel_spec.get("show_points", True):
            for g_idx, vals in enumerate(grouped_data):
                jitter = rng.uniform(-0.14, 0.14, size=len(vals))
                sc = ax.scatter(
                    positions[g_idx] + jitter,
                    vals,
                    s=max(12.0, ms * 3.5),
                    color="#111111",
                    alpha=0.65,
                    edgecolors="#FFFFFF",
                    linewidths=0.4,
                    zorder=5,
                )
                sc.set_gid(f"{panel_gid}__group-{slugify(groups[g_idx])}__points")

        ax.set_xticks(positions)
        ax.set_xticklabels([format_tick_label(g) for g in groups])

    elif chart_type == "heatmap":
        x_col = panel_spec["x_col"]
        y_col = panel_spec["y_col"]
        v_col = panel_spec["value_col"]
        assert_columns(rows, [x_col, y_col, v_col], f"panel {panel_id}")
        x_order = panel_spec.get("x_order") or []
        y_order = panel_spec.get("y_order") or []
        for r in rows:
            xv, yv = str(r[x_col]).strip(), str(r[y_col]).strip()
            if xv not in x_order:
                x_order.append(xv)
            if yv not in y_order:
                y_order.append(yv)

        mat = np.full((len(y_order), len(x_order)), np.nan, dtype=float)
        cell_rows: Dict[Tuple[int, int], List[int]] = {}
        for r in rows:
            xv, yv = str(r[x_col]).strip(), str(r[y_col]).strip()
            vv = to_float(r.get(v_col))
            if vv is None:
                dropped_rows.append({"row": r["__row_num__"], "reason": f"non_numeric_{v_col}"})
                continue
            xi, yi = x_order.index(xv), y_order.index(yv)
            mat[yi, xi] = vv
            cell_rows.setdefault((yi, xi), []).append(int(r["__row_num__"]))

        cmap_name = panel_spec.get("cmap", "viridis")
        im = ax.imshow(
            mat,
            cmap=cmap_name,
            aspect=panel_spec.get("aspect", "auto"),
            vmin=panel_spec.get("vmin"),
            vmax=panel_spec.get("vmax"),
        )
        im.set_gid(f"{panel_gid}__heatmap_grid")
        cbar = plt.colorbar(im, ax=ax, fraction=0.046, pad=0.04)
        if panel_spec.get("colorbar_label"):
            cbar.set_label(panel_spec["colorbar_label"], fontsize=preset["axis_label_size"])
        cbar.ax.tick_params(labelsize=preset["tick_label_size"])

        ax.set_xticks(np.arange(len(x_order)))
        ax.set_xticklabels([format_tick_label(x) for x in x_order], rotation=panel_spec.get("x_tick_rotation", 25), ha="right")
        ax.set_yticks(np.arange(len(y_order)))
        ax.set_yticklabels([format_tick_label(y) for y in y_order])

        show_vals = panel_spec.get("annotate_cells", len(x_order) * len(y_order) <= 64)
        val_fmt = panel_spec.get("value_format", "{:.2f}")
        for yi, y_lbl in enumerate(y_order):
            for xi, x_lbl in enumerate(x_order):
                val = mat[yi, xi]
                gid = f"{panel_gid}__cell-{yi}-{xi}"
                if np.isfinite(val):
                    if show_vals:
                        rgba = im.cmap(im.norm(val))
                        lum = 0.299 * rgba[0] + 0.587 * rgba[1] + 0.114 * rgba[2]
                        tcol = "#FFFFFF" if lum < 0.52 else "#111111"
                        txt = ax.text(xi, yi, val_fmt.format(val), ha="center", va="center", fontsize=max(6.0, ann_size - 0.5), color=tcol, fontweight="medium")
                        txt.set_gid(gid)
                    glyph_records.append({
                        "glyph_id": gid,
                        "panel": panel_id,
                        "x_category": x_lbl,
                        "y_category": y_lbl,
                        "source_rows": cell_rows.get((yi, xi), []),
                        "source_columns": [x_col, y_col, v_col],
                        "raw_values": [float(val)],
                        "plotted_value": float(val),
                        "sample_size_n": len(cell_rows.get((yi, xi), [])),
                    })
    else:
        raise ValueError(f"Unsupported chart type '{chart_type}' in panel {panel_id}")

    # Reference lines (e.g., threshold p=0.05, fold-change=1, baseline=0)
    for r_idx, ref in enumerate(panel_spec.get("reference_lines") or []):
        orient = ref.get("orientation", "h")
        val = float(ref["value"])
        rcolor = ref.get("color", "#666666")
        rstyle = ref.get("linestyle", "--")
        if orient == "h":
            ln = ax.axhline(val, color=rcolor, linestyle=rstyle, linewidth=0.9, alpha=0.8, zorder=2)
        else:
            ln = ax.axvline(val, color=rcolor, linestyle=rstyle, linewidth=0.9, alpha=0.8, zorder=2)
        ln.set_gid(f"{panel_gid}__refline-{r_idx}")
        if ref.get("label"):
            ax.text(
                0.98 if orient == "h" else val,
                val if orient == "h" else 0.96,
                str(ref["label"]),
                transform=ax.get_yaxis_transform() if orient == "h" else ax.get_xaxis_transform(),
                ha="right" if orient == "h" else "left",
                va="bottom" if orient == "h" else "top",
                fontsize=max(6.5, ann_size - 0.5),
                color=rcolor,
            )

    # Scales & limits
    if panel_spec.get("xscale"):
        ax.set_xscale(panel_spec["xscale"])
    if panel_spec.get("yscale"):
        ax.set_yscale(panel_spec["yscale"])

    # Significance brackets
    brackets = panel_spec.get("significance_brackets") or []
    if brackets and y_max_seen is not None:
        span = max(abs(y_max_seen - (y_min_seen or 0.0)), abs(y_max_seen) * 0.2, 1.0)
        top_y = draw_significance_brackets(
            ax=ax,
            brackets=brackets,
            x_map=x_lookup,
            base_y=y_max_seen,
            y_span=span,
            font_size=ann_size,
            line_width=lw,
            panel_gid=panel_gid,
        )
        if not panel_spec.get("ylim"):
            cur_lo, cur_hi = ax.get_ylim()
            ax.set_ylim(cur_lo, max(cur_hi, top_y + span * 0.06))
    elif panel_spec.get("show_values") and not panel_spec.get("ylim") and chart_type != "heatmap":
        cur_lo, cur_hi = ax.get_ylim()
        ax.set_ylim(cur_lo, cur_hi + (cur_hi - cur_lo) * 0.12)

    if panel_spec.get("xlim"):
        ax.set_xlim(panel_spec["xlim"])
    if panel_spec.get("ylim"):
        ax.set_ylim(panel_spec["ylim"])

    # Labels & titles
    if panel_spec.get("title"):
        t = ax.set_title(panel_spec["title"], fontsize=preset["title_size"], pad=8, fontweight="semibold")
        t.set_gid(f"{panel_gid}__title")
    if panel_spec.get("xlabel"):
        xl = ax.set_xlabel(panel_spec["xlabel"], fontsize=preset["axis_label_size"], labelpad=5)
        xl.set_gid(f"{panel_gid}__xlabel")
    if panel_spec.get("ylabel"):
        yl = ax.set_ylabel(panel_spec["ylabel"], fontsize=preset["axis_label_size"], labelpad=5)
        yl.set_gid(f"{panel_gid}__ylabel")

    # Styling
    ax.tick_params(
        labelsize=preset["tick_label_size"],
        width=preset["tick_width"],
        length=preset["tick_length"],
        direction=preset["tick_direction"],
    )
    for sp_name, spine in ax.spines.items():
        spine.set_linewidth(preset["spine_width"])
        if preset.get("despine_top_right", True) and chart_type != "heatmap" and sp_name in {"top", "right"}:
            spine.set_visible(False)

    if preset.get("grid_y", False) and chart_type not in {"heatmap", "horizontal_bar"}:
        ax.yaxis.grid(True, alpha=preset.get("grid_alpha", 0.25), linestyle=preset.get("grid_linestyle", "--"), zorder=0)
        ax.set_axisbelow(True)
    elif preset.get("grid_y", False) and chart_type == "horizontal_bar":
        ax.xaxis.grid(True, alpha=preset.get("grid_alpha", 0.25), linestyle=preset.get("grid_linestyle", "--"), zorder=0)
        ax.set_axisbelow(True)

    # Legend
    handles, labels = ax.get_legend_handles_labels()
    show_legend = panel_spec.get("show_legend")
    if handles and (show_legend is True or (show_legend is None and len(labels) > 1)):
        leg = ax.legend(
            loc=panel_spec.get("legend_loc", "best"),
            frameon=bool(panel_spec.get("legend_frame", False)),
            fontsize=preset["legend_size"],
            title=panel_spec.get("legend_title"),
            title_fontsize=preset["legend_size"],
            ncol=int(panel_spec.get("legend_ncol", 1)),
        )
        leg.set_gid(f"{panel_gid}__legend")

    # Panel letter (A, B, C...) when multi-panel or explicitly requested
    if panel_spec.get("show_panel_label", False):
        pl = ax.text(
            -0.14,
            1.08,
            panel_id,
            transform=ax.transAxes,
            fontsize=preset["panel_label_size"],
            fontweight="bold",
            va="top",
            ha="left",
            color="#111111",
        )
        pl.set_gid(f"{panel_gid}__panel_label")

    # In-panel note (e.g., n = 6 per group)
    if panel_spec.get("note"):
        nt = ax.text(
            0.02,
            0.96,
            str(panel_spec["note"]),
            transform=ax.transAxes,
            fontsize=max(6.5, ann_size - 0.5),
            va="top",
            ha="left",
            color="#333333",
        )
        nt.set_gid(f"{panel_gid}__note")

    return {
        "panel_id": panel_id,
        "panel_gid": panel_gid,
        "chart_type": chart_type,
        "title": panel_spec.get("title"),
        "xlabel": panel_spec.get("xlabel"),
        "ylabel": panel_spec.get("ylabel"),
        "error_bar_definition": panel_spec.get("error_bar_definition"),
        "sample_size_note": panel_spec.get("sample_size_note"),
        "source": src_meta,
        "series_legend_map": series_legend_map,
        "glyph_count": len(glyph_records),
        "dropped_rows_count": len(dropped_rows),
        "dropped_rows": dropped_rows[:50],
        "glyphs": glyph_records,
    }


def write_reproduction_script(out_dir: Path, stem: str, spec_out: Path) -> Path:
    repro_path = out_dir / f"reproduce_{stem}.py"
    code = f'''#!/usr/bin/env python3
"""Reproducible chart generation script for {stem}.

Run:
    python {repro_path.name} --spec {spec_out.name} --out-dir .
"""
import argparse
import subprocess
import sys
from pathlib import Path

SKILL_BUILDER = Path("{str((SCRIPT_DIR / "build_data_chart.py").resolve()).replace(chr(92), "/")}")

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--spec", default="{spec_out.name}")
    parser.add_argument("--out-dir", default=".")
    args = parser.parse_args()
    cmd = [sys.executable, str(SKILL_BUILDER), "--spec", args.spec, "--out-dir", args.out_dir]
    return subprocess.call(cmd)

if __name__ == "__main__":
    raise SystemExit(main())
'''
    repro_path.write_text(code, encoding="utf-8")
    return repro_path


def build_figure(spec_path: Path, out_dir: Path, styles_path: Path) -> Dict[str, Any]:
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    styles = load_styles(styles_path)

    preset_name = spec.get("style_preset", "okabe_ito_default")
    if preset_name not in styles["presets"]:
        raise ValueError(f"Unknown style_preset '{preset_name}'. Available: {list(styles['presets'].keys())}")
    preset = dict(styles["presets"][preset_name])
    if spec.get("style_overrides"):
        preset.update(spec["style_overrides"])

    palette_name = spec.get("palette") or preset.get("palette", "okabe_ito")
    if isinstance(palette_name, list):
        palette = palette_name
    else:
        palette = styles["palettes"].get(palette_name, styles["palettes"]["okabe_ito"])

    need_cjk = contains_cjk(spec)
    font_stack, font_report = resolve_font_stack(styles, preset.get("font_family", "sans-serif"), need_cjk)

    # Configure Matplotlib for true editability and deterministic output
    plt.rcParams.update({
        "font.family": preset.get("font_family", "sans-serif"),
        "font.sans-serif": font_stack,
        "font.serif": font_stack,
        "axes.unicode_minus": False,
        "svg.fonttype": "none",
        "svg.hashsalt": "scientific-figure-skill-v1",
        "pdf.fonttype": 42,
        "ps.fonttype": 42,
        "figure.facecolor": preset.get("background", "#FFFFFF"),
        "axes.facecolor": preset.get("background", "#FFFFFF"),
    })

    panels = spec.get("panels")
    if not panels:
        # Allow single-panel top-level shorthand
        panels = [spec]
    multi = len(panels) > 1
    layout = spec.get("layout") or {"rows": 1, "cols": len(panels)}
    nrows = int(layout.get("rows", 1))
    ncols = int(layout.get("cols", len(panels)))

    figsize = spec.get("figsize_in")
    if not figsize:
        base_w, base_h = preset["default_figsize_in"]
        figsize = [round(base_w * max(1, ncols * 0.78), 2), round(base_h * max(1, nrows * 0.92), 2)]

    dpi = int(spec.get("dpi") or preset.get("dpi", 300))
    transparent = bool(spec.get("transparent_background", False))
    stem = slugify(spec.get("output_stem") or "figure")

    gridspec_kw: Dict[str, Any] = {}
    if layout.get("width_ratios"):
        gridspec_kw["width_ratios"] = layout["width_ratios"]
    if layout.get("height_ratios"):
        gridspec_kw["height_ratios"] = layout["height_ratios"]

    fig, axes = plt.subplots(
        nrows=nrows,
        ncols=ncols,
        figsize=(float(figsize[0]), float(figsize[1])),
        gridspec_kw=gridspec_kw or None,
        squeeze=False,
    )
    flat_axes = [ax for row in axes for ax in row]

    base_dir = spec_path.resolve().parent
    panels_provenance: List[Dict[str, Any]] = []
    for idx, p_spec in enumerate(panels):
        p_copy = dict(p_spec)
        if multi and "show_panel_label" not in p_copy:
            p_copy["show_panel_label"] = True
        p_prov = plot_panel(flat_axes[idx], p_copy, preset, palette, base_dir, idx)
        panels_provenance.append(p_prov)

    for extra_ax in flat_axes[len(panels):]:
        extra_ax.axis("off")

    if spec.get("suptitle"):
        st = fig.suptitle(spec["suptitle"], fontsize=preset["title_size"] + 1.5, fontweight="bold", y=0.98)
        st.set_gid("figure__suptitle")

    footer_parts: List[str] = []
    if spec.get("error_bar_definition"):
        footer_parts.append(str(spec["error_bar_definition"]))
    if spec.get("sample_size_note"):
        footer_parts.append(str(spec["sample_size_note"]))
    if spec.get("source_caption"):
        footer_parts.append(str(spec["source_caption"]))
    footer_text = " | ".join(footer_parts)

    top_margin = 0.90 if spec.get("suptitle") else 0.96
    bot_margin = 0.11 if footer_text else 0.04
    fig.tight_layout(rect=[0.02, bot_margin, 0.98, top_margin], w_pad=float(layout.get("w_pad", 2.0)), h_pad=float(layout.get("h_pad", 2.0)))

    if footer_text:
        ft = fig.text(
            0.02,
            0.015,
            footer_text,
            fontsize=max(6.5, preset["annotation_size"] - 0.5),
            color="#444444",
            ha="left",
            va="bottom",
        )
        ft.set_gid("figure__footnote")

    out_dir.mkdir(parents=True, exist_ok=True)
    svg_path = out_dir / f"{stem}.svg"
    pdf_path = out_dir / f"{stem}.pdf"
    png_path = out_dir / f"{stem}.png"

    save_kw = {"bbox_inches": "tight", "pad_inches": 0.12, "transparent": transparent}
    fig.savefig(svg_path, format="svg", **save_kw)
    fig.savefig(pdf_path, format="pdf", **save_kw)
    fig.savefig(png_path, format="png", dpi=dpi, **save_kw)
    plt.close(fig)

    # Save exact spec copy alongside outputs with resolved absolute data paths for portability
    import copy

    resolved_spec = copy.deepcopy(spec)
    res_panels = resolved_spec.get("panels") or ([resolved_spec] if "data" in resolved_spec else [])
    for rp in res_panels:
        d = rp.get("data")
        if isinstance(d, dict):
            for key in ("file", "path", "source_file"):
                if d.get(key):
                    dp = Path(d[key])
                    if not dp.is_absolute():
                        cand = (base_dir / dp).resolve()
                        if cand.exists():
                            d[key] = str(cand)
    spec_out = out_dir / f"{stem}_spec.json"
    spec_out.write_text(json.dumps(resolved_spec, indent=2, ensure_ascii=False), encoding="utf-8")
    repro_path = write_reproduction_script(out_dir, stem, spec_out)

    # Build bidirectional index (source_row -> glyph_ids)
    source_to_glyphs: Dict[str, List[str]] = {}
    for pp in panels_provenance:
        sfile = pp["source"].get("source_file", "inline")
        sheet = pp["source"].get("sheet") or ""
        for g in pp["glyphs"]:
            for rnum in g.get("source_rows", []):
                key = f"{sfile}::{sheet}::row_{rnum}"
                source_to_glyphs.setdefault(key, []).append(g["glyph_id"])

    provenance = {
        "schema_version": "1.0.0",
        "figure_kind": "data_chart",
        "output_stem": stem,
        "style_preset": preset_name,
        "palette": palette_name if isinstance(palette_name, str) else "custom",
        "figsize_in": figsize,
        "dpi": dpi,
        "transparent_background": transparent,
        "matplotlib_version": matplotlib.__version__,
        "font_report": font_report,
        "scientific_entities": spec.get("scientific_entities") or [],
        "required_text_tokens": spec.get("required_text_tokens") or [],
        "exports": {
            "svg": {"path": str(svg_path.resolve()), "sha256": sha256_file(svg_path), "size_bytes": svg_path.stat().st_size},
            "pdf": {"path": str(pdf_path.resolve()), "sha256": sha256_file(pdf_path), "size_bytes": pdf_path.stat().st_size},
            "png": {"path": str(png_path.resolve()), "sha256": sha256_file(png_path), "size_bytes": png_path.stat().st_size},
        },
        "spec_path": str(spec_out.resolve()),
        "reproduction_script": str(repro_path.resolve()),
        "panels": panels_provenance,
        "source_to_glyphs_index": source_to_glyphs,
    }
    prov_path = out_dir / "provenance_map.json"
    prov_path.write_text(json.dumps(provenance, indent=2, ensure_ascii=False), encoding="utf-8")
    return provenance


def main() -> int:
    parser = argparse.ArgumentParser(description="Build source-bound scientific data chart (SVG/PDF/PNG + provenance).")
    parser.add_argument("--spec", required=True, help="Path to declarative chart_spec.json")
    parser.add_argument("--out-dir", default="/app/output", help="Output directory for figure artifacts")
    parser.add_argument("--styles", default=str(DEFAULT_STYLES_PATH), help="Path to journal_styles.json")
    args = parser.parse_args()

    prov = build_figure(Path(args.spec), Path(args.out_dir), Path(args.styles))
    total_glyphs = sum(p["glyph_count"] for p in prov["panels"])
    dropped = sum(p["dropped_rows_count"] for p in prov["panels"])
    print(f"[build_data_chart] Built {prov['output_stem']} (preset={prov['style_preset']}, panels={len(prov['panels'])}, glyphs={total_glyphs}, dropped_rows={dropped})")
    print(f"  SVG: {prov['exports']['svg']['path']}")
    print(f"  PDF: {prov['exports']['pdf']['path']}")
    print(f"  PNG: {prov['exports']['png']['path']} (dpi={prov['dpi']})")
    if prov["font_report"].get("cjk_font_warning"):
        print("  [WARNING] CJK text detected but no CJK font found in Matplotlib font cache!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
