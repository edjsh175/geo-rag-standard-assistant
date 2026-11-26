# 前端“选址合规分析工作台”设计方案（`FRONTEND-COMPLIANCE-WORKBENCH-DESIGN`）

- **对应 PRD**：[PRD-v1-site-selection-compliance.md](../prd/PRD-v1-site-selection-compliance.md)（阶段 2）
- **关联架构**：[SYSTEM-ARCHITECTURE-AND-DOMAINS.md](./SYSTEM-ARCHITECTURE-AND-DOMAINS.md)
- **范围边界**：仅针对 **2D OpenLayers 主工作台**；3D Cesium 保持冻结，不新增合规面板或矢量叠加交互。

---

## 一、设计目标与核心原则

当前前端（`App.tsx` + `Chat.tsx` + `OpenLayersMap.tsx` + `GenericToolView.tsx`）仅是“全屏地图 + 浮动聊天窗”，空间分析输出混杂在聊天过程 JSON 日志中，缺少业务图层分组与结构化合规报告承载。

本次设计遵循三项核心原则：

1. **单一状态真源（不引入第二套 Agent 状态机）**：后端 `ToolRuntime` 与 `EvidenceLedger` 是计算与证据的权威来源；前端合规结果面板通过纯投影函数从既有 `AgentTurnViewModel`（`eventProjector.ts`）和已发布消息的 `citations` 中派生视图，不维护平行推理状态。
2. **不破坏既有浏览器 GIS 协议**：复用现有 `BrowserMapContext`（`schema_version: 2`）、`browserBridge.ts`、`frontendExecutor.ts` 与 `userVectorCapabilities.ts` 的 `layer_ref` / `feature_ref` 机制；36-task GeoAI E2E 契约保持 100% 兼容。
3. **三区空间信息密度均衡**：在 `App.tsx` 现有浮层玻璃态视觉体系上，演进为清晰的“左对话 · 中地图与图层 · 右合规结果”三区工作台（支持折叠抽屉与响应式布局）。

---

## 二、三区布局规划

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│ 顶部导航栏：系统标题 | 模式切换(标准检索 / 合规审查工作台) | 当前行政区 | 主题/退出 │
├──────────────────┬───────────────────────────────────┬───────────────────────┤
│ 左侧区           │ 中间主工作区（2D OpenLayers 画布） │ 右侧区（可折叠抽屉）  │
│ 审查对话与过程区 │                                   │ 合规审查结果面板      │
│                  │  ┌─────────────────────────────┐  │                       │
│ • 行政区快捷选择 │  │ 2D OpenLayers Map Canvas    │  │ • 合规判定徽标        │
│ • 上传待审地块   │  │                             │  │   [合规/冲突/证据不足]│
│   (GeoJSON/SHP)  │  │  黄：安全退距管控带         │  │ • 空间量化指标表      │
│ • 审查进度步骤条 │  │  红：违规压占冲突区         │  │   原始/压占/占比/净地 │
│   1.查规范       │  │  绿：合规净用地             │  │ • 引用规范依据卡片    │
│   2.查底图       │  │                             │  │   标准名+参数+Evidence│
│   3.空间计算     │  └─────────────────────────────┘  │ • 地图联动快捷按钮    │
│   4.分层渲染     │  左下角：业务分组图层控制面板     │   [定位冲突][开关图层]│
│ • 对话与过程日志 │  (底图 / 待审地块 / 合规结果层)   │                       │
└──────────────────┴───────────────────────────────────┴───────────────────────┘
```

### 布局与视口自适应约定

- 扩展 `frontend/src/lib/mapViewport.ts` 中的 `getMapFitPadding()`：当右侧“合规审查结果面板”展开时，将右侧面板宽度计入 `MapPadding[1]`，确保 `fit_vector_layer` 与“定位冲突区”缩放时地图要素不被右侧面板遮挡。
- 复用现有 `App.tsx` 中右上角 `Details Drawer` 的位置与动效模式：当用户点击某条规范引用时，可切换查看文档详情抽屉，或返回合规审查结果总览。

---

## 三、业务分组图层与规范配色契约

针对现有左下角 `图层控制` 仅支持 `admin`（行政区划）和 `wms`（卫星底图）两项开关的问题，升级为三组业务图层面板（数据源为 `BrowserMapContext.layer_tree` 与 `user_layers` + 合规图层元信息前缀/标记）：

| 图层分组 | 包含图层 | 规范配色（符合 `styleContract.ts` `#RRGGBB` 校验） | 默认显隐与操作 |
| :--- | :--- | :--- | :--- |
| **① 管控底图要素层** | 行政区划、公路/铁路/河道管控线、卫星影像 | 底图灰橙描边 `#f07040` / 道路蓝灰 `#3b82f6` / 水系青 `#06b6d4` | 行政区划默认开启，底图专题随查询加载 |
| **② 待审拟建地块层** | 用户上传的 `site.geojson` / SHP 图层 | 蓝色边界 `#2563eb`（线宽 2.5，填充透明度 `0.12`） | 上传导入后自动开启并 `fitBounds` |
| **③ 合规审查结果层** | 1) 安全退距管控带<br>2) 违规压占冲突区<br>3) 扣减后合规净用地 | 1) **黄色**：描边 `#f59e0b`、填充 `#fbbf24`（opacity `0.25`）<br>2) **红色**：描边 `#dc2626`、填充 `#ef4444`（opacity `0.45`）<br>3) **绿色**：描边 `#16a34a`、填充 `#22c55e`（opacity `0.30`） | 由 Agent 调用 `render_geojson_layer` 传入标准预设样式自动挂入该组，支持单层开关与一键定位 |

> **图层自动归组机制（零破坏后端工具签名）**：后端 `render_geojson_layer` 的 `name` 参数采用稳定命名约定（或前端预设匹配），例如 `"[管控带] ..."`、`"[压占冲突] ..."`、`"[合规净用地] ..."`、`"[待审地块] ..."`，前端投影器即可将其确定性归入对应业务图层组，不破坏 `RenderGeoJsonLayerInput` 既有契约。

---

## 四、合规审查结果面板数据契约（TypeScript）

建议新增 `frontend/src/components/compliance/types.ts` 与纯投影函数 `projectComplianceReview.ts`，从当前激活的 `AgentTurnViewModel` 和最近一条带 `citations` 的助手消息中提取强类型模型：

```ts
export type ComplianceVerdict = 'COMPLIANT' | 'CONFLICT' | 'INSUFFICIENT_EVIDENCE';

export interface ComplianceRuleEvidence {
  evidenceId: string;
  citationId?: string;
  documentId?: string;
  standardCode?: string;
  standardTitle: string;
  regionScope: string;          // 如 "全国 (GB)" 或 "四川省 (DB51)"
  clauseSummary: string;
  parameterName: string;        // 如 "公路建筑控制区退距"
  parameterValueM?: number;     // 如 20 / 30 / 50
}

export interface ComplianceSpatialMetrics {
  siteAreaM2: number;           // 原始待审地块面积
  bufferDistanceM?: number;     // 实际执行缓冲距（米）
  overlapAreaM2: number;        // 压占面积
  overlapRatioPct: number;      // 压占占比 (%)
  netUsableAreaM2: number;      // 扣减后合规净用地面积
  crsNote: string;              // 如 "PostGIS geography (WGS84 测地计算)"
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
3. **四步审查进度条**：在左侧 `Chat` 顶部或 `AgentProcess` 内聚合展示 `查规范 → 查底图 → 算缓冲/压占 → 分层渲染` 4 个阶段状态，直接映射自 `AgentTurnViewModel.items` 的工具调用域标签（`规范检索` / `空间数据` / `空间分析` / `地图控制`）。

---

## 五、建议新增与修改文件清单（仅设计，待阶段 2 实施）

| 文件路径 | 角色 | 说明 |
| :--- | :--- | :--- |
| `frontend/src/components/compliance/types.ts` | 新增 | 定义上述 `ComplianceReviewPanelModel` 等契约类型 |
| `frontend/src/components/compliance/projectComplianceReview.ts` | 新增 | 纯函数：从 `AgentTurnViewModel` + `ChatMessage.metadata.citations` + `BrowserMapContext.user_layers` 投影审查面板模型 |
| `frontend/src/components/compliance/ComplianceResultPanel.tsx` | 新增 | 右侧合规审查结果面板（判定徽标、指标表、规范卡片、地图联动） |
| `frontend/src/components/compliance/GroupedLayerPanel.tsx` | 新增 | 替代现有两项简单图层开关的 3 组业务图层树控制面板 |
| `frontend/src/gis/complianceLayerPresets.ts` | 新增 | 黄/红/绿/蓝规范样式预设常量，复用 `styleContract.ts` |
| `frontend/src/lib/mapViewport.ts` | 微调 | `getMapFitPadding()` 增加右侧合规结果面板宽度感知 |
| `frontend/src/App.tsx` | 微调 | 仅在 `viewMode === '2D'` 时接入 `GroupedLayerPanel` 与可折叠 `ComplianceResultPanel` |
