"""Targeted regression tests for Agent latency, KV prefix cache, GeoSQL hardening,
hybrid read-only + browser tool batching, AnswerRepair incremental patch, and
cross-event-loop Ollama embedding connection pooling.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from typing import Any

import httpx
from pydantic import BaseModel
import pytest

from app.core import llm_config as llm_config_module
from app.models.search_models import DocumentResult
from app.services.agent.answer_generator import (
    AnswerGenerator,
    AnswerUnit,
    GeneratedAnswer,
)
from app.services.agent.context.engine import ContextEngine
from app.services.agent.contracts import EvidenceItem, FrozenEvidenceSnapshot
from app.services.agent.controller import MainController, _compact_observation_content
from app.services.agent.controller_protocol import ControllerDecision, ExecutableActionState
from app.services.agent.event_projection import public_event_payload
from app.services.agent.evidence import EvidenceLedger
from app.services.agent.loop import run_agent_loop
from app.services.agent.model_client import ModelResponse
from app.services.agent.orchestration.browser_continuation import (
    CONTROLLER_PREFIX_STATE_CONTEXT_KEY,
    BrowserContinuationHandler,
)
from app.services.agent.orchestration.reviewer_pipeline import ReviewerPipeline
from app.services.agent.reviewer import (
    GroundingReviewer,
    ReviewFinding,
    ReviewResult,
    build_answer_repair_scope,
    validate_answer_repair_draft,
)
from app.services.agent.runtime import AgentRunRequest, AgentRuntime
from app.services.agent.session import AgentSession, PendingBrowserExecution
from app.services.agent.stage_policy import LLMStagePolicy
from app.services.agent.store import InMemoryAgentStore, PostgresAgentStore
from app.services.agent.tool_runtime import ToolObservation
from app.services.agent.tools import ToolRegistry, ToolSpec, build_default_tool_registry
from app.services.geosql import GeoQueryCompiler, GeoQueryPlan, GeoSpatialClause
from app.services.rag.contracts import (
    RetrievalCandidate,
    RetrievalDiagnostics,
    RetrievalResult,
)


SITE_POLYGON = {
    "type": "Polygon",
    "coordinates": [
        [
            [104.060, 30.659],
            [104.065, 30.659],
            [104.065, 30.663],
            [104.060, 30.663],
            [104.060, 30.659],
        ]
    ],
}


def _make_evidence_item(
    *,
    evidence_id: str,
    citation_id: str,
    title: str,
    text: str,
    source: str = "kb",
    evidence_class: str = "KB_FACT",
) -> EvidenceItem:
    return EvidenceItem(
        evidence_id=evidence_id,
        citation_id=citation_id,
        session_id="sess-hardening",
        first_turn_id="turn-1",
        chunk_id=f"chunk-{citation_id}",
        document_id=f"doc-{citation_id}" if evidence_class == "KB_FACT" else None,
        title=title,
        text=text,
        score=0.92,
        metadata={},
        source=source,
        match_type="keyword",
        content_hash=f"hash-{evidence_id}",
        evidence_class=evidence_class,
        support_scope="EXECUTION_CLAIM" if evidence_class == "EXECUTION_RECEIPT" else "BUSINESS_CLAIM",
    )


def _make_snapshot() -> FrozenEvidenceSnapshot:
    return FrozenEvidenceSnapshot(
        snapshot_id="snap-hardening",
        session_id="sess-hardening",
        turn_id="turn-1",
        items=(
            _make_evidence_item(
                evidence_id="ev-1",
                citation_id="E1",
                title="公路安全保护条例第十一条",
                text="高速公路建筑控制区不少于30米。",
            ),
            _make_evidence_item(
                evidence_id="ev-2",
                citation_id="E2",
                title="PostGIS spatial_overlay",
                text='{"overlap_area_m2": 1200.5, "net_usable_area_m2": 8800.0, "rigidity_tier": "HARD_VETO"}',
                source="postgis",
                evidence_class="SPATIAL_FACT",
            ),
            _make_evidence_item(
                evidence_id="ev-3",
                citation_id="E3",
                title="生态保护红线管控规定",
                text="生态保护红线内严禁开发性、生产性建设活动。",
            ),
        ),
    )


# ---------------------------------------------------------------------------
# 1. GeoSQL Schema Descriptions, Tool Description & Controller Prompt Alignment
# ---------------------------------------------------------------------------


def test_geosql_plan_and_tool_schema_surface_critical_contracts() -> None:
    plan_schema = GeoQueryPlan.model_json_schema()
    props = plan_schema["properties"]

    assert "20" in props["limit"]["description"]
    assert "geometry" in props["limit"]["description"]
    assert "20" in props["select_fields"]["description"]
    assert "Point" in props["operation"]["description"]
    assert "distance" in props["operation"]["description"]
    assert "distance_m" in props["spatial"]["description"]

    clause_schema = GeoSpatialClause.model_json_schema()
    clause_props = clause_schema["properties"]
    assert "Point" in clause_props["geometry"]["description"]
    assert "distance" in clause_props["geometry"]["description"]
    assert "distance_m" in clause_props["distance_m"]["description"] or "REQUIRED" in clause_props["distance_m"]["description"]

    registry = build_default_tool_registry()
    geosql_spec = registry.get("query_geospatial_data")
    assert "limit MUST be <= 20" in geosql_spec.description
    assert "operation='nearest' ONLY supports Point" in geosql_spec.description
    assert "distance_m=500" in geosql_spec.description

    # Existing validator guardrails must remain intact
    compiler = GeoQueryCompiler()
    with pytest.raises(ValueError, match="nearest requires a Point"):
        compiler.compile(
            GeoQueryPlan(
                operation="nearest",
                target_table="spatial_control_features",
                select_fields=["feature_code"],
                spatial=GeoSpatialClause(geometry=SITE_POLYGON),
            )
        )
    with pytest.raises(ValueError, match="limited to 20 rows"):
        compiler.compile(
            GeoQueryPlan(
                operation="select",
                target_table="spatial_control_features",
                select_fields=["feature_code", "geometry"],
                limit=50,
            )
        )


@pytest.mark.asyncio
async def test_controller_prompt_includes_geosql_limit_distance_redline_and_parallel_guidance() -> None:
    class CaptureClient:
        def __init__(self) -> None:
            self.calls: list[Any] = []

        async def complete(self, request):
            self.calls.append(request)
            return ModelResponse(
                content=None,
                tool_calls=(
                    {"name": "direct_answer", "args": {"answer": "ok"}, "id": "c1", "type": "tool_call"},
                ),
            )

    client = CaptureClient()
    controller = MainController(model_client=client, tool_registry=build_default_tool_registry())
    await controller.decide(
        question="检查拟建地块合规性",
        context_summary="",
        working_evidence=(),
        observations=(),
        stage_policy=LLMStagePolicy(False, False),
    )

    sys_prompt = client.calls[0].messages[0]["content"]
    assert "limit=20" in sys_prompt
    assert "distance_m=500" in sys_prompt or '"distance_m": 500' in sys_prompt
    assert "ecological_redline" in sys_prompt
    assert "NEVER call create_buffer" in sys_prompt
    assert "spatial_overlay(intersection/difference) directly" in sys_prompt
    assert "parallel" in sys_prompt


# ---------------------------------------------------------------------------
# 2. get_feature_geometry Auto-Registration + browser_continuation Evidence Denoising
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_feature_geometry_auto_registers_geometry_ref_and_denoises_browser_evidence() -> None:
    store = InMemoryAgentStore()
    session = await store.get_or_create_session("u1", "sess-geom-denoise")
    pending = PendingBrowserExecution(
        token="tok-geom-1",
        question="读取地块几何",
        turn_id="turn-1",
        trace_id="trace-1",
        tool_call_id="call-geom-1",
        tool_name="get_feature_geometry",
        observations=(),
        request_context={"compliance_mode": True},
        reviewer_enabled=False,
        thinking=False,
        max_steps=16,
        steps_used=2,
        max_elapsed_seconds=120.0,
        retrieval_constraints=None,
        main_model_name=None,
        session_id="sess-geom-denoise",
        arguments={"feature_ref": "uf_site_01"},
    )
    session.pending_browser_execution = pending
    await store.save_pending_execution("u1", pending)

    # Large realistic map_context (>3,000 chars) + large multi-vertex polygon
    dense_ring = [[104.06 + i * 0.0001, 30.66 + (i % 5) * 0.0001] for i in range(60)]
    dense_ring.append(dense_ring[0])
    dense_polygon = {"type": "Polygon", "coordinates": [dense_ring]}
    bloated_map_context = {
        "ready": True,
        "schema_version": 2,
        "revision": 7,
        "dimension": "2d",
        "extent": [103.5, 30.2, 104.6, 31.1],
        "active_region": {"adcode": "510100", "name": "成都市", "level": "city"},
        "supported_tools": ["import_vector_dataset", "inspect_layer_features", "get_feature_geometry"],
        "layers": [
            {"layer_ref": f"basemap:{i}", "name": f"底图图层_{i}", "visible": True, "kind": "tile"}
            for i in range(30)
        ],
        "user_layers": [
            {
                "layer_ref": "ul_site_01",
                "name": "拟建地块.geojson",
                "feature_count": 1,
                "bbox": [104.06, 30.66, 104.07, 30.67],
                "extra_blob": "X" * 1500,
            }
        ],
    }

    resumed = await BrowserContinuationHandler(store).resume(
        session=session,
        principal_id="u1",
        session_id="sess-geom-denoise",
        pending=pending,
        continuation_token="tok-geom-1",
        receipt={
            "tool_call_id": "call-geom-1",
            "tool_name": "get_feature_geometry",
            "status": "succeeded",
            "output": {
                "feature_ref": "uf_site_01",
                "layer_ref": "ul_site_01",
                "geometry": dense_polygon,
                "properties": {"name": "拟建物流园地块", "parcel_id": "CD-001"},
            },
            "effect": {"status": "read_only", "state_revision": 7},
            "map_context": bloated_map_context,
        },
    )

    obs = resumed.observations[-1]
    assert obs.status == "browser_succeeded"
    # Auto-registered into GeometryRefStore and exposed on observation payload
    geom_ref = obs.payload["geometry_ref"]
    assert geom_ref == "geom_01"
    assert obs.payload["output"]["geometry_ref"] == "geom_01"
    # Original geometry preserved intact for compatibility and GeoSQL queries
    assert obs.payload["output"]["geometry"] == dense_polygon
    assert session.geometry_store.get("geom_01") == dense_polygon
    meta = session.geometry_store.get_metadata("geom_01")
    assert meta["feature_ref"] == "uf_site_01"
    assert meta["layer_ref"] == "ul_site_01"

    # Controller observation compaction keeps output.geometry for get_feature_geometry so GeoSQL can use it
    compacted_text = _compact_observation_content(obs)
    assert '"geometry_ref": "geom_01"' in compacted_text
    assert '"coordinates"' in compacted_text

    # EvidenceItem in ledger must be compact and stripped of full map_context & coordinate arrays
    ev = session.evidence_ledger.get(obs.payload["evidence_id"])
    assert ev is not None
    assert len(ev.text) < 700
    assert '"map_context"' not in ev.text
    assert '"coordinates"' not in ev.text
    assert "extra_blob" not in ev.text
    parsed_ev = json.loads(ev.text)
    assert parsed_ev["status"] == "succeeded"
    assert parsed_ev["geometry_ref"] == "geom_01"
    assert parsed_ev["feature_ref"] == "uf_site_01"
    assert parsed_ev["layer_ref"] == "ul_site_01"
    assert parsed_ev["active_region"] == {"adcode": "510100", "name": "成都市", "level": "city"}
    assert parsed_ev["geometry_summary"]["type"] == "Polygon"
    assert parsed_ev["geometry_summary"]["vertex_count"] == 61


# ---------------------------------------------------------------------------
# 3. 90s Stage Policy, 120s DeepSeek Timeout, trace_id, Retry Feedback & Dual Repair
# ---------------------------------------------------------------------------


def test_stage_policy_uses_90s_for_answer_and_reviewer_and_respects_runtime_deadline(monkeypatch) -> None:
    policy = LLMStagePolicy(user_thinking=False, endpoint_supports_reasoning=False)
    assert policy.for_stage("answer_generation").timeout_seconds == 90.0
    assert policy.for_stage("reviewer").timeout_seconds == 90.0
    assert policy.for_stage("controller").timeout_seconds == 45.0

    # DeepSeek httpx read timeout raised to 120.0 while keeping connect=10.0
    monkeypatch.setattr(llm_config_module.settings, "DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setattr(llm_config_module.settings, "DEEPSEEK_PROXY", None)
    ds_client = llm_config_module.LLMConfig._create_deepseek_client()
    try:
        assert ds_client._client.timeout.connect == 10.0
        assert ds_client._client.timeout.read == 120.0
    finally:
        asyncio.run(ds_client.close())


@pytest.mark.asyncio
async def test_answer_generator_retry_feedback_and_repair_dual_patch_and_full_modes() -> None:
    snapshot = _make_snapshot()

    # 3a. AnswerGenerator.generate() injects protocol_errors[-1] on attempt 2
    class RetryClient:
        def __init__(self) -> None:
            self.calls: list[Any] = []
            self.responses = [
                ModelResponse(content='{"kind":"summary","units":[]}'),
                ModelResponse(
                    content=json.dumps(
                        {
                            "kind": "knowledge_answer",
                            "units": [
                                {"unit_id": "u1", "text": "高速公路退距30米。", "citations": ["E1"]}
                            ],
                        },
                        ensure_ascii=False,
                    )
                ),
            ]

        async def complete(self, request):
            self.calls.append(request)
            return self.responses.pop(0)

    retry_client = RetryClient()
    gen = AnswerGenerator(model_client=retry_client)
    ans = await gen.generate(
        question="高速退距是多少？",
        snapshot=snapshot,
        stage_policy=LLMStagePolicy(False, False),
    )
    assert ans.answer == "高速公路退距30米。"
    assert len(retry_client.calls) == 2
    assert "Protocol Correction Required" in retry_client.calls[1].messages[-1]["content"]
    assert "invalid answer kind" in retry_client.calls[1].messages[-1]["content"]
    # Prompt includes HARD_VETO and EXECUTION_RECEIPT guidance
    sys_msg = retry_client.calls[0].messages[0]["content"]
    assert "HARD_VETO" in sys_msg
    assert "Never cite EXECUTION_RECEIPT (source=browser_gis) alone" in sys_msg

    # 3b. AnswerRepair incremental patch mode: model returns ONLY editable unit u2
    base_answer = GeneratedAnswer(
        kind="knowledge_answer",
        answer="退距30米。\n\n错误压占表述。\n\n红线严禁建设。",
        citations=("E1", "E2", "E3"),
        units=(
            AnswerUnit(unit_id="u1", text="退距30米。", citations=("E1",)),
            AnswerUnit(unit_id="u2", text="错误压占表述。", citations=("E2",)),
            AnswerUnit(unit_id="u3", text="红线严禁建设。", citations=("E3",)),
        ),
    )
    review = ReviewResult(
        verdict="OVERSTATED",
        findings=(
            ReviewFinding(unit_id="u1", status="SUPPORTED", citations=("E1",)),
            ReviewFinding(unit_id="u2", status="OVERSTATED", citations=("E2",)),
            ReviewFinding(unit_id="u3", status="SUPPORTED", citations=("E3",)),
        ),
    )
    repair_scope = build_answer_repair_scope(base_answer, review, snapshot)

    class PatchOnlyClient:
        def __init__(self, payload_dict: dict[str, Any]) -> None:
            self.payload_dict = payload_dict
            self.calls: list[Any] = []

        async def complete(self, request):
            self.calls.append(request)
            return ModelResponse(content=json.dumps(self.payload_dict, ensure_ascii=False))

    patch_client = PatchOnlyClient(
        {
            "kind": "knowledge_answer",
            "units": [
                {"unit_id": "u2", "text": "压占面积为1200.5平方米，属刚性禁建否决项。", "citations": ["E2", "E3"]}
            ],
        }
    )
    repaired_patch = await AnswerGenerator(model_client=patch_client).generate_repair(
        question="合规结论？",
        snapshot=snapshot,
        base_answer=base_answer,
        repair_scope=repair_scope,
        stage_policy=LLMStagePolicy(False, False),
    )
    assert [u.unit_id for u in repaired_patch.units] == ["u1", "u2", "u3"]
    assert repaired_patch.units[0] == base_answer.units[0]
    assert repaired_patch.units[1].text == "压占面积为1200.5平方米，属刚性禁建否决项。"
    assert repaired_patch.units[2] == base_answer.units[2]
    validate_answer_repair_draft(base_answer, repaired_patch, repair_scope)

    # 3c. Incremental patch omitting editable unit completely (units=[]) keeps immutable units intact
    omit_client = PatchOnlyClient({"kind": "knowledge_answer", "units": []})
    repaired_omit = await AnswerGenerator(model_client=omit_client).generate_repair(
        question="合规结论？",
        snapshot=snapshot,
        base_answer=base_answer,
        repair_scope=repair_scope,
        stage_policy=LLMStagePolicy(False, False),
    )
    assert [u.unit_id for u in repaired_omit.units] == ["u1", "u3"]
    validate_answer_repair_draft(base_answer, repaired_omit, repair_scope)

    # 3d. Full-mode repair remains 100% compatible
    full_client = PatchOnlyClient(
        {
            "kind": "knowledge_answer",
            "units": [
                {"unit_id": "u1", "text": "退距30米。", "citations": ["E1"]},
                {"unit_id": "u2", "text": "压占面积为1200.5平方米。", "citations": ["E2"]},
                {"unit_id": "u3", "text": "红线严禁建设。", "citations": ["E3"]},
            ],
        }
    )
    repaired_full = await AnswerGenerator(model_client=full_client).generate_repair(
        question="合规结论？",
        snapshot=snapshot,
        base_answer=base_answer,
        repair_scope=repair_scope,
        stage_policy=LLMStagePolicy(False, False),
    )
    validate_answer_repair_draft(base_answer, repaired_full, repair_scope)

    # 3e. Full-mode tampering with immutable unit is STILL caught by validate_answer_repair_draft
    tampered_client = PatchOnlyClient(
        {
            "kind": "knowledge_answer",
            "units": [
                {"unit_id": "u1", "text": "被篡改的退距50米。", "citations": ["E1"]},
                {"unit_id": "u2", "text": "压占面积为1200.5平方米。", "citations": ["E2"]},
                {"unit_id": "u3", "text": "红线严禁建设。", "citations": ["E3"]},
            ],
        }
    )
    tampered = await AnswerGenerator(model_client=tampered_client).generate_repair(
        question="合规结论？",
        snapshot=snapshot,
        base_answer=base_answer,
        repair_scope=repair_scope,
        stage_policy=LLMStagePolicy(False, False),
    )
    with pytest.raises(ValueError, match="answer_repair_immutable_unit_changed"):
        validate_answer_repair_draft(base_answer, tampered, repair_scope)


@pytest.mark.asyncio
async def test_reviewer_pipeline_passes_trace_id_to_repair_and_reviewer_prompt_echoes_all_citations() -> None:
    snapshot = _make_snapshot()
    engine = ContextEngine()
    review_frame = engine.build_frame(
        session_id="sess-trace",
        principal_id="u1",
        question="合规结论？",
        events=(),
        working_evidence=(),
    )
    draft_v1 = GeneratedAnswer(
        kind="knowledge_answer",
        answer="初稿。",
        citations=("E1", "E2"),
        units=(AnswerUnit(unit_id="u1", text="初稿。", citations=("E1", "E2")),),
    )

    reviewer_prompts: list[str] = []

    class CaptureReviewClient:
        def __init__(self) -> None:
            self.calls = 0

        async def complete(self, request):
            self.calls += 1
            reviewer_prompts.append(request.messages[0]["content"])
            if self.calls == 1:
                return ModelResponse(
                    content='{"verdict":"OVERSTATED","findings":[{"unit_id":"u1","status":"OVERSTATED","citations":["E1","E2"]}]}'
                )
            return ModelResponse(
                content='{"verdict":"SUPPORTED","findings":[{"unit_id":"u1","status":"SUPPORTED","citations":["E1","E2"]}]}'
            )

    seen_repair_audit: list[dict[str, Any]] = []

    class CaptureRepairGen:
        async def generate_repair(self, **kwargs):
            seen_repair_audit.append(dict(kwargs.get("audit_context") or {}))
            return GeneratedAnswer(
                kind="knowledge_answer",
                answer="修复稿。",
                citations=("E1", "E2"),
                units=(AnswerUnit(unit_id="u1", text="修复稿。", citations=("E1", "E2")),),
            )

    pipeline = ReviewerPipeline(
        reviewer=GroundingReviewer(model_client=CaptureReviewClient()),
        answer_generator=CaptureRepairGen(),
        context_engine=engine,
    )

    async def noop_event(_ev):
        return None

    async def noop_snap(_s, _stage):
        return None

    async def not_cancelled():
        return False

    outcome = await pipeline.run(
        enabled=True,
        question="合规结论？",
        answer=draft_v1,
        snapshot=snapshot,
        review_frame=review_frame,
        stage_policy=LLMStagePolicy(False, False),
        model_name=None,
        principal_id="u1",
        session_id="sess-trace",
        turn_id="turn-1",
        trace_id="trace-repair-999",
        append_event=noop_event,
        save_snapshot=noop_snap,
        is_cancelled=not_cancelled,
    )

    assert outcome.terminal_state is None
    assert seen_repair_audit[0]["trace_id"] == "trace-repair-999"
    assert "echo ALL citation IDs" in reviewer_prompts[0]


# ---------------------------------------------------------------------------
# 4. KV Prefix Cache: sort_keys=True, Incremental Evidence Delta & Cross-Resume Persistence
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_controller_sort_keys_and_incremental_evidence_catalog_delta() -> None:
    class SeqClient:
        def __init__(self, count: int) -> None:
            self.calls: list[Any] = []
            self.count = count

        async def complete(self, request):
            self.calls.append(request)
            idx = len(self.calls)
            return ModelResponse(
                content=None,
                tool_calls=(
                    {"name": "retrieve_kb", "args": {"query": f"q{idx}"}, "id": f"c{idx}", "type": "tool_call"},
                ),
            )

    client = SeqClient(4)
    controller = MainController(model_client=client, tool_registry=build_default_tool_registry())
    prefix_state: dict[str, Any] = {}

    # Step 0: empty evidence
    await controller.decide(
        question="多约束审查",
        context_summary="",
        working_evidence=(),
        observations=(),
        stage_policy=LLMStagePolicy(False, False),
        prefix_state=prefix_state,
    )

    # Build obs1 with two different dict insertion orders -> must serialize identically
    obs1_a = ToolObservation(
        tool_call_id="c1",
        tool_name="retrieve_kb",
        status="ok",
        arguments={"z_key": 1, "a_key": 2},
        payload={"beta": "B", "alpha": "A"},
    )
    obs1_b = ToolObservation(
        tool_call_id="c1",
        tool_name="retrieve_kb",
        status="ok",
        arguments={"a_key": 2, "z_key": 1},
        payload={"alpha": "A", "beta": "B"},
    )
    assert _compact_observation_content(obs1_a) == _compact_observation_content(obs1_b)

    ev1 = {"evidence_id": "ev-1", "citation_id": "E1", "title": "规范1", "excerpt": "高速30米", "is_active": False}
    ev2 = {"evidence_id": "ev-2", "citation_id": "E2", "title": "规范2", "excerpt": "河道20米", "is_active": True}

    # Step 1: ev-1 arrives
    await controller.decide(
        question="多约束审查",
        context_summary="",
        working_evidence=(ev1,),
        observations=(obs1_a,),
        stage_policy=LLMStagePolicy(False, False),
        prefix_state=prefix_state,
    )
    step1_msgs = client.calls[1].messages
    assert step1_msgs[2]["tool_calls"][0]["function"]["arguments"] == '{"a_key": 2, "z_key": 1}'
    assert "ev-1" in step1_msgs[-1]["content"]

    # Step 2: ev-2 added; delta update MUST contain ONLY ev-2, NOT re-dump ev-1
    obs2 = ToolObservation(
        tool_call_id="c2",
        tool_name="retrieve_kb",
        status="ok",
        arguments={"query": "河道"},
        payload={"hits": 1},
    )
    await controller.decide(
        question="多约束审查",
        context_summary="",
        working_evidence=(ev1, ev2),
        observations=(obs1_b, obs2),
        stage_policy=LLMStagePolicy(False, False),
        prefix_state=prefix_state,
    )
    step2_msgs = client.calls[2].messages
    # Byte-for-byte prefix preserved even with reordered dict keys in obs1_b!
    assert step2_msgs[: len(step1_msgs)] == step1_msgs
    step2_update = step2_msgs[-1]["content"]
    assert step2_update.startswith("[Turn State Update]")
    assert "Evidence Catalog" in step2_update
    assert "ev-2" in step2_update
    assert "ev-1" not in step2_update

    # Step 3: ev-1 updated (is_active False -> True); delta contains ONLY updated ev-1, NOT ev-2
    ev1_active = {**ev1, "is_active": True}
    obs3 = ToolObservation(
        tool_call_id="c3",
        tool_name="reuse_evidence",
        status="ok",
        arguments={"query": "高速"},
        payload={"activated": ["ev-1"]},
    )
    await controller.decide(
        question="多约束审查",
        context_summary="",
        working_evidence=(ev1_active, ev2),
        observations=(obs1_b, obs2, obs3),
        stage_policy=LLMStagePolicy(False, False),
        prefix_state=prefix_state,
    )
    step3_msgs = client.calls[3].messages
    assert step3_msgs[: len(step2_msgs)] == step2_msgs
    step3_update = step3_msgs[-1]["content"]
    assert "ev-1" in step3_update
    assert "ev-2" not in step3_update


@pytest.mark.asyncio
async def test_controller_prefix_state_survives_browser_pause_and_fresh_runtime_resume_without_leak() -> None:
    class FakeMappings:
        def __init__(self, row):
            self.row = row

        def first(self):
            return self.row

    class FakeResult:
        def __init__(self, row=None):
            self.row = row

        def mappings(self):
            return FakeMappings(self.row)

    class FakePostgresSession:
        def __init__(self):
            self.saved = None

        async def execute(self, sql, params):
            sql_str = str(sql)
            if "INSERT INTO geoai_pending_browser_executions" in sql_str:
                self.saved = dict(params)
                return FakeResult()
            if "UPDATE geoai_pending_browser_executions" in sql_str and "RETURNING token" in sql_str:
                return FakeResult({"token": params["token"]})
            return FakeResult(
                {
                    "token": self.saved["token"],
                    "session_id": self.saved["session_id"],
                    "question": self.saved["question"],
                    "turn_id": self.saved["turn_id"],
                    "trace_id": self.saved["trace_id"],
                    "tool_call_id": self.saved["tool_call_id"],
                    "tool_name": self.saved["tool_name"],
                    "observations": self.saved["observations"],
                    "request_context": self.saved["request_context"],
                    "reviewer_enabled": self.saved["reviewer_enabled"],
                    "thinking": self.saved["thinking"],
                    "max_steps": self.saved["max_steps"],
                    "steps_used": self.saved["steps_used"],
                    "max_elapsed_seconds": self.saved["max_elapsed_seconds"],
                    "retrieval_constraints": self.saved["retrieval_constraints"],
                    "main_model_name": self.saved["main_model_name"],
                    "expires_at": datetime.now(timezone.utc) + timedelta(minutes=5),
                }
            )

    class FakePostgresManager:
        def __init__(self):
            self.postgres_sessionmaker = object()
            self.session = FakePostgresSession()

        @asynccontextmanager
        async def get_postgres_session(self):
            yield self.session

    shared_store = InMemoryAgentStore()

    class TwoStageModelClient:
        def __init__(self, responses: list[ModelResponse]) -> None:
            self.responses = list(responses)
            self.calls: list[Any] = []

        async def complete(self, request):
            self.calls.append(request)
            return self.responses.pop(0)

    class DummyRetrievalPort:
        async def retrieve(self, query):
            return RetrievalResult(candidates=(), embedding_available=True, diagnostics=RetrievalDiagnostics())

        async def fetch_chunks(self, chunk_ids):
            return ()

    class StubAnswerGen:
        async def generate(self, **kwargs):
            return GeneratedAnswer(
                kind="knowledge_answer",
                answer="已完成。",
                citations=("E1",),
                units=(AnswerUnit(unit_id="u1", text="已完成。", citations=("E1",)),),
            )

    # Runtime 1: Step 0 calls inspect_layer_features (browser pause #1)
    client_1 = TwoStageModelClient(
        [
            ModelResponse(
                content=None,
                tool_calls=(
                    {
                        "name": "inspect_layer_features",
                        "args": {"layer_ref": "ul-1", "offset": 0, "limit": 20},
                        "id": "call-inspect-1",
                        "type": "tool_call",
                    },
                ),
            )
        ]
    )
    runtime_1 = AgentRuntime(
        retrieval_port=DummyRetrievalPort(),
        controller=MainController(model_client=client_1, tool_registry=build_default_tool_registry()),
        answer_generator=StubAnswerGen(),
        session_store=shared_store,
    )
    res_1 = await runtime_1.run(
        AgentRunRequest(
            question="检查图层要素并读取几何",
            session_id="sess-kv-resume",
            principal_id="u1",
            request_context={
                "browser_observations": {
                    "map_context": {
                        "ready": True,
                        "supported_tools": ["inspect_layer_features", "get_feature_geometry"],
                        "user_layers": [{"layer_ref": "ul-1", "name": "site"}],
                    }
                }
            },
        )
    )
    assert res_1.publication_state == "tool_execution_required"
    pending_1 = await shared_store.get_pending_execution("u1", "sess-kv-resume")
    assert pending_1 is not None
    assert CONTROLLER_PREFIX_STATE_CONTEXT_KEY in pending_1.request_context

    # Verify PostgresAgentStore JSON-serializes pending_1 with __controller_prefix_state__ cleanly
    pg_store = PostgresAgentStore(manager=FakePostgresManager())
    await pg_store.save_pending_execution("u1", pending_1)
    recovered_pg = await pg_store.get_pending_execution("u1", "sess-kv-resume")
    assert recovered_pg is not None
    assert CONTROLLER_PREFIX_STATE_CONTEXT_KEY in recovered_pg.request_context

    # Ensure internal key never leaks into public events
    for ev in res_1.events:
        assert CONTROLLER_PREFIX_STATE_CONTEXT_KEY not in json.dumps(
            public_event_payload(ev.event_type, ev.payload), ensure_ascii=False
        )

    # Runtime 2 (fresh instance simulating restart): resumes and calls get_feature_geometry (pause #2)
    client_2 = TwoStageModelClient(
        [
            ModelResponse(
                content=None,
                tool_calls=(
                    {
                        "name": "get_feature_geometry",
                        "args": {"feature_ref": "uf-1"},
                        "id": "call-geom-2",
                        "type": "tool_call",
                    },
                ),
            )
        ]
    )
    runtime_2 = AgentRuntime(
        retrieval_port=DummyRetrievalPort(),
        controller=MainController(model_client=client_2, tool_registry=build_default_tool_registry()),
        answer_generator=StubAnswerGen(),
        session_store=shared_store,
    )
    res_2 = await runtime_2.run(
        AgentRunRequest(
            question="ignored",
            session_id="sess-kv-resume",
            principal_id="u1",
            continuation_token=res_1.continuation_token,
            browser_tool_receipt={
                "tool_call_id": res_1.pending_tool_call_id,
                "tool_name": "inspect_layer_features",
                "status": "succeeded",
                "output": {"layer_ref": "ul-1", "features": [{"feature_ref": "uf-1"}]},
                "effect": {"status": "read_only", "state_revision": 2},
                "map_context": {
                    "ready": True,
                    "supported_tools": ["inspect_layer_features", "get_feature_geometry"],
                    "user_layers": [{"layer_ref": "ul-1", "name": "site"}],
                },
            },
        )
    )
    assert res_2.publication_state == "tool_execution_required"
    step0_msgs = client_1.calls[0].messages
    step1_msgs = client_2.calls[0].messages
    # KV Prefix Cache hit across browser resume!
    assert step1_msgs[: len(step0_msgs)] == step0_msgs
    # Internal key never leaked into messages
    assert all(CONTROLLER_PREFIX_STATE_CONTEXT_KEY not in str(m) for m in step1_msgs)

    # Runtime 3 (second browser resume): finishes with direct_answer and STILL preserves step1 prefix!
    client_3 = TwoStageModelClient(
        [
            ModelResponse(
                content=None,
                tool_calls=(
                    {
                        "name": "direct_answer",
                        "args": {"answer": "几何已读取。"},
                        "id": "call-done-3",
                        "type": "tool_call",
                    },
                ),
            )
        ]
    )
    runtime_3 = AgentRuntime(
        retrieval_port=DummyRetrievalPort(),
        controller=MainController(model_client=client_3, tool_registry=build_default_tool_registry()),
        answer_generator=StubAnswerGen(),
        session_store=shared_store,
    )
    res_3 = await runtime_3.run(
        AgentRunRequest(
            question="ignored",
            session_id="sess-kv-resume",
            principal_id="u1",
            continuation_token=res_2.continuation_token,
            browser_tool_receipt={
                "tool_call_id": res_2.pending_tool_call_id,
                "tool_name": "get_feature_geometry",
                "status": "succeeded",
                "output": {"feature_ref": "uf-1", "layer_ref": "ul-1", "geometry": SITE_POLYGON},
                "effect": {"status": "read_only", "state_revision": 2},
                "map_context": {
                    "ready": True,
                    "supported_tools": ["inspect_layer_features", "get_feature_geometry"],
                    "user_layers": [{"layer_ref": "ul-1", "name": "site"}],
                },
            },
        )
    )
    assert res_3.publication_state == "published"
    step2_msgs = client_3.calls[0].messages
    assert step2_msgs[: len(step1_msgs)] == step1_msgs
    assert all(CONTROLLER_PREFIX_STATE_CONTEXT_KEY not in str(m) for m in step2_msgs)


# ---------------------------------------------------------------------------
# 5. Hybrid [N Read-Only Server Tools + At Most 1 Browser Tool] Scheduling
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_controller_allows_hybrid_readonly_server_plus_single_browser_and_reorders_browser_last() -> None:
    class SideEffectInput(BaseModel):
        target: str

    base_specs = build_default_tool_registry().specs()
    registry = ToolRegistry(
        base_specs
        + (
            ToolSpec(
                name="mutate_server_state",
                description="Mutate state",
                input_model=SideEffectInput,
                provider="server",
                side_effect=True,
            ),
        )
    )
    state = ExecutableActionState.compute(
        registry=registry,
        map_context={
            "ready": True,
            "supported_tools": ["get_feature_geometry", "locate_map", "render_geojson_layer"],
        },
        selectable_evidence_ids=("ev-1",),
    )

    class SeqClient:
        def __init__(self, responses: list[ModelResponse]) -> None:
            self.responses = list(responses)
            self.calls: list[Any] = []

        async def complete(self, request):
            self.calls.append(request)
            return self.responses.pop(0)

    # 5a. Browser tool listed first + 2 read-only server tools -> ALLOWED and reordered with browser last
    hybrid_client = SeqClient(
        [
            ModelResponse(
                content=None,
                tool_calls=(
                    {"name": "get_feature_geometry", "args": {"feature_ref": "uf-1"}, "id": "b1", "type": "tool_call"},
                    {"name": "retrieve_kb", "args": {"query": "高速公路退距"}, "id": "s1", "type": "tool_call"},
                    {"name": "retrieve_kb", "args": {"query": "河道管理范围"}, "id": "s2", "type": "tool_call"},
                ),
            )
        ]
    )
    decision = await MainController(model_client=hybrid_client, tool_registry=registry).decide(
        action_state=state,
        question="查规范并读地块",
        context_summary="",
        working_evidence=(),
        observations=(),
        stage_policy=LLMStagePolicy(False, False),
    )
    assert len(hybrid_client.calls) == 1
    assert decision.tool == "retrieve_kb"
    assert [d.tool for d in decision.parallel_decisions] == [
        "retrieve_kb",
        "retrieve_kb",
        "get_feature_geometry",
    ]
    assert [d.tool_call_id for d in decision.parallel_decisions] == ["s1", "s2", "b1"]

    # 5b. 2 browser tools MUST still be rejected
    two_browser_client = SeqClient(
        [
            ModelResponse(
                content=None,
                tool_calls=(
                    {"name": "get_feature_geometry", "args": {"feature_ref": "uf-1"}, "id": "b1", "type": "tool_call"},
                    {"name": "locate_map", "args": {"longitude": 104.0, "latitude": 30.6}, "id": "b2", "type": "tool_call"},
                ),
            ),
            ModelResponse(
                content=None,
                tool_calls=(
                    {"name": "get_feature_geometry", "args": {"feature_ref": "uf-1"}, "id": "b3", "type": "tool_call"},
                ),
            ),
        ]
    )
    recovered_browser = await MainController(model_client=two_browser_client, tool_registry=registry).decide(
        action_state=state,
        question="读要素并定位",
        context_summary="",
        working_evidence=(),
        observations=(),
        stage_policy=LLMStagePolicy(False, False),
    )
    assert len(two_browser_client.calls) == 2
    assert recovered_browser.tool_call_id == "b3"

    # 5c. Server side-effect tool mixed with read-only server tool MUST still be rejected
    mixed_side_effect_client = SeqClient(
        [
            ModelResponse(
                content=None,
                tool_calls=(
                    {"name": "retrieve_kb", "args": {"query": "规范"}, "id": "s1", "type": "tool_call"},
                    {"name": "mutate_server_state", "args": {"target": "x"}, "id": "m1", "type": "tool_call"},
                ),
            ),
            ModelResponse(
                content=None,
                tool_calls=(
                    {"name": "retrieve_kb", "args": {"query": "规范"}, "id": "s2", "type": "tool_call"},
                ),
            ),
        ]
    )
    recovered_se = await MainController(model_client=mixed_side_effect_client, tool_registry=registry).decide(
        action_state=state,
        question="查询并修改",
        context_summary="",
        working_evidence=(),
        observations=(),
        stage_policy=LLMStagePolicy(False, False),
    )
    assert len(mixed_side_effect_client.calls) == 2
    assert recovered_se.tool_call_id == "s2"


@pytest.mark.asyncio
async def test_loop_and_runtime_execute_hybrid_server_parallel_then_browser_interrupt_with_settled_observations() -> None:
    store = InMemoryAgentStore()

    class StubRetrievalPort:
        def __init__(self) -> None:
            self.queries: list[str] = []

        async def retrieve(self, query):
            q_text = query.query_text
            self.queries.append(q_text)
            doc = DocumentResult(
                id=f"chunk-{len(self.queries)}",
                title=f"规范-{q_text}",
                content=f"{q_text} 退距不少于30米。",
                similarity=0.95,
                metadata={"chunk_id": f"chunk-{len(self.queries)}"},
                spatial_info=None,
                file_type="md",
                file_size=100,
                upload_time=datetime.now(),
                source_url=None,
            )
            return RetrievalResult(
                candidates=(RetrievalCandidate.from_document_result(doc),),
                embedding_available=True,
                diagnostics=RetrievalDiagnostics(keyword_count=1),
            )

        async def fetch_chunks(self, chunk_ids):
            return ()

    class HybridModelClient:
        async def complete(self, request):
            return ModelResponse(
                content=None,
                tool_calls=(
                    {"name": "get_feature_geometry", "args": {"feature_ref": "uf-site"}, "id": "call-browser", "type": "tool_call"},
                    {"name": "retrieve_kb", "args": {"query": "高速退距"}, "id": "call-kb-1", "type": "tool_call"},
                    {"name": "retrieve_kb", "args": {"query": "河道退距"}, "id": "call-kb-2", "type": "tool_call"},
                ),
            )

    port = StubRetrievalPort()
    runtime = AgentRuntime(
        retrieval_port=port,
        controller=MainController(model_client=HybridModelClient(), tool_registry=build_default_tool_registry()),
        answer_generator=SimpleNamespace(),
        session_store=store,
    )

    result = await runtime.run(
        AgentRunRequest(
            question="读取地块几何并检索高速和河道退距规范",
            session_id="sess-hybrid-rt",
            principal_id="u1",
            request_context={
                "browser_observations": {
                    "map_context": {"ready": True, "supported_tools": ["get_feature_geometry"]}
                }
            },
        )
    )

    assert result.publication_state == "tool_execution_required"
    assert result.pending_tool_call_id == "call-browser"
    assert set(port.queries) == {"高速退距", "河道退距"}

    # PendingBrowserExecution MUST already contain both settled server observations with shared batch_id
    pending = await store.get_pending_execution("u1", "sess-hybrid-rt")
    assert pending is not None
    assert pending.tool_name == "get_feature_geometry"
    assert [obs.tool_call_id for obs in pending.observations] == ["call-kb-1", "call-kb-2"]
    assert pending.observations[0].batch_id is not None
    assert pending.observations[0].batch_id == pending.observations[1].batch_id

    # Both KB retrievals must already be persisted in the session's EvidenceLedger
    session = await store.get_or_create_session("u1", "sess-hybrid-rt")
    assert len(session.evidence_ledger.all_items()) == 2


@pytest.mark.asyncio
async def test_loop_hybrid_executes_server_tools_before_browser_tool_order() -> None:
    execution_order: list[str] = []
    active_server = 0
    peak_server = 0
    both_server_active = asyncio.Event()

    class FakeHybridCtx:
        registry = build_default_tool_registry()

        def __init__(self) -> None:
            self.after_tool_calls: list[str] = []

        async def should_continue(self):
            return None

        async def project_context(self):
            return {"step": 1}

        async def decide(self, _projection):
            d1 = ControllerDecision(action="tool_call", tool="retrieve_kb", arguments={"query": "a"}, tool_call_id="s1")
            d2 = ControllerDecision(action="tool_call", tool="retrieve_kb", arguments={"query": "b"}, tool_call_id="s2")
            db = ControllerDecision(action="tool_call", tool="get_feature_geometry", arguments={"feature_ref": "uf-1"}, tool_call_id="b1")
            return ControllerDecision(
                action="tool_call",
                tool="retrieve_kb",
                arguments={"query": "a"},
                tool_call_id="s1",
                parallel_decisions=(d1, d2, db),
            )

        async def execute_tools_parallel(self, decisions):
            return list(await asyncio.gather(*(self.execute_tool(d) for d in decisions)))

        async def execute_tool(self, decision):
            nonlocal active_server, peak_server
            if decision.tool == "retrieve_kb":
                active_server += 1
                peak_server = max(peak_server, active_server)
                if active_server == 2:
                    both_server_active.set()
                await asyncio.wait_for(both_server_active.wait(), timeout=1.0)
                active_server -= 1
                execution_order.append(decision.tool_call_id)
                return SimpleNamespace(
                    terminal_error=None,
                    observation=ToolObservation(decision.tool_call_id, decision.tool, "ok", {"ok": True}),
                )
            # Browser tool MUST execute only AFTER both server tools finished and ran after_tool
            assert set(self.after_tool_calls) == {"s1", "s2"}
            execution_order.append(decision.tool_call_id)
            return SimpleNamespace(
                terminal_error=None,
                observation=ToolObservation(
                    decision.tool_call_id,
                    decision.tool,
                    "browser_execution_required",
                    {"map_action": {"type": "get_feature_geometry", "target": "map"}},
                    is_terminal=True,
                ),
            )

        async def after_tool(self, outcome):
            self.after_tool_calls.append(outcome.observation.tool_call_id)
            return None

        async def finalize_terminal(self, kind, decision, projection, tool_outcome):
            return {"terminal": kind, "tool_call_id": decision.tool_call_id}

    ctx = FakeHybridCtx()
    result = await run_agent_loop(ctx)
    assert peak_server == 2
    assert execution_order[-1] == "b1"
    assert result == {"terminal": "browser_execution_required", "tool_call_id": "b1"}


# ---------------------------------------------------------------------------
# 6. Cross-Event-Loop Safe Pooled Ollama Embedding Client
# ---------------------------------------------------------------------------


def test_ollama_embedding_client_reuses_in_same_loop_and_recreates_across_event_loops(monkeypatch) -> None:
    monkeypatch.setattr(llm_config_module.settings, "OPENAI_API_KEY", None)
    monkeypatch.setattr(llm_config_module.settings, "OLLAMA_BASE_URL", "http://127.0.0.1:11434")
    monkeypatch.setattr(llm_config_module.settings, "OLLAMA_EMBEDDING_MODEL", "qwen3-embedding:4b-q4_K_M")
    dim = llm_config_module.settings.OLLAMA_EMBEDDING_DIMENSIONS

    created_clients: list[Any] = []

    class FakeResponse:
        def __init__(self, count: int) -> None:
            self._count = count

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {"embeddings": [[0.1] * dim for _ in range(self._count)]}

    class FakeAsyncClient:
        def __init__(self, *, base_url: str, timeout: Any, limits: Any = None, trust_env: bool = False) -> None:
            self.base_url = base_url
            self.timeout = timeout
            self.limits = limits
            self.trust_env = trust_env
            self.is_closed = False
            self.loop = asyncio.get_running_loop()
            self.post_calls = 0
            created_clients.append(self)

        async def post(self, path: str, json: dict[str, Any]):
            # Assert caller never reuses a client bound to a closed/different event loop
            assert asyncio.get_running_loop() is self.loop
            assert not self.is_closed
            self.post_calls += 1
            return FakeResponse(len(json["input"]))

        async def aclose(self) -> None:
            assert asyncio.get_running_loop() is self.loop
            self.is_closed = True

    monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)

    cfg = llm_config_module.LLMConfig()

    # Loop 1: two calls MUST reuse the exact same pooled client
    async def run_in_loop_1():
        emb_1 = await cfg._get_ollama_embeddings(["文本A"])
        emb_2 = await cfg._get_ollama_embeddings(["文本B", "文本C"])
        assert len(emb_1) == 1 and len(emb_2) == 2
        assert len(created_clients) == 1
        assert created_clients[0].post_calls == 2

    asyncio.run(run_in_loop_1())

    # Loop 2 (completely new event loop): MUST detect loop change and create a fresh client safely
    async def run_in_loop_2():
        emb_3 = await cfg._get_ollama_embeddings(["文本D"])
        assert len(emb_3) == 1
        assert len(created_clients) == 2
        assert created_clients[1] is not created_clients[0]

        # Changing base_url within same loop closes old client and creates a new one
        monkeypatch.setattr(llm_config_module.settings, "OLLAMA_BASE_URL", "http://127.0.0.1:11435")
        emb_4 = await cfg._get_ollama_embeddings(["文本E"])
        assert len(emb_4) == 1
        assert len(created_clients) == 3
        assert created_clients[1].is_closed is True

        # cfg.close() closes active Ollama client cleanly
        await cfg.close()
        assert created_clients[2].is_closed is True
        assert cfg._ollama_embed_client is None

    asyncio.run(run_in_loop_2())
