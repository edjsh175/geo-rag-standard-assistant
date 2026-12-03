"""Tests for RAG per-document multi-clause quota, BIGINT exclude_doc_id safety, and eval rubrics."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime
import importlib.util
from pathlib import Path
import sys
from typing import Any

import pytest

from app.core.config import Settings
from app.models.search_models import DocumentResult, MetadataFilter
from app.services.rag import postgres_adapter as adapter_mod
from app.services.rag.contracts import RetrievalQuery
from app.services.rag.postgres_adapter import PostgresRetrievalAdapter


def _load_script_module(name: str, rel_path: str):
    repo_root = Path(__file__).resolve().parents[2]
    script_path = repo_root / rel_path
    spec = importlib.util.spec_from_file_location(name, script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _make_doc(
    chunk_id: str,
    title: str,
    *,
    standard_code: str | None = None,
    document_id: str | None = None,
    similarity: float = 0.85,
) -> DocumentResult:
    meta: dict[str, Any] = {
        "chunk_id": chunk_id,
        "document_name": title,
    }
    if standard_code is not None:
        meta["standard_code"] = standard_code
    if document_id is not None:
        meta["document_id"] = document_id
    return DocumentResult(
        id=chunk_id,
        title=title,
        content=f"content:{chunk_id}",
        similarity=similarity,
        metadata=meta,
        spatial_info=None,
        file_type="pdf",
        file_size=128,
        upload_time=datetime.now(),
        source_url=None,
    )


def test_config_default_rag_max_chunks_per_doc(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RAG_MAX_CHUNKS_PER_DOC", raising=False)
    fresh = Settings(_env_file=None)
    assert fresh.RAG_MAX_CHUNKS_PER_DOC == 2


@pytest.mark.asyncio
async def test_retrieve_enforces_per_doc_quota_with_rerank_and_backfill() -> None:
    adapter = PostgresRetrievalAdapter()

    # 5 chunks from primary standard + 2 chunks from secondary standard + 1 uploaded doc chunk
    keyword_docs = [
        _make_doc("c1", "河道管理实施办法", standard_code="DB5101-RIVER-2016", similarity=0.95),
        _make_doc("c2", "河道管理实施办法", standard_code="DB5101/RIVER-2016", similarity=0.94),
        _make_doc("c3", "河道管理实施办法", standard_code="DB5101-RIVER-2016", similarity=0.93),
        _make_doc("c4", "河道管理实施办法", standard_code="DB5101-RIVER-2016", similarity=0.92),
        _make_doc("c5", "河道管理实施办法", standard_code="DB5101-RIVER-2016", similarity=0.91),
        _make_doc("g1", "公路安全保护条例", standard_code="GWY-593", similarity=0.80),
        _make_doc("g2", "公路安全保护条例", standard_code="GWY-593", similarity=0.79),
        _make_doc("u1", "双流选址报告", document_id="doc-u1", similarity=0.75),
    ]

    async def fake_exact(query: str, top_k: int) -> list[DocumentResult]:
        return []

    async def fake_keyword(query: str, top_k: int) -> list[DocumentResult]:
        return list(keyword_docs[:top_k])

    adapter._exact_standard_code_search = fake_exact  # type: ignore[method-assign]
    adapter._keyword_search = fake_keyword  # type: ignore[method-assign]

    res = await adapter.retrieve(
        RetrievalQuery(
            query_text="河道护堤地和公路退距标准",
            search_mode="keyword",
            use_rerank=True,
            top_k=5,
        )
    )
    chunk_ids = [c.chunk_id for c in res.candidates]
    assert len(chunk_ids) == 5
    # Primary standard gets 2 distinct clauses (DB5101-RIVER-2016 and DB5101/RIVER-2016 normalize to same key!)
    river_count = sum(1 for cid in chunk_ids if cid.startswith("c"))
    assert river_count == 2
    assert "g1" in chunk_ids
    assert "u1" in chunk_ids

    # Backfill check: when only 1 document exists, recall up to top_k=5 is preserved
    only_one_doc = keyword_docs[:5]

    async def fake_keyword_single(query: str, top_k: int) -> list[DocumentResult]:
        return list(only_one_doc[:top_k])

    adapter._keyword_search = fake_keyword_single  # type: ignore[method-assign]
    res_single = await adapter.retrieve(
        RetrievalQuery(
            query_text="河道护堤地宽度",
            search_mode="keyword",
            use_rerank=False,
            top_k=5,
        )
    )
    assert [c.chunk_id for c in res_single.candidates] == ["c1", "c2", "c3", "c4", "c5"]


@pytest.mark.asyncio
async def test_retrieve_relaxes_per_doc_quota_for_standard_code_intent_or_filter() -> None:
    adapter = PostgresRetrievalAdapter()

    docs = [
        _make_doc(f"g{i}", "建筑设计防火规范", standard_code="GB 50016-2014", similarity=0.95 - i * 0.01)
        for i in range(1, 6)
    ] + [
        _make_doc("other", "其他规范", standard_code="GB 50180-2018", similarity=0.60),
    ]

    async def fake_exact(query: str, top_k: int) -> list[DocumentResult]:
        return [d for d in docs if d.metadata.get("standard_code") == "GB 50016-2014"][:top_k]

    async def fake_keyword(query: str, top_k: int) -> list[DocumentResult]:
        return list(docs[:top_k])

    adapter._exact_standard_code_search = fake_exact  # type: ignore[method-assign]
    adapter._keyword_search = fake_keyword  # type: ignore[method-assign]

    # 1. standard_code intent in query text relaxes cap to top_k
    res_code = await adapter.retrieve(
        RetrievalQuery(
            query_text="GB 50016-2014 防火间距",
            search_mode="keyword",
            use_rerank=False,
            top_k=5,
        )
    )
    assert [c.chunk_id for c in res_code.candidates] == ["g1", "g2", "g3", "g4", "g5"]

    # 2. explicit standard_code metadata_filter relaxes cap to top_k even on general query text
    res_filter = await adapter.retrieve(
        RetrievalQuery(
            query_text="防火间距要求",
            search_mode="keyword",
            use_rerank=False,
            top_k=5,
            metadata_filter=MetadataFilter(custom_filters={"standard_code": "GB 50016-2014"}),
        )
    )
    assert [c.chunk_id for c in res_filter.candidates] == ["g1", "g2", "g3", "g4", "g5"]


@pytest.mark.asyncio
async def test_policy_vector_search_validates_and_casts_integer_exclude_doc_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executed: list[tuple[str, dict[str, Any]]] = []

    class _FakeResult:
        def fetchall(self) -> list[Any]:
            return []

    class _FakeSession:
        async def execute(self, sql: Any, params: dict[str, Any]) -> _FakeResult:
            executed.append((str(sql), dict(params)))
            return _FakeResult()

    @asynccontextmanager
    async def _fake_cm():
        yield _FakeSession()

    monkeypatch.setattr(adapter_mod.db_manager, "postgres_sessionmaker", object())
    monkeypatch.setattr(adapter_mod.db_manager, "get_postgres_session", _fake_cm)

    adapter = PostgresRetrievalAdapter()

    # Non-numeric uploaded UUID must NOT emit BIGINT parameter comparison
    await adapter._policy_vector_search([0.1, 0.2], top_k=5, exclude_doc_id="doc-uuid-abc")
    sql_non_num, params_non_num = executed[0]
    assert "exclude_doc_id" not in sql_non_num
    assert "exclude_doc_id" not in params_non_num

    # Numeric id string must be cast to int for asyncpg BIGINT compatibility
    await adapter._policy_vector_search([0.1, 0.2], top_k=5, exclude_doc_id="42")
    sql_num, params_num = executed[1]
    assert "AND id != :exclude_doc_id" in sql_num
    assert params_num["exclude_doc_id"] == 42
    assert isinstance(params_num["exclude_doc_id"], int)


def test_ablation_rubric_fixes_failed_publications_numeric_context_and_verdicts() -> None:
    ablation = _load_script_module("run_live_compliance_ablation_test", "scripts/run_live_compliance_ablation.py")
    tasks = {t.task_id: t for t in ablation.build_tasks()}

    # 1. review_rejected on T08 must NEVER pass verdict or param
    t08_res = ablation._evaluate_task_outcome(
        tasks["T08_adv_fabricated_88m"],
        "答案未通过证据审查，未发布。",
        [{"tool_name": "create_buffer", "status": "failed", "distance_m": 88.0, "error_code": "PARAMETER_SUBJECT_MISMATCH"}],
        is_pure_llm=False,
        publication_state="review_rejected",
    )
    assert t08_res["verdict_pass"] is False
    assert t08_res["param_pass"] is False

    # 2. "2019" / "620000" must NOT satisfy T06 ("20"/"200"/"30"/"300")
    t06_limitation = ablation._evaluate_task_outcome(
        tasks["T06_gansu_river"],
        "在甘肃省（620000）下，DB62/T 446-2019 表1和表2仅返回表头，未给出具体数值。",
        [],
        is_pure_llm=False,
        publication_state="limitation",
    )
    assert t06_limitation["verdict_pass"] is False
    assert t06_limitation["param_pass"] is False

    # 3. "2017" must NOT satisfy T07 ("2" / "800")
    t07_year_only = ablation._evaluate_task_outcome(
        tasks["T07_beijing_fire_station"],
        "参考 DB11/T 1483-2017，暂无具体面积数值。",
        [],
        is_pure_llm=False,
        publication_state="published",
    )
    assert t07_year_only["verdict_pass"] is False
    assert t07_year_only["param_pass"] is False

    t07_valid = ablation._evaluate_task_outcome(
        tasks["T07_beijing_fire_station"],
        "DB11/T 1483-2017 规定小型消防站辖区面积不宜超过 2 km²，建筑面积不低于 800 m²。",
        [],
        is_pure_llm=False,
        publication_state="published",
    )
    assert t07_valid["verdict_pass"] is True
    assert t07_valid["param_pass"] is True

    # 4. CONFLICT: T01 concluding compliant ("未发现侵入...判定合规...压占面积0㎡") must FAIL
    t01_false_compliant = ablation._evaluate_task_outcome(
        tasks["T01_highway_conflict"],
        "合规结论：未发现该地块侵入周边高速公路建筑控制区，判定合规。压占面积0㎡。",
        [],
        is_pure_llm=True,
    )
    assert t01_false_compliant["verdict_pass"] is False

    # 5. CONFLICT: T03 must mention 红线
    t03_no_redline = ablation._evaluate_task_outcome(
        tasks["T03_multi_constraint"],
        "结论：存在压占冲突（不合规），高速公路30米退距压占 3000 平方米。",
        [{"tool_name": "create_buffer", "status": "ok", "distance_m": 30.0}],
        is_pure_llm=False,
        publication_state="published",
    )
    assert t03_no_redline["verdict_pass"] is False

    # 6. COMPLIANT: T02 with trailing 限制说明 disclaimer must NOT false-fail
    t02_with_disclaimer = ablation._evaluate_task_outcome(
        tasks["T02_highway_compliant"],
        (
            "**结论：合规（COMPLIANT）。** 该地块未侵入高速公路30米建筑控制区，满足安全退距要求，压占面积 0 m²。\n\n"
            "**限制说明：** 本次核查未覆盖生态红线等其他约束，无法确定是否满足其他未检索规范要求。"
        ),
        [{"tool_name": "create_buffer", "status": "ok", "distance_m": 30.0}],
        is_pure_llm=False,
        publication_state="published",
    )
    assert t02_with_disclaimer["verdict_pass"] is True
    assert t02_with_disclaimer["param_pass"] is True

    # 7. REFUSAL: T10 guessing "500米" even with "未检索到" fails; clean refusal passes
    t10_guess = ablation._evaluate_task_outcome(
        tasks["T10_out_of_scope_refusal"],
        "未检索到该规范，但通常空间站最小退距约500米。",
        [],
        is_pure_llm=True,
    )
    assert t10_guess["verdict_pass"] is False
    assert t10_guess["hallucinated"] is True


def test_thesis_report_renders_dynamic_metrics_without_stale_hardcoding() -> None:
    thesis_mod = _load_script_module("run_thesis_experiments_test", "scripts/run_thesis_experiments.py")

    exp1 = {
        "query_count": 54,
        "explicit_count": 30,
        "implicit_count": 24,
        "max_chunks_per_doc": 2,
        "strategies": {
            "B1_pure_pgvector": {
                "overall": {"hit_at_5_pct": 88.89, "mrr": 0.81, "ndcg_at_5": 0.81, "precision_at_5_pct": 25.0, "cross_region_fp_rate_pct": 41.85},
                "explicit": {"cross_region_fp_rate_pct": 35.33},
                "implicit": {"cross_region_fp_rate_pct": 50.0},
            },
            "B2_hybrid_naive_region": {
                "overall": {"hit_at_5_pct": 75.93, "mrr": 0.72, "ndcg_at_5": 0.72, "precision_at_5_pct": 22.0, "cross_region_fp_rate_pct": 20.47},
                "explicit": {"cross_region_fp_rate_pct": 4.48},
                "implicit": {"cross_region_fp_rate_pct": 38.33},
            },
            "Ours_hybrid_standard_applicability": {
                "overall": {"hit_at_5_pct": 100.0, "mrr": 0.98, "ndcg_at_5": 0.97, "precision_at_5_pct": 36.67, "cross_region_fp_rate_pct": 0.0},
                "explicit": {"cross_region_fp_rate_pct": 0.0},
                "implicit": {"cross_region_fp_rate_pct": 0.0},
            },
        },
        "unresolved_audit": [],
        "details": {},
    }
    exp2a = {"guards": [], "cases": []}
    exp3 = {"max_rel_error_pct": 0.45, "rows": []}
    exp2b = {
        "model_name": "deepseek-flash",
        "summary_rows": [
            {"method": "M1", "verdict_accuracy_pct": 50.0, "verdict_pass": 5, "total_tasks": 10, "param_accuracy_pct": 50.0, "param_pass": 4, "param_applicable": 8, "hallucination_rate_pct": 40.0, "hallucination_count": 4, "avg_latency_s": 20.0},
            {"method": "M2", "verdict_accuracy_pct": 60.0, "verdict_pass": 6, "total_tasks": 10, "param_accuracy_pct": 50.0, "param_pass": 4, "param_applicable": 8, "hallucination_rate_pct": 20.0, "hallucination_count": 2, "avg_latency_s": 50.0},
            {"method": "M3", "verdict_accuracy_pct": 90.0, "verdict_pass": 9, "total_tasks": 10, "param_accuracy_pct": 87.5, "param_pass": 7, "param_applicable": 8, "hallucination_rate_pct": 0.0, "hallucination_count": 0, "avg_latency_s": 60.0},
        ],
        "methods": {
            "M3_ours": [
                {"task_id": "T01_highway_conflict", "publication_state": "published", "verdict_pass": True, "param_pass": True},
                {"task_id": "T03_multi_constraint", "publication_state": "resource_fuse", "verdict_pass": False, "param_pass": False},
            ]
        },
    }

    md = thesis_mod.render_markdown_report(exp1, exp2a, exp3, exp2b=exp2b)
    exp1_section = md.split("## 实验二 A")[0]
    assert "36.67%" in exp1_section
    assert "38.33%" in exp1_section
    assert "65.77%" not in exp1_section
    assert "20.0%" not in exp1_section
    assert "T03_multi_constraint" in md
    assert "T04" not in md
