#!/usr/bin/env python3
"""Helper: Search, extract verbatim page text, and optionally render pages from primary source PDFs.

Designed for cases with primary scientific PDFs (no pre-extracted answer layer):
- Search keywords (e.g. 'Fig. 3', 'Table 1', entity names) -> returns exact page numbers + verbatim excerpts
- Dump exact text of selected pages to JSON/stdout with page citations
- Render selected pages to PNG (via pymupdf or pdftoppm) when visual inspection or OCR is needed
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def read_pdf_pages(pdf_path: Path) -> Tuple[List[str], str]:
    try:
        import pymupdf  # type: ignore

        doc = pymupdf.open(str(pdf_path))
        pages = [(doc[i].get_text("text") or "") for i in range(len(doc))]
        doc.close()
        return pages, "pymupdf"
    except Exception:
        pass

    try:
        from pypdf import PdfReader  # type: ignore

        reader = PdfReader(str(pdf_path))
        pages = [(p.extract_text() or "") for p in reader.pages]
        return pages, "pypdf"
    except Exception:
        pass

    pdftotext = shutil.which("pdftotext")
    if pdftotext:
        proc = subprocess.run([pdftotext, str(pdf_path), "-"], capture_output=True, text=True, timeout=60)
        if proc.returncode == 0:
            raw = proc.stdout or ""
            pages = raw.split("\x0c")
            if pages and not pages[-1].strip():
                pages = pages[:-1]
            return pages, "pdftotext"

    raise RuntimeError("No PDF text extractor available (install pymupdf, pypdf, or pdftotext).")


def render_pages_to_png(pdf_path: Path, page_nums: List[int], render_dir: Path, dpi: int) -> List[str]:
    render_dir.mkdir(parents=True, exist_ok=True)
    rendered: List[str] = []
    try:
        import pymupdf  # type: ignore

        doc = pymupdf.open(str(pdf_path))
        for pno in page_nums:
            if 1 <= pno <= len(doc):
                out_png = render_dir / f"{pdf_path.stem}_page_{pno:03d}.png"
                pix = doc[pno - 1].get_pixmap(dpi=dpi)
                pix.save(str(out_png))
                rendered.append(str(out_png.resolve()))
        doc.close()
        return rendered
    except Exception:
        pass

    pdftoppm = shutil.which("pdftoppm")
    if pdftoppm:
        for pno in page_nums:
            prefix = str(render_dir / f"{pdf_path.stem}_page_{pno:03d}")
            proc = subprocess.run(
                [pdftoppm, "-png", "-r", str(dpi), "-f", str(pno), "-l", str(pno), "-singlefile", str(pdf_path), prefix],
                capture_output=True,
                timeout=60,
            )
            out_png = Path(f"{prefix}.png")
            if proc.returncode == 0 and out_png.exists():
                rendered.append(str(out_png.resolve()))
    return rendered


def main() -> int:
    parser = argparse.ArgumentParser(description="Search and extract primary-source evidence from a PDF.")
    parser.add_argument("--pdf", required=True, help="Path to PDF file")
    parser.add_argument("--search", nargs="*", default=[], help="Case-insensitive keywords/phrases to locate across pages")
    parser.add_argument("--pages", nargs="*", type=int, default=[], help="1-based page numbers to extract verbatim")
    parser.add_argument("--render-dir", help="Optional directory to render requested/matched pages to PNG")
    parser.add_argument("--dpi", type=int, default=180, help="Render DPI for PNG page previews")
    parser.add_argument("--out", help="Optional JSON output path for extracted excerpts")
    args = parser.parse_args()

    pdf_path = Path(args.pdf)
    if not pdf_path.exists():
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    pages, backend = read_pdf_pages(pdf_path)
    hits: List[Dict[str, Any]] = []
    matched_pages: List[int] = []

    if args.search:
        for idx, txt in enumerate(pages, start=1):
            for kw in args.search:
                for m in re.finditer(re.escape(kw), txt, flags=re.IGNORECASE):
                    start = max(0, m.start() - 180)
                    end = min(len(txt), m.end() + 260)
                    excerpt = re.sub(r"\s+", " ", txt[start:end]).strip()
                    hits.append({"page": idx, "keyword": kw, "excerpt": excerpt})
                    if idx not in matched_pages:
                        matched_pages.append(idx)
                    if len([h for h in hits if h["page"] == idx and h["keyword"] == kw]) >= 3:
                        break

    target_pages = args.pages or matched_pages[:6]
    extracted_pages = []
    for pno in target_pages:
        if 1 <= pno <= len(pages):
            extracted_pages.append({
                "page": pno,
                "char_count": len(pages[pno - 1].strip()),
                "text": pages[pno - 1],
            })

    rendered_pngs: List[str] = []
    if args.render_dir and target_pages:
        rendered_pngs = render_pages_to_png(pdf_path, target_pages, Path(args.render_dir), args.dpi)

    payload = {
        "pdf": str(pdf_path.resolve()),
        "extractor": backend,
        "total_pages": len(pages),
        "search_keywords": args.search,
        "search_hits": hits,
        "extracted_pages": extracted_pages,
        "rendered_pngs": rendered_pngs,
    }

    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"[extract_pdf_source] {pdf_path.name} | pages={len(pages)} | backend={backend} | hits={len(hits)} | rendered={len(rendered_pngs)}")
    for h in hits[:12]:
        print(f"  p.{h['page']} [{h['keyword']}]: {h['excerpt'][:200]}")
    if not args.search and extracted_pages:
        for ep in extracted_pages:
            print(f"--- PAGE {ep['page']} ({ep['char_count']} chars) ---")
            print(ep["text"][:1500])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
