"""LangChain-facing compatibility shim for GeoAI Agent tool contracts.

New code should import directly from ``app.services.agent.tool_schemas``.
This module preserves ``build_langchain_tools`` and ``openai_tool_schemas`` for
backward compatibility and re-exports ``control_action_tool_schemas`` and
``controller_decision_from_tool_call``.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from langchain_core.tools import BaseTool, StructuredTool
from langchain_core.utils.function_calling import convert_to_openai_tool

from app.services.agent.tool_schemas import (
    control_action_tool_schemas,
    controller_decision_from_tool_call,
    tool_description,
)
from app.services.agent.tools import ToolRegistry, ToolSpec

__all__ = [
    "build_langchain_tools",
    "control_action_tool_schemas",
    "controller_decision_from_tool_call",
    "openai_tool_schemas",
]


def _schema_only_tool(spec: ToolSpec) -> BaseTool:
    def _blocked_sync(**_: Any) -> None:
        raise RuntimeError(
            f"LangChain tool '{spec.name}' is schema-only; execute through GeoAI ToolRuntime"
        )

    async def _blocked_async(**_: Any) -> None:
        raise RuntimeError(
            f"LangChain tool '{spec.name}' is schema-only; execute through GeoAI ToolRuntime"
        )

    return StructuredTool.from_function(
        func=_blocked_sync,
        coroutine=_blocked_async,
        name=spec.name,
        description=tool_description(spec),
        args_schema=spec.input_model,
    )


def build_langchain_tools(
    registry: ToolRegistry,
    available_capabilities: Sequence[str] | set[str] | frozenset[str],
) -> tuple[BaseTool, ...]:
    """Project the current executable capability surface into LangChain tools."""
    return tuple(
        _schema_only_tool(spec)
        for spec in registry.specs_for(set(available_capabilities))
    )


def openai_tool_schemas(tools: Sequence[BaseTool]) -> tuple[dict[str, Any], ...]:
    """Convert LangChain tools to the provider-neutral OpenAI tool schema shape."""
    return tuple(dict(convert_to_openai_tool(tool)) for tool in tools)
