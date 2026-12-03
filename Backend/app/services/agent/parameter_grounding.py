"""Deterministic parameter-to-evidence numerical grounding guard.

Extracts distance constraints (meters / kilometers, single values and ranges)
from regulatory evidence text and verifies that a tool's `distance_m` parameter
matches a constraint actually present in the cited evidence — optionally scoped
to the clause matching a target controlled subject/grade (e.g. expressway vs
provincial road vs river).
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

_CLAUSE_SPLIT_PATTERN = re.compile(
    r"(?:\r?\n|[；;。]+|(?=[（(][一二三四五六七八九十\d]+[）)]))"
)

# Canonical controlled subjects and their text aliases.
# Ordering matters when normalizing free-text subject hints (e.g. 高速铁路 before 高速).
SUBJECT_ALIAS_GROUPS: dict[str, tuple[str, ...]] = {
    "hsr": ("高速铁路", "高铁", "high_speed_railway", "high-speed railway", "hsr"),
    "railway": ("其他铁路", "普通铁路", "普速铁路", "铁路", "railway"),
    "expressway": ("高速公路", "高速路", "expressway"),
    "national": ("国道", "national"),
    "provincial": ("省道", "provincial"),
    "county": ("县道", "county"),
    "township": ("乡道", "township"),
    "river": ("河道", "护堤地", "堤防", "渠道", "river", "canal"),
    "lake": ("湖泊", "lake"),
    "pipeline": ("供水工程管道", "供水管道", "输水管道", "管道", "pipeline"),
    "power_line": ("架空电力线", "电力线", "power_line", "power line"),
    "ecological_redline": ("生态保护红线", "生态红线", "ecological_redline"),
}


def normalize_constraint_subject(subject: str | None) -> str | None:
    """Normalize a subject / road_class / category hint into a canonical key."""
    raw = str(subject or "").strip().lower()
    if not raw:
        return None
    for canonical, aliases in SUBJECT_ALIAS_GROUPS.items():
        for alias in aliases:
            if alias.lower() == raw or alias.lower() in raw:
                return canonical
    if "高速" in raw and "铁" not in raw:
        return "expressway"
    return None


def _split_clauses(text: str) -> list[str]:
    """Split regulation text into semantic clauses while preserving multi-item lists."""
    if not text:
        return []
    coarse = [part.strip() for part in _CLAUSE_SPLIT_PATTERN.split(text) if part and part.strip()]
    clauses: list[str] = []
    for chunk in coarse:
        comma_parts = [p.strip() for p in re.split(r"[，,]+", chunk) if p and p.strip()]
        if len(comma_parts) > 1 and sum(1 for p in comma_parts if extract_distance_constraints_m(p)) >= 2:
            clauses.extend(comma_parts)
        else:
            clauses.append(chunk)
    return clauses


def _clause_matches_subject(clause: str, canonical_subject: str) -> bool:
    """Return True if `clause` explicitly refers to `canonical_subject`."""
    lowered = clause.lower()
    if canonical_subject == "railway":
        # Strip 高速铁路 mentions so HSR clauses are not confused with ordinary railways.
        cleaned = lowered.replace("高速铁路", "").replace("高铁", "")
        return any(alias in cleaned for alias in SUBJECT_ALIAS_GROUPS["railway"])
    if canonical_subject == "expressway":
        cleaned = lowered.replace("高速铁路", "").replace("高铁", "")
        return any(alias in cleaned for alias in SUBJECT_ALIAS_GROUPS["expressway"])
    aliases = SUBJECT_ALIAS_GROUPS.get(canonical_subject, ())
    return any(alias.lower() in lowered for alias in aliases)


def _clause_subjects(clause: str) -> set[str]:
    return {key for key in SUBJECT_ALIAS_GROUPS if _clause_matches_subject(clause, key)}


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
    target_subject: str | None = None,
    tolerance_m: float = 1e-3,
) -> tuple[bool, dict[str, Any]]:
    """Verify that `distance_m` matches a single value or interval extracted from `evidence_text`.

    When `target_subject` normalizes to a known controlled subject/grade, matching is
    scoped to clauses referring to that subject whenever subject-specific clauses
    exist in `evidence_text`, preventing cross-grade misapplication (e.g. applying
    a 5m township-road setback to an expressway).
    """
    target = float(distance_m)
    canonical_subject = normalize_constraint_subject(target_subject)

    if canonical_subject is not None and evidence_text:
        clauses = _split_clauses(evidence_text)
        matched_clauses = [
            c for c in clauses
            if _clause_matches_subject(c, canonical_subject) and extract_distance_constraints_m(c)
        ]
        other_subject_clauses = [
            c for c in clauses
            if (_clause_subjects(c) - {canonical_subject}) and extract_distance_constraints_m(c)
        ]

        if matched_clauses:
            scoped_constraints = [
                item
                for clause in matched_clauses
                for item in extract_distance_constraints_m(clause)
            ]
            for constraint in scoped_constraints:
                if (constraint["min_m"] - tolerance_m) <= target <= (constraint["max_m"] + tolerance_m):
                    return True, {
                        "distance_m": target,
                        "target_subject": canonical_subject,
                        "matched_clauses": matched_clauses,
                        "extracted_constraints": scoped_constraints,
                        "matched_constraint": constraint,
                        "reason": "matched_subject_clause",
                    }
            return False, {
                "distance_m": target,
                "mismatch_type": "subject_clause_mismatch",
                "target_subject": canonical_subject,
                "matched_clauses": matched_clauses,
                "extracted_constraints": scoped_constraints,
                "matched_constraint": None,
                "reason": (
                    f"distance_m={target} does not match the clause for subject "
                    f"'{canonical_subject}' in cited evidence"
                ),
            }

        if other_subject_clauses:
            return False, {
                "distance_m": target,
                "mismatch_type": "subject_clause_mismatch",
                "target_subject": canonical_subject,
                "matched_clauses": [],
                "extracted_constraints": extract_distance_constraints_m(evidence_text),
                "matched_constraint": None,
                "reason": (
                    f"cited evidence specifies distance constraints for other subjects "
                    f"but does not cover '{canonical_subject}'"
                ),
            }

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
    "SUBJECT_ALIAS_GROUPS",
    "extract_distance_constraints_m",
    "normalize_constraint_subject",
    "verify_distance_grounded_in_evidence",
]
