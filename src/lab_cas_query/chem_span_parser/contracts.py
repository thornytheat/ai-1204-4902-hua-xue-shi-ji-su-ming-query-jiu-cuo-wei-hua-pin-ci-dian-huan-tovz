"""M1 化学检索词字符偏移分词与 CAS 格式识别数据结构契约。"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class TokenKind(str, Enum):
    """化学检索词中识别出的标准词元类型。"""

    CAS_NUMBER = "CAS_NUMBER"
    CHEM_FORMULA = "CHEM_FORMULA"
    GREEK_CHEM_TERM = "GREEK_CHEM_TERM"
    PURITY_PERCENT = "PURITY_PERCENT"
    CONCENTRATION = "CONCENTRATION"
    VOLUME_MASS = "VOLUME_MASS"
    GRADE_MARKER = "GRADE_MARKER"
    REAGENT_TERM = "REAGENT_TERM"
    UNKNOWN_FRAGMENT = "UNKNOWN_FRAGMENT"


@dataclass(frozen=True)
class CasValidationResult:
    """CAS 登记号格式与校验位验证结果。"""

    raw_value: str
    canonical_cas: str
    is_valid_format: bool
    is_valid_checksum: bool
    expected_check_digit: int | None
    actual_check_digit: int | None
    diagnostic: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw_value": self.raw_value,
            "canonical_cas": self.canonical_cas,
            "is_valid_format": self.is_valid_format,
            "is_valid_checksum": self.is_valid_checksum,
            "expected_check_digit": self.expected_check_digit,
            "actual_check_digit": self.actual_check_digit,
            "diagnostic": self.diagnostic,
        }


@dataclass(frozen=True)
class NormalizedProjection:
    """规范化字符串与原始字符串字符级 [start, end) 精确投影表。"""

    raw_text: str
    normalized_text: str
    char_spans: tuple[tuple[int, int], ...]
    had_fullwidth: bool
    had_sub_super: bool
    had_combining_marks: bool

    def raw_slice_for(self, norm_start: int, norm_end: int) -> tuple[int, int]:
        """将规范化文本区间 [norm_start, norm_end) 精确投影回原始文本区间。"""
        if not self.char_spans or norm_start >= norm_end:
            return (0, 0)
        clamped_start = max(0, min(norm_start, len(self.char_spans) - 1))
        clamped_end = max(clamped_start + 1, min(norm_end, len(self.char_spans)))
        raw_start = self.char_spans[clamped_start][0]
        raw_end = self.char_spans[clamped_end - 1][1]
        return (raw_start, raw_end)


@dataclass(frozen=True)
class ChemSpan:
    """带原文精确字符区间、规范化文本与类型的化学实体片段。"""

    kind: TokenKind
    normalized_text: str
    raw_text: str
    raw_start: int
    raw_end: int
    norm_start: int
    norm_end: int
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind.value,
            "normalized_text": self.normalized_text,
            "raw_text": self.raw_text,
            "raw_start": self.raw_start,
            "raw_end": self.raw_end,
            "norm_start": self.norm_start,
            "norm_end": self.norm_end,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class ParsedQueryResult:
    """单条试剂查询的完整分词与字符偏移解析结果。"""

    raw_query: str
    normalized_query: str
    spans: tuple[ChemSpan, ...]
    cas_validations: tuple[CasValidationResult, ...]
    reagent_terms: tuple[str, ...]
    offset_verified: bool
    normalization_flags: dict[str, bool]

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw_query": self.raw_query,
            "normalized_query": self.normalized_query,
            "spans": [span.to_dict() for span in self.spans],
            "cas_validations": [item.to_dict() for item in self.cas_validations],
            "reagent_terms": list(self.reagent_terms),
            "offset_verified": self.offset_verified,
            "normalization_flags": dict(self.normalization_flags),
        }
