"""First-principles tests for the refactored RAG retrieval pipeline."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from app.models.search_models import DocumentResult, MetadataFilter, SpatialFilter
from app.services.rag import (
    BaseReranker,
    PostgresRetrievalAdapter,
    QueryPlanner,
    RagFilterEngine,
    RagReranker,
    RemoteHttpReranker,
    RetrievalQuery,
    tokenize_query,
)
from app.services.rag import filters as filters_mod
from app.services.rag import postgres_adapter as adapter_mod
from app.services.rag import query_planner as planner_mod
from app.services.rag import reranker as reranker_mod
from app.services.rag import text_utils


def _make_doc(
    doc_id: str,
    title: str,
    *,
    similarity: float = 0.8,
    content: str = "内容片段",
    metadata: dict | None = None,
    rrf_score: float | None = None,
    score_kind: str = "similarity",
) -> DocumentResult:
    meta = dict(metadata or {})
    meta.setdefault("chunk_id", doc_id)
    meta.setdefault("document_name", title)
    if rrf_score is not None:
        meta["rrf_score"] = rrf_score
        meta["score_kind"] = score_kind
        meta["final_rank_score"] = rrf_score
    return DocumentResult(
        id=doc_id,
        title=title,
        content=content,
        similarity=similarity,
        rrf_score=rrf_score,
        final_rank_score=rrf_score if rrf_score is not None else similarity,
        score_kind=score_kind,
        metadata=meta,
        spatial_info=None,
        file_type="pdf",
        file_size=1024,
        upload_time=datetime.now(),
        source_url=None,
    )


class _DummyResult:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def fetchall(self) -> list[Any]:
        return self._rows


# ============================================================================
# 1. text_utils single source of truth & tokenize_query
# ============================================================================


def test_text_utils_is_single_source_of_truth_with_reexports() -> None:
    assert adapter_mod.STANDARD_CODE_QUERY_PATTERN is text_utils.STANDARD_CODE_QUERY_PATTERN
    assert planner_mod.STANDARD_CODE_QUERY_PATTERN is text_utils.STANDARD_CODE_QUERY_PATTERN
    assert reranker_mod.STANDARD_CODE_QUERY_PATTERN is text_utils.STANDARD_CODE_QUERY_PATTERN
    assert adapter_mod.PROVINCE_STANDARD_PREFIXES is text_utils.PROVINCE_STANDARD_PREFIXES
    assert filters_mod.REGION_STANDARD_PREFIXES is text_utils.REGION_STANDARD_PREFIXES
    assert filters_mod.ADCODE_PREFIXES is text_utils.ADCODE_PREFIXES
    assert reranker_mod.QUERY_STOP_WORDS is text_utils.QUERY_STOP_WORDS


def test_extract_standard_code_and_region_prefixes() -> None:
    assert text_utils.extract_standard_code("请查 DB50/T 1846—2025 规范") == "db50t18462025"
    assert text_utils.extract_standard_code("GBT385092020") == "gbt385092020"
    assert text_utils.extract_region_prefixes("重庆市") == {"DB50"}
    assert text_utils.extract_region_prefixes("510100") == {"DB51"}


def test_tokenize_query_segments_long_cjk_sentence_without_raw_sentence() -> None:
    long_sentence = "请问城市地下综合管廊工程规划设计防火安全要求有哪些规定吗？"
    terms = tokenize_query(long_sentence, max_terms=10)

    assert terms
    assert len(terms) <= 10
    assert long_sentence not in terms
    assert all(len(term) <= 4 for term in terms)
    assert any(t in terms for t in ("城市地下", "综合管廊", "城市", "地下", "防火"))


def test_tokenize_query_respects_excluded_phrases_and_jieba_when_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    excluded = tokenize_query(
        "四川省地质灾害监测规范",
        excluded_phrases=["四川省", "四川", "DB51"],
    )
    assert "四川" not in excluded
    assert "四川省" not in excluded
    assert any("地质灾害" in term for term in excluded)

    calls: list[str] = []

    class FakeJieba:
        @staticmethod
        def cut_for_search(text: str) -> list[str]:
            calls.append(text)
            return ["滑坡", "防治", "滑坡防治"]

    monkeypatch.setitem(sys.modules, "jieba", FakeJieba())
    jieba_terms = tokenize_query("滑坡防治 DB50 2025")
    assert calls == ["滑坡防治"]
    assert jieba_terms == ["滑坡", "防治", "滑坡防治", "DB50", "2025"]


# ============================================================================
# 2. Full content, chunk-level identity, section_path/page_number, adjacent
# ============================================================================


def test_builders_preserve_full_content_and_chunk_metadata() -> None:
    adapter = PostgresRetrievalAdapter()
    long_content = "A" * 1200

    policy_row = SimpleNamespace(
        id=42,
        standard_code="DB50/T 1846-2025",
        document_name="DB50_T 1846-2025 滑坡预警规范.pdf",
        content=long_content,
        category="地方标准",
        keyword="滑坡",
        chinese_name="滑坡预警规范",
        english_name=None,
        release_date="2025-03-01",
        implement_date="2025-06-01",
        standard_status="现行",
        release_unit="重庆市市场监督管理局",
        charge_unit=None,
        draft_unit=None,
        application_scope=None,
    )
    policy_res = adapter._build_policy_chunk_result(policy_row, similarity=0.88, match_type="keyword")
    assert len(policy_res.content) == 1200
    assert policy_res.metadata["chunk_id"] == "42"

    uploaded_row = SimpleNamespace(
        chunk_id="chunk-uuid-1",
        document_id="doc-uuid-1",
        title="规划报告",
        filename="report.pdf",
        file_type="pdf",
        file_size=2048,
        created_at=datetime(2026, 6, 18),
        content=long_content,
        metadata={"chunk_uid": "uid-1"},
        spatial_metadata=None,
        download_url="/api/documents/doc-uuid-1/download",
        header_path="第三章 > 3.2 防火间距",
        page_number=17,
    )
    uploaded_res = adapter._build_uploaded_chunk_result(
        uploaded_row, similarity=0.85, match_type="uploaded_vector"
    )
    assert len(uploaded_res.content) == 1200
    assert uploaded_res.metadata["chunk_id"] == "chunk-uuid-1"
    assert uploaded_res.metadata["section_path"] == "第三章 > 3.2 防火间距"
    assert uploaded_res.metadata["page_number"] == 17


def test_merge_source_results_deduplicates_by_chunk_id_first() -> None:
    adapter = PostgresRetrievalAdapter()
    c1 = _make_doc("10", "同一规范.pdf", similarity=0.85, metadata={"chunk_id": "10", "document_name": "同一规范.pdf"})
    c2 = _make_doc("11", "同一规范.pdf", similarity=0.80, metadata={"chunk_id": "11", "document_name": "同一规范.pdf"})
    c1_dup = _make_doc("10", "同一规范.pdf", similarity=0.92, metadata={"chunk_id": "10", "document_name": "同一规范.pdf"})

    merged = adapter._merge_source_results([c1, c2], [c1_dup], top_k=5)
    assert [item.metadata["chunk_id"] for item in merged] == ["10", "11"]
    assert merged[0].similarity == 0.92


@pytest.mark.asyncio
async def test_keyword_and_vector_sql_shapes_and_pg_vector_dimension(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executed_sqls: list[tuple[str, dict]] = []

    class FakeSession:
        async def execute(self, sql: Any, params: dict) -> _DummyResult:
            executed_sqls.append((str(sql), dict(params)))
            return _DummyResult([])

    @asynccontextmanager
    async def fake_session_cm():
        yield FakeSession()

    monkeypatch.setattr(adapter_mod.db_manager, "postgres_sessionmaker", object())
    monkeypatch.setattr(adapter_mod.db_manager, "get_postgres_session", fake_session_cm)

    adapter = PostgresRetrievalAdapter()
    await adapter._keyword_search("滑坡防治", top_k=5)
    await adapter._uploaded_vector_search([0.1, 0.2], top_k=5)
    await adapter.fetch_chunks(["chunk-abc"])

    policy_kw_sql, policy_kw_params = executed_sqls[0]
    uploaded_kw_sql, _ = executed_sqls[1]
    uploaded_vec_sql, _ = executed_sqls[2]
    fetch_sql, _ = executed_sqls[3]

    assert "DISTINCT ON" not in policy_kw_sql
    assert "chinese_name ILIKE" in policy_kw_sql
    assert "keyword ILIKE" in policy_kw_sql
    assert ":term_count" in policy_kw_sql
    assert "term_count" in policy_kw_params

    assert "DISTINCT ON" not in uploaded_kw_sql
    assert "c.header_path" in uploaded_kw_sql
    assert "c.page_number" in uploaded_kw_sql

    expected_dim = int(adapter_mod.settings.PG_VECTOR_DIMENSION)
    assert f"halfvec({expected_dim})" in uploaded_vec_sql
    assert "c.header_path" in uploaded_vec_sql
    assert "c.page_number" in uploaded_vec_sql

    assert "c.header_path" in fetch_sql
    assert "c.page_number" in fetch_sql


@pytest.mark.asyncio
async def test_fetch_adjacent_chunks_resolves_prev_and_next_neighbors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(adapter_mod.db_manager, "postgres_sessionmaker", object())
    adapter = PostgresRetrievalAdapter()

    def _cand(cid: str, prev_uid: str | None, next_uid: str | None):
        from app.services.rag.contracts import RetrievalCandidate

        doc = _make_doc(
            cid,
            "doc.pdf",
            content=f"content-{cid}",
            metadata={
                "chunk_id": cid,
                "chunk_uid": cid,
                "document_id": "doc-1",
                "prev_chunk_uid": prev_uid,
                "next_chunk_uid": next_uid,
            },
        )
        return RetrievalCandidate.from_document_result(doc)

    c1 = _cand("uid-1", None, "uid-2")
    c2 = _cand("uid-2", "uid-1", "uid-3")
    c3 = _cand("uid-3", "uid-2", None)
    store = {"uid-1": c1, "uid-2": c2, "uid-3": c3}

    async def fake_fetch_chunks(chunk_ids):
        return [store[cid] for cid in chunk_ids if cid in store]

    adapter.fetch_chunks = fake_fetch_chunks  # type: ignore[method-assign]

    neighbors = await adapter.fetch_adjacent_chunks(["uid-2", "uid-1"])
    assert neighbors["uid-2"]["prev"] is not None
    assert neighbors["uid-2"]["prev"].chunk_id == "uid-1"
    assert neighbors["uid-2"]["next"] is not None
    assert neighbors["uid-2"]["next"].chunk_id == "uid-3"
    assert neighbors["uid-1"]["prev"] is None
    assert neighbors["uid-1"]["next"] is not None
    assert neighbors["uid-1"]["next"].chunk_id == "uid-2"


# ============================================================================
# 3. SQL pre-filtering & Concurrent multi-channel retrieval
# ============================================================================


def test_filter_engine_builds_safe_sql_predicates() -> None:
    engine = RagFilterEngine()
    mf = MetadataFilter(
        document_type="标准",
        source="自然资源",
        year=2024,
        region="重庆市",
        keywords=["滑坡", "规划"],
        custom_filters={"standard_status": "现行"},
    )

    p_clause, p_params = engine.build_policy_sql_predicates(
        mf, region_prefixes={"DB50"}, alias="policy_chunks"
    )
    assert "pf_doc_type" in p_params
    assert "pf_source" in p_params
    assert p_params["pf_year"] == "%2024%"
    assert "pf_reg_prefix_0" in p_params
    assert "pf_kw_0" in p_params
    assert "pf_sp_prefix_0" in p_params
    assert "standard_status" in p_clause

    u_clause, u_params = engine.build_uploaded_sql_predicates(mf)
    assert "uf_doc_type" in u_params
    assert "uf_source" in u_params
    assert u_params["uf_year"] == "%2024%"
    assert "uf_kw_0" in u_params
    assert u_params["uf_cf_key_0"] == "standard_status"
    assert ":uf_cf_key_0" in u_clause

    bad_filter = MetadataFilter(custom_filters={"DROP TABLE policy_chunks": "x"})
    bad_p_clause, bad_p_params = engine.build_policy_sql_predicates(bad_filter)
    bad_u_clause, bad_u_params = engine.build_uploaded_sql_predicates(bad_filter)
    assert bad_p_clause.strip() == "AND 1 = 0"
    assert bad_p_params == {}
    assert bad_u_clause.strip() == "AND 1 = 0"
    assert bad_u_params == {}


@pytest.mark.asyncio
async def test_retrieve_runs_channels_concurrently_and_passes_sql_filters() -> None:
    adapter = PostgresRetrievalAdapter()
    active_channels = 0
    max_concurrent = 0
    observed_filters: dict[str, Any] = {}

    async def fake_region_prefixes(sf: SpatialFilter) -> set[str]:
        return {"DB50"}

    async def exact_search(
        query: str,
        top_k: int,
        metadata_filter=None,
        region_prefixes=None,
    ) -> list[DocumentResult]:
        nonlocal active_channels, max_concurrent
        active_channels += 1
        max_concurrent = max(max_concurrent, active_channels)
        observed_filters["exact"] = (metadata_filter, region_prefixes)
        await asyncio.sleep(0.02)
        active_channels -= 1
        return [_make_doc("e1", "标准A", similarity=1.0)]

    async def keyword_search(
        query: str,
        top_k: int,
        metadata_filter=None,
        region_prefixes=None,
    ) -> list[DocumentResult]:
        nonlocal active_channels, max_concurrent
        active_channels += 1
        max_concurrent = max(max_concurrent, active_channels)
        observed_filters["keyword"] = (metadata_filter, region_prefixes)
        await asyncio.sleep(0.02)
        active_channels -= 1
        return [_make_doc("k1", "标准A", similarity=0.8)]

    async def get_emb(query: str) -> list[float]:
        nonlocal active_channels, max_concurrent
        active_channels += 1
        max_concurrent = max(max_concurrent, active_channels)
        await asyncio.sleep(0.02)
        active_channels -= 1
        return [0.1, 0.2]

    async def vector_search(
        query_embedding,
        top_k: int,
        threshold: float = 0.7,
        metadata_filter=None,
        region_prefixes=None,
    ) -> list[DocumentResult]:
        observed_filters["vector"] = (metadata_filter, region_prefixes)
        return [_make_doc("v1", "标准A", similarity=0.9)]

    adapter.filter_engine.get_region_prefixes_for_geometry = fake_region_prefixes  # type: ignore[method-assign]
    adapter.filter_engine.apply_spatial_filter = AsyncMock(side_effect=lambda res, sf: res)  # type: ignore[method-assign]
    adapter._exact_standard_code_search = exact_search  # type: ignore[method-assign]
    adapter._keyword_search = keyword_search  # type: ignore[method-assign]
    adapter._get_query_embedding = get_emb  # type: ignore[method-assign]
    adapter._vector_search = vector_search  # type: ignore[method-assign]

    mf = MetadataFilter(region="重庆市")
    sf = SpatialFilter(geometry={"type": "Point", "coordinates": [106.5, 29.5]}, spatial_relation="intersects")

    result = await adapter.retrieve(
        RetrievalQuery(
            query_text="滑坡防治",
            top_k=5,
            search_mode="hybrid",
            metadata_filter=mf,
            spatial_filter=sf,
        )
    )

    assert max_concurrent == 3
    assert observed_filters["exact"] == (mf, {"DB50"})
    assert observed_filters["keyword"] == (mf, {"DB50"})
    assert observed_filters["vector"] == (mf, {"DB50"})
    assert result.embedding_available is True
    assert result.diagnostics.exact_count == 1
    assert result.diagnostics.keyword_count == 1
    assert result.diagnostics.vector_count == 1


@pytest.mark.asyncio
async def test_keyword_and_vector_search_run_policy_and_uploaded_concurrently(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(adapter_mod.db_manager, "postgres_sessionmaker", object())
    adapter = PostgresRetrievalAdapter()

    kw_active = 0
    kw_max = 0

    async def fake_policy_kw(*args, **kwargs):
        nonlocal kw_active, kw_max
        kw_active += 1
        kw_max = max(kw_max, kw_active)
        await asyncio.sleep(0.02)
        kw_active -= 1
        return [_make_doc("p1", "policy", similarity=0.8)]

    async def fake_uploaded_kw(*args, **kwargs):
        nonlocal kw_active, kw_max
        kw_active += 1
        kw_max = max(kw_max, kw_active)
        await asyncio.sleep(0.02)
        kw_active -= 1
        return [_make_doc("u1", "uploaded", similarity=0.75)]

    adapter._policy_keyword_search = fake_policy_kw  # type: ignore[method-assign]
    adapter._uploaded_keyword_search = fake_uploaded_kw  # type: ignore[method-assign]

    kw_merged = await adapter._keyword_search("滑坡防治", top_k=5)
    assert kw_max == 2
    assert [d.id for d in kw_merged] == ["p1", "u1"]

    vec_active = 0
    vec_max = 0

    async def fake_policy_vec(*args, **kwargs):
        nonlocal vec_active, vec_max
        vec_active += 1
        vec_max = max(vec_max, vec_active)
        await asyncio.sleep(0.02)
        vec_active -= 1
        return [_make_doc("pv1", "policy_v", similarity=0.88)]

    async def fake_uploaded_vec(*args, **kwargs):
        nonlocal vec_active, vec_max
        vec_active += 1
        vec_max = max(vec_max, vec_active)
        await asyncio.sleep(0.02)
        vec_active -= 1
        raise RuntimeError("uploaded vector down")

    adapter._policy_vector_search = fake_policy_vec  # type: ignore[method-assign]
    adapter._uploaded_vector_search = fake_uploaded_vec  # type: ignore[method-assign]

    vec_merged = await adapter._vector_search([0.1, 0.2], top_k=5)
    assert vec_max == 2
    assert [d.id for d in vec_merged] == ["pv1"]


# ============================================================================
# 4. Reranker RRF normalization & Async RemoteHttpReranker
# ============================================================================


def test_rag_reranker_normalizes_rrf_scale_and_prevents_bonus_collapse() -> None:
    reranker = RagReranker()
    # High RRF doc (all 3 channels) vs low RRF doc (1 channel, happens to repeat query term)
    high_rrf = _make_doc(
        "high-rrf",
        "核心规范",
        similarity=0.85,
        content="建筑防火基础规定",
        rrf_score=0.048,
        score_kind="rrf",
    )
    low_rrf = _make_doc(
        "low-rrf",
        "滑坡防治建筑防火设计导则",
        similarity=0.60,
        content="滑坡防治建筑防火",
        rrf_score=0.016,
        score_kind="rrf",
    )

    reranked = reranker.rerank("滑坡防治 建筑防火", [low_rrf, high_rrf], top_k=2)

    # Normalized base scores: high_rrf=1.0, low_rrf=0.35.
    # Bounded term coverage <= 0.25 ensures low_rrf (0.35 + 0.25 = 0.60) cannot beat high_rrf (>= 1.0)!
    assert reranked[0].id == "high-rrf"
    assert reranked[0].rerank_score >= 1.0
    assert reranked[1].rerank_score <= 0.65


def test_rag_reranker_normalizes_equal_rrf_scores_to_0_7() -> None:
    reranker = RagReranker()
    d1 = _make_doc("d1", "doc1", content="无关内容", rrf_score=0.02, score_kind="rrf")
    d2 = _make_doc("d2", "doc2", content="滑坡防治", rrf_score=0.02, score_kind="rrf")

    reranked = reranker.rerank("滑坡防治", [d1, d2], top_k=2)
    assert reranked[0].id == "d2"
    assert reranked[1].id == "d1"
    assert reranked[1].rerank_score == 0.7


@pytest.mark.asyncio
async def test_remote_http_reranker_arerank_reuses_async_client_and_falls_back() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json=[{"index": 1, "score": 0.94}, {"index": 0, "score": 0.31}])

    remote = RemoteHttpReranker(base_url="http://rerank.internal", timeout=3.0, model_name="bge-v2")
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    remote._async_client = client

    d1 = _make_doc("d1", "文档1", content="文本1")
    d2 = _make_doc("d2", "文档2", content="文本2")

    reranked = await remote.arerank("测试查询", [d1, d2], top_k=2)
    assert len(calls) == 1
    assert [d.id for d in reranked] == ["d2", "d1"]
    assert reranked[0].metadata["remote_rerank_score"] == 0.94
    assert remote._async_client is client

    await remote.aclose()
    assert client.is_closed
    assert remote._async_client is None

    # Failure path falls back cleanly to local RagReranker
    def failing_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    remote._async_client = httpx.AsyncClient(transport=httpx.MockTransport(failing_handler))
    std_doc = _make_doc("std", "规范", similarity=0.6, metadata={"standard_code": "GB 50016-2014"})
    other_doc = _make_doc("other", "其他", similarity=0.8, metadata={"standard_code": "DB 11111-2020"})

    fallback_res = await remote.arerank("GB 50016-2014", [other_doc, std_doc], top_k=2)
    assert fallback_res[0].id == "std"
    assert fallback_res[0].metadata["standard_code_match_type"] == "exact"
    await remote.aclose()


@pytest.mark.asyncio
async def test_postgres_adapter_retrieve_awaits_arerank_and_aclose() -> None:
    reranker = MagicMock(spec=BaseReranker)
    reranker.arerank = AsyncMock(
        side_effect=lambda query, results, top_k, metadata_filter=None, spatial_filter=None: results[:top_k]
    )
    reranker.aclose = AsyncMock()

    adapter = PostgresRetrievalAdapter(reranker=reranker)

    async def exact_search(query: str, top_k: int) -> list[DocumentResult]:
        return []

    async def keyword_search(query: str, top_k: int) -> list[DocumentResult]:
        return [_make_doc("k1", "文档1", similarity=0.8)]

    adapter._exact_standard_code_search = exact_search  # type: ignore[method-assign]
    adapter._keyword_search = keyword_search  # type: ignore[method-assign]

    res = await adapter.retrieve(
        RetrievalQuery(query_text="文档1", search_mode="keyword", use_rerank=True, top_k=5)
    )
    assert len(res.candidates) == 1
    reranker.arerank.assert_awaited_once()

    await adapter.aclose()
    reranker.aclose.assert_awaited_once()
