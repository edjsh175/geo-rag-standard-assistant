"""PostgreSQL/pgvector retrieval adapter.

This module owns retrieval orchestration. Storage-specific query implementations are
migrated here from ``SearchService`` in the same refactor so Agent code depends only
on :mod:`app.services.rag.contracts`.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
import inspect
import json
import logging
import re
from typing import Any, Sequence

from sqlalchemy import text

from app.core.config import settings
from app.core.database import db_manager
from app.core.llm_config import llm_config
from app.models.search_models import DocumentResult, MetadataFilter
from app.services.rag.contracts import (
    RetrievalCandidate,
    RetrievalChannelDiagnostic,
    RetrievalDiagnostics,
    RetrievalQuery,
    RetrievalResult,
    StandardScopeConstraint,
)
from app.services.rag.filters import RagFilterEngine
from app.services.rag.fusion import rrf_fuse
from app.services.rag.query_planner import QueryPlanner
from app.services.rag.reranker import BaseReranker, create_reranker
from app.services.rag.text_utils import (
    COMPACT_STANDARD_CODE_PATTERN,
    PROVINCE_STANDARD_PREFIXES,
    QUERY_STOP_WORDS,
    STANDARD_CODE_QUERY_PATTERN,
    extract_standard_code,
    normalize_standard_code,
    region_aliases,
    tokenize_query,
)
from app.services.standard_scope_sql import (
    build_standard_scope_predicate,
    effective_fact_clause,
    scope_match_sql,
)

logger = logging.getLogger(__name__)

_region_aliases = region_aliases


def _filter_supported_kwargs(fn: Any, kwargs: dict[str, Any]) -> dict[str, Any]:
    """Pass only kwargs accepted by ``fn`` so monkeypatched test doubles work safely."""
    if not kwargs:
        return {}
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return kwargs
    params = sig.parameters
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return kwargs
    return {key: value for key, value in kwargs.items() if key in params}


class PostgresRetrievalAdapter:
    """Compose exact, keyword and pgvector retrieval behind one storage port."""

    def __init__(self, reranker: BaseReranker | None = None) -> None:
        self.filter_engine = RagFilterEngine()
        if reranker is not None:
            self.reranker = reranker
        else:
            self.reranker = create_reranker(
                reranker_type=getattr(settings, "RERANKER_TYPE", "local"),
                base_url=getattr(settings, "RERANKER_BASE_URL", None),
                timeout=getattr(settings, "RERANKER_TIMEOUT_SECONDS", 10.0),
                model_name=getattr(settings, "RERANKER_MODEL_NAME", ""),
            )
        self.query_planner = QueryPlanner()

    async def aclose(self) -> None:
        """Close any async resources owned by the configured reranker."""
        aclose_fn = getattr(self.reranker, "aclose", None)
        if aclose_fn is not None and inspect.iscoroutinefunction(aclose_fn):
            await aclose_fn()

    async def retrieve(self, query: RetrievalQuery) -> RetrievalResult:
        plan = self.query_planner.plan(query)
        mode = plan.search_mode
        expanded_top_k = plan.candidate_k

        region_prefixes: set[str] = set()
        if (
            query.spatial_filter is not None
            and (query.spatial_filter.spatial_relation or "intersects").lower() != "disjoint"
        ):
            region_prefixes = await self.filter_engine.get_region_prefixes_for_geometry(
                query.spatial_filter
            )

        common_kwargs: dict[str, Any] = {}
        if query.standard_scope is not None:
            common_kwargs["standard_scope"] = query.standard_scope
        if query.metadata_filter is not None:
            common_kwargs["metadata_filter"] = query.metadata_filter
        if region_prefixes:
            common_kwargs["region_prefixes"] = region_prefixes

        async def _run_exact_channel() -> tuple[list[DocumentResult], RetrievalChannelDiagnostic]:
            try:
                call_kwargs = _filter_supported_kwargs(
                    self._exact_standard_code_search,
                    common_kwargs,
                )
                results = await self._exact_standard_code_search(
                    query.query_text,
                    expanded_top_k,
                    **call_kwargs,
                )
                return results, RetrievalChannelDiagnostic(channel="exact", state="succeeded")
            except Exception as exc:
                logger.warning("Exact retrieval unavailable: %s", exc, exc_info=True)
                return [], RetrievalChannelDiagnostic(
                    channel="exact",
                    state="unavailable",
                    detail=type(exc).__name__,
                )

        async def _run_keyword_channel() -> tuple[list[DocumentResult], RetrievalChannelDiagnostic]:
            try:
                call_kwargs = _filter_supported_kwargs(
                    self._keyword_search,
                    common_kwargs,
                )
                results = await self._keyword_search(
                    query.query_text,
                    expanded_top_k,
                    **call_kwargs,
                )
                return results, RetrievalChannelDiagnostic(channel="keyword", state="succeeded")
            except Exception as exc:
                logger.warning("Keyword retrieval unavailable: %s", exc, exc_info=True)
                return [], RetrievalChannelDiagnostic(
                    channel="keyword",
                    state="unavailable",
                    detail=type(exc).__name__,
                )

        async def _run_vector_channel() -> tuple[
            list[DocumentResult],
            RetrievalChannelDiagnostic | None,
            bool,
        ]:
            try:
                query_embedding = await self._get_query_embedding(query.query_text)
            except Exception as exc:
                logger.warning(
                    "Embedding unavailable; continuing with exact/keyword retrieval: %s",
                    exc,
                )
                return (
                    [],
                    RetrievalChannelDiagnostic(
                        channel="vector",
                        state="unavailable",
                        detail=type(exc).__name__,
                    ),
                    False,
                )

            if not query_embedding:
                return [], None, False

            try:
                call_kwargs = _filter_supported_kwargs(
                    self._vector_search,
                    common_kwargs,
                )
                results = await self._vector_search(
                    query_embedding=query_embedding,
                    top_k=expanded_top_k,
                    threshold=query.threshold,
                    **call_kwargs,
                )
                return (
                    results,
                    RetrievalChannelDiagnostic(channel="vector", state="succeeded"),
                    True,
                )
            except Exception as exc:
                logger.warning("Vector retrieval unavailable: %s", exc, exc_info=True)
                return (
                    [],
                    RetrievalChannelDiagnostic(
                        channel="vector",
                        state="unavailable",
                        detail=type(exc).__name__,
                    ),
                    True,
                )

        channel_names: list[str] = []
        channel_coros: list[Any] = []
        if mode in {"hybrid", "keyword", "exact"}:
            channel_names.append("exact")
            channel_coros.append(_run_exact_channel())
        if mode in {"hybrid", "keyword"}:
            channel_names.append("keyword")
            channel_coros.append(_run_keyword_channel())
        if mode in {"hybrid", "semantic"}:
            channel_names.append("vector")
            channel_coros.append(_run_vector_channel())

        outcomes = await asyncio.gather(*channel_coros) if channel_coros else []

        exact_results: list[DocumentResult] = []
        keyword_results: list[DocumentResult] = []
        vector_results: list[DocumentResult] = []
        embedding_available = False
        channels: list[RetrievalChannelDiagnostic] = []

        for channel_name, outcome in zip(channel_names, outcomes):
            if channel_name == "exact":
                exact_results, diag = outcome
                channels.append(diag)
            elif channel_name == "keyword":
                keyword_results, diag = outcome
                channels.append(diag)
            elif channel_name == "vector":
                vector_results, diag, embedding_available = outcome
                if diag is not None:
                    channels.append(diag)

        candidate_results = rrf_fuse(
            [exact_results, keyword_results, vector_results],
            rrf_k=60,
            top_k=plan.candidate_k,
            weights=[
                plan.channel_weights.get("exact", 1.5),
                plan.channel_weights.get("keyword", 1.0),
                plan.channel_weights.get("vector", 1.0),
            ],
            channel_labels=["exact", "keyword", "vector"],
        )

        if query.spatial_filter:
            candidate_results = await self.filter_engine.apply_spatial_filter(
                candidate_results,
                query.spatial_filter,
            )

        if query.metadata_filter:
            candidate_results = self.filter_engine.apply_metadata_filter(
                candidate_results,
                query.metadata_filter,
            )

        if query.use_rerank:
            rerank_k = max(plan.top_k, len(candidate_results))
            arerank_fn = getattr(self.reranker, "arerank", None)
            if arerank_fn is not None and inspect.iscoroutinefunction(arerank_fn):
                ranked_results = await arerank_fn(
                    plan.query_text,
                    candidate_results,
                    top_k=rerank_k,
                    metadata_filter=query.metadata_filter,
                    spatial_filter=query.spatial_filter,
                )
            else:
                ranked_results = self.reranker.rerank(
                    plan.query_text,
                    candidate_results,
                    top_k=rerank_k,
                    metadata_filter=query.metadata_filter,
                    spatial_filter=query.spatial_filter,
                )
        else:
            ranked_results = candidate_results

        if plan.intent == "standard_code" or self._has_explicit_standard_code_filter(query.metadata_filter):
            effective_cap = plan.top_k
        else:
            effective_cap = max(1, int(getattr(settings, "RAG_MAX_CHUNKS_PER_DOC", 2) or 2))

        final_results = self._apply_per_doc_quota(
            ranked_results,
            top_k=plan.top_k,
            max_chunks_per_doc=effective_cap,
        )

        if query.standard_scope is not None and final_results:
            await self._attach_standard_scope_provenance(
                final_results,
                query.standard_scope,
            )

        return RetrievalResult(
            candidates=tuple(
                RetrievalCandidate.from_document_result(item) for item in final_results
            ),
            embedding_available=embedding_available,
            diagnostics=RetrievalDiagnostics(
                exact_count=len(exact_results),
                keyword_count=len(keyword_results),
                vector_count=len(vector_results),
                channels=tuple(channels),
            ),
        )

    async def _attach_standard_scope_provenance(
        self,
        results: list[DocumentResult],
        scope: StandardScopeConstraint,
    ) -> None:
        """Attach the exact effective applicability fact used by scoped retrieval.

        Eligibility is decided before ranking.  This post-step does not change the
        candidate set; it makes the already-applied qualification auditable in the
        RetrievalCandidate/Evidence metadata.
        """
        standard_keys = {
            normalize_standard_code(str(result.metadata.get("standard_code") or ""))
            for result in results
        }
        standard_keys.discard("")
        if not standard_keys or not db_manager.postgres_sessionmaker:
            return

        sql = text(
            f"""
            WITH target_region AS (
                SELECT geometry
                FROM spatial_regions
                WHERE adcode = :standard_scope_adcode
            )
            SELECT DISTINCT ON (sa.standard_key)
                sa.standard_key,
                sa.scope_type,
                sa.scope_adcode,
                sa.basis_type,
                sa.basis_chunk_id,
                sa.verification_status
            FROM standard_applicability sa
            CROSS JOIN target_region target
            WHERE sa.standard_key = ANY(:standard_keys)
              AND sa.verification_status IN ('verified', 'derived')
              AND {effective_fact_clause('sa')}
              AND {scope_match_sql(fact_alias='sa', target_alias='target', relation=scope.relation)}
            ORDER BY sa.standard_key, sa.updated_at DESC, sa.id DESC
            """
        )
        async with db_manager.get_postgres_session() as session:
            rows = (
                await session.execute(
                    sql,
                    {
                        "standard_scope_adcode": scope.adcode,
                        "standard_keys": sorted(standard_keys),
                    },
                )
            ).mappings().all()
        facts = {str(row["standard_key"]): dict(row) for row in rows}
        for result in results:
            key = normalize_standard_code(str(result.metadata.get("standard_code") or ""))
            fact = facts.get(key)
            if fact is None:
                continue
            result.metadata["standard_scope"] = {
                "target_adcode": scope.adcode,
                "target_region": scope.region_name,
                "relation": scope.relation,
                "scope_type": fact.get("scope_type"),
                "scope_adcode": fact.get("scope_adcode"),
                "basis_type": fact.get("basis_type"),
                "basis_chunk_id": fact.get("basis_chunk_id"),
                "verification_status": fact.get("verification_status"),
            }

    @staticmethod
    def _standard_scope_predicate(
        *,
        alias: str,
        scope: StandardScopeConstraint | None,
    ) -> tuple[str, dict[str, Any]]:
        return build_standard_scope_predicate(alias=alias, scope=scope)

    @staticmethod
    def _uploaded_scope_predicate(
        scope: StandardScopeConstraint | None,
        *,
        doc_alias: str = "d",
    ) -> tuple[str, dict[str, Any]]:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", doc_alias):
            raise ValueError("invalid SQL alias")
        if scope is None:
            return "", {}

        target = str(scope.adcode or "").strip()
        uploaded_scope_adcode = target
        uploaded_scope_city_adcode = f"{target[:4]}00" if len(target) >= 4 else target
        uploaded_scope_province_adcode = f"{target[:2]}0000" if len(target) >= 2 else target

        adcode_expr = (
            f"COALESCE("
            f"NULLIF(BTRIM({doc_alias}.metadata->>'scope_adcode'), ''), "
            f"NULLIF(BTRIM({doc_alias}.metadata->>'adcode'), ''), "
            f"NULLIF(BTRIM({doc_alias}.spatial_metadata->>'adcode'), '')"
            f")"
        )
        clause = f"""
            AND (
                COALESCE(NULLIF(BTRIM({doc_alias}.metadata->>'scope_type'), ''), '') = 'nationwide'
                OR {adcode_expr} IS NULL
                OR {adcode_expr} IN (
                    :uploaded_scope_adcode,
                    :uploaded_scope_city_adcode,
                    :uploaded_scope_province_adcode
                )
            )
        """
        return clause, {
            "uploaded_scope_adcode": uploaded_scope_adcode,
            "uploaded_scope_city_adcode": uploaded_scope_city_adcode,
            "uploaded_scope_province_adcode": uploaded_scope_province_adcode,
        }

    @staticmethod
    def _has_explicit_standard_code_filter(metadata_filter: MetadataFilter | None) -> bool:
        if metadata_filter is None:
            return False
        if getattr(metadata_filter, "standard_code", None):
            return True
        custom = getattr(metadata_filter, "custom_filters", None)
        return isinstance(custom, dict) and bool(custom.get("standard_code"))

    @staticmethod
    def _document_diversity_key(result: DocumentResult) -> str:
        meta = result.metadata or {}
        raw_code = str(meta.get("standard_code") or "").strip()
        if raw_code:
            norm_code = normalize_standard_code(raw_code)
            return f"std:{norm_code or raw_code.lower()}"
        doc_id = str(meta.get("document_id") or "").strip()
        if doc_id:
            return f"doc:{doc_id}"
        title = str(meta.get("document_name") or result.title or result.id or "").strip()
        return f"title:{title}"

    @classmethod
    def _apply_per_doc_quota(
        cls,
        results: Sequence[DocumentResult],
        *,
        top_k: int,
        max_chunks_per_doc: int,
    ) -> list[DocumentResult]:
        """Select up to `top_k` candidates while limiting per-document concentration.

        Primary pass greedily admits up to `max_chunks_per_doc` chunks per document/standard;
        if fewer than `top_k` slots are filled across unique documents, remaining highest-ranked
        candidates are backfilled so total recall is never dropped.
        """
        if top_k <= 0 or not results:
            return []
        cap = max(1, int(max_chunks_per_doc))
        if cap >= top_k:
            return list(results[:top_k])

        selected: list[DocumentResult] = []
        overflow: list[DocumentResult] = []
        doc_counts: dict[str, int] = {}

        for item in results:
            doc_key = cls._document_diversity_key(item)
            count = doc_counts.get(doc_key, 0)
            if count < cap:
                selected.append(item)
                doc_counts[doc_key] = count + 1
                if len(selected) >= top_k:
                    break
            else:
                overflow.append(item)

        if len(selected) < top_k and overflow:
            selected.extend(overflow[: top_k - len(selected)])

        return selected[:top_k]

    def _merge_and_dedupe_results(
        self,
        *result_groups: list[DocumentResult],
        top_k: int,
    ) -> list[DocumentResult]:
        merged: dict[str, DocumentResult] = {}
        ordered_keys: list[str] = []

        for result in [item for group in result_groups for item in group]:
            key = str(
                result.metadata.get("chunk_id")
                or result.metadata.get("document_name")
                or result.title
                or result.id
            )
            existing = merged.get(key)
            if existing is None:
                ordered_keys.append(key)
                merged[key] = result
            elif result.similarity > existing.similarity:
                merged[key] = result

        return [merged[key] for key in ordered_keys][:top_k]

    def _merge_source_results(
        self,
        primary_results: list[DocumentResult],
        secondary_results: list[DocumentResult],
        top_k: int,
    ) -> list[DocumentResult]:
        merged: dict[str, DocumentResult] = {}
        for result in [*primary_results, *secondary_results]:
            key = str(
                result.metadata.get("chunk_id")
                or result.metadata.get("document_name")
                or result.title
                or result.id
            )
            existing = merged.get(key)
            if existing is None or result.similarity > existing.similarity:
                merged[key] = result
        return sorted(
            merged.values(),
            key=lambda item: item.similarity,
            reverse=True,
        )[:top_k]

    def _extract_keyword_terms(
        self,
        query: str,
        *,
        standard_scope: StandardScopeConstraint | None = None,
    ) -> list[str]:
        if standard_scope is not None:
            excluded_phrases: list[str] = [*region_aliases(standard_scope.region_name)]
            province_prefix = PROVINCE_STANDARD_PREFIXES.get(standard_scope.region_name)
            if province_prefix:
                excluded_phrases.append(province_prefix)
            return tokenize_query(query, excluded_phrases=excluded_phrases, max_terms=10)

        compact_query = re.sub(r"\s+", "", query or "").lower()
        region_terms: list[str] = []
        for region_name, standard_prefix in PROVINCE_STANDARD_PREFIXES.items():
            matched_aliases = [
                alias for alias in region_aliases(region_name) if alias in compact_query
            ]
            if matched_aliases:
                region_terms.extend([*matched_aliases, standard_prefix])

        tokenized = tokenize_query(query, max_terms=10)
        deduped_terms: list[str] = []
        seen_lower: set[str] = set()
        for term in [*region_terms, *tokenized]:
            key = term.lower()
            if key not in seen_lower:
                seen_lower.add(key)
                deduped_terms.append(term)
                if len(deduped_terms) >= 10:
                    break
        return deduped_terms

    @staticmethod
    def _infer_file_type(document_name: str | None) -> str:
        if not document_name or "." not in document_name:
            return "unknown"
        suffix = document_name.rsplit(".", 1)[-1].strip().lower()
        return suffix or "unknown"

    def _build_policy_chunk_result(
        self,
        row: Any,
        similarity: float,
        match_type: str,
        extra_metadata: dict[str, Any] | None = None,
    ) -> DocumentResult:
        document_name = row.document_name
        metadata: dict[str, Any] = {
            "chunk_id": str(row.id),
            "standard_code": row.standard_code,
            "document_name": document_name,
            "document_type": "标准规范",
            "match_type": match_type,
        }
        for key in (
            "category",
            "keyword",
            "chinese_name",
            "english_name",
            "release_date",
            "implement_date",
            "standard_status",
            "release_unit",
            "charge_unit",
            "draft_unit",
            "application_scope",
        ):
            value = getattr(row, key, None)
            if value is not None:
                metadata[key] = value
        if metadata.get("keyword"):
            metadata["keywords"] = metadata["keyword"]
        if metadata.get("release_unit") and not metadata.get("source"):
            metadata["source"] = metadata["release_unit"]
        if extra_metadata:
            metadata.update(extra_metadata)

        vec_sim = float(similarity) if "vector" in match_type else None
        kw_score = float(similarity) if "keyword" in match_type else None
        s_kind = "similarity" if vec_sim is not None else ("keyword" if kw_score is not None else "exact")
        metadata["score_kind"] = s_kind
        metadata["final_rank_score"] = float(similarity)
        if vec_sim is not None:
            metadata["vector_similarity"] = vec_sim
        if kw_score is not None:
            metadata["keyword_score"] = kw_score

        return DocumentResult(
            id=str(row.id),
            title=document_name,
            content=row.content or "",
            similarity=float(similarity),
            vector_similarity=vec_sim,
            keyword_score=kw_score,
            final_rank_score=float(similarity),
            score_kind=s_kind,
            metadata=metadata,
            spatial_info=None,
            file_type=self._infer_file_type(document_name),
            file_size=0,
            upload_time=datetime.now(),
            source_url=None,
        )

    def _build_uploaded_chunk_result(
        self,
        row: Any,
        similarity: float,
        match_type: str,
    ) -> DocumentResult:
        metadata = self._coerce_json_dict(getattr(row, "metadata", None))
        chunk_id = str(row.chunk_id)
        metadata.update(
            {
                "chunk_id": chunk_id,
                "chunk_uid": metadata.get("chunk_uid") or chunk_id,
                "document_id": str(row.document_id),
                "document_name": row.title or row.filename,
                "original_filename": row.filename,
                "document_type": "上传文档",
                "match_type": match_type,
            }
        )
        header_path = getattr(row, "header_path", None)
        if header_path is not None:
            metadata["section_path"] = header_path
        else:
            metadata.setdefault("section_path", None)

        page_number = getattr(row, "page_number", None)
        if page_number is not None:
            metadata["page_number"] = page_number
        else:
            metadata.setdefault("page_number", None)

        spatial_info = self._coerce_json_dict(
            getattr(row, "spatial_metadata", None)
        ) or None
        download_url = getattr(row, "download_url", None)

        vec_sim = float(similarity) if "vector" in match_type else None
        kw_score = float(similarity) if "keyword" in match_type else None
        s_kind = "similarity" if vec_sim is not None else ("keyword" if kw_score is not None else "exact")
        metadata["score_kind"] = s_kind
        metadata["final_rank_score"] = float(similarity)
        if vec_sim is not None:
            metadata["vector_similarity"] = vec_sim
        if kw_score is not None:
            metadata["keyword_score"] = kw_score

        return DocumentResult(
            id=str(row.document_id),
            title=row.title or row.filename,
            content=row.content or "",
            similarity=float(similarity),
            vector_similarity=vec_sim,
            keyword_score=kw_score,
            final_rank_score=float(similarity),
            score_kind=s_kind,
            metadata=metadata,
            spatial_info=spatial_info,
            file_type=row.file_type or self._infer_file_type(row.filename),
            file_size=int(row.file_size or 0),
            upload_time=row.created_at or datetime.now(),
            source_url=download_url,
            download_available=bool(download_url),
            download_url=download_url,
        )

    @staticmethod
    def _coerce_json_dict(value: Any) -> dict[str, Any]:
        if isinstance(value, dict):
            return dict(value)
        if isinstance(value, str):
            try:
                parsed = json.loads(value)
                return parsed if isinstance(parsed, dict) else {}
            except json.JSONDecodeError:
                return {}
        return {}

    def _extract_standard_code_query(self, query: str) -> str | None:
        return extract_standard_code(query)

    async def _rerank_results(
        self,
        query: str,
        results: list[DocumentResult],
        top_k: int,
    ) -> list[DocumentResult]:
        if not results:
            return results
        arerank_fn = getattr(self.reranker, "arerank", None)
        if arerank_fn is not None and inspect.iscoroutinefunction(arerank_fn):
            return await arerank_fn(query, results, top_k=top_k)
        return self.reranker.rerank(query, results, top_k=top_k)

    async def _exact_standard_code_search(
        self,
        query: str,
        top_k: int,
        standard_scope: StandardScopeConstraint | None = None,
        metadata_filter: MetadataFilter | None = None,
        region_prefixes: set[str] | None = None,
    ) -> list[DocumentResult]:
        query_standard_code = self._extract_standard_code_query(query)
        if not query_standard_code or not db_manager.postgres_sessionmaker:
            return []

        scope_clause, scope_params = self._standard_scope_predicate(
            alias="policy_chunks",
            scope=standard_scope,
        )
        filter_clause, filter_params = self.filter_engine.build_policy_sql_predicates(
            metadata_filter,
            region_prefixes,
            alias="policy_chunks",
        )
        sql = text(
            f"""
            SELECT
                id, standard_code, document_name, content,
                category, keyword, chinese_name, english_name,
                release_date, implement_date, standard_status,
                release_unit, charge_unit, draft_unit, application_scope
            FROM policy_chunks
            WHERE REGEXP_REPLACE(LOWER(COALESCE(standard_code, '')), '[^a-z0-9]+', '', 'g') = :standard_code
              {scope_clause}
              {filter_clause}
              AND NOT EXISTS (
                  SELECT 1 FROM document_overrides dov
                  WHERE (dov.doc_id = policy_chunks.id::text OR dov.doc_id = policy_chunks.standard_code)
                    AND dov.deleted_at IS NOT NULL
              )
            ORDER BY document_name, id
            LIMIT :limit
            """
        )
        async with db_manager.get_postgres_session() as session:
            result = await session.execute(
                sql,
                {
                    "standard_code": query_standard_code,
                    "limit": top_k,
                    **scope_params,
                    **filter_params,
                },
            )
            rows = result.fetchall()
        return [
            self._build_policy_chunk_result(
                row,
                similarity=1.0,
                match_type="standard_code_exact",
                extra_metadata={"standard_code_match_type": "exact"},
            )
            for row in rows
        ]

    async def _policy_keyword_search(
        self,
        terms: list[str],
        top_k: int,
        standard_scope: StandardScopeConstraint | None = None,
        metadata_filter: MetadataFilter | None = None,
        region_prefixes: set[str] | None = None,
        deleted_clause: str = (
            "AND NOT EXISTS ("
            "SELECT 1 FROM document_overrides dov "
            "WHERE (dov.doc_id = policy_chunks.id::text OR dov.doc_id = policy_chunks.standard_code) "
            "AND dov.deleted_at IS NOT NULL)"
        ),
    ) -> list[DocumentResult]:
        conditions: list[str] = []
        params: dict[str, Any] = {"limit": top_k, "term_count": float(len(terms))}
        score_parts: list[str] = []
        for index, term in enumerate(terms):
            param_name = f"kw_{index}"
            params[param_name] = f"%{term}%"
            conditions.append(
                f"(standard_code ILIKE :{param_name} "
                f"OR document_name ILIKE :{param_name} "
                f"OR chinese_name ILIKE :{param_name} "
                f"OR keyword ILIKE :{param_name} "
                f"OR content ILIKE :{param_name})"
            )
            score_parts.append(
                f"(CASE "
                f"WHEN standard_code ILIKE :{param_name} THEN 1.0 "
                f"WHEN document_name ILIKE :{param_name} OR chinese_name ILIKE :{param_name} THEN 0.85 "
                f"WHEN keyword ILIKE :{param_name} THEN 0.75 "
                f"WHEN content ILIKE :{param_name} THEN 0.55 "
                f"ELSE 0.0 END)"
            )
        scope_clause, scope_params = self._standard_scope_predicate(
            alias="policy_chunks",
            scope=standard_scope,
        )
        filter_clause, filter_params = self.filter_engine.build_policy_sql_predicates(
            metadata_filter,
            region_prefixes,
            alias="policy_chunks",
        )
        params.update(scope_params)
        params.update(filter_params)
        sql = text(
            f"""
            SELECT
                id, standard_code, document_name, content,
                category, keyword, chinese_name, english_name,
                release_date, implement_date, standard_status,
                release_unit, charge_unit, draft_unit, application_scope,
                LEAST(0.95, 0.35 + 0.60 * (({' + '.join(score_parts)}) / :term_count)) AS similarity
            FROM policy_chunks
            WHERE ({' OR '.join(conditions)})
              {scope_clause}
              {filter_clause}
              {deleted_clause}
            ORDER BY similarity DESC, document_name, id
            LIMIT :limit
            """
        )
        async with db_manager.get_postgres_session() as session:
            result = await session.execute(sql, params)
            rows = result.fetchall()
        return [
            self._build_policy_chunk_result(
                row,
                similarity=float(row.similarity),
                match_type="keyword",
            )
            for row in rows
        ]

    async def _keyword_search(
        self,
        query: str,
        top_k: int,
        standard_scope: StandardScopeConstraint | None = None,
        metadata_filter: MetadataFilter | None = None,
        region_prefixes: set[str] | None = None,
    ) -> list[DocumentResult]:
        terms = self._extract_keyword_terms(query, standard_scope=standard_scope)
        if not terms or not db_manager.postgres_sessionmaker:
            return []
        deleted_clause = """
            AND NOT EXISTS (
                SELECT 1 FROM document_overrides dov
                WHERE (dov.doc_id = policy_chunks.id::text OR dov.doc_id = policy_chunks.standard_code)
                  AND dov.deleted_at IS NOT NULL
            )
        """
        try:
            policy_coro = self._policy_keyword_search(
                terms,
                top_k,
                standard_scope=standard_scope,
                metadata_filter=metadata_filter,
                region_prefixes=region_prefixes,
                deleted_clause=deleted_clause,
            )
            uploaded_raw_kwargs: dict[str, Any] = {}
            if standard_scope is not None:
                uploaded_raw_kwargs["standard_scope"] = standard_scope
            if metadata_filter is not None:
                uploaded_raw_kwargs["metadata_filter"] = metadata_filter
            uploaded_kwargs = _filter_supported_kwargs(
                self._uploaded_keyword_search,
                uploaded_raw_kwargs,
            )
            policy_outcome, uploaded_outcome = await asyncio.gather(
                policy_coro,
                self._uploaded_keyword_search(query, top_k, terms, **uploaded_kwargs),
                return_exceptions=True,
            )
            if isinstance(policy_outcome, BaseException):
                raise policy_outcome
            policy_results = policy_outcome
            if isinstance(uploaded_outcome, BaseException):
                logger.warning(
                    "Uploaded-document keyword retrieval unavailable; "
                    "continuing with policy chunks: %s",
                    uploaded_outcome.__cause__ or uploaded_outcome,
                )
                uploaded_results: list[DocumentResult] = []
            else:
                uploaded_results = uploaded_outcome
            return self._merge_source_results(policy_results, uploaded_results, top_k)
        except Exception as exc:
            raise RuntimeError("keyword retrieval unavailable") from exc

    async def _uploaded_keyword_search(
        self,
        query: str,
        top_k: int,
        terms: list[str] | None = None,
        metadata_filter: MetadataFilter | None = None,
        standard_scope: StandardScopeConstraint | None = None,
    ) -> list[DocumentResult]:
        del query
        terms = terms or []
        if not terms or not db_manager.postgres_sessionmaker:
            return []
        try:
            conditions: list[str] = []
            params: dict[str, Any] = {"limit": top_k, "term_count": float(len(terms))}
            score_parts: list[str] = []
            for index, term in enumerate(terms):
                param_name = f"uploaded_kw_{index}"
                params[param_name] = f"%{term}%"
                conditions.append(
                    f"(d.title ILIKE :{param_name} "
                    f"OR d.filename ILIKE :{param_name} "
                    f"OR c.header_path ILIKE :{param_name} "
                    f"OR c.content ILIKE :{param_name})"
                )
                score_parts.append(
                    f"(CASE "
                    f"WHEN d.title ILIKE :{param_name} THEN 0.90 "
                    f"WHEN d.filename ILIKE :{param_name} THEN 0.80 "
                    f"WHEN c.header_path ILIKE :{param_name} THEN 0.70 "
                    f"WHEN c.content ILIKE :{param_name} THEN 0.55 "
                    f"ELSE 0.0 END)"
                )
            scope_clause, scope_params = self._uploaded_scope_predicate(
                standard_scope,
                doc_alias="d",
            )
            filter_clause, filter_params = self.filter_engine.build_uploaded_sql_predicates(
                metadata_filter,
                doc_alias="d",
                chunk_alias="c",
            )
            params.update(scope_params)
            params.update(filter_params)
            sql = text(
                f"""
                SELECT
                    c.id::text AS chunk_id,
                    d.id::text AS document_id,
                    d.title, d.filename, d.file_type, d.file_size, d.created_at,
                    COALESCE(d.metadata, '{{}}'::jsonb) || COALESCE(c.metadata, '{{}}'::jsonb) AS metadata,
                    d.spatial_metadata, v.access_url AS download_url,
                    c.header_path, c.page_number,
                    c.content,
                    LEAST(0.95, 0.35 + 0.60 * (({' + '.join(score_parts)}) / :term_count)) AS similarity
                FROM document_chunks c
                JOIN documents d ON d.id = c.document_id
                LEFT JOIN document_versions v ON v.id = d.current_version_id
                WHERE d.deleted_at IS NULL
                  AND d.index_status = 'indexed'
                  AND ({' OR '.join(conditions)})
                  {scope_clause}
                  {filter_clause}
                ORDER BY similarity DESC, d.title, c.chunk_index
                LIMIT :limit
                """
            )
            async with db_manager.get_postgres_session() as session:
                result = await session.execute(sql, params)
                rows = result.fetchall()
            return [
                self._build_uploaded_chunk_result(
                    row,
                    similarity=float(row.similarity),
                    match_type="uploaded_keyword",
                )
                for row in rows
            ]
        except Exception as exc:
            raise RuntimeError("uploaded-document keyword retrieval unavailable") from exc

    async def _get_query_embedding(self, query: str) -> list[float]:
        embeddings = await llm_config.get_embeddings([query])
        return embeddings[0] if embeddings else []

    async def _get_document_embedding(self, doc_id: str) -> list[float] | None:
        # Existing GeoRAG has no canonical document-level embedding record yet.
        # Preserve the legacy endpoint behavior until a real storage contract exists.
        del doc_id
        return None

    async def find_similar_documents(
        self,
        doc_id: str,
        top_k: int = 5,
    ) -> list[DocumentResult]:
        document_embedding = await self._get_document_embedding(doc_id)
        if not document_embedding:
            return []
        results = await self._vector_search(
            query_embedding=document_embedding,
            top_k=top_k + 1,
            exclude_doc_id=doc_id,
        )
        return results[:top_k]

    async def spatial_search(
        self,
        spatial_query: str,
        top_k: int,
    ) -> list[DocumentResult]:
        return await self.filter_engine.spatial_search(spatial_query, top_k)

    async def _policy_vector_search(
        self,
        query_embedding: list[float],
        top_k: int,
        threshold: float = 0.35,
        exclude_doc_id: str | None = None,
        standard_scope: StandardScopeConstraint | None = None,
        metadata_filter: MetadataFilter | None = None,
        region_prefixes: set[str] | None = None,
        deleted_clause: str = (
            "AND NOT EXISTS ("
            "SELECT 1 FROM document_overrides dov "
            "WHERE (dov.doc_id = policy_chunks.id::text OR dov.doc_id = policy_chunks.standard_code) "
            "AND dov.deleted_at IS NOT NULL)"
        ),
    ) -> list[DocumentResult]:
        embedding_str = str(query_embedding)
        scope_clause, scope_params = self._standard_scope_predicate(
            alias="policy_chunks",
            scope=standard_scope,
        )
        filter_clause, filter_params = self.filter_engine.build_policy_sql_predicates(
            metadata_filter,
            region_prefixes,
            alias="policy_chunks",
        )
        sql = f"""
            SELECT
                id, standard_code, document_name, content,
                category, keyword, chinese_name, english_name,
                release_date, implement_date, standard_status,
                release_unit, charge_unit, draft_unit, application_scope,
                1 - (embedding <=> CAST(:embedding_str AS vector)) AS similarity
            FROM policy_chunks
            WHERE 1 = 1
            {deleted_clause}
            {scope_clause}
            {filter_clause}
        """
        params: dict[str, Any] = {
            "embedding_str": embedding_str,
            "limit": top_k,
            **scope_params,
            **filter_params,
        }
        if exclude_doc_id is not None and str(exclude_doc_id).strip():
            raw_exclude = str(exclude_doc_id).strip()
            if re.fullmatch(r"-?\d+", raw_exclude):
                sql += " AND id != :exclude_doc_id "
                params["exclude_doc_id"] = int(raw_exclude)
        sql += " ORDER BY embedding <=> CAST(:embedding_str AS vector) LIMIT :limit"
        async with db_manager.get_postgres_session() as session:
            result = await session.execute(text(sql), params)
            rows = result.fetchall()

        return [
            self._build_policy_chunk_result(
                row,
                similarity=float(row.similarity),
                match_type="vector",
            )
            for row in rows
            if float(row.similarity) >= threshold
        ]

    async def _vector_search(
        self,
        query_embedding: list[float],
        top_k: int,
        threshold: float = 0.35,
        exclude_doc_id: str | None = None,
        standard_scope: StandardScopeConstraint | None = None,
        metadata_filter: MetadataFilter | None = None,
        region_prefixes: set[str] | None = None,
    ) -> list[DocumentResult]:
        if not db_manager.postgres_sessionmaker or not query_embedding:
            return []
        deleted_clause = """
            AND NOT EXISTS (
                SELECT 1 FROM document_overrides dov
                WHERE (dov.doc_id = policy_chunks.id::text OR dov.doc_id = policy_chunks.standard_code)
                  AND dov.deleted_at IS NOT NULL
            )
        """
        try:
            policy_coro = self._policy_vector_search(
                query_embedding=query_embedding,
                top_k=top_k,
                threshold=threshold,
                exclude_doc_id=exclude_doc_id,
                standard_scope=standard_scope,
                metadata_filter=metadata_filter,
                region_prefixes=region_prefixes,
                deleted_clause=deleted_clause,
            )
            uploaded_raw_kwargs: dict[str, Any] = {}
            if standard_scope is not None:
                uploaded_raw_kwargs["standard_scope"] = standard_scope
            if metadata_filter is not None:
                uploaded_raw_kwargs["metadata_filter"] = metadata_filter
            uploaded_kwargs = _filter_supported_kwargs(
                self._uploaded_vector_search,
                uploaded_raw_kwargs,
            )
            policy_outcome, uploaded_outcome = await asyncio.gather(
                policy_coro,
                self._uploaded_vector_search(
                    query_embedding=query_embedding,
                    top_k=top_k,
                    threshold=threshold,
                    exclude_doc_id=exclude_doc_id,
                    **uploaded_kwargs,
                ),
                return_exceptions=True,
            )
            if isinstance(policy_outcome, BaseException):
                raise policy_outcome
            policy_results = policy_outcome
            if isinstance(uploaded_outcome, BaseException):
                logger.warning(
                    "Uploaded-document vector retrieval unavailable; "
                    "continuing with policy chunks: %s",
                    uploaded_outcome.__cause__ or uploaded_outcome,
                )
                uploaded_results: list[DocumentResult] = []
            else:
                uploaded_results = uploaded_outcome
            return self._merge_source_results(policy_results, uploaded_results, top_k)
        except Exception as exc:
            raise RuntimeError("vector retrieval unavailable") from exc

    async def _uploaded_vector_search(
        self,
        query_embedding: list[float],
        top_k: int,
        threshold: float = 0.35,
        exclude_doc_id: str | None = None,
        metadata_filter: MetadataFilter | None = None,
        standard_scope: StandardScopeConstraint | None = None,
    ) -> list[DocumentResult]:
        if not db_manager.postgres_sessionmaker or not query_embedding:
            return []
        vector_dim = int(settings.PG_VECTOR_DIMENSION)
        # Keep the canonical halfvec(2048) expression literal so PostgreSQL uses the
        # idx_document_chunks_embedding_halfvec expression index and migration contract holds.
        distance_expr = (
            "CAST(c.embedding AS halfvec(2048)) <=> CAST(:embedding_str AS halfvec(2048))"
            if vector_dim == 2048
            else f"CAST(c.embedding AS halfvec({vector_dim})) <=> CAST(:embedding_str AS halfvec({vector_dim}))"
        )
        embedding_str = str(query_embedding)
        scope_clause, scope_params = self._uploaded_scope_predicate(
            standard_scope,
            doc_alias="d",
        )
        filter_clause, filter_params = self.filter_engine.build_uploaded_sql_predicates(
            metadata_filter,
            doc_alias="d",
            chunk_alias="c",
        )
        params: dict[str, Any] = {
            "embedding_str": embedding_str,
            "limit": top_k,
            **scope_params,
            **filter_params,
        }
        exclude_clause = ""
        if exclude_doc_id:
            exclude_clause = "AND d.id::text != :exclude_doc_id"
            params["exclude_doc_id"] = str(exclude_doc_id)
        sql = text(
            f"""
            SELECT
                c.id::text AS chunk_id,
                d.id::text AS document_id,
                d.title, d.filename, d.file_type, d.file_size, d.created_at,
                COALESCE(d.metadata, '{{}}'::jsonb) || COALESCE(c.metadata, '{{}}'::jsonb) AS metadata,
                d.spatial_metadata, v.access_url AS download_url,
                c.header_path, c.page_number,
                c.content,
                1 - ({distance_expr}) AS similarity
            FROM document_chunks c
            JOIN documents d ON d.id = c.document_id
            LEFT JOIN document_versions v ON v.id = d.current_version_id
            WHERE d.deleted_at IS NULL
              AND d.index_status = 'indexed'
              AND c.embedding IS NOT NULL
              {exclude_clause}
              {scope_clause}
              {filter_clause}
            ORDER BY {distance_expr}
            LIMIT :limit
            """
        )
        try:
            async with db_manager.get_postgres_session() as session:
                result = await session.execute(sql, params)
                rows = result.fetchall()
            return [
                self._build_uploaded_chunk_result(
                    row,
                    similarity=float(row.similarity),
                    match_type="uploaded_vector",
                )
                for row in rows
                if float(row.similarity) >= threshold
            ]
        except Exception as exc:
            raise RuntimeError("uploaded-document vector retrieval unavailable") from exc

    async def fetch_chunks(self, chunk_ids: Sequence[str]) -> list[RetrievalCandidate]:
        normalized_ids = [str(chunk_id) for chunk_id in chunk_ids if str(chunk_id).strip()]
        if not normalized_ids or not db_manager.postgres_sessionmaker:
            return []

        # Uploaded document chunks carry UUID-like stable chunk ids. Policy chunks use
        # integer ids. Query them independently so neither storage model is disguised.
        candidates: list[RetrievalCandidate] = []
        numeric_ids = [chunk_id for chunk_id in normalized_ids if chunk_id.isdigit()]
        if numeric_ids:
            sql = text(
                """
                SELECT
                    id, standard_code, document_name, content,
                    category, keyword, chinese_name, english_name,
                    release_date, implement_date, standard_status,
                    release_unit, charge_unit, draft_unit, application_scope
                FROM policy_chunks
                WHERE id = ANY(:chunk_ids)
                  AND NOT EXISTS (
                      SELECT 1 FROM document_overrides dov
                      WHERE (dov.doc_id = policy_chunks.id::text OR dov.doc_id = policy_chunks.standard_code)
                        AND dov.deleted_at IS NOT NULL
                  )
                """
            )
            async with db_manager.get_postgres_session() as session:
                result = await session.execute(sql, {"chunk_ids": [int(v) for v in numeric_ids]})
                rows = result.fetchall()
            candidates.extend(
                RetrievalCandidate.from_document_result(
                    self._build_policy_chunk_result(
                        row,
                        similarity=1.0,
                        match_type="fetch_chunk",
                    )
                )
                for row in rows
            )

        uploaded_ids = [chunk_id for chunk_id in normalized_ids if not chunk_id.isdigit()]
        if uploaded_ids:
            sql = text(
                """
                SELECT
                    c.id::text AS chunk_id,
                    d.id::text AS document_id,
                    d.title, d.filename, d.file_type, d.file_size, d.created_at,
                    COALESCE(d.metadata, '{}'::jsonb) || COALESCE(c.metadata, '{}'::jsonb) AS metadata,
                    d.spatial_metadata, v.access_url AS download_url,
                    c.header_path, c.page_number,
                    c.content
                FROM document_chunks c
                JOIN documents d ON d.id = c.document_id
                LEFT JOIN document_versions v ON v.id = d.current_version_id
                WHERE (c.id::text = ANY(:chunk_ids) OR (c.metadata->>'chunk_uid') = ANY(:chunk_ids))
                  AND d.deleted_at IS NULL
                """
            )
            async with db_manager.get_postgres_session() as session:
                result = await session.execute(sql, {"chunk_ids": uploaded_ids})
                rows = result.fetchall()
            candidates.extend(
                RetrievalCandidate.from_document_result(
                    self._build_uploaded_chunk_result(
                        row,
                        similarity=1.0,
                        match_type="fetch_chunk",
                    )
                )
                for row in rows
            )
        by_id: dict[str, RetrievalCandidate] = {}
        for candidate in candidates:
            by_id[candidate.chunk_id] = candidate
            candidate_chunk_uid = candidate.metadata.get("chunk_uid")
            if candidate_chunk_uid and candidate_chunk_uid not in by_id:
                by_id[candidate_chunk_uid] = candidate
        return [by_id[chunk_id] for chunk_id in normalized_ids if chunk_id in by_id]

    async def fetch_adjacent_chunks(
        self,
        chunk_ids: Sequence[str],
    ) -> dict[str, dict[str, RetrievalCandidate | None]]:
        """Resolve ``prev_chunk_uid`` and ``next_chunk_uid`` neighbors for ``document_chunks``."""
        normalized_ids = [str(chunk_id).strip() for chunk_id in chunk_ids if str(chunk_id).strip()]
        result_map: dict[str, dict[str, RetrievalCandidate | None]] = {
            chunk_id: {"prev": None, "next": None} for chunk_id in normalized_ids
        }
        if not normalized_ids or not db_manager.postgres_sessionmaker:
            return result_map

        target_candidates = await self.fetch_chunks(normalized_ids)
        target_by_id: dict[str, RetrievalCandidate] = {}
        adjacent_uids: list[str] = []
        seen_adj: set[str] = set()

        for candidate in target_candidates:
            target_by_id[candidate.chunk_id] = candidate
            candidate_uid = candidate.metadata.get("chunk_uid")
            if candidate_uid:
                target_by_id.setdefault(str(candidate_uid), candidate)

            for key in ("prev_chunk_uid", "next_chunk_uid"):
                adj_uid = candidate.metadata.get(key)
                if adj_uid:
                    adj_str = str(adj_uid).strip()
                    if adj_str and adj_str not in seen_adj:
                        seen_adj.add(adj_str)
                        adjacent_uids.append(adj_str)

        if not adjacent_uids:
            return result_map

        adjacent_candidates = await self.fetch_chunks(adjacent_uids)
        adj_by_id: dict[str, RetrievalCandidate] = {}
        for candidate in adjacent_candidates:
            adj_by_id[candidate.chunk_id] = candidate
            candidate_uid = candidate.metadata.get("chunk_uid")
            if candidate_uid:
                adj_by_id.setdefault(str(candidate_uid), candidate)

        for chunk_id in normalized_ids:
            target = target_by_id.get(chunk_id)
            if target is None:
                continue
            prev_uid = target.metadata.get("prev_chunk_uid")
            next_uid = target.metadata.get("next_chunk_uid")
            result_map[chunk_id] = {
                "prev": adj_by_id.get(str(prev_uid).strip()) if prev_uid else None,
                "next": adj_by_id.get(str(next_uid).strip()) if next_uid else None,
            }

        return result_map
