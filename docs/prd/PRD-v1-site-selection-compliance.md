# PRD：结合知识检索与 WebGIS 的建设项目选址合规审查系统（v1.0）

- **文档状态**：Delivered v1.0（阶段 0–4 核心闭环与量化实验均已交付，最新口径见 [THESIS-BRIEF.md](../thesis/THESIS-BRIEF.md)）
- **对应论文正式题目**：《标准驱动的 WebGIS 智能空间合规审查方法与系统实现》（应用边界：建设项目选址辅助预审）
- **核心策略**：**先清理收敛 → 再盘点/补齐强空间量化标准 → 打通 1 个基础场景垂直闭环（MVP 1.0）→ 按第一性原则复用扩张**

---

## 1. 背景与核心问题诊断

当前仓库（`ragAI知识库`）已具备较强的底层工程能力（原生异步 Agent Runtime、Hybrid RAG + StandardApplicability、Evidence Ledger、Browser GIS Runtime、PostGIS Tools、Pydantic GeoSQL、36-task E2E Harness），但从“完整业务产品与毕业论文交付”视角看，初期仍存在 **4 个结构性短板**：

1. **业务链路尚未收口**：系统更像“能调 GIS 工具的通用对话助手”，尚未围绕“建设项目选址合规审查”形成端到端、可复现的业务闭环。
2. **前端缺少专门的空间分析与合规审查工作台**：目前前端仅有对话区（`Chat.tsx`）和地图容器（`OpenLayersMap.tsx` / `CesiumGlobe.tsx`），空间分析结果以通用工具日志（`GenericToolView.tsx`）散落在聊天流中，缺少按业务分组的图层管理与结构化合规结论面板。
3. **后端工具与分析能力分类不清**：`tools.py` 中检索、底图查询、图层操控、PostGIS 空间计算扁平堆砌，缺少清晰的领域分层与统一的分析指标契约（面积、占比、参数溯源字段缺失）；GeoSQL 白名单目前仅含 `spatial_regions` 单表。
4. **文档与标准语料组织混乱**：
   - **项目文档混乱**：根目录、`docs/`、`docs/superpowers/`、`docs/reviews/` 及大量历史日志/归档文件并存，缺少统一的 PRD、架构与运维目录；
   - **标准语料尚未做“GIS 空间可执行性”筛选**：`data/processed/md_extracted_safe/` 下虽已有约 324 份 Markdown 文档（应急 158、土地 140、地灾/消防/规划等），但尚未核查其中有多少条款真正包含可直接驱动 GIS 算子的量化空间约束（如退距米数、保护范围、服务半径等）。

---

## 2. 产品目标与范围边界

### 2.1 核心业务闭环（第一性原则）

所有“政策标准驱动 GIS 数据处理”的本质均收敛为同一条可审计闭环：

```text
政策/规范检索（按行政区适用性过滤）
  ↓ 提取量化空间约束（绑定 source_evidence_id）
空间数据获取（用户上传待审地块 + GeoSQL 查询周边管控底图）
  ↓
PostGIS 确定性空间计算（Buffer / Relation / Overlay + 面积与占比量化）
  ↓
WebGIS 分层可视化渲染（管控带 / 冲突压占区 / 合规净用地）
  ↓
双证据合规审查报告（[标准条文 Evidence] + [PostGIS 几何计算 Evidence]）
```

### 2.2 范围收敛（避免战线拉长）

- **主路径（必做）**：2D OpenLayers 选址合规审查工作台 + 后端 4 大能力域 + PostGIS 量化计算 + Evidence Ledger 双绑定。
- **冻结/降级边界（暂不投入）**：3D Cesium 仅保留现有基础视图入口，不作为合规审查主路径，不追 2D/3D 全量对齐。
- **数据合规红线**：
  - 规范文本 100% 采用公开国家标准、行业标准、地方标准与公开法规；
  - 空间底图采用公开 OSM 数据 + 论文中明确标注的脱敏/仿真规划管控样区数据，严禁接触涉密测绘成果与真实“三区三线”涉密矢量。

---

## 3. 总体推进路线（5 阶段）

### 阶段 0：项目文档大清理 + 标准语料空间可执行性审计（最先执行）

1. **项目文档目录重组**（清理“看上去有、内部很乱”的问题）：
   - `docs/prd/`：需求与业务规格文档（本 PRD 为首份锚点文档）
   - `docs/architecture/`：系统架构、能力域划分、前后端契约与工具规范
   - `docs/ops/`：部署、认证、发布与运维说明（收拢现有 `DEPLOY.md`、`AUTH_BOOT_DEPLOY.md`、`RELEASE_WORKFLOW.md` 等）
   - `docs/archive/`：历史 `superpowers/plans`、`superpowers/specs`、`reviews`、旧评测日志等只读归档，不再污染主目录
   - 根目录只保留 `README.md`、`AGENTS.md` 等核心入口（个人学习/面试笔记移至独立归档或工作区外）
2. **标准文档语料审计与定向补充**：
   - 扫描现有 `data/processed/md_extracted_safe/` 中的 324 份规范，识别并统计包含明确**量化空间参数**（如 `米 / m / 公里 / 退让 / 保护范围 / 控制区 / 服务半径 / 避让`）的文档与条文；
   - 针对“建设项目选址合规审查”场景，定向补充一批高质量、强空间量化约束的公开国标与多省地标（如《公路安全保护条例》《铁路安全管理条例》、2~3 个省份公开《河道管理条例》及生态/规划管控公开标准），建立清晰的标准语料清单。

### 阶段 1：后端架构梳理与 4 大能力域归类

将现有扁平工具与服务按职责重新收敛为 4 个清晰能力域（直接对应论文系统功能模块设计）：

| 能力域 | 包含工具 / 模块 | 核心职责 | 本阶段重点改造 |
| :--- | :--- | :--- | :--- |
| **1. 规范知识检索域** | `list_applicable_standards`、`retrieve_kb`、`reuse_evidence`、`standard_applicability.py` | 按当前行政区划过滤适用国标/地标并召回条文证据 | 核验空间适用性过滤链路，确保返回稳定 `evidence_id` |
| **2. 空间数据管理域** | `import_vector_dataset`、`query_geospatial_data`(GeoSQL)、`inspect_layer_features`、`get_feature_geometry` | 管理用户待审地块与底图专题要素查询 | 扩充 `schema_catalog.py`，新增示范区底图专题表白名单 |
| **3. 空间合规分析域** | `create_buffer`、`query_spatial_relation`、`spatial_overlay`、`spatial_service.py` | 执行确定性 PostGIS 空间分析并沉淀几何事实 | ① 补齐面积/压占面积/占比/净用地面积输出；② 新增 `source_evidence_id` 参数溯源约束 |
| **4. WebGIS 可视化控制域** | `select_region`、`render_geojson_layer`、`set_layer_visibility`、`set_vector_style`、`fit_vector_layer`、`locate_map` | 维护地图权威状态、图层样式与视口联动 | 统一审查结果图层的命名、分组与配色规范 |

> 同步任务：修正 `.codex/config.toml` 与 `ragAI知识库/.codex/config.toml` 中的 AOCI `--repo` 路径并对齐工作区配置。

### 阶段 2：前端“选址合规分析工作台”设计

在不破坏底层 `OpenLayersMap`、`browserBridge` 与 `frontendExecutor` 协议的前提下，重构前端交互承载：

1. **贴合实装的三区布局**：
   - **主画布（2D WebGIS 地图工作台）**：OpenLayers 地图铺满画布（支持 `tianditu -> carto -> osm` / `tianditu -> esri` 多源底图自动回退与 6 位区县 `adcode`），左下角放置 **分组图层面板**（`GroupedLayerPanel.tsx`，清晰区分：① 管控底图要素层、② 待审拟建地块层、③ 合规审查结果层：管控缓冲带 / 压占冲突区 / 合规净用地）；
   - **最右侧（`Chat.tsx` 对话与矢量上传区）**：发起合规审查指令，通过 `Paperclip` 附件按钮上传 GeoJSON/SHP 并展示 `available_files` 徽标（含禁用态预留语音按钮，无内置行政区下拉框）；
   - **紧邻 `Chat` 左侧滑出抽屉（`ComplianceResultPanel.tsx` 合规审查结果面板）**：从 Agent Observation / Frozen Evidence 中投影展示**四步审查进度条**（查规范 → 查底图 → 空间计算 → 分层渲染）与结构化审查结果，不再要求用户在聊天记录中翻找数据：
     - **合规判定徽标**：`合规` / `存在压占冲突` / `证据不足`；
     - **引用规范依据卡片**：展示命中的标准名称、条文摘要、适用行政区与退距参数来源（支持点击高亮原文 Evidence）；
     - **空间量化指标表**：原始地块面积（$\text{m}^2$）、压占面积（$\text{m}^2$）、压占占比（%）、扣减后合规净用地面积（$\text{m}^2$）；
     - **快捷地图联动**：一键缩放定位到压占冲突图斑、一键开关各审查结果图层（支持 `render_geojson_layer(layers=[...])` 单次最多 10 层批量渲染）。

### 阶段 3：基础场景 1.0（MVP 垂直闭环）交付

#### 场景定义：建设项目选址“单约束安全退距 + 压占核查”

- **示范样区**：选定 1 个具体示范区县（公开 OSM 道路/水系底图 + 仿真拟建地块 `site.geojson`）。
- **核心输入**：
  - 用户选择行政区（`select_region`）；
  - 用户上传拟建项目用地红线 `site.geojson`（`import_vector_dataset`）；
  - 用户提问：“按当前地区现行规范，核查这块拟建用地是否侵入高速公路/河道管控范围；如果压占，请标出冲突范围、扣减后的可用净用地，并说明规范依据和具体面积。”
- **标准执行链路**：
  1. **查规范**：检索当前区域适用规范，提取退距阈值 $X$ 米及 `source_evidence_id`；
  2. **查底图**：通过 GeoSQL 查询待审地块周边的公路/河道矢量要素；
  3. **算缓冲与压占**：
     - `create_buffer(基准线, distance_m=X, source_evidence_id=...)` → 生成管控缓冲带；
     - `spatial_overlay(intersection)` → 提取压占冲突图斑并计算 `overlap_area_m2`、`overlap_ratio_pct`；
     - `spatial_overlay(difference)` → 提取合规净用地并计算 `net_usable_area_m2`；
  4. **分层渲染**：
     - 黄色半透明图层：安全退距管控带；
     - 红色高亮图层：违规压占区；
     - 绿色图层：扣减后合规净用地；
  5. **双证据输出**：生成同时引用 `[规范 Evidence]` 与 `[PostGIS 几何 Evidence]` 的审查结论，并同步渲染至前端合规审查结果面板。

#### MVP 1.0 验收标准（Definition of Done）
- [x] 全流程无手工硬编码参数：`create_buffer` 的距离参数明确绑定有效 `source_evidence_id`；
- [x] PostGIS 返回确定性面积与占比指标并进入 Frozen Evidence；
- [x] 前端地图正确分层渲染（黄/红/绿三层可独立开关与定位），紧邻 `Chat` 左侧滑出的合规结果面板完整呈现 4 步进度、结论、法规依据与面积指标；
- [x] 固化为至少 1 条可重复运行的端到端自动化验收用例。

### 阶段 4：按第一性原则向外扩张与论文实验

在基础场景 1.0 稳定跑通后，基于同一套 4 域架构低成本扩展：

1. **扩张场景 A（跨省标准对比）**：同一拟建地块切换不同行政区（如省 A vs 省 B），自动命中不同地方标准退距值，输出差异化审查结果；
2. **扩张场景 B（红线直接避让核查）**：接入仿真生态红线/基本农田面图层，跳过 Buffer 直接执行压占识别与净用地扣减；
3. **扩张场景 C（多约束叠加合规选址）**：串联“公路/河道退距 + 红线避让”双约束，连续叠加输出最终合法净用地；
4. **论文实验验证**：
   - 实验 1：标准检索与空间适用性消融实验（Recall@5 / MRR / 跨区域误召回率）；
   - 实验 2：标准驱动空间合规审查端到端对比实验（纯 LLM vs 传统 RAG vs 本系统：任务完成率、参数提取准确率、面积计算误差、幻觉率）；
   - 实验 3：PostGIS `geography` 测地计算与 CGCS2000 投影平面计算的面积精度对比分析。

---

## 4. 交付状态与后续演进方向

> **交付状态标注**：原定阶段 0–4 的核心行动项（文档清理、324 份语料审计、公开法规补库、4 域收敛、原生异步循环与并发工具批处理、2D 三区工作台、四层防幻觉守卫、只读 MCP 服务 `geoai-compliance-mcp` 及全部量化实验）均已全部落地交付（实测报告见 [EXPERIMENTS-REPORT.md](../thesis/EXPERIMENTS-REPORT.md)）。

1. **已完成的关键工程演进（v1.0 冻结基线）**：
   - 完成活跃/归档目录重组、324 份语料审计与 5 份公开强约束法规入库；
   - 已将生产检索配额由早期单文档 1 切片优化为 `RAG_MAX_CHUNKS_PER_DOC=2`（显式 `standard_code` 查询放宽至 `top_k`，`threshold=0.35`）并支持作用域受限的 `document_chunks` 协同检索；同时将执行步数上限调整为 `max_steps=32`（`240s`）、落地混合并行调度与跨浏览器续传 KV 前缀缓存持久化、`render_geojson_layer(layers=[...])` 批量图层渲染、只读 MCP 合规服务端（`Backend/app/mcp/compliance_mcp_server.py`），以及严格变量隔离的 18 项真实大模型消融实测闭环。
2. **后续演进方向（v2.0 范式升级）**：
   - **离线规范编译（Regulatory Rule Compilation）**：将在线正则/条款解析守卫演进为入库阶段的“结构化规则抽取 + 人工复核入库 + 在线确定性查表校验”，突破跨多省市与更多规范类型时的规则维护上限；
   - **复杂附表与泛化空间底图供给**：推进跨页复杂附表自动拼接，支持用户自传参考管控图层及按地块包围盒动态接入全国公开矢量底图（Overpass/WFS），逐步突破静态示范区样地局限。
