"""Tests for P0 default threshold (0.35) and P1 scoped uploaded-document retrieval."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.config import Settings
from app.models.search_models import DocumentResult, SearchRequest
from app.services.agent.tool_runtime import RetrievalRequestConstraints
from app.services.rag import postgres_adapter as adapter_mod
from app.services.rag.contracts import RetrievalQuery, StandardScopeConstraint
from app.services.rag.postgres_adapter import PostgresRetrievalAdapter


class _DummyResult:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def fetchall(self) -> list[Any]:
        return self._rows


def _make_doc(
    doc_id: str,
    title: str,
    *,
    similarity: float = 0.66,
    content: str = "内容片段",
) -> DocumentResult:
    return DocumentResult(
        id=doc_id,
        title=title,
        content=content,
        similarity=similarity,
        metadata={"chunk_id": doc_id, "document_name": title},
        spatial_info=None,
        file_type="pdf",
        file_size=128,
        upload_time=datetime.now(),
        source_url=None,
    )


def _policy_row(row_id: str, similarity: float) -> SimpleNamespace:
    return SimpleNamespace(
        id=row_id,
        standard_code="DB50/T 1846-2025",
        document_name="重庆地质灾害防治规范",
        content="地质灾害防治要求",
        category="地方标准",
        keyword="地质灾害",
        chinese_name="重庆地质灾害防治规范",
        english_name=None,
        release_date="2025-01-01",
        implement_date="2025-05-01",
        standard_status="现行",
        release_unit="重庆市市场监管局",
        charge_unit=None,
        draft_unit=None,
        application_scope="重庆市",
        similarity=similarity,
    )


def _uploaded_row(chunk_id: str, doc_id: str, similarity: float) -> SimpleNamespace:
    return SimpleNamespace(
        chunk_id=chunk_id,
        document_id=doc_id,
        title="用户上传项目报告",
        filename="project_report.pdf",
        file_type="pdf",
        file_size=2048,
        created_at=datetime.now(),
        metadata={"scope_adcode": "500112"},
        spatial_metadata={"adcode": "500112"},
        download_url=None,
        header_path="第一章/地质环境",
        page_number=3,
        content="渝北区项目地质评估报告",
        similarity=similarity,
    )


# ============================================================================
# 1. P0 — Default similarity threshold = 0.35 across settings/contracts/models
# ============================================================================


def test_default_thresholds_are_0_35(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SIMILARITY_THRESHOLD", raising=False)
    fresh_settings = Settings(_env_file=None)
    assert fresh_settings.SIMILARITY_THRESHOLD == pytest.approx(0.35)
    assert adapter_mod.settings.SIMILARITY_THRESHOLD == pytest.approx(0.35)

    query = RetrievalQuery(query_text="地质灾害防治")
    assert query.threshold == pytest.approx(0.35)

    constraints = RetrievalRequestConstraints()
    assert constraints.threshold == pytest.approx(0.35)

    request = SearchRequest(query="地质灾害防治")
    assert request.threshold == pytest.approx(0.35)


@pytest.mark.asyncio
async def test_vector_search_accepts_0_66_by_default_and_respects_explicit_0_7(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy_rows = [
        _policy_row("p-low", 0.66),
        _policy_row("p-high", 0.78),
    ]
    uploaded_rows = [
        _uploaded_row("u-low", "doc-low", 0.66),
        _uploaded_row("u-high", "doc-high", 0.81),
    ]

    class FakeSession:
        async def execute(self, sql: Any, params: dict[str, Any]) -> _DummyResult:
            sql_text = str(sql)
            if "FROM policy_chunks" in sql_text:
                return _DummyResult(policy_rows)
            if "FROM document_chunks" in sql_text:
                return _DummyResult(uploaded_rows)
            return _DummyResult([])

    @asynccontextmanager
    async def fake_session_cm():
        yield FakeSession()

    monkeypatch.setattr(adapter_mod.db_manager, "postgres_sessionmaker", object())
    monkeypatch.setattr(adapter_mod.db_manager, "get_postgres_session", fake_session_cm)

    adapter = PostgresRetrievalAdapter()

    # Default threshold=0.35 admits 0.66 similarity rows for both policy and uploaded search
    default_policy = await adapter._policy_vector_search([0.1, 0.2], top_k=10)
    assert [doc.id for doc in default_policy] == ["p-low", "p-high"]

    default_uploaded = await adapter._uploaded_vector_search([0.1, 0.2], top_k=10)
    assert [doc.metadata["chunk_id"] for doc in default_uploaded] == ["u-low", "u-high"]

    default_combined = await adapter._vector_search([0.1, 0.2], top_k=10)
    assert {doc.metadata["chunk_id"] for doc in default_combined} == {
        "p-low",
        "p-high",
        "u-low",
        "u-high",
    }

    # Explicit threshold=0.7 still filters out < 0.7 rows
    strict_policy = await adapter._policy_vector_search([0.1, 0.2], top_k=10, threshold=0.7)
    assert [doc.id for doc in strict_policy] == ["p-high"]

    strict_uploaded = await adapter._uploaded_vector_search([0.1, 0.2], top_k=10, threshold=0.7)
    assert [doc.metadata["chunk_id"] for doc in strict_uploaded] == ["u-high"]

    strict_combined = await adapter._vector_search([0.1, 0.2], top_k=10, threshold=0.7)
    assert {doc.metadata["chunk_id"] for doc in strict_combined} == {"p-high", "u-high"}


# ============================================================================
# 2. P1 — Scoped uploaded-document predicate & SQL injection into searches
# ============================================================================


def test_uploaded_scope_predicate_builds_parameterized_hierarchy_and_validates_alias() -> None:
    assert PostgresRetrievalAdapter._uploaded_scope_predicate(None) == ("", {})

    with pytest.raises(ValueError):
        PostgresRetrievalAdapter._uploaded_scope_predicate(
            StandardScopeConstraint(adcode="500112", region_name="渝北区"),
            doc_alias="d; DROP TABLE documents;--",
        )

    scope = StandardScopeConstraint(adcode="500112", region_name="渝北区")
    clause, params = PostgresRetrievalAdapter._uploaded_scope_predicate(scope, doc_alias="d")

    assert params == {
        "uploaded_scope_adcode": "500112",
        "uploaded_scope_city_adcode": "500100",
        "uploaded_scope_province_adcode": "500000",
    }
    assert ":uploaded_scope_adcode" in clause
    assert ":uploaded_scope_city_adcode" in clause
    assert ":uploaded_scope_province_adcode" in clause
    assert "d.metadata->>'scope_type'" in clause
    assert "= 'nationwide'" in clause
    assert "d.metadata->>'scope_adcode'" in clause
    assert "d.metadata->>'adcode'" in clause
    assert "d.spatial_metadata->>'adcode'" in clause
    assert "IS NULL" in clause

    # Simulate predicate evaluation against representative uploaded document metadata
    def _matches_uploaded_doc(
        metadata: dict[str, Any] | None,
        spatial_metadata: dict[str, Any] | None,
    ) -> bool:
        meta = metadata or {}
        spatial = spatial_metadata or {}
        scope_type = str(meta.get("scope_type") or "").strip()
        if scope_type == "nationwide":
            return True
        doc_adcode = (
            str(meta.get("scope_adcode") or "").strip()
            or str(meta.get("adcode") or "").strip()
            or str(spatial.get("adcode") or "").strip()
            or None
        )
        if doc_adcode is None:
            return True
        return doc_adcode in {
            params["uploaded_scope_adcode"],
            params["uploaded_scope_city_adcode"],
            params["uploaded_scope_province_adcode"],
        }

    assert _matches_uploaded_doc({"scope_type": "nationwide"}, None) is True
    assert _matches_uploaded_doc({}, {}) is True
    assert _matches_uploaded_doc({"scope_adcode": "500112"}, None) is True  # district
    assert _matches_uploaded_doc({"adcode": "500100"}, None) is True  # city
    assert _matches_uploaded_doc(None, {"adcode": "500000"}) is True  # province
    assert _matches_uploaded_doc({"scope_adcode": "510100"}, None) is False  # mismatched city
    assert _matches_uploaded_doc(None, {"adcode": "110000"}) is False  # mismatched province


@pytest.mark.asyncio
async def test_uploaded_searches_inject_scope_predicate_and_params(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executed: list[tuple[str, dict[str, Any]]] = []

    class FakeSession:
        async def execute(self, sql: Any, params: dict[str, Any]) -> _DummyResult:
            executed.append((str(sql), dict(params)))
            return _DummyResult([])

    @asynccontextmanager
    async def fake_session_cm():
        yield FakeSession()

    monkeypatch.setattr(adapter_mod.db_manager, "postgres_sessionmaker", object())
    monkeypatch.setattr(adapter_mod.db_manager, "get_postgres_session", fake_session_cm)

    adapter = PostgresRetrievalAdapter()
    scope = StandardScopeConstraint(adcode="500112", region_name="渝北区")

    await adapter._uploaded_keyword_search(
        "边坡支护",
        top_k=5,
        terms=["边坡", "支护"],
        standard_scope=scope,
    )
    await adapter._uploaded_vector_search(
        [0.1, 0.2],
        top_k=5,
        standard_scope=scope,
    )

    assert len(executed) == 2
    for sql_text, params in executed:
        assert ":uploaded_scope_adcode" in sql_text
        assert ":uploaded_scope_city_adcode" in sql_text
        assert ":uploaded_scope_province_adcode" in sql_text
        assert params["uploaded_scope_adcode"] == "500112"
        assert params["uploaded_scope_city_adcode"] == "500100"
        assert params["uploaded_scope_province_adcode"] == "500000"


@pytest.mark.asyncio
async def test_keyword_and_vector_search_run_uploaded_concurrently_under_standard_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(adapter_mod.db_manager, "postgres_sessionmaker", object())
    adapter = PostgresRetrievalAdapter()
    scope = StandardScopeConstraint(adcode="500112", region_name="渝北区")

    kw_active = 0
    kw_max = 0
    kw_uploaded_scopes: list[StandardScopeConstraint | None] = []

    async def fake_policy_kw(*args, **kwargs):
        nonlocal kw_active, kw_max
        kw_active += 1
        kw_max = max(kw_max, kw_active)
        await asyncio.sleep(0.02)
        kw_active -= 1
        return [_make_doc("pk1", "标准文档", similarity=0.82)]

    async def fake_uploaded_kw(query, top_k, terms=None, standard_scope=None, **kwargs):
        nonlocal kw_active, kw_max
        kw_active += 1
        kw_max = max(kw_max, kw_active)
        kw_uploaded_scopes.append(standard_scope)
        await asyncio.sleep(0.02)
        kw_active -= 1
        return [_make_doc("uk1", "上传文档", similarity=0.74)]

    adapter._policy_keyword_search = fake_policy_kw  # type: ignore[method-assign]
    adapter._uploaded_keyword_search = fake_uploaded_kw  # type: ignore[method-assign]

    kw_results = await adapter._keyword_search("边坡支护", top_k=5, standard_scope=scope)
    assert kw_max == 2
    assert kw_uploaded_scopes == [scope]
    assert [doc.id for doc in kw_results] == ["pk1", "uk1"]

    vec_active = 0
    vec_max = 0
    vec_uploaded_scopes: list[StandardScopeConstraint | None] = []

    async def fake_policy_vec(*args, **kwargs):
        nonlocal vec_active, vec_max
        vec_active += 1
        vec_max = max(vec_max, vec_active)
        await asyncio.sleep(0.02)
        vec_active -= 1
        return [_make_doc("pv1", "标准向量", similarity=0.68)]

    async def fake_uploaded_vec(
        query_embedding,
        top_k,
        threshold=0.35,
        exclude_doc_id=None,
        standard_scope=None,
        **kwargs,
    ):
        nonlocal vec_active, vec_max
        vec_active += 1
        vec_max = max(vec_max, vec_active)
        vec_uploaded_scopes.append(standard_scope)
        await asyncio.sleep(0.02)
        vec_active -= 1
        return [_make_doc("uv1", "上传向量", similarity=0.65)]

    adapter._policy_vector_search = fake_policy_vec  # type: ignore[method-assign]
    adapter._uploaded_vector_search = fake_uploaded_vec  # type: ignore[method-assign]

    vec_results = await adapter._vector_search(
        [0.1, 0.2],
        top_k=5,
        standard_scope=scope,
    )
    assert vec_max == 2
    assert vec_uploaded_scopes == [scope]
    assert [doc.id for doc in vec_results] == ["pv1", "uv1"]


@pytest.mark.asyncio
async def test_scoped_uploaded_double_without_standard_scope_param_and_graceful_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(adapter_mod.db_manager, "postgres_sessionmaker", object())
    adapter = PostgresRetrievalAdapter()
    scope = StandardScopeConstraint(adcode="500112", region_name="渝北区")

    async def fake_policy_kw(*args, **kwargs):
        return [_make_doc("pk1", "标准文档", similarity=0.8)]

    # Test double intentionally omits standard_scope to verify _filter_supported_kwargs compatibility
    async def legacy_uploaded_kw(query, top_k, terms=None):
        return [_make_doc("uk-legacy", "兼容上传", similarity=0.7)]

    adapter._policy_keyword_search = fake_policy_kw  # type: ignore[method-assign]
    adapter._uploaded_keyword_search = legacy_uploaded_kw  # type: ignore[method-assign]

    kw_results = await adapter._keyword_search("边坡支护", top_k=5, standard_scope=scope)
    assert [doc.id for doc in kw_results] == ["pk1", "uk-legacy"]

    async def fake_policy_vec(*args, **kwargs):
        return [_make_doc("pv1", "标准向量", similarity=0.8)]

    async def failing_uploaded_vec(*args, **kwargs):
        raise RuntimeError("uploaded vector failure")

    adapter._policy_vector_search = fake_policy_vec  # type: ignore[method-assign]
    adapter._uploaded_vector_search = failing_uploaded_vec  # type: ignore[method-assign]

    vec_results = await adapter._vector_search([0.1, 0.2], top_k=5, standard_scope=scope)
    assert [doc.id for doc in vec_results] == ["pv1"]
