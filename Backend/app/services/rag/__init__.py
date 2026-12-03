"""RAG retrieval, filtering, reranking, and logging helpers."""

from app.services.rag.contracts import (
    RetrievalCandidate,
    RetrievalPort,
    RetrievalQuery,
    RetrievalResult,
)
from app.services.rag.filters import RagFilterEngine
from app.services.rag.fusion import rrf_fuse
from app.services.rag.postgres_adapter import PostgresRetrievalAdapter
from app.services.rag.query_planner import QueryPlanner, RetrievalChannelPlanner
from app.services.rag.reranker import (
    BaseReranker,
    RagReranker,
    RemoteHttpReranker,
    create_reranker,
)
from app.services.rag.search_logger import RagSearchLogger
from app.services.rag.text_utils import (
    extract_region_prefixes,
    extract_standard_code,
    normalize_standard_code,
    tokenize_query,
)

__all__ = [
    "BaseReranker",
    "PostgresRetrievalAdapter",
    "QueryPlanner",
    "RagFilterEngine",
    "RagReranker",
    "RagSearchLogger",
    "RemoteHttpReranker",
    "RetrievalCandidate",
    "RetrievalChannelPlanner",
    "RetrievalPort",
    "RetrievalQuery",
    "RetrievalResult",
    "create_reranker",
    "extract_region_prefixes",
    "extract_standard_code",
    "normalize_standard_code",
    "rrf_fuse",
    "tokenize_query",
]
