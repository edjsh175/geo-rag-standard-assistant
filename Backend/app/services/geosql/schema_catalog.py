from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class GeoTableSchema:
    name: str
    selectable_columns: frozenset[str]
    filterable_columns: frozenset[str]
    geometry_column: str | None = None
    default_select_columns: tuple[str, ...] = ("id", "adcode", "region_name")


DEFAULT_GEOSQL_CATALOG: dict[str, GeoTableSchema] = {
    "spatial_regions": GeoTableSchema(
        name="spatial_regions",
        selectable_columns=frozenset({"id", "adcode", "region_name", "geometry", "created_at"}),
        filterable_columns=frozenset({"id", "adcode", "region_name", "created_at"}),
        geometry_column="geometry",
        default_select_columns=("id", "adcode", "region_name"),
    ),
    "spatial_control_features": GeoTableSchema(
        name="spatial_control_features",
        selectable_columns=frozenset(
            {
                "id",
                "feature_code",
                "adcode",
                "category",
                "name",
                "road_class",
                "feature_grade",
                "half_width_m",
                "source_dataset",
                "geometry",
                "created_at",
            }
        ),
        filterable_columns=frozenset(
            {
                "id",
                "feature_code",
                "adcode",
                "category",
                "name",
                "road_class",
                "feature_grade",
                "half_width_m",
                "source_dataset",
                "created_at",
            }
        ),
        geometry_column="geometry",
        default_select_columns=(
            "id",
            "feature_code",
            "adcode",
            "category",
            "name",
            "road_class",
            "source_dataset",
        ),
    ),
}


def get_table_schema(table_name: str) -> GeoTableSchema:
    try:
        return DEFAULT_GEOSQL_CATALOG[table_name]
    except KeyError as exc:
        raise ValueError(f"GeoSQL table is not allowlisted: {table_name}") from exc
