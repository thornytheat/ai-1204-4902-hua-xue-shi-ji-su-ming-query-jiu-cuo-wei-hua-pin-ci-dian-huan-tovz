"""端到端跨模块状态传播、CLI 命令行与纯标准库 HTTP 服务集成测试。"""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

from lab_cas_query.api import LabCasQueryApplication, create_http_server
from lab_cas_query.cli import main as cli_main
from lab_cas_query.core.reagent_vault_db import ReagentVaultDB, load_policy_config


SAMPLE_DIR = Path(__file__).resolve().parents[1] / "sample_data"


class TestEndToEndCasQuery(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "e2e_vault.sqlite3"
        self.db = ReagentVaultDB(self.db_path)
        self.app = LabCasQueryApplication(db=self.db, policy=load_policy_config(), bootstrap_sample_lexicon=False)

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def test_cross_module_version_propagation_switch_and_rollback(self) -> None:
        """验证 M3 词典换版 -> M2 归约 -> M5 管控升级 -> M6 缓存失效 -> M7 台账落盘 -> 回切 v1 全链路。"""
        v1 = self.app.releases.publish_from_json_file(SAMPLE_DIR / "hazard_dict_v1.json", activate=True)
        self.assertTrue(v1.accepted)

        under_v1 = self.app.execute_full_rewrite(
            raw_query="α-溴代苯丙酮 98% 25g",
            requester="e2e-lab",
            query_id="E2E-1",
            candidate_logits=[3.2, 0.3, -1.1],
        )
        self.assertEqual(under_v1["active_lexicon"]["version"], "v2025.1")
        self.assertFalse(under_v1["decision"]["is_blocked"])
        self.assertIsNone(under_v1["block_ticket"])

        # 换版至 v2026.2，同条查询必须触发旧缓存失效并转为 BLOCK_PRECURSOR 签发拦截单
        v2 = self.app.releases.publish_from_json_file(SAMPLE_DIR / "hazard_dict_v2.json", activate=True)
        self.assertTrue(v2.accepted)
        under_v2 = self.app.execute_full_rewrite(
            raw_query="α-溴代苯丙酮 98% 25g",
            requester="e2e-lab",
            query_id="E2E-2",
            candidate_logits=[3.2, 0.3, -1.1],
        )
        self.assertEqual(under_v2["active_lexicon"]["version"], "v2026.2")
        self.assertTrue(under_v2["decision"]["is_blocked"])
        self.assertEqual(under_v2["decision"]["verdict_action"], "BLOCK_PRECURSOR")
        self.assertGreaterEqual(under_v2["rewrite"]["cache_stats"]["invalidated_stale_entries"], 1)
        self.assertIsNotNone(under_v2["block_ticket"])

        # 原子回切至 v2025.1，缓存再次按摘要失效并恢复 v1 判定
        receipt = self.app.releases.rollback_version(reason="e2e_rollback")
        self.assertEqual(receipt.active_version, "v2025.1")
        after_rollback = self.app.execute_full_rewrite(
            raw_query="α-溴代苯丙酮 98% 25g",
            requester="e2e-lab",
            query_id="E2E-3",
            candidate_logits=[3.2, 0.3, -1.1],
        )
        self.assertEqual(after_rollback["active_lexicon"]["version"], "v2025.1")
        self.assertFalse(after_rollback["decision"]["is_blocked"])
        self.assertTrue(self.app.ledger.verify_integrity_chain().valid)

    def test_cli_demo_and_degraded_emit_structured_json(self) -> None:
        buf_demo = io.StringIO()
        with contextlib.redirect_stdout(buf_demo):
            rc_demo = cli_main(["demo"])
        self.assertEqual(rc_demo, 0)
        demo_data = json.loads(buf_demo.getvalue())
        self.assertEqual(demo_data["mode"], "demo")
        self.assertTrue(demo_data["cache_hit_probe"]["cache_hit"])
        self.assertTrue(demo_data["version_propagation"]["after_v2"]["is_blocked"])
        self.assertTrue(demo_data["chain_verification"]["valid"])

        buf_deg = io.StringIO()
        with contextlib.redirect_stdout(buf_deg):
            rc_deg = cli_main(["degraded"])
        self.assertEqual(rc_deg, 0)
        deg_data = json.loads(buf_deg.getvalue())
        self.assertEqual(deg_data["mode"], "degraded")
        self.assertFalse(deg_data["overlap_conflict_rejection"]["accepted"])
        self.assertTrue(all(r["offset_verified"] for r in deg_data["degraded_results"]))
        self.assertTrue(all(r["numerically_finite"] for r in deg_data["degraded_results"]))
        self.assertTrue(all(r["bio_illegal_transitions"] == 0 for r in deg_data["degraded_results"]))
        self.assertTrue(deg_data["chain_verification"]["valid"])

    def test_cli_release_resolve_and_audit_subcommands(self) -> None:
        cli_db = str(Path(self.tmp.name) / "cli_ops.sqlite3")
        export_path = str(Path(self.tmp.name) / "cli_audit_export.json")

        buf1 = io.StringIO()
        with contextlib.redirect_stdout(buf1):
            rc1 = cli_main(["--db", cli_db, "release", "--file", str(SAMPLE_DIR / "hazard_dict_v2.json"), "--activate"])
        self.assertEqual(rc1, 0)
        self.assertTrue(json.loads(buf1.getvalue())["accepted"])

        buf2 = io.StringIO()
        with contextlib.redirect_stdout(buf2):
            rc2 = cli_main(["--db", cli_db, "resolve", "--query", "哥罗仿 CHCl₃ 99.5% 色谱纯", "--logits", "3.0,0.4,-1.0"])
        self.assertEqual(rc2, 0)
        res_json = json.loads(buf2.getvalue())
        self.assertEqual(res_json["resolution"]["canonical_cas"], "67-66-3")
        self.assertTrue(res_json["decision"]["is_blocked"])

        buf3 = io.StringIO()
        with contextlib.redirect_stdout(buf3):
            rc3 = cli_main(["--db", cli_db, "audit", "--export", export_path])
        self.assertEqual(rc3, 0)
        audit_json = json.loads(buf3.getvalue())
        self.assertTrue(audit_json["chain_verification"]["valid"])
        self.assertEqual(len(audit_json["block_tickets"]), 1)
        self.assertTrue(Path(export_path).is_file())

    def test_http_dispatch_routes_healthz_and_domain_endpoints(self) -> None:
        v1_payload = json.loads((SAMPLE_DIR / "hazard_dict_v1.json").read_text(encoding="utf-8"))
        overlap_payload = json.loads((SAMPLE_DIR / "hazard_dict_overlap_conflict.json").read_text(encoding="utf-8"))

        st_pub, body_pub = self.app.dispatch("POST", "/api/lexicon/publish", {"lexicon": v1_payload, "activate": True})
        self.assertEqual(st_pub, 200)
        self.assertTrue(body_pub["accepted"])

        st_conf, body_conf = self.app.dispatch("POST", "/api/lexicon/publish", {"lexicon": overlap_payload})
        self.assertEqual(st_conf, 409)
        self.assertFalse(body_conf["accepted"])

        st_hz, body_hz = self.app.dispatch("GET", "/healthz")
        self.assertEqual(st_hz, 200)
        self.assertEqual(body_hz["status"], "ok")
        self.assertEqual(body_hz["active_lexicon_version"], "v2025.1")

        st_rt, body_rt = self.app.dispatch("GET", "/routes")
        self.assertEqual(st_rt, 200)
        self.assertGreaterEqual(body_rt["count"], 10)

        st_rw, body_rw = self.app.dispatch(
            "POST",
            "/api/query/rewrite",
            {"query": "灰锰氧 7722-64-7 100g", "requester": "http-qa", "candidate_logits": [3.5, 0.2, -1.2]},
        )
        self.assertEqual(st_rw, 200)
        self.assertTrue(body_rw["decision"]["is_blocked"])
        self.assertEqual(body_rw["resolution"]["canonical_cas"], "7722-64-7")

        st_tk, body_tk = self.app.dispatch("GET", "/api/audit/tickets")
        self.assertEqual(st_tk, 200)
        self.assertEqual(body_tk["count"], 1)

    def test_live_threading_http_server_roundtrip(self) -> None:
        self.app.releases.publish_from_json_file(SAMPLE_DIR / "hazard_dict_v2.json", activate=True)
        server = create_http_server(self.app, host="127.0.0.1", port=0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                hz = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(hz["active_lexicon_version"], "v2026.2")

            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/query/rewrite",
                data=json.dumps({"query": "无水乙醇 AR 99.5% 500mL"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                data = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(data["resolution"]["canonical_cas"], "64-17-5")
                self.assertIn("CAS:64-17-5", data["rewrite"]["normalized_expression"])
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
