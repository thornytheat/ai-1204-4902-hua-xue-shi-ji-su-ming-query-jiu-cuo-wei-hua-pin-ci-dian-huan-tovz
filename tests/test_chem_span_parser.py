"""M1 化学检索词字符偏移分词与 CAS 校验单元测试（含  回归）。"""

from __future__ import annotations

import unittest

from lab_cas_query.chem_span_parser import ChemSpanParserService, TokenKind


class TestChemSpanParser(unittest.TestCase):
    def setUp(self) -> None:
        self.service = ChemSpanParserService()

    def test_fullwidth_cas_and_subscript_exact_raw_offsets(self) -> None:
        """全角 CAS、化学式下标与全角等级混排时，所有 Span 的原文切片必须逐字吻合。"""
        raw = "（６７－６４－１） H₂SO₄ 98% ＡＲ级 500mL"
        parsed = self.service.parse_query(raw)

        self.assertTrue(parsed.offset_verified)
        self.assertTrue(parsed.normalization_flags["had_fullwidth"])
        self.assertTrue(parsed.normalization_flags["had_sub_super"])

        cas_spans = [s for s in parsed.spans if s.kind == TokenKind.CAS_NUMBER]
        self.assertEqual(len(cas_spans), 1)
        self.assertEqual(cas_spans[0].normalized_text, "67-64-1")
        self.assertEqual(raw[cas_spans[0].raw_start:cas_spans[0].raw_end], "６７－６４－１")

        formula_spans = [s for s in parsed.spans if s.kind == TokenKind.CHEM_FORMULA]
        self.assertEqual(len(formula_spans), 1)
        self.assertEqual(formula_spans[0].normalized_text, "H2SO4")
        self.assertEqual(raw[formula_spans[0].raw_start:formula_spans[0].raw_end], "H₂SO₄")

        for span in parsed.spans:
            self.assertEqual(raw[span.raw_start:span.raw_end], span.raw_text)

    def test_combining_diacritic_and_greek_prefix_offsets(self) -> None:
        """组合音调字符与希腊字母前缀混排下，字符级偏移映射不得错位。"""
        raw = "N,N-dime\u0301thylformamide (68-12-2) α-溴代苯丙酮 500μmol/L"
        parsed = self.service.parse_query(raw)
        report = self.service.verify_exact_raw_offsets(raw)

        self.assertTrue(report["all_matched"])
        self.assertTrue(parsed.normalization_flags["had_combining_marks"])
        greek_spans = [s for s in parsed.spans if s.kind == TokenKind.GREEK_CHEM_TERM]
        self.assertEqual(len(greek_spans), 2)
        self.assertEqual(greek_spans[0].normalized_text, "N,N-dimethylformamide")
        self.assertEqual(raw[greek_spans[0].raw_start:greek_spans[0].raw_end], "N,N-dime\u0301thylformamide")
        self.assertEqual(greek_spans[1].normalized_text, "α-溴代苯丙酮")
        self.assertEqual(raw[greek_spans[1].raw_start:greek_spans[1].raw_end], "α-溴代苯丙酮")

    def test_cas_checksum_valid_and_invalid_detection(self) -> None:
        valid = self.service.validate_cas("７７２２－６４－７")
        self.assertTrue(valid.is_valid_format)
        self.assertTrue(valid.is_valid_checksum)
        self.assertEqual(valid.canonical_cas, "7722-64-7")

        bad_checksum = self.service.validate_cas("67-64-9")
        self.assertTrue(bad_checksum.is_valid_format)
        self.assertFalse(bad_checksum.is_valid_checksum)
        self.assertEqual(bad_checksum.expected_check_digit, 1)
        self.assertEqual(bad_checksum.actual_check_digit, 9)

    def test_cas_leading_zero_and_malformed_rejected(self) -> None:
        leading_zero = self.service.validate_cas("067-64-1")
        self.assertFalse(leading_zero.is_valid_format)
        self.assertEqual(leading_zero.diagnostic, "LEADING_ZERO_IN_CAS_PREFIX")

        malformed = self.service.validate_cas("CAS-NOT-VALID")
        self.assertFalse(malformed.is_valid_format)
        self.assertEqual(malformed.diagnostic, "INVALID_CAS_FORMAT")

    def test_extract_valid_cas_filters_bad_checksum(self) -> None:
        query = "对比 64-17-5 与误录 64-17-9 及 108-24-7"
        valid_list = self.service.extract_valid_cas_numbers(query)
        self.assertEqual(valid_list, ["64-17-5", "108-24-7"])

    def test_multi_slot_chemical_span_classification(self) -> None:
        query = "乙腈 CH₃CN HPLC级 >=99.9% 0.1mol/L 4L"
        parsed = self.service.parse_query(query)
        kinds = {span.kind for span in parsed.spans}
        self.assertIn(TokenKind.REAGENT_TERM, kinds)
        self.assertIn(TokenKind.CHEM_FORMULA, kinds)
        self.assertIn(TokenKind.GRADE_MARKER, kinds)
        self.assertIn(TokenKind.PURITY_PERCENT, kinds)
        self.assertIn(TokenKind.CONCENTRATION, kinds)
        self.assertIn(TokenKind.VOLUME_MASS, kinds)

    def test_batch_parse_rejects_non_string_input(self) -> None:
        batch = self.service.batch_parse(["无水乙醇 99.5%", "β-巯基乙醇 100mL"])
        self.assertEqual(len(batch), 2)
        with self.assertRaises(TypeError):
            self.service.parse_query(12345)  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
