"""化学式、上下标、希腊字母与中英混排精确字符偏移分词器。"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from .contracts import (
    CasValidationResult,
    ChemSpan,
    NormalizedProjection,
    ParsedQueryResult,
    TokenKind,
)

SUBSCRIPT_MAP: dict[str, str] = {
    "₀": "0", "₁": "1", "₂": "2", "₃": "3", "₄": "4",
    "₅": "5", "₆": "6", "₇": "7", "₈": "8", "₉": "9",
    "₊": "+", "₋": "-",
}

SUPERSCRIPT_MAP: dict[str, str] = {
    "⁰": "0", "¹": "1", "²": "2", "³": "3", "⁴": "4",
    "⁵": "5", "⁶": "6", "⁷": "7", "⁸": "8", "⁹": "9",
    "⁺": "+", "⁻": "-",
}

DASH_CHARS = {"－", "—", "–", "−", "‐", "‑", "﹣"}
GREEK_LETTERS = "αβγδεζηθικλμνξοπρστυφχψωΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩ"

CAS_PATTERN = re.compile(r"(?<!\d)(\d{2,7})-(\d{2})-(\d)(?!\d)")
GREEK_TERM_PATTERN = re.compile(
    rf"(?:[{GREEK_LETTERS}]|(?:alpha|beta|gamma|delta|omega))-[\u4e00-\u9fffA-Za-z0-9\-]+"
    r"|(?:[A-Z],[A-Z]-[A-Za-z\u4e00-\u9fff0-9\-]+)",
    re.IGNORECASE,
)
CONCENTRATION_PATTERN = re.compile(
    r"\d+(?:\.\d+)?\s*(?:[μu]?mol/L|mmol/L|mM|μM|uM|mol/L|M\b|mg/mL|g/L|wt%|v/v%|w/v%)",
    re.IGNORECASE,
)
PURITY_PATTERN = re.compile(r"(?:>=|≥|>)?\s*\d{2,3}(?:\.\d{1,3})?%")
VOLUME_MASS_PATTERN = re.compile(r"\d+(?:\.\d+)?\s*(?:mL|ml|L|kg|mg|g|μL|uL)\b")
GRADE_PATTERN = re.compile(
    r"(?:分析纯|优级纯|色谱纯|液相色谱纯|化学纯|保证试剂|光谱纯|"
    r"(?:超干|无水)(?![\u4e00-\u9fff])|"
    r"AR级|GR级|HPLC级|CP级|ACS级|A\.R\.|G\.R\.|C\.P\.|"
    r"\b(?:HPLC|AR|GR|CP|ACS|Anhydrous)\b)",
    re.IGNORECASE,
)
FORMULA_PATTERN = re.compile(
    r"\b(?:(?:[A-Z][a-z]?\d*|\([A-Za-z0-9]+\)\d*){2,}(?:[+-]\d*|\d*[+-])?|"
    r"(?:HCl|NaCl|KCN|NaOH|KOH|MeOH|EtOH|MeCN|DMF|DMSO|THF|Ac2O))\b"
)
GENERAL_TERM_PATTERN = re.compile(r"[\u4e00-\u9fff]{2,}|[A-Za-z][A-Za-z0-9\-]{1,}")

KNOWN_ELEMENT_SYMBOLS = {
    "H", "He", "Li", "Be", "B", "C", "N", "O", "F", "Na", "Mg", "Al", "Si",
    "P", "S", "Cl", "K", "Ca", "Cr", "Mn", "Fe", "Co", "Ni", "Cu", "Zn",
    "Br", "Ag", "I", "Ba", "Hg", "Pb", "Ac", "Me", "Et", "Ph",
}


def normalize_with_provenance(raw_text: str) -> NormalizedProjection:
    """将全角、上下标与组合音调符规范化，同时保留每字符到原文 [start, end) 的精确投影。"""
    norm_chars: list[str] = []
    char_spans: list[tuple[int, int]] = []
    had_fullwidth = False
    had_sub_super = False
    had_combining = False

    idx = 0
    total_len = len(raw_text)
    while idx < total_len:
        ch = raw_text[idx]
        # 聚合紧随其后的组合变音符号（如 e + \u0301），确保偏移映射覆盖完整字素簇
        cluster_end = idx + 1
        while cluster_end < total_len and unicodedata.combining(raw_text[cluster_end]) > 0:
            had_combining = True
            cluster_end += 1
        cluster = raw_text[idx:cluster_end]

        if len(cluster) == 1 and ch in SUBSCRIPT_MAP:
            had_sub_super = True
            norm_chars.append(SUBSCRIPT_MAP[ch])
            char_spans.append((idx, cluster_end))
        elif len(cluster) == 1 and ch in SUPERSCRIPT_MAP:
            had_sub_super = True
            norm_chars.append(SUPERSCRIPT_MAP[ch])
            char_spans.append((idx, cluster_end))
        elif len(cluster) == 1 and ch in DASH_CHARS:
            had_fullwidth = True
            norm_chars.append("-")
            char_spans.append((idx, cluster_end))
        elif len(cluster) == 1 and ch in GREEK_LETTERS:
            norm_chars.append(ch)
            char_spans.append((idx, cluster_end))
        elif cluster_end > idx + 1:
            # 去除组合变音符保留基础拉丁字符，同时整簇映射到原始 [idx, cluster_end)
            base_nfkc = unicodedata.normalize("NFKC", ch)
            for out_ch in base_nfkc:
                norm_chars.append(out_ch)
                char_spans.append((idx, cluster_end))
        else:
            cp = ord(ch)
            if 0xFF01 <= cp <= 0xFF5E or cp == 0x3000:
                had_fullwidth = True
            expanded = unicodedata.normalize("NFKC", ch)
            if ch == "µ":
                expanded = "μ"
            for out_ch in expanded:
                norm_chars.append(out_ch)
                char_spans.append((idx, cluster_end))

        idx = cluster_end

    return NormalizedProjection(
        raw_text=raw_text,
        normalized_text="".join(norm_chars),
        char_spans=tuple(char_spans),
        had_fullwidth=had_fullwidth,
        had_sub_super=had_sub_super,
        had_combining_marks=had_combining,
    )


def validate_cas_checksum(cas_candidate: str) -> CasValidationResult:
    """按国际 CAS 登记号校验和算法验证格式与末位校验数字。"""
    cleaned = cas_candidate.strip()
    match = CAS_PATTERN.fullmatch(cleaned)
    if not match:
        return CasValidationResult(
            raw_value=cas_candidate,
            canonical_cas="",
            is_valid_format=False,
            is_valid_checksum=False,
            expected_check_digit=None,
            actual_check_digit=None,
            diagnostic="INVALID_CAS_FORMAT",
        )
    part1, part2, check_str = match.group(1), match.group(2), match.group(3)
    if part1.startswith("0"):
        return CasValidationResult(
            raw_value=cas_candidate,
            canonical_cas=f"{part1}-{part2}-{check_str}",
            is_valid_format=False,
            is_valid_checksum=False,
            expected_check_digit=None,
            actual_check_digit=int(check_str),
            diagnostic="LEADING_ZERO_IN_CAS_PREFIX",
        )
    digits = part1 + part2
    weighted_sum = sum(int(digit) * (pos + 1) for pos, digit in enumerate(reversed(digits)))
    expected = weighted_sum % 10
    actual = int(check_str)
    valid_checksum = expected == actual
    return CasValidationResult(
        raw_value=cas_candidate,
        canonical_cas=f"{part1}-{part2}-{check_str}",
        is_valid_format=True,
        is_valid_checksum=valid_checksum,
        expected_check_digit=expected,
        actual_check_digit=actual,
        diagnostic="OK" if valid_checksum else f"CHECKSUM_MISMATCH(expected={expected},actual={actual})",
    )


def _is_plausible_formula(token: str) -> bool:
    if token in {"HCl", "NaCl", "KCN", "NaOH", "KOH", "MeOH", "EtOH", "MeCN", "DMF", "DMSO", "THF", "Ac2O"}:
        return True
    if any(ch.isdigit() for ch in token):
        elements = re.findall(r"[A-Z][a-z]?", token)
        return bool(elements) and all(elem in KNOWN_ELEMENT_SYMBOLS for elem in elements)
    return False


def _overlaps(occupied: list[tuple[int, int]], start: int, end: int) -> bool:
    return any(not (end <= s or start >= e) for s, e in occupied)


def tokenize_chemical_query(raw_query: str) -> ParsedQueryResult:
    """执行化学检索词多层次实体分词，并逐条校验原文字符区间精确对齐。"""
    projection = normalize_with_provenance(raw_query)
    norm_text = projection.normalized_text
    occupied: list[tuple[int, int]] = []
    spans: list[ChemSpan] = []
    cas_validations: list[CasValidationResult] = []

    def emit(kind: TokenKind, n_start: int, n_end: int, meta: dict[str, Any] | None = None) -> None:
        r_start, r_end = projection.raw_slice_for(n_start, n_end)
        spans.append(
            ChemSpan(
                kind=kind,
                normalized_text=norm_text[n_start:n_end],
                raw_text=raw_query[r_start:r_end],
                raw_start=r_start,
                raw_end=r_end,
                norm_start=n_start,
                norm_end=n_end,
                metadata=meta or {},
            )
        )
        occupied.append((n_start, n_end))

    # 1. CAS 号优先识别
    for m in CAS_PATTERN.finditer(norm_text):
        if _overlaps(occupied, m.start(), m.end()):
            continue
        check = validate_cas_checksum(m.group(0))
        cas_validations.append(check)
        emit(
            TokenKind.CAS_NUMBER,
            m.start(),
            m.end(),
            {"checksum_valid": check.is_valid_checksum, "diagnostic": check.diagnostic},
        )

    # 2. 希腊字母前缀或构型前缀化学词（如 α-溴代苯丙酮、N,N-dimethylformamide）
    for m in GREEK_TERM_PATTERN.finditer(norm_text):
        if _overlaps(occupied, m.start(), m.end()):
            continue
        emit(TokenKind.GREEK_CHEM_TERM, m.start(), m.end(), {"has_greek": any(c in GREEK_LETTERS for c in m.group(0))})

    # 3. 浓度与纯度百分比、包装体积质量
    for m in CONCENTRATION_PATTERN.finditer(norm_text):
        if not _overlaps(occupied, m.start(), m.end()):
            emit(TokenKind.CONCENTRATION, m.start(), m.end())

    for m in PURITY_PATTERN.finditer(norm_text):
        if not _overlaps(occupied, m.start(), m.end()):
            emit(TokenKind.PURITY_PERCENT, m.start(), m.end())

    for m in VOLUME_MASS_PATTERN.finditer(norm_text):
        if not _overlaps(occupied, m.start(), m.end()):
            emit(TokenKind.VOLUME_MASS, m.start(), m.end())

    # 4. 试剂等级（AR / GR / HPLC / 分析纯 / 无水）
    for m in GRADE_PATTERN.finditer(norm_text):
        if not _overlaps(occupied, m.start(), m.end()):
            emit(TokenKind.GRADE_MARKER, m.start(), m.end())

    # 5. 化学式（H2SO4 / KMnO4 / CHCl3 / KCN）
    for m in FORMULA_PATTERN.finditer(norm_text):
        if _overlaps(occupied, m.start(), m.end()):
            continue
        if _is_plausible_formula(m.group(0)):
            emit(TokenKind.CHEM_FORMULA, m.start(), m.end())

    # 6. 剩余中英文化学俗名与试剂词元（在未占用空隙内扫描，避免部分重叠吞字）
    occupied_sorted = sorted(occupied)
    gaps: list[tuple[int, int]] = []
    cursor = 0
    for occ_start, occ_end in occupied_sorted:
        if cursor < occ_start:
            gaps.append((cursor, occ_start))
        cursor = max(cursor, occ_end)
    if cursor < len(norm_text):
        gaps.append((cursor, len(norm_text)))

    for gap_start, gap_end in gaps:
        segment = norm_text[gap_start:gap_end]
        for m in GENERAL_TERM_PATTERN.finditer(segment):
            abs_start = gap_start + m.start()
            abs_end = gap_start + m.end()
            if not _overlaps(occupied, abs_start, abs_end):
                emit(TokenKind.REAGENT_TERM, abs_start, abs_end)

    spans.sort(key=lambda item: (item.raw_start, item.raw_end))
    offset_verified = all(
        0 <= s.raw_start <= s.raw_end <= len(raw_query) and raw_query[s.raw_start:s.raw_end] == s.raw_text
        for s in spans
    )
    reagent_terms = tuple(
        s.normalized_text
        for s in spans
        if s.kind in {TokenKind.GREEK_CHEM_TERM, TokenKind.CHEM_FORMULA, TokenKind.REAGENT_TERM, TokenKind.CAS_NUMBER}
    )

    return ParsedQueryResult(
        raw_query=raw_query,
        normalized_query=norm_text,
        spans=tuple(spans),
        cas_validations=tuple(cas_validations),
        reagent_terms=reagent_terms,
        offset_verified=offset_verified,
        normalization_flags={
            "had_fullwidth": projection.had_fullwidth,
            "had_sub_super": projection.had_sub_super,
            "had_combining_marks": projection.had_combining_marks,
        },
    )
