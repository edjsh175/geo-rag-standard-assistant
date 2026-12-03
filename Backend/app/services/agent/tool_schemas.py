"""Direct OpenAI-compatible tool schema builders and call adapters for GeoAI Agent.

Builds provider-neutral OpenAI function-calling schemas directly from Pydantic
models in ``ToolRegistry`` and ``controller_protocol`` with zero ``langchain_core``
dependency. GeoAI remains the sole execution authority through ``ToolRuntime``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import uuid4

from app.services.agent.controller_protocol import (
    DIRECT_ANSWER_ACTION,
    TOOL_CALL_ACTION,
    ControllerDecision,
    ExecutableActionState,
    build_control_action_contracts,
    validate_controller_decision_payload,
)
from app.services.agent.tools import ToolRegistry, ToolSpec


def tool_description(spec: ToolSpec) -> str:
    """Format a concise multi-line tool description from ToolSpec metadata."""
    parts = [spec.description.strip()]
    if spec.use_when:
        parts.append(f"Use when: {spec.use_when.strip()}")
    if spec.avoid_when:
        parts.append(f"Avoid when: {spec.avoid_when.strip()}")
    return "\n".join(part for part in parts if part)


def _clean_json_schema(schema: Mapping[str, Any]) -> dict[str, Any]:
    """Dereference local Pydantic $defs and strip schema-level titles for OpenAI tools."""
    defs = schema.get("$defs") if isinstance(schema.get("$defs"), Mapping) else {}

    def _resolve(node: Any, *, in_properties: bool = False) -> Any:
        if isinstance(node, list):
            return [_resolve(item) for item in node]
        if not isinstance(node, dict):
            return node
        if in_properties:
            return {key: _resolve(value) for key, value in node.items()}
        if "$ref" in node:
            ref = str(node["$ref"])
            prefix = "#/$defs/"
            if ref.startswith(prefix):
                target = defs.get(ref[len(prefix):])
                if isinstance(target, dict):
                    merged = {**target, **{k: v for k, v in node.items() if k != "$ref"}}
                    return _resolve(merged)
        cleaned: dict[str, Any] = {}
        for key, value in node.items():
            if key in ("$defs", "title"):
                continue
            cleaned[key] = _resolve(value, in_properties=(key == "properties"))
        return cleaned

    resolved = _resolve(dict(schema))
    if isinstance(resolved, dict):
        resolved.setdefault("type", "object")
        return resolved
    return {"type": "object"}


def build_openai_tool_schemas(
    registry: ToolRegistry,
    available_capabilities: Sequence[str] | set[str] | frozenset[str],
) -> tuple[dict[str, Any], ...]:
    """Project the executable capability surface directly into OpenAI tool schemas."""
    schemas: list[dict[str, Any]] = []
    for spec in registry.specs_for(set(available_capabilities)):
        schemas.append(
            {
                "type": "function",
                "function": {
                    "name": spec.name,
                    "description": tool_description(spec),
                    "parameters": _clean_json_schema(spec.input_schema),
                },
            }
        )
    return tuple(schemas)


def control_action_tool_schemas(
    state: ExecutableActionState,
) -> tuple[dict[str, Any], ...]:
    """Project currently legal control actions into the same native-call channel.

    These schemas are model-facing protocol carriers only. They are deliberately
    not registered in ``ToolRegistry`` and therefore can never be dispatched to
    ``ToolRuntime`` as domain capabilities.
    """
    contracts = build_control_action_contracts(state.allowed_answer_kinds)
    schemas: list[dict[str, Any]] = []
    for name in sorted(state.available_control_actions):
        contract = contracts.get(name)
        if contract is None:
            continue
        if name == DIRECT_ANSWER_ACTION:
            parameters: dict[str, Any] = {
                "type": "object",
                "properties": {
                    "answer": {
                        "type": "string",
                        "minLength": 1,
                        "description": "完整用户可见回答正文。",
                    }
                },
                "required": ["answer"],
                "additionalProperties": False,
            }
        else:
            parameters = dict(contract.input_schema)
        schemas.append(
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": "\n".join(
                        (
                            contract.purpose,
                            f"Use when: {contract.use_when}",
                            f"Avoid when: {contract.avoid_when}",
                        )
                    ),
                    "parameters": parameters,
                },
            }
        )
    return tuple(schemas)


def controller_decision_from_tool_call(
    tool_call: Mapping[str, Any],
    *,
    state: ExecutableActionState,
    registry: ToolRegistry,
) -> ControllerDecision:
    """Adapt one normalized tool call into GeoAI's canonical ControllerDecision."""
    name = str(tool_call.get("name") or "").strip()
    if not name:
        raise ValueError("malformed_tool_call: tool name is required")

    raw_args = tool_call.get("args")
    if not isinstance(raw_args, Mapping):
        raise ValueError("malformed_tool_call: args must be an object")

    call_id = str(tool_call.get("id") or "").strip() or str(uuid4())
    if name in state.available_control_actions:
        if name == DIRECT_ANSWER_ACTION:
            payload: dict[str, Any] = {
                "action": DIRECT_ANSWER_ACTION,
                "answer": raw_args.get("answer"),
            }
        else:
            payload = {"action": name, "arguments": dict(raw_args)}
        return validate_controller_decision_payload(
            payload,
            state=state,
            registry=registry,
            tool_call_id=call_id,
        )

    if name not in state.available_capabilities:
        raise ValueError(
            f"malformed_tool_call: tool '{name}' is not available in current state"
        )

    validated_args = registry.validate_arguments(name, raw_args)
    return ControllerDecision(
        action=TOOL_CALL_ACTION,
        tool=name,
        arguments=dict(validated_args),
        tool_call_id=call_id,
    )
