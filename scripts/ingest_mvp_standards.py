"""Idempotently ingest MVP 1.0 public standards (Markdown) into PostgreSQL `policy_chunks`
with live embeddings via `llm_config.get_embeddings` (Ollama) and register their spatial
applicability facts in `standard_applicability`.
"""

from __future__ import annotations

import asyncio
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import text

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str((REPO_ROOT / "Backend").resolve()))

from app.core.database import db_manager  # noqa: E402
from app.core.llm_config import llm_config  # noqa: E402
from app.services.rag.contracts import StandardScopeConstraint  # noqa: E402
from app.services.standard_applicability import (  # noqa: E402
    StandardApplicabilityFact,
    StandardApplicabilityService,
)


@dataclass(frozen=True)
class MvpStandardSpec:
    path: Path
    standard_code: str
    chinese_name: str
    document_name: str
    category: str
    keyword: str
    release_unit: str
    application_scope: str
    scope_type: str
    scope_adcode: str | None


MVP_STANDARDS: tuple[MvpStandardSpec, ...] = (
    MvpStandardSpec(
        path=REPO_ROOT / "data" / "standards_mvp" / "national" / "公路安全保护条例_国务院令第593号.md",
        standard_code="GWY-593",
        chinese_name="公路安全保护条例",
        document_name="公路安全保护条例（国务院令第593号）",
        category="选址合规",
        keyword="公路建筑控制区 退距 高速公路",
        release_unit="中华人民共和国国务院",
        application_scope="中华人民共和国全国（含四川省成都市双流区）",
        scope_type="nationwide",
        scope_adcode=None,
    ),
    MvpStandardSpec(
        path=REPO_ROOT / "data" / "standards_mvp" / "national" / "铁路安全管理条例_国务院令第639号.md",
        standard_code="GWY-639",
        chinese_name="铁路安全管理条例",
        document_name="铁路安全管理条例（国务院令第639号）",
        category="选址合规",
        keyword="铁路线路安全保护区 高速铁路 退距",
        release_unit="中华人民共和国国务院",
        application_scope="中华人民共和国全国（含四川省成都市双流区）",
        scope_type="nationwide",
        scope_adcode=None,
    ),
    MvpStandardSpec(
        path=REPO_ROOT / "data" / "standards_mvp" / "sichuan_chengdu" / "成都市河道管理条例实施办法.md",
        standard_code="DB5101-RIVER-2016",
        chinese_name="成都市《中华人民共和国河道管理条例》实施办法",
        document_name="成都市《中华人民共和国河道管理条例》实施办法",
        category="选址合规",
        keyword="成都市 双流区 河道管理范围 护堤地 安全保护区",
        release_unit="成都市人民政府",
        application_scope="四川省成都市（覆盖双流区510116等区市县）",
        scope_type="admin_region",
        scope_adcode="510100",
    ),
    MvpStandardSpec(
        path=REPO_ROOT / "data" / "standards_mvp" / "national" / "关于加强生态保护红线管理的通知_自然资发2022_142号.md",
        standard_code="ZRB-2022-142",
        chinese_name="关于加强生态保护红线管理的通知（试行）",
        document_name="自然资源部 生态环境部 国家林业和草原局关于加强生态保护红线管理的通知（试行）（自然资发〔2022〕142号）",
        category="选址合规",
        keyword="生态保护红线 生态红线 刚性禁建 一票否决 有限人为活动 国家重大项目 不可避让 自然资发2022 142号 ZRB-2022-142",
        release_unit="自然资源部 生态环境部 国家林业和草原局",
        application_scope="中华人民共和国全国（含四川省成都市双流区、绵阳市、浙江省、甘肃省等全国各省市区）",
        scope_type="nationwide",
        scope_adcode=None,
    ),
    MvpStandardSpec(
        path=REPO_ROOT / "data" / "standards_mvp" / "zhejiang" / "浙江省水利工程安全管理条例_河道堤防划界.md",
        standard_code="DB33-WATER-2020",
        chinese_name="浙江省水利工程安全管理条例（含浙江省河道管理条例划界条款）",
        document_name="浙江省水利工程安全管理条例（2020年修正，含浙江省河道管理条例划界条款）",
        category="选址合规",
        keyword="浙江省 河道 堤防 护堤地 管理范围 保护范围 划界 一级堤防 二三级堤防 四五级堤防 无堤防 DB33-WATER-2020",
        release_unit="浙江省人民代表大会常务委员会",
        application_scope="浙江省全省（adcode 330000，覆盖杭州市、宁波市等设区市及县市区）",
        scope_type="admin_region",
        scope_adcode="330000",
    ),
)


def split_markdown_sections(md_text: str, doc_title: str) -> list[tuple[str, str]]:
    """Split markdown into clean (header_path, content) chunks by ## / ### headings."""
    chunks: list[tuple[str, str]] = []
    h2 = ""
    h3 = ""
    buf: list[str] = []

    def flush() -> None:
        body = "\n".join(buf).strip()
        non_heading = "\n".join(
            ln for ln in buf if ln.strip() and not re.match(r"^#{1,6}\s+", ln.strip())
        ).strip()
        if len(body) >= 20 and len(non_heading) >= 20:
            path_parts = [p for p in (doc_title, h2, h3) if p]
            chunks.append((" > ".join(path_parts), body))

    for line in md_text.splitlines():
        m2 = re.match(r"^##\s+(.+)$", line)
        m3 = re.match(r"^###\s+(.+)$", line)
        if m2:
            flush()
            buf = [line]
            h2 = m2.group(1).strip()
            h3 = ""
        elif m3:
            flush()
            buf = [line]
            h3 = m3.group(1).strip()
        else:
            buf.append(line)
    flush()
    return chunks


def vector_literal(vec: list[float]) -> str:
    return "[" + ",".join(f"{x:.7f}" for x in vec) + "]"


async def run() -> None:
    await db_manager._init_postgres()
    try:
        applicability_svc = StandardApplicabilityService()
        facts: list[StandardApplicabilityFact] = []
        total_inserted = 0

        # Clean up any legacy MVP standard codes before idempotent re-insert
        async with db_manager.get_postgres_session() as session:
            await session.execute(
                text(
                    "DELETE FROM policy_chunks WHERE standard_code IN ('国务院令第593号', '国务院令第639号', 'CD-RIVER-2016')"
                )
            )
            await session.execute(
                text(
                    "DELETE FROM standard_applicability WHERE raw_standard_code IN ('国务院令第593号', '国务院令第639号', 'CD-RIVER-2016')"
                )
            )
            await session.commit()

        for spec in MVP_STANDARDS:
            md_text = spec.path.read_text(encoding="utf-8")
            sections = split_markdown_sections(md_text, spec.document_name)
            texts = [f"{header}\n{body}" for header, body in sections]
            embeddings = await llm_config.get_embeddings(texts)
            assert len(embeddings) == len(sections)

            async with db_manager.get_postgres_session() as session:
                await session.execute(
                    text("DELETE FROM policy_chunks WHERE standard_code = :code"),
                    {"code": spec.standard_code},
                )
                for (header, body), emb in zip(sections, embeddings):
                    await session.execute(
                        text(
                            """
                            INSERT INTO policy_chunks (
                                standard_code, category, keyword, chinese_name,
                                standard_status, release_unit, application_scope,
                                document_name, header_path, content, embedding
                            ) VALUES (
                                :standard_code, :category, :keyword, :chinese_name,
                                '现行', :release_unit, :application_scope,
                                :document_name, :header_path, :content,
                                CAST(:embedding AS vector)
                            )
                            """
                        ),
                        {
                            "standard_code": spec.standard_code,
                            "category": spec.category,
                            "keyword": spec.keyword,
                            "chinese_name": spec.chinese_name,
                            "release_unit": spec.release_unit,
                            "application_scope": spec.application_scope,
                            "document_name": spec.document_name,
                            "header_path": header,
                            "content": body,
                            "embedding": vector_literal(emb),
                        },
                    )
                    total_inserted += 1
                await session.commit()

            facts.append(
                StandardApplicabilityFact(
                    standard_key=applicability_svc.standard_key(spec.standard_code),
                    raw_standard_code=spec.standard_code,
                    scope_type=spec.scope_type,
                    scope_adcode=spec.scope_adcode,
                    scope_text=spec.application_scope,
                    basis_type="jurisdiction_default",
                    basis_chunk_id=None,
                    verification_status="verified",
                )
            )
            print(f"[INGEST] {spec.document_name}: {len(sections)} chunks embedded & saved")

        upserted = await applicability_svc.apply_bootstrap(facts)
        print(f"[APPLICABILITY] Upserted {upserted} applicability facts (total chunks={total_inserted})")

        # Verify three-tier spatial containment (510000 -> 510100 -> 510116)
        # and intra-province cross-city isolation (510700 Mianyang) + cross-province isolation (330000 Zhejiang, 620000 Gansu)
        scope_chengdu = StandardScopeConstraint(adcode="510100", region_name="成都市")
        scope_shuangliu = StandardScopeConstraint(adcode="510116", region_name="成都市双流区")
        scope_mianyang = StandardScopeConstraint(adcode="510700", region_name="绵阳市")
        scope_zhejiang = StandardScopeConstraint(adcode="330000", region_name="浙江省")
        scope_gansu = StandardScopeConstraint(adcode="620000", region_name="甘肃省")

        cat_hw_sl = await applicability_svc.list_applicable_standards(scope=scope_shuangliu, query="公路")
        print("[VERIFY_CATALOGUE_SHUANGLIU_HIGHWAY]:", [(i.get("standard_code"), i.get("title") or i.get("document_name")) for i in cat_hw_sl.get("items", [])])
        cat_rv_sl = await applicability_svc.list_applicable_standards(scope=scope_shuangliu, query="河道")
        print("[VERIFY_CATALOGUE_SHUANGLIU_RIVER]:", [(i.get("standard_code"), i.get("title") or i.get("document_name")) for i in cat_rv_sl.get("items", [])])
        cat_eco_sl = await applicability_svc.list_applicable_standards(scope=scope_shuangliu, query="生态保护红线")
        print("[VERIFY_CATALOGUE_SHUANGLIU_ECO]:", [(i.get("standard_code"), i.get("title") or i.get("document_name")) for i in cat_eco_sl.get("items", [])])
        cat_rv_cd = await applicability_svc.list_applicable_standards(scope=scope_chengdu, query="河道")
        print("[VERIFY_CATALOGUE_CHENGDU_RIVER]:", [(i.get("standard_code"), i.get("title") or i.get("document_name")) for i in cat_rv_cd.get("items", [])])
        cat_hw_my = await applicability_svc.list_applicable_standards(scope=scope_mianyang, query="公路")
        print("[VERIFY_CATALOGUE_MIANYANG_HIGHWAY]:", [(i.get("standard_code"), i.get("title") or i.get("document_name")) for i in cat_hw_my.get("items", [])])
        cat_rv_my = await applicability_svc.list_applicable_standards(scope=scope_mianyang, query="河道")
        print("[VERIFY_CATALOGUE_MIANYANG_RIVER]:", [(i.get("standard_code"), i.get("title") or i.get("document_name")) for i in cat_rv_my.get("items", [])])
        cat_rv_zj = await applicability_svc.list_applicable_standards(scope=scope_zhejiang, query="河道")
        print("[VERIFY_CATALOGUE_ZHEJIANG_RIVER]:", [(i.get("standard_code"), i.get("title") or i.get("document_name")) for i in cat_rv_zj.get("items", [])])
        cat_eco_zj = await applicability_svc.list_applicable_standards(scope=scope_zhejiang, query="生态保护红线")
        print("[VERIFY_CATALOGUE_ZHEJIANG_ECO]:", [(i.get("standard_code"), i.get("title") or i.get("document_name")) for i in cat_eco_zj.get("items", [])])
        cat_rv_gs = await applicability_svc.list_applicable_standards(scope=scope_gansu, query="河道")
        print("[VERIFY_CATALOGUE_GANSU_RIVER]:", [(i.get("standard_code"), i.get("title") or i.get("document_name")) for i in cat_rv_gs.get("items", [])])

        assert any(i["standard_code"] == "GWY-593" for i in cat_hw_sl.get("items", [])), "Expected GWY-593 in Shuangliu (510116) catalogue"
        assert any(i["standard_code"] == "DB5101-RIVER-2016" for i in cat_rv_sl.get("items", [])), "Expected Chengdu river regulation (510100) to cover Shuangliu (510116)"
        assert any(i["standard_code"] == "ZRB-2022-142" for i in cat_eco_sl.get("items", [])), "Expected ZRB-2022-142 in Shuangliu (510116) catalogue"
        assert any(i["standard_code"] == "DB5101-RIVER-2016" for i in cat_rv_cd.get("items", [])), "Expected Chengdu river regulation in Chengdu (510100) catalogue"
        assert any(i["standard_code"] == "GWY-593" for i in cat_hw_my.get("items", [])), "Expected GWY-593 in Mianyang (510700) catalogue"
        assert any(i["standard_code"] == "DB33-WATER-2020" for i in cat_rv_zj.get("items", [])), "Expected Zhejiang river regulation (330000) in Zhejiang catalogue"
        assert any(i["standard_code"] == "ZRB-2022-142" for i in cat_eco_zj.get("items", [])), "Expected ZRB-2022-142 in Zhejiang (330000) catalogue"
        assert all(i["standard_code"] != "DB5101-RIVER-2016" for i in cat_rv_my.get("items", [])), "Chengdu river regulation (510100) must NOT leak to Mianyang (510700)"
        assert all(i["standard_code"] != "DB5101-RIVER-2016" for i in cat_rv_gs.get("items", [])), "Chengdu river regulation must NOT leak to Gansu (620000)"
        assert all(i["standard_code"] != "DB5101-RIVER-2016" for i in cat_rv_zj.get("items", [])), "Chengdu river regulation must NOT leak to Zhejiang (330000)"
        assert all(i["standard_code"] != "DB33-WATER-2020" for i in cat_rv_sl.get("items", [])), "Zhejiang river regulation must NOT leak to Shuangliu (510116)"
        assert all(i["standard_code"] != "DB33-WATER-2020" for i in cat_rv_gs.get("items", [])), "Zhejiang river regulation must NOT leak to Gansu (620000)"

        # Verify live vector top-3 retrieval
        q_emb = (await llm_config.get_embeddings(["成都市双流区高速公路建筑控制区安全退距是多少米"]))[0]
        async with db_manager.get_postgres_session() as session:
            hits = (
                await session.execute(
                    text(
                        """
                        SELECT standard_code, document_name, header_path,
                               1 - (embedding <=> CAST(:q AS vector)) AS sim
                        FROM policy_chunks
                        WHERE embedding IS NOT NULL
                        ORDER BY embedding <=> CAST(:q AS vector)
                        LIMIT 3
                        """
                    ),
                    {"q": vector_literal(q_emb)},
                )
            ).fetchall()
        print("[VERIFY_VECTOR_TOP3]:", [(r[0], r[1], round(float(r[3]), 4)) for r in hits])
        assert any(r[0] == "GWY-593" for r in hits), "Expected Highway Safety Protection Regulation in top-3"
        print("[LIVE_MVP_STANDARDS_INGEST_PASS]")
    finally:
        await db_manager.close()


if __name__ == "__main__":
    asyncio.run(run())
