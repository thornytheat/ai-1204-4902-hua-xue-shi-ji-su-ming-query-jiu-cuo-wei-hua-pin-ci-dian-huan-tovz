"""危化词典撤销回执、历史拦截单放行/挂起裁定与回退安全守卫单元测试。"""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

from lab_cas_query.api import LabCasQueryApplication
from lab_cas_query.cas_synonym_cluster import CasSynonymClusterService
from lab_cas_query.chem_span_parser import ChemSpanParserService
from lab_cas_query.chemical_rewrite_ledger import (
    ChemicalRewriteLedgerService,
    adjudicate_ticket,
)
from lab_cas_query.core.reagent_vault_db import ReagentVaultDB, load_policy_config
from lab_cas_query.formula_query_builder import FormulaQueryBuilderService
from lab_cas_query.hazard_dict_release import HazardDictReleaseService
from lab_cas_query.purity_slot_binder import PuritySlotBinderService
from lab_cas_query.restricted_term_blocker import RestrictedTermBlockerService


SAMPLE_DIR = Path(__file__).resolve().parents[1] / "sample_data"
BAD_VERSION = "v2027.9-bad"


def build_mislisted_payload() -> dict:
    """构造误把合规试剂乙醇列入禁搜的错版词典负载。"""
    payload = json.loads((SAMPLE_DIR / "hazard_dict_v2.json").read_text(encoding="utf-8"))
    payload["version"] = BAD_VERSION
    payload["effective_from"] = "2027-06-01T00:00:00Z"
    payload["effective_until"] = "2028-06-01T00:00:00Z"
    payload["notes"] = "错版：误将合规试剂乙醇列入 BLOCK_BAN 禁搜"
    for compound in payload["compounds"]:
        if compound["cas"] == "64-17-5":
            compound["control_rules"] = [
                {
                    "rule_id": "R-ERR-BAN-ETHANOL",
                    "action": "BLOCK_BAN",
                    "priority": 100,
                    "category": "MISLISTED",
                    "reason": "误列：合规溶剂被错标为禁搜",
                }
            ]
    return payload


class TestLexiconRevocation(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "revoke_test.sqlite3"
        self.db = ReagentVaultDB(self.db_path)
        self.releases = HazardDictReleaseService(self.db)
        self.releases.publish_from_json_file(SAMPLE_DIR / "hazard_dict_v1.json", activate=True)
        self.releases.publish_from_json_file(SAMPLE_DIR / "hazard_dict_v2.json", activate=True)

        self.parser = ChemSpanParserService()
        self.clusters = CasSynonymClusterService()
        self.purity = PuritySlotBinderService()
        self.blocker = RestrictedTermBlockerService()
        self.builder = FormulaQueryBuilderService()
        self.ledger = ChemicalRewriteLedgerService(self.db)

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def _run_and_record(self, query_id: str, raw: str, logits=None):
        release = self.releases.get_active_release()
        parsed = self.parser.parse_query(raw)
        res = self.clusters.resolve_parsed_query(parsed, release)
        pur = self.purity.bind_slots(parsed, candidate_logits=logits or [3.2, 0.3, -1.0])
        dec = self.blocker.evaluate_query(res, release, pur, candidate_logits=logits or [3.2, 0.3, -1.0])
        rew = self.builder.build_rewrite(parsed, res, pur, dec, release)
        return self.ledger.record_execution(query_id, "qa-chemist", rew, dec, release)

    def _publish_bad_and_block(self):
        """发布错版并使其拦下三张拦截单：合规乙醇两张 + 剧毒氰化钾一张。"""
        outcome = self.releases.publish_release(build_mislisted_payload(), activate=True)
        self.assertTrue(outcome.accepted)
        _, t_ethanol_ok = self._run_and_record("Q-R-01", "无水乙醇 AR 99.5% 500mL")
        _, t_kcn = self._run_and_record("Q-R-02", "山奈 KCN 优级纯 50g")
        _, t_ethanol_unverified = self._run_and_record("Q-R-03", "酒精 500mL")
        self.assertIsNotNone(t_ethanol_ok)
        self.assertIsNotNone(t_kcn)
        self.assertIsNotNone(t_ethanol_unverified)
        # 复核状态：一张确认合规、一张规格未核清、一张剧毒维持待复核
        self.ledger.review_block_ticket(
            t_ethanol_ok.ticket_id, "CONFIRMED_COMPLIANT", reviewer="qa-1", review_note="乙醇为常规合规溶剂"
        )
        self.ledger.review_block_ticket(
            t_ethanol_unverified.ticket_id, "SPEC_UNVERIFIED", reviewer="qa-1", review_note="批次规格未核清"
        )
        return t_ethanol_ok, t_kcn, t_ethanol_unverified

    def test_revoke_receipt_adjudicates_each_ticket_by_basis_and_review(self) -> None:
        """撤销错版时回执逐单标清去向：合规且依据不可核实的放行，其余挂起。"""
        t_ok, t_kcn, t_unverified = self._publish_bad_and_block()

        receipt = self.ledger.revoke_lexicon(
            version=BAD_VERSION,
            revocation_id="REV-2026-001",
            reason="误列合规试剂乙醇",
            operator="safety-officer",
        )
        self.assertEqual(receipt.status, "REVOKED")
        self.assertEqual(receipt.active_version_after, "v2026.2")
        self.assertFalse(receipt.idempotent_replay)
        self.assertEqual(receipt.released_count, 1)
        self.assertEqual(receipt.held_count, 2)

        by_ticket = {d.ticket_id: d for d in receipt.dispositions}
        # 确认合规 + 现行词典无禁搜依据 -> 放行恢复领料
        self.assertEqual(by_ticket[t_ok.ticket_id].disposition, "RELEASED")
        self.assertIn("确认合规", by_ticket[t_ok.ticket_id].basis)
        # 剧毒 KCN 在现行 v2026.2 仍可核实禁搜依据 -> 维持挂起
        self.assertEqual(by_ticket[t_kcn.ticket_id].disposition, "HELD")
        self.assertIn("仍可核实", by_ticket[t_kcn.ticket_id].basis)
        # 规格未核清批次 -> 挂起待复核，不随整批放行
        self.assertEqual(by_ticket[t_unverified.ticket_id].disposition, "HELD")
        self.assertIn("规格未核清", by_ticket[t_unverified.ticket_id].basis)

        # 错版已撤销且当前生效版回切到 v2026.2
        self.assertEqual(self.releases.get_active_release().version, "v2026.2")
        self.assertEqual(self.releases.get_release(BAD_VERSION).status, "REVOKED")

        # 拦截单查询可直接看到复核状态与最终去向
        tickets = {t.ticket_id: t for t in self.ledger.list_block_tickets()}
        self.assertEqual(tickets[t_ok.ticket_id].disposition, "RELEASED")
        self.assertEqual(tickets[t_ok.ticket_id].disposition_revocation_id, "REV-2026-001")
        self.assertEqual(tickets[t_kcn.ticket_id].disposition, "HELD")
        self.assertEqual(tickets[t_unverified.ticket_id].review_status, "SPEC_UNVERIFIED")

        # 撤销不触碰改写审计哈希链
        self.assertTrue(self.ledger.verify_integrity_chain().valid)

    def test_same_revocation_id_retry_is_idempotent(self) -> None:
        """同一撤销单号重试不重复写入变更流水与裁定记录。"""
        self._publish_bad_and_block()
        first = self.ledger.revoke_lexicon(BAD_VERSION, "REV-2026-002", "误列", "op-a")
        second = self.ledger.revoke_lexicon(BAD_VERSION, "REV-2026-002", "误列", "op-a")

        self.assertFalse(first.idempotent_replay)
        self.assertTrue(second.idempotent_replay)
        self.assertEqual(first.to_dict()["dispositions"], second.to_dict()["dispositions"])

        self.assertEqual(len(self.ledger.list_revocations()), 1)
        with self.db.connection() as conn:
            rev_rows = conn.execute("SELECT COUNT(*) AS c FROM lexicon_revocations").fetchone()
            disp_rows = conn.execute("SELECT COUNT(*) AS c FROM block_ticket_dispositions").fetchone()
        self.assertEqual(rev_rows["c"], 1)
        self.assertEqual(disp_rows["c"], 3)

        # 同一撤销单号不得复用于其他版本
        with self.assertRaises(ValueError):
            self.ledger.revoke_lexicon("v2025.1", "REV-2026-002", "误列", "op-a")
        # 已撤销版本不得再次撤销
        with self.assertRaises(ValueError):
            self.ledger.revoke_lexicon(BAD_VERSION, "REV-2026-003", "重复撤销", "op-a")

    def test_consecutive_rollbacks_never_return_to_revoked_version(self) -> None:
        """连续两次回退不切回已知错版，第二次回退失败且保留当前版。"""
        # 回退一次：v2026.2 -> v2025.1，此时上一版指针指向 v2026.2
        first = self.releases.rollback_version(reason="first_rollback")
        self.assertEqual(first.active_version, "v2025.1")

        # 撤销 v2026.2（非生效版），回切指针被清空，生效版保持 v2025.1
        receipt = self.ledger.revoke_lexicon("v2026.2", "REV-2026-010", "错版下架", "op-b")
        self.assertEqual(receipt.active_version_after, "v2025.1")
        self.assertEqual(self.releases.get_active_release().version, "v2025.1")

        # 第二次回退不得切回已撤销的 v2026.2
        with self.assertRaises(ValueError):
            self.releases.rollback_version(reason="second_rollback")
        self.assertEqual(self.releases.get_active_release().version, "v2025.1")

    def test_revoked_version_cannot_be_reactivated_or_republished(self) -> None:
        """已撤销词典不再被后续切版或重新发布启用。"""
        self._publish_bad_and_block()
        self.ledger.revoke_lexicon(BAD_VERSION, "REV-2026-020", "误列", "op-c")

        with self.assertRaises(ValueError):
            self.releases.activate_version(BAD_VERSION, reason="attempt_revive")
        self.assertEqual(self.releases.get_active_release().version, "v2026.2")

        republish = self.releases.publish_release(build_mislisted_payload(), activate=True)
        self.assertFalse(republish.accepted)
        self.assertEqual(republish.status, "REJECTED_VERSION_REVOKED")
        self.assertEqual(self.releases.get_release(BAD_VERSION).status, "REVOKED")
        self.assertEqual(self.releases.get_active_release().version, "v2026.2")

    def test_failed_switch_keeps_previous_version(self) -> None:
        """切版失败（目标缺失/已撤销/无替代）时保留上一版。"""
        self._publish_bad_and_block()
        self.assertEqual(self.releases.get_active_release().version, BAD_VERSION)

        # 目标版本缺失
        with self.assertRaises(KeyError):
            self.releases.activate_version("v-nonexistent")
        self.assertEqual(self.releases.get_active_release().version, BAD_VERSION)

        # 撤销当前生效版但无任何可替代版本 -> 整体失败，保留原生效版
        self.releases.publish_release(
            {**build_mislisted_payload(), "version": "v2028.1-spare",
             "effective_from": "2028-06-01T00:00:00Z", "effective_until": "2029-06-01T00:00:00Z"},
            activate=False,
        )
        self.ledger.revoke_lexicon("v2028.1-spare", "REV-2026-021", "备用版下架", "op-c")
        with self.assertRaises(ValueError):
            self.releases.activate_version("v2028.1-spare")
        self.assertEqual(self.releases.get_active_release().version, BAD_VERSION)

        # 指定已撤销版本为替代版本 -> 撤销失败，错版仍保持生效
        with self.assertRaises(ValueError):
            self.ledger.revoke_lexicon(
                BAD_VERSION, "REV-2026-022", "误列", "op-c", replacement_version="v2028.1-spare"
            )
        self.assertEqual(self.releases.get_active_release().version, BAD_VERSION)
        self.assertNotEqual(self.releases.get_release(BAD_VERSION).status, "REVOKED")

    def test_revoke_active_without_any_replacement_fails_and_keeps_active(self) -> None:
        """唯一生效版被撤销且无替代版本时撤销失败并保留原版。"""
        db2 = ReagentVaultDB(":memory:")
        try:
            svc = HazardDictReleaseService(db2)
            svc.publish_release(build_mislisted_payload(), activate=True)
            ledger2 = ChemicalRewriteLedgerService(db2)
            with self.assertRaises(ValueError):
                ledger2.revoke_lexicon(BAD_VERSION, "REV-SOLO-1", "误列", "op-d")
            self.assertEqual(svc.get_active_release().version, BAD_VERSION)
            self.assertEqual(svc.get_release(BAD_VERSION).status, "ACTIVE")
            self.assertEqual(ledger2.list_revocations(), [])
        finally:
            db2.close()

    def test_review_registration_validation(self) -> None:
        """复核状态登记校验：非法状态与不存在单号均拒绝。"""
        _, t_kcn, _ = self._publish_bad_and_block()
        with self.assertRaises(ValueError):
            self.ledger.review_block_ticket(t_kcn.ticket_id, "NOT_A_STATUS", reviewer="qa")
        with self.assertRaises(KeyError):
            self.ledger.review_block_ticket("BLK-MISSING", "CONFIRMED_COMPLIANT", reviewer="qa")

    def test_adjudicate_ticket_pure_function_edges(self) -> None:
        """裁定纯函数边界：OOD 占位 CAS 与无生效词典时按复核状态裁定。"""
        v2 = self.releases.get_release("v2026.2")
        # OOD 拦截单在现行词典无 CAS 条目，依据不可核实
        disp, _ = adjudicate_ticket("UNRESOLVED-OOD", "CONFIRMED_COMPLIANT", v2)
        self.assertEqual(disp, "RELEASED")
        disp, _ = adjudicate_ticket("UNRESOLVED-OOD", "PENDING_REVIEW", v2)
        self.assertEqual(disp, "HELD")
        # 无生效词典时一切依据不可核实，仅确认合规者放行
        disp, _ = adjudicate_ticket("151-50-8", "CONFIRMED_COMPLIANT", None)
        self.assertEqual(disp, "RELEASED")
        disp, _ = adjudicate_ticket("151-50-8", "CONFIRMED_VIOLATION", None)
        self.assertEqual(disp, "HELD")
        # 现行词典仍可核实的禁搜依据优先于复核状态
        disp, basis = adjudicate_ticket("151-50-8", "CONFIRMED_COMPLIANT", v2)
        self.assertEqual(disp, "HELD")
        self.assertIn("R-TOX-BAN", basis)


class TestLexiconRevocationApi(unittest.TestCase):
    """HTTP 分发层：撤销、复核登记与变更流水查询。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = ReagentVaultDB(Path(self.tmp.name) / "api_revoke.sqlite3")
        self.app = LabCasQueryApplication(db=self.db, policy=load_policy_config(), bootstrap_sample_lexicon=False)
        self.app.releases.publish_from_json_file(SAMPLE_DIR / "hazard_dict_v1.json", activate=True)
        self.app.releases.publish_from_json_file(SAMPLE_DIR / "hazard_dict_v2.json", activate=True)
        outcome = self.app.releases.publish_release(build_mislisted_payload(), activate=True)
        assert outcome.accepted

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def test_revoke_review_and_revocations_flow_over_dispatch(self) -> None:
        code, blocked = self.app.dispatch(
            "POST", "/api/query/rewrite",
            {"query": "无水乙醇 AR 99.5% 500mL", "requester": "api-lab", "query_id": "Q-API-1"},
        )
        self.assertEqual(code, 200)
        self.assertTrue(blocked["decision"]["is_blocked"])
        ticket_id = blocked["block_ticket"]["ticket_id"]

        code, reviewed = self.app.dispatch(
            "POST", "/api/audit/tickets/review",
            {"ticket_id": ticket_id, "review_status": "confirmed_compliant", "reviewer": "qa-api"},
        )
        self.assertEqual(code, 200)
        self.assertEqual(reviewed["review_status"], "CONFIRMED_COMPLIANT")

        code, receipt = self.app.dispatch(
            "POST", "/api/lexicon/revoke",
            {"version": BAD_VERSION, "revocation_id": "REV-API-1", "reason": "误列乙醇", "operator": "op-api"},
        )
        self.assertEqual(code, 200)
        self.assertEqual(receipt["released_count"], 1)
        self.assertEqual(receipt["active_version_after"], "v2026.2")
        self.assertFalse(receipt["idempotent_replay"])

        # 同号重试：幂等返回且不重复入账
        code, replay = self.app.dispatch(
            "POST", "/api/lexicon/revoke",
            {"version": BAD_VERSION, "revocation_id": "REV-API-1", "reason": "误列乙醇", "operator": "op-api"},
        )
        self.assertEqual(code, 200)
        self.assertTrue(replay["idempotent_replay"])

        code, stream = self.app.dispatch("GET", "/api/lexicon/revocations")
        self.assertEqual(code, 200)
        self.assertEqual(stream["count"], 1)
        self.assertEqual(stream["revocations"][0]["revocation_id"], "REV-API-1")

        # 已撤销版本禁止切回
        code, _ = self.app.dispatch("POST", "/api/lexicon/activate", {"version": BAD_VERSION})
        self.assertEqual(code, 400)
        code, active = self.app.dispatch("GET", "/api/lexicon/active")
        self.assertEqual(active["version"], "v2026.2")

        # 撤销后乙醇查询恢复放行
        code, allowed = self.app.dispatch(
            "POST", "/api/query/rewrite",
            {"query": "无水乙醇 AR 99.5% 500mL", "requester": "api-lab", "query_id": "Q-API-2"},
        )
        self.assertEqual(code, 200)
        self.assertFalse(allowed["decision"]["is_blocked"])

    def test_revoke_unknown_version_returns_404(self) -> None:
        code, body = self.app.dispatch(
            "POST", "/api/lexicon/revoke",
            {"version": "v-nope", "revocation_id": "REV-API-404"},
        )
        self.assertEqual(code, 404)
        self.assertEqual(body["error"], "RESOURCE_NOT_FOUND")


if __name__ == "__main__":
    unittest.main()
