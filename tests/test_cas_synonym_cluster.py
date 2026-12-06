"""M2 俗名等价类合并与标准 CAS 代表元归约单元测试（含  回归）。"""

from __future__ import annotations

import json
import random
import unittest
from pathlib import Path

from lab_cas_query.cas_synonym_cluster import AliasEdge, CasSynonymClusterService
from lab_cas_query.chem_span_parser import ChemSpanParserService
from lab_cas_query.core.reagent_vault_db import ReagentVaultDB
from lab_cas_query.hazard_dict_release import HazardDictReleaseService


SAMPLE_DIR = Path(__file__).resolve().parents[1] / "sample_data"


class TestCasSynonymCluster(unittest.TestCase):
    def setUp(self) -> None:
        self.db = ReagentVaultDB(":memory:")
        self.release_svc = HazardDictReleaseService(self.db)
        self.release_svc.publish_from_json_file(SAMPLE_DIR / "hazard_dict_v1.json", activate=True)
        self.v1_release = self.release_svc.get_active_release()
        self.parser = ChemSpanParserService()
        self.cluster_svc = CasSynonymClusterService()

    def tearDown(self) -> None:
        self.db.close()

    def test_shuffled_alias_edges_yield_identical_clusters_and_representative(self) -> None:
        """任意打乱同义边输入顺序，等价类划分与标准 CAS 代表元必须严格一致。"""
        base_edges = [
            AliasEdge("丙酮", "阿西通"),
            AliasEdge("阿西通", "propan-2-one"),
            AliasEdge("propan-2-one", "2-propanone"),
            AliasEdge("2-propanone", "67-64-1"),
            AliasEdge("DMK", "丙酮"),
            AliasEdge("Acetone", "DMK"),
            AliasEdge("高锰酸钾", "灰锰氧"),
            AliasEdge("PP粉", "高锰酸钾"),
            AliasEdge("PP粉", "7722-64-7"),
            AliasEdge("KMnO₄", "灰锰氧"),
        ]
        baseline = self.cluster_svc.merge_arbitrary_edges(base_edges, release=self.v1_release)
        rng = random.Random(202611)
        for _ in range(10):
            shuffled = list(base_edges)
            rng.shuffle(shuffled)
            result = self.cluster_svc.merge_arbitrary_edges(shuffled, release=self.v1_release)
            self.assertEqual([c.to_dict() for c in result], [c.to_dict() for c in baseline])

        cas_set = {c.canonical_cas for c in baseline}
        self.assertEqual(cas_set, {"67-64-1", "7722-64-7"})

    def test_multiple_cas_in_same_component_picks_official_valid_representative(self) -> None:
        """同一等价类混入历史错误 CAS 与官方有效 CAS 时，确定性选举官方校验通过的 CAS。"""
        edges = [
            AliasEdge("67-64-9", "阿西通"),
            AliasEdge("阿西通", "67-64-1"),
            AliasEdge("Acetone", "67-64-9"),
        ]
        forward = self.cluster_svc.merge_arbitrary_edges(edges, release=self.v1_release)
        backward = self.cluster_svc.merge_arbitrary_edges(list(reversed(edges)), release=self.v1_release)
        self.assertEqual(len(forward), 1)
        self.assertEqual(forward[0].canonical_cas, "67-64-1")
        self.assertEqual(backward[0].canonical_cas, "67-64-1")

    def test_greek_and_latin_prefix_unified_to_same_cas(self) -> None:
        parsed_greek = self.parser.parse_query("α-溴代苯丙酮 98%")
        parsed_latin = self.parser.parse_query("alpha-bromopropiophenone 98%")
        res_g = self.cluster_svc.resolve_parsed_query(parsed_greek, self.v1_release)
        res_l = self.cluster_svc.resolve_parsed_query(parsed_latin, self.v1_release)
        self.assertTrue(res_g.resolved)
        self.assertTrue(res_l.resolved)
        self.assertEqual(res_g.canonical_cas, "2114-00-3")
        self.assertEqual(res_l.canonical_cas, "2114-00-3")

    def test_fuzzy_typo_correction_resolves_to_ethanol_cas(self) -> None:
        parsed = self.parser.parse_query("无水乙纯 99.5% AR")
        res = self.cluster_svc.resolve_parsed_query(parsed, self.v1_release)
        self.assertTrue(res.resolved)
        self.assertEqual(res.canonical_cas, "64-17-5")
        self.assertEqual(res.canonical_name, "乙醇")

    def test_lexicon_v2_adds_colloquial_alias_for_chloroform(self) -> None:
        self.release_svc.publish_from_json_file(SAMPLE_DIR / "hazard_dict_v2.json", activate=True)
        v2_release = self.release_svc.get_active_release()

        parsed = self.parser.parse_query("哥罗仿 色谱纯")
        res_v1 = self.cluster_svc.resolve_parsed_query(parsed, self.v1_release)
        res_v2 = self.cluster_svc.resolve_parsed_query(parsed, v2_release)
        self.assertFalse(res_v1.resolved)
        self.assertTrue(res_v2.resolved)
        self.assertEqual(res_v2.canonical_cas, "67-66-3")
        self.assertEqual(res_v2.lexicon_version, "v2026.2")

    def test_unknown_pseudo_compound_remains_unresolved(self) -> None:
        parsed = self.parser.parse_query("咔唑酮醚999X 未知化合物")
        res = self.cluster_svc.resolve_parsed_query(parsed, self.v1_release)
        self.assertFalse(res.resolved)
        self.assertIsNone(res.canonical_cas)
        self.assertLess(res.best_similarity, 0.55)


if __name__ == "__main__":
    unittest.main()
