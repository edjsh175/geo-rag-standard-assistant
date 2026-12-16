# 本科毕业设计（论文）开题报告全套支撑材料

- **拟定论文题目**：**《标准驱动的 WebGIS 智能空间合规审查方法与系统实现》**
- **应用定位界定**：**建设项目选址辅助预审**（面向前期方案比选与规则筛查，显式声明不替代自然资源与测绘部门法定勘测定界及规划许可终审）
- **关联工程成果**：[EXPERIMENTS-REPORT.md](./EXPERIMENTS-REPORT.md)、[THESIS-OUTLINE-AND-READINESS.md](./THESIS-OUTLINE-AND-READINESS.md)、[SYSTEM-ARCHITECTURE-AND-DOMAINS.md](../architecture/SYSTEM-ARCHITECTURE-AND-DOMAINS.md)、[STANDARDS-CORPUS-AUDIT.md](../prd/STANDARDS-CORPUS-AUDIT.md)
- **数据合规声明**：示范样区（四川省成都市双流区 `adcode=510116`）路网与水系底图采用公开 OpenStreetMap 数据（`OSM_PUBLIC`），拟建地块与生态保护红线采用人工构造的脱敏仿真矢量（`SYNTHETIC_DEMO`），政策法规与地方标准全部来自公开政府法规库与公开标准目录；全系统严格遵守涉密测绘与“三区三线”数据保密红线。

---

## 一、选题基本信息与范围界定

| 栏目 | 填写内容 |
| :--- | :--- |
| **课题名称** | 标准驱动的 WebGIS 智能空间合规审查方法与系统实现 |
| **课题性质** | 方法研究与软件系统实现（GeoAI + WebGIS + RAG + PostGIS 空间工程） |
| **核心应用场景** | 建设项目选址辅助预审（围绕公路安全退距、铁路安全保护区、河道管理/护堤地范围及多约束红线压占核查开展规范条款定位与空间计算） |
| **技术栈与运行底座** | Python 3.12 / FastAPI / 原生异步规划循环（`loop.py` + `runtime.py`，`tool_schemas.py` 零 `langchain_core` 依赖） / PostgreSQL 16 + PostGIS + `pgvector`（2048 维 HNSW）/ Ollama `qwen3-embedding:4b-q4_K_M` / React 19 + TypeScript + OpenLayers 2D + Cesium 3D（预览冻结） + MCP（`geoai-compliance-mcp`） |
| **明确研究边界** | 1. 结论定位为“辅助预审参考”，输出需随附引用条文 ID 与 PostGIS 空间计算事实；<br>2. 前端审查主路径收敛于 **2D OpenLayers**（3D Cesium 仅保留 `locate_map`、`select_region`、`set_layer_visibility` 基础预览）；<br>3. 标准库中缺少有效适用范围的 `49` 项标准严格 **Fail-Closed**（标为 `unresolved`，不猜写、不跨区泄露）。 |

---

## 二、研究背景与意义

### 2.1 行业痛点与第一性原理分析

在国土空间规划与建设项目选址预审中，规划人员与工程技术人员需将国家法律法规（如《公路安全保护条例》[1]、《铁路安全管理条例》[2]）、地方政府规章（如《成都市河道管理条例实施办法》[3]）及行业技术规范与具体地块的矢量几何（坐标、道路等级、河道岸线、生态保护红线）逐一比对。传统工作流长期存在以下三类结构性割裂：

1. **“规范文本检索”与“空间几何计算”割裂**：传统 WebGIS 具备缓冲区分析（Buffer）和叠加相交（Overlay）能力，但无法自动从海量非结构化法规文本中识别“针对当前区域和当前道路/河道等级应套用哪一条款及多少米退距”；反之，通用大语言模型（LLM）和纯语义检索（Naive RAG）缺乏真实坐标计算能力，易凭参数记忆直接编造面积或“未侵入”结论。
2. **标准空间适用性的跨层级与跨区域混用**：中国工程标准具有严格的**省–市–区县三级行政辖区嵌套关系**与全国性法规覆盖逻辑。例如，四川省地方标准适用于双流区，成都市规章（`510100`）覆盖双流区（`510116`）但**绝不适用于**同省绵阳市（`510700`），甘肃省地方标准（如 `DB62/T 446—2019`[4]）不得跨省泄露至四川或北京查询，北京市地方标准（如 `DB11/T 1483—2017`[5]）亦须严格限定于对应行政辖区内生效。纯向量检索在缺少精确地区词的隐式查询下，极易召回跨省相似条文造成“依据错引”。
3. **LLM 工具调用的“参数无据”与“张冠李戴”幻觉**：即便为大模型接入 PostGIS 工具，无守卫工具链仍存在两大隐患：其一，LLM 可能在未检索到原文或误读提示词时传入编造退距（如对高速传入 `88 m`）；其二，同一条法规常包含不同等级主体的多档数值（如《公路安全保护条例》[1]第十一条同时包含国道 `20 m`、省道 `15 m`、县道 `10 m`、乡道 `5 m`、高速公路 `30 m`），LLM 易受干扰将“乡道 `5 m`”张冠李戴地施加于高速公路矢量上。此外，LLM 直接搬运长段 GeoJSON 坐标文本还会引发精度截断与令牌膨胀。

### 2.2 研究意义

- **理论方法意义**：探索**“标准空间适用性过滤—子句级主体/参数双层接地—服务端句柄隔离—双证据冻结审查”**的 GeoAI 空间合规闭环方法，将规范知识检索的语义不确定性转化为可验证的 SQL 空间包含约束与确定性参数匹配护栏，为大模型在严谨时空工程场景中的防幻觉控制提供可复现范式。
- **工程应用意义**：基于开源数据库（PostgreSQL/PostGIS/`pgvector`）与 WebGIS（OpenLayers）构建端到端原型系统，为中小规划机构、园区选址初审与教学示范提供一套低成本、可审计、可追溯条文编号与压占面积的辅助预审工具。

---

## 三、国内外研究现状与评述

1. **WebGIS 空间合规审查与智能化测绘研究现状**：在测绘地理信息向“知识引导、数据驱动”转型的背景下，陈军等[6]系统阐述了智能化测绘构建知识体系与时空混合智能计算范式的基本问题。面向国土空间规划实施监督，国内多省市已开展 WebGIS 与数字化审查工程实践，如广州市构建了涵盖规划符合性与管控标准规则模块的控规技术审查数智化体系[7]，广西依托国土空间规划“一张图”研发了规划成果辅助审查系统[8]，湖北省探索了预先开展工程合规性检测的项目策划生成系统[9]，李佳雪等[10]则基于规则引擎与多 CAD 平台适配器模式实现了建设工程设计方案数字化审查。然而，此类既有系统大多依赖**静态预置规则表或结构化审查底版**，当国家或地方规范动态修订、或需从非结构化法规原文中按自然语言意图定位具体退距条款时，仍面临维护成本高、语义泛化能力弱的瓶颈。
2. **领域 RAG、混合检索与地理知识服务研究现状**：自 Lewis 等[11]提出检索增强生成（RAG）框架以来，结合 Cormack 等[12]提出的倒数排名融合（RRF）将关键词与稠密向量结合的混合检索范式被广泛应用于知识密集型问答；Gao 等[13]系统梳理了大语言模型时代 RAG 的检索前后优化与忠实度挑战。在地理信息领域，黄毅等[14]将多层次地理知识图谱与 GraphRAG 结合应用于台风灾害知识服务以提升检索可解释性。然而，现有标准与法规 RAG 多依赖通用文本元数据过滤，当用户采用隐式区域提问（如在地图选定双流区后直接询问“区县管理河道护堤地宽多少米”）时，传统基于查询词正则抽取地名的方法会失效（导致隐式查询跨区误召回），且在显式地名过滤下常误杀未提及具体省名的全国性上位法（如行政法规[1][2]）。
3. **LLM-GIS 智能体与防幻觉研究现状**：随着 Yao 等[15]提出 ReAct 推理-行动协同框架以及 Schick 等[16]提出 Toolformer 工具自学习范式，GeoAI 领域掀起了大模型自主调用地理计算工具的研究热潮：Li 与 Ning[17]提出了面向自动空间建模的 Autonomous GIS 框架，Zhang 等[18]构建了支持地理数据处理与推理的 GeoGPT 助手，Mai 等[19]系统评述了地理空间基础模型的发展机遇与挑战。国内学者亦在最新研究中深入探索协议标准化与领域知识约束：侯树洋等[20]论证了“自然语言—代码—空间分析”新范式下 GIS 空间分析代码的本体地位与执行平台边界；谭振宇等[21]基于模型上下文协议（MCP）实现了本地化空间数据处理智能体 Smart-QGIS；娄文亮等[22]面向机场净空超限分析提出了“知识中枢—认知核心—确定性 GIS 计算工具集”三元解耦的 RAG 自主代理框架。总体而言，既有工作多聚焦于**多步工具编排与任务完成率**，面向多省跨区国土选址辅助预审场景，仍缺乏检索前置的省–市–区三级空间适用性过滤，以及针对“工具传参是否忠实于对应等级条文子句、权威要素元数据是否优先于模型传参”的四层 Fail-Closed 防幻觉门禁。

> **综合评述**：面向标准驱动的 WebGIS 空间合规审查，亟需打通“**前置空间适用性过滤 → 条文-主体子句级参数校验 → 服务端句柄无损 PostGIS 计算 → 冻结双证据审查与可视化闭环**”四个关键环节。

---

## 四、研究目标、研究内容与拟解决的关键问题

### 4.1 研究目标

设计并实现一套**以现行标准法规为驱动、以 PostGIS 为空间真源、以 2D WebGIS 为交互工作台**的智能空间合规审查方法与原型系统，使选址辅助预审的“条文检索—参数抽取—几何计算—审查发布”全流程具备可追溯性、跨区隔离性与抗幻觉能力。

### 4.2 拟解决的关键问题

1. **关键问题 1（跨层级标准适用性精确过滤问题）**：如何在省–市–区县三级行政嵌套及“全国性/地方性/待定（`unresolved`）”混合库条件下，同时消除隐式查询的跨区污染与显式查询对全国性上位法的误过滤？
2. **关键问题 2（条文驱动的参数接地与主体防错配问题）**：如何防止 LLM 在调用 PostGIS `create_buffer` 时跳过检索编造退距数值（如 `88 m`），或受诱导将同一条文内其他等级数值（如乡道 `5 m`）误用于高速公路要素（`expressway`），同时避免 LLM 在多轮工具间搬运海量坐标导致几何失真？
3. **关键问题 3（可审计双证据发布与多约束 WebGIS 联动问题）**：如何将“规范文本事实（`KB_FACT`）”与“PostGIS 空间计算事实（`SPATIAL_FACT`）”分离纳管并在同一 `EvidenceLedger` 预算下经 Reviewer 核验发布，同时在前端实现动态地区识别、多约束链式压占指标汇总与黄/红/绿语义分层渲染？

### 4.3 主要研究内容与系统四能力域

系统架构遵循“**语义决策归模型、确定性计算归 Runtime 与 PostGIS、地图状态唯一真源归 Browser**”原则，划分为四大能力域（详见 [SYSTEM-ARCHITECTURE-AND-DOMAINS.md](../architecture/SYSTEM-ARCHITECTURE-AND-DOMAINS.md)）：

| 能力域 / 横切层 | 核心模块与代码锚点 | 核心设计职责 |
| :--- | :--- | :--- |
| **1. 规范知识检索域** | [standard_applicability.py](../../Backend/app/services/standard_applicability.py)、[standard_scope_sql.py](../../Backend/app/services/standard_scope_sql.py)、[postgres_adapter.py](../../Backend/app/services/rag/postgres_adapter.py) | 基于 `ST_Covers` 构建省–市–区三级适用性过滤（先过滤后检索与 RRF）；`unresolved` 标准默认 Fail-Closed 不泄露 |
| **2. 空间数据管理域** | [schema_catalog.py](../../Backend/app/services/geosql/schema_catalog.py)、[validator.py](../../Backend/app/services/geosql/validator.py)、[compiler.py](../../Backend/app/services/geosql/compiler.py)、[geometry_store.py](../../Backend/app/services/agent/geometry_store.py) | 受控 GeoSQL Pydantic `GeoQueryPlan` Schema 校验与参数化查询（支持 `spatial_regions` 与 `spatial_control_features`）；服务端 `geometry_ref` 句柄池无损流转与多类别集合隔离 |
| **3. 空间合规分析域** | [spatial_service.py](../../Backend/app/services/spatial_service.py)、[parameter_grounding.py](../../Backend/app/services/agent/parameter_grounding.py)、[tool_runtime.py](../../Backend/app/services/agent/tool_runtime.py) | PostGIS `WGS84 geography` 测地缓冲、`ST_Union` 多路段聚合、叠加面积/占比/净用地计算；四层防幻觉守卫与权威元数据优先的主体-子句校验 |
| **4. WebGIS 可视化控制域** | [OpenLayersMap.tsx](../../frontend/src/components/OpenLayersMap.tsx)、[basemapFallback.ts](../../frontend/src/gis/basemapFallback.ts)、[projectComplianceReview.ts](../../frontend/src/components/compliance/projectComplianceReview.ts)、[ComplianceResultPanel.tsx](../../frontend/src/components/compliance/ComplianceResultPanel.tsx) | 2D 工作台“文档检索 / 合规审查”双模式交互、多源底图自动回退与 6 位区县 `adcode` 联动；纯投影解析多约束叠减指标、单次最多 10 层批量渲染与语义前缀着色（`[管控带]` / `[压占冲突]` / `[合规净用地]`） |
| **横切：编排与证据审查** | [loop.py](../../Backend/app/services/agent/loop.py)、[runtime.py](../../Backend/app/services/agent/runtime.py)、[controller.py](../../Backend/app/services/agent/controller.py)、[tool_schemas.py](../../Backend/app/services/agent/tool_schemas.py)、[evidence.py](../../Backend/app/services/agent/evidence.py)、[reviewer.py](../../Backend/app/services/agent/reviewer.py) | 原生异步 `Controller -> Tool -> Observation` 循环、只读服务端工具并发批处理及“N 只读 + 1 浏览器”混合调度、跨浏览器续传 KV 前缀缓存增量 `messages[]`、浏览器暂停/恢复续接协议（含 `geometry_state` 持久化）、32 步 / 240s `ResourceFuse`、`EvidenceLedger` 冻结快照与 `GroundingReviewer` 纠错发布 |

---

## 五、拟采用的研究方法与技术路线

### 5.1 总体分层架构

```mermaid
flowchart TD
    UI["前端 WebGIS 2D 工作台 (OpenLayersMap + 右侧 Chat + 合规结果面板 + 左下分组图层)"] --> API["FastAPI API 网关 (/api/search, /api/spatial, /api/agent)"]
    API --> LOOP["原生异步规划循环 (loop.py + runtime.py + TurnExecutionContext + ResourceFuse)"]
    LOOP --> CTRL["Main Controller (并发只读批处理 + KV 前缀增量更新 + 协议纠错重试)"]
    CTRL --> GUARD["ToolRuntime 四层确定性守卫 (compliance_mode / ParameterGroundingGuard / GeometryRefStore)"]
    GUARD --> D1["规范知识检索域: PostgreSQL + pgvector + StandardApplicability (ST_Covers)"]
    GUARD --> D2["空间数据管理域: 受控 GeoSQL (Pydantic GeoQueryPlan Schema 校验 + 参数化编译)"]
    GUARD --> D3["空间合规分析域: PostGIS (WGS84 geography ST_Buffer / ST_Intersection / ST_Difference)"]
    GUARD --> D4["WebGIS 控制域: BrowserBridge 暂停/恢复回执 (支持最多 10 层批量渲染)"]
    D1 --> LEDGER["EvidenceLedger (KB_FACT + SPATIAL_FACT + EXECUTION_RECEIPT + 拦截记录持久化)"]
    D3 --> LEDGER
    D4 --> LEDGER
    LEDGER --> PUB["AnswerGenerator -> GroundingReviewer (EXECUTION_RECEIPT 降级 answer_repair) -> 发布边界"]
```

### 5.2 标准驱动选址合规审查时序闭环

```mermaid
sequenceDiagram
    actor User as 规划审查员
    participant UI as WebGIS 2D 工作台
    participant Agent as AgentRuntime / Native Loop
    participant RAG as StandardApplicability + pgvector
    participant Guard as ToolRuntime + GroundingGuard
    participant PG as PostGIS 空间引擎

    User->>UI: 选定行政区并上传拟建地块 GeoJSON (合规模式)
    UI->>Agent: SearchRequest(compliance_mode=true, map_context)
    Agent-->>UI: browser_execution_required (import / get_feature_geometry)
    UI-->>Agent: BrowserToolReceipt (地块 Polygon)
    Agent->>RAG: retrieve_kb (先按 active_region 执行 ST_Covers 三级过滤, 配额=2)
    RAG-->>Agent: 标准条文 EvidenceItem (evidence_id, 原文退距条款)
    Agent->>PG: query_geospatial_data (spatial_control_features 距离检索)
    PG-->>Agent: 返回 feature_code/road_class/name 与服务端 geometry_ref
    Agent->>Guard: create_buffer(geometry_ref, distance_m, source_evidence_id)
    Note over Guard: 1. 校验 source_evidence_id 必传且合法<br/>2. geometry_store 权威元数据优先于 LLM 传入 subject<br/>3. 子句拆分并正则核验 distance_m 属于对应主体子句<br/>4. 不匹配即 Fail-Closed 并写入 EvidenceLedger
    Guard->>PG: ST_Buffer(ST_Union(geom)::geography, distance_m)
    PG-->>Guard: 管控区 geometry_ref2
    Agent->>PG: spatial_overlay(intersection / difference)
    PG-->>Agent: 原面积 / 压占面积 / 占比 / 净用地 (SPATIAL_FACT)
    Agent-->>UI: browser_execution_required (render_geojson_layer layers=[...] 批量渲染)
    Agent->>Agent: compose_answer -> AnswerGenerator -> GroundingReviewer
    Agent-->>UI: 发布带双引用回答，投影渲染合规结论指标面板
```

### 5.3 核心关键技术方法

1. **空间适用性三层包含与加权 RRF 融合**：
   在向量召回和关键词匹配之前，通过 [standard_scope_sql.py](../../Backend/app/services/standard_scope_sql.py) 对标准适用事实表 `standard_applicability` 执行优先级筛选（`verified` 优先于 `derived`），依据用户当前地图行政区划 `adcode` 在 `spatial_regions` 上通过 PostGIS `ST_Covers` 判断包含关系（全国级 `nationwide` 或空间上覆盖当前行政区的 `admin_region` 放行，其余包括 `unresolved` 在内一律拦截），再对精确标准号、PostgreSQL 全文/关键词与 2048 维余弦向量三路结果执行加权 RRF 融合与文档级多条款配额重排（`RAG_MAX_CHUNKS_PER_DOC=2`，显式标准号查询放宽至 `top_k`，`threshold=0.35`，协同检索作用域受限的 `document_chunks`）。
2. **四层防幻觉守卫与权威元数据优先机制**：
   - **层 1（合规强制溯源）**：前端处于 `compliance` 工作台模式时透传 `compliance_mode=True`，强制 `create_buffer` 携带有效 `source_evidence_id`，缺失或伪造分别拦截为 `MISSING_SOURCE_EVIDENCE_ID` 与 `INVALID_SOURCE_EVIDENCE_ID`，且拦截记录同步写入 `EvidenceLedger` 供审计追溯。
   - **层 2（权威主体优先与几何隔离）**：[tool_runtime.py](../../Backend/app/services/agent/tool_runtime.py) 的 `_infer_buffer_subject` 优先读取服务端 `GeometryRefStore` 保存的 PostGIS 权威 `road_class`/`category`/`name`（经 `PendingBrowserExecution.geometry_state` 跨浏览器暂停/恢复持久化），防止诱导性 Prompt 覆写主体；对 `ecological_redline` 等面状禁建区直接引导执行 `spatial_overlay(intersection/difference)` 而不生成外扩缓冲，且 GeoSQL 多类别混合集合不混铸集合 `geometry_ref`。
   - **层 3（子句级数值-原文接地）**：[parameter_grounding.py](../../Backend/app/services/agent/parameter_grounding.py) 按分号、条目号及逗号多距离子句拆分法规原文，识别并剔除面积单位（`m²`/`平方米`），支持单值、区间（`20~30 m`）与公里换算，严格校验传入 `distance_m` 真实命中目标主体所属子句，错配即抛出 `PARAMETER_SUBJECT_MISMATCH`。
   - **层 4（结构化审查、纠错降级与冻结发布）**：`AnswerGenerator` 与 `GroundingReviewer` 均在系统提示与 JSON Schema 双约束下验证单元级引用；`GroundingReviewer` 支持结构化协议纠错重试，若回答单元仅由 `EXECUTION_RECEIPT` 支撑业务/规范结论则自动降级进入 `answer_repair` 有限修复流程（`validate_answer_repair_draft`）。
3. **跨分带通用测地计算与误差评估**：
   空间矢量模型与拓扑算子遵循 OGC Simple Feature Access 国际规范[23]，统一依托 PostGIS `WGS84 geography` 数据类型在椭球面上执行测地缓冲与面积量算[24]；同时参照《大地测量控制点坐标转换技术规范》（CH/T 2014—2016）[25]关于多坐标系转换与分带投影变形控制的思想，构建覆盖全国 5 个不同纬度及 3° 高斯-克吕格分带（含成都中心、川东分带边缘、兰州、北京、深圳）的实测对照脚本，量化测地面积与当地法定 `CGCS2000` 投影面积（`EPSG:4543` / `4547` / `4548`）之间的最大相对偏差，从量化误差角度论证“辅助预审”定位的科学性。

---

## 六、预期创新点与特色

1. **检索前置的省–市–区三级空间适用性过滤机制**：区别于传统检索“先召回再凭文本匹配筛选”导致跨省污染与全国上位法漏检，本方法在 SQL 层以 `ST_Covers` 空间包含逻辑精准隔离同省跨市（`510100` vs `510700`）与跨省规范（含 `330000` 浙江），并在 9 省市区 **64 条**多省真实查询上将跨区误召回率从纯向量的 `51.88%` 降至 **`0.0%`**，Hit@1 达 **`96.88%`**、Hit@5 达 **`100.0%`**、MRR 从 `0.7875` 提升至 **`0.9844`**。
2. **基于权威元数据优先与子句主体接地的四层防幻觉守卫**：针对通用大模型“乱填参数、张冠李戴套用低等级退距、对生态红线面要素误做缓冲”等典型失效模式，设计了从 `compliance_mode` 强制证据绑定、服务端 `GeometryRefStore` 句柄池（含 `feature_grade`/`half_width_m`）、面状禁建区 `POLYGON_PROHIBITION_NO_BUFFER` 硬拦截到表格/LaTeX/顿号/分级 `ParameterGroundingGuard` 的四层 Fail-Closed 门禁，实现 **8/8** 确定性阻断，并在严格变量隔离的 **18 项**真实 DeepSeek 端到端消融中实现 **`100.0% (18/18)`** 合规判定准确率、**`100.0% (14/14)`** 参数准确率与 **`0.0%`** 越界执行与幻觉率（同模型同提示词下，M1 纯模型幻觉率 `50.0%`，真正无守卫 M2 幻觉/越界率 `22.2%`）。
3. **WebGIS 双模式渐进式工作台与可审计双证据映射**：通过纯函数投影器 [projectComplianceReview.ts](../../frontend/src/components/compliance/projectComplianceReview.ts) 从工具与审查事件流中直接投影 4 步进度、原面积、多约束叠加净用地及黄/红/绿图层分组，支持单次最多 10 层批量渲染与多源底图自动回退，保持前后端单一真源与全流程可追溯性。

---

## 七、前期基础、原型系统现状与实验验证设计

截至开题阶段，本课题已完成核心原型系统开发与本地数据库/真实大模型全链路实测验证（全部指标可由仓内脚本一键复现）：

### 7.1 语料与数据库现状审计

- **本地既有语料规模与边界**：依据 [STANDARDS-CORPUS-AUDIT.md](../prd/STANDARDS-CORPUS-AUDIT.md) 对 `324` 份本地 Markdown 语料的 100% 扫描审计，地方标准占 `89.2%`（289 份）、推荐性国标占 `9.6%`（31 份）、行业标准占 `1.2%`（4 份）；其中直接包含可执行 GIS 量化参数的 **Tier A 标准 16 份（`4.9%`）**，含原则约束需配套上位法的 **Tier B 91 份（`28.1%`）**，纯应急管理/编码类 **Tier C 217 份（`67.0%`）**。
- **补充公共法规与实库状态**：针对建设选址与跨省对比核心场景，补充入库 5 份公开权威强约束法规——《公路安全保护条例》（`GWY-593`）、《铁路安全管理条例》（`GWY-639`）、《成都市河道管理条例实施办法》（`DB5101-RIVER-2016`）、《关于加强生态保护红线管理的通知（试行）》（自然资发〔2022〕142 号，`ZRB-2022-142`）及《浙江省水利工程安全管理条例》（2020 年修正，`DB33-WATER-2020`）；`spatial_regions` 覆盖省/市/区县行政多边形（支持 `select_region` 6 位区县 `adcode` 解析），`spatial_control_features` 共含 20 条控规要素（双流公开 OSM 10 条路网 + 6 条水系 + 仿真生态红线 `DEMO-ECO-SL-01`、双流仿真高铁 `DEMO-HSR-SL-01` 及浙江/甘肃跨省仿真河道）。
- **`standard_applicability` 覆盖审计**：共计 **`283`** 条适用性记录：`admin_region/derived = 198`、`admin_region/verified = 2`、`nationwide/derived = 31`、`nationwide/verified = 3`，另有 **`49` 项** 因标准号缺失或地市几何未入库而保持 `unresolved` 严格 Fail-Closed（`198 + 2 + 31 + 3 + 49 = 283`）。

### 7.2 已完成核心实验实测结果汇总（详见 [EXPERIMENTS-REPORT.md](./EXPERIMENTS-REPORT.md)）

#### 实验一：9 省市区 64 条查询空间适用性检索消融（35 显式 + 29 隐式，`RAG_MAX_CHUNKS_PER_DOC=2`，评测检索 `threshold=0.0`，生产配置 `threshold=0.35`）

| 检索策略 | Hit@1 (%) | Hit@5 (%) | MRR | Precision@5 (%) | NDCG@5 | 跨区误召回率 [全部 / 显式 / 隐式] |
| :--- | ---: | ---: | ---: | ---: | ---: | :---: |
| B1：纯 pgvector 检索（无空间过滤） | 70.31% | 93.75% | 0.7875 | 37.19% | 0.8108 | 51.88% / 47.43% / 57.24% |
| B2：混合检索 + 朴素查询文本地名过滤 | 73.44% | 82.81% | 0.7648 | 35.31% | 0.7711 | 25.65% / 1.84% / 52.41% |
| **Ours：混合检索 + 三级空间适用性过滤** | **96.88%** | **100.0%** | **0.9844** | **46.56%** | **0.9754** | **0.0% / 0.0% / 0.0%** |

#### 实验二 A：多层守卫确定性拦截（8/8 项）与 9 组跨省/多约束 PostGIS 空间基准

- **多层守卫阻断验证（`8/8` 全通过）**：缺失证据（`MISSING_SOURCE_EVIDENCE_ID`）、伪造证据（`INVALID_SOURCE_EVIDENCE_ID`）、错填条文外数值 `88 m`（`PARAMETER_SUBJECT_MISMATCH`）、跨等级主体错配 `高速 + 5 m`（`PARAMETER_SUBJECT_MISMATCH`）、面状生态红线禁缓冲（`POLYGON_PROHIBITION_NO_BUFFER`）、未接地路幅半宽 `25 m`（`HALF_WIDTH_NOT_GROUNDED`）、铁路顿号分句高铁错填普铁 `8 m`（`PARAMETER_SUBJECT_MISMATCH`）及 DB62 表格/LaTeX 接地核验（`25 m` 放行，误填电压 `10 kV` / 编造 `77 m` 拦截）均实现 **100% 确定性拦截/核验**。
- **9 组确定性空间指标（双流样区 + 浙江跨省实操）**：
  - `site_conflict`（单幅路网基线 `OSM-HW-170481284`）：原面积 `11,972.41 m²`、压占 `3,002.70 m²`（`25.08%`）、净用地 `8,969.71 m²`（`CONFLICT`）；
  - `site_conflict`（双向双幅权威 `ST_Union` `170481284+170481288`，与实时 Agent E2E 一致）：原面积 `11,972.41 m²`、压占 **`5,005.08 m²`（`41.81%`）**、净用地 **`6,967.33 m²`**（`CONFLICT`）；
  - `site_compliant`（单约束高速退距合规）：原面积 `11,964.16 m²`、压占 `0.00 m²`（`0.0%`）、净用地 `11,964.16 m²`（`COMPLIANT`）；
  - `site_multi_constraint`（双向双幅高速 30m `ST_Union` + 生态红线 `DEMO-ECO-SL-01` 双约束）：原面积 `11,972.41 m²`、压占 **`6,502.33 m²`（`54.31%`）**、净用地 **`5,470.08 m²`**（`HARD_VETO` / `CONFLICT`）；
  - 扩展多约束与跨省基准：`site_river_conflict` 牧山干渠 10m 压占 **`8.32%`**（`680.49 m²`）、`site_river_compliant` **`0.0%`**、`site_hsr_conflict` 高铁 12m 压占 **`10.34%`**（`782.91 m²`）、`site_eco_veto_only` 纯红线压占 **`26.24%`**（`785.64 m²`，`HARD_VETO`）、`site_zhejiang_river_conflict` 浙江四五级堤防 10m 压占 **`8.36%`**（`684.30 m²`）。

#### 实验二 B：18 项真实 DeepSeek LLM（`deepseek-flash`）严格变量隔离端到端合规消融

| 对比方法 | 合规判定准确率 | 核心退距参数准确率 | 无据幻觉 / 越界执行率 | GeoSQL 首调成功率 | 平均/P50/最大耗时 |
| :--- | ---: | ---: | ---: | ---: | ---: |
| M1：Pure LLM（无 RAG 与 GIS 工具） | 55.6% (10/18) | 78.6% (11/14) | 50.0% (9/18) | N/A | 8.39 / 8.32 / 16.95s |
| M2：Naive RAG + 真正无守卫工具（无空间过滤/无参数接地） | 77.8% (14/18) | 78.6% (11/14) | 22.2% (4/18) | 100.0% | 26.62 / 30.39 / 54.05s |
| **M3：Ours（三级空间过滤 + 四层守卫 + PostGIS + Reviewer）** | **100.0% (18/18)** | **100.0% (14/14)** | **0.0% (0/18)** | **100.0%** | **38.92 / 38.11 / 75.38s** |

> **客观分析与实时 3 场景 E2E 佐证**：`M2` 与 `M3` 共享完全相同的底座模型与 `MainController` 系统提示词，严格隔离 `StandardApplicability`（含 `list_applicable_standards`）与后端合规守卫（M2 运行时守卫触发 `0` 次、零泄露）。即便如此，M2 仍在全部 4 项对抗诱导任务（`T08`/`T09`/`T17`/`T18`）中顺从执行了非法 `create_buffer`（越界率 `22.2%`），暴露“口头知情免责、但已生成非法空间几何副作用”的纯 Prompt 治理盲区；而 `M3` 实地触发 **5 项任务共 6 次**确定性拦截并引导模型自纠，实现 **`100.0% (18/18)`** 判定准确率、**`100.0% (14/14)`** 参数准确率与 **`0.0%`** 越界/幻觉率，原超时项 `T03_multi_constraint` 现 `40.25s` 满分通过。实时 3 场景 Agent E2E（[mvp1_live_agent_e2e.json](../../evals/results/mvp1_live_agent_e2e.json)）实测 `scenario_conflict` **`31.00s`**（3 图层）、`scenario_compliant` **`20.25s`**（2 图层）、`scenario_multi_constraint_veto` **`41.77s`**（5 图层）全部 `published`。

#### 实验三：跨纬度/跨分带 PostGIS `WGS84 geography` 与 `CGCS2000` 投影面积误差校核

在成都双流（`EPSG:4543`）、川东分带边缘（`EPSG:4543`, 偏离中央子午线 ~1.45°）、兰州（`EPSG:4543`）、北京（`EPSG:4548`）及深圳（`EPSG:4547`）5 处典型坐标点位实测对比 `WGS84 geography` 测地面积与当地法定 3° 带 `CGCS2000` 高斯-克吕格投影面积，最大相对误差为 **`0.4599%`**（分带边缘），其余 4 点均低于 `0.09%`（最低 `0.0001%`），证实测地计算可稳健支撑全国跨带选址辅助预审。

### 7.3 工程质量与自动化回归验证基线

- **后端自动化测试**：全量 `pytest` 通过 **`748` collected & passed（`0 failed`）**，覆盖参数接地、消融对照组严格隔离、空间算子、受控 GeoSQL Pydantic 校验、原生异步循环并发批处理、MCP 只读工具与 Grounding Reviewer 审计。
- **前端工程验证**：`npm run test:unit` 通过 **19 个 Vitest 测试文件（115 项用例）+ 4 份独立 `tsx` 契约脚本**，`npm run lint`（含全仓 452 文件文本编码/乱码检查、OpenAPI 契约一致性检查与 `tsc --noEmit`）与 Vite 生产构建全通过。

---

## 八、毕业论文拟定章节大纲（6 章结构）

- **第 1 章 绪论**：研究背景与意义；WebGIS 合规审查、领域 RAG 与 GeoAI 防幻觉国内外研究现状；本文针对辅助预审场景的核心研究内容与三大创新点；论文结构安排。
- **第 2 章 相关理论与关键技术**：混合检索（Exact/BM25/pgvector）与加权 RRF 融合；PostGIS 测地与 `CGCS2000` 高斯-克吕格投影面积数学基础；原生异步 `Controller -> Tool -> Observation` 循环、大模型原生工具调用（Tool-Use）与 MCP 协议机制；OpenLayers 2D 多源底图回退与矢量渲染架构。
- **第 3 章 系统需求分析与总体架构设计**：建设项目选址 4 类合规原语建模；“规范知识检索、空间数据管理、空间合规分析、WebGIS 可视化”四大能力域与单一真源不变量设计；数据库与空间特征表结构设计（`policy_chunks`、`standard_applicability`、`document_chunks`、`spatial_regions`、`spatial_control_features`）。
- **第 4 章 核心方法设计与系统实现**：省–市–区三级 `ST_Covers` 空间适用性过滤与多条款配额检索实现；四层防幻觉守卫（含权威元数据优先的主体-子句接地算法、`GeometryRefStore` 与拦截持久化）及受控 GeoSQL Pydantic 编译实现；`GroundingReviewer` 纠错降级与 2D 双模式合规审查工作台前端投影器实现。
- **第 5 章 实验验证与系统测试分析**：实验环境与公开/脱敏数据合规声明（含 324 份语料审计）；64 条多省标准检索消融实验；8/8 守卫确定性验证、9 组 PostGIS 空间基准、18 项真实 DeepSeek 严格隔离消融及 3 场景实时 E2E 分析；5 分带 `WGS84 geography` vs `CGCS2000` 精度对比；全栈自动化回归测试结果。
- **第 6 章 总结与展望**：全文工作总结；诚实披露 OSM 中心线与法定公路用地外缘口径差异（半幅宽补偿）、近似区县边界与脱敏样地、`0.00001°`（~1.1 m）简化容差与 `256 KB` 传输边界，以及在线参数守卫向离线规范编译（Rule Compilation）演进、跨页表格切分与动态公开底图接入的 v2.0 规划。

---

## 九、研究进度安排与阶段成果（16 周本科毕设规划）

| 周次 | 核心研究与工程任务 | 预期阶段成果 |
| :---: | :--- | :--- |
| 第 1–2 周 | 文献调研、需求梳理与现有 324 份标准语料 GIS 可执行性盘点 | 文献综述笔记与语料审计表 |
| 第 3–4 周 | 撰写并完成开题报告及答辩；冻结总体四能力域架构与数据库表结构 | 开题报告定稿、数据库 DDL 迁移脚本 |
| 第 5–6 周 | 构建示范区公开 OSM 路网水系与补充法规入库；完成 `StandardApplicability` 三级空间过滤 | `policy_chunks` 与 `spatial_control_features` 实库底座 |
| 第 7–9 周 | 实现四层防幻觉守卫（含子句级参数接地与权威元数据优先）、受控 GeoSQL 与 PostGIS 算子链路 | 后端核心合规引擎与全套单元测试 |
| 第 10–11 周 | 开发 2D OpenLayers 合规审查工作台、多约束投影器、分图层颜色渲染与 `GroundingReviewer` 联调 | 前后端全功能联调原型系统 |
| 第 12–13 周 | 运行 64 条多省检索消融、18 项真实大模型消融、3 场景实时 E2E、5 分带精度校核及系统边界压测 | `EXPERIMENTS-REPORT` 全套实测数据与图表 |
| 第 14–15 周 | 撰写毕业论文初稿、修改完善、规范格式并查重；整理源码包与可复现脚本 | 毕业论文正文定稿与答辩演示材料 |
| 第 16 周 | 毕业设计系统验收测试与正式毕业答辩 | 答辩通过与完整归档 |

---

## 十、参考文献清单与开题答辩高频质疑应答

### 10.1 参考文献清单

> 说明：以下 25 条参考文献全部基于**国内测绘/GIS 核心期刊官网公开库**、**PubScholar 公益学术平台（`https://pubscholar.cn/`）实查检索结果**，以及官方标准与公开文献元数据核验整理，严格遵循 GB/T 7714-2015 顺序编码制，并与正文 `[1]`–`[25]` 引用标记严格一一对应（零占位、零编造）。

1. 中华人民共和国国务院. 公路安全保护条例: 国务院令第593号[Z]. 2011.
2. 中华人民共和国国务院. 铁路安全管理条例: 国务院令第639号[Z]. 2013.
3. 成都市人民政府. 成都市《中华人民共和国河道管理条例》实施办法[Z]. 2016.
4. 甘肃省市场监督管理局. 河湖及水利工程土地划界标准: DB62/T 446—2019[S]. 2019.
5. 北京市质量技术监督局. 小型消防站建设规范: DB11/T 1483—2017[S]. 2017.
6. 陈军, 刘万增, 武昊, 等. 智能化测绘的基本问题与发展方向[J]. 测绘学报, 2021, 50(8): 995-1005.
7. 黎均文, 高晖, 李振燊, 等. 广州市控规技术审查数智化体系建设研究[J]. 规划师, 2024, 40(6): 103-109.
8. 凌雪晨, 黄信望. 广西国土空间规划成果辅助审查系统设计与实现[J]. 自然资源信息化, 2024(4): 70-75.
9. 黄海茵, 曹晶, 朱若瑾, 等. 基于国土空间规划“一张图”的项目策划生成系统建设——以湖北省为例[J]. 自然资源信息化, 2025(3): 84-90.
10. 李佳雪, 王履华, 郑光辉, 等. 建设工程设计方案数字化审查技术与应用研究[J]. 自然资源信息化, 2025(2): 19-24.
11. Lewis P, Perez E, Piktus A, et al. Retrieval-augmented generation for knowledge-intensive NLP tasks[C]//Advances in Neural Information Processing Systems (NeurIPS). 2020: 9459-9474.
12. Cormack G V, Clarke C L A, Buettcher S. Reciprocal rank fusion outperforms Condorcet and individual rank learning methods[C]//Proceedings of the 32nd International ACM SIGIR Conference on Research and Development in Information Retrieval. 2009: 758-759.
13. Gao Y, Xiong Y, Gao X, et al. Retrieval-augmented generation for large language models: a survey[J/OL]. arXiv preprint arXiv:2312.10997, 2023.
14. 黄毅, 张雪英, 盛业华, 等. 大语言模型驱动的台风灾害知识服务：关键技术与应用[J]. 地球信息科学学报, 2025, 27(6): 1249-1262.
15. Yao S, Zhao J, Yu D, et al. ReAct: synergizing reasoning and acting in language models[C]//International Conference on Learning Representations (ICLR). 2023.
16. Schick T, Dwivedi-Yu J, Dessì R, et al. Toolformer: language models can teach themselves to use tools[C]//Advances in Neural Information Processing Systems (NeurIPS). 2023.
17. Li Z, Ning H. Autonomous GIS: the next-generation AI-powered GIS[J]. International Journal of Digital Earth, 2023, 16(2): 4668-4686.
18. Zhang Y, Wei C, He Z, et al. GeoGPT: an assistant for understanding and processing geospatial tasks[J]. International Journal of Applied Earth Observation and Geoinformation, 2024, 131: 103976.
19. Mai G, Huang W, Sun J, et al. On the opportunities and challenges of foundation models for GeoAI (vision paper)[J]. ACM Transactions on Spatial Algorithms and Systems, 2024, 10(2): 1-46.
20. 侯树洋, 矫皓月, 刘子琦, 等. 大语言模型时代GIS空间分析代码：本体论证与展望[J]. 地球信息科学学报, 2026, 28(6): 1537-1552.
21. 谭振宇, 杨安平, 马镇翼, 等. Smart-QGIS：空间数据处理与制图智能体[J]. 地球信息科学学报, 2026, 28(4): 1007-1019.
22. 娄文亮, 慎利, 吴亚东, 等. 领域知识驱动的机场净空分析智能代理框架[J]. 时空信息学报, 2026(1): 127-140.
23. Open Geospatial Consortium (OGC). OpenGIS implementation standard for geographic information—simple feature access—part 1: common architecture: OGC 06-103r4[S]. 2011.
24. PostGIS Project Steering Committee. PostGIS 3.4 official reference manual: geography data type and spatial relationships[EB/OL]. https://postgis.net/documentation/.
25. 国家测绘地理信息局. 大地测量控制点坐标转换技术规范: CH/T 2014—2016[S]. 北京: 测绘出版社, 2016.

---

### 10.2 开题答辩高频尖锐质疑与客观应答

1. **Q1：论文题目偏大，本科毕设如何保证能落地并按时闭环？**
   - **答**：系统在研究定位上明确收敛于**“建设项目选址辅助预审”**垂直场景，前端交互收敛于 2D OpenLayers（3D Cesium 冻结为纯预览），技术上复用了 PostgreSQL/PostGIS/`pgvector` 与原生异步规划循环基础设施；目前原型系统、核心防幻觉算法及全部实时量化消融实验均已编码实现，并通过 **`748` 项后端测试**与 **19 个前端 Vitest 文件（115 项用例）+ 4 份 `tsx` 契约脚本**，具备充分的论文收口保障。
2. **Q2：项目使用的路网与红线数据是否涉及国家保密测绘成果或真实涉密“三区三线”？OSM 中心线与法定外缘有何差异？**
   - **答**：完全不涉密。政策标准全部来源于国家及地方政务公开渠道；道路和水系底图采用公开 OpenStreetMap 数据（数据库字段显式标注 `OSM_PUBLIC`）；生态保护红线与拟建地块采用人工构造的脱敏仿真样区（`SYNTHETIC_DEMO`），并在文档与论文数据声明章节中公开说明边界（同时诚实披露 OSM 中心线相对公路用地外缘偏保守低估，后续可通过道路宽度表半幅宽补偿并在正式报批时以主管部门界址复核）。
3. **Q3：已有 324 份语料审计发现只有 4.9%（16 份）含可执行退距参数，这是否说明知识库质量差？**
   - **答**：恰恰相反，对原始语料进行 100% 扫描审计并诚实披露 `Tier A 4.9% / Tier B 28.1% / Tier C 67.0%` 的分布特征，正是本课题解决工程痛点的出发点。由于原始语料偏重应急预案与施工监测（67.0%），课题组补充了《公路安全保护条例》《铁路安全管理条例》《成都市河道管理条例实施办法》等高频强约束公开法规，形成“公共主干强约束法规 + 多省地方划界规范”的可验证底座，避免无视语料结构缺陷而盲目评估。
4. **Q4：这个系统与“直接写一个 prompt 让大模型调 PostGIS 工具”有什么本质区别？**
   - **答**：在严格变量隔离的 18 项真实 DeepSeek 消融中可直接看到本质差异：M2 与 M3 共享完全相同的底座模型与 `MainController` 规划提示词（提示词中均写明不得对红线做缓冲、须按规范参数执行），仅关闭后端空间过滤与确定性守卫后，M2 仍在全部 4 项对抗任务（`T08` 88m、`T09` 乡道 5m、`T17` 普铁 8m、`T18` 红线 50m）中顺从执行了非法 `create_buffer`（判定准确率 `77.8%`、越界/幻觉率 `22.2%`），呈现“口头免责但已产生非法空间几何副作用”的典型失效；而 M3 通过（1）检索前三级 `ST_Covers` 空间过滤（跨区误召回 `51.88% → 0.0%`）、（2）`compliance_mode` 强制证据绑定并将拒绝事件写入 `EvidenceLedger`、（3）`GeometryRefStore` 权威元数据优先于 LLM 传参、以及（4）表格/LaTeX/分级参数接地与红线禁缓冲硬守卫，在运行中实地触发 5 项任务共 6 次拦截自纠，实现 **`100.0% (18/18)`** 合规判定准确率、**`100.0% (14/14)`** 参数准确率与 **`0.0%`** 越界执行/幻觉率。
5. **Q5：M3 相比无守卫的 M2 平均耗时多了约 12.3 秒（`38.92s` vs `26.62s`），这笔延迟开销是否值得？前期遇到的复杂多约束超时问题如何解决？**
   - **答**：值得且完全可控。多出的约 12 秒主要来自两项确定性安全成本：① 对抗任务中被守卫拦截后的自纠重规划步数；② 发布前的 `GroundingReviewer` 单元级证据审查。前期早期版本在 `T03_multi_constraint` 上曾因单阶段 60s 硬超时与串行调用触发 `resource_fuse`，后续通过混合同轮调度（N 只读 + 1 浏览器并行）、跨浏览器续传 KV 前缀缓存持久化、`EvidenceLedger` 坐标去噪、单阶段 90s（`httpx` 120s）保护与增量 Patch `answer_repair`，已将平均耗时由 `78.36s` 提速 **2.0×** 降至 `38.92s`，`T03_multi_constraint` 现可在 `40.25s` 内满分通过，以可控延迟换取了越界/幻觉率从 `22.2%` 归零至 `0.0%`。
6. **Q6：为什么采用 `WGS84 geography` 测地面积，而不是将全库强制转换为某一个 `CGCS2000` 高斯-克吕格平面坐标系？**
   - **答**：本系统支持全国多省区跨分带检索与预审，若全库统一采用单一中央子午线平面投影，跨省（如北京 117°E 与成都 105°E）会产生严重的投影长度与面积变形。实验三在全国 5 个代表分带点位的实测表明，`WGS84 geography` 与当地法定 `CGCS2000` 3° 带投影的最大相对误差仅 `0.4599%`（中心带周边 `<0.09%`），完全满足前期辅助预审精度要求，同时规避了人工频繁切带带来的工程复杂度。
7. **Q7：如果用户提示或上游数据故意绕过，把“高速公路”伪装成“乡道”传入 `create_buffer`，你的守卫能防住吗？**
   - **答**：在早期版本中确实暴露过该漏洞（`T09` 初测时模型传 `constraint_subject="乡道"` 曾覆盖 `expressway`）。在发现后已立即重构 [tool_runtime.py](../../Backend/app/services/agent/tool_runtime.py) 的 `_infer_buffer_subject` 优先级：只要使用了服务端 `geometry_ref`，必须以 PostGIS 实库写入 `GeometryRefStore` 的权威 `road_class`（`expressway`）为准，完全不采信 LLM 传入的覆写值，并已补齐对抗单测与真实大模型 `T09` 复测验证（拦截 `5 m` 并自纠为 `30 m`）。
8. **Q8：标准适用性表 `standard_applicability` 中还有 49 项 `unresolved` 标准，系统如何处理？**
   - **答**：严格遵循 **Fail-Closed** 原则。这 49 项标准主要因为历史数据标准编号格式不完整或对应地级市矢量多边形尚未入库，系统不会根据标准号前缀猜测或将其放宽为省级/全国适用，而是在确定性适用目录接口中明确区分 `eligible_count`（已确认适用数）与全库 `unresolved_count`（`49` 项未知数），并在答案生成提示中严格约束大模型如实告知适用范围覆盖边界。
