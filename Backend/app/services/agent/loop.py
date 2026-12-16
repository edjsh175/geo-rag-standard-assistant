"""Native async planning loop for Controller and server-side tools."""

from __future__ import annotations

import asyncio
from typing import Any

from app.services.agent.tools import BROWSER_TOOL_NAMES, CONTROL_ACTION_NAMES


def _is_browser_decision(ctx: Any, decision: Any) -> bool:
    tool_name = str(getattr(decision, "tool", None) or getattr(decision, "name", "") or "").strip()
    if not tool_name:
        return False
    registry = getattr(ctx, "registry", None)
    if registry is not None:
        try:
            spec = registry.get(tool_name)
            return getattr(spec, "provider", None) == "browser"
        except KeyError:
            pass
    return tool_name in BROWSER_TOOL_NAMES


async def _settle_tool_outcome(
    ctx: Any,
    *,
    step_decision: Any,
    outcome: Any,
    latest_projection: Any,
) -> tuple[bool, Any]:
    if outcome.terminal_error:
        return (
            True,
            await ctx.finalize_terminal(
                outcome.terminal_error,
                step_decision,
                latest_projection,
                outcome,
            ),
        )
    if hasattr(ctx, "after_tool") and ctx.after_tool is not None:
        terminal = await ctx.after_tool(outcome)
        if terminal:
            return (
                True,
                await ctx.finalize_terminal(
                    terminal,
                    step_decision,
                    latest_projection,
                    outcome,
                ),
            )
    observation = outcome.observation
    if observation is not None and observation.status == "browser_execution_required":
        return (
            True,
            await ctx.finalize_terminal(
                "browser_execution_required",
                step_decision,
                latest_projection,
                outcome,
            ),
        )
    return (False, None)


async def run_agent_loop(ctx: Any) -> Any:
    """Execute the Controller -> Tool -> Observation planning loop."""
    latest_projection: Any | None = None
    latest_decision: Any | None = None
    latest_tool_outcome: Any | None = None

    while True:
        if hasattr(ctx, "should_continue") and ctx.should_continue is not None:
            terminal = await ctx.should_continue()
            if terminal:
                return await ctx.finalize_terminal(
                    terminal,
                    latest_decision,
                    latest_projection,
                    latest_tool_outcome,
                )

        latest_projection = await ctx.project_context()
        decision = await ctx.decide(latest_projection)
        latest_decision = decision

        action = getattr(decision, "action", None)
        if not action:
            name = getattr(decision, "name", "")
            action = name if name in CONTROL_ACTION_NAMES else "tool_call"

        if action == "tool_call":
            parallel_decisions = tuple(getattr(decision, "parallel_decisions", ()) or ())
            if len(parallel_decisions) > 1:
                server_decisions = tuple(
                    sub for sub in parallel_decisions if not _is_browser_decision(ctx, sub)
                )
                browser_decisions = tuple(
                    sub for sub in parallel_decisions if _is_browser_decision(ctx, sub)
                )

                # Phase 1: execute all leading read-only server tools concurrently (or singly if 1)
                if server_decisions:
                    if len(server_decisions) > 1:
                        if hasattr(ctx, "execute_tools_parallel"):
                            server_outcomes = await ctx.execute_tools_parallel(server_decisions)
                        else:
                            server_outcomes = await asyncio.gather(
                                *(ctx.execute_tool(sub_decision) for sub_decision in server_decisions)
                            )
                        server_pairs = list(zip(server_decisions, server_outcomes))
                    else:
                        single_outcome = await ctx.execute_tool(server_decisions[0])
                        server_pairs = [(server_decisions[0], single_outcome)]

                    for step_decision, outcome in server_pairs:
                        latest_decision = step_decision
                        latest_tool_outcome = outcome
                        done, result = await _settle_tool_outcome(
                            ctx,
                            step_decision=step_decision,
                            outcome=outcome,
                            latest_projection=latest_projection,
                        )
                        if done:
                            return result

                # Phase 2: execute trailing browser tool(s) sequentially after server observations are settled
                for browser_decision in browser_decisions:
                    outcome = await ctx.execute_tool(browser_decision)
                    latest_decision = browser_decision
                    latest_tool_outcome = outcome
                    done, result = await _settle_tool_outcome(
                        ctx,
                        step_decision=browser_decision,
                        outcome=outcome,
                        latest_projection=latest_projection,
                    )
                    if done:
                        return result
                continue

            effective_decision = (
                parallel_decisions[0]
                if len(parallel_decisions) == 1 and not getattr(decision, "tool", None)
                else decision
            )
            outcome = await ctx.execute_tool(effective_decision)
            latest_decision = effective_decision
            latest_tool_outcome = outcome
            done, result = await _settle_tool_outcome(
                ctx,
                step_decision=effective_decision,
                outcome=outcome,
                latest_projection=latest_projection,
            )
            if done:
                return result
            continue

        terminal = await ctx.handle_control(decision, latest_projection)
        if terminal:
            return await ctx.finalize_terminal(
                terminal,
                latest_decision,
                latest_projection,
                latest_tool_outcome,
            )


__all__ = ["run_agent_loop"]
