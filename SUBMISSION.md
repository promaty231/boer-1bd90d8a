# 作品提交说明：科研数据图表生成与编辑 Skill (`scientific-data-figure-skill`)

## 一、好任务（为什么值得做）

科研图表交付的真实痛点不是“画不出来”，而是**“画得像但不准、改一次就丢溯源、导出后改不动”**：
- **数值与图元脱节**：柱高、点位、误差线或热图色阶与原始数据表（CSV/TSV/XLSX/PDF 原文）发生隐性漂移，返修时无法定位某个图元对应源表的哪一列、哪一行；
- **标注与规范脆弱**：轴单位/量级缺失、图例与系列错配、误差线含义（SD/SEM/95% CI）与样本量未标明、基因/蛋白/物种/化合物大小写与斜体错误、中文标注乱码成方框（`□□□`）；
- **不可继续编辑**：只导出位图，或导出的 SVG 文字被转曲成 `<path>`，导致投稿换期刊（Nature/Science/Cell/PNAS/IEEE）或微调标注时只能推倒重画，极易在二次重绘中引入数据篡改。

本任务聚焦**数据图表生成、生物/机制示意图分层构建、期刊样式规则化、六类检查点自动核验、双向源数据关联与无损局部编辑**，严格以实际输入文件和原论文为事实依据，不越界替代统计方法选择或实验方案设计。

---

## 二、好作品（设计架构与创新亮点）

作品以 **`SKILL.md` + 6 个无 pandas 强依赖的模块化 Python 工具脚本 + 可复用期刊样式模板 + 参考核验手册 + 最小示意样例** 组成（共 20 个纯 UTF-8 文本文件，无任何二进制或预制正式答案）：

1. **首步事实勘察与合同对齐（`scripts/inspect_case.py` + `scripts/extract_pdf_source.py`）**
   - 一次扫描 `/input/` 全部原始文件（计算 SHA-256 指纹、探测表头/Sheet/空值/数值范围、解析现有 SVG 图层与文本、提取无预处理层 PDF 原文并支持关键页 PNG 渲染），同时自动探测容器内可用中英文字体与矢量渲染器，并读取 `case.json` 中的 `output_contract` 必需字段，大幅减少 Agent 试错轮次。
2. **声明式、源数据直连的数据图表引擎（`scripts/build_data_chart.py`）**
   - 直接绑定原始 CSV/TSV/XLSX/JSON（或带原文页码/表号引用的 PDF 绑定记录），支持单图与多面板组合图（`bar`/`grouped_bar`/`stacked_bar`/`horizontal_bar`/`line`/`scatter`/`volcano`/`boxplot`/`violin`/`heatmap`），自动管理色盲友好配色（Okabe-Ito）、期刊预设（`templates/journal_styles.json`）、中文字体自动回退与负号防乱码、热图感知亮度自适应文字对比度、长标签换行/旋转、显著性括号留白。
   - **双向溯源**：为每个图元写入语义 `gid`，同步产出 `provenance_map.json`（同时支持 `glyph -> source file/sheet/row/col/SHA-256` 与 `source row -> glyph` 双向查询）及独立可复现脚本 `reproduce_<stem>.py`。
   - **真可编辑输出**：强制 `svg.fonttype = 'none'`（保留真实 `<text>` 节点不转曲）与 `pdf.fonttype = 42`（嵌入 TrueType 字体），同步交付 `.svg` + 矢量 `.pdf` + `>=300 DPI` `.png`。
3. **分层可编辑生物/机制示意图生成器（`scripts/build_schematic_svg.py`）**
   - 针对基于一手生物学文献的机制/通路/流程示意图（如 `figure03` 场景），生成按语义分层的纯矢量 SVG（`layer-compartments` / `layer-interactions` / `layer-entities` / `layer-annotations` / `layer-legend`），每个节点与连线携带 `id` 和 `data-source-ref` 文献出处；内置多级渲染回退链（`rsvg-convert -> inkscape -> cairosvg -> libreoffice -> spec 等价 Matplotlib 矢量回退`），保证任意环境下都能稳定输出 `.svg` + `.pdf` + `.png` 预览并如实记录所用后端。
4. **保真无损局部编辑器（`scripts/edit_figure.py`）**
   - 支持 **`--mode spec`**（不触碰原始数据表，切换期刊模板/配色/中英文标注后自动比对修改前后全部 `plotted_value` 实现**数值不变性证明**）与 **`--mode svg`**（直接对现有外部 `.svg` 做定向文本替换、图元+图例同步换色、字体替换、标注平移、画布留白扩展，并对全部未编辑数据几何路径计算前后指纹，在 `edit_diff.json` 中证明 `data_geometry_preserved: true` 且禁止静默未命中）。
5. **确定性六类检查点自动审计器（`scripts/audit_figure.py`）**
   - 逐项核查题面要求的全部 6 类检查点：`scientific_entities`（科学实体大小写精确匹配）、`spatial_relations`（SVG 越界/文本重叠与 PNG 边缘裁切/白图检测）、`data_encoding`（重读原始数据文件校验 SHA-256 并重算每条柱/点/格数值）、`legend_and_annotations`（轴标签/单位/系列图例/误差线定义完整度）、`editable_source`（真实 `<text>` 校验、识别转曲文字、检测中文与字体栈冲突及编码损坏 `\ufffd`）、`export_format`（SVG/PDF/PNG 完整性与 DPI/分辨率校验）。
6. **Harbor 交付打包器（`scripts/package_result.py`）**
   - 自动盘点 `/app/output/` 真实落盘文件并校验大小与 SHA-256，保留 `case_id` 及 `case.json` 全部 `output_contract` 字段，诚实记录 `status`、溯源映射、修改日志与不确定性/限制说明。

---

## 三、好效果（本地验证与边界声明）

正式三案例得分与对照增益由评测平台官方 Harness 独立运行产生，本提交**不虚构任何平台跑分**。提交前已在隔离临时工作区（`work/test_runs/`，未污染提交目录）完成 6 组端到端与对抗验证：

1. **端到端源数据成图 + 无损换刊编辑**：基于合成示例 `sample_expression.csv` 生成分组柱状图（含个体重复散点、Mean ± SD 误差线、SVG/PDF/PNG 与 `provenance_map.json`），6 类检查点全部 `pass`；通过 `edit_figure.py --mode spec` 切换至 `nature` 期刊模板后，验证 `raw_data_untouched: true` 且 6/6 图元数值零漂移。
2. **多面板 + Excel 多 Sheet + 中文 CJK + 空值异常处理**：构建包含折线误差带、火山图、箱线图（含显著性括号）与 `RdBu_r` 热图的 2×2 中文多面板图，正确记录并跳过 1 行 `NA` 异常记录，自动启用已安装中文字体无乱码，热图深浅格文字自适应高对比度，全部通过 `--strict` 严格审计。
3. **分层机制示意图 + SVG 直编保真**：构建 3 细胞区室 + 5 实体 + 5 因果边（激活/抑制/转运）的分层 SVG 示意图并渲染 PDF/PNG；通过 `edit_figure.py --mode svg` 完成标题改写、配色同步替换、字体统一、批注叠加与 `viewBox` 扩展，验证原始 SVG 未被修改且 `data_geometry_preserved: true`、`unmatched_operations: []`。
4. **PDF 文献检索渲染与 Harbor 契约打包**：验证 `inspect_case.py`、`extract_pdf_source.py`（关键词跨页检索 + 页面 PNG 渲染）与 `package_result.py`（自动识别并校验自定义 `output_contract` 字段）全链路跑通。
5. **对抗缺陷拦截测试**：向审计器注入文字转曲（`svg.fonttype='path'`）、篡改绘图数值与源表不符、缺失科学实体及空白 PNG 渲染，确认 `audit_figure.py --strict` 全部准确捕获并以非零状态码拦截。
6. **提交包合规预检**：确认 `outputs/` 内全部文件均为白名单 UTF-8 文本格式、零二进制/图片/缓存/软链/密钥，文件数与体积远低于 Harbor 上限。

### 适用范围与诚实边界
- 若外部输入 SVG 的文字已被预先转为 `<path>` 轮廓，`--mode svg` 无法直接编辑原文字节点，需基于源数据重建或显式声明限制；
- 若输入 PDF 为纯扫描件无文本层，需结合页面渲染图视觉核查或 OCR 并在 `result.json["uncertainty_and_limits"]` 中如实披露；
- 若运行环境未安装外部 SVG 光栅化工具，`build_schematic_svg.py` 会自动切换至 spec 等价 Matplotlib 矢量渲染并如实标注 `render_backend`。
