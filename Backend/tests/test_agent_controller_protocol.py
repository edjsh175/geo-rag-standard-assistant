"""Unit tests for GeoAI Controller Protocol, Executable Action Surface, and Direct Answer."""

from __future__ import annotations

import pytest

from app.services.agent.context.engine import ContextEngine, extract_previous_turn_runtime_facts
from app.services.agent.context.frame import ContextFrame
from app.services.agent.controller import MainController
from app.services.agent.controller_protocol import (
    CLARIFY_ACTION,
    COMPOSE_ANSWER_ACTION,
    DIRECT_ANSWER_ACTION,
    TOOL_CALL_ACTION,
    ControllerDecision,
    ExecutableActionState,
    build_controller_decision_schema,
    validate_controller_decision_payload,
)
from app.services.agent.events import AgentEvent
from app.services.agent.identity import EntityCandidateRef, IdentityResolution
from app.services.agent.model_client import ModelResponse
from app.services.agent.runtime import AgentRunRequest, AgentRuntime
from app.services.agent.stage_policy import LLMStagePolicy
from app.services.agent.tools import build_default_tool_registry, executable_tool_names


class FakeModelClient:
    def __init__(self, response: ModelResponse) -> None:
        self.response = response
        self.calls = []

    async def complete(self, request):
        self.calls.append(request)
        return self.response


def test_legacy_controller_wire_is_rejected_instead_of_normalized():
    registry = build_default_tool_registry()
    state = ExecutableActionState.compute(registry=registry)

    with pytest.raises(ValueError, match="unknown action"):
        validate_controller_decision_payload(
            {"name": "retrieve_kb", "arguments": {"query": "规划"}},
            state=state,
            registry=registry,
            tool_call_id="legacy-call",
        )


def test_executable_action_state_dynamic_surface():
    registry = build_default_tool_registry()

    # 1. 2D map ready with user vector layers
    map_context_2d = {
        "ready": True,
        "dimension": "2d",
        "supported_tools": [
            "locate_map",
            "set_layer_visibility",
            "import_vector_dataset",
            "set_vector_style",
            "fit_vector_layer",
            "inspect_layer_features",
            "get_feature_geometry",
        ],
    }
    state_2d = ExecutableActionState.compute(
        registry=registry,
        map_context=map_context_2d,
    )
    assert "locate_map" in state_2d.available_capabilities
    assert "import_vector_dataset" in state_2d.available_capabilities
    assert "retrieve_kb" in state_2d.available_capabilities  # non-browser tool always kept
    assert DIRECT_ANSWER_ACTION in state_2d.available_control_actions
    assert COMPOSE_ANSWER_ACTION in state_2d.available_control_actions
    assert CLARIFY_ACTION not in state_2d.available_control_actions  # resolved identity

    # Region-scoped catalogue is executable only when an authoritative
    # active_region is present in the admitted map context.
    assert "list_applicable_standards" not in state_2d.available_capabilities

    map_context_2d_with_region = {
        **map_context_2d,
        "active_region": {"adcode": "510000", "name": "四川省"},
    }
    state_2d_with_region = ExecutableActionState.compute(
        registry=registry,
        map_context=map_context_2d_with_region,
    )
    assert "list_applicable_standards" in state_2d_with_region.available_capabilities

    # 2. 3D map ready: only supports locate_map and set_layer_visibility
    map_context_3d = {
        "ready": True,
        "dimension": "3d",
        "supported_tools": ["locate_map", "set_layer_visibility"],
    }
    state_3d = ExecutableActionState.compute(
        registry=registry,
        map_context=map_context_3d,
        identity_resolution=IdentityResolution(
            status="ambiguous",
            candidate_refs=(
                EntityCandidateRef("entity:chengdu", "成都市"),
                EntityCandidateRef("entity:chengdu-county", "成都县"),
            ),
        ),
    )
    assert "locate_map" in state_3d.available_capabilities
    assert "set_layer_visibility" in state_3d.available_capabilities
    assert "import_vector_dataset" not in state_3d.available_capabilities
    assert "set_vector_style" not in state_3d.available_capabilities
    assert CLARIFY_ACTION in state_3d.available_control_actions  # ambiguous identity exposed


def test_clarify_requires_runtime_entity_candidates_not_status_or_free_text():
    registry = build_default_tool_registry()
    unresolved_without_candidates = ExecutableActionState.compute(
        registry=registry,
        identity_resolution=IdentityResolution(status="unresolved"),
    )
    assert CLARIFY_ACTION not in unresolved_without_candidates.available_control_actions

    ambiguous_with_one_candidate = ExecutableActionState.compute(
        registry=registry,
        identity_resolution=IdentityResolution(
            status="ambiguous",
            candidate_refs=(EntityCandidateRef("entity:one", "唯一候选"),),
        ),
    )
    assert CLARIFY_ACTION not in ambiguous_with_one_candidate.available_control_actions

    valid_identity = IdentityResolution(
        status="ambiguous",
        candidate_refs=(
            EntityCandidateRef("entity:a", "候选A"),
            EntityCandidateRef("entity:b", "候选B"),
        ),
    )
    state = ExecutableActionState.compute(
        registry=registry,
        identity_resolution=valid_identity,
    )
    assert CLARIFY_ACTION in state.available_control_actions
    with pytest.raises(ValueError, match="must be an empty object"):
        validate_controller_decision_payload(
            {"action": "clarify", "arguments": {"question": "模型自造问题"}},
            state=state,
            registry=registry,
            tool_call_id="clarify-invalid",
        )

    # 3. Map not ready: no browser tools
    map_context_not_ready = {"ready": False}
    state_not_ready = ExecutableActionState.compute(
        registry=registry,
        map_context=map_context_not_ready,
    )
    assert "locate_map" not in state_not_ready.available_capabilities
    assert "retrieve_kb" in state_not_ready.available_capabilities


def test_build_controller_decision_schema():
    registry = build_default_tool_registry()
    state = ExecutableActionState.compute(registry=registry)
    specs = registry.specs_for(state.available_capabilities)
    capability_schemas = {spec.name: spec.input_schema for spec in specs}

    schema = build_controller_decision_schema(
        capability_schemas=capability_schemas,
        allowed_control_actions=list(state.available_control_actions),
        allowed_answer_kinds=list(state.allowed_answer_kinds),
    )
    assert "oneOf" in schema
    actions_in_schema = {
        branch["properties"]["action"].get("const") for branch in schema["oneOf"]
    }
    assert COMPOSE_ANSWER_ACTION in actions_in_schema
    assert DIRECT_ANSWER_ACTION in actions_in_schema
    assert TOOL_CALL_ACTION in actions_in_schema


def test_validate_direct_answer_payload():
    registry = build_default_tool_registry()
    state = ExecutableActionState.compute(registry=registry)

    # Valid direct answer
    decision = validate_controller_decision_payload(
        {"action": "direct_answer", "answer": "这是关于刚才操作步骤的说明。"},
        state=state,
        registry=registry,
        tool_call_id="call-123",
    )
    assert decision.action == DIRECT_ANSWER_ACTION
    assert decision.answer == "这是关于刚才操作步骤的说明。"
    assert decision.arguments == {}

    # Reject empty answer
    with pytest.raises(ValueError, match="answer must be a non-empty string"):
        validate_controller_decision_payload(
            {"action": "direct_answer", "answer": "   "},
            state=state,
            registry=registry,
            tool_call_id="call-123",
        )

    # Reject bare protocol token disguised as answer
    with pytest.raises(ValueError, match="bare protocol identifier"):
        validate_controller_decision_payload(
            {"action": "direct_answer", "answer": "retrieve_kb"},
            state=state,
            registry=registry,
            tool_call_id="call-123",
        )


def test_validate_compose_answer_payload():
    registry = build_default_tool_registry()
    state = ExecutableActionState.compute(
        registry=registry,
        selectable_evidence_ids=("ev-1", "ev-2"),
        evidence_id_aliases={"E44": "ev-1", "E45": "ev-2"},
    )

    # Valid compose_answer with explicit evidence ids
    decision = validate_controller_decision_payload(
        {
            "action": "compose_answer",
            "arguments": {
                "answer_kind": "knowledge_answer",
                "selected_evidence_ids": ["ev-1", "ev-2"],
                "answer_mode": "full",
            },
        },
        state=state,
        registry=registry,
        tool_call_id="compose-1",
    )
    assert decision.action == COMPOSE_ANSWER_ACTION
    assert decision.arguments["selected_evidence_ids"] == ["ev-1", "ev-2"]

    # Server-issued citation ids are accepted at the model boundary and
    # canonicalized before the decision reaches Runtime.
    alias_decision = validate_controller_decision_payload(
        {
            "action": "compose_answer",
            "arguments": {
                "answer_kind": "knowledge_answer",
                "selected_evidence_ids": ["E44", "E45"],
            },
        },
        state=state,
        registry=registry,
        tool_call_id="compose-alias",
    )
    assert alias_decision.arguments["selected_evidence_ids"] == ["ev-1", "ev-2"]

    # Reject knowledge_answer without selected_evidence_ids
    with pytest.raises(ValueError, match="selected_evidence_ids must be a non-empty array"):
        validate_controller_decision_payload(
            {
                "action": "compose_answer",
                "arguments": {
                    "answer_kind": "knowledge_answer",
                    "selected_evidence_ids": [],
                },
            },
            state=state,
            registry=registry,
            tool_call_id="compose-1",
        )


def test_context_frame_role_projections():
    frame = ContextFrame.create(
        session={"session_id": "sess-1"},
        user_question="成都市青羊区规划指标",
        spatial={"dimension": "2d", "center": [104.06, 30.67]},
        conversation=[{"role": "user", "text": "成都市青羊区规划指标"}],
        working_evidence=[
            {"evidence_id": "ev-1", "citation_id": "E1", "title": "规划标准", "excerpt": "指标规定容积率"}
        ],
        runtime_facts={"dialogue_focus": "青羊区"},
    )

    # 1. for_controller
    proj_ctrl = frame.for_controller(
        tool_contracts_text="- retrieve_kb",
        tool_names="retrieve_kb",
        available_capabilities=("retrieve_kb",),
        available_control_actions=("compose_answer", "direct_answer"),
    )
    assert proj_ctrl.user_question == "成都市青羊区规划指标"
    assert "user: 成都市青羊区规划指标" in proj_ctrl.conversation_text
    assert len(proj_ctrl.working_evidence) == 1
    assert "retrieve_kb" in proj_ctrl.available_capabilities

    # 2. for_retrieval
    proj_retrieval = frame.for_retrieval(resolved_query="成都市青羊区控制性详细规划指标")
    assert proj_retrieval.resolved_query == "成都市青羊区控制性详细规划指标"
    assert proj_retrieval.semantic_context == "青羊区"

    # 3. for_answer
    proj_answer = frame.for_answer(resolved_goal="说明青羊区规划指标")
    assert proj_answer.resolved_goal == "说明青羊区规划指标"
    assert len(proj_answer.citable_evidence) == 1

    # 4. for_reviewer
    proj_reviewer = frame.for_reviewer(candidate_answer="青羊区容积率指标如下...")
    assert proj_reviewer.candidate_answer == "青羊区容积率指标如下..."
    assert len(proj_reviewer.citable_evidence) == 1


def test_previous_turn_runtime_facts_extraction():
    events = [
        AgentEvent(event_type="user_message", session_id="s1", turn_id="t1", payload={"text": "你好"}),
        AgentEvent(event_type="controller_decision", session_id="s1", turn_id="t1", payload={"action": "locate_map", "tool_name": "locate_map"}),
        AgentEvent(event_type="tool_started", session_id="s1", turn_id="t1", payload={"tool_name": "locate_map", "tool_call_id": "c1"}),
        AgentEvent(event_type="tool_completed", session_id="s1", turn_id="t1", payload={"tool_name": "locate_map", "tool_call_id": "c1", "status": "ok"}),
        AgentEvent(event_type="publication_completed", session_id="s1", turn_id="t1", payload={"state": "grounded"}),
    ]
    facts = extract_previous_turn_runtime_facts(events)
    assert facts["turn_id"] == "t1"
    assert facts["controller_actions"] == ["locate_map"]
    assert len(facts["tool_calls"]) == 1
    assert facts["tool_calls"][0]["status"] == "ok"
    assert facts["publication_state"] == "grounded"


@pytest.mark.asyncio
async def test_runtime_executes_direct_answer_action():
    client = FakeModelClient(
        ModelResponse(
            content=None,
            tool_calls=(
                {
                    "name": "direct_answer",
                    "args": {"answer": "我刚才已经将地图定位到天府广场。"},
                    "id": "call-direct-runtime",
                    "type": "tool_call",
                },
            ),
        )
    )
    controller = MainController(
        model_client=client,
        tool_registry=build_default_tool_registry(),
    )
    from app.services.agent.session import InMemoryAgentSessionStore

    runtime = AgentRuntime(
        controller=controller,
        retrieval_port=None,
        session_store=InMemoryAgentSessionStore(),
        answer_generator=None,
    )
    result = await runtime.run(
        AgentRunRequest(question="你刚才做了什么？", session_id="s1", principal_id="u1")
    )
    assert result.publication_state == "published"
    assert result.answer.answer == "我刚才已经将地图定位到天府广场。"
    assert result.published_result.visible_text == "我刚才已经将地图定位到天府广场。"
    assert result.frozen_evidence is None
    # Verify events include controller_decision and publication_completed
    event_types = [ev.event_type for ev in result.events]
    assert "controller_decision" in event_types
    assert "publication_completed" in event_types
    assert "tool_started" not in event_types  # direct_answer does not start a tool


@pytest.mark.asyncio
async def test_direct_answer_never_invokes_reviewer_even_when_enabled():
    class FailingReviewer:
        async def review(self, **kwargs):
            raise AssertionError("direct_answer must bypass reviewer")

    client = FakeModelClient(
        ModelResponse(
            content=None,
            tool_calls=(
                {
                    "name": "direct_answer",
                    "args": {"answer": "你好，我可以直接回答这个问题。"},
                    "id": "call-direct-review",
                    "type": "tool_call",
                },
            ),
        )
    )
    controller = MainController(
        model_client=client,
        tool_registry=build_default_tool_registry(),
    )
    from app.services.agent.session import InMemoryAgentSessionStore

    runtime = AgentRuntime(
        controller=controller,
        retrieval_port=None,
        session_store=InMemoryAgentSessionStore(),
        answer_generator=None,
        reviewer=FailingReviewer(),
    )
    result = await runtime.run(
        AgentRunRequest(
            question="你好",
            session_id="s-direct-review",
            principal_id="u1",
            reviewer_enabled=True,
        )
    )

    assert result.publication_state == "published"
    assert result.answer.kind == "direct_answer"


def test_executable_action_state_zero_evidence_blocks_knowledge_answer():
    registry = build_default_tool_registry()
    state = ExecutableActionState.compute(
        registry=registry,
        selectable_evidence_ids=(),
    )
    assert state.has_evidence is False
    assert len(state.selectable_evidence_ids) == 0
    assert state.allowed_answer_kinds == ("limitation_or_clarification",)
    assert "compose_answer" not in state.available_control_actions


def test_validator_rejects_hallucinated_evidence_id():
    from app.services.agent.controller_protocol import ControllerOutputError

    registry = build_default_tool_registry()
    state = ExecutableActionState.compute(
        registry=registry,
        selectable_evidence_ids=("ev-1", "ev-2"),
    )
    with pytest.raises(ControllerOutputError, match="selected evidence 'ev-ghost' is not selectable"):
        validate_controller_decision_payload(
            {
                "action": "compose_answer",
                "arguments": {
                    "answer_kind": "knowledge_answer",
                    "selected_evidence_ids": ["ev-1", "ev-ghost"],
                },
            },
            registry=registry,
            tool_call_id="call-test",
            state=state,
        )


def test_validator_rejects_evidence_outside_empty_authority_set_even_for_manual_state():
    from app.services.agent.controller_protocol import ControllerOutputError

    registry = build_default_tool_registry()
    state = ExecutableActionState(
        available_capabilities=frozenset(),
        available_control_actions=frozenset({"compose_answer"}),
        allowed_answer_kinds=("knowledge_answer",),
        selectable_evidence_ids=frozenset(),
        has_evidence=False,
    )

    with pytest.raises(ControllerOutputError, match="selected evidence 'ev-ghost' is not selectable"):
        validate_controller_decision_payload(
            {
                "action": "compose_answer",
                "arguments": {
                    "answer_kind": "knowledge_answer",
                    "selected_evidence_ids": ["ev-ghost"],
                },
            },
            registry=registry,
            tool_call_id="call-empty-authority",
            state=state,
        )


def test_dynamic_tool_surface_provider_health():
    registry = build_default_tool_registry()

    # When PostgreSQL/KB is degraded, retrieve_kb is excluded
    state_kb_down = ExecutableActionState.compute(
        registry=registry,
        provider_health={"kb": "degraded"},
    )
    assert "retrieve_kb" not in state_kb_down.available_capabilities

    # When PostGIS is unhealthy, spatial tools are excluded
    state_postgis_down = ExecutableActionState.compute(
        registry=registry,
        provider_health={"postgis": "unhealthy"},
    )
    assert "query_spatial_relation" not in state_postgis_down.available_capabilities
    assert "spatial_overlay" not in state_postgis_down.available_capabilities
    assert "query_geospatial_data" not in state_postgis_down.available_capabilities


@pytest.mark.asyncio
async def test_controller_direct_evidence_selection_without_retrieval():
    from datetime import datetime
    from app.models.search_models import DocumentResult
    from app.services.agent.evidence import EvidenceLedger
    from app.services.agent.runtime import GeneratedAnswer
    from app.services.agent.session import InMemoryAgentSessionStore
    from app.services.rag.contracts import RetrievalCandidate

    store = InMemoryAgentSessionStore()
    session = store.get_or_create(
        session_id="session-historical",
        principal_id="user:test",
    )
    # Populate historical evidence into ledger
    cand = RetrievalCandidate.from_document_result(
        DocumentResult(
            id="chunk-hist-1",
            title="土地整治规划",
            content="土地整治规划指标：耕地保有量不少于100万亩。",
            similarity=0.95,
            metadata={"chunk_id": "chunk-hist-1", "document_name": "土地整治规划"},
            spatial_info=None,
            file_type="pdf",
            file_size=0,
            upload_time=datetime.now(),
            source_url=None,
        )
    )
    ev_item = session.evidence_ledger.add_candidates(
        turn_id="turn-old",
        candidates=[cand],
    )[0]

    class HistoricalDirectComposeController:
        async def decide(self, **kwargs):
            # Model directly chooses compose_answer using historical evidence
            return ControllerDecision(
                action="compose_answer",
                arguments={"selected_evidence_ids": [ev_item.evidence_id]},
            )

    class FakeAnswerGenerator:
        async def generate(self, **kwargs):
            return GeneratedAnswer(
                kind="knowledge_answer",
                answer="根据土地整治规划，耕地保有量不少于100万亩。",
                citations=("E1",),
                units=(),
            )

    class MockRetrievalPort:
        def __init__(self):
            self.calls = 0

        async def retrieve(self, *args, **kwargs):
            self.calls += 1
            return []

    mock_retrieval = MockRetrievalPort()
    runtime = AgentRuntime(
        controller=HistoricalDirectComposeController(),
        retrieval_port=mock_retrieval,
        session_store=store,
        answer_generator=FakeAnswerGenerator(),
    )

    result = await runtime.run(
        AgentRunRequest(
            question="耕地保有量是多少？",
            session_id="session-historical",
            principal_id="user:test",
        )
    )

    assert result.publication_state == "published"
    assert "100万亩" in result.answer.answer
    assert result.frozen_evidence is not None
    assert result.frozen_evidence.items[0].evidence_id == ev_item.evidence_id
    # Assert retrieve_kb was NEVER called!
    assert mock_retrieval.calls == 0


def test_i06_validator_rejects_unknown_top_level_properties() -> None:
    """requirement I-06: Deterministic validator must reject unexpected top-level properties (additionalProperties: false)."""
    from app.services.agent.controller_protocol import ControllerOutputError

    registry = build_default_tool_registry()
    state = ExecutableActionState.compute(
        registry=registry,
        selectable_evidence_ids=("ev-1",),
    )
    with pytest.raises(ControllerOutputError, match="unexpected top-level property 'extra_payload'"):
        validate_controller_decision_payload(
            {
                "action": "compose_answer",
                "arguments": {
                    "answer_kind": "knowledge_answer",
                    "selected_evidence_ids": ["ev-1"],
                },
                "extra_payload": "hack",
            },
            registry=registry,
            tool_call_id="call-extra-key",
            state=state,
        )


def test_i05_controller_output_error_single_authority() -> None:
    """requirement I-05: ControllerOutputError must be single-authority imported from controller_protocol."""
    import app.services.agent.controller as controller_mod
    import app.services.agent.controller_protocol as protocol_mod

    assert controller_mod.ControllerOutputError is protocol_mod.ControllerOutputError


def test_i01_context_frame_holds_identity_resolution() -> None:
    """requirement I-01: ContextFrame must hold and expose server-authoritative IdentityResolution."""
    from app.services.agent.context.frame import ContextFrame
    from app.services.agent.identity import EntityCandidateRef, IdentityResolution

    identity = IdentityResolution(
        status="ambiguous",
        candidate_refs=(
            EntityCandidateRef(entity_ref="ent-1", display_name="成都市"),
            EntityCandidateRef(entity_ref="ent-2", display_name="成华区"),
        ),
    )
    frame = ContextFrame.create(identity_resolution=identity)
    assert frame.identity_resolution is identity
    assert frame.identity_state is identity
    assert frame.identity_resolution.requires_confirmation is True


def test_render_geojson_layer_is_exposed_only_when_active_browser_runtime_declares_it() -> None:
    registry = build_default_tool_registry()
    no_map = executable_tool_names(registry, None, {})
    map_3d = executable_tool_names(registry, {"ready": True, "supported_tools": ["locate_map"]}, {})
    map_2d = executable_tool_names(registry, {"ready": True, "supported_tools": ["locate_map", "render_geojson_layer"]}, {})

    assert "render_geojson_layer" not in no_map
    assert "render_geojson_layer" not in map_3d
    assert "render_geojson_layer" in map_2d
    assert "create_buffer" in no_map


@pytest.mark.asyncio
async def test_runtime_routes_compose_answer_limitation_with_empty_evidence_to_limitation() -> None:
    from datetime import datetime
    from app.models.search_models import DocumentResult
    from app.services.agent.controller_protocol import ControllerDecision
    from app.services.agent.session import InMemoryAgentSessionStore
    from app.services.rag.contracts import RetrievalCandidate

    store = InMemoryAgentSessionStore()
    session = store.get_or_create(session_id="s-empty-limitation", principal_id="u1")
    cand = RetrievalCandidate.from_document_result(
        DocumentResult(
            id="chunk-mianyang-1",
            title="成都市河道管理条例实施办法",
            content="成都市行政区域内河道适用本办法。",
            similarity=0.80,
            metadata={"chunk_id": "chunk-mianyang-1"},
            spatial_info=None,
            file_type="md",
            file_size=0,
            upload_time=datetime.now(),
            source_url=None,
        )
    )
    session.evidence_ledger.add_candidates(turn_id="turn-prev", candidates=[cand])

    class LimitationComposeController:
        async def decide(self, **kwargs):
            return ControllerDecision(
                action="compose_answer",
                arguments={"answer_kind": "limitation_or_clarification", "selected_evidence_ids": []},
            )

    runtime = AgentRuntime(
        controller=LimitationComposeController(),
        retrieval_port=None,
        session_store=store,
        answer_generator=None,
    )
    result = await runtime.run(
        AgentRunRequest(
            question="绵阳市适用什么地方河道标准？",
            session_id="s-empty-limitation",
            principal_id="u1",
        )
    )
    assert result.publication_state == "limitation"
    assert result.frozen_evidence is None


def test_controller_decision_parallel_decisions_contract() -> None:
    d1 = ControllerDecision(action="tool_call", tool="retrieve_kb", arguments={"query": "A"}, tool_call_id="c1")
    d2 = ControllerDecision(action="tool_call", tool="retrieve_kb", arguments={"query": "B"}, tool_call_id="c2")
    assert d1.parallel_decisions == ()
    parent = ControllerDecision(
        action="tool_call",
        tool="retrieve_kb",
        arguments={"query": "A"},
        tool_call_id="c1",
        parallel_decisions=(d1, d2),
    )
    assert parent.parallel_decisions == (d1, d2)
