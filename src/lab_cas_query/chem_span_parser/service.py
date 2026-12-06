"""M1 化学检索词解析公开门面服务。"""

from __future__ import annotations

from typing import Sequence

from .contracts import CasValidationResult, ChemSpan, ParsedQueryResult, TokenKind
from .span_tokenizer import normalize_with_provenance, tokenize_chemical_query, validate_cas_checksum


class ChemSpanParserService:
    """面向检索链路的化学式、CAS 号与字符级偏移分词服务。"""

    def parse_query(self, raw_query: str) -> ParsedQueryResult:
        """解析单条化学检索查询并返回原文字符精确对齐的词元结果。"""
        if not isinstance(raw_query, str):
            raise TypeError("raw_query must be a string")
        return tokenize_chemical_query(raw_query)

    def batch_parse(self, queries: Sequence[str]) -> list[ParsedQueryResult]:
        """批量解析多条化学检索词。"""
        return [self.parse_query(item) for item in queries]

    def validate_cas(self, cas_text: str) -> CasValidationResult:
        """校验单条 CAS 号格式与国际校验位（自动处理全角数字与连字符）。"""
        projection = normalize_with_provenance(cas_text)
        return validate_cas_checksum(projection.normalized_text)

    def extract_valid_cas_numbers(self, raw_query: str) -> list[str]:
        """从原始查询中提取所有通过校验和验证的标准 CAS 号。"""
        parsed = self.parse_query(raw_query)
        return [
            item.canonical_cas
            for item in parsed.cas_validations
            if item.is_valid_format and item.is_valid_checksum
        ]

    def extract_spans_by_kind(self, raw_query: str, kind: TokenKind) -> list[ChemSpan]:
        """按指定词元类型过滤查询片段。"""
        parsed = self.parse_query(raw_query)
        return [span for span in parsed.spans if span.kind == kind]

    def verify_exact_raw_offsets(self, raw_query: str) -> dict[str, object]:
        """对账每个词元的 [raw_start, raw_end) 切片是否逐字等于原始输入子串。"""
        parsed = self.parse_query(raw_query)
        mismatches: list[dict[str, object]] = []
        for span in parsed.spans:
            sliced = raw_query[span.raw_start:span.raw_end]
            if sliced != span.raw_text:
                mismatches.append(
                    {
                        "normalized": span.normalized_text,
                        "expected": span.raw_text,
                        "sliced": sliced,
                        "bounds": [span.raw_start, span.raw_end],
                    }
                )
        return {
            "raw_query": raw_query,
            "span_count": len(parsed.spans),
            "all_matched": len(mismatches) == 0 and parsed.offset_verified,
            "mismatches": mismatches,
            "normalization_flags": parsed.normalization_flags,
        }

    def extract_formula_tokens(self, raw_query: str) -> list[str]:
        """提取查询中的规范化化学式片段，例如将 H₂SO₄ 规范化为 H2SO4。"""
        parsed = self.parse_query(raw_query)
        return [span.normalized_text for span in parsed.spans if span.kind == TokenKind.CHEM_FORMULA]

    def summarize_query_structure(self, raw_query: str) -> dict[str, object]:
        """汇总单条查询的词元类型分布、合法 CAS 数量与规范化标记。"""
        parsed = self.parse_query(raw_query)
        kind_counts: dict[str, int] = {}
        for span in parsed.spans:
            key = span.kind.value
            kind_counts[key] = kind_counts.get(key, 0) + 1
        valid_cas = [c.canonical_cas for c in parsed.cas_validations if c.is_valid_format and c.is_valid_checksum]
        invalid_cas = [c.raw_value for c in parsed.cas_validations if not (c.is_valid_format and c.is_valid_checksum)]
        return {
            "raw_query": raw_query,
            "normalized_query": parsed.normalized_query,
            "kind_counts": kind_counts,
            "valid_cas": valid_cas,
            "invalid_cas": invalid_cas,
            "offset_verified": parsed.offset_verified,
            "normalization_flags": parsed.normalization_flags,
        }
