"""M7 跨模块改写审计台账、哈希链核验与原子 JSON 导出单元测试。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from lab_cas_query.cas_synonym_cluster import CasSynonymClusterService
from lab_cas_query.chem_span_parser import ChemSpanParserService
from lab_cas_query.chemical_rewrite_ledger import ChemicalRewriteLedgerService
from lab_cas_query.core.reagent_vault_db import ReagentVaultDB, canonical_sha256
from lab_cas_query.formula_query_builder import FormulaQueryBuilderService
from lab_cas_query.hazard_dict_release import HazardDictReleaseService
from lab_cas_query.purity_slot_binder import PuritySlotBinderService
from lab_cas_query.restricted_term_blocker import RestrictedTermBlockerService


SAMPLE_DIR = Path(__file__).resolve().parents[1] / "sample_data"


class TestChemicalRewriteLedger(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "ledger_test.sqlite3"
        self.db = ReagentVaultDB(self.db_path)
        self.releases = HazardDictReleaseService(self.db)
        self.releases.publish_from_json_file(SAMPLE_DIR / "hazard_dict_v1.json", activate=True)
        self.v1 = self.releases.get_active_release()
        self.releases.publish_from_json_file(SAMPLE_DIR / "hazard_dict_v2.json", activate=True)
        self.v2 = self.releases.get_active_release()

        self.parser = ChemSpanParserService()
        self.clusters = CasSynonymClusterService()
        self.purity = PuritySlotBinderService()
        self.blocker = RestrictedTermBlockerService()
        self.builder = FormulaQueryBuilderService()
        self.ledger = ChemicalRewriteLedgerService(self.db)

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def _run_and_record(self, query_id: str, raw: str, release, logits=None):
        parsed = self.parser.parse_query(raw)
        res = self.clusters.resolve_parsed_query(parsed, release)
        pur = self.purity.bind_slots(parsed, candidate_logits=logits or [3.2, 0.3, -1.0])
        dec = self.blocker.evaluate_query(res, release, pur, candidate_logits=logits or [3.2, 0.3, -1.0])
        rew = self.builder.build_rewrite(parsed, res, pur, dec, release)
        return self.ledger.record_execution(query_id, "qa-chemist", rew, dec, release)

    def test_allowed_query_writes_ledger_without_block_ticket(self) -> None:
        entry, ticket = self._run_and_record("Q-L-01", "无水乙醇 AR 99.5% 500mL", self.v2)
        self.assertFalse(entry.is_blocked)
        self.assertIsNone(ticket)
        self.assertEqual(len(self.ledger.list_entries()), 1)
        self.assertEqual(len(self.ledger.list_block_tickets()), 0)

    def test_blocked_precursor_query_issues_signed_block_ticket(self) -> None:
        entry, ticket = self._run_and_record("Q-L-02", "山奈 KCN 优级纯 50g", self.v2)
        self.assertTrue(entry.is_blocked)
        self.assertIsNotNone(ticket)
        self.assertEqual(ticket.canonical_cas, "151-50-8")
        self.assertEqual(ticket.verdict_action, "BLOCK_BAN")
        self.assertEqual(ticket.lexicon_version, "v2026.2")
        self.assertEqual(ticket.lexicon_digest, self.v2.digest)

    def test_sha256_integrity_chain_passes_on_multi_entry_ledger(self) -> None:
        self._run_and_record("Q-L-03", "无水乙醇 AR 99.5%", self.v1)
        self._run_and_record("Q-L-04", "灰锰氧 7722-64-7 100g", self.v1)
        self._run_and_record("Q-L-05", "α-溴代苯丙酮 98% 25g", self.v2)

        verification = self.ledger.verify_integrity_chain()
        self.assertTrue(verification.valid)
        self.assertEqual(verification.checked_entries, 3)
        self.assertEqual(verification.broken_entry_ids, ())

    def test_tampering_with_persisted_row_breaks_integrity_chain(self) -> None:
        e1, _ = self._run_and_record("Q-L-06", "乙腈 HPLC 4L", self.v2)
        self._run_and_record("Q-L-07", "高锰酸钾 100g", self.v2)

        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE rewrite_audit_ledger SET verdict_action = 'ALLOW_TAMPERED' WHERE entry_id = ?",
                (e1.entry_id,),
            )

        verification = self.ledger.verify_integrity_chain()
        self.assertFalse(verification.valid)
        self.assertIn(e1.entry_id, verification.broken_entry_ids)

    def test_version_scoped_filtering_and_summary_counts(self) -> None:
        self._run_and_record("Q-L-08", "α-溴代苯丙酮 98% 25g", self.v1)
        self._run_and_record("Q-L-09", "α-溴代苯丙酮 98% 25g", self.v2)
        self._run_and_record("Q-L-10", "咔唑酮醚999X 未知化合物", self.v2, logits=[0.3, 0.25, 0.2])

        v1_entries = self.ledger.list_entries(lexicon_version="v2025.1")
        v2_entries = self.ledger.list_entries(lexicon_version="v2026.2")
        self.assertEqual(len(v1_entries), 1)
        self.assertEqual(len(v2_entries), 2)

        summary = self.ledger.get_summary()
        self.assertEqual(summary.total_entries, 3)
        self.assertEqual(summary.blocked_entries, 2)
        self.assertEqual(summary.ood_entries, 1)
        self.assertEqual(summary.ticket_count, 2)
        self.assertTrue(summary.chain_valid)

    def test_atomic_json_audit_export_matches_sha256_manifest(self) -> None:
        self._run_and_record("Q-L-11", "乙酸酐 500mL", self.v2)
        export_file = Path(self.tmp.name) / "exports" / "audit_bundle.json"
        manifest = self.ledger.export_audit_json(export_file, lexicon_version="v2026.2")

        self.assertTrue(export_file.is_file())
        self.assertEqual(manifest.entry_count, 1)
        self.assertEqual(manifest.ticket_count, 1)
        loaded = json.loads(export_file.read_text(encoding="utf-8"))
        self.assertEqual(canonical_sha256(loaded), manifest.bundle_sha256)
        self.assertEqual(len(loaded["block_tickets"]), 1)


if __name__ == "__main__":
    unittest.main()
