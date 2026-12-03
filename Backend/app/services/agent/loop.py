"""Native async planning loop for Controller and server-side tools."""

from __future__ import annotations

import asyncio
from typing import Any

from app.services.agent.tools import CONTROL_ACTION_NAMES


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
                if hasattr(ctx, "execute_tools_parallel"):
                    outcomes = await ctx.execute_tools_parallel(parallel_decisions)
                else:
                    outcomes = await asyncio.gather(
                        *(ctx.execute_tool(sub_decision) for sub_decision in parallel_decisions)
                    )
                step_pairs = list(zip(parallel_decisions, outcomes))
            else:
                effective_decision = (
                    parallel_decisions[0]
                    if len(parallel_decisions) == 1 and not getattr(decision, "tool", None)
                    else decision
                )
                outcome = await ctx.execute_tool(effective_decision)
                step_pairs = [(effective_decision, outcome)]

            for step_decision, outcome in step_pairs:
                latest_decision = step_decision
                latest_tool_outcome = outcome
                if outcome.terminal_error:
                    return await ctx.finalize_terminal(
                        outcome.terminal_error,
                        latest_decision,
                        latest_projection,
                        latest_tool_outcome,
                    )
                if hasattr(ctx, "after_tool") and ctx.after_tool is not None:
                    terminal = await ctx.after_tool(outcome)
                    if terminal:
                        return await ctx.finalize_terminal(
                            terminal,
                            latest_decision,
                            latest_projection,
                            latest_tool_outcome,
                        )
                observation = outcome.observation
                if observation is not None and observation.status == "browser_execution_required":
                    return await ctx.finalize_terminal(
                        "browser_execution_required",
                        latest_decision,
                        latest_projection,
                        latest_tool_outcome,
                    )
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
