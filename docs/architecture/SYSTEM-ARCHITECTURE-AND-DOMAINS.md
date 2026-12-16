# 系统总体架构与四大能力域映射（`SYSTEM-ARCHITECTURE-AND-DOMAINS`）

- **对应 PRD**：[PRD-v1-site-selection-compliance.md](../prd/PRD-v1-site-selection-compliance.md)
- **论文主线**：《标准驱动的 WebGIS 智能空间合规审查方法与系统实现》（应用边界：建设项目选址辅助预审）
- **当前基线状态**：已完成 4 大能力域收敛、原生异步循环（`max_steps=32` / `240s`）与零 `langchain_core` 工具投影升级、8/8 确定性防幻觉守卫（`compliance_mode` + `GeometryRefStore` + 表格/LaTeX/顿号/分级 `ParameterGroundingGuard` + 生态红线 `POLYGON_PROHIBITION_NO_BUFFER` + 路幅半宽 `HALF_WIDTH_NOT_GROUNDED` + 后端单一真源 `rigidity_tier` + `GroundingReviewer`）、跨浏览器续传 KV 前缀缓存持久化、只读 MCP 服务端（`geoai-compliance-mcp`）及多约束 2D 合规工作台（含 CGCS2000 `.prj` 重投影、重叠要素探查、报告/GeoJSON 导出与全库知识库抽屉）落地（最新核心口径见 [THESIS-BRIEF.md](../thesis/THESIS-BRIEF.md)）。

---

## 一、总体分层架构与核心不变量

```mermaid
flowchart TD
    UI["Web UI 2D 工作台 (OpenLayersMap 主画布 + 右侧 Chat + 左侧滑出合规结果面板 + 左下分组图层)"] --> API["FastAPI API 网关 (/api/*)"]
    API --> ORCH["Agent 编排与发布层 (loop.py 原生异步循环 + TurnLifecycle + Reviewer + Publication)"]
    ORCH --> CTRL["Main Controller (controller.py / tool_schemas.py 并发批处理与 KV 前缀增量更新)"]
    CTRL --> TR["ToolRuntime 确定性执行边界 (tool_runtime.py / tool_policy.py)"]
    TR --> D1["1. 规范知识检索域 (kb / server)"]
    TR --> D2["2. 空间数据管理域 (browser / postgis)"]
    TR --> D3["3. 空间合规分析域 (postgis)"]
    TR --> D4["4. WebGIS 可视化控制域 (browser)"]
    D1 --> PG1["PostgreSQL (pgvector + policy_chunks + document_chunks) + MySQL 元数据"]
    D2 --> PG2["PostGIS (spatial_regions / Pydantic GeoSQL)"]
    D3 --> PG2
    D2 --> BR["Browser Bridge + FrontendExecutor (2D OpenLayers 为权威状态)"]
    D4 --> BR
    TR --> LEDGER["Evidence Ledger (Working -> Frozen Evidence + 拦截拒绝持久化)"]
    LEDGER --> GEN["Answer Generator + Grounding Reviewer (EXECUTION_RECEIPT 降级 answer_repair)"]
```

### 架构设计不变量

1. **语义决策归模型，确定性执行归 Runtime**：生产编排执行 `Backend/app/services/agent/loop.py`（`run_agent_loop`）与 `runtime.py` 的原生异步 `Controller -> Tool -> Observation` 循环，不依赖 LangGraph `StateGraph`（`graph/` 仅作历史测试兼容模块保留）；工具 Schema 投影使用 `Backend/app/services/agent/tool_schemas.py`，实现**零 `langchain_core` 依赖**（`langchain_tooling.py` 已废弃）。
2. **Browser 是实时地图状态唯一真源**：前端通过 `createMapContextReader` 生成 `BrowserMapContext`（`schema_version: 2`），包含 `viewport`、`active_region`（支持省份多边形及后端解析的 6 位市/区县 `adcode`，如 `510116` 双流区）、`layer_tree`、`user_layers`、`available_files` 与 `supported_tools`，所有浏览器工具通过暂停/恢复协议（`browser_execution_required` -> `BrowserToolReceipt`）回传给后端继续规划；`PendingBrowserExecution.geometry_state` 跨浏览器暂停/恢复持久化 `GeometryRefStore`。
3. **PostGIS 是空间关系与几何计算唯一真源**：禁止由 LLM 估算坐标距离、面积或压占关系；`spatial_overlay` 对 `ST_NPoints > 500` 的结果几何应用 `0.00001°` 拓扑保持简化并受 `256 KB`（`262144` 字节）载荷上限约束。
4. **双证据发布边界**：检索条文（`KB_FACT`）与 PostGIS 计算结果（`SPATIAL_FACT`）分别按 `Support Scope` 写入 `EvidenceLedger`（包含参数接地守卫确定性拒绝记录的持久化），最终回答与审查结论仅能引用 `FrozenEvidenceSnapshot` 中存在的证据；`GroundingReviewer` 具备结构化协议纠错重试并在仅剩 `EXECUTION_RECEIPT` 支撑业务/规范结论时自动降级至 `answer_repair`。
5. **2D 主路径与 3D 冻结边界**：建设项目选址合规审查主路径统一收敛在 **2D OpenLayers**（`frontend/src/gis/openlayersAdapter.ts`、`basemapFallback.ts`、`userVectorCapabilities.ts`），支持矢量底图（`tianditu -> osm -> esri`）与卫星底图（`tianditu -> esri`）自动回退并在回退/异常时自动隐藏 `tdtCvaLayer` 中文注记；**3D Cesium**（`CesiumGlobe.tsx`、`cesiumRuntime.ts`）处于冻结状态，仅保留 `locate_map`、`select_region`、`set_layer_visibility` 三个基础预览能力，不承接矢量导入、合规缓冲渲染或倾斜摄影/三维合规叠加。

---

## 二、四大能力域与横切层代码映射

### 域 1：规范知识检索域（`CapabilityDomain.KNOWLEDGE_RETRIEVAL`）

| 层级 | 真实代码路径与核心符号 | 职责说明 |
| :--- | :--- | :--- |
| **Agent Tools** | `Backend/app/services/agent/tools.py`: `retrieve_kb`, `list_applicable_standards`, `search_evidence_memory`, `reuse_evidence` | 分别负责语义/混合检索（单轮 `retrieve_kb` 软上限 `6` 次）、按 `active_region` 列举适用标准目录、搜索会话历史证据、以及激活历史证据进入当前轮次 |
| **适用性服务** | `Backend/app/services/standard_applicability.py` (`StandardApplicabilityService`), `standard_scope_sql.py` | 维护国标/行标/地标的空间适用性事实，按 `adcode`/行政区划 `ST_Covers` 过滤并对 `unresolved` 标准严格 Fail-Closed |
| **检索编排** | `Backend/app/services/rag/contracts.py` (`RetrievalPort`), `query_planner.py`, `filters.py`, `fusion.py`, `reranker.py`, `postgres_adapter.py` | `PostgresRetrievalAdapter` 启用 `RAG_MAX_CHUNKS_PER_DOC=2`（显式 `standard_code` 查询自动放宽至 `top_k`）与 `threshold=0.35`，协同检索 `policy_chunks` 与作用域受限的上传文档 `document_chunks` |
| **文档索引与知识库路由** | `Backend/app/api/search_routes.py`, `document_routes.py`; `Backend/app/services/document_asset_service.py`, `document_lifecycle_service.py` (`CeleryDocumentIndexDispatcher`), `document_indexing_service.py` | `GET /api/documents/list` 合并上传文档、MySQL 目录与 PostgreSQL `policy_chunks` 并支持全库 `q` 模糊检索；`std:` 详情加载真实条款切片正文；`DOCUMENT_UPLOAD_ENABLED` 默认 `False`，启用且 Celery/Redis 不可用时自动回退进程内异步执行并执行 `\x00` 清洗 |

> **关键区分**：`search_evidence_memory` 为只读搜索历史证据并返回 `evidence_id` 列表；`reuse_evidence` 会进一步调用 `evidence_ledger.activate_existing()` 将选中证据激活至当前轮次工作证据集。二者职责不同，均予以保留。

### 域 2：空间数据管理域（`CapabilityDomain.SPATIAL_DATA`）

| 层级 | 真实代码路径与核心符号 | 职责说明 |
| :--- | :--- | :--- |
| **Agent Tools** | `Backend/app/services/agent/tools.py`: `import_vector_dataset`, `query_geospatial_data`, `inspect_layer_features`, `get_feature_geometry` | 导入本地矢量文件、执行无裸 SQL 的 GeoSQL 查询、分页探查图层属性与 `feature_ref`、提取单个要素精确 GeoJSON |
| **GeoSQL 引擎** | `Backend/app/services/geosql/`: `contracts.py` (`GeoQueryPlan`), `schema_catalog.py` (`DEFAULT_GEOSQL_CATALOG`), `validator.py`, `compiler.py`, `executor.py` | 基于 **Pydantic 结构化 `GeoQueryPlan` Schema 校验**（含 `feature_grade`/`half_width_m` 列白名单与明确 `limit<=20` / `nearest=Point` 字段描述、`ToolRuntime` 对 `geometry` 查询 `limit>20` 自动收敛至 `20`）+ 参数化 SQL 编译 + 只读事务与超时保护；多类别集合不混铸集合 `geometry_ref` |
| **四层句柄与上传** | `Backend/app/services/agent/geometry_store.py` (`GeometryRefStore`), `orchestration/browser_continuation.py`, `session.py` (`PendingBrowserExecution.geometry_state`), `Backend/app/api/spatial_routes.py`, `spatial_chunked_upload_service.py` | 服务端 `geometry_ref` 句柄池与权威要素元数据缓存（`get_feature_geometry` 自动注册 `geometry_ref` 并跨浏览器暂停/恢复持久化），配合前端 `file_ref / layer_ref / feature_ref` 构成四层稳定引用体系 |
| **前端数据通道** | `frontend/src/gis/fileReferenceStore.ts`, `readVectorDataset.ts`, `userVectorCapabilities.ts` | 管理 `file_ref` 登记（Shapefile 指纹全量涵盖 `.shp/.dbf/.shx/.prj/.cpg`）、GeoJSON 经纬度越界校验、Shapefile `.prj` 自动识别 + `proj4` CGCS2000 3° 带重投影与 `.cpg` GBK/UTF-8 解析、生成稳定 `layer_ref` / `feature_ref` |

### 域 3：空间合规分析域（`CapabilityDomain.SPATIAL_COMPLIANCE`）

| 层级 | 真实代码路径与核心符号 | 职责说明 |
| :--- | :--- | :--- |
| **Agent Tools** | `Backend/app/services/agent/tools.py`: `query_spatial_relation`, `create_buffer`, `spatial_overlay` | 拓扑关系判定（`intersects`/`within`/`contains`/`overlaps`/`disjoint`/`touches`）、线/点米级测地缓冲区生成（支持 `geometry_ref`、`geometry_refs` 同类聚合与 `source_evidence_id`）、几何叠加（`intersection`/`union`/`difference`）；`ecological_redline` 等面状禁建区直接路由至 `spatial_overlay` 而不调用 `create_buffer` |
| **PostGIS 服务** | `Backend/app/services/spatial_service.py` (`SpatialService`, `validate_geojson_geometry`, `RegionResolverError`) | 严格的 GeoJSON RFC7946 校验、省/市/区县复合地名消歧与 LIKE 防注入转义、`ST_Buffer(ST_Union(...)::geography)`（支持权威 `half_width_m` 路幅半宽补偿）、`ST_Intersection`/`ST_Difference`、`ST_NPoints > 500` 时 `0.00001°` 简化及 `256 KB` 上限与完整面积/占比/净用地指标计算 |
| **防幻觉守卫** | `Backend/app/services/agent/parameter_grounding.py` (`ParameterGroundingGuard`), `tool_runtime.py` (`_record_buffer_guardrail_rejection`) | `compliance_mode` 强制溯源、权威元数据优先的主体/分级推断、MinerU LaTeX 与 HTML/Markdown 表格表头单位继承提取、顿号分句隔离高铁/普铁、河道分级与铁路区位限定词、`HALF_WIDTH_NOT_GROUNDED` 半宽守卫、面状刚性禁建区 `POLYGON_PROHIBITION_NO_BUFFER` 硬拦截，以及后端结构化 `rigidity_tier`（`HARD_VETO`/`DEDUCTIBLE_SETBACK`/`ADVISORY`）单一真源透传与 `EvidenceLedger` 坐标去噪 |
| **路由与防伪护栏** | `Backend/app/api/spatial_routes.py` (`/api/spatial/provinces`, `/distance`, 以及 `/query`, `/geocode`, `/reverse-geocode`, `/buffer`, `/intersection` 501 存根) | **注意**：`spatial_routes.py` 中 5 个 HTTP 501 端点与 `SpatialService` 中 `geocode`/`reverse_geocode`/`spatial_query`/`spatial_analysis` 抛 `NotImplementedError` 是 `test_spatial_false_capability.py` 强制要求的 fail-close 护栏，严禁误删 |

### 域 4：WebGIS 可视化控制域（`CapabilityDomain.WEBGIS_VISUALIZATION`）

| 层级 | 真实代码路径与核心符号 | 职责说明 |
| :--- | :--- | :--- |
| **Agent Tools** | `Backend/app/services/agent/tools.py`: `select_region`, `render_geojson_layer`, `set_layer_visibility`, `set_vector_style`, `fit_vector_layer`, `locate_map` | 行政区切换（支持省级及后端解析的 6 位区县 `adcode`）、分析结果图层渲染（`render_geojson_layer(layers=[...])` 支持单次最多 10 层批量渲染并 100% 向后兼容单图层调用）、显隐控制、样式修补、图层缩放定位、经纬度定位 |
| **前端 GIS 运行时** | `frontend/src/gis/`: `browserBridge.ts`, `frontendExecutor.ts`, `createBrowserGisRuntime.ts`, `openlayersAdapter.ts`, `basemapFallback.ts`, `mapContext.ts`, `styleContract.ts`, `complianceLayerPresets.ts` | 浏览器动作超时控制、幂等重放缓存、OpenLayers 图层增改与多源底图自动回退（`tianditu -> osm -> esri` / `tianditu -> esri`）、`BrowserMapContext` 快照与黄/红/绿合规图层预设及可见图层 GeoJSON 导出 |
| **合规工作台与状态** | `frontend/src/components/compliance/`: `projectComplianceReview.ts`, `ComplianceResultPanel.tsx`, `GroupedLayerPanel.tsx`, `exportComplianceReport.ts`; `frontend/src/components/KnowledgeBaseDrawer.tsx`, `OpenLayersMap.tsx`, `CesiumGlobe.tsx`（冻结） | 纯函数投影多约束链式压占指标、后端 `rigidity_tier` 刚性否决红框警告与真实 `evidence_id` 保留、左下角分组图层树、紧邻右侧 `Chat` 左侧滑出的合规结论面板（支持 Markdown 报告与 GeoJSON 一键导出）、2D 重叠要素穿透探查浮层及内置全库检索知识库抽屉 |

### 横切层：Agent 编排、MCP 服务、证据账本、前端过程投影与离线工程

| 模块域 | 真实代码路径与核心符号 | 职责说明 |
| :--- | :--- | :--- |
| **Agent Runtime** | `Backend/app/services/agent/`: `loop.py` (`run_agent_loop`), `runtime.py`, `controller.py`, `controller_protocol.py`, `turn_context.py`, `model_client.py`, `stage_policy.py`, `tool_schemas.py`, `tool_runtime.py`, `tool_policy.py`, `evidence.py`, `answer_generator.py`, `reviewer.py`, `publication.py`, `structured_candidate.py`, `orchestration/*`, `context/*`（`graph/` 与 `langchain_tooling.py` 仅保留兼容） | 原生异步规划循环、只读工具并发批处理及“N 只读 + 1 浏览器”混合同轮调度、KV 前缀缓存增量 `messages[]`（跨浏览器续传持久化 `__controller_prefix_state__` + `sort_keys=True` + 增量 `[Turn State Update]`）、内联大几何与 `EvidenceLedger` 坐标去噪、`max_steps=32` / `240s` 总预算、`answer_generation`/`reviewer` `90s`（DeepSeek `httpx` `120s`）超时保护、Ollama Embedding 连接池复用、`GroundingReviewer` 纠错重试与增量 Patch 双兼容 `answer_repair` |
| **只读 MCP 服务与启动** | `Backend/app/mcp/compliance_mcp_server.py` (`geoai-compliance-mcp`), `scripts/start_demo_stack.ps1` | 暴露 5 个只读合规工具（`list_applicable_standards`, `retrieve_kb`, `query_geospatial_data`, `create_buffer`, `spatial_overlay`）的 stdio MCP 适配器及含 `OLLAMA_MODELS=D:\shl\ai-model` 的演示栈一键启动脚本 |
| **前端过程投影** | `frontend/src/hooks/useAgentSession.ts`, `frontend/src/services/chatService.ts`, `frontend/src/components/Chat.tsx`, `frontend/src/components/agent/`: `eventProjector.ts`, `AgentProcess.tsx`, `GenericToolView.tsx`, `ToolRow.tsx`, `types.ts` | SSE 流与历史回放事件投影为 `AgentTurnViewModel`，`compliance_mode` 透传、渲染工具输入/输出/回执/审查状态 |
| **离线数据工程** | `src/geoai/data/`, `src/geoai/spatial/`, `build_vector_db.py`, `import_spatial_data.py` | 标准语料清洗与元数据抽取、矢量底图入库脚本 |

---

## 三、面向选址合规闭环的关键能力演进与闭环状态

| 维度 | 初期差距（已解决） | 当前已闭环实现 |
| :--- | :--- | :--- |
| **1. `create_buffer` 几何与溯源** | 原仅支持点坐标 `center` 且无规范绑定 | **已闭环**：支持线/点与服务端 `geometry_ref`、`ST_Union` 同类聚合；`ecological_redline` 等面状禁建区直接路由至 `spatial_overlay`；`compliance_mode=True` 强制校验 `source_evidence_id` 并将拦截拒绝写入 `EvidenceLedger`。 |
| **2. `spatial_overlay` 量化指标** | 原仅返回单个 `area_m2` 且超 8192 字节易截断 | **已闭环**：返回 `left_area_m2`、`overlap_area_m2`、`overlap_ratio_pct`、`net_usable_area_m2` 完整指标，对 `ST_NPoints > 500` 应用 `0.00001°` 拓扑简化与 `256 KB` 上限，支持多约束链式叠减并由 `geometry_ref` 无损流转至前端批量渲染。 |
| **3. GeoSQL 与多条款配额** | 原 `DEFAULT_GEOSQL_CATALOG` 仅含 `spatial_regions` 且存在单文档 1 切片上限 | **已闭环**：已迁移并注册 `spatial_control_features`（Pydantic `GeoQueryPlan` Schema 校验 + 参数化编译 + 多类别集合不混铸集合 `geometry_ref`）；`PostgresRetrievalAdapter` 已升级为 `RAG_MAX_CHUNKS_PER_DOC=2`（显式 `standard_code` 放宽）+ `threshold=0.35` + 上传 `document_chunks` 协同检索。 |
| **4. 编排性能与前端工作台承载** | 原受限于串行调用、60s 单阶段硬超时、跨续传缓存失效及缺少合规工作台 | **已闭环**：后端升级为原生异步循环、混合同轮调度、跨浏览器续传 KV 前缀缓存持久化、增量 `AnswerRepair`、`max_steps=32` / `240s`、单阶段 `90s`（`httpx 120s`）与 `EvidenceLedger` 去噪；前端落地 2D 三区工作台、`GroupedLayerPanel.tsx`、`ComplianceResultPanel.tsx`（含 `HARD_VETO` 警示与 Markdown/GeoJSON 导出）、`KnowledgeBaseDrawer.tsx`、`.prj` CGCS2000 重投影、重叠要素探查、`render_geojson_layer(layers=[...])`（最多 10 层）及 `tianditu -> osm -> esri` 多源底图自动回退。 |

---

## 四、无破坏整理与工具治理记录

| 修改文件 | 整理前 | 整理后 | 兼容性与测试保证 |
| :--- | :--- | :--- | :--- |
| `Backend/app/services/agent/tools.py` | 17 个 `ToolSpec` 扁平堆砌在 `build_default_tool_registry()`；存在死代码 `LimitationInput` | 新增 `CapabilityDomain` 枚举与 4 个域级构造器；`ToolSpec` 增加可选 `domain=None`；增加 `specs_by_domain()`、`TOOL_DOMAIN_MAP` 与 `render_geojson_layer(layers=[...])`（最多 10 层） | `domain` 默认 `None`，单图层调用与既有测试 100% 兼容 |
| `Backend/app/services/agent/tool_policy.py` | `DEFAULT_TOOL_RISK_MAP` 缺少 `search_evidence_memory` 及 4 个 PostGIS/GeoSQL 工具 | 补齐全部 5 个只读工具映射至 `ToolRiskLevel.READ_ONLY`，覆盖 100% 默认注册表工具 | 保留原有全部键，现有风险治理测试全部通过 |
| `frontend/src/components/agent/GenericToolView.tsx` | `views` 映射缺少 `search_evidence_memory` 和 `reuse_evidence`，且无能力域标签 | 补齐 17 个工具的完整映射与 4 域中文徽标展示 | 保持 `data-tool-renderer` 属性不变，现有 UI 单测零破坏 |
| `frontend/src/gis/cesiumRuntime.ts` | 文件缺少范围边界声明 | 顶部注释明确 3D Cesium 冻结边界，不承接选址合规主路径 | 纯注释，不影响运行时与构建 |
