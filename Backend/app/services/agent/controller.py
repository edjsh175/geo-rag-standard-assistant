"""Main Controller: sole semantic planner for Agent tool and control action selection."""

from __future__ import annotations

from dataclasses import replace
import json
from time import monotonic
from typing import Any, Mapping, Sequence
from uuid import uuid4

from app.services.agent.context.frame import _thaw
from app.services.agent.controller_protocol import (
    CLARIFY_ACTION,
    COMPOSE_ANSWER_ACTION,
    DIRECT_ANSWER_ACTION,
    TOOL_CALL_ACTION,
    ControllerDecision,
    ControllerOutputError,
    ExecutableActionState,
    build_control_action_contracts,
)
from app.services.agent.model_client import ModelRequest, StageModelClient
from app.services.agent.stage_policy import LLMStagePolicy
from app.services.agent.structured_candidate import (
    StructuredCandidateProtocolError,
    execute_structured_candidate,
)
from app.services.agent.tool_runtime import ToolObservation
from app.services.agent.tool_schemas import (
    build_openai_tool_schemas,
    control_action_tool_schemas,
    controller_decision_from_tool_call,
)
from app.services.agent.tools import ToolRegistry


def _strip_large_geometry(value: Any) -> Any:
    """Strip inline GeoJSON/geometry blobs wherever a compact geometry_ref handle is present."""
    if isinstance(value, list):
        return [_strip_large_geometry(item) for item in value]
    if isinstance(value, Mapping):
        has_ref = bool(value.get("geometry_ref"))
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            if has_ref and key in ("geojson", "geometry"):
                continue
            cleaned[key] = _strip_large_geometry(item)
        return cleaned
    return value


def _compact_observation_content(obs: ToolObservation) -> str:
    """Serialize a ToolObservation while stripping large geometry blobs covered by geometry_ref."""
    payload = dict(obs.payload) if isinstance(obs.payload, Mapping) else {"raw": obs.payload}
    compacted_payload = (
        payload
        if obs.tool_name == "get_feature_geometry"
        else _strip_large_geometry(payload)
    )
    compacted = {
        "tool": obs.tool_name,
        "status": obs.status,
        "tool_call_id": obs.tool_call_id,
        "payload": compacted_payload,
    }
    return json.dumps(compacted, ensure_ascii=False, default=str, sort_keys=True)


def _evidence_item_key(item: Mapping[str, Any], index: int) -> str:
    evidence_id = item.get("evidence_id")
    if isinstance(evidence_id, str) and evidence_id:
        return evidence_id
    citation_id = item.get("citation_id")
    if isinstance(citation_id, str) and citation_id:
        return f"citation:{citation_id}"
    return f"idx:{index}"


def _evidence_items_map(items: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for idx, item in enumerate(items):
        key = _evidence_item_key(item, idx)
        mapping[key] = json.dumps(item, ensure_ascii=False, default=str, sort_keys=True)
    return mapping


def _group_observation_batches(observations: Sequence[Any]) -> list[list[Any]]:
    """Group consecutive observations that share a non-empty batch_id."""
    batches: list[list[Any]] = []
    current_batch_id: str | None = None
    for obs in observations:
        batch_id = getattr(obs, "batch_id", None) or None
        if batch_id is not None and batches and current_batch_id == batch_id:
            batches[-1].append(obs)
        else:
            batches.append([obs])
            current_batch_id = batch_id
    return batches


def _build_turn_state_update(
    *,
    prev_snapshot: Mapping[str, Any],
    current_snapshot: Mapping[str, Any],
    current_catalog_items: Sequence[Mapping[str, Any]] | None = None,
    catalog_header: str,
    control_text: str,
) -> str | None:
    """Build a compact trailing state delta containing only fields changed since prev_snapshot."""
    changed_sections: list[str] = []
    if current_snapshot["evidence_text"] != prev_snapshot.get("evidence_text"):
        prev_items_map = prev_snapshot.get("evidence_items_by_id")
        current_items_map = current_snapshot.get("evidence_items_by_id")
        if (
            isinstance(prev_items_map, Mapping)
            and isinstance(current_items_map, Mapping)
            and current_catalog_items is not None
        ):
            removed_keys = [key for key in prev_items_map if key not in current_items_map]
            added_or_changed = [
                item
                for idx, item in enumerate(current_catalog_items)
                if prev_items_map.get(_evidence_item_key(item, idx))
                != current_items_map.get(_evidence_item_key(item, idx))
            ]
            if removed_keys:
                changed_sections.append(f"{catalog_header}:\n{current_snapshot['evidence_text']}")
            elif added_or_changed:
                delta_evidence_text = json.dumps(
                    added_or_changed,
                    ensure_ascii=False,
                    default=str,
                    sort_keys=True,
                )
                changed_sections.append(f"{catalog_header}:\n{delta_evidence_text}")
        else:
            changed_sections.append(f"{catalog_header}:\n{current_snapshot['evidence_text']}")
    if current_snapshot["runtime_facts_text"] != prev_snapshot.get("runtime_facts_text"):
        changed_sections.append(f"Runtime Facts:\n{current_snapshot['runtime_facts_text']}")
    if current_snapshot["map_context_json"] != prev_snapshot.get("map_context_json"):
        changed_sections.append(f"Map Context:\n{current_snapshot['map_context_json']}")
    if list(current_snapshot["control_actions"]) != list(prev_snapshot.get("control_actions") or ()):
        actions_label = ", ".join(current_snapshot["control_actions"]) or "None."
        changed_sections.append(f"Available Control Actions: {actions_label}\n{control_text}")
    if not changed_sections:
        return None
    return "[Turn State Update]\n" + "\n\n".join(changed_sections)


class MainController:
    def __init__(
        self,
        *,
        model_client: StageModelClient,
        tool_registry: ToolRegistry,
    ) -> None:
        self.model_client = model_client
        self.tool_registry = tool_registry

    async def decide(
        self,
        *,
        projection: Any | None = None,
        action_state: ExecutableActionState | None = None,
        observations: Sequence[ToolObservation] = (),
        stage_policy: LLMStagePolicy,
        model_name: str | None = None,
        question: str | None = None,
        context_summary: str | None = None,
        working_evidence: Sequence[Mapping[str, Any]] | None = None,
        available_tool_names: set[str] | frozenset[str] | None = None,
        available_control_actions: set[str] | frozenset[str] | None = None,
        audit_context: Mapping[str, Any] | None = None,
        prefix_state: dict[str, Any] | None = None,
    ) -> ControllerDecision:
        if projection is not None:
            effective_question = projection.user_question
            effective_context_summary = projection.conversation_text
            effective_working_evidence = projection.working_evidence
            effective_evidence_catalog = (
                projection.evidence_catalog if hasattr(projection, "evidence_catalog") and projection.evidence_catalog
                else effective_working_evidence
            )
            effective_runtime_facts = (
                _thaw(projection.runtime_facts) if hasattr(projection, "runtime_facts") and projection.runtime_facts
                else {}
            )
            effective_user_ui_selections = (
                _thaw(projection.user_ui_selections)
                if hasattr(projection, "user_ui_selections") and projection.user_ui_selections
                else {}
            )
            effective_client_hints = (
                _thaw(projection.client_hints)
                if hasattr(projection, "client_hints") and projection.client_hints
                else {}
            )
            effective_map_context = (
                _thaw(projection.map_context)
                if hasattr(projection, "map_context") and projection.map_context
                else None
            )
            effective_publication_evidence_budget = (
                _thaw(projection.publication_evidence_budget)
                if hasattr(projection, "publication_evidence_budget") and projection.publication_evidence_budget
                else {}
            )
        else:
            effective_question = question or ""
            effective_context_summary = context_summary or ""
            effective_working_evidence = working_evidence or ()
            effective_evidence_catalog = effective_working_evidence
            effective_runtime_facts = {}
            effective_user_ui_selections = {}
            effective_client_hints = {}
            effective_map_context = None
            effective_publication_evidence_budget = {}

        if action_state is None:
            capabilities = (
                frozenset(available_tool_names)
                if available_tool_names is not None
                else frozenset(self.tool_registry.names())
            )
            control_actions = (
                frozenset(available_control_actions)
                if available_control_actions is not None
                else frozenset({COMPOSE_ANSWER_ACTION, DIRECT_ANSWER_ACTION})
            )
            selectable_ids = frozenset(
                ev.get("evidence_id")
                for ev in effective_evidence_catalog
                if isinstance(ev, Mapping) and ev.get("evidence_id")
            )
            evidence_id_aliases = {
                str(ev.get("citation_id")): str(ev.get("evidence_id"))
                for ev in effective_evidence_catalog
                if isinstance(ev, Mapping)
                and ev.get("citation_id")
                and ev.get("evidence_id")
            }
            action_state = ExecutableActionState(
                available_capabilities=capabilities,
                available_control_actions=control_actions,
                selectable_evidence_ids=selectable_ids,
                evidence_id_aliases=evidence_id_aliases,
                has_evidence=bool(selectable_ids),
            )

        active_specs = self.tool_registry.specs_for(action_state.available_capabilities)
        tools_text_parts = []
        for spec in active_specs:
            spec_desc = [f"- {spec.name}: {spec.description}"]
            if getattr(spec, "use_when", None):
                spec_desc.append(f"  When to use: {spec.use_when}")
            if getattr(spec, "avoid_when", None):
                spec_desc.append(f"  Avoid when: {spec.avoid_when}")
            tools_text_parts.append("\n".join(spec_desc))
        tools_text = "\n".join(tools_text_parts) if tools_text_parts else "No external tools available."

        control_contracts = build_control_action_contracts(action_state.allowed_answer_kinds)
        control_actions_text_parts = []
        for act in sorted(action_state.available_control_actions):
            if act in control_contracts:
                c = control_contracts[act]
                control_actions_text_parts.append(
                    f"- {c.name}: {c.purpose}\n"
                    f"  When to use: {c.use_when}\n"
                    f"  Avoid when: {c.avoid_when}\n"
                    f"  Schema: {json.dumps(c.input_schema, ensure_ascii=False, sort_keys=True)}"
                )
        control_text = "\n".join(control_actions_text_parts) if control_actions_text_parts else "None."

        tool_schemas = build_openai_tool_schemas(
            self.tool_registry,
            action_state.available_capabilities,
        ) + control_action_tool_schemas(action_state)

        raw_catalog_items = _thaw(tuple(effective_evidence_catalog))
        catalog_items: list[dict[str, Any]] = [
            dict(item) if isinstance(item, Mapping) else {"value": item}
            for item in raw_catalog_items
        ]
        evidence_text = json.dumps(
            raw_catalog_items,
            ensure_ascii=False,
            default=str,
            sort_keys=True,
        )
        evidence_items_by_id = _evidence_items_map(catalog_items)

        runtime_facts_text = (
            json.dumps(effective_runtime_facts, ensure_ascii=False, default=str, sort_keys=True)
            if effective_runtime_facts
            else "None."
        )

        map_context_json = (
            json.dumps(dict(effective_map_context), ensure_ascii=False, default=str, sort_keys=True)
            if effective_map_context
            else "None."
        )

        control_actions_sig = sorted(action_state.available_control_actions)

        clarify_instruction = ""
        if CLARIFY_ACTION in action_state.available_control_actions:
            clarify_instruction = (
                "- Runtime has authoritative ambiguous entity candidates. If user confirmation is required, call "
                "clarify with no arguments. Do not invent clarification text or candidate options.\n"
            )

        system_prompt = (
            "You are the Main Controller and semantic planner for the GeoAI Agent.\n"
            "Choose the next action(s) from the current Action Space. "
            "Emit native action call(s) via tool calling and no JSON text. Executable capabilities and "
            "control actions share this model-facing call channel, while the runtime keeps their "
            "execution semantics separate.\n\n"
            "Action Space:\n"
            f"1. Control Actions:\n{control_text}\n\n"
            f"2. Executable Capabilities (Tools):\n{tools_text}\n\n"
            "Rules:\n"
            "- STRICT PROTOCOL: Every planning step MUST emit native tool call(s) via `tool_calls` (never return 0 tool calls / plain-text answer). Emit strictly ONE tool call per step for control actions or server-side side-effecting tools, and NEVER emit 2+ browser tools or 2+ side-effecting tools in the same step. When multiple independent read-only operations are needed (e.g., calling retrieve_kb and query_geospatial_data together, computing spatial_overlay intersection and difference together, or pairing independent read-only server tools with at most ONE browser tool such as retrieve_kb + get_feature_geometry), you are encouraged to emit them in parallel in the same planning step. When ready to answer with evidence, call `compose_answer`; when evidence is missing after retrieval, call `limitation`; for non-knowledge chat, call `direct_answer`.\n"
            "- Use the model's native tool-calling channel for every action. Do not encode any Controller action as JSON text.\n"
            "- When the user explicitly requests invoking an action or testing an operation with specific parameters (such as a file_ref, layer_ref, feature_ref, coordinates, or adcode), execute the corresponding tool call with those exact arguments first and report the observed outcome; do not preemptively refuse or answer without invoking the tool.\n"
            "- For layer feature inspection, use inspect_layer_features with a layer_ref from user_layers and the requested offset/limit pagination parameters.\n"
            "- To inspect exact feature geometry, call get_feature_geometry with the target feature_ref from prior inspect_layer_features observations or user_layers.\n"
            "- For any requested read or inspection, check current-turn Observations for a successful result matching the tool, reference, and all requested parameters (including offset and limit). A mismatched parameter does not satisfy the read (for example, offset=0 does not satisfy a request for offset=20). A matching result satisfies only that read substep: do not repeat it, continue remaining requested steps, and finalize only when the full user request is satisfied. Historical context or prior-turn reads do not satisfy a requested read in this turn; when no matching successful current-turn observation exists, call the required tool (for a feature_ref geometry read, call get_feature_geometry for the requested feature_ref).\n"
            "- For a repeated read, obtain exactly two successful current-turn reads for the same reference when the user did not specify a count: make the first call if there are none, and make one more call if there is only one. Once two are present, compare the feature refs and geometry values, provide the comparison and continue any other requested steps; do not repeat that read. Finalize only when the full user request is satisfied.\n"
            "- For spatial relation checks against a region or geometry: if the feature geometry is not yet in current-turn Observations, first call get_feature_geometry; once geometry is available in observations, call query_spatial_relation (for example left={\"geometry\": geometry}, right={\"region\": {\"region_name\": ...}}, relation=\"within\") before concluding.\n"
            "- For multi-step workflows combining knowledge retrieval and GIS operations, execute each required step in dependency order (such as retrieve_kb, import_vector_dataset, set_vector_style, fit_vector_layer) and finalize with compose_answer citing the retrieved evidence.\n"
            "- For standard-driven site selection compliance review (建设项目选址合规审查 / 退距压占核查): "
            "(1) Ensure the proposed site geometry is available: if the user uploaded a file in available_files not yet imported, call import_vector_dataset -> inspect_layer_features -> get_feature_geometry (if already imported in user_layers, go straight to inspect_layer_features / get_feature_geometry); "
            "(2) Call retrieve_kb to retrieve the applicable setback/control-zone standard clause and note its exact distance_m and evidence_id; "
            "(3) Call query_geospatial_data on target_table=\"spatial_control_features\" with operation=\"distance\" (NEVER use operation=\"nearest\" on a Polygon site—'nearest' only accepts Point geometry), limit=20 (whenever select_fields includes \"geometry\", limit MUST be <= 20), select_fields=[\"feature_code\",\"name\",\"category\",\"road_class\",\"geometry\"], and spatial={\"geometry\": site_geom, \"distance_m\": 500} (recommended distance_m=500 to cover compliant sites 200m+ away) to fetch nearby highways/rivers/railways/pipelines/redlines (each returned row carries a compact geometry_ref handle); "
            "(4) Distinguish geometry types before buffering: for linear or point setback features (highway, river, railway, pipeline), call create_buffer preferring per-row geometry_ref (or geometry_refs=[...] grouping ONLY same-category features via ST_Union, never mixing categories) with distance_m=<exact threshold from retrieved standard>, source_evidence_id=<evidence_id from retrieved standard>, and constraint_subject=<controlled object/grade such as expressway, provincial, river>; for Polygon rigid prohibition zones (such as ecological_redline / 生态保护红线 or existing Polygon control zones), NEVER call create_buffer—go straight to spatial_overlay(intersection/difference) directly on the Polygon geometry_ref; "
            "(5) Call spatial_overlay preferring geometry_ref handles (e.g. left={\"geometry_ref\": site_geometry_ref} or left={\"geometry\": site_geom}, right={\"geometry_ref\": buffer_or_zone_ref}) with operation=\"intersection\" to compute overlap_area_m2 / overlap_ratio_pct / net_usable_area_m2, and if overlapping call spatial_overlay with operation=\"difference\" to obtain the net usable geometry (when both are needed for independent operands, emit intersection and difference in parallel); "
            "(6) Call render_geojson_layer preferring geometry_ref handles (or layers=[...] batching all compliance layers in one call) to visualize results using semantic name prefixes so the 2D workbench groups them cleanly: \"[管控带] <feature>\" (stroke #f59e0b, fill #fbbf24 opacity 0.25), \"[压占冲突] <feature>\" (stroke #dc2626, fill #ef4444 opacity 0.45, when overlapping), and \"[合规净用地] <site>\" (stroke #16a34a, fill #22c55e opacity 0.30); "
            "(7) Never repeat an identical query_geospatial_data, create_buffer, spatial_overlay, or render_geojson_layer call when an ok/browser_succeeded observation with the same arguments already exists in the current turn. Once render_geojson_layer returns browser_succeeded, move straight to compose_answer (selecting BOTH the retrieved standard evidence_id(s) AND the PostGIS buffer/overlay evidence_id(s), reporting exact area metrics and citations) unless another missing constraint from the user request remains.\n"
            "- To finalize a knowledge answer, call compose_answer with answer_kind=knowledge_answer and selected_evidence_ids=[...].\n"
            "- You may directly select evidence from the Evidence Catalog (including historical session evidence) for compose_answer without re-retrieving if it is sufficient.\n"
            "- If evidence is insufficient, call retrieve_kb to search the knowledge base or search_evidence_memory to search historical evidence. Once relevant standard clauses matching the current question appear in the Evidence Catalog, NEVER repeat retrieve_kb with the same or nearly identical query—proceed immediately to spatial tools or compose_answer.\n"
            "- For broad or unspecified standards knowledge requests, search with retrieve_kb using the user's request and existing conversation topics. Do not invent a standard topic; use retrieved results to discover relevant evidence before answering.\n"
            "- For standards catalogue questions asking which/all/list/count standards apply to the current administrative region, use list_applicable_standards. Do NOT use retrieve_kb Top-K as proof of a complete catalogue. For a specific standard's content, clause, requirement, explanation, or evidence, use retrieve_kb instead.\n"
            "- For a region-qualified standards catalogue request, the named region is the required retrieval scope even when the user did not explicitly ask to operate the map. If active_region is missing or differs from that named region and select_region is available, call select_region as the only action for this planning step. After the browser receipt updates active_region, use list_applicable_standards on the next planning step. Do not call retrieve_kb or emit another tool call in the same step as select_region.\n"
            "- If the user explicitly asks to switch/select an administrative region and the current active_region is different, call select_region. Use locate_map only for viewport movement; locate_map does not change active_region or retrieval scope.\n"
            "- Judge Evidence Catalog entries by relevance to the current user question. An empty catalog, no matching entry, or entries only about older/unrelated topics is an evidence gap for the current question, not proof that the knowledge base has no data. For a current knowledge request with no matching support in the catalog, call retrieve_kb for the current question before concluding there is no supporting knowledge.\n"
            "- When the request asks about multiple facts, select relevant evidence covering all requested facts before composing the answer.\n"
            "- Use limitation for a fact-seeking knowledge request only after a current-turn retrieval returns no relevant matches or the tool reports failure/unavailability; spatial entity resolution failure may also require limitation. Never invent a retrieval result or cite unrelated evidence. If the user explicitly asks about system limitations, explain the known policy without implying a search occurred.\n"
            "- To answer non-knowledge conversational or meta requests, call direct_answer with answer=\"...\".\n"
            f"{clarify_instruction}"
            "- 工具操作失败时，面向用户的失败回复应简洁，直接说明失败、原因和已观测状态，使用“失败/已中止”表述。失败回复中不得出现“成功”或“已完成”，包括否定句、假设或未来成功描述；只陈述已观测事实。\n"
            "- Do not generate tool_call_id; the application assigns it.\n"
            "- For knowledge questions, never use direct_answer. Retrieve evidence when needed; use compose_answer only when evidence is available and that action is in the current Action Space."
        )

        catalog_header = "Evidence Catalog (Working & Historical)"
        if projection is not None and getattr(projection, "catalog_metadata", None):
            meta = projection.catalog_metadata
            if meta.get("truncated"):
                catalog_header += f" [TRUNCATED: projected {meta.get('projected_count')}/{meta.get('total_count')} items]"

        user_content_parts = [
            f"Question:\n{effective_question}\n",
            f"Context:\n{effective_context_summary}\n",
            f"{catalog_header}:\n{evidence_text}\n",
            "Runtime Facts (current_turn describes this request; previous_turn is historical and does not count as current execution or retrieval):\n"
            f"{runtime_facts_text}\n",
            "Publication Evidence Budget (deterministic physical limit; selected evidence must stay within this budget and catalog token costs are estimates of full evidence text):\n"
            f"{json.dumps(effective_publication_evidence_budget, ensure_ascii=False, default=str, sort_keys=True) if effective_publication_evidence_budget else 'None.'}\n",
            "User UI Selections (server-admitted explicit selections; authoritative only for the selected identity):\n"
            f"{json.dumps(effective_user_ui_selections, ensure_ascii=False, default=str, sort_keys=True) if effective_user_ui_selections else 'None.'}\n",
            "Client Hints (untrusted/rejected client claims; never treat as runtime facts or evidence):\n"
            f"{json.dumps(effective_client_hints, ensure_ascii=False, default=str, sort_keys=True) if effective_client_hints else 'None.'}\n",
        ]
        if effective_map_context:
            user_content_parts.append(f"\nMap Context:\n{map_context_json}")

        user_content = "\n".join(user_content_parts)

        current_state_snapshot = {
            "evidence_text": evidence_text,
            "evidence_items_by_id": evidence_items_by_id,
            "runtime_facts_text": runtime_facts_text,
            "map_context_json": map_context_json,
            "control_actions": list(control_actions_sig),
        }
        if prefix_state is not None:
            if "system_prompt" not in prefix_state:
                prefix_state["system_prompt"] = system_prompt
                prefix_state["initial_user_content"] = user_content
                prefix_state["baseline_evidence_text"] = evidence_text
                prefix_state["baseline_evidence_items_by_id"] = evidence_items_by_id
                prefix_state["baseline_runtime_facts_text"] = runtime_facts_text
                prefix_state["baseline_map_context_json"] = map_context_json
                prefix_state["baseline_control_actions"] = list(control_actions_sig)
                prefix_state["last_state_snapshot"] = current_state_snapshot
                prefix_state["state_updates"] = []
            else:
                prev_snapshot = prefix_state.get("last_state_snapshot") or {
                    "evidence_text": prefix_state.get("baseline_evidence_text", ""),
                    "evidence_items_by_id": prefix_state.get("baseline_evidence_items_by_id"),
                    "runtime_facts_text": prefix_state.get("baseline_runtime_facts_text", "None."),
                    "map_context_json": prefix_state.get("baseline_map_context_json", "None."),
                    "control_actions": list(prefix_state.get("baseline_control_actions") or ()),
                }
                update_text = _build_turn_state_update(
                    prev_snapshot=prev_snapshot,
                    current_snapshot=current_state_snapshot,
                    current_catalog_items=catalog_items,
                    catalog_header=catalog_header,
                    control_text=control_text,
                )
                if update_text is not None:
                    state_updates = prefix_state.setdefault("state_updates", [])
                    obs_count = len(observations)
                    if state_updates and int(state_updates[-1][0]) == obs_count:
                        state_updates[-1] = [obs_count, update_text]
                    else:
                        state_updates.append([obs_count, update_text])
                    prefix_state["last_state_snapshot"] = current_state_snapshot

            effective_system_prompt = prefix_state["system_prompt"]
            effective_initial_user_content = prefix_state["initial_user_content"]
            state_updates_by_obs_count = {
                int(entry[0]): str(entry[1])
                for entry in (prefix_state.get("state_updates") or ())
                if isinstance(entry, (list, tuple)) and len(entry) == 2
            }
        else:
            effective_system_prompt = system_prompt
            effective_initial_user_content = user_content
            state_updates_by_obs_count = {}

        base_messages: list[dict[str, Any]] = [
            {"role": "system", "content": effective_system_prompt},
            {"role": "user", "content": effective_initial_user_content},
        ]
        if 0 in state_updates_by_obs_count:
            base_messages.append({"role": "user", "content": state_updates_by_obs_count[0]})

        seen_obs_count = 0
        for batch in _group_observation_batches(observations):
            base_messages.append(
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": obs.tool_call_id,
                            "type": "function",
                            "function": {
                                "name": obs.tool_name,
                                "arguments": json.dumps(
                                    dict(getattr(obs, "arguments", {}) or {}),
                                    ensure_ascii=False,
                                    default=str,
                                    sort_keys=True,
                                ),
                            },
                        }
                        for obs in batch
                    ],
                }
            )
            for obs in batch:
                base_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": obs.tool_call_id,
                        "name": obs.tool_name,
                        "content": _compact_observation_content(obs),
                    }
                )
            seen_obs_count += len(batch)
            if seen_obs_count in state_updates_by_obs_count:
                base_messages.append(
                    {"role": "user", "content": state_updates_by_obs_count[seen_obs_count]}
                )
        messages = tuple(base_messages)

        execution = stage_policy.for_stage("controller")
        call_id = str(uuid4())
        deadline_at = monotonic() + execution.timeout_seconds
        protocol_errors: list[str] = []

        async def generate_candidate(attempt):
            remaining = deadline_at - monotonic()
            if remaining <= 0:
                raise TimeoutError("controller model call deadline exceeded")
            attempt_messages = messages
            if attempt.clean_retry and protocol_errors:
                last_err = protocol_errors[-1]
                attempt_messages = (
                    *messages,
                    {
                        "role": "user",
                        "content": (
                            "Protocol Correction Required:\n"
                            f"Your previous response violated the tool-calling contract: {last_err}.\n"
                            "You MUST emit valid native tool call(s) in this step "
                            "(do NOT emit plain text without a tool call, and do NOT emit disallowed parallel calls).\n"
                            "- If sufficient evidence is already in the Evidence Catalog, call `compose_answer` "
                            "with `answer_kind=\"knowledge_answer\"` and `selected_evidence_ids`.\n"
                            "- If retrieval returned no relevant evidence, call `limitation`.\n"
                            "- Otherwise, emit ONLY the single next required tool call."
                        ),
                    },
                )
            request = ModelRequest(
                stage="controller",
                messages=attempt_messages,
                request_reasoning=(
                    execution.request_reasoning
                    if attempt.request_reasoning is None
                    else attempt.request_reasoning
                ),
                model_name=model_name,
                temperature=(0.2 if attempt.temperature is None else attempt.temperature),
                call_id=call_id,
                attempt=attempt.protocol_attempt,
                timeout_seconds=remaining,
                response_schema=None,
                tools=tool_schemas,
                parallel_tool_calls=(False if attempt.clean_retry else (True if tool_schemas else None)),
                audit_context={
                    **dict(audit_context or {}),
                    "action_surface": {
                        "available_capabilities": sorted(action_state.available_capabilities),
                        "available_control_actions": sorted(action_state.available_control_actions),
                        "selectable_evidence_ids": sorted(action_state.selectable_evidence_ids),
                        "allowed_answer_kinds": sorted(action_state.allowed_answer_kinds),
                    },
                    "tool_contracts": {
                        "tools_text": tools_text,
                        "control_actions_text": control_text,
                    },
                } if audit_context is not None else None,
            )
            try:
                return await self.model_client.complete(request)
            except ValueError as exc:
                return exc

        _non_repeatable_tools = frozenset({
            "query_geospatial_data",
            "create_buffer",
            "spatial_overlay",
            "render_geojson_layer",
        })

        def _strip_nones(val: Any) -> Any:
            if isinstance(val, Mapping):
                return {str(k): _strip_nones(v) for k, v in val.items() if v is not None}
            if isinstance(val, (list, tuple)):
                return [_strip_nones(v) for v in val]
            return val

        def _args_sig(tool_name: str, args: Mapping[str, Any]) -> tuple[str, str]:
            return (
                tool_name,
                json.dumps(_strip_nones(args), ensure_ascii=False, sort_keys=True, default=str),
            )

        completed_signatures: set[tuple[str, str]] = set()
        for obs in observations:
            if (
                obs.tool_name in _non_repeatable_tools
                and obs.status in {"ok", "browser_succeeded"}
                and getattr(obs, "arguments", None)
            ):
                obs_args = dict(obs.arguments)
                if obs_args:
                    completed_signatures.add(_args_sig(obs.tool_name, obs_args))

        def validate_candidate(response: Any) -> ControllerDecision:
            try:
                if isinstance(response, ValueError):
                    raise response
                decision = self._parse_model_response(
                    response,
                    state=action_state,
                    tool_call_id=call_id,
                )
                sub_decisions = decision.parallel_decisions or (decision,)
                for sub in sub_decisions:
                    if (
                        sub.action == TOOL_CALL_ACTION
                        and sub.tool in _non_repeatable_tools
                        and sub.arguments
                    ):
                        sig = _args_sig(sub.tool, dict(sub.arguments))
                        if sig in completed_signatures:
                            raise ControllerOutputError(
                                f"duplicate identical {sub.tool} call: an ok/browser_succeeded observation "
                                "with identical arguments already exists in the current turn; proceed to "
                                "the next missing constraint or call compose_answer"
                            )
                return decision
            except ValueError as exc:
                protocol_errors.append(str(exc))
                raise

        try:
            return await execute_structured_candidate(
                generate=generate_candidate,
                validate=validate_candidate,
            )
        except StructuredCandidateProtocolError as exc:
            raise ControllerOutputError(
                f"controller must return one native action call: {exc}"
            ) from exc

    def _parse_model_response(
        self,
        response,
        *,
        state: ExecutableActionState,
        tool_call_id: str,
    ) -> ControllerDecision:
        tool_calls = tuple(getattr(response, "tool_calls", ()) or ())
        if len(tool_calls) == 0:
            raise ControllerOutputError(
                "controller must emit at least one native action call per planning step (received 0)"
            )
        if len(tool_calls) == 1:
            return controller_decision_from_tool_call(
                tool_calls[0],
                state=state,
                registry=self.tool_registry,
            )

        readonly_server_decisions: list[ControllerDecision] = []
        browser_decisions: list[ControllerDecision] = []
        side_effect_count = 0

        for tool_call in tool_calls:
            decision = controller_decision_from_tool_call(
                tool_call,
                state=state,
                registry=self.tool_registry,
            )
            if decision.action != TOOL_CALL_ACTION or not decision.tool:
                raise ControllerOutputError(
                    "controller parallel tool calls cannot mix control actions with tools "
                    f"(received {len(tool_calls)})"
                )
            spec = self.tool_registry.get(decision.tool)
            if spec.side_effect:
                side_effect_count += 1
            if spec.provider == "browser":
                browser_decisions.append(decision)
            elif spec.side_effect:
                raise ControllerOutputError(
                    "controller parallel tool calls cannot include side-effecting server tools "
                    f"(received {len(tool_calls)})"
                )
            else:
                readonly_server_decisions.append(decision)

        if len(browser_decisions) > 1 or side_effect_count > 1:
            raise ControllerOutputError(
                "controller parallel tool calls allow read-only non-browser server tools plus at most "
                f"one browser tool (no 2+ browser tools or 2+ side-effect tools; received {len(tool_calls)})"
            )

        ordered_decisions = [*readonly_server_decisions, *browser_decisions]
        return replace(ordered_decisions[0], parallel_decisions=tuple(ordered_decisions))
