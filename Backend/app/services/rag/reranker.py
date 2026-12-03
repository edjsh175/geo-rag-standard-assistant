"""Deterministic local and remote reranking for RAG candidates."""

from __future__ import annotations

from abc import ABC, abstractmethod
import inspect
import json
import logging
from typing import Any, Optional
import urllib.request

import httpx

from app.models.search_models import DocumentResult, MetadataFilter, SpatialFilter
from app.services.rag.text_utils import (
    COMPACT_STANDARD_CODE_PATTERN,
    QUERY_STOP_WORDS,
    STANDARD_CODE_QUERY_PATTERN,
    extract_standard_code,
    normalize_standard_code,
    tokenize_query,
)

logger = logging.getLogger(__name__)


class BaseReranker(ABC):
    """Abstract base contract for RAG rerankers."""

    @abstractmethod
    def rerank(
        self,
        query: str,
        results: list[DocumentResult],
        top_k: int,
        metadata_filter: Optional[MetadataFilter] = None,
        spatial_filter: Optional[SpatialFilter] = None,
    ) -> list[DocumentResult]:
        """Rerank candidates and return top_k results."""

    async def arerank(
        self,
        query: str,
        results: list[DocumentResult],
        top_k: int,
        metadata_filter: Optional[MetadataFilter] = None,
        spatial_filter: Optional[SpatialFilter] = None,
    ) -> list[DocumentResult]:
        """Asynchronously rerank candidates and return top_k results."""
        return self.rerank(
            query=query,
            results=results,
            top_k=top_k,
            metadata_filter=metadata_filter,
            spatial_filter=spatial_filter,
        )

    async def aclose(self) -> None:
        """Release any underlying async client resources."""
        return None


class RagReranker(BaseReranker):
    """Rerank candidates with stable local scoring instead of provider calls."""

    def rerank(
        self,
        query: str,
        results: list[DocumentResult],
        top_k: int,
        metadata_filter: Optional[MetadataFilter] = None,
        spatial_filter: Optional[SpatialFilter] = None,
    ) -> list[DocumentResult]:
        if not results:
            return []

        query_standard_code = self._extract_standard_code_query(query)
        query_terms = self._extract_query_terms(query)

        raw_bases = [
            float(
                result.final_rank_score
                if getattr(result, "final_rank_score", None) is not None
                else result.similarity
            )
            for result in results
        ]
        is_rrf_scale = any(
            getattr(result, "score_kind", None) == "rrf"
            or getattr(result, "rrf_score", None) is not None
            or (result.metadata or {}).get("score_kind") == "rrf"
            or (result.metadata or {}).get("rrf_score") is not None
            for result in results
        )
        if is_rrf_scale:
            base_scores = self._min_max_normalize(raw_bases, low=0.35, high=1.0, equal_value=0.7)
        else:
            base_scores = raw_bases

        scored_results: list[tuple[float, int, DocumentResult]] = []

        for index, (result, base_score) in enumerate(zip(results, base_scores)):
            score = base_score
            reasons: list[str] = []

            if query_standard_code:
                match_type = self._get_standard_code_match_type(
                    query_standard_code,
                    self._metadata_value(result.metadata, "standard_code"),
                )
                result.metadata["standard_code_match_type"] = match_type
                if match_type == "exact":
                    score += 1.0
                    reasons.append("standard_code_exact")
                elif match_type == "partial":
                    score += 0.35
                    reasons.append("standard_code_partial")

            if query_terms:
                term_matches = self._count_query_term_matches(result, query_terms)
                if term_matches:
                    coverage_ratio = min(1.0, term_matches / len(query_terms))
                    score += 0.25 * coverage_ratio
                    reasons.append("query_term_match")

            if metadata_filter and result.metadata.get("metadata_filter_match"):
                score += 0.10
                reasons.append("metadata_filter_match")

            if spatial_filter and result.metadata.get("spatial_filter_match"):
                score += 0.10
                reasons.append("spatial_filter_match")

            rerank_val = round(score, 6)
            result.metadata["rerank_score"] = rerank_val
            result.metadata["final_rank_score"] = rerank_val
            result.metadata["score_kind"] = "rerank"
            result.metadata["rerank_reasons"] = reasons
            try:
                result.rerank_score = rerank_val
                result.final_rank_score = rerank_val
                result.score_kind = "rerank"
            except Exception:
                pass
            scored_results.append((score, index, result))

        scored_results.sort(key=lambda item: (-item[0], item[1]))
        return [item[2] for item in scored_results[:top_k]]

    @staticmethod
    def _min_max_normalize(
        scores: list[float],
        *,
        low: float = 0.35,
        high: float = 1.0,
        equal_value: float = 0.7,
    ) -> list[float]:
        if not scores:
            return []
        min_score = min(scores)
        max_score = max(scores)
        span = max_score - min_score
        if span <= 1e-12:
            return [equal_value for _ in scores]
        return [low + (high - low) * ((s - min_score) / span) for s in scores]

    def _extract_standard_code_query(self, query: str) -> Optional[str]:
        return extract_standard_code(query)

    def _get_standard_code_match_type(
        self,
        query_standard_code: Optional[str],
        result_standard_code: Optional[str],
    ) -> str:
        if not query_standard_code or not result_standard_code:
            return "none"
        normalized_result_code = normalize_standard_code(result_standard_code)
        if not normalized_result_code:
            return "none"
        if normalized_result_code == query_standard_code:
            return "exact"
        if query_standard_code in normalized_result_code or normalized_result_code in query_standard_code:
            return "partial"
        return "none"

    def _extract_query_terms(self, query: str) -> list[str]:
        return [term.lower() for term in tokenize_query(query)]

    def _count_query_term_matches(self, result: DocumentResult, query_terms: list[str]) -> int:
        if not query_terms:
            return 0
        haystack = " ".join(
            [
                result.title or "",
                result.content or "",
                " ".join(self._flatten_metadata_values(result.metadata)),
            ]
        ).lower()
        return sum(1 for term in query_terms if term in haystack)

    def _flatten_metadata_values(self, metadata: dict[str, Any]) -> list[str]:
        values: list[str] = []
        for value in metadata.values():
            if isinstance(value, dict):
                values.extend(self._flatten_metadata_values(value))
            elif isinstance(value, (list, tuple, set)):
                values.extend(str(item) for item in value)
            elif value is not None:
                values.append(str(value))
        return values

    def _metadata_value(self, metadata: dict[str, Any], key: str) -> Optional[str]:
        value = metadata.get(key)
        return str(value).strip() if value else None


class RemoteHttpReranker(BaseReranker):
    """Remote HTTP Reranker service (e.g., TEI / BGE reranker microservice)."""

    def __init__(
        self,
        base_url: str,
        timeout: float = 10.0,
        model_name: str = "",
        fallback_reranker: BaseReranker | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.model_name = model_name
        self.fallback_reranker = fallback_reranker or RagReranker()
        self._async_client: httpx.AsyncClient | None = None

    def _get_async_client(self) -> httpx.AsyncClient:
        if self._async_client is None or self._async_client.is_closed:
            self._async_client = httpx.AsyncClient(
                timeout=self.timeout,
                trust_env=False,
            )
        return self._async_client

    async def aclose(self) -> None:
        if self._async_client is not None and not self._async_client.is_closed:
            await self._async_client.aclose()
        self._async_client = None

    def _build_payload(
        self,
        query: str,
        results: list[DocumentResult],
        top_k: int,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "query": query,
            "documents": [r.content or r.title for r in results],
            "top_k": top_k,
        }
        if self.model_name:
            payload["model"] = self.model_name
        return payload

    @staticmethod
    def _parse_rerank_response(data: Any) -> list[tuple[int, float]]:
        # Parse TEI format: [{"index": int, "score": float}, ...]
        if isinstance(data, list):
            return [(int(item["index"]), float(item["score"])) for item in data]
        if isinstance(data, dict) and "results" in data:
            return [
                (int(item["index"]), float(item["score"])) for item in data["results"]
            ]
        if isinstance(data, dict) and "scores" in data:
            ranked_items = [(idx, float(score)) for idx, score in enumerate(data["scores"])]
            ranked_items.sort(key=lambda x: x[1], reverse=True)
            return ranked_items
        raise ValueError(f"Unrecognized reranker response format: {data}")

    @staticmethod
    def _apply_remote_scores(
        results: list[DocumentResult],
        ranked_items: list[tuple[int, float]],
        top_k: int,
    ) -> list[DocumentResult]:
        reranked_docs: list[DocumentResult] = []
        for idx, score in ranked_items[:top_k]:
            if 0 <= idx < len(results):
                doc = results[idx]
                rerank_val = round(float(score), 6)
                doc.metadata["remote_rerank_score"] = rerank_val
                doc.metadata["rerank_score"] = rerank_val
                doc.metadata["final_rank_score"] = rerank_val
                doc.metadata["score_kind"] = "rerank"
                try:
                    doc.rerank_score = rerank_val
                    doc.final_rank_score = rerank_val
                    doc.score_kind = "rerank"
                except Exception:
                    pass
                reranked_docs.append(doc)
        return reranked_docs

    def rerank(
        self,
        query: str,
        results: list[DocumentResult],
        top_k: int,
        metadata_filter: Optional[MetadataFilter] = None,
        spatial_filter: Optional[SpatialFilter] = None,
    ) -> list[DocumentResult]:
        if not results:
            return []

        endpoint = f"{self.base_url}/rerank"
        payload = self._build_payload(query, results, top_k)

        try:
            req = urllib.request.Request(
                endpoint,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))

            ranked_items = self._parse_rerank_response(data)
            return self._apply_remote_scores(results, ranked_items, top_k)

        except Exception as exc:
            logger.warning(
                "Remote HTTP reranker failed (%s); falling back to local reranker: %s",
                endpoint,
                exc,
            )
            return self.fallback_reranker.rerank(
                query=query,
                results=results,
                top_k=top_k,
                metadata_filter=metadata_filter,
                spatial_filter=spatial_filter,
            )

    async def arerank(
        self,
        query: str,
        results: list[DocumentResult],
        top_k: int,
        metadata_filter: Optional[MetadataFilter] = None,
        spatial_filter: Optional[SpatialFilter] = None,
    ) -> list[DocumentResult]:
        if not results:
            return []

        endpoint = f"{self.base_url}/rerank"
        payload = self._build_payload(query, results, top_k)

        try:
            client = self._get_async_client()
            response = await client.post(endpoint, json=payload)
            response.raise_for_status()
            data = response.json()
            ranked_items = self._parse_rerank_response(data)
            return self._apply_remote_scores(results, ranked_items, top_k)
        except Exception as exc:
            logger.warning(
                "Remote HTTP reranker failed (%s); falling back to local reranker: %s",
                endpoint,
                exc,
            )
            fallback_arerank = getattr(self.fallback_reranker, "arerank", None)
            if inspect.iscoroutinefunction(fallback_arerank):
                return await fallback_arerank(
                    query=query,
                    results=results,
                    top_k=top_k,
                    metadata_filter=metadata_filter,
                    spatial_filter=spatial_filter,
                )
            return self.fallback_reranker.rerank(
                query=query,
                results=results,
                top_k=top_k,
                metadata_filter=metadata_filter,
                spatial_filter=spatial_filter,
            )


def create_reranker(
    reranker_type: str = "local",
    *,
    base_url: str | None = None,
    timeout: float = 10.0,
    model_name: str = "",
) -> BaseReranker:
    """Factory creating appropriate Reranker with automatic fallback."""
    if reranker_type == "remote" and base_url:
        return RemoteHttpReranker(
            base_url=base_url,
            timeout=timeout,
            model_name=model_name,
            fallback_reranker=RagReranker(),
        )
    return RagReranker()
