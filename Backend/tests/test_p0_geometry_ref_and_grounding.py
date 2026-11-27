from __future__ import annotations

import json
from contextlib import asynccontextmanager
from typing import Any

import pytest

from app.services.agent.evidence import EvidenceLedger
from app.services.agent.event_projection import public_event_payload, tool_result_summary
from app.services.agent.geometry_store import GeometryRefStore
from app.services.agent.parameter_grounding import (
    extract_distance_constraints_m,
    verify_distance_grounded_in_evidence,
)
from app.services.agent.tool_runtime import ToolCall, ToolObservation, ToolRuntime
from app.models.search_models import DocumentResult
from app.services.geosql import GeoQueryCompiler, GeoQueryPlan
from app.services.rag.contracts import (
    RetrievalCandidate,
    RetrievalDiagnostics,
    RetrievalProvenance,
    RetrievalResult,
)
from app.services.spatial_service import SpatialService


HIGHWAY_REGULATION_TEXT = (
    "《公路安全保护条例》第十一条：公路建筑控制区的范围，从公路用地外缘起向外的距离标准为："
    "（一）国道不少于20米；（二）省道不少于15米；（三）县道不少于10米；（四）乡道不少于5米。"
    "属于高速公路的，公路建筑控制区的范围从公路用地外缘起向外的距离标准不少于30米。"
)

LINE_NORTH = {
    "type": "LineString",
    "coordinates": [[104.060, 30.660], [104.070, 30.660]],
}
LINE_SOUTH = {
    "type": "LineString",
    "coordinates": [[104.060, 30.6598], [104.070, 30.6598]],
}
SITE_POLYGON = {
    "type": "Polygon",
    "coordinates": [
        [
            [104.062, 30.6595],
            [104.066, 30.6595],
            [104.066, 30.6605],
            [104.062, 30.6605],
            [104.062, 30.6595],
        ]
    ],
}
BUFFER_POLYGON = {
    "type": "Polygon",
    "coordinates": [
        [
            [104.059, 30.6594],
            [104.071, 30.6594],
            [104.071, 30.6604],
            [104.059, 30.6604],
            [104.059, 30.6594],
        ]
    ],
}
OVERLAP_POLYGON = {
    "type": "Polygon",
    "coordinates": [
        [
            [104.062, 30.6595],
            [104.066, 30.6595],
            [104.066, 30.6604],
            [104.062, 30.6604],
            [104.062, 30.6595],
        ]
    ],
}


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


class _StubGeoSQLExecutor:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    async def execute(self, compiled: Any) -> list[dict[str, Any]]:
        return list(self._rows)


class _RecordingSpatialService:
    def __init__(self) -> None:
        self.buffer_calls: list[dict[str, Any]] = []
        self.overlay_calls: list[dict[str, Any]] = []
        self.relation_calls: list[dict[str, Any]] = []

    async def create_buffer(
        self,
        center: list[float] | None = None,
        distance: float | None = None,
        *,
        geometry: dict[str, Any] | None = None,
        geometries: list[dict[str, Any]] | None = None,
        distance_m: float | None = None,
    ) -> dict[str, Any]:
        self.buffer_calls.append(
            {
                "center": center,
                "distance": distance,
                "geometry": geometry,
                "geometries": geometries,
                "distance_m": distance_m,
            }
        )
        eff_dist = float(distance_m if distance_m is not None else (distance or 0.0))
        out: dict[str, Any] = {
            "operation": "buffer",
            "geometry": BUFFER_POLYGON,
            "distance_m": eff_dist,
            "area_m2": 62000.0,
            "bbox": [104.059, 30.6594, 104.071, 30.6604],
        }
        if geometries is not None:
            out["source_feature_count"] = len(geometries)
        return out

    async def overlay(
        self,
        *,
        left: dict[str, Any],
        right: dict[str, Any],
        operation: str,
    ) -> dict[str, Any]:
        self.overlay_calls.append({"left": left, "right": right, "operation": operation})
        return {
            "operation": operation,
            "geometry_type": "ST_Polygon",
            "area_m2": 12000.0,
            "left_area_m2": 40000.0,
            "overlap_area_m2": 12000.0,
            "overlap_ratio_pct": 30.0,
            "net_usable_area_m2": 28000.0,
            "is_overlapping": True,
            "bbox": [104.062, 30.6595, 104.066, 30.6604],
            "point_count": 5,
            "is_simplified": False,
            "geometry_truncated": False,
            "geometry": OVERLAP_POLYGON,
        }

    async def query_relation(
        self,
        *,
        left: dict[str, Any],
        right: dict[str, Any],
        relation: str,
    ) -> dict[str, Any]:
        self.relation_calls.append({"left": left, "right": right, "relation": relation})
        return {"operation": "relation", "relation": relation, "result": True}


def _seed_regulation_evidence(ledger: EvidenceLedger, *, turn_id: str = "t1") -> str:
    doc = DocumentResult(
        id="doc-highway-reg",
        title="公路安全保护条例第十一条",
        content=HIGHWAY_REGULATION_TEXT,
        similarity=0.96,
        file_type="md",
        file_size=1024,
        upload_time="2026-01-01T00:00:00Z",
        metadata={"title": "公路安全保护条例第十一条"},
    )
    admitted = ledger.add_candidates(
        turn_id=turn_id,
        candidates=[
            RetrievalCandidate(
                chunk_id="chunk-highway-art11",
                document_id="doc-highway-reg",
                text=HIGHWAY_REGULATION_TEXT,
                title="公路安全保护条例第十一条",
                score=0.96,
                metadata={"title": "公路安全保护条例第十一条"},
                provenance=RetrievalProvenance(source="vector", match_type="dense"),
                source_result=doc,
            )
        ],
    )
    assert len(admitted) == 1
    return admitted[0].evidence_id


# ---------------------------------------------------------------------------
# 1. ParameterGroundingGuard unit tests
# ---------------------------------------------------------------------------


def test_extract_distance_constraints_supports_single_units_ranges_and_ignores_areas() -> None:
    text = (
        "高速公路退距≥30 m，国道不少于20米，一般控制带为20～30米或15~25 m，"
        "水源保护区距离1.5公里（0.5km），但建筑面积500平方米及300m2不应误识别。"
    )
    constraints = extract_distance_constraints_m(text)
    values = [(c["kind"], c["min_m"], c["max_m"]) for c in constraints]

    assert ("single", 30.0, 30.0) in values
    assert ("single", 20.0, 20.0) in values
    assert ("range", 20.0, 30.0) in values
    assert ("range", 15.0, 25.0) in values
    assert ("single", 1500.0, 1500.0) in values
    assert ("single", 500.0, 500.0) in values
    # Area values (500平方米, 300m2) must NOT be extracted as distances
    assert ("single", 300.0, 300.0) not in values
    assert sum(1 for _, lo, hi in values if lo == 500.0 and hi == 500.0) == 1


def test_verify_distance_grounded_in_evidence_matches_and_rejects() -> None:
    ok_30, details_30 = verify_distance_grounded_in_evidence(
        distance_m=30,
        evidence_text=HIGHWAY_REGULATION_TEXT,
    )
    assert ok_30 is True
    assert details_30["reason"] == "matched"
    assert details_30["matched_constraint"]["min_m"] == 30.0

    ok_tol, _ = verify_distance_grounded_in_evidence(
        distance_m=30.0005,
        evidence_text=HIGHWAY_REGULATION_TEXT,
    )
    assert ok_tol is True

    ok_range, details_range = verify_distance_grounded_in_evidence(
        distance_m=25.0,
        evidence_text="生态绿带宽度应控制在20~30 m之间。",
    )
    assert ok_range is True
    assert details_range["matched_constraint"]["kind"] == "range"

    ok_km, _ = verify_distance_grounded_in_evidence(
        distance_m=1500.0,
        evidence_text="保护半径不少于1.5公里。",
    )
    assert ok_km is True

    bad_88, details_88 = verify_distance_grounded_in_evidence(
        distance_m=88.0,
        evidence_text=HIGHWAY_REGULATION_TEXT,
    )
    assert bad_88 is False
    assert len(details_88["extracted_constraints"]) >= 5

    bad_empty, details_empty = verify_distance_grounded_in_evidence(
        distance_m=30.0,
        evidence_text="本条例自公布之日起施行。",
    )
    assert bad_empty is False
    assert details_empty["extracted_constraints"] == []


# ---------------------------------------------------------------------------
# 2. ToolRuntime parameter grounding fail-close & pass tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_create_buffer_fail_closes_when_distance_not_grounded_in_evidence() -> None:
    ledger = EvidenceLedger(session_id="sess-grounding-1")
    ev_id = _seed_regulation_evidence(ledger)
    spatial = _RecordingSpatialService()
    runtime = ToolRuntime(
        retrieval_port=_DummyRetrievalPort(),
        evidence_ledger=ledger,
        spatial_service=spatial,
    )

    obs_fail = await runtime.execute(
        turn_id="t1",
        call=ToolCall(
            tool_call_id="call-bad-88",
            name="create_buffer",
            arguments={
                "geometry": LINE_NORTH,
                "distance_m": 88,
                "source_evidence_id": ev_id,
            },
        ),
    )
    assert obs_fail.status == "failed"
    assert obs_fail.payload["error_code"] == "PARAMETER_NOT_GROUNDED_IN_EVIDENCE"
    assert spatial.buffer_calls == [], "PostGIS create_buffer must NOT be executed when grounding fails"

    obs_ok = await runtime.execute(
        turn_id="t1",
        call=ToolCall(
            tool_call_id="call-ok-30",
            name="create_buffer",
            arguments={
                "geometry": LINE_NORTH,
                "distance_m": 30,
                "source_evidence_id": ev_id,
            },
        ),
    )
    assert obs_ok.status == "ok"
    result = obs_ok.payload["result"]
    assert result["parameter_grounding_verified"] is True
    assert result["source_evidence_id"] == ev_id
    assert result["geometry_ref"] == "geom_01"
    assert len(spatial.buffer_calls) == 1

    # Evidence Ledger observation should also carry parameter_grounding_verified and geometry_ref
    obs_ev = ledger.get(obs_ok.payload["evidence_id"])
    assert obs_ev is not None
    stored_payload = json.loads(obs_ev.text)
    assert stored_payload["parameter_grounding_verified"] is True
    assert stored_payload["geometry_ref"] == "geom_01"


# ---------------------------------------------------------------------------
# 3. GeometryRefStore + End-to-End geometry_ref chain + ST_Union + fail-close
# ---------------------------------------------------------------------------


def test_geometry_ref_store_put_get_summarize_and_missing() -> None:
    store = GeometryRefStore()
    ref1 = store.put(LINE_NORTH, label="g4202_north")
    ref2 = store.put(SITE_POLYGON, label="site")

    assert ref1 == "geom_01"
    assert ref2 == "geom_02"
    assert store.get(ref1) == LINE_NORTH

    summary = store.summarize(ref2)
    assert summary["geometry_ref"] == "geom_02"
    assert summary["type"] == "Polygon"
    assert summary["vertex_count"] == 5
    assert "coordinates" not in summary

    with pytest.raises(KeyError):
        store.get("geom_99")


@pytest.mark.asyncio
async def test_geometry_ref_end_to_end_chain_and_invalid_ref_fail_close() -> None:
    ledger = EvidenceLedger(session_id="sess-geom-chain")
    ev_id = _seed_regulation_evidence(ledger)
    spatial = _RecordingSpatialService()
    executor = _StubGeoSQLExecutor(
        [
            {"feature_code": "G4202-N", "name": "成都绕城高速北向", "geometry": LINE_NORTH},
            {"feature_code": "G4202-S", "name": "成都绕城高速南向", "geometry": LINE_SOUTH},
        ]
    )
    runtime = ToolRuntime(
        retrieval_port=_DummyRetrievalPort(),
        evidence_ledger=ledger,
        spatial_service=spatial,
        geosql_executor=executor,
    )

    # Step 1: GeoSQL returns 2 highway lines -> auto-registered as geometry_ref
    geo_obs = await runtime.execute(
        turn_id="t1",
        call=ToolCall(
            tool_call_id="c1",
            name="query_geospatial_data",
            arguments={
                "operation": "select",
                "target_table": "spatial_control_features",
                "select_fields": ["feature_code", "name", "geometry"],
                "limit": 10,
            },
        ),
    )
    assert geo_obs.status == "ok"
    geo_result = geo_obs.payload["result"]
    row_refs = [row["geometry_ref"] for row in geo_result["rows"]]
    assert row_refs == ["geom_01", "geom_02"]
    assert geo_result["geometry_refs"] == ["geom_01", "geom_02"]
    assert geo_result["geometry_ref"] == "geom_03"

    # Step 2: create_buffer with geometry_refs (ST_Union multi-line) + grounded source_evidence_id
    buf_obs = await runtime.execute(
        turn_id="t1",
        call=ToolCall(
            tool_call_id="c2",
            name="create_buffer",
            arguments={
                "geometry_refs": row_refs,
                "distance_m": 30,
                "source_evidence_id": ev_id,
            },
        ),
    )
    assert buf_obs.status == "ok"
    buf_result = buf_obs.payload["result"]
    buf_ref = buf_result["geometry_ref"]
    assert buf_ref == "geom_04"
    assert buf_result["source_feature_count"] == 2
    assert buf_result["parameter_grounding_verified"] is True
    assert spatial.buffer_calls[-1]["geometries"] == [LINE_NORTH, LINE_SOUTH]

    # Step 3: spatial_overlay consuming buffer geometry_ref
    ov_obs = await runtime.execute(
        turn_id="t1",
        call=ToolCall(
            tool_call_id="c3",
            name="spatial_overlay",
            arguments={
                "left": {"geometry": SITE_POLYGON},
                "right": {"geometry_ref": buf_ref},
                "operation": "intersection",
            },
        ),
    )
    assert ov_obs.status == "ok"
    ov_result = ov_obs.payload["result"]
    ov_ref = ov_result["geometry_ref"]
    assert ov_ref == "geom_05"
    assert spatial.overlay_calls[-1]["right"] == {"geometry": BUFFER_POLYGON}

    # Step 4: query_spatial_relation consuming geometry_ref
    rel_obs = await runtime.execute(
        turn_id="t1",
        call=ToolCall(
            tool_call_id="c4",
            name="query_spatial_relation",
            arguments={
                "left": {"geometry": SITE_POLYGON},
                "right": {"geometry_ref": buf_ref},
                "relation": "intersects",
            },
        ),
    )
    assert rel_obs.status == "ok"
    assert spatial.relation_calls[-1]["right"] == {"geometry": BUFFER_POLYGON}

    # Step 5: render_geojson_layer consuming overlay geometry_ref
    render_obs = await runtime.execute(
        turn_id="t1",
        call=ToolCall(
            tool_call_id="c5",
            name="render_geojson_layer",
            arguments={
                "geometry_ref": ov_ref,
                "name": "[压占冲突] 绕城高速",
            },
        ),
    )
    assert render_obs.status == "browser_execution_required"
    map_payload = render_obs.payload["map_action"]["payload"]
    assert map_payload["geojson"] == OVERLAP_POLYGON
    assert map_payload["geometry_ref"] == ov_ref

    # Step 6: Invalid geometry_ref must fail-close everywhere
    for tool_name, args in [
        ("create_buffer", {"geometry_ref": "geom_404", "distance_m": 30}),
        ("create_buffer", {"geometry_refs": [row_refs[0], "geom_404"], "distance_m": 30}),
        (
            "spatial_overlay",
            {"left": {"geometry": SITE_POLYGON}, "right": {"geometry_ref": "geom_404"}, "operation": "intersection"},
        ),
        (
            "query_spatial_relation",
            {"left": {"geometry": SITE_POLYGON}, "right": {"geometry_ref": "geom_404"}, "relation": "intersects"},
        ),
        ("render_geojson_layer", {"geometry_ref": "geom_404", "name": "missing"}),
    ]:
        bad_obs = await runtime.execute(
            turn_id="t1",
            call=ToolCall(tool_call_id=f"bad-{tool_name}", name=tool_name, arguments=args),
        )
        assert bad_obs.status == "failed", f"{tool_name} should fail on unknown geometry_ref"
        assert bad_obs.payload["error_code"] == "INVALID_GEOMETRY_REF"


@pytest.mark.asyncio
async def test_spatial_service_create_buffer_unions_multiple_geometries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services import spatial_service as spatial_mod

    captured: list[tuple[str, dict[str, Any]]] = []

    class _FakeMappings:
        def one(self) -> dict[str, Any]:
            return {
                "geometry": BUFFER_POLYGON,
                "area_m2": 54321.5,
                "bbox": [104.059, 30.6594, 104.071, 30.6604],
            }

    class _FakeResult:
        def mappings(self) -> _FakeMappings:
            return _FakeMappings()

    class _FakeSession:
        async def execute(self, statement: Any, params: dict[str, Any] | None = None) -> _FakeResult:
            captured.append((str(statement), dict(params or {})))
            return _FakeResult()

    @asynccontextmanager
    async def fake_session():
        yield _FakeSession()

    monkeypatch.setattr(spatial_mod.db_manager, "get_postgres_session", fake_session)

    service = SpatialService()
    res = await service.create_buffer(geometries=[LINE_NORTH, LINE_SOUTH], distance_m=30.0)

    assert len(captured) == 1
    sql_text, params = captured[0]
    assert "ST_Union(ARRAY[" in sql_text
    assert "ST_Buffer(" in sql_text
    assert "::geography" in sql_text
    assert params["distance"] == 30.0
    assert "geojson_0" in params and "geojson_1" in params
    assert res["source_feature_count"] == 2
    assert res["area_m2"] == 54321.5
    assert res["geometry"] == BUFFER_POLYGON


def test_event_projection_exposes_geometry_ref_and_grounding_fields() -> None:
    obs = ToolObservation(
        tool_call_id="c2",
        tool_name="create_buffer",
        status="ok",
        payload={
            "evidence_id": "ev-buf-1",
            "result": {
                "operation": "buffer",
                "distance_m": 30.0,
                "area_m2": 62000.0,
                "geometry_ref": "geom_04",
                "parameter_grounding_verified": True,
                "source_feature_count": 2,
                "source_evidence_id": "ev-std-1",
            },
        },
    )
    summary = tool_result_summary("create_buffer", obs)
    assert summary["geometry_ref"] == "geom_04"
    assert summary["parameter_grounding_verified"] is True
    assert summary["source_feature_count"] == 2

    pub_buf = public_event_payload(
        "tool_started",
        {
            "tool_name": "create_buffer",
            "tool_call_id": "c2",
            "arguments": {
                "geometry_refs": ["geom_01", "geom_02"],
                "distance_m": 30.0,
                "source_evidence_id": "ev-std-1",
            },
        },
    )
    assert pub_buf["arguments"]["geometry_refs"] == ["geom_01", "geom_02"]

    pub_render = public_event_payload(
        "browser_tool_requested",
        {
            "tool_name": "render_geojson_layer",
            "tool_call_id": "c5",
            "arguments": {
                "geometry_ref": "geom_05",
                "name": "[压占冲突] 高速",
            },
        },
    )
    assert pub_render["arguments"]["geometry_ref"] == "geom_05"


# ---------------------------------------------------------------------------
# 4. GeoQueryCompiler 0.00001° simplification tolerance test
# ---------------------------------------------------------------------------


def test_geosql_compiler_uses_0_00001_simplify_tolerance() -> None:
    compiled = GeoQueryCompiler().compile(
        GeoQueryPlan(
            operation="select",
            target_table="spatial_control_features",
            select_fields=["feature_code", "geometry"],
            limit=5,
        )
    )
    assert "ST_SimplifyPreserveTopology(geometry, 0.00001)" in compiled.sql
    assert "ST_SimplifyPreserveTopology(geometry, 0.001)" not in compiled.sql
