"""Optional Claim ↔ Frozen Evidence grounding reviewer."""

from __future__ import annotations

from dataclasses import dataclass
import json
from time import monotonic
from typing import Any, Mapping
from uuid import uuid4

from app.services.agent.answer_generator import GeneratedAnswer
from app.services.agent.contracts import FrozenEvidenceSnapshot
from app.services.agent.model_client import ModelRequest, StageModelClient
from app.services.agent.stage_policy import LLMStagePolicy
from app.services.agent.structured_candidate import (
    StructuredCandidateProtocolError,
    execute_structured_candidate,
    extract_json_object,
)


@dataclass(frozen=True, slots=True)
class ReviewFinding:
    unit_id: str
    status: str
    citations: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ReviewResult:
    verdict: str
    findings: tuple[ReviewFinding, ...]


class GroundingReviewer:
    def __init__(self, *, model_client: StageModelClient) -> None:
        self.model_client = model_client

    async def review(
        self,
        *,
        question: str,
        answer: GeneratedAnswer,
        snapshot: FrozenEvidenceSnapshot,
        stage_policy: LLMStagePolicy,
        model_name: str | None = None,
        audit_context: Mapping[str, Any] | None = None,
    ) -> ReviewResult:
        expected_unit_ids = tuple(unit.unit_id for unit in answer.units)
        allowed_citations = tuple(item.citation_id for item in snapshot.items)
        response_schema = self._output_schema(
            expected_unit_ids=expected_unit_ids,
            allowed_citations=allowed_citations,
        )
        evidence_text = "\n\n".join(
            (
                f"[{item.citation_id}] "
                f"evidence_class={item.evidence_class}; support_scope={item.support_scope}\n"
                f"{item.text}"
            )
            for item in snapshot.items
        )
        messages = (
            {
                "role": "system",
                "content": (
                    "Validate every answer unit against the provided Frozen Evidence. "
                    "Return only JSON that satisfies the Output JSON Schema below.\n"
                    "Rules:\n"
                    "- verdict must be one of \"SUPPORTED\", \"UNSUPPORTED\", or \"OVERSTATED\".\n"
                    "- findings must contain one entry for every unit_id in Answer Units, with unit_id, status (\"SUPPORTED\" | \"UNSUPPORTED\" | \"OVERSTATED\"), and citations.\n"
                    "- CRITICAL FOR SUPPORTED UNITS: When status is \"SUPPORTED\", you MUST echo ALL citation IDs from that unit's `citations` list in Answer Units verbatim—never omit secondary citations, because any missing or mismatched citation ID automatically downgrades the unit to UNSUPPORTED / needs_repair.\n"
                    "- Both KB_FACT (norm/standard clauses) and SPATIAL_FACT (PostGIS spatial computation facts) can support business/spatial claims; EXECUTION_RECEIPT alone cannot solely support a business knowledge claim.\n"
                    "- A compliance refusal or non-execution statement grounded in KB_FACT prohibition rules or guardrail rejection records (e.g., refusing to buffer an ecological redline polygon because the regulation forbids buffering, and using spatial_overlay instead) IS SUPPORTED when citing that KB_FACT or SPATIAL_FACT without fabricating unsupported numbers.\n"
                    "- Do not plan retrieval and do not add external knowledge.\n\n"
                    f"Output JSON Schema:\n{json.dumps(response_schema, ensure_ascii=False, sort_keys=True)}"
                ),
            },
            {
                "role": "user",
                "content": (
                    f"Question:\n{question}\n\nAnswer Units:\n"
                    f"{json.dumps([{'unit_id': unit.unit_id, 'text': unit.text, 'citations': list(unit.citations)} for unit in answer.units], ensure_ascii=False)}\n\n"
                    f"Frozen Evidence:\n{evidence_text}"
                ),
            },
        )
        execution = stage_policy.for_stage("reviewer")
        call_id = str(uuid4())
        deadline_at = monotonic() + execution.timeout_seconds
        protocol_errors: list[str] = []

        async def generate_candidate(attempt):
            remaining = deadline_at - monotonic()
            if remaining <= 0:
                raise TimeoutError("reviewer model call deadline exceeded")
            attempt_messages = messages
            if attempt.clean_retry and protocol_errors:
                last_err = protocol_errors[-1]
                attempt_messages = (
                    *messages,
                    {
                        "role": "user",
                        "content": (
                            "Protocol Correction Required:\n"
                            f"Your previous response violated the reviewer contract: {last_err}.\n"
                            "Return ONLY valid JSON matching the Output JSON Schema, covering every unit_id "
                            "with valid status (\"SUPPORTED\", \"UNSUPPORTED\", or \"OVERSTATED\") and valid citations."
                        ),
                    },
                )
            request = ModelRequest(
                stage="reviewer",
                messages=attempt_messages,
                request_reasoning=(
                    stage_policy.for_stage("reviewer").request_reasoning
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
            return (await self.model_client.complete(request)).content

        def validate_candidate(content: str | None) -> ReviewResult:
            try:
                return self._parse(
                    content,
                    snapshot=snapshot,
                    expected_unit_ids=expected_unit_ids,
                    answer=answer,
                )
            except ValueError as exc:
                protocol_errors.append(str(exc))
                raise

        try:
            return await execute_structured_candidate(
                generate=generate_candidate,
                validate=validate_candidate,
            )
        except StructuredCandidateProtocolError as exc:
            raise ValueError("reviewer returned invalid structured output") from exc

    @staticmethod
    def _output_schema(
        *,
        expected_unit_ids: tuple[str, ...],
        allowed_citations: tuple[str, ...],
    ) -> dict[str, Any]:
        finding_count = len(expected_unit_ids)
        return {
            "type": "object",
            "properties": {
                "verdict": {
                    "type": "string",
                    "enum": ["SUPPORTED", "UNSUPPORTED", "OVERSTATED"],
                },
                "findings": {
                    "type": "array",
                    "minItems": finding_count,
                    "maxItems": finding_count,
                    "items": {
                        "type": "object",
                        "properties": {
                            "unit_id": {
                                "type": "string",
                                "enum": list(expected_unit_ids),
                            },
                            "status": {
                                "type": "string",
                                "enum": ["SUPPORTED", "UNSUPPORTED", "OVERSTATED"],
                            },
                            "citations": {
                                "type": "array",
                                "items": {
                                    "type": "string",
                                    "enum": list(allowed_citations),
                                },
                                "uniqueItems": True,
                            },
                        },
                        "required": ["unit_id", "status", "citations"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["verdict", "findings"],
            "additionalProperties": False,
        }

    @staticmethod
    def _parse(
        content: str | None,
        *,
        snapshot: FrozenEvidenceSnapshot,
        expected_unit_ids: tuple[str, ...],
        answer: GeneratedAnswer,
    ) -> ReviewResult:
        payload = extract_json_object(content)

        verdict = payload.get("verdict")
        raw_findings = payload.get("findings")
        if not isinstance(verdict, str) or not isinstance(raw_findings, list):
            raise ValueError("reviewer returned invalid structured output")
        normalized_verdict = verdict.strip().upper()
        if normalized_verdict not in {"SUPPORTED", "UNSUPPORTED", "OVERSTATED"}:
            raise ValueError("reviewer returned invalid verdict")

        evidence_by_citation = {item.citation_id: item for item in snapshot.items}
        allowed = set(evidence_by_citation)
        answer_units = {unit.unit_id: unit for unit in answer.units}
        findings: list[ReviewFinding] = []
        seen_unit_ids: set[str] = set()
        downgraded = False
        for raw in raw_findings:
            if not isinstance(raw, dict):
                raise ValueError("reviewer returned invalid structured output")
            unit_id = raw.get("unit_id")
            status = raw.get("status")
            citations = raw.get("citations", [])
            if (
                not isinstance(unit_id, str)
                or unit_id not in expected_unit_ids
                or unit_id in seen_unit_ids
                or not isinstance(status, str)
                or not isinstance(citations, list)
                or not all(isinstance(value, str) for value in citations)
                or any(value not in allowed for value in citations)
            ):
                raise ValueError("reviewer returned invalid structured output")
            normalized_status = status.strip().upper()
            if normalized_status not in {"SUPPORTED", "UNSUPPORTED", "OVERSTATED"}:
                raise ValueError("reviewer returned invalid finding status")
            if normalized_status == "SUPPORTED":
                answer_unit = answer_units[unit_id]
                receipt_only = (
                    answer.kind == "knowledge_answer"
                    and bool(citations)
                    and all(
                        evidence_by_citation[citation].evidence_class
                        == "EXECUTION_RECEIPT"
                        for citation in citations
                    )
                )
                citation_mismatch = (not citations) or (set(citations) != set(answer_unit.citations))
                if receipt_only or citation_mismatch:
                    normalized_status = "UNSUPPORTED"
                    downgraded = True
            seen_unit_ids.add(unit_id)
            findings.append(
                ReviewFinding(
                    unit_id=unit_id,
                    status=normalized_status,
                    citations=tuple(citations),
                )
            )
        if seen_unit_ids != set(expected_unit_ids):
            raise ValueError("reviewer must cover every answer unit exactly once")
        finding_statuses = {finding.status for finding in findings}
        if downgraded:
            normalized_verdict = "needs_repair"
        elif normalized_verdict == "SUPPORTED" and finding_statuses != {"SUPPORTED"}:
            normalized_verdict = "needs_repair"
        elif normalized_verdict in {"UNSUPPORTED", "OVERSTATED"} and normalized_verdict not in finding_statuses:
            if finding_statuses != {"SUPPORTED"}:
                normalized_verdict = "needs_repair"
            else:
                raise ValueError(f"{normalized_verdict.lower()} verdict conflicts with review findings")
        return ReviewResult(verdict=normalized_verdict, findings=tuple(findings))


def build_answer_repair_scope(
    answer: GeneratedAnswer,
    review: Any,
    snapshot: FrozenEvidenceSnapshot,
) -> dict[str, Any]:
    """Construct deterministic repair scope for rejected answer draft."""
    raw_findings = getattr(review, "findings", ()) or ()
    findings_by_unit = {getattr(f, "unit_id", ""): f for f in raw_findings}
    immutable_units: list[str] = []
    editable_units: list[dict[str, Any]] = []
    all_snapshot_citations = {item.citation_id for item in snapshot.items}
    non_receipt_citations = [
        item.citation_id
        for item in snapshot.items
        if getattr(item, "evidence_class", "KB_FACT") != "EXECUTION_RECEIPT"
    ]
    non_receipt_set = set(non_receipt_citations)

    for unit in answer.units:
        finding = findings_by_unit.get(unit.unit_id)
        if finding and finding.status == "SUPPORTED":
            immutable_units.append(unit.unit_id)
        else:
            finding_citations = tuple(getattr(finding, "citations", ())) if finding else ()
            if non_receipt_citations:
                linked_non_receipt = [
                    c for c in dict.fromkeys((*finding_citations, *unit.citations))
                    if c in non_receipt_set
                ]
                unit_allowed_evidence = list(
                    dict.fromkeys((*linked_non_receipt, *non_receipt_citations))
                )
            else:
                linked_citations = [
                    c for c in dict.fromkeys((*finding_citations, *unit.citations))
                    if c in all_snapshot_citations
                ]
                unit_allowed_evidence = (
                    linked_citations
                    if linked_citations
                    else [item.citation_id for item in snapshot.items]
                )

            editable_units.append({
                "unit_id": unit.unit_id,
                "status": finding.status if finding else "UNSUPPORTED",
                "current_text": unit.text,
                "allowed_evidence_ids": unit_allowed_evidence,
            })

    return {
        "contract_version": "answer_repair_scope_v1",
        "immutable_units": immutable_units,
        "editable_units": editable_units,
        "forbid_new_units": True,
    }


def validate_answer_repair_draft(
    base_answer: GeneratedAnswer,
    repaired_answer: GeneratedAnswer,
    repair_scope: Mapping[str, Any],
) -> None:
    """Deterministically validate that repaired answer adheres strictly to repair scope."""
    immutable_unit_ids = set(repair_scope.get("immutable_units", []))
    editable_dict = {
        item["unit_id"]: item for item in repair_scope.get("editable_units", [])
    }

    base_by_id = {u.unit_id: u for u in base_answer.units}
    repaired_by_id = {u.unit_id: u for u in repaired_answer.units}

    # 1. No new units allowed
    new_units = set(repaired_by_id) - set(base_by_id)
    if new_units:
        raise ValueError(f"answer_repair_new_unit_forbidden: new units {new_units} added in repair")

    # 2. Immutable units must be present and unmodified
    for uid in immutable_unit_ids:
        if uid not in repaired_by_id:
            raise ValueError(f"answer_repair_immutable_unit_missing: immutable unit '{uid}' was removed")
        base_unit = base_by_id[uid]
        repaired_unit = repaired_by_id[uid]
        if repaired_unit.text != base_unit.text:
            raise ValueError(f"answer_repair_immutable_unit_changed: text of '{uid}' was modified")
        if set(repaired_unit.citations) != set(base_unit.citations):
            raise ValueError(f"answer_repair_immutable_unit_changed: citations of '{uid}' were modified")

    # 3. Relative order of units must be preserved
    base_order = [u.unit_id for u in base_answer.units if u.unit_id in repaired_by_id]
    repaired_order = [u.unit_id for u in repaired_answer.units]
    if base_order != repaired_order:
        raise ValueError("answer_repair_unit_order_changed: unit order was changed in repair")

    # 4. Editable units must only reference allowed evidence
    for uid, unit in repaired_by_id.items():
        if uid in editable_dict:
            allowed = set(editable_dict[uid].get("allowed_evidence_ids", []))
            for cit in unit.citations:
                if cit not in allowed:
                    raise ValueError(f"answer_repair_new_evidence_forbidden: unit '{uid}' used unallowed citation '{cit}'")
