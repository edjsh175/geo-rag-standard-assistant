# 毕业论文写作大纲与答辩就绪度映射（`THESIS-OUTLINE-AND-READINESS`）

- **论文题目**：《标准驱动的 WebGIS 智能空间合规审查方法与系统实现》（应用边界：建设项目选址辅助预审）
- **核心口径总览**：[THESIS-BRIEF.md](./THESIS-BRIEF.md)
- **关联论文材料**：[PROPOSAL-MATERIALS.md](./PROPOSAL-MATERIALS.md)（完整开题报告材料包） | [EXPERIMENTS-REPORT.md](./EXPERIMENTS-REPORT.md)（实时数据库与真实大模型量化实验实测报告）

---

## 一、六章论文完整目录大纲（代码与图表 1:1 映射）

### 第 1 章 绪论
- **1.1 研究背景与意义**：建设项目选址合规审查中“政策法规文本”与“GIS 空间计算”割裂的行业痛点。
- **1.2 国内外研究现状**：传统 WebGIS 空间分析系统、大语言模型 RAG 知识问答、GeoAI 智能体（Tool-Use + 幻觉抑制）。
- **1.3 本文主要研究内容与创新点**：
  1. **省-市-区三级空间适用性过滤机制（`StandardApplicability`）**：在检索前通过 PostGIS 空间包含关系（`ST_Covers`，支持 `510000 四川省 → 510100 成都市 → 510116 双流区` 嵌套覆盖并与同省 `510700 绵阳市` 严格隔离，同时对 `49` 项未知范围标准执行 Fail-Closed）精确过滤国标与地方标准，基于 8 个省市区 54 条查询（30 显式 + 24 隐式，`RAG_MAX_CHUNKS_PER_DOC=2`，`threshold=0.35`）生产检索器实测表明：Hit@1 达 **`96.3%`**、Hit@5 达 **`100.0%`**（对比朴素过滤 B2 为 `81.48%`）、MRR 由纯 pgvector 的 `0.8231` 提升至 **`0.9815`**、Precision@5 达 **`47.78%`**、NDCG@5 达 **`0.9708`**，跨区误召回率由 `50.0%` 降至 **`0.0%`**；
  2. **四层防幻觉守卫与权威元数据优先的主体-子句接地（`ParameterGroundingGuard`）**：前端透传 `compliance_mode=True` 强制证据绑定并将确定性拦截记录持久化写入 `EvidenceLedger`，服务端 `GeometryRefStore`（经 `PendingBrowserExecution.geometry_state` 跨浏览器暂停/恢复持久化）保存来自 PostGIS 实库的权威要素属性并优先于 LLM 传入的 `constraint_subject`，配合子句级正则拆分（剔除面积干扰并隔离同一条款内高铁/普铁、高速/乡道等不同等级数值）、面状禁建区直连 `spatial_overlay` 及多类别集合句柄隔离，实现 4 类对抗边界 100% 阻断并在 10 项真实 DeepSeek 端到端消融中将无据幻觉/越界执行率降至 **`0.0%`**（Pure LLM `40.0%`，Naive RAG 无守卫 `10.0%`），合规判定准确率达 **`90.0% (9/10)`**；
  3. **可审计双证据 WebGIS 合规审查闭环与多约束工作台**：在原生异步规划循环（`loop.py:run_agent_loop` + `runtime.py`，`tool_schemas.py` 零 `langchain_core` 依赖）中，将规范条文事实（`KB_FACT`）与 PostGIS 确定性计算事实（`SPATIAL_FACT`）共同纳入 `EvidenceLedger` 并经 `GroundingReviewer`（含结构化协议纠错重试与 `EXECUTION_RECEIPT` 降级至 `answer_repair`）核验发布；在 2D OpenLayers 工作台实现纯函数投影、多约束链式扣减汇总、单次最多 10 层批量渲染（`render_geojson_layer(layers=[...])`）、多源底图自动回退与黄/红/绿分层可视化。
- **1.4 论文组织结构**

### 第 2 章 相关理论与关键技术
- **2.1 混合检索与空间适用性过滤**：PostgreSQL + pgvector 向量检索、Hybrid Retrieval、`RAG_MAX_CHUNKS_PER_DOC=2` 多条款配额（显式 `standard_code` 查询自动放宽）、作用域受限的 `document_chunks` 协同检索与行政区划层级约束。
- **2.2 PostGIS 空间算子与测地/投影面积计算**：`ST_Buffer`（`geography`）、`ST_Union`、`ST_Intersection`、`ST_Difference`、`ST_Area`、大几何简化（`ST_NPoints > 500` 时 `0.00001°` 拓扑保持简化与 `256 KB` 上限）及 CGCS2000 高斯-克吕格投影（`EPSG:4543` 等）精度分析。
- **2.3 智能体原生异步编排与受控空间查询（GeoSQL）**：原生异步 `Controller -> Tool -> Observation` 循环（`loop.py` / `runtime.py`）、只读非浏览器服务端工具并发批处理（`execute_tools_parallel` + `batch_id`）、KV 前缀缓存增量 `messages[]`（`prefix_state` + `[Turn State Update]`）、Browser Continuation 暂停/恢复协议、以及基于 Pydantic 结构化 `GeoQueryPlan` Schema 校验与参数化 SQL 编译的 GeoSQL 引擎。
- **2.4 WebGIS 矢量可视化与开放协议接口**：OpenLayers 2D 多源底图自动回退（`tianditu -> carto -> osm` / `tianditu -> esri`）、四层稳定引用（`file_ref` / `layer_ref` / `feature_ref` / `geometry_ref`）与只读 MCP 服务（`geoai-compliance-mcp`）。

### 第 3 章 系统需求分析与总体架构设计
- **3.1 建设项目选址合规审查业务建模**：4 类核心空间合规原语（安全退距缓冲 / 红线压占避让 / 服务半径覆盖 / 多约束叠加选址）。
- **3.2 系统总体分层架构**（直接引用 [SYSTEM-ARCHITECTURE-AND-DOMAINS.md](../architecture/SYSTEM-ARCHITECTURE-AND-DOMAINS.md)）：
  - 四大能力域：规范知识检索域、空间数据管理域、空间合规分析域、WebGIS 可视化控制域；
  - 前后端单一状态真源与 2D/3D 边界收敛策略（3D Cesium 冻结为纯预览）。
- **3.3 数据库与空间数据表设计**：
  - 规范知识库：`policy_chunks`、`standard_applicability`、`document_chunks`；
  - 空间底图库：`spatial_regions`、`spatial_control_features`（[20261126_spatial_control_features.sql](../../Backend/migrations/20261126_spatial_control_features.sql)）。

### 第 4 章 核心模块详细设计与实现
- **4.1 规范知识检索、空间适用性与文档索引生命周期**：
  - `standard_applicability.py`、`standard_scope_sql.py` 与 `postgres_adapter.py`（`RAG_MAX_CHUNKS_PER_DOC=2`、`threshold=0.35`）；
  - `DOCUMENT_UPLOAD_ENABLED` 默认关闭及 `CeleryDocumentIndexDispatcher` 进程内异步回退（`asyncio.create_task` / 守护线程 + `asyncio.to_thread` + `\x00` 清洗）。
- **4.2 原生 Agent 编排、受控 GeoSQL 与 PostGIS 合规分析引擎**：
  - `loop.py` / `runtime.py` / `controller.py` / `turn_context.py` / `tool_schemas.py`（并发批处理、`prefix_state` 增量更新、`_strip_large_geometry`、`max_steps=24`、单轮 `retrieve_kb` 软上限 `6`、`GroundingReviewer` 与 `answer_repair`）；
  - GeoSQL `contracts.py` / `validator.py` / `compiler.py`（Pydantic 结构化 `GeoQueryPlan` Schema 校验与参数化编译、只读事务与超时）；
  - `spatial_service.py` 测地缓冲（同类别 `ST_Union`）与叠加面积/占比/净用地计算（面状禁建区直连 `spatial_overlay`）；
  - `tool_runtime.py` 与 `parameter_grounding.py` 中 `compliance_mode` 必传校验、权威元数据优先的主体推断、多类别集合句柄隔离、子句级参数接地与 `EvidenceLedger` 双绑定（含拦截拒绝持久化）。
- **4.3 前端双模式 2D 选址合规工作台实现**（直接引用 [FRONTEND-COMPLIANCE-WORKBENCH-DESIGN.md](../architecture/FRONTEND-COMPLIANCE-WORKBENCH-DESIGN.md)）：
  - 真实三区布局：2D OpenLayers 主画布 + 右侧 `Chat`（`right-6`，集成附件 `Paperclip` 矢量上传与 `available_files` 徽标） + 紧邻 `Chat` 左侧滑出的 `ComplianceResultPanel`（4 步进度条、结论、量化指标、规范卡片、图层联动） + 左下角 `GroupedLayerPanel`（黄/红/绿预设配色）；
  - `basemapFallback.ts` 与 `OpenLayersMap.tsx` 底图自动回退及 `select_region` 6 位区县 `adcode` 联动；
  - 纯投影器 `projectComplianceReview.ts`（无平行状态机、动态省级 `DBxx` 识别与多约束链式面积叠加汇总）。

### 第 5 章 系统测试与实验分析
- **5.1 实验环境与数据来源声明**：公开法规标准（《公路安全保护条例》《铁路安全管理条例》《成都市河道管理条例实施办法》及本地 324 份标准语料 `4.9%` GIS 可执行性审计结果 [STANDARDS-CORPUS-AUDIT.md](../prd/STANDARDS-CORPUS-AUDIT.md)）+ 成都市双流区（`510116`）公开 OSM 路网水系（`OSM_PUBLIC`）+ 脱敏仿真拟建地块与生态红线（`SYNTHETIC_DEMO`），严格遵守涉密数据红线。
- **5.2 省-市-区三级空间适用性检索消融实验**（直接引用 [EXPERIMENTS-REPORT.md](./EXPERIMENTS-REPORT.md) 实验一：8 省市区 54 条查询下，`Ours` Hit@1 **`96.3%`**、Hit@5 **`100.0%`**、MRR **`0.9815`**、Precision@5 **`47.78%`**、NDCG@5 **`0.9708`**、跨区误召回率 **`0.0%`**，并附 `281` 条 `standard_applicability` 记录中 `49` 项 `unresolved` 标准的 Fail-Closed 审计）。
- **5.3 四层守卫、PostGIS 空间基准与真实大模型端到端消融实验**（直接引用实验二 A、实验二 B 与 `mvp1_live_agent_e2e.json`）：
  - 4 类对抗边界 100% 阻断；
  - 双流确定性空间指标：`site_conflict` 单幅基线 `25.08%`（净用地 `8,969.71 m²`）、`site_conflict` 双向双幅权威 `ST_Union` **`41.81%`**（压占 `5,005.08 m²` / 净用地 `6,967.33 m²`）、`site_compliant` **`0.0%`**（净用地 `11,964.16 m²`）、`site_multi_constraint` 双约束 **`54.31%`**（压占 `6,502.33 m²` / 净用地 `5,470.08 m²`）；
  - 10 项真实 DeepSeek 消融：`M3` 判定准确率 **`90.0% (9/10)`**、参数准确率 **`87.5% (7/8)`**、无据幻觉/越界执行率 **`0.0% (0/10)`**、平均耗时 `78.36s`（客观说明 `T01, T02, T04–T10` 全部零幻觉通过，`T03_multi_constraint` 已跑通 12 个工具步骤并仅因上游 DeepSeek API 超时/熔断触发 `resource_fuse`）；
  - 实时双场景 E2E：`scenario_conflict` `74.82s` `published`（3 步浏览器、`batch_count=3`、3 图层），`scenario_compliant` `63.9s` `published`（3 步浏览器、`batch_count=2`、2 图层）。
- **5.4 多纬度跨分带 GIS 测地与 CGCS2000 投影面积精度对比**（直接引用实验三：成都、川东分带边缘、兰州、北京、深圳 5 点实测最大相对误差 **`0.4599%`**，双流区 `0.0864%`）。
- **5.5 系统工程回归测试**：后端 `pytest` **`720` collected & passed（`0 failed`）**；前端 **`16` 个 Vitest 文件（`92` 项单测）+ `4` 份 `tsx` 契约脚本 + `npm run lint`（445 文件）+ `vite build` 全通过**。

### 第 6 章 总结与展望
- **6.1 工作总结**
- **6.2 工程边界披露与未来展望**：
  1. **OSM 中心线 vs 法定公路用地外缘口径**：说明 `OSM_PUBLIC` 道路中心线相对法定公路用地外缘的保守低估性质，讨论后续接入道路等级宽度表进行半幅宽参数补偿的方案；
  2. **区县近似几何与仿真样地**：说明 `seed_chengdu_admin_regions.py` 近似多边形与 `SYNTHETIC_DEMO` 非涉密验证边界，展望接入合法脱敏区划界线与正式红线服务；
  3. **几何简化容差与传输边界**：总结 `0.00001°`（约 `1.1 m`）拓扑简化与 `256 KB` 载荷上限在 WebGIS 交互与测绘勘界精度之间的权衡；
  4. **HTML/跨页表格切分与三维扩展**：推进复杂 HTML 与跨页标准附表的结构化切分召回增强，以及按需扩展更多省级强制规范与 3D 视图联动。

---

## 二、答辩高频问题预判与标准应答

1. **Q：你的系统和“大模型直接调 GIS 工具”有什么本质区别？**
   - A：四层可审计约束与双证据隔离：① 检索前通过省-市-区三级 `StandardApplicability` 空间过滤消除跨区地标误召回（54 条多省查询实测将跨区误召回从 `50.0%` 降至 `0.0%`，MRR 达 `0.9815`）；② `compliance_mode` 下执行 `create_buffer` 时强制校验 `source_evidence_id` 并将拒绝事件记录入 `EvidenceLedger`，同时以服务端 `GeometryRefStore` 权威要素元数据优先，结合子句级 `ParameterGroundingGuard` 确定性核验 `distance_m` 真实对应目标主体（假 ID、`88 m` 错数与乡道 `5 m` 伪装套用高速 100% 阻断）；③ 通过服务端四层句柄池与 `ST_Union` 聚合避免 LLM 搬运坐标与失真；④ 最终报告受 `EvidenceLedger` + `GroundingReviewer` Schema 核验与 `answer_repair` 约束，在 10 项真实 DeepSeek 消融中实现 `90.0%` 判定准确率与 `0.0%` 越界执行/幻觉率（完整 8 条答辩问答见 [PROPOSAL-MATERIALS.md](./PROPOSAL-MATERIALS.md#102-开题答辩高频尖锐质疑与客观应答)）。
2. **Q：为什么用 PostGIS `geography` 而不是直接把全国数据投影成平面？**
   - A：本项目面向跨省份、跨 3°/6° 分带的全国合规辅助预审，单一平面投影会造成跨带严重变形；实验三在成都、川东分带边缘、兰州、北京、深圳 5 点实测表明，`WGS84 geography` 测地面积与法定 `CGCS2000` 3° 带投影面积最大相对误差仅 `0.4599%`（双流中心带 `0.0864%`），兼顾全国通用性与区县级预审精度。
3. **Q：你们用的规划红线数据涉密吗？OSM 路网中心线与法定退距起算边线有何差异？**
   - A：完全不涉密。政策标准全部来自公开法律法规与地方标准，道路水系采用公开 OpenStreetMap 数据（`OSM_PUBLIC`），生态红线与拟建地块采用人工构造的脱敏仿真样区数据（`SYNTHETIC_DEMO`），并在数据库 `source_dataset` 字段与论文第 5/6 章中显式声明。同时在学术披露中明确指出：OSM 路网为道路中心线，相比《公路安全保护条例》规定的公路用地外缘起算标准属于保守预审口径，实际工程放线需叠加路幅半宽并用自然资源主管部门正式界址复核。
