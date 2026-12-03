"""Unit and integration tests for the native async Agent loop and Stream 4 contracts."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from types import SimpleNamespace
from typing import Any

import pytest

from app.models.search_models import DocumentResult
from app.services.agent.answer_generator import GeneratedAnswer
from app.services.agent.controller_protocol import ControllerDecision
from app.services.agent.event_projection import public_event_payload
from app.services.agent.events import AgentEvent
from app.services.agent.loop import run_agent_loop
from app.services.agent.runtime import AgentRunRequest, AgentRuntime
from app.services.agent.session import InMemoryAgentSessionStore
from app.services.agent.store import InMemoryAgentStore, PostgresAgentStore
from app.services.agent.tool_runtime import ToolCall, ToolObservation
from app.services.rag.contracts import (
    RetrievalCandidate,
    RetrievalDiagnostics,
    RetrievalQuery,
    RetrievalResult,
)


@dataclass
class _Outcome:
    observation: ToolObservation | None = None
    terminal_error: str | None = None


class _FakeLoopContext:
    def __init__(
        self,
        *,
        decisions: list[Any],
        tool_handler=None,
        parallel_handler=None,
        control_handler=None,
        should_continue_handler=None,
        after_tool_handler=None,
    ) -> None:
        self._decisions = list(decisions)
        self._tool_handler = tool_handler
        self._parallel_handler = parallel_handler
        self._control_handler = control_handler
        self._should_continue_handler = should_continue_handler
        self._after_tool_handler = after_tool_handler
        self.projections: list[dict[str, Any]] = []
        self.executed_tools: list[str] = []
        self.parallel_batches: list[list[str]] = []
        self.finalized: list[tuple[str, Any, Any, Any]] = []

    async def should_continue(self) -> str | None:
        if self._should_continue_handler is not None:
            return await self._should_continue_handler(len(self.projections))
        return None

    async def project_context(self) -> dict[str, Any]:
        projection = {"step": len(self.projections) + 1}
        self.projections.append(projection)
        return projection

    async def decide(self, projection: Any) -> Any:
        assert projection is self.projections[-1]
        return self._decisions.pop(0)

    async def execute_tool(self, decision: Any) -> _Outcome:
        tool_name = getattr(decision, "tool", None) or getattr(decision, "name", "")
        self.executed_tools.append(tool_name)
        if self._tool_handler is not None:
            return await self._tool_handler(decision)
        return _Outcome(
            observation=ToolObservation(
                tool_call_id=decision.tool_call_id or "call-1",
                tool_name=tool_name,
                status="ok",
                payload={"evidence_ids": ["ev-1"]},
                arguments=dict(getattr(decision, "arguments", {}) or {}),
            )
        )

    async def execute_tools_parallel(self, decisions: tuple[Any, ...]) -> list[_Outcome]:
        self.parallel_batches.append([d.tool for d in decisions])
        if self._parallel_handler is not None:
            return await self._parallel_handler(decisions)
        return list(await asyncio.gather(*(self.execute_tool(d) for d in decisions)))

    async def after_tool(self, outcome: _Outcome) -> str | None:
        if self._after_tool_handler is not None:
            return await self._after_tool_handler(outcome)
        return None

    async def handle_control(self, decision: Any, projection: Any) -> str | None:
        if self._control_handler is not None:
            return await self._control_handler(decision, projection)
        return str(getattr(decision, "action", None) or getattr(decision, "name", ""))

    async def finalize_terminal(
        self,
        kind: str,
        decision: Any,
        projection: Any,
        tool_outcome: Any,
    ) -> dict[str, Any]:
        self.finalized.append((kind, decision, projection, tool_outcome))
        return {"terminal": kind, "decision": decision, "tool_outcome": tool_outcome}


@pytest.mark.asyncio
async def test_loop_single_tool_then_compose_answer() -> None:
    ctx = _FakeLoopContext(
        decisions=[
            ControllerDecision(
                action="tool_call",
                tool="retrieve_kb",
                arguments={"query": "成都规划"},
                tool_call_id="c1",
            ),
            ControllerDecision(
                action="compose_answer",
                arguments={"answer_kind": "knowledge_answer", "selected_evidence_ids": ["ev-1"]},
                tool_call_id="c2",
            ),
        ]
    )

    result = await run_agent_loop(ctx)

    assert result["terminal"] == "compose_answer"
    assert ctx.executed_tools == ["retrieve_kb"]
    assert ctx.parallel_batches == []
    assert len(ctx.projections) == 2


@pytest.mark.asyncio
async def test_loop_executes_parallel_read_only_tools_concurrently() -> None:
    active = 0
    peak = 0
    both_running = asyncio.Event()

    async def parallel_tool(decision):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        if active == 2:
            both_running.set()
        await asyncio.wait_for(both_running.wait(), timeout=1.0)
        active -= 1
        return _Outcome(
            observation=ToolObservation(
                tool_call_id=decision.tool_call_id,
                tool_name=decision.tool,
                status="ok",
                payload={"evidence_ids": [f"ev-{decision.tool_call_id}"]},
                arguments=dict(decision.arguments),
            )
        )

    @dataclass(frozen=True)
    class _ParallelDecision:
        action: str = "tool_call"
        tool: str | None = None
        arguments: dict[str, Any] = field(default_factory=dict)
        tool_call_id: str | None = None
        parallel_decisions: tuple[ControllerDecision, ...] = ()

    d1 = ControllerDecision(
        action="tool_call",
        tool="retrieve_kb",
        arguments={"query": "退距标准"},
        tool_call_id="p-1",
    )
    d2 = ControllerDecision(
        action="tool_call",
        tool="query_geospatial_data",
        arguments={"operation": "select", "target_table": "spatial_control_features"},
        tool_call_id="p-2",
    )

    ctx = _FakeLoopContext(
        decisions=[
            _ParallelDecision(parallel_decisions=(d1, d2)),
            ControllerDecision(
                action="compose_answer",
                arguments={"answer_kind": "knowledge_answer", "selected_evidence_ids": ["ev-p-1"]},
                tool_call_id="c-final",
            ),
        ],
        tool_handler=parallel_tool,
    )

    result = await run_agent_loop(ctx)

    assert peak == 2
    assert ctx.parallel_batches == [["retrieve_kb", "query_geospatial_data"]]
    assert result["terminal"] == "compose_answer"


@pytest.mark.asyncio
@pytest.mark.parametrize("action_name", ["direct_answer", "clarify", "limitation"])
async def test_loop_handles_control_actions(action_name: str) -> None:
    ctx = _FakeLoopContext(
        decisions=[
            ControllerDecision(
                action=action_name,
                answer="hello" if action_name == "direct_answer" else None,
                arguments={"message": "none"} if action_name == "limitation" else {},
                tool_call_id=f"ctrl-{action_name}",
            )
        ]
    )

    result = await run_agent_loop(ctx)
    assert result["terminal"] == action_name
    assert ctx.executed_tools == []


@pytest.mark.asyncio
async def test_loop_retries_when_control_handler_rejects_budget() -> None:
    seen_controls: list[str] = []

    async def control_handler(decision, _projection):
        seen_controls.append(decision.tool_call_id)
        if decision.tool_call_id == "compose-too-large":
            return None
        return "compose_answer"

    ctx = _FakeLoopContext(
        decisions=[
            ControllerDecision(
                action="compose_answer",
                arguments={"selected_evidence_ids": ["ev-1", "ev-2"]},
                tool_call_id="compose-too-large",
            ),
            ControllerDecision(
                action="compose_answer",
                arguments={"selected_evidence_ids": ["ev-1"]},
                tool_call_id="compose-ok",
            ),
        ],
        control_handler=control_handler,
    )

    result = await run_agent_loop(ctx)

    assert seen_controls == ["compose-too-large", "compose-ok"]
    assert result["terminal"] == "compose_answer"
    assert len(ctx.projections) == 2


@pytest.mark.asyncio
async def test_loop_stops_on_browser_interrupt() -> None:
    async def browser_tool(decision):
        return _Outcome(
            observation=ToolObservation(
                tool_call_id=decision.tool_call_id,
                tool_name=decision.tool,
                status="browser_execution_required",
                payload={"map_action": {"type": "locate_map", "target": "browser_map"}},
                is_terminal=True,
                arguments=dict(decision.arguments),
            )
        )

    ctx = _FakeLoopContext(
        decisions=[
            ControllerDecision(
                action="tool_call",
                tool="locate_map",
                arguments={"longitude": 104.0, "latitude": 30.6},
                tool_call_id="map-1",
            )
        ],
        tool_handler=browser_tool,
    )

    result = await run_agent_loop(ctx)
    assert result["terminal"] == "browser_execution_required"
    assert result["tool_outcome"].observation.status == "browser_execution_required"


@pytest.mark.asyncio
async def test_loop_stops_on_cancellation_before_and_after_tool() -> None:
    async def cancel_before_step(_steps: int) -> str | None:
        return "cancelled"

    ctx_pre = _FakeLoopContext(decisions=[], should_continue_handler=cancel_before_step)
    res_pre = await run_agent_loop(ctx_pre)
    assert res_pre["terminal"] == "cancelled"
    assert ctx_pre.projections == []

    async def cancel_after_tool(_outcome: _Outcome) -> str | None:
        return "cancelled"

    ctx_post = _FakeLoopContext(
        decisions=[
            ControllerDecision(
                action="tool_call",
                tool="retrieve_kb",
                arguments={"query": "x"},
                tool_call_id="t1",
            )
        ],
        after_tool_handler=cancel_after_tool,
    )
    res_post = await run_agent_loop(ctx_post)
    assert res_post["terminal"] == "cancelled"


@pytest.mark.asyncio
async def test_loop_stops_on_resource_fuse() -> None:
    async def fuse_before_step(_steps: int) -> str | None:
        return "resource_fuse"

    ctx_pre = _FakeLoopContext(decisions=[], should_continue_handler=fuse_before_step)
    assert (await run_agent_loop(ctx_pre))["terminal"] == "resource_fuse"

    async def fuse_in_tool(_decision):
        return _Outcome(terminal_error="resource_fuse")

    ctx_tool = _FakeLoopContext(
        decisions=[
            ControllerDecision(
                action="tool_call",
                tool="retrieve_kb",
                arguments={"query": "x"},
                tool_call_id="t1",
            )
        ],
        tool_handler=fuse_in_tool,
    )
    assert (await run_agent_loop(ctx_tool))["terminal"] == "resource_fuse"


@pytest.mark.asyncio
async def test_runtime_wires_answer_requirements_mode_summary_and_ephemeral_deltas() -> None:
    def make_candidate() -> RetrievalCandidate:
        doc = DocumentResult(
            id="chunk-1",
            title="标准",
            content="高速公路退距不少于30米。",
            similarity=0.95,
            metadata={"chunk_id": "chunk-1"},
            spatial_info=None,
            file_type="md",
            file_size=100,
            upload_time=datetime.now(),
            source_url=None,
        )
        return RetrievalCandidate.from_document_result(doc)

    class Port:
        async def retrieve(self, query: RetrievalQuery) -> RetrievalResult:
            return RetrievalResult(
                candidates=(make_candidate(),),
                embedding_available=False,
                diagnostics=RetrievalDiagnostics(keyword_count=1),
            )

        async def fetch_chunks(self, chunk_ids):
            return [make_candidate()]

    class Controller:
        async def decide(self, *, observations, **kwargs):
            if not observations:
                return ToolCall("c1", "retrieve_kb", {"query": "高速退距"})
            assert observations[-1].arguments == {"query": "高速退距"}
            return ControllerDecision(
                action="compose_answer",
                arguments={
                    "answer_kind": "knowledge_answer",
                    "answer_mode": "partial",
                    "selected_evidence_ids": observations[-1].payload["evidence_ids"],
                    "answer_requirements": ["先给结论", "标注依据范围"],
                },
                tool_call_id="c2",
            )

    captured_calls: list[dict[str, Any]] = []

    class StreamingAnswerGenerator:
        async def generate(
            self,
            *,
            question,
            snapshot,
            stage_policy,
            conversation_summary="",
            answer_requirements=(),
            answer_mode=None,
            on_delta=None,
        ):
            captured_calls.append(
                {
                    "conversation_summary": conversation_summary,
                    "answer_requirements": answer_requirements,
                    "answer_mode": answer_mode,
                    "has_on_delta": on_delta is not None,
                }
            )
            if on_delta is not None:
                on_delta("高速公路")
                on_delta("退距30米。")
            return GeneratedAnswer(
                kind="knowledge_answer",
                answer="高速公路退距30米。",
                citations=tuple(item.citation_id for item in snapshot.items),
            )

    store = InMemoryAgentStore()
    runtime = AgentRuntime(
        retrieval_port=Port(),
        controller=Controller(),
        answer_generator=StreamingAnswerGenerator(),
        session_store=store,
    )

    frames = [
        frame
        async for frame in runtime.stream(
            AgentRunRequest(
                question="高速公路退距是多少？",
                session_id="sess-delta",
                principal_id="admin:test",
                reviewer_enabled=False,
            )
        )
    ]

    delta_events = [
        f.event for f in frames if f.event is not None and f.event.event_type == "answer_delta"
    ]
    assert [e.payload["delta"] for e in delta_events] == ["高速公路", "退距30米。"]
    assert public_event_payload("answer_delta", delta_events[0].payload) == {"delta": "高速公路"}

    persisted_events = await store.list_events("admin:test", "sess-delta")
    assert all(e.event_type != "answer_delta" for e in persisted_events)

    assert captured_calls[0]["answer_requirements"] == ("先给结论", "标注依据范围")
    assert captured_calls[0]["answer_mode"] == "partial"
    assert captured_calls[0]["has_on_delta"] is True

    # When reviewer_enabled=True, on_delta must NOT be passed
    class _Reviewer:
        async def review(self, **kwargs):
            return SimpleNamespace(verdict="SUPPORTED", findings=())

    runtime_reviewed = AgentRuntime(
        retrieval_port=Port(),
        controller=Controller(),
        answer_generator=StreamingAnswerGenerator(),
        reviewer=_Reviewer(),
        session_store=InMemoryAgentStore(),
    )
    reviewed_frames = [
        frame
        async for frame in runtime_reviewed.stream(
            AgentRunRequest(
                question="高速公路退距是多少？",
                session_id="sess-reviewed",
                principal_id="admin:test",
                reviewer_enabled=True,
            )
        )
    ]
    assert not any(
        f.event is not None and f.event.event_type == "answer_delta" for f in reviewed_frames
    )
    assert captured_calls[1]["has_on_delta"] is False


@pytest.mark.asyncio
async def test_cancellation_polling_uses_has_pending_cancellation_without_list_events() -> None:
    class _CountingStore(InMemoryAgentStore):
        def __init__(self) -> None:
            super().__init__()
            self.list_calls = 0
            self.pending_check_calls = 0

        async def list_events(self, principal_id: str, session_id: str, from_sequence: int = 0):
            self.list_calls += 1
            return await super().list_events(principal_id, session_id, from_sequence)

        async def has_pending_cancellation(
            self,
            principal_id: str,
            session_id: str,
            turn_id: str,
        ) -> bool:
            self.pending_check_calls += 1
            return await super().has_pending_cancellation(principal_id, session_id, turn_id)

    store = _CountingStore()
    runtime = AgentRuntime(
        retrieval_port=SimpleNamespace(),
        controller=SimpleNamespace(),
        answer_generator=SimpleNamespace(),
        session_store=store,
    )
    await store.get_or_create_session("u1", "s1")
    await store.append_event(
        "u1",
        AgentEvent(
            event_type="user_message",
            session_id="s1",
            turn_id="turn-1",
            payload={"text": "hi"},
        ),
    )

    assert await runtime._is_cancellation_requested("u1", "s1", "turn-1") is False
    assert store.pending_check_calls == 1
    assert store.list_calls == 0

    await runtime.request_cancellation(
        principal_id="u1",
        session_id="s1",
        turn_id="turn-1",
    )
    # Fast-path in-memory _cancelled_turns hits without even querying DB
    assert await runtime._is_cancellation_requested("u1", "s1", "turn-1") is True
    assert store.pending_check_calls == 1

    # PostgresAgentStore SQL aggregate contract check
    executed_sql: list[str] = []

    class _FakeMappings:
        def first(self):
            return {"requested_seq": 4, "cancelled_seq": 2}

    class _FakeResult:
        def mappings(self):
            return _FakeMappings()

    class _FakePGSession:
        async def execute(self, sql, params):
            executed_sql.append(str(sql))
            return _FakeResult()

    class _FakePGManager:
        postgres_sessionmaker = object()

        @asynccontextmanager
        async def get_postgres_session(self):
            yield _FakePGSession()

    pg_store = PostgresAgentStore(manager=_FakePGManager())
    assert await pg_store.has_pending_cancellation("u1", "s1", "turn-1") is True
    assert "FILTER" in executed_sql[0]

    # Legacy store without has_pending_cancellation still falls back cleanly
    legacy_store = InMemoryAgentSessionStore()
    legacy_runtime = AgentRuntime(
        retrieval_port=SimpleNamespace(),
        controller=SimpleNamespace(),
        answer_generator=SimpleNamespace(),
        session_store=legacy_store,
    )
    assert await legacy_runtime._is_cancellation_requested("u1", "missing", "turn-1") is False


@pytest.mark.asyncio
async def test_search_routes_singleton_caching_and_shutdown_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.api import search_routes
    import main as main_mod

    search_routes.reset_search_application_service_cache()
    build_count = 0

    def fake_build(**kwargs):
        nonlocal build_count
        build_count += 1
        return SimpleNamespace(
            retrieval_port=SimpleNamespace(reranker=SimpleNamespace(closed=False)),
            kwargs=kwargs,
        )

    closed_flags = {"reranker": False, "llm": False, "db": False}

    class _ClosableReranker:
        async def aclose(self) -> None:
            closed_flags["reranker"] = True

    def fake_build_with_closable(**kwargs):
        nonlocal build_count
        build_count += 1
        return SimpleNamespace(
            retrieval_port=SimpleNamespace(reranker=_ClosableReranker()),
            kwargs=kwargs,
        )

    monkeypatch.setattr(search_routes, "SearchService", lambda: SimpleNamespace(retrieval_adapter=None))
    monkeypatch.setattr(search_routes, "DocumentAssetService", lambda: SimpleNamespace())
    monkeypatch.setattr(search_routes, "DocumentContractService", lambda: SimpleNamespace())
    monkeypatch.setattr(search_routes, "DocumentRepository", lambda: SimpleNamespace())
    monkeypatch.setattr(search_routes, "_build_search_application_service", fake_build_with_closable)

    first = search_routes.get_search_application_service()
    second = search_routes.get_search_application_service()
    assert first is second
    assert build_count == 1

    async def fake_close_llm():
        closed_flags["llm"] = True

    async def fake_close_db():
        closed_flags["db"] = True

    monkeypatch.setattr(main_mod, "validate_admin_auth_configuration", lambda: None)
    monkeypatch.setattr("app.core.config.validate_cors_configuration", lambda: None)
    monkeypatch.setattr("app.core.config.validate_embedding_dimension_invariants", lambda: None)
    monkeypatch.setattr(
        main_mod.db_manager,
        "initialize",
        lambda: asyncio.sleep(0),
    )
    monkeypatch.setattr(main_mod.db_manager, "postgres_engine", None, raising=False)
    monkeypatch.setattr(main_mod.db_manager, "mysql_engine", None, raising=False)
    monkeypatch.setattr(main_mod.db_manager, "redis_client", None, raising=False)
    monkeypatch.setattr(main_mod.db_manager, "close", fake_close_db)
    monkeypatch.setattr(main_mod.llm_config, "close", fake_close_llm, raising=False)

    async with main_mod.lifespan(main_mod.app):
        assert search_routes.get_search_application_service() is first

    assert closed_flags == {"reranker": True, "llm": True, "db": True}
    search_routes.reset_search_application_service_cache()
