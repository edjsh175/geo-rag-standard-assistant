from __future__ import annotations

import pytest

from app.services.agent.controller import MainController
from app.services.agent.context.engine import ContextEngine
from app.services.agent.model_client import ModelResponse
from app.services.agent.stage_policy import LLMStagePolicy
from app.services.agent.tools import build_default_tool_registry


class FakeModelClient:
    def __init__(self, response: ModelResponse) -> None:
        self.response = response
        self.calls = []

    async def complete(self, request):
        self.calls.append(request)
        return self.response


def native_action(name: str, args: dict, *, call_id: str = "call-control") -> ModelResponse:
    return ModelResponse(
        content=None,
        tool_calls=(
            {
                "name": name,
                "args": args,
                "id": call_id,
                "type": "tool_call",
            },
        ),
    )


@pytest.mark.asyncio
async def test_controller_actual_model_request_receives_authority_class_sections() -> None:
    client = FakeModelClient(native_action("direct_answer", {"answer": "收到"}))
    controller = MainController(
        model_client=client,
        tool_registry=build_default_tool_registry(),
    )
    engine = ContextEngine()
    frame = engine.build_frame(
        session_id="session-authority",
        principal_id="admin:test",
        question="继续",
        events=(),
        working_evidence=(),
        metadata={
            "user_ui_selections": {
                "document": {"document_id": "14741", "title": "服务端权威标题"}
            },
            "client_hints": {
                "document_selection": {
                    "document_id": "untrusted-doc",
                    "admission_status": "rejected",
                }
            },
        },
        current_turn_id="turn-1",
    )
    projection, _ = engine.project_for_controller(
        frame,
        tool_contracts_text="",
        tool_names="",
    )

    await controller.decide(
        projection=projection,
        observations=(),
        stage_policy=LLMStagePolicy(False, True),
    )

    user_prompt = client.calls[0].messages[1]["content"]
    assert "User UI Selections" in user_prompt
    assert "14741" in user_prompt
    assert "服务端权威标题" in user_prompt
    assert "Client Hints" in user_prompt
    assert "untrusted-doc" in user_prompt
    assert "rejected" in user_prompt


@pytest.mark.asyncio
async def test_controller_returns_structured_tool_call_and_uses_controller_reasoning_policy() -> None:
    client = FakeModelClient(
        ModelResponse(
            content=None,
            tool_calls=(
                {
                    "name": "retrieve_kb",
                    "args": {"query": "重庆滑坡监测"},
                    "id": "call-1",
                    "type": "tool_call",
                },
            ),
        )
    )
    controller = MainController(
        model_client=client,
        tool_registry=build_default_tool_registry(),
    )

    decision = await controller.decide(
        question="重庆滑坡监测有什么要求？",
        context_summary="当前尚无证据",
        working_evidence=(),
        observations=(),
        stage_policy=LLMStagePolicy(True, True),
    )

    assert decision.action == "tool_call"
    assert decision.tool == "retrieve_kb"
    assert decision.arguments["query"] == "重庆滑坡监测"
    assert client.calls[0].stage == "controller"
    assert client.calls[0].request_reasoning is True
    system_prompt = client.calls[0].messages[0]["content"]
    assert "compose_answer" in system_prompt
    assert "input_schema=" not in system_prompt
    assert "region-qualified standards catalogue" in system_prompt
    assert "select_region as the only action" in system_prompt
    tool_schema_text = str(client.calls[0].tools)
    assert "retrieve_kb" in tool_schema_text
    assert "query" in tool_schema_text


@pytest.mark.asyncio
async def test_controller_prefers_native_model_tool_call_channel() -> None:
    client = FakeModelClient(
        ModelResponse(
            content=None,
            tool_calls=(
                {
                    "name": "retrieve_kb",
                    "args": {"query": "重庆滑坡监测"},
                    "id": "call-native-controller",
                    "type": "tool_call",
                },
            ),
        )
    )
    controller = MainController(
        model_client=client,
        tool_registry=build_default_tool_registry(),
    )

    decision = await controller.decide(
        question="重庆滑坡监测有什么要求？",
        context_summary="当前尚无证据",
        working_evidence=(),
        observations=(),
        stage_policy=LLMStagePolicy(False, True),
    )

    assert decision.action == "tool_call"
    assert decision.tool == "retrieve_kb"
    assert decision.arguments == {"query": "重庆滑坡监测"}
    assert decision.tool_call_id == "call-native-controller"
    assert client.calls[0].tools
    assert client.calls[0].response_schema is None
    action_schema_text = str(client.calls[0].tools)
    assert "retrieve_kb" in action_schema_text
    assert "compose_answer" in action_schema_text
    assert "direct_answer" in action_schema_text


@pytest.mark.asyncio
async def test_controller_rejects_text_encoded_tool_call() -> None:
    client = FakeModelClient(
        ModelResponse(
            content='{"action":"tool_call","tool":"retrieve_kb","arguments":{"query":"重庆滑坡监测"}}'
        )
    )
    controller = MainController(
        model_client=client,
        tool_registry=build_default_tool_registry(),
    )

    with pytest.raises(ValueError, match="native action call"):
        await controller.decide(
            question="重庆滑坡监测有什么要求？",
            context_summary="",
            working_evidence=(),
            observations=(),
            stage_policy=LLMStagePolicy(False, True),
        )


@pytest.mark.asyncio
async def test_controller_receives_working_evidence_catalog_for_semantic_decisions() -> None:
    client = FakeModelClient(
        native_action(
            "compose_answer",
            {
                "answer_kind": "knowledge_answer",
                "selected_evidence_ids": ["ev-1"],
            },
            call_id="compose-native",
        )
    )
    controller = MainController(
        model_client=client,
        tool_registry=build_default_tool_registry(),
    )

    decision = await controller.decide(
        question="有什么要求？",
        context_summary="",
        working_evidence=(
            {
                "evidence_id": "ev-1",
                "citation_id": "E1",
                "title": "规划标准",
                "excerpt": "重庆市滑坡监测应按本标准执行。",
            },
        ),
        observations=(),
        stage_policy=LLMStagePolicy(False, True),
    )

    user_prompt = client.calls[0].messages[1]["content"]
    assert "ev-1" in user_prompt
    assert "E1" in user_prompt
    assert "重庆市滑坡监测应按本标准执行" in user_prompt
    assert decision.action == "compose_answer"
    assert decision.arguments["selected_evidence_ids"] == ["ev-1"]
    assert decision.tool is None
    assert decision.tool_call_id == "compose-native"


@pytest.mark.asyncio
async def test_controller_model_request_exposes_publication_evidence_budget_and_item_costs() -> None:
    from app.services.agent.context.engine import ContextEngine

    client = FakeModelClient(native_action("direct_answer", {"answer": "ok"}))
    controller = MainController(
        model_client=client,
        tool_registry=build_default_tool_registry(),
    )
    frame = ContextEngine().build_frame(
        session_id="budget-controller",
        principal_id="admin:test",
        question="继续",
        events=(),
        working_evidence=(
            {
                "evidence_id": "ev-budget-1",
                "citation_id": "E1",
                "title": "预算证据",
                "excerpt": "摘要",
                "publication_token_cost": 321,
            },
        ),
        current_turn_id="turn-1",
    )
    projection, _ = ContextEngine().project_for_controller(
        frame,
        tool_contracts_text="",
        tool_names="",
        publication_evidence_budget={
            "max_evidence_tokens": 900,
            "answer_context_limit": 5900,
            "reviewer_context_limit": 2000,
            "reviewer_enabled": True,
        },
    )

    await controller.decide(
        projection=projection,
        observations=(),
        stage_policy=LLMStagePolicy(False, True),
    )

    user_prompt = client.calls[0].messages[1]["content"]
    assert "Publication Evidence Budget" in user_prompt
    assert '"max_evidence_tokens": 900' in user_prompt
    assert '"publication_token_cost": 321' in user_prompt


@pytest.mark.asyncio
async def test_controller_rejects_non_tool_direct_answer_shape() -> None:
    client = FakeModelClient(
        ModelResponse(content='{"answer":"直接回答知识问题"}')
    )
    controller = MainController(
        model_client=client,
        tool_registry=build_default_tool_registry(),
    )

    with pytest.raises(ValueError, match="native action call"):
        await controller.decide(
            question="有什么要求？",
            context_summary="",
            working_evidence=(),
            observations=(),
            stage_policy=LLMStagePolicy(False, True),
        )


@pytest.mark.asyncio
async def test_controller_clean_retry_includes_protocol_feedback_and_recovers() -> None:
    class SequenceModelClient:
        def __init__(self, responses) -> None:
            self.responses = list(responses)
            self.calls = []

        async def complete(self, request):
            self.calls.append(request)
            return self.responses.pop(0)

    # Attempt 1 returns a disallowed parallel mix (tool + control action) -> Attempt 2 recovers
    client = SequenceModelClient(
        [
            ModelResponse(
                content=None,
                tool_calls=(
                    {"name": "retrieve_kb", "args": {"query": "A"}, "id": "c1", "type": "tool_call"},
                    {"name": "direct_answer", "args": {"answer": "early"}, "id": "c2", "type": "tool_call"},
                ),
            ),
            ModelResponse(
                content=None,
                tool_calls=(
                    {"name": "retrieve_kb", "args": {"query": "A"}, "id": "c3", "type": "tool_call"},
                ),
            ),
        ]
    )
    controller = MainController(
        model_client=client,
        tool_registry=build_default_tool_registry(),
    )
    decision = await controller.decide(
        question="护堤地宽度是多少？",
        context_summary="",
        working_evidence=(),
        observations=(),
        stage_policy=LLMStagePolicy(False, True),
    )

    assert len(client.calls) == 2
    assert len(client.calls[0].messages) == 2
    assert len(client.calls[1].messages) == 3
    assert "Protocol Correction Required" in client.calls[1].messages[-1]["content"]
    assert "received 2" in client.calls[1].messages[-1]["content"]
    assert decision.action == "tool_call"
    assert decision.tool == "retrieve_kb"


@pytest.mark.asyncio
async def test_controller_clean_retry_fails_closed_when_second_attempt_still_violates() -> None:
    class SequenceModelClient:
        def __init__(self, responses) -> None:
            self.responses = list(responses)
            self.calls = []

        async def complete(self, request):
            self.calls.append(request)
            return self.responses.pop(0)

    client = SequenceModelClient(
        [
            ModelResponse(content="直接回复纯文本，不调工具", tool_calls=()),
            ModelResponse(content="仍然不调工具", tool_calls=()),
        ]
    )
    controller = MainController(
        model_client=client,
        tool_registry=build_default_tool_registry(),
    )
    with pytest.raises(ValueError, match="received 0"):
        await controller.decide(
            question="护堤地宽度是多少？",
            context_summary="",
            working_evidence=(),
            observations=(),
            stage_policy=LLMStagePolicy(False, True),
        )
    assert len(client.calls) == 2
    assert "Protocol Correction Required" in client.calls[1].messages[-1]["content"]


@pytest.mark.asyncio
async def test_controller_allows_parallel_readonly_non_browser_server_tools() -> None:
    client = FakeModelClient(
        ModelResponse(
            content=None,
            tool_calls=(
                {"name": "retrieve_kb", "args": {"query": "高速公路退距"}, "id": "p1", "type": "tool_call"},
                {"name": "retrieve_kb", "args": {"query": "河道管理范围"}, "id": "p2", "type": "tool_call"},
            ),
        )
    )
    controller = MainController(
        model_client=client,
        tool_registry=build_default_tool_registry(),
    )

    decision = await controller.decide(
        question="高速公路和河道退距要求分别是什么？",
        context_summary="",
        working_evidence=(),
        observations=(),
        stage_policy=LLMStagePolicy(False, True),
    )

    assert decision.action == "tool_call"
    assert decision.tool == "retrieve_kb"
    assert decision.tool_call_id == "p1"
    assert len(decision.parallel_decisions) == 2
    assert [d.tool_call_id for d in decision.parallel_decisions] == ["p1", "p2"]
    assert [d.arguments["query"] for d in decision.parallel_decisions] == ["高速公路退距", "河道管理范围"]


@pytest.mark.asyncio
async def test_controller_rejects_parallel_side_effect_or_browser_tools() -> None:
    from pydantic import BaseModel
    from app.services.agent.controller_protocol import ExecutableActionState
    from app.services.agent.tools import ToolRegistry, ToolSpec

    class SideEffectInput(BaseModel):
        target: str

    class SequenceModelClient:
        def __init__(self, responses) -> None:
            self.responses = list(responses)
            self.calls = []

        async def complete(self, request):
            self.calls.append(request)
            return self.responses.pop(0)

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

    # 1. Server tool with side_effect=True cannot be called in parallel
    client = SequenceModelClient(
        [
            ModelResponse(
                content=None,
                tool_calls=(
                    {"name": "mutate_server_state", "args": {"target": "a"}, "id": "s1", "type": "tool_call"},
                    {"name": "mutate_server_state", "args": {"target": "b"}, "id": "s2", "type": "tool_call"},
                ),
            ),
            ModelResponse(
                content=None,
                tool_calls=(
                    {"name": "mutate_server_state", "args": {"target": "a"}, "id": "s3", "type": "tool_call"},
                ),
            ),
        ]
    )
    controller = MainController(model_client=client, tool_registry=registry)
    decision = await controller.decide(
        question="执行状态变更",
        context_summary="",
        working_evidence=(),
        observations=(),
        stage_policy=LLMStagePolicy(False, True),
    )
    assert len(client.calls) == 2
    assert decision.tool_call_id == "s3"
    assert decision.parallel_decisions == ()

    # 2. Browser tool (even read-only like get_feature_geometry) cannot be called in parallel
    browser_state = ExecutableActionState.compute(
        registry=registry,
        map_context={"ready": True, "supported_tools": ["get_feature_geometry"]},
    )
    browser_client = SequenceModelClient(
        [
            ModelResponse(
                content=None,
                tool_calls=(
                    {"name": "get_feature_geometry", "args": {"feature_ref": "f1"}, "id": "g1", "type": "tool_call"},
                    {"name": "get_feature_geometry", "args": {"feature_ref": "f2"}, "id": "g2", "type": "tool_call"},
                ),
            ),
            ModelResponse(
                content=None,
                tool_calls=(
                    {"name": "get_feature_geometry", "args": {"feature_ref": "f1"}, "id": "g3", "type": "tool_call"},
                ),
            ),
        ]
    )
    browser_decision = await MainController(
        model_client=browser_client,
        tool_registry=registry,
    ).decide(
        action_state=browser_state,
        question="读取两个要素",
        context_summary="",
        working_evidence=(),
        observations=(),
        stage_policy=LLMStagePolicy(False, True),
    )
    assert len(browser_client.calls) == 2
    assert browser_decision.tool_call_id == "g3"
    assert browser_decision.parallel_decisions == ()


@pytest.mark.asyncio
async def test_controller_emits_multiturn_tool_messages_and_compacts_geometry_refs() -> None:
    from app.services.agent.tool_runtime import ToolObservation

    client = FakeModelClient(native_action("direct_answer", {"answer": "完成"}))
    controller = MainController(
        model_client=client,
        tool_registry=build_default_tool_registry(),
    )
    obs = ToolObservation(
        tool_call_id="obs-1",
        tool_name="create_buffer",
        status="ok",
        payload={
            "result": {
                "geometry_ref": "gref-buf-1",
                "geometry": {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]]},
                "geojson": {"type": "Feature", "geometry": {"type": "Polygon", "coordinates": []}},
                "constraint_subject": "expressway",
            }
        },
    )

    await controller.decide(
        question="继续",
        context_summary="",
        working_evidence=(),
        observations=(obs,),
        stage_policy=LLMStagePolicy(False, True),
    )

    messages = client.calls[0].messages
    assert len(messages) == 4
    assert messages[2]["role"] == "assistant"
    assert messages[2]["content"] is None
    assert messages[2]["tool_calls"][0]["id"] == "obs-1"
    assert messages[2]["tool_calls"][0]["function"]["name"] == "create_buffer"
    assert messages[3]["role"] == "tool"
    assert messages[3]["tool_call_id"] == "obs-1"
    assert messages[3]["name"] == "create_buffer"
    assert "gref-buf-1" in messages[3]["content"]
    assert '"coordinates"' not in messages[3]["content"]
    system_prompt = messages[0]["content"]
    assert "STRICT PROTOCOL" in system_prompt
    assert "constraint_subject" in system_prompt
    assert "geometry_ref" in system_prompt
    assert "source_evidence_id" in system_prompt


@pytest.mark.asyncio
async def test_controller_messages_omit_duplicate_current_turn_observations_in_user_prompt() -> None:
    from app.services.agent.tool_runtime import ToolObservation

    client = FakeModelClient(native_action("direct_answer", {"answer": "收到"}))
    controller = MainController(
        model_client=client,
        tool_registry=build_default_tool_registry(),
    )
    obs = ToolObservation(
        tool_call_id="obs-no-dup-1",
        tool_name="retrieve_kb",
        status="ok",
        arguments={"query": "退距标准"},
        payload={"hits": 2, "unique_marker": "obs-marker-xyz"},
    )

    await controller.decide(
        question="高速公路退距是多少？",
        context_summary="",
        working_evidence=(),
        observations=(obs,),
        stage_policy=LLMStagePolicy(False, True),
    )

    messages = client.calls[0].messages
    assert len(messages) == 4
    assert "Current-turn Observations" not in messages[1]["content"]
    assert "obs-marker-xyz" not in messages[1]["content"]
    assert "obs-marker-xyz" in messages[3]["content"]
    assert "Choose the next action(s) from the current Action Space." in messages[0]["content"]


@pytest.mark.asyncio
async def test_controller_parallel_tool_calls_flag_on_attempt_and_clean_retry() -> None:
    class SequenceModelClient:
        def __init__(self, responses) -> None:
            self.responses = list(responses)
            self.calls = []

        async def complete(self, request):
            self.calls.append(request)
            return self.responses.pop(0)

    client = SequenceModelClient(
        [
            ModelResponse(content="plain text violation", tool_calls=()),
            ModelResponse(
                content=None,
                tool_calls=(
                    {"name": "retrieve_kb", "args": {"query": "A"}, "id": "c1", "type": "tool_call"},
                ),
            ),
        ]
    )
    controller = MainController(
        model_client=client,
        tool_registry=build_default_tool_registry(),
    )

    await controller.decide(
        question="查询规范",
        context_summary="",
        working_evidence=(),
        observations=(),
        stage_policy=LLMStagePolicy(False, True),
    )

    assert len(client.calls) == 2
    assert client.calls[0].parallel_tool_calls is True
    assert client.calls[1].parallel_tool_calls is False


@pytest.mark.asyncio
async def test_controller_groups_consecutive_observations_sharing_batch_id() -> None:
    from types import SimpleNamespace

    client = FakeModelClient(native_action("direct_answer", {"answer": "完成"}))
    controller = MainController(
        model_client=client,
        tool_registry=build_default_tool_registry(),
    )

    obs_seq = SimpleNamespace(
        tool_call_id="seq-1",
        tool_name="retrieve_kb",
        status="ok",
        arguments={"query": "前置查询"},
        payload={"ok": True},
        batch_id=None,
    )
    obs_batch_1 = SimpleNamespace(
        tool_call_id="b1-a",
        tool_name="retrieve_kb",
        status="ok",
        arguments={"query": "高速退距"},
        payload={"hits": 1},
        batch_id="batch-1",
    )
    obs_batch_2 = SimpleNamespace(
        tool_call_id="b1-b",
        tool_name="retrieve_kb",
        status="ok",
        arguments={"query": "河道退距"},
        payload={"hits": 2},
        batch_id="batch-1",
    )
    obs_after = SimpleNamespace(
        tool_call_id="seq-2",
        tool_name="create_buffer",
        status="ok",
        arguments={"distance_m": 50},
        payload={"geometry_ref": "gref-1"},
        batch_id=None,
    )

    await controller.decide(
        question="综合查询",
        context_summary="",
        working_evidence=(),
        observations=(obs_seq, obs_batch_1, obs_batch_2, obs_after),
        stage_policy=LLMStagePolicy(False, True),
    )

    messages = client.calls[0].messages
    # Expected sequence:
    # 0: system, 1: user
    # 2: assistant([seq-1]), 3: tool(seq-1)
    # 4: assistant([b1-a, b1-b]), 5: tool(b1-a), 6: tool(b1-b)
    # 7: assistant([seq-2]), 8: tool(seq-2)
    assert len(messages) == 9
    assert [m["role"] for m in messages] == [
        "system",
        "user",
        "assistant",
        "tool",
        "assistant",
        "tool",
        "tool",
        "assistant",
        "tool",
    ]
    assert [tc["id"] for tc in messages[2]["tool_calls"]] == ["seq-1"]
    assert [tc["id"] for tc in messages[4]["tool_calls"]] == ["b1-a", "b1-b"]
    assert messages[5]["tool_call_id"] == "b1-a"
    assert messages[6]["tool_call_id"] == "b1-b"
    assert [tc["id"] for tc in messages[7]["tool_calls"]] == ["seq-2"]


@pytest.mark.asyncio
async def test_controller_prefix_state_preserves_byte_for_byte_prefix_across_3_steps() -> None:
    from app.services.agent.tool_runtime import ToolObservation

    class SequenceModelClient:
        def __init__(self, responses) -> None:
            self.responses = list(responses)
            self.calls = []

        async def complete(self, request):
            self.calls.append(request)
            return self.responses.pop(0)

    client = SequenceModelClient(
        [
            ModelResponse(
                content=None,
                tool_calls=(
                    {"name": "retrieve_kb", "args": {"query": "高速公路退距"}, "id": "c1", "type": "tool_call"},
                ),
            ),
            ModelResponse(
                content=None,
                tool_calls=(
                    {
                        "name": "retrieve_kb",
                        "args": {"query": "河道退距"},
                        "id": "c2",
                        "type": "tool_call",
                    },
                ),
            ),
            ModelResponse(
                content=None,
                tool_calls=(
                    {
                        "name": "compose_answer",
                        "args": {"answer_kind": "knowledge_answer", "selected_evidence_ids": ["ev-1"]},
                        "id": "c3",
                        "type": "tool_call",
                    },
                ),
            ),
        ]
    )
    controller = MainController(
        model_client=client,
        tool_registry=build_default_tool_registry(),
    )
    prefix_state: dict = {}

    # Step 0: empty observations, no compose_answer yet
    await controller.decide(
        question="高速公路退距是多少？",
        context_summary="",
        working_evidence=(),
        available_control_actions={"direct_answer"},
        observations=(),
        stage_policy=LLMStagePolicy(False, True),
        prefix_state=prefix_state,
    )

    obs1 = ToolObservation(
        tool_call_id="c1",
        tool_name="retrieve_kb",
        status="ok",
        arguments={"query": "高速公路退距"},
        payload={"hits": 1},
    )
    ev1 = (
        {
            "evidence_id": "ev-1",
            "citation_id": "E1",
            "title": "公路安全保护条例",
            "excerpt": "高速公路建筑控制区不少于30米。",
        },
    )

    # Step 1: obs1 arrived AND working_evidence + available_control_actions changed
    await controller.decide(
        question="高速公路退距是多少？",
        context_summary="",
        working_evidence=ev1,
        available_control_actions={"compose_answer", "direct_answer"},
        observations=(obs1,),
        stage_policy=LLMStagePolicy(False, True),
        prefix_state=prefix_state,
    )

    obs2 = ToolObservation(
        tool_call_id="c2",
        tool_name="retrieve_kb",
        status="ok",
        arguments={"query": "河道退距"},
        payload={"hits": 0},
    )

    # Step 2: obs2 arrived, dynamic state unchanged vs Step 1
    await controller.decide(
        question="高速公路退距是多少？",
        context_summary="",
        working_evidence=ev1,
        available_control_actions={"compose_answer", "direct_answer"},
        observations=(obs1, obs2),
        stage_policy=LLMStagePolicy(False, True),
        prefix_state=prefix_state,
    )

    step0_msgs = client.calls[0].messages
    step1_msgs = client.calls[1].messages
    step2_msgs = client.calls[2].messages

    assert len(step0_msgs) == 2
    assert step1_msgs[0] == step0_msgs[0]
    assert step1_msgs[1] == step0_msgs[1]
    assert step1_msgs[:2] == step0_msgs
    assert step1_msgs[2]["role"] == "assistant"
    assert step1_msgs[3]["role"] == "tool"
    assert step1_msgs[4]["role"] == "user"
    assert step1_msgs[4]["content"].startswith("[Turn State Update]")
    assert "ev-1" in step1_msgs[4]["content"]
    assert "compose_answer" in step1_msgs[4]["content"]

    # Step 2 preserves Step 1's entire message tuple byte-for-byte and omits redundant [Turn State Update]
    assert step2_msgs[: len(step1_msgs)] == step1_msgs
    assert len(step2_msgs) == len(step1_msgs) + 2
    assert step2_msgs[-2]["role"] == "assistant"
    assert step2_msgs[-1]["role"] == "tool"


@pytest.mark.asyncio
async def test_controller_prefix_state_emits_update_only_for_changed_fields() -> None:
    from app.services.agent.context.engine import ContextEngine
    from app.services.agent.events import AgentEvent
    from app.services.agent.tool_runtime import ToolObservation

    client = FakeModelClient(native_action("direct_answer", {"answer": "完成"}))
    controller = MainController(
        model_client=client,
        tool_registry=build_default_tool_registry(),
    )
    engine = ContextEngine()

    def _proj(map_ctx, events=()):
        frame = engine.build_frame(
            session_id="s-delta",
            principal_id="u1",
            question="测试状态增量",
            events=events,
            working_evidence=(),
            spatial_context=map_ctx,
            current_turn_id="t1",
        )
        proj, _ = engine.project_for_controller(frame, tool_contracts_text="", tool_names="")
        return proj

    prefix_state: dict = {}

    # Step 0
    await controller.decide(
        projection=_proj({"ready": True, "dimension": "2d"}),
        observations=(),
        stage_policy=LLMStagePolicy(False, True),
        prefix_state=prefix_state,
    )

    obs1 = ToolObservation(tool_call_id="c1", tool_name="locate_map", status="ok", payload={"ok": True})
    # Step 1: unchanged state -> NO [Turn State Update] message
    await controller.decide(
        projection=_proj({"ready": True, "dimension": "2d"}),
        observations=(obs1,),
        stage_policy=LLMStagePolicy(False, True),
        prefix_state=prefix_state,
    )
    assert len(client.calls[1].messages) == 4
    assert all("[Turn State Update]" not in (m.get("content") or "") for m in client.calls[1].messages)

    obs2 = ToolObservation(tool_call_id="c2", tool_name="select_region", status="ok", payload={"adcode": "510100"})
    step2_events = (
        AgentEvent(
            event_type="tool_completed",
            session_id="s-delta",
            turn_id="t1",
            payload={"tool_name": "select_region", "tool_call_id": "c2", "status": "ok"},
        ),
    )
    # Step 2: map_context and runtime_facts changed -> trailing [Turn State Update] with those sections only
    await controller.decide(
        projection=_proj(
            {"ready": True, "dimension": "2d", "active_region": {"adcode": "510100"}},
            events=step2_events,
        ),
        observations=(obs1, obs2),
        stage_policy=LLMStagePolicy(False, True),
        prefix_state=prefix_state,
    )
    step2_msgs = client.calls[2].messages
    assert step2_msgs[: len(client.calls[1].messages)] == client.calls[1].messages
    assert step2_msgs[-1]["role"] == "user"
    update_content = step2_msgs[-1]["content"]
    assert update_content.startswith("[Turn State Update]")
    assert "Map Context:" in update_content
    assert "Runtime Facts:" in update_content
    assert "Evidence Catalog" not in update_content
    assert "Available Control Actions" not in update_content
