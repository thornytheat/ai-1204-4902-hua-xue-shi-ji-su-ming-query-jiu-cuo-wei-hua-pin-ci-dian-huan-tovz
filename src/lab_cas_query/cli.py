"""化学试剂俗名查询纠错与危化品词典换版 CLI 入口。"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any, Sequence

from lab_cas_query.api import LabCasQueryApplication
from lab_cas_query.core.reagent_vault_db import ReagentVaultDB, load_policy_config


def _project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _sample_data_dir() -> Path:
    return _project_root() / "sample_data"


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def run_demo_scenario(db_path: str | None = None) -> dict[str, Any]:
    """运行常规试剂查询 + 词典 v1->v2 换版传播 + 缓存自动失效与审计链核验演示。"""
    sample_dir = _sample_data_dir()
    temp_ctx = tempfile.TemporaryDirectory() if db_path is None else None
    actual_db = db_path if db_path is not None else str(Path(temp_ctx.name) / "demo_vault.sqlite3")
    try:
        db = ReagentVaultDB(actual_db)
        app = LabCasQueryApplication(db=db, policy=load_policy_config(), bootstrap_sample_lexicon=False)

        v1_res = app.releases.publish_from_json_file(sample_dir / "hazard_dict_v1.json", activate=True)
        normal_queries = _load_json(sample_dir / "reagent_queries_normal.json")

        v1_outputs = []
        for item in normal_queries:
            v1_outputs.append(
                app.execute_full_rewrite(
                    raw_query=item["query_text"],
                    requester=item.get("requester", "demo-user"),
                    query_id=item["query_id"],
                    candidate_logits=item.get("candidate_logits"),
                )
            )

        # 验证同版本重复查询命中指纹缓存
        repeat_hit = app.execute_full_rewrite(
            raw_query=normal_queries[0]["query_text"],
            requester="demo-cache-probe",
            query_id="Q-DEMO-CACHE-HIT",
            candidate_logits=normal_queries[0].get("candidate_logits"),
        )

        # v1 下先查询 α-溴代苯丙酮（v1 为 REVIEW_HOLD）
        pre_switch = app.execute_full_rewrite(
            raw_query="α-溴代苯丙酮 98% 25g",
            requester="version-diff-probe",
            query_id="Q-VERSION-V1",
            candidate_logits=[3.2, 0.3, -1.1],
        )

        # 换版至 v2026.2，驱动缓存自动失效并升级为第一类易制毒禁搜拦截
        v2_res = app.releases.publish_from_json_file(
            sample_dir / "hazard_dict_v2.json",
            activate=True,
            switch_reason="scheduled_v2_cutover",
        )
        post_switch = app.execute_full_rewrite(
            raw_query="α-溴代苯丙酮 98% 25g",
            requester="version-diff-probe",
            query_id="Q-VERSION-V2",
            candidate_logits=[3.2, 0.3, -1.1],
        )

        summary = app.ledger.get_summary().to_dict()
        chain = app.ledger.verify_integrity_chain().to_dict()
        db.close()
        return {
            "mode": "demo",
            "releases": {
                "v1": v1_res.to_dict(),
                "v2": v2_res.to_dict(),
            },
            "normal_query_count": len(v1_outputs),
            "normal_rewrites": [
                {
                    "query_id": out["query_id"],
                    "raw_query": out["parsed"]["raw_query"],
                    "canonical_cas": out["resolution"]["canonical_cas"],
                    "verdict_action": out["decision"]["verdict_action"],
                    "normalized_expression": out["rewrite"]["normalized_expression"],
                }
                for out in v1_outputs
            ],
            "cache_hit_probe": repeat_hit["rewrite"]["cache_stats"],
            "version_propagation": {
                "before_v2": {
                    "lexicon_version": pre_switch["active_lexicon"]["version"],
                    "verdict_action": pre_switch["decision"]["verdict_action"],
                    "is_blocked": pre_switch["decision"]["is_blocked"],
                    "expression": pre_switch["rewrite"]["normalized_expression"],
                },
                "after_v2": {
                    "lexicon_version": post_switch["active_lexicon"]["version"],
                    "verdict_action": post_switch["decision"]["verdict_action"],
                    "is_blocked": post_switch["decision"]["is_blocked"],
                    "expression": post_switch["rewrite"]["normalized_expression"],
                    "invalidated_stale_entries": post_switch["rewrite"]["cache_stats"]["invalidated_stale_entries"],
                    "ticket_id": post_switch["block_ticket"]["ticket_id"] if post_switch["block_ticket"] else None,
                },
            },
            "audit_summary": summary,
            "chain_verification": chain,
        }
    finally:
        if temp_ctx is not None:
            temp_ctx.cleanup()


def run_degraded_scenario(db_path: str | None = None) -> dict[str, Any]:
    """运行全角/上下标/希腊字母/极端Logits/规则冲突/时间窗重叠/OOD退化边界验证场景。"""
    sample_dir = _sample_data_dir()
    temp_ctx = tempfile.TemporaryDirectory() if db_path is None else None
    actual_db = db_path if db_path is not None else str(Path(temp_ctx.name) / "degraded_vault.sqlite3")
    try:
        db = ReagentVaultDB(actual_db)
        app = LabCasQueryApplication(db=db, policy=load_policy_config(), bootstrap_sample_lexicon=False)

        v1_res = app.releases.publish_from_json_file(sample_dir / "hazard_dict_v1.json", activate=True)
        overlap_res = app.releases.publish_from_json_file(
            sample_dir / "hazard_dict_overlap_conflict.json",
            activate=False,
        )
        v2_res = app.releases.publish_from_json_file(sample_dir / "hazard_dict_v2.json", activate=True)

        degraded_queries = _load_json(sample_dir / "reagent_queries_degraded.json")
        results = []
        for item in degraded_queries:
            out = app.execute_full_rewrite(
                raw_query=item["query_text"],
                requester=item.get("requester", "degraded-probe"),
                query_id=item["query_id"],
                candidate_logits=item.get("candidate_logits"),
            )
            results.append(
                {
                    "query_id": out["query_id"],
                    "raw_query": item["query_text"],
                    "offset_verified": out["parsed"]["offset_verified"],
                    "canonical_cas": out["resolution"]["canonical_cas"],
                    "verdict_action": out["decision"]["verdict_action"],
                    "is_blocked": out["decision"]["is_blocked"],
                    "is_ood": out["decision"]["is_ood"],
                    "conflict_detected": out["decision"]["conflict_report"]["conflict_detected"],
                    "numerically_finite": out["purity_binding"]["fusion_metrics"]["is_numerically_finite"],
                    "bio_illegal_transitions": out["rewrite"]["bio_sequence"]["illegal_transition_count"],
                    "blocked_repetitions": out["rewrite"]["selected_beam"]["blocked_repetitions"],
                    "normalized_expression": out["rewrite"]["normalized_expression"],
                    "ticket_id": out["block_ticket"]["ticket_id"] if out["block_ticket"] else None,
                }
            )

        summary = app.ledger.get_summary().to_dict()
        chain = app.ledger.verify_integrity_chain().to_dict()
        db.close()
        return {
            "mode": "degraded",
            "v1_publish": v1_res.to_dict(),
            "overlap_conflict_rejection": overlap_res.to_dict(),
            "v2_publish": v2_res.to_dict(),
            "degraded_count": len(results),
            "degraded_results": results,
            "audit_summary": summary,
            "chain_verification": chain,
        }
    finally:
        if temp_ctx is not None:
            temp_ctx.cleanup()


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="lab-cas-query",
        description="化学试剂俗名查询纠错、标准 CAS 归一化与危化品管控词典换版命令行工具",
    )
    parser.add_argument("--db", default=None, help="SQLite WAL 数据库路径（默认使用临时或内存库）")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("demo", help="执行标准查询与 v1->v2 词典换版传播演示")
    sub.add_parser("degraded", help="执行脏输入、极端 Logits、时间窗冲突与 OOD 拒识回归演示")

    p_rel = sub.add_parser("release", help="发布、切换、回切、撤销或列出危化品词典版本")
    p_rel.add_argument("--file", default=None, help="待发布的词典 JSON 文件路径")
    p_rel.add_argument("--activate", action="store_true", help="发布后立即激活该词典版本")
    p_rel.add_argument("--switch-to", default=None, help="切换至已发布的指定版本号")
    p_rel.add_argument("--rollback", action="store_true", help="原子回切至上一激活版本")
    p_rel.add_argument("--revoke", default=None, help="撤销误列合规试剂的词典版本号")
    p_rel.add_argument("--revocation-id", default=None, help="撤销单号（幂等键，重试不重复写入变更流水）")
    p_rel.add_argument("--replacement", default=None, help="撤销当前生效版时指定的替代版本号")
    p_rel.add_argument("--reason", default="mislisted_compliant_reagent", help="撤销原因")
    p_rel.add_argument("--operator", default="lab-safety-committee", help="撤销操作人")
    p_rel.add_argument("--revocations", action="store_true", help="列出词典撤销变更流水")
    p_rel.add_argument("--list", action="store_true", help="列出全部已发布词典版本")

    p_res = sub.add_parser("resolve", help="在当前激活词典下解析并改写单条化学试剂查询")
    p_res.add_argument("--query", required=True, help="原始化学检索词")
    p_res.add_argument("--requester", default="cli-user", help="发起检索的实验员或系统标识")
    p_res.add_argument("--query-id", default=None, help="可选查询流水号")
    p_res.add_argument("--logits", default=None, help="可选逗号分隔候选 Logits，例如 3.2,0.5,-1.0")

    p_aud = sub.add_parser("audit", help="核验审计哈希链、查询禁搜拦截单或原子导出 JSON 审计包")
    p_aud.add_argument("--version", default=None, help="按词典版本号过滤台账与拦截单")
    p_aud.add_argument("--export", default=None, help="可选原子导出 JSON 文件路径")
    p_aud.add_argument("--review-ticket", default=None, help="登记复核状态的拦截单号")
    p_aud.add_argument("--review-status", default=None, help="复核状态：CONFIRMED_COMPLIANT/SPEC_UNVERIFIED/CONFIRMED_VIOLATION/PENDING_REVIEW")
    p_aud.add_argument("--reviewer", default="qa-reviewer", help="复核人标识")
    p_aud.add_argument("--review-note", default="", help="复核备注")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.command == "demo":
        payload = run_demo_scenario(db_path=args.db)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    if args.command == "degraded":
        payload = run_degraded_scenario(db_path=args.db)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    db_target = args.db or ":memory:"
    db = ReagentVaultDB(db_target)
    bootstrap = args.command in {"resolve"} and (db_target == ":memory:" or not Path(db_target).exists())
    app = LabCasQueryApplication(db=db, policy=load_policy_config(), bootstrap_sample_lexicon=bootstrap)
    try:
        if args.command == "release":
            if args.file:
                outcome = app.releases.publish_from_json_file(args.file, activate=bool(args.activate))
                print(json.dumps(outcome.to_dict(), ensure_ascii=False, indent=2))
                return 0 if outcome.accepted else 2
            if args.switch_to:
                receipt = app.releases.activate_version(args.switch_to, reason="cli_switch")
                print(json.dumps(receipt.to_dict(), ensure_ascii=False, indent=2))
                return 0
            if args.rollback:
                receipt = app.releases.rollback_version(reason="cli_rollback")
                print(json.dumps(receipt.to_dict(), ensure_ascii=False, indent=2))
                return 0
            if args.revoke:
                if not args.revocation_id:
                    print("error: --revoke requires --revocation-id", file=sys.stderr)
                    return 2
                receipt = app.ledger.revoke_lexicon(
                    version=args.revoke,
                    revocation_id=args.revocation_id,
                    reason=args.reason,
                    operator=args.operator,
                    replacement_version=args.replacement,
                )
                print(json.dumps(receipt.to_dict(), ensure_ascii=False, indent=2))
                return 0
            if args.revocations:
                items = app.ledger.list_revocations()
                print(
                    json.dumps(
                        {"count": len(items), "revocations": [r.to_dict() for r in items]},
                        ensure_ascii=False,
                        indent=2,
                    )
                )
                return 0
            releases = app.releases.list_releases()
            print(
                json.dumps(
                    {
                        "count": len(releases),
                        "releases": [r.to_dict() for r in releases],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0

        if args.command == "resolve":
            if not app.releases.list_releases():
                sample_dir = _sample_data_dir()
                app.releases.publish_from_json_file(sample_dir / "hazard_dict_v2.json", activate=True)
            parsed_logits = (
                [float(tok.strip()) for tok in args.logits.split(",") if tok.strip()]
                if args.logits
                else None
            )
            result = app.execute_full_rewrite(
                raw_query=args.query,
                requester=args.requester,
                query_id=args.query_id,
                candidate_logits=parsed_logits,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.command == "audit":
            if args.review_ticket:
                if not args.review_status:
                    print("error: --review-ticket requires --review-status", file=sys.stderr)
                    return 2
                ticket = app.ledger.review_block_ticket(
                    ticket_id=args.review_ticket,
                    review_status=args.review_status,
                    reviewer=args.reviewer,
                    review_note=args.review_note,
                )
                print(json.dumps(ticket.to_dict(), ensure_ascii=False, indent=2))
                return 0
            summary = app.ledger.get_summary().to_dict()
            chain = app.ledger.verify_integrity_chain().to_dict()
            tickets = [t.to_dict() for t in app.ledger.list_block_tickets(lexicon_version=args.version)]
            manifest = (
                app.ledger.export_audit_json(args.export, lexicon_version=args.version).to_dict()
                if args.export
                else None
            )
            print(
                json.dumps(
                    {
                        "summary": summary,
                        "chain_verification": chain,
                        "block_tickets": tickets,
                        "export_manifest": manifest,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0
    finally:
        db.close()

    return 1


if __name__ == "__main__":
    sys.exit(main())
