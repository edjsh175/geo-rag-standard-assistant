"""Deterministic parameter-to-evidence numerical grounding guard.

Extracts distance constraints (meters / kilometers, single values and ranges)
from regulatory evidence text and verifies that a tool's `distance_m` parameter
matches a constraint actually present in the cited evidence.
"""

from __future__ import annotations

import re
from typing import Any


_UNIT_TOKEN = r"(?:公里|千米|km|(?<!平方)(?<!立方)米|m(?![a-zA-Z0-9²³]))"

_RANGE_PATTERN = re.compile(
    rf"(?P<min_val>\d+(?:\.\d+)?)\s*(?P<min_unit>{_UNIT_TOKEN})?"
    rf"\s*(?:~|～|-|—|–|至|到)\s*"
    rf"(?P<max_val>\d+(?:\.\d+)?)\s*(?P<max_unit>{_UNIT_TOKEN})",
    re.IGNORECASE,
)

_SINGLE_PATTERN = re.compile(
    rf"(?P<prefix>(?:>=|<=|>|<|≥|≤|不少于|不小于|大于等于|不低于|至少|不超过|不大于)?)"
    rf"\s*(?P<val>\d+(?:\.\d+)?)\s*(?P<unit>{_UNIT_TOKEN})",
    re.IGNORECASE,
)


def _unit_multiplier(unit: str) -> tuple[float, str]:
    normalized = unit.strip().lower()
    if normalized in {"公里", "千米", "km"}:
        return 1000.0, "km"
    return 1.0, "m"


def _overlaps(span: tuple[int, int], occupied: list[tuple[int, int]]) -> bool:
    start, end = span
    for occ_start, occ_end in occupied:
        if start < occ_end and end > occ_start:
            return True
    return False


def extract_distance_constraints_m(text: str) -> list[dict[str, Any]]:
    """Extract all distance constraints with units from regulation text, normalized to meters.

    Supports:
    - Units: `米`, `m`, `公里`, `千米`, `km` (ignores area/volume units such as `平方米`, `m2`, `m²`)
    - Ranges: `20~30 m`, `20～30米`, `20-30米`, `20至30米`, `0.5~1.5公里`
    - Single values: `30米`, `≥30 m`, `不少于30米`, `1.5公里`
    """
    if not text:
        return []

    constraints: list[dict[str, Any]] = []
    occupied_spans: list[tuple[int, int]] = []

    for match in _RANGE_PATTERN.finditer(text):
        span = match.span()
        occupied_spans.append(span)
        max_unit_raw = match.group("max_unit")
        min_unit_raw = match.group("min_unit") or max_unit_raw
        min_mult, _ = _unit_multiplier(min_unit_raw)
        max_mult, norm_unit = _unit_multiplier(max_unit_raw)
        v1 = float(match.group("min_val")) * min_mult
        v2 = float(match.group("max_val")) * max_mult
        min_m, max_m = (v1, v2) if v1 <= v2 else (v2, v1)
        constraints.append(
            {
                "raw": match.group(0).strip(),
                "kind": "range",
                "min_m": min_m,
                "max_m": max_m,
                "unit": norm_unit,
                "_pos": span[0],
            }
        )

    for match in _SINGLE_PATTERN.finditer(text):
        span = match.span()
        if _overlaps(span, occupied_spans):
            continue
        mult, norm_unit = _unit_multiplier(match.group("unit"))
        val_m = float(match.group("val")) * mult
        constraints.append(
            {
                "raw": match.group(0).strip(),
                "kind": "single",
                "min_m": val_m,
                "max_m": val_m,
                "unit": norm_unit,
                "_pos": span[0],
            }
        )

    constraints.sort(key=lambda item: item["_pos"])
    for item in constraints:
        item.pop("_pos", None)
    return constraints


def verify_distance_grounded_in_evidence(
    *,
    distance_m: float,
    evidence_text: str,
    tolerance_m: float = 1e-3,
) -> tuple[bool, dict[str, Any]]:
    """Verify that `distance_m` matches a single value or interval extracted from `evidence_text`."""
    target = float(distance_m)
    constraints = extract_distance_constraints_m(evidence_text)

    if not constraints:
        return False, {
            "distance_m": target,
            "extracted_constraints": [],
            "matched_constraint": None,
            "reason": "no distance constraint found in cited evidence text",
        }

    for constraint in constraints:
        if (constraint["min_m"] - tolerance_m) <= target <= (constraint["max_m"] + tolerance_m):
            return True, {
                "distance_m": target,
                "extracted_constraints": constraints,
                "matched_constraint": constraint,
                "reason": "matched",
            }

    return False, {
        "distance_m": target,
        "extracted_constraints": constraints,
        "matched_constraint": None,
        "reason": f"distance_m={target} does not match any distance constraint extracted from cited evidence",
    }


__all__ = [
    "extract_distance_constraints_m",
    "verify_distance_grounded_in_evidence",
]
