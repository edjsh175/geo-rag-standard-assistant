from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

GeoOperation = Literal["select", "spatial_filter", "aggregate", "distance", "within", "intersects", "nearest"]
FilterOperator = Literal["eq", "ne", "lt", "lte", "gt", "gte", "contains", "in"]


class GeoFilter(BaseModel):
    field: str = Field(..., min_length=1)
    operator: FilterOperator
    value: Any


class GeoSpatialClause(BaseModel):
    geometry: dict[str, Any] = Field(
        ...,
        description=(
            "RFC 7946 WGS84 GeoJSON geometry object. "
            "IMPORTANT: operation='nearest' ONLY supports Point geometry; "
            "for Polygon site geometries, use operation='distance' with distance_m instead."
        ),
    )
    distance_m: float | None = Field(
        None,
        gt=0,
        description=(
            "Search radius in meters (> 0). REQUIRED when operation='distance' "
            "(recommended distance_m=500 when querying surrounding compliance control features)."
        ),
    )


class GeoQueryPlan(BaseModel):
    operation: GeoOperation = Field(
        ...,
        description=(
            "Spatial or tabular query operation. "
            "For Polygon site proximity queries use 'distance' with spatial.distance_m; "
            "'nearest' ONLY supports Point geometry."
        ),
    )
    target_table: str = Field(
        ...,
        min_length=1,
        description="Allowlisted PostGIS table name (e.g. 'spatial_control_features' or 'spatial_regions').",
    )
    select_fields: list[str] = Field(
        default_factory=list,
        description=(
            "Allowlisted columns to return. "
            "IMPORTANT: when 'geometry' is included in select_fields, limit MUST NOT exceed 20."
        ),
    )
    filters: list[GeoFilter] = Field(
        default_factory=list,
        description="Optional attribute filters (the geometry column cannot be filtered).",
    )
    spatial: GeoSpatialClause | None = Field(
        None,
        description=(
            "Spatial predicate clause. Required for spatial_filter/distance/within/intersects/nearest; "
            "forbidden for aggregate. For operation='distance', spatial.distance_m MUST be provided; "
            "for operation='nearest', spatial.geometry MUST be a Point."
        ),
    )
    limit: int = Field(
        20,
        ge=1,
        le=100,
        description=(
            "Maximum rows to return (1-100, default 20). "
            "IMPORTANT: when select_fields includes 'geometry', limit MUST NOT exceed 20."
        ),
    )

    @model_validator(mode="after")
    def validate_operation_shape(self):
        if self.operation in {"spatial_filter", "distance", "within", "intersects", "nearest"} and self.spatial is None:
            raise ValueError(f"{self.operation} requires spatial clause")
        if self.operation == "aggregate" and self.spatial is not None:
            raise ValueError("aggregate does not accept spatial clause in GeoSQL V1")
        return self


class CompiledGeoQuery(BaseModel):
    sql: str
    params: dict[str, Any]
    returns_geometry: bool = False
