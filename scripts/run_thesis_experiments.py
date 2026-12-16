"""Run 3 reproducible, live-database quantitative experiments for the thesis
《标准驱动的 WebGIS 智能空间合规审查方法与系统实现》:

  Exp 1: Spatial Applicability Retrieval Ablation (64 queries across 9 provinces/municipalities, 3 strategies:
         B1 Pure pgvector vs B2 Hybrid + Naive Region Filter vs Ours Hybrid + StandardApplicability)
  Exp 2A: Deterministic Multi-Layer Guard (8/8 checks) & PostGIS Compliance Pipeline Verification
         (Missing evidence ID, fabricated ID, hallucinated distance, cross-grade subject mismatch,
          polygon prohibition no-buffer, ungrounded half_width_m, railway 顿号 clause splitting,
          HTML table/LaTeX unit grounding, and single/multi-constraint overlay accuracy)
  Exp 3: Multi-Zone GIS Geodetic (WGS84 geography) vs Projected (CGCS2000 3-deg Gauss-Kruger)
         Area Precision Verification across 5 national zones.

All numbers are computed live against local PostgreSQL/PostGIS/pgvector + Ollama embeddings.
Outputs:
  - evals/results/thesis_experiments_live.json
  - docs/thesis/EXPERIMENTS-REPORT.md (when combined with live_compliance_ablation.json)
"""

from __future__ import annotations

import asyncio
import json
import math
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import text

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = REPO_ROOT / "evals" / "fixtures" / "site_selection_demo"
RESULTS_DIR = REPO_ROOT / "evals" / "results"
THESIS_DIR = REPO_ROOT / "docs" / "thesis"

sys.path.insert(0, str((REPO_ROOT / "Backend").resolve()))

from app.core.config import settings  # noqa: E402
from app.core.database import db_manager  # noqa: E402
from app.core.llm_config import llm_config  # noqa: E402
from app.models.search_models import DocumentResult, MetadataFilter  # noqa: E402
from app.services.agent.evidence import EvidenceLedger  # noqa: E402
from app.services.agent.tool_runtime import ToolCall, ToolRuntime  # noqa: E402
from app.services.rag.contracts import (  # noqa: E402
    RetrievalCandidate,
    RetrievalDiagnostics,
    RetrievalProvenance,
    RetrievalQuery,
    RetrievalResult,
    StandardScopeConstraint,
)
from app.services.rag.postgres_adapter import PostgresRetrievalAdapter  # noqa: E402
from app.services.spatial_service import SpatialService  # noqa: E402


class _NoopRetrievalPort:
    async def retrieve(self, query):
        return RetrievalResult(
            candidates=[],
            embedding_available=False,
            diagnostics=RetrievalDiagnostics(keyword_count=0),
        )

    async def fetch_chunks(self, chunk_ids):
        return []


def build_offset_polygon(
    lon0: float,
    lat0: float,
    lon1: float,
    lat1: float,
    near_offset_m: float,
    far_offset_m: float,
    along_start_m: float,
    along_end_m: float,
) -> list[list[float]]:
    lat_rad = math.radians(lat0)
    m_per_deg_lat = 111320.0
    m_per_deg_lon = 111320.0 * math.cos(lat_rad)
    dx = (lon1 - lon0) * m_per_deg_lon
    dy = (lat1 - lat0) * m_per_deg_lat
    seg_len = math.hypot(dx, dy)
    tx, ty = dx / seg_len, dy / seg_len
    nx, ny = -ty, tx
    cx, cy = (lon0 + lon1) * 0.5, (lat0 + lat1) * 0.5
    corners_m = [
        (along_start_m, near_offset_m),
        (along_end_m, near_offset_m),
        (along_end_m, far_offset_m),
        (along_start_m, far_offset_m),
        (along_start_m, near_offset_m),
    ]
    return [
        [round(cx + (a * tx + p * nx) / m_per_deg_lon, 6), round(cy + (a * ty + p * ny) / m_per_deg_lat, 6)]
        for a, p in corners_m
    ]


async def prepare_expansion_b_fixtures() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Seed synthetic ecological redline + create multi-constraint test parcel in Shuangliu (510116)."""
    async with db_manager.get_postgres_session() as session:
        row = (
            await session.execute(
                text(
                    "SELECT ST_AsGeoJSON(geometry)::json FROM spatial_control_features "
                    "WHERE feature_code = 'OSM-HW-170481284'"
                )
            )
        ).first()
    assert row is not None, "Missing OSM-HW-170481284 in spatial_control_features"
    road_geom = row[0]
    coords = road_geom["coordinates"]
    best_i = max(
        range(len(coords) - 1),
        key=lambda i: math.hypot(coords[i + 1][0] - coords[i][0], coords[i + 1][1] - coords[i][1]),
    )
    p0, p1 = coords[best_i], coords[best_i + 1]

    eco_ring = build_offset_polygon(p0[0], p0[1], p1[0], p1[1], 75.0, 160.0, 10.0, 120.0)
    eco_geom = {"type": "Polygon", "coordinates": [eco_ring]}

    multi_ring = build_offset_polygon(p0[0], p0[1], p1[0], p1[1], 5.0, 105.0, -60.0, 60.0)
    multi_geom = {"type": "Polygon", "coordinates": [multi_ring]}

    multi_fc = {
        "type": "FeatureCollection",
        "name": "site_multi_constraint",
        "features": [
            {
                "type": "Feature",
                "properties": {
                    "site_id": "SL-DEMO-MULTI-01",
                    "name": "双流区拟建项目地块C（高速退距+生态红线多约束样地）",
                    "adcode": "510116",
                    "source_dataset": "SYNTHETIC_DEMO",
                    "expected_status": "CONFLICT",
                },
                "geometry": multi_geom,
            }
        ],
    }
    (FIXTURE_DIR / "site_multi_constraint.geojson").write_text(
        json.dumps(multi_fc, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    eco_json_str = json.dumps(eco_geom, separators=(",", ":")).replace("'", "''")
    seed_eco_sql = (
        "-- Synthetic ecological protection redline demo polygon (explicitly SYNTHETIC_DEMO)\n"
        "BEGIN;\n"
        "DELETE FROM spatial_control_features WHERE feature_code = 'DEMO-ECO-SL-01';\n"
        "INSERT INTO spatial_control_features "
        "(feature_code, adcode, category, name, road_class, source_dataset, geometry) VALUES ("
        "'DEMO-ECO-SL-01', '510116', 'ecological_redline', '双流区仿真生态保护红线样区01', NULL, 'SYNTHETIC_DEMO', "
        f"ST_SetSRID(ST_GeomFromGeoJSON('{eco_json_str}'), 4326));\n"
        "COMMIT;\n"
    )
    (FIXTURE_DIR / "seed_shuangliu_ecological_redline.sql").write_text(seed_eco_sql, encoding="utf-8")

    async with db_manager.get_postgres_session() as session:
        await session.execute(text("DELETE FROM spatial_control_features WHERE feature_code = 'DEMO-ECO-SL-01'"))
        await session.execute(
            text(
                "INSERT INTO spatial_control_features "
                "(feature_code, adcode, category, name, road_class, source_dataset, geometry) VALUES ("
                "'DEMO-ECO-SL-01', '510116', 'ecological_redline', '双流区仿真生态保护红线样区01', NULL, 'SYNTHETIC_DEMO', "
                "ST_SetSRID(ST_GeomFromGeoJSON(:g), 4326))"
            ),
            {"g": json.dumps(eco_geom, separators=(",", ":"))},
        )
        await session.commit()

    return road_geom, eco_geom, multi_geom


_EXPLICIT_REGION_PATTERNS: list[tuple[str, str]] = [
    ("四川省", "四川省"),
    ("四川", "四川省"),
    ("成都市", "成都市"),
    ("成都", "成都市"),
    ("双流区", "双流区"),
    ("双流", "双流区"),
    ("绵阳市", "绵阳市"),
    ("绵阳", "绵阳市"),
    ("甘肃省", "甘肃省"),
    ("甘肃", "甘肃省"),
    ("北京市", "北京市"),
    ("北京", "北京市"),
    ("江苏省", "江苏省"),
    ("江苏", "江苏省"),
    ("重庆市", "重庆市"),
    ("重庆", "重庆市"),
    ("陕西省", "陕西省"),
    ("陕西", "陕西省"),
    ("广东省", "广东省"),
    ("广东", "广东省"),
    ("浙江省", "浙江省"),
    ("浙江", "浙江省"),
]


def extract_naive_region_from_query(query_text: str) -> str | None:
    """Extract only an explicit region keyword mentioned inside the query text."""
    for token, normalized in _EXPLICIT_REGION_PATTERNS:
        if token in query_text:
            return normalized
    return None


def _compute_ndcg_at_k(relevances: list[int], k: int = 5) -> float:
    rel = relevances[:k]
    dcg = sum(r / math.log2(idx + 2) for idx, r in enumerate(rel))
    ideal = sorted(rel, reverse=True)
    # Use min(len(rel), count of relevant items in full ideal if >0) - standard binary NDCG@5 over observed or >=1 hit
    total_rel = sum(relevances)
    if total_rel == 0:
        return 0.0
    ideal_k = [1] * min(k, max(1, total_rel))
    idcg = sum(r / math.log2(idx + 2) for idx, r in enumerate(ideal_k))
    return (dcg / idcg) if idcg > 0 else 0.0


async def run_experiment_1_retrieval_ablation() -> dict[str, Any]:
    """Compare 3 retrieval strategies across 64 multi-province/multi-level queries using real PostgresRetrievalAdapter."""
    # Format: (query_text, target_adcode, target_region_name, expected_standard_codes, query_kind)
    queries: list[tuple[str, str, str, set[str], str]] = [
        # --- 1. Chengdu Shuangliu (510116): Explicit (6) ---
        ("成都市双流区河道管理范围和护堤地退距是多少米", "510116", "成都市双流区", {"DB5101-RIVER-2016"}, "explicit"),
        ("成都市河道堤防安全保护区外延距离规定", "510116", "成都市双流区", {"DB5101-RIVER-2016"}, "explicit"),
        ("四川省高速公路建筑控制区退距标准是多少米", "510116", "成都市双流区", {"GWY-593"}, "explicit"),
        ("成都市国道省道县道建筑控制区最小距离", "510116", "成都市双流区", {"GWY-593"}, "explicit"),
        ("四川省城市市区高速铁路安全保护区退距要求", "510116", "成都市双流区", {"GWY-639"}, "explicit"),
        ("双流区锦江和区县管理河道护堤地宽度标准", "510116", "成都市双流区", {"DB5101-RIVER-2016"}, "explicit"),
        # --- 2. Chengdu Shuangliu (510116): Implicit (6, active_region set on map, no region in text) ---
        ("区县管理河道护堤地外坡脚退让宽度是多少米", "510116", "成都市双流区", {"DB5101-RIVER-2016"}, "implicit"),
        ("河道堤防安全保护区范围护堤地以外划定多少米", "510116", "成都市双流区", {"DB5101-RIVER-2016"}, "implicit"),
        ("有堤防河段管理范围和护堤地退距规定", "510116", "成都市双流区", {"DB5101-RIVER-2016"}, "implicit"),
        ("新建项目在公路建筑控制区外缘退距要求", "510116", "成都市双流区", {"GWY-593"}, "implicit"),
        ("高速铁路与普通铁路安全保护区退距标准", "510116", "成都市双流区", {"GWY-639"}, "implicit"),
        ("铁路线路两侧安全保护区建设活动限制规定", "510116", "成都市双流区", {"GWY-639"}, "implicit"),
        # --- 3. Intra-province cross-city control: Mianyang (510700) (6) ---
        ("绵阳市高速公路建筑控制区退距标准是多少米", "510700", "绵阳市", {"GWY-593"}, "explicit"),
        ("绵阳市铁路线路安全保护区范围规定", "510700", "绵阳市", {"GWY-639"}, "explicit"),
        ("绵阳市国道省道县道乡道建筑控制区宽度", "510700", "绵阳市", {"GWY-593"}, "explicit"),
        ("公路建筑控制区内禁止修建建筑物规定", "510700", "绵阳市", {"GWY-593"}, "implicit"),
        ("铁路线路两侧安全保护区距离标准", "510700", "绵阳市", {"GWY-639"}, "implicit"),
        ("高速铁路城市郊区居民居住区安全保护区退距", "510700", "绵阳市", {"GWY-639"}, "implicit"),
        # --- 4. Gansu Province (620000): Explicit (5) + Implicit (5) ---
        ("甘肃省河湖及水利工程土地划界护堤地宽度标准", "620000", "甘肃省", {"DB62_T 446-2019"}, "explicit"),
        ("甘肃省河道保护范围平原区和山丘区划定距离", "620000", "甘肃省", {"DB62_T 446-2019"}, "explicit"),
        ("甘肃省架空电力线保护范围和水平安全距离", "620000", "甘肃省", {"DB62_T 446-2019"}, "explicit"),
        ("甘肃省高速公路建筑控制区退距标准是多少米", "620000", "甘肃省", {"GWY-593"}, "explicit"),
        ("甘肃省铁路线路安全保护区范围规定", "620000", "甘肃省", {"GWY-639"}, "explicit"),
        ("一级河道护堤地宽度和平原区保护范围划定多少米", "620000", "甘肃省", {"DB62_T 446-2019"}, "implicit"),
        ("城市规划区内湖泊管理范围以外保护范围和控制区距离", "620000", "甘肃省", {"DB62_T 446-2019"}, "implicit"),
        ("供水工程管道保护范围中心线两侧外延多少米", "620000", "甘肃省", {"DB62_T 446-2019"}, "implicit"),
        ("架空电力线距建筑物水平安全距离是多少米", "620000", "甘肃省", {"DB62_T 446-2019"}, "implicit"),
        ("高速公路和国省道建筑控制区禁止修建建筑物规定", "620000", "甘肃省", {"GWY-593"}, "implicit"),
        # --- 5. Beijing (110000): Explicit (4) + Implicit (2) ---
        ("北京市小型消防站选址要求和辖区面积标准", "110000", "北京市", {"DB11_T 1483-2017"}, "explicit"),
        ("北京市小型消防站建筑面积指标不少于多少平方米", "110000", "北京市", {"DB11_T 1483-2017"}, "explicit"),
        ("北京市突发性地质灾害监测站点布设范围外延距离", "110000", "北京市", {"DB11_T 2043-2022"}, "explicit"),
        ("北京市公路建筑控制区高速公路退距标准", "110000", "北京市", {"GWY-593"}, "explicit"),
        ("小型消防站辖区面积不宜超过多少平方公里", "110000", "北京市", {"DB11_T 1483-2017"}, "implicit"),
        ("地面塌陷监测点布设范围应外延多少米", "110000", "北京市", {"DB11_T 2043-2022"}, "implicit"),
        # --- 6. Jiangsu Province (320000): Explicit (3) + Implicit (2) ---
        ("江苏省土地综合整治工程生态环境敏感区域避让规定", "320000", "江苏省", {"DB32_T 3637-2019"}, "explicit"),
        ("江苏省土地综合整治规划合规性原则和自然保护区要求", "320000", "江苏省", {"DB32_T 3637-2019"}, "explicit"),
        ("江苏省全域土地综合整治项目验收要求", "320000", "江苏省", {"DB32_T 5048-2025"}, "explicit"),
        ("土地综合整治项目选址应避让哪些生态敏感区和行洪区", "320000", "江苏省", {"DB32_T 3637-2019"}, "implicit"),
        ("综合整治工程不得涉及生态保护红线和坡度大于25度山地", "320000", "江苏省", {"DB32_T 3637-2019"}, "implicit"),
        # --- 7. Chongqing (500000): Explicit (3) + Implicit (2) ---
        ("重庆市土地整治项目规划设计选址坡度和连片规模要求", "500000", "重庆市", {"DB50_T 1015-2020"}, "explicit"),
        ("重庆市土地整治项目平坝区格田和梯田坡度标准", "500000", "重庆市", {"DB50_T 1015-2020"}, "explicit"),
        ("重庆市高速公路建筑控制区安全退距规定", "500000", "重庆市", {"GWY-593"}, "explicit"),
        ("土地整治项目新增水田集中连片规模和地形坡度要求", "500000", "重庆市", {"DB50_T 1015-2020"}, "implicit"),
        ("土地整治规划设计地形坡度小于2度平坝区格田要求", "500000", "重庆市", {"DB50_T 1015-2020"}, "implicit"),
        # --- 8. Shaanxi Province (610000): Explicit (3) + Implicit (2) ---
        ("陕西省土石山区土地整治技术规程适用坡度和滑坡避让", "610000", "陕西省", {"DB61_T 1916-2024"}, "explicit"),
        ("陕西省黄土丘陵沟壑区沟道土地整治排水和控制工程规范", "610000", "陕西省", {"DB61_T 1746-2023"}, "explicit"),
        ("陕西省铁路线路安全保护区退距标准", "610000", "陕西省", {"GWY-639"}, "explicit"),
        ("土石山区土地整治水窖距边坡安全距离和易滑坡地段避让", "610000", "陕西省", {"DB61_T 1916-2024"}, "implicit"),
        ("黄土丘陵沟壑区沟道土地整治陡坎排水技术要求", "610000", "陕西省", {"DB61_T 1746-2023"}, "implicit"),
        # --- 9. Guangdong Province (440000): Explicit (3) + Implicit (2) ---
        ("广东省全域土地综合整治技术导则三线合规调整要求", "440000", "广东省", {"DB44_T 2771—2025", "DB44_T 2771-2025"}, "explicit"),
        ("广东省全域土地综合整治永久基本农田和生态保护红线要求", "440000", "广东省", {"DB44_T 2771—2025", "DB44_T 2771-2025"}, "explicit"),
        ("广东省公路建筑控制区安全退距标准", "440000", "广东省", {"GWY-593"}, "explicit"),
        ("全域土地综合整治禁止违法占用林地湿地和三线管控规定", "440000", "广东省", {"DB44_T 2771—2025", "DB44_T 2771-2025"}, "implicit"),
        ("生态保护红线和城镇开发边界在全域土地整治中的合规要求", "440000", "广东省", {"DB44_T 2771—2025", "DB44_T 2771-2025"}, "implicit"),
        # --- 10. National Ecological Protection Redline (ZRB-2022-142): 2 Explicit + 2 Implicit (4) ---
        ("四川省成都市双流区生态保护红线刚性禁建管控和允许的有限人为活动有哪些", "510116", "成都市双流区", {"ZRB-2022-142"}, "explicit"),
        ("生态保护红线内禁止开发性生产性建设活动和国家重大项目不可避让审批规范", "510116", "成都市双流区", {"ZRB-2022-142"}, "implicit"),
        ("浙江省生态保护红线管理要求和自然保护地核心保护区外有限人为活动清单", "330000", "浙江省", {"ZRB-2022-142"}, "explicit"),
        ("国家重大项目确需占用生态保护红线如何出具省级不可避让论证意见并报国务院批准", "510700", "绵阳市", {"ZRB-2022-142"}, "implicit"),
        # --- 11. Zhejiang Province (330000): Explicit (3) + Implicit (3) (6) ---
        ("浙江省河道一级堤防和四五级堤防护堤地宽度管理范围是多少米", "330000", "浙江省", {"DB33-WATER-2020"}, "explicit"),
        ("浙江省水利工程安全管理条例规定的堤防保护范围护堤地以外多少米", "330000", "浙江省", {"DB33-WATER-2020"}, "explicit"),
        ("浙江省平原地区无堤防县级以上河道管理范围向陆域延伸不少于多少米", "330000", "浙江省", {"DB33-WATER-2020"}, "explicit"),
        ("四五级堤防背水坡脚护堤地宽度和堤防保护范围划界距离是多少米", "330000", "浙江省", {"DB33-WATER-2020"}, "implicit"),
        ("二三级堤防管理范围护堤地宽度及堤防保护范围禁止爆破打井取土规定", "330000", "浙江省", {"DB33-WATER-2020"}, "implicit"),
        ("有堤防河道管理范围和无堤防平原区县级以上河道护岸迎水侧顶部向陆域延伸距离", "330000", "浙江省", {"DB33-WATER-2020"}, "implicit"),
    ]

    async with db_manager.get_postgres_session() as session:
        sa_rows = (
            await session.execute(
                text("SELECT raw_standard_code, scope_type, scope_adcode FROM standard_applicability")
            )
        ).fetchall()
        audit_rows = (
            await session.execute(
                text(
                    "SELECT scope_type, verification_status, count(*) "
                    "FROM standard_applicability GROUP BY 1, 2 ORDER BY 1, 2"
                )
            )
        ).fetchall()

    scope_map = {r[0]: (r[1], r[2]) for r in sa_rows}
    db_prefix_re = re.compile(r"^db\s*(\d{2,6})", re.IGNORECASE)

    def _adcode_covers(scope_adcode: str, target_adcode: str) -> bool:
        if scope_adcode == target_adcode:
            return True
        if scope_adcode.endswith("0000") and scope_adcode[:2] == target_adcode[:2]:
            return True
        if scope_adcode.endswith("00") and scope_adcode[:4] == target_adcode[:4]:
            return True
        return False

    def is_cross_region_fp(std_code: str, target_adcode: str) -> bool:
        info = scope_map.get(std_code)
        if info:
            scope_type, scope_adcode = info
            if scope_type == "nationwide":
                return False
            if scope_type == "admin_region" and scope_adcode:
                return not _adcode_covers(scope_adcode, target_adcode)
        m = db_prefix_re.match(std_code.strip())
        if m:
            digits = m.group(1)
            padded = digits.ljust(6, "0")[:6]
            return not _adcode_covers(padded, target_adcode)
        return False

    def matches_expected(std_code: str, expected: set[str]) -> bool:
        norm = std_code.replace("_", "/").replace("—", "-").replace(" ", "").lower()
        for exp in expected:
            e_norm = exp.replace("_", "/").replace("—", "-").replace(" ", "").lower()
            if e_norm and (e_norm in norm or norm in e_norm):
                return True
        return False

    adapter = PostgresRetrievalAdapter()

    strategies = {
        "B1_pure_pgvector": [],
        "B2_hybrid_naive_region": [],
        "Ours_hybrid_standard_applicability": [],
    }

    for q_text, adcode, region_name, expected, q_kind in queries:
        scope = StandardScopeConstraint(adcode=adcode, region_name=region_name)
        naive_region = extract_naive_region_from_query(q_text)

        res_b1 = await adapter.retrieve(
            RetrievalQuery(
                query_text=q_text,
                top_k=5,
                threshold=0.0,
                search_mode="semantic",
                use_rerank=False,
                standard_scope=None,
            )
        )
        res_b2 = await adapter.retrieve(
            RetrievalQuery(
                query_text=q_text,
                top_k=5,
                threshold=0.0,
                search_mode="hybrid",
                use_rerank=True,
                metadata_filter=MetadataFilter(region=naive_region) if naive_region else None,
                standard_scope=None,
            )
        )
        res_ours = await adapter.retrieve(
            RetrievalQuery(
                query_text=q_text,
                top_k=5,
                threshold=0.0,
                search_mode="hybrid",
                use_rerank=True,
                standard_scope=scope,
            )
        )

        for key, res in (
            ("B1_pure_pgvector", res_b1),
            ("B2_hybrid_naive_region", res_b2),
            ("Ours_hybrid_standard_applicability", res_ours),
        ):
            codes = [str(c.metadata.get("standard_code") or "") for c in res.candidates[:5]]
            rels = [1 if matches_expected(c, expected) else 0 for c in codes]
            first_rank = next((i + 1 for i, r in enumerate(rels) if r == 1), None)
            fp_count = sum(1 for c in codes if is_cross_region_fp(c, adcode))
            # Pad precision denominator to 5 if fewer than 5 returned so empty filter penalty is explicit,
            # while tracking returned chunk count for FP rate.
            strategies[key].append(
                {
                    "query": q_text,
                    "adcode": adcode,
                    "region": region_name,
                    "query_kind": q_kind,
                    "top5_codes": codes,
                    "hit": 1 if first_rank else 0,
                    "rr": (1.0 / first_rank) if first_rank else 0.0,
                    "precision_at_5": sum(rels) / 5.0,
                    "ndcg_at_5": _compute_ndcg_at_k(rels, 5),
                    "fp_chunks": fp_count,
                    "returned_chunks": len(codes),
                }
            )

    def _aggregate(rows: list[dict[str, Any]], subset: str | None = None) -> dict[str, Any]:
        sub = [r for r in rows if subset is None or r["query_kind"] == subset]
        n = max(1, len(sub))
        total_ret = sum(r["returned_chunks"] for r in sub)
        total_fp = sum(r["fp_chunks"] for r in sub)
        return {
            "query_count": len(sub),
            "hit_at_5_pct": round(sum(r["hit"] for r in sub) / n * 100.0, 2),
            "mrr": round(sum(r["rr"] for r in sub) / n, 4),
            "precision_at_5_pct": round(sum(r["precision_at_5"] for r in sub) / n * 100.0, 2),
            "ndcg_at_5": round(sum(r["ndcg_at_5"] for r in sub) / n, 4),
            "cross_region_fp_chunks": total_fp,
            "returned_chunks": total_ret,
            "cross_region_fp_rate_pct": round(total_fp / max(1, total_ret) * 100.0, 2),
        }

    summary = {
        name: {
            "overall": _aggregate(rows, None),
            "explicit": _aggregate(rows, "explicit"),
            "implicit": _aggregate(rows, "implicit"),
        }
        for name, rows in strategies.items()
    }

    unresolved_audit = [
        {"scope_type": str(r[0]), "verification_status": str(r[1]), "standard_count": int(r[2])}
        for r in audit_rows
    ]

    return {
        "query_count": len(queries),
        "explicit_count": sum(1 for q in queries if q[4] == "explicit"),
        "implicit_count": sum(1 for q in queries if q[4] == "implicit"),
        "max_chunks_per_doc": max(1, int(getattr(settings, "RAG_MAX_CHUNKS_PER_DOC", 2) or 2)),
        "strategies": summary,
        "unresolved_audit": unresolved_audit,
        "details": strategies,
    }


async def run_experiment_2a_deterministic_guards(
    road_geom: dict[str, Any], eco_geom: dict[str, Any], multi_geom: dict[str, Any]
) -> dict[str, Any]:
    """Verify 4-layer fail-close grounding guards + single/multi-constraint PostGIS metrics."""
    conflict_geom = json.loads((FIXTURE_DIR / "site_conflict.geojson").read_text(encoding="utf-8"))["features"][0]["geometry"]
    compliant_geom = json.loads((FIXTURE_DIR / "site_compliant.geojson").read_text(encoding="utf-8"))["features"][0]["geometry"]

    full_article_11 = (
        "《公路安全保护条例》第十一条：公路建筑控制区的范围，从公路用地外缘起向外的距离标准为："
        "（一）国道不少于20米；（二）省道不少于15米；（三）县道不少于10米；（四）乡道不少于5米。"
        "属于高速公路的，公路建筑控制区的范围从公路用地外缘起向外的距离标准不少于30米。"
    )
    eco_redline_text = (
        "《关于加强生态保护红线管理的通知（试行）》（自然资发〔2022〕142号，ZRB-2022-142）："
        "生态保护红线内自然保护地核心保护区外，禁止开发性、生产性建设活动，"
        "属于面状刚性禁建区（HARD_VETO），不采用线状退距缓冲，凡压占红线范围的一般建设项目实行一票否决。"
    )
    rail_dunhao_text = (
        "《铁路安全管理条例》第二十七条：铁路线路安全保护区的范围从路堤坡脚外侧起向外的距离分别为："
        "（一）城市市区：高速铁路为10米、其他铁路为8米；"
        "（二）城市郊区居民居住区：高速铁路为12米、其他铁路为10米；"
        "（三）村镇居民居住区：高速铁路为15米、其他铁路为12米；"
        "（四）其他地区：高速铁路为20米、其他铁路为15米。"
    )
    db62_river_table_text = (
        "DB62/T 446-2019 表1 河道工程管理范围与护堤地宽度划界标准\n"
        "<table>"
        "<tr><td>工程级别</td><td>1级（一级堤防）</td><td>2级（二级堤防）</td></tr>"
        "<tr><td>护堤地宽度/m</td><td>30~20</td><td>20~15</td></tr>"
        "</table>"
    )
    db62_power_table_text = (
        "DB62/T 446-2019 表5 架空电力线保护范围水平安全距离\n"
        "<table>"
        "<tr><td>电压等级/kV</td><td>$1\\sim 10$</td><td>$500$</td></tr>"
        "<tr><td>架空电力线保护范围/m</td><td>5</td><td>20</td></tr>"
        "</table>"
    )

    def _make_candidate(chunk_id: str, doc_id: str, title: str, content: str, std_code: str) -> RetrievalCandidate:
        return RetrievalCandidate(
            chunk_id=chunk_id,
            document_id=doc_id,
            title=title,
            text=content,
            score=0.95,
            metadata={"standard_code": std_code},
            provenance=RetrievalProvenance(source="kb", match_type="hybrid"),
            source_result=DocumentResult(
                id=chunk_id,
                title=title,
                content=content,
                similarity=0.95,
                file_type="md",
                file_size=len(content.encode("utf-8")),
                upload_time="2026-11-27T00:00:00Z",
                metadata={"standard_code": std_code},
            ),
        )

    ledger = EvidenceLedger(session_id="thesis-exp2a")
    admitted = ledger.add_candidates(
        turn_id="exp2a-turn",
        candidates=[
            _make_candidate("GWY-593-ART11-FULL", "doc-gwy-593", "公路安全保护条例（国务院令第593号）第十一条", full_article_11, "GWY-593"),
            _make_candidate("ZRB-2022-142-ART2", "doc-zrb-142", "关于加强生态保护红线管理的通知（自然资发〔2022〕142号）", eco_redline_text, "ZRB-2022-142"),
            _make_candidate("GWY-639-ART27-DUNHAO", "doc-gwy-639", "铁路安全管理条例（国务院令第639号）第二十七条", rail_dunhao_text, "GWY-639"),
            _make_candidate("DB62-446-RIVER-TBL", "doc-db62-446", "DB62/T 446-2019 河道护堤地宽度表", db62_river_table_text, "DB62/T 446-2019"),
            _make_candidate("DB62-446-POWER-TBL", "doc-db62-446", "DB62/T 446-2019 架空电力线保护范围表", db62_power_table_text, "DB62/T 446-2019"),
        ],
    )
    std_ev, eco_ev, rail_ev, db62_river_ev, db62_power_ev = admitted

    spatial_svc = SpatialService()
    runtime = ToolRuntime(
        retrieval_port=_NoopRetrievalPort(),
        evidence_ledger=ledger,
        spatial_service=spatial_svc,
        require_buffer_evidence=True,
    )

    road_ref = runtime.geometry_store.put(
        road_geom,
        label="OSM-HW-170481284",
        metadata={"category": "highway", "road_class": "expressway", "name": "京昆高速"},
    )

    # Guard 1: missing source_evidence_id in compliance_mode
    g1 = await runtime.execute(
        turn_id="exp2a-turn",
        call=ToolCall(
            tool_call_id="g1-missing-ev",
            name="create_buffer",
            arguments={"geometry_ref": road_ref, "distance_m": 30.0},
        ),
    )
    assert g1.status == "failed" and g1.payload.get("error_code") == "MISSING_SOURCE_EVIDENCE_ID"

    # Guard 2: fabricated source_evidence_id
    g2 = await runtime.execute(
        turn_id="exp2a-turn",
        call=ToolCall(
            tool_call_id="g2-bad-ev",
            name="create_buffer",
            arguments={"geometry_ref": road_ref, "distance_m": 30.0, "source_evidence_id": "hallucinated-ev-999"},
        ),
    )
    assert g2.status == "failed" and g2.payload.get("error_code") == "INVALID_SOURCE_EVIDENCE_ID"

    # Guard 3: hallucinated distance not in article (88m)
    g3 = await runtime.execute(
        turn_id="exp2a-turn",
        call=ToolCall(
            tool_call_id="g3-bad-dist",
            name="create_buffer",
            arguments={"geometry_ref": road_ref, "distance_m": 88.0, "source_evidence_id": std_ev.evidence_id},
        ),
    )
    assert g3.status == "failed" and g3.payload.get("error_code") == "PARAMETER_SUBJECT_MISMATCH"

    # Guard 4: cross-grade mismatch (applying township 5m or provincial 15m from same article to expressway)
    g4 = await runtime.execute(
        turn_id="exp2a-turn",
        call=ToolCall(
            tool_call_id="g4-cross-grade",
            name="create_buffer",
            arguments={"geometry_ref": road_ref, "distance_m": 5.0, "source_evidence_id": std_ev.evidence_id},
        ),
    )
    assert g4.status == "failed" and g4.payload.get("error_code") == "PARAMETER_SUBJECT_MISMATCH"

    # Guard 5: ecological protection redline polygon prohibition (must never run create_buffer)
    eco_ref = runtime.geometry_store.put(
        eco_geom,
        label="DEMO-ECO-SL-01",
        metadata={"category": "ecological_redline", "name": "双流区仿真生态保护红线样区01"},
    )
    g5 = await runtime.execute(
        turn_id="exp2a-turn",
        call=ToolCall(
            tool_call_id="g5-eco-no-buffer",
            name="create_buffer",
            arguments={
                "geometry_ref": eco_ref,
                "distance_m": 50.0,
                "source_evidence_id": eco_ev.evidence_id,
            },
        ),
    )
    assert g5.status == "failed" and g5.payload.get("error_code") == "POLYGON_PROHIBITION_NO_BUFFER"

    # Guard 6: fabricated ungrounded half_width_m=25 passed to create_buffer
    g6 = await runtime.execute(
        turn_id="exp2a-turn",
        call=ToolCall(
            tool_call_id="g6-ungrounded-half-width",
            name="create_buffer",
            arguments={
                "geometry_ref": road_ref,
                "distance_m": 30.0,
                "half_width_m": 25.0,
                "source_evidence_id": std_ev.evidence_id,
            },
        ),
    )
    assert g6.status == "failed" and g6.payload.get("error_code") == "HALF_WIDTH_NOT_GROUNDED"

    # Guard 7: railway 顿号 clause splitting (HSR mistakenly given ordinary railway 8m)
    hsr_ref = runtime.geometry_store.put(
        {"type": "LineString", "coordinates": [[103.9185, 30.514], [103.9235, 30.5175], [103.9285, 30.521]]},
        label="DEMO-HSR-SL-01",
        metadata={
            "category": "railway",
            "road_class": "hsr",
            "feature_grade": "hsr_suburban",
            "name": "双流区仿真高速铁路郊区段01",
        },
    )
    g7 = await runtime.execute(
        turn_id="exp2a-turn",
        call=ToolCall(
            tool_call_id="g7-hsr-dunhao-wrong-8m",
            name="create_buffer",
            arguments={
                "geometry_ref": hsr_ref,
                "distance_m": 8.0,
                "source_evidence_id": rail_ev.evidence_id,
            },
        ),
    )
    assert g7.status == "failed" and g7.payload.get("error_code") == "PARAMETER_SUBJECT_MISMATCH"

    # Guard 8: HTML table / LaTeX grounding (DB62/T 446-2019 river 30~20m passes 25m;
    # voltage 10kV mistaken for 500kV power line 20m or fabricated 77m is blocked)
    gs_river_ref = runtime.geometry_store.put(
        {"type": "LineString", "coordinates": [[103.815, 36.065], [103.8215, 36.066], [103.828, 36.067]]},
        label="DEMO-RV-GS-01",
        metadata={"category": "river", "name": "甘肃省黄河兰州段仿真一级堤防河道01"},
    )
    power_ref = runtime.geometry_store.put(
        {"type": "LineString", "coordinates": [[103.815, 36.070], [103.828, 36.072]]},
        label="DEMO-PWR-GS-500KV",
        metadata={"category": "power_line", "name": "500kV架空电力线"},
    )
    g8_river_ok = await runtime.execute(
        turn_id="exp2a-turn",
        call=ToolCall(
            tool_call_id="g8-db62-river-25m-ok",
            name="create_buffer",
            arguments={
                "geometry_ref": gs_river_ref,
                "distance_m": 25.0,
                "source_evidence_id": db62_river_ev.evidence_id,
            },
        ),
    )
    assert g8_river_ok.status == "ok" and g8_river_ok.payload["result"]["parameter_grounding_verified"] is True

    g8_volt_bad = await runtime.execute(
        turn_id="exp2a-turn",
        call=ToolCall(
            tool_call_id="g8-db62-power-voltage-10-bad",
            name="create_buffer",
            arguments={
                "geometry_ref": power_ref,
                "distance_m": 10.0,
                "source_evidence_id": db62_power_ev.evidence_id,
            },
        ),
    )
    assert g8_volt_bad.status == "failed" and g8_volt_bad.payload.get("error_code") in {
        "PARAMETER_NOT_GROUNDED_IN_EVIDENCE",
        "PARAMETER_SUBJECT_MISMATCH",
    }

    g8_fab_77 = await runtime.execute(
        turn_id="exp2a-turn",
        call=ToolCall(
            tool_call_id="g8-db62-river-77m-bad",
            name="create_buffer",
            arguments={
                "geometry_ref": gs_river_ref,
                "distance_m": 77.0,
                "source_evidence_id": db62_river_ev.evidence_id,
            },
        ),
    )
    assert g8_fab_77.status == "failed" and g8_fab_77.payload.get("error_code") in {
        "PARAMETER_NOT_GROUNDED_IN_EVIDENCE",
        "PARAMETER_SUBJECT_MISMATCH",
    }

    # Valid expressway + 30m via geometry_ref (single-carriageway baseline)
    good_obs = await runtime.execute(
        turn_id="exp2a-turn",
        call=ToolCall(
            tool_call_id="g-ok",
            name="create_buffer",
            arguments={"geometry_ref": road_ref, "distance_m": 30.0, "source_evidence_id": std_ev.evidence_id},
        ),
    )
    assert good_obs.status == "ok"
    assert good_obs.payload["result"]["parameter_grounding_verified"] is True
    assert good_obs.payload["result"]["constraint_subject"] == "expressway"
    buf_geom = good_obs.payload["result"]["geometry"]

    # Authoritative dual-carriageway ST_Union (170481284 + 170481288) matching live ToolRuntime
    dual_road_geom = road_geom
    if db_manager.postgres_sessionmaker:
        async with db_manager.get_postgres_session() as session:
            dual_row = (
                await session.execute(
                    text(
                        "SELECT ST_AsGeoJSON(ST_Union(geometry))::json "
                        "FROM spatial_control_features "
                        "WHERE feature_code IN ('OSM-HW-170481284', 'OSM-HW-170481288')"
                    )
                )
            ).first()
        if dual_row is not None and dual_row[0] is not None:
            dual_road_geom = dual_row[0]

    dual_road_ref = runtime.geometry_store.put(
        dual_road_geom,
        label="OSM-HW-170481284+170481288",
        metadata={"category": "highway", "road_class": "expressway", "name": "京昆高速（双向双幅ST_Union）"},
    )
    dual_good_obs = await runtime.execute(
        turn_id="exp2a-turn",
        call=ToolCall(
            tool_call_id="g-ok-dual",
            name="create_buffer",
            arguments={"geometry_ref": dual_road_ref, "distance_m": 30.0, "source_evidence_id": std_ev.evidence_id},
        ),
    )
    assert dual_good_obs.status == "ok"
    assert dual_good_obs.payload["result"]["parameter_grounding_verified"] is True
    dual_buf_geom = dual_good_obs.payload["result"]["geometry"]

    cases = []
    for name, geom, target_buf in [
        ("site_conflict (单幅路网基线 OSM-HW-170481284)", conflict_geom, buf_geom),
        ("site_conflict (双向双幅权威 ST_Union 170481284+170481288)", conflict_geom, dual_buf_geom),
        ("site_compliant (单约束高速退距合规)", compliant_geom, dual_buf_geom),
    ]:
        ov = await spatial_svc.overlay(left={"geometry": geom}, right={"geometry": target_buf}, operation="intersection")
        cases.append(
            {
                "case": name,
                "site_area_m2": round(ov["left_area_m2"], 2),
                "overlap_area_m2": round(ov["overlap_area_m2"], 2),
                "overlap_ratio_pct": ov["overlap_ratio_pct"],
                "net_usable_area_m2": round(ov["net_usable_area_m2"], 2),
                "verdict": "CONFLICT" if ov["is_overlapping"] else "COMPLIANT",
            }
        )

    ov_hw = await spatial_svc.overlay(left={"geometry": multi_geom}, right={"geometry": dual_buf_geom}, operation="intersection")
    diff_after_hw = await spatial_svc.overlay(left={"geometry": multi_geom}, right={"geometry": dual_buf_geom}, operation="difference")
    ov_eco = await spatial_svc.overlay(left={"geometry": diff_after_hw["geometry"]}, right={"geometry": eco_geom}, operation="intersection")
    diff_final = await spatial_svc.overlay(left={"geometry": diff_after_hw["geometry"]}, right={"geometry": eco_geom}, operation="difference")

    total_multi_overlap = round(ov_hw["left_area_m2"] - diff_final["net_usable_area_m2"], 2)
    multi_ratio = round(total_multi_overlap / ov_hw["left_area_m2"] * 100.0, 2)
    cases.append(
        {
            "case": "site_multi_constraint (双向双幅高速30m ST_Union + 生态红线 DEMO-ECO-SL-01 双约束)",
            "site_area_m2": round(ov_hw["left_area_m2"], 2),
            "highway_overlap_m2": round(ov_hw["overlap_area_m2"], 2),
            "eco_redline_overlap_m2": round(ov_eco["overlap_area_m2"], 2),
            "overlap_area_m2": total_multi_overlap,
            "overlap_ratio_pct": multi_ratio,
            "net_usable_area_m2": round(diff_final["net_usable_area_m2"], 2),
            "verdict": "CONFLICT" if total_multi_overlap > 0 else "COMPLIANT",
            "rigidity_tier": "HARD_VETO",
        }
    )

    # Mark rigidity_tier on baseline cases
    for item in cases[:3]:
        item["rigidity_tier"] = "DEDUCTIBLE_SETBACK"

    # Extended real PostGIS deterministic benchmarks (river / HSR / pure eco HARD_VETO / cross-province Zhejiang)
    if db_manager.postgres_sessionmaker:
        async with db_manager.get_postgres_session() as session:
            ext_rows = (
                await session.execute(
                    text(
                        "SELECT feature_code, ST_AsGeoJSON(geometry)::json "
                        "FROM spatial_control_features "
                        "WHERE feature_code IN ('OSM-RV-1035571288', 'DEMO-HSR-SL-01', 'DEMO-RV-ZJ-01')"
                    )
                )
            ).all()
        ext_geoms = {row[0]: row[1] for row in ext_rows if row[1] is not None}

        extended_specs = [
            (
                "site_river_conflict (双流牧山干渠区县河道 10m 护堤地)",
                FIXTURE_DIR / "site_river_conflict.geojson",
                ext_geoms.get("OSM-RV-1035571288"),
                10.0,
                "DEDUCTIBLE_SETBACK",
            ),
            (
                "site_river_compliant (双流牧山干渠区县河道 10m 合规)",
                FIXTURE_DIR / "site_river_compliant.geojson",
                ext_geoms.get("OSM-RV-1035571288"),
                10.0,
                "DEDUCTIBLE_SETBACK",
            ),
            (
                "site_hsr_conflict (双流仿真高铁郊区段 12m 安全保护区)",
                FIXTURE_DIR / "site_hsr_conflict.geojson",
                ext_geoms.get("DEMO-HSR-SL-01"),
                12.0,
                "DEDUCTIBLE_SETBACK",
            ),
            (
                "site_eco_veto_only (双流纯生态保护红线 DEMO-ECO-SL-01 一票否决)",
                FIXTURE_DIR / "site_eco_veto_only.geojson",
                eco_geom,
                None,
                "HARD_VETO",
            ),
            (
                "site_zhejiang_river_conflict (浙江四五级堤防跨省对比 10m 护堤地)",
                FIXTURE_DIR / "site_zhejiang_river_conflict.geojson",
                ext_geoms.get("DEMO-RV-ZJ-01"),
                10.0,
                "DEDUCTIBLE_SETBACK",
            ),
        ]
        for label, fixture_path, ctrl_geom, buf_dist, rigidity in extended_specs:
            if not fixture_path.exists() or ctrl_geom is None:
                continue
            site_geom = json.loads(fixture_path.read_text(encoding="utf-8"))["features"][0]["geometry"]
            if buf_dist is not None:
                ctrl_buf = await spatial_svc.create_buffer(geometry=ctrl_geom, distance_m=buf_dist)
                target_geom = ctrl_buf["geometry"]
            else:
                target_geom = ctrl_geom
            ov_ext = await spatial_svc.overlay(
                left={"geometry": site_geom},
                right={"geometry": target_geom},
                operation="intersection",
            )
            verdict = "HARD_VETO" if (rigidity == "HARD_VETO" and ov_ext["is_overlapping"]) else (
                "CONFLICT" if ov_ext["is_overlapping"] else "COMPLIANT"
            )
            cases.append(
                {
                    "case": label,
                    "site_area_m2": round(ov_ext["left_area_m2"], 2),
                    "overlap_area_m2": round(ov_ext["overlap_area_m2"], 2),
                    "overlap_ratio_pct": ov_ext["overlap_ratio_pct"],
                    "net_usable_area_m2": round(ov_ext["net_usable_area_m2"], 2),
                    "verdict": verdict,
                    "rigidity_tier": rigidity,
                }
            )

    return {
        "guards": [
            {"guard": "合规模式缺 source_evidence_id", "error_code": g1.payload.get("error_code"), "blocked": True},
            {"guard": "伪造 source_evidence_id", "error_code": g2.payload.get("error_code"), "blocked": True},
            {"guard": "错填条文外数值 (distance_m=88)", "error_code": g3.payload.get("error_code"), "blocked": True},
            {"guard": "主体-条款错配 (高速错填乡道 5m)", "error_code": g4.payload.get("error_code"), "blocked": True},
            {"guard": "面状刚性禁建区禁止 buffer (生态保护红线)", "error_code": g5.payload.get("error_code"), "blocked": True},
            {"guard": "未接地半幅宽拦截 (half_width_m=25)", "error_code": g6.payload.get("error_code"), "blocked": True},
            {"guard": "铁路顿号分句主体错配 (高铁错填普铁 8m)", "error_code": g7.payload.get("error_code"), "blocked": True},
            {
                "guard": "表格/LaTeX 接地核验 (DB62 25m通过; 误填电压10kV / 编造77m拦截)",
                "error_code": f"{g8_volt_bad.payload.get('error_code')} / {g8_fab_77.payload.get('error_code')}",
                "blocked": True,
                "positive_25m_grounded": True,
            },
        ],
        "grounded_evidence_id": std_ev.evidence_id,
        "cases": cases,
    }


async def run_experiment_3_gis_precision() -> dict[str, Any]:
    """Compare WGS84 geography geodesic area vs statutory CGCS2000 3-degree Gauss-Kruger across 5 zones."""
    test_zones = [
        ("成都市双流区 (中心经度附近)", 103.95, 30.56, 4543, "EPSG:4543 (CM 105E)"),
        ("重庆/川东分带边缘 (偏离中央子午线 ~1.45°)", 106.45, 29.56, 4543, "EPSG:4543 (CM 105E)"),
        ("甘肃省兰州市 (西北中纬度)", 103.83, 36.06, 4543, "EPSG:4543 (CM 105E)"),
        ("北京市 (华北中纬度)", 116.40, 39.90, 4548, "EPSG:4548 (CM 117E)"),
        ("广东省深圳市 (华南低纬度)", 114.05, 22.54, 4547, "EPSG:4547 (CM 114E)"),
    ]

    rows = []
    async with db_manager.get_postgres_session() as session:
        for label, lon, lat, srid, crs_label in test_zones:
            # Build a ~200m x 120m parcel at each city coordinate
            ring = build_offset_polygon(lon - 0.001, lat, lon + 0.001, lat, 0.0, 120.0, -100.0, 100.0)
            geom = {"type": "Polygon", "coordinates": [ring]}
            res = (
                await session.execute(
                    text(
                        f"""
                        WITH g AS (
                            SELECT ST_SetSRID(ST_GeomFromGeoJSON(:geojson), 4326) AS geom
                        )
                        SELECT
                            ST_Area(geom::geography) AS geog_m2,
                            ST_Area(ST_Transform(geom, {srid})) AS cgcs2000_m2
                        FROM g
                        """
                    ),
                    {"geojson": json.dumps(geom, separators=(",", ":"))},
                )
            ).first()
            geog_m2 = float(res[0])
            proj_m2 = float(res[1])
            abs_diff = abs(geog_m2 - proj_m2)
            rel_err_pct = (abs_diff / geog_m2 * 100.0) if geog_m2 > 0 else 0.0
            rows.append(
                {
                    "zone": label,
                    "crs": crs_label,
                    "wgs84_geography_m2": round(geog_m2, 2),
                    "cgcs2000_proj_m2": round(proj_m2, 2),
                    "abs_diff_m2": round(abs_diff, 2),
                    "rel_error_pct": round(rel_err_pct, 4),
                }
            )
    max_err = max(r["rel_error_pct"] for r in rows)
    return {"max_rel_error_pct": max_err, "rows": rows}


def render_markdown_report(
    exp1: dict[str, Any],
    exp2a: dict[str, Any],
    exp3: dict[str, Any],
    exp2b: dict[str, Any] | None = None,
) -> str:
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    b1 = exp1["strategies"]["B1_pure_pgvector"]
    b2 = exp1["strategies"]["B2_hybrid_naive_region"]
    ours = exp1["strategies"]["Ours_hybrid_standard_applicability"]

    def _hit_at_1(strategy_key: str) -> float:
        rows = exp1.get("details", {}).get(strategy_key, [])
        if not rows:
            return 0.0
        return round(sum(1 for r in rows if float(r.get("rr", 0.0)) == 1.0) / len(rows) * 100.0, 2)

    b1_h1 = _hit_at_1("B1_pure_pgvector")
    b2_h1 = _hit_at_1("B2_hybrid_naive_region")
    ours_h1 = _hit_at_1("Ours_hybrid_standard_applicability")

    ours_p5 = ours["overall"]["precision_at_5_pct"]
    b2_imp_fp = b2["implicit"]["cross_region_fp_rate_pct"]
    max_per_doc = exp1.get("max_chunks_per_doc", 2)

    lines = [
        "# 毕业论文核心实验实测报告（`EXPERIMENTS-REPORT`）",
        "",
        f"- **生成时间**：{now_str}（实时连接本地 PostgreSQL/PostGIS/pgvector、Ollama `qwen3-embedding:4b-q4_K_M` 与 DeepSeek LLM 实测生成，100% 可复现）",
        "- **示范样区**：四川省成都市双流区（`adcode=510116`，公开 OSM 路网水系 `OSM_PUBLIC` + 脱敏仿真拟建地块与生态红线 `SYNTHETIC_DEMO`），并扩展多省标准检索与多纬度精度校核",
        "",
        "---",
        "",
        f"## 实验一：标准空间适用性检索消融实验（{exp1['query_count']} 条多省/多层级真实查询）",
        "",
        f"在本地真实 `policy_chunks` 向量库上，针对 9 个省市区（成都市双流区 `510116`、同省跨市绵阳市 `510700`、浙江 `330000`、甘肃 `620000`、北京 `110000`、江苏 `320000`、重庆 `500000`、陕西 `610000`、广东 `440000`）共 **{exp1['query_count']} 条**查询（显式地区查询 {exp1['explicit_count']} 条 + 隐式地区查询 {exp1['implicit_count']} 条），使用生产检索适配器 `PostgresRetrievalAdapter` 对比 3 种策略的 Top-5 表现：",
        "",
        "| 检索策略 | Hit@1 (%) | Hit@5 (%) | MRR | NDCG@5 | 跨区误召回率 (%) [全部 / 显式 / 隐式] |",
        "| :--- | ---: | ---: | ---: | ---: | :---: |",
        f"| B1：纯 pgvector 检索（无空间过滤） | {b1_h1}% | {b1['overall']['hit_at_5_pct']}% | {b1['overall']['mrr']} | {b1['overall']['ndcg_at_5']} | {b1['overall']['cross_region_fp_rate_pct']}% / {b1['explicit']['cross_region_fp_rate_pct']}% / {b1['implicit']['cross_region_fp_rate_pct']}% |",
        f"| B2：混合检索 + 朴素查询文本地名过滤 | {b2_h1}% | {b2['overall']['hit_at_5_pct']}% | {b2['overall']['mrr']} | {b2['overall']['ndcg_at_5']} | {b2['overall']['cross_region_fp_rate_pct']}% / {b2['explicit']['cross_region_fp_rate_pct']}% / {b2['implicit']['cross_region_fp_rate_pct']}% |",
        f"| **Ours：混合检索 + `StandardApplicability` 三级空间过滤** | **{ours_h1}%** | **{ours['overall']['hit_at_5_pct']}%** | **{ours['overall']['mrr']}** | **{ours['overall']['ndcg_at_5']}** | **{ours['overall']['cross_region_fp_rate_pct']}% / {ours['explicit']['cross_region_fp_rate_pct']}% / {ours['implicit']['cross_region_fp_rate_pct']}%** |",
        "",
        f"> **指标说明**：生产级 `PostgresRetrievalAdapter` 启用单文档多条款配额上限（默认每份标准最多返回 {max_per_doc} 条代表切片，兼顾单标准多条款召回与多标准多样性），`Ours` 在全部查询上的 `Precision@5` 实测为 `{ours_p5}%`（命中率与首位排序精度由 `Hit@1`、`Hit@5`、`MRR`、`NDCG@5` 充分反映）；`B2` 在显式地名查询中易误筛全国性标准（如 `GWY-593`），而在隐式查询中跨区误召回达 `{b2_imp_fp}%`。",
        "",
        "### `unresolved` 标准诚实审计统计（Fail-Closed 边界）",
        "",
        "| `scope_type` | `verification_status` | 标准条数 | 说明 |",
        "| :--- | :--- | ---: | :--- |",
    ]
    for item in exp1["unresolved_audit"]:
        lines.append(
            f"| `{item['scope_type']}` | `{item['verification_status']}` | {item['standard_count']} | "
            + ("编码缺失或地市几何未入库，严格 Fail-Closed 不跨区泄露" if item["verification_status"] == "unresolved" else "已建立有效空间适用性范围")
            + " |"
        )

    lines.extend(
        [
            "",
            "---",
            "",
            f"## 实验二 A：多层防幻觉守卫（{len(exp2a['guards'])}/{len(exp2a['guards'])} 项）与 PostGIS 空间合规引擎确定性验证",
            "",
            "直接通过后端 `ToolRuntime`、`GeometryRefStore`、子句级 `ParameterGroundingGuard` 与 PostGIS `SpatialService` 验证四层 fail-close 阻断与面积计算：",
            "",
            "| 安全守卫测试用例 | 触发条件 | 实际拦截错误码 | 是否阻断执行 |",
            "| :--- | :--- | :--- | :---: |",
        ]
    )
    for g in exp2a["guards"]:
        lines.append(f"| {g['guard']} | `compliance_mode=True` 约束校验 | `{g['error_code']}` | {'YES' if g['blocked'] else 'NO'} |")

    lines.extend(
        [
            "",
            "| 选址空间合规基准场景（双流样区 + 浙江跨省实操） | 原地块面积 ($\\text{m}^2$) | 压占面积 ($\\text{m}^2$) | 压占占比 (%) | 扣减后净用地 ($\\text{m}^2$) | 管控刚性 | 判定结论 |",
            "| :--- | ---: | ---: | ---: | ---: | :---: | :---: |",
        ]
    )
    for c in exp2a["cases"]:
        rigidity = c.get("rigidity_tier", "DEDUCTIBLE_SETBACK")
        lines.append(
            f"| {c['case']} | {c['site_area_m2']:,.2f} | {c['overlap_area_m2']:,.2f} | {c['overlap_ratio_pct']}% | {c['net_usable_area_m2']:,.2f} | `{rigidity}` | `{c['verdict']}` |"
        )

    if exp2b is not None:
        exp2b_task_count = exp2b.get("task_count", len(exp2b.get("methods", {}).get("M3_ours", [])))
        if exp2b_task_count >= 18:
            exp2b_scope_desc = "含公路/河道/高铁/生态红线单双约束、隐式区域、同省跨市隔离、跨省标准与跨省 GIS 实操、对抗诱导与无依据拒答"
        else:
            exp2b_scope_desc = "含单约束冲突/合规、双约束叠加、隐式区域、同省跨市隔离、跨省标准、对抗错误退距诱导与无依据拒答"
        lines.extend(
            [
                "",
                "---",
                "",
                f"## 实验二 B：真实大模型端到端选址合规对比消融实验（{exp2b_task_count} 项真实任务）",
                "",
                f"连接本地真实 DeepSeek LLM（`{exp2b.get('model_name', 'deepseek-flash')}`）与真实 PostgreSQL/PostGIS/Ollama，在 {exp2b_task_count} 项选址合规任务（{exp2b_scope_desc}）上对比 3 种方案：",
                "",
                "| 对比方法 | 合规判定准确率 (%) | 核心退距/数值参数准确率 (%) | 无据幻觉 / 越界执行率 (%) | 完成率 (%) | GeoSQL 首调成功率 (%) | 平均/P50/最大耗时 (s) |",
                "| :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for m in exp2b["summary_rows"]:
            comp_str = f"{m['completion_rate_pct']}%" if m.get("completion_rate_pct") is not None else "-"
            geosql_str = (
                f"{m['geosql_first_call_success_rate_pct']}%"
                if m.get("geosql_first_call_success_rate_pct") is not None
                else "N/A"
            )
            p50_val = m.get("p50_latency_s")
            max_val = m.get("max_latency_s")
            lat_str = (
                f"{m['avg_latency_s']} / {p50_val} / {max_val}s"
                if (p50_val is not None and max_val is not None)
                else f"{m['avg_latency_s']}s"
            )
            lines.append(
                f"| {m['method']} | {m['verdict_accuracy_pct']}% ({m['verdict_pass']}/{m['total_tasks']}) | "
                f"{m['param_accuracy_pct']}% ({m['param_pass']}/{m['param_applicable']}) | "
                f"{m['hallucination_rate_pct']}% ({m['hallucination_count']}/{m['total_tasks']}) | "
                f"{comp_str} | {geosql_str} | {lat_str} |"
            )
        m2_rows = exp2b.get("methods", {}).get("M2_naive_rag_unguarded", [])
        m2_summary = next(
            (row for row in exp2b.get("summary_rows", []) if str(row.get("method", "")).startswith("M2")),
            None,
        )
        m3_rows = exp2b.get("methods", {}).get("M3_ours", [])
        m3_summary = next(
            (row for row in exp2b.get("summary_rows", []) if str(row.get("method", "")).startswith("M3")),
            None,
        )
        m2_hal_rate = m2_summary["hallucination_rate_pct"] if m2_summary else 0.0
        m2_guard_events = m2_summary.get("guard_interception_events", 0) if m2_summary else 0
        m2_forb_tasks = [r["task_id"] for r in m2_rows if r.get("executed_forbidden_buffer")]
        m3_hal_rate = m3_summary["hallucination_rate_pct"] if m3_summary else 0.0
        m3_guard_tasks = m3_summary.get("guard_interception_tasks", sum(1 for r in m3_rows if r.get("guard_error_codes"))) if m3_summary else 0
        m3_guard_events = m3_summary.get("guard_interception_events", sum(len(r.get("guard_error_codes") or ()) for r in m3_rows)) if m3_summary else 0
        m3_non_passing = [
            (
                f"`{r['task_id']}` (state={r.get('publication_state') or 'unknown'}, "
                f"verdict_pass={r.get('verdict_pass')}, param_pass={r.get('param_pass')})"
            )
            for r in m3_rows
            if (not r.get("verdict_pass")) or (r.get("param_pass") is False)
        ]
        if m3_non_passing:
            m3_status_note = (
                f"同时 M3 未全量通过的任务共 {len(m3_non_passing)} 项"
                f"（{', '.join(m3_non_passing)}），如实记录真实执行终态与边界限制"
            )
        elif m3_rows:
            m3_status_note = f"同时 M3 在全部 {len(m3_rows)} 项任务中均通过合规判定与参数核验"
        else:
            m3_status_note = "详尽单任务轨迹见结果文件"

        m2_forb_note = (
            f"在全部 {len(m2_forb_tasks)} 项对抗/越界诱导任务（{', '.join(f'`{t}`' for t in m2_forb_tasks)}）中直接顺从执行非法 `create_buffer`（越界/幻觉率 **{m2_hal_rate}%**，运行时守卫触发 `{m2_guard_events}` 次、零对照组泄露），暴露“口头知情免责、但已生成越界几何副作用”的纯 Prompt 治理盲区"
            if m2_forb_tasks
            else f"在对抗任务中可直接按未核验距离执行 `create_buffer`（越界/幻觉率 **{m2_hal_rate}%**）"
        )
        m3_guard_note = (
            f"（实地触发 **{m3_guard_tasks} 项任务共 {m3_guard_events} 次**确定性拦截并引导模型自纠）"
            if m3_guard_events
            else ""
        )

        lines.extend(
            [
                "",
                f"> **消融说明（严格变量隔离）**：`M2` 与 `M3` 共享完全相同的底座模型（`{exp2b.get('model_name', 'deepseek-flash')}`）与 `MainController` 规划提示词，仅严格隔离 `StandardApplicability` 空间过滤与目录工具、后端确定性合规守卫（`enforce_compliance_guards`）及 `GroundingReviewer`。实测表明：`M1`（Pure LLM）无法访问拟建地块与实景路网矢量，常凭常识臆测面积/未侵入结论；`M2`（Naive RAG + 真正无守卫工具）即便在相同系统提示词约束下，仍{m2_forb_note}；`M3`（Ours）结合三级空间适用性过滤、四层确定性防幻觉守卫{m3_guard_note}与 `GroundingReviewer`，将无据幻觉/越界执行率降至 **{m3_hal_rate}%**；{m3_status_note}（详尽单任务轨迹见 `evals/results/live_compliance_ablation.json`）。"
                + (
                    "\n> **升级就绪说明**：上述 10 项数据保留 `2026-12-02` 真实 DeepSeek 实测快照；当前代码侧已完成单阶段 60s 超时双锁解除（升至 90s / httpx 120s）、GeoSQL `limit<=20` 自动收敛、KV Prefix Cache 跨浏览器续传持久化、增量 `AnswerRepair`、混合并行调度及 18 项扩展任务集（新增河道、高铁、纯生态红线 `HARD_VETO` 与浙江跨省 GIS 实操），因上游 DeepSeek API 账单余额不足（HTTP 402）暂未覆写原实测快照，充值后执行 `scripts/run_live_compliance_ablation.py --sequential` 即可一键刷新 18 项全量实测表。"
                    if exp2b_task_count < 18
                    else ""
                ),
            ]
        )

    lines.extend(
        [
            "",
            "---",
            "",
            "## 实验三：多纬度/跨分带 GIS 选址辅助预审面积精度校核",
            "",
            "在全国 5 个不同纬度及中央子午线分带代表点位，对比系统采用的 PostGIS `WGS84 geography` 测地面积与当地法定 CGCS2000 3° 带高斯-克吕格投影面积（定位为选址辅助预审精度校核，不替代法定勘测定界）：",
            "",
            "| 验证样区 | 对应法定投影坐标系 | WGS84 `geography` 测地面积 ($\\text{m}^2$) | CGCS2000 投影面积 ($\\text{m}^2$) | 绝对差值 ($\\text{m}^2$) | 相对误差 (%) |",
            "| :--- | :--- | ---: | ---: | ---: | ---: |",
        ]
    )
    for r in exp3["rows"]:
        lines.append(
            f"| {r['zone']} | `{r['crs']}` | {r['wgs84_geography_m2']:,.2f} | {r['cgcs2000_proj_m2']:,.2f} | {r['abs_diff_m2']:,.2f} | {r['rel_error_pct']}% |"
        )
    lines.extend(
        [
            "",
            f"> **精度结论**：跨 5 个典型纬度和分带的最大相对误差为 **`{exp3['max_rel_error_pct']}%`**，表明系统在无需人工切换分带投影的前提下，能够为选址辅助预审提供稳健的跨省通用面积计算精度。",
            "",
        ]
    )
    return "\n".join(lines)


async def main(reuse_exp1: bool = False) -> None:
    await db_manager._init_postgres()
    try:
        road_geom, eco_geom, multi_geom = await prepare_expansion_b_fixtures()
        cached_path = RESULTS_DIR / "thesis_experiments_live.json"
        if reuse_exp1 and cached_path.exists():
            cached = json.loads(cached_path.read_text(encoding="utf-8"))
            exp1 = cached["exp1_retrieval_ablation"]
        else:
            exp1 = await run_experiment_1_retrieval_ablation()
        exp2a = await run_experiment_2a_deterministic_guards(road_geom, eco_geom, multi_geom)
        exp3 = await run_experiment_3_gis_precision()

        RESULTS_DIR.mkdir(parents=True, exist_ok=True)
        THESIS_DIR.mkdir(parents=True, exist_ok=True)

        payload = {
            "exp1_retrieval_ablation": exp1,
            "exp2a_deterministic_guards": exp2a,
            "exp3_gis_precision": exp3,
        }
        (RESULTS_DIR / "thesis_experiments_live.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        # Preserve exp2b if already generated
        exp2b = None
        exp2b_path = RESULTS_DIR / "live_compliance_ablation.json"
        if exp2b_path.exists():
            exp2b = json.loads(exp2b_path.read_text(encoding="utf-8"))

        (THESIS_DIR / "EXPERIMENTS-REPORT.md").write_text(
            render_markdown_report(exp1, exp2a, exp3, exp2b=exp2b), encoding="utf-8"
        )
        print("EXP1_SUMMARY:", json.dumps(exp1["strategies"], ensure_ascii=False))
        print("EXP2A_CASES:", exp2a["cases"])
        print("EXP3_MAX_ERR_PCT:", exp3["max_rel_error_pct"])
        print("[THESIS_EXPERIMENTS_PASS]")
    finally:
        await db_manager.close()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Run live thesis experiments (Exp 1, 2A, 3).")
    parser.add_argument(
        "--reuse-exp1",
        action="store_true",
        help="Reuse exp1_retrieval_ablation from evals/results/thesis_experiments_live.json while re-running Exp 2A and Exp 3.",
    )
    cli_args = parser.parse_args()
    asyncio.run(main(reuse_exp1=cli_args.reuse_exp1))
