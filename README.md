# Scientific Data Figure Creation & Editing Skill (`scientific-data-figure-skill`)

A reusable, source-bound Agent Skill for generating, styling, auditing, and surgically editing publication-grade scientific data figures and biological/mechanism schematics. Every figure ships with a layered editable SVG source (`<text>` preserved, never outlined), bidirectional data-to-glyph provenance, deterministic 6-checkpoint audit results, and verified vector PDF + high-DPI PNG exports.

## Package Structure

| Path | Purpose |
|---|---|
| `SKILL.md` | Agent entrypoint with YAML frontmatter and 4-step workflow |
| `SUBMISSION.md` | Challenge submission overview (`好任务 / 好作品 / 好效果`) |
| `scripts/inspect_case.py` | Step 1: Inspects `/input/` tables, PDFs, SVGs, `case.json` contract, installed CJK/Latin fonts, and SVG renderers |
| `scripts/extract_pdf_source.py` | Helper: Searches primary PDFs, extracts verbatim page excerpts, and renders pages to PNG |
| `scripts/build_data_chart.py` | Step 2A: Declarative multi-panel scientific chart generator (SVG/PDF/PNG + bidirectional `provenance_map.json` + reproduction script) |
| `scripts/build_schematic_svg.py` | Step 2B: Layered editable biological/scientific schematic SVG composer + multi-backend PDF/PNG rendering cascade |
| `scripts/edit_figure.py` | Step 2C: Source-preserving surgical editor (`--mode spec` and `--mode svg`) with invariance proof (`edit_diff.json`) |
| `scripts/audit_figure.py` | Step 3: Deterministic 6-checkpoint auditor (entities, spatial/clipping, numerical fidelity, legends/annotations, SVG editability/CJK, export integrity) |
| `scripts/package_result.py` | Step 4: Harbor `result.json` packager honoring `/input/case.json` `output_contract` fields |
| `templates/journal_styles.json` | Reusable presets (`nature`, `science`, `cell`, `pnas`, `ieee`, `presentation_zh`, `okabe_ito_default`), colorblind-safe palettes, font fallback chains |
| `templates/result_contract_template.json` | Reference Harbor `result.json` contract structure |
| `references/*.md` | 6-checkpoint rubric, surgical editing & schematic guide, edge-case & fallback playbook |
| `examples/*` | Minimal synthetic illustrative examples (explicitly marked illustrative; not benchmark answers) |

## Dependencies & Runtime Requirements

- **Core (required)**: Python 3.9+, `matplotlib`, `numpy` (no hard dependency on `pandas`, `seaborn`, or `lxml`).
- **Optional enhancements (auto-detected gracefully)**:
  - `openpyxl` — reading `.xlsx` spreadsheets directly
  - `Pillow` (`PIL`) — PNG DPI, color mode, blank-render, and edge-clipping audits
  - `pymupdf` (`fitz`) or `pypdf` or `pdftotext` — PDF text search & extraction
  - `rsvg-convert`, `inkscape`, `cairosvg`, or `libreoffice` + `pdftoppm` — native SVG-to-PDF/PNG rendering (automatically falls back to spec-equivalent Matplotlib vector rendering in `build_schematic_svg.py` if absent)
  - CJK system fonts (`Noto Sans CJK SC`, `Source Han Sans SC`, `WenQuanYi Micro Hei`, `Microsoft YaHei`, `SimHei`) — auto-discovered via `matplotlib.font_manager`

## Minimal Illustrative Usage

> **Note**: All files under `examples/` are synthetic illustrative examples to demonstrate the CLI interface; they are not formal benchmark cases.

```bash
# 1. Build an editable grouped bar chart from CSV (writes to a separate work directory)
python3 -B scripts/build_data_chart.py \
  --spec examples/minimal_data_chart/chart_spec.json \
  --out-dir /tmp/demo_chart

# 2. Run the 6-checkpoint deterministic audit
python3 -B scripts/audit_figure.py \
  --svg /tmp/demo_chart/example_gene_expression.svg \
  --out /tmp/demo_chart/audit_report.json \
  --strict

# 3. Apply a surgical, source-preserving style edit (Nature preset) with numeric invariance proof
python3 -B scripts/edit_figure.py \
  --mode spec \
  --spec /tmp/demo_chart/example_gene_expression_spec.json \
  --orig-provenance /tmp/demo_chart/provenance_map.json \
  --ops examples/minimal_edit/edit_ops.json \
  --out-dir /tmp/demo_chart_nature

# 4. Build a layered editable biological schematic SVG + PDF/PNG
python3 -B scripts/build_schematic_svg.py \
  --spec examples/minimal_schematic/schematic_spec.json \
  --out-dir /tmp/demo_schematic
```

## Scope & Limitations

- **In scope**: Data-to-glyph figure generation, reusable journal styling, annotation & entity verification, bidirectional source provenance, layered editable vector source delivery, and source-preserving iterative edits.
- **Out of scope**: Selecting statistical hypothesis tests, computing novel statistical significance claims not present in source data, or designing experimental protocols.
- **Honest limits**: Direct `--mode svg` editing cannot edit text inside externally supplied SVGs whose text was already converted to `<path>` curves; scanned PDFs without embedded text require rendered visual inspection or OCR; if no external SVG rasterizer is installed, `build_schematic_svg.py` uses a spec-equivalent Matplotlib fallback and logs this honestly in `provenance_map.json` and `result.json`.
