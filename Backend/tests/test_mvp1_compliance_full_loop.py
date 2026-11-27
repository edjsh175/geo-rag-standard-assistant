"""Full-loop integration test for MVP 1.0 Site Selection Compliance Review.

Verifies the complete standard-driven spatial compliance pipeline across:
  ToolRuntime -> EvidenceLedger -> GeoSQL (spatial_control_features)
  -> SpatialService (create_buffer with source_evidence_id + overlay intersection/difference)
  -> Browser Continuation actions (import_vector_dataset + render_geojson_layer x3)
  -> Frozen Evidence snapshot binding both standard clause + PostGIS geometry facts.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app.models.search_models import DocumentResult
from app.services.agent.event_projection import public_event_payload, tool_result_summary
from app.services.agent.evidence import EvidenceLedger
from app.services.agent.tool_runtime import ToolCall, ToolRuntime
from app.services.geosql import GeoFilter, GeoQueryCompiler, GeoQueryPlan, GeoSpatialClause
from app.services.rag.contracts import (
    RetrievalCandidate,
    RetrievalDiagnostics,
    RetrievalProvenance,
    RetrievalResult,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DIR = REPO_ROOT / "evals" / "fixtures" / "site_selection_demo"


class _StubComplianceRetrievalPort:
    async def retrieve(self, query):
        doc = DocumentResult(
            id="gwy-593-art11",
            title="公路安全保护条例（国务院令第593号）第十一条",
            content="属于高速公路的，公路建筑控制区的范围从公路用地外缘起向外的距离标准不少于30米。",
            similarity=0.91,
            file_type="md",
            file_size=1024,
            upload_time="2026-11-27T00:00:00Z",
            metadata={"standard_code": "GWY-593", "scope_type": "nationwide"},
        )
        return RetrievalResult(
            candidates=[
                RetrievalCandidate(
                    chunk_id="gwy-593-art11",
                    document_id="doc-gwy-593",
                    title=doc.title,
                    text=doc.content,
                    score=0.91,
                    metadata=doc.metadata,
                    provenance=RetrievalProvenance(source="kb", match_type="hybrid"),
                    source_result=doc,
                )
            ],
            embedding_available=True,
            diagnostics=RetrievalDiagnostics(vector_count=1, keyword_count=1),
        )

    async def fetch_chunks(self, chunk_ids):
        return []


class _DeterministicShuangliuSpatialService:
    """Deterministic PostGIS double returning exact Shuangliu live-verified metrics."""

    async def create_buffer(self, center=None, distance=None, *, geometry=None, distance_m=None):
        dist = float(distance_m if distance_m is not None else distance)
        assert geometry is not None and dist == 30.0
        return {
            "operation": "buffer",
            "geometry": {
                "type": "Polygon",
                "coordinates": [
                    [[103.94, 30.55], [103.96, 30.55], [103.96, 30.56], [103.94, 30.56], [103.94, 30.55]]
                ],
            },
            "distance_m": dist,
            "area_m2": 84151.42,
            "bbox": [103.94, 30.55, 103.96, 30.56],
        }

    async def overlay(self, *, left, right, operation: str):
        if operation == "intersection":
            return {
                "operation": "intersection",
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [
                        [[103.945, 30.552], [103.947, 30.552], [103.947, 30.553], [103.945, 30.553], [103.945, 30.552]]
                    ],
                },
                "area_m2": 3002.70,
                "left_area_m2": 11972.41,
                "overlap_area_m2": 3002.70,
                "overlap_ratio_pct": 25.08,
                "net_usable_area_m2": 8969.71,
                "is_overlapping": True,
                "geometry_truncated": False,
            }
        if operation == "difference":
            return {
                "operation": "difference",
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [
                        [[103.945, 30.553], [103.947, 30.553], [103.947, 30.556], [103.945, 30.556], [103.945, 30.553]]
                    ],
                },
                "area_m2": 8969.71,
                "left_area_m2": 11972.41,
                "net_usable_area_m2": 8969.71,
                "deducted_area_m2": 3002.70,
                "geometry_truncated": False,
            }
        raise ValueError(f"unexpected operation: {operation}")


@pytest.mark.asyncio
async def test_mvp1_full_site_selection_compliance_loop_and_dual_evidence_freezing() -> None:
    site_fc = json.loads((FIXTURE_DIR / "site_conflict.geojson").read_text(encoding="utf-8"))
    site_geom = site_fc["features"][0]["geometry"]
    shuangliu_fc = json.loads((FIXTURE_DIR / "shuangliu_control_features.geojson").read_text(encoding="utf-8"))
    highway_geom = next(
        f["geometry"] for f in shuangliu_fc["features"] if f["properties"]["feature_code"] == "OSM-HW-170481284"
    )

    ledger = EvidenceLedger(session_id="mvp1-full-loop-session")
    runtime = ToolRuntime(
        retrieval_port=_StubComplianceRetrievalPort(),
        evidence_ledger=ledger,
        spatial_service=_DeterministicShuangliuSpatialService(),
    )

    # Step 1: Retrieve applicable highway setback standard -> obtain authoritative standard evidence_id
    kb_obs = await runtime.execute(
        turn_id="turn-mvp1",
        call=ToolCall(
            tool_call_id="call-1-kb",
            name="retrieve_kb",
            arguments={"query": "成都市双流区高速公路建筑控制区安全退距"},
        ),
    )
    assert kb_obs.status == "ok"
    std_evidence_id = kb_obs.payload["evidence_ids"][0]
    assert std_evidence_id

    # Step 2: Compile GeoSQL query against spatial_control_features (allowlist & parameterized SQL check)
    compiled = GeoQueryCompiler().compile(
        GeoQueryPlan(
            operation="distance",
            target_table="spatial_control_features",
            select_fields=["feature_code", "name", "category", "road_class", "geometry"],
            filters=[
                GeoFilter(field="adcode", operator="eq", value="510116"),
                GeoFilter(field="category", operator="eq", value="highway"),
            ],
            spatial=GeoSpatialClause(geometry=site_geom, distance_m=200.0),
            limit=5,
        )
    )
    assert "FROM spatial_control_features" in compiled.sql

    # Step 3: Verify hallucinated source_evidence_id fails closed
    bad_buf_obs = await runtime.execute(
        turn_id="turn-mvp1",
        call=ToolCall(
            tool_call_id="call-3-bad-buf",
            name="create_buffer",
            arguments={"geometry": highway_geom, "distance_m": 30.0, "source_evidence_id": "fake-ev-id"},
        ),
    )
    assert bad_buf_obs.status == "failed"
    assert bad_buf_obs.payload["error_code"] == "INVALID_SOURCE_EVIDENCE_ID"

    # Step 4: Execute evidence-grounded 30m buffer on real Shuangliu expressway
    buf_obs = await runtime.execute(
        turn_id="turn-mvp1",
        call=ToolCall(
            tool_call_id="call-4-buf",
            name="create_buffer",
            arguments={"geometry": highway_geom, "distance_m": 30.0, "source_evidence_id": std_evidence_id},
        ),
    )
    assert buf_obs.status == "ok"
    assert buf_obs.payload["result"]["source_evidence_id"] == std_evidence_id
    buf_geom = buf_obs.payload["result"]["geometry"]
    buf_evidence_id = buf_obs.payload["evidence_id"]

    # Step 5: Overlay intersection & difference for exact area/ratio/net usable metrics
    inter_obs = await runtime.execute(
        turn_id="turn-mvp1",
        call=ToolCall(
            tool_call_id="call-5-inter",
            name="spatial_overlay",
            arguments={"left": {"geometry": site_geom}, "right": {"geometry": buf_geom}, "operation": "intersection"},
        ),
    )
    assert inter_obs.status == "ok"
    assert inter_obs.payload["result"]["overlap_ratio_pct"] == 25.08
    assert inter_obs.payload["result"]["is_overlapping"] is True
    inter_evidence_id = inter_obs.payload["evidence_id"]

    diff_obs = await runtime.execute(
        turn_id="turn-mvp1",
        call=ToolCall(
            tool_call_id="call-6-diff",
            name="spatial_overlay",
            arguments={"left": {"geometry": site_geom}, "right": {"geometry": buf_geom}, "operation": "difference"},
        ),
    )
    assert diff_obs.status == "ok"
    assert diff_obs.payload["result"]["net_usable_area_m2"] == 8969.71
    diff_evidence_id = diff_obs.payload["evidence_id"]

    # Step 6: Browser render actions for yellow / red / green semantic compliance layers
    for idx, (layer_name, stroke, fill, geom) in enumerate(
        [
            ("[管控带] 京昆高速30m建筑控制区", "#f59e0b", "#fbbf24", buf_geom),
            ("[压占冲突] 京昆高速退距压占区", "#dc2626", "#ef4444", inter_obs.payload["result"]["geometry"]),
            ("[合规净用地] 双流区拟建地块A可用范围", "#16a34a", "#22c55e", diff_obs.payload["result"]["geometry"]),
        ],
        start=1,
    ):
        render_obs = await runtime.execute(
            turn_id="turn-mvp1",
            call=ToolCall(
                tool_call_id=f"call-7-render-{idx}",
                name="render_geojson_layer",
                arguments={
                    "geojson": geom,
                    "name": layer_name,
                    "style": {"stroke": {"color": stroke, "width": 2}, "fill": {"color": fill, "opacity": 0.35}},
                },
            ),
        )
        assert render_obs.status == "browser_execution_required"
        assert render_obs.payload["map_action"]["type"] == "render_geojson_layer"
        assert render_obs.payload["map_action"]["payload"]["name"] == layer_name

    # Step 7: Verify SSE/History event_projection preserves compliance metrics & source_evidence_id (P0 contract)
    buf_summary = tool_result_summary("create_buffer", buf_obs)
    assert buf_summary["distance_m"] == 30.0
    assert buf_summary["area_m2"] == 84151.42
    assert buf_summary["source_evidence_id"] == std_evidence_id
    assert buf_summary["evidence_id"] == buf_evidence_id
    assert "geometry" not in buf_summary  # raw coordinates must never leak to SSE summary

    buf_started_public = public_event_payload(
        "tool_started",
        {
            "tool_name": "create_buffer",
            "tool_call_id": "call-4-buf",
            "arguments": {"geometry": highway_geom, "distance_m": 30.0, "source_evidence_id": std_evidence_id},
        },
    )
    assert buf_started_public["arguments"]["source_evidence_id"] == std_evidence_id
    assert buf_started_public["arguments"]["geometry"] == {"type": "LineString"}

    inter_summary = tool_result_summary("spatial_overlay", inter_obs)
    assert inter_summary["operation"] == "intersection"
    assert inter_summary["left_area_m2"] == 11972.41
    assert inter_summary["overlap_area_m2"] == 3002.70
    assert inter_summary["overlap_ratio_pct"] == 25.08
    assert inter_summary["net_usable_area_m2"] == 8969.71
    assert inter_summary["is_overlapping"] is True
    assert inter_summary["evidence_id"] == inter_evidence_id

    diff_summary = tool_result_summary("spatial_overlay", diff_obs)
    assert diff_summary["operation"] == "difference"
    assert diff_summary["net_usable_area_m2"] == 8969.71
    assert diff_summary["deducted_area_m2"] == 3002.70

    # Step 8: Freeze dual-bound evidence snapshot (Standard Fact + PostGIS Geometric Facts)
    frozen = ledger.freeze(
        turn_id="turn-mvp1",
        evidence_ids=[std_evidence_id, buf_evidence_id, inter_evidence_id, diff_evidence_id],
    )
    frozen_ids = {item.evidence_id for item in frozen.items}
    assert {std_evidence_id, buf_evidence_id, inter_evidence_id, diff_evidence_id}.issubset(frozen_ids)
