"""Query Planner for RAG retrieval execution."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping

from app.services.rag.contracts import RetrievalQuery
from app.services.rag.text_utils import (
    COMPACT_STANDARD_CODE_PATTERN,
    STANDARD_CODE_QUERY_PATTERN,
    extract_standard_code,
)

COMPARATIVE_TERMS = ("区别", "对比", "不同", "差异", "相比", "哪一个", "还是", "比较")


@dataclass(frozen=True, slots=True)
class RetrievalPlan:
    """Execution plan determined for a single retrieval request."""

    query_text: str
    top_k: int
    candidate_k: int
    search_mode: str
    use_rerank: bool
    intent: str
    channel_weights: Mapping[str, float] = field(default_factory=dict)


class RetrievalChannelPlanner:
    """Internal channel planner for retrieve_kb execution.

    Optimizes candidate pool sizes and branch channel weights (exact / keyword / vector)
    strictly within the retrieval layer. This component is NOT an Agent semantic planner
    and has no authority over Agent control actions, tool choices, or user intent routing.
    """

    def plan(self, query: RetrievalQuery) -> RetrievalPlan:
        text = (query.query_text or "").strip()
        top_k = max(1, query.top_k)

        # 1. Standard code detection
        is_standard_code = bool(extract_standard_code(text))

        if is_standard_code:
            return RetrievalPlan(
                query_text=text,
                top_k=top_k,
                candidate_k=max(top_k * 3, 15),
                search_mode=query.mode,
                use_rerank=query.use_rerank,
                intent="standard_code",
                channel_weights={
                    "exact": 2.5,
                    "keyword": 1.2,
                    "vector": 0.8,
                },
            )

        # 2. Spatial filter present or query mentions spatial terms
        if query.spatial_filter is not None or any(
            term in text for term in ("范围", "坐标", "位置", "红线", "宗地", "区域", "边界", "地块")
        ):
            return RetrievalPlan(
                query_text=text,
                top_k=top_k,
                candidate_k=max(top_k * 4, 20),
                search_mode=query.mode,
                use_rerank=query.use_rerank,
                intent="spatial",
                channel_weights={
                    "exact": 1.0,
                    "keyword": 1.2,
                    "vector": 1.5,
                },
            )

        # 3. Comparative intent
        if any(term in text for term in COMPARATIVE_TERMS):
            return RetrievalPlan(
                query_text=text,
                top_k=top_k,
                candidate_k=max(top_k * 3, 18),
                search_mode=query.mode,
                use_rerank=query.use_rerank,
                intent="comparative",
                channel_weights={
                    "exact": 1.0,
                    "keyword": 1.0,
                    "vector": 1.2,
                },
            )

        # 4. Default general hybrid
        return RetrievalPlan(
            query_text=text,
            top_k=top_k,
            candidate_k=max(top_k * 3, 12),
            search_mode=query.mode,
            use_rerank=query.use_rerank,
            intent="general",
            channel_weights={
                "exact": 1.5,
                "keyword": 1.0,
                "vector": 1.0,
            },
        )


# Backward compatibility alias
QueryPlanner = RetrievalChannelPlanner

__all__ = [
    "RetrievalPlan",
    "RetrievalChannelPlanner",
    "QueryPlanner",
]
