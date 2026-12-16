"""Public tool catalogue exposed to the Agent Controller."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.services.geosql.contracts import GeoQueryPlan


class CapabilityDomain(str, Enum):
    """Four canonical capability domains aligned with PRD v1.0."""

    KNOWLEDGE_RETRIEVAL = "knowledge_retrieval"
    SPATIAL_DATA = "spatial_data"
    SPATIAL_COMPLIANCE = "spatial_compliance"
    WEBGIS_VISUALIZATION = "webgis_visualization"


BROWSER_TOOL_NAMES = frozenset(
    {
        "import_vector_dataset",
        "set_layer_visibility",
        "set_vector_style",
        "fit_vector_layer",
        "locate_map",
        "select_region",
        "inspect_layer_features",
        "get_feature_geometry",
        "render_geojson_layer",
    }
)


class RetrieveKbInput(BaseModel):
    query: str = Field(..., min_length=1)


class ListApplicableStandardsInput(BaseModel):
    query: str | None = Field(
        None,
        min_length=1,
        max_length=200,
        description=(
            "Optional standard topic/title/code filter only. The active administrative "
            "region is supplied by runtime scope, so do not repeat region/list wording here."
        ),
    )
    limit: int = Field(50, ge=1, le=100)
    cursor: str | None = Field(None, min_length=1, max_length=200)


class ReuseEvidenceInput(BaseModel):
    query: str = Field(..., min_length=1)
    limit: int = Field(8, ge=1, le=50)


class ImportVectorDatasetInput(BaseModel):
    file_ref: str = Field(..., min_length=1)
    name: str | None = Field(None, min_length=1, max_length=200)


class SetLayerVisibilityInput(BaseModel):
    layer_ref: str = Field(..., min_length=1)
    visible: bool


class VectorStrokeStyle(BaseModel):
    color: str | None = Field(None, pattern=r"^#[0-9A-Fa-f]{6}$")
    width: float | None = Field(None, ge=0, le=64)
    opacity: float | None = Field(None, ge=0, le=1)


class VectorFillStyle(BaseModel):
    color: str | None = Field(None, pattern=r"^#[0-9A-Fa-f]{6}$")
    opacity: float | None = Field(None, ge=0, le=1)


class VectorStylePatch(BaseModel):
    stroke: VectorStrokeStyle | None = None
    fill: VectorFillStyle | None = None
    radius: float | None = Field(None, ge=1, le=128)


class SetVectorStyleInput(BaseModel):
    layer_ref: str = Field(..., min_length=1)
    style: VectorStylePatch


class FitVectorLayerInput(BaseModel):
    layer_ref: str = Field(..., min_length=1)


class LocateMapInput(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    longitude: float
    latitude: float
    zoom: float | None = Field(None, ge=1, le=22)


class SelectRegionInput(BaseModel):
    adcode: str | None = Field(None, min_length=1)
    region_name: str | None = Field(None, min_length=1)

    @model_validator(mode="after")
    def require_region_identity(self):
        if not self.adcode and not self.region_name:
            raise ValueError("select_region requires adcode or region_name")
        return self


class InspectLayerFeaturesInput(BaseModel):
    layer_ref: str = Field(..., min_length=1)
    offset: int = Field(0, ge=0)
    limit: int = Field(20, ge=1, le=50)


class GetFeatureGeometryInput(BaseModel):
    feature_ref: str = Field(..., min_length=1)


class SpatialRegionRef(BaseModel):
    adcode: str | None = Field(None, min_length=1)
    region_name: str | None = Field(None, min_length=1)

    @model_validator(mode="after")
    def require_one_identity(self):
        if bool(self.adcode) == bool(self.region_name):
            raise ValueError("region requires exactly one of adcode or region_name")
        return self


class SpatialOperand(BaseModel):
    geometry: dict[str, Any] | None = None
    region: SpatialRegionRef | None = None
    geometry_ref: str | None = Field(None, min_length=1)

    @model_validator(mode="after")
    def require_one_operand(self):
        provided = sum(
            item is not None for item in (self.geometry, self.region, self.geometry_ref)
        )
        if provided != 1:
            raise ValueError("operand requires exactly one of geometry, region, or geometry_ref")
        if self.geometry is not None:
            from app.services.spatial_service import validate_geojson_geometry

            validate_geojson_geometry(self.geometry)
        return self


class QuerySpatialRelationInput(BaseModel):
    left: SpatialOperand
    right: SpatialOperand
    relation: str = Field(..., pattern="^(intersects|within|contains|overlaps|disjoint|touches)$")


class SpatialOverlayInput(BaseModel):
    left: SpatialOperand
    right: SpatialOperand
    operation: str = Field(..., pattern="^(intersection|union|difference)$")


class CreateBufferInput(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    center: tuple[float, float] | None = None
    geometry: dict[str, Any] | None = None
    geometry_ref: str | None = Field(None, min_length=1)
    geometry_refs: list[str] | None = Field(None, min_length=1)
    distance_m: float = Field(..., gt=0, le=100_000.0)
    half_width_m: float = Field(
        0.0,
        ge=0.0,
        le=100.0,
        description="可选：道路/河道中心线折算至用地外缘的半幅路宽修正（米，默认 0）。仅限线要素且合规模式下须有权威依据。",
    )
    boundary_basis: str | None = Field(
        None,
        max_length=80,
        description="可选：缓冲起算基准说明（如 centerline_with_half_width / right_of_way_edge / input_geometry_boundary）",
    )
    source_evidence_id: str | None = Field(
        None,
        min_length=1,
        description="可选/合规场景必填：驱动该缓冲距离的规范条文 evidence_id",
    )
    constraint_subject: str | None = Field(
        None,
        min_length=1,
        max_length=100,
        description="可选：受管控要素主体或等级（如 expressway/高速公路、national/国道、provincial/省道、river/河道等），用于子句级参数一致性校验",
    )

    @model_validator(mode="after")
    def validate_buffer_target(self):
        provided = sum(
            item is not None
            for item in (self.center, self.geometry, self.geometry_ref, self.geometry_refs)
        )
        if provided != 1:
            raise ValueError(
                "create_buffer requires exactly one of center or geometry (or geometry_ref / geometry_refs)"
            )
        if self.half_width_m > 0:
            if self.center is not None:
                raise ValueError("half_width_m is not applicable to point center buffers")
            basis_norm = (self.boundary_basis or "").strip()
            if basis_norm in {"right_of_way_edge", "input_geometry_boundary"}:
                raise ValueError(f"half_width_m > 0 conflicts with boundary_basis='{basis_norm}'")
        if self.center is not None:
            lon, lat = self.center
            if not (-180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0):
                raise ValueError("center coordinates out of bounds")
        if self.geometry is not None:
            from app.services.spatial_service import validate_geojson_geometry

            validate_geojson_geometry(self.geometry)
        if self.geometry_refs is not None:
            if not all(isinstance(ref, str) and ref.strip() for ref in self.geometry_refs):
                raise ValueError("geometry_refs must contain non-empty string handles")
        return self


class RenderGeoJsonLayerSpec(BaseModel):
    geojson: dict[str, Any] | None = None
    geometry_ref: str | None = Field(None, min_length=1)
    name: str = Field("Spatial result", min_length=1, max_length=200)
    style: VectorStylePatch | None = None

    @model_validator(mode="after")
    def validate_geojson(self):
        if (self.geojson is None) == (self.geometry_ref is None):
            raise ValueError("render_geojson_layer layer item requires exactly one of geojson or geometry_ref")
        if self.geojson is not None:
            from app.services.spatial_service import validate_geojson_geometry

            validate_geojson_geometry(self.geojson)
        return self


class RenderGeoJsonLayerInput(BaseModel):
    geojson: dict[str, Any] | None = None
    geometry_ref: str | None = Field(None, min_length=1)
    name: str = Field("Spatial result", min_length=1, max_length=200)
    style: VectorStylePatch | None = None
    layers: list[RenderGeoJsonLayerSpec] | None = Field(
        None,
        min_length=1,
        max_length=10,
        description="可选：单次浏览器交互批量渲染多个 GeoJSON 图层（如合规审查的缓冲区、压占冲突区、可用净用地图层），与单图层字段互斥。",
    )

    @model_validator(mode="after")
    def validate_geojson(self):
        if self.layers is not None:
            if self.geojson is not None or self.geometry_ref is not None:
                raise ValueError("render_geojson_layer cannot combine layers with geojson or geometry_ref")
            return self
        if (self.geojson is None) == (self.geometry_ref is None):
            raise ValueError("render_geojson_layer requires exactly one of geojson or geometry_ref")
        if self.geojson is not None:
            from app.services.spatial_service import validate_geojson_geometry

            validate_geojson_geometry(self.geojson)
        return self


class SearchEvidenceMemoryInput(BaseModel):
    query: str = Field(..., min_length=1, description="检索词或目标问题")
    limit: int = Field(8, ge=1, le=50, description="最多返回条数")


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    description: str
    input_model: type[BaseModel]
    use_when: str = ""
    avoid_when: str = ""
    result_semantics: str = ""
    failure_semantics: str = ""
    side_effect: bool = False
    confirmation_required: bool = False
    timeout: float = 30.0
    cancel_supported: bool = False
    provider: str = "server"  # "server", "browser", "postgis", "kb"
    permission: str | None = None
    domain: CapabilityDomain | None = None

    @property
    def input_schema(self) -> Mapping[str, Any]:
        return self.input_model.model_json_schema()


class ToolRegistry:
    def __init__(self, specs: tuple[ToolSpec, ...]) -> None:
        by_name = {spec.name: spec for spec in specs}
        if len(by_name) != len(specs):
            raise ValueError("tool names must be unique")
        self._specs = by_name

    def names(self) -> set[str]:
        return set(self._specs)

    def specs(self) -> tuple[ToolSpec, ...]:
        return tuple(self._specs.values())

    def specs_by_domain(self, domain: CapabilityDomain) -> tuple[ToolSpec, ...]:
        """Return tool specs belonging to the given capability domain."""
        return tuple(spec for spec in self._specs.values() if spec.domain == domain)

    def specs_for(self, names: set[str] | frozenset[str] | Sequence[str]) -> tuple[ToolSpec, ...]:
        name_set = set(names)
        return tuple(spec for spec in self._specs.values() if spec.name in name_set)

    def get(self, name: str) -> ToolSpec:
        try:
            return self._specs[name]
        except KeyError as exc:
            raise KeyError(f"unknown tool: {name}") from exc

    def validate(self, name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        spec = self.get(name)
        try:
            return spec.input_model.model_validate(dict(arguments)).model_dump()
        except ValidationError as exc:
            raise ValueError(f"invalid arguments for {name}: {exc}") from exc

    def validate_arguments(self, name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        return self.validate(name, arguments)


CONTROL_ACTION_NAMES = frozenset(
    {
        "compose_answer",
        "direct_answer",
        "clarify",
        "limitation",
    }
)


def executable_tool_names(
    registry: ToolRegistry | None = None,
    map_context: Mapping[str, Any] | None = None,
    provider_health: Mapping[str, bool] | None = None,
) -> frozenset[str]:
    """Return the physical capability tool surface executable for the current request.

    Control actions (compose_answer, direct_answer, clarify, limitation) are control
    protocol actions, not tools, and are strictly excluded from the capability surface.
    Non-browser tools are filtered by provider health. Browser tools are admitted only
    when the active browser runtime explicitly reports them through map_context.supported_tools.
    """
    if registry is None:
        return frozenset()

    candidates = (registry.names() - BROWSER_TOOL_NAMES) - CONTROL_ACTION_NAMES

    # Region-scoped catalogue is physically executable only when the admitted
    # browser context already contains an authoritative active_region.  Keep
    # this rule in the action-surface boundary rather than letting Controller
    # discover the missing precondition through a failed tool call.
    active_region = map_context.get("active_region") if isinstance(map_context, Mapping) else None
    if not (
        isinstance(active_region, Mapping)
        and str(active_region.get("adcode") or "").strip()
        and str(active_region.get("name") or "").strip()
    ):
        candidates.discard("list_applicable_standards")

    # Provider health filter (P0-8 / P0-10)
    if provider_health:
        health_map = dict(provider_health)

        def _is_unhealthy(val: Any) -> bool:
            if val is False:
                return True
            if isinstance(val, str) and val.strip().lower() in {"degraded", "unhealthy", "down", "offline", "false"}:
                return True
            return False

        filtered: set[str] = set()
        for name in candidates:
            spec = registry.get(name)
            # Database / KB health check
            if spec.provider == "kb":
                if _is_unhealthy(health_map.get("postgres")) or _is_unhealthy(health_map.get("db")) or _is_unhealthy(health_map.get("kb")):
                    continue
            # PostGIS / Spatial service health check
            elif spec.provider == "postgis":
                if _is_unhealthy(health_map.get("postgis")) or _is_unhealthy(health_map.get("spatial")) or _is_unhealthy(health_map.get("postgres")):
                    continue
            filtered.add(name)
        non_browser = filtered
    else:
        non_browser = set(candidates)

    if not isinstance(map_context, Mapping):
        return frozenset(non_browser)
    if map_context.get("ready") is not True:
        return frozenset(non_browser)
    raw_supported = map_context.get("supported_tools")
    if not isinstance(raw_supported, (list, tuple, set, frozenset)):
        return frozenset(non_browser)
    supported = {
        str(name)
        for name in raw_supported
        if isinstance(name, str) and name in BROWSER_TOOL_NAMES
    }
    return frozenset(non_browser | (supported & registry.names()))


def _knowledge_retrieval_tool_specs() -> tuple[ToolSpec, ...]:
    """Domain 1: Standard & knowledge retrieval tools."""
    return (
        ToolSpec(
            name="retrieve_kb",
            description=(
                "Search the product knowledge base for evidence needed to resolve "
                "the current information gap. The Controller chooses when and how "
                "often to use this tool."
            ),
            input_model=RetrieveKbInput,
            use_when="需要查询知识库以解决当前信息缺失时由 Controller 自主规划调用。",
            avoid_when="当前会话已存在足够证据，或纯闲聊无需知识库时禁止调用。",
            result_semantics="将知识库召回的候选文档通过证据账本准入为可引用的 EvidenceItem。",
            failure_semantics="检索通道全部不可用时抛出异常或返回空结果。",
            provider="kb",
            domain=CapabilityDomain.KNOWLEDGE_RETRIEVAL,
        ),
        ToolSpec(
            name="list_applicable_standards",
            description=(
                "Deterministically list or count standards applicable to the current active_region. "
                "Use this for complete/list/count catalogue questions instead of semantic Top-K retrieval."
            ),
            input_model=ListApplicableStandardsInput,
            use_when="用户问当前行政区有哪些、全部、清单、数量或是否列全标准时调用；可带主题 query 缩小目录。",
            avoid_when="用户询问某标准具体内容、条款、要求或解释时使用 retrieve_kb，而不是本工具。",
            result_semantics="返回适用标准目录、eligible_count、unresolved_count、coverage_complete 与分页游标，并写入 Evidence Ledger。",
            failure_semantics="没有 active_region 时返回失败，不猜测区域。",
            provider="kb",
            domain=CapabilityDomain.KNOWLEDGE_RETRIEVAL,
        ),
        ToolSpec(
            name="search_evidence_memory",
            description="Search historical evidence already admitted in this session by query.",
            input_model=SearchEvidenceMemoryInput,
            use_when="当前会话有多轮历史证据，且需要主动按语义搜索未在当前轮次直接投影的证据时调用。",
            avoid_when="当前工作证据已足够或尚未产生任何历史证据时禁止调用。",
            result_semantics="返回历史证据匹配项列表及 evidence_id，供后续决策或 compose_answer 挑选。",
            provider="server",
            domain=CapabilityDomain.KNOWLEDGE_RETRIEVAL,
        ),
        ToolSpec(
            name="reuse_evidence",
            description=(
                "Search evidence already admitted in this session and explicitly "
                "activate selected matches for the current turn."
            ),
            input_model=ReuseEvidenceInput,
            use_when="搜索历史证据并将其激活进入当前轮次工作证据集。",
            provider="server",
            domain=CapabilityDomain.KNOWLEDGE_RETRIEVAL,
        ),
    )


def _spatial_data_tool_specs() -> tuple[ToolSpec, ...]:
    """Domain 2: Spatial dataset & GeoSQL catalogue management tools."""
    return (
        ToolSpec(
            name="import_vector_dataset",
            description="Request browser execution to import a referenced SHP or GeoJSON dataset into the active WebGIS map.",
            input_model=ImportVectorDatasetInput,
            use_when="用户明确要求在地图上加载/导入矢量数据图层时调用。",
            result_semantics="浏览器端异步解析并渲染新图层，返回包含 layer_ref 的收据。",
            side_effect=True,
            provider="browser",
            domain=CapabilityDomain.SPATIAL_DATA,
        ),
        ToolSpec(
            name="query_geospatial_data",
            description=(
                "Execute a validated GeoQueryPlan without SQL text. Current catalog: "
                "spatial_regions (selectable: id, adcode, region_name, geometry, created_at; "
                "filterable: id, adcode, region_name, created_at); "
                "spatial_control_features (selectable: id, feature_code, adcode, category, name, "
                "road_class, source_dataset, geometry, created_at; "
                "filterable: id, feature_code, adcode, category, name, road_class, source_dataset, created_at). "
                "Filterable columns exclude geometry. "
                "CRITICAL CONTRACTS: (1) whenever select_fields includes 'geometry', limit MUST be <= 20 (default 20); "
                "(2) operation='nearest' ONLY supports Point geometry—for Polygon site queries, ALWAYS use "
                "operation='distance' instead of 'nearest'; "
                "(3) operation='distance' MUST supply spatial.distance_m (recommended distance_m=500 when querying "
                "surrounding compliance control features to cover compliant sites 200m+ away)."
            ),
            input_model=GeoQueryPlan,
            use_when=(
                "需要按属性、空间关系、距离或最近邻查询受控空间数据时调用；"
                "查询地块 Polygon 周边控规要素时使用 operation='distance'、distance_m=500 且含 geometry 时 limit<=20。"
            ),
            result_semantics="返回受限行集并写入 Evidence Ledger；若结果含 geometry，同时返回可渲染 GeoJSON。",
            provider="postgis",
            domain=CapabilityDomain.SPATIAL_DATA,
        ),
        ToolSpec(
            name="inspect_layer_features",
            description="Inspect a bounded page of feature_ref identities and properties from a stable browser layer_ref.",
            input_model=InspectLayerFeaturesInput,
            use_when="需要查看图层内部要素的属性表或分页信息时调用。",
            provider="browser",
            domain=CapabilityDomain.SPATIAL_DATA,
        ),
        ToolSpec(
            name="get_feature_geometry",
            description="Read exact GeoJSON geometry and properties for one stable browser feature_ref.",
            input_model=GetFeatureGeometryInput,
            use_when="需要提取地图中具体要素的几何图形（GeoJSON）进行进一步空间分析时调用。",
            provider="browser",
            domain=CapabilityDomain.SPATIAL_DATA,
        ),
    )


def _spatial_compliance_tool_specs() -> tuple[ToolSpec, ...]:
    """Domain 3: Deterministic PostGIS spatial compliance analysis tools."""
    return (
        ToolSpec(
            name="query_spatial_relation",
            description="Ask PostGIS for an authoritative spatial predicate between two GeoJSON or spatial_regions operands.",
            input_model=QuerySpatialRelationInput,
            use_when="需要判断两个地理实体或图斑之间的空间拓扑关系（相交、包含、重叠等）时调用。",
            result_semantics="返回权威空间谓词计算结果（布尔值或详细关系）。",
            provider="postgis",
            domain=CapabilityDomain.SPATIAL_COMPLIANCE,
        ),
        ToolSpec(
            name="create_buffer",
            description=(
                "Ask PostGIS to create a meter-based geodesic buffer around a WGS84 center coordinate "
                "or linear/point GeoJSON geometry (Point/LineString via geometry_ref or same-category "
                "geometry_refs=[...]), optionally bound to a norm source_evidence_id. For Polygon "
                "prohibition zones (e.g. ecological_redline), use spatial_overlay directly instead."
            ),
            input_model=CreateBufferInput,
            use_when=(
                "需要围绕明确经纬度或线/点（highway/river/railway/pipeline 等）GeoJSON 几何按米生成安全退距/管控缓冲区时调用；"
                "合规场景应传入驱动距离的 source_evidence_id，同类别多条线要素可用 geometry_refs=[...] 合并。"
            ),
            avoid_when=(
                "面状禁建/保护区（如 ecological_redline 等 Polygon 要素）无需额外外扩退距时禁止调用 create_buffer，"
                "应直接使用 spatial_overlay(intersection/difference) 计算压占与净用地。"
            ),
            result_semantics="返回 PostGIS 生成的 GeoJSON 缓冲区、面积与外包框（含参数溯源信息），并写入 Evidence Ledger。",
            provider="postgis",
            domain=CapabilityDomain.SPATIAL_COMPLIANCE,
        ),
        ToolSpec(
            name="spatial_overlay",
            description="Ask PostGIS to compute intersection, union, or difference for two GeoJSON or spatial_regions operands.",
            input_model=SpatialOverlayInput,
            use_when="需要计算两个区域或要素的几何叠加（求交集、并集、差集）时调用。",
            result_semantics="返回叠加分析后的几何体与面积等统计属性。",
            provider="postgis",
            domain=CapabilityDomain.SPATIAL_COMPLIANCE,
        ),
    )


def _webgis_visualization_tool_specs() -> tuple[ToolSpec, ...]:
    """Domain 4: WebGIS map state, viewport, and layer rendering control tools."""
    return (
        ToolSpec(
            name="select_region",
            description="Resolve and select one administrative region in the active browser map, updating the canonical active_region state.",
            input_model=SelectRegionInput,
            use_when="用户明确要求切换当前行政区，或区域限定的标准清单/全部/数量问题需要建立查询范围，且当前 active_region 与目标区域不一致时调用。",
            avoid_when="仅需移动地图视角时使用 locate_map；当前 active_region 已是目标区域时不重复调用。",
            result_semantics="后端先确定性解析行政区，再由浏览器写入唯一 active_region 并返回包含新 map_context 的收据。",
            failure_semantics="行政区无法唯一解析时不得向浏览器发出副作用动作。",
            side_effect=True,
            provider="browser",
            domain=CapabilityDomain.WEBGIS_VISUALIZATION,
        ),
        ToolSpec(
            name="render_geojson_layer",
            description=(
                "Request the active browser GIS runtime to render one or more validated GeoJSON geometries "
                "as user vector layers. When rendering multiple compliance layers (e.g., buffer zone, "
                "conflict zone, net usable area), prefer passing layers=[...] in one single call so the "
                "browser renders them all in one interaction."
            ),
            input_model=RenderGeoJsonLayerInput,
            use_when=(
                "PostGIS 或 GeoSQL 已产生需要显示在地图上的 GeoJSON 几何结果时调用；"
                "当需要渲染多个合规图层（如管控缓冲区、压占冲突区、可用净用地）时，优先在单次调用中传入 layers=[...] 批量渲染。"
            ),
            result_semantics="浏览器创建用户矢量图层并返回稳定 layer_ref（批量渲染时返回 layers 与 layer_refs）及更新后的 map_context receipt。",
            side_effect=True,
            provider="browser",
            domain=CapabilityDomain.WEBGIS_VISUALIZATION,
        ),
        ToolSpec(
            name="set_layer_visibility",
            description="Request browser execution to change visibility of a stable layer_ref.",
            input_model=SetLayerVisibilityInput,
            use_when="需要显隐地图上的特定图层时调用。",
            side_effect=True,
            provider="browser",
            domain=CapabilityDomain.WEBGIS_VISUALIZATION,
        ),
        ToolSpec(
            name="set_vector_style",
            description="Request browser execution to update display style of a stable user vector layer_ref.",
            input_model=SetVectorStyleInput,
            use_when="需要修改矢量图层的描边、填充、半透明度或点半径等样式时调用。",
            side_effect=True,
            provider="browser",
            domain=CapabilityDomain.WEBGIS_VISUALIZATION,
        ),
        ToolSpec(
            name="fit_vector_layer",
            description="Request browser execution to fit the active map viewport to a stable user vector layer_ref.",
            input_model=FitVectorLayerInput,
            use_when="导入或选择图层后，需要将地图视角平滑缩放到该图层范围时调用。",
            side_effect=True,
            provider="browser",
            domain=CapabilityDomain.WEBGIS_VISUALIZATION,
        ),
        ToolSpec(
            name="locate_map",
            description="Request browser execution to move the active map viewport to a coordinate.",
            input_model=LocateMapInput,
            use_when="需要将地图定位到特定的经纬度坐标中心或缩放级别时调用。",
            side_effect=True,
            provider="browser",
            domain=CapabilityDomain.WEBGIS_VISUALIZATION,
        ),
    )


def build_default_tool_registry() -> ToolRegistry:
    """Build the canonical default tool registry grouped by the four capability domains."""
    return ToolRegistry(
        (
            *_knowledge_retrieval_tool_specs(),
            *_spatial_data_tool_specs(),
            *_spatial_compliance_tool_specs(),
            *_webgis_visualization_tool_specs(),
        )
    )


TOOL_DOMAIN_MAP: Mapping[str, CapabilityDomain] = {
    spec.name: spec.domain
    for spec in build_default_tool_registry().specs()
    if spec.domain is not None
}
