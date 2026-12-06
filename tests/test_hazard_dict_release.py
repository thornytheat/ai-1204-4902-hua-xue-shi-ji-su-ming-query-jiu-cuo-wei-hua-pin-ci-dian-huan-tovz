"""M3 危化品管控词典换版发布、时间窗冲突检测与回切单元测试（含  回归）。"""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

from lab_cas_query.core.reagent_vault_db import ReagentVaultDB
from lab_cas_query.hazard_dict_release import HazardDictReleaseService


SAMPLE_DIR = Path(__file__).resolve().parents[1] / "sample_data"


class TestHazardDictRelease(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "vault.sqlite3"
        self.db = ReagentVaultDB(self.db_path)
        self.service = HazardDictReleaseService(self.db)

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def test_overlapping_effective_window_rejected_with_conflict_details(self) -> None:
        """与既有版本生效时间窗重叠的词典发布必须被拦截，并输出重叠区间明细。"""
        v1 = self.service.publish_from_json_file(SAMPLE_DIR / "hazard_dict_v1.json", activate=True)
        self.assertTrue(v1.accepted)

        overlap = self.service.publish_from_json_file(
            SAMPLE_DIR / "hazard_dict_overlap_conflict.json",
            activate=False,
        )
        self.assertFalse(overlap.accepted)
        self.assertEqual(overlap.status, "REJECTED_WINDOW_CONFLICT")
        self.assertEqual(len(overlap.conflicts), 1)
        conflict = overlap.conflicts[0]
        self.assertEqual(conflict.existing_version, "v2025.1")
        self.assertEqual(conflict.overlap_start, "2026-03-01T00:00:00Z")
        self.assertEqual(conflict.overlap_end, "2026-06-01T00:00:00Z")

    def test_adjacent_half_open_windows_allowed_without_conflict(self) -> None:
        """半开区间 [start, end) 端点相接（v1.until == v2.from）属于合法换版衔接。"""
        v1 = self.service.publish_from_json_file(SAMPLE_DIR / "hazard_dict_v1.json", activate=True)
        v2 = self.service.publish_from_json_file(SAMPLE_DIR / "hazard_dict_v2.json", activate=False)
        self.assertTrue(v1.accepted)
        self.assertTrue(v2.accepted)
        self.assertEqual(len(v2.conflicts), 0)

        # 验证边界时刻 2026-06-01T00:00:00Z 归属 v2026.2，而非 v2025.1
        at_v1 = self.service.resolve_release_for_timestamp("2026-05-31T23:59:59Z")
        at_boundary = self.service.resolve_release_for_timestamp("2026-06-01T00:00:00Z")
        self.assertIsNotNone(at_v1)
        self.assertIsNotNone(at_boundary)
        self.assertEqual(at_v1.version, "v2025.1")
        self.assertEqual(at_boundary.version, "v2026.2")

    def test_reversed_window_raises_value_error(self) -> None:
        payload = json.loads((SAMPLE_DIR / "hazard_dict_v1.json").read_text(encoding="utf-8"))
        payload["version"] = "v-bad-window"
        payload["effective_from"] = "2026-08-01T00:00:00Z"
        payload["effective_until"] = "2026-08-01T00:00:00Z"
        with self.assertRaises(ValueError):
            self.service.publish_release(payload)

    def test_activate_and_rollback_persist_in_sqlite_wal(self) -> None:
        self.assertEqual(self.db.journal_mode(), "wal")
        self.service.publish_from_json_file(SAMPLE_DIR / "hazard_dict_v1.json", activate=True)
        self.service.publish_from_json_file(SAMPLE_DIR / "hazard_dict_v2.json", activate=True)

        active_v2 = self.service.get_active_release()
        self.assertEqual(active_v2.version, "v2026.2")

        receipt = self.service.rollback_version(reason="regression_check")
        self.assertEqual(receipt.active_version, "v2025.1")
        self.assertEqual(receipt.previous_version, "v2026.2")

        # 重新打开 SQLite WAL 连接核验持久化不丢失
        reopened_db = ReagentVaultDB(self.db_path)
        try:
            reopened_svc = HazardDictReleaseService(reopened_db)
            self.assertEqual(reopened_svc.get_active_release().version, "v2025.1")
        finally:
            reopened_db.close()

    def test_lexicon_digest_invariant_to_compound_and_alias_order(self) -> None:
        payload_a = json.loads((SAMPLE_DIR / "hazard_dict_v1.json").read_text(encoding="utf-8"))
        payload_b = copy.deepcopy(payload_a)
        payload_b["compounds"].reverse()
        for item in payload_b["compounds"]:
            item["aliases"].reverse()

        res_a = self.service.publish_release(payload_a, activate=True)
        db2 = ReagentVaultDB(":memory:")
        try:
            svc2 = HazardDictReleaseService(db2)
            res_b = svc2.publish_release(payload_b, activate=True)
            self.assertEqual(res_a.digest, res_b.digest)
        finally:
            db2.close()

    def test_inspect_window_conflicts_does_not_mutate_store(self) -> None:
        self.service.publish_from_json_file(SAMPLE_DIR / "hazard_dict_v1.json", activate=True)
        overlap_payload = json.loads((SAMPLE_DIR / "hazard_dict_overlap_conflict.json").read_text(encoding="utf-8"))
        conflicts = self.service.inspect_window_conflicts(overlap_payload)
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(len(self.service.list_releases()), 1)


if __name__ == "__main__":
    unittest.main()
