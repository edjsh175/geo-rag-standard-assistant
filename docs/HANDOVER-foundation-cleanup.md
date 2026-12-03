# 地基夯实与全面梳理总交接报告（`HANDOVER-foundation-cleanup`）

> **历史里程碑快照提示**：本交接报告记录的是早期阶段 0“地基夯实与文档清理”里程碑，文中第五节列出的 3 项下一步动作均已全部落地。当前最新论文口径、实测实验结果与回归基线请查看 [THESIS-BRIEF.md](./thesis/THESIS-BRIEF.md)、[EXPERIMENTS-REPORT.md](./thesis/EXPERIMENTS-REPORT.md) 与 [PROPOSAL-MATERIALS.md](./thesis/PROPOSAL-MATERIALS.md)。

> **3 分钟接管速览（你现在只需要看这里）**
>
> 1. **当前分支**：`chore/foundation-cleanup-v1`（基于 `main` 切出，完整保留了原有的 `.aoci/baseline.json`、`.aoci/config.json` 与 `PRD-v1-site-selection-compliance.md` 锚点）。
> 2. **地基现状**：
>    - **文档体系已收口**：杂乱的历史计划/评审/个人笔记全部归入 `docs/archive/`，活跃文档按 `prd/`、`architecture/`、`ops/` 规范分层，总索引见 [docs/README.md](./README.md)。
>    - **前后端能力域已对齐**：后端 17 个 Agent Tools 已在 `Backend/app/services/agent/tools.py` 按 PRD 的 **4 大能力域**（规范检索、空间数据、空间合规分析、WebGIS 可视化控制）清晰分组注册；3D Cesium 冻结边界已明确，选址合规主路径收敛至 2D OpenLayers。
>    - **324 份标准语料已摸底**：共盘点出 16 份 Tier A 量化空间标准（含 7 份第一梯队划界/消防/选址/避让标准 + 9 份工程局部约束标准），同时明确了《公路安全保护条例》《铁路安全管理条例》等必补公开标准清单。
>    - **回归全绿**：后端 `pytest` 全部通过（exit 0）；前端 `lint` + `test:unit` + `build` 在最终代码定稿后全部通过（exit 0）。
> 3. **你下一步立刻要做的第 1 件事**：按 [STANDARDS-CORPUS-AUDIT.md](./prd/STANDARDS-CORPUS-AUDIT.md) 第 5 节下载《公路安全保护条例》《铁路安全管理条例》等 P0 公开法规入库，并照 [MVP-1.0-IMPLEMENTATION-PLAN.md](./architecture/MVP-1.0-IMPLEMENTATION-PLAN.md) 启动基础场景 1.0 后端改造。

---

## 一、全量变更清单（文档 / 代码 / 配置）

### 1.1 文档与归档整理

| 变更类型 | 文件路径 | 说明 |
| :--- | :--- | :--- |
| 新增索引规范 | [docs/README.md](./README.md) | 文档目录职责边界、后续新增命名与存放规范、相对路径链接红线 |
| 新增架构文档 | [docs/architecture/SYSTEM-ARCHITECTURE-AND-DOMAINS.md](./architecture/SYSTEM-ARCHITECTURE-AND-DOMAINS.md) | 总体架构图、4 大能力域全栈代码映射、MVP 1.0 差距、整理前后对照 |
| 新增前端设计 | [docs/architecture/FRONTEND-COMPLIANCE-WORKBENCH-DESIGN.md](./architecture/FRONTEND-COMPLIANCE-WORKBENCH-DESIGN.md) | 2D 三区工作台、分组图层规范配色（黄/红/绿）、合规审查结果面板 TypeScript 契约 |
| 新增实施蓝图 | [docs/architecture/MVP-1.0-IMPLEMENTATION-PLAN.md](./architecture/MVP-1.0-IMPLEMENTATION-PLAN.md) | 基础场景 1.0（单约束安全退距 + 压占核查）精确到文件与字段的最小改动清单 |
| 新增语料审计 | [docs/prd/STANDARDS-CORPUS-AUDIT.md](./prd/STANDARDS-CORPUS-AUDIT.md) | 324 份 Markdown 标准语料全量扫描、Tier A/B/C 分级、核实原文与待补标准/底图方案 |
| 新增交接报告 | `docs/HANDOVER-foundation-cleanup.md` | 本文件 |
| 移动规范归类 | `docs/ops/{DEPLOY.md,AUTH_BOOT_DEPLOY.md,RELEASE_WORKFLOW.md}` | 从 `docs/` 根目录收拢至运维目录，并修复 `RELEASE_WORKFLOW.md` 中旧绝对路径链接 |
| 移动规范归类 | `docs/architecture/{AI_ENGINEERING_STANDARDS.md,RAG_SEARCH_FILTERS_RERANK.md}` | 从 `docs/` 根目录收拢至架构目录 |
| 只读历史归档 | `docs/archive/{superpowers/,reviews/}` | 通过 `git mv` 归档历史计划、specs、baselines、评审与 closeout 日志证据 |
| 个人笔记归档 | `docs/archive/personal-notes/{导学-GeoRAG.md,面经-GeoRAG.md,memory_share.md}` | 移出仓库与 `docs/` 顶层，并在 `.gitignore` 忽略 `docs/archive/personal-notes/` |
| 同步根入口 | [README.md](../README.md) | 保留原有产品预览改动，更新项目结构图与“设计文档”链接至新目录 |

### 1.2 代码与测试整理（低风险、无破坏）

| 文件路径 | 变更内容 |
| :--- | :--- |
| `Backend/app/services/agent/tools.py` | 新增 `CapabilityDomain` 枚举与 4 个域级构造器；`ToolSpec` 增加向后兼容默认字段 `domain=None`；新增 `ToolRegistry.specs_by_domain()` 与 `TOOL_DOMAIN_MAP`；删除死代码 `LimitationInput`（保留 `CONTROL_ACTION_NAMES["limitation"]`）；补齐缺失的 `Sequence` 类型导入 |
| `Backend/app/services/agent/tool_policy.py` | `DEFAULT_TOOL_RISK_MAP` 补齐 `search_evidence_memory`、`query_spatial_relation`、`spatial_overlay`、`create_buffer`、`query_geospatial_data` 为 `ToolRiskLevel.READ_ONLY` |
| `Backend/tests/test_tool_domain_classification.py` | 新增单测：校验 17 个默认工具 100% 覆盖 4 大能力域、无重复遗漏、风险映射全覆盖及 `ToolSpec` 向后兼容 |
| `Backend/tests/test_document_migration_contract.py` | 第 27 行 `docs/DEPLOY.md` 路径同步更新为 `docs/ops/DEPLOY.md` |
| `frontend/src/components/agent/GenericToolView.tsx` | 补齐 `search_evidence_memory` 与 `reuse_evidence` 配置，为全部 17 个工具增加能力域徽标，并对齐 `event_projection.tool_result_summary()` 输出摘要字段（兼容 `evidence_ids` / `evidence_count` / `evidence_id`） |
| `frontend/src/gis/cesiumRuntime.ts` | 文件顶部明确标注 3D Cesium 冻结边界（仅保留基础预览，不承接选址合规主路径） |

### 1.3 环境配置修复

- 修复外层工作区 `.codex/config.toml` 第 7 行与内层仓库 `.codex/config.toml` 第 8 行的 `--repo` 参数：由旧历史仓库路径修正为当前实际仓库根目录。
- 严格保留 `.env` 未做任何修改或读取泄露。

---

## 二、测试与构建真实运行结果

1. **后端完整测试**：
   - 命令：`Backend/.venv/Scripts/python.exe -m pytest Backend/tests -q`
   - 结果：**PASS**（`PYTEST_EXIT=0`，覆盖全部现有测试与新增 `test_tool_domain_classification.py`，对抗性审查官复核执行同样 exit 0 通过；此后未修改任何后端代码）。
2. **前端完整 CI 套件**（于 `frontend/` 目录，修改 `GenericToolView.tsx` 后最新实测）：
   - 命令：`npm run lint && npm run test:unit && npm run build`
   - 结果：**PASS**（`FRONTEND_CI_EXIT=0`）：
     - `check-text-encoding.mjs`：406 个文件扫描通过；
     - `contract:check` + `tsc --noEmit`：通过；
     - `vitest` 13 个测试文件（68 个 tests）+ 4 个 `tsx` 测试套件：全部通过；
     - `vite build`：4089 个模块构建成功。

---

## 三、AOCI 状态说明

- 本机已安装 `aoci.exe`（见外层与内层 `.codex/config.toml` 的 `command` 配置），且两处 `--repo` 参数均已修正为当前实际仓库路径。
- **当前限制**：本次执行的 Antigravity 宿主环境未暴露 AOCI MCP 原生工具（工具列表中无 `aoci_rules` / `aoci_overview` / `aoci_maintain` 等接口），因此本次任务**未执行** AOCI 认知索引维护与 Verify 闭环。
- 仓库内原有的 `.aoci/baseline.json` 与 `.aoci/config.json` 未提交改动已完整保留，未被覆盖或篡改。下次在已加载 AOCI MCP 的宿主（如 Codex CLI）打开本仓库时，需先运行 `aoci_maintain` 并按实时 Guide 完成 Verify / Aggregate Check。

---

## 四、对抗性审查记录（Adversarial Review）

- **审查方式**：独立只读审查官子代理对照 5 条硬标准（文档规范性、架构与代码凝实度、语料审计真实性、边界克制性、可接管性）抽检全部核心源码、62 个架构文档引用路径、12 份真实标准 `full.md` 原文与行号，并独立运行后端 `pytest` 与前端 `lint && test:unit`。
- **第 1 轮审查结论**：`VERDICT: FAIL`（发现 2 项 Blocker、6 项 Major、2 项 Minor）：
  1. `[Blocker]` `docs/HANDOVER-foundation-cleanup.md` 第四节为占位文本且文件未提交 → **已修复**：回填真实审查与复审记录并提交至工作分支；
  2. `[Blocker]` `docs/architecture/MVP-1.0-IMPLEMENTATION-PLAN.md` L18、L22、L24 的 `query_geospatial_data` 与 `spatial_overlay` 调用示例与 `GeoQueryPlan` / `SpatialOperand` 契约不符 → **已修复**：改写为合法顶层 `operation` 与 `{"geometry": ...}` 结构；
  3. `[Major]` `docs/HANDOVER-foundation-cleanup.md` 存在本机盘符绝对路径，违反 `docs/README.md` 红线 → **已修复**：已全部脱敏清除，并经脚本校验活跃文档 0 处盘符绝对路径；
  4. `[Major]` `frontend/src/components/agent/GenericToolView.tsx` 输出摘要键与 `event_projection.py` (`tool_result_summary`) 未完全对齐 → **已修复**：补齐 `evidence_ids` / `evidence_count` / `layer_ids` 等键，并在 `SYSTEM-ARCHITECTURE-AND-DOMAINS.md` 记录后端单复数契约现状；
  5. `[Major]` `docs/prd/STANDARDS-CORPUS-AUDIT.md` 将 `DB62/T 2991-2019` 自身路基处理宽度列入 3.1 第一梯队 → **已修复**：移入 3.2 工程局部约束并明确说明；
  6. `[Major]` `MVP-1.0-IMPLEMENTATION-PLAN.md` 未明确保留 `SpatialService.create_buffer` 的 `distance` 兼容形参，且测试路径写成通配符 `test_geosql_*.py` → **已修复**：补全兼容签名与精确路径 `Backend/tests/test_geosql_v1.py`；
  7. `[Major]` `docs/README.md` 存在未暂存修改，`HANDOVER` 扫描文件数/构建状态说明过时 → **已修复**：更新为最新 406 文件数与最终构建结果，全部变更干净提交；
  8. `[Minor]` `docs/README.md` L47 未豁免 `docs/README.md` 与 `docs/HANDOVER-*.md`、`STANDARDS-CORPUS-AUDIT.md` 中 `DB61/T 991.1-2015` L312 混置 → **已修复**：均已明确豁免与测绘边界注释。
- **第 2 轮复审结论**：**`VERDICT: PASS`**（审查官已复核提交 `06a598e`，确认 5 条硬标准全部严格达标：`broken_links=0`、`abs_win_paths=0`、`406` 文件编码通过、前后端测试与构建全绿、`MVP-1.0-IMPLEMENTATION-PLAN.md` 调用契约精确对齐、`STANDARDS-CORPUS-AUDIT.md` 7+9 分级校准无误、2D/3D 边界清晰克制）。

---

## 五、下一步行动路线（Next Steps — 按优先级直接执行）

1. **动作 1（补齐 P0 标准与示范区底图数据）**：
   - 按 [STANDARDS-CORPUS-AUDIT.md](./prd/STANDARDS-CORPUS-AUDIT.md) 第 5.1 节获取并清洗《公路安全保护条例》《铁路安全管理条例》及 1~2 份目标省份公开《河道管理条例》导入知识库（同时清理已识别的 `DB3311_T 43` 错配文件与 `\x00` 字节）；
   - 按第 6 节选定 1 个示范区县（建议优先兰州市或成都市某区县），下载公开 OSM 高速公路/主干道/河道矢量并构造 `evals/fixtures/site_selection_demo/site_conflict.geojson`（压占样本）与 `site_compliant.geojson`（合规样本）。
2. **动作 2（落地基础场景 1.0 后端核心改造）**：
   - 严格按 [MVP-1.0-IMPLEMENTATION-PLAN.md](./architecture/MVP-1.0-IMPLEMENTATION-PLAN.md) 第 2 节顺序执行：新建 `spatial_control_features` 迁移表并接入 `schema_catalog.py` → 升级 `CreateBufferInput` & `SpatialService.create_buffer()` 支持线/面几何与 `source_evidence_id` 校验 → 升级 `SpatialService.overlay()` 返回 `left_area_m2`、`overlap_area_m2`、`overlap_ratio_pct`、`net_usable_area_m2` 并补充 `pytest` 单测。
3. **动作 3（落地前端 2D 选址合规工作台与首条 E2E 闭环）**：
   - 按 [FRONTEND-COMPLIANCE-WORKBENCH-DESIGN.md](./architecture/FRONTEND-COMPLIANCE-WORKBENCH-DESIGN.md) 在 2D OpenLayers 路径实现 `GroupedLayerPanel`（黄/红/绿三层规范配色与独立开关）及 `ComplianceResultPanel`（合规徽标 + 法规卡片 + 面积指标表 + 冲突定位联动），最后跑通 1 条完整的自动化端到端验收用例。
