"""Apply spatial_control_features migration, seed Chengdu Shuangliu OSM data,
and run a live PostGIS verification of the MVP 1.0 compliance calculation pipeline.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from sqlalchemy import text

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str((REPO_ROOT / "Backend").resolve()))

from app.core.database import db_manager  # noqa: E402
from app.services.geosql import GeoFilter, GeoQueryCompiler, GeoQueryExecutor, GeoQueryPlan, GeoSpatialClause  # noqa: E402
from app.services.spatial_service import SpatialService  # noqa: E402


def split_sql_statements(sql_text: str) -> list[str]:
    cleaned_lines = [line for line in sql_text.splitlines() if not line.strip().startswith("--")]
    cleaned = "\n".join(cleaned_lines)
    stmts = []
    for raw in cleaned.split(";"):
        stmt = raw.strip()
        if stmt and stmt.upper() not in {"BEGIN", "COMMIT"}:
            stmts.append(stmt)
    return stmts


async def run() -> None:
    await db_manager._init_postgres()
    try:
        await _run_verified()
    finally:
        await db_manager.close()


async def _run_verified() -> None:
    mig_sql = (REPO_ROOT / "Backend" / "migrations" / "20261126_spatial_control_features.sql").read_text(encoding="utf-8")
    seed_sql = (REPO_ROOT / "evals" / "fixtures" / "site_selection_demo" / "seed_shuangliu_control_features.sql").read_text(
        encoding="utf-8"
    )

    async with db_manager.get_postgres_session() as session:
        for stmt in split_sql_statements(mig_sql):
            await session.execute(text(stmt))
        for stmt in split_sql_statements(seed_sql):
            await session.execute(text(stmt))
        await session.commit()

        counts = (
            await session.execute(
                text(
                    "SELECT category, count(*) FROM spatial_control_features "
                    "WHERE adcode = '510116' GROUP BY category ORDER BY category"
                )
            )
        ).fetchall()
        print("SEEDED_COUNTS:", counts)

    conflict_geom = json.loads(
        (REPO_ROOT / "evals" / "fixtures" / "site_selection_demo" / "site_conflict.geojson").read_text(encoding="utf-8")
    )["features"][0]["geometry"]
    compliant_geom = json.loads(
        (REPO_ROOT / "evals" / "fixtures" / "site_selection_demo" / "site_compliant.geojson").read_text(encoding="utf-8")
    )["features"][0]["geometry"]

    # 1. Verify GeoSQL query against spatial_control_features
    compiler = GeoQueryCompiler()
    executor = GeoQueryExecutor()
    plan = GeoQueryPlan(
        operation="distance",
        target_table="spatial_control_features",
        select_fields=["feature_code", "name", "category", "road_class", "geometry"],
        filters=[
            GeoFilter(field="adcode", operator="eq", value="510116"),
            GeoFilter(field="category", operator="eq", value="highway"),
        ],
        spatial=GeoSpatialClause(geometry=conflict_geom, distance_m=100.0),
        limit=5,
    )
    rows = await executor.execute(compiler.compile(plan))
    print("GEOSQL_NEARBY_HIGHWAYS:", [(r["feature_code"], r["name"], r["road_class"], round(r["distance_m"], 2)) for r in rows])
    assert rows, "Expected at least one highway within 100m of site_conflict"

    # Fetch exact full geometry of reference highway OSM-HW-170481284
    async with db_manager.get_postgres_session() as session:
        ref_row = (
            await session.execute(
                text(
                    "SELECT feature_code, name, ST_AsGeoJSON(geometry)::json "
                    "FROM spatial_control_features WHERE feature_code = 'OSM-HW-170481284'"
                )
            )
        ).first()
    assert ref_row is not None
    road_geom = ref_row[2]

    # 2. Live PostGIS Buffer (30m expressway building control zone per Highway Safety Protection Regulation Art. 11)
    svc = SpatialService()
    buf = await svc.create_buffer(geometry=road_geom, distance_m=30.0)
    print("BUFFER_30M_AREA_M2:", round(buf["area_m2"], 2))
    assert buf["area_m2"] > 0

    # 3. Live PostGIS Overlay on site_conflict (expected ~25% overlap) & site_compliant (expected 0% overlap)
    ov_conflict = await svc.overlay(left={"geometry": conflict_geom}, right={"geometry": buf["geometry"]}, operation="intersection")
    diff_conflict = await svc.overlay(left={"geometry": conflict_geom}, right={"geometry": buf["geometry"]}, operation="difference")
    ov_compliant = await svc.overlay(left={"geometry": compliant_geom}, right={"geometry": buf["geometry"]}, operation="intersection")

    print(
        "CONFLICT_INTERSECTION:",
        {k: round(v, 2) if isinstance(v, float) else v for k, v in ov_conflict.items() if k in ("left_area_m2", "overlap_area_m2", "overlap_ratio_pct", "net_usable_area_m2", "is_overlapping")},
    )
    print(
        "CONFLICT_DIFFERENCE:",
        {k: round(v, 2) if isinstance(v, float) else v for k, v in diff_conflict.items() if k in ("left_area_m2", "net_usable_area_m2", "deducted_area_m2")},
    )
    print(
        "COMPLIANT_INTERSECTION:",
        {k: round(v, 2) if isinstance(v, float) else v for k, v in ov_compliant.items() if k in ("left_area_m2", "overlap_area_m2", "overlap_ratio_pct", "net_usable_area_m2", "is_overlapping")},
    )

    assert ov_conflict["is_overlapping"] is True
    assert 15.0 <= ov_conflict["overlap_ratio_pct"] <= 35.0
    assert ov_compliant["is_overlapping"] is False
    assert ov_compliant["overlap_area_m2"] == 0.0
    print("[LIVE_POSTGIS_MVP1_PASS]")


if __name__ == "__main__":
    asyncio.run(run())
