"""Shared text normalization, standard-code extraction, and query tokenization."""

from __future__ import annotations

import re
from typing import Sequence

STANDARD_CODE_QUERY_PATTERN = re.compile(
    r"""
    (?P<code>
        [A-Z]{1,6}\d{0,4}
        (?:\s*[/_]\s*[A-Z])?
        (?:\s*[-_/]?\s*\d+(?:\.\d+)*)+
        \s*[-—]\s*\d{4}
    )
    """,
    re.VERBOSE,
)
COMPACT_STANDARD_CODE_PATTERN = re.compile(r"^[A-Z]{2,10}\d{6,}$")

PROVINCE_STANDARD_PREFIXES: dict[str, str] = {
    "北京市": "DB11",
    "天津市": "DB12",
    "河北省": "DB13",
    "山西省": "DB14",
    "内蒙古自治区": "DB15",
    "辽宁省": "DB21",
    "吉林省": "DB22",
    "黑龙江省": "DB23",
    "上海市": "DB31",
    "江苏省": "DB32",
    "浙江省": "DB33",
    "安徽省": "DB34",
    "福建省": "DB35",
    "江西省": "DB36",
    "山东省": "DB37",
    "河南省": "DB41",
    "湖北省": "DB42",
    "湖南省": "DB43",
    "广东省": "DB44",
    "广西壮族自治区": "DB45",
    "海南省": "DB46",
    "重庆市": "DB50",
    "四川省": "DB51",
    "贵州省": "DB52",
    "云南省": "DB53",
    "西藏自治区": "DB54",
    "陕西省": "DB61",
    "甘肃省": "DB62",
    "青海省": "DB63",
    "宁夏回族自治区": "DB64",
    "新疆维吾尔自治区": "DB65",
}

REGION_STANDARD_PREFIXES: dict[str, str] = PROVINCE_STANDARD_PREFIXES

ADCODE_PREFIXES: dict[str, str] = {
    prefix.removeprefix("DB"): prefix for prefix in PROVINCE_STANDARD_PREFIXES.values()
}

QUERY_STOP_WORDS: set[str] = {
    "查一下",
    "查询",
    "检索",
    "有哪些",
    "哪些",
    "相关",
    "标准",
    "规范",
    "一下",
    "请问",
    "关于",
    "什么",
    "怎么",
    "如何",
    "以及",
    "或者",
    "请",
    "的",
    "有",
    "吗",
    "？",
    "?",
    "和",
    "与",
}

_CLAUSE_SPLIT_PATTERN = re.compile(
    r"[\s,，。；;：:！!？?\(\)（）\[\]【】《》<>\"'‘’“”、/\\|·~`@#\$%\^&\*\+=—_-]+"
)
_TOKEN_PART_PATTERN = re.compile(r"[A-Za-z0-9]+|[\u4e00-\u9fff]+")
_PARTICLE_SPLIT_PATTERN = re.compile(r"[的吗呢吧啊请了]+")
_EDGE_CONNECTORS = "和与及在中对有为按从到或是"
_MULTI_CHAR_STOP_WORDS = sorted(
    (word for word in QUERY_STOP_WORDS if len(word) >= 2 and re.search(r"[\u4e00-\u9fff]", word)),
    key=len,
    reverse=True,
)


def region_aliases(name: str) -> list[str]:
    """Return normalized regional name aliases ordered from longest to shortest."""
    if not name:
        return []
    raw_aliases = {
        name,
        name.removesuffix("省"),
        name.removesuffix("市"),
        name.removesuffix("特别行政区"),
        name.removesuffix("壮族自治区"),
        name.removesuffix("回族自治区"),
        name.removesuffix("维吾尔自治区"),
        name.removesuffix("自治区"),
    }
    normalized = [
        re.sub(r"\s+", "", alias).lower()
        for alias in raw_aliases
        if alias and re.sub(r"\s+", "", alias)
    ]
    seen: set[str] = set()
    ordered: list[str] = []
    for alias in sorted(normalized, key=len, reverse=True):
        if alias not in seen:
            seen.add(alias)
            ordered.append(alias)
    return ordered


_ALL_REGION_ALIASES_DESC: tuple[str, ...] = tuple(
    sorted(
        {
            alias
            for region_name in PROVINCE_STANDARD_PREFIXES
            for alias in region_aliases(region_name)
            if len(alias) >= 2
        },
        key=len,
        reverse=True,
    )
)


def normalize_standard_code(value: str | None) -> str:
    """Normalize a standard code to lowercase alphanumeric characters."""
    return re.sub(r"[^0-9a-z]+", "", (value or "").strip().lower())


def extract_standard_code(query: str) -> str | None:
    """Extract and normalize a standard code from a user query if present."""
    upper_query = (query or "").upper().strip()
    if not upper_query:
        return None

    match = STANDARD_CODE_QUERY_PATTERN.search(upper_query)
    if match:
        normalized = normalize_standard_code(match.group("code"))
        if normalized:
            return normalized

    compact_query = re.sub(r"[^0-9A-Z]+", "", upper_query)
    if (
        COMPACT_STANDARD_CODE_PATTERN.fullmatch(compact_query)
        and compact_query[-4:].isdigit()
    ):
        normalized = normalize_standard_code(compact_query)
        if normalized:
            return normalized
    return None


def extract_region_prefixes(value: str) -> set[str]:
    """Resolve DBxx standard prefixes from a region name or adcode string."""
    compact = re.sub(r"\s+", "", value or "").lower()
    if not compact:
        return set()

    prefixes: set[str] = set()
    if len(compact) >= 2 and compact[:2].isdigit() and compact[:2] in ADCODE_PREFIXES:
        prefixes.add(ADCODE_PREFIXES[compact[:2]])

    for region_name, prefix in PROVINCE_STANDARD_PREFIXES.items():
        aliases = region_aliases(region_name)
        if any(alias and alias in compact for alias in aliases):
            prefixes.add(prefix)
    return prefixes


def _strip_excluded_phrases(text: str, excluded_phrases: Sequence[str]) -> str:
    cleaned = text
    phrases = sorted(
        {p.strip() for p in excluded_phrases if p and p.strip()},
        key=len,
        reverse=True,
    )
    for phrase in phrases:
        cleaned = re.sub(re.escape(phrase), " ", cleaned, flags=re.IGNORECASE)
    return cleaned


def _split_known_regions(cjk_span: str) -> list[str]:
    if len(cjk_span) <= 4:
        return [cjk_span]
    for alias in _ALL_REGION_ALIASES_DESC:
        idx = cjk_span.find(alias)
        if idx != -1:
            parts: list[str] = []
            before = cjk_span[:idx]
            after = cjk_span[idx + len(alias) :]
            if before:
                parts.extend(_split_known_regions(before))
            parts.append(alias)
            if after:
                parts.extend(_split_known_regions(after))
            return parts
    return [cjk_span]


def _segment_cjk_span(span: str) -> tuple[list[str], list[str]]:
    """Segment a pure CJK span into primary terms and secondary bigram terms."""
    primary: list[str] = []
    secondary: list[str] = []

    for sub_span in _PARTICLE_SPLIT_PATTERN.split(span):
        trimmed = sub_span.strip(_EDGE_CONNECTORS)
        if len(trimmed) < 2 or trimmed in QUERY_STOP_WORDS:
            continue

        for piece in _split_known_regions(trimmed):
            piece = piece.strip(_EDGE_CONNECTORS)
            length = len(piece)
            if length < 2 or piece in QUERY_STOP_WORDS:
                continue

            if length <= 4:
                primary.append(piece)
                if length == 4:
                    secondary.append(piece[:2])
                    secondary.append(piece[2:])
            else:
                # Extract bounded 2-4 char domain phrases instead of sending long
                # unbroken sentences to SQL ILIKE.
                for idx in range(0, length - 3, 4):
                    primary.append(piece[idx : idx + 4])
                if length % 4 != 0:
                    primary.append(piece[-4:])

                for idx in range(0, length - 1, 2):
                    primary.append(piece[idx : idx + 2])
                if length % 2 != 0:
                    primary.append(piece[-2:])

                if length <= 12:
                    for idx in range(1, length - 1, 2):
                        secondary.append(piece[idx : idx + 2])

    return primary, secondary


def _is_valid_term(term: str) -> bool:
    if not term or term in QUERY_STOP_WORDS:
        return False
    if re.fullmatch(r"[A-Za-z0-9]+", term):
        return len(term) >= 2
    return len(term) >= 2


def tokenize_query(
    query: str,
    *,
    excluded_phrases: Sequence[str] = (),
    max_terms: int = 10,
) -> list[str]:
    """Tokenize a search query into bounded keyword terms.

    Uses ``jieba.cut_for_search`` when ``jieba`` is importable; otherwise falls
    back to deterministic CJK/ASCII/number clause segmentation so long unbroken
    CJK spans are decomposed into 2-4 char phrases and bigrams.
    """
    if not query or max_terms <= 0:
        return []

    cleaned = _strip_excluded_phrases(query.strip(), excluded_phrases)

    try:
        import jieba  # type: ignore[import-not-found]
    except ImportError:
        jieba = None

    primary_terms: list[str] = []
    secondary_terms: list[str] = []

    if jieba is not None:
        for clause in _CLAUSE_SPLIT_PATTERN.split(cleaned):
            if not clause:
                continue
            for part in _TOKEN_PART_PATTERN.findall(clause):
                if re.fullmatch(r"[A-Za-z0-9]+", part):
                    if _is_valid_term(part):
                        primary_terms.append(part)
                else:
                    for word in jieba.cut_for_search(part):
                        token = word.strip()
                        if _is_valid_term(token):
                            primary_terms.append(token)
    else:
        for stop_word in _MULTI_CHAR_STOP_WORDS:
            cleaned = cleaned.replace(stop_word, " ")
        for clause in _CLAUSE_SPLIT_PATTERN.split(cleaned):
            if not clause:
                continue
            for part in _TOKEN_PART_PATTERN.findall(clause):
                if re.fullmatch(r"[A-Za-z0-9]+", part):
                    if _is_valid_term(part):
                        primary_terms.append(part)
                else:
                    p_terms, s_terms = _segment_cjk_span(part)
                    primary_terms.extend(t for t in p_terms if _is_valid_term(t))
                    secondary_terms.extend(t for t in s_terms if _is_valid_term(t))

    deduped: list[str] = []
    seen_lower: set[str] = set()
    for term in [*primary_terms, *secondary_terms]:
        key = term.lower()
        if key not in seen_lower and _is_valid_term(term):
            seen_lower.add(key)
            deduped.append(term)
            if len(deduped) >= max_terms:
                break
    return deduped


__all__ = [
    "ADCODE_PREFIXES",
    "COMPACT_STANDARD_CODE_PATTERN",
    "PROVINCE_STANDARD_PREFIXES",
    "QUERY_STOP_WORDS",
    "REGION_STANDARD_PREFIXES",
    "STANDARD_CODE_QUERY_PATTERN",
    "extract_region_prefixes",
    "extract_standard_code",
    "normalize_standard_code",
    "region_aliases",
    "tokenize_query",
]
