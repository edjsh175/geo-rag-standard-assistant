"""Grounded answer generation from immutable Frozen Evidence."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
import json
from time import monotonic
from typing import Any, Mapping
from uuid import uuid4

from app.services.agent.contracts import FrozenEvidenceSnapshot
from app.services.agent.model_client import ModelRequest, StageModelClient
from app.services.agent.stage_policy import LLMStagePolicy
from app.services.agent.structured_candidate import (
    StructuredCandidateProtocolError,
    execute_structured_candidate,
    extract_json_object,
)


class AnswerGenerationError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class AnswerUnit:
    unit_id: str
    text: str
    citations: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class GeneratedAnswer:
    kind: str
    answer: str
    citations: tuple[str, ...] = ()
    units: tuple[AnswerUnit, ...] = ()


_SIMPLE_JSON_ESCAPES = {
    '"': '"',
    "\\": "\\",
    "/": "/",
    "b": "\b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
}


class _IncrementalAnswerTextStreamer:
    """Incrementally decode and emit only `"text"` string values from streamed answer JSON."""

    def __init__(self, on_delta: Callable[[str], None]) -> None:
        self._on_delta = on_delta
        self._in_string = False
        self._streaming_text = False
        self._expecting_text_value = False
        self._last_string: str | None = None
        self._key_buf: list[str] = []
        self._escape_buf = ""
        self._pending_surrogate: int | None = None
        self._has_emitted_unit = False
        self._need_unit_separator = False
        self._current_unit_emitted = False

    def _emit_char(self, ch: str, emit_buf: list[str]) -> None:
        if self._streaming_text:
            if self._need_unit_separator and ch:
                emit_buf.append("\n\n")
                self._need_unit_separator = False
            emit_buf.append(ch)
            self._current_unit_emitted = True
        else:
            self._key_buf.append(ch)

    def _flush_pending_surrogate(self, emit_buf: list[str]) -> None:
        if self._pending_surrogate is not None:
            self._emit_char(chr(self._pending_surrogate), emit_buf)
            self._pending_surrogate = None

    def feed(self, chunk: str) -> None:
        if not chunk:
            return
        emit_buf: list[str] = []
        for ch in chunk:
            if not self._in_string:
                if ch in " \t\r\n":
                    continue
                if ch == ":":
                    self._expecting_text_value = self._last_string == "text"
                elif ch in (",", "{", "}", "[", "]"):
                    self._expecting_text_value = False
                    self._last_string = None
                elif ch == '"':
                    self._in_string = True
                    if self._expecting_text_value:
                        self._streaming_text = True
                        self._expecting_text_value = False
                        self._current_unit_emitted = False
                        self._need_unit_separator = self._has_emitted_unit
                    else:
                        self._streaming_text = False
                        self._key_buf.clear()
                else:
                    self._expecting_text_value = False
                continue

            if self._escape_buf:
                if self._escape_buf == "\\":
                    if ch == "u":
                        self._escape_buf = "\\u"
                        continue
                    self._flush_pending_surrogate(emit_buf)
                    decoded = _SIMPLE_JSON_ESCAPES.get(ch, ch)
                    self._escape_buf = ""
                    self._emit_char(decoded, emit_buf)
                    continue

                self._escape_buf += ch
                if len(self._escape_buf) == 6:
                    hex_part = self._escape_buf[2:]
                    self._escape_buf = ""
                    try:
                        code = int(hex_part, 16)
                    except ValueError:
                        self._flush_pending_surrogate(emit_buf)
                        self._emit_char(f"\\u{hex_part}", emit_buf)
                        continue
                    if 0xD800 <= code <= 0xDBFF:
                        self._flush_pending_surrogate(emit_buf)
                        self._pending_surrogate = code
                    elif 0xDC00 <= code <= 0xDFFF and self._pending_surrogate is not None:
                        high = self._pending_surrogate
                        self._pending_surrogate = None
                        combined = 0x10000 + ((high - 0xD800) << 10) + (code - 0xDC00)
                        self._emit_char(chr(combined), emit_buf)
                    else:
                        self._flush_pending_surrogate(emit_buf)
                        self._emit_char(chr(code), emit_buf)
                continue

            if ch == "\\":
                self._escape_buf = "\\"
            elif ch == '"':
                self._flush_pending_surrogate(emit_buf)
                if self._streaming_text:
                    if self._current_unit_emitted:
                        self._has_emitted_unit = True
                    self._streaming_text = False
                    self._need_unit_separator = False
                    self._last_string = None
                else:
                    self._last_string = "".join(self._key_buf)
                    self._key_buf.clear()
                self._in_string = False
            else:
                self._flush_pending_surrogate(emit_buf)
                self._emit_char(ch, emit_buf)

        if emit_buf:
            self._on_delta("".join(emit_buf))

    def flush(self) -> None:
        if self._pending_surrogate is not None:
            emit_buf: list[str] = []
            self._flush_pending_surrogate(emit_buf)
            if emit_buf:
                self._on_delta("".join(emit_buf))


_READABILITY_GUIDANCE = """Answer readability requirements:
- Follow the user's language. Answer simple questions directly and briefly.
- For a long answer, give the conclusion first, then put important limitations in their own paragraph before supporting details or lists.
- Give each paragraph one main point. Use Markdown lists for enumerations, with one evidence-backed item per list entry; use a table only when comparing several attributes.
- Group standards only by applicability scope explicitly supported by Frozen Evidence. Never infer a region from a standard number or name, and never invent a grouping or standard.
- Express tool fields and enum values in plain user-facing language rather than dumping raw field names or JSON; retain technical field names only when the user explicitly asks about fields or debugging.
- When Frozen Evidence provides a scope_type or an equivalent scope value (such as national or regional), explain that evidence-backed scope in natural language without guessing it from a standard number or name.
- Explain counts and coverage accurately: eligible_count is the total number confirmed applicable, distinct from the number shown on the current page; unresolved_count is the number of standards in the library whose applicable scope has not been determined, not the number confirmed applicable in the requested region; coverage_complete describes whether applicable-scope facts are resolved, not whether results are paginated; next_cursor indicates whether another page is available.
- Treat browser/GIS execution receipts as evidence that an operation ran, never as evidence that a standard applies to a region.
- Never cite EXECUTION_RECEIPT (source=browser_gis) alone to support a business knowledge or spatial compliance claim; do not write a business/norm/compliance conclusion unit that cites only EXECUTION_RECEIPT (browser rendering receipt), and always cite KB_FACT (norms/standards) and/or SPATIAL_FACT (PostGIS computation results) for business and spatial claims.
- When Frozen Evidence indicates a rigid prohibition veto (rigidity_tier="HARD_VETO", e.g., ecological_redline / 生态保护红线压占), explicitly state that the overlap is a rigid prohibition veto (刚性禁建否决项) that cannot be resolved or bypassed by merely deducting the overlapping area.
- Each unit's text must be a complete Markdown block. Preserve its facts and citation binding; do not claim anything beyond its cited evidence."""


class AnswerGenerator:
    def __init__(self, *, model_client: StageModelClient) -> None:
        self.model_client = model_client

    async def generate(
        self,
        *,
        question: str,
        snapshot: FrozenEvidenceSnapshot | None,
        stage_policy: LLMStagePolicy,
        model_name: str | None = None,
        audit_context: Mapping[str, Any] | None = None,
        answer_requirements: Sequence[str] = (),
        answer_mode: str | None = None,
        conversation_summary: str = "",
        on_delta: Callable[[str], None] | None = None,
    ) -> GeneratedAnswer:
        if snapshot is None or not snapshot.items:
            raise AnswerGenerationError(
                "knowledge answers require a non-empty Frozen Evidence snapshot"
            )

        request = self._build_request(
            question=question,
            snapshot=snapshot,
            stage_policy=stage_policy,
            answer_requirements=answer_requirements,
            answer_mode=answer_mode,
            conversation_summary=conversation_summary,
        )
        execution = stage_policy.for_stage("answer_generation")
        call_id = str(uuid4())
        deadline_at = monotonic() + execution.timeout_seconds
        protocol_errors: list[str] = []

        async def generate_candidate(attempt):
            remaining = deadline_at - monotonic()
            if remaining <= 0:
                raise TimeoutError("answer generation model call deadline exceeded")
            attempt_messages = request.messages
            if attempt.clean_retry and protocol_errors:
                last_err = protocol_errors[-1]
                attempt_messages = (
                    *request.messages,
                    {
                        "role": "user",
                        "content": (
                            "Protocol Correction Required:\n"
                            f"Your previous response violated the grounded answer JSON contract: {last_err}.\n"
                            "Return ONLY valid JSON matching the Output JSON Schema with kind=\"knowledge_answer\" "
                            "and non-empty units (each unit must have a unique unit_id, non-empty text, and valid "
                            "citations from Frozen Evidence). Do not include side-effect/control or disallowed fields."
                        ),
                    },
                )
            call = ModelRequest(
                stage="answer_generation",
                messages=attempt_messages,
                request_reasoning=(
                    request.request_reasoning
                    if attempt.request_reasoning is None
                    else attempt.request_reasoning
                ),
                model_name=model_name,
                temperature=(0.2 if attempt.temperature is None else attempt.temperature),
                call_id=call_id,
                attempt=attempt.protocol_attempt,
                timeout_seconds=remaining,
                response_schema=request.response_schema,
                audit_context={
                    **dict(audit_context or {}),
                    "frozen_evidence_snapshot_id": snapshot.snapshot_id,
                } if audit_context is not None else None,
            )
            if on_delta is not None and hasattr(self.model_client, "complete_stream"):
                streamer = _IncrementalAnswerTextStreamer(on_delta)
                response = await self.model_client.complete_stream(
                    call,
                    on_delta=streamer.feed,
                )
                streamer.flush()
                return response.content
            return (await self.model_client.complete(call)).content

        def validate_candidate(content: str | None) -> GeneratedAnswer:
            try:
                return self._parse(content, snapshot=snapshot)
            except ValueError as exc:
                protocol_errors.append(str(exc))
                raise

        try:
            return await execute_structured_candidate(
                generate=generate_candidate,
                validate=validate_candidate,
            )
        except StructuredCandidateProtocolError as exc:
            raise AnswerGenerationError(
                "answer generation failed to produce valid structured output"
            ) from exc

    async def generate_repair(
        self,
        *,
        question: str,
        snapshot: FrozenEvidenceSnapshot,
        base_answer: GeneratedAnswer,
        repair_scope: Mapping[str, Any],
        stage_policy: LLMStagePolicy,
        model_name: str | None = None,
        audit_context: Mapping[str, Any] | None = None,
    ) -> GeneratedAnswer:
        evidence_text = "\n\n".join(
            f"[{item.citation_id}] {item.title} (evidence_class={item.evidence_class}; source={item.source})\n{item.text}"
            for item in snapshot.items
        )
        immutable_units = list(repair_scope.get("immutable_units") or ())
        patch_guidance = (
            "1. PATCH MODE PREFERRED: Output ONLY the revised Editable Units in `units`—do NOT repeat Immutable Units; "
            "the server will automatically re-insert all Immutable Units byte-for-byte in their original positions "
            "(returning the full units array with Immutable Units kept byte-for-byte unchanged is also accepted).\n"
            if immutable_units
            else "1. Preserved units must keep their exact unit_id, text, and citations.\n"
        )
        repair_instructions = (
            "You are performing a constrained repair of a previous answer draft.\n"
            f"Repair Contract Version: {repair_scope.get('contract_version')}\n"
            f"Immutable Units (MUST be preserved exactly, no changes): {immutable_units}\n"
            f"Editable Units (Must be revised to adhere strictly to Frozen Evidence, or omitted): {json.dumps(repair_scope.get('editable_units'), ensure_ascii=False)}\n"
            "Rules:\n"
            f"{patch_guidance}"
            "2. Editable units must only reference allowed evidence from the Frozen Evidence.\n"
            "3. Do not invent new facts or add new units.\n"
            "4. Return only the existing JSON contract: kind='knowledge_answer' and units array; each unit has unit_id, text, and citations. Do not add an answer field.\n"
            "5. Readability guidance below applies only to Editable Units. Immutable Units must remain byte-for-byte unchanged.\n"
            f"{_READABILITY_GUIDANCE}"
        )
        base_units_json = json.dumps(
            [{"unit_id": u.unit_id, "text": u.text, "citations": list(u.citations)} for u in base_answer.units],
            ensure_ascii=False,
        )
        messages = (
            {
                "role": "system",
                "content": f"{repair_instructions}\n\nFrozen Evidence:\n{evidence_text}",
            },
            {
                "role": "user",
                "content": f"Question: {question}\n\nOriginal Draft Units:\n{base_units_json}\n\nRepair the draft according to the contract.",
            },
        )
        execution = stage_policy.for_stage("answer_generation")
        call_id = str(uuid4())
        deadline_at = monotonic() + execution.timeout_seconds
        response_schema = self._output_schema(snapshot)
        protocol_errors: list[str] = []

        async def generate_candidate(attempt):
            remaining = deadline_at - monotonic()
            if remaining <= 0:
                raise TimeoutError("answer generation repair model call deadline exceeded")
            attempt_messages = messages
            if attempt.clean_retry and protocol_errors:
                last_err = protocol_errors[-1]
                attempt_messages = (
                    *messages,
                    {
                        "role": "user",
                        "content": (
                            "Protocol Correction Required:\n"
                            f"Your previous repair response violated the JSON contract: {last_err}.\n"
                            "Return ONLY valid JSON with kind=\"knowledge_answer\" and valid units referencing "
                            "allowed Frozen Evidence citations."
                        ),
                    },
                )
            call = ModelRequest(
                stage="answer_generation",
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
                response_schema=response_schema,
                audit_context={
                    **dict(audit_context or {}),
                    "frozen_evidence_snapshot_id": snapshot.snapshot_id,
                } if audit_context is not None else None,
            )
            return (await self.model_client.complete(call)).content

        def validate_repair_candidate(content: str | None) -> GeneratedAnswer:
            try:
                return self._parse_repair(
                    content,
                    snapshot=snapshot,
                    base_answer=base_answer,
                    repair_scope=repair_scope,
                )
            except ValueError as exc:
                protocol_errors.append(str(exc))
                raise

        try:
            return await execute_structured_candidate(
                generate=generate_candidate,
                validate=validate_repair_candidate,
            )
        except StructuredCandidateProtocolError as exc:
            raise AnswerGenerationError(
                "answer generation repair failed to produce valid structured output"
            ) from exc

    def _build_request(
        self,
        *,
        question: str,
        snapshot: FrozenEvidenceSnapshot,
        stage_policy: LLMStagePolicy,
        answer_requirements: Sequence[str] = (),
        answer_mode: str | None = None,
        conversation_summary: str = "",
    ) -> ModelRequest:
        evidence_text = "\n\n".join(
            f"[{item.citation_id}] {item.title} (evidence_class={item.evidence_class}; source={item.source})\n{item.text}"
            for item in snapshot.items
        )
        output_schema = self._output_schema(snapshot)
        user_sections = [f"Question:\n{question}"]
        if conversation_summary and str(conversation_summary).strip():
            user_sections.append(
                f"Conversation Summary:\n{str(conversation_summary).strip()}"
            )
        if answer_mode and str(answer_mode).strip():
            user_sections.append(f"Answer Mode:\n{str(answer_mode).strip()}")
        cleaned_requirements = [
            str(req).strip() for req in answer_requirements if str(req).strip()
        ]
        if cleaned_requirements:
            req_lines = "\n".join(f"- {req}" for req in cleaned_requirements)
            user_sections.append(f"Controller Requirements:\n{req_lines}")
        user_sections.append(f"Frozen Evidence:\n{evidence_text}")

        messages = (
            {
                "role": "system",
                "content": (
                    "Generate only a grounded answer from the provided Frozen Evidence. "
                    "Return only JSON that satisfies the following schema exactly. "
                    "Do not invent alternative kind labels such as summary or grounded_summary. "
                    "Do not introduce external facts.\n\n"
                    f"{_READABILITY_GUIDANCE}\n\n"
                    f"Output JSON Schema:\n{json.dumps(output_schema, ensure_ascii=False, sort_keys=True)}"
                ),
            },
            {
                "role": "user",
                "content": "\n\n".join(user_sections),
            },
        )
        return ModelRequest(
            stage="answer_generation",
            messages=messages,
            request_reasoning=stage_policy.for_stage(
                "answer_generation"
            ).request_reasoning,
            model_name=None,
            response_schema=output_schema,
        )

    @staticmethod
    def _output_schema(snapshot: FrozenEvidenceSnapshot) -> dict:
        allowed_citations = [item.citation_id for item in snapshot.items]
        return {
            "type": "object",
            "properties": {
                "kind": {"const": "knowledge_answer"},
                "units": {
                    "type": "array",
                    "minItems": 1,
                    "items": {
                        "type": "object",
                        "properties": {
                            "unit_id": {"type": "string", "minLength": 1},
                            "text": {"type": "string", "minLength": 1},
                            "citations": {
                                "type": "array",
                                "minItems": 1,
                                "items": {"type": "string", "enum": allowed_citations},
                            },
                        },
                        "required": ["unit_id", "text", "citations"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["kind", "units"],
            "additionalProperties": False,
        }

    @staticmethod
    def _parse_units(
        content: str | None,
        *,
        snapshot: FrozenEvidenceSnapshot,
        allow_empty_units: bool = False,
    ) -> list[AnswerUnit]:
        payload = extract_json_object(content)
        forbidden_fields = {"map_action", "tool_call", "tool_calls", "action", "actions"}
        if any(f in payload for f in forbidden_fields):
            raise ValueError("answer generator returned disallowed side-effect or control fields")

        allowed_fields = {
            "kind",
            "units",
            "answer",
            "summary",
            "thought",
            "thoughts",
            "reasoning",
            "explanation",
            "commentary",
        }
        if set(payload) - allowed_fields:
            raise ValueError("answer generator returned fields outside grounded answer contract")

        kind = payload.get("kind")
        if kind != "knowledge_answer":
            raise ValueError(
                f"invalid answer kind: expected 'knowledge_answer', got {kind!r}"
            )

        allowed = {item.citation_id for item in snapshot.items}
        raw_units = payload.get("units")
        units: list[AnswerUnit] = []
        if not isinstance(raw_units, list) or (not raw_units and not allow_empty_units):
            raise ValueError("answer units are required")
        seen_ids: set[str] = set()
        for raw_unit in raw_units:
            if not isinstance(raw_unit, dict):
                raise ValueError("invalid answer unit")
            unit_id = raw_unit.get("unit_id")
            text = raw_unit.get("text")
            citations = raw_unit.get("citations")
            if (
                not isinstance(unit_id, str)
                or not unit_id.strip()
                or unit_id in seen_ids
                or not isinstance(text, str)
                or not text.strip()
                or not isinstance(citations, list)
                or not citations
                or not all(isinstance(value, str) and value in allowed for value in citations)
            ):
                raise ValueError("invalid answer unit")
            seen_ids.add(unit_id)
            units.append(
                AnswerUnit(
                    unit_id=unit_id.strip(),
                    text=text.strip(),
                    citations=tuple(citations),
                )
            )
        return units

    @classmethod
    def _parse(
        cls,
        content: str | None,
        *,
        snapshot: FrozenEvidenceSnapshot,
    ) -> GeneratedAnswer:
        units = cls._parse_units(content, snapshot=snapshot, allow_empty_units=False)
        answer = "\n\n".join(unit.text for unit in units)
        citations = tuple(
            dict.fromkeys(citation for unit in units for citation in unit.citations)
        )
        return GeneratedAnswer(
            kind="knowledge_answer",
            answer=answer,
            citations=citations,
            units=tuple(units),
        )

    @classmethod
    def _parse_repair(
        cls,
        content: str | None,
        *,
        snapshot: FrozenEvidenceSnapshot,
        base_answer: GeneratedAnswer,
        repair_scope: Mapping[str, Any],
    ) -> GeneratedAnswer:
        immutable_ids = {
            str(uid)
            for uid in (repair_scope.get("immutable_units") or ())
            if isinstance(uid, str) and uid.strip()
        }
        parsed_units = cls._parse_units(
            content,
            snapshot=snapshot,
            allow_empty_units=bool(immutable_ids),
        )
        returned_ids = {unit.unit_id for unit in parsed_units}

        # Dual-mode repair assembly:
        # - Incremental patch mode: model returned only editable units (omitting all immutable units) ->
        #   deterministically re-insert all immutable units byte-for-byte in base_answer.units order.
        # - Full mode: model included immutable units (or no immutable units exist) -> preserve verbatim
        #   so validate_answer_repair_draft still enforces immutability and ordering invariants.
        if immutable_ids and returned_ids.isdisjoint(immutable_ids):
            base_by_id = {unit.unit_id: unit for unit in base_answer.units}
            returned_by_id = {unit.unit_id: unit for unit in parsed_units}
            final_units: list[AnswerUnit] = []
            for base_unit in base_answer.units:
                if base_unit.unit_id in immutable_ids:
                    final_units.append(base_unit)
                elif base_unit.unit_id in returned_by_id:
                    final_units.append(returned_by_id[base_unit.unit_id])
            for unit in parsed_units:
                if unit.unit_id not in base_by_id:
                    final_units.append(unit)
        else:
            final_units = parsed_units

        if not final_units:
            raise ValueError("answer units are required")

        answer = "\n\n".join(unit.text for unit in final_units)
        citations = tuple(
            dict.fromkeys(citation for unit in final_units for citation in unit.citations)
        )
        return GeneratedAnswer(
            kind="knowledge_answer",
            answer=answer,
            citations=citations,
            units=tuple(final_units),
        )
