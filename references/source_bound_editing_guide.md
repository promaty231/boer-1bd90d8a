# Source-Bound Editing & Primary Biological Schematic Guide

## Mode A: Source-Preserving Surgical Editing (`edit_figure.py`)

When the case asks to modify an existing figure (journal style swap, relabeling, language localization, unit fix, legend alignment, colorblind palette upgrade, or removing/fixing annotation overlap):

1. **Immutability first**: NEVER overwrite raw source tables (`/input/*.csv`, `.xlsx`) or the original input `.svg`. Write all outputs to `/app/output/` (and scratch intermediates to `/app/work/`).
2. **Choose the right edit mode**:
   - **`--mode spec`** (preferred whenever you have or reconstruct a declarative `figure_spec.json` bound to raw source data):
     - Change `style_preset` (`nature`, `science`, `cell`, `pnas`, `ieee`, `presentation_zh`), `palette`, titles, axis labels/units, `figsize_in`, or annotations via `edit_ops.json`.
     - Pass `--orig-provenance <before_provenance_map.json>` so `edit_figure.py` proves `all_plotted_values_preserved: true` and `raw_data_untouched: true` in `edit_diff.json`.
   - **`--mode svg`** (preferred when `/input/` supplies an existing `.svg` without raw plotting code, or when preserving exact external artwork layout):
     - Inspect the SVG first via `inspect_case.py` to see exact `<g id="...">` layer IDs, hex colors, fonts, and `<text>` strings.
     - Apply surgical XML ops (`replace_text`, `recolor`, `update_font`, `set_style`, `translate`, `add_text`, `pad_viewbox`, `remove_by_id`).
     - Verify `data_geometry_preserved: true` and `unmatched_operations: []` in `edit_diff.json`! If an op reports `matched_count == 0`, fix the selector immediately — never accept a silent no-op.
3. **Color-legend lockstep**: When changing a series color in `--mode svg`, use `recolor` with `color_map` so both the plotted bars/lines/points AND the corresponding legend patch update identically!

## Mode B: Primary Biological / Mechanism Schematics (`build_schematic_svg.py`)

When a case asks for a biological pathway, molecular mechanism, or experimental workflow schematic based on primary PDF/paper sources (e.g., `figure03`-style):

1. **Read the actual primary source**:
   - Run `scripts/extract_pdf_source.py --pdf /input/<paper>.pdf --search "Figure 3" "Fig. 3" "<key entity>" --render-dir /app/work/pdf_pages`
   - Extract verbatim entity names, post-translational modifications, subcellular compartments, and directional relationships (`activates`, `inhibits`, `translocates`, `binds`, `phosphorylates`).
   - Do NOT assume entities or pathway steps from a short case title or erroneous domain label!
2. **Design clean visual topology before coding**:
   - Place compartments left-to-right or top-to-bottom in biological order (e.g., `Extracellular` -> `Plasma Membrane` -> `Cytosol` -> `Nucleus`).
   - Keep node sizes generous (`w >= 130`, `h >= 46`) with >= 40 px horizontal/vertical gaps so arrows and edge labels have breathing room.
   - Use `curve: 0.25` / `-0.25` on bidirectional or feedback edges so opposing arrows never overlap.
   - Attach `source_ref` (e.g. `"paper.pdf p.5 §Results 3.2"`) to EVERY compartment, entity, and interaction!
3. **Verify both vector SVG and raster preview**:
   - Always run `audit_figure.py` on the generated `.svg`, `.pdf`, `.png`, and `provenance_map.json`.
   - Visually inspect the rendered PNG (if vision tool is available) or verify zero text overlaps and zero out-of-bounds coordinates in `audit_report.json`.
