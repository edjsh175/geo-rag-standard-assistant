# GeoRAG Standard Assistant

> 面向国土空间规划、测绘标准、自然资源资料理解与 WebGIS 操作场景的 **GeoAI Agent / RAG 应用**。
>
> 项目将知识检索、证据约束、Agent 多步规划、浏览器 GIS 工具执行、PostGIS 空间分析与 2D/3D 地图联动统一到一套可追踪的 Agent Runtime 中，使系统从“检索后直接让模型回答”的传统 RAG，升级为能够 **查资料、读地图、操作图层、执行空间分析并基于真实执行结果继续决策** 的 GeoAI Agent。

[![Python](https://img.shields.io/badge/Python-3.12%2B-blue.svg)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.119%2B-009688.svg)](https://fastapi.tiangolo.com/)
[![React](https://img.shields.io/badge/React-TypeScript-61DAFB.svg)](https://react.dev/)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-pgvector%20%2B%20PostGIS-336791.svg)](https://www.postgresql.org/)
[![GeoAI](https://img.shields.io/badge/GeoAI-Agent%20%2B%20RAG-6A5ACD.svg)](#核心架构)
[![CI](https://github.com/edjsh175/geo-rag-standard-assistant/actions/workflows/ci.yml/badge.svg)](https://github.com/edjsh175/geo-rag-standard-assistant/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/License-MIT-lightgrey.svg)](LICENSE)

---

## 项目概览

GeoRAG Standard Assistant 最初是一个面向规划标准、测绘规范和地理信息政策资料的 RAG 检索系统。在保留原有检索、文档管理、PostGIS、OpenLayers、Cesium 与公开演示能力的基础上，项目完成了后端 Agent 化与浏览器 GIS Runtime 升级。

现在系统可以围绕同一个用户目标连续完成：

```text
资料检索
  ↓
证据选择与引用
  ↓
导入 GeoJSON / SHP 或执行 GeoSQL 空间查询
  ↓
读取真实地图状态
  ↓
控制图层显隐 / 样式 / 渲染分析结果图层 (render_geojson_layer)
  ↓
定位地图 / 图层
  ↓
读取要素属性与精确几何
  ↓
执行 PostGIS 空间关系 / 叠加分析 / 测地缓冲区 (create_buffer)
  ↓
根据 Tool Receipt 继续决策
  ↓
基于 Frozen Evidence 生成最终回答
```

系统的目标不是“给地图加一个聊天框”，而是让 **LLM 负责语义决策，Runtime 负责确定性执行，Browser 负责真实地图状态，PostGIS 负责空间事实，Evidence Ledger 负责最终回答依据**。

## 项目状态

当前仓库按分层工程成熟度（`CODE_CLOSED` / `DETERMINISTIC_TESTED` / `REAL_E2E_VERIFIED`）维护，核心能力主骨架已实现并闭环受控：

| 能力 | 成熟度状态 | 规范与实现说明 |
| --- | --- | --- |
| Agent Runtime | `CODE_CLOSED / DETERMINISTIC_TESTED` | Session / Turn / Trace、原生异步规划循环（`loop.py:run_agent_loop` + `runtime.py`，`max_steps=32` / `240s`）、只读工具并发批处理及“N 只读 + 1 浏览器”混合同轮调度、KV 前缀缓存跨浏览器续传持久化（`__controller_prefix_state__` + `sort_keys=True` + 增量 `[Turn State Update]`）、单阶段 `90s`（DeepSeek `httpx 120s`）超时保护、内联大几何与 `EvidenceLedger` 去噪及增量 Patch `answer_repair` 已闭环 |
| Tool Schemas | `CODE_CLOSED / DETERMINISTIC_TESTED` | `tool_schemas.py` 原生 OpenAI Tool Schema 投影，**零 `langchain_core` 依赖**（`graph/` 与 `langchain_tooling.py` 仅作历史测试兼容保留） |
| RAG / Evidence | `CODE_CLOSED / DETERMINISTIC_TESTED` | Hybrid Retrieval（`PostgresRetrievalAdapter` `RAG_MAX_CHUNKS_PER_DOC=2` 显式标准号放宽、`threshold=0.35`，协同检索 `policy_chunks` 与作用域受限 `document_chunks`）、`EvidenceLedger`（含参数接地守卫拦截拒绝持久化）、Working / Frozen Evidence 与 CitationPer-Unit 绑定 |
| Structured Output | `CODE_CLOSED / DETERMINISTIC_TESTED` | Controller 原生 `tool_calls` 协议、Parser 校验、单次协议修复、fail-close |
| Grounding Reviewer | `CODE_CLOSED / DETERMINISTIC_TESTED` | 可选开启，按 Answer Unit 严格绑定证据支持度审查，支持结构化协议纠错重试及 `EXECUTION_RECEIPT` 降级至 `answer_repair` |
| Publication Boundary | `CODE_CLOSED / DETERMINISTIC_TESTED` | Candidate 与最终 Published Answer 显式隔离，非知识/失败分支直接受控收敛 |
| Browser GIS Runtime | `CODE_CLOSED / DETERMINISTIC_TESTED` | Browser Bridge、Frontend Executor、Tool Receipt 校验与原子单次消费（2D OpenLayers 具备完整幂等，3D Cesium 已冻结为纯基础预览） |
| 四层稳定 GIS 引用 | `CODE_CLOSED / DETERMINISTIC_TESTED` | `file_ref` / `layer_ref` / `feature_ref` / `geometry_ref` 租户会话稳定映射与校验（`GeometryRefStore` 经 `PendingBrowserExecution.geometry_state` 跨浏览器暂停/恢复持久化） |
| MapContext | `CODE_CLOSED / DETERMINISTIC_TESTED` | 视口、完整递归图层树、用户图层状态、可用工具能力事实收集与 Admission 守卫 |
| GIS 操作工具 | `CODE_CLOSED / DETERMINISTIC_TESTED` | 导入、渲染（`render_geojson_layer(layers=[...])` 单次最多 10 层批量渲染）、显隐、样式、定位、要素读取与 6 位区县 `adcode` `select_region` 已接入主路径 |
| PostGIS Agent Tools | `CODE_CLOSED / DETERMINISTIC_TESTED` | 空间关系拓扑（Intersects/Within 等）、空间叠加（Overlay，`ST_NPoints > 500` 时 `0.00001°` 简化及 `256 KB` 上限，透传后端 `rigidity_tier` 单一真源）与测地缓冲区（Buffer，支持权威 `half_width_m` 补偿）；面状刚性禁建区（`ecological_redline`/`permanent_farmland`）硬拦截 `POLYGON_PROHIBITION_NO_BUFFER` 并直连 `spatial_overlay` |
| GeoSQL 空间查询 | `CODE_CLOSED / DETERMINISTIC_TESTED` | Catalog 白名单（含 `spatial_regions` 与 `spatial_control_features` 新增的 `feature_grade`/`half_width_m` 列）、**Pydantic 结构化 `GeoQueryPlan` Schema 校验**（`ToolRuntime` 对 `geometry` 查询 `limit>20` 自动收敛至 `20`）与参数化 SQL 编译、只读事务与超时保护；多类别集合不混铸集合 `geometry_ref` |
| Standard Applicability | `CODE_CLOSED / LIVE_DB_VERIFIED` | 省–市–区三级 `ST_Covers` 检索前置空间过滤，9 省市区 **64 条**查询实测 Hit@1 `96.88%`、Hit@5 `100.0%`、MRR `0.9844`、Precision@5 `46.56%`、NDCG@5 `0.9754`、跨区误召回 `0.0%`（`283` 条审计记录中 `49` 项 `unresolved` Fail-Closed） |
| Compliance Guard & 2D Workbench | `CODE_CLOSED / LIVE_LLM_VERIFIED` | `compliance_mode` 强制证据绑定、8/8 确定性防幻觉守卫（含 LaTeX/表格单位继承、顿号分句、河道分级、`POLYGON_PROHIBITION_NO_BUFFER` 与 `HALF_WIDTH_NOT_GROUNDED`）、`GeometryRefStore` 与 2D 三区合规工作台（OpenLayers `tianditu -> osm -> esri` 自动回退、`proj4` CGCS2000 `.prj` 重投影、重叠要素穿透探查、Markdown/GeoJSON 导出与全库 `KnowledgeBaseDrawer`） |
| Read-only MCP Server | `CODE_CLOSED / DETERMINISTIC_TESTED` | `Backend/app/mcp/compliance_mcp_server.py`（`geoai-compliance-mcp`）暴露 5 个只读合规工具及 `scripts/start_demo_stack.ps1` 一键启动脚本 |
| 36-task GeoAI Evaluation | `HARNESS_VERIFIED (v0 历史基线)` | v0 通用 GIS Agent 36 条扩展任务基线与 Playwright 自动化 Harness 完整保留；选址合规 v1.0 主线验收以 `Thesis Experiments & Tests` 为准 |
| Thesis Experiments & Tests | `LIVE_VERIFIED` | 64 查询空间适用性消融（跨区误召回 `0.0%`）、8/8 防幻觉守卫与 9 组跨省/多约束 PostGIS 空间基准、**18 项真实 DeepSeek 严格隔离消融（M3 判定 `100.0%`、参数 `100.0%`、`0.0%` 幻觉率、GeoSQL 首调 `100.0%`、均耗时 `38.92s`；对比同提示词真正无守卫 M2 `77.8%` / `78.6%` / `22.2%` 与纯 LLM `55.6%` / `78.6%` / `50.0%`）**、3 场景实时 E2E（`31.00s` / `20.25s` / `41.77s` 全 `published`）、5 分带 `0.4599%` 最大相对误差；后端 **`748 passed`**、前端 **`19` Vitest（`115` 用例）+ `4` `tsx` + lint（452 文件）+ build 全绿** |

---

## 核心能力

### 1. Agent 化 RAG

传统 RAG 通常只有一条固定链路：

```text
问题 → 检索 → Prompt → LLM → 回答
```

本项目将其改造成可持续规划的 Agent Loop：

```text
问题
  ↓
Controller 判断下一步
  ↓
Tool Runtime 执行工具
  ↓
Observation / Evidence
  ↓
更新 Session / Working Evidence
  ↓
Controller 再规划
  ↓
compose_answer 冻结证据
  ↓
Answer Generator
  ↓
Optional Reviewer
  ↓
Publication Boundary
```

Runtime 不使用关键词规则、固定意图枚举或实体特判替模型做语义规划，只维护执行事实、状态、资源预算和发布契约。

### 2. 可审计 Evidence 生命周期

检索结果并不会直接成为最终答案依据，而是进入显式证据生命周期：

```text
Retrieval Candidate
        ↓
Evidence Ledger
        ↓
Working Evidence
        ↓ Controller 显式选择
Frozen Evidence Snapshot
        ↓
Answer Generator
        ↓
Citation
```

最终回答只能引用 Frozen Evidence 中存在的 Evidence，因此可以区分：

- 模型“曾经看到过”的信息；
- Runtime 当前持有的信息；
- 最终答案真正使用的信息。

Browser Tool Receipt 与 PostGIS 确定性结果也进入同一 Evidence Ledger，使“知识证据”和“真实 GIS 执行事实”共用一套发布边界。注意不同类别的 Evidence 具有严格的 Support Scope：标准文档 Fact 证明业务规范，PostGIS 计算证明几何空间关系，Browser Observation 证明当前视口与图层状态，三者不可混淆跨界支撑。

### 3. Answer Units + Grounding Reviewer

Answer Generator 输出结构化 Answer Units：

```text
Answer Unit
├─ unit_id
├─ text
└─ citations[]
```

Reviewer 开启时：

- 每个 Answer Unit 必须且只能对应一条审查结果；
- 不允许漏审、重复审或引用不存在的 Unit；
- `SUPPORTED` 必须有真实 Evidence 支撑；
- `UNSUPPORTED / OVERSTATED` 会阻止不安全 Candidate 发布；
- Reviewer 只负责 Grounding Control，不拥有重新规划或替代 Controller 的权限。

### 4. Publication Boundary

系统显式区分：

```text
Generated Candidate
        ↓
Deterministic Validation
        ↓
Optional Reviewer
        ↓
Publication Decision
        ↓
Published Result
```

模型生成了文本，不代表该文本可以直接返回用户。以下情况会 fail-close：

- Structured Candidate 连续协议失败；
- 最终知识回答没有 Frozen Evidence；
- Reviewer 协议不完整；
- Reviewer 明确拒绝 Candidate；
- Runtime 资源保险丝触发；
- 模型调用超过逻辑调用 deadline。

### 5. 统一 Structured Candidate 协议

Controller、Answer Generator、Reviewer 的结构化模型输出统一经过：

```text
Generate
  ↓
Deterministic Validate
  ↓ invalid
One Protocol-only Retry
  ├─ reasoning = off
  ├─ temperature = 0
  └─ semantic input unchanged
  ↓ invalid
Fail Close
```

系统不会从 `reasoning_content` 中抽取“看起来像答案”的文本进行兜底，也不会通过无限重试绕过协议边界。

### 6. 请求级 Main Model Identity

一次请求只解析一次 Main Model Identity。

Controller、Answer Generator 以及该请求中的协议修复共享同一模型身份；阶段策略只控制 reasoning、temperature、deadline 等调用参数，不在执行过程中偷偷更换语义主模型。

每次逻辑模型调用可记录：

- `call_id`
- `stage`
- `attempt`
- `model_name`
- `timeout_seconds`
- `elapsed_seconds`
- `outcome`

协议重试与初始调用共享同一个逻辑 deadline，不能通过重试重新获得一整份时间预算。

---

## GeoAI / GIS Agent

### 浏览器权威地图状态

WebGIS 中真正的图层对象、要素和视口存在于浏览器，因此项目没有让 Backend 猜测地图状态，而是采用：

> **Browser-authoritative MapContext**

`MapContext` 包含：

- 当前地图 Viewport；
- 支持的 Browser GIS Tools；
- 可用本地文件摘要；
- 完整递归 Layer Tree；
- 用户矢量图层状态；
- 稳定 `layer_ref`；
- 有界 `feature_ref` 摘要。

地图对象仍由 OpenLayers 管理，Agent 只消费稳定、结构化、可序列化的状态。

### 四层稳定引用

多步 GIS Agent 最容易出现的问题，是模型第一次操作得到一个对象，下一步却失去这个对象的稳定身份或把海量坐标塞入上下文。

项目为此定义四类引用：

```text
file_ref
  └─ 浏览器本地文件或文件组

layer_ref
  └─ 导入或渲染后的用户矢量图层

feature_ref
  └─ 图层中的稳定要素身份

geometry_ref
  └─ 服务端 GeometryRefStore 句柄（跨浏览器暂停/恢复持久化在 PendingBrowserExecution.geometry_state，并剥离内联大几何）
```

因此 Agent 可以连续执行：

```text
导入数据
→ 获得 layer_ref
→ 修改样式
→ 隐藏 / 显示
→ fit 图层
→ inspect features
→ 获得 feature_ref
→ 读取精确几何
→ 交给 PostGIS 做空间分析
```

而不依赖 JavaScript 对象地址、数组下标或模型重新猜测目标图层。

### Browser Tool Continuation

浏览器工具采用暂停 / 恢复协议：

```text
Main Controller
      ↓
GIS Tool Call
      ↓
Agent Runtime
      ↓ pause current logical turn
continuation_token + MapAction
      ↓
Browser Bridge
      ↓
Frontend Executor
      ↓
GIS Capability
      ↓
OpenLayers
      ↓
Tool Receipt + latest MapContext
      ↓
Agent Runtime resume same Turn / Trace
      ↓
Controller continues planning
```

浏览器只负责真实副作用执行，不拥有第二套 Agent 状态机。Agent Loop 的所有权始终在 Backend Runtime。

### 浏览器 GIS 工具

| Tool | 作用 |
| --- | --- |
| `import_vector_dataset` | 导入 GeoJSON / SHP 等本地矢量数据 |
| `render_geojson_layer` | 渲染分析/计算生成的 GeoJSON 为用户图层（支持 `layers=[...]` 单次最多 10 层批量渲染并兼容单图层调用），分配稳定 `layer_ref` 并可选配置样式 |
| `select_region` | 切换并高亮行政区划（支持省份及后端解析的 6 位市/区县 `adcode`），设置当前检索区域权威上下文并回执 `active_region` |
| `set_layer_visibility` | 修改用户图层显隐 |
| `set_vector_style` | 修改边线、填充、点样式等 |
| `fit_vector_layer` | 缩放至目标图层范围 |
| `locate_map` | 定位坐标与缩放级别 |
| `inspect_layer_features` | 分页读取要素 `feature_ref` 与属性 |
| `get_feature_geometry` | 获取指定 `feature_ref` 的精确 EPSG:4326 GeoJSON |

Browser Tool 的副作用执行与 2D/3D 边界按内核分层收敛：
- **2D OpenLayers（选址合规主工作台）**：完整支持通过 `runId + toolCallId + signature` 做幂等缓存与重放校验，具备矢量（`tianditu -> osm -> esri`）与卫星（`tianditu -> esri`）多源底图自动回退（回退或连续失败时自动隐藏 `tdtCvaLayer` 中文注记），并集成 `proj4` CGCS2000 `.prj` 自动重投影、重叠要素穿透探查、Markdown/GeoJSON 导出及全库知识库抽屉；
- **3D Cesium（冻结预览）**：`CesiumGlobe.tsx` 与 `cesiumRuntime.ts` 对选址合规审查显式冻结，仅保留 `locate_map`、`select_region`、`set_layer_visibility` 基础预览，不包含倾斜摄影或三维合规叠加渲染。

### PostGIS Agent Tools

确定性空间语义由 PostGIS 负责，而不是让 LLM 自己判断几何关系。

当前支持：

```text
query_spatial_relation
├─ intersects
├─ within
├─ contains
├─ overlaps
├─ disjoint
└─ touches

spatial_overlay
├─ intersection
├─ union
└─ difference

create_buffer
└─ 基于米级测地距离生成精确多边形缓冲区 (ST_Buffer)
```

空间操作数可以来自：

- GeoJSON Geometry；
- `spatial_regions` 中按 `adcode` 精确解析的实体；
- `spatial_regions` 中按 `region_name` 精确解析的实体；
- Browser GIS Tool 返回的真实 feature geometry。

PostGIS Result 会作为 Observation 进入 Evidence Ledger，随后可以被冻结并作为最终自然语言结论的 Citation 来源。

### GeoSQL v1 空间查询能力

为兼顾大模型自然语言意图理解与数据库物理安全性，项目实现了受控的结构化空间查询工具 `query_geospatial_data`：

- **白名单 Catalog 约束**：仅允许访问受审定的空间表（`spatial_regions` 与 `spatial_control_features`）与白名单几何/属性字段；
- **确定性 PostGIS 模板**：针对 `intersects` / `within` / `distance` / `nearest` 等空间操作仅使用参数化模板编译执行，禁止拼接裸 SQL；
- **Pydantic 结构化 `GeoQueryPlan` Schema 校验与权限守卫**：通过 `contracts.py`、`validator.py` 与 `compiler.py` 对 `GeoQueryPlan`（表/列/操作符白名单与有界 `LIMIT`）执行强 Schema 校验并以只读事务加超时保护编译执行，消除注入风险；同时多类别集合不混铸跨类别集合 `geometry_ref`；
- **Evidence 挂载**：查询返回的要素与统计指标直接转化为结构化 Observation 挂载到 Evidence Ledger，供后续决策与地图渲染工具闭环消费。

---

## RAG 与检索

### Retrieval

项目保留并整合原有检索能力（`PostgresRetrievalAdapter` 默认启用 `RAG_MAX_CHUNKS_PER_DOC=2`，在显式 `standard_code` 查询时自动放宽至 `top_k`，相似度阈值 `threshold=0.35`）：

- PostgreSQL + pgvector 向量检索（协同检索 `policy_chunks` 与作用域受限的上传文档 `document_chunks`）；
- Keyword Search；
- Hybrid Retrieval；
- 可选 Rerank；
- Metadata Filter；
- Spatial Filter（`StandardApplicability` 三级 `ST_Covers` 空间适用性过滤，`unresolved` 严格 Fail-Closed）；
- Follow-up Evidence Reuse；
- 检索通道诊断；
- “没有证据”和“检索服务不可用”状态区分。

### Document Pipeline

文档解析与切分尽量保留原始结构信息：

- Markdown 标题层级；
- Markdown 表格；
- 代码块；
- DOCX 正文与表格；
- Excel Sheet 结构；
- 文档上传、索引与状态生命周期（`DOCUMENT_UPLOAD_ENABLED` 默认 `False`；开启后若 Celery/Redis 不可用，`CeleryDocumentIndexDispatcher` 自动回退进程内 `asyncio.create_task` / 守护线程，配合 `asyncio.to_thread` 执行 MinIO 读取与解析及 `\x00` 字符清洗）。

这些结构最终进入统一 RetrievalPort，而不是让 Controller 直接依赖某一个具体向量库实现。

---

## 核心架构

```text
┌──────────────────────────────────────────────────────────────┐
│                         User / Web UI                        │
└──────────────────────────────┬───────────────────────────────┘
                               │
                               ▼
┌──────────────────────────────────────────────────────────────┐
│                  Search API / Application Service            │
└──────────────────────────────┬───────────────────────────────┘
                               │
                               ▼
┌──────────────────────────────────────────────────────────────┐
│                        Agent Runtime                         │
│  Native Loop (loop.py) · Turn · Trace · max_steps=32         │
│  Evidence · Continuation (geometry_state) · Publication      │
└──────────────┬────────────────────────────────┬──────────────┘
               │                                │
               ▼                                ▼
┌──────────────────────────────┐   ┌───────────────────────────┐
│       Main Controller        │   │       Evidence Ledger      │
│ tool_schemas / parallel / KV │   │ Working → Frozen Evidence  │
└──────────────┬───────────────┘   └─────────────┬─────────────┘
               │                                 │
               ▼                                 │
┌──────────────────────────────┐                  │
│         Tool Runtime         │                  │
├──────────────────────────────┤                  │
│ RAG Tools                    │                  │
│ Browser GIS Tools            │                  │
│ PostGIS / GeoSQL Tools       │                  │
│ Clarify / Limitation         │                  │
└───────┬───────────┬──────────┘                  │
        │           │                             │
        ▼           ▼                             │
┌──────────────┐ ┌────────────────────────────┐   │
│ RetrievalPort│ │ Browser Bridge / OpenLayers│   │
│ pgvector/RAG │ │ MapContext / Tool Receipt  │   │
└──────┬───────┘ └──────────────┬─────────────┘   │
       │                         │                 │
       ▼                         ▼                 │
┌──────────────────┐   ┌──────────────────────┐   │
│ PostgreSQL       │   │ 2D OpenLayers (主路径)│   │
│ pgvector/PostGIS │   │ 3D Cesium (基础预览冻结)│   │
└──────────────────┘   └──────────────────────┘   │
                                                  │
                                                  ▼
                                ┌────────────────────────────┐
                                │      Answer Generator       │
                                │ Frozen Evidence only        │
                                └─────────────┬──────────────┘
                                              ▼
                                ┌────────────────────────────┐
                                │ Optional Grounding Reviewer │
                                │ (EXECUTION_RECEIPT→repair)  │
                                └─────────────┬──────────────┘
                                              ▼
                                ┌────────────────────────────┐
                                │    Publication Boundary     │
                                └─────────────┬──────────────┘
                                              ▼
                                Answer + Citations + MapAction
```

### 关键边界

| 模块 | 负责 | 不负责 |
| --- | --- | --- |
| Main Controller | 理解目标、选择工具、决定下一步 | 执行地图副作用 |
| Agent Runtime | 状态、执行、资源、恢复、发布边界 | 预判业务语义 |
| Tool Runtime | 工具参数验证、执行与 Observation | 最终自然语言回答 |
| Evidence Ledger | 证据身份、激活、冻结与引用 | 决定用户意图 |
| Browser Runtime | 真实地图状态与地图副作用 | Agent 语义规划 |
| PostGIS | 确定性空间关系与几何计算 | 语言推理 |
| Answer Generator | 基于 Frozen Evidence 组织回答 | 新增外部事实 |
| Reviewer | Grounding 审查 | 重新规划任务 |

---

## 评测与验收基线

### 选址合规审查主线验收基线（v1.0 Active）

当前项目主线聚焦**标准驱动的建设项目选址辅助预审**，已全部实测闭环（详尽报告见 [EXPERIMENTS-REPORT.md](docs/thesis/EXPERIMENTS-REPORT.md) 与 [THESIS-BRIEF.md](docs/thesis/THESIS-BRIEF.md)）：

- **空间适用性检索消融（64 条跨区查询）**：Hit@1 `96.88%`、Hit@5 `100.0%`、MRR `0.9844`、跨区误召回率 `0.0%`；
- **确定性守卫与空间计算基准**：8/8 防幻觉守卫 100% 阻断、9 组跨省/多约束 PostGIS 空间基准、5 分带测地 vs CGCS2000 最大相对误差 `0.4599%`；
- **18 项真实 DeepSeek 严格隔离消融**：M3 达 `100.0% (18/18)` 判定准确率、`100.0% (14/14)` 参数准确率、`0.0%` 越界/幻觉率与 `38.92s` 均耗时（对比同模型同提示词下真正无守卫 M2 `77.8%` / `78.6%` / `22.2%` 越界率，以及纯 LLM M1 `55.6%` / `78.6%` / `50.0%`）；
- **3 场景实时 Agent E2E**：单约束冲突（`31.00s`）、单约束合规（`20.25s`）、双约束生态红线刚性否决（`41.77s`）全链路 `published`；
- **全栈自动化回归**：后端 `748 passed` + 前端 `19` Vitest（`115` 用例）+ `4` `tsx` 契约脚本 + `npm run lint` + `vite build` 全绿。

### 36-task GeoAI Evaluation（v0 通用 GIS Agent 历史扩展 Harness）

除上述选址合规主线评测外，仓库保留了早期面向通用 GIS Agent 操作能力的 36 项固定任务基线与 Playwright 端到端 Harness（不作为选址合规 v1.0 主线阻塞项，供通用地图操作回归与后续扩展使用）：

`evals/geoai_agent_36_tasks.json`

覆盖从知识问答到复杂 GIS Agent 连续操作：

| 类别 | 数量 | 主要验证目标 |
| --- | ---: | --- |
| Knowledge | 6 | 检索、证据复用、引用、澄清、无证据限制 |
| Import | 4 | GeoJSON / SHP 导入、稳定 `layer_ref`、失败回执 |
| Layer Control | 6 | 显隐、样式、连续操作、完整 Layer Tree |
| Viewport | 4 | 坐标定位、图层 fit、跨工具 continuation、非法坐标 |
| Feature Observation | 6 | 分页属性读取、稳定 `feature_ref`、精确几何 |
| Spatial Analysis | 6 | PostGIS relation、overlay、Frozen Evidence |
| Recovery | 4 | 失败 observation、Controller 恢复与安全结束 |
| **Total** | **36** | **通用 GIS Agent 扩展操作回归** |

该套件提供 **36 条任务定义与真实浏览器 E2E Harness**，其运行结果由具体执行目录 `evals/results/<run>/results.json` 真实记录决定，不由 README 预先声明。

环境预检：

```bash
python scripts/preflight_geoai_agent_e2e.py
```

完整真实 E2E：

```bash
python scripts/run_geoai_agent_e2e.py
```

该入口严格执行：

```text
preflight
→ Playwright 打开真实前端
→ 真实 Agent / Browser GIS continuation
→ Tool Receipt / MapContext
→ 机器断言
→ results.json
→ evaluator
```

Frontend 也可以单独运行：

```bash
cd frontend
npm run e2e:geoai
```

结果聚合：

```bash
python scripts/evaluate_geoai_agent_results.py path/to/results.json
```

评测器要求每个任务恰好有一条执行结果，并且 `completed=true` 必须由该任务 Manifest 中所有 required assertions 实际通过计算得到。单独提供一个裸 `completed=true` 会被拒绝。

结果汇总输出：

- 总完成数；
- 完成率；
- 各类别完成率；
- 失败任务；
- failure reason。

---

## 三种查询模式

为了兼容不同调用场景，项目没有强制所有 API 都进入 Agent：

| 模式 | 用途 |
| --- | --- |
| `use_generation=false` | 只执行确定性检索，不生成自然语言回答 |
| `mode=linear` | 保留传统线性 RAG 兼容路径 |
| `mode=agent` | 默认生成模式，进入 Agent Runtime |

这使项目可以同时服务“检索 API”“传统 RAG”“多步 Agent”三类需求。

---

## 产品预览与演示指引

### 演示入口与快速体验

为确保演示与面试评审时的高可用与确定性（避免公网网络波动、跨网限制或临时连接中断风险），推荐通过本地一键启动或受控演示环境体验完整交互流程：

- **本地演示入口**：启动前后端后直接访问 `http://localhost:3000`（Windows 答辩/本地演示可直接运行 `powershell -ExecutionPolicy Bypass -File scripts/start_demo_stack.ps1`，内置 `OLLAMA_MODELS=D:\shl\ai-model` 与全栈端口/模型自检；详见下文[快速开始](#快速开始)）
- **访客一键体验（免密直达）**：
  1. 打开系统登录页后，无需输入用户名或密码；
  2. 直接点击界面下方的 **【访客体验】** 按钮；
  3. 系统自动分配临时访客身份（通过安全 JWT 凭据）与体验配额（支持体验检索、图层操作、证据溯源及受控 AI 生成），一键进入 2D/3D 交互工作台。
  > *注：如需体验知识库导入、系统配置等管理员权限，可使用本地测试账号（如 `admin`）登录。*

---

### 面试演示推荐：3分钟可照做任务（Step-by-Step Walkthrough）

进入工作台后，可按照以下标准化任务步骤进行端到端全链路操作演示：

```text
[提问与检索] ───> [Agent多步规划与空间工具] ───> [2D地图联动与合规结果投影] ───> [Citation证据溯源]
```

1. **发起标准检索与选址合规核查**：
   - 在最右侧智能对话框 `Chat` 中通过 `Paperclip` 附件按钮上传拟建地块 GeoJSON / SHP（已登记文件以 `available_files` 徽标展示），并输入标准检索与空间查询指令，例如：
     > *“请核查双流区拟建地块与高速公路安全退距管控带的压占情况，并分层渲染安全管控带、压占冲突区与扣减后合规净用地。”*
   - 或直接点击界面预设的快速示例问题。
2. **观察 Agent Runtime 确定性执行与三区联动**：
   - 紧邻 `Chat` 左侧滑出的 `ComplianceResultPanel` 顶部实时展示 **4 步审查进度条**（查规范 → 查底图 → 空间计算 → 分层渲染），同步投影判定结论、原地块/压占/净用地面积指标及规范依据卡片；
   - 主画布 **2D OpenLayers 地图**自动响应定位并批量渲染黄/红/绿合规图层，左下角 `GroupedLayerPanel` 提供底图、待审地块与合规结果三组图层显隐与定位控制。
3. **核验严格证据链条（Citation）**：
   - 查看生成回答中的引用徽标 `[1]`、`[2]`；
   - 点击徽标或规范依据卡片，查看底层绑定的 **Frozen Evidence**（规范原文切片、来源文件、章节号与段落高亮），验证真实无幻觉的 Grounding 审查机制。
4. **2D/3D 地图视图切换边界**：
   - 点击工作台视图切换按钮可切至冻结预览态的 Cesium 3D 地球（仅支持 `locate_map`、`select_region`、`set_layer_visibility` 基础预览，不含倾斜摄影与三维合规叠加）；建设项目选址合规审查完整交互统一在 **2D OpenLayers** 完成。

---

### 访问受限/网络波动时的兜底方案（离线录屏与截图）

在现场演示、弱网环境或大模型 API 服务受限时，可使用以下完备的离线材料确保演示不受阻碍：

1. **核心工作流高保真截图**：
   - **登录与访客入口**：包含动效背景、免密访客入口与明暗主题
     ![Login page](docs/screenshots/login-light.png)
   - **2D 地图工作台与规范联动**：标准检索、AI 问答、Citation 溯源、图层控制与地图联动
     ![2D map workspace](docs/screenshots/workspace-2d-map.png)
   - **3D 数字地球预览视口（冻结预览边界）**：宏观地理范围定位与基础图层显隐展示
     ![3D globe workspace](docs/screenshots/workspace-3d-globe.png)
2. **演示短录屏备选（1~2 分钟实操视频）**：
   - 建议在面试汇报前准备一段录制好的 1080P 操作短录屏（展示“访客登录 -> 提问规划 -> 地图自动联动渲染 -> 点击引用溯源”全闭环）；
   - 若遇到环境不可达或网络中断，可立即切至本地短录屏播放，保障面试技术演示 100% 稳妥。

---

## 技术栈

### Backend

- Python 3.12+
- FastAPI 0.119+
- Pydantic v2 (2.13+)
- 原生异步 `Controller -> Tool -> Observation` 循环（`loop.py` + `runtime.py`，`tool_schemas.py` 零 `langchain_core` 依赖）
- SQLAlchemy Async
- PostgreSQL + pgvector + PostGIS
- MySQL
- Redis
- OpenAI-compatible LLM API
- MCP Stdio Server (`geoai-compliance-mcp`)
- pytest

### Frontend

- React
- TypeScript
- Vite
- OpenLayers (主工作台 + `tianditu -> osm -> esri` 多源底图回退 + 重叠要素探查)
- proj4 (Shapefile `.prj` CGCS2000 3° 带客户端重投影与 `.cpg` 编码解析)
- Cesium (基础预览冻结)
- Zustand
- Vitest

### Agent / RAG

- Native Async Agent Runtime / Controller Loop (`max_steps=32`, `240s` total / `90s` stage / `120s` httpx timeout)
- Parallel Read-Only Server Tool Batching, Hybrid Server+Browser Scheduling & Cross-Continuation KV Prefix Cache (`__controller_prefix_state__`)
- Unified Tool Calling (`tool_schemas.py`) & Protocol Adaptation
- Browser Continuation (Pause / Resume with `geometry_state`)
- Evidence Ledger (Working / Frozen Evidence & Guardrail Rejections)
- GeoSQL Spatial Query Engine (Pydantic `GeoQueryPlan` Schema + Parameterized SQL)
- Structured Output & Protocol Repair (`answer_repair`)
- Grounding Reviewer
- Publication Boundary
- Hybrid Retrieval (`RAG_MAX_CHUNKS_PER_DOC=2`, `threshold=0.35`)
- Spatial Tooling & Batch Map Rendering Loop (`layers=[...]`, up to 10)

---

## 项目结构

```text
geo-rag-standard-assistant/
├─ Backend/
│  ├─ main.py
│  ├─ tests/
│  └─ app/
│     ├─ api/
│     ├─ core/
│     ├─ mcp/
│     │  └─ compliance_mcp_server.py  # 只读 MCP 合规工具服务端 (geoai-compliance-mcp)
│     ├─ models/
│     └─ services/
│        ├─ agent/
│        │  ├─ loop.py                 # 原生异步 Controller -> Tool -> Observation 循环
│        │  ├─ tool_schemas.py         # 零 langchain_core 依赖 OpenAI Tool Schema 投影
│        │  ├─ orchestration/          # Turn 周期、会话加载、浏览器恢复、工具调度与发布边界
│        │  ├─ graph/                  # 历史测试兼容保留（生产主路径已切至 loop.py）
│        │  ├─ langchain_tooling.py     # 已废弃兼容模块
│        │  ├─ runtime.py
│        │  ├─ controller.py
│        │  ├─ turn_context.py
│        │  ├─ geometry_store.py
│        │  ├─ parameter_grounding.py
│        │  ├─ tool_runtime.py
│        │  ├─ tools.py
│        │  ├─ evidence.py
│        │  ├─ answer_generator.py
│        │  ├─ reviewer.py
│        │  ├─ publication.py
│        │  ├─ structured_candidate.py
│        │  └─ model_client.py
│        ├─ geosql/                    # GeoSQL Pydantic GeoQueryPlan 校验与参数化空间查询引擎
│        ├─ rag/
│        └─ spatial_service.py
│
├─ frontend/
│  ├─ tests/
│  └─ src/
│     ├─ gis/
│     │  ├─ basemapFallback.ts
│     │  ├─ browserBridge.ts
│     │  ├─ frontendExecutor.ts
│     │  ├─ mapContext.ts
│     │  ├─ fileReferenceStore.ts
│     │  ├─ userVectorCapabilities.ts
│     │  └─ openlayersAdapter.ts
│     └─ components/
│        └─ compliance/                # ComplianceResultPanel / GroupedLayerPanel / projectComplianceReview
│
├─ src/geoai/                # 离线数据工程工具集 (Offline Ingestion & Tools)
│  ├─ data/                 # 国家标准定向检索、元数据抽取与正文清洗
│  └─ spatial/              # 行政区划几何与空间要素入库导入器
├─ evals/
│  └─ geoai_agent_36_tasks.json
├─ scripts/
│  ├─ start_demo_stack.ps1  # 本地一键启动与端口/Ollama 模型自检脚本
│  ├─ preflight_geoai_agent_e2e.py
│  └─ evaluate_geoai_agent_results.py
├─ docs/                    # 文档中心（见 docs/README.md）
│  ├─ thesis/               # 论文核心口径、开题材料、章节映射与实验报告
│  ├─ prd/                  # 产品需求与标准语料审计
│  ├─ architecture/         # 系统架构、4大能力域与前端工作台设计
│  ├─ ops/                  # 部署、认证与发布运维
│  ├─ archive/              # 历史计划、评审与证据只读归档
│  └─ screenshots/          # 界面演示截图
├─ docker/
├─ docker-compose.yml
└─ README.md
```

---

## 快速开始

### Non-Docker local development

#### 1. 准备环境

推荐：

- Python 3.12+
- Node.js 20+
- PostgreSQL + pgvector + PostGIS
- MySQL
- Redis（可选缓存 / 演示额度）
- 一个可用的 OpenAI-compatible LLM Endpoint

#### 2. Backend

```bash
cd Backend
python -m venv .venv
```

Windows：

```powershell
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
```

Linux / macOS：

```bash
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

配置 `Backend/.env` 后启动：

```bash
uvicorn main:app --reload --host 0.0.0.0 --port 8000
```

主要配置项：

```env
DATABASE_URL=postgresql+asyncpg://...
MYSQL_URL=mysql+aiomysql://...
REDIS_URL=redis://...

LLM_PROVIDER=deepseek
DEEPSEEK_API_KEY=...
DEEPSEEK_MODEL=deepseek-flash
# Optional; unset for direct connection, set only to a reachable proxy.
DEEPSEEK_PROXY=
EMBEDDING_PROVIDER=ollama
OLLAMA_BASE_URL=http://127.0.0.1:11434
OLLAMA_EMBEDDING_MODEL=qwen3-embedding:4b-q4_K_M
OLLAMA_EMBEDDING_DIMENSIONS=2048
# Optional; unset for direct connection, set only to a reachable proxy.
OPENAI_PROXY=

SECRET_KEY=...
ADMIN_USERNAME=...
ADMIN_PASSWORD=...
```

不要将真实密钥提交到 Git。

#### 3. Frontend

```bash
cd frontend
npm install
npm run dev
```

默认开发地址：

```text
http://localhost:3000
```

本地开发时 `/api` 通过 Vite Proxy 指向 Backend；特殊部署场景可以通过 `VITE_API_URL` 覆盖。

### Optional Docker Compose

也可以使用：

```bash
docker compose up -d
```

启动前应根据 `.env.example` 设置数据库、Redis、对象存储与 LLM 等配置。

---

## 验证与测试

### Backend Agent / GIS 相关测试

```bash
pytest Backend/tests -q
```

### Frontend Unit & GIS Contract

```bash
cd frontend
npm run test:unit
npm run test:gis
```

### Frontend 类型与契约检查

```bash
npm run lint
npm run build
```

### E2E 环境预检

在仓库根目录：

```bash
python scripts/preflight_geoai_agent_e2e.py
```

预检会分别检查：

- 36-task Manifest；
- PostgreSQL 配置与可达性；
- MySQL 配置与可达性；
- Admin Auth 启动配置；
- LLM Credential；
- Backend Health；
- Frontend；
- Browser；
- npm；
- Redis / Docker 可选依赖。

---

## 设计原则

项目遵循以下架构原则：

1. **语义决策归模型，确定性执行归 Runtime。**
2. **Browser 是 WebGIS 实时状态的权威来源。**
3. **PostGIS 是空间关系与叠加计算的权威来源。**
4. **最终知识回答只能基于 Frozen Evidence。**
5. **Candidate 不等于 Published Answer。**
6. **失败状态必须可观察，不能把失败伪装成成功。**
7. **稳定引用优于跨步骤传递内存对象。**
8. **Runtime 保险丝只限制物理资源，不替 Controller 做业务规划。**
9. **协议修复有界，禁止无限重试和隐藏兜底。**
10. **遵循职责边界演进设计，确保系统架构高内聚低耦合。**

---

## 设计文档

文档总索引与后续新增文档存放规范见 [docs/README.md](docs/README.md)。

论文与核心口径（推荐优先查阅）：

- [THESIS-BRIEF.md](docs/thesis/THESIS-BRIEF.md) — 本科毕业论文《标准驱动的 WebGIS 智能空间合规审查方法与系统实现》核心口径总览（唯一真相源）
- [PROPOSAL-MATERIALS.md](docs/thesis/PROPOSAL-MATERIALS.md) — 开题报告全套支撑材料（含 25 条核验参考文献与答辩问答）
- [THESIS-OUTLINE-AND-READINESS.md](docs/thesis/THESIS-OUTLINE-AND-READINESS.md) — 六章论文目录映射与答辩就绪材料
- [EXPERIMENTS-REPORT.md](docs/thesis/EXPERIMENTS-REPORT.md) — 实时数据库与真实大模型量化实验实测报告

核心产品与架构文档：

- [PRD-v1-site-selection-compliance.md](docs/prd/PRD-v1-site-selection-compliance.md) — 建设项目选址合规审查系统产品需求文档（Delivered v1.0）
- [STANDARDS-CORPUS-AUDIT.md](docs/prd/STANDARDS-CORPUS-AUDIT.md) — 324 份标准语料 GIS 可执行性审计与公开法规补库说明
- [SYSTEM-ARCHITECTURE-AND-DOMAINS.md](docs/architecture/SYSTEM-ARCHITECTURE-AND-DOMAINS.md) — 系统总体架构与 4 大能力域代码映射
- [FRONTEND-COMPLIANCE-WORKBENCH-DESIGN.md](docs/architecture/FRONTEND-COMPLIANCE-WORKBENCH-DESIGN.md) — 前端 2D 选址合规审查工作台设计（已落地）
- [MVP-1.0-IMPLEMENTATION-PLAN.md](docs/architecture/MVP-1.0-IMPLEMENTATION-PLAN.md) — 基础场景 1.0 实施清单（已完成交付参考）
- [RAG_SEARCH_FILTERS_RERANK.md](docs/architecture/RAG_SEARCH_FILTERS_RERANK.md) — 检索过滤与重排语义规范
- [AI_ENGINEERING_STANDARDS.md](docs/architecture/AI_ENGINEERING_STANDARDS.md) — AI 辅助软件工程统一执行规范
- [DEPLOY.md](docs/ops/DEPLOY.md) — 环境部署与运维指南

历史规划、设计草稿与阶段交付评审归档见 `docs/archive/`（例如 [region-selection-fusion-prd](docs/archive/superpowers/specs/2026-10-02-geoai-region-selection-standard-spatial-fusion-prd.md)、[architecture-convergence-prd](docs/archive/superpowers/specs/2026-09-30-geoai-agent-framework-reuse-gis-loop-geosql-architecture-convergence-prd.md)）。

---

## License

MIT
