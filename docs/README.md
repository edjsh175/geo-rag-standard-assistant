# 文档中心索引与存放规范（`docs/`）

本目录统一承载《结合知识检索与 WebGIS 的建设项目选址合规审查系统设计与实现》的全部工程、产品、架构、运维与语料审计文档。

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
├─ thesis/                                   # 毕业论文大纲、实验实测报告与答辩就绪材料
│  ├─ THESIS-OUTLINE-AND-READINESS.md        # 六章论文目录映射与答辩高频问题应答
│  └─ EXPERIMENTS-REPORT.md                  # 三组实时数据库量化实验实测报告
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
- [PRD-v1-site-selection-compliance.md](./prd/PRD-v1-site-selection-compliance.md) — 建设项目选址合规审查系统 v1.0 锚点 PRD
- [STANDARDS-CORPUS-AUDIT.md](./prd/STANDARDS-CORPUS-AUDIT.md) — 324 份标准语料 GIS 可执行性全面审计与补齐方案

### 架构与实施（`docs/architecture/`）
- [SYSTEM-ARCHITECTURE-AND-DOMAINS.md](./architecture/SYSTEM-ARCHITECTURE-AND-DOMAINS.md) — 总体架构、4 大能力域映射与代码边界
- [FRONTEND-COMPLIANCE-WORKBENCH-DESIGN.md](./architecture/FRONTEND-COMPLIANCE-WORKBENCH-DESIGN.md) — 前端 2D 选址合规分析工作台设计方案
- [MVP-1.0-IMPLEMENTATION-PLAN.md](./architecture/MVP-1.0-IMPLEMENTATION-PLAN.md) — 基础场景 1.0（单约束安全退距 + 压占核查）最小代码改动清单
- [RAG_SEARCH_FILTERS_RERANK.md](./architecture/RAG_SEARCH_FILTERS_RERANK.md) — 检索过滤、空间范围与重排规范
- [AI_ENGINEERING_STANDARDS.md](./architecture/AI_ENGINEERING_STANDARDS.md) — AI 辅助软件工程统一执行规范

### 运维与交付（`docs/ops/` & `docs/`）
- [DEPLOY.md](./ops/DEPLOY.md) — 部署环境与数据库依赖说明
- [AUTH_BOOT_DEPLOY.md](./ops/AUTH_BOOT_DEPLOY.md) — 认证与启动加载页配置说明
- [RELEASE_WORKFLOW.md](./ops/RELEASE_WORKFLOW.md) — 发布操作与验证清单
- [HANDOVER-foundation-cleanup.md](./HANDOVER-foundation-cleanup.md) — 本次地基夯实与全面梳理总交接报告

### 论文与实验（`docs/thesis/`）
- [THESIS-OUTLINE-AND-READINESS.md](./thesis/THESIS-OUTLINE-AND-READINESS.md) — 六章毕业论文目录映射与答辩就绪材料
- [EXPERIMENTS-REPORT.md](./thesis/EXPERIMENTS-REPORT.md) — 三组实时量化实验实测报告（空间适用性消融 / 合规管线 / 测地与投影精度）
