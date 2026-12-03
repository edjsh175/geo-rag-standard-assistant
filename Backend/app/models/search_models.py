"""
Search request and response models.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Literal, Mapping, Optional

from pydantic import BaseModel, Field, field_serializer, field_validator, model_validator

from app.services.demo_quota_service import DemoQuotaStatus
from app.services.agent.contracts import MapAction


class SpatialFilter(BaseModel):
    """Spatial filtering for search results."""

    geometry: Optional[Dict[str, Any]] = None
    distance: Optional[float] = Field(None, description="Distance in meters.")
    spatial_relation: str = Field("within", description="within, intersects, or near")


class MetadataFilter(BaseModel):
    """Metadata filtering for search results."""

    document_type: Optional[str] = None
    source: Optional[str] = None
    year: Optional[int] = None
    region: Optional[str] = None
    keywords: Optional[List[str]] = None
    custom_filters: Optional[Dict[str, Any]] = None


class DocumentResult(BaseModel):
    """A single search result document."""

    id: str = Field(..., description="Document identifier.")
    title: str = Field(..., description="Document title.")
    content: str = Field(..., description="Snippet or summary content.")
    similarity: float = Field(..., ge=0, le=1, description="Similarity score.")
    vector_similarity: Optional[float] = Field(None, description="Raw cosine/vector similarity if vector branch.")
    keyword_score: Optional[float] = Field(None, description="BM25 or keyword match score.")
    rrf_score: Optional[float] = Field(None, description="Fused Reciprocal Rank Fusion score.")
    rerank_score: Optional[float] = Field(None, description="Reranker output score (heuristic or cross-encoder).")
    final_rank_score: Optional[float] = Field(None, description="Canonical final ranking score used for ordering.")
    score_kind: str = Field("similarity", description="The primary semantic source of final_rank_score ('similarity', 'keyword', 'rrf', 'rerank', 'composite').")
    metadata: Dict[str, Any] = Field(default_factory=dict, description="Metadata payload.")
    spatial_info: Optional[Dict[str, Any]] = Field(None, description="Optional spatial metadata.")
    file_type: str = Field(..., description="File extension or logical type.")
    file_size: int = Field(..., description="File size in bytes.")
    upload_time: datetime = Field(..., description="Upload or import timestamp.")
    source_url: Optional[str] = Field(None, description="Legacy source URL field.")
    download_available: bool = Field(False, description="Whether the original file can be downloaded.")
    download_url: Optional[str] = Field(None, description="Authenticated download URL.")

    @field_validator("id", mode="before")
    @classmethod
    def coerce_id_to_str(cls, value: Any) -> str:
        return str(value)

    @model_validator(mode="after")
    def populate_score_model(self) -> "DocumentResult":
        if self.rrf_score is None and "rrf_score" in self.metadata:
            try:
                self.rrf_score = float(self.metadata["rrf_score"])
            except (ValueError, TypeError):
                pass
        if self.rerank_score is None and "rerank_score" in self.metadata:
            try:
                self.rerank_score = float(self.metadata["rerank_score"])
            except (ValueError, TypeError):
                pass
        if self.vector_similarity is None and "vector_similarity" in self.metadata:
            try:
                self.vector_similarity = float(self.metadata["vector_similarity"])
            except (ValueError, TypeError):
                pass
        if self.keyword_score is None and "keyword_score" in self.metadata:
            try:
                self.keyword_score = float(self.metadata["keyword_score"])
            except (ValueError, TypeError):
                pass

        if self.final_rank_score is None:
            if "final_rank_score" in self.metadata:
                try:
                    self.final_rank_score = float(self.metadata["final_rank_score"])
                except (ValueError, TypeError):
                    pass
            if self.final_rank_score is None:
                if self.rerank_score is not None:
                    self.final_rank_score = self.rerank_score
                    self.score_kind = "rerank"
                elif self.rrf_score is not None:
                    self.final_rank_score = self.rrf_score
                    self.score_kind = "rrf"
                elif self.vector_similarity is not None:
                    self.final_rank_score = self.vector_similarity
                    self.score_kind = "similarity"
                elif self.keyword_score is not None:
                    self.final_rank_score = self.keyword_score
                    self.score_kind = "keyword"
                else:
                    self.final_rank_score = self.similarity
                    self.score_kind = self.metadata.get("score_kind", "similarity")
        return self


class FollowUpCandidateDocument(BaseModel):
    """A candidate document that can be referenced by a follow-up question."""

    id: str = Field(..., description="Document identifier shown to the user.")
    title: str = Field(..., description="Document title shown to the user.")
    rank: int = Field(..., ge=1, description="1-based rank from the previous assistant reply.")


class FollowUpContext(BaseModel):
    """Client-provided context for document-specific follow-up questions."""

    target_document_id: Optional[str] = Field(None, description="Resolved follow-up target document id.")
    candidate_documents: List[FollowUpCandidateDocument] = Field(
        default_factory=list,
        description="Candidate documents from the previous assistant response.",
    )
    resolution_source: Optional[Literal["explicit_text", "ordinal", "selected_document"]] = Field(
        None,
        description="How the client resolved the follow-up target.",
    )


class ChatHistoryMessage(BaseModel):
    """Client-provided conversation history allowed in search requests."""

    role: Literal["user", "assistant"] = Field(..., description="Conversation role allowed from clients.")
    content: str = Field(..., min_length=1, max_length=4000, description="Message content.")


class BrowserToolReceipt(BaseModel):
    """Browser-authoritative result for one pending GIS tool call."""

    tool_call_id: str = Field(..., min_length=1)
    tool_name: str = Field(..., min_length=1)
    status: Literal["succeeded", "failed"]
    output: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    effect: Dict[str, Any] = Field(default_factory=dict)
    map_context: Dict[str, Any]


class SearchRequest(BaseModel):
    """Search request payload."""

    query: str = Field(..., min_length=1, max_length=1000, description="Search query.")
    top_k: int = Field(10, ge=1, le=100, description="Maximum number of results.")
    threshold: float = Field(0.35, ge=0, le=1, description="Similarity threshold.")
    spatial_filter: Optional[SpatialFilter] = Field(None, description="Optional spatial filter.")
    metadata_filter: Optional[MetadataFilter] = Field(None, description="Optional metadata filter.")
    use_rerank: bool = Field(True, description="Whether to rerank results.")
    search_mode: str = Field("hybrid", description="semantic, keyword, or hybrid")
    use_generation: bool = Field(False, description="Whether to generate a natural-language answer.")
    session_id: Optional[str] = Field(None, description="Server-side Agent session identifier.")
    mode: Optional[Literal["agent", "linear"]] = Field(
        None,
        description="Generation mode. Agent is the default when generation is enabled.",
    )
    reviewer_enabled: bool = Field(
        False,
        description="Whether to run the optional grounding reviewer for this request.",
    )
    compliance_mode: bool = Field(
        False,
        description="Enable strict standard-driven compliance mode (requires evidence grounding for buffer/setback operations).",
    )
    thinking: Optional[bool] = Field(
        None,
        description="User preference for Controller reasoning when the endpoint supports it.",
    )
    history: Optional[List[ChatHistoryMessage]] = Field(default_factory=list, description="Conversation history.")
    follow_up_context: Optional[FollowUpContext] = Field(
        None,
        description="Optional document follow-up context resolved on the client.",
    )
    map_context: Optional[Dict[str, Any]] = Field(
        None,
        description="Browser-authoritative WebGIS state snapshot for Agent planning.",
    )
    continuation_token: Optional[str] = Field(
        None,
        description="Opaque server-issued token used only to resume a pending browser GIS tool call.",
    )
    browser_tool_receipt: Optional[BrowserToolReceipt] = Field(
        None,
        description="Receipt for the browser GIS tool call identified by continuation_token.",
    )


class AgentCancelRequest(BaseModel):
    """Request cancellation of one server-authoritative Agent turn."""

    session_id: str = Field(..., min_length=1, max_length=255)
    turn_id: str = Field(..., min_length=1, max_length=64)
    reason: str = Field("user_requested", min_length=1, max_length=128)


class AgentCancelResponse(BaseModel):
    session_id: str
    turn_id: str
    status: Literal["cancel_requested"] = "cancel_requested"
    event_id: str


class SearchResponse(BaseModel):
    """Search response payload."""

    query: str = Field(..., description="Original query.")
    results: List[DocumentResult] = Field(default_factory=list, description="Matched results.")
    total_count: int = Field(0, description="Total number of results.")
    search_time: float = Field(0.0, description="Search duration in seconds.")
    search_mode: str = Field("hybrid", description="Search mode used.")
    suggestions: Optional[List[str]] = Field(None, description="Suggested related queries.")
    generated_answer: Optional[str] = Field(None, description="Generated answer, if requested.")
    generation_time: Optional[float] = Field(None, description="Generation duration in seconds.")
    quota: Optional[DemoQuotaStatus] = Field(None, description="Visitor demo quota status.")
    session_id: Optional[str] = Field(None, description="Agent session identifier.")
    trace_id: Optional[str] = Field(None, description="Runtime trace identifier for this turn.")
    final_mode: Optional[Literal["agent", "linear"]] = Field(
        None,
        description="Generation mode that produced the final answer.",
    )
    publication_state: Optional[str] = Field(
        None,
        description="Runtime publication state such as published or clarification.",
    )
    map_action: Optional[MapAction] = Field(None, description="Structured map action for the frontend.")
    pending_tool_call_id: Optional[str] = Field(
        None,
        description="Tool call identifier when browser execution is required before Agent continuation.",
    )
    continuation_token: Optional[str] = Field(
        None,
        description="Opaque token required to resume a pending browser GIS tool call.",
    )
    remaining_steps: Optional[int] = Field(
        None,
        description="Authoritative remaining steps from backend ResourceFuse.",
    )
    remaining_seconds: Optional[float] = Field(
        None,
        description="Authoritative remaining seconds from backend ResourceFuse.",
    )


    @field_serializer("map_action", when_used="always")
    def serialize_map_action(self, value: Optional[MapAction]) -> Optional[Dict[str, Any]]:
        if value is None:
            return None
        payload = getattr(value, "payload", None)
        if isinstance(payload, Mapping):
            def _unfreeze(v: Any) -> Any:
                if isinstance(v, Mapping):
                    return {str(k): _unfreeze(val) for k, val in v.items()}
                if isinstance(v, (list, tuple)):
                    return [_unfreeze(val) for val in v]
                return v
            payload = _unfreeze(payload)
        return {
            "type": getattr(value, "type", ""),
            "target": getattr(value, "target", ""),
            "timeout_seconds": getattr(value, "timeout_seconds", None),
            "adcode": getattr(value, "adcode", None),
            "name": getattr(value, "name", None),
            "payload": payload,
        }


class SearchHistory(BaseModel):
    """Stored search history entry."""

    id: str = Field(..., description="History identifier.")
    query: str = Field(..., description="Search query.")
    results_count: int = Field(..., description="Number of results returned.")
    search_time: datetime = Field(..., description="When the search ran.")
    user_id: Optional[str] = Field(None, description="Optional user identifier.")
    session_id: Optional[str] = Field(None, description="Optional session identifier.")


class SearchStatistic(BaseModel):
    """Aggregate search statistics."""

    total_searches: int = Field(0, description="Total search count.")
    average_results: float = Field(0.0, description="Average result count.")
    popular_queries: List[Dict[str, Any]] = Field(default_factory=list, description="Popular query samples.")
    search_trends: Dict[str, int] = Field(default_factory=dict, description="Search trend counters.")


class FeedbackRequest(BaseModel):
    """Feedback payload for a search result."""

    query: str = Field(..., description="Original query.")
    result_id: str = Field(..., description="Selected result identifier.")
    feedback_type: Literal["relevant", "irrelevant", "helpful", "not_helpful"] = Field(
        ...,
        description="relevant, irrelevant, helpful, or not_helpful",
    )
    comment: Optional[str] = Field(None, description="Optional feedback comment.")
    rating: Optional[int] = Field(None, ge=1, le=5, description="Optional rating score.")


class FeedbackResponse(BaseModel):
    """Response returned after feedback has been persisted."""

    feedback_id: str = Field(..., description="Persisted feedback identifier.")
    message: str = Field(..., description="Human-readable status message.")
