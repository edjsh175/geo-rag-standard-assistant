# 前端“选址合规分析工作台”设计方案（`FRONTEND-COMPLIANCE-WORKBENCH-DESIGN`）

- **对应 PRD**：[PRD-v1-site-selection-compliance.md](../prd/PRD-v1-site-selection-compliance.md)（阶段 2）
- **关联架构**：[SYSTEM-ARCHITECTURE-AND-DOMAINS.md](./SYSTEM-ARCHITECTURE-AND-DOMAINS.md)
- **文档状态**：已落地实现（含多约束叠加明细、动态省级 `DBxx` 识别、单次最多 10 层批量渲染、`basemapFallback` 多源底图回退与 `compliance_mode` 透传）
- **范围边界**：仅针对 **2D OpenLayers 主工作台**；3D Cesium 保持冻结（仅 `locate_map` / `select_region` / `set_layer_visibility` 基础预览，无倾斜摄影与三维合规叠加）。

---

## 一、设计目标与核心原则

为解决早期前端（`App.tsx` + `Chat.tsx` + `OpenLayersMap.tsx` + `GenericToolView.tsx`）仅呈现“全屏地图 + 浮动聊天窗”、空间分析输出混杂在聊天过程 JSON 日志中的问题，本方案已演进落地为双模式 2D 合规工作台。

本次设计遵循三项核心原则：

1. **单一状态真源（不引入第二套 Agent 状态机）**：后端 `ToolRuntime` 与 `EvidenceLedger` 是计算与证据的权威来源；前端合规结果面板通过纯投影函数从既有 `AgentTurnViewModel`（`eventProjector.ts`）和已发布消息的 `citations` 中派生视图，不维护平行推理状态。
2. **不破坏既有浏览器 GIS 协议**：复用现有 `BrowserMapContext`（`schema_version: 2`）、`browserBridge.ts`、`frontendExecutor.ts` 与四层稳定引用（`file_ref` / `layer_ref` / `feature_ref` / `geometry_ref`）；`render_geojson_layer(layers=[...])` 支持单次最多 10 层批量渲染并保持单图层调用 100% 向后兼容；36-task GeoAI E2E 契约保持兼容。
3. **贴合实装的三区空间布局**：在 `App.tsx` 浮层玻璃态视觉体系上，落地为“**2D OpenLayers 主画布（左下角业务分组图层面板） · 紧邻 Chat 左侧滑出的合规结果面板 · 最右侧智能对话与矢量附件区**”布局（支持折叠抽屉与响应式视口避让）。

---

## 二、真实三区布局规划（对齐 `App.tsx` / `Chat.tsx` / `ComplianceResultPanel.tsx` / `GroupedLayerPanel.tsx`）

```text
┌──────────────────────────────────────────────────────────────────────────────────────────┐
│ 顶部导航栏：系统标题 | 当前行政区（支持 6 位区县 adcode） | 2D/3D 视图切换 | 主题 / 退出 │
├───────────────────────────────────┬────────────────────────────┬─────────────────────────┤
│ 主工作区（2D OpenLayers 铺满画布）│ 合规审查结果面板（可折叠） │ 最右侧区（right-6）     │
│                                   │ 紧邻 Chat 左侧滑出         │ Chat 智能对话与附件区   │
│  ┌─────────────────────────────┐  │                            │                         │
│  │ 2D OpenLayers Map Canvas    │  │ • 4 步审查进度条           │ • 历史会话管理          │
│  │ (basemapFallback 自动回退)  │  │   1.查规范 2.查底图        │ • 对话流与过程日志      │
│  │  黄：安全退距管控带         │  │   3.空间计算 4.分层渲染    │ • Paperclip 矢量上传    │
│  │  红：违规压占冲突区         │  │ • 合规判定徽标             │   (GeoJSON / SHP)       │
│  │  绿：合规净用地             │  │   [合规/冲突/证据不足]     │ • available_files 徽标  │
│  └─────────────────────────────┘  │ • 空间量化指标表           │ • 输入框 + 预留语音按钮 │
│  左下角（bottom-16 left-6）：     │   原始/压占/占比/净地      │   (Mic 禁用预留)        │
│  GroupedLayerPanel 分组图层面板   │ • 引用规范依据卡片         │ • Reviewer 开关         │
│  (底图 / 待审地块 / 合规结果层)   │ • 图层开关与定位按钮       │ （无内置行政区下拉框）  │
└───────────────────────────────────┴────────────────────────────┴─────────────────────────┘
```

### 布局、底图回退与视口自适应约定

- **右侧滑出与视口避让**：`Chat.tsx` 固定锚定在画布最右侧（`right-6`）；`ComplianceResultPanel.tsx` 在 2D 合规模式下紧邻 `Chat` 左侧滑出（`right: chatPanelWidth + 24 + COMPLIANCE_PANEL_GAP`），收起后显示“合规结果”展开胶囊；`frontend/src/lib/mapViewport.ts` 中的 `getMapFitPadding()` 同步计入右侧 `Chat` 与展开态合规结果面板宽度，确保 `fit_vector_layer` 与“定位冲突区”缩放时地图要素不被右侧面板遮挡。
- **多源底图自动回退与区县级 `select_region`**：`frontend/src/gis/basemapFallback.ts` 与 `OpenLayersMap.tsx` 实现矢量底图（`tianditu -> carto -> osm`）和卫星底图（`tianditu -> esri`）故障自动切换，回退或连续出错时自动隐藏 `tdtCvaLayer` 中文注记避免底图错位/空白；`select_region` 同时支持省级多边形与后端消歧解析的 6 位市/区县 `adcode`（如 `510116` 双流区）。
- **文档详情抽屉复用**：当用户点击 `ComplianceResultPanel` 中的规范依据卡片或对话引用徽标时，可打开标准详情抽屉查看条文原文。

---

## 三、业务分组图层与规范配色契约

左下角 `GroupedLayerPanel.tsx`（`bottom-16 left-6`）将地图图层组织为三组业务图层树（数据源为 `BrowserMapContext.layer_tree` 与 `user_layers` + 合规图层元信息前缀/标记）：

| 图层分组 | 包含图层 | 规范配色（符合 `styleContract.ts` `#RRGGBB` 校验） | 默认显隐与操作 |
| :--- | :--- | :--- | :--- |
| **① 管控底图要素层** | 行政区划、公路/铁路/河道管控线、卫星影像 | 底图灰橙描边 `#f07040` / 道路蓝灰 `#3b82f6` / 水系青 `#06b6d4` | 行政区划默认开启，底图专题随查询加载 |
| **② 待审拟建地块层** | 用户通过 `Chat` 附件按钮（`Paperclip`）上传的 `site.geojson` / SHP 图层 | 蓝色边界 `#2563eb`（线宽 2.5，填充透明度 `0.12`） | 上传导入后自动开启并 `fitBounds` |
| **③ 合规审查结果层** | 1) 安全退距管控带<br>2) 违规压占冲突区<br>3) 扣减后合规净用地 | 1) **黄色**：描边 `#f59e0b`、填充 `#fbbf24`（opacity `0.25`）<br>2) **红色**：描边 `#dc2626`、填充 `#ef4444`（opacity `0.45`）<br>3) **绿色**：描边 `#16a34a`、填充 `#22c55e`（opacity `0.30`） | 由 Agent 调用 `render_geojson_layer(layers=[...])`（单次最多 10 层）自动挂入该组，支持单层开关与一键定位 |

> **图层自动归组机制（零破坏后端工具签名）**：后端 `render_geojson_layer` 的 `name` 参数采用稳定命名约定（或前端预设匹配），例如 `"[管控带] ..."`、`"[压占冲突] ..."`、`"[合规净用地] ..."`、`"[待审地块] ..."`，前端投影器即可将其确定性归入对应业务图层组，同时保持单图层与批量 `layers=[...]` 两种调用方式 100% 兼容。

---

## 四、合规审查结果面板数据契约（TypeScript，已实现）

`frontend/src/components/compliance/types.ts` 与纯投影函数 `projectComplianceReview.ts` 已落地实现，从当前激活的 `AgentTurnViewModel` 和最近一条带 `citations` 的助手消息中提取强类型模型（支持单约束与多约束链式叠加）：

```ts
export type ComplianceVerdict = 'COMPLIANT' | 'CONFLICT' | 'INSUFFICIENT_EVIDENCE';

export interface ComplianceRuleEvidence {
  evidenceId: string;
  citationId?: string;
  documentId?: string;
  standardCode?: string;
  standardTitle: string;
  regionScope: string;          // 动态解析全国省级 DBxx 规范（如 DB51 四川省）与全国性标准
  clauseSummary: string;
  parameterName: string;        // 如 "公路建筑控制区退距"
  parameterValueM?: number;     // 如 20 / 30 / 50
}

export interface ComplianceConstraintBreakdown {
  label: string;
  bufferDistanceM?: number;
  overlapAreaM2?: number;
  overlapRatioPct?: number;
  netUsableAreaM2?: number;
}

export interface ComplianceSpatialMetrics {
  siteAreaM2: number;           // 原始待审地块面积（多约束链中保持初始值不变）
  bufferDistanceM?: number;     // 实际执行缓冲距（米）
  bufferDistancesM?: number[];  // 多约束链中的全部缓冲距序列
  overlapAreaM2: number;        // 累计/最终压占面积
  overlapRatioPct: number;      // 压占占比 (%)
  netUsableAreaM2: number;      // 扣减后合规净用地面积
  crsNote: string;              // 如 "PostGIS geography (WGS84 测地计算)"
  constraintBreakdowns?: ComplianceConstraintBreakdown[];
}

export interface ComplianceLayerBinding {
  role: 'site' | 'buffer_zone' | 'overlap_conflict' | 'net_usable' | 'baseline_feature';
  label: string;
  layerRef?: string;            // 绑定 BrowserMapContext 中真实 layer_ref
  visible: boolean;
  accentHex: string;
}

export interface ComplianceReviewPanelModel {
  turnId: string;
  verdict: ComplianceVerdict;
  verdictReason: string;
  activeRegionName?: string;
  rules: ComplianceRuleEvidence[];
  metrics: ComplianceSpatialMetrics | null;
  layers: ComplianceLayerBinding[];
  missingEvidenceNotes: string[];
}
```

### 双证据联动交互契约

1. **规范依据联动**：点击 `ComplianceRuleEvidence` 卡片 → 触发既有 `onCitationClick(documentId)` 打开标准详情抽屉或定位对应条文原文。
2. **地图图层联动**：点击 `ComplianceLayerBinding` 上的“显隐开关”或“缩放定位”按钮 → 直接调用 `executeBrowserTool(runId, callId, { type: 'set_layer_visibility' | 'fit_vector_layer', ... })` 或复用 `userVectorCapabilities` 控制器，确保 UI 操作与 Agent 操作共享同一个 OpenLayers 图层真源。
3. **四步审查进度条**：位于 `ComplianceResultPanel.tsx` 顶部（`查规范 → 查底图 → 空间计算 → 分层渲染`），直接映射自 `AgentTurnViewModel.items` 的工具调用域状态。

---

## 五、已落地文件清单与职责对照

| 文件路径 | 角色 | 说明 |
| :--- | :--- | :--- |
| `frontend/src/components/compliance/types.ts` | 已实现 | 定义 `ComplianceReviewPanelModel`、`ComplianceConstraintBreakdown` 等契约类型 |
| `frontend/src/components/compliance/projectComplianceReview.ts` | 已实现 | 纯函数：从 `AgentTurnViewModel` + `citations` + `user_layers` 投影审查面板模型，支持动态 `DBxx` 映射与多约束汇总 |
| `frontend/src/components/compliance/ComplianceResultPanel.tsx` | 已实现 | 紧邻 `Chat` 左侧滑出的合规审查结果面板（4 步进度条、判定徽标、指标表、多约束明细、规范卡片、地图联动） |
| `frontend/src/components/compliance/GroupedLayerPanel.tsx` | 已实现 | 位于画布左下角的 3 组业务图层树控制面板 |
| `frontend/src/gis/complianceLayerPresets.ts` | 已实现 | 黄/红/绿/蓝规范样式预设常量，复用 `styleContract.ts` |
| `frontend/src/gis/basemapFallback.ts` / `OpenLayersMap.tsx` | 已实现 | 矢量/卫星多源底图自动回退与 `tdtCvaLayer` 中文注记自动隐藏控制 |
| `frontend/src/lib/mapViewport.ts` | 已修改 | `getMapFitPadding()` 增加右侧 `Chat` 与合规结果面板宽度感知 |
| `frontend/src/services/chatService.ts` / `useAgentSession.ts` / `App.tsx` / `Chat.tsx` | 已修改 | 2D 工作台三区布局、`Paperclip` 矢量上传与 `available_files` 徽标、`compliance_mode` 透传至后端 `SearchRequest` |
| `frontend/tests/complianceWorkbench.test.tsx`、`src/gis/basemapFallback.test.ts`、`src/gis/frontendExecutor.batchRender.test.ts` | 已实现 | 覆盖动态省级代码、多约束叠加、底图自动回退与批量图层渲染单测 |
