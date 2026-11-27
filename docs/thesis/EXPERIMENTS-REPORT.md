# 毕业论文核心实验实测报告（`EXPERIMENTS-REPORT`）

- **生成时间**：2026-11-27 13:43 UTC（由 [run_thesis_experiments.py](../../scripts/run_thesis_experiments.py) 实时连接本地 PostgreSQL/PostGIS/pgvector 与 Ollama `qwen3-embedding:4b-q4_K_M` 实测生成，100% 真实可复现）
- **示范样区**：四川省成都市双流区（`adcode=510116`，公开 OSM 路网水系 `OSM_PUBLIC` + 仿真拟建地块与生态红线 `SYNTHETIC_DEMO`）

---

## 实验一：空间适用性约束（`StandardApplicability`）检索消融实验

在本地真实 `policy_chunks` 向量库上，针对四川省（`510000`）与甘肃省（`620000`）共 **20 条**区域合规查询，对比纯 pgvector 语义检索与加入 `StandardApplicability` 空间适用性过滤后的 Top-5 表现：

| 检索策略 | Top-5 目标规范命中率 (%) | MRR | 跨省误召回切片数 / 总切片数 | 跨省误召回率 (%) |
| :--- | ---: | ---: | ---: | ---: |
| Baseline：纯 pgvector 检索（无空间适用性过滤） | 90.0% | 0.8625 | 33 / 100 | **33.0%** |
| Ours：pgvector + `StandardApplicability` 空间过滤 | **100.0%** | **1.0** | 0 / 100 | **0.0%** |

> **实验结论**：引入 `StandardApplicability` 行政区空间适用性过滤后，跨省地方标准误召回率从 `33.0%` 降至 **`0.0%`**，有效杜绝了“查四川省却召回甘肃/江苏等外省地标”的跨区合规风险。

---

## 实验二：工具执行边界与 PostGIS 空间合规引擎确定性验证（含参数溯源约束）

本实验直接通过后端 `ToolRuntime`、`EvidenceLedger` 与真实 PostGIS `SpatialService` 执行确定性验证（不含外部 LLM 网络延迟波动），检验工具参数溯源防幻觉边界与单约束/双约束空间叠加计算准确性：

- **工具参数幻觉拦截测试**：向 `ToolRuntime.create_buffer` 传入伪造 `source_evidence_id='hallucinated-ev-999'`，系统 100% 触发 fail-close 阻断（`error_code=INVALID_SOURCE_EVIDENCE_ID`），未执行 PostGIS 计算；传入真实检索证据 `150e1d3f-f11c-5380-b104-37746b8721f1` 时正常生成缓冲带并写入 Evidence Ledger。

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
