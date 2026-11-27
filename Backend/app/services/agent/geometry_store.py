"""Session-scoped handle store for GeoJSON geometries.

Allows Agent tools to pass compact `geometry_ref` handles (`geom_01`, `geom_02`, ...)
instead of copying large coordinate arrays through the LLM context window.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from typing import Any


def _count_coord_list(coords: Any) -> int:
    if not isinstance(coords, Sequence) or isinstance(coords, (str, bytes)):
        return 0
    if not coords:
        return 0
    first = coords[0]
    if isinstance(first, (int, float)) and not isinstance(first, bool):
        return 1
    return sum(_count_coord_list(item) for item in coords)


def _count_vertices(geometry: Mapping[str, Any]) -> int:
    geom_type = geometry.get("type")
    if geom_type == "GeometryCollection":
        geoms = geometry.get("geometries")
        if isinstance(geoms, Sequence):
            return sum(
                _count_vertices(item)
                for item in geoms
                if isinstance(item, Mapping)
            )
        return 0
    return _count_coord_list(geometry.get("coordinates"))


class GeometryRefStore:
    """In-memory handle registry mapping `geom_01`, `geom_02`, ... to GeoJSON geometries."""

    def __init__(self) -> None:
        self._geometries: dict[str, dict[str, Any]] = {}
        self._labels: dict[str, str | None] = {}
        self._next_ordinal: int = 1

    def put(self, geometry: Mapping[str, Any], *, label: str | None = None) -> str:
        """Register a GeoJSON geometry and return its stable session handle."""
        if not isinstance(geometry, Mapping) or not isinstance(geometry.get("type"), str):
            raise ValueError("geometry must be a GeoJSON mapping with a string 'type'")
        ref = f"geom_{self._next_ordinal:02d}"
        self._next_ordinal += 1
        self._geometries[ref] = copy.deepcopy(dict(geometry))
        self._labels[ref] = label
        return ref

    def get(self, geometry_ref: str) -> dict[str, Any]:
        """Return a copy of the full GeoJSON geometry for `geometry_ref`, or raise KeyError."""
        if geometry_ref not in self._geometries:
            raise KeyError(f"unknown geometry_ref: {geometry_ref}")
        return copy.deepcopy(self._geometries[geometry_ref])

    def summarize(self, geometry_ref: str) -> dict[str, Any]:
        """Return a compact metadata summary without exposing coordinate arrays."""
        if geometry_ref not in self._geometries:
            raise KeyError(f"unknown geometry_ref: {geometry_ref}")
        geom = self._geometries[geometry_ref]
        summary: dict[str, Any] = {
            "geometry_ref": geometry_ref,
            "type": str(geom["type"]),
            "vertex_count": _count_vertices(geom),
        }
        label = self._labels.get(geometry_ref)
        if label is not None:
            summary["label"] = label
        return summary

    def __contains__(self, geometry_ref: object) -> bool:
        return isinstance(geometry_ref, str) and geometry_ref in self._geometries

    def __len__(self) -> int:
        return len(self._geometries)


__all__ = ["GeometryRefStore"]
