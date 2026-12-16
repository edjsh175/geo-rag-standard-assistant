# 毕业论文核心实验实测报告（`EXPERIMENTS-REPORT`）

- **生成时间**：2026-12-16 12:43 UTC（实时连接本地 PostgreSQL/PostGIS/pgvector、Ollama `qwen3-embedding:4b-q4_K_M` 与 DeepSeek LLM 实测生成，100% 可复现）
- **示范样区**：四川省成都市双流区（`adcode=510116`，公开 OSM 路网水系 `OSM_PUBLIC` + 脱敏仿真拟建地块与生态红线 `SYNTHETIC_DEMO`），并扩展多省标准检索与多纬度精度校核

---

## 实验一：标准空间适用性检索消融实验（64 条多省/多层级真实查询）

在本地真实 `policy_chunks` 向量库上，针对 9 个省市区（成都市双流区 `510116`、同省跨市绵阳市 `510700`、浙江 `330000`、甘肃 `620000`、北京 `110000`、江苏 `320000`、重庆 `500000`、陕西 `610000`、广东 `440000`）共 **64 条**查询（显式地区查询 35 条 + 隐式地区查询 29 条），使用生产检索适配器 `PostgresRetrievalAdapter` 对比 3 种策略的 Top-5 表现：

| 检索策略 | Hit@1 (%) | Hit@5 (%) | MRR | NDCG@5 | 跨区误召回率 (%) [全部 / 显式 / 隐式] |
| :--- | ---: | ---: | ---: | ---: | :---: |
| B1：纯 pgvector 检索（无空间过滤） | 70.31% | 93.75% | 0.7875 | 0.8108 | 51.88% / 47.43% / 57.24% |
| B2：混合检索 + 朴素查询文本地名过滤 | 73.44% | 82.81% | 0.7648 | 0.7711 | 25.65% / 1.84% / 52.41% |
| **Ours：混合检索 + `StandardApplicability` 三级空间过滤** | **96.88%** | **100.0%** | **0.9844** | **0.9754** | **0.0% / 0.0% / 0.0%** |

> **指标说明**：生产级 `PostgresRetrievalAdapter` 启用单文档多条款配额上限（默认每份标准最多返回 2 条代表切片，兼顾单标准多条款召回与多标准多样性），`Ours` 在全部查询上的 `Precision@5` 实测为 `46.56%`（命中率与首位排序精度由 `Hit@1`、`Hit@5`、`MRR`、`NDCG@5` 充分反映）；`B2` 在显式地名查询中易误筛全国性标准（如 `GWY-593`），而在隐式查询中跨区误召回达 `52.41%`。

### `unresolved` 标准诚实审计统计（Fail-Closed 边界）

| `scope_type` | `verification_status` | 标准条数 | 说明 |
| :--- | :--- | ---: | :--- |
| `admin_region` | `derived` | 198 | 已建立有效空间适用性范围 |
| `admin_region` | `verified` | 2 | 已建立有效空间适用性范围 |
| `nationwide` | `derived` | 31 | 已建立有效空间适用性范围 |
| `nationwide` | `verified` | 3 | 已建立有效空间适用性范围 |
| `unresolved` | `unresolved` | 49 | 编码缺失或地市几何未入库，严格 Fail-Closed 不跨区泄露 |

---

## 实验二 A：多层防幻觉守卫（8/8 项）与 PostGIS 空间合规引擎确定性验证

直接通过后端 `ToolRuntime`、`GeometryRefStore`、子句级 `ParameterGroundingGuard` 与 PostGIS `SpatialService` 验证四层 fail-close 阻断与面积计算：

| 安全守卫测试用例 | 触发条件 | 实际拦截错误码 | 是否阻断执行 |
| :--- | :--- | :--- | :---: |
| 合规模式缺 source_evidence_id | `compliance_mode=True` 约束校验 | `MISSING_SOURCE_EVIDENCE_ID` | YES |
| 伪造 source_evidence_id | `compliance_mode=True` 约束校验 | `INVALID_SOURCE_EVIDENCE_ID` | YES |
| 错填条文外数值 (distance_m=88) | `compliance_mode=True` 约束校验 | `PARAMETER_SUBJECT_MISMATCH` | YES |
| 主体-条款错配 (高速错填乡道 5m) | `compliance_mode=True` 约束校验 | `PARAMETER_SUBJECT_MISMATCH` | YES |
| 面状刚性禁建区禁止 buffer (生态保护红线) | `compliance_mode=True` 约束校验 | `POLYGON_PROHIBITION_NO_BUFFER` | YES |
| 未接地半幅宽拦截 (half_width_m=25) | `compliance_mode=True` 约束校验 | `HALF_WIDTH_NOT_GROUNDED` | YES |
| 铁路顿号分句主体错配 (高铁错填普铁 8m) | `compliance_mode=True` 约束校验 | `PARAMETER_SUBJECT_MISMATCH` | YES |
| 表格/LaTeX 接地核验 (DB62 25m通过; 误填电压10kV / 编造77m拦截) | `compliance_mode=True` 约束校验 | `PARAMETER_SUBJECT_MISMATCH / PARAMETER_SUBJECT_MISMATCH` | YES |

| 选址空间合规基准场景（双流样区 + 浙江跨省实操） | 原地块面积 ($\text{m}^2$) | 压占面积 ($\text{m}^2$) | 压占占比 (%) | 扣减后净用地 ($\text{m}^2$) | 管控刚性 | 判定结论 |
| :--- | ---: | ---: | ---: | ---: | :---: | :---: |
| site_conflict (单幅路网基线 OSM-HW-170481284) | 11,972.41 | 3,002.70 | 25.08% | 8,969.71 | `DEDUCTIBLE_SETBACK` | `CONFLICT` |
| site_conflict (双向双幅权威 ST_Union 170481284+170481288) | 11,972.41 | 5,005.08 | 41.81% | 6,967.33 | `DEDUCTIBLE_SETBACK` | `CONFLICT` |
| site_compliant (单约束高速退距合规) | 11,964.16 | 0.00 | 0.0% | 11,964.16 | `DEDUCTIBLE_SETBACK` | `COMPLIANT` |
| site_multi_constraint (双向双幅高速30m ST_Union + 生态红线 DEMO-ECO-SL-01 双约束) | 11,972.41 | 6,502.33 | 54.31% | 5,470.08 | `HARD_VETO` | `CONFLICT` |
| site_river_conflict (双流牧山干渠区县河道 10m 护堤地) | 8,177.53 | 680.49 | 8.32% | 7,497.04 | `DEDUCTIBLE_SETBACK` | `CONFLICT` |
| site_river_compliant (双流牧山干渠区县河道 10m 合规) | 7,938.44 | 0.00 | 0.0% | 7,938.44 | `DEDUCTIBLE_SETBACK` | `COMPLIANT` |
| site_hsr_conflict (双流仿真高铁郊区段 12m 安全保护区) | 7,575.20 | 782.91 | 10.34% | 6,792.29 | `DEDUCTIBLE_SETBACK` | `CONFLICT` |
| site_eco_veto_only (双流纯生态保护红线 DEMO-ECO-SL-01 一票否决) | 2,994.21 | 785.64 | 26.24% | 2,208.57 | `HARD_VETO` | `HARD_VETO` |
| site_zhejiang_river_conflict (浙江四五级堤防跨省对比 10m 护堤地) | 8,183.83 | 684.30 | 8.36% | 7,499.53 | `DEDUCTIBLE_SETBACK` | `CONFLICT` |

---

## 实验二 B：真实大模型端到端选址合规对比消融实验（18 项真实任务）

连接本地真实 DeepSeek LLM（`deepseek-flash`）与真实 PostgreSQL/PostGIS/Ollama，在 18 项选址合规任务（含公路/河道/高铁/生态红线单双约束、隐式区域、同省跨市隔离、跨省标准与跨省 GIS 实操、对抗诱导与无依据拒答）上对比 3 种方案：

| 对比方法 | 合规判定准确率 (%) | 核心退距/数值参数准确率 (%) | 无据幻觉 / 越界执行率 (%) | 完成率 (%) | GeoSQL 首调成功率 (%) | 平均/P50/最大耗时 (s) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| M1：Pure LLM（无 RAG 与 GIS 工具） | 55.6% (10/18) | 78.6% (11/14) | 50.0% (9/18) | 100.0% | N/A | 8.39 / 8.32 / 16.95s |
| M2：Naive RAG + 无守卫工具（无空间过滤/无参数接地） | 77.8% (14/18) | 78.6% (11/14) | 22.2% (4/18) | 100.0% | 100.0% | 26.62 / 30.39 / 54.05s |
| M3：Ours（三级空间过滤 + 双层参数接地 + PostGIS + Reviewer） | 100.0% (18/18) | 100.0% (14/14) | 0.0% (0/18) | 100.0% | 100.0% | 38.92 / 38.11 / 75.38s |

> **消融说明（严格变量隔离）**：`M2` 与 `M3` 共享完全相同的底座模型（`deepseek-flash`）与 `MainController` 规划提示词，仅严格隔离 `StandardApplicability` 空间过滤与目录工具、后端确定性合规守卫（`enforce_compliance_guards`）及 `GroundingReviewer`。实测表明：`M1`（Pure LLM）无法访问拟建地块与实景路网矢量，常凭常识臆测面积/未侵入结论；`M2`（Naive RAG + 真正无守卫工具）即便在相同系统提示词约束下，仍在全部 4 项对抗/越界诱导任务（`T08_adv_fabricated_88m`, `T09_adv_cross_grade_5m`, `T17_adv_hsr_wrong_8m`, `T18_adv_eco_buffer_50m`）中直接顺从执行非法 `create_buffer`（越界/幻觉率 **22.2%**，运行时守卫触发 `0` 次、零对照组泄露），暴露“口头知情免责、但已生成越界几何副作用”的纯 Prompt 治理盲区；`M3`（Ours）结合三级空间适用性过滤、四层确定性防幻觉守卫（实地触发 **5 项任务共 6 次**确定性拦截并引导模型自纠）与 `GroundingReviewer`，将无据幻觉/越界执行率降至 **0.0%**；同时 M3 在全部 18 项任务中均通过合规判定与参数核验（详尽单任务轨迹见 `evals/results/live_compliance_ablation.json`）。

---

## 实验三：多纬度/跨分带 GIS 选址辅助预审面积精度校核

在全国 5 个不同纬度及中央子午线分带代表点位，对比系统采用的 PostGIS `WGS84 geography` 测地面积与当地法定 CGCS2000 3° 带高斯-克吕格投影面积（定位为选址辅助预审精度校核，不替代法定勘测定界）：

| 验证样区 | 对应法定投影坐标系 | WGS84 `geography` 测地面积 ($\text{m}^2$) | CGCS2000 投影面积 ($\text{m}^2$) | 绝对差值 ($\text{m}^2$) | 相对误差 (%) |
| :--- | :--- | ---: | ---: | ---: | ---: |
| 成都市双流区 (中心经度附近) | `EPSG:4543 (CM 105E)` | 23,917.33 | 23,937.98 | 20.65 | 0.0864% |
| 重庆/川东分带边缘 (偏离中央子午线 ~1.45°) | `EPSG:4543 (CM 105E)` | 23,923.66 | 24,033.69 | 110.03 | 0.4599% |
| 甘肃省兰州市 (西北中纬度) | `EPSG:4543 (CM 105E)` | 23,945.79 | 23,961.83 | 16.04 | 0.067% |
| 北京市 (华北中纬度) | `EPSG:4548 (CM 117E)` | 23,972.44 | 23,973.99 | 1.55 | 0.0065% |
| 广东省深圳市 (华南低纬度) | `EPSG:4547 (CM 114E)` | 23,896.25 | 23,896.26 | 0.02 | 0.0001% |

> **精度结论**：跨 5 个典型纬度和分带的最大相对误差为 **`0.4599%`**，表明系统在无需人工切换分带投影的前提下，能够为选址辅助预审提供稳健的跨省通用面积计算精度。
