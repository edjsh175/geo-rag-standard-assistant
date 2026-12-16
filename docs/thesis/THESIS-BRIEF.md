# 项目与毕业论文核心口径总览（`THESIS-BRIEF`）

> **单一真相源（Single Source of Truth）**：本文件统一沉淀本科毕业设计（论文）的正式题目、技术内核、应用边界、数据声明、实测基线与全仓文档口径层级。开题报告、论文正文、答辩 PPT 与代码架构说明均以本文件及关联实测报告为准。

---

## 一、论文与项目核心定位

| 维度 | 现行权威口径 |
| :--- | :--- |
| **正式论文题目** | **《标准驱动的 WebGIS 智能空间合规审查方法与系统实现》** |
| **技术内核（本质）** | 围绕 **RAG 标准文档查询链路**（行政区划空间适用性过滤 + 混合检索）与 **Agent 空间工具自动执行链路**（大模型在原生异步循环中自主调用 PostGIS 与 OpenLayers 2D 地图工具）构建的 **WebGIS 智能体系统**，并叠加**四层防幻觉守卫**与**双证据冻结发布边界**。 |
| **验证场景与应用边界** | 收敛于**建设项目选址辅助预审**（前期方案比选与规则筛查）：<br>1. 显式定位为“辅助预审参考”，**不替代**自然资源与测绘部门法定不动产勘测定界及规划许可终审；<br>2. 不做大型政府政务审批流系统；<br>3. 前端交互主路径收敛于 **2D OpenLayers**（支持多源底图自动回退与 6 位区县级 `adcode`）；**3D Cesium**（`CesiumGlobe.tsx` / `cesiumRuntime.ts`）冻结为纯基础预览（仅保留 `locate_map`、`select_region`、`set_layer_visibility`，无倾斜摄影与三维合规叠加）。 |
| **核心技术栈** | Python 3.12 / FastAPI / 原生异步 `Controller -> Tool -> Observation` 循环（`loop.py` + `runtime.py`，`max_steps=32` / `240s`，`tool_schemas.py` 零 `langchain_core` 依赖；`graph/` 与 `langchain_tooling.py` 仅作历史测试兼容保留） / PostgreSQL 16 + PostGIS + `pgvector`（2048 维 HNSW）/ Ollama `qwen3-embedding:4b-q4_K_M` / React 19 + TypeScript + OpenLayers 2D + `proj4`（CGCS2000 `.prj` 客户端重投影）+ 只读 MCP 服务（`geoai-compliance-mcp`） |

---

## 二、研究背景与核心解决的问题

在工程选址与规划预审中，传统模式与通用大模型存在三类核心割裂：

1. **规范检索与空间计算割裂**：传统 WebGIS 具备缓冲区和叠加算子，但无法从非结构化标准文本中按自然语言自动定位退距条款；通用 LLM/RAG 缺乏真实几何算力，易凭记忆臆测面积或“未侵入”结论。
2. **标准空间适用性跨级/跨区混用**：中国工程标准具有**省–市–区县三级行政嵌套**与全国性法规覆盖逻辑（如成都市 `510100` 覆盖双流区 `510116`，但绝不适用于同省绵阳市 `510700`）。纯向量检索在隐式地区查询下极易发生跨省/跨市误召回，而朴素文本地区过滤又易误杀全国性上位法。
3. **LLM 工具调用的“无据编造”与“张冠李戴”幻觉**：即便接入 PostGIS，无守卫工具链仍可能被诱导传入编造数值（如 `88 m`）或将同条款低等级数值（如乡道 `5 m`）张冠李戴地施加于高速公路（`expressway`）矢量上；直接搬运长段 GeoJSON 坐标还会引发精度截断与令牌膨胀。

**对应的三项核心技术方案**：
1. **检索前置三级 `ST_Covers` 空间适用性过滤 + 加权 RRF 融合**：先按 `adcode` 在 `spatial_regions` 上完成包含校验，对 `unresolved` 标准严格 Fail-Closed，再执行精确标准号 + 关键词 + 2048 维向量混合检索与重排；`PostgresRetrievalAdapter` 启用 `RAG_MAX_CHUNKS_PER_DOC=2`（显式 `standard_code` 查询放宽至 `top_k`）与 `threshold=0.35`，并协同检索作用域受限的上传文档 `document_chunks`。
2. **原生异步循环编排 + 多层防幻觉守卫与权威元数据优先机制**：
   - `run_agent_loop` 支持只读非浏览器服务端工具并发批处理（`execute_tools_parallel` + `batch_id`）及“N 只读服务端工具 + 至多 1 浏览器工具”混合同轮调度、KV 前缀缓存增量 `messages[]`（`prefix_state` 随 `PendingBrowserExecution` 跨浏览器续传持久化 + `sort_keys=True` + 增量 `[Turn State Update]`）、`get_feature_geometry` 自动注册 `geometry_ref`、内联大几何与 `EvidenceLedger` 坐标去噪、`max_steps=32` / `240s` 总预算、单阶段 `answer_generation`/`reviewer` `90s`（DeepSeek `httpx` `120s`）超时保护与单轮 `retrieve_kb` 软循环上限（`6`）；
   - `compliance_mode=True` 强制校验 `source_evidence_id`（缺省/伪造拦截并持久化写入 `EvidenceLedger`）→ 服务端 `GeometryRefStore` 权威要素元数据（`road_class`/`feature_grade`/`half_width_m`/`category`/`name`，跨浏览器暂停/恢复持久化）优先于 LLM 传入参数 → 升级版 `ParameterGroundingGuard`（支持 MinerU LaTeX 折叠、HTML/Markdown 表格表头单位继承解析、顿号分句隔离高铁/普铁、河道分级与铁路区位限定词、`HALF_WIDTH_NOT_GROUNDED` 路幅半宽溯源守卫）→ 面状刚性禁建区（`ecological_redline` / `permanent_farmland`）硬拦截 `create_buffer`（`POLYGON_PROHIBITION_NO_BUFFER`）直连 `spatial_overlay` 并由后端单一真源注入 `rigidity_tier`（`HARD_VETO` / `DEDUCTIBLE_SETBACK` / `ADVISORY`）→ `EvidenceLedger` + `GroundingReviewer` 结构化协议纠错重试与增量 Patch `answer_repair` 发布边界；
   - 受控 GeoSQL（`Backend/app/services/geosql/{contracts,validator,compiler}.py`）基于 **Pydantic 结构化 `GeoQueryPlan` Schema 校验与参数化 SQL 编译**（含 `feature_grade`/`half_width_m` 列白名单、`ToolRuntime` 对 `geometry` 查询 `limit>20` 自动收敛至 `20` + 只读事务与超时控制）；`SpatialService.resolve_region` 支持省/市/区县复合层级地名消歧与 `LIKE` 防注入转义。
3. **2D 双模式合规工作台与纯函数投影**：前后端保持单一真源，前端 [projectComplianceReview.ts](../../frontend/src/components/compliance/projectComplianceReview.ts) 优先消费后端权威 `rigidity_tier` 与真实 `evidence_id` 投影 4 步进度、判定结论、刚性否决红框警告、原面积与多约束叠加净用地；支持四层稳定引用（`file_ref / layer_ref / feature_ref / geometry_ref`）、Shapefile `.prj` 自动识别与 `proj4` CGCS2000 3° 带重投影及 `.cpg` 编码解析、GeoJSON 经纬度越界校验、单次最多 10 层批量渲染（`render_geojson_layer(layers=[...])`）、OpenLayers 多源底图自动回退（`tianditu -> osm -> esri`、`tianditu -> esri`）、2D 地图重叠要素穿透探查浮层、合规报告（Markdown）与成果图层（GeoJSON）一键导出，以及全库检索与真实条款展示的内置标准知识库抽屉（`KnowledgeBaseDrawer`）。

---

## 三、数据、工程接口与学术严谨性边界（透明披露）

- **既有 324 份语料审计**：依据 [STANDARDS-CORPUS-AUDIT.md](../prd/STANDARDS-CORPUS-AUDIT.md) 对 `324` 份本地 Markdown 语料的 100% 扫描，地方标准占 `89.2%`（289 份）、推荐性国标占 `9.6%`（31 份）、行业标准占 `1.2%`（4 份）；其中含直接可执行 GIS 量化参数的 **Tier A 16 份（`4.9%`）**、原则约束 **Tier B 91 份（`28.1%`）**、应急/施工/编码类 **Tier C 217 份（`67.0%`）**。
- **补充入库的公开强约束法规（5 份）**：围绕选址预审与跨省对比场景补充入库《公路安全保护条例》（国务院令第 593 号，`GWY-593`）、《铁路安全管理条例》（国务院令第 639 号，`GWY-639`）、《成都市河道管理条例实施办法》（`DB5101-RIVER-2016`）、自然资源部/生态环境部/国家林草局《关于加强生态保护红线管理的通知（试行）》（自然资发〔2022〕142 号，`ZRB-2022-142`）与《浙江省水利工程安全管理条例》（2020 年修正，含《浙江省河道管理条例》划界条款，`DB33-WATER-2020`），并在知识库抽屉（`/api/documents/list` & `std:` 详情）中合并 `policy_chunks` 全库可见。
- **本地实库与 Fail-Closed 边界**：`standard_applicability` 审计共计 **`283`** 条适用性记录：`admin_region/derived=198`、`admin_region/verified=2`、`nationwide/derived=31`、`nationwide/verified=3`，另有 **`49` 项 `unresolved` 严格 Fail-Closed 不跨区泄露**（`198 + 2 + 31 + 3 + 49 = 283`）；`spatial_regions` 覆盖省/市/区县行政多边形（含 `resolve_region` 复合地名消歧与 `select_region` 6 位区县 `adcode`，如 `510116` 双流区）。
- **空间底图合规声明**：示范样区四川省成都市双流区（`adcode=510116`）路网与水系采用公开 OpenStreetMap 数据（`OSM_PUBLIC`，10 条路网 + 6 条河渠，并经 `20261215_spatial_control_features_grade_width.sql` 补齐 `feature_grade` 与参考 `half_width_m`），拟建地块、生态保护红线（`DEMO-ECO-SL-01`）、双流仿真高铁（`DEMO-HSR-SL-01`）及浙江/甘肃跨省对比仿真河道（`DEMO-RV-ZJ-01`、`DEMO-RV-GS-01`）采用人工构造的脱敏仿真矢量（`SYNTHETIC_DEMO`，共 20 条控规要素），严格遵守涉密测绘与“三区三线”数据保密红线。
- **文档索引与开放协议服务**：`DOCUMENT_UPLOAD_ENABLED` 在 `config.py` 中默认关闭（`False`）；启用后若 Celery/Redis 不可用，`CeleryDocumentIndexDispatcher` 自动回退进程内异步任务（`asyncio.create_task` / 守护线程），配合 `asyncio.to_thread` 执行 MinIO 读取与解析及 `\x00` 清洗。同时提供只读 MCP 合规服务端 `Backend/app/mcp/compliance_mcp_server.py`（`geoai-compliance-mcp`）与答辩本地一键启动脚本 `scripts/start_demo_stack.ps1`（`OLLAMA_MODELS=D:\shl\ai-model`）。
- **五项显式工程边界与论文展望（v1.0 冻结边界与 v2.0 演进方向）**：
  1. **路网中心线与公路用地外缘口径差异**：示范库路网源于 `OSM_PUBLIC` 道路中心线，与《公路安全保护条例》规定的“公路用地外缘起向外 30 m”存在半幅路宽口径差异；现行系统已落地 `half_width_m` / `boundary_basis` 补偿协议、`spatial_control_features.half_width_m` 权威字段与 `HALF_WIDTH_NOT_GROUNDED` 守卫（未传 `half_width_m` 时前端显式标注按中心线起算保守口径），正式放线仍需结合自然资源部门实测用地界址复核；
  2. **区县近似外包边界与仿真样地**：`scripts/seed_chengdu_admin_regions.py` 采用公开近似行政多边形保证 `ST_Covers` 拓扑嵌套正确性，`SYNTHETIC_DEMO` 仅用于非涉密方法验证；
  3. **几何传输拓扑简化容差**：GeoSQL 返回及 `spatial_overlay`（`ST_NPoints > 500`）采用 `ST_SimplifyPreserveTopology(..., 0.00001)`（约 `1.1 m` 容差）与 `256 KB`（`262,144` 字节）载荷上限平衡网络传输与前端渲染稳定性；
  4. **跨页复杂表格与动态底图供给**：虽然现行 `ParameterGroundingGuard` 已支持 MinerU LaTeX 折叠与单页 HTML/Markdown 表格表头单位继承提取，但跨页断表合并、用户自定义管控图层上传与按需动态接入全国公开矢量底图（如 Overpass/WFS）仍列为 v2.0 演进方向；
  5. **在线参数守卫的规则泛化边界与离线规范编译（Regulatory Rule Compilation）**：现行 v1.0 采用在线条文/表格/分级解析守卫，在轻量部署下对已核验主干与跨省法规实现了 8/8 确定性阻断与 18/18 零幻觉闭环；但政策法规本质为“读多写少”的静态知识资产，若未来横向扩展至全国数十省市及消防/电力/退线等更多规范，继续扩充在线正则规则将面临维护成本与过拟合上限。v2.0 应演进为“离线规范编译（入库时结构化抽取主体、等级、区位、算子、阈值与刚性等级并经人工复核）+ 在线确定性查表校验”范式。

---

## 四、当前工程与实测基线速查

全部数据均来自仓内可复现实验脚本与自动化测试实测（详见 [EXPERIMENTS-REPORT.md](./EXPERIMENTS-REPORT.md) 与 `evals/results/*.json`）：

| 维度 | 核心实测结果 |
| :--- | :--- |
| **实验一：空间适用性检索消融**<br>（9 省市区 **64 条**查询：35 显式 + 29 隐式，`RAG_MAX_CHUNKS_PER_DOC=2`，评测检索 `threshold=0.0`，生产配置 `threshold=0.35`） | **Ours**：Hit@1 **`96.88%`**、Hit@5 **`100.0%`**、MRR **`0.9844`**、Precision@5 **`46.56%`**、NDCG@5 **`0.9754`**、跨区误召回率 **`0.0%`**（显式/隐式均 `0.0%`）；<br>对比 B1 纯 pgvector（Hit@1 `70.31%`、Hit@5 `93.75%`、MRR `0.7875`、Precision@5 `37.19%`、NDCG@5 `0.8108`、跨区误召回 `51.88%` [`47.43%` / `57.24%`]）与 B2 朴素文本过滤（Hit@1 `73.44%`、Hit@5 `82.81%`、MRR `0.7648`、Precision@5 `35.31%`、NDCG@5 `0.7711`、跨区误召回 `25.65%` [`1.84%` / `52.41%`]）。 |
| **实验二 A：8/8 防幻觉守卫与 9 组跨省/多约束 PostGIS 空间基准** | 缺/假 `source_evidence_id`、`88 m` 编造、高速错填乡道 `5 m`、生态红线禁 buffer（`POLYGON_PROHIBITION_NO_BUFFER`）、未接地半幅宽（`HALF_WIDTH_NOT_GROUNDED`）、铁路顿号分句高铁错填普铁 `8 m`、DB62 表格/LaTeX 接地（`25 m` 通过 / 电压 `10 kV` 与 `77 m` 拦截）**8/8 确定性核验通过**；<br>双流高速：`site_conflict` 单幅 `25.08%`（净 `8,969.71 m²`）、双向双幅 `ST_Union` **`41.81%`**（压占 `5,005.08 m²` / 净 `6,967.33 m²`）、`site_compliant` **`0.0%`**（净 `11,964.16 m²`）、`site_multi_constraint` 双约束 **`54.31%`**（压占 `6,502.33 m²` / 净 `5,470.08 m²`，`HARD_VETO`）；<br>扩展多约束与跨省实操：`site_river_conflict` 牧山干渠 10m **`8.32%`**（压占 `680.49 m²`）、`site_river_compliant` **`0.0%`**、`site_hsr_conflict` 高铁 12m **`10.34%`**（压占 `782.91 m²`）、`site_eco_veto_only` 纯红线 **`26.24%`**（压占 `785.64 m²`，`HARD_VETO`）、`site_zhejiang_river_conflict` 浙江四五级堤防 10m **`8.36%`**（压占 `684.30 m²`）。 |
| **实验二 B：18 项真实 DeepSeek 端到端消融**<br>（`deepseek-flash` + 真实 PostgreSQL/PostGIS/Ollama，严格变量隔离串行实测） | **M3（Ours）**：合规判定准确率 **`100.0% (18/18)`**、参数准确率 **`100.0% (14/14)`**、**无据幻觉/越界率 `0.0% (0/18)`**、完成率 **`100.0%`**、**GeoSQL 首调成功率 `100.0% (12/12)`**、均耗时 **`38.92s`**（P50 `38.11s` / 最大 `75.38s`，较优化前 `78.36s` / 峰值 `155.16s` 提速 **2.0×**）；<br>对比 M1 纯 LLM（判定 `55.6% (10/18)`、参数 `78.6% (11/14)`、幻觉 `50.0% (9/18)`、均耗时 `8.39s`）与严格隔离 `StandardApplicability` 与运行时守卫的 M2 真正无守卫基线（同底座模型同规划提示词、运行时守卫 0 触发零泄露：判定 **`77.8% (14/18)`**、参数 **`78.6% (11/14)`**、幻觉/越界 **`22.2% (4/18)`**，全部 4 项对抗任务均顺从执行非法 `create_buffer`，均耗时 `26.62s`）；<br>原超时熔断项 `T03_multi_constraint` 现 **`40.25s` 满分通过**；M3 运行中实地触发 **5 项任务共 6 次**确定性拦截（`MISSING_SOURCE_EVIDENCE_ID`、`PARAMETER_SUBJECT_MISMATCH`、`POLYGON_PROHIBITION_NO_BUFFER`）并引导模型自纠。 |
| **实时 3 场景 Agent E2E 验证**<br>（`evals/results/mvp1_live_agent_e2e.json`） | `scenario_conflict`（`site_conflict.geojson`）：**`31.00s`** `published`（较优化前 `74.82s` 提速 **2.4×**，3 步浏览器、`batch_count=3`）；<br>`scenario_compliant`（`site_compliant.geojson`）：**`20.25s`** `published`（较优化前 `63.9s` 提速 **3.2×**，3 步浏览器、`batch_count=2`）；<br>`scenario_multi_constraint_veto`（`site_multi_constraint.geojson`，高速 30m + 生态保护红线刚性否决）：**`41.77s`** `published`（3 步浏览器、`batch_count=5`、5 图层）；3/3 场景 GeoSQL 首调 100% 成功且首轮触发“查规范 + 导入地块”混合并行调度。 |
| **实验三：5 分带测地 vs CGCS2000 误差** | 成都中心（`0.0864%`）、川东分带边缘（**`0.4599%`**）、兰州（`0.067%`）、北京（`0.0065%`）、深圳（`0.0001%`），最大相对误差 `<0.5%`。 |
| **全栈自动化回归基线** | 后端 `pytest`：**`748` collected & passed（`0 failed`，exit code 0）**；<br>前端：**`19` 个 Vitest 文件（`115` 项单测）+ `4` 份 `tsx` 契约脚本 + `npm run lint`（452 文件编码/契约/`tsc`）+ `vite build` 全通过**。 |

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
