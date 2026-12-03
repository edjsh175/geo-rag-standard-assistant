# 文档中心索引与存放规范（`docs/`）

本目录统一承载《标准驱动的 WebGIS 智能空间合规审查方法与系统实现》（建设项目选址辅助预审）的全部工程、产品、架构、运维、语料审计与开题论文支撑文档。

---

## 一、目录结构与职责边界

```text
docs/
├─ README.md                                 # 文档总索引与存放/命名规范（本文件）
├─ HANDOVER-foundation-cleanup.md            # 地基夯实与全面梳理总交接报告
├─ prd/                                      # 产品需求与标准语料审计
│  ├─ PRD-v1-site-selection-compliance.md    # 首份锚点 PRD（选址合规审查系统）
│  └─ STANDARDS-CORPUS-AUDIT.md              # 324 份标准语料 GIS 可执行性审计报告
├─ architecture/                             # 系统架构、4 大能力域、前后端契约与实施蓝图
│  ├─ SYSTEM-ARCHITECTURE-AND-DOMAINS.md     # 总体架构、4 大能力域映射与代码整理对照
│  ├─ FRONTEND-COMPLIANCE-WORKBENCH-DESIGN.md # 前端 2D 选址合规工作台与结果面板设计
│  ├─ MVP-1.0-IMPLEMENTATION-PLAN.md         # 基础场景 1.0 最小代码改动清单
│  ├─ RAG_SEARCH_FILTERS_RERANK.md           # RAG 检索过滤与重排语义规范
│  └─ AI_ENGINEERING_STANDARDS.md            # AI 辅助软件工程统一执行规范
├─ ops/                                      # 部署、认证、发布与环境运维
│  ├─ DEPLOY.md                              # 单机/非 Docker 环境部署指南
│  ├─ AUTH_BOOT_DEPLOY.md                    # 认证门禁与启动页部署说明
│  └─ RELEASE_WORKFLOW.md                    # 前后端发布流水线与核验流程
├─ thesis/                                   # 毕业论文核心口径、开题材料、写作大纲、实验实测报告
│  ├─ THESIS-BRIEF.md                        # 项目与毕业论文核心口径总览（单一真相源）
│  ├─ PROPOSAL-MATERIALS.md                  # 本科毕业设计开题报告全套支撑材料（10 模块 + 25 篇核验文献 + 问答）
│  ├─ THESIS-OUTLINE-AND-READINESS.md        # 六章论文目录映射与答辩高频问题应答
│  └─ EXPERIMENTS-REPORT.md                  # 实时数据库与真实大模型量化实验实测报告
├─ screenshots/                              # 演示与文档引用截图（与 README 联动）
└─ archive/                                  # 只读历史归档（不再新增活跃设计）
   ├─ superpowers/                           # 历史 specs / plans / baselines
   ├─ reviews/                               # 历史阶段审查报告与 closeout 日志证据
   └─ personal-notes/                        # 本地个人导学/面试笔记（已在 .gitignore 忽略）
```

---

## 二、后续新增文档存放与命名规范

| 文档类型 | 存放目录 | 命名规范 | 准入约束 |
| :--- | :--- | :--- | :--- |
| 产品需求、场景规格、语料/数据审计 | `docs/prd/` | `PRD-vN-<topic>.md` 或 `<TOPIC>-AUDIT.md`（全大写或 kebab-case） | 必须与论文主路径和真实数据/语料一致，禁止编造指标 |
| 架构设计、能力域边界、前后端契约、实施方案 | `docs/architecture/` | `UPPER-KEBAB-CASE.md` | 必须标注涉及的真实文件路径、接口契约与验证方式 |
| 部署、认证、数据库迁移操作手册、发布指南 | `docs/ops/` | `UPPER-KEBAB-CASE.md` | 严禁写入真实密钥、内网密码或本机盘符绝对路径 |
| 论文大纲、实测实验报告、答辩就绪材料 | `docs/thesis/` | `UPPER-KEBAB-CASE.md` | 全部实验指标必须由可复现脚本真实跑出，严禁编造 |
| 阶段交接报告 | `docs/` | `HANDOVER-<milestone>.md` | 需附变更清单、真实测试结果与遗留风险 |
| 已完成/已过时的计划、草稿、旧评审与日志 | `docs/archive/` | `YYYY-MM-DD-<topic>.md`（保留原日期前缀） | 只读归档；禁止把新文档直接堆在 `docs/` 根目录或仓库根目录 |

### 通用书写红线

1. **禁止散落根目录**：除仓库入口 `README.md`、`AGENTS.md` 以及文档中心索引 `docs/README.md`、阶段交接报告 `docs/HANDOVER-<milestone>.md` 外，**不得**在仓库根目录或 `docs/` 根目录直接新增零散 `.md` 文档。
2. **禁止本机绝对路径**：Markdown 内部引用仓库内文件必须使用相对路径（例如在 `docs/` 根目录写 `[DEPLOY.md](./ops/DEPLOY.md)`，在子目录写 `../ops/DEPLOY.md`），严禁出现类似 Windows 盘符绝对路径的写法。
3. **禁止删除有历史价值的记录**：废弃设计、旧评测证据与个人笔记统一移入 `docs/archive/`（个人笔记不入 Git 版本库，留在 `docs/archive/personal-notes/`）。
4. **文档与代码同步**：每次新增或修改后端 Tool、GeoSQL 表白名单或前端面板契约时，同步更新 `docs/architecture/SYSTEM-ARCHITECTURE-AND-DOMAINS.md` 与本索引页。

---

## 三、核心文档快速导航

### 产品与语料（`docs/prd/`）
- [PRD-v1-site-selection-compliance.md](./prd/PRD-v1-site-selection-compliance.md) — `[Delivered]` 建设项目选址合规审查系统 v1.0 锚点 PRD
- [STANDARDS-CORPUS-AUDIT.md](./prd/STANDARDS-CORPUS-AUDIT.md) — `[Active / Snapshot]` 324 份标准语料 GIS 可执行性审计与公开法规补库说明

### 架构与实施（`docs/architecture/`）
- [SYSTEM-ARCHITECTURE-AND-DOMAINS.md](./architecture/SYSTEM-ARCHITECTURE-AND-DOMAINS.md) — `[Active]` 总体架构、4 大能力域映射与闭环状态
- [FRONTEND-COMPLIANCE-WORKBENCH-DESIGN.md](./architecture/FRONTEND-COMPLIANCE-WORKBENCH-DESIGN.md) — `[Delivered]` 前端 2D 选址合规分析工作台设计方案
- [MVP-1.0-IMPLEMENTATION-PLAN.md](./architecture/MVP-1.0-IMPLEMENTATION-PLAN.md) — `[Completed Snapshot]` 基础场景 1.0 历史实施蓝图参考
- [RAG_SEARCH_FILTERS_RERANK.md](./architecture/RAG_SEARCH_FILTERS_RERANK.md) — `[Active]` 检索过滤、空间范围与重排规范
- [AI_ENGINEERING_STANDARDS.md](./architecture/AI_ENGINEERING_STANDARDS.md) — `[Active]` AI 辅助软件工程统一执行规范

### 运维与交付（`docs/ops/` & `docs/`）
- [DEPLOY.md](./ops/DEPLOY.md) — `[Active]` 部署环境与数据库依赖说明
- [AUTH_BOOT_DEPLOY.md](./ops/AUTH_BOOT_DEPLOY.md) — `[Active]` 认证与启动加载页配置说明
- [RELEASE_WORKFLOW.md](./ops/RELEASE_WORKFLOW.md) — `[Active]` 发布操作与验证清单
- [HANDOVER-foundation-cleanup.md](./HANDOVER-foundation-cleanup.md) — `[Completed Snapshot]` 早期地基夯实与全面梳理交接快照

### 论文与实验（`docs/thesis/`）
- [THESIS-BRIEF.md](./thesis/THESIS-BRIEF.md) — `[Single Source of Truth]` 项目与毕业论文《标准驱动的 WebGIS 智能空间合规审查方法与系统实现》核心口径总览
- [PROPOSAL-MATERIALS.md](./thesis/PROPOSAL-MATERIALS.md) — `[Active]` 本科毕业设计开题报告全套支撑材料（含 25 条核验参考文献）
- [THESIS-OUTLINE-AND-READINESS.md](./thesis/THESIS-OUTLINE-AND-READINESS.md) — `[Active]` 六章毕业论文目录映射与答辩就绪材料
- [EXPERIMENTS-REPORT.md](./thesis/EXPERIMENTS-REPORT.md) — `[Active]` 实时数据库与真实大模型量化实验实测报告（54 条多省检索消融 / 四层守卫与真实 DeepSeek 消融 / 5 分带测地精度）
