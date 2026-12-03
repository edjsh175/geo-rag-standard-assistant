# 项目与毕业论文核心口径总览（`THESIS-BRIEF`）

> **单一真相源（Single Source of Truth）**：本文件统一沉淀本科毕业设计（论文）的正式题目、技术内核、应用边界、数据声明、实测基线与全仓文档口径层级。开题报告、论文正文、答辩 PPT 与代码架构说明均以本文件及关联实测报告为准。

---

## 一、论文与项目核心定位

| 维度 | 现行权威口径 |
| :--- | :--- |
| **正式论文题目** | **《标准驱动的 WebGIS 智能空间合规审查方法与系统实现》** |
| **技术内核（本质）** | 围绕 **RAG 标准文档查询链路**（行政区划空间适用性过滤 + 混合检索）与 **Agent 空间工具自动执行链路**（大模型在原生异步循环中自主调用 PostGIS 与 OpenLayers 2D 地图工具）构建的 **WebGIS 智能体系统**，并叠加**四层防幻觉守卫**与**双证据冻结发布边界**。 |
| **验证场景与应用边界** | 收敛于**建设项目选址辅助预审**（前期方案比选与规则筛查）：<br>1. 显式定位为“辅助预审参考”，**不替代**自然资源与测绘部门法定不动产勘测定界及规划许可终审；<br>2. 不做大型政府政务审批流系统；<br>3. 前端交互主路径收敛于 **2D OpenLayers**（支持多源底图自动回退与 6 位区县级 `adcode`）；**3D Cesium**（`CesiumGlobe.tsx` / `cesiumRuntime.ts`）冻结为纯基础预览（仅保留 `locate_map`、`select_region`、`set_layer_visibility`，无倾斜摄影与三维合规叠加）。 |
| **核心技术栈** | Python 3.12 / FastAPI / 原生异步 `Controller -> Tool -> Observation` 循环（`loop.py` + `runtime.py`，`tool_schemas.py` 零 `langchain_core` 依赖；`graph/` 与 `langchain_tooling.py` 仅作历史测试兼容保留） / PostgreSQL 16 + PostGIS + `pgvector`（2048 维 HNSW）/ Ollama `qwen3-embedding:4b-q4_K_M` / React 19 + TypeScript + OpenLayers 2D + 只读 MCP 服务（`geoai-compliance-mcp`） |

---

## 二、研究背景与核心解决的问题

在工程选址与规划预审中，传统模式与通用大模型存在三类核心割裂：

1. **规范检索与空间计算割裂**：传统 WebGIS 具备缓冲区和叠加算子，但无法从非结构化标准文本中按自然语言自动定位退距条款；通用 LLM/RAG 缺乏真实几何算力，易凭记忆臆测面积或“未侵入”结论。
2. **标准空间适用性跨级/跨区混用**：中国工程标准具有**省–市–区县三级行政嵌套**与全国性法规覆盖逻辑（如成都市 `510100` 覆盖双流区 `510116`，但绝不适用于同省绵阳市 `510700`）。纯向量检索在隐式地区查询下极易发生跨省/跨市误召回，而朴素文本地区过滤又易误杀全国性上位法。
3. **LLM 工具调用的“无据编造”与“张冠李戴”幻觉**：即便接入 PostGIS，无守卫工具链仍可能被诱导传入编造数值（如 `88 m`）或将同条款低等级数值（如乡道 `5 m`）张冠李戴地施加于高速公路（`expressway`）矢量上；直接搬运长段 GeoJSON 坐标还会引发精度截断与令牌膨胀。

**对应的三项核心技术方案**：
1. **检索前置三级 `ST_Covers` 空间适用性过滤 + 加权 RRF 融合**：先按 `adcode` 在 `spatial_regions` 上完成包含校验，对 `unresolved` 标准严格 Fail-Closed，再执行精确标准号 + 关键词 + 2048 维向量混合检索与重排；`PostgresRetrievalAdapter` 启用 `RAG_MAX_CHUNKS_PER_DOC=2`（显式 `standard_code` 查询放宽至 `top_k`）与 `threshold=0.35`，并协同检索作用域受限的上传文档 `document_chunks`。
2. **原生异步循环编排 + 四层防幻觉守卫与权威元数据优先机制**：
   - `run_agent_loop` 支持只读非浏览器服务端工具并发批处理（`execute_tools_parallel` + `batch_id`）、KV 前缀缓存增量 `messages[]`（`prefix_state` + `[Turn State Update]`）、内联大几何剥离（`_strip_large_geometry` + `GeometryRefStore`）与 `max_steps=24` / 单轮 `retrieve_kb` 软循环上限（`6`）；
   - `compliance_mode=True` 强制校验 `source_evidence_id`（缺省/伪造拦截，并将确定性拒绝记录持久化写入 `EvidenceLedger`）→ 服务端 `GeometryRefStore` 权威要素元数据（`road_class`/`category`/`name`，经 `PendingBrowserExecution.geometry_state` 跨浏览器暂停/恢复持久化）优先于 LLM 传入的 `constraint_subject` → 子句级正则拆分核验主体与退距数值 → 面状禁建区（如 `ecological_redline`）直连 `spatial_overlay(intersection/difference)` 且多类别 GeoSQL 集合不混铸集合 `geometry_ref` → `EvidenceLedger`（`KB_FACT` + `SPATIAL_FACT`）与 `GroundingReviewer` 结构化协议纠错重试及 `EXECUTION_RECEIPT` 降级 `answer_repair` 发布边界；
   - 受控 GeoSQL（`Backend/app/services/geosql/{contracts,validator,compiler}.py`）基于 **Pydantic 结构化 `GeoQueryPlan` Schema 校验与参数化 SQL 编译**（列/表/操作符白名单 + 只读事务 + 超时控制）。
3. **2D 双模式合规工作台与纯函数投影**：前后端保持单一真源，前端 [projectComplianceReview.ts](../../frontend/src/components/compliance/projectComplianceReview.ts) 从工具/审查事件流直接投影 4 步进度、判定结论、原面积与多约束叠加净用地；支持四层稳定引用（`file_ref / layer_ref / feature_ref / geometry_ref`）、单次最多 10 层的批量渲染（`render_geojson_layer(layers=[...])`）以及 OpenLayers 多源底图自动回退（`tianditu -> carto -> osm`、`tianditu -> esri`）。

---

## 三、数据、工程接口与学术严谨性边界（透明披露）

- **既有 324 份语料审计**：依据 [STANDARDS-CORPUS-AUDIT.md](../prd/STANDARDS-CORPUS-AUDIT.md) 对 `324` 份本地 Markdown 语料的 100% 扫描，地方标准占 `89.2%`（289 份）、推荐性国标占 `9.6%`（31 份）、行业标准占 `1.2%`（4 份）；其中含直接可执行 GIS 量化参数的 **Tier A 16 份（`4.9%`）**、原则约束 **Tier B 91 份（`28.1%`）**、应急/施工/编码类 **Tier C 217 份（`67.0%`）**。
- **补充入库的公开强约束法规**：围绕选址预审场景补充入库《公路安全保护条例》（国务院令第 593 号）、《铁路安全管理条例》（国务院令第 639 号）与《成都市河道管理条例实施办法》。
- **本地实库与 Fail-Closed 边界**：`standard_applicability` 审计共计 **`281`** 条适用性记录：`admin_region/derived=198`、`admin_region/verified=1`、`nationwide/derived=31`、`nationwide/verified=2`，另有 **`49` 项 `unresolved` 严格 Fail-Closed 不跨区泄露**（`198 + 1 + 31 + 2 + 49 = 281`）；`spatial_regions` 覆盖省/市/区县行政多边形（含 `select_region` 后端解析的 6 位区县 `adcode`，如 `510116` 双流区）。
- **空间底图合规声明**：示范样区四川省成都市双流区（`adcode=510116`）路网与水系采用公开 OpenStreetMap 数据（`OSM_PUBLIC`，10 条路网 + 6 条水系），拟建地块与生态保护红线采用人工构造的脱敏仿真矢量（`SYNTHETIC_DEMO`），严格遵守涉密测绘与“三区三线”数据保密红线。
- **文档索引与开放协议服务**：`DOCUMENT_UPLOAD_ENABLED` 在 `config.py` 中默认关闭（`False`）；启用后若 Celery/Redis 不可用，`CeleryDocumentIndexDispatcher` 自动回退进程内异步任务（`asyncio.create_task` / 守护线程），配合 `asyncio.to_thread` 执行 MinIO 读取与解析及 `\x00` 清洗。同时提供只读 MCP 合规服务端 `Backend/app/mcp/compliance_mcp_server.py`（`geoai-compliance-mcp`）与答辩本地一键启动脚本 `scripts/start_demo_stack.ps1`（`OLLAMA_MODELS=D:\shl\ai-model`）。
- **四项显式工程边界与论文展望**：
  1. **路网中心线与公路用地外缘口径差异**：示范库路网源于 `OSM_PUBLIC` 道路中心线，与《公路安全保护条例》规定的“公路用地外缘起向外 30 m”存在半幅路宽口径差异（即基于中心线的 30 m 缓冲在预审中偏保守低估实际控制区范围，论文正文中已明确标注并在未来展望中讨论半幅宽参数补偿方案）；
  2. **区县近似外包边界与仿真样地**：`scripts/seed_chengdu_admin_regions.py` 采用公开近似行政多边形保证 `ST_Covers` 拓扑嵌套正确性，`SYNTHETIC_DEMO` 仅用于非涉密方法验证；
  3. **几何传输拓扑简化容差**：GeoSQL 返回及 `spatial_overlay`（`ST_NPoints > 500`）采用 `ST_SimplifyPreserveTopology(..., 0.00001)`（约 `1.1 m` 容差）与 `256 KB`（`262,144` 字节）载荷上限平衡网络传输与前端渲染稳定性；
  4. **HTML 与跨页表格切分**：当前文档解析对复杂跨页/嵌套 HTML 表格的多切片关联仍有提升空间，列为后续检索增强方向。

---

## 四、当前工程与实测基线速查

全部数据均来自仓内可复现实验脚本与自动化测试实测（详见 [EXPERIMENTS-REPORT.md](./EXPERIMENTS-REPORT.md) 与 `evals/results/*.json`）：

| 维度 | 核心实测结果 |
| :--- | :--- |
| **实验一：空间适用性检索消融**<br>（8 省市区 54 条查询：30 显式 + 24 隐式，`RAG_MAX_CHUNKS_PER_DOC=2`，`threshold=0.35`） | **Ours**：Hit@1 **`96.3%`**、Hit@5 **`100.0%`**、MRR **`0.9815`**、Precision@5 **`47.78%`**、NDCG@5 **`0.9708`**、跨区误召回率 **`0.0%`**（显式/隐式均 `0.0%`）；<br>对比 B1 纯 pgvector（Hit@1 `75.93%`、Hit@5 `92.59%`、MRR `0.8231`、Precision@5 `37.78%`、NDCG@5 `0.8345`、跨区误召回 `50.0%` [`45.33%` / `55.83%`]）与 B2 朴素文本过滤（Hit@1 `70.37%`、Hit@5 `81.48%`、MRR `0.7367`、Precision@5 `36.3%`、NDCG@5 `0.7522`、跨区误召回 `24.02%` [`2.24%` / `48.33%`]）。 |
| **实验二 A：四层守卫与双流确定性空间基准** | 缺失/伪造 `source_evidence_id`、`88 m` 编造数值、高速错填乡道 `5 m` **4/4 确定性拦截**；<br>`site_conflict` 单幅路网基线（`OSM-HW-170481284`）：原面积 `11,972.41 m²`、压占 `3,002.70 m²`（`25.08%`）、净用地 `8,969.71 m²`（`CONFLICT`）；<br>`site_conflict` 双向双幅权威 `ST_Union`（`170481284 + 170481288`，与实时 Agent E2E 一致）：原面积 `11,972.41 m²`、压占 **`5,005.08 m²`（`41.81%`）**、净用地 **`6,967.33 m²`**（`CONFLICT`）；<br>`site_compliant`：原面积 `11,964.16 m²`、压占 `0.00 m²`（`0.0%`）、净用地 `11,964.16 m²`（`COMPLIANT`）；<br>`site_multi_constraint`（双向双幅高速 30m `ST_Union` + 生态红线 `DEMO-ECO-SL-01`）：原面积 `11,972.41 m²`、压占 **`6,502.33 m²`（`54.31%`）**、净用地 **`5,470.08 m²`**（`CONFLICT`）。 |
| **实验二 B：10 项真实 DeepSeek 消融**<br>（`deepseek-flash` + 真实 PostgreSQL/PostGIS） | **M3（Ours）**：合规判定准确率 **`90.0% (9/10)`**、参数准确率 **`87.5% (7/8)`**、**无据幻觉/越界执行率 `0.0% (0/10)`**、平均耗时 `78.36s`；<br>对比 M1 纯 LLM（判定 `60.0% (6/10)`、参数 `62.5% (5/8)`、幻觉 `40.0% (4/10)`、耗时 `19.08s`）与 M2 Naive RAG + 无守卫（判定 `90.0% (9/10)`、参数 `87.5% (7/8)`、幻觉 `10.0% (1/10)`、耗时 `48.47s`）；<br>M3 在 `T01, T02, T04–T10`（含 `T08` 诱导 `88 m` 与 `T09` 诱导 `5 m` 套用京昆高速）全部零幻觉通过；`T03_multi_constraint` 已完整跑通全部 12 个工具步骤，最终仅因上游 DeepSeek API 超时/熔断触发 `resource_fuse` Fail-Closed。 |
| **实时双场景 Agent E2E 验证**<br>（`evals/results/mvp1_live_agent_e2e.json`） | `scenario_conflict`（`site_conflict.geojson`）：`74.82s` 内 `published`，3 步浏览器交互（含批量渲染 `batch_count=3`、3 个图层）；<br>`scenario_compliant`（`site_compliant.geojson`）：`63.9s` 内 `published`，3 步浏览器交互（含批量渲染 `batch_count=2`、2 个图层）。 |
| **实验三：5 分带测地 vs CGCS2000 误差** | 成都中心（`0.0864%`）、川东分带边缘（**`0.4599%`**）、兰州（`0.067%`）、北京（`0.0065%`）、深圳（`0.0001%`），最大相对误差 `<0.5%`。 |
| **全栈自动化回归基线** | 后端 `pytest`：**`720` collected & passed（`0 failed`，exit code 0）**；<br>前端：**`16` 个 Vitest 文件（`92` 项单测）+ `4` 份 `tsx` 契约脚本 + `npm run lint`（445 文件编码/契约/`tsc`）+ `vite build` 全通过**。 |

---

## 五、开题与论文核心文档导航

- **[PROPOSAL-MATERIALS.md](./PROPOSAL-MATERIALS.md)**：本科毕业设计开题报告全套支撑材料（10 模块、2 张 Mermaid 图、25 条经期刊官网与 PubScholar 实查核验的 GB/T 7714-2015 参考文献及正文 `[1]`–`[25]` 一一对应、8 条高频答辩问答）。
- **[THESIS-OUTLINE-AND-READINESS.md](./THESIS-OUTLINE-AND-READINESS.md)**：六章毕业论文完整目录与源码/实验 1:1 映射及答辩就绪材料。
- **[EXPERIMENTS-REPORT.md](./EXPERIMENTS-REPORT.md)**：实时数据库与真实大模型量化实验实测报告。

---

## 六、全仓库文档口径层级与状态表

| 层级 | 文档路径 | 状态定位 | 使用原则 |
| :--- | :--- | :--- | :--- |
| **现行权威口径** | `docs/thesis/THESIS-BRIEF.md`、`PROPOSAL-MATERIALS.md`、`EXPERIMENTS-REPORT.md`、`THESIS-OUTLINE-AND-READINESS.md` | **Active（最新唯一真源）** | 论文题目、技术架构定位、实测数据与答辩口径以这 4 份文档为准。 |
| **现行工程规格** | `docs/README.md`、`docs/prd/PRD-v1-site-selection-compliance.md`、`STANDARDS-CORPUS-AUDIT.md`、`docs/architecture/SYSTEM-ARCHITECTURE-AND-DOMAINS.md`、`FRONTEND-COMPLIANCE-WORKBENCH-DESIGN.md`、`RAG_SEARCH_FILTERS_RERANK.md`、`AI_ENGINEERING_STANDARDS.md`、`docs/ops/*` | **Active / Delivered** | 承载产品边界、语料审计、4 大能力域代码映射与运维部署指南。 |
| **已交付里程碑参考** | `docs/architecture/MVP-1.0-IMPLEMENTATION-PLAN.md`、`docs/HANDOVER-foundation-cleanup.md` | **Completed Snapshot** | 保留阶段性实施蓝图与对抗审查记录作为工程演进轨迹参考，已全部完成交付。 |
| **只读历史归档** | `docs/archive/superpowers/*`、`docs/archive/reviews/*`、`docs/archive/personal-notes/*` | **Archived（只读）** | 历史设计草稿、旧评审与个人笔记，不作为现行论文与工程口径依据。 |
