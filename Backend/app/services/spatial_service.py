"""
空间分析服务
"""

import json
import logging
import math
import re
from typing import List, Optional, Dict, Any, Sequence
import asyncio

from app.core.database import db_manager
from app.models.spatial_models import (
    Point, Polygon, SpatialQuery, GeocodeRequest,
    GeocodeResponse, ReverseGeocodeRequest, ReverseGeocodeResponse
)

logger = logging.getLogger(__name__)


ALLOWED_GEOMETRY_TYPES = frozenset(
    {
        "Point",
        "MultiPoint",
        "LineString",
        "MultiLineString",
        "Polygon",
        "MultiPolygon",
        "GeometryCollection",
    }
)

MAX_GEOJSON_PAYLOAD_BYTES = 262144  # 256 KB
MAX_OVERLAY_GEOMETRY_BYTES = 262144  # 256 KB


def _escape_like_literal(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _escape_like_prefix(value: str) -> str:
    return f"{_escape_like_literal(value)}%"


def _escape_like_suffix(value: str) -> str:
    return f"%{_escape_like_literal(value)}"


def _escape_like_contains(value: str) -> str:
    return f"%{_escape_like_literal(value)}%"


_ADMIN_SUFFIXES: tuple[str, ...] = (
    "特别行政区",
    "自治区",
    "自治州",
    "自治县",
    "自治旗",
    "市辖区",
    "市区",
    "地区",
    "林区",
    "特区",
    "省",
    "市",
    "盟",
    "区",
    "县",
    "旗",
)

_PARENT_BOUNDARY_SUFFIXES: tuple[str, ...] = (
    "特别行政区",
    "自治区",
    "自治州",
    "市辖区",
    "地区",
    "省",
    "市",
    "盟",
)

_HIERARCHICAL_REGION_SEGMENT_RE = re.compile(
    r".+?(?:特别行政区|自治区|自治州|自治县|自治旗|市辖区|市区|地区|林区|特区|省|市|盟|区|县|旗)"
)
_EXCLUSIVE_EDGE_BASES = frozenset({"right_of_way_edge", "input_geometry_boundary"})
_LINE_GEOMETRY_TYPES = frozenset({"LineString", "MultiLineString"})


def _matches_name_or_suffixed(region_name: str, token: str) -> bool:
    if not token or token in _ADMIN_SUFFIXES:
        return False
    if region_name == token:
        return True
    if region_name.startswith(token):
        rem = region_name[len(token):]
        return rem in _ADMIN_SUFFIXES or rem.endswith(("自治区", "自治州", "自治县", "自治旗"))
    return False


def _matches_leaf_suffix(region_name: str, leaf: str) -> bool:
    if len(leaf) < 2 or leaf in _ADMIN_SUFFIXES:
        return False
    if _matches_name_or_suffixed(region_name, leaf):
        return True
    candidate_tails = [leaf]
    if not any(leaf.endswith(sfx) for sfx in _ADMIN_SUFFIXES):
        candidate_tails.extend(f"{leaf}{sfx}" for sfx in _ADMIN_SUFFIXES)
    for tail in candidate_tails:
        if region_name.endswith(tail) and len(region_name) > len(tail):
            prefix = region_name[:-len(tail)]
            if any(prefix.endswith(psfx) for psfx in _PARENT_BOUNDARY_SUFFIXES):
                return True
    return False


def _adcode_prefixes(rows: Sequence[Dict[str, Any]]) -> list[str]:
    prefixes: list[str] = []
    for pr in rows:
        parent_code = str(pr["adcode"])
        if parent_code.endswith("0000"):
            prefixes.append(parent_code[:2])
        elif parent_code.endswith("00"):
            prefixes.append(parent_code[:4])
        else:
            prefixes.append(parent_code)
    return prefixes


def _dedupe_region_rows(rows: Sequence[Dict[str, Any]]) -> list[Dict[str, Any]]:
    seen: dict[str, Dict[str, Any]] = {}
    for row in rows:
        code = str(row["adcode"])
        if code not in seen:
            seen[code] = {"adcode": row["adcode"], "region_name": row["region_name"]}
    return [seen[k] for k in sorted(seen.keys())]


def _is_line_geometry(geom: Any) -> bool:
    if not isinstance(geom, dict):
        return False
    gtype = geom.get("type")
    if gtype in _LINE_GEOMETRY_TYPES:
        return True
    if gtype == "GeometryCollection":
        geoms = geom.get("geometries")
        return isinstance(geoms, list) and len(geoms) > 0 and all(_is_line_geometry(g) for g in geoms)
    return False


def _validate_coord(coord: Any) -> None:
    if not isinstance(coord, (list, tuple)):
        raise ValueError(f"coordinate must be a list or tuple, got {type(coord).__name__}")
    if len(coord) < 2 or len(coord) > 3:
        raise ValueError(f"coordinate must have 2 or 3 elements [lon, lat, (elev)], got {len(coord)}")
    lon, lat = coord[0], coord[1]
    if isinstance(lon, bool) or isinstance(lat, bool) or not isinstance(lon, (int, float)) or not isinstance(lat, (int, float)):
        raise ValueError("coordinate values must be numeric")
    if not (-180.0 <= lon <= 180.0):
        raise ValueError(f"longitude {lon} out of range [-180, 180]")
    if not (-90.0 <= lat <= 90.0):
        raise ValueError(f"latitude {lat} out of range [-90, 90]")


def validate_geojson_geometry(geometry: Any, _depth: int = 0) -> None:
    """严格校验 GeoJSON 几何体对象的领域契约。

    检验项包括：
    - 字典结构与最大负载大小 (256 KB)
    - 允许的几何类型 (RFC 7946)
    - 递归深度限制 (<= 3)
    - 坐标合法经纬度范围 (lon [-180, 180], lat [-90, 90])
    - 非空坐标
    - 多边形线性环最小点数 (>= 4) 与首尾坐标严格闭合
    - CRS 声明（如存在则仅支持 WGS84 / EPSG:4326）
    """
    if _depth > 3:
        raise ValueError("GeoJSON nesting depth exceeded maximum (3)")
    if not isinstance(geometry, dict):
        raise ValueError(f"GeoJSON geometry must be a dictionary, got {type(geometry).__name__}")

    raw_json = json.dumps(geometry, ensure_ascii=False)
    if len(raw_json.encode("utf-8")) > MAX_GEOJSON_PAYLOAD_BYTES:
        raise ValueError(f"GeoJSON payload exceeds maximum allowed size ({MAX_GEOJSON_PAYLOAD_BYTES} bytes)")

    geom_type = geometry.get("type")
    if not isinstance(geom_type, str) or geom_type not in ALLOWED_GEOMETRY_TYPES:
        raise ValueError(
            f"unsupported or missing GeoJSON geometry type: {geom_type!r}. "
            f"Allowed types: {sorted(ALLOWED_GEOMETRY_TYPES)}"
        )

    crs = geometry.get("crs")
    if crs is not None:
        if isinstance(crs, dict):
            props = crs.get("properties", {})
            name = props.get("name", "") if isinstance(props, dict) else ""
            if name and name.upper() not in {
                "EPSG:4326",
                "URN:OGC:DEF:CRS:OGC:1.3:CRS84",
                "URN:OGC:DEF:CRS:EPSG::4326",
                "CRS84",
            }:
                raise ValueError(f"unsupported CRS: {name!r}. Expected WGS84 (EPSG:4326 / CRS84)")
        else:
            raise ValueError("CRS must be a dictionary")

    if geom_type == "GeometryCollection":
        geometries = geometry.get("geometries")
        if not isinstance(geometries, list) or len(geometries) == 0:
            raise ValueError("GeometryCollection must have a non-empty 'geometries' list")
        for g in geometries:
            validate_geojson_geometry(g, _depth=_depth + 1)
        return

    coords = geometry.get("coordinates")
    if coords is None:
        raise ValueError(f"GeoJSON {geom_type} missing 'coordinates' field")
    if not isinstance(coords, list) or len(coords) == 0:
        raise ValueError(f"GeoJSON {geom_type} coordinates cannot be empty")

    if geom_type == "Point":
        _validate_coord(coords)

    elif geom_type == "MultiPoint":
        for pt in coords:
            _validate_coord(pt)

    elif geom_type == "LineString":
        if len(coords) < 2:
            raise ValueError(f"LineString must contain at least 2 points, got {len(coords)}")
        for pt in coords:
            _validate_coord(pt)

    elif geom_type == "MultiLineString":
        for line in coords:
            if not isinstance(line, list) or len(line) < 2:
                raise ValueError("each line in MultiLineString must contain at least 2 points")
            for pt in line:
                _validate_coord(pt)

    elif geom_type == "Polygon":
        for ring_idx, ring in enumerate(coords):
            if not isinstance(ring, list) or len(ring) < 4:
                raise ValueError(
                    f"Polygon ring {ring_idx} must contain at least 4 coordinates, got {len(ring) if isinstance(ring, list) else 0}"
                )
            for pt in ring:
                _validate_coord(pt)
            if ring[0][0] != ring[-1][0] or ring[0][1] != ring[-1][1]:
                raise ValueError(
                    f"Polygon ring {ring_idx} is not closed: first coordinate {ring[0]} != last coordinate {ring[-1]}"
                )

    elif geom_type == "MultiPolygon":
        for poly_idx, poly in enumerate(coords):
            if not isinstance(poly, list) or len(poly) == 0:
                raise ValueError(f"MultiPolygon polygon {poly_idx} must be a non-empty list of rings")
            for ring_idx, ring in enumerate(poly):
                if not isinstance(ring, list) or len(ring) < 4:
                    raise ValueError(
                        f"MultiPolygon polygon {poly_idx} ring {ring_idx} must contain at least 4 coordinates, got {len(ring) if isinstance(ring, list) else 0}"
                    )
                for pt in ring:
                    _validate_coord(pt)
                if ring[0][0] != ring[-1][0] or ring[0][1] != ring[-1][1]:
                    raise ValueError(
                        f"MultiPolygon polygon {poly_idx} ring {ring_idx} is not closed: first coordinate {ring[0]} != last coordinate {ring[-1]}"
                    )


class RegionResolverError(ValueError):
    """Base exception for administrative region resolution errors."""
    pass


class RegionNotFoundError(RegionResolverError):
    """Raised when an administrative region cannot be found by name or adcode."""
    pass


class RegionAmbiguityError(RegionResolverError):
    """Raised when a region name matches multiple administrative entities (requirement J-07)."""

    def __init__(self, region_name: str, candidates: list[Dict[str, Any]]):
        self.region_name = region_name
        self.candidates = candidates
        candidates_str = ", ".join(
            f"{c.get('region_name', '')} (adcode: {c.get('adcode', '')})"
            for c in candidates
        )
        super().__init__(
            f"Administrative region '{region_name}' is ambiguous. "
            f"Found {len(candidates)} candidates: [{candidates_str}]. "
            f"Please specify a unique adcode or fully qualified administrative name."
        )


class SpatialService:
    """空间分析服务"""

    def __init__(self):
        pass

    async def resolve_region(
        self,
        *,
        adcode: Optional[str] = None,
        region_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Deterministically resolve an administrative region to a verified stable entity (adcode, region_name).
        Guarantees:
        - adcode lookup: verified against spatial_regions;
        - region_name lookup: exact match first; if multiple found, raises RegionAmbiguityError;
          if 0 found, checks prefix/alias match; if multiple found, raises RegionAmbiguityError;
          if 0 found, raises RegionNotFoundError;
        - Prevents silent LIMIT 1 arbitrary resolution (requirement J-07).
        """
        adcode_norm = adcode.strip() if isinstance(adcode, str) else None
        region_name_norm = region_name.strip() if isinstance(region_name, str) else None
        if not adcode_norm and not region_name_norm:
            raise ValueError("Must provide either adcode or region_name for region resolution")

        from sqlalchemy import text

        async with db_manager.get_postgres_session() as session:
            if adcode_norm:
                sql = text("SELECT adcode, region_name FROM spatial_regions WHERE adcode = :adcode")
                rows = (await session.execute(sql, {"adcode": adcode_norm})).mappings().all()
                if not rows:
                    raise RegionNotFoundError(f"Administrative region with adcode '{adcode_norm}' does not exist.")
                return {"adcode": rows[0]["adcode"], "region_name": rows[0]["region_name"]}

            # Exact match
            sql_exact = text(
                "SELECT adcode, region_name FROM spatial_regions WHERE region_name = :region_name ORDER BY adcode ASC"
            )
            rows = (await session.execute(sql_exact, {"region_name": region_name_norm})).mappings().all()
            if len(rows) == 1:
                return {"adcode": rows[0]["adcode"], "region_name": rows[0]["region_name"]}
            if len(rows) > 1:
                candidates = [{"adcode": r["adcode"], "region_name": r["region_name"]} for r in rows]
                raise RegionAmbiguityError(region_name_norm, candidates)

            # Prefix / alias match (e.g. "四川" -> "四川省"), escaping LIKE wildcards
            sql_prefix = text(
                "SELECT adcode, region_name FROM spatial_regions "
                "WHERE region_name LIKE :prefix ESCAPE '\\' ORDER BY adcode ASC"
            )
            prefix_rows = (
                await session.execute(sql_prefix, {"prefix": _escape_like_prefix(region_name_norm)})
            ).mappings().all()
            if len(prefix_rows) == 1:
                return {"adcode": prefix_rows[0]["adcode"], "region_name": prefix_rows[0]["region_name"]}
            if len(prefix_rows) > 1:
                candidates = [{"adcode": r["adcode"], "region_name": r["region_name"]} for r in prefix_rows]
                raise RegionAmbiguityError(region_name_norm, candidates)

            # Hierarchical composite name normalization with full-string coverage & strict parent validation
            normalized_input = re.sub(r"\s+", "", region_name_norm)

            async def _lookup_exact(name: str) -> list[Dict[str, Any]]:
                res = (await session.execute(sql_exact, {"region_name": name})).mappings().all()
                return _dedupe_region_rows(res)

            async def _lookup_like(pattern: str) -> list[Dict[str, Any]]:
                res = (await session.execute(sql_prefix, {"prefix": pattern})).mappings().all()
                return _dedupe_region_rows(res)

            async def _lookup_parent(name: str) -> list[Dict[str, Any]]:
                exact = await _lookup_exact(name)
                if exact:
                    return exact
                if len(name) < 2 or name in _ADMIN_SUFFIXES:
                    return []
                prefixed = await _lookup_like(_escape_like_prefix(name))
                return [
                    r for r in prefixed if _matches_name_or_suffixed(str(r["region_name"]), name)
                ]

            async def _peel_parent_chain(
                text_val: str,
                *,
                require_full_consumption: bool = False,
            ) -> tuple[list[list[Dict[str, Any]]], str]:
                peeled: list[list[Dict[str, Any]]] = []
                remaining = text_val
                for _ in range(3):
                    min_tail = 0 if require_full_consumption else 2
                    max_head = min(len(remaining) - min_tail, 12)
                    if max_head < 2:
                        break
                    matched_step = False
                    for split_len in range(max_head, 1, -1):
                        head = remaining[:split_len]
                        tail = remaining[split_len:]
                        if head in _ADMIN_SUFFIXES:
                            continue
                        if not require_full_consumption and len(tail) < 2:
                            continue
                        parent_rows = await _lookup_parent(head)
                        if not parent_rows:
                            continue
                        if peeled:
                            prev_prefixes = _adcode_prefixes(peeled[-1])
                            compatible = [
                                r
                                for r in parent_rows
                                if any(str(r["adcode"]).startswith(pfx) for pfx in prev_prefixes)
                            ]
                            if not compatible:
                                raise RegionNotFoundError(
                                    f"Administrative region '{region_name_norm}' does not exist (parent '{head}' mismatch)."
                                )
                            parent_rows = compatible
                        peeled.append(parent_rows)
                        remaining = tail
                        matched_step = True
                        break
                    if not matched_step or not remaining:
                        break
                return peeled, remaining

            async def _lookup_leaf_candidates(segments: list[str]) -> list[Dict[str, Any]]:
                if not segments:
                    return []
                # 1. Try composite tails from longest (excluding full input already checked) down to single leaf
                start_idx = 1 if len(segments) >= 2 else 0
                for start in range(start_idx, len(segments)):
                    tail = "".join(segments[start:])
                    if not tail:
                        continue
                    exact = await _lookup_exact(tail)
                    if exact:
                        return exact
                    if len(tail) >= 2 and tail not in _ADMIN_SUFFIXES:
                        prefixed = await _lookup_like(_escape_like_prefix(tail))
                        matched_pref = [
                            r for r in prefixed if _matches_name_or_suffixed(str(r["region_name"]), tail)
                        ]
                        if matched_pref:
                            return matched_pref

                leaf = segments[-1]
                if len(leaf) < 2 or leaf in _ADMIN_SUFFIXES:
                    return []

                # 2. Try composite city+leaf suffix LIKE (e.g. '%成都市双流区') if parent city segment exists
                if len(segments) >= 2:
                    city_leaf = f"{segments[-2]}{leaf}"
                    if any(leaf.endswith(sfx) for sfx in _ADMIN_SUFFIXES):
                        cl_rows = await _lookup_like(_escape_like_suffix(city_leaf))
                    else:
                        cl_rows = await _lookup_like(_escape_like_contains(city_leaf))
                    cl_filtered = [
                        r for r in cl_rows if _matches_leaf_suffix(str(r["region_name"]), leaf)
                    ]
                    if cl_filtered:
                        return cl_filtered

                # 3. Try leaf suffix / contains LIKE (e.g. '%双流区' -> '成都市双流区')
                if any(leaf.endswith(sfx) for sfx in _ADMIN_SUFFIXES):
                    suffix_rows = await _lookup_like(_escape_like_suffix(leaf))
                else:
                    suffix_rows = await _lookup_like(_escape_like_contains(leaf))
                return [
                    r for r in suffix_rows if _matches_leaf_suffix(str(r["region_name"]), leaf)
                ]

            def _filter_by_parent_rows(
                candidates: list[Dict[str, Any]],
                parent_rows: list[Dict[str, Any]],
                parent_label: str,
            ) -> list[Dict[str, Any]]:
                prefixes = _adcode_prefixes(parent_rows)
                matched = [
                    r
                    for r in candidates
                    if any(str(r["adcode"]).startswith(pfx) for pfx in prefixes)
                ]
                if not matched:
                    raise RegionNotFoundError(
                        f"Administrative region '{region_name_norm}' does not exist (parent '{parent_label}' mismatch)."
                    )
                return matched

            hierarchical_segments = _HIERARCHICAL_REGION_SEGMENT_RE.findall(normalized_input)
            if len(hierarchical_segments) >= 2 and "".join(hierarchical_segments) == normalized_input:
                parent_names = hierarchical_segments[:-1]
                leaf_rows = await _lookup_leaf_candidates(hierarchical_segments)

                if leaf_rows:
                    filtered = list(leaf_rows)
                    for parent_name in parent_names:
                        parent_rows = await _lookup_parent(parent_name)
                        if not parent_rows:
                            # Support mixed shorthand parent like "四川成都市" inside "四川成都市双流区"
                            sub_chain, sub_rem = await _peel_parent_chain(
                                parent_name,
                                require_full_consumption=True,
                            )
                            if sub_chain and not sub_rem:
                                for sub_rows in sub_chain:
                                    filtered = _filter_by_parent_rows(filtered, sub_rows, parent_name)
                                continue
                            # Allow composite stored name prefix match only if the candidate itself embeds parent_name
                            embedded = [
                                r
                                for r in filtered
                                if str(r["region_name"]).startswith(parent_name)
                            ]
                            if embedded:
                                filtered = embedded
                                continue
                            raise RegionNotFoundError(
                                f"Administrative region '{region_name_norm}' does not exist (unknown parent '{parent_name}')."
                            )
                        filtered = _filter_by_parent_rows(filtered, parent_rows, parent_name)
                    if len(filtered) == 1:
                        return {"adcode": filtered[0]["adcode"], "region_name": filtered[0]["region_name"]}
                    candidates = [{"adcode": r["adcode"], "region_name": r["region_name"]} for r in filtered]
                    raise RegionAmbiguityError(region_name_norm, candidates)

            # Shorthand / suffix-less composite names (e.g. "四川成都双流", "成都双流", "四川省成都双流区")
            peeled_parents, remaining_leaf = await _peel_parent_chain(
                normalized_input,
                require_full_consumption=False,
            )
            if peeled_parents and len(remaining_leaf) >= 2:
                leaf_rows = await _lookup_leaf_candidates([remaining_leaf])
                if leaf_rows:
                    filtered = list(leaf_rows)
                    for idx, parent_rows in enumerate(peeled_parents):
                        filtered = _filter_by_parent_rows(
                            filtered,
                            parent_rows,
                            str(parent_rows[0]["region_name"]) if parent_rows else f"parent_{idx}",
                        )
                    if len(filtered) == 1:
                        return {"adcode": filtered[0]["adcode"], "region_name": filtered[0]["region_name"]}
                    candidates = [{"adcode": r["adcode"], "region_name": r["region_name"]} for r in filtered]
                    raise RegionAmbiguityError(region_name_norm, candidates)
                raise RegionNotFoundError(f"Administrative region '{region_name_norm}' does not exist.")

            # Single leaf suffix match for composite stored names (e.g. "双流区" / "双流" -> "成都市双流区")
            if len(normalized_input) >= 2 and normalized_input not in _ADMIN_SUFFIXES:
                leaf_rows = await _lookup_leaf_candidates([normalized_input])
                if len(leaf_rows) == 1:
                    return {"adcode": leaf_rows[0]["adcode"], "region_name": leaf_rows[0]["region_name"]}
                if len(leaf_rows) > 1:
                    candidates = [{"adcode": r["adcode"], "region_name": r["region_name"]} for r in leaf_rows]
                    raise RegionAmbiguityError(region_name_norm, candidates)

            raise RegionNotFoundError(f"Administrative region '{region_name_norm}' does not exist.")

    async def _resolve_operand(self, operand: Dict[str, Any]) -> Dict[str, Any]:
        """Resolve region operand to a verified, unambiguous identity before constructing SQL."""
        geometry = operand.get("geometry")
        region = operand.get("region")
        if geometry is not None:
            return operand
        if isinstance(region, dict):
            resolved = await self.resolve_region(
                adcode=region.get("adcode"),
                region_name=region.get("region_name"),
            )
            return {
                **operand,
                "region": {
                    **region,
                    "adcode": resolved["adcode"],
                    "region_name": resolved["region_name"],
                },
            }
        return operand

    @staticmethod
    def _operand_sql(prefix: str, operand: Dict[str, Any]) -> tuple[str, Dict[str, Any]]:
        geometry = operand.get("geometry")
        region = operand.get("region")
        if geometry is not None:
            validate_geojson_geometry(geometry)
            return (
                f"ST_SetSRID(ST_GeomFromGeoJSON(:{prefix}_geometry), 4326)",
                {f"{prefix}_geometry": json.dumps(geometry, ensure_ascii=False)},
            )
        if isinstance(region, dict):
            if region.get("adcode"):
                return (
                    f"(SELECT geometry FROM spatial_regions WHERE adcode = :{prefix}_adcode)",
                    {f"{prefix}_adcode": str(region["adcode"])},
                )
            if region.get("region_name"):
                return (
                    f"(SELECT geometry FROM spatial_regions WHERE region_name = :{prefix}_region_name)",
                    {f"{prefix}_region_name": str(region["region_name"])},
                )
        raise ValueError("invalid spatial operand")

    async def query_relation(
        self,
        *,
        left: Dict[str, Any],
        right: Dict[str, Any],
        relation: str,
    ) -> Dict[str, Any]:
        relation_functions = {
            "intersects": "ST_Intersects",
            "within": "ST_Within",
            "contains": "ST_Contains",
            "overlaps": "ST_Overlaps",
            "disjoint": "ST_Disjoint",
            "touches": "ST_Touches",
        }
        function = relation_functions.get(relation)
        if function is None:
            raise ValueError(f"unsupported spatial relation: {relation}")
        left = await self._resolve_operand(left)
        right = await self._resolve_operand(right)
        left_sql, left_params = self._operand_sql("left", left)
        right_sql, right_params = self._operand_sql("right", right)
        from sqlalchemy import text

        sql = text(
            f"""
            WITH operands AS (
                SELECT {left_sql} AS left_geom, {right_sql} AS right_geom
            )
            SELECT
                left_geom IS NOT NULL AS left_found,
                right_geom IS NOT NULL AS right_found,
                CASE WHEN left_geom IS NULL OR right_geom IS NULL
                    THEN NULL ELSE {function}(left_geom, right_geom) END AS result
            FROM operands
            """
        )
        async with db_manager.get_postgres_session() as session:
            row = (await session.execute(sql, {**left_params, **right_params})).mappings().one()
        if not row["left_found"] or not row["right_found"]:
            raise ValueError("spatial operand was not found")
        return {"operation": "relation", "relation": relation, "result": bool(row["result"])}

    async def overlay(
        self,
        *,
        left: Dict[str, Any],
        right: Dict[str, Any],
        operation: str,
    ) -> Dict[str, Any]:
        overlay_functions = {
            "intersection": "ST_Intersection",
            "union": "ST_Union",
            "difference": "ST_Difference",
        }
        function = overlay_functions.get(operation)
        if function is None:
            raise ValueError(f"unsupported spatial overlay: {operation}")
        left = await self._resolve_operand(left)
        right = await self._resolve_operand(right)
        left_sql, left_params = self._operand_sql("left", left)
        right_sql, right_params = self._operand_sql("right", right)
        from sqlalchemy import text

        sql = text(
            f"""
            WITH operands AS (
                SELECT {left_sql} AS left_geom, {right_sql} AS right_geom
            ), result AS (
                SELECT left_geom, right_geom,
                    CASE WHEN left_geom IS NULL OR right_geom IS NULL
                        THEN NULL ELSE {function}(left_geom, right_geom) END AS result_geom
                FROM operands
            )
            SELECT
                left_geom IS NOT NULL AS left_found,
                right_geom IS NOT NULL AS right_found,
                CASE WHEN left_geom IS NULL OR ST_IsEmpty(left_geom) THEN 0
                    ELSE ST_Area(left_geom::geography) END AS left_area_m2,
                CASE WHEN right_geom IS NULL OR ST_IsEmpty(right_geom) THEN 0
                    ELSE ST_Area(right_geom::geography) END AS right_area_m2,
                CASE WHEN result_geom IS NULL THEN NULL ELSE ST_GeometryType(result_geom) END AS geom_type,
                CASE WHEN result_geom IS NULL OR ST_IsEmpty(result_geom) THEN 0
                    ELSE ST_NPoints(result_geom) END AS n_points,
                CASE WHEN result_geom IS NULL OR ST_IsEmpty(result_geom) THEN 0
                    ELSE ST_Area(result_geom::geography) END AS area_m2,
                CASE WHEN result_geom IS NULL THEN NULL
                    ELSE json_build_array(ST_XMin(result_geom), ST_YMin(result_geom), ST_XMax(result_geom), ST_YMax(result_geom))
                END AS bbox,
                CASE
                    WHEN result_geom IS NULL THEN NULL
                    WHEN ST_NPoints(result_geom) > 500 THEN ST_AsGeoJSON(ST_SimplifyPreserveTopology(result_geom, 0.00001))::json
                    ELSE ST_AsGeoJSON(result_geom)::json
                END AS geometry
            FROM result
            """
        )
        async with db_manager.get_postgres_session() as session:
            row = (await session.execute(sql, {**left_params, **right_params})).mappings().one()
        if not row["left_found"] or not row["right_found"]:
            raise ValueError("spatial operand was not found")

        n_points = int(row.get("n_points") or 0)
        geom = row.get("geometry")
        geom_type = row.get("geom_type")
        bbox = row.get("bbox")
        left_area_m2 = float(row.get("left_area_m2") or 0.0)
        area_m2 = float(row.get("area_m2") or 0.0)

        geometry_truncated = False
        geometry_truncation_notice: Optional[str] = None
        if geom is not None:
            geom_str = json.dumps(geom, ensure_ascii=False) if not isinstance(geom, str) else geom
            geom_bytes = len(geom_str.encode("utf-8"))
            if geom_bytes > MAX_OVERLAY_GEOMETRY_BYTES:
                geom = None
                geometry_truncated = True
                geometry_truncation_notice = (
                    f"Overlay geometry exceeded {MAX_OVERLAY_GEOMETRY_BYTES} bytes "
                    f"({geom_bytes} bytes) and was omitted from the payload; "
                    "area metrics and bbox remain authoritative."
                )

        payload: Dict[str, Any] = {
            "operation": operation,
            "geometry_type": geom_type,
            "area_m2": area_m2,
            "left_area_m2": left_area_m2,
            "bbox": bbox,
            "point_count": n_points,
            "is_simplified": n_points > 500,
            "geometry_truncated": geometry_truncated,
            "geometry": geom,
        }
        if geometry_truncated and geometry_truncation_notice is not None:
            payload["geometry_truncation_notice"] = geometry_truncation_notice

        if operation == "intersection":
            overlap_area_m2 = area_m2
            overlap_ratio_pct = (
                round((overlap_area_m2 / left_area_m2) * 100.0, 2)
                if left_area_m2 > 0.0
                else 0.0
            )
            net_usable_area_m2 = max(0.0, left_area_m2 - overlap_area_m2)
            payload.update(
                {
                    "overlap_area_m2": overlap_area_m2,
                    "overlap_ratio_pct": overlap_ratio_pct,
                    "net_usable_area_m2": net_usable_area_m2,
                    "is_overlapping": overlap_area_m2 > 0.0,
                }
            )
        elif operation == "difference":
            net_usable_area_m2 = area_m2
            deducted_area_m2 = max(0.0, left_area_m2 - net_usable_area_m2)
            payload.update(
                {
                    "net_usable_area_m2": net_usable_area_m2,
                    "deducted_area_m2": deducted_area_m2,
                }
            )

        return payload

    async def geocode(self, request: GeocodeRequest) -> GeocodeResponse:
        """地理编码（地址转坐标）"""
        raise NotImplementedError("Authoritative geocoding provider is not configured")

    async def reverse_geocode(self, request: ReverseGeocodeRequest) -> ReverseGeocodeResponse:
        """逆地理编码（坐标转地址）"""
        raise NotImplementedError("Authoritative reverse geocoding provider is not configured")

    async def spatial_query(self, query: SpatialQuery) -> List[Dict[str, Any]]:
        """空间查询"""
        raise NotImplementedError("Authoritative spatial query provider is not implemented; use query_relation or overlay")

    async def calculate_distance(
        self,
        point1: List[float],
        point2: List[float],
    ) -> float:
        """
        计算两点间球面距离（米）

        Args:
            point1: 第一个点 [经度, 纬度]
            point2: 第二个点 [经度, 纬度]

        Returns:
            距离（米）
        """
        try:
            from math import atan2, cos, radians, sin, sqrt

            R = 6371000  # 地球半径（米）

            lat1_rad = radians(point1[1])
            lon1_rad = radians(point1[0])
            lat2_rad = radians(point2[1])
            lon2_rad = radians(point2[0])

            dlon = lon2_rad - lon1_rad
            dlat = lat2_rad - lat1_rad

            a = sin(dlat / 2) ** 2 + cos(lat1_rad) * cos(lat2_rad) * sin(dlon / 2) ** 2
            c = 2 * atan2(sqrt(a), sqrt(1 - a))

            distance = R * c
            return distance

        except Exception as e:
            logger.error(f"计算距离失败: {e}")
            raise

    async def create_buffer(
        self,
        center: Optional[List[float]] = None,
        distance: Optional[float] = None,
        *,
        geometry: Optional[Dict[str, Any]] = None,
        geometries: Optional[Sequence[Dict[str, Any]]] = None,
        distance_m: Optional[float] = None,
        half_width_m: float = 0.0,
        boundary_basis: Optional[str] = None,
    ) -> Dict[str, Any]:
        """基于 PostGIS 真实地理坐标系 (geography) 计算米级缓冲区。

        - 传入 `center` 时保持向后兼容，直接返回缓冲区 GeoJSON 几何体；
        - 传入 `geometry`（Point/LineString/Polygon 等）时返回结构化结果，含 `geometry`、`distance_m`、`half_width_m`、`effective_distance_m`、`boundary_basis`、`area_m2`、`bbox`；
        - 传入 `geometries`（多条同类管控要素）时先在 PostGIS 中 `ST_Union` 聚合后再做测地缓冲，并返回 `source_feature_count`。
        """
        provided_targets = sum(x is not None for x in (center, geometry, geometries))
        if provided_targets != 1:
            raise ValueError("create_buffer requires exactly one of center, geometry, or geometries")

        effective_distance = distance_m if distance_m is not None else distance
        if effective_distance is None:
            raise ValueError("buffer distance must be positive")
        dist_val = float(effective_distance)
        if not math.isfinite(dist_val) or dist_val <= 0:
            raise ValueError("buffer distance must be positive and finite")
        half_width_val = float(half_width_m or 0.0)
        if not math.isfinite(half_width_val) or half_width_val < 0 or half_width_val > 100.0:
            raise ValueError("half_width_m must be a finite number between 0 and 100 meters")
        resolved_basis = (
            str(boundary_basis).strip()
            if isinstance(boundary_basis, str) and boundary_basis.strip()
            else ("centerline_with_half_width" if half_width_val > 0 else "input_geometry_boundary")
        )
        if half_width_val > 0:
            if center is not None:
                raise ValueError("half_width_m is not applicable to point center buffers")
            if resolved_basis in _EXCLUSIVE_EDGE_BASES:
                raise ValueError(f"half_width_m > 0 conflicts with boundary_basis='{resolved_basis}'")
            if geometry is not None and not _is_line_geometry(geometry):
                raise ValueError("half_width_m > 0 is only supported for LineString/MultiLineString geometries")
            if geometries is not None and not all(_is_line_geometry(item) for item in geometries):
                raise ValueError("half_width_m > 0 is only supported for LineString/MultiLineString geometries")
        total_radius_m = dist_val + half_width_val

        from sqlalchemy import text

        if geometries is not None:
            geom_list = list(geometries)
            if not geom_list:
                raise ValueError("geometries must be a non-empty sequence")
            geom_exprs: List[str] = []
            params: Dict[str, Any] = {"distance": total_radius_m}
            for idx, item in enumerate(geom_list):
                validate_geojson_geometry(item)
                param_name = f"geojson_{idx}"
                geom_exprs.append(f"ST_SetSRID(ST_GeomFromGeoJSON(:{param_name}), 4326)")
                params[param_name] = json.dumps(item, ensure_ascii=False)
            union_expr = f"ST_Union(ARRAY[{', '.join(geom_exprs)}])"
            sql = text(
                f"""
                WITH buf AS (
                    SELECT ST_Buffer(
                        ({union_expr})::geography,
                        :distance
                    )::geometry AS geom
                )
                SELECT
                    ST_AsGeoJSON(geom)::json AS geometry,
                    CASE WHEN geom IS NULL OR ST_IsEmpty(geom) THEN 0
                        ELSE ST_Area(geom::geography) END AS area_m2,
                    CASE WHEN geom IS NULL THEN NULL
                        ELSE json_build_array(ST_XMin(geom), ST_YMin(geom), ST_XMax(geom), ST_YMax(geom))
                    END AS bbox
                FROM buf
                """
            )
            async with db_manager.get_postgres_session() as session:
                row = (await session.execute(sql, params)).mappings().one()
            geom = row.get("geometry")
            if geom is None:
                raise RuntimeError("failed to generate buffer geometry")
            return {
                "operation": "buffer",
                "geometry": geom,
                "distance_m": dist_val,
                "half_width_m": half_width_val,
                "effective_distance_m": total_radius_m,
                "boundary_basis": resolved_basis,
                "area_m2": float(row.get("area_m2") or 0.0),
                "bbox": row.get("bbox"),
                "source_feature_count": len(geom_list),
            }

        if geometry is not None:
            validate_geojson_geometry(geometry)
            sql = text(
                """
                WITH buf AS (
                    SELECT ST_Buffer(
                        ST_SetSRID(ST_GeomFromGeoJSON(:geojson), 4326)::geography,
                        :distance
                    )::geometry AS geom
                )
                SELECT
                    ST_AsGeoJSON(geom)::json AS geometry,
                    CASE WHEN geom IS NULL OR ST_IsEmpty(geom) THEN 0
                        ELSE ST_Area(geom::geography) END AS area_m2,
                    CASE WHEN geom IS NULL THEN NULL
                        ELSE json_build_array(ST_XMin(geom), ST_YMin(geom), ST_XMax(geom), ST_YMax(geom))
                    END AS bbox
                FROM buf
                """
            )
            async with db_manager.get_postgres_session() as session:
                row = (
                    await session.execute(
                        sql,
                        {
                            "geojson": json.dumps(geometry, ensure_ascii=False),
                            "distance": total_radius_m,
                        },
                    )
                ).mappings().one()
            geom = row.get("geometry")
            if geom is None:
                raise RuntimeError("failed to generate buffer geometry")
            return {
                "operation": "buffer",
                "geometry": geom,
                "distance_m": dist_val,
                "half_width_m": half_width_val,
                "effective_distance_m": total_radius_m,
                "boundary_basis": resolved_basis,
                "area_m2": float(row.get("area_m2") or 0.0),
                "bbox": row.get("bbox"),
            }

        assert center is not None
        if len(center) < 2:
            raise ValueError("center must contain [lon, lat]")
        lon, lat = float(center[0]), float(center[1])
        if not (-180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0):
            raise ValueError(f"center coordinates out of bounds: [{lon}, {lat}]")

        sql = text(
            """
            SELECT ST_AsGeoJSON(
                ST_Buffer(ST_SetSRID(ST_Point(:lon, :lat), 4326)::geography, :distance)::geometry
            )::json AS geometry
            """
        )
        async with db_manager.get_postgres_session() as session:
            row = (await session.execute(sql, {"lon": lon, "lat": lat, "distance": dist_val})).mappings().one()
        geom = row.get("geometry")
        if geom is None:
            raise RuntimeError("failed to generate buffer geometry")
        return geom

    async def spatial_analysis(
        self,
        geometry1: Dict[str, Any],
        geometry2: Dict[str, Any],
        analysis_type: str = "intersection",
    ) -> Dict[str, Any]:
        """空间分析（已收敛至 query_relation 与 overlay）"""
        raise NotImplementedError("Authoritative spatial_analysis is not implemented; use query_relation or overlay")

    async def get_provinces(self, simplify_tolerance: float = 0.001) -> Dict[str, Any]:
        """
        获取所有省级行政区划数据（GeoJSON FeatureCollection格式）

        使用PostGIS的ST_AsGeoJSON和ST_Simplify函数查询spatial_regions表
        返回符合GeoJSON标准的FeatureCollection，前端可直接解析

        Args:
            simplify_tolerance: 几何简化容差（度），0表示不简化

        Returns:
            GeoJSON FeatureCollection字典
        """
        try:
            async with db_manager.get_postgres_session() as session:
                sql = """
                    SELECT json_build_object(
                        'type', 'FeatureCollection',
                        'features', COALESCE(json_agg(feature), '[]'::json)
                    ) AS feature_collection
                    FROM (
                        SELECT json_build_object(
                            'type', 'Feature',
                            'id', id,
                            'properties', json_build_object(
                                'adcode', adcode,
                                'region_name', region_name
                            ),
                            'geometry', CASE
                                WHEN :simplify > 0 THEN ST_AsGeoJSON(ST_Simplify(geometry, :simplify))::json
                                ELSE ST_AsGeoJSON(geometry)::json
                            END
                        ) AS feature
                        FROM spatial_regions
                        WHERE geometry IS NOT NULL
                        ORDER BY adcode
                    ) AS features
                """

                from sqlalchemy import text
                result = await session.execute(text(sql), {"simplify": simplify_tolerance})
                row = result.fetchone()

                if row is None or row[0] is None:
                    logger.warning("未找到行政区划数据，返回空FeatureCollection")
                    return {
                        "type": "FeatureCollection",
                        "features": []
                    }

                feature_collection = row[0]
                if "features" not in feature_collection:
                    feature_collection["features"] = []

                logger.info(f"成功获取 {len(feature_collection.get('features', []))} 个行政区划要素")
                return feature_collection

        except Exception as e:
            logger.error(f"获取行政区划数据失败: {e}")
            raise RuntimeError(f"获取行政区划数据失败: {e}") from e
