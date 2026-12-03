"""Regression tests for Thesis P0 Agent Loop, Reviewer & Multi-Constraint Fixes."""

from __future__ import annotations

from dataclasses import replace
import json
from typing import Any

import pytest

from app.services.agent.answer_generator import (
    AnswerGenerator,
    AnswerUnit,
    GeneratedAnswer,
)
from app.services.agent.context.budget import (
    ContextBudgetConfig,
    ContextBudgetManager,
    StageBudget,
)
from app.services.agent.context.engine import ContextEngine
from app.services.agent.contracts import EvidenceItem, FrozenEvidenceSnapshot
from app.services.agent.controller import MainController
from app.services.agent.controller_protocol import ExecutableActionState
from app.services.agent.event_projection import public_event_payload, tool_result_summary
from app.services.agent.evidence import EvidenceLedger
from app.services.agent.model_client import ModelResponse
from app.services.agent.orchestration.browser_continuation import BrowserContinuationHandler
from app.services.agent.orchestration.context_projector import ContextProjector
from app.services.agent.orchestration.reviewer_pipeline import ReviewerPipeline
from app.services.agent.reviewer import GroundingReviewer, build_answer_repair_scope
from app.services.agent.runtime import AgentRunRequest, AgentRuntime
from app.services.agent.session import InMemoryAgentSessionStore, PendingBrowserExecution
from app.services.agent.stage_policy import LLMStagePolicy
from app.services.agent.store import InMemoryAgentStore
from app.services.agent.tool_runtime import ToolCall, ToolObservation, ToolRuntime
from app.services.agent.tools import build_default_tool_registry
from app.services.rag.contracts import (
    RetrievalCandidate,
    RetrievalDiagnostics,
    RetrievalProvenance,
    RetrievalResult,
)


def _make_evidence_item(
    *,
    evidence_id: str,
    citation_id: str,
    title: str,
    text: str,
    source: str = "postgres",
    evidence_class: str = "KB_FACT",
    score: float = 0.9,
) -> EvidenceItem:
    return EvidenceItem(
        evidence_id=evidence_id,
        citation_id=citation_id,
        session_id="sess-p0",
        first_turn_id="turn-1",
        chunk_id=f"chunk-{citation_id}",
        document_id=f"doc-{citation_id}" if evidence_class == "KB_FACT" else None,
        title=title,
        text=text,
        score=score,
        metadata={},
        source=source,
        match_type="keyword",
        content_hash=f"hash-{evidence_id}",
        evidence_class=evidence_class,
        support_scope="EXECUTION_CLAIM" if evidence_class == "EXECUTION_RECEIPT" else "BUSINESS_CLAIM",
    )


def _make_mixed_snapshot() -> FrozenEvidenceSnapshot:
    kb = _make_evidence_item(
        evidence_id="ev-kb",
        citation_id="E1",
        title="公路安全保护条例第十一条",
        text="高速公路建筑控制区不少于30米。",
        source="kb",
        evidence_class="KB_FACT",
    )
    spatial = _make_evidence_item(
        evidence_id="ev-spatial",
        citation_id="E2",
        title="PostGIS spatial_overlay",
        text='{"overlap_area_m2": 3002.7, "net_usable_area_m2": 8969.71}',
        source="postgis",
        evidence_class="SPATIAL_FACT",
    )
    receipt = _make_evidence_item(
        evidence_id="ev-receipt",
        citation_id="E3",
        title="Browser GIS render_geojson_layer receipt",
        text='{"status": "succeeded"}',
        source="browser_gis",
        evidence_class="EXECUTION_RECEIPT",
    )
    return FrozenEvidenceSnapshot(
        snapshot_id="snap-mixed",
        session_id="sess-p0",
        turn_id="turn-1",
        items=(kb, spatial, receipt),
    )


# ---------------------------------------------------------------------------
# Pillar 1: Reviewer error feedback, downgrade->repair, ContextProjector/AnswerGenerator, TimeoutError
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_reviewer_passes_validation_error_into_attempt_2_and_recovers() -> None:
    snapshot = _make_mixed_snapshot()

    class SequenceClient:
        def __init__(self) -> None:
            self.calls = []
            self.responses = [
                # Missing unit u2 -> genuine structural corruption
                ModelResponse(
                    content=json.dumps(
                        {
                            "verdict": "SUPPORTED",
                            "findings": [{"unit_id": "u1", "status": "SUPPORTED", "citations": ["E1"]}],
                        }
                    )
                ),
                # Attempt 2 fixes missing unit u2
                ModelResponse(
                    content=json.dumps(
                        {
                            "verdict": "SUPPORTED",
                            "findings": [
                                {"unit_id": "u1", "status": "SUPPORTED", "citations": ["E1"]},
                                {"unit_id": "u2", "status": "SUPPORTED", "citations": ["E2"]},
                            ],
                        }
                    )
                ),
            ]

        async def complete(self, request):
            self.calls.append(request)
            return self.responses.pop(0)

    client = SequenceClient()
    reviewer = GroundingReviewer(model_client=client)
    answer = GeneratedAnswer(
        kind="knowledge_answer",
        answer="退距30米。\n\n压占3002.7平方米。",
        citations=("E1", "E2"),
        units=(
            AnswerUnit(unit_id="u1", text="退距30米。", citations=("E1",)),
            AnswerUnit(unit_id="u2", text="压占3002.7平方米。", citations=("E2",)),
        ),
    )

    result = await reviewer.review(
        question="合规结论是什么？",
        answer=answer,
        snapshot=snapshot,
        stage_policy=LLMStagePolicy(False, False),
    )

    assert result.verdict == "SUPPORTED"
    assert len(client.calls) == 2
    assert len(client.calls[1].messages) == 3
    assert "Protocol Correction Required" in client.calls[1].messages[-1]["content"]
    assert "every answer unit" in client.calls[1].messages[-1]["content"]


@pytest.mark.asyncio
async def test_reviewer_structural_corruption_still_raises_after_retry() -> None:
    snapshot = _make_mixed_snapshot()

    class BadClient:
        def __init__(self) -> None:
            self.calls = []

        async def complete(self, request):
            self.calls.append(request)
            # Duplicate unit_id u1 -> unrecoverable structural corruption
            return ModelResponse(
                content=json.dumps(
                    {
                        "verdict": "SUPPORTED",
                        "findings": [
                            {"unit_id": "u1", "status": "SUPPORTED", "citations": ["E1"]},
                            {"unit_id": "u1", "status": "SUPPORTED", "citations": ["E1"]},
                        ],
                    }
                )
            )

    client = BadClient()
    reviewer = GroundingReviewer(model_client=client)
    answer = GeneratedAnswer(
        kind="knowledge_answer",
        answer="退距30米。\n\n压占3002.7平方米。",
        citations=("E1", "E2"),
        units=(
            AnswerUnit(unit_id="u1", text="退距30米。", citations=("E1",)),
            AnswerUnit(unit_id="u2", text="压占3002.7平方米。", citations=("E2",)),
        ),
    )

    with pytest.raises(ValueError, match="invalid structured output"):
        await reviewer.review(
            question="合规结论是什么？",
            answer=answer,
            snapshot=snapshot,
            stage_policy=LLMStagePolicy(False, False),
        )
    assert len(client.calls) == 2


@pytest.mark.asyncio
async def test_reviewer_downgrades_receipt_only_and_citation_mismatch_into_repair_loop() -> None:
    snapshot = _make_mixed_snapshot()

    class ReviewModelClient:
        def __init__(self) -> None:
            self.calls = []
            self.responses = [
                # Review 1: u2 cites receipt E3 -> downgraded to UNSUPPORTED + verdict="needs_repair"
                ModelResponse(
                    content=json.dumps(
                        {
                            "verdict": "SUPPORTED",
                            "findings": [
                                {"unit_id": "u1", "status": "SUPPORTED", "citations": ["E1"]},
                                {"unit_id": "u2", "status": "SUPPORTED", "citations": ["E3"]},
                            ],
                        }
                    )
                ),
                # Review 2 after repair: u2 now cites E2 (SPATIAL_FACT) -> SUPPORTED
                ModelResponse(
                    content=json.dumps(
                        {
                            "verdict": "SUPPORTED",
                            "findings": [
                                {"unit_id": "u1", "status": "SUPPORTED", "citations": ["E1"]},
                                {"unit_id": "u2", "status": "SUPPORTED", "citations": ["E2"]},
                            ],
                        }
                    )
                ),
            ]

        async def complete(self, request):
            self.calls.append(request)
            return self.responses.pop(0)

    class RepairAnswerClient:
        def __init__(self) -> None:
            self.calls = []

        async def complete(self, request):
            self.calls.append(request)
            return ModelResponse(
                content=json.dumps(
                    {
                        "kind": "knowledge_answer",
                        "units": [
                            {"unit_id": "u1", "text": "高速公路退距不少于30米。", "citations": ["E1"]},
                            {"unit_id": "u2", "text": "压占面积为3002.7平方米。", "citations": ["E2"]},
                        ],
                    },
                    ensure_ascii=False,
                )
            )

    engine = ContextEngine()
    review_frame = engine.build_frame(
        session_id="sess-p0",
        principal_id="u1",
        question="合规结论？",
        events=(),
        working_evidence=(),
    )
    reviewer = GroundingReviewer(model_client=ReviewModelClient())
    ans_gen = AnswerGenerator(model_client=RepairAnswerClient())
    pipeline = ReviewerPipeline(reviewer=reviewer, answer_generator=ans_gen, context_engine=engine)
    events = []

    async def append_event(ev):
        events.append(ev)

    async def save_snapshot(snap, stage):
        return None

    async def is_cancelled():
        return False

    draft_v1 = GeneratedAnswer(
        kind="knowledge_answer",
        answer="高速公路退距不少于30米。\n\n压占面积为3002.7平方米。",
        citations=("E1", "E3"),
        units=(
            AnswerUnit(unit_id="u1", text="高速公路退距不少于30米。", citations=("E1",)),
            AnswerUnit(unit_id="u2", text="压占面积为3002.7平方米。", citations=("E3",)),
        ),
    )

    outcome = await pipeline.run(
        enabled=True,
        question="合规结论？",
        answer=draft_v1,
        snapshot=snapshot,
        review_frame=review_frame,
        stage_policy=LLMStagePolicy(False, False),
        model_name=None,
        principal_id="u1",
        session_id="sess-p0",
        turn_id="turn-1",
        trace_id="trace-1",
        append_event=append_event,
        save_snapshot=save_snapshot,
        is_cancelled=is_cancelled,
    )

    assert outcome.terminal_state is None
    assert outcome.review.verdict == "SUPPORTED"
    assert outcome.answer.citations == ("E1", "E2")
    scope_event = next(ev for ev in events if ev.event_type == "answer_repair_scope_created")
    editable_u2 = scope_event.payload["editable_units"][0]
    assert set(editable_u2["allowed_evidence_ids"]) == {"E1", "E2"}
    assert "E3" not in editable_u2["allowed_evidence_ids"]


def test_build_answer_repair_scope_allows_non_receipt_snapshot_items_and_excludes_receipts() -> None:
    snapshot = _make_mixed_snapshot()
    answer = GeneratedAnswer(
        kind="knowledge_answer",
        answer="条文依据。\n\n空间结论。",
        citations=("E1", "E3"),
        units=(
            AnswerUnit(unit_id="u1", text="条文依据。", citations=("E1",)),
            AnswerUnit(unit_id="u2", text="空间结论。", citations=("E3",)),
        ),
    )
    review = replace(
        type("R", (), {})(),
    ) if False else None
    from app.services.agent.reviewer import ReviewFinding, ReviewResult

    review = ReviewResult(
        verdict="needs_repair",
        findings=(
            ReviewFinding(unit_id="u1", status="SUPPORTED", citations=("E1",)),
            ReviewFinding(unit_id="u2", status="UNSUPPORTED", citations=("E3",)),
        ),
    )
    scope = build_answer_repair_scope(answer, review, snapshot)
    assert scope["immutable_units"] == ["u1"]
    assert set(scope["editable_units"][0]["allowed_evidence_ids"]) == {"E1", "E2"}
    assert "E3" not in scope["editable_units"][0]["allowed_evidence_ids"]


@pytest.mark.asyncio
async def test_context_projector_and_answer_generator_surface_evidence_class_and_receipt_guidance() -> None:
    store = InMemoryAgentSessionStore()
    session = store.get_or_create("u1", "sess-proj")
    kb = _make_evidence_item(
        evidence_id="ev-kb",
        citation_id="E1",
        title="公路条例",
        text="高速公路退距30米",
        source="kb",
        evidence_class="KB_FACT",
    )
    receipt = _make_evidence_item(
        evidence_id="ev-rcpt",
        citation_id="E2",
        title="Browser GIS receipt",
        text='{"status":"succeeded"}',
        source="browser_gis",
        evidence_class="EXECUTION_RECEIPT",
    )
    session.evidence_ledger._items[kb.evidence_id] = kb
    session.evidence_ledger._items[receipt.evidence_id] = receipt
    session.evidence_ledger._working_by_turn["turn-1"] = [kb.evidence_id, receipt.evidence_id]

    projector = ContextProjector(ContextEngine())
    proj = projector.project_controller(
        session=session,
        principal_id="u1",
        turn_id="turn-1",
        question="退距是多少？",
        request_context={},
        registry=build_default_tool_registry(),
        provider_health={},
        reviewer_enabled=False,
    )
    by_id = {d["evidence_id"]: d for d in proj.working_evidence_dicts}
    assert by_id["ev-kb"]["evidence_class"] == "KB_FACT"
    assert by_id["ev-kb"]["source"] == "kb"
    assert by_id["ev-kb"]["is_active"] is True
    assert by_id["ev-rcpt"]["evidence_class"] == "EXECUTION_RECEIPT"
    assert by_id["ev-rcpt"]["source"] == "browser_gis"

    class CaptureClient:
        def __init__(self) -> None:
            self.calls = []

        async def complete(self, request):
            self.calls.append(request)
            return ModelResponse(
                content='{"kind":"knowledge_answer","units":[{"unit_id":"u1","text":"退距30米。","citations":["E1"]}]}'
            )

    client = CaptureClient()
    generator = AnswerGenerator(model_client=client)
    snapshot = FrozenEvidenceSnapshot(
        snapshot_id="snap-1",
        session_id="sess-proj",
        turn_id="turn-1",
        items=(kb, receipt),
    )
    await generator.generate(
        question="退距是多少？",
        snapshot=snapshot,
        stage_policy=LLMStagePolicy(False, False),
    )
    sys_msg = client.calls[0].messages[0]["content"]
    user_msg = client.calls[0].messages[1]["content"]
    assert "Never cite EXECUTION_RECEIPT (source=browser_gis) alone" in sys_msg
    assert "evidence_class=KB_FACT; source=kb" in user_msg
    assert "evidence_class=EXECUTION_RECEIPT; source=browser_gis" in user_msg


@pytest.mark.asyncio
@pytest.mark.parametrize("timeout_stage", ["repair", "review_2"])
async def test_reviewer_pipeline_maps_timeout_in_repair_and_review2_to_resource_fuse_and_audits_errors(
    timeout_stage: str,
) -> None:
    from app.services.agent.reviewer import ReviewFinding, ReviewResult

    snapshot = _make_mixed_snapshot()
    engine = ContextEngine()
    review_frame = engine.build_frame(
        session_id="sess-to",
        principal_id="u1",
        question="合规结论？",
        events=(),
        working_evidence=(),
    )
    draft_v1 = GeneratedAnswer(
        kind="knowledge_answer",
        answer="初稿。",
        citations=("E1",),
        units=(AnswerUnit(unit_id="u1", text="初稿。", citations=("E1",)),),
    )

    class StubReviewer:
        def __init__(self) -> None:
            self.calls = 0

        async def review(self, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return ReviewResult(
                    verdict="UNSUPPORTED",
                    findings=(ReviewFinding(unit_id="u1", status="UNSUPPORTED", citations=("E1",)),),
                )
            if timeout_stage == "review_2":
                raise TimeoutError("review_2 secret_timeout_detail")
            return ReviewResult(
                verdict="SUPPORTED",
                findings=(ReviewFinding(unit_id="u1", status="SUPPORTED", citations=("E1",)),),
            )

    class StubAnswerGenerator:
        async def generate_repair(self, **kwargs):
            if timeout_stage == "repair":
                raise TimeoutError("repair secret_timeout_detail")
            return GeneratedAnswer(
                kind="knowledge_answer",
                answer="修复稿。",
                citations=("E1",),
                units=(AnswerUnit(unit_id="u1", text="修复稿。", citations=("E1",)),),
            )

    pipeline = ReviewerPipeline(
        reviewer=StubReviewer(),
        answer_generator=StubAnswerGenerator(),
        context_engine=engine,
    )
    events = []

    async def append_event(ev):
        events.append(ev)

    async def save_snapshot(snap, stage):
        return None

    async def is_cancelled():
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
        session_id="sess-to",
        turn_id="turn-1",
        trace_id="trace-1",
        append_event=append_event,
        save_snapshot=save_snapshot,
        is_cancelled=is_cancelled,
    )

    assert outcome.terminal_state == "resource_fuse"
    audit_events = [ev for ev in events if ev.event_type == "review_failure_audited"]
    assert len(audit_events) == 1
    assert "secret_timeout_detail" in audit_events[0].payload["error_detail"]
    # Public projection hides internal audit events and keeps safe_error on public events
    assert public_event_payload("review_failure_audited", audit_events[0].payload) == {}
    for ev in events:
        if ev.event_type in {"review_completed", "answer_repair_completed"}:
            assert "secret_timeout_detail" not in str(public_event_payload(ev.event_type, ev.payload))


# ---------------------------------------------------------------------------
# Pillar 2: Context truncation (600 chars, 12000 budget, SPATIAL_FACT priority),
#           PendingBrowserExecution.arguments, Controller post-render dedup
# ---------------------------------------------------------------------------


def test_context_engine_and_budget_preserve_600_char_excerpt_12000_budget_and_spatial_priority() -> None:
    cfg = ContextBudgetConfig()
    assert cfg.controller.max_tokens == 12000

    long_table_text = ("| 等级 | 退距(m) |\n|---|---|\n" + "| 高速公路 | 30 |\n" * 20)
    assert len(long_table_text) > 250
    engine = ContextEngine()
    frame = engine.build_frame(
        session_id="sess-ctx",
        principal_id="u1",
        question="退距要求",
        events=(),
        working_evidence=(
            {
                "evidence_id": "ev-kb-1",
                "citation_id": "E1",
                "title": "条文表",
                "excerpt": long_table_text,
                "score": 0.91,
                "evidence_class": "KB_FACT",
                "source": "kb",
                "is_active": True,
            },
            {
                "evidence_id": "ev-sp-1",
                "citation_id": "E2",
                "title": "PostGIS overlay",
                "excerpt": '{"overlap_area_m2": 1200}',
                "score": 1.0,
                "evidence_class": "SPATIAL_FACT",
                "source": "postgis",
                "is_active": True,
            },
        ),
    )
    proj_by_id = {item["evidence_id"]: item for item in frame.evidence_catalog}
    assert len(proj_by_id["ev-kb-1"]["excerpt"]) > 200
    assert len(proj_by_id["ev-kb-1"]["excerpt"]) <= 600
    assert proj_by_id["ev-kb-1"]["is_active"] is True
    assert proj_by_id["ev-kb-1"]["score"] == 0.91
    assert proj_by_id["ev-kb-1"]["evidence_class"] == "KB_FACT"
    assert proj_by_id["ev-sp-1"]["evidence_class"] == "SPATIAL_FACT"

    # Under tight controller budget, active SPATIAL_FACT must NOT be evicted before old unused KB hits
    tight_mgr = ContextBudgetManager(
        config=ContextBudgetConfig(
            controller=StageBudget(max_tokens=450, system_reserve=20, generation_reserve=20)
        )
    )
    old_kb_items = [
        {
            "evidence_id": f"ev-old-{i}",
            "title": f"Old KB {i}",
            "excerpt": "冗余旧条文内容 " * 15,
            "score": 0.4 + i * 0.01,
            "evidence_class": "KB_FACT",
            "source": "kb",
            "is_active": True,
        }
        for i in range(10)
    ]
    spatial_item = {
        "evidence_id": "ev-spatial-new",
        "title": "PostGIS spatial_overlay",
        "excerpt": '{"overlap_area_m2": 3002.7}',
        "score": 1.0,
        "evidence_class": "SPATIAL_FACT",
        "source": "postgis",
        "is_active": True,
    }
    res = tight_mgr.trim_controller_context(
        question="计算压占面积",
        conversation_lines=[],
        working_evidence=[*old_kb_items, spatial_item],
        evidence_catalog=[*old_kb_items, spatial_item],
        tool_contracts_text="",
    )
    selected_ids = [item["evidence_id"] for item in res.evidence_catalog]
    assert "ev-spatial-new" in selected_ids
    assert selected_ids[0] == "ev-spatial-new"


@pytest.mark.asyncio
async def test_pending_browser_execution_preserves_arguments_across_resume() -> None:
    store = InMemoryAgentStore()
    render_args = {
        "geometry_ref": "geom_03",
        "name": "[压占冲突] 京昆高速",
        "style": {"stroke": {"color": "#dc2626", "width": 2}, "fill": {"color": "#ef4444", "opacity": 0.45}},
    }

    class ResumeAwareController:
        def __init__(self) -> None:
            self.seen_observations: list[Any] = []

        async def decide(self, **kwargs):
            observations = kwargs.get("observations") or ()
            self.seen_observations = list(observations)
            if not observations:
                return ToolCall(
                    tool_call_id="call-render-1",
                    name="render_geojson_layer",
                    arguments=render_args,
                )
            ev_id = observations[-1].payload["evidence_id"]
            return ToolCall(
                tool_call_id="call-compose",
                name="compose_answer",
                arguments={"answer_kind": "knowledge_answer", "selected_evidence_ids": [ev_id]},
            )

    class StubAnswerGen:
        async def generate(self, **kwargs):
            return GeneratedAnswer(
                kind="knowledge_answer",
                answer="已渲染图层。",
                citations=("E1",),
                units=(AnswerUnit(unit_id="u1", text="已渲染图层。", citations=("E1",)),),
            )

    ctrl = ResumeAwareController()
    runtime = AgentRuntime(
        retrieval_port=None,
        controller=ctrl,
        answer_generator=StubAnswerGen(),
        session_store=store,
    )
    session = await store.get_or_create_session("u1", "sess-args")
    session.geometry_store.put(
        {"type": "Polygon", "coordinates": [[[104.0, 30.0], [104.1, 30.0], [104.1, 30.1], [104.0, 30.0]]]},
    )
    # Put 3 entries so geom_03 exists
    session.geometry_store.put({"type": "Point", "coordinates": [104.0, 30.0]})
    session.geometry_store.put(
        {"type": "Polygon", "coordinates": [[[104.0, 30.0], [104.1, 30.0], [104.1, 30.1], [104.0, 30.0]]]}
    )

    interrupt = await runtime.run(
        AgentRunRequest(
            question="渲染压占冲突区",
            session_id="sess-args",
            principal_id="u1",
            request_context={
                "browser_observations": {
                    "map_context": {"ready": True, "supported_tools": ["render_geojson_layer"]}
                }
            },
        )
    )
    assert interrupt.publication_state == "tool_execution_required"
    pending = await store.get_pending_execution("u1", "sess-args")
    assert pending is not None
    assert pending.arguments["geometry_ref"] == "geom_03"
    assert pending.arguments["name"] == "[压占冲突] 京昆高速"

    resumed = await runtime.run(
        AgentRunRequest(
            question="ignored",
            session_id="sess-args",
            principal_id="u1",
            continuation_token=interrupt.continuation_token,
            browser_tool_receipt={
                "tool_call_id": interrupt.pending_tool_call_id,
                "tool_name": "render_geojson_layer",
                "status": "succeeded",
                "output": {"layer_ref": "ul-1"},
                "effect": {"status": "applied", "state_revision": 2},
                "map_context": {"ready": True, "supported_tools": ["render_geojson_layer"]},
            },
        )
    )
    assert resumed.publication_state == "published"
    assert ctrl.seen_observations[-1].status == "browser_succeeded"
    assert ctrl.seen_observations[-1].arguments["geometry_ref"] == "geom_03"
    assert ctrl.seen_observations[-1].arguments["name"] == "[压占冲突] 京昆高速"


@pytest.mark.asyncio
async def test_controller_rejects_duplicate_identical_post_render_spatial_call_and_recovers() -> None:
    render_args = {
        "geometry_ref": "geom_01",
        "name": "[管控带] 京昆高速",
    }
    obs_render = ToolObservation(
        tool_call_id="c-render",
        tool_name="render_geojson_layer",
        status="browser_succeeded",
        arguments=render_args,
        payload={"evidence_id": "ev-render"},
    )
    obs_kb = ToolObservation(
        tool_call_id="c-kb",
        tool_name="retrieve_kb",
        status="ok",
        arguments={"query": "高速退距"},
        payload={"evidence_ids": ["ev-kb"]},
    )

    class LoopThenComposeClient:
        def __init__(self) -> None:
            self.calls = []
            self.responses = [
                # Attempt 1 tries to repeat identical render_geojson_layer
                ModelResponse(
                    content=None,
                    tool_calls=({"name": "render_geojson_layer", "args": render_args, "id": "dup-1", "type": "tool_call"},),
                ),
                # Attempt 2 moves straight to compose_answer
                ModelResponse(
                    content=None,
                    tool_calls=(
                        {
                            "name": "compose_answer",
                            "args": {"answer_kind": "knowledge_answer", "selected_evidence_ids": ["ev-kb"]},
                            "id": "comp-1",
                            "type": "tool_call",
                        },
                    ),
                ),
            ]

        async def complete(self, request):
            self.calls.append(request)
            return self.responses.pop(0)

    registry = build_default_tool_registry()
    state = ExecutableActionState.compute(
        registry=registry,
        map_context={"ready": True, "supported_tools": ["render_geojson_layer"]},
        selectable_evidence_ids=("ev-kb",),
    )
    client = LoopThenComposeClient()
    controller = MainController(model_client=client, tool_registry=registry)

    decision = await controller.decide(
        action_state=state,
        question="完成选址合规审查并渲染",
        context_summary="",
        working_evidence=({"evidence_id": "ev-kb", "citation_id": "E1", "title": "条例", "excerpt": "30米"},),
        observations=(obs_kb, obs_render),
        stage_policy=LLMStagePolicy(False, False),
    )

    assert decision.action == "compose_answer"
    assert len(client.calls) == 2
    assert "duplicate identical render_geojson_layer" in client.calls[1].messages[-1]["content"]
    sys_prompt = client.calls[0].messages[0]["content"]
    assert "ecological_redline" in sys_prompt
    assert "spatial_overlay(intersection/difference) directly" in sys_prompt
    assert "Once render_geojson_layer returns browser_succeeded" in sys_prompt


# ---------------------------------------------------------------------------
# Pillar 3: Mixed-category GeoSQL, Guardrail EvidenceLedger, retrieve_kb limit,
#           max_steps=24, event_projection error_code
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_geosql_mixed_category_rows_keep_per_row_refs_without_mixed_collection_ref() -> None:
    class MixedExecutor:
        async def execute(self, compiled):
            return [
                {
                    "feature_code": "HW-1",
                    "category": "highway",
                    "road_class": "expressway",
                    "name": "京昆高速",
                    "geometry": {"type": "LineString", "coordinates": [[104.0, 30.0], [104.1, 30.0]]},
                },
                {
                    "feature_code": "RED-1",
                    "category": "ecological_redline",
                    "road_class": None,
                    "name": "生态保护红线",
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [[[104.0, 30.0], [104.05, 30.0], [104.05, 30.05], [104.0, 30.0]]],
                    },
                },
            ]

    ledger = EvidenceLedger(session_id="sess-mixed-geo")
    runtime = ToolRuntime(
        retrieval_port=None,
        evidence_ledger=ledger,
        geosql_executor=MixedExecutor(),
    )
    obs = await runtime.execute(
        turn_id="turn-1",
        call=ToolCall(
            tool_call_id="geo-mixed",
            name="query_geospatial_data",
            arguments={
                "operation": "select",
                "target_table": "spatial_control_features",
                "select_fields": ["feature_code", "category", "road_class", "name", "geometry"],
                "limit": 10,
            },
        ),
    )

    assert obs.status == "ok"
    result = obs.payload["result"]
    assert len(result["rows"]) == 2
    assert result["rows"][0]["geometry_ref"] == "geom_01"
    assert result["rows"][1]["geometry_ref"] == "geom_02"
    assert result["geometry_refs"] == ["geom_01", "geom_02"]
    assert "geometry_ref" not in result
    assert "geom_03" not in runtime.geometry_store


@pytest.mark.asyncio
async def test_create_buffer_guardrail_rejection_records_postgis_evidence_and_projects_error_code() -> None:
    from app.models.search_models import DocumentResult

    ledger = EvidenceLedger(session_id="sess-guard-ledger")
    doc = DocumentResult(
        id="c-std",
        title="公路安全保护条例第十一条",
        content="属于高速公路的，公路建筑控制区的范围不少于30米。",
        similarity=0.95,
        file_type="md",
        file_size=100,
        upload_time="2026-01-01T00:00:00Z",
        metadata={},
    )
    std_items = ledger.add_candidates(
        turn_id="turn-1",
        candidates=[
            RetrievalCandidate(
                chunk_id="c-std",
                document_id="d-std",
                title="公路安全保护条例第十一条",
                text="属于高速公路的，公路建筑控制区的范围不少于30米。",
                score=0.95,
                metadata={},
                provenance=RetrievalProvenance(source="kb", match_type="hybrid"),
                source_result=doc,
            )
        ],
    )
    std_ev_id = std_items[0].evidence_id

    class UnusedSpatial:
        async def create_buffer(self, **kwargs):
            raise AssertionError("PostGIS must not be called on guardrail block")

    runtime = ToolRuntime(
        retrieval_port=None,
        evidence_ledger=ledger,
        spatial_service=UnusedSpatial(),
        require_buffer_evidence=True,
    )
    line = {"type": "LineString", "coordinates": [[104.0, 30.0], [104.1, 30.0]]}

    # 1. MISSING_SOURCE_EVIDENCE_ID
    obs_missing = await runtime.execute(
        turn_id="turn-1",
        call=ToolCall("b-miss", "create_buffer", {"geometry": line, "distance_m": 30.0}),
    )
    assert obs_missing.status == "failed"
    assert obs_missing.payload["error_code"] == "MISSING_SOURCE_EVIDENCE_ID"
    assert obs_missing.payload["evidence_id"]
    assert ledger.get(obs_missing.payload["evidence_id"]).evidence_class == "SPATIAL_FACT"
    assert tool_result_summary("create_buffer", obs_missing)["error_code"] == "MISSING_SOURCE_EVIDENCE_ID"

    # 2. INVALID_SOURCE_EVIDENCE_ID
    obs_invalid = await runtime.execute(
        turn_id="turn-1",
        call=ToolCall("b-inv", "create_buffer", {"geometry": line, "distance_m": 30.0, "source_evidence_id": "bad-id"}),
    )
    assert obs_invalid.status == "failed"
    assert obs_invalid.payload["error_code"] == "INVALID_SOURCE_EVIDENCE_ID"
    assert ledger.get(obs_invalid.payload["evidence_id"]).source == "postgis"
    assert tool_result_summary("create_buffer", obs_invalid)["error_code"] == "INVALID_SOURCE_EVIDENCE_ID"

    # 3. PARAMETER_NOT_GROUNDED_IN_EVIDENCE (88m)
    obs_ungrounded = await runtime.execute(
        turn_id="turn-1",
        call=ToolCall("b-88", "create_buffer", {"geometry": line, "distance_m": 88.0, "source_evidence_id": std_ev_id}),
    )
    assert obs_ungrounded.status == "failed"
    assert obs_ungrounded.payload["error_code"] == "PARAMETER_NOT_GROUNDED_IN_EVIDENCE"
    ev_88 = ledger.get(obs_ungrounded.payload["evidence_id"])
    assert ev_88 is not None
    assert ev_88.evidence_class == "SPATIAL_FACT"
    assert "88.0" in ev_88.text
    assert "PARAMETER_NOT_GROUNDED_IN_EVIDENCE" in ev_88.text
    # Can freeze the guardrail rejection evidence into FrozenEvidenceSnapshot
    snap = ledger.freeze(turn_id="turn-1", evidence_ids=[std_ev_id, ev_88.evidence_id])
    assert ev_88.evidence_id in snap.evidence_ids
    assert tool_result_summary("create_buffer", obs_ungrounded)["error_code"] == "PARAMETER_NOT_GROUNDED_IN_EVIDENCE"

    # Also verify denied status preserves error_code in tool_result_summary
    denied_obs = ToolObservation(
        tool_call_id="d1",
        tool_name="create_buffer",
        status="denied",
        payload={"error_code": "POLICY_DENIED"},
    )
    denied_summary = tool_result_summary("create_buffer", denied_obs)
    assert denied_summary["error_code"] == "POLICY_DENIED"
    assert denied_summary["error"]["code"] == "TOOL_INVALID_ARGUMENTS"


@pytest.mark.asyncio
async def test_retrieve_kb_soft_loop_limit_and_max_steps_24_and_create_buffer_spec() -> None:
    req = AgentRunRequest(question="test", session_id="s1", principal_id="u1")
    assert req.max_steps == 24

    buf_spec = build_default_tool_registry().get("create_buffer")
    assert "ecological_redline" in buf_spec.avoid_when
    assert "spatial_overlay" in buf_spec.avoid_when

    class EmptyRetrievalPort:
        def __init__(self) -> None:
            self.calls = 0

        async def retrieve(self, query):
            self.calls += 1
            return RetrievalResult(
                candidates=(),
                embedding_available=True,
                diagnostics=RetrievalDiagnostics(vector_count=0, keyword_count=0),
            )

    port = EmptyRetrievalPort()
    ledger = EvidenceLedger(session_id="sess-loop")
    runtime = ToolRuntime(retrieval_port=port, evidence_ledger=ledger)

    for idx in range(6):
        ok_obs = await runtime.execute(
            turn_id="turn-1",
            call=ToolCall(f"kb-{idx}", "retrieve_kb", {"query": f"查询-{idx}"}),
        )
        assert ok_obs.status == "ok"

    limited_obs = await runtime.execute(
        turn_id="turn-1",
        call=ToolCall("kb-7", "retrieve_kb", {"query": "查询-7"}),
    )
    assert limited_obs.status == "failed"
    assert limited_obs.payload["error_code"] == "RETRIEVE_KB_LOOP_LIMIT"
    assert "RETRIEVE_KB_LOOP_LIMIT" in limited_obs.payload["error"]
    assert port.calls == 6

    # A new turn gets a fresh budget
    next_turn_obs = await runtime.execute(
        turn_id="turn-2",
        call=ToolCall("kb-t2", "retrieve_kb", {"query": "新轮次查询"}),
    )
    assert next_turn_obs.status == "ok"
    assert port.calls == 7
