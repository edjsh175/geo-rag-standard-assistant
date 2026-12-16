"""Deterministic parameter-to-evidence numerical grounding guard.

Extracts distance constraints (meters / kilometers, single values and ranges)
from regulatory evidence text — including MinerU LaTeX math expressions and
HTML/Markdown tables with header unit inheritance — and verifies that a tool's
`distance_m` parameter matches a constraint actually present in the cited
evidence, optionally scoped to the clause matching a target controlled subject,
feature grade (e.g. major vs county river), or context qualifier (e.g. railway
location zone or levee vs outer protection zone).
"""

from __future__ import annotations

from dataclasses import dataclass
from html.parser import HTMLParser
import re
from typing import Any


_UNIT_TOKEN = r"(?:公里|千米|km(?![a-zA-Z0-9²³/])|(?<!平方)(?<!立方)(?<!毫)(?<!厘)米(?![²³])|m(?![a-zA-Z0-9²³/]))"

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

_LATEX_INLINE_PATTERN = re.compile(r"\$([^$\n]+?)\$|\\\(([^)\n]+?)\\\)")
_HTML_TABLE_PATTERN = re.compile(r"<table\b[^>]*>.*?</table>", re.IGNORECASE | re.DOTALL)

_BARE_NUMERIC_CELL_RE = re.compile(
    r"^(?:>=|<=|>|<|≥|≤|不少于|不小于|大于等于|不低于|至少|不超过|不大于)?\s*"
    r"\d+(?:\.\d+)?(?:\s*(?:~|～|-|—|–|至|到)\s*\d+(?:\.\d+)?)?$"
)

_NON_LENGTH_UNIT_SPEC_RE = re.compile(
    r"(?:"
    r"[/／]\s*(?:k?v(?:·a)?|kva|kw|mw|m²|m2|㎡|km²|km2|m³|m3|mm|cm|m/s|km/h|°|度|%|‰|℃|mpa|kpa|pa|db|hz|kg|t|平方米|平方公里|立方米|毫米|厘米|千伏|公顷|亩|元|万元|人|年)(?:\s|$|[）)])"
    r"|[（(]\s*(?:k?v(?:·a)?|kva|kw|mw|m²|m2|㎡|km²|km2|m³|m3|mm|cm|m/s|km/h|°|度|%|‰|℃|mpa|kpa|pa|db|hz|kg|t|平方米|平方公里|立方米|毫米|厘米|千伏|公顷|亩|元|万元|人|年)\s*[）)]"
    r"|单位\s*[:：]?\s*(?:k?v(?:·a)?|kva|kw|mw|m²|m2|㎡|km²|km2|m³|m3|mm|cm|m/s|km/h|°|度|%|‰|℃|平方米|平方公里|立方米|毫米|厘米|千伏)"
    r")",
    re.IGNORECASE,
)

_HEADER_KM_UNIT_RE = re.compile(
    r"(?:[/／]\s*(?:km|千米|公里)(?![a-zA-Z0-9²³/])"
    r"|[（(]\s*(?:km|千米|公里)\s*[）)]"
    r"|单位\s*[:：]?\s*(?:km|千米|公里)(?![a-zA-Z0-9²³/]))",
    re.IGNORECASE,
)

_HEADER_M_UNIT_RE = re.compile(
    r"(?:[/／]\s*(?:m(?![a-zA-Z0-9²³/])|(?<!平方)(?<!立方)(?<!毫)(?<!厘)米(?![²³]))"
    r"|[（(]\s*(?:m|米)\s*[）)]"
    r"|单位\s*[:：]?\s*(?:m(?![a-zA-Z0-9²³/])|(?<!平方)(?<!立方)(?<!毫)(?<!厘)米(?![²³])))",
    re.IGNORECASE,
)

_HEADING_LINE_RE = re.compile(
    r"^(?:#{1,6}\s*.+|第[一二三四五六七八九十百千万\d]+条.*|表\s*\d+.*)$"
)

_OUTER_BEYOND_LEVEE_RE = re.compile(
    r"(?:护堤地(?:边界线|外缘)?(?:以外|外延|起|计起))"
)

_LEVEE_ZONE_HINT_RE = re.compile(
    r"(?:护堤地宽度|护堤地范围|护堤地|堤防外坡脚|河道管理范围)"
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
    "river": (
        "河道",
        "护堤地",
        "堤防",
        "渠道",
        "干流",
        "岷江",
        "沱江",
        "金马河",
        "锦江",
        "江安河",
        "白河",
        "杨柳河",
        "river",
        "canal",
    ),
    "lake": ("湖泊", "lake"),
    "pipeline": ("供水工程管道", "供水管道", "输水管道", "管道", "pipeline"),
    "power_line": ("架空电力线", "电力线", "架空线路", "power_line", "power line"),
    "ecological_redline": ("生态保护红线", "生态红线", "ecological_redline"),
    "permanent_farmland": ("永久基本农田", "基本农田", "permanent_farmland"),
    "water_source": ("饮用水水源保护区", "饮用水水源", "水源保护区", "water_source"),
    "nature_reserve": ("自然保护区核心区", "自然保护区", "nature_reserve"),
}

# Canonical feature grades (especially river hierarchy & hydraulic engineering grades).
FEATURE_GRADE_ALIAS_GROUPS: dict[str, tuple[str, ...]] = {
    "river_major": (
        "river_grade1",
        "river_major",
        "major_river",
        "grade_1",
        "grade1",
        "岷江干流",
        "沱江干流",
        "金马河",
        "干流",
        "一级河道",
        "一级堤防",
        "1级堤防",
        "1级工程",
        "1级",
    ),
    "river_municipal": (
        "river_grade2",
        "river_grade2_3",
        "river_municipal",
        "municipal_river",
        "grade_2",
        "grade_3",
        "市管河道",
        "市级河道",
        "湔江",
        "北河",
        "西河",
        "南河",
        "斜江河",
        "蒲江河",
        "临溪河",
        "锦江",
        "二级河道",
        "二、三级堤防",
        "二三级堤防",
        "2级堤防",
        "3级堤防",
        "2级",
        "3级",
        "2，3",
        "2,3",
    ),
    "river_county": (
        "river_grade3",
        "river_grade4",
        "river_grade5",
        "river_grade4_5",
        "river_county",
        "county_river",
        "grade_4",
        "grade_5",
        "区（市）县管理河道",
        "区(市)县管理河道",
        "区县管理河道",
        "区县河道",
        "县级河道",
        "四、五级堤防",
        "四五级堤防",
        "4级5级堤防",
        "4级堤防",
        "5级堤防",
        "江安河",
        "白河",
        "杨柳河",
        "牧山干渠",
        "三支渠",
        "4级",
        "5级",
        "4，5",
        "4,5",
    ),
    "river_urban_core": (
        "river_urban_core",
        "中心城区河道",
    ),
}

_GRADE_REGEX_MATCHERS: dict[str, tuple[re.Pattern[str], ...]] = {
    "river_major": (
        re.compile(r"工程级别\s*1(?![\d，,])"),
        re.compile(r"(?<![\d])1\s*级(?![\d])"),
    ),
    "river_municipal": (
        re.compile(r"工程级别\s*2\s*[，,]\s*3(?![\d])"),
        re.compile(r"(?<![\d])[23]\s*级(?![\d])"),
    ),
    "river_county": (
        re.compile(r"工程级别\s*4\s*[，,]\s*5(?![\d])"),
        re.compile(r"(?<![\d])[45]\s*级(?![\d])"),
    ),
}

# Context qualifiers grouped by orthogonal semantic family.
CONTEXT_QUALIFIER_FAMILIES: dict[str, dict[str, tuple[str, ...]]] = {
    "river_zone": {
        "levee_land": ("护堤地", "堤防外坡脚", "河道管理范围", "levee_land", "levee"),
        "safety_protection_zone": ("安全保护区", "堤防安全保护区", "保护范围", "safety_protection_zone", "protection_zone"),
        "combined_river_setback": ("双级退距", "合并退距", "二级合计", "合计", "护堤地+安全保护区", "combined_river_setback", "combined_setback"),
    },
    "railway_location": {
        "urban_core": ("城市市区", "urban_core"),
        "urban_suburb": ("城市郊区居民居住区", "城市郊区", "urban_suburb", "suburb"),
        "village_town": ("村镇居民居住区", "村镇", "village_town", "town"),
        "other_area": ("其他地区", "other_area"),
    },
    "terrain": {
        "plain_area": ("平原区", "平原", "plain_area", "plain"),
        "hilly_area": ("山丘区", "丘陵", "山区", "hilly_area", "hilly"),
    },
}

CONTEXT_QUALIFIER_ALIAS_GROUPS: dict[str, tuple[str, ...]] = {
    key: aliases
    for family in CONTEXT_QUALIFIER_FAMILIES.values()
    for key, aliases in family.items()
}

_QUALIFIER_TO_FAMILY: dict[str, str] = {
    key: family_name
    for family_name, group in CONTEXT_QUALIFIER_FAMILIES.items()
    for key in group
}


@dataclass(frozen=True, slots=True)
class _ClauseRecord:
    text: str
    context_text: str
    constraints: list[dict[str, Any]]


def _fold_latex_match(match: re.Match[str]) -> str:
    inner = match.group(1) if match.group(1) is not None else match.group(2)
    if not inner:
        return ""
    s = inner
    s = re.sub(r"\\(?:geqslant|geq|ge)\b", ">=", s)
    s = re.sub(r"\\(?:leqslant|leq|le)\b", "<=", s)
    s = re.sub(r"\\(?:thicksim|sim|approx)\b", "~", s)
    s = re.sub(r"\\times\b", "×", s)
    s = re.sub(r"\\cdot\b", "·", s)
    s = re.sub(r"\\circ\b", "°", s)
    s = s.replace("\\%", "%")
    s = re.sub(r"\\(?:quad|qquad|[,;:!])", " ", s)
    s = re.sub(r"\\(?:mathrm|textrm|text|mathbf|mathit|operatorname|rm)\b", "", s)
    s = re.sub(r"\^\s*\{?\s*2\s*\}?", "²", s)
    s = re.sub(r"\^\s*\{?\s*3\s*\}?", "³", s)
    s = re.sub(r"\^\s*\{?\s*°\s*\}?", "°", s)
    s = s.replace("{", "").replace("}", "")
    s = re.sub(r"(?<=\d)\s+(?=[\d.])", "", s)
    s = re.sub(r"(?<=\.)\s+(?=\d)", "", s)
    s = re.sub(r"(?<=[a-zA-Z])\s+(?=[a-zA-Z²³])", "", s)
    s = re.sub(r"\s*~\s*", "~", s)
    s = re.sub(r"(?<=\d)\s+(?=[a-zA-Z²³°])", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _fold_latex_math(text: str) -> str:
    if "$" not in text and "\\(" not in text:
        return text
    return _LATEX_INLINE_PATTERN.sub(_fold_latex_match, text)


def _header_declares_non_length_unit(header: str) -> bool:
    cleaned = header.strip()
    if not cleaned:
        return False
    # If the header explicitly declares a length unit at the end (e.g. "110kV线路退距/m"),
    # treat it as a length metric rather than a non-length column.
    if _extract_header_length_unit(cleaned) is not None:
        return False
    return bool(_NON_LENGTH_UNIT_SPEC_RE.search(cleaned))


def _extract_header_length_unit(header: str) -> str | None:
    cleaned = header.strip()
    if not cleaned:
        return None
    if _HEADER_KM_UNIT_RE.search(cleaned):
        return "km"
    if _HEADER_M_UNIT_RE.search(cleaned):
        return "m"
    return None


class _HTMLTableGridParser(HTMLParser):
    """Minimal stdlib HTML table parser expanding rowspan/colspan into a 2D text grid."""

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self._in_row = False
        self._in_cell = False
        self._cell_buf: list[str] = []
        self._cell_rowspan = 1
        self._cell_colspan = 1
        self._current_row_idx = -1
        self._current_col_idx = 0
        self._pending_spans: dict[tuple[int, int], str] = {}

    def _fill_pending(self, row: list[str]) -> None:
        while (self._current_row_idx, self._current_col_idx) in self._pending_spans:
            row.append(self._pending_spans.pop((self._current_row_idx, self._current_col_idx)))
            self._current_col_idx += 1

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        if tag_l == "tr":
            self._in_row = True
            self._current_row_idx += 1
            self._current_col_idx = 0
            self.rows.append([])
            self._fill_pending(self.rows[-1])
        elif tag_l in {"td", "th"} and self._in_row:
            self._in_cell = True
            self._cell_buf = []
            attr_map = {k.lower(): (v or "") for k, v in attrs}
            try:
                self._cell_rowspan = max(1, int(attr_map.get("rowspan") or 1))
            except ValueError:
                self._cell_rowspan = 1
            try:
                self._cell_colspan = max(1, int(attr_map.get("colspan") or 1))
            except ValueError:
                self._cell_colspan = 1
        elif tag_l == "br" and self._in_cell:
            self._cell_buf.append(" ")

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._cell_buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if tag_l in {"td", "th"} and self._in_cell:
            self._in_cell = False
            text_val = re.sub(r"\s+", " ", "".join(self._cell_buf)).strip()
            row = self.rows[-1]
            self._fill_pending(row)
            start_col = self._current_col_idx
            for c_off in range(self._cell_colspan):
                row.append(text_val)
                for r_off in range(1, self._cell_rowspan):
                    self._pending_spans[(self._current_row_idx + r_off, start_col + c_off)] = text_val
                self._current_col_idx += 1
            self._fill_pending(row)
        elif tag_l == "tr" and self._in_row:
            self._fill_pending(self.rows[-1])
            self._in_row = False


def _linearize_table_grid(grid: list[list[str]], *, caption: str = "") -> str:
    if not grid:
        return ""
    col_headers = grid[0] if grid else []
    top_left = col_headers[0].strip() if col_headers else ""
    first_row_has_length = bool(col_headers and _extract_header_length_unit(col_headers[0]))
    start_row = 0 if first_row_has_length else 1

    clauses: list[str] = []
    for r_idx in range(start_row, len(grid)):
        row = grid[r_idx]
        if not row:
            continue
        row_header = row[0].strip() if row else ""
        row_unit = _extract_header_length_unit(row_header)
        row_non_len = _header_declares_non_length_unit(row_header)
        col0_unit = _extract_header_length_unit(top_left) if r_idx > 0 else None

        start_col = 0 if (r_idx > 0 and col0_unit is not None) else 1
        for c_idx in range(start_col, len(row)):
            cell = row[c_idx].strip()
            if not cell:
                continue
            col_header = col_headers[c_idx].strip() if (r_idx > 0 and c_idx < len(col_headers)) else ""
            col_unit = _extract_header_length_unit(col_header)
            col_non_len = _header_declares_non_length_unit(col_header)

            normalized_cell = cell
            if _BARE_NUMERIC_CELL_RE.match(cell):
                inherited_unit: str | None = None
                if c_idx > 0 and row_unit and not row_non_len:
                    inherited_unit = row_unit
                elif col_unit and not col_non_len and not row_non_len:
                    inherited_unit = col_unit
                if inherited_unit:
                    normalized_cell = f"{cell}{inherited_unit}"

            # Build semantic context only for cells carrying distance or informative text
            if _extract_raw_distance_constraints_m(normalized_cell):
                context_parts: list[str] = []
                if caption:
                    context_parts.append(caption)
                if top_left and r_idx > 0 and c_idx > 0:
                    if row_unit:
                        # Row-oriented table: top_left labels col_header (e.g. "工程级别 1")
                        if col_header:
                            context_parts.append(f"{top_left} {col_header}")
                        if row_header:
                            context_parts.append(row_header)
                    else:
                        # Column-oriented table: top_left labels row_header (e.g. "电压等级/kV 1~10")
                        if row_header:
                            context_parts.append(f"{top_left} {row_header}")
                        if col_header:
                            context_parts.append(col_header)
                else:
                    if row_header and c_idx > 0:
                        context_parts.append(row_header)
                    if col_header and r_idx > 0:
                        context_parts.append(col_header)
                context_parts.append(normalized_cell)
                clauses.append(" ".join(part for part in context_parts if part))

    if not clauses:
        # Preserve non-distance table text cleanly without injecting false units
        return "\n".join(" ".join(cell for cell in row if cell) for row in grid if any(row))
    return "；\n".join(clauses)


def _extract_preceding_caption(prefix_text: str) -> str:
    for line in reversed(prefix_text.splitlines()):
        stripped = re.sub(r"^[#>\-\s]+", "", line).strip()
        if not stripped:
            continue
        if len(stripped) <= 80 and not _extract_raw_distance_constraints_m(stripped):
            return stripped
        break
    return ""


def _parse_html_tables(text: str) -> str:
    if "<table" not in text.lower():
        return text

    parts: list[str] = []
    last_end = 0
    for match in _HTML_TABLE_PATTERN.finditer(text):
        parts.append(text[last_end:match.start()])
        parser = _HTMLTableGridParser()
        parser.feed(match.group(0))
        parser.close()
        caption = _extract_preceding_caption(text[:match.start()])
        linearized = _linearize_table_grid(parser.rows, caption=caption)
        if linearized:
            parts.append("\n" + linearized + "\n")
        last_end = match.end()
    parts.append(text[last_end:])
    return "".join(parts)


_MD_SEPARATOR_ROW_RE = re.compile(r"^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$")


def _split_md_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _parse_markdown_tables(text: str) -> str:
    if "|" not in text:
        return text
    lines = text.splitlines()
    out: list[str] = []
    idx = 0
    while idx < len(lines):
        if (
            idx + 1 < len(lines)
            and "|" in lines[idx]
            and _MD_SEPARATOR_ROW_RE.match(lines[idx + 1])
        ):
            grid: list[list[str]] = [_split_md_row(lines[idx])]
            j = idx + 2
            while j < len(lines) and "|" in lines[j] and lines[j].strip():
                if not _MD_SEPARATOR_ROW_RE.match(lines[j]):
                    grid.append(_split_md_row(lines[j]))
                j += 1
            caption = _extract_preceding_caption("\n".join(out))
            linearized = _linearize_table_grid(grid, caption=caption)
            if linearized:
                out.append(linearized)
            idx = j
            continue
        out.append(lines[idx])
        idx += 1
    return "\n".join(out)


def preprocess_evidence_text(text: str) -> str:
    """Normalize MinerU LaTeX math blocks, Markdown emphasis, and HTML/Markdown tables."""
    if not text:
        return ""
    cleaned = _fold_latex_math(text)
    cleaned = cleaned.replace("**", "").replace("`", "")
    cleaned = _parse_html_tables(cleaned)
    cleaned = _parse_markdown_tables(cleaned)
    return cleaned


def normalize_constraint_subject(subject: str | None) -> str | None:
    """Normalize a subject / road_class / category hint into a canonical key."""
    raw = str(subject or "").strip().lower()
    if not raw:
        return None
    if raw.startswith("river_") or raw.endswith("_river"):
        return "river"
    for canonical, aliases in SUBJECT_ALIAS_GROUPS.items():
        for alias in aliases:
            if alias.lower() == raw or alias.lower() in raw:
                return canonical
    if "高速" in raw and "铁" not in raw:
        return "expressway"
    grade = normalize_feature_grade(raw)
    if grade and grade.startswith("river_"):
        return "river"
    return None


def normalize_feature_grade(grade: str | None) -> str | None:
    """Normalize a feature/river grade hint into a canonical grade key."""
    raw = str(grade or "").strip().lower()
    if not raw:
        return None
    for canonical, aliases in FEATURE_GRADE_ALIAS_GROUPS.items():
        for alias in aliases:
            if alias.lower() == raw or alias.lower() in raw:
                return canonical
    for canonical, patterns in _GRADE_REGEX_MATCHERS.items():
        if any(pat.search(raw) for pat in patterns):
            return canonical
    return None


def normalize_context_qualifier(qualifier: str | None) -> str | None:
    """Normalize a location/zone/terrain qualifier into a canonical key."""
    raw = str(qualifier or "").strip().lower()
    if not raw:
        return None
    for canonical, aliases in CONTEXT_QUALIFIER_ALIAS_GROUPS.items():
        for alias in aliases:
            if alias.lower() == raw or alias.lower() in raw:
                return canonical
    return None


def _split_chunk_subclauses(chunk: str) -> list[str]:
    """Split a coarse clause on commas and enumeration commas (`、`) when multi-distance."""
    colon_match = re.match(r"^([^：:\n]{1,48})[：:]\s*(.+)$", chunk)
    colon_prefix = ""
    body = chunk
    if colon_match:
        candidate_prefix = colon_match.group(1).strip()
        candidate_body = colon_match.group(2).strip()
        if candidate_prefix and candidate_body and not _extract_raw_distance_constraints_m(candidate_prefix):
            colon_prefix = candidate_prefix
            body = candidate_body

    comma_parts = [p.strip() for p in re.split(r"[，,]+", body) if p and p.strip()]
    if len(comma_parts) > 1 and sum(1 for p in comma_parts if _extract_raw_distance_constraints_m(p)) >= 2:
        intermediate = comma_parts
    else:
        intermediate = [body]

    result: list[str] = []
    for part in intermediate:
        enum_parts = [p.strip() for p in re.split(r"、+", part) if p and p.strip()]
        if len(enum_parts) > 1 and sum(1 for p in enum_parts if _extract_raw_distance_constraints_m(p)) >= 2:
            sub_parts = enum_parts
        else:
            sub_parts = [part]
        for sub in sub_parts:
            result.append(f"{colon_prefix}：{sub}" if colon_prefix else sub)
    return result


def _split_clauses(text: str) -> list[str]:
    """Split regulation text into semantic clauses while preserving multi-item lists."""
    if not text:
        return []
    prepared = preprocess_evidence_text(text)
    coarse = [part.strip() for part in _CLAUSE_SPLIT_PATTERN.split(prepared) if part and part.strip()]
    clauses: list[str] = []
    for chunk in coarse:
        clauses.extend(_split_chunk_subclauses(chunk))
    return clauses


def _split_clauses_with_context(prepared_text: str) -> list[_ClauseRecord]:
    """Split preprocessed text into clauses while tracking preceding section headings."""
    if not prepared_text:
        return []
    records: list[_ClauseRecord] = []
    current_heading = ""
    for raw_line in prepared_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        cleaned_line = re.sub(r"^#{1,6}\s*", "", line).strip()
        if (
            _HEADING_LINE_RE.match(line)
            and len(cleaned_line) <= 100
            and not _extract_raw_distance_constraints_m(cleaned_line)
        ):
            current_heading = cleaned_line
            continue
        coarse = [part.strip() for part in _CLAUSE_SPLIT_PATTERN.split(line) if part and part.strip()]
        for chunk in coarse:
            for sub in _split_chunk_subclauses(chunk):
                constraints = _extract_raw_distance_constraints_m(sub)
                context_text = f"{current_heading} {sub}".strip() if current_heading else sub
                records.append(
                    _ClauseRecord(
                        text=sub,
                        context_text=context_text,
                        constraints=constraints,
                    )
                )
    return records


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


def _clause_matches_grade(clause: str, canonical_grade: str) -> bool:
    lowered = clause.lower()
    aliases = FEATURE_GRADE_ALIAS_GROUPS.get(canonical_grade, ())
    if any(alias.lower() in lowered for alias in aliases):
        return True
    patterns = _GRADE_REGEX_MATCHERS.get(canonical_grade, ())
    return any(pat.search(lowered) for pat in patterns)


def _clause_grades(clause: str) -> set[str]:
    return {key for key in FEATURE_GRADE_ALIAS_GROUPS if _clause_matches_grade(clause, key)}


def _clause_matches_qualifier(clause: str, canonical_qualifier: str) -> bool:
    lowered = clause.lower()
    if canonical_qualifier == "levee_land":
        # Clauses defining outer zone "护堤地以外 XX米" belong to safety_protection_zone, not levee_land.
        if _OUTER_BEYOND_LEVEE_RE.search(clause):
            return False
    aliases = CONTEXT_QUALIFIER_ALIAS_GROUPS.get(canonical_qualifier, ())
    return any(alias.lower() in lowered for alias in aliases)


def _clause_qualifiers(clause: str, *, family: str | None = None) -> set[str]:
    if family and family in CONTEXT_QUALIFIER_FAMILIES:
        keys = CONTEXT_QUALIFIER_FAMILIES[family].keys()
    else:
        keys = CONTEXT_QUALIFIER_ALIAS_GROUPS.keys()
    return {key for key in keys if _clause_matches_qualifier(clause, key)}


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


def _extract_raw_distance_constraints_m(text: str) -> list[dict[str, Any]]:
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


def extract_distance_constraints_m(text: str) -> list[dict[str, Any]]:
    """Extract all distance constraints with units from regulation text, normalized to meters.

    Supports:
    - MinerU LaTeX expressions (`$2 0 0 \\mathrm { m }$`, `$1 0 \\mathrm { m } \\sim 2 0 \\mathrm { m }$`)
    - HTML & Markdown tables with header/row-header length unit inheritance (excluding `kV`/`m²`/`㎡`/`°`)
    - Units: `米`, `m`, `公里`, `千米`, `km` (ignores area/volume units such as `平方米`, `m2`, `m²`)
    - Ranges: `20~30 m`, `20～30米`, `20-30米`, `20至30米`, `0.5~1.5公里`
    - Single values: `30米`, `≥30 m`, `不少于30米`, `1.5公里`
    """
    if not text:
        return []
    prepared = preprocess_evidence_text(text)
    return _extract_raw_distance_constraints_m(prepared)


def _match_dual_tier_river_composite(
    *,
    target: float,
    records: list[_ClauseRecord],
    tolerance_m: float,
) -> dict[str, Any] | None:
    outer_records = [r for r in records if _OUTER_BEYOND_LEVEE_RE.search(r.context_text)]
    if not outer_records:
        return None
    outer_set = {id(r) for r in outer_records}
    levee_records = [
        r
        for r in records
        if id(r) not in outer_set and _LEVEE_ZONE_HINT_RE.search(r.context_text)
    ]
    if not levee_records:
        return None

    for levee_rec in levee_records:
        for outer_rec in outer_records:
            for c1 in levee_rec.constraints:
                for c2 in outer_rec.constraints:
                    min_sum = c1["min_m"] + c2["min_m"]
                    max_sum = c1["max_m"] + c2["max_m"]
                    if (min_sum - tolerance_m) <= target <= (max_sum + tolerance_m):
                        return {
                            "raw": f"{c1['raw']} + {c2['raw']}",
                            "kind": "composite",
                            "min_m": min_sum,
                            "max_m": max_sum,
                            "unit": "m",
                            "components": [c1, c2],
                        }
    return None


def verify_distance_grounded_in_evidence(
    *,
    distance_m: float,
    evidence_text: str,
    target_subject: str | None = None,
    feature_grade: str | None = None,
    context_qualifier: str | None = None,
    tolerance_m: float = 1e-3,
) -> tuple[bool, dict[str, Any]]:
    """Verify that `distance_m` matches a single value or interval extracted from `evidence_text`.

    When `target_subject`, `feature_grade`, or `context_qualifier` normalize to known
    canonical keys, matching is scoped to clauses matching those constraints whenever
    differentiated clauses exist in `evidence_text`, preventing cross-grade / cross-zone
    misapplication (e.g. applying a 5m township-road setback to an expressway, an 8m
    ordinary-railway setback to HSR, or a 30m Minjiang trunk levee setback to a county river).
    """
    target = float(distance_m)
    canonical_grade = normalize_feature_grade(feature_grade) or normalize_feature_grade(target_subject)
    canonical_subject = normalize_constraint_subject(target_subject)
    if canonical_subject is None and canonical_grade and canonical_grade.startswith("river_"):
        canonical_subject = "river"
    canonical_qualifier = normalize_context_qualifier(context_qualifier)

    prepared_text = preprocess_evidence_text(evidence_text)

    if (canonical_subject is not None or canonical_grade is not None or canonical_qualifier is not None) and prepared_text:
        all_records = [rec for rec in _split_clauses_with_context(prepared_text) if rec.constraints]
        scoped_records = list(all_records)
        active_scope_kind: str | None = None

        # 1. Subject scoping
        if canonical_subject is not None:
            subject_matched = [
                rec for rec in scoped_records if _clause_matches_subject(rec.context_text, canonical_subject)
            ]
            other_subject_records = [
                rec for rec in scoped_records if (_clause_subjects(rec.text) - {canonical_subject})
            ]
            if subject_matched:
                scoped_records = subject_matched
                active_scope_kind = "subject"
            elif other_subject_records:
                return False, {
                    "distance_m": target,
                    "mismatch_type": "subject_clause_mismatch",
                    "target_subject": canonical_subject,
                    "feature_grade": canonical_grade,
                    "context_qualifier": canonical_qualifier,
                    "matched_clauses": [],
                    "extracted_constraints": _extract_raw_distance_constraints_m(prepared_text),
                    "matched_constraint": None,
                    "reason": (
                        f"cited evidence specifies distance constraints for other subjects "
                        f"but does not cover '{canonical_subject}'"
                    ),
                }

        # 2. Grade scoping (e.g. river_major vs river_municipal vs river_county)
        if canonical_grade is not None and scoped_records:
            grade_matched = [
                rec for rec in scoped_records if _clause_matches_grade(rec.context_text, canonical_grade)
            ]
            other_grade_records = [
                rec for rec in scoped_records if (_clause_grades(rec.context_text) - {canonical_grade})
            ]
            if grade_matched:
                scoped_records = grade_matched
                active_scope_kind = "grade"
            elif other_grade_records:
                return False, {
                    "distance_m": target,
                    "mismatch_type": "grade_clause_mismatch",
                    "target_subject": canonical_subject,
                    "feature_grade": canonical_grade,
                    "context_qualifier": canonical_qualifier,
                    "matched_clauses": [],
                    "extracted_constraints": [c for r in scoped_records for c in r.constraints],
                    "matched_constraint": None,
                    "reason": (
                        f"cited evidence specifies distance constraints for other feature grades "
                        f"but does not cover '{canonical_grade}'"
                    ),
                }

        # 3. Context qualifier scoping (railway location / river zone / terrain)
        if canonical_qualifier is not None and canonical_qualifier != "combined_river_setback" and scoped_records:
            qual_family = _QUALIFIER_TO_FAMILY.get(canonical_qualifier)
            qual_matched = [
                rec for rec in scoped_records if _clause_matches_qualifier(rec.context_text, canonical_qualifier)
            ]
            other_qual_records = [
                rec
                for rec in scoped_records
                if (_clause_qualifiers(rec.context_text, family=qual_family) - {canonical_qualifier})
            ]
            if qual_matched:
                scoped_records = qual_matched
                active_scope_kind = "qualifier"
            elif other_qual_records:
                return False, {
                    "distance_m": target,
                    "mismatch_type": "qualifier_clause_mismatch",
                    "target_subject": canonical_subject,
                    "feature_grade": canonical_grade,
                    "context_qualifier": canonical_qualifier,
                    "matched_clauses": [],
                    "extracted_constraints": [c for r in scoped_records for c in r.constraints],
                    "matched_constraint": None,
                    "reason": (
                        f"cited evidence specifies distance constraints for other qualifiers "
                        f"but does not cover '{canonical_qualifier}'"
                    ),
                }

        if active_scope_kind is not None and scoped_records:
            scoped_constraints = [item for rec in scoped_records for item in rec.constraints]
            matched_clause_texts = [rec.text for rec in scoped_records]
            for constraint in scoped_constraints:
                if (constraint["min_m"] - tolerance_m) <= target <= (constraint["max_m"] + tolerance_m):
                    details: dict[str, Any] = {
                        "distance_m": target,
                        "target_subject": canonical_subject,
                        "matched_clauses": matched_clause_texts,
                        "extracted_constraints": scoped_constraints,
                        "matched_constraint": constraint,
                        "reason": "matched_subject_clause",
                    }
                    if canonical_grade:
                        details["feature_grade"] = canonical_grade
                    if canonical_qualifier:
                        details["context_qualifier"] = canonical_qualifier
                    return True, details

            # Dual-tier river setback composite sum (护堤地 + 护堤地以外安全保护区)
            is_river_scope = canonical_subject == "river" or bool(
                canonical_grade and canonical_grade.startswith("river_")
            )
            if is_river_scope and canonical_qualifier in {None, "combined_river_setback"}:
                composite = _match_dual_tier_river_composite(
                    target=target,
                    records=scoped_records,
                    tolerance_m=tolerance_m,
                )
                if composite is not None:
                    details = {
                        "distance_m": target,
                        "target_subject": canonical_subject,
                        "matched_clauses": matched_clause_texts,
                        "extracted_constraints": scoped_constraints,
                        "matched_constraint": composite,
                        "reason": "matched_dual_tier_river_setback",
                    }
                    if canonical_grade:
                        details["feature_grade"] = canonical_grade
                    if canonical_qualifier:
                        details["context_qualifier"] = canonical_qualifier
                    return True, details

            mismatch_type = (
                "qualifier_clause_mismatch"
                if active_scope_kind == "qualifier"
                else (
                    "grade_clause_mismatch"
                    if active_scope_kind == "grade"
                    else "subject_clause_mismatch"
                )
            )
            details = {
                "distance_m": target,
                "mismatch_type": mismatch_type,
                "target_subject": canonical_subject,
                "matched_clauses": matched_clause_texts,
                "extracted_constraints": scoped_constraints,
                "matched_constraint": None,
                "reason": (
                    f"distance_m={target} does not match the clause for subject "
                    f"'{canonical_subject}'"
                    + (f", grade '{canonical_grade}'" if canonical_grade else "")
                    + (f", qualifier '{canonical_qualifier}'" if canonical_qualifier else "")
                    + " in cited evidence"
                ),
            }
            if canonical_grade:
                details["feature_grade"] = canonical_grade
            if canonical_qualifier:
                details["context_qualifier"] = canonical_qualifier
            return False, details

    constraints = _extract_raw_distance_constraints_m(prepared_text)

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
    "CONTEXT_QUALIFIER_ALIAS_GROUPS",
    "FEATURE_GRADE_ALIAS_GROUPS",
    "SUBJECT_ALIAS_GROUPS",
    "extract_distance_constraints_m",
    "normalize_constraint_subject",
    "normalize_context_qualifier",
    "normalize_feature_grade",
    "preprocess_evidence_text",
    "verify_distance_grounded_in_evidence",
]
