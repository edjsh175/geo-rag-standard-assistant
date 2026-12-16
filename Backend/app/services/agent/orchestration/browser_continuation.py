"""Browser GIS interrupt/resume boundary for Agent orchestration."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from app.services.agent.event_projection import browser_receipt_summary, safe_error
from app.services.agent.events import AgentEvent
from app.services.agent.session import AgentSession, PendingBrowserExecution
from app.services.agent.tool_runtime import ToolObservation

CONTROLLER_PREFIX_STATE_CONTEXT_KEY = "__controller_prefix_state__"

_COMPACT_STRIP_KEYS = frozenset({"geometry", "geojson", "coordinates", "geometries", "map_context"})
_ACTIVE_REGION_KEYS = ("adcode", "name", "region_name", "level", "parent_adcode")


def _sanitize_json_primitive(value: Any) -> Any:
    """Recursively convert values into JSON-safe primitives."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Mapping):
        return {str(k): _sanitize_json_primitive(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_json_primitive(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return [_sanitize_json_primitive(item) for item in sorted(value, key=str)]
    return str(value)


def sanitize_controller_prefix_state(raw: Any) -> dict[str, Any]:
    """Return a clean JSON-safe copy of MainController prefix_state, or {} if invalid."""
    if not isinstance(raw, Mapping) or not raw:
        return {}
    if not isinstance(raw.get("system_prompt"), str) or not isinstance(raw.get("initial_user_content"), str):
        return {}
    cleaned: dict[str, Any] = _sanitize_json_primitive(dict(raw))
    raw_updates = cleaned.get("state_updates")
    normalized_updates: list[list[Any]] = []
    if isinstance(raw_updates, list):
        for entry in raw_updates:
            if isinstance(entry, list) and len(entry) == 2:
                try:
                    obs_count = int(entry[0])
                except (TypeError, ValueError):
                    continue
                normalized_updates.append([obs_count, str(entry[1])])
    cleaned["state_updates"] = normalized_updates
    if isinstance(cleaned.get("baseline_control_actions"), list):
        cleaned["baseline_control_actions"] = [str(item) for item in cleaned["baseline_control_actions"]]
    last_snapshot = cleaned.get("last_state_snapshot")
    if isinstance(last_snapshot, dict) and isinstance(last_snapshot.get("control_actions"), list):
        last_snapshot["control_actions"] = [str(item) for item in last_snapshot["control_actions"]]
    return cleaned


def _compact_receipt_value(value: Any, *, max_str_len: int = 300, max_list_len: int = 20) -> Any:
    """Strip map_context and raw coordinate arrays from browser receipt values for evidence storage."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value if len(value) <= max_str_len else value[:max_str_len] + "..."
    if isinstance(value, Mapping):
        compact: dict[str, Any] = {}
        geom_type_hint: str | None = None
        for key, item in value.items():
            key_str = str(key)
            if key_str in _COMPACT_STRIP_KEYS:
                if key_str == "geometry" and isinstance(item, Mapping) and isinstance(item.get("type"), str):
                    geom_type_hint = str(item["type"])
                continue
            compact[key_str] = _compact_receipt_value(
                item,
                max_str_len=max_str_len,
                max_list_len=max_list_len,
            )
        if geom_type_hint and "geometry_type" not in compact:
            compact["geometry_type"] = geom_type_hint
        return compact
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        items = list(value)
        compacted_items = [
            _compact_receipt_value(item, max_str_len=max_str_len, max_list_len=max_list_len)
            for item in items[:max_list_len]
        ]
        return compacted_items
    return str(value)[:max_str_len]


def _extract_compact_active_region(map_context: Any) -> dict[str, Any] | None:
    if not isinstance(map_context, Mapping):
        return None
    raw_region = map_context.get("active_region")
    if not isinstance(raw_region, Mapping):
        return None
    compact = {
        key: raw_region[key]
        for key in _ACTIVE_REGION_KEYS
        if key in raw_region and isinstance(raw_region[key], (str, int, float, bool))
    }
    return compact or None


def _build_compact_browser_evidence_payload(
    *,
    tool_name: str,
    receipt_status: str,
    output: Any,
    error: Any,
    effect: Any,
    map_context: Any,
    geometry_ref: str | None = None,
    geometry_summary: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a compact browser_gis evidence payload without full map_context or raw coordinates."""
    compact_payload: dict[str, Any] = {
        "status": receipt_status,
        "tool_name": tool_name,
    }
    if isinstance(effect, Mapping) and effect:
        compact_payload["effect"] = _compact_receipt_value(effect)
    else:
        compact_payload["effect"] = {}

    active_region = _extract_compact_active_region(map_context)
    if active_region:
        compact_payload["active_region"] = active_region

    if output is not None:
        compact_output = _compact_receipt_value(output)
        compact_payload["output"] = compact_output
        if isinstance(compact_output, Mapping):
            for key in ("layer_ref", "feature_ref"):
                val = compact_output.get(key)
                if isinstance(val, str) and val.strip():
                    compact_payload[key] = val.strip()

    if geometry_ref is not None:
        compact_payload["geometry_ref"] = geometry_ref
    if geometry_summary is not None:
        compact_payload["geometry_summary"] = dict(geometry_summary)
    if error is not None:
        compact_payload["error"] = _compact_receipt_value(error)
    return compact_payload


@dataclass(frozen=True, slots=True)
class BrowserResumeState:
    pending: PendingBrowserExecution
    question: str
    turn_id: str
    trace_id: str
    request_context: Mapping[str, Any]
    reviewer_enabled: bool
    thinking: bool
    retrieval_constraints: Any
    max_steps: int
    max_elapsed_seconds: float
    initial_steps: int
    main_model_name: str | None
    observations: tuple[ToolObservation, ...]
    completion_event: AgentEvent
    controller_prefix_state: Mapping[str, Any] = field(default_factory=dict)


class BrowserContinuationHandler:
    """Validate and consume one server-owned browser continuation.

    The handler owns continuation protocol semantics but not event publication
    or evidence persistence.  Runtime remains responsible for persisting the
    returned event and the mutated EvidenceLedger exactly once.
    """

    def __init__(self, session_store: Any) -> None:
        self.session_store = session_store

    async def resume(
        self,
        *,
        session: AgentSession,
        principal_id: str,
        session_id: str,
        pending: PendingBrowserExecution | None,
        continuation_token: str | None,
        receipt: Mapping[str, Any] | None,
    ) -> BrowserResumeState:
        if pending is None or not continuation_token or continuation_token != pending.token:
            raise ValueError("invalid or expired browser continuation token")
        if receipt is None:
            raise ValueError("browser_tool_receipt is required for continuation")
        if (
            str(receipt.get("tool_call_id", "")) != pending.tool_call_id
            or str(receipt.get("tool_name", "")) != pending.tool_name
        ):
            raise ValueError("browser tool receipt does not match pending tool call")
        receipt_status = str(receipt.get("status", ""))
        if receipt_status not in {"succeeded", "failed"}:
            raise ValueError("browser tool receipt has invalid status")

        if hasattr(self.session_store, "claim_pending_execution"):
            claimed_pending = await self.session_store.claim_pending_execution(
                principal_id,
                session_id,
                continuation_token,
            )
            if claimed_pending is None:
                raise ValueError("invalid or expired browser continuation token")
            pending = claimed_pending

        if pending.geometry_state and hasattr(session, "geometry_store"):
            session.geometry_store.load_state(pending.geometry_state)

        request_context = dict(pending.request_context)
        restored_prefix_state = sanitize_controller_prefix_state(
            request_context.get(CONTROLLER_PREFIX_STATE_CONTEXT_KEY)
        )
        if restored_prefix_state:
            request_context[CONTROLLER_PREFIX_STATE_CONTEXT_KEY] = copy.deepcopy(restored_prefix_state)
        else:
            request_context.pop(CONTROLLER_PREFIX_STATE_CONTEXT_KEY, None)

        request_context["browser_observations"] = {
            "map_context": receipt.get("map_context") or {}
        }

        raw_output = receipt.get("output")
        output_payload = copy.deepcopy(dict(raw_output)) if isinstance(raw_output, Mapping) else raw_output
        registered_geometry_ref: str | None = None
        registered_geometry_summary: dict[str, Any] | None = None

        if (
            pending.tool_name == "get_feature_geometry"
            and receipt_status == "succeeded"
            and isinstance(output_payload, dict)
            and hasattr(session, "geometry_store")
            and session.geometry_store is not None
        ):
            geom = output_payload.get("geometry")
            if (
                isinstance(geom, Mapping)
                and isinstance(geom.get("type"), str)
                and (
                    "coordinates" in geom
                    or (geom.get("type") == "GeometryCollection" and "geometries" in geom)
                )
            ):
                feature_ref = str(
                    output_payload.get("feature_ref")
                    or (
                        pending.arguments.get("feature_ref")
                        if isinstance(pending.arguments, Mapping)
                        else ""
                    )
                    or pending.tool_call_id
                )
                geom_meta: dict[str, Any] = {
                    "source": "browser_gis",
                    "tool_name": pending.tool_name,
                    "feature_ref": feature_ref,
                }
                layer_ref = output_payload.get("layer_ref")
                if isinstance(layer_ref, str) and layer_ref.strip():
                    geom_meta["layer_ref"] = layer_ref.strip()
                props = output_payload.get("properties")
                if isinstance(props, Mapping) and props:
                    geom_meta["properties"] = dict(props)
                try:
                    registered_geometry_ref = session.geometry_store.put(
                        geom,
                        label=f"feature:{feature_ref}",
                        metadata=geom_meta,
                    )
                    registered_geometry_summary = session.geometry_store.summarize(
                        registered_geometry_ref
                    )
                    # Preserve original output["geometry"] for downstream callers and tests
                    output_payload["geometry_ref"] = registered_geometry_ref
                except ValueError:
                    registered_geometry_ref = None
                    registered_geometry_summary = None

        observations = list(pending.observations)
        receipt_payload: dict[str, Any] = {
            "output": output_payload,
            "error": receipt.get("error"),
            "effect": receipt.get("effect") or {},
            "map_context": receipt.get("map_context") or {},
        }
        if registered_geometry_ref is not None:
            receipt_payload["geometry_ref"] = registered_geometry_ref
        if registered_geometry_summary is not None:
            receipt_payload["geometry_summary"] = registered_geometry_summary

        compact_evidence_payload = _build_compact_browser_evidence_payload(
            tool_name=pending.tool_name,
            receipt_status=receipt_status,
            output=output_payload,
            error=receipt.get("error"),
            effect=receipt.get("effect") or {},
            map_context=receipt.get("map_context") or {},
            geometry_ref=registered_geometry_ref,
            geometry_summary=registered_geometry_summary,
        )
        receipt_evidence = session.evidence_ledger.add_observation(
            turn_id=pending.turn_id,
            source="browser_gis",
            observation_key=pending.tool_call_id,
            title=f"Browser GIS {pending.tool_name} receipt",
            payload=compact_evidence_payload,
        )
        observations.append(
            ToolObservation(
                tool_call_id=pending.tool_call_id,
                tool_name=pending.tool_name,
                status=f"browser_{receipt_status}",
                payload={**receipt_payload, "evidence_id": receipt_evidence.evidence_id},
                is_terminal=False,
                arguments=dict(getattr(pending, "arguments", {}) or {}),
            )
        )
        session.pending_browser_execution = None

        completion_event = AgentEvent(
            event_type="browser_tool_completed",
            session_id=session.session_id,
            turn_id=pending.turn_id,
            trace_id=pending.trace_id,
            payload={
                "tool_name": pending.tool_name,
                "tool_call_id": pending.tool_call_id,
                "status": receipt_status,
                "receipt": browser_receipt_summary(receipt),
                **({"error": safe_error("TOOL_FAILED")} if receipt_status == "failed" else {}),
            },
        )
        return BrowserResumeState(
            pending=pending,
            question=pending.question,
            turn_id=pending.turn_id,
            trace_id=pending.trace_id,
            request_context=request_context,
            reviewer_enabled=pending.reviewer_enabled,
            thinking=pending.thinking,
            retrieval_constraints=pending.retrieval_constraints,
            max_steps=pending.max_steps,
            max_elapsed_seconds=pending.max_elapsed_seconds,
            initial_steps=pending.steps_used,
            main_model_name=pending.main_model_name,
            observations=tuple(observations),
            completion_event=completion_event,
            controller_prefix_state=restored_prefix_state,
        )

    async def supersede_pending(
        self,
        *,
        session: AgentSession,
        principal_id: str,
        session_id: str,
        pending: PendingBrowserExecution | None,
    ) -> AgentEvent | None:
        if pending is None:
            return None
        session.pending_browser_execution = None
        if hasattr(self.session_store, "clear_pending_execution"):
            await self.session_store.clear_pending_execution(principal_id, session_id)
        return AgentEvent(
            event_type="browser_tool_cancelled",
            session_id=session.session_id,
            turn_id=pending.turn_id,
            trace_id=pending.trace_id,
            payload={
                "tool_name": pending.tool_name,
                "tool_call_id": pending.tool_call_id,
                "reason": "superseded_by_user_request",
            },
        )


__all__ = [
    "BrowserContinuationHandler",
    "BrowserResumeState",
    "CONTROLLER_PREFIX_STATE_CONTEXT_KEY",
    "sanitize_controller_prefix_state",
]
