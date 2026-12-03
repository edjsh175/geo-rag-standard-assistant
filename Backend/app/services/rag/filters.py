"""Metadata and spatial filters for RAG search results."""

from __future__ import annotations

import json
import logging
import math
import re
from typing import Any, Iterable, Optional

from shapely.geometry import shape
from shapely.geometry.base import BaseGeometry
from shapely.ops import nearest_points
from sqlalchemy import text

from app.core.database import db_manager
from app.models.search_models import DocumentResult, MetadataFilter, SpatialFilter
from app.services.rag.text_utils import (
    ADCODE_PREFIXES,
    REGION_STANDARD_PREFIXES,
    extract_region_prefixes,
    normalize_standard_code,
    region_aliases,
)


def haversine_distance_meters(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    """Great-circle distance in meters between two WGS84 coordinates (requirement J-10)."""
    r = 6371000.0  # Earth radius in meters
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)
    a = (
        math.sin(delta_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
    return r * c

logger = logging.getLogger(__name__)

_SQL_ALIAS_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

_POLICY_CUSTOM_COLUMN_MAP: dict[str, str] = {
    "category": "category",
    "charge_unit": "charge_unit",
    "chinese_name": "chinese_name",
    "document_name": "document_name",
    "draft_unit": "draft_unit",
    "english_name": "english_name",
    "implement_date": "implement_date",
    "keyword": "keyword",
    "release_date": "release_date",
    "release_unit": "release_unit",
    "standard_code": "standard_code",
    "standard_status": "standard_status",
}

ALLOWED_CUSTOM_FILTER_KEYS = {
    "category",
    "charge_unit",
    "chinese_name",
    "city",
    "document_name",
    "document_type",
    "draft_unit",
    "english_name",
    "file_type",
    "implement_date",
    "keyword",
    "keywords",
    "province",
    "region",
    "release_date",
    "release_unit",
    "source",
    "standard_code",
    "standard_status",
    "type",
    "year",
}


class RagFilterEngine:
    """Apply metadata and spatial constraints without exposing arbitrary SQL."""

    def apply_metadata_filter(
        self,
        results: list[DocumentResult],
        metadata_filter: MetadataFilter,
    ) -> list[DocumentResult]:
        filtered_results: list[DocumentResult] = []
        for result in results:
            metadata = {
                **result.metadata,
                "file_type": result.file_type,
                "_content": result.content,
                "_title": result.title,
            }
            if self.matches_metadata_filter(metadata, metadata_filter):
                result.metadata["metadata_filter_match"] = True
                filtered_results.append(result)
        return filtered_results

    def matches_metadata_filter(
        self,
        metadata: dict[str, Any],
        filter_: MetadataFilter,
    ) -> bool:
        if filter_.document_type and not self._field_matches(
            metadata,
            ("document_type", "file_type", "category", "type"),
            filter_.document_type,
        ):
            return False

        if filter_.source and not self._field_matches(
            metadata,
            ("source", "release_unit", "charge_unit", "draft_unit"),
            filter_.source,
        ):
            return False

        if filter_.year is not None and not self._year_matches(metadata, filter_.year):
            return False

        if filter_.region and not self._region_matches(metadata, filter_.region):
            return False

        if filter_.keywords and not self._keywords_match(metadata, filter_.keywords):
            return False

        for key, expected in (filter_.custom_filters or {}).items():
            if key not in ALLOWED_CUSTOM_FILTER_KEYS:
                logger.warning("Ignoring unsafe custom metadata filter key: %s", key)
                return False
            if not self._field_matches(metadata, (key,), expected):
                return False

        return True

    async def apply_spatial_filter(
        self,
        results: list[DocumentResult],
        spatial_filter: SpatialFilter,
    ) -> list[DocumentResult]:
        query_geometry = self._coerce_geometry(spatial_filter.geometry)
        if query_geometry is None:
            logger.warning("Invalid spatial filter geometry; returning no results")
            return []

        geometry_candidates: list[DocumentResult] = []
        geometry_matches: list[DocumentResult] = []
        for result in results:
            result_geometry = self._result_geometry(result)
            if result_geometry is None:
                continue
            geometry_candidates.append(result)
            if self._matches_spatial_relation(result_geometry, query_geometry, spatial_filter):
                result.metadata["spatial_filter_match"] = True
                result.metadata["spatial_filter_source"] = "document_geometry"
                result.metadata["spatial_filter_type"] = "geometry_spatial_filter"
                geometry_matches.append(result)

        if geometry_candidates:
            return geometry_matches

        region_prefixes = await self.get_region_prefixes_for_geometry(spatial_filter)
        if not region_prefixes:
            return []

        prefix_matches: list[DocumentResult] = []
        for result in results:
            standard_code = self._normalize_standard_code(
                str(result.metadata.get("standard_code", ""))
            )
            if any(standard_code.startswith(prefix.lower()) for prefix in region_prefixes):
                result.metadata["spatial_filter_match"] = True
                result.metadata["spatial_filter_source"] = "region_prefix"
                result.metadata["spatial_filter_type"] = "region_standard_scope_filter"
                prefix_matches.append(result)
        return prefix_matches

    async def get_region_prefixes_for_geometry(self, spatial_filter: SpatialFilter) -> set[str]:
        if not db_manager.postgres_sessionmaker or not spatial_filter.geometry:
            return set()

        try:
            geometry_json = json.dumps(spatial_filter.geometry, ensure_ascii=False)
            relation = (spatial_filter.spatial_relation or "intersects").lower()
            distance = spatial_filter.distance or 0
            if relation == "near":
                predicate = """
                    ST_DWithin(
                        geometry::geography,
                        ST_SetSRID(ST_GeomFromGeoJSON(:geometry), 4326)::geography,
                        :distance
                    )
                """
            elif relation == "within":
                predicate = "ST_Within(geometry, ST_SetSRID(ST_GeomFromGeoJSON(:geometry), 4326))"
            elif relation == "contains":
                predicate = "ST_Contains(geometry, ST_SetSRID(ST_GeomFromGeoJSON(:geometry), 4326))"
            else:
                predicate = "ST_Intersects(geometry, ST_SetSRID(ST_GeomFromGeoJSON(:geometry), 4326))"

            sql = text(
                f"""
                SELECT adcode, region_name
                FROM spatial_regions
                WHERE geometry IS NOT NULL
                  AND {predicate}
                """
            )
            async with db_manager.get_postgres_session() as session:
                result = await session.execute(
                    sql,
                    {"geometry": geometry_json, "distance": distance},
                )
                rows = result.mappings().all()
        except Exception as exc:
            logger.warning("Spatial region lookup failed: %s", exc)
            return set()

        prefixes: set[str] = set()
        for row in rows:
            prefixes.update(self.get_region_prefixes_for_text(str(row.get("region_name") or "")))
            prefixes.update(self.get_region_prefixes_for_text(str(row.get("adcode") or "")))
        return prefixes

    async def spatial_search(self, spatial_query: str, top_k: int) -> list[DocumentResult]:
        prefixes = self.get_region_prefixes_for_text(spatial_query)
        if not prefixes:
            prefixes = await self._lookup_region_prefixes_by_text(spatial_query)
        if not prefixes or not db_manager.postgres_sessionmaker:
            return []

        conditions = []
        params: dict[str, Any] = {"limit": top_k}
        for index, prefix in enumerate(sorted(prefixes)):
            name = f"prefix_{index}"
            params[name] = f"{prefix}%"
            conditions.append(f"standard_code ILIKE :{name}")

        sql = text(
            f"""
            SELECT id, standard_code, document_name, content
            FROM policy_chunks
            WHERE {" OR ".join(conditions)}
            ORDER BY document_name, id
            LIMIT :limit
            """
        )
        try:
            async with db_manager.get_postgres_session() as session:
                result = await session.execute(sql, params)
                rows = result.fetchall()
        except Exception as exc:
            logger.warning("Spatial search failed: %s", exc)
            return []

        from datetime import datetime

        return [
            DocumentResult(
                id=row.id,
                title=row.document_name,
                content=row.content or "",
                similarity=0.7,
                metadata={
                    "chunk_id": str(row.id),
                    "standard_code": row.standard_code,
                    "document_name": row.document_name,
                    "match_type": "region_standard_scope",
                    "spatial_filter_match": True,
                    "spatial_filter_source": "region_prefix",
                    "spatial_filter_type": "region_standard_scope_filter",
                },
                spatial_info=None,
                file_type="unknown",
                file_size=0,
                upload_time=datetime.now(),
                source_url=None,
            )
            for row in rows
        ]

    async def region_standard_scope_search(self, spatial_query: str, top_k: int) -> list[DocumentResult]:
        """requirement J-11: Explicit semantic alias for administrative regional standard prefix lookup."""
        return await self.spatial_search(spatial_query, top_k)

    def get_region_prefixes_for_text(self, value: str) -> set[str]:
        return extract_region_prefixes(value)

    async def _lookup_region_prefixes_by_text(self, spatial_query: str) -> set[str]:
        if not db_manager.postgres_sessionmaker:
            return set()
        try:
            sql = text(
                """
                SELECT adcode, region_name
                FROM spatial_regions
                WHERE adcode ILIKE :query
                   OR region_name ILIKE :query
                LIMIT 10
                """
            )
            async with db_manager.get_postgres_session() as session:
                result = await session.execute(sql, {"query": f"%{spatial_query}%"})
                rows = result.mappings().all()
        except Exception as exc:
            logger.warning("Spatial text lookup failed: %s", exc)
            return set()

        prefixes: set[str] = set()
        for row in rows:
            prefixes.update(self.get_region_prefixes_for_text(str(row.get("region_name") or "")))
            prefixes.update(self.get_region_prefixes_for_text(str(row.get("adcode") or "")))
        return prefixes

    def _field_matches(
        self,
        metadata: dict[str, Any],
        keys: Iterable[str],
        expected: Any,
    ) -> bool:
        expected_values = self._as_values(expected)
        actual_values: list[str] = []
        for key in keys:
            actual_values.extend(self._as_values(metadata.get(key)))
        if not expected_values:
            return True
        if not actual_values:
            return False
        return any(
            expected_value in actual_value
            for expected_value in expected_values
            for actual_value in actual_values
        )

    def _year_matches(self, metadata: dict[str, Any], expected_year: int) -> bool:
        year_text = str(expected_year)
        for key in ("year", "release_date", "implement_date", "publish_date"):
            value = metadata.get(key)
            if value is None:
                continue
            years = re.findall(r"\d{4}", str(value))
            if year_text in years or self._normalize_text(str(value)) == year_text:
                return True
        return False

    def _region_matches(self, metadata: dict[str, Any], region: str) -> bool:
        prefixes = self.get_region_prefixes_for_text(region)
        standard_code = self._normalize_standard_code(str(metadata.get("standard_code", "")))
        if prefixes and any(standard_code.startswith(prefix.lower()) for prefix in prefixes):
            return True

        region_values = [
            metadata.get("region"),
            metadata.get("province"),
            metadata.get("city"),
            metadata.get("document_name"),
            metadata.get("_title"),
            metadata.get("_content"),
        ]
        expected_aliases = self._region_aliases(region)
        haystack = self._normalize_text(" ".join(str(value or "") for value in region_values))
        return any(alias and alias in haystack for alias in expected_aliases)

    def _keywords_match(self, metadata: dict[str, Any], keywords: list[str]) -> bool:
        haystack = self._normalize_text(" ".join(self._stringify(value) for value in metadata.values()))
        return all(self._normalize_text(keyword) in haystack for keyword in keywords)

    def _result_geometry(self, result: DocumentResult) -> Optional[BaseGeometry]:
        spatial_info = result.spatial_info or {}
        geometry_payload = spatial_info.get("geometry")
        if not geometry_payload:
            nested_spatial = result.metadata.get("spatial_metadata") or result.metadata.get("spatial_info") or {}
            geometry_payload = nested_spatial.get("geometry") if isinstance(nested_spatial, dict) else None
        return self._coerce_geometry(geometry_payload)

    def _coerce_geometry(self, geometry_payload: Any) -> Optional[BaseGeometry]:
        if not geometry_payload:
            return None
        try:
            geometry = shape(geometry_payload)
            if geometry.is_empty or not geometry.is_valid:
                return None
            return geometry
        except Exception:
            return None

    def _matches_spatial_relation(
        self,
        result_geometry: BaseGeometry,
        query_geometry: BaseGeometry,
        spatial_filter: SpatialFilter,
    ) -> bool:
        relation = (spatial_filter.spatial_relation or "intersects").lower()
        if relation == "within":
            return result_geometry.within(query_geometry)
        if relation == "contains":
            return result_geometry.contains(query_geometry)
        if relation == "near":
            max_distance_meters = spatial_filter.distance or 0
            if max_distance_meters <= 0:
                return False
            # requirement J-10: Geodesic great-circle distance on WGS84 sphere replacing flat 111,320m/deg approximation
            p1, p2 = nearest_points(result_geometry, query_geometry)
            return haversine_distance_meters(p1.x, p1.y, p2.x, p2.y) <= max_distance_meters
        if relation == "overlaps":
            return result_geometry.overlaps(query_geometry)
        if relation == "disjoint":
            return result_geometry.disjoint(query_geometry)
        return result_geometry.intersects(query_geometry)

    def _as_values(self, value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, (list, tuple, set)):
            return [self._normalize_text(str(item)) for item in value if item is not None]
        return [self._normalize_text(str(value))]

    def _stringify(self, value: Any) -> str:
        if isinstance(value, (dict, list, tuple, set)):
            return json.dumps(value, ensure_ascii=False)
        return str(value or "")

    def _normalize_text(self, value: str) -> str:
        return re.sub(r"\s+", "", value or "").lower()

    def _normalize_standard_code(self, value: str) -> str:
        return normalize_standard_code(value)

    def _region_aliases(self, name: str) -> list[str]:
        return region_aliases(name)

    def build_policy_sql_predicates(
        self,
        metadata_filter: Optional[MetadataFilter] = None,
        region_prefixes: Optional[Iterable[str]] = None,
        *,
        alias: str = "policy_chunks",
    ) -> tuple[str, dict[str, Any]]:
        """Build safe parameterized SQL WHERE fragments for ``policy_chunks``."""
        if not _SQL_ALIAS_RE.fullmatch(alias):
            raise ValueError("invalid SQL alias")

        clauses: list[str] = []
        params: dict[str, Any] = {}
        norm_code_expr = (
            f"REGEXP_REPLACE(LOWER(COALESCE({alias}.standard_code, '')), '[^a-z0-9]+', '', 'g')"
        )

        if metadata_filter is not None:
            if metadata_filter.document_type:
                raw_dt = str(metadata_filter.document_type).strip()
                if raw_dt:
                    params["pf_doc_type"] = f"%{raw_dt}%"
                    params["pf_doc_type_ext"] = f"%.{raw_dt.lstrip('.')}"
                    clauses.append(
                        f"('标准规范' ILIKE :pf_doc_type "
                        f"OR COALESCE({alias}.category, '') ILIKE :pf_doc_type "
                        f"OR COALESCE({alias}.document_name, '') ILIKE :pf_doc_type_ext)"
                    )

            if metadata_filter.source:
                raw_src = str(metadata_filter.source).strip()
                if raw_src:
                    params["pf_source"] = f"%{raw_src}%"
                    clauses.append(
                        f"(COALESCE({alias}.release_unit, '') ILIKE :pf_source "
                        f"OR COALESCE({alias}.charge_unit, '') ILIKE :pf_source "
                        f"OR COALESCE({alias}.draft_unit, '') ILIKE :pf_source)"
                    )

            if metadata_filter.year is not None:
                params["pf_year"] = f"%{int(metadata_filter.year)}%"
                clauses.append(
                    f"(COALESCE({alias}.release_date, '') LIKE :pf_year "
                    f"OR COALESCE({alias}.implement_date, '') LIKE :pf_year)"
                )

            if metadata_filter.region:
                region_str = str(metadata_filter.region).strip()
                if region_str:
                    region_or: list[str] = []
                    for idx, prefix in enumerate(sorted(extract_region_prefixes(region_str))):
                        p_name = f"pf_reg_prefix_{idx}"
                        params[p_name] = f"{normalize_standard_code(prefix)}%"
                        region_or.append(f"{norm_code_expr} LIKE :{p_name}")
                    for idx, r_alias in enumerate(region_aliases(region_str)):
                        a_name = f"pf_reg_alias_{idx}"
                        params[a_name] = f"%{r_alias}%"
                        region_or.append(
                            f"(COALESCE({alias}.document_name, '') ILIKE :{a_name} "
                            f"OR COALESCE({alias}.chinese_name, '') ILIKE :{a_name} "
                            f"OR COALESCE({alias}.content, '') ILIKE :{a_name})"
                        )
                    if region_or:
                        clauses.append(f"({' OR '.join(region_or)})")

            if metadata_filter.keywords:
                for idx, kw in enumerate(metadata_filter.keywords):
                    kw_text = re.sub(r"\s+", "%", str(kw).strip())
                    if not kw_text:
                        continue
                    k_name = f"pf_kw_{idx}"
                    params[k_name] = f"%{kw_text}%"
                    clauses.append(
                        f"(COALESCE({alias}.standard_code, '') || ' ' "
                        f"|| COALESCE({alias}.document_name, '') || ' ' "
                        f"|| COALESCE({alias}.chinese_name, '') || ' ' "
                        f"|| COALESCE({alias}.keyword, '') || ' ' "
                        f"|| COALESCE({alias}.category, '') || ' ' "
                        f"|| COALESCE({alias}.release_unit, '') || ' ' "
                        f"|| COALESCE({alias}.content, '')) ILIKE :{k_name}"
                    )

            for cf_idx, (key, expected) in enumerate(
                sorted((metadata_filter.custom_filters or {}).items())
            ):
                if key not in ALLOWED_CUSTOM_FILTER_KEYS:
                    logger.warning("Ignoring unsafe custom metadata filter key: %s", key)
                    return " AND 1 = 0 ", {}
                values = self._raw_expected_values(expected)
                if not values:
                    continue
                val_or: list[str] = []
                for v_idx, val in enumerate(values):
                    p_name = f"pf_cf_{cf_idx}_{v_idx}"
                    if key in _POLICY_CUSTOM_COLUMN_MAP:
                        col = _POLICY_CUSTOM_COLUMN_MAP[key]
                        params[p_name] = f"%{val}%"
                        val_or.append(f"COALESCE({alias}.{col}, '') ILIKE :{p_name}")
                    elif key == "keywords":
                        params[p_name] = f"%{val}%"
                        val_or.append(f"COALESCE({alias}.keyword, '') ILIKE :{p_name}")
                    elif key == "source":
                        params[p_name] = f"%{val}%"
                        val_or.append(
                            f"(COALESCE({alias}.release_unit, '') ILIKE :{p_name} "
                            f"OR COALESCE({alias}.charge_unit, '') ILIKE :{p_name} "
                            f"OR COALESCE({alias}.draft_unit, '') ILIKE :{p_name})"
                        )
                    elif key == "document_type":
                        params[p_name] = f"%{val}%"
                        val_or.append(
                            f"('标准规范' ILIKE :{p_name} OR COALESCE({alias}.category, '') ILIKE :{p_name})"
                        )
                    elif key == "type":
                        params[p_name] = f"%{val}%"
                        val_or.append(f"COALESCE({alias}.category, '') ILIKE :{p_name}")
                    elif key == "file_type":
                        params[p_name] = f"%.{val.lstrip('.')}"
                        val_or.append(f"COALESCE({alias}.document_name, '') ILIKE :{p_name}")
                    elif key == "year":
                        params[p_name] = f"%{val}%"
                        val_or.append(
                            f"(COALESCE({alias}.release_date, '') LIKE :{p_name} "
                            f"OR COALESCE({alias}.implement_date, '') LIKE :{p_name})"
                        )
                    elif key in {"region", "province", "city"}:
                        params[p_name] = f"%{val}%"
                        val_or.append(
                            f"(COALESCE({alias}.document_name, '') ILIKE :{p_name} "
                            f"OR COALESCE({alias}.content, '') ILIKE :{p_name})"
                        )
                if val_or:
                    clauses.append(f"({' OR '.join(val_or)})")

        normalized_prefixes = sorted(
            {
                normalize_standard_code(str(prefix))
                for prefix in (region_prefixes or ())
                if normalize_standard_code(str(prefix))
            }
        )
        if normalized_prefixes:
            prefix_or: list[str] = []
            for idx, prefix in enumerate(normalized_prefixes):
                p_name = f"pf_sp_prefix_{idx}"
                params[p_name] = f"{prefix}%"
                prefix_or.append(f"{norm_code_expr} LIKE :{p_name}")
            clauses.append(f"({' OR '.join(prefix_or)})")

        if not clauses:
            return "", {}
        return "\n  AND " + "\n  AND ".join(clauses), params

    def build_uploaded_sql_predicates(
        self,
        metadata_filter: Optional[MetadataFilter] = None,
        *,
        doc_alias: str = "d",
        chunk_alias: str = "c",
    ) -> tuple[str, dict[str, Any]]:
        """Build safe parameterized SQL WHERE fragments for ``document_chunks`` joined with ``documents``."""
        if not _SQL_ALIAS_RE.fullmatch(doc_alias) or not _SQL_ALIAS_RE.fullmatch(chunk_alias):
            raise ValueError("invalid SQL alias")
        if metadata_filter is None:
            return "", {}

        clauses: list[str] = []
        params: dict[str, Any] = {}

        if metadata_filter.document_type:
            raw_dt = str(metadata_filter.document_type).strip()
            if raw_dt:
                params["uf_doc_type"] = f"%{raw_dt}%"
                clauses.append(
                    f"('上传文档' ILIKE :uf_doc_type "
                    f"OR COALESCE({doc_alias}.file_type, '') ILIKE :uf_doc_type "
                    f"OR COALESCE({chunk_alias}.metadata->>'category', {doc_alias}.metadata->>'category', '') ILIKE :uf_doc_type "
                    f"OR COALESCE({chunk_alias}.metadata->>'type', {doc_alias}.metadata->>'type', '') ILIKE :uf_doc_type "
                    f"OR COALESCE({chunk_alias}.metadata->>'document_type', {doc_alias}.metadata->>'document_type', '') ILIKE :uf_doc_type)"
                )

        if metadata_filter.source:
            raw_src = str(metadata_filter.source).strip()
            if raw_src:
                params["uf_source"] = f"%{raw_src}%"
                clauses.append(
                    f"(COALESCE({chunk_alias}.metadata->>'source', {doc_alias}.metadata->>'source', '') ILIKE :uf_source "
                    f"OR COALESCE({chunk_alias}.metadata->>'release_unit', {doc_alias}.metadata->>'release_unit', '') ILIKE :uf_source "
                    f"OR COALESCE({chunk_alias}.metadata->>'charge_unit', {doc_alias}.metadata->>'charge_unit', '') ILIKE :uf_source "
                    f"OR COALESCE({chunk_alias}.metadata->>'draft_unit', {doc_alias}.metadata->>'draft_unit', '') ILIKE :uf_source)"
                )

        if metadata_filter.year is not None:
            params["uf_year"] = f"%{int(metadata_filter.year)}%"
            clauses.append(
                f"(COALESCE({chunk_alias}.metadata->>'year', {doc_alias}.metadata->>'year', '') LIKE :uf_year "
                f"OR COALESCE({chunk_alias}.metadata->>'release_date', {doc_alias}.metadata->>'release_date', '') LIKE :uf_year "
                f"OR COALESCE({chunk_alias}.metadata->>'implement_date', {doc_alias}.metadata->>'implement_date', '') LIKE :uf_year "
                f"OR COALESCE({chunk_alias}.metadata->>'publish_date', {doc_alias}.metadata->>'publish_date', '') LIKE :uf_year)"
            )

        if metadata_filter.region:
            region_str = str(metadata_filter.region).strip()
            if region_str:
                region_or: list[str] = []
                norm_code_expr = (
                    f"REGEXP_REPLACE(LOWER(COALESCE({chunk_alias}.metadata->>'standard_code', "
                    f"{doc_alias}.metadata->>'standard_code', '')), '[^a-z0-9]+', '', 'g')"
                )
                for idx, prefix in enumerate(sorted(extract_region_prefixes(region_str))):
                    p_name = f"uf_reg_prefix_{idx}"
                    params[p_name] = f"{normalize_standard_code(prefix)}%"
                    region_or.append(f"{norm_code_expr} LIKE :{p_name}")
                for idx, r_alias in enumerate(region_aliases(region_str)):
                    a_name = f"uf_reg_alias_{idx}"
                    params[a_name] = f"%{r_alias}%"
                    region_or.append(
                        f"(COALESCE({chunk_alias}.metadata->>'region', {doc_alias}.metadata->>'region', '') ILIKE :{a_name} "
                        f"OR COALESCE({chunk_alias}.metadata->>'province', {doc_alias}.metadata->>'province', '') ILIKE :{a_name} "
                        f"OR COALESCE({chunk_alias}.metadata->>'city', {doc_alias}.metadata->>'city', '') ILIKE :{a_name} "
                        f"OR COALESCE({chunk_alias}.metadata->>'document_name', {doc_alias}.metadata->>'document_name', '') ILIKE :{a_name} "
                        f"OR COALESCE({doc_alias}.title, '') ILIKE :{a_name} "
                        f"OR COALESCE({doc_alias}.filename, '') ILIKE :{a_name} "
                        f"OR COALESCE({chunk_alias}.content, '') ILIKE :{a_name} "
                        f"OR COALESCE({doc_alias}.spatial_metadata::text, '') ILIKE :{a_name})"
                    )
                if region_or:
                    clauses.append(f"({' OR '.join(region_or)})")

        if metadata_filter.keywords:
            for idx, kw in enumerate(metadata_filter.keywords):
                kw_text = re.sub(r"\s+", "%", str(kw).strip())
                if not kw_text:
                    continue
                k_name = f"uf_kw_{idx}"
                params[k_name] = f"%{kw_text}%"
                clauses.append(
                    f"(COALESCE({doc_alias}.title, '') || ' ' "
                    f"|| COALESCE({doc_alias}.filename, '') || ' ' "
                    f"|| COALESCE({chunk_alias}.content, '') || ' ' "
                    f"|| COALESCE({doc_alias}.metadata::text, '') || ' ' "
                    f"|| COALESCE({chunk_alias}.metadata::text, '')) ILIKE :{k_name}"
                )

        for cf_idx, (key, expected) in enumerate(
            sorted((metadata_filter.custom_filters or {}).items())
        ):
            if key not in ALLOWED_CUSTOM_FILTER_KEYS:
                logger.warning("Ignoring unsafe custom metadata filter key: %s", key)
                return " AND 1 = 0 ", {}
            values = self._raw_expected_values(expected)
            if not values:
                continue
            key_param = f"uf_cf_key_{cf_idx}"
            params[key_param] = key
            val_or: list[str] = []
            for v_idx, val in enumerate(values):
                val_param = f"uf_cf_val_{cf_idx}_{v_idx}"
                params[val_param] = f"%{val}%"
                extra_col = ""
                if key == "file_type":
                    extra_col = f" OR COALESCE({doc_alias}.file_type, '') ILIKE :{val_param}"
                elif key == "document_name":
                    extra_col = (
                        f" OR COALESCE({doc_alias}.title, '') ILIKE :{val_param}"
                        f" OR COALESCE({doc_alias}.filename, '') ILIKE :{val_param}"
                    )
                val_or.append(
                    f"(COALESCE({chunk_alias}.metadata->>:{key_param}, "
                    f"{doc_alias}.metadata->>:{key_param}, '') ILIKE :{val_param}{extra_col})"
                )
            if val_or:
                clauses.append(f"({' OR '.join(val_or)})")

        if not clauses:
            return "", {}
        return "\n  AND " + "\n  AND ".join(clauses), params

    @staticmethod
    def _raw_expected_values(value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, (list, tuple, set)):
            return [str(item).strip() for item in value if item is not None and str(item).strip()]
        text_val = str(value).strip()
        return [text_val] if text_val else []
