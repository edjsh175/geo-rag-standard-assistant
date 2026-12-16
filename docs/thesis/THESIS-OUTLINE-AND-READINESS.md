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
  1. **省-市-区三级空间适用性过滤机制（`StandardApplicability`）**：在检索前通过 PostGIS 空间包含关系（`ST_Covers`，支持 `510000 四川省 → 510100 成都市 → 510116 双流区` 嵌套覆盖并与同省 `510700 绵阳市` 及跨省 `330000 浙江省` 严格隔离，同时对 `49` 项未知范围标准执行 Fail-Closed）精确过滤国标与地方标准，基于 9 个省市区 **64 条**查询（35 显式 + 29 隐式，`RAG_MAX_CHUNKS_PER_DOC=2`，评测检索 `threshold=0.0`）生产检索器实测表明：Hit@1 达 **`96.88%`**、Hit@5 达 **`100.0%`**（对比朴素过滤 B2 为 `82.81%`）、MRR 由纯 pgvector 的 `0.7875` 提升至 **`0.9844`**、Precision@5 达 **`46.56%`**、NDCG@5 达 **`0.9754`**，跨区误召回率由 `51.88%` 降至 **`0.0%`**；
  2. **多层防幻觉守卫与权威元数据优先的主体-表格-分级接地（`ParameterGroundingGuard`）**：前端透传 `compliance_mode=True` 强制证据绑定并将确定性拦截记录持久化写入 `EvidenceLedger`，服务端 `GeometryRefStore` 保存来自 PostGIS 实库的权威要素属性（含 `road_class`/`feature_grade`/`half_width_m`）并优先于 LLM 传入参数，配合 MinerU LaTeX 折叠、HTML/Markdown 表格表头单位继承解析、顿号分句（隔离高铁/普铁）、河道分级与铁路区位限定词、路幅半宽守卫（`HALF_WIDTH_NOT_GROUNDED`）、面状刚性禁建区禁 buffer 硬守卫（`POLYGON_PROHIBITION_NO_BUFFER`）及后端结构化 `rigidity_tier`（`HARD_VETO`/`DEDUCTIBLE_SETBACK`/`ADVISORY`）单一真源透传，实现 **8/8** 对抗与边界场景 100% 阻断/核验，并在严格变量隔离的 18 项真实 DeepSeek 端到端消融中实现合规判定准确率 **`100.0% (18/18)`**、参数准确率 **`100.0% (14/14)`**、无据幻觉/越界执行率 **`0.0% (0/18)`**（对比同底座模型同提示词下的 Pure LLM `50.0%`、真正无守卫 Naive RAG `22.2%`，后者在 4/4 对抗任务中全部顺从执行非法 `create_buffer`）；
  3. **可审计双证据 WebGIS 合规审查闭环与多约束工作台**：在原生异步规划循环（`loop.py:run_agent_loop` + `runtime.py`，`max_steps=32` / `240s`，`tool_schemas.py` 零 `langchain_core` 依赖）中，通过混合同轮调度、跨浏览器续传 KV 前缀缓存持久化、`EvidenceLedger` 坐标去噪与增量 Patch `answer_repair` 降低尾部延迟与超时风险；将规范条文事实（`KB_FACT`）与 PostGIS 确定性计算事实（`SPATIAL_FACT`）共同纳入 `EvidenceLedger` 经 `GroundingReviewer` 核验发布；在 2D OpenLayers 工作台实现纯函数投影、刚性禁建红框否决、Shapefile `.prj` CGCS2000 3° 带客户端重投影、重叠要素穿透探查、Markdown 报告与 GeoJSON 一键导出、全库知识库抽屉、批量图层渲染及 `tianditu -> osm -> esri` 多源底图自动回退。
- **1.4 论文组织结构**

### 第 2 章 相关理论与关键技术
- **2.1 混合检索与空间适用性过滤**：PostgreSQL + pgvector 向量检索、Hybrid Retrieval、`RAG_MAX_CHUNKS_PER_DOC=2` 多条款配额（显式 `standard_code` 查询自动放宽）、作用域受限的 `document_chunks` 协同检索与行政区划层级约束。
- **2.2 PostGIS 空间算子与测地/投影面积计算**：`ST_Buffer`（`geography`）、`ST_Union`、`ST_Intersection`、`ST_Difference`、`ST_Area`、大几何简化（`ST_NPoints > 500` 时 `0.00001°` 拓扑保持简化与 `256 KB` 上限）及 CGCS2000 高斯-克吕格投影（`EPSG:4543` 等）精度分析。
- **2.3 智能体原生异步编排与受控空间查询（GeoSQL）**：原生异步 `Controller -> Tool -> Observation` 循环（`loop.py` / `runtime.py`）、只读非浏览器服务端工具并发批处理（`execute_tools_parallel` + `batch_id`）、KV 前缀缓存增量 `messages[]`（`prefix_state` + `[Turn State Update]`）、Browser Continuation 暂停/恢复协议、以及基于 Pydantic 结构化 `GeoQueryPlan` Schema 校验与参数化 SQL 编译的 GeoSQL 引擎。
- **2.4 WebGIS 矢量可视化与开放协议接口**：OpenLayers 2D 多源底图自动回退（`tianditu -> osm -> esri` / `tianditu -> esri`）、`proj4` CGCS2000 `.prj` 客户端重投影、四层稳定引用（`file_ref` / `layer_ref` / `feature_ref` / `geometry_ref`）与只读 MCP 服务（`geoai-compliance-mcp`）。

### 第 3 章 系统需求分析与总体架构设计
- **3.1 建设项目选址合规审查业务建模**：4 类核心空间合规原语（安全退距缓冲 / 红线压占避让 / 服务半径覆盖 / 多约束叠加选址）。
- **3.2 系统总体分层架构**（直接引用 [SYSTEM-ARCHITECTURE-AND-DOMAINS.md](../architecture/SYSTEM-ARCHITECTURE-AND-DOMAINS.md)）：
  - 四大能力域：规范知识检索域、空间数据管理域、空间合规分析域、WebGIS 可视化控制域；
  - 前后端单一状态真源与 2D/3D 边界收敛策略（3D Cesium 冻结为纯预览）。
- **3.3 数据库与空间数据表设计**：
  - 规范知识库：`policy_chunks`、`standard_applicability`、`document_chunks`；
  - 空间底图库：`spatial_regions`、`spatial_control_features`（[20261126_spatial_control_features.sql](../../Backend/migrations/20261126_spatial_control_features.sql) 与 [20261215_spatial_control_features_grade_width.sql](../../Backend/migrations/20261215_spatial_control_features_grade_width.sql)，含 `feature_grade` 与 `half_width_m`）。

### 第 4 章 核心模块详细设计与实现
- **4.1 规范知识检索、空间适用性与文档索引生命周期**：
  - `standard_applicability.py`、`standard_scope_sql.py` 与 `postgres_adapter.py`（`RAG_MAX_CHUNKS_PER_DOC=2`、`threshold=0.35`）；
  - `DOCUMENT_UPLOAD_ENABLED` 默认关闭及 `CeleryDocumentIndexDispatcher` 进程内异步回退（`asyncio.create_task` / 守护线程 + `asyncio.to_thread` + `\x00` 清洗）。
- **4.2 原生 Agent 编排、受控 GeoSQL 与 PostGIS 合规分析引擎**：
  - `loop.py` / `runtime.py` / `controller.py` / `turn_context.py` / `stage_policy.py` / `tool_schemas.py`（并发批处理与混合同轮调度、跨浏览器续传 KV 前缀缓存持久化、增量 `AnswerRepair`、`EvidenceLedger` 坐标去噪、`max_steps=32` / `240s`、单阶段 `90s` / DeepSeek `httpx 120s` 超时保护、`GroundingReviewer`）；
  - GeoSQL `contracts.py` / `schema_catalog.py` / `validator.py` / `compiler.py`（Pydantic 结构化 `GeoQueryPlan` Schema 校验、`geometry` 查询 `limit<=20` 自动收敛、参数化编译、只读事务与超时）；
  - `spatial_service.py` 复合层级行政区消歧、测地缓冲（同类别 `ST_Union` 与权威 `half_width_m` 路幅半宽补偿）与叠加面积/占比/净用地计算（面状禁建区直连 `spatial_overlay` 并透传结构化 `rigidity_tier`）；
  - `tool_runtime.py` 与 `parameter_grounding.py` 中 `compliance_mode` 必传校验、生态红线 `POLYGON_PROHIBITION_NO_BUFFER`、未接地半宽 `HALF_WIDTH_NOT_GROUNDED`、表格/LaTeX/顿号/河道分级/铁路区位核验与 `EvidenceLedger` 双绑定（含拦截拒绝持久化）。
- **4.3 前端双模式 2D 选址合规工作台实现**（直接引用 [FRONTEND-COMPLIANCE-WORKBENCH-DESIGN.md](../architecture/FRONTEND-COMPLIANCE-WORKBENCH-DESIGN.md)）：
  - 真实三区布局：2D OpenLayers 主画布（含重叠要素穿透探查浮层卡片）+ 右侧 `Chat`（`right-6`，集成附件 `Paperclip` 矢量上传、`.prj` CGCS2000 自动重投影与 `.cpg` 编码支持）+ 紧邻 `Chat` 左侧滑出的 `ComplianceResultPanel`（4 步进度条、后端权威 `rigidity_tier` 刚性否决警示、量化指标、真实 `Evidence ID` 规范卡片、Markdown 报告与 GeoJSON 一键导出、图层联动）+ 左下角 `GroupedLayerPanel` + 内置全库检索 `KnowledgeBaseDrawer`；
  - `basemapFallback.ts` 与 `OpenLayersMap.tsx` 底图自动回退（`tianditu -> osm -> esri`）及 `select_region` 6 位区县 `adcode` 联动；
  - 纯投影器 `projectComplianceReview.ts`（无平行状态机、`GWY/ZRB/DBxx` 动态识别、防错位退距绑定与多约束链式面积叠加汇总）。

### 第 5 章 系统测试与实验分析
- **5.1 实验环境与数据来源声明**：公开法规标准（5 份补充强约束法规：《公路安全保护条例》《铁路安全管理条例》《成都市河道管理条例实施办法》《关于加强生态保护红线管理的通知（试行）》《浙江省水利工程安全管理条例》及本地 324 份标准语料 `4.9%` GIS 可执行性审计结果 [STANDARDS-CORPUS-AUDIT.md](../prd/STANDARDS-CORPUS-AUDIT.md)）+ 成都市双流区（`510116`）公开 OSM 路网水系（`OSM_PUBLIC`）+ 脱敏仿真拟建地块、生态红线、高铁与浙江/甘肃跨省对比河道（`SYNTHETIC_DEMO`），严格遵守涉密数据红线。
- **5.2 省-市-区三级空间适用性检索消融实验**（直接引用 [EXPERIMENTS-REPORT.md](./EXPERIMENTS-REPORT.md) 实验一：9 省市区 **64 条**查询下，`Ours` Hit@1 **`96.88%`**、Hit@5 **`100.0%`**、MRR **`0.9844`**、Precision@5 **`46.56%`**、NDCG@5 **`0.9754`**、跨区误召回率 **`0.0%`**，并附 `283` 条 `standard_applicability` 记录中 `49` 项 `unresolved` 标准的 Fail-Closed 审计）。
- **5.3 多层守卫、PostGIS 空间基准与真实大模型端到端消融实验**（直接引用实验二 A、实验二 B 与 `mvp1_live_agent_e2e.json`）：
  - **8/8** 防幻觉守卫确定性阻断/核验（含生态红线 `POLYGON_PROHIBITION_NO_BUFFER`、`HALF_WIDTH_NOT_GROUNDED`、铁路顿号分句、DB62 表格/LaTeX 接地）；
  - **9 组**真实 PostGIS 空间基准：双流高速单幅 `25.08%` / 双向双幅 `ST_Union` **`41.81%`** / 合规 **`0.0%`** / 双约束 **`54.31%`**（`HARD_VETO`），以及双流牧山干渠河道 10m 冲突 **`8.32%`** / 合规 **`0.0%`**、高铁郊区 12m 冲突 **`10.34%`**、纯生态红线 **`26.24%`**（`HARD_VETO`）、浙江四五级堤防跨省对比 10m **`8.36%`**；
  - **18 项真实 DeepSeek 端到端消融（严格变量隔离）**：`M3（Ours）` 合规判定准确率 **`100.0% (18/18)`**、参数准确率 **`100.0% (14/14)`**、无据幻觉/越界执行率 **`0.0% (0/18)`**、完成率 **`100.0%`**、**GeoSQL 首调成功率 `100.0% (12/12)`**、平均耗时 **`38.92s`**（P50 `38.11s` / 最大 `75.38s`，较优化前均耗时 `78.36s` 提速 **2.0×**），原 `T03_multi_constraint` 现 `40.25s` 满分通过；对比严格隔离 `StandardApplicability` 与运行时守卫的 `M1`（`55.6%` / `78.6%` / `50.0%` 幻觉）与真正无守卫 `M2`（`77.8%` / `78.6%` / `22.2%` 幻觉，运行时守卫 0 触发、4/4 对抗任务均越界执行 `create_buffer`）；M3 运行中实地触发 **5 项任务共 6 次**确定性拦截并引导模型自纠；
  - **实时 3 场景 E2E**：`scenario_conflict` **`31.00s`**（3 图层）、`scenario_compliant` **`20.25s`**（2 图层）、`scenario_multi_constraint_veto` **`41.77s`**（5 图层）全部 `published`，GeoSQL 首调 100% 成功。
- **5.4 多纬度跨分带 GIS 测地与 CGCS2000 投影面积精度对比**（直接引用实验三：成都、川东分带边缘、兰州、北京、深圳 5 点实测最大相对误差 **`0.4599%`**，双流区 `0.0864%`）。
- **5.5 系统工程回归测试**：后端 `pytest` **`748` collected & passed（`0 failed`）**；前端 **`19` 个 Vitest 文件（`115` 项单测）+ `4` 份 `tsx` 契约脚本 + `npm run lint`（452 文件）+ `vite build` 全通过**。

### 第 6 章 总结与展望
- **6.1 工作总结**
- **6.2 工程边界披露与未来展望**：
  1. **OSM 中心线 vs 法定公路用地外缘口径**：说明 `OSM_PUBLIC` 道路中心线相对法定公路用地外缘的保守低估性质，已实现 `half_width_m` 权威路宽补偿协议与 `HALF_WIDTH_NOT_GROUNDED` 守卫，后续可接入实测道路红线宽度库；
  2. **区县近似几何与仿真样地**：说明 `seed_chengdu_admin_regions.py` 近似多边形与 `SYNTHETIC_DEMO` 非涉密验证边界，展望接入合法脱敏区划界线与正式红线服务；
  3. **几何简化容差与传输边界**：总结 `0.00001°`（约 `1.1 m`）拓扑简化与 `256 KB` 载荷上限在 WebGIS 交互与测绘勘界精度之间的权衡；
  4. **跨页表格与动态底图扩展**：推进跨页复杂附表的自动拼接、用户自定义管控底图上传、动态全国公开矢量底图（Overpass/WFS）接入及按需 3D 视图联动；
  5. **在线正则守卫的规则泛化边界与离线规范编译（v2.0 架构展望）**：诚实阐明在线条文/表格解析守卫在跨更多省市与专业规范扩张时的维护边际上限，提出“离线规范编译（入库阶段结构化抽取主体/等级/区位/算子/阈值/刚性等级并经人工复核）+ 在线确定性查表校验”的下一代架构演进路径。

---

## 二、答辩高频问题预判与标准应答

1. **Q：你的系统和“大模型直接调 GIS 工具”有什么本质区别？**
   - A：多层可审计约束与双证据隔离，且经严格变量隔离消融实证“仅靠 Prompt 无法封闭执行边界”：① 检索前通过省-市-区三级 `StandardApplicability` 空间过滤消除跨区地标误召回（9 省市区 64 条查询实测将跨区误召回从 `51.88%` 降至 `0.0%`，Hit@5 `100.0%`，MRR 达 `0.9844`）；② `compliance_mode` 下执行 `create_buffer` 强制校验 `source_evidence_id`、权威要素元数据（含 `feature_grade`/`half_width_m`）与 `ParameterGroundingGuard`（支持 LaTeX/表格单位继承/顿号分句/河道分级），并对面状生态红线硬拦截 `POLYGON_PROHIBITION_NO_BUFFER`、透传后端单一真源 `rigidity_tier="HARD_VETO"`（8/8 对抗与边界用例 100% 通过）；③ 通过服务端四层句柄池（含 `get_feature_geometry` 自动注册 `geometry_ref`）、`EvidenceLedger` 坐标去噪与 `ST_Union` 聚合避免 LLM 搬运坐标与失真；④ 最终报告受 `EvidenceLedger` + `GroundingReviewer` Schema 核验与增量 Patch `answer_repair` 约束。在 18 项真实 DeepSeek 消融中，即便与 M3 共享完全相同的底座模型与 `MainController` 规划提示词，真正无后端守卫的 M2 仍在全部 4 项对抗任务（`T08`/`T09`/`T17`/`T18`）中顺从执行非法 `create_buffer`（判定 `77.8%`、越界/幻觉率 `22.2%`），而 M3 实地触发 5 项任务共 6 次拦截自纠，实现 **`100.0% (18/18)`** 判定准确率、**`100.0% (14/14)`** 参数准确率、**`0.0%`** 越界执行/幻觉率与 **`38.92s`** 均耗时（完整 8 条答辩问答见 [PROPOSAL-MATERIALS.md](./PROPOSAL-MATERIALS.md#102-开题答辩高频尖锐质疑与客观应答)）。
2. **Q：为什么用 PostGIS `geography` 而不是直接把全国数据投影成平面？**
   - A：本项目面向跨省份、跨 3°/6° 分带的全国合规辅助预审，单一平面投影会造成跨带严重变形；实验三在成都、川东分带边缘、兰州、北京、深圳 5 点实测表明，`WGS84 geography` 测地面积与法定 `CGCS2000` 3° 带投影面积最大相对误差仅 `0.4599%`（双流中心带 `0.0864%`），兼顾全国通用性与区县级预审精度。
3. **Q：你们用的规划红线数据涉密吗？OSM 路网中心线与法定退距起算边线有何差异？**
   - A：完全不涉密。政策标准全部来自公开法律法规与地方标准，道路水系采用公开 OpenStreetMap 数据（`OSM_PUBLIC`），生态红线与拟建地块采用人工构造的脱敏仿真样区数据（`SYNTHETIC_DEMO`），并在数据库 `source_dataset` 字段与论文第 5/6 章中显式声明。同时在学术披露中明确指出：OSM 路网为道路中心线，相比《公路安全保护条例》规定的公路用地外缘起算标准属于保守预审口径，实际工程放线需叠加路幅半宽并用自然资源主管部门正式界址复核。
