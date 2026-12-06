"""M4 纯度与规格槽位绑定及稳定 LogSumExp 置信融合单元测试（含  回归）。"""

from __future__ import annotations

import math
import unittest

from lab_cas_query.chem_span_parser import ChemSpanParserService
from lab_cas_query.purity_slot_binder import PuritySlotBinderService


class TestPuritySlotBinder(unittest.TestCase):
    def setUp(self) -> None:
        self.parser = ChemSpanParserService()
        self.binder = PuritySlotBinderService()

    def test_extreme_positive_and_negative_logits_stability(self) -> None:
        """±500 极端 Logits 下 LogSumExp 与 Softmax 不得产生 NaN/Inf 且与高精度参考误差 < 1e-6。"""
        extreme_pos = [500.0, 498.5, -500.0]
        metrics_pos = self.binder.fuse_candidate_logits(extreme_pos)
        self.assertTrue(metrics_pos.is_numerically_finite)
        self.assertAlmostEqual(sum(metrics_pos.posterior_probs), 1.0, places=9)
        self.assertGreater(metrics_pos.posterior_probs[0], metrics_pos.posterior_probs[1])
        self.assertEqual(metrics_pos.posterior_probs[2], 0.0)

        parity_pos = self.binder.verify_decimal_parity(extreme_pos)
        self.assertTrue(parity_pos["within_tolerance"])
        self.assertLess(float(parity_pos["abs_error"]), 1e-6)

        extreme_neg = [-500.0, -501.0, -510.0]
        metrics_neg = self.binder.fuse_candidate_logits(extreme_neg)
        self.assertTrue(metrics_neg.is_numerically_finite)
        self.assertAlmostEqual(sum(metrics_neg.posterior_probs), 1.0, places=9)
        parity_neg = self.binder.verify_decimal_parity(extreme_neg)
        self.assertTrue(parity_neg["within_tolerance"])

    def test_grade_synonyms_canonicalized(self) -> None:
        parsed = self.parser.parse_query("无水乙醇 分析纯 色谱纯 500mL")
        bound = self.binder.bind_slots(parsed)
        self.assertEqual(list(bound.grades), ["ANHYDROUS", "AR", "HPLC"])
        self.assertEqual(bound.packaging, "500 mL")

    def test_concentration_and_purity_extraction(self) -> None:
        parsed = self.parser.parse_query("氢氧化钠 GR 优级纯 >=99.0% 0.1mol/L 250mL")
        bound = self.binder.bind_slots(parsed, candidate_logits=[3.0, 0.5, -1.0])
        self.assertEqual(bound.purity_min_percent, 99.0)
        self.assertEqual(bound.concentration, "0.1 mol/L")
        self.assertEqual(bound.packaging, "250 mL")
        self.assertEqual(bound.grades, ("GR",))
        self.assertTrue(bound.fusion_metrics.is_numerically_finite)

    def test_multiple_purity_values_emit_warning_and_select_max(self) -> None:
        parsed = self.parser.parse_query("乙腈 98.5% 99.9% HPLC")
        bound = self.binder.bind_slots(parsed)
        self.assertEqual(bound.purity_min_percent, 99.9)
        self.assertIn("MULTIPLE_PURITY_VALUES_DETECTED_USING_MAX", bound.warnings)

    def test_attachment_evidence_probabilities_normalized(self) -> None:
        parsed = self.parser.parse_query("丙酮 67-64-1 分析纯 99.5% 500mL")
        bound = self.binder.bind_slots(parsed)
        self.assertEqual(len(bound.evidence), 3)
        prob_sum = sum(item.attachment_prob for item in bound.evidence)
        self.assertAlmostEqual(prob_sum, 1.0, places=6)

    def test_empty_logits_and_no_slots_safe_fallback(self) -> None:
        parsed = self.parser.parse_query("氯化钠")
        bound = self.binder.bind_slots(parsed)
        self.assertEqual(bound.slots, ())
        self.assertIsNone(bound.purity_min_percent)
        self.assertTrue(bound.fusion_metrics.is_numerically_finite)
        self.assertFalse(math.isnan(bound.fusion_metrics.shannon_entropy))


if __name__ == "__main__":
    unittest.main()
