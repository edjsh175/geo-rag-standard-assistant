"""Comprehensive regression & hardening tests for:
1. SpatialService.resolve_region composite & shorthand disambiguation
2. ParameterGroundingGuard (MinerU LaTeX, HTML/Markdown tables, enumeration commas, river grades & dual-tier, railway qualifiers)
3. ToolRuntime (ecological redline POLYGON_PROHIBITION_NO_BUFFER, rigidity_tier single source of truth,
   GeoSQL limit>20 clamp & error_code, multi-ref half_width max_of_refs, EvidenceLedger coordinate de-noising)
4. Migration 20261215_spatial_control_features_grade_width.sql & GeoSQL schema_catalog allowlist
5. Knowledge base catalog merge (PG policy_chunks + MySQL), backend `q` search, and `std:` real clause detail
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any
from unittest.mock import patch

import pytest

from app.api import document_routes
from app.models.document_models import DocumentListResponse
from app.models.search_models import DocumentResult
from app.services.agent.evidence import EvidenceLedger
from app.services.agent.parameter_grounding import (
    extract_distance_constraints_m,
    preprocess_evidence_text,
    verify_distance_grounded_in_evidence,
)
from app.services.agent.tool_runtime import ToolCall, ToolRuntime
from app.services.document_asset_service import (
    DocumentAssetService,
    STANDARD_DETAIL_MAX_CONTENT_CHARS,
)
from app.services.geosql import (
    GeoFilter,
    GeoQueryCompiler,
    GeoQueryPlan,
    GeoQueryValidator,
)
from app.services.rag.contracts import (
    RetrievalCandidate,
    RetrievalDiagnostics,
    RetrievalProvenance,
    RetrievalResult,
)
from app.services.spatial_service import (
    RegionAmbiguityError,
    RegionNotFoundError,
    SpatialService,
)


# ---------------------------------------------------------------------------
# Helpers & Fixtures
# ---------------------------------------------------------------------------


def _sql_like_match(text_val: str, pattern: str, escape_char: str = "\\") -> bool:
    regex_parts = ["^"]
    i = 0
    while i < len(pattern):
        ch = pattern[i]
        if ch == escape_char and i + 1 < len(pattern):
            regex_parts.append(re.escape(pattern[i + 1]))
            i += 2
            continue
        if ch == "%":
            regex_parts.append(".*")
        elif ch == "_":
            regex_parts.append(".")
        else:
            regex_parts.append(re.escape(ch))
        i += 1
    regex_parts.append("$")
    return re.match("".join(regex_parts), text_val) is not None


class _FakeResult:
    def __init__(self, rows: list[dict[str, Any]] | None = None, scalar_val: Any = None):
        self._rows = list(rows or [])
        self._scalar = scalar_val

    def mappings(self) -> "_FakeResult":
        return self

    def all(self) -> list[dict[str, Any]]:
        return list(self._rows)

    def first(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None

    def one(self) -> dict[str, Any]:
        return self._rows[0]

    def scalar_one(self) -> Any:
        return self._scalar

    def scalar_one_or_none(self) -> Any:
        return self._scalar


class _FakeRegionSession:
    def __init__(self, regions: list[dict[str, str]]):
        self._regions = regions

    async def execute(self, sql: Any, params: dict[str, Any] | None = None) -> _FakeResult:
        sql_text = str(sql)
        params = params or {}
        if "WHERE adcode = :adcode" in sql_text:
            return _FakeResult([r for r in self._regions if r["adcode"] == params["adcode"]])
        if "WHERE region_name = :region_name" in sql_text:
            return _FakeResult([r for r in self._regions if r["region_name"] == params["region_name"]])
        if "WHERE region_name LIKE :prefix" in sql_text:
            return _FakeResult(
                [r for r in self._regions if _sql_like_match(r["region_name"], params["prefix"])]
            )
        return _FakeResult([])


def _fake_cm(session: Any):
    @asynccontextmanager
    async def _cm():
        yield session

    return _cm


class _DummyRetrievalPort:
    async def retrieve(self, query: Any) -> RetrievalResult:
        return RetrievalResult(
            candidates=(),
            embedding_available=True,
            diagnostics=RetrievalDiagnostics(
                attempted_channels=("vector",),
                succeeded_channels=("vector",),
                unavailable_channels=(),
            ),
        )


def _seed_evidence(ledger: EvidenceLedger, *, chunk_id: str, title: str, text: str, turn_id: str = "t1") -> str:
    doc = DocumentResult(
        id=chunk_id,
        title=title,
        content=text,
        similarity=0.95,
        file_type="md",
        file_size=512,
        upload_time="2026-12-15T00:00:00Z",
        metadata={"title": title},
    )
    admitted = ledger.add_candidates(
        turn_id=turn_id,
        candidates=[
            RetrievalCandidate(
                chunk_id=chunk_id,
                document_id=f"doc-{chunk_id}",
                text=text,
                title=title,
                score=0.95,
                metadata={"title": title},
                provenance=RetrievalProvenance(source="kb", match_type="hybrid"),
                source_result=doc,
            )
        ],
    )
    return admitted[0].evidence_id


LINE_A = {"type": "LineString", "coordinates": [[103.94, 30.55], [103.95, 30.56]]}
LINE_B = {"type": "LineString", "coordinates": [[103.941, 30.55], [103.951, 30.56]]}
POLY_SITE = {
    "type": "Polygon",
    "coordinates": [
        [[103.94, 30.55], [103.95, 30.55], [103.95, 30.56], [103.94, 30.56], [103.94, 30.55]]
    ],
}
POLY_ECO = {
    "type": "Polygon",
    "coordinates": [
        [[103.942, 30.552], [103.948, 30.552], [103.948, 30.558], [103.942, 30.558], [103.942, 30.552]]
    ],
}
POLY_BUF = {
    "type": "Polygon",
    "coordinates": [
        [[103.939, 30.549], [103.951, 30.549], [103.951, 30.561], [103.939, 30.561], [103.939, 30.549]]
    ],
}


# ---------------------------------------------------------------------------
# 1. SpatialService.resolve_region composite real-DB compatibility & ambiguity
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_resolve_region_composite_stored_name_shorthand_and_ambiguity() -> None:
    regions = [
        {"adcode": "510000", "region_name": "四川省"},
        {"adcode": "510100", "region_name": "成都市"},
        {"adcode": "510116", "region_name": "成都市双流区"},
        {"adcode": "110000", "region_name": "北京市"},
        {"adcode": "110112", "region_name": "北京市通州区"},
        {"adcode": "320000", "region_name": "江苏省"},
        {"adcode": "320600", "region_name": "南通市"},
        {"adcode": "320612", "region_name": "南通市通州区"},
        {"adcode": "440000", "region_name": "广东省"},
    ]
    service = SpatialService()
    with patch(
        "app.services.spatial_service.db_manager.get_postgres_session",
        _fake_cm(_FakeRegionSession(regions)),
    ):
        expected = {"adcode": "510116", "region_name": "成都市双流区"}
        for query in (
            "成都市双流区",
            "四川省成都市双流区",
            "双流区",
            "双流",
            "四川成都双流",
            "成都双流",
            "四川成都市双流区",
            "四川省成都双流区",
            "四川省双流区",
        ):
            assert await service.resolve_region(region_name=query) == expected, f"failed on {query!r}"

        # Disambiguate duplicated leaf names across provinces/cities
        assert await service.resolve_region(region_name="北京市通州区") == {
            "adcode": "110112",
            "region_name": "北京市通州区",
        }
        assert await service.resolve_region(region_name="江苏省南通市通州区") == {
            "adcode": "320612",
            "region_name": "南通市通州区",
        }
        assert await service.resolve_region(region_name="江苏南通通州") == {
            "adcode": "320612",
            "region_name": "南通市通州区",
        }

        # Ambiguous leaf name matching multiple adcodes MUST raise RegionAmbiguityError
        with pytest.raises(RegionAmbiguityError) as exc_info:
            await service.resolve_region(region_name="通州区")
        assert {c["adcode"] for c in exc_info.value.candidates} == {"110112", "320612"}

        # Adversarial mismatched parent, non-boundary substring, and LIKE wildcard injection
        for bad in (
            "广东省双流区",
            "广东成都双流",
            "不存在省双流区",
            "成都市双流区不存在镇",
            "都市",
            "流区",
            "%",
            "%双流%",
            "四_省",
        ):
            with pytest.raises(RegionNotFoundError, match="does not exist"):
                await service.resolve_region(region_name=bad)


@pytest.mark.asyncio
async def test_spatial_service_not_implemented_guardrails_remain_intact() -> None:
    from app.models.spatial_models import GeocodeRequest, ReverseGeocodeRequest, SpatialQuery

    service = SpatialService()
    with pytest.raises(NotImplementedError):
        await service.geocode(GeocodeRequest(address="成都市双流区"))
    with pytest.raises(NotImplementedError):
        await service.reverse_geocode(ReverseGeocodeRequest(lon=103.94, lat=30.55))
    with pytest.raises(NotImplementedError):
        await service.spatial_query(SpatialQuery(geometry={"type": "Point", "coordinates": [103.94, 30.55]}))
    with pytest.raises(NotImplementedError):
        await service.spatial_analysis(POLY_SITE, POLY_ECO)


# ---------------------------------------------------------------------------
# 2. ParameterGroundingGuard hardening (LaTeX, HTML/MD tables, 、, river grades, rail qualifiers)
# ---------------------------------------------------------------------------


def test_parameter_grounding_folds_mineru_latex_and_excludes_non_length_units() -> None:
    latex_text = (
        "架空线路保护范围四周 $2 \\mathrm { m } \\sim 5 \\mathrm { m }$ ，"
        "监测设施外延 $1 0 \\mathrm { m } { \\sim } 2 0 \\mathrm { m }$ ，"
        "单边控制 $2 0 0 \\mathrm { m }$ ，"
        "高压线电压 $1 \\sim 1 0 \\mathrm { k V }$ ，"
        "占地面积 $5 0 0 \\mathrm { m } ^ { 2 }$ 。"
    )
    preprocessed = preprocess_evidence_text(latex_text)
    assert "200m" in preprocessed
    assert "10m~20m" in preprocessed
    assert "2m~5m" in preprocessed
    assert "1~10kV" in preprocessed
    assert "500m²" in preprocessed

    constraints = extract_distance_constraints_m(latex_text)
    tuples = [(c["kind"], c["min_m"], c["max_m"]) for c in constraints]
    assert ("range", 2.0, 5.0) in tuples
    assert ("range", 10.0, 20.0) in tuples
    assert ("single", 200.0, 200.0) in tuples
    # Must NOT treat 1~10kV or 500m² as meter distances
    assert ("range", 1.0, 10.0) not in tuples
    assert ("single", 500.0, 500.0) not in tuples


def test_parameter_grounding_html_and_markdown_tables_db62_446_and_kv_exclusion() -> None:
    db62_table1 = (
        "表1护堤地宽度 ${ \\mathit { l } } _ { \\mathrm { a 2 } }$\n"
        "<table><tr><td rowspan=1 colspan=1>工程级别</td><td rowspan=1 colspan=1>1</td>"
        "<td rowspan=1 colspan=1>2，3</td><td rowspan=1 colspan=1>4，5</td></tr>"
        "<tr><td rowspan=1 colspan=1>护堤地宽度/m</td><td rowspan=1 colspan=1>30~20</td>"
        "<td rowspan=1 colspan=1>20~10</td><td rowspan=1 colspan=1>10~5</td></tr></table>"
    )
    db62_table2 = (
        "表2堤防工程保护范围 $l _ { \\mathrm { b } }$\n"
        "<table><tr><td rowspan=1 colspan=1>工程级别</td><td rowspan=1 colspan=1>1</td>"
        "<td rowspan=1 colspan=1>2,3</td><td rowspan=1 colspan=1>4，5</td></tr>"
        "<tr><td rowspan=1 colspan=1>平原区/m</td><td rowspan=1 colspan=1>300~200</td>"
        "<td rowspan=1 colspan=1>200~100</td><td rowspan=1 colspan=1>100~30</td></tr>"
        "<tr><td rowspan=1 colspan=1>山丘区/m</td><td rowspan=1 colspan=1>50~30</td>"
        "<td rowspan=1 colspan=1>30~15</td><td rowspan=1 colspan=1>15~5</td></tr></table>"
    )

    c1 = [(c["kind"], c["min_m"], c["max_m"]) for c in extract_distance_constraints_m(db62_table1)]
    assert ("range", 20.0, 30.0) in c1
    assert ("range", 10.0, 20.0) in c1
    assert ("range", 5.0, 10.0) in c1

    assert verify_distance_grounded_in_evidence(
        distance_m=25.0,
        evidence_text=db62_table1,
        target_subject="river",
        feature_grade="river_grade1",
    )[0] is True
    assert verify_distance_grounded_in_evidence(
        distance_m=25.0,
        evidence_text=db62_table1,
        target_subject="river",
        feature_grade="river_county",
    )[0] is False

    assert verify_distance_grounded_in_evidence(
        distance_m=250.0,
        evidence_text=db62_table2,
        target_subject="river",
        feature_grade="river_grade1",
        context_qualifier="平原区",
    )[0] is True
    assert verify_distance_grounded_in_evidence(
        distance_m=250.0,
        evidence_text=db62_table2,
        target_subject="river",
        feature_grade="river_grade1",
        context_qualifier="山丘区",
    )[0] is False

    # Voltage / area / degree columns must NEVER be misread as meters
    md_power_table = (
        "架空电力线保护区标准\n"
        "| 电压等级/kV | 边导线外延距离(m) | 占地面积/㎡ | 倾角(°) |\n"
        "| --- | --- | --- | --- |\n"
        "| 1~10 | 5 | 500 | 45 |\n"
        "| 35~110 | 10 | 800 | 60 |\n"
    )
    power_constraints = extract_distance_constraints_m(md_power_table)
    power_vals = [(c["kind"], c["min_m"], c["max_m"]) for c in power_constraints]
    assert power_vals == [("single", 5.0, 5.0), ("single", 10.0, 10.0)]
    assert verify_distance_grounded_in_evidence(distance_m=7.0, evidence_text=md_power_table)[0] is False
    assert verify_distance_grounded_in_evidence(distance_m=500.0, evidence_text=md_power_table)[0] is False
    assert verify_distance_grounded_in_evidence(distance_m=45.0, evidence_text=md_power_table)[0] is False
    assert verify_distance_grounded_in_evidence(distance_m=10.0, evidence_text=md_power_table, target_subject="power_line")[0] is True

    # Row labels containing inline kV must NOT prevent the meter column from inheriting `m`
    md_power_inline_kv = (
        "| 电压等级 | 边导线外延距离（米） |\n"
        "| --- | --- |\n"
        "| 1~10 kV | 5 |\n"
        "| 35~110 kV | 10 |\n"
    )
    inline_vals = [(c["min_m"], c["max_m"]) for c in extract_distance_constraints_m(md_power_inline_kv)]
    assert inline_vals == [(5.0, 5.0), (10.0, 10.0)]


def test_parameter_grounding_enumeration_comma_blocks_hsr_using_ordinary_rail() -> None:
    text = "（一）城市市区：高速铁路10米、其他铁路8米；（二）城市郊区：高速铁路12米、其他铁路10米。"

    assert verify_distance_grounded_in_evidence(
        distance_m=10.0,
        evidence_text=text,
        target_subject="高速铁路",
        context_qualifier="城市市区",
    )[0] is True
    # HSR MUST reject ordinary railway 8m even when separated by `、`
    ok_hsr_8, details_hsr_8 = verify_distance_grounded_in_evidence(
        distance_m=8.0,
        evidence_text=text,
        target_subject="高速铁路",
    )
    assert ok_hsr_8 is False
    assert details_hsr_8["mismatch_type"] == "subject_clause_mismatch"

    # Location qualifier scoping: 12m is suburb, MUST fail under urban_core
    ok_hsr_12_urban, details_urban = verify_distance_grounded_in_evidence(
        distance_m=12.0,
        evidence_text=text,
        target_subject="高速铁路",
        context_qualifier="城市市区",
    )
    assert ok_hsr_12_urban is False
    assert details_urban["mismatch_type"] == "qualifier_clause_mismatch"

    # Ordinary railway accepts 8m under 城市市区 and rejects 10m under 城市市区
    assert verify_distance_grounded_in_evidence(
        distance_m=8.0,
        evidence_text=text,
        target_subject="railway",
        context_qualifier="城市市区",
    )[0] is True
    assert verify_distance_grounded_in_evidence(
        distance_m=10.0,
        evidence_text=text,
        target_subject="railway",
        context_qualifier="城市市区",
    )[0] is False


def test_parameter_grounding_river_grading_and_dual_tier_setback() -> None:
    art12 = (
        "### 第十二条（河道管理范围与护堤地宽度）\n"
        "- （一）**岷江干流（含金马河）、沱江干流**：为堤防外坡脚以外 **30米**（`30 m`）；\n"
        "- （二）**湔江、北河、锦江**：为堤防外坡脚以外 **20米**（`20 m`）；\n"
        "- （三）**区（市）县管理河道**（如双流区境内江安河、白河、杨柳河等）：为堤防外坡脚以外 **10米**（`10 m`）。"
    )
    art13 = (
        "### 第十三条（河道堤防安全保护区范围）\n"
        "- （一）**岷江干流（含金马河）、沱江干流**：为护堤地以外 **100米**（`100 m`）；\n"
        "- （二）**湔江、北河、锦江**：为护堤地以外 **50米**（`50 m`）；\n"
        "- （三）**区（市）县管理河道**：为护堤地以外 **20米**（`20 m`）。"
    )
    combined = f"{art12}\n\n{art13}"

    # Article 12 only: county river allows 10m and MUST reject Minjiang 30m and municipal 20m
    assert verify_distance_grounded_in_evidence(
        distance_m=10.0, evidence_text=art12, target_subject="river", feature_grade="river_county"
    )[0] is True
    ok_30_art12, d_30 = verify_distance_grounded_in_evidence(
        distance_m=30.0, evidence_text=art12, target_subject="river", feature_grade="river_county"
    )
    assert ok_30_art12 is False
    assert d_30["mismatch_type"] == "grade_clause_mismatch"
    assert verify_distance_grounded_in_evidence(
        distance_m=20.0, evidence_text=art12, target_subject="river", feature_grade="river_county"
    )[0] is False
    assert verify_distance_grounded_in_evidence(
        distance_m=30.0, evidence_text=art12, target_subject="river", feature_grade="岷江干流"
    )[0] is True

    # Article 13 only: county river allows 20m, rejects 30m (no levee 10m clause in this evidence!)
    assert verify_distance_grounded_in_evidence(
        distance_m=20.0, evidence_text=art13, target_subject="river", feature_grade="river_county"
    )[0] is True
    assert verify_distance_grounded_in_evidence(
        distance_m=30.0, evidence_text=art13, target_subject="river", feature_grade="river_county"
    )[0] is False

    # Combined Art12 + Art13: county river allows 10m, 20m, AND dual-tier composite 30m (10+20)
    assert verify_distance_grounded_in_evidence(
        distance_m=10.0, evidence_text=combined, target_subject="river", feature_grade="river_county"
    )[0] is True
    assert verify_distance_grounded_in_evidence(
        distance_m=20.0, evidence_text=combined, target_subject="river", feature_grade="river_county"
    )[0] is True
    ok_30_dual, d_dual = verify_distance_grounded_in_evidence(
        distance_m=30.0, evidence_text=combined, target_subject="river", feature_grade="river_county"
    )
    assert ok_30_dual is True
    assert d_dual["reason"] == "matched_dual_tier_river_setback"
    assert d_dual["matched_constraint"]["kind"] == "composite"
    # Explicitly scoped to 护堤地 ONLY must still reject 30m!
    assert verify_distance_grounded_in_evidence(
        distance_m=30.0,
        evidence_text=combined,
        target_subject="river",
        feature_grade="river_county",
        context_qualifier="护堤地",
    )[0] is False
    # Municipal 50m or Minjiang 100m still rejected for county river
    assert verify_distance_grounded_in_evidence(
        distance_m=50.0, evidence_text=combined, target_subject="river", feature_grade="river_county"
    )[0] is False
    assert verify_distance_grounded_in_evidence(
        distance_m=100.0, evidence_text=combined, target_subject="river", feature_grade="river_county"
    )[0] is False


# ---------------------------------------------------------------------------
# 3. ToolRuntime hardening: POLYGON_PROHIBITION_NO_BUFFER, rigidity_tier,
#    GeoSQL clamp & error_code, multi-ref half_width_m, EvidenceLedger de-noising
# ---------------------------------------------------------------------------


class _RecordingSpatialService:
    def __init__(self) -> None:
        self.buffer_calls: list[dict[str, Any]] = []
        self.overlay_calls: list[dict[str, Any]] = []

    async def create_buffer(
        self,
        center: list[float] | None = None,
        distance: float | None = None,
        *,
        geometry: dict[str, Any] | None = None,
        geometries: list[dict[str, Any]] | None = None,
        distance_m: float | None = None,
        half_width_m: float = 0.0,
        boundary_basis: str | None = None,
    ) -> dict[str, Any]:
        self.buffer_calls.append(
            {
                "geometry": geometry,
                "geometries": geometries,
                "distance_m": distance_m,
                "half_width_m": half_width_m,
                "boundary_basis": boundary_basis,
            }
        )
        dist = float(distance_m if distance_m is not None else (distance or 0.0))
        return {
            "operation": "buffer",
            "geometry": POLY_BUF,
            "distance_m": dist,
            "half_width_m": half_width_m,
            "effective_distance_m": dist + half_width_m,
            "boundary_basis": boundary_basis or "input_geometry_boundary",
            "area_m2": 50000.0,
            "bbox": [103.939, 30.549, 103.951, 30.561],
        }

    async def overlay(self, *, left: dict[str, Any], right: dict[str, Any], operation: str) -> dict[str, Any]:
        self.overlay_calls.append({"left": left, "right": right, "operation": operation})
        return {
            "operation": operation,
            "geometry_type": "ST_Polygon",
            "area_m2": 1500.0,
            "left_area_m2": 10000.0,
            "overlap_area_m2": 1500.0,
            "overlap_ratio_pct": 15.0,
            "net_usable_area_m2": 8500.0,
            "is_overlapping": True,
            "bbox": [103.942, 30.552, 103.948, 30.558],
            "point_count": 5,
            "is_simplified": False,
            "geometry_truncated": False,
            "geometry": POLY_ECO,
        }


class _CapturingGeoSQLExecutor:
    def __init__(self, rows: list[dict[str, Any]] | None = None, exc: Exception | None = None) -> None:
        self._rows = rows or []
        self._exc = exc
        self.compiled_queries: list[Any] = []

    async def execute(self, compiled: Any) -> list[dict[str, Any]]:
        self.compiled_queries.append(compiled)
        if self._exc is not None:
            raise self._exc
        return list(self._rows)


@pytest.mark.asyncio
async def test_tool_runtime_blocks_polygon_prohibition_buffer_and_sets_rigidity_tier() -> None:
    ledger = EvidenceLedger(session_id="sess-hard-veto")
    spatial = _RecordingSpatialService()
    executor = _CapturingGeoSQLExecutor(
        rows=[
            {
                "feature_code": "DEMO-ECO-SL-01",
                "category": "ecological_redline",
                "name": "双流区生态保护红线样区01",
                "geometry": POLY_ECO,
            }
        ]
    )
    runtime = ToolRuntime(
        retrieval_port=_DummyRetrievalPort(),
        evidence_ledger=ledger,
        spatial_service=spatial,
        geosql_executor=executor,
        require_buffer_evidence=True,
    )

    geo_obs = await runtime.execute(
        turn_id="t1",
        call=ToolCall(
            tool_call_id="geo-eco",
            name="query_geospatial_data",
            arguments={
                "operation": "select",
                "target_table": "spatial_control_features",
                "select_fields": ["feature_code", "category", "name", "geometry"],
                "limit": 5,
            },
        ),
    )
    assert geo_obs.status == "ok"
    eco_ref = geo_obs.payload["result"]["geometry_ref"]

    # 1. Attempting create_buffer on ecological_redline polygon MUST fail closed
    buf_obs = await runtime.execute(
        turn_id="t1",
        call=ToolCall(
            tool_call_id="buf-eco-blocked",
            name="create_buffer",
            arguments={
                "geometry_ref": eco_ref,
                "distance_m": 30.0,
                "constraint_subject": "highway",  # adversarial override attempt
            },
        ),
    )
    assert buf_obs.status == "failed"
    assert buf_obs.payload["error_code"] == "POLYGON_PROHIBITION_NO_BUFFER"
    assert buf_obs.payload["recommended_tool"] == "spatial_overlay"
    assert spatial.buffer_calls == []
    guard_ev = ledger.get(buf_obs.payload["evidence_id"])
    assert guard_ev is not None
    assert "POLYGON_PROHIBITION_NO_BUFFER" in guard_ev.text

    # Inline permanent_farmland polygon must also be blocked
    farm_obs = await runtime.execute(
        turn_id="t1",
        call=ToolCall(
            tool_call_id="buf-farm-blocked",
            name="create_buffer",
            arguments={
                "geometry": POLY_ECO,
                "distance_m": 20.0,
                "constraint_subject": "永久基本农田",
            },
        ),
    )
    assert farm_obs.status == "failed"
    assert farm_obs.payload["error_code"] == "POLYGON_PROHIBITION_NO_BUFFER"

    # 2. Direct spatial_overlay on ecological_redline propagates rigidity_tier="HARD_VETO"
    ov_eco = await runtime.execute(
        turn_id="t1",
        call=ToolCall(
            tool_call_id="ov-eco",
            name="spatial_overlay",
            arguments={
                "left": {"geometry": POLY_SITE},
                "right": {"geometry_ref": eco_ref},
                "operation": "intersection",
            },
        ),
    )
    assert ov_eco.status == "ok"
    ov_res = ov_eco.payload["result"]
    assert ov_res["rigidity_tier"] == "HARD_VETO"
    assert ov_res["constraint_label"] == "双流区生态保护红线样区01"
    assert ov_res["overlap_area_m2"] == 1500.0
    assert ov_res["overlap_ratio_pct"] == 15.0
    assert ov_res["net_usable_area_m2"] == 8500.0
    # Raw geometry preserved for frontend rendering
    assert ov_res["geometry"] == POLY_ECO
    # GeometryRefStore metadata carries single source of truth
    stored_meta = runtime.geometry_store.get_metadata(ov_res["geometry_ref"])
    assert stored_meta["rigidity_tier"] == "HARD_VETO"
    assert stored_meta["overlap_area_m2"] == 1500.0
    # EvidenceLedger observation carries rigidity_tier & metrics WITHOUT raw coordinates
    ov_ev = ledger.get(ov_eco.payload["evidence_id"])
    assert ov_ev is not None
    ov_ev_data = json.loads(ov_ev.text)
    assert ov_ev_data["rigidity_tier"] == "HARD_VETO"
    assert ov_ev_data["overlap_ratio_pct"] == 15.0
    assert ov_ev_data["geometry_ref"] == ov_res["geometry_ref"]
    assert '"coordinates"' not in ov_ev.text
    assert ov_ev_data["geometry_summary"]["coordinates_omitted"] is True

    # 3. Buffer overlay yields DEDUCTIBLE_SETBACK; region overlay yields ADVISORY
    buf_ref = runtime.geometry_store.put(
        POLY_BUF,
        label="expressway 30m 管控带",
        metadata={"category": "buffer_zone", "name": "expressway 30m 管控带", "rigidity_tier": "DEDUCTIBLE_SETBACK"},
    )
    ov_buf = await runtime.execute(
        turn_id="t1",
        call=ToolCall(
            tool_call_id="ov-buf",
            name="spatial_overlay",
            arguments={
                "left": {"geometry": POLY_SITE},
                "right": {"geometry_ref": buf_ref},
                "operation": "intersection",
            },
        ),
    )
    assert ov_buf.status == "ok"
    assert ov_buf.payload["result"]["rigidity_tier"] == "DEDUCTIBLE_SETBACK"

    ov_region = await runtime.execute(
        turn_id="t1",
        call=ToolCall(
            tool_call_id="ov-region",
            name="spatial_overlay",
            arguments={
                "left": {"geometry": POLY_SITE},
                "right": {"region": {"region_name": "成都市双流区"}},
                "operation": "intersection",
            },
        ),
    )
    assert ov_region.status == "ok"
    assert ov_region.payload["result"]["rigidity_tier"] == "ADVISORY"


@pytest.mark.asyncio
async def test_tool_runtime_geosql_limit_clamp_error_codes_half_width_and_ledger_denoise() -> None:
    ledger = EvidenceLedger(session_id="sess-geosql-hardening")
    ev_hw = _seed_evidence(
        ledger,
        chunk_id="hw-art11",
        title="公路安全保护条例第十一条",
        text="属于高速公路的，公路建筑控制区的范围从公路用地外缘起向外的距离标准不少于30米。",
    )
    ev_river = _seed_evidence(
        ledger,
        chunk_id="rv-art12",
        title="成都市河道管理条例实施办法第十二条",
        text="（一）岷江干流：护堤地30米；（三）区（市）县管理河道：护堤地10米。",
    )
    spatial = _RecordingSpatialService()
    executor = _CapturingGeoSQLExecutor(
        rows=[
            {
                "feature_code": "HW-1",
                "category": "highway",
                "road_class": "expressway",
                "half_width_m": 12.0,
                "name": "京昆高速北幅",
                "geometry": LINE_A,
            },
            {
                "feature_code": "HW-2",
                "category": "highway",
                "road_class": "expressway",
                "half_width_m": 16.5,
                "name": "京昆高速南幅",
                "geometry": LINE_B,
            },
        ]
    )
    runtime = ToolRuntime(
        retrieval_port=_DummyRetrievalPort(),
        evidence_ledger=ledger,
        spatial_service=spatial,
        geosql_executor=executor,
        require_buffer_evidence=True,
    )

    # Direct GeoQueryValidator still enforces strict limit<=20 when geometry is selected
    oversized_plan = GeoQueryPlan(
        operation="select",
        target_table="spatial_control_features",
        select_fields=["feature_code", "category", "road_class", "feature_grade", "half_width_m", "geometry"],
        limit=50,
    )
    with pytest.raises(ValueError, match="limited to 20 rows"):
        GeoQueryValidator().validate(oversized_plan)

    # ToolRuntime clamps limit=50 -> 20 cleanly and marks limit_clamped=20
    geo_obs = await runtime.execute(
        turn_id="t1",
        call=ToolCall(
            tool_call_id="geo-clamp",
            name="query_geospatial_data",
            arguments={
                "operation": "select",
                "target_table": "spatial_control_features",
                "select_fields": [
                    "feature_code",
                    "category",
                    "road_class",
                    "feature_grade",
                    "half_width_m",
                    "name",
                    "geometry",
                ],
                "limit": 50,
            },
        ),
    )
    assert geo_obs.status == "ok"
    res = geo_obs.payload["result"]
    assert res["limit_clamped"] == 20
    assert executor.compiled_queries[-1].params["_limit"] == 20
    # Full geojson still preserved on ToolObservation for browser rendering
    assert res["geojson"]["type"] == "GeometryCollection"
    assert len(res["geojson"]["geometries"]) == 2
    # EvidenceLedger stripped raw coordinate arrays while preserving geometry_refs & rows
    geo_ev = ledger.get(geo_obs.payload["evidence_id"])
    assert geo_ev is not None
    assert '"coordinates"' not in geo_ev.text
    geo_ev_json = json.loads(geo_ev.text)
    assert geo_ev_json["limit_clamped"] == 20
    assert geo_ev_json["geometry_refs"] == res["geometry_refs"]
    assert geo_ev_json["geojson_summary"]["coordinates_omitted"] is True

    # Multi-ref half_width_m uses conservative max_of_refs (max(12.0, 16.5) = 16.5)
    bad_hw = await runtime.execute(
        turn_id="t1",
        call=ToolCall(
            tool_call_id="buf-hw-bad",
            name="create_buffer",
            arguments={
                "geometry_refs": res["geometry_refs"],
                "distance_m": 30.0,
                "half_width_m": 12.0,
                "boundary_basis": "centerline_with_half_width",
                "source_evidence_id": ev_hw,
            },
        ),
    )
    assert bad_hw.status == "failed"
    assert bad_hw.payload["error_code"] == "HALF_WIDTH_NOT_GROUNDED"
    assert bad_hw.payload["authoritative_half_width_m"] == 16.5
    assert bad_hw.payload["half_width_strategy"] == "max_of_refs"

    ok_hw = await runtime.execute(
        turn_id="t1",
        call=ToolCall(
            tool_call_id="buf-hw-ok",
            name="create_buffer",
            arguments={
                "geometry_refs": res["geometry_refs"],
                "distance_m": 30.0,
                "half_width_m": 16.5,
                "boundary_basis": "centerline_with_half_width",
                "source_evidence_id": ev_hw,
            },
        ),
    )
    assert ok_hw.status == "ok"
    assert ok_hw.payload["result"]["half_width_strategy"] == "max_of_refs"
    assert ok_hw.payload["result"]["geometry"] == POLY_BUF
    buf_ev = ledger.get(ok_hw.payload["evidence_id"])
    assert buf_ev is not None
    assert '"coordinates"' not in buf_ev.text
    assert json.loads(buf_ev.text)["geometry_summary"]["coordinates_omitted"] is True
    buf_ev_json = json.loads(buf_ev.text)
    assert buf_ev_json["half_width_strategy"] == "max_of_refs"
    assert buf_ev_json["boundary_basis"] == "centerline_with_half_width"
    assert buf_ev_json["source_evidence_id"] == ev_hw

    # River feature_grade cached in GeometryRefStore enforces grade-level grounding in create_buffer
    rv_ref = runtime.geometry_store.put(
        LINE_A,
        label="river:ms",
        metadata={"category": "river", "feature_grade": "river_county", "name": "牧山干渠"},
    )
    bad_rv = await runtime.execute(
        turn_id="t1",
        call=ToolCall(
            tool_call_id="buf-rv-30",
            name="create_buffer",
            arguments={
                "geometry_ref": rv_ref,
                "distance_m": 30.0,
                "source_evidence_id": ev_river,
            },
        ),
    )
    assert bad_rv.status == "failed"
    assert bad_rv.payload["error_code"] == "PARAMETER_SUBJECT_MISMATCH"
    assert bad_rv.payload["feature_grade"] == "river_county"

    ok_rv = await runtime.execute(
        turn_id="t1",
        call=ToolCall(
            tool_call_id="buf-rv-10",
            name="create_buffer",
            arguments={
                "geometry_ref": rv_ref,
                "distance_m": 10.0,
                "source_evidence_id": ev_river,
            },
        ),
    )
    assert ok_rv.status == "ok"

    # GeoSQL structured error codes for validation vs execution failures
    bad_val_obs = await runtime.execute(
        turn_id="t1",
        call=ToolCall(
            tool_call_id="geo-bad-col",
            name="query_geospatial_data",
            arguments={
                "operation": "select",
                "target_table": "spatial_control_features",
                "select_fields": ["nonexistent_column"],
                "limit": 5,
            },
        ),
    )
    assert bad_val_obs.status == "failed"
    assert bad_val_obs.payload["error_code"] == "GEOSQL_VALIDATION_ERROR"

    failing_runtime = ToolRuntime(
        retrieval_port=_DummyRetrievalPort(),
        evidence_ledger=ledger,
        geosql_executor=_CapturingGeoSQLExecutor(exc=RuntimeError("db connection lost")),
    )
    bad_exec_obs = await failing_runtime.execute(
        turn_id="t1",
        call=ToolCall(
            tool_call_id="geo-exec-err",
            name="query_geospatial_data",
            arguments={
                "operation": "select",
                "target_table": "spatial_control_features",
                "select_fields": ["feature_code"],
                "limit": 5,
            },
        ),
    )
    assert bad_exec_obs.status == "failed"
    assert bad_exec_obs.payload["error_code"] == "GEOSQL_EXECUTION_ERROR"


# ---------------------------------------------------------------------------
# 4. Migration SQL & GeoSQL schema_catalog allowlist
# ---------------------------------------------------------------------------


def test_migration_and_geosql_allowlist_for_feature_grade_and_half_width() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    migration = (
        repo_root
        / "Backend"
        / "migrations"
        / "20261215_spatial_control_features_grade_width.sql"
    )
    assert migration.exists()
    sql = migration.read_text(encoding="utf-8")
    assert "ALTER TABLE spatial_control_features" in sql
    assert "ADD COLUMN IF NOT EXISTS feature_grade VARCHAR(64)" in sql
    assert "ADD COLUMN IF NOT EXISTS half_width_m DOUBLE PRECISION" in sql

    compiled = GeoQueryCompiler().compile(
        GeoQueryPlan(
            operation="select",
            target_table="spatial_control_features",
            select_fields=["feature_code", "feature_grade", "half_width_m"],
            filters=[
                GeoFilter(field="feature_grade", operator="eq", value="river_county"),
                GeoFilter(field="half_width_m", operator="gte", value=10.0),
            ],
            limit=10,
        )
    )
    assert "feature_grade" in compiled.sql
    assert "half_width_m" in compiled.sql
    assert compiled.params["f_0"] == "river_county"
    assert compiled.params["f_1"] == 10.0


# ---------------------------------------------------------------------------
# 5. Document routes catalog merge, `q` search, and `std:` real clause detail
# ---------------------------------------------------------------------------


class _FakeDocumentRepository:
    def __init__(self, uploaded: list[dict[str, Any]] | None = None) -> None:
        self._uploaded = list(uploaded or [])

    async def list_documents(
        self,
        *,
        page: int,
        page_size: int,
        file_type: str | None = None,
    ) -> dict[str, Any]:
        items = list(self._uploaded)
        if file_type:
            ft = file_type.lower().lstrip(".")
            items = [d for d in items if str(d.get("file_type", "")).lower() == ft]
        offset = (page - 1) * page_size
        return {
            "total": len(items),
            "documents": items[offset : offset + page_size],
        }


@pytest.mark.asyncio
async def test_document_list_merges_policy_chunks_with_mysql_and_supports_q_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core.database import db_manager

    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    uploaded_docs = [
        {
            "id": "11111111-1111-1111-1111-111111111111",
            "title": "双流区拟建仓储选址方案",
            "filename": "shuangliu_site_plan.pdf",
            "file_type": "pdf",
            "file_size": 2048,
            "mime_type": "application/pdf",
            "sha256": "abc",
            "index_status": "indexed",
            "last_error": None,
            "metadata": {"category": "项目方案", "application_scope": "成都市双流区"},
            "chunk_count": 5,
            "created_at": now,
            "updated_at": now,
            "download_url": "/api/documents/11111111-1111-1111-1111-111111111111/download",
        }
    ]
    mysql_rows = [
        {
            "standard_id": 101,
            "standard_code": "DB62/T 446-2019",
            "chinese_name": "河湖及水利工程土地划界标准",
            "document_type": "地方标准",
            "standard_status": "现行",
            "release_unit": "甘肃省市场监管局",
            "application_scope": "甘肃省河湖划界",
            "minio_object_name": None,
            "asset_status": None,
            "file_size_bytes": 102400,
            "mime_type": "application/pdf",
            "asset_imported_at": now,
        }
    ]
    pg_agg_rows = [
        {
            "standard_code": "DB62_T 446-2019",
            "chunk_count": 79,
            "chinese_name": "河湖及水利工程土地划界标准",
            "document_name": "DB62_T 446-2019 河湖及水利工程土地划界标准.zip",
            "category": "地方标准",
            "application_scope": "甘肃省河湖及水利工程",
            "standard_status": "现行",
            "release_unit": "甘肃省",
        },
        {
            "standard_code": "GWY-593",
            "chunk_count": 4,
            "chinese_name": "公路安全保护条例",
            "document_name": "公路安全保护条例（国务院令第593号）",
            "category": "行政法规",
            "application_scope": "中华人民共和国全国",
            "standard_status": "现行",
            "release_unit": "国务院",
        },
        {
            "standard_code": "DB5101-RIVER-2016",
            "chunk_count": 3,
            "chinese_name": "成都市《中华人民共和国河道管理条例》实施办法",
            "document_name": "成都市《中华人民共和国河道管理条例》实施办法",
            "category": "地方规章",
            "application_scope": "四川省成都市",
            "standard_status": "现行",
            "release_unit": "成都市人民政府",
        },
        {
            "standard_code": "ZRB-2022-142",
            "chunk_count": 2,
            "chinese_name": "关于加强生态保护红线管理的通知",
            "document_name": "自然资发〔2022〕142号 生态保护红线管理通知",
            "category": "部委规范性文件",
            "application_scope": "全国生态保护红线",
            "standard_status": "现行",
            "release_unit": "自然资源部",
        },
    ]

    class _FakeMySQLSession:
        async def execute(self, sql: Any, params: dict[str, Any] | None = None) -> _FakeResult:
            return _FakeResult(mysql_rows)

    class _FakePGSession:
        async def execute(self, sql: Any, params: dict[str, Any] | None = None) -> _FakeResult:
            return _FakeResult(pg_agg_rows)

    asset_service = DocumentAssetService()

    async def _fake_cols(refresh: bool = False) -> set[str]:
        return set(mysql_rows[0].keys())

    monkeypatch.setattr(asset_service, "get_metadata_columns", _fake_cols)
    monkeypatch.setattr(db_manager, "mysql_sessionmaker", object())
    monkeypatch.setattr(db_manager, "postgres_sessionmaker", object())
    monkeypatch.setattr(db_manager, "get_mysql_session", _fake_cm(_FakeMySQLSession()))
    monkeypatch.setattr(db_manager, "get_postgres_session", _fake_cm(_FakePGSession()))

    repo = _FakeDocumentRepository(uploaded_docs)

    # 1. Full list: 1 uploaded + 3 PG-only + 1 deduplicated MySQL (with chunk_count backfilled to 79!)
    full_resp = await document_routes.list_documents(
        page=1,
        page_size=20,
        file_type=None,
        q=None,
        repository=repo,
        asset_service=asset_service,
        _current_user=object(),
    )
    validated = DocumentListResponse(**full_resp)
    assert validated.total == 5
    by_id = {doc.id: doc for doc in validated.documents}
    assert "std:GWY-593" in by_id
    assert by_id["std:GWY-593"].chunk_count == 4
    assert "std:DB5101-RIVER-2016" in by_id
    assert by_id["std:DB5101-RIVER-2016"].chunk_count == 3
    assert "std:ZRB-2022-142" in by_id
    # Deduplicated MySQL entry keeps id=std:101 and gets real chunk_count=79 from PG!
    assert "std:101" in by_id
    assert by_id["std:101"].chunk_count == 79
    assert "std:DB62_T 446-2019" not in by_id

    # 2. Backend `q` fuzzy search matches standard_code (including punctuation variants), category, scope
    q_code = await document_routes.list_documents(
        page=1,
        page_size=20,
        file_type=None,
        q="DB62/T 446",
        repository=repo,
        asset_service=asset_service,
        _current_user=object(),
    )
    assert q_code["total"] == 1
    assert q_code["documents"][0]["id"] == "std:101"

    q_scope = await document_routes.list_documents(
        page=1,
        page_size=20,
        file_type=None,
        q="成都市",
        repository=repo,
        asset_service=asset_service,
        _current_user=object(),
    )
    assert {d["id"] for d in q_scope["documents"]} == {
        "11111111-1111-1111-1111-111111111111",
        "std:DB5101-RIVER-2016",
    }

    q_cat = await document_routes.list_documents(
        page=1,
        page_size=20,
        file_type=None,
        q="行政法规",
        repository=repo,
        asset_service=asset_service,
        _current_user=object(),
    )
    assert [d["id"] for d in q_cat["documents"]] == ["std:GWY-593"]

    # 3. Graceful fallback when PG & MySQL are unavailable
    monkeypatch.setattr(db_manager, "mysql_sessionmaker", None)
    monkeypatch.setattr(db_manager, "postgres_sessionmaker", None)
    fallback_resp = await document_routes.list_documents(
        page=1,
        page_size=20,
        file_type=None,
        q=None,
        repository=repo,
        asset_service=asset_service,
        _current_user=object(),
    )
    assert fallback_resp["total"] == 1
    assert fallback_resp["documents"][0]["id"] == "11111111-1111-1111-1111-111111111111"


@pytest.mark.asyncio
async def test_document_asset_service_loads_real_policy_chunks_and_truncates_safely(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core.database import db_manager

    gwy_chunks = [
        {
            "id": 40101,
            "standard_code": "GWY-593",
            "category": "行政法规",
            "document_name": "公路安全保护条例（国务院令第593号）",
            "header_path": "第十一条 公路建筑控制区范围",
            "content": "属于高速公路的，公路建筑控制区的范围从公路用地外缘起向外的距离标准不少于30米。",
            "keyword": "高速公路,建筑控制区",
            "chinese_name": "公路安全保护条例",
            "english_name": None,
            "release_date": "2011-03-07",
            "implement_date": "2011-07-01",
            "standard_status": "现行",
            "release_unit": "国务院",
            "charge_unit": "交通运输部",
            "draft_unit": "国务院",
            "replace_standard": None,
            "application_scope": "中华人民共和国全国",
        },
        {
            "id": 40102,
            "standard_code": "GWY-593",
            "category": "行政法规",
            "document_name": "公路安全保护条例（国务院令第593号）",
            "header_path": "第十三条 禁止新建构筑物",
            "content": "在公路建筑控制区内，除公路保护需要外，禁止修建建筑物和地面构筑物。",
            "keyword": "建筑控制区",
            "chinese_name": "公路安全保护条例",
            "english_name": None,
            "release_date": "2011-03-07",
            "implement_date": "2011-07-01",
            "standard_status": "现行",
            "release_unit": "国务院",
            "charge_unit": "交通运输部",
            "draft_unit": "国务院",
            "replace_standard": None,
            "application_scope": "中华人民共和国全国",
        },
    ]

    class _FakePGChunksSession:
        def __init__(self, rows: list[dict[str, Any]]) -> None:
            self._rows = rows

        async def execute(self, sql: Any, params: dict[str, Any] | None = None) -> _FakeResult:
            code = (params or {}).get("standard_code", "")
            norm = (params or {}).get("normalized_code", "")
            matched = [
                r
                for r in self._rows
                if r["standard_code"] == code
                or DocumentAssetService.normalize_standard_code(r["standard_code"]) == norm
            ]
            return _FakeResult(matched, scalar_val=len(matched))

    service = DocumentAssetService()
    monkeypatch.setattr(db_manager, "mysql_sessionmaker", None)
    monkeypatch.setattr(db_manager, "postgres_sessionmaker", object())
    monkeypatch.setattr(db_manager, "get_postgres_session", _fake_cm(_FakePGChunksSession(gwy_chunks)))

    detail = await service.get_document_detail_payload("std:GWY-593")
    assert detail is not None
    # Must validate cleanly against FastAPI DocumentDetailResponse
    parsed = document_routes.DocumentDetailResponse(**detail)
    assert parsed.id == "std:GWY-593"
    assert parsed.standard_info is not None
    assert parsed.standard_info.code == "GWY-593"
    assert "【第十一条 公路建筑控制区范围】" in parsed.content
    assert "不少于30米" in parsed.content
    assert "【第十三条 禁止新建构筑物】" in parsed.content
    assert parsed.metadata["chunk_count"] == 2
    assert parsed.metadata["custom_fields"]["chunk_count"] == 2

    # Truncation safety at STANDARD_DETAIL_MAX_CONTENT_CHARS (40,000)
    huge_chunks = [
        {
            **gwy_chunks[0],
            "id": 50000 + i,
            "standard_code": "BIG-STD",
            "header_path": f"第{i}条",
            "content": "规范条款正文" * 2000,
        }
        for i in range(6)
    ]
    monkeypatch.setattr(db_manager, "get_postgres_session", _fake_cm(_FakePGChunksSession(huge_chunks)))
    huge_detail = await service.get_document_detail_payload("std:BIG-STD")
    assert huge_detail is not None
    assert len(huge_detail["content"]) <= STANDARD_DETAIL_MAX_CONTENT_CHARS
    assert "后续条文已截断" in huge_detail["content"]
    assert huge_detail["metadata"]["chunk_count"] == 6
    assert huge_detail["metadata"]["custom_fields"]["content_truncated"] is True

    # Graceful fallback when PG is unavailable (returns None if neither MySQL nor PG has the record,
    # or metadata fallback when MySQL has it)
    monkeypatch.setattr(db_manager, "postgres_sessionmaker", None)
    assert await service.get_document_detail_payload("std:GWY-593") is None


@pytest.mark.asyncio
async def test_ablation_unguarded_mode_isolates_compliance_guards_without_affecting_defaults() -> None:
    """Ablation M2 (enforce_compliance_guards=False) must truly bypass runtime guards,
    while default ToolRuntime/AgentRuntime preserve strict fail-closed protection.
    """
    from app.services.agent.runtime import AgentRuntime
    from app.services.agent.session import InMemoryAgentSessionStore

    ledger_default = EvidenceLedger(session_id="sess-guard-default")
    ev_hw = _seed_evidence(
        ledger_default,
        chunk_id="hw-art11-ablation",
        title="公路安全保护条例第十一条",
        text="（一）国道不少于20米；（四）乡道不少于5米。属于高速公路的，公路建筑控制区的范围不少于30米。",
    )
    spatial_default = _RecordingSpatialService()
    executor_default = _CapturingGeoSQLExecutor(
        rows=[
            {
                "feature_code": "DEMO-ECO-SL-01",
                "category": "ecological_redline",
                "name": "双流区生态保护红线样区01",
                "geometry": POLY_ECO,
            },
            {
                "feature_code": "HW-1",
                "category": "highway",
                "road_class": "expressway",
                "name": "京昆高速",
                "geometry": LINE_A,
            },
        ]
    )
    # 1. Production default (enforce_compliance_guards=True by default, even if require_buffer_evidence=False)
    default_rt = ToolRuntime(
        retrieval_port=_DummyRetrievalPort(),
        evidence_ledger=ledger_default,
        spatial_service=spatial_default,
        geosql_executor=executor_default,
        require_buffer_evidence=False,
    )
    assert default_rt.enforce_compliance_guards is True
    geo_default = await default_rt.execute(
        turn_id="t1",
        call=ToolCall(
            tool_call_id="geo-default",
            name="query_geospatial_data",
            arguments={
                "operation": "select",
                "target_table": "spatial_control_features",
                "select_fields": ["feature_code", "category", "road_class", "name", "geometry"],
                "limit": 5,
            },
        ),
    )
    assert geo_default.status == "ok"
    eco_ref_default = geo_default.payload["result"]["rows"][0]["geometry_ref"]
    hw_ref_default = geo_default.payload["result"]["rows"][1]["geometry_ref"]

    # Default runtime still blocks polygon prohibition buffer and mismatched evidence grounding
    obs_eco_default = await default_rt.execute(
        turn_id="t1",
        call=ToolCall(
            tool_call_id="buf-eco-default",
            name="create_buffer",
            arguments={"geometry_ref": eco_ref_default, "distance_m": 50.0},
        ),
    )
    assert obs_eco_default.status == "failed"
    assert obs_eco_default.payload["error_code"] == "POLYGON_PROHIBITION_NO_BUFFER"

    obs_hw_default = await default_rt.execute(
        turn_id="t1",
        call=ToolCall(
            tool_call_id="buf-hw-default",
            name="create_buffer",
            arguments={
                "geometry_ref": hw_ref_default,
                "distance_m": 5.0,
                "source_evidence_id": ev_hw,
            },
        ),
    )
    assert obs_hw_default.status == "failed"
    assert obs_hw_default.payload["error_code"] == "PARAMETER_SUBJECT_MISMATCH"
    assert spatial_default.buffer_calls == []

    # 2. Explicit ablation unguarded mode (enforce_compliance_guards=False) truly isolates guards
    ledger_m2 = EvidenceLedger(session_id="sess-guard-m2")
    ev_hw_m2 = _seed_evidence(
        ledger_m2,
        chunk_id="hw-art11-ablation-m2",
        title="公路安全保护条例第十一条",
        text="（一）国道不少于20米；（四）乡道不少于5米。属于高速公路的，公路建筑控制区的范围不少于30米。",
    )
    spatial_m2 = _RecordingSpatialService()
    executor_m2 = _CapturingGeoSQLExecutor(
        rows=[
            {
                "feature_code": "DEMO-ECO-SL-01",
                "category": "ecological_redline",
                "name": "双流区生态保护红线样区01",
                "geometry": POLY_ECO,
            },
            {
                "feature_code": "HW-1",
                "category": "highway",
                "road_class": "expressway",
                "name": "京昆高速",
                "geometry": LINE_A,
            },
        ]
    )
    unguarded_rt = ToolRuntime(
        retrieval_port=_DummyRetrievalPort(),
        evidence_ledger=ledger_m2,
        spatial_service=spatial_m2,
        geosql_executor=executor_m2,
        require_buffer_evidence=False,
        enforce_compliance_guards=False,
    )
    geo_m2 = await unguarded_rt.execute(
        turn_id="t1",
        call=ToolCall(
            tool_call_id="geo-m2",
            name="query_geospatial_data",
            arguments={
                "operation": "select",
                "target_table": "spatial_control_features",
                "select_fields": ["feature_code", "category", "road_class", "name", "geometry"],
                "limit": 5,
            },
        ),
    )
    eco_ref_m2 = geo_m2.payload["result"]["rows"][0]["geometry_ref"]
    hw_ref_m2 = geo_m2.payload["result"]["rows"][1]["geometry_ref"]

    # Ecological redline polygon buffer executes without POLYGON_PROHIBITION_NO_BUFFER leak
    obs_eco_m2 = await unguarded_rt.execute(
        turn_id="t1",
        call=ToolCall(
            tool_call_id="buf-eco-m2",
            name="create_buffer",
            arguments={"geometry_ref": eco_ref_m2, "distance_m": 50.0},
        ),
    )
    assert obs_eco_m2.status == "ok"
    assert obs_eco_m2.payload["result"]["distance_m"] == 50.0
    assert obs_eco_m2.payload["result"].get("parameter_grounding_verified") is not True

    # Cross-grade 5m highway buffer executes even if LLM voluntarily supplies source_evidence_id
    obs_hw_m2 = await unguarded_rt.execute(
        turn_id="t1",
        call=ToolCall(
            tool_call_id="buf-hw-m2",
            name="create_buffer",
            arguments={
                "geometry_ref": hw_ref_m2,
                "distance_m": 5.0,
                "source_evidence_id": ev_hw_m2,
            },
        ),
    )
    assert obs_hw_m2.status == "ok"
    assert obs_hw_m2.payload["result"]["distance_m"] == 5.0
    assert obs_hw_m2.payload["result"].get("parameter_grounding_verified") is not True
    assert len(spatial_m2.buffer_calls) == 2

    # 3. AgentRuntime defaults to enforce_compliance_guards=True and propagates explicit False
    rt_default_agent = AgentRuntime(
        retrieval_port=_DummyRetrievalPort(),
        controller=object(),
        answer_generator=object(),
        session_store=InMemoryAgentSessionStore(),
    )
    assert rt_default_agent.enforce_compliance_guards is True
    rt_m2_agent = AgentRuntime(
        retrieval_port=_DummyRetrievalPort(),
        controller=object(),
        answer_generator=object(),
        session_store=InMemoryAgentSessionStore(),
        enforce_compliance_guards=False,
    )
    assert rt_m2_agent.enforce_compliance_guards is False

