"""M6 束搜索纠错改写表达式构造与词典指纹缓存失效单元测试（含 、 回归）。"""

from __future__ import annotations

import unittest
from pathlib import Path

from lab_cas_query.cas_synonym_cluster import CasSynonymClusterService
from lab_cas_query.chem_span_parser import ChemSpanParserService
from lab_cas_query.core.reagent_vault_db import ReagentVaultDB
from lab_cas_query.formula_query_builder import FormulaQueryBuilderService
from lab_cas_query.hazard_dict_release import HazardDictReleaseService
from lab_cas_query.purity_slot_binder import PuritySlotBinderService
from lab_cas_query.restricted_term_blocker import RestrictedTermBlockerService


SAMPLE_DIR = Path(__file__).resolve().parents[1] / "sample_data"


class TestFormulaQueryBuilder(unittest.TestCase):
    def setUp(self) -> None:
        self.db = ReagentVaultDB(":memory:")
        self.releases = HazardDictReleaseService(self.db)
        self.releases.publish_from_json_file(SAMPLE_DIR / "hazard_dict_v1.json", activate=True)
        self.v1 = self.releases.get_active_release()
        self.releases.publish_from_json_file(SAMPLE_DIR / "hazard_dict_v2.json", activate=True)
        self.v2 = self.releases.get_active_release()

        self.parser = ChemSpanParserService()
        self.clusters = CasSynonymClusterService()
        self.purity = PuritySlotBinderService()
        self.blocker = RestrictedTermBlockerService()
        self.builder = FormulaQueryBuilderService(policy_digest="policy-hash-a")

    def tearDown(self) -> None:
        self.db.close()

    def test_beam_search_blocks_repetition_and_avoids_short_truncation(self) -> None:
        """束搜索须阻断重复子句循环，并通过长度归一化保留完整多槽位改写表达式。"""
        step_candidates = [
            [("CAS:64-17-5", 4.5), ("CAS:67-56-1", 2.0)],
            [("CAS:64-17-5", 5.0), ("FORMULA:C2H5OH", 3.2)],
            [("GRADE:AR", 3.0), ("CAS:64-17-5", 4.9)],
            [("PURITY:>=99.5%", 3.4)],
        ]
        beams = self.builder.run_beam_decode(step_candidates)
        top = beams[0]
        self.assertEqual(len(top.clauses), len(set(top.clauses)))
        self.assertEqual(top.clauses, ("CAS:64-17-5", "FORMULA:C2H5OH", "GRADE:AR", "PURITY:>=99.5%"))
        self.assertGreater(top.length_penalty, 1.0)

    def test_constrained_bio_decoder_eliminates_illegal_transitions(self) -> None:
        """即便原始发射分强烈倾向 O -> I-PURITY 或起点 I-CHEM，Viterbi 转移掩码仍输出零非法转移。"""
        tokens = ["乙醇", "测试", "99.5%"]
        adversarial_emissions = [
            {"I-CHEM": 9.0, "B-CHEM": 3.0, "O": 1.0},
            {"O": 8.0, "B-PURITY": 0.5, "I-PURITY": 1.0},
            {"I-PURITY": 9.5, "B-PURITY": 2.5, "O": 0.2},
        ]
        decoded = self.builder.decode_bio_tags(tokens, adversarial_emissions)
        self.assertEqual(decoded.illegal_transition_count, 0)
        self.assertEqual(decoded.tags[0], "B-CHEM")
        self.assertNotEqual(decoded.tags[2], "I-PURITY")
        self.assertEqual(decoded.tags[2], "B-PURITY")

    def test_lexicon_digest_change_invalidates_stale_rewrite_cache(self) -> None:
        """激活词典从 v1 切换至 v2 后，旧词典指纹缓存必须自动失效并重算新表达式。"""
        raw = "α-溴代苯丙酮 98% 25g"
        parsed = self.parser.parse_query(raw)
        purity = self.purity.bind_slots(parsed, candidate_logits=[3.2, 0.3, -1.1])

        res_v1 = self.clusters.resolve_parsed_query(parsed, self.v1)
        dec_v1 = self.blocker.evaluate_query(res_v1, self.v1, purity, candidate_logits=[3.2, 0.3, -1.1])
        first = self.builder.build_rewrite(parsed, res_v1, purity, dec_v1, self.v1)
        second = self.builder.build_rewrite(parsed, res_v1, purity, dec_v1, self.v1)
        self.assertFalse(first.cache_stats.cache_hit)
        self.assertTrue(second.cache_stats.cache_hit)
        self.assertFalse(second.is_blocked)

        # 切换到 v2 后，词典指纹变化，旧缓存自动失效且不再返回 v1 的放行/审核表达式
        res_v2 = self.clusters.resolve_parsed_query(parsed, self.v2)
        dec_v2 = self.blocker.evaluate_query(res_v2, self.v2, purity, candidate_logits=[3.2, 0.3, -1.1])
        after_switch = self.builder.build_rewrite(parsed, res_v2, purity, dec_v2, self.v2)
        self.assertFalse(after_switch.cache_stats.cache_hit)
        self.assertGreaterEqual(after_switch.cache_stats.invalidated_stale_entries, 1)
        self.assertTrue(after_switch.is_blocked)
        self.assertIn("BLOCKED:BLOCK_PRECURSOR", after_switch.normalized_expression)

    def test_policy_digest_change_misses_cache(self) -> None:
        """仅修改策略超参哈希时，必须拒绝复用旧策略缓存条目。"""
        raw = "无水乙醇 AR 99.5% 500mL"
        parsed = self.parser.parse_query(raw)
        res = self.clusters.resolve_parsed_query(parsed, self.v2)
        purity = self.purity.bind_slots(parsed, candidate_logits=[3.1, 0.2, -1.0])
        dec = self.blocker.evaluate_query(res, self.v2, purity, candidate_logits=[3.1, 0.2, -1.0])

        r1 = self.builder.build_rewrite(parsed, res, purity, dec, self.v2, policy_digest="policy-hash-1")
        r2 = self.builder.build_rewrite(parsed, res, purity, dec, self.v2, policy_digest="policy-hash-2")
        self.assertFalse(r1.cache_stats.cache_hit)
        self.assertFalse(r2.cache_stats.cache_hit)
        self.assertNotEqual(r1.cache_stats.cache_key, r2.cache_stats.cache_key)

    def test_cyclic_pipeline_dag_rejected_with_cycle_path(self) -> None:
        """多阶段依赖图出现环时，必须抛出含环路径的 ValueError。"""
        cyclic_dag = {
            "stage_a": ("stage_b",),
            "stage_b": ("stage_c",),
            "stage_c": ("stage_a",),
        }
        with self.assertRaises(ValueError) as ctx:
            self.builder.validate_stage_dag(cyclic_dag)
        self.assertIn("Cyclic stage dependency detected", str(ctx.exception))
        self.assertIn("stage_a", str(ctx.exception))

    def test_ood_query_produces_abstain_placeholder_expression(self) -> None:
        raw = "咔唑酮醚999X 未知神秘试剂"
        parsed = self.parser.parse_query(raw)
        res = self.clusters.resolve_parsed_query(parsed, self.v2)
        purity = self.purity.bind_slots(parsed, candidate_logits=[0.35, 0.31, 0.29])
        dec = self.blocker.evaluate_query(res, self.v2, purity, candidate_logits=[0.35, 0.31, 0.29])
        built = self.builder.build_rewrite(parsed, res, purity, dec, self.v2)
        self.assertTrue(built.is_ood)
        self.assertEqual(built.normalized_expression, "OOD_REJECTED:QUERY_ABSTAIN")


if __name__ == "__main__":
    unittest.main()
