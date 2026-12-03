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
        self._metadata: dict[str, dict[str, Any]] = {}
        self._next_ordinal: int = 1

    def put(
        self,
        geometry: Mapping[str, Any],
        *,
        label: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> str:
        """Register a GeoJSON geometry and return its stable session handle."""
        if not isinstance(geometry, Mapping) or not isinstance(geometry.get("type"), str):
            raise ValueError("geometry must be a GeoJSON mapping with a string 'type'")
        ref = f"geom_{self._next_ordinal:02d}"
        self._next_ordinal += 1
        self._geometries[ref] = copy.deepcopy(dict(geometry))
        self._labels[ref] = label
        self._metadata[ref] = copy.deepcopy(dict(metadata)) if metadata is not None else {}
        return ref

    def get(self, geometry_ref: str) -> dict[str, Any]:
        """Return a copy of the full GeoJSON geometry for `geometry_ref`, or raise KeyError."""
        if geometry_ref not in self._geometries:
            raise KeyError(f"unknown geometry_ref: {geometry_ref}")
        return copy.deepcopy(self._geometries[geometry_ref])

    def get_metadata(self, geometry_ref: str) -> dict[str, Any]:
        """Return a copy of stored metadata for `geometry_ref`, or raise KeyError."""
        if geometry_ref not in self._geometries:
            raise KeyError(f"unknown geometry_ref: {geometry_ref}")
        return copy.deepcopy(self._metadata.get(geometry_ref, {}))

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

    def export_state(self) -> dict[str, Any]:
        """Serialize all registered geometry handles, labels, and metadata."""
        if not self._geometries:
            return {}
        return {
            "version": 1,
            "next_ordinal": self._next_ordinal,
            "entries": {
                ref: {
                    "geometry": copy.deepcopy(geom),
                    "label": self._labels.get(ref),
                    "metadata": copy.deepcopy(self._metadata.get(ref, {})),
                }
                for ref, geom in self._geometries.items()
            },
        }

    def load_state(self, state: Mapping[str, Any] | None) -> None:
        """Restore geometry handles, labels, and metadata from exported state."""
        if not isinstance(state, Mapping) or not state:
            return
        raw_entries = state.get("entries")
        if not isinstance(raw_entries, Mapping):
            return

        geometries: dict[str, dict[str, Any]] = {}
        labels: dict[str, str | None] = {}
        metadata: dict[str, dict[str, Any]] = {}
        max_ordinal = 0

        for ref, entry in raw_entries.items():
            if not isinstance(ref, str) or not isinstance(entry, Mapping):
                continue
            geom = entry.get("geometry")
            if not isinstance(geom, Mapping) or not isinstance(geom.get("type"), str):
                continue
            geometries[ref] = copy.deepcopy(dict(geom))
            raw_label = entry.get("label")
            labels[ref] = str(raw_label) if raw_label is not None else None
            raw_meta = entry.get("metadata")
            metadata[ref] = copy.deepcopy(dict(raw_meta)) if isinstance(raw_meta, Mapping) else {}
            if ref.startswith("geom_"):
                suffix = ref.removeprefix("geom_")
                if suffix.isdigit():
                    max_ordinal = max(max_ordinal, int(suffix))

        raw_next = state.get("next_ordinal")
        next_ordinal = (
            int(raw_next)
            if isinstance(raw_next, int) and not isinstance(raw_next, bool)
            else (max_ordinal + 1)
        )
        self._geometries = geometries
        self._labels = labels
        self._metadata = metadata
        self._next_ordinal = max(next_ordinal, max_ordinal + 1, 1)

    @classmethod
    def from_state(cls, state: Mapping[str, Any] | None) -> "GeometryRefStore":
        """Create a GeometryRefStore populated from exported state."""
        store = cls()
        store.load_state(state)
        return store


__all__ = ["GeometryRefStore"]
