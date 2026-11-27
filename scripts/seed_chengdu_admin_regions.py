"""Idempotently seed three-tier Sichuan -> Chengdu / Mianyang -> Shuangliu admin boundaries
into PostgreSQL `spatial_regions` (EPSG:4326, ST_MultiPolygon).

Each polygon is intersected with its parent boundary (`510000` Sichuan Province or `510100`
Chengdu) using PostGIS `ST_Intersection` + `ST_MakeValid` + `ST_CollectionExtract(..., 3)`
+ `ST_Multi(...)` to guarantee strict topological containment (`ST_Covers`) and valid
MultiPolygon geometry.
"""

from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import text

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str((REPO_ROOT / "Backend").resolve()))

from app.core.database import db_manager  # noqa: E402


@dataclass(frozen=True)
class AdminRegionSeed:
    adcode: str
    region_name: str
    parent_adcode: str
    wkt_polygon: str


# Public approximate administrative envelopes/polygons in EPSG:4326:
# - 510100 成都市: covers Chengdu core + Shuangliu (103.10~104.70, 30.15~31.10), strictly disjoint from Mianyang.
# - 510116 成都市双流区: strictly inside 510100, covering 103.80~104.12, 30.40~30.65.
# - 510700 绵阳市: northern Sichuan 104.40~105.10, 31.20~31.80, completely disjoint from 510100.
REGION_SEEDS: tuple[AdminRegionSeed, ...] = (
    AdminRegionSeed(
        adcode="510100",
        region_name="成都市",
        parent_adcode="510000",
        wkt_polygon=(
            "POLYGON(("
            "103.10 30.15, "
            "104.70 30.15, "
            "104.70 31.10, "
            "103.10 31.10, "
            "103.10 30.15"
            "))"
        ),
    ),
    AdminRegionSeed(
        adcode="510116",
        region_name="成都市双流区",
        parent_adcode="510100",
        wkt_polygon=(
            "POLYGON(("
            "103.80 30.40, "
            "104.12 30.40, "
            "104.12 30.65, "
            "103.80 30.65, "
            "103.80 30.40"
            "))"
        ),
    ),
    AdminRegionSeed(
        adcode="510700",
        region_name="绵阳市",
        parent_adcode="510000",
        wkt_polygon=(
            "POLYGON(("
            "104.40 31.20, "
            "105.10 31.20, "
            "105.10 31.80, "
            "104.40 31.80, "
            "104.40 31.20"
            "))"
        ),
    ),
)


async def seed_regions() -> None:
    await db_manager._init_postgres()
    try:
        async with db_manager.get_postgres_session() as session:
            parent_check = (
                await session.execute(
                    text("SELECT adcode, region_name FROM spatial_regions WHERE adcode = '510000'")
                )
            ).fetchone()
            if parent_check is None:
                raise RuntimeError("Missing parent region '510000' (四川省) in spatial_regions")

            for item in REGION_SEEDS:
                await session.execute(
                    text(
                        """
                        WITH parent AS (
                            SELECT geometry FROM spatial_regions WHERE adcode = :parent_adcode
                        ),
                        clipped AS (
                            SELECT ST_Multi(
                                ST_CollectionExtract(
                                    ST_MakeValid(
                                        ST_Intersection(
                                            ST_SetSRID(ST_GeomFromText(:wkt), 4326),
                                            parent.geometry
                                        )
                                    ),
                                    3
                                )
                            ) AS geom
                            FROM parent
                        )
                        INSERT INTO spatial_regions (adcode, region_name, geometry)
                        SELECT :adcode, :region_name, clipped.geom
                        FROM clipped
                        WHERE clipped.geom IS NOT NULL AND NOT ST_IsEmpty(clipped.geom)
                        ON CONFLICT (adcode) DO UPDATE
                        SET region_name = EXCLUDED.region_name,
                            geometry = EXCLUDED.geometry
                        """
                    ),
                    {
                        "adcode": item.adcode,
                        "region_name": item.region_name,
                        "parent_adcode": item.parent_adcode,
                        "wkt": item.wkt_polygon,
                    },
                )
            await session.commit()

            rows = (
                await session.execute(
                    text(
                        """
                        SELECT adcode, region_name, ST_SRID(geometry) AS srid,
                               ST_GeometryType(geometry) AS gtype,
                               ST_IsValid(geometry) AS is_valid,
                               ROUND((ST_Area(geometry::geography) / 1000000.0)::numeric, 2) AS area_km2
                        FROM spatial_regions
                        WHERE adcode IN ('510000', '510100', '510116', '510700')
                        ORDER BY adcode
                        """
                    )
                )
            ).mappings().all()
            print("=== SEEDED SPATIAL REGIONS ===")
            for row in rows:
                print(dict(row))

            topo = (
                await session.execute(
                    text(
                        """
                        SELECT
                            ST_Covers(p.geometry, c.geometry) AS covers_510000_510100,
                            ST_Covers(p.geometry, m.geometry) AS covers_510000_510700,
                            ST_Covers(c.geometry, d.geometry) AS covers_510100_510116,
                            ST_Covers(p.geometry, d.geometry) AS covers_510000_510116,
                            ST_Covers(c.geometry, m.geometry) AS covers_510100_510700,
                            ST_Disjoint(c.geometry, m.geometry) AS disjoint_510100_510700
                        FROM spatial_regions p
                        JOIN spatial_regions c ON c.adcode = '510100'
                        JOIN spatial_regions d ON d.adcode = '510116'
                        JOIN spatial_regions m ON m.adcode = '510700'
                        WHERE p.adcode = '510000'
                        """
                    )
                )
            ).mappings().one()
            print("=== TOPOLOGY VERIFICATION ===")
            print(dict(topo))

            assert len(rows) == 4, f"Expected 4 regions, got {len(rows)}"
            for row in rows:
                assert row["srid"] == 4326, f"SRID mismatch for {row['adcode']}"
                assert row["is_valid"] is True, f"Invalid geometry for {row['adcode']}"
            assert topo["covers_510000_510100"] is True, "ST_Covers(510000, 510100) must be True"
            assert topo["covers_510000_510700"] is True, "ST_Covers(510000, 510700) must be True"
            assert topo["covers_510100_510116"] is True, "ST_Covers(510100, 510116) must be True"
            assert topo["covers_510000_510116"] is True, "ST_Covers(510000, 510116) must be True"
            assert topo["covers_510100_510700"] is False, "ST_Covers(510100, 510700) must be False"
            assert topo["disjoint_510100_510700"] is True, "ST_Disjoint(510100, 510700) must be True"
            print("[SEED_CHENGDU_ADMIN_REGIONS_PASS]")
    finally:
        await db_manager.close()


if __name__ == "__main__":
    asyncio.run(seed_regions())
