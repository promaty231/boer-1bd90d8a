# Six Checkpoints & Scientific Typography Reference

Every delivered scientific figure MUST pass these six verification checkpoints before packaging `/app/output/result.json`.

## 1. Scientific Entities (`scientific_entities`)
- **Primary-source fidelity**: Copy gene, protein, species, strain, cell line, and compound names verbatim from the actual input data or primary paper — never guess or "normalize" from a domain label.
- **Standard conventions**:
  - **Species / taxa**: Italicize binomial names (*Escherichia coli*, *Arabidopsis thaliana*, *Mus musculus*); strain suffixes upright (*E. coli* K-12).
  - **Genes vs. proteins**: Human gene symbols uppercase italic (*TP53*, *BRCA1*); human proteins uppercase upright (TP53, BRCA1); mouse genes title-case italic (*Trp53*); bacterial genes lowercase italic (*lacZ*). When primary source uses a specific convention, follow the primary source consistently.
  - **Chemical formulas & ions**: Subscripts/superscripts (`H$_2$O$_2$`, `Ca$^{2+}$`, `CO$_2$`) and Unicode Greek letters (`α`, `β`, `γ`, `μ`, `Δ`, `±`).
- Register all key entities in `spec["scientific_entities"]` so `audit_figure.py` enforces exact case-sensitive presence in SVG `<text>`.

## 2. Spatial Relations (`spatial_relations`)
- **Data charts**: Multi-panel figures use consistent grid alignment, bold top-left panel letters (`A`, `B`, `C`), non-overlapping tick/axis/legend labels, and adequate headroom above error bars and significance brackets.
- **Biological / mechanism schematics**: Preserve exact subcellular compartmentalization (extracellular -> plasma membrane -> cytosol -> nucleus/mitochondria), causal directionality (activation arrow vs. inhibition T-bar vs. dashed transport), and non-crossing edge routing with white label halos.
- Check both SVG text bounding boxes and PNG 1-pixel border margins for clipping.

## 3. Data Encoding (`data_encoding`)
- **Zero invented numbers**: Read actual source rows from CSV/TSV/XLSX/JSON or cite exact page/table/figure coordinates when binding values extracted from a primary PDF.
- **Exact numerical mapping**: Bar heights, point coordinates, error bar lengths, box quantiles, and heatmap cell intensities must match source data within floating-point tolerance (`1e-6`).
- **Aggregation transparency**: If raw replicates are aggregated (`mean_sd`, `mean_sem`, `mean_ci95`, `median_iqr`), record the exact rule, raw row numbers, sample size `n`, and any dropped/NaN rows in `provenance_map.json`.
- **Colorblind safety**: Default to `okabe_ito` (categorical) and `viridis`/`cividis`/`RdBu_r` (continuous/diverging). Never rely on red-green alone without distinct markers or labels.

## 4. Legend & Annotations (`legend_and_annotations`)
- Every numeric axis MUST state both **variable name** and **unit / magnitude** (e.g., `Relative Expression (2^-ΔΔCt)`, `Concentration (μM)`, `Time (h)`).
- Every multi-series plot MUST have an unambiguous legend whose colors, markers, and labels match the plotted series 1-to-1.
- Whenever error bars appear, explicitly state their meaning in the figure note or caption (e.g., `Mean ± SD, n = 3 biological replicates`).
- Significance markers (`*`, `**`, `***`, `ns`, exact `p` values) may ONLY be drawn if present in the source data/paper — NEVER invent or recompute unrequested statistical claims.

## 5. Editable Source (`editable_source`)
- Deliver a true layered vector SVG:
  - Matplotlib: ALWAYS set `svg.fonttype = 'none'` so every label stays an editable `<text>` element (never outlined `<path>`/`<use>` curves).
  - Schematics: Organize into semantic `<g id="layer-...">` groups with `id` and `data-source-ref` attributes.
- Always include the declarative `*_spec.json` and reproduction script (`reproduce_*.py`) alongside the SVG so any reviewer can regenerate or revise the figure cleanly.
- If the figure contains Chinese (CJK) text, verify that an installed CJK font family is declared in the SVG font stack and `axes.unicode_minus = False`.

## 6. Export Format (`export_format`)
- Always pair the editable `.svg` with real rendered publication exports:
  - **Vector `.pdf`** with TrueType fonts embedded (`pdf.fonttype = 42`), searchable text, RGB color space (unless journal/case explicitly specifies CMYK/grayscale).
  - **High-DPI `.png`** at `>= 300 DPI` (`600 DPI` for `nature`/`science`/`ieee` line art), crisp margins, non-blank pixel variance, clean white or explicitly requested transparent background.
- If an Office/slide/diagram deliverable (`.pptx`, `.docx`, `.drawio`) is requested, also render and inspect real PDF/PNG previews.
