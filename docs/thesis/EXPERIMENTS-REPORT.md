# 毕业论文核心实验实测报告（`EXPERIMENTS-REPORT`）

- **生成时间**：2026-11-27 14:27 UTC（由 [run_thesis_experiments.py](../../scripts/run_thesis_experiments.py) 实时连接本地 PostgreSQL/PostGIS/pgvector 与 Ollama `qwen3-embedding:4b-q4_K_M` 实测生成，100% 真实可复现）
- **示范样区**：四川省成都市双流区（`adcode=510116`，公开 OSM 路网水系 `OSM_PUBLIC` + 仿真拟建地块与生态红线 `SYNTHETIC_DEMO`）

---

## 实验一：省-市-区三级空间适用性约束（`StandardApplicability`）检索消融实验

在已剥离手写速查表、仅保留纯净公开法规原文的本地真实 `policy_chunks` 向量库上，针对 **成都市双流区（`510116`）**、同省跨市对照 **四川省绵阳市（`510700`）** 与跨省对照 **甘肃省（`620000`）** 共 **24 条**显式/隐式区域查询，对比纯 pgvector 语义检索与加入 `StandardApplicability` 空间适用性过滤后的 Top-5 表现：

| 检索策略 | Top-5 目标规范命中率 (%) | MRR | 跨区误召回切片数 / 总切片数 | 跨区误召回率 (%) |
| :--- | ---: | ---: | ---: | ---: |
| Baseline：纯 pgvector 检索（无空间适用性过滤） | 91.67% | 0.8576 | 53 / 120 | **44.17%** |
| Ours：pgvector + `StandardApplicability` 三级空间过滤 | **100.0%** | **1.0** | 0 / 120 | **0.0%** |

> **实验结论**：引入 `StandardApplicability` 省-市-区三级空间适用性过滤后，Top-5 目标命中率由 `91.67%` 提升至 **`100.0%`**，MRR 由 `0.8576` 提升至 **`1.0`**，跨省/同省跨市地方标准误召回率从 `44.17%` 降至 **`0.0%`**（例如查双流区 `510116` 精准命中成都市河道规章，查同省绵阳市 `510700` 则严格不泄露成都地标）。

---

## 实验二：工具执行边界与 PostGIS 空间合规引擎确定性验证（含数值-原文一致性守卫与 `geometry_ref`）

本实验直接通过后端 `ToolRuntime`、`GeometryRefStore`、`ParameterGroundingGuard`、`EvidenceLedger` 与真实 PostGIS `SpatialService` 执行确定性验证（不含外部 LLM 网络延迟波动），检验两层防幻觉守卫与单/双约束空间叠加计算准确性：

- **防幻觉守卫 ①（伪造 ID 拦截）**：传入伪造 `source_evidence_id='hallucinated-ev-999'`，100% 触发 fail-close 阻断（`error_code=INVALID_SOURCE_EVIDENCE_ID`）；
- **防幻觉守卫 ②（数值-原文一致性守卫）**：绑定真实《公路安全保护条例》第十一条 `evidence_id` 但故意错填 `distance_m=88.0`，100% 触发 fail-close 阻断（`error_code=PARAMETER_NOT_GROUNDED_IN_EVIDENCE`）；
- **句柄流转验证**：通过后端 `geometry_ref` 句柄传入真实 `京昆高速` 线要素并绑定 `150e1d3f-f11c-5380-b104-37746b8721f1` + `distance_m=30.0`，验证通过（`parameter_grounding_verified=True`）且无需 LLM 搬运原始坐标。

| 测试场景（双流区） | 原地块面积 ($\text{m}^2$) | 压占面积 ($\text{m}^2$) | 压占占比 (%) | 扣减后合规净用地 ($\text{m}^2$) | 判定结论 |
| :--- | ---: | ---: | ---: | ---: | :---: |
| site_conflict (单约束高速退距冲突) | 11,972.41 | 3,002.70 | 25.08% | 8,969.71 | `CONFLICT` |
| site_compliant (单约束高速退距合规) | 11,964.16 | 0.00 | 0.0% | 11,964.16 | `COMPLIANT` |
| site_multi_constraint (高速30m+生态红线双约束) | 11,972.41 | 4,499.96 | 37.59% | 7,472.46 | `CONFLICT` |

---

## 实验三：GIS 空间计算精度验证（WGS84 测地计算 vs CGCS2000 高斯-克吕格投影）

在成都市双流区（东经约 `103.95°`）对比系统采用的 PostGIS `WGS84 geography` 椭球面测地面积与国家法定 3° 带投影 **EPSG:4543 (CGCS2000 / 3-degree Gauss-Kruger CM 105E)** 平面面积：

| 地理要素对象 | WGS84 `geography` 测地面积 ($\text{m}^2$) | CGCS2000 `EPSG:4543` 投影面积 ($\text{m}^2$) | 绝对差值 ($\text{m}^2$) | 相对误差 (%) |
| :--- | ---: | ---: | ---: | ---: |
| 京昆高速 30m 管控缓冲带 | 84,151.41 | 84,227.36 | 75.95 | 0.0903% |
| 拟建项目冲突地块 A (原地块) | 11,972.41 | 11,983.21 | 10.80 | 0.0902% |
| 违规压占冲突区 (Intersection) | 3,002.70 | 3,005.41 | 2.71 | 0.0902% |
| 扣减后合规净用地 (Difference) | 8,969.71 | 8,977.80 | 8.09 | 0.0902% |
| 双流区仿真生态红线样区 | 9,314.08 | 9,322.48 | 8.40 | 0.0902% |

> **精度结论**：全部测试要素的测地/投影最大相对误差仅为 **`0.0903%`**（远低于 0.5% 工程允许阈值），表明系统在无需手工切换分带投影的前提下，使用 PostGIS `geography` 测地算子即可兼顾全国跨带通用性与区县级选址审查精度。
