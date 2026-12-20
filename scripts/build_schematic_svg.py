#!/usr/bin/env python3
"""Step 2B: Layered, source-bound editable SVG schematic composer for biological/scientific diagrams.

Generates:
- Clean layered editable SVG (<g id="layer-..."> + real <text>/<tspan> + data-source-ref provenance)
- Vector PDF and high-DPI PNG previews via multi-backend cascade
  (rsvg-convert -> inkscape -> cairosvg -> libreoffice -> spec-equivalent Matplotlib fallback)
- provenance_map.json mapping every SVG entity/edge/compartment back to primary biological sources
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import math
import os
import re
import shutil
import subprocess
import textwrap
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

os.environ.setdefault("MPLBACKEND", "Agg")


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


def slugify(text: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(text).strip())
    return s.strip("_") or "item"


def contains_cjk(obj: Any) -> bool:
    if isinstance(obj, str):
        return bool(CJK_RE.search(obj))
    if isinstance(obj, dict):
        return any(contains_cjk(v) for v in obj.values())
    if isinstance(obj, list):
        return any(contains_cjk(v) for v in obj)
    return False


def xml_escape(s: str) -> str:
    return html.escape(str(s), quote=True)


def wrap_node_text(text: str, box_w: float, font_size: float, has_cjk: bool) -> List[str]:
    if "\n" in text:
        return text.split("\n")
    char_w = font_size * (0.95 if has_cjk else 0.56)
    max_chars = max(6, int((box_w - 16) / max(char_w, 4.0)))
    if len(text) <= max_chars:
        return [text]
    if has_cjk:
        return [text[i : i + max_chars] for i in range(0, len(text), max_chars)]
    return textwrap.wrap(text, width=max_chars, break_long_words=False) or [text]


def node_anchor_point(
    src: Dict[str, float],
    dst: Dict[str, float],
) -> Tuple[float, float]:
    """Compute clean border intersection point on src box towards dst center."""
    sx, sy = src["cx"], src["cy"]
    dx, dy = dst["cx"] - sx, dst["cy"] - sy
    if abs(dx) < 1e-6 and abs(dy) < 1e-6:
        return sx, sy
    hw, hh = src["w"] / 2.0, src["h"] / 2.0
    shape = src.get("shape", "rounded_rect")
    if shape == "ellipse":
        denom = math.hypot(dx / max(hw, 1.0), dy / max(hh, 1.0))
        return sx + dx / denom, sy + dy / denom
    tx = (hw / abs(dx)) if abs(dx) > 1e-6 else float("inf")
    ty = (hh / abs(dy)) if abs(dy) > 1e-6 else float("inf")
    t = min(tx, ty)
    return sx + dx * t, sy + dy * t


def get_entity_colors(kind: str, bio_pal: Dict[str, str]) -> Tuple[str, str]:
    mapping = {
        "protein": (bio_pal["protein_fill"], bio_pal["protein_stroke"]),
        "receptor": (bio_pal["protein_fill"], bio_pal["protein_stroke"]),
        "gene": (bio_pal["gene_fill"], bio_pal["gene_stroke"]),
        "mrna": (bio_pal["gene_fill"], bio_pal["gene_stroke"]),
        "metabolite": (bio_pal["metabolite_fill"], bio_pal["metabolite_stroke"]),
        "compound": (bio_pal["metabolite_fill"], bio_pal["metabolite_stroke"]),
        "complex": (bio_pal["complex_fill"], bio_pal["complex_stroke"]),
        "process": (bio_pal["process_fill"], bio_pal["process_stroke"]),
        "pathway": (bio_pal["process_fill"], bio_pal["process_stroke"]),
    }
    return mapping.get(kind.lower(), (bio_pal["protein_fill"], bio_pal["protein_stroke"]))


def get_edge_style(kind: str, bio_pal: Dict[str, str]) -> Tuple[str, str, str]:
    k = kind.lower()
    if k in {"inhibition", "repress", "block"}:
        return bio_pal["inhibition_stroke"], "none", "blunt-inhibition"
    if k in {"transport", "translocation", "secretion", "flux"}:
        return bio_pal["transport_stroke"], "6,4", "arrow-transport"
    if k in {"binding", "association", "complex_formation"}:
        return bio_pal["association_stroke"], "none", ""
    if k in {"indirect", "hypothesized", "dashed_activation"}:
        return bio_pal["activation_stroke"], "5,4", "arrow-activation"
    return bio_pal["activation_stroke"], "none", "arrow-activation"


def choose_font_family(need_cjk: bool) -> str:
    if need_cjk:
        return "'Noto Sans CJK SC', 'Noto Sans SC', 'Source Han Sans SC', 'WenQuanYi Micro Hei', 'Microsoft YaHei', Arial, sans-serif"
    return "Arial, Helvetica, 'Liberation Sans', 'DejaVu Sans', sans-serif"


def build_svg_string(spec: Dict[str, Any], bio_pal: Dict[str, str]) -> Tuple[str, Dict[str, Any]]:
    width = float(spec.get("width", 1100))
    height = float(spec.get("height", 680))
    bg = spec.get("background", "#FFFFFF")
    need_cjk = contains_cjk(spec)
    font_family = spec.get("font_family") or choose_font_family(need_cjk)

    compartments = spec.get("compartments") or []
    entities = spec.get("entities") or []
    interactions = spec.get("interactions") or []
    annotations = spec.get("annotations") or []

    # Build node geometry lookup
    node_geo: Dict[str, Dict[str, Any]] = {}
    for ent in entities:
        eid = str(ent["id"])
        w = float(ent.get("w", 140))
        h = float(ent.get("h", 48))
        if "cx" in ent and "cy" in ent:
            cx, cy = float(ent["cx"]), float(ent["cy"])
            x, y = cx - w / 2.0, cy - h / 2.0
        else:
            x, y = float(ent.get("x", 100)), float(ent.get("y", 100))
            cx, cy = x + w / 2.0, y + h / 2.0
        node_geo[eid] = {
            "id": eid,
            "x": x,
            "y": y,
            "w": w,
            "h": h,
            "cx": cx,
            "cy": cy,
            "shape": ent.get("shape", "rounded_rect"),
        }

    lines: List[str] = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width:g}" height="{height:g}" viewBox="0 0 {width:g} {height:g}">',
        f"  <title>{xml_escape(spec.get('title', 'Scientific Schematic'))}</title>",
        f"  <desc>{xml_escape(spec.get('description', 'Source-bound layered editable scientific schematic'))}</desc>",
        "  <defs>",
        f'    <marker id="arrow-activation" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">',
        f'      <path d="M 0 1 L 10 5 L 0 9 z" fill="{bio_pal["activation_stroke"]}" />',
        "    </marker>",
        f'    <marker id="arrow-transport" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">',
        f'      <path d="M 0 1 L 10 5 L 0 9 z" fill="{bio_pal["transport_stroke"]}" />',
        "    </marker>",
        f'    <marker id="blunt-inhibition" viewBox="0 0 10 10" refX="5" refY="5" markerWidth="7" markerHeight="7" orient="auto">',
        f'      <line x1="5" y1="0.5" x2="5" y2="9.5" stroke="{bio_pal["inhibition_stroke"]}" stroke-width="2.4" />',
        "    </marker>",
        "  </defs>",
        "",
        '  <g id="layer-background">',
        f'    <rect x="0" y="0" width="{width:g}" height="{height:g}" fill="{bg}" />',
        "  </g>",
    ]

    # Title layer
    lines.append('  <g id="layer-title">')
    if spec.get("title"):
        lines.append(
            f'    <text id="schematic-title" x="{width / 2.0:g}" y="32" text-anchor="middle" '
            f'font-family="{xml_escape(font_family)}" font-size="18" font-weight="bold" fill="{bio_pal["text_primary"]}">'
            f"{xml_escape(spec['title'])}</text>"
        )
    if spec.get("subtitle"):
        lines.append(
            f'    <text id="schematic-subtitle" x="{width / 2.0:g}" y="52" text-anchor="middle" '
            f'font-family="{xml_escape(font_family)}" font-size="12" fill="{bio_pal["text_secondary"]}">'
            f"{xml_escape(spec['subtitle'])}</text>"
        )
    lines.append("  </g>")

    # Compartments layer
    comp_prov: List[Dict[str, Any]] = []
    lines.append('  <g id="layer-compartments">')
    for idx, comp in enumerate(compartments):
        cid = f"comp-{slugify(comp.get('id') or idx)}"
        x, y, w, h = float(comp["x"]), float(comp["y"]), float(comp["w"]), float(comp["h"])
        fill = comp.get("fill") or (bio_pal["membrane_fill"] if comp.get("kind") == "membrane" else bio_pal["compartment_fill"])
        stroke = comp.get("stroke") or (bio_pal["membrane_stroke"] if comp.get("kind") == "membrane" else bio_pal["compartment_stroke"])
        dash = ' stroke-dasharray="6,4"' if comp.get("dashed", False) else ""
        src_ref = str(comp.get("source_ref", ""))
        lines.append(f'    <g id="{cid}" data-source-ref="{xml_escape(src_ref)}">')
        lines.append(
            f'      <rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" rx="12" ry="12" '
            f'fill="{fill}" stroke="{stroke}" stroke-width="1.6"{dash} />'
        )
        if comp.get("label"):
            lines.append(
                f'      <text x="{x + 14:g}" y="{y + 22:g}" font-family="{xml_escape(font_family)}" '
                f'font-size="12.5" font-weight="bold" fill="{stroke}">{xml_escape(comp["label"])}</text>'
            )
        lines.append("    </g>")
        comp_prov.append({"glyph_id": cid, "label": comp.get("label"), "source_ref": src_ref})
    lines.append("  </g>")

    # Interactions layer (drawn before entities so arrowheads sit cleanly at node borders)
    edge_prov: List[Dict[str, Any]] = []
    used_edge_kinds: List[str] = []
    lines.append('  <g id="layer-interactions">')
    for idx, edge in enumerate(interactions):
        src_id, dst_id = str(edge["from"]), str(edge["to"])
        if src_id not in node_geo or dst_id not in node_geo:
            raise KeyError(f"Interaction #{idx} references unknown entity '{src_id}' -> '{dst_id}'")
        kind = str(edge.get("kind", "activation"))
        if kind not in used_edge_kinds:
            used_edge_kinds.append(kind)
        stroke, dash_val, marker = get_edge_style(kind, bio_pal)
        stroke = edge.get("stroke") or stroke
        eid = f"edge-{slugify(edge.get('id') or f'{src_id}_to_{dst_id}_{idx}')}"
        src_ref = str(edge.get("source_ref", ""))

        p1 = node_anchor_point(node_geo[src_id], node_geo[dst_id])
        p2 = node_anchor_point(node_geo[dst_id], node_geo[src_id])
        # Pull end back slightly for crisp marker placement
        dx, dy = p2[0] - p1[0], p2[1] - p1[1]
        dist = max(math.hypot(dx, dy), 1.0)
        p2 = (p2[0] - (dx / dist) * 3.0, p2[1] - (dy / dist) * 3.0)

        curve = float(edge.get("curve", 0.0))
        mx, my = (p1[0] + p2[0]) / 2.0, (p1[1] + p2[1]) / 2.0
        nx, ny = -dy / dist, dx / dist
        cx, cy = mx + nx * curve * dist * 0.35, my + ny * curve * dist * 0.35
        if abs(curve) > 1e-4:
            path_d = f"M {p1[0]:.1f} {p1[1]:.1f} Q {cx:.1f} {cy:.1f} {p2[0]:.1f} {p2[1]:.1f}"
            lbl_x, lbl_y = 0.25 * p1[0] + 0.5 * cx + 0.25 * p2[0], 0.25 * p1[1] + 0.5 * cy + 0.25 * p2[1]
        else:
            path_d = f"M {p1[0]:.1f} {p1[1]:.1f} L {p2[0]:.1f} {p2[1]:.1f}"
            lbl_x, lbl_y = mx, my

        dash_attr = f' stroke-dasharray="{dash_val}"' if dash_val != "none" else ""
        marker_attr = f' marker-end="url(#{marker})"' if marker else ""
        lines.append(f'    <g id="{eid}" data-source-ref="{xml_escape(src_ref)}">')
        lines.append(
            f'      <path d="{path_d}" fill="none" stroke="{stroke}" stroke-width="2.0"{dash_attr}{marker_attr} />'
        )
        if edge.get("label"):
            lbl = str(edge["label"])
            pill_w = max(36.0, len(lbl) * (10.5 if contains_cjk(lbl) else 6.8) + 12.0)
            lines.append(
                f'      <rect x="{lbl_x - pill_w / 2.0:.1f}" y="{lbl_y - 9.5:.1f}" width="{pill_w:.1f}" height="18" '
                f'rx="4" fill="#FFFFFF" fill-opacity="0.90" stroke="none" />'
            )
            lines.append(
                f'      <text x="{lbl_x:.1f}" y="{lbl_y + 3.5:.1f}" text-anchor="middle" '
                f'font-family="{xml_escape(font_family)}" font-size="10.5" fill="{stroke}">{xml_escape(lbl)}</text>'
            )
        lines.append("    </g>")
        edge_prov.append({
            "glyph_id": eid,
            "from": src_id,
            "to": dst_id,
            "kind": kind,
            "label": edge.get("label"),
            "source_ref": src_ref,
        })
    lines.append("  </g>")

    # Entities layer
    ent_prov: List[Dict[str, Any]] = []
    used_entity_kinds: List[str] = []
    lines.append('  <g id="layer-entities">')
    for ent in entities:
        eid = str(ent["id"])
        gid = f"entity-{slugify(eid)}"
        geo = node_geo[eid]
        kind = str(ent.get("kind", "protein"))
        if kind not in used_entity_kinds:
            used_entity_kinds.append(kind)
        def_fill, def_stroke = get_entity_colors(kind, bio_pal)
        fill = ent.get("fill") or def_fill
        stroke = ent.get("stroke") or def_stroke
        src_ref = str(ent.get("source_ref", ""))
        shape = geo["shape"]

        lines.append(f'    <g id="{gid}" data-entity-kind="{xml_escape(kind)}" data-source-ref="{xml_escape(src_ref)}">')
        x, y, w, h, cx, cy = geo["x"], geo["y"], geo["w"], geo["h"], geo["cx"], geo["cy"]
        if shape == "ellipse":
            lines.append(
                f'      <ellipse cx="{cx:g}" cy="{cy:g}" rx="{w / 2.0:g}" ry="{h / 2.0:g}" '
                f'fill="{fill}" stroke="{stroke}" stroke-width="1.8" />'
            )
        elif shape == "pill":
            r = h / 2.0
            lines.append(
                f'      <rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" rx="{r:g}" ry="{r:g}" '
                f'fill="{fill}" stroke="{stroke}" stroke-width="1.8" />'
            )
        elif shape == "diamond":
            pts = f"{cx:g},{y:g} {x + w:g},{cy:g} {cx:g},{y + h:g} {x:g},{cy:g}"
            lines.append(f'      <polygon points="{pts}" fill="{fill}" stroke="{stroke}" stroke-width="1.8" />')
        else:
            rx = 0 if shape == "box" else 8
            lines.append(
                f'      <rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" rx="{rx}" ry="{rx}" '
                f'fill="{fill}" stroke="{stroke}" stroke-width="1.8" />'
            )

        label = str(ent.get("label", eid))
        subtitle = str(ent.get("subtitle", "")).strip()
        fsize = float(ent.get("font_size", 12.0))
        italic_attr = ' font-style="italic"' if ent.get("italic", False) else ""
        wrapped = wrap_node_text(label, w, fsize, contains_cjk(label))
        total_lines = len(wrapped) + (1 if subtitle else 0)
        line_h = fsize * 1.25
        start_y = cy - ((total_lines - 1) * line_h) / 2.0 + fsize * 0.35

        lines.append(
            f'      <text x="{cx:g}" y="{start_y:.1f}" text-anchor="middle" '
            f'font-family="{xml_escape(font_family)}" font-size="{fsize:g}" font-weight="600"{italic_attr} '
            f'fill="{bio_pal["text_primary"]}">'
        )
        for li, ln_txt in enumerate(wrapped):
            dy_attr = f' dy="{line_h:.1f}"' if li > 0 else ""
            lines.append(f'        <tspan x="{cx:g}"{dy_attr}>{xml_escape(ln_txt)}</tspan>')
        if subtitle:
            lines.append(
                f'        <tspan x="{cx:g}" dy="{line_h:.1f}" font-size="{max(9.0, fsize - 2.0):g}" '
                f'font-weight="normal" font-style="normal" fill="{bio_pal["text_secondary"]}">{xml_escape(subtitle)}</tspan>'
            )
        lines.append("      </text>")
        lines.append("    </g>")
        ent_prov.append({
            "glyph_id": gid,
            "entity_id": eid,
            "label": label,
            "subtitle": subtitle or None,
            "kind": kind,
            "source_ref": src_ref,
        })
    lines.append("  </g>")

    # Annotations layer
    lines.append('  <g id="layer-annotations">')
    for idx, ann in enumerate(annotations):
        aid = f"ann-{slugify(ann.get('id') or idx)}"
        ax_x, ax_y = float(ann["x"]), float(ann["y"])
        fsize = float(ann.get("font_size", 11.0))
        color = ann.get("color", bio_pal["text_secondary"])
        anchor = ann.get("anchor", "start")
        lines.append(
            f'    <text id="{aid}" x="{ax_x:g}" y="{ax_y:g}" text-anchor="{anchor}" '
            f'font-family="{xml_escape(font_family)}" font-size="{fsize:g}" fill="{color}">'
            f"{xml_escape(ann['text'])}</text>"
        )
    lines.append("  </g>")

    # Legend layer (auto-generated at bottom unless disabled)
    if spec.get("show_legend", True):
        leg_y = float(spec.get("legend_y", height - 38))
        lines.append('  <g id="layer-legend">')
        lines.append(
            f'    <rect x="24" y="{leg_y - 14:g}" width="{width - 48:g}" height="34" rx="6" '
            f'fill="#FAFAFA" stroke="#D8D8D8" stroke-width="1" />'
        )
        cur_x = 40.0
        for kind in used_entity_kinds[:5]:
            kf, ks = get_entity_colors(kind, bio_pal)
            lines.append(f'    <rect x="{cur_x:g}" y="{leg_y - 5:g}" width="16" height="14" rx="3" fill="{kf}" stroke="{ks}" stroke-width="1.4" />')
            lines.append(
                f'    <text x="{cur_x + 22:g}" y="{leg_y + 6:g}" font-family="{xml_escape(font_family)}" '
                f'font-size="10.5" fill="{bio_pal["text_primary"]}">{xml_escape(kind.capitalize())}</text>'
            )
            cur_x += 102.0
        for ekind in used_edge_kinds[:4]:
            es, edash, emark = get_edge_style(ekind, bio_pal)
            dash_attr = f' stroke-dasharray="{edash}"' if edash != "none" else ""
            mark_attr = f' marker-end="url(#{emark})"' if emark else ""
            lines.append(
                f'    <line x1="{cur_x:g}" y1="{leg_y + 2:g}" x2="{cur_x + 26:g}" y2="{leg_y + 2:g}" '
                f'stroke="{es}" stroke-width="2"{dash_attr}{mark_attr} />'
            )
            lines.append(
                f'    <text x="{cur_x + 34:g}" y="{leg_y + 6:g}" font-family="{xml_escape(font_family)}" '
                f'font-size="10.5" fill="{bio_pal["text_primary"]}">{xml_escape(ekind.capitalize())}</text>'
            )
            cur_x += 118.0
        lines.append("  </g>")

    if spec.get("source_caption"):
        lines.append('  <g id="layer-footnote">')
        lines.append(
            f'    <text id="schematic-footnote" x="24" y="{height - 6:g}" font-family="{xml_escape(font_family)}" '
            f'font-size="9.5" fill="{bio_pal["text_secondary"]}">{xml_escape(spec["source_caption"])}</text>'
        )
        lines.append("  </g>")

    lines.append("</svg>")
    svg_str = "\n".join(lines) + "\n"
    meta = {
        "width": width,
        "height": height,
        "font_family": font_family,
        "cjk_detected": need_cjk,
        "compartments": comp_prov,
        "entities": ent_prov,
        "interactions": edge_prov,
        "layers": ["layer-background", "layer-title", "layer-compartments", "layer-interactions", "layer-entities", "layer-annotations", "layer-legend"],
    }
    return svg_str, meta


def render_svg_via_external_tools(svg_path: Path, pdf_path: Path, png_path: Path, dpi: int) -> Optional[str]:
    """Try native SVG renderers in priority order so PNG/PDF match the exact SVG."""
    rsvg = shutil.which("rsvg-convert")
    if rsvg:
        p1 = subprocess.run([rsvg, "-f", "pdf", "-o", str(pdf_path), str(svg_path)], capture_output=True, timeout=60)
        p2 = subprocess.run([rsvg, "-f", "png", "-d", str(dpi), "-p", str(dpi), "-o", str(png_path), str(svg_path)], capture_output=True, timeout=60)
        if p1.returncode == 0 and p2.returncode == 0 and pdf_path.exists() and png_path.exists():
            return "rsvg-convert"

    inkscape = shutil.which("inkscape")
    if inkscape:
        p1 = subprocess.run([inkscape, str(svg_path), "--export-type=pdf", f"--export-filename={pdf_path}"], capture_output=True, timeout=90)
        p2 = subprocess.run([inkscape, str(svg_path), "--export-type=png", f"--export-dpi={dpi}", f"--export-filename={png_path}"], capture_output=True, timeout=90)
        if p1.returncode == 0 and p2.returncode == 0 and pdf_path.exists() and png_path.exists():
            return "inkscape"

    try:
        import cairosvg  # type: ignore

        cairosvg.svg2pdf(url=str(svg_path), write_to=str(pdf_path))
        cairosvg.svg2png(url=str(svg_path), write_to=str(png_path), dpi=dpi)
        if pdf_path.exists() and png_path.exists():
            return "cairosvg"
    except Exception:
        pass

    soffice = shutil.which("libreoffice") or shutil.which("soffice")
    if soffice:
        p1 = subprocess.run(
            [soffice, "--headless", "--convert-to", "pdf", "--outdir", str(pdf_path.parent), str(svg_path)],
            capture_output=True,
            timeout=90,
        )
        converted_pdf = pdf_path.parent / f"{svg_path.stem}.pdf"
        if p1.returncode == 0 and converted_pdf.exists():
            if converted_pdf != pdf_path:
                converted_pdf.replace(pdf_path)
            try:
                import pymupdf  # type: ignore

                doc = pymupdf.open(str(pdf_path))
                pix = doc[0].get_pixmap(dpi=dpi)
                pix.save(str(png_path))
                doc.close()
                return "libreoffice+pymupdf"
            except Exception:
                pdftoppm = shutil.which("pdftoppm")
                if pdftoppm:
                    out_prefix = str(png_path.with_suffix(""))
                    p2 = subprocess.run([pdftoppm, "-png", "-r", str(dpi), "-singlefile", str(pdf_path), out_prefix], capture_output=True, timeout=60)
                    if p2.returncode == 0 and png_path.exists():
                        return "libreoffice+pdftoppm"
    return None


def render_schematic_matplotlib_fallback(
    spec: Dict[str, Any],
    bio_pal: Dict[str, str],
    styles: Dict[str, Any],
    pdf_path: Path,
    png_path: Path,
    dpi: int,
) -> str:
    """Spec-equivalent vector PDF and 300-DPI PNG renderer when no external SVG rasterizer is installed."""
    import matplotlib.pyplot as plt
    from matplotlib import font_manager
    from matplotlib.patches import Ellipse, FancyArrowPatch, FancyBboxPatch, Polygon

    width = float(spec.get("width", 1100))
    height = float(spec.get("height", 680))
    need_cjk = contains_cjk(spec)
    installed = {f.name for f in font_manager.fontManager.ttflist}
    cjk_fonts = [f for f in styles.get("font_fallback_chains", {}).get("cjk_sans", []) if f in installed]
    lat_fonts = [f for f in styles.get("font_fallback_chains", {}).get("latin_sans", []) if f in installed]
    fstack = (cjk_fonts + lat_fonts + ["DejaVu Sans"]) if need_cjk else (lat_fonts + cjk_fonts + ["DejaVu Sans"])

    plt.rcParams.update({
        "font.family": "sans-serif",
        "font.sans-serif": fstack,
        "axes.unicode_minus": False,
        "pdf.fonttype": 42,
    })

    fig_w_in = width / 100.0
    fig_h_in = height / 100.0
    fig, ax = plt.subplots(figsize=(fig_w_in, fig_h_in))
    ax.set_xlim(0, width)
    ax.set_ylim(height, 0)  # Invert Y to match SVG coordinate system
    ax.set_aspect("equal")
    ax.axis("off")
    fig.patch.set_facecolor(spec.get("background", "#FFFFFF"))
    ax.set_facecolor(spec.get("background", "#FFFFFF"))

    if spec.get("title"):
        ax.text(width / 2.0, 32, spec["title"], ha="center", va="center", fontsize=14, fontweight="bold", color=bio_pal["text_primary"])
    if spec.get("subtitle"):
        ax.text(width / 2.0, 52, spec["subtitle"], ha="center", va="center", fontsize=9.5, color=bio_pal["text_secondary"])

    for comp in spec.get("compartments") or []:
        x, y, w, h = float(comp["x"]), float(comp["y"]), float(comp["w"]), float(comp["h"])
        fill = comp.get("fill") or (bio_pal["membrane_fill"] if comp.get("kind") == "membrane" else bio_pal["compartment_fill"])
        stroke = comp.get("stroke") or (bio_pal["membrane_stroke"] if comp.get("kind") == "membrane" else bio_pal["compartment_stroke"])
        ls = "--" if comp.get("dashed", False) else "-"
        box = FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0,rounding_size=12", facecolor=fill, edgecolor=stroke, linewidth=1.4, linestyle=ls, zorder=1)
        ax.add_patch(box)
        if comp.get("label"):
            ax.text(x + 14, y + 20, comp["label"], ha="left", va="center", fontsize=10, fontweight="bold", color=stroke, zorder=2)

    node_geo: Dict[str, Dict[str, Any]] = {}
    for ent in spec.get("entities") or []:
        eid = str(ent["id"])
        w, h = float(ent.get("w", 140)), float(ent.get("h", 48))
        if "cx" in ent and "cy" in ent:
            cx, cy = float(ent["cx"]), float(ent["cy"])
            x, y = cx - w / 2.0, cy - h / 2.0
        else:
            x, y = float(ent.get("x", 100)), float(ent.get("y", 100))
            cx, cy = x + w / 2.0, y + h / 2.0
        node_geo[eid] = {"x": x, "y": y, "w": w, "h": h, "cx": cx, "cy": cy, "shape": ent.get("shape", "rounded_rect")}

    for edge in spec.get("interactions") or []:
        p1 = node_anchor_point(node_geo[str(edge["from"])], node_geo[str(edge["to"])])
        p2 = node_anchor_point(node_geo[str(edge["to"])], node_geo[str(edge["from"])])
        kind = str(edge.get("kind", "activation"))
        stroke, dash_val, marker = get_edge_style(kind, bio_pal)
        stroke = edge.get("stroke") or stroke
        ls = "--" if dash_val != "none" else "-"
        curve = float(edge.get("curve", 0.0))
        astyle = "-|>" if "arrow" in marker else "-"
        if "blunt" in marker:
            astyle = "-[, widthB=0.55, lengthB=0.01"
        arr = FancyArrowPatch(
            p1,
            p2,
            connectionstyle=f"arc3,rad={-curve * 0.35}",
            arrowstyle=astyle,
            mutation_scale=12 if "arrow" in marker else 8,
            color=stroke,
            linewidth=1.6,
            linestyle=ls,
            zorder=3,
        )
        ax.add_patch(arr)
        if edge.get("label"):
            mx, my = (p1[0] + p2[0]) / 2.0, (p1[1] + p2[1]) / 2.0
            ax.text(
                mx,
                my,
                str(edge["label"]),
                ha="center",
                va="center",
                fontsize=8.2,
                color=stroke,
                bbox={"facecolor": "#FFFFFF", "edgecolor": "none", "alpha": 0.9, "pad": 1.5},
                zorder=4,
            )

    for ent in spec.get("entities") or []:
        eid = str(ent["id"])
        g = node_geo[eid]
        kind = str(ent.get("kind", "protein"))
        df, ds = get_entity_colors(kind, bio_pal)
        fill, stroke = ent.get("fill") or df, ent.get("stroke") or ds
        shape = g["shape"]
        if shape == "ellipse":
            patch = Ellipse((g["cx"], g["cy"]), g["w"], g["h"], facecolor=fill, edgecolor=stroke, linewidth=1.5, zorder=5)
        elif shape == "diamond":
            pts = [(g["cx"], g["y"]), (g["x"] + g["w"], g["cy"]), (g["cx"], g["y"] + g["h"]), (g["x"], g["cy"])]
            patch = Polygon(pts, closed=True, facecolor=fill, edgecolor=stroke, linewidth=1.5, zorder=5)
        else:
            r = g["h"] / 2.0 if shape == "pill" else (0.0 if shape == "box" else 8.0)
            patch = FancyBboxPatch((g["x"], g["y"]), g["w"], g["h"], boxstyle=f"round,pad=0,rounding_size={r}", facecolor=fill, edgecolor=stroke, linewidth=1.5, zorder=5)
        ax.add_patch(patch)
        label = str(ent.get("label", eid))
        sub = str(ent.get("subtitle", "")).strip()
        fsize = float(ent.get("font_size", 12.0)) * 0.78
        txt_full = "\n".join(wrap_node_text(label, g["w"], float(ent.get("font_size", 12.0)), contains_cjk(label)))
        if sub:
            txt_full += f"\n{sub}"
        ax.text(
            g["cx"],
            g["cy"],
            txt_full,
            ha="center",
            va="center",
            fontsize=fsize,
            fontweight="semibold",
            fontstyle="italic" if ent.get("italic") else "normal",
            color=bio_pal["text_primary"],
            zorder=6,
        )

    for ann in spec.get("annotations") or []:
        ha = {"start": "left", "middle": "center", "end": "right"}.get(ann.get("anchor", "start"), "left")
        ax.text(float(ann["x"]), float(ann["y"]), str(ann["text"]), ha=ha, va="center", fontsize=float(ann.get("font_size", 11)) * 0.8, color=ann.get("color", bio_pal["text_secondary"]), zorder=7)

    if spec.get("show_legend", True):
        leg_y = float(spec.get("legend_y", height - 38))
        leg_bg = FancyBboxPatch((24, leg_y - 14), width - 48, 34, boxstyle="round,pad=0,rounding_size=6", facecolor="#FAFAFA", edgecolor="#D8D8D8", linewidth=0.9, zorder=6)
        ax.add_patch(leg_bg)
        used_ek: List[str] = []
        for e in spec.get("entities") or []:
            k = str(e.get("kind", "protein"))
            if k not in used_ek:
                used_ek.append(k)
        used_ik: List[str] = []
        for e in spec.get("interactions") or []:
            k = str(e.get("kind", "activation"))
            if k not in used_ik:
                used_ik.append(k)
        cur_x = 40.0
        for kind in used_ek[:5]:
            kf, ks = get_entity_colors(kind, bio_pal)
            sw = FancyBboxPatch((cur_x, leg_y - 5), 16, 14, boxstyle="round,pad=0,rounding_size=3", facecolor=kf, edgecolor=ks, linewidth=1.2, zorder=7)
            ax.add_patch(sw)
            ax.text(cur_x + 22, leg_y + 2, kind.capitalize(), ha="left", va="center", fontsize=8.2, color=bio_pal["text_primary"], zorder=7)
            cur_x += 102.0
        for ekind in used_ik[:4]:
            es, edash, emark = get_edge_style(ekind, bio_pal)
            ls = "--" if edash != "none" else "-"
            ast = "-|>" if "arrow" in emark else ("-[, widthB=0.5, lengthB=0.01" if "blunt" in emark else "-")
            la = FancyArrowPatch((cur_x, leg_y + 2), (cur_x + 26, leg_y + 2), arrowstyle=ast, mutation_scale=8, color=es, linewidth=1.5, linestyle=ls, zorder=7)
            ax.add_patch(la)
            ax.text(cur_x + 34, leg_y + 2, ekind.capitalize(), ha="left", va="center", fontsize=8.2, color=bio_pal["text_primary"], zorder=7)
            cur_x += 118.0

    if spec.get("source_caption"):
        ax.text(24, height - 8, str(spec["source_caption"]), ha="left", va="center", fontsize=7.5, color=bio_pal["text_secondary"], zorder=7)

    fig.subplots_adjust(left=0, right=1, top=1, bottom=0)
    fig.savefig(pdf_path, format="pdf", bbox_inches="tight", pad_inches=0.05)
    fig.savefig(png_path, format="png", dpi=dpi, bbox_inches="tight", pad_inches=0.05)
    plt.close(fig)
    return "matplotlib_spec_fallback"


def build_schematic(spec_path: Path, out_dir: Path, styles_path: Path) -> Dict[str, Any]:
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    styles = json.loads(styles_path.read_text(encoding="utf-8"))
    bio_pal = styles["palettes"]["schematic_bio"]

    stem = slugify(spec.get("output_stem") or "schematic")
    dpi = int(spec.get("dpi", 300))
    out_dir.mkdir(parents=True, exist_ok=True)
    svg_path = out_dir / f"{stem}.svg"
    pdf_path = out_dir / f"{stem}.pdf"
    png_path = out_dir / f"{stem}.png"

    svg_str, meta = build_svg_string(spec, bio_pal)
    svg_path.write_text(svg_str, encoding="utf-8")

    backend = render_svg_via_external_tools(svg_path, pdf_path, png_path, dpi)
    if backend is None:
        backend = render_schematic_matplotlib_fallback(spec, bio_pal, styles, pdf_path, png_path, dpi)

    spec_out = out_dir / f"{stem}_spec.json"
    spec_out.write_text(json.dumps(spec, indent=2, ensure_ascii=False), encoding="utf-8")

    provenance = {
        "schema_version": "1.0.0",
        "figure_kind": "scientific_schematic",
        "output_stem": stem,
        "dpi": dpi,
        "render_backend": backend,
        "scientific_entities": spec.get("scientific_entities") or [e.get("label") for e in spec.get("entities") or []],
        "required_text_tokens": spec.get("required_text_tokens") or [],
        "primary_sources": spec.get("primary_sources") or [],
        "exports": {
            "svg": {"path": str(svg_path.resolve()), "sha256": sha256_file(svg_path), "size_bytes": svg_path.stat().st_size},
            "pdf": {"path": str(pdf_path.resolve()), "sha256": sha256_file(pdf_path), "size_bytes": pdf_path.stat().st_size},
            "png": {"path": str(png_path.resolve()), "sha256": sha256_file(png_path), "size_bytes": png_path.stat().st_size},
        },
        "spec_path": str(spec_out.resolve()),
        "schematic_elements": meta,
    }
    prov_path = out_dir / "provenance_map.json"
    prov_path.write_text(json.dumps(provenance, indent=2, ensure_ascii=False), encoding="utf-8")
    return provenance


def main() -> int:
    parser = argparse.ArgumentParser(description="Build layered editable scientific schematic SVG + PDF/PNG previews.")
    parser.add_argument("--spec", required=True, help="Path to schematic_spec.json")
    parser.add_argument("--out-dir", default="/app/output", help="Output directory")
    parser.add_argument("--styles", default=str(DEFAULT_STYLES_PATH), help="Path to journal_styles.json")
    args = parser.parse_args()

    prov = build_schematic(Path(args.spec), Path(args.out_dir), Path(args.styles))
    elems = prov["schematic_elements"]
    print(
        f"[build_schematic_svg] Built {prov['output_stem']} "
        f"(compartments={len(elems['compartments'])}, entities={len(elems['entities'])}, "
        f"interactions={len(elems['interactions'])}, render_backend={prov['render_backend']})"
    )
    print(f"  SVG: {prov['exports']['svg']['path']}")
    print(f"  PDF: {prov['exports']['pdf']['path']}")
    print(f"  PNG: {prov['exports']['png']['path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
