---
name: scientific-data-figure-skill
description: Create, style, audit, and surgically edit publication-grade scientific data charts and biological mechanism schematics while preserving true editable vector sources (SVG with real <text>), bidirectional data-to-glyph provenance, journal presets, CJK/Latin typography safety, and high-DPI PDF/PNG exports.
---

# Scientific Data Figure Creation & Source-Preserving Editing Skill

Use this Skill whenever a task requires generating, restyling, verifying, or iteratively editing scientific data charts (`bar`, `grouped_bar`, `stacked_bar`, `line`, `scatter`/`volcano`, `boxplot`/`violin`, `heatmap`, multi-panel figures) or primary-source biological/scientific mechanism schematics while keeping every visual element traceable to raw source files and editable for journal revision.

## Non-Negotiable Principles

1. **Primary-Source Truth Only**: Read actual files under `/input/` (tables, PDFs, SVGs). Never invent data values, error bars, sample sizes, significance stars, or scientific entity names from a prompt label or domain stereotype.
2. **Source Immutability**: Never overwrite files in `/input/`. Put scratch/intermediate files in `/app/work/` and final deliverables in `/app/output/`.
3. **True Editability + Real Exports**: Always deliver **both** a layered editable `.svg` (real `<text>` elements with `svg.fonttype = 'none'`, NEVER outlined paths) plus reproducible spec/script, **and** verified publication exports (vector `.pdf` with `pdf.fonttype = 42` + `>=300 DPI` `.png`). If an Office/slide/diagram deliverable is requested, also render PDF/PNG previews.
4. **Bidirectional Provenance**: Link every plotted glyph/entity back to exact source file SHA-256, sheet/page, column, and row numbers in `provenance_map.json`.
5. **Save Early, Audit Deterministically**: Aim to produce a complete, audited deliverable early (within the first ~15–20 turns), then iterate surgically until all 6 checkpoints pass.

> Skill scripts live at `SKILL_DIR=/skills/weekly-skill` (or the directory containing this `SKILL.md` when run locally). Always run Python with `python3 -B` to keep directories clean.

---

## 4-Step Execution Workflow

### Step 1 — Inspect Case Inputs, Contract & Environment (Turn 1)

Run the case inspector ONCE before writing any chart code:

```bash
python3 -B "${SKILL_DIR}/scripts/inspect_case.py" \
  --input-dir /input \
  --out /app/work/case_manifest.json
```

Read `/app/work/case_manifest.json` and `/input/task.md` carefully to confirm:
- Exact `case_id` and every required field in `case.json["output_contract"]`.
- Exact tabular headers, sheets, null counts, numeric ranges, and SHA-256 hashes.
- Installed Latin & CJK font families (`recommended_latin_fonts`, `recommended_cjk_fonts`) and available SVG/PDF renderers.
- If `/input/` contains a primary scientific PDF (no pre-extracted answer layer), extract verbatim evidence and optionally render key pages to PNG:

```bash
python3 -B "${SKILL_DIR}/scripts/extract_pdf_source.py" \
  --pdf /input/<paper>.pdf \
  --search "Figure 3" "Fig. 3" "Table 1" "<entity>" \
  --render-dir /app/work/pdf_pages \
  --out /app/work/pdf_evidence.json
```

---

### Step 2 — Build or Surgically Edit the Figure (Choose Path A / B / C / D)

#### Path A — Source-Bound Scientific Data Chart (`build_data_chart.py`)
Write a declarative `/app/work/chart_spec.json` binding directly to the raw CSV/TSV/XLSX/JSON file (or `inline_records` with `source_file` + `source_ref` when extracted from a PDF table). Choose a style preset from `templates/journal_styles.json` (`okabe_ito_default`, `nature`, `science`, `cell`, `pnas`, `ieee`, `presentation_zh`).

```bash
python3 -B "${SKILL_DIR}/scripts/build_data_chart.py" \
  --spec /app/work/chart_spec.json \
  --out-dir /app/output
```

Produces: `<stem>.svg`, `<stem>.pdf`, `<stem>.png`, `<stem>_spec.json`, `reproduce_<stem>.py`, and `provenance_map.json`.
- Supported panel `type`s: `bar`, `grouped_bar`, `stacked_bar`, `horizontal_bar`, `line`/`multi_line`, `scatter`/`volcano`, `boxplot`, `violin`, `heatmap`.
- Multi-panel: set `"layout": {"rows": R, "cols": C}` and `"panels": [...]` (auto-adds bold `A`, `B`, `C` panel labels).
- Error bars: provide `error_col` OR raw replicates with `"aggregation": "mean_sd" | "mean_sem" | "mean_ci95" | "median_iqr"`, AND always declare `"error_bar_definition"` + `"sample_size_note"`.
- Register all key gene/protein/species/compound names in `"scientific_entities"` and critical units/labels in `"required_text_tokens"`.

#### Path B — Primary-Source Biological / Mechanism Schematic (`build_schematic_svg.py`)
For biological pathways, cellular mechanisms, or experimental workflows (`figure03`-style):
1. Verify every compartment, entity name (exact casing/italics/PTMs), and causal edge (`activation`, `inhibition`, `transport`, `binding`, `indirect`) directly against primary PDF/text sources.
2. Write `/app/work/schematic_spec.json` with explicit `source_ref` on every compartment, entity, and interaction (see `examples/minimal_schematic/schematic_spec.json` and `references/source_bound_editing_guide.md`).
3. Render layered editable SVG + vector PDF + 300 DPI PNG:

```bash
python3 -B "${SKILL_DIR}/scripts/build_schematic_svg.py" \
  --spec /app/work/schematic_spec.json \
  --out-dir /app/output
```

#### Path C — Source-Preserving Surgical Edit (`edit_figure.py`)
When modifying an existing figure without corrupting raw data or untouched geometry:
- **Spec mode** (preferred when bound to raw source data — proves numerical invariance):
  ```bash
  python3 -B "${SKILL_DIR}/scripts/edit_figure.py" \
    --mode spec \
    --spec /app/work/chart_spec.json \
    --orig-provenance /app/work/before_provenance_map.json \
    --ops /app/work/edit_ops.json \
    --out-dir /app/output
  ```
- **Direct SVG XML mode** (when `/input/` provides an existing `.svg` to revise surgically — proves geometric invariance):
  ```bash
  python3 -B "${SKILL_DIR}/scripts/edit_figure.py" \
    --mode svg \
    --svg /input/<source_figure>.svg \
    --ops /app/work/edit_ops.json \
    --output-stem <edited_stem> \
    --out-dir /app/output
  ```
  Supported SVG ops: `replace_text`, `recolor` (updates plot + legend in lockstep), `update_font`, `set_style`, `translate`, `add_text`, `pad_viewbox`, `remove_by_id`. Inspect `/app/output/edit_diff.json` to confirm `data_geometry_preserved: true` and `unmatched_operations: []`.

#### Path D — Specialized / Custom Scientific Plot (When Beyond Declarative Types)
If a case requires a specialized layout (e.g., dual-y-axis, Kaplan-Meier survival curve, custom inset, or hybrid chart+schematic), write a clean reproducible script `/app/output/reproduce_<stem>.py` that strictly enforces:
- `plt.rcParams["svg.fonttype"] = "none"`, `pdf.fonttype = 42`, `axes.unicode_minus = False`, plus installed CJK font stack from `case_manifest.json`.
- Semantic `artist.set_gid(...)` IDs on plotted elements.
- Writes `/app/output/provenance_map.json` (with `panels`/`glyphs`, `scientific_entities`, `exports`, and source file SHA-256) so Steps 3 and 4 audit and package it identically!

---

### Step 3 — Run Deterministic 6-Checkpoint Audit (`audit_figure.py`)

Always audit every generated or edited figure before packaging:

```bash
python3 -B "${SKILL_DIR}/scripts/audit_figure.py" \
  --svg /app/output/<stem>.svg \
  --pdf /app/output/<stem>.pdf \
  --png /app/output/<stem>.png \
  --provenance /app/output/provenance_map.json \
  --out /app/output/audit_report.json
```

The auditor checks all **6 required checkpoints**:
1. `scientific_entities`: Exact case-sensitive entity names present in SVG `<text>`.
2. `spatial_relations`: SVG `viewBox` bounds, text overlap detection, PNG edge-clipping & blank-render checks.
3. `data_encoding`: Re-reads raw source file, verifies SHA-256 & recomputes every plotted value against source rows and SVG glyph IDs.
4. `legend_and_annotations`: Axis labels, units, series legend parity, error bar definition completeness.
5. `editable_source`: Valid SVG XML, real `<text>` elements (zero outlined/pathified text groups), CJK font & UTF-8 safety.
6. `export_format`: SVG + valid vector PDF + high-DPI PNG integrity.

**Fix Loop**: If `audit_report.json` shows ANY `error` (or fixable `warning` like overlap/clipping/missing error bar definition), fix the spec/ops, rebuild, and re-run `audit_figure.py` until clean! Visually inspect rendered PNGs whenever a vision tool is available.

---

### Step 4 — Package Verified Harbor `result.json` (`package_result.py`)

```bash
python3 -B "${SKILL_DIR}/scripts/package_result.py" \
  --out-dir /app/output \
  --case-json /input/case.json \
  --manifest /app/work/case_manifest.json \
  --provenance /app/output/provenance_map.json \
  --audit /app/output/audit_report.json \
  --summary "<concise factual summary of figure, sources, and audit result>"
```

- Check stdout for `[WARNING] Missing custom output_contract keys`: if `case.json` defines extra case-specific keys, put them in `/app/work/extra_fields.json` and re-run with `--extra-fields-json /app/work/extra_fields.json`.
- If a source file is missing, ambiguous, scanned without reliable OCR, or an export tool is absent, set honest `status: "partial"` or `"blocked"` and document every limit via `--uncertainty "..."`. Never fabricate missing data or pretend a partial output is complete.

---

## Bundled Resources (Read When Needed)

- [templates/journal_styles.json](templates/journal_styles.json): Publication presets (`nature`, `science`, `cell`, `pnas`, `ieee`, `presentation_zh`, `okabe_ito_default`), colorblind-safe palettes, CJK/Latin font chains.
- [templates/result_contract_template.json](templates/result_contract_template.json): Standard Harbor `result.json` schema template.
- [references/six_checkpoints_rubric.md](references/six_checkpoints_rubric.md): Detailed rules for scientific nomenclature, error bars, legends, and the 6 verification checkpoints.
- [references/source_bound_editing_guide.md](references/source_bound_editing_guide.md): Playbook for surgical SVG/spec editing and primary-source biological schematics.
- [references/edge_cases_and_fallbacks.md](references/edge_cases_and_fallbacks.md): Exception handling for NaNs, log scales, long labels, CJK fonts, scanned PDFs, outlined SVGs, and fallback renderers.
- `examples/`: Minimal illustrative synthetic examples (`minimal_data_chart/`, `minimal_schematic/`, `minimal_edit/`).
