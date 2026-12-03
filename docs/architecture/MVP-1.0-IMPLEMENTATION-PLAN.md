# 基础场景 1.0（MVP 垂直闭环）最小代码改动清单（`MVP-1.0-IMPLEMENTATION-PLAN`）

- **目标场景**：建设项目选址 **“单约束安全退距 + 压占核查”**
- **对应 PRD**：[PRD-v1-site-selection-compliance.md](../prd/PRD-v1-site-selection-compliance.md)（阶段 3）
- **前提依赖**：已完成[标准语料审计](../prd/STANDARDS-CORPUS-AUDIT.md)中选定的公开发布法规/标准入库，以及 1 个示范区县的公开 OSM 底图 + 仿真 `site.geojson` 准备。

> **文档状态：已完成交付（历史实施蓝图归档参考）**。本清单规划的阶段 3 能力已全部实现，并在后续迭代中进一步升级了服务端 `geometry_ref` 句柄池、`compliance_mode` 强制溯源与四层防幻觉守卫，最新系统架构见 [SYSTEM-ARCHITECTURE-AND-DOMAINS.md](./SYSTEM-ARCHITECTURE-AND-DOMAINS.md) 与 [THESIS-BRIEF.md](../thesis/THESIS-BRIEF.md)。

---

## 一、端到端最小数据流与调用契约

```text
1. select_region(region_name="示范区县")
   └─► 写入权威 active_region
2. import_vector_dataset(file_ref=..., name="[待审地块] site")
   └─► 返回 layer_ref -> inspect_layer_features -> get_feature_geometry (得 site_geom)
3. list_applicable_standards / retrieve_kb(query="安全退距/控制区...")
   └─► 召回量化阈值 distance_m 与 source_evidence_id
4. query_geospatial_data(operation="intersects", target_table="spatial_control_features", spatial={"geometry": site_geom})
   └─► 查询周边公路/河道矢量要素 baseline_geom
5. create_buffer(geometry=baseline_geom, distance_m=X, source_evidence_id=ev_id)
   └─► 返回管控缓冲带 buffer_geom (绑定参数溯源 Evidence)
6. spatial_overlay(left={"geometry": site_geom}, right={"geometry": buffer_geom}, operation="intersection")
   └─► 返回 overlap_geom + left_area_m2 + overlap_area_m2 + overlap_ratio_pct
7. spatial_overlay(left={"geometry": site_geom}, right={"geometry": buffer_geom}, operation="difference")
   └─► 返回 net_usable_geom + net_usable_area_m2
8. render_geojson_layer × 3（黄色管控带 / 红色压占区 / 绿色合规净用地）
9. compose_answer（引用 [规范 Evidence] + [PostGIS Evidence]）→ 前端投影至合规结果面板
```

---

## 二、后端最小代码改动清单

### 1. 数据库迁移与示范区底图白名单（空间数据管理域）

- **新增迁移文件**：`Backend/migrations/20261126_spatial_control_features.sql`
  - 建表 `spatial_control_features`：
    - `id BIGSERIAL PRIMARY KEY`
    - `feature_code VARCHAR(64) NOT NULL`
    - `adcode VARCHAR(16) NOT NULL`
    - `category VARCHAR(32) NOT NULL`（如 `'highway'` / `'railway'` / `'river'` / `'ecological_redline'`）
    - `name VARCHAR(255) NOT NULL`
    - `road_class VARCHAR(64) NULL`（如 `'expressway'` / `'national'` / `'provincial'`）
    - `source_dataset VARCHAR(128) NOT NULL`（标明 `'OSM_PUBLIC'` 或 `'SYNTHETIC_DEMO'`）
    - `geometry GEOMETRY(Geometry, 4326) NOT NULL`
    - `created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()`
  - 空间索引：`CREATE INDEX idx_scf_geom ON spatial_control_features USING GIST (geometry);` 与 `idx_scf_adcode_cat ON spatial_control_features (adcode, category);`
- **修改 `Backend/app/services/geosql/schema_catalog.py`**：
  - 在 `DEFAULT_GEOSQL_CATALOG` 中新增 `"spatial_control_features"` 的 `GeoTableSchema`：
    - `selectable_columns = frozenset({"id", "feature_code", "adcode", "category", "name", "road_class", "source_dataset", "geometry", "created_at"})`
    - `filterable_columns = frozenset({"id", "feature_code", "adcode", "category", "name", "road_class", "source_dataset", "created_at"})`
    - `geometry_column = "geometry"`
- **同步修改 `Backend/app/services/agent/tools.py`**：
  - 更新 `query_geospatial_data` 的 `ToolSpec.description`，把 `spatial_control_features` 及可查/可过滤字段写入工具描述（使 Controller 知道可查该表）。
- **同步修改 `Backend/app/core/migration_guard.py`**（如启强校验则按需要登记或保持可选存在）。

### 2. 缓冲区支持线/面几何与规范证据溯源（空间合规分析域）

- **修改 `Backend/app/services/agent/tools.py`**：
  - 升级 `CreateBufferInput`（保持向后兼容原有 `center` 测试用例）：
    ```python
    class CreateBufferInput(BaseModel):
        center: tuple[float, float] | None = None
        geometry: dict[str, Any] | None = None
        distance_m: float = Field(..., gt=0)
        source_evidence_id: str | None = Field(
            None,
            min_length=1,
            description="可选/合规场景必填：驱动该缓冲距离的规范条文 evidence_id",
        )
    ```
    - 增加 `@model_validator(mode="after")`：要求 `center` 与 `geometry` 恰好提供其一；若传 `geometry` 则调用 `validate_geojson_geometry(self.geometry)`；若传 `center` 则校验经纬度范围。
- **修改 `Backend/app/services/spatial_service.py`**：
  - 升级 `SpatialService.create_buffer(self, center: List[float] | None = None, distance: float | None = None, *, geometry: Dict[str, Any] | None = None, distance_m: float | None = None)`：保留现有 `center` 与 `distance` 形参兼容（避免破坏现有 `SpatialService.create_buffer(center=..., distance=...)` 单元测试与调用方），同时支持传入 `geometry` 与 `distance_m`；
  - 当传入 `geometry` 时执行：`ST_AsGeoJSON(ST_Buffer(ST_SetSRID(ST_GeomFromGeoJSON(:geojson), 4326)::geography, :distance)::geometry)::json`，并同时计算返回缓冲区自身面积 `area_m2` 与 `bbox`。
- **修改 `Backend/app/services/agent/tool_runtime.py`**（`_spatial_operation`）：
  - 当 `call.name == "create_buffer"` 且携带 `source_evidence_id` 时：
    - 在执行前校验 `source_evidence_id` 是否真实存在于 `self.evidence_ledger`（若不存在则 fail-close 返回 `status="failed"`，杜绝幻觉伪造 `evidence_id`）；
    - 将 `source_evidence_id`、`source_citation_id`、`distance_m` 写入返回 `result` 与 PostGIS Observation Evidence payload 中。

### 3. 叠加分析面积/占比/净用地指标补齐（空间合规分析域）

- **修改 `Backend/app/services/spatial_service.py`（`SpatialService.overlay()`）**：
  - 在现有 CTE SQL 中新增对 `left_geom`（待审地块）与 `right_geom`（约束缓冲带/红线）的面积测算：
    - `left_area_m2`: `ST_Area(left_geom::geography)`
    - `result_area_m2`（即原有 `area_m2`）: `ST_Area(result_geom::geography)`
  - 在 Python 返回字典中**保留原字段**（向后兼容既有测试），并新增明确合规指标字段：
    - 当 `operation == "intersection"`：
      - `left_area_m2`: 原始待审地块面积（$\text{m}^2$）
      - `overlap_area_m2`: 压占面积（等于 `area_m2`）
      - `overlap_ratio_pct`: `round((overlap_area_m2 / left_area_m2) * 100.0, 2)`（若 `left_area_m2 > 0` else `0.0`）
      - `net_usable_area_m2`: `max(0.0, left_area_m2 - overlap_area_m2)`
      - `is_overlapping`: `overlap_area_m2 > 0`
    - 当 `operation == "difference"`：
      - `left_area_m2`: 原始待审地块面积
      - `net_usable_area_m2`: 差集后净用地面积（等于 `area_m2`）
      - `deducted_area_m2`: `max(0.0, left_area_m2 - net_usable_area_m2)`
  - **大几何截断策略优化**：若叠加结果需由前端 `render_geojson_layer` 渲染，把截断阈值从 `8192` 字节提升或先执行适当 `ST_SimplifyPreserveTopology` 后再判限，同时在 `geometry_truncated=True` 时给出显式提示字段而非静默丢失。

---

## 三、前端最小代码改动清单

1. **新增 `frontend/src/gis/complianceLayerPresets.ts`**：
   - 定义 `COMPLIANCE_LAYER_STYLES`（待审地块蓝 `#2563eb`、安全管控带黄 `#f59e0b`/`#fbbf24`、压占冲突区红 `#dc2626`/`#ef4444`、合规净用地绿 `#16a34a`/`#22c55e`）与图层角色识别函数 `classifyComplianceLayerRole(layerName)`。
2. **新增 `frontend/src/components/compliance/types.ts` 与 `projectComplianceReview.ts`**：
   - 从 `AgentTurnViewModel` 的 `tool` 条目（`retrieve_kb` / `list_applicable_standards` / `create_buffer` / `spatial_overlay` / `render_geojson_layer`）与 `citations` 确定性提取 `ComplianceReviewPanelModel`。
3. **新增 `frontend/src/components/compliance/ComplianceResultPanel.tsx` & `GroupedLayerPanel.tsx`**：
   - 实现合规判定徽标、规范依据卡片、4 项量化面积指标表、3 组业务图层显隐开关与一键定位交互。
4. **修改 `frontend/src/lib/mapViewport.ts` 与 `frontend/src/App.tsx`**：
   - `App.tsx` 在 2D 模式下接入 `GroupedLayerPanel`（替换原两项简单开关）和可折叠 `ComplianceResultPanel`，并联动 `getMapFitPadding()`。
5. **不修改**：`frontend/src/gis/cesiumRuntime.ts`、`frontend/src/components/CesiumGlobe.tsx`（严格保持 3D 冻结）。

---

## 四、测试、样本数据与验收闭环清单

| 验收项 | 位置 / 命令 | 验证要求 |
| :--- | :--- | :--- |
| **1. 单元测试（后端）** | `Backend/tests/test_compliance_spatial_ops.py`（新增） | 验证 `create_buffer` 线/面输入 + `source_evidence_id` 合法性校验（无效 ID 必须 fail-close）；验证 `overlay` 返回 `left_area_m2`、`overlap_area_m2`、`overlap_ratio_pct`、`net_usable_area_m2` 精确计算 |
| **2. GeoSQL 白名单测试** | `Backend/tests/test_geosql_v1.py`（扩展） | 验证 `spatial_control_features` 允许查询且拒绝非法表/字段与裸 SQL |
| **3. 前端投影与 UI 单测** | `frontend/tests/complianceWorkbench.test.tsx`（新增） | 验证 `projectComplianceReview()` 对 `CONFLICT` / `COMPLIANT` / `INSUFFICIENT_EVIDENCE` 三态投影及面板渲染 |
| **4. 样本数据固定件** | `evals/fixtures/site_selection_demo/`（新增） | 1 份仿真拟建地块 `site_conflict.geojson` + 1 份示范区测试脚本入库 SQL（明示仿真/OSM 来源） |
| **5. 端到端验收用例** | `scripts/` 或 `evals/` 新增至少 1 条 MVP 1.0 E2E 用例 | 完整跑通：选区 → 上传/导入地块 → 查规范得退距 + `source_evidence_id` → GeoSQL 查底图 → Buffer → Overlay → 黄/红/绿三层渲染 → 结果面板双证据呈现 |

### Definition of Done（阶段 3 完成判据）
- [x] 全流程零硬编码距离参数：`create_buffer` 参数溯源绑定有效 `source_evidence_id`；
- [x] PostGIS `overlay` 返回完整面积与占比指标并进入 Frozen Evidence；
- [x] 2D OpenLayers 正确渲染黄/红/绿三层并可在分组图层面板独立控制；
- [x] 右侧合规结果面板完整呈现判定结论、法规依据与面积指标；
- [x] 后端 `pytest`、前端 `lint`/`test:unit`/`build` 与至少 1 条端到端验收用例全绿。
