"""Unit tests for parallel tool batching, prefix_state wiring, and batch_id persistence."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest

from app.services.agent.controller_protocol import ControllerDecision, ExecutableActionState
from app.services.agent.events import AgentEvent
from app.services.agent.evidence import EvidenceLedger
from app.services.agent.model_client import LLMConfigStageModelClient, ModelRequest
from app.services.agent.orchestration.browser_continuation import BrowserContinuationHandler
from app.services.agent.orchestration.tool_execution import ToolExecutionOutcome
from app.services.agent.runtime import AgentRunRequest, AgentRuntime
from app.services.agent.session import AgentSession, PendingBrowserExecution
from app.services.agent.stage_policy import LLMStagePolicy
from app.services.agent.store import InMemoryAgentStore, PostgresAgentStore
from app.services.agent.tool_runtime import ResourceFuse, RetrievalRequestConstraints, ToolCall, ToolObservation
from app.services.agent.tools import build_default_tool_registry
from app.services.agent.turn_context import TurnExecutionContext


def _make_turn_context(
    *,
    controller: Any,
    tool_execution: Any,
    session: AgentSession | None = None,
) -> TurnExecutionContext:
    store = InMemoryAgentStore()
    sess = session or AgentSession(
        principal_id="u1",
        session_id="s1",
        evidence_ledger=EvidenceLedger(session_id="s1"),
    )
    runtime = AgentRuntime(
        retrieval_port=SimpleNamespace(),
        controller=controller,
        answer_generator=SimpleNamespace(),
        session_store=store,
    )
    return TurnExecutionContext(
        runtime=runtime,
        request=AgentRunRequest(question="测试问题", session_id="s1", principal_id="u1"),
        session=sess,
        turn_id="turn-1",
        trace_id="trace-1",
        question="测试问题",
        effective_request_context={},
        reviewer_enabled=False,
        thinking=False,
        retrieval_constraints=RetrievalRequestConstraints(),
        max_steps=8,
        max_elapsed_seconds=60.0,
        initial_steps=0,
        main_model_name=None,
        fuse=ResourceFuse(max_steps=8, max_elapsed_seconds=60.0),
        registry=build_default_tool_registry(),
        tool_execution=tool_execution,
        stage_policy=LLMStagePolicy(user_thinking=False, endpoint_supports_reasoning=False),
        provider_health={},
    )


@pytest.mark.asyncio
async def test_execute_tools_parallel_assigns_shared_batch_id_while_single_tool_keeps_none() -> None:
    class FakeToolExecution:
        async def execute(self, *, turn_id: str, session_id: str, trace_id: str, call: Any) -> ToolExecutionOutcome:
            if call.tool_call_id == "none-obs":
                return ToolExecutionOutcome(
                    call=ToolCall(call.tool_call_id, call.tool, dict(call.arguments)),
                    observation=None,
                    events=(),
                    terminal_error="resource_fuse",
                )
            return ToolExecutionOutcome(
                call=ToolCall(call.tool_call_id, call.tool, dict(call.arguments)),
                observation=ToolObservation(
                    tool_call_id=call.tool_call_id,
                    tool_name=call.tool,
                    status="ok",
                    payload={"evidence_ids": [f"ev-{call.tool_call_id}"]},
                    arguments=dict(call.arguments),
                ),
                events=(
                    AgentEvent(
                        event_type="tool_completed",
                        session_id=session_id,
                        turn_id=turn_id,
                        trace_id=trace_id,
                        payload={"tool_call_id": call.tool_call_id, "tool_name": call.tool},
                    ),
                ),
            )

    ctx = _make_turn_context(controller=SimpleNamespace(), tool_execution=FakeToolExecution())

    d1 = ControllerDecision(action="tool_call", tool="retrieve_kb", arguments={"query": "a"}, tool_call_id="c1")
    d2 = ControllerDecision(action="tool_call", tool="retrieve_kb", arguments={"query": "b"}, tool_call_id="c2")
    d_none = ControllerDecision(action="tool_call", tool="retrieve_kb", arguments={"query": "c"}, tool_call_id="none-obs")

    outcomes = await ctx.execute_tools_parallel([d1, d2, d_none])
    assert len(outcomes) == 3
    assert outcomes[0].observation is not None
    assert outcomes[1].observation is not None
    assert outcomes[2].observation is None

    batch_1 = outcomes[0].observation.batch_id
    assert isinstance(batch_1, str) and batch_1.startswith("batch-") and len(batch_1) > len("batch-")
    assert outcomes[1].observation.batch_id == batch_1

    for outcome in outcomes:
        if outcome.observation is not None:
            await ctx.after_tool(outcome)

    single_outcome = await ctx.execute_tool(
        ControllerDecision(action="tool_call", tool="retrieve_kb", arguments={"query": "single"}, tool_call_id="c-single")
    )
    assert single_outcome.observation is not None
    assert single_outcome.observation.batch_id is None
    await ctx.after_tool(single_outcome)

    outcomes_2 = await ctx.execute_tools_parallel([d1, d2])
    batch_2 = outcomes_2[0].observation.batch_id
    assert isinstance(batch_2, str) and batch_2.startswith("batch-")
    assert batch_2 != batch_1
    assert outcomes_2[1].observation.batch_id == batch_2

    assert [obs.batch_id for obs in ctx.observations] == [batch_1, batch_1, None]


@pytest.mark.asyncio
async def test_turn_context_decide_passes_same_prefix_state_across_steps() -> None:
    seen_prefix_states: list[dict[str, Any]] = []

    class PrefixAwareController:
        async def decide(self, *, prefix_state: dict[str, Any], observations, **kwargs):
            seen_prefix_states.append(prefix_state)
            prefix_state["step_count"] = len(seen_prefix_states)
            return ControllerDecision(
                action="direct_answer",
                answer="ok",
                tool_call_id=f"ctrl-{len(seen_prefix_states)}",
            )

    ctx = _make_turn_context(controller=PrefixAwareController(), tool_execution=SimpleNamespace())
    snapshot = SimpleNamespace(snapshot_id="snap-1")
    action_state = ExecutableActionState.compute(
        registry=ctx.registry,
        map_context=None,
        identity_resolution=None,
        has_evidence=False,
        selectable_evidence_ids=(),
        provider_health={},
    )
    proj = SimpleNamespace(
        user_question="问题",
        conversation_text="",
        working_evidence=(),
    )
    turn_projection = SimpleNamespace(
        controller_projection=proj,
        action_state=action_state,
        controller_snapshot=snapshot,
    )

    await ctx.decide(turn_projection)
    await ctx.decide(turn_projection)

    assert len(seen_prefix_states) == 2
    assert seen_prefix_states[0] is seen_prefix_states[1]
    assert seen_prefix_states[0] is ctx._controller_prefix_state
    assert seen_prefix_states[0]["step_count"] == 2

    class LegacyControllerWithoutPrefixState:
        async def decide(self, *, question: str, observations):
            return ControllerDecision(action="direct_answer", answer=question, tool_call_id="legacy-1")

    legacy_ctx = _make_turn_context(
        controller=LegacyControllerWithoutPrefixState(),
        tool_execution=SimpleNamespace(),
    )
    legacy_decision = await legacy_ctx.decide(turn_projection)
    assert legacy_decision.action == "direct_answer"


@pytest.mark.asyncio
async def test_observation_batch_id_roundtrips_through_store_and_browser_continuation() -> None:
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
            if "INSERT INTO geoai_pending_browser_executions" in str(sql):
                self.saved = dict(params)
                return FakeResult()
            if "UPDATE geoai_pending_browser_executions" in str(sql) and "RETURNING token" in str(sql):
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

    manager = FakePostgresManager()
    store = PostgresAgentStore(manager=manager)
    pending = PendingBrowserExecution(
        token="tok-batch-1",
        question="继续定位",
        turn_id="turn-1",
        trace_id="trace-1",
        tool_call_id="browser-1",
        tool_name="locate_map",
        observations=(
            ToolObservation(
                tool_call_id="p1",
                tool_name="retrieve_kb",
                status="ok",
                payload={"evidence_ids": ["e1"]},
                batch_id="batch-abc123def456",
            ),
            ToolObservation(
                tool_call_id="p2",
                tool_name="query_geospatial_data",
                status="ok",
                payload={"evidence_ids": ["e2"]},
                batch_id="batch-abc123def456",
            ),
        ),
        request_context={},
        reviewer_enabled=False,
        thinking=False,
        max_steps=8,
        steps_used=2,
        max_elapsed_seconds=60.0,
        retrieval_constraints=None,
        main_model_name=None,
        session_id="sess-batch",
    )

    await store.save_pending_execution("principal-1", pending)
    raw_saved = json.loads(manager.session.saved["observations"])
    assert raw_saved[0]["batch_id"] == "batch-abc123def456"
    assert raw_saved[1]["batch_id"] == "batch-abc123def456"

    recovered = await store.get_pending_execution("principal-1", "sess-batch")
    assert recovered is not None
    assert recovered.observations[0].batch_id == "batch-abc123def456"
    assert recovered.observations[1].batch_id == "batch-abc123def456"

    # BrowserContinuationHandler preserves prior observation batch_ids and defaults new receipt batch_id to None
    session = AgentSession(
        principal_id="principal-1",
        session_id="sess-batch",
        evidence_ledger=EvidenceLedger(session_id="sess-batch"),
    )
    handler = BrowserContinuationHandler(store)
    resumed = await handler.resume(
        session=session,
        principal_id="principal-1",
        session_id="sess-batch",
        pending=recovered,
        continuation_token="tok-batch-1",
        receipt={
            "tool_call_id": "browser-1",
            "tool_name": "locate_map",
            "status": "succeeded",
            "output": {"ok": True},
        },
    )
    assert [obs.batch_id for obs in resumed.observations] == [
        "batch-abc123def456",
        "batch-abc123def456",
        None,
    ]

    # Legacy rows without batch_id must deserialize with batch_id=None
    legacy_rows = [
        {
            "__pending_type__": "ToolObservation",
            "tool_call_id": "legacy-call-1",
            "tool_name": "retrieve_kb",
            "status": "ok",
            "payload": {"evidence_ids": ["e-legacy"]},
            "is_terminal": False,
        }
    ]
    manager.session.saved["observations"] = json.dumps(legacy_rows, ensure_ascii=False)
    recovered_legacy = await store.get_pending_execution("principal-1", "sess-batch")
    assert recovered_legacy is not None
    assert recovered_legacy.observations[0].batch_id is None


@pytest.mark.asyncio
async def test_model_client_passes_parallel_tool_calls_true_when_requested(monkeypatch) -> None:
    from langchain_core.messages import AIMessage
    from app.core.config import settings

    monkeypatch.setattr(settings, "LLM_PROVIDER", "deepseek")
    monkeypatch.setattr(settings, "DEEPSEEK_API_KEY", "test-key")

    tools = (
        {
            "type": "function",
            "function": {
                "name": "retrieve_kb",
                "description": "search knowledge base",
                "parameters": {"type": "object", "properties": {"query": {"type": "string"}}},
            },
        },
    )

    # 1. Raw chat_completion_raw path
    class FakeRawLLM:
        supports_reasoning = False

        def __init__(self) -> None:
            self.raw_calls: list[dict[str, Any]] = []

        async def chat_completion_raw(self, **kwargs):
            self.raw_calls.append(kwargs)
            return SimpleNamespace(
                content=None,
                tool_calls=[
                    SimpleNamespace(
                        id="raw-1",
                        function=SimpleNamespace(name="retrieve_kb", arguments='{"query":"a"}'),
                    ),
                    SimpleNamespace(
                        id="raw-2",
                        function=SimpleNamespace(name="retrieve_kb", arguments='{"query":"b"}'),
                    ),
                ],
            )

    raw_llm = FakeRawLLM()
    raw_client = LLMConfigStageModelClient(raw_llm)
    raw_resp = await raw_client.complete(
        ModelRequest(
            stage="controller",
            messages=({"role": "user", "content": "问题"},),
            tools=tools,
            parallel_tool_calls=True,
        )
    )
    assert raw_llm.raw_calls[0]["parallel_tool_calls"] is True
    assert len(raw_resp.tool_calls) == 2

    # 2. Bound chat_model_factory path
    bind_calls: list[dict[str, Any]] = []

    class FakeBoundModel:
        async def ainvoke(self, messages):
            return AIMessage(
                content="",
                tool_calls=[
                    {"name": "retrieve_kb", "args": {"query": "a"}, "id": "b1", "type": "tool_call"},
                    {"name": "retrieve_kb", "args": {"query": "b"}, "id": "b2", "type": "tool_call"},
                ],
            )

    class FakeChatModel:
        def __init__(self, **kwargs):
            pass

        def bind_tools(self, bound_tools, **kwargs):
            bind_calls.append(kwargs)
            return FakeBoundModel()

    bound_client = LLMConfigStageModelClient(
        SimpleNamespace(supports_reasoning=False),
        chat_model_factory=lambda **kwargs: FakeChatModel(**kwargs),
    )
    bound_resp = await bound_client.complete(
        ModelRequest(
            stage="controller",
            messages=({"role": "user", "content": "问题"},),
            tools=tools,
            parallel_tool_calls=True,
        )
    )
    assert bind_calls[0]["parallel_tool_calls"] is True
    assert len(bound_resp.tool_calls) == 2
