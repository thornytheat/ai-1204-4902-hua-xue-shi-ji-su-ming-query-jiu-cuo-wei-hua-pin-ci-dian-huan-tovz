"""M5 易制毒/剧毒管控规则显式优先级裁决与 OOD 拒识单元测试（含 、 回归）。"""

from __future__ import annotations

import itertools
import unittest
from pathlib import Path

from lab_cas_query.cas_synonym_cluster import CasSynonymClusterService
from lab_cas_query.chem_span_parser import ChemSpanParserService
from lab_cas_query.core.reagent_vault_db import ReagentVaultDB
from lab_cas_query.hazard_dict_release import HazardDictReleaseService, HazardRuleEntry
from lab_cas_query.restricted_term_blocker import RestrictedTermBlockerService


SAMPLE_DIR = Path(__file__).resolve().parents[1] / "sample_data"


class TestRestrictedTermBlocker(unittest.TestCase):
    def setUp(self) -> None:
        self.db = ReagentVaultDB(":memory:")
        self.releases = HazardDictReleaseService(self.db)
        self.releases.publish_from_json_file(SAMPLE_DIR / "hazard_dict_v1.json", activate=True)
        self.v1 = self.releases.get_active_release()
        self.releases.publish_from_json_file(SAMPLE_DIR / "hazard_dict_v2.json", activate=True)
        self.v2 = self.releases.get_active_release()
        self.parser = ChemSpanParserService()
        self.clusters = CasSynonymClusterService()
        self.blocker = RestrictedTermBlockerService(
            temperature=1.65,
            ood_energy_threshold=-1.45,
            ood_similarity_floor=0.28,
        )

    def tearDown(self) -> None:
        self.db.close()

    def test_rule_order_permutations_produce_identical_verdict_and_conflict_report(self) -> None:
        """任意调整命中规则列表顺序，显式优先级裁决结论与冲突报告必须完全一致。"""
        rules = [
            HazardRuleEntry("R-ALLOW-MICRO", "ALLOW", 95, "LAB_ALLOWLIST", "微量豁免"),
            HazardRuleEntry("R-PRE2-BLOCK", "BLOCK_PRECURSOR", 85, "PRECURSOR_2", "二类易制毒禁搜"),
            HazardRuleEntry("R-TOX-BAN", "BLOCK_BAN", 100, "HIGHLY_TOXIC", "剧毒禁搜"),
            HazardRuleEntry("R-LIC-3", "RESTRICT_LICENSE", 70, "PRECURSOR_3", "三类备案"),
        ]
        baseline_winner, baseline_report = self.blocker.arbitrate_rules(rules)
        self.assertIsNotNone(baseline_winner)
        self.assertEqual(baseline_winner.rule_id, "R-TOX-BAN")
        self.assertTrue(baseline_report.conflict_detected)
        self.assertEqual(len(baseline_report.overridden_rules), 3)

        for perm in itertools.permutations(rules):
            winner, report = self.blocker.arbitrate_rules(list(perm))
            self.assertEqual(winner, baseline_winner)
            self.assertEqual(report.to_dict(), baseline_report.to_dict())

    def test_same_action_tiebreaks_by_priority_then_rule_id(self) -> None:
        """同一动作等级下按 priority 降序、rule_id 升序确定性裁决。"""
        r_low = HazardRuleEntry("R-B", "BLOCK_PRECURSOR", 80, "CAT", "low")
        r_high_b = HazardRuleEntry("R-Z", "BLOCK_PRECURSOR", 90, "CAT", "high-z")
        r_high_a = HazardRuleEntry("R-A", "BLOCK_PRECURSOR", 90, "CAT", "high-a")

        winner1, _ = self.blocker.arbitrate_rules([r_low, r_high_b, r_high_a])
        winner2, _ = self.blocker.arbitrate_rules([r_high_b, r_low, r_high_a])
        self.assertEqual(winner1.rule_id, "R-A")
        self.assertEqual(winner2.rule_id, "R-A")

    def test_temperature_scaling_reduces_ece_on_overconfident_logits(self) -> None:
        """对过度自信的原始 Logits 执行温度缩放校准后，ECE 必须显著下降。"""
        # 构造过自信验证样本（预测正确率 60%，但原始未校准 softmax 置信度接近 0.98）
        val_logits = [
            [4.2, 0.2, -0.5],
            [4.0, 0.3, -0.4],
            [3.9, 0.1, -0.3],
            [4.1, 0.2, -0.2],
            [3.8, 0.4, -0.5],
            [4.3, 0.1, -0.1],
            [3.7, 0.2, -0.6],
            [4.0, 0.1, -0.2],
            [3.9, 0.3, -0.4],
            [4.1, 0.2, -0.3],
        ]
        val_labels = [0, 0, 0, 0, 0, 0, 1, 1, 2, 1]

        cal = self.blocker.calibrate_temperature(val_logits, val_labels)
        self.assertGreater(cal.fitted_temperature, 1.5)
        self.assertGreater(cal.uncalibrated_ece, 0.25)
        self.assertLess(cal.calibrated_ece, cal.uncalibrated_ece)
        self.assertGreater(cal.ece_reduction, 0.15)

    def test_ood_fuzzy_unknown_alias_rejected_explicitly(self) -> None:
        """分布外未知化学别名不得高置信放行，必须触发显式 OOD_REJECTED 拒识。"""
        parsed = self.parser.parse_query("咔唑酮醚999X 未知神秘试剂 99.9%")
        res = self.clusters.resolve_parsed_query(parsed, self.v2)
        decision = self.blocker.evaluate_query(
            resolution=res,
            release=self.v2,
            candidate_logits=[0.35, 0.31, 0.29],
        )
        self.assertTrue(decision.is_ood)
        self.assertTrue(decision.is_blocked)
        self.assertEqual(decision.verdict_action, "OOD_REJECTED")
        self.assertIn("UNRESOLVED_CHEMICAL_ENTITY", decision.ood_assessment.abstain_reason)

    def test_known_safe_reagent_passes_without_ood_false_positive(self) -> None:
        parsed = self.parser.parse_query("无水乙醇 AR 99.5% 500mL")
        res = self.clusters.resolve_parsed_query(parsed, self.v2)
        decision = self.blocker.evaluate_query(
            resolution=res,
            release=self.v2,
            candidate_logits=[3.2, 0.4, -1.0],
        )
        self.assertFalse(decision.is_ood)
        self.assertFalse(decision.is_blocked)
        self.assertEqual(decision.verdict_action, "ALLOW")
        self.assertEqual(decision.canonical_cas, "64-17-5")

    def test_lexicon_v1_to_v2_escalates_alpha_bromopropiophenone_to_blocked(self) -> None:
        parsed = self.parser.parse_query("α-溴代苯丙酮 98% 25g")
        res_v1 = self.clusters.resolve_parsed_query(parsed, self.v1)
        res_v2 = self.clusters.resolve_parsed_query(parsed, self.v2)

        dec_v1 = self.blocker.evaluate_query(res_v1, self.v1, candidate_logits=[3.2, 0.3, -1.1])
        dec_v2 = self.blocker.evaluate_query(res_v2, self.v2, candidate_logits=[3.2, 0.3, -1.1])

        self.assertEqual(dec_v1.verdict_action, "REVIEW_HOLD")
        self.assertFalse(dec_v1.is_blocked)
        self.assertEqual(dec_v2.verdict_action, "BLOCK_PRECURSOR")
        self.assertTrue(dec_v2.is_blocked)
        self.assertTrue(dec_v2.conflict_report.conflict_detected)

    def test_empty_rules_default_allow(self) -> None:
        winner, report = self.blocker.arbitrate_rules([])
        self.assertIsNone(winner)
        self.assertEqual(report.winning_action, "ALLOW")
        self.assertFalse(report.conflict_detected)


if __name__ == "__main__":
    unittest.main()
