# 系统总体架构与四大能力域映射（`SYSTEM-ARCHITECTURE-AND-DOMAINS`）

- **对应 PRD**：[PRD-v1-site-selection-compliance.md](../prd/PRD-v1-site-selection-compliance.md)
- **论文主线**：《结合知识检索与 WebGIS 的建设项目选址合规审查系统设计与实现》
- **当前基线状态**：已完成 4 大能力域无破坏收敛与文档对齐，待进入“基础场景 1.0”垂直闭环开发。

---

## 一、总体分层架构与核心不变量

```mermaid
flowchart TD
    UI["Web UI 2D 工作台 (OpenLayersMap + Chat + 合规结果面板)"] --> API["FastAPI API 网关 (/api/*)"]
    API --> ORCH["Agent 编排与发布层 (LangGraph StateGraph + TurnLifecycle + Reviewer + Publication)"]
    ORCH --> CTRL["Main Controller (controller.py / langchain_tooling.py)"]
    CTRL --> TR["ToolRuntime 确定性执行边界 (tool_runtime.py / tool_policy.py)"]
    TR --> D1["1. 规范知识检索域 (kb / server)"]
    TR --> D2["2. 空间数据管理域 (browser / postgis)"]
    TR --> D3["3. 空间合规分析域 (postgis)"]
    TR --> D4["4. WebGIS 可视化控制域 (browser)"]
    D1 --> PG1["PostgreSQL + pgvector + MySQL 元数据"]
    D2 --> PG2["PostGIS (spatial_regions / GeoSQL)"]
    D3 --> PG2
    D2 --> BR["Browser Bridge + FrontendExecutor (2D OpenLayers 为权威状态)"]
    D4 --> BR
    TR --> LEDGER["Evidence Ledger (Working -> Frozen Evidence)"]
    LEDGER --> GEN["Answer Generator + Grounding Reviewer"]
```

### 架构设计不变量

1. **语义决策归模型，确定性执行归 Runtime**：Controller 只输出结构化工具决策，实际校验、策略授权、超时熔断与结果采集由 `ToolRuntime` 与 `ToolPolicy` 执行。
2. **Browser 是实时地图状态唯一真源**：前端通过 `createMapContextReader` 生成 `BrowserMapContext`（`schema_version: 2`），包含 `viewport`、`active_region`、`layer_tree`、`user_layers`、`available_files` 与 `supported_tools`，所有浏览器工具通过暂停/恢复协议（`browser_execution_required` -> `BrowserToolReceipt`）回传给后端继续规划。
3. **PostGIS 是空间关系与几何计算唯一真源**：禁止由 LLM 估算坐标距离、面积或压占关系。
4. **双证据发布边界**：检索条文与 PostGIS 计算结果分别按 `Support Scope` 写入 `EvidenceLedger`，最终回答与审查结论仅能引用 `FrozenEvidenceSnapshot` 中存在的证据。
5. **2D 主路径与 3D 冻结边界**：建设项目选址合规审查主路径统一收敛在 **2D OpenLayers**（`frontend/src/gis/openlayersAdapter.ts`、`userVectorCapabilities.ts`）；**3D Cesium**（`frontend/src/gis/cesiumRuntime.ts`）处于冻结状态，仅保留 `locate_map`、`select_region`、`set_layer_visibility` 三个基础预览能力，不承接矢量导入、合规缓冲渲染或要素查验。

---

## 二、四大能力域与横切层代码映射

### 域 1：规范知识检索域（`CapabilityDomain.KNOWLEDGE_RETRIEVAL`）

| 层级 | 真实代码路径与核心符号 | 职责说明 |
| :--- | :--- | :--- |
| **Agent Tools** | `Backend/app/services/agent/tools.py`: `retrieve_kb`, `list_applicable_standards`, `search_evidence_memory`, `reuse_evidence` | 分别负责语义/混合检索、按 `active_region` 列举适用标准目录、搜索会话历史证据、以及激活历史证据进入当前轮次 |
| **适用性服务** | `Backend/app/services/standard_applicability.py` (`StandardApplicabilityService`), `standard_scope_sql.py` | 维护国标/行标/地标的空间适用性事实，按 `adcode`/行政区划过滤 |
| **检索编排** | `Backend/app/services/rag/contracts.py` (`RetrievalPort`), `query_planner.py`, `filters.py`, `fusion.py`, `reranker.py`, `postgres_adapter.py` | Hybrid Retrieval（精确标准号 + 关键词 + `pgvector` 向量检索）、元数据与空间过滤、确定性重排 |
| **应用与路由** | `Backend/app/api/search_routes.py`, `document_routes.py`; `Backend/app/services/search_service.py`, `search_application_service.py`, `document_service.py` | 暴露 `/api/search/*` 与 `/api/documents/*`，支撑问答与文档管理生命周期 |

> **关键区分**：`search_evidence_memory` 为只读搜索历史证据并返回 `evidence_id` 列表；`reuse_evidence` 会进一步调用 `evidence_ledger.activate_existing()` 将选中证据激活至当前轮次工作证据集。二者职责不同，均予以保留。

### 域 2：空间数据管理域（`CapabilityDomain.SPATIAL_DATA`）

| 层级 | 真实代码路径与核心符号 | 职责说明 |
| :--- | :--- | :--- |
| **Agent Tools** | `Backend/app/services/agent/tools.py`: `import_vector_dataset`, `query_geospatial_data`, `inspect_layer_features`, `get_feature_geometry` | 导入本地矢量文件、执行无裸 SQL 的 GeoSQL 查询、分页探查图层属性与 `feature_ref`、提取单个要素精确 GeoJSON |
| **GeoSQL 引擎** | `Backend/app/services/geosql/`: `contracts.py` (`GeoQueryPlan`), `schema_catalog.py` (`DEFAULT_GEOSQL_CATALOG`), `validator.py`, `compiler.py`, `executor.py` | 表/字段白名单校验、参数化 PostGIS SQL 编译与安全执行 |
| **分片上传** | `Backend/app/api/spatial_routes.py` (`/api/spatial/upload/*`), `Backend/app/services/spatial_chunked_upload_service.py` | 大型矢量数据包断点续传与校验 |
| **前端数据通道** | `frontend/src/gis/fileReferenceStore.ts`, `readVectorDataset.ts`, `userVectorCapabilities.ts` | 管理 `file_ref` 登记、GeoJSON/Shapefile 客户端解析、生成稳定 `layer_ref` / `feature_ref` |

### 域 3：空间合规分析域（`CapabilityDomain.SPATIAL_COMPLIANCE`）

| 层级 | 真实代码路径与核心符号 | 职责说明 |
| :--- | :--- | :--- |
| **Agent Tools** | `Backend/app/services/agent/tools.py`: `query_spatial_relation`, `create_buffer`, `spatial_overlay` | 拓扑关系判定（`intersects`/`within`/`contains`/`overlaps`/`disjoint`/`touches`）、米级测地缓冲区生成、几何叠加（`intersection`/`union`/`difference`） |
| **PostGIS 服务** | `Backend/app/services/spatial_service.py` (`SpatialService`, `validate_geojson_geometry`, `RegionResolverError`) | 严格的 GeoJSON RFC7946 校验、行政区消歧解析、`ST_Buffer(...::geography)`、`ST_Intersection`/`ST_Difference` 与 `ST_Area(...::geography)` 计算 |
| **路由与防伪护栏** | `Backend/app/api/spatial_routes.py` (`/api/spatial/provinces`, `/distance`, 以及 `/query`, `/geocode`, `/reverse-geocode`, `/buffer`, `/intersection` 501 存根) | **注意**：`spatial_routes.py` 中 5 个 HTTP 501 端点与 `SpatialService` 中 `geocode`/`reverse_geocode`/`spatial_query`/`spatial_analysis` 抛 `NotImplementedError` 是 `test_spatial_false_capability.py` 强制要求的 fail-close 护栏，严禁误删 |

### 域 4：WebGIS 可视化控制域（`CapabilityDomain.WEBGIS_VISUALIZATION`）

| 层级 | 真实代码路径与核心符号 | 职责说明 |
| :--- | :--- | :--- |
| **Agent Tools** | `Backend/app/services/agent/tools.py`: `select_region`, `render_geojson_layer`, `set_layer_visibility`, `set_vector_style`, `fit_vector_layer`, `locate_map` | 行政区切换（后端先消歧解析后下发浏览器）、分析结果 GeoJSON 图层渲染、显隐控制、样式修补、图层缩放定位、经纬度定位 |
| **前端 GIS 运行时** | `frontend/src/gis/`: `browserBridge.ts`, `frontendExecutor.ts`, `createBrowserGisRuntime.ts`, `openlayersAdapter.ts`, `mapContext.ts`, `styleContract.ts` | 浏览器动作超时控制、幂等重放缓存、OpenLayers 图层增改与视口适配、`BrowserMapContext` 快照 |
| **状态与视图组件** | `frontend/src/store/useMapStore.ts`, `frontend/src/hooks/useMapViewerState.ts`, `frontend/src/components/OpenLayersMap.tsx`, `CesiumGlobe.tsx`（冻结） | 全局空间状态中枢（`activeRegion` / `viewState` / `viewMode`）、2D OpenLayers 渲染容器与交互 |

### 横切层：Agent 编排、证据账本、前端过程投影与离线工程

| 模块域 | 真实代码路径与核心符号 | 职责说明 |
| :--- | :--- | :--- |
| **Agent Runtime** | `Backend/app/services/agent/`: `runtime.py`, `controller.py`, `controller_protocol.py`, `langchain_tooling.py`, `tool_runtime.py`, `tool_policy.py`, `evidence.py`, `answer_generator.py`, `reviewer.py`, `publication.py`, `graph/planning.py`, `orchestration/*`, `context/*` | LangGraph 编排、Controller 协议与修复、ResourceFuse 资源熔断、`ToolPolicy` 风险分级治理、`EvidenceLedger` 生命周期、Grounding 审查与发布隔离 |
| **前端过程投影** | `frontend/src/hooks/useAgentSession.ts`, `frontend/src/components/Chat.tsx`, `frontend/src/components/agent/`: `eventProjector.ts`, `AgentProcess.tsx`, `GenericToolView.tsx`, `ToolRow.tsx`, `types.ts` | SSE 流与历史回放事件投影为 `AgentTurnViewModel`，渲染工具输入/输出/回执/审查状态 |
| **离线数据工程** | `src/geoai/data/`, `src/geoai/spatial/`, `build_vector_db.py`, `import_spatial_data.py` | 标准语料清洗与元数据抽取、矢量底图入库脚本 |

---

## 三、面向“基础场景 1.0”的现状差距清单

| 维度 | 当前现状（已核实源码） | MVP 1.0 必须补齐的缺口 |
| :--- | :--- | :--- |
| **1. `create_buffer` 几何与溯源** | `CreateBufferInput` 仅支持点坐标 `center: tuple[float, float]` 与 `distance_m: float`，无规范依据绑定字段 | 需支持线/面/点 `geometry` 输入（用于公路中心线/河道岸线退距）并增加 `source_evidence_id` 溯源校验 |
| **2. `spatial_overlay` 量化指标** | `SpatialService.overlay()` 仅返回单个 `area_m2`（结果几何面积），且超过 8192 字节会截断 `geometry` | 需返回 `left_area_m2`、`overlap_area_m2`、`overlap_ratio_pct`、`net_usable_area_m2` 完整合规量化指标，避免大几何截断导致前端无法渲染 |
| **3. GeoSQL 表白名单** | `DEFAULT_GEOSQL_CATALOG` 目前仅有 `spatial_regions` 一张行政区划表 | 需扩充示范区管控底图专题表白名单（如道路/水系/生态红线要素表）及对应迁移 DDL |
| **4. 前端工作台承载** | 当前无业务分组图层面板与合规审查结果面板，工具输出散落在 `GenericToolView.tsx` 中；且 `ToolRuntime._spatial_operation` / `_geosql_operation` 返回单数 `evidence_id`，与 `event_projection.tool_result_summary()` 白名单透传复数键 `evidence_ids` 存在契约断层 | 需落地三区工作台、按“底图 / 待审地块 / 审查结果（黄/红/绿）”分组图层与右侧合规结论卡片（见前端设计文档），并在阶段 1/3 统一摘要键（`GenericToolView.tsx` 已提前兼容 `evidence_ids` 与 `evidence_id`） |

---

## 四、本次无破坏整理前后对照

| 修改文件 | 整理前 | 整理后 | 兼容性与测试保证 |
| :--- | :--- | :--- | :--- |
| `Backend/app/services/agent/tools.py` | 17 个 `ToolSpec` 扁平堆砌在 `build_default_tool_registry()`；存在死代码 `LimitationInput`；L221 缺少 `Sequence` 导入 | 新增 `CapabilityDomain` 枚举与 4 个域级构造器；`ToolSpec` 增加可选 `domain=None`；增加 `specs_by_domain()` 与 `TOOL_DOMAIN_MAP`；删除 `LimitationInput`（保留 `CONTROL_ACTION_NAMES["limitation"]`）；补全 `Sequence` 导入 | `domain` 默认 `None`，既有构造 `ToolSpec(...)` 全部测试零破坏；新增 `test_tool_domain_classification.py` |
| `Backend/app/services/agent/tool_policy.py` | `DEFAULT_TOOL_RISK_MAP` 缺少 `search_evidence_memory` 及 4 个 PostGIS/GeoSQL 工具 | 补齐全部 5 个只读工具映射至 `ToolRiskLevel.READ_ONLY`，覆盖 100% 默认注册表工具 | 保留原有全部键，现有风险治理测试全部通过 |
| `frontend/src/components/agent/GenericToolView.tsx` | `views` 映射缺少 `search_evidence_memory` 和 `reuse_evidence`，且无能力域标签 | 补齐 17 个工具的完整映射与 4 域中文徽标展示 | 保持 `data-tool-renderer` 属性不变，现有 UI 单测零破坏 |
| `frontend/src/gis/cesiumRuntime.ts` | 文件缺少范围边界声明 | 顶部注释明确 3D Cesium 冻结边界，不承接选址合规主路径 | 纯注释，不影响运行时与构建 |
