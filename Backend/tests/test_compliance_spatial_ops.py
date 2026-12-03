"""Unit tests for MVP 1.0 spatial compliance operations (buffer + provenance + overlay metrics)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from app.core.migration_guard import REQUIRED_TABLE_MIGRATION_MAP
from app.models.search_models import DocumentResult
from app.services.agent.evidence import EvidenceLedger
from app.services.agent.tool_runtime import ToolCall, ToolRuntime
from app.services.agent.tools import CreateBufferInput, build_default_tool_registry
from app.services.rag.contracts import (
    RetrievalCandidate,
    RetrievalDiagnostics,
    RetrievalProvenance,
    RetrievalResult,
)
from app.services.spatial_service import SpatialService


class _DummyRetrievalPort:
    async def retrieve(self, query):
        return RetrievalResult(
            candidates=[],
            embedding_available=False,
            diagnostics=RetrievalDiagnostics(keyword_count=0),
        )

    async def fetch_chunks(self, chunk_ids):
        return []


def _mock_db_session(monkeypatch: pytest.MonkeyPatch, execute_fn) -> None:
    class _MockSession:
        async def execute(self, sql, params=None):
            return execute_fn(sql, params)

    class _MockCtx:
        async def __aenter__(self):
            return _MockSession()

        async def __aexit__(self, *args):
            pass

    from app.core.database import db_manager

    monkeypatch.setattr(db_manager, "get_postgres_session", lambda: _MockCtx())


def test_create_buffer_input_validation_rules() -> None:
    # 1. Valid legacy center
    m_center = CreateBufferInput(center=(104.06, 30.67), distance_m=30.0)
    assert m_center.center == (104.06, 30.67)
    assert m_center.geometry is None
    assert m_center.source_evidence_id is None

    # 2. Valid LineString geometry with source_evidence_id
    line = {"type": "LineString", "coordinates": [[104.05, 30.65], [104.07, 30.67]]}
    m_line = CreateBufferInput(
        geometry=line,
        distance_m=50.0,
        source_evidence_id="ev-norm-001",
    )
    assert m_line.geometry == line
    assert m_line.center is None
    assert m_line.source_evidence_id == "ev-norm-001"

    # 3. Valid Polygon geometry
    poly = {
        "type": "Polygon",
        "coordinates": [
            [[104.0, 30.0], [104.01, 30.0], [104.01, 30.01], [104.0, 30.01], [104.0, 30.0]]
        ],
    }
    m_poly = CreateBufferInput(geometry=poly, distance_m=100.0)
    assert m_poly.geometry == poly

    # 4. Neither center nor geometry -> error
    with pytest.raises(ValidationError, match="exactly one of center or geometry"):
        CreateBufferInput(distance_m=50.0)

    # 5. Both center and geometry -> error
    with pytest.raises(ValidationError, match="exactly one of center or geometry"):
        CreateBufferInput(center=(104.06, 30.67), geometry=line, distance_m=50.0)

    # 6. Out of bounds center -> error
    with pytest.raises(ValidationError, match="out of bounds"):
        CreateBufferInput(center=(200.0, 30.0), distance_m=50.0)

    # 7. Invalid GeoJSON geometry (unclosed ring) -> error
    bad_poly = {
        "type": "Polygon",
        "coordinates": [[[104.0, 30.0], [104.01, 30.0], [104.01, 30.01], [104.0, 30.02]]],
    }
    with pytest.raises(ValidationError, match="not closed"):
        CreateBufferInput(geometry=bad_poly, distance_m=50.0)

    # 8. Non-positive distance or empty source_evidence_id -> error
    with pytest.raises(ValidationError):
        CreateBufferInput(geometry=line, distance_m=0)
    with pytest.raises(ValidationError):
        CreateBufferInput(geometry=line, distance_m=50.0, source_evidence_id="")


@pytest.mark.asyncio
async def test_spatial_service_create_buffer_supports_linestring_and_polygon(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[tuple[str, dict[str, Any]]] = []
    expected_buf = {
        "type": "Polygon",
        "coordinates": [
            [[104.04, 30.64], [104.08, 30.64], [104.08, 30.68], [104.04, 30.68], [104.04, 30.64]]
        ],
    }

    def _exec(sql, params):
        captured.append((str(sql), dict(params or {})))

        class _R:
            def mappings(self):
                return self

            def one(self):
                return {
                    "geometry": expected_buf,
                    "area_m2": 12345.67,
                    "bbox": [104.04, 30.64, 104.08, 30.68],
                }

        return _R()

    _mock_db_session(monkeypatch, _exec)
    service = SpatialService()
    line = {"type": "LineString", "coordinates": [[104.05, 30.65], [104.07, 30.67]]}

    res = await service.create_buffer(geometry=line, distance_m=30.0)

    assert res["operation"] == "buffer"
    assert res["geometry"] == expected_buf
    assert res["distance_m"] == 30.0
    assert res["area_m2"] == 12345.67
    assert res["bbox"] == [104.04, 30.64, 104.08, 30.68]

    sql_text, params = captured[0]
    assert "ST_GeomFromGeoJSON(:geojson)" in sql_text
    assert "ST_Buffer(" in sql_text
    assert "::geography" in sql_text
    assert json.loads(params["geojson"]) == line
    assert params["distance"] == 30.0


@pytest.mark.asyncio
async def test_tool_runtime_create_buffer_source_evidence_id_fail_close_and_provenance() -> None:
    ledger = EvidenceLedger(session_id="session-compliance-buffer")
    admitted = ledger.add_candidates(
        turn_id="turn-1",
        candidates=[
            RetrievalCandidate(
                chunk_id="std-highway-art11",
                document_id="doc-highway-01",
                title="公路安全保护条例 第十一条",
                text="高速公路建筑控制区范围从公路用地外缘起不少于30米。",
                score=0.95,
                metadata={"doc_code": "国务院令第593号"},
                provenance=RetrievalProvenance(source="kb", match_type="hybrid"),
                source_result=DocumentResult(
                    id="std-highway-art11",
                    title="公路安全保护条例 第十一条",
                    content="高速公路建筑控制区范围从公路用地外缘起不少于30米。",
                    similarity=0.95,
                    file_type="pdf",
                    file_size=1024,
                    upload_time="2026-01-01T00:00:00Z",
                    metadata={"doc_code": "国务院令第593号"},
                ),
            )
        ],
    )
    norm_ev = admitted[0]

    calls: list[dict[str, Any]] = []

    class _RecordingSpatialService:
        async def create_buffer(self, center=None, distance=None, *, geometry=None, distance_m=None):
            calls.append(
                {
                    "center": center,
                    "distance": distance,
                    "geometry": geometry,
                    "distance_m": distance_m,
                }
            )
            return {
                "operation": "buffer",
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [
                        [[104.0, 30.0], [104.02, 30.0], [104.02, 30.02], [104.0, 30.02], [104.0, 30.0]]
                    ],
                },
                "distance_m": float(distance_m or distance or 0),
                "area_m2": 60000.0,
                "bbox": [104.0, 30.0, 104.02, 30.02],
            }

    runtime = ToolRuntime(
        retrieval_port=_DummyRetrievalPort(),
        evidence_ledger=ledger,
        spatial_service=_RecordingSpatialService(),
    )

    line = {"type": "LineString", "coordinates": [[104.005, 30.005], [104.015, 30.015]]}

    # Case 1: Fake / hallucinated source_evidence_id MUST fail-close before calling PostGIS
    bad_obs = await runtime.execute(
        turn_id="turn-1",
        call=ToolCall(
            tool_call_id="buf-bad-1",
            name="create_buffer",
            arguments={
                "geometry": line,
                "distance_m": 30.0,
                "source_evidence_id": "hallucinated-ev-999",
            },
        ),
    )
    assert bad_obs.status == "failed"
    assert bad_obs.payload.get("error_code") == "INVALID_SOURCE_EVIDENCE_ID"
    assert "hallucinated-ev-999" in bad_obs.payload.get("error", "")
    assert len(calls) == 0

    # Case 2: Valid source_evidence_id succeeds and binds provenance into result & PostGIS evidence
    ok_obs = await runtime.execute(
        turn_id="turn-1",
        call=ToolCall(
            tool_call_id="buf-ok-1",
            name="create_buffer",
            arguments={
                "geometry": line,
                "distance_m": 30.0,
                "source_evidence_id": norm_ev.evidence_id,
            },
        ),
    )
    assert ok_obs.status == "ok"
    assert len(calls) == 1
    assert calls[0]["geometry"] == line
    assert calls[0]["distance_m"] == 30.0

    result = ok_obs.payload["result"]
    assert result["source_evidence_id"] == norm_ev.evidence_id
    assert result["source_citation_id"] == norm_ev.citation_id
    assert result["distance_m"] == 30.0
    assert result["area_m2"] == 60000.0

    postgis_ev = ledger.get(ok_obs.payload["evidence_id"])
    assert postgis_ev is not None
    assert postgis_ev.source == "postgis"
    ev_payload = json.loads(postgis_ev.text)
    assert ev_payload["source_evidence_id"] == norm_ev.evidence_id
    assert ev_payload["source_citation_id"] == norm_ev.citation_id
    assert ev_payload["distance_m"] == 30.0


@pytest.mark.asyncio
async def test_overlay_intersection_and_difference_compliance_metrics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = {
        "type": "Polygon",
        "coordinates": [
            [[104.0, 30.0], [104.01, 30.0], [104.01, 30.01], [104.0, 30.01], [104.0, 30.0]]
        ],
    }
    buf = {
        "type": "Polygon",
        "coordinates": [
            [[104.005, 30.0], [104.015, 30.0], [104.015, 30.01], [104.005, 30.01], [104.005, 30.0]]
        ],
    }

    # 1. Intersection with partial overlap
    def _exec_intersection(sql, params):
        assert "ST_Area(left_geom::geography)" in str(sql)

        class _R:
            def mappings(self):
                return self

            def one(self):
                return {
                    "left_found": True,
                    "right_found": True,
                    "left_area_m2": 10000.0,
                    "right_area_m2": 8000.0,
                    "geom_type": "ST_Polygon",
                    "n_points": 5,
                    "area_m2": 2345.0,
                    "bbox": [104.005, 30.0, 104.01, 30.01],
                    "geometry": site,
                }

        return _R()

    _mock_db_session(monkeypatch, _exec_intersection)
    service = SpatialService()
    inter = await service.overlay(
        left={"geometry": site},
        right={"geometry": buf},
        operation="intersection",
    )
    assert inter["left_area_m2"] == 10000.0
    assert inter["overlap_area_m2"] == 2345.0
    assert inter["area_m2"] == 2345.0
    assert inter["overlap_ratio_pct"] == 23.45
    assert inter["net_usable_area_m2"] == 7655.0
    assert inter["is_overlapping"] is True

    # 2. Intersection with zero overlap
    def _exec_no_overlap(sql, params):
        class _R:
            def mappings(self):
                return self

            def one(self):
                return {
                    "left_found": True,
                    "right_found": True,
                    "left_area_m2": 10000.0,
                    "right_area_m2": 8000.0,
                    "geom_type": "ST_GeometryCollection",
                    "n_points": 0,
                    "area_m2": 0.0,
                    "bbox": None,
                    "geometry": None,
                }

        return _R()

    _mock_db_session(monkeypatch, _exec_no_overlap)
    no_inter = await service.overlay(
        left={"geometry": site},
        right={"geometry": buf},
        operation="intersection",
    )
    assert no_inter["overlap_area_m2"] == 0.0
    assert no_inter["overlap_ratio_pct"] == 0.0
    assert no_inter["net_usable_area_m2"] == 10000.0
    assert no_inter["is_overlapping"] is False

    # 3. Difference returns net_usable_area_m2 and deducted_area_m2
    def _exec_difference(sql, params):
        class _R:
            def mappings(self):
                return self

            def one(self):
                return {
                    "left_found": True,
                    "right_found": True,
                    "left_area_m2": 10000.0,
                    "right_area_m2": 8000.0,
                    "geom_type": "ST_Polygon",
                    "n_points": 5,
                    "area_m2": 7655.0,
                    "bbox": [104.0, 30.0, 104.005, 30.01],
                    "geometry": site,
                }

        return _R()

    _mock_db_session(monkeypatch, _exec_difference)
    diff = await service.overlay(
        left={"geometry": site},
        right={"geometry": buf},
        operation="difference",
    )
    assert diff["left_area_m2"] == 10000.0
    assert diff["net_usable_area_m2"] == 7655.0
    assert diff["deducted_area_m2"] == 2345.0
    assert diff["area_m2"] == 7655.0


@pytest.mark.asyncio
async def test_overlay_truncation_emits_explicit_notice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    huge_ring = [[104.0 + (i * 0.00001), 30.0 + (i * 0.00001)] for i in range(13000)]
    huge_ring.append(huge_ring[0])
    huge_poly = {"type": "Polygon", "coordinates": [huge_ring]}

    def _exec(sql, params):
        class _R:
            def mappings(self):
                return self

            def one(self):
                return {
                    "left_found": True,
                    "right_found": True,
                    "left_area_m2": 50000.0,
                    "right_area_m2": 50000.0,
                    "geom_type": "ST_Polygon",
                    "n_points": 13001,
                    "area_m2": 10000.0,
                    "bbox": [104.0, 30.0, 104.2, 30.2],
                    "geometry": huge_poly,
                }

        return _R()

    _mock_db_session(monkeypatch, _exec)
    service = SpatialService()
    pt = {"type": "Point", "coordinates": [104.0, 30.0]}
    res = await service.overlay(left={"geometry": pt}, right={"geometry": pt}, operation="intersection")

    assert res["geometry"] is None
    assert res["geometry_truncated"] is True
    assert "geometry_truncation_notice" in res
    assert "262144" in res["geometry_truncation_notice"]


def test_spatial_control_features_migration_and_tool_spec() -> None:
    assert REQUIRED_TABLE_MIGRATION_MAP["spatial_control_features"] == (
        "Backend/migrations/20261126_spatial_control_features.sql"
    )
    repo_root = Path(__file__).resolve().parents[2]
    migration = repo_root / "Backend" / "migrations" / "20261126_spatial_control_features.sql"
    assert migration.exists()
    sql = migration.read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS spatial_control_features" in sql
    assert "GEOMETRY(Geometry, 4326)" in sql
    assert "idx_scf_geom" in sql
    assert "idx_scf_adcode_cat" in sql

    registry = build_default_tool_registry()
    geosql_spec = registry.get("query_geospatial_data")
    assert "spatial_control_features" in geosql_spec.description
    assert "road_class" in geosql_spec.description
