"""Fetch real public OSM highway/river control features for Chengdu Shuangliu District (510116)
via the official OpenStreetMap 0.6 public map API and generate demo fixtures + idempotent
PostGIS seed SQL for MVP 1.0.

All geographic base data comes strictly from public OpenStreetMap (OSM_PUBLIC),
and test construction sites are explicitly labeled SYNTHETIC_DEMO.
"""

from __future__ import annotations

import json
import math
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = REPO_ROOT / "evals" / "fixtures" / "site_selection_demo"

ADCODE = "510116"  # 成都市双流区
# Compact public OSM 0.6 tiles in Shuangliu District covering Chengdu Ring Expressway,
# Airport Expressway, Chengya Expressway, Jiangan River, and Jinjiang.
OSM_TILES = [
    (103.93, 30.55, 103.96, 30.58),
    (103.96, 30.53, 103.99, 30.56),
]


def fetch_osm_xml_tile(bbox: tuple[float, float, float, float]) -> ET.Element:
    min_lon, min_lat, max_lon, max_lat = bbox
    url = f"https://api.openstreetmap.org/api/0.6/map?bbox={min_lon},{min_lat},{max_lon},{max_lat}"
    req = urllib.request.Request(url, headers={"User-Agent": "GeoRAG-Shuangliu-MVP1/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read()
    print(f"[OSM] Downloaded tile {bbox}: {len(raw):,} bytes")
    return ET.fromstring(raw)


def parse_control_features(roots: list[ET.Element]) -> list[dict[str, Any]]:
    """Extract clean named highway and river LineStrings from OSM XML tiles."""
    nodes: dict[str, tuple[float, float]] = {}
    raw_ways: dict[str, tuple[list[str], dict[str, str]]] = {}

    for root in roots:
        for child in root:
            if child.tag == "node":
                nid = child.attrib["id"]
                nodes[nid] = (round(float(child.attrib["lon"]), 6), round(float(child.attrib["lat"]), 6))
            elif child.tag == "way":
                wid = child.attrib["id"]
                nd_refs = [nd.attrib["ref"] for nd in child.findall("nd")]
                tags = {t.attrib["k"]: t.attrib["v"] for t in child.findall("tag")}
                raw_ways[wid] = (nd_refs, tags)

    highways: list[dict[str, Any]] = []
    rivers: list[dict[str, Any]] = []
    seen_hw_names: dict[str, int] = {}
    seen_rv_names: dict[str, int] = {}

    for wid, (nd_refs, tags) in raw_ways.items():
        coords = [[nodes[r][0], nodes[r][1]] for r in nd_refs if r in nodes]
        if len(coords) < 2:
            continue

        name = (tags.get("name") or tags.get("ref") or "").strip()
        hw_type = tags.get("highway")
        ww_type = tags.get("waterway")

        if hw_type in {"motorway", "trunk", "primary"} and name:
            if seen_hw_names.get(name, 0) >= 3:
                continue
            seen_hw_names[name] = seen_hw_names.get(name, 0) + 1
            road_class = (
                "expressway"
                if hw_type == "motorway"
                else ("national" if hw_type == "trunk" else "provincial")
            )
            highways.append(
                {
                    "feature_code": f"OSM-HW-{wid}",
                    "adcode": ADCODE,
                    "category": "highway",
                    "name": name,
                    "road_class": road_class,
                    "source_dataset": "OSM_PUBLIC",
                    "geometry": {"type": "LineString", "coordinates": coords},
                }
            )
        elif ww_type in {"river", "canal", "stream"} and name:
            if seen_rv_names.get(name, 0) >= 3:
                continue
            seen_rv_names[name] = seen_rv_names.get(name, 0) + 1
            rivers.append(
                {
                    "feature_code": f"OSM-RV-{wid}",
                    "adcode": ADCODE,
                    "category": "river",
                    "name": name,
                    "road_class": None,
                    "source_dataset": "OSM_PUBLIC",
                    "geometry": {"type": "LineString", "coordinates": coords},
                }
            )

    # Prefer expressways & longer segments first
    road_priority = {"expressway": 0, "national": 1, "provincial": 2}
    highways.sort(
        key=lambda f: (road_priority.get(f["road_class"] or "provincial", 9), -len(f["geometry"]["coordinates"]))
    )
    rivers.sort(key=lambda f: -len(f["geometry"]["coordinates"]))
    selected = highways[:14] + rivers[:10]
    if not highways:
        raise RuntimeError("No highway ways found in downloaded OSM tiles.")
    return selected


def build_offset_polygon(
    lon0: float,
    lat0: float,
    lon1: float,
    lat1: float,
    near_offset_m: float,
    far_offset_m: float,
    length_m: float,
) -> list[list[float]]:
    """Construct a rectangular polygon in EPSG:4326 offset perpendicularly from segment (p0 -> p1)."""
    lat_rad = math.radians(lat0)
    m_per_deg_lat = 111320.0
    m_per_deg_lon = 111320.0 * math.cos(lat_rad)

    dx = (lon1 - lon0) * m_per_deg_lon
    dy = (lat1 - lat0) * m_per_deg_lat
    seg_len = math.hypot(dx, dy)
    if seg_len < 1e-6:
        raise ValueError("Degenerate reference segment")

    tx, ty = dx / seg_len, dy / seg_len
    nx, ny = -ty, tx

    cx = (lon0 + lon1) * 0.5
    cy = (lat0 + lat1) * 0.5

    half_l = length_m * 0.5
    corners_m = [
        (-half_l, near_offset_m),
        (half_l, near_offset_m),
        (half_l, far_offset_m),
        (-half_l, far_offset_m),
        (-half_l, near_offset_m),
    ]
    ring = []
    for along, perp in corners_m:
        px_m = along * tx + perp * nx
        py_m = along * ty + perp * ny
        ring.append([round(cx + px_m / m_per_deg_lon, 6), round(cy + py_m / m_per_deg_lat, 6)])
    return ring


def pick_expressway_segment(features: list[dict[str, Any]]) -> tuple[dict[str, Any], list[float], list[float]]:
    expressways = [f for f in features if f["category"] == "highway" and f["road_class"] == "expressway"]
    target = expressways[0] if expressways else features[0]
    coords = target["geometry"]["coordinates"]
    # Choose the longest segment inside the way for clean geometry
    best_idx = 0
    best_dist = -1.0
    for i in range(len(coords) - 1):
        d = math.hypot(coords[i + 1][0] - coords[i][0], coords[i + 1][1] - coords[i][1])
        if d > best_dist:
            best_dist = d
            best_idx = i
    return target, coords[best_idx], coords[best_idx + 1]


def sql_escape(val: str) -> str:
    return val.replace("'", "''")


def write_outputs(features: list[dict[str, Any]]) -> None:
    FIXTURE_DIR.mkdir(parents=True, exist_ok=True)

    # 1. GeoJSON of all Shuangliu OSM control features
    fc = {
        "type": "FeatureCollection",
        "name": "shuangliu_control_features",
        "features": [
            {
                "type": "Feature",
                "properties": {
                    "feature_code": f["feature_code"],
                    "adcode": f["adcode"],
                    "category": f["category"],
                    "name": f["name"],
                    "road_class": f["road_class"],
                    "source_dataset": f["source_dataset"],
                },
                "geometry": f["geometry"],
            }
            for f in features
        ],
    }
    (FIXTURE_DIR / "shuangliu_control_features.geojson").write_text(
        json.dumps(fc, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # 2. Idempotent PostGIS seed SQL
    sql_lines = [
        "-- Seed real public OSM highway/river control features for Chengdu Shuangliu District (adcode=510116)",
        "-- Source: Official OpenStreetMap 0.6 Public Map API (OSM_PUBLIC), EPSG:4326",
        "BEGIN;",
        f"DELETE FROM spatial_control_features WHERE adcode = '{ADCODE}' AND source_dataset = 'OSM_PUBLIC';",
    ]
    for f in features:
        geom_json = sql_escape(json.dumps(f["geometry"], separators=(",", ":")))
        road_class_sql = f"'{sql_escape(f['road_class'])}'" if f["road_class"] else "NULL"
        sql_lines.append(
            "INSERT INTO spatial_control_features "
            "(feature_code, adcode, category, name, road_class, source_dataset, geometry) VALUES ("
            f"'{sql_escape(f['feature_code'])}', '{ADCODE}', '{sql_escape(f['category'])}', "
            f"'{sql_escape(f['name'])}', {road_class_sql}, 'OSM_PUBLIC', "
            f"ST_SetSRID(ST_GeomFromGeoJSON('{geom_json}'), 4326));"
        )
    sql_lines.append("COMMIT;")
    (FIXTURE_DIR / "seed_shuangliu_control_features.sql").write_text(
        "\n".join(sql_lines) + "\n", encoding="utf-8"
    )

    # 3. Synthetic conflict & compliant proposed site polygons anchored to a real Shuangliu expressway
    ref_feature, p0, p1 = pick_expressway_segment(features)
    # Conflict site: offset 5m..105m from expressway centerline (100m deep x 120m wide => ~12,000 m²),
    # so 5m..30m (25m strip => ~25% of parcel area) falls inside the 30m highway building control zone.
    conflict_ring = build_offset_polygon(p0[0], p0[1], p1[0], p1[1], near_offset_m=5.0, far_offset_m=105.0, length_m=120.0)
    conflict_geojson = {
        "type": "FeatureCollection",
        "name": "site_conflict",
        "features": [
            {
                "type": "Feature",
                "properties": {
                    "site_id": "SL-DEMO-CONFLICT-01",
                    "name": "双流区拟建项目地块A（冲突测试样地）",
                    "adcode": ADCODE,
                    "source_dataset": "SYNTHETIC_DEMO",
                    "reference_feature_code": ref_feature["feature_code"],
                    "reference_feature": ref_feature["name"],
                    "expected_rule": "公路安全保护条例第十一条（高速公路建筑控制区>=30m）",
                    "expected_status": "CONFLICT",
                },
                "geometry": {"type": "Polygon", "coordinates": [conflict_ring]},
            }
        ],
    }
    (FIXTURE_DIR / "site_conflict.geojson").write_text(
        json.dumps(conflict_geojson, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # Compliant site: offset 220m..320m from expressway centerline (well outside 30m buffer)
    compliant_ring = build_offset_polygon(p0[0], p0[1], p1[0], p1[1], near_offset_m=220.0, far_offset_m=320.0, length_m=120.0)
    compliant_geojson = {
        "type": "FeatureCollection",
        "name": "site_compliant",
        "features": [
            {
                "type": "Feature",
                "properties": {
                    "site_id": "SL-DEMO-COMPLIANT-01",
                    "name": "双流区拟建项目地块B（合规测试样地）",
                    "adcode": ADCODE,
                    "source_dataset": "SYNTHETIC_DEMO",
                    "reference_feature_code": ref_feature["feature_code"],
                    "reference_feature": ref_feature["name"],
                    "expected_rule": "公路安全保护条例第十一条（高速公路建筑控制区>=30m）",
                    "expected_status": "COMPLIANT",
                },
                "geometry": {"type": "Polygon", "coordinates": [compliant_ring]},
            }
        ],
    }
    (FIXTURE_DIR / "site_compliant.geojson").write_text(
        json.dumps(compliant_geojson, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    hw_count = sum(1 for f in features if f["category"] == "highway")
    rv_count = sum(1 for f in features if f["category"] == "river")
    print(f"[DONE] Saved {len(features)} OSM features (highways={hw_count}, rivers={rv_count}) to {FIXTURE_DIR}")
    print(f"[DONE] Reference expressway: {ref_feature['name']} ({ref_feature['feature_code']}, class={ref_feature['road_class']})")
    print(f"[DONE] Unique highway names: {sorted({f['name'] for f in features if f['category'] == 'highway'})}")
    print(f"[DONE] Unique river names: {sorted({f['name'] for f in features if f['category'] == 'river'})}")


def main() -> None:
    roots = [fetch_osm_xml_tile(tile) for tile in OSM_TILES]
    features = parse_control_features(roots)
    write_outputs(features)


if __name__ == "__main__":
    main()
