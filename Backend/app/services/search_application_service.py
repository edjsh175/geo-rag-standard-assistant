"""Application boundary that selects deterministic search or generation mode."""

from __future__ import annotations

import logging
from datetime import datetime
from dataclasses import dataclass
from typing import AsyncIterator
from uuid import uuid4

from app.models.search_models import SearchRequest, SearchResponse
from app.services.agent.context.admission import admit_map_context
from app.services.agent.distributed_lock import SessionLockAcquisitionError
from app.services.agent.evidence import EvidenceLedger
from app.services.agent.events import AgentEvent
from app.services.agent.publication import PublishedResult
from app.services.agent.runtime import AgentRunRequest
from app.services.agent.stage_policy import LLMStagePolicy
from app.services.agent.tool_runtime import RetrievalRequestConstraints
from app.services.agent.region_scope import RegionScopeProjector
from app.services.rag.contracts import RetrievalCandidate


RELAXED_VECTOR_THRESHOLD = 0.35
logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class SearchStreamFrame:
    event: AgentEvent | None = None
    response: SearchResponse | None = None


class SearchApplicationService:
    """Own explicit product-mode routing without semantic intent classification."""

    def __init__(
        self,
        *,
        search_service,
        asset_service,
        contract_service,
        agent_runtime,
        retrieval_port,
        document_repository=None,
    ) -> None:
        self.search_service = search_service
        self.asset_service = asset_service
        self.contract_service = contract_service
        self.agent_runtime = agent_runtime
        self.retrieval_port = retrieval_port
        self.document_repository = document_repository

    async def request_cancellation(
        self,
        *,
        principal_id: str,
        session_id: str,
        turn_id: str,
        reason: str = "user_requested",
    ) -> AgentEvent:
        return await self.agent_runtime.request_cancellation(
            principal_id=principal_id,
            session_id=session_id,
            turn_id=turn_id,
            reason=reason,
        )

    async def _build_agent_request_context(self, request: SearchRequest) -> dict:
        """Admit client context by authority before it reaches Agent Runtime."""
        context: dict = {}
        if request.compliance_mode:
            context["compliance_mode"] = True
        if request.map_context is not None:
            admitted_map, rejection_hint = admit_map_context(request.map_context)
            if admitted_map is not None:
                context["browser_observations"] = {"map_context": admitted_map}
            elif rejection_hint is not None:
                hints = context.setdefault("client_hints", {})
                hints["map_context"] = rejection_hint

        follow_up = request.follow_up_context
        target_id = str(follow_up.target_document_id).strip() if follow_up and follow_up.target_document_id else ""
        if not target_id:
            return context

        detail = None
        if target_id.isdigit() or target_id.startswith("std:"):
            detail = await self.asset_service.get_document_detail_payload(target_id)
            if detail is not None:
                detail = await self.contract_service.apply_document_overrides(target_id, detail)
        elif self.document_repository is not None:
            try:
                detail = await self.document_repository.get_uploaded_document_detail(target_id)
            except (ValueError, TypeError):
                detail = None

        if detail:
            metadata = dict(detail.get("metadata") or {})
            title = str(
                metadata.get("title")
                or detail.get("title")
                or detail.get("document_name")
                or ""
            ).strip()
            context["user_ui_selections"] = {
                "document": {
                    "document_id": str(detail.get("id") or target_id),
                    "title": title,
                    "source": "server_materialized_selected_document",
                }
            }
        else:
            context["client_hints"] = {
                "document_selection": {
                    "document_id": target_id,
                    "resolution_source": follow_up.resolution_source,
                    "admission_status": "rejected",
                }
            }
        return context

    async def execute(
        self,
        request: SearchRequest,
        *,
        generation_allowed: bool,
        principal_id: str,
    ) -> SearchResponse:
        started_at = datetime.now()
        if not generation_allowed:
            results = await self._deterministic_search(request)
            return SearchResponse(
                query=request.query,
                results=results,
                total_count=len(results),
                search_time=(datetime.now() - started_at).total_seconds(),
                search_mode=request.search_mode,
            )

        mode = request.mode or "agent"
        if mode == "linear":
            return await self._execute_linear(
                request,
                principal_id=principal_id,
                started_at=started_at,
            )

        session_id = request.session_id or f"session-{uuid4()}"
        request_context = await self._build_agent_request_context(request)
        run_result = await self.agent_runtime.run(
            AgentRunRequest(
                question=request.query,
                session_id=session_id,
                principal_id=principal_id,
                reviewer_enabled=request.reviewer_enabled,
                thinking=bool(request.thinking),
                request_context=request_context,
                continuation_token=request.continuation_token,
                browser_tool_receipt=(
                    request.browser_tool_receipt.model_dump()
                    if request.browser_tool_receipt is not None
                    else None
                ),
                legacy_history=tuple(
                    message.model_dump() for message in (request.history or [])
                ),
                retrieval_constraints=self._retrieval_constraints(request),
            )
        )
        results = await self._results_from_frozen_evidence(run_result.frozen_evidence)
        published = run_result.published_result
        elapsed = (datetime.now() - started_at).total_seconds()
        publication_state = (
            "clarification_required"
            if run_result.publication_state == "clarification"
            else run_result.publication_state
        )
        return SearchResponse(
            query=request.query,
            results=results,
            total_count=len(results),
            search_time=elapsed,
            search_mode=request.search_mode,
            generated_answer=published.visible_text,
            generation_time=elapsed,
            session_id=run_result.session_id,
            trace_id=run_result.trace_id,
            final_mode="agent",
            publication_state=publication_state,
            map_action=published.map_action,
            pending_tool_call_id=getattr(run_result, "pending_tool_call_id", None),
            continuation_token=getattr(run_result, "continuation_token", None),
            remaining_steps=getattr(run_result, "remaining_steps", None),
            remaining_seconds=getattr(run_result, "remaining_seconds", None),
        )


    async def _execute_linear(
        self,
        request: SearchRequest,
        *,
        principal_id: str,
        started_at: datetime,
    ) -> SearchResponse:
        results = await self._deterministic_search(request)
        session_id = request.session_id or f"session-{uuid4()}"
        ledger = EvidenceLedger(session_id=session_id)
        turn_id = f"linear-{uuid4()}"
        admitted = ledger.add_candidates(
            turn_id=turn_id,
            candidates=tuple(
                RetrievalCandidate.from_document_result(result)
                for result in results
            ),
        )
        if not admitted:
            return SearchResponse(
                query=request.query,
                results=results,
                total_count=len(results),
                search_time=(datetime.now() - started_at).total_seconds(),
                search_mode=request.search_mode,
                generated_answer=None,
                session_id=session_id,
                final_mode="linear",
                publication_state="insufficient_evidence",
            )
        snapshot = ledger.freeze(
            turn_id=turn_id,
            evidence_ids=[item.evidence_id for item in admitted],
        )
        main_model_name = self._resolve_main_model(thinking=False)
        working_evidence = [
            {
                "evidence_id": item.evidence_id,
                "citation_id": item.citation_id,
                "title": item.title,
                "excerpt": item.text[:800],
                "score": item.score,
            }
            for item in snapshot.items
        ]
        frame = self.agent_runtime.context_engine.build_frame(
            session_id=session_id,
            principal_id=principal_id,
            question=request.query,
            events=(),
            working_evidence=working_evidence,
            current_turn_id=turn_id,
        )
        linear_events: list[AgentEvent] = []
        linear_snapshots: list[tuple[object, str]] = []

        async def append_linear_event(event: AgentEvent) -> None:
            linear_events.append(event)

        async def save_linear_snapshot(snapshot_record: object, stage: str) -> None:
            linear_snapshots.append((snapshot_record, stage))

        async def linear_not_cancelled() -> bool:
            return False

        publication_outcome = await self.agent_runtime.answer_publication_pipeline.run(
            question=request.query,
            snapshot=snapshot,
            frame=frame,
            conversation_summary="",
            stage_policy=LLMStagePolicy(
                user_thinking=False,
                endpoint_supports_reasoning=False,
            ),
            model_name=main_model_name,
            reviewer_enabled=request.reviewer_enabled,
            principal_id=principal_id,
            session_id=session_id,
            turn_id=turn_id,
            trace_id=f"linear-trace-{uuid4()}",
            append_event=append_linear_event,
            save_snapshot=save_linear_snapshot,
            is_cancelled=linear_not_cancelled,
        )
        if publication_outcome.terminal_state is None:
            if publication_outcome.answer is None:
                raise RuntimeError("linear publication pipeline returned no answer")
            publication_state = "published"
            published = PublishedResult.publish(
                text=publication_outcome.answer.answer,
                publication_state=publication_state,
                map_action=None,
            )
        else:
            publication_state = publication_outcome.terminal_state
            published = PublishedResult.safe_fallback(
                publication_state=publication_state,
                fallback_text=str(publication_outcome.message or "答案未发布。"),
            )
        elapsed = (datetime.now() - started_at).total_seconds()
        return SearchResponse(
            query=request.query,
            results=results,
            total_count=len(results),
            search_time=elapsed,
            search_mode=request.search_mode,
            generated_answer=published.visible_text,
            generation_time=elapsed,
            session_id=session_id,
            final_mode="linear",
            publication_state=publication_state,
            map_action=published.map_action,
        )

    async def stream(
        self,
        request: SearchRequest,
        *,
        generation_allowed: bool,
        principal_id: str,
    ) -> AsyncIterator[SearchStreamFrame]:
        if not generation_allowed or (request.mode or "agent") == "linear":
            yield SearchStreamFrame(
                response=await self.execute(
                    request,
                    generation_allowed=generation_allowed,
                    principal_id=principal_id,
                )
            )
            return

        started_at = datetime.now()
        session_id = request.session_id or f"session-{uuid4()}"
        request_context = await self._build_agent_request_context(request)
        run_request = AgentRunRequest(
            question=request.query,
            session_id=session_id,
            principal_id=principal_id,
            reviewer_enabled=request.reviewer_enabled,
            thinking=bool(request.thinking),
            request_context=request_context,
            continuation_token=request.continuation_token,
            browser_tool_receipt=(
                request.browser_tool_receipt.model_dump()
                if request.browser_tool_receipt is not None
                else None
            ),
            legacy_history=tuple(
                message.model_dump() for message in (request.history or [])
            ),
            retrieval_constraints=self._retrieval_constraints(request),
        )

        try:
            async for frame in self.agent_runtime.stream(run_request):
                if frame.event is not None:
                    yield SearchStreamFrame(event=frame.event)
                    continue

                run_result = frame.result
                if run_result is None:
                    continue
                results = await self._results_from_frozen_evidence(run_result.frozen_evidence)
                published = run_result.published_result
                elapsed = (datetime.now() - started_at).total_seconds()
                yield SearchStreamFrame(
                    response=SearchResponse(
                        query=request.query,
                        results=results,
                        total_count=len(results),
                        search_time=elapsed,
                        search_mode=request.search_mode,
                        generated_answer=published.visible_text,
                        generation_time=elapsed,
                        session_id=run_result.session_id,
                        trace_id=run_result.trace_id,
                        final_mode="agent",
                        publication_state=(
                            "clarification_required"
                            if run_result.publication_state == "clarification"
                            else run_result.publication_state
                        ),
                        map_action=published.map_action,
                        pending_tool_call_id=run_result.pending_tool_call_id,
                        continuation_token=run_result.continuation_token,
                        remaining_steps=getattr(run_result, "remaining_steps", None),
                        remaining_seconds=getattr(run_result, "remaining_seconds", None),
                    )
                )
        except SessionLockAcquisitionError:
            raise
        except Exception:
            # Once an SSE response has started, raising cannot be converted to
            # an HTTP 500 reliably. Emit a terminal result so clients always
            # leave their loading state while retaining the server traceback.
            logger.exception(
                "Agent stream failed before a terminal result: session_id=%s",
                session_id,
            )
            elapsed = (datetime.now() - started_at).total_seconds()
            yield SearchStreamFrame(
                response=SearchResponse(
                    query=request.query,
                    results=[],
                    total_count=0,
                    search_time=elapsed,
                    search_mode=request.search_mode,
                    generated_answer="查询处理失败，请稍后重试。",
                    generation_time=elapsed,
                    session_id=session_id,
                    final_mode="agent",
                    publication_state="runtime_error",
                )
            )

    def _resolve_main_model(self, *, thinking: bool) -> str | None:
        controller = getattr(self.agent_runtime, "controller", None)
        model_client = getattr(controller, "model_client", None)
        resolver = getattr(model_client, "resolve_main_model", None)
        return resolver(thinking=thinking) if callable(resolver) else None

    async def _deterministic_search(self, request: SearchRequest):
        admitted_map = None
        if request.map_context is not None:
            admitted_map, _ = admit_map_context(request.map_context)
        standard_scope = RegionScopeProjector.from_map_context(admitted_map)
        results = await self.search_service.search(
            query=request.query,
            top_k=request.top_k,
            threshold=request.threshold,
            spatial_filter=request.spatial_filter,
            metadata_filter=request.metadata_filter,
            search_mode=request.search_mode,
            use_rerank=request.use_rerank,
            standard_scope=standard_scope,
        )
        if not results and request.threshold > RELAXED_VECTOR_THRESHOLD:
            results = await self.search_service.search(
                query=request.query,
                top_k=request.top_k,
                threshold=RELAXED_VECTOR_THRESHOLD,
                spatial_filter=request.spatial_filter,
                metadata_filter=request.metadata_filter,
                search_mode=request.search_mode,
                use_rerank=request.use_rerank,
                standard_scope=standard_scope,
            )
        results = await self.asset_service.enrich_search_results(results)
        return await self.contract_service.filter_deleted_results(results)

    async def _results_from_frozen_evidence(self, snapshot):
        if snapshot is None or not snapshot.items:
            return []
        chunk_ids = [item.chunk_id for item in snapshot.items]
        candidates = await self.retrieval_port.fetch_chunks(chunk_ids)
        results = [candidate.source_result for candidate in candidates]
        results = await self.asset_service.enrich_search_results(results)
        return await self.contract_service.filter_deleted_results(results)

    @staticmethod
    def _retrieval_constraints(request: SearchRequest) -> RetrievalRequestConstraints:
        return RetrievalRequestConstraints(
            top_k=request.top_k,
            threshold=request.threshold,
            search_mode=request.search_mode,
            use_rerank=request.use_rerank,
            metadata_filter=request.metadata_filter,
            spatial_filter=request.spatial_filter,
        )
