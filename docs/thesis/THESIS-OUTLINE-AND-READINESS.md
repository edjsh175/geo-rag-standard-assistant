# 毕业论文写作大纲与答辩就绪度映射（`THESIS-OUTLINE-AND-READINESS`）

- **论文题目**：《结合知识检索与 WebGIS 的建设项目选址合规审查系统设计与实现》
- **对应代码分支**：`chore/foundation-cleanup-v1`
- **对应实验报告**：[EXPERIMENTS-REPORT.md](./EXPERIMENTS-REPORT.md)

---

## 一、六章论文完整目录大纲（代码与图表 1:1 映射）

### 第 1 章 绪论
- **1.1 研究背景与意义**：建设项目选址合规审查中“政策法规文本”与“GIS 空间计算”割裂的行业痛点。
- **1.2 国内外研究现状**：传统 WebGIS 空间分析系统、大语言模型 RAG 知识问答、GeoAI 智能体（Tool-Use + 幻觉抑制）。
- **1.3 本文主要研究内容与创新点**：
  1. **省-市-区三级空间适用性过滤机制（`StandardApplicability`）**：在检索前通过 PostGIS 空间包含关系（`510000 四川省 → 510100 成都市 → 510116 双流区`，并与同省 `510700 绵阳市` 严格隔离）精确过滤国标与地方标准，24 条纯法规原文显式/隐式区域查询实测表明：Top-5 命中率由 `91.67%` 提升至 `100.0%`，MRR 由 `0.8576` 提升至 `1.0000`，跨区误召回率由 `44.17%`（53/120）降至 `0.0%`（0/120）；
  2. **证据溯源 + 数值-原文一致性双层守卫（`ParameterGroundingGuard`）与服务端 `geometry_ref` 句柄**：执行 `create_buffer` 等规范驱动算子时既校验 `source_evidence_id` 存在性，又确定性核验 `distance_m` 数值真实出现在所绑定法规原文中（防假 ID 与防错填退距双层 fail-close）；引入 `GeometryRefStore` 句柄池与 `ST_Union` 同类要素聚合缓冲，消除 LLM 搬运大段 GeoJSON 坐标与 100m 简化失真（容差收紧至 `0.00001°` ≈ 1m）；
  3. **可审计双证据 WebGIS 合规审查闭环与 MCP 生态扩展**：将规范条文证据与 PostGIS 确定性面积/占比计算事实共同纳入 `EvidenceLedger`，在 2D OpenLayers 双模式工作台实现黄/红/绿三层可视化与结构化指标面板联动，并通过轻量 `geoai-compliance-mcp`（JSON-RPC 2.0 stdio + FastMCP 可选桥接）实现向外部通用 Agent 开放。
- **1.4 论文组织结构**

### 第 2 章 相关理论与关键技术
- **2.1 混合检索与空间适用性过滤**：PostgreSQL + pgvector 向量检索、Hybrid Retrieval 与行政区划层级约束。
- **2.2 PostGIS 空间算子与测地/投影面积计算**：`ST_Buffer`（`geography`）、`ST_Intersection`、`ST_Difference`、`ST_Area` 与 CGCS2000 高斯-克吕格投影（`EPSG:4543`）精度分析。
- **2.3 智能体编排与受控空间查询（GeoSQL）**：LangGraph StateGraph、Browser Continuation 暂停/恢复协议、白名单 AST 校验。
- **2.4 WebGIS 矢量可视化技术**：OpenLayers 2D 矢量渲染、稳定三层引用（`file_ref` / `layer_ref` / `feature_ref`）。

### 第 3 章 系统需求分析与总体架构设计
- **3.1 建设项目选址合规审查业务建模**：4 类核心空间合规原语（安全退距缓冲 / 红线压占避让 / 服务半径覆盖 / 多约束叠加选址）。
- **3.2 系统总体分层架构**（直接引用 [SYSTEM-ARCHITECTURE-AND-DOMAINS.md](../architecture/SYSTEM-ARCHITECTURE-AND-DOMAINS.md)）：
  - 四大能力域：规范知识检索域、空间数据管理域、空间合规分析域、WebGIS 可视化控制域；
  - 前后端单一状态真源与 2D/3D 边界收敛策略。
- **3.3 数据库与空间数据表设计**：
  - 规范知识库：`policy_chunks`、`standard_applicability`；
  - 空间底图库：`spatial_regions`、`spatial_control_features`（[20261126_spatial_control_features.sql](../../Backend/migrations/20261126_spatial_control_features.sql)）。

### 第 4 章 核心模块详细设计与实现
- **4.1 规范知识检索与空间适用性模块**：`standard_applicability.py`、`standard_scope_sql.py` 与 `ingest_mvp_standards.py`。
- **4.2 受控 GeoSQL 与 PostGIS 合规分析引擎**：
  - `schema_catalog.py` / `validator.py` / `compiler.py` 白名单与默认列回退机制；
  - `spatial_service.py` 测地缓冲与叠加面积/占比/净用地计算；
  - `tool_runtime.py` 中 `source_evidence_id` 存在性校验与 Evidence Ledger 双绑定。
- **4.3 前端双模式 2D 选址合规工作台实现**（直接引用 [FRONTEND-COMPLIANCE-WORKBENCH-DESIGN.md](../architecture/FRONTEND-COMPLIANCE-WORKBENCH-DESIGN.md)）：
  - 「文档检索 / 合规审查」双模式渐进式交互（`App.tsx`）；
  - 纯投影器 `projectComplianceReview.ts`（无平行状态机）与摘要富文本清洗；
  - 分组图层面板 `GroupedLayerPanel.tsx`（黄/红/绿预设配色）与右侧 `ComplianceResultPanel.tsx`。

### 第 5 章 系统测试与实验分析
- **5.1 实验环境与数据来源声明**：公开法规标准（《公路安全保护条例》《铁路安全管理条例》《成都市河道管理条例实施办法》及本地 324 份标准语料审计结果 [STANDARDS-CORPUS-AUDIT.md](../prd/STANDARDS-CORPUS-AUDIT.md)）+ 成都市双流区（`510116`）公开 OSM 路网水系（`OSM_PUBLIC`）+ 脱敏仿真拟建地块与生态红线（`SYNTHETIC_DEMO`），严格遵守涉密数据红线。
- **5.2 省-市-区三级空间适用性检索消融实验**（直接引用 [EXPERIMENTS-REPORT.md](./EXPERIMENTS-REPORT.md) 实验一：纯公开法规原文 24 条显式/隐式查询下，Hit@5 `91.67% → 100.0%`、MRR `0.8576 → 1.0000`、跨省/跨市误召回率 `44.17% → 0.0%`）。
- **5.3 工具执行边界与选址合规单约束/多约束场景实验**（直接引用实验二：假 ID 与错填退距 `distance_m=88` 双层 100% 拦截、`geometry_ref` 句柄流转；单约束冲突 `25.08%`、单约束合规 `0.0%`、双约束叠加 `37.59%`）。
- **5.4 GIS 测地与 CGCS2000 投影面积精度对比**（直接引用实验三：最大相对误差 `0.0903%`）。
- **5.5 系统工程回归测试**：后端 `630/630` pytest 全绿（含 `geometry_ref`、数值原文守卫与 `geoai-compliance-mcp` 适配器）、前端 `77/77` 单测与 `vite build` 全绿。

### 第 6 章 总结与展望
- **6.1 工作总结**
- **6.2 不足与未来展望**：多约束自动并行求解、更多省级强制规划规范扩展、3D Cesium 审查视图对齐。

---

## 二、答辩高频问题预判与标准应答

1. **Q：你的系统和“大模型直接调 GIS 工具”有什么本质区别？**
   - A：四层可审计约束：① 检索前通过省-市-区三级 `StandardApplicability` 空间过滤消除跨区地标误召回（24 条纯原文查询实测 `44.17% → 0.0%`，Hit@5 `91.67% → 100%`）；② 执行 `create_buffer` 时既校验 `source_evidence_id` 存在性，又通过 `ParameterGroundingGuard` 确定性核验 `distance_m` 数值真实出现在绑定原文中（假 ID 与错填参数双层 100% fail-close）；③ 通过服务端 `geometry_ref` 句柄与 `ST_Union` 聚合避免 LLM 搬运坐标与失真；④ 最终报告受 `EvidenceLedger` + `PublicationBoundary` 约束，确保法规依据与 PostGIS 确定性面积事实双绑定。
2. **Q：为什么用 PostGIS `geography` 而不是直接把全国数据投影成平面？**
   - A：本项目面向跨省份、跨 3°/6° 分带的全国合规审查，单一平面投影会造成跨带严重变形；实验三在成都市双流区实测表明，WGS84 `geography` 测地面积与法定 `CGCS2000 / EPSG:4543` 投影面积最大相对误差仅 `0.0903%`（远低于 `0.5%`），兼顾全国通用性与区县级精度。
3. **Q：你们用的规划红线数据涉密吗？**
   - A：完全不涉密。政策标准全部来自公开法律法规与地方标准，道路水系采用公开 OpenStreetMap 数据（`OSM_PUBLIC`），生态红线与拟建地块采用人工构造的脱敏仿真样区数据（`SYNTHETIC_DEMO`），并在数据库 `source_dataset` 字段与论文数据来源章节中显式声明。
