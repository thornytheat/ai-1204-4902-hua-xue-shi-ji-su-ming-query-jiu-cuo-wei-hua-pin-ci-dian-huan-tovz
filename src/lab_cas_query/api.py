"""化学试剂查询纠错与危化品词典换版纯标准库 HTTP 服务与顶层编排器。"""

from __future__ import annotations

import json
import os
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from lab_cas_query.cas_synonym_cluster.service import CasSynonymClusterService
from lab_cas_query.chem_span_parser.service import ChemSpanParserService
from lab_cas_query.chemical_rewrite_ledger.service import ChemicalRewriteLedgerService
from lab_cas_query.core.reagent_vault_db import PolicyConfig, ReagentVaultDB, load_policy_config
from lab_cas_query.formula_query_builder.service import FormulaQueryBuilderService
from lab_cas_query.hazard_dict_release.service import HazardDictReleaseService
from lab_cas_query.purity_slot_binder.service import PuritySlotBinderService
from lab_cas_query.restricted_term_blocker.service import RestrictedTermBlockerService


ROUTE_CATALOG: tuple[dict[str, str], ...] = (
    {"method": "GET", "path": "/healthz", "summary": "服务健康与 SQLite WAL 状态检查"},
    {"method": "GET", "path": "/routes", "summary": "列出全部已注册 HTTP 路由"},
    {"method": "POST", "path": "/api/parse", "summary": "M1 化学式/上下标/CAS 精确字符偏移分词"},
    {"method": "POST", "path": "/api/clusters/resolve", "summary": "M2 激活词典下的俗名等价类与标准 CAS 归约"},
    {"method": "POST", "path": "/api/lexicon/publish", "summary": "M3 危化品词典换版发布与半开时间窗冲突校验"},
    {"method": "POST", "path": "/api/lexicon/activate", "summary": "M3 切换当前激活词典版本"},
    {"method": "POST", "path": "/api/lexicon/rollback", "summary": "M3 原子回切至上一激活词典版本"},
    {"method": "POST", "path": "/api/lexicon/revoke", "summary": "M3/M7 撤销误列词典并回执历史拦截单逐单去向"},
    {"method": "GET", "path": "/api/lexicon/revocations", "summary": "M7 查询词典撤销变更流水"},
    {"method": "GET", "path": "/api/lexicon/active", "summary": "M3 查询当前激活词典元数据与摘要"},
    {"method": "GET", "path": "/api/lexicon/releases", "summary": "M3 列出全部已发布词典版本"},
    {"method": "POST", "path": "/api/purity/bind", "summary": "M4 纯度/规格/浓度槽位绑定与稳定 LogSumExp 融合"},
    {"method": "POST", "path": "/api/blocker/evaluate", "summary": "M5 易制毒/剧毒规则优先级裁决与 OOD 拒识"},
    {"method": "POST", "path": "/api/query/rewrite", "summary": "M1-M7 全链路 CAS 检索表达式改写与拦截台账落盘"},
    {"method": "GET", "path": "/api/audit/summary", "summary": "M7 改写台账汇总与哈希链完整性核验"},
    {"method": "GET", "path": "/api/audit/tickets", "summary": "M7 查询易制毒/剧毒/OOD 禁搜拦截单"},
    {"method": "POST", "path": "/api/audit/tickets/review", "summary": "M7 登记拦截单复核状态（放行/挂起裁定输入）"},
)


class LabCasQueryApplication:
    """串联 M1..M7 独立模块门面服务的顶层无状态编排与纯函数 HTTP 分发器。"""

    def __init__(
        self,
        db: ReagentVaultDB,
        policy: PolicyConfig | None = None,
        bootstrap_sample_lexicon: bool = False,
    ) -> None:
        self.db = db
        self.policy = policy or load_policy_config()
        self.parser = ChemSpanParserService()
        self.releases = HazardDictReleaseService(db=self.db)
        self.clusters = CasSynonymClusterService()
        self.purity_binder = PuritySlotBinderService(grade_synonyms=self.policy.grade_synonyms)
        self.blocker = RestrictedTermBlockerService(
            temperature=self.policy.temperature,
            ood_energy_threshold=self.policy.ood_energy_threshold,
            ood_similarity_floor=self.policy.ood_similarity_floor,
            action_ranks=self.policy.rule_action_ranks,
        )
        self.builder = FormulaQueryBuilderService(
            beam_width=self.policy.beam_width,
            length_alpha=self.policy.beam_length_alpha,
            no_repeat_ngram_size=self.policy.no_repeat_ngram_size,
            max_clauses=self.policy.max_rewrite_clauses,
            cache_max_entries=self.policy.cache_max_entries,
            policy_digest=self.policy.digest(),
        )
        self.ledger = ChemicalRewriteLedgerService(db=self.db)

        if bootstrap_sample_lexicon and not self.releases.list_releases():
            sample_dir = Path(__file__).resolve().parents[2] / "sample_data"
            v1_path = sample_dir / "hazard_dict_v1.json"
            v2_path = sample_dir / "hazard_dict_v2.json"
            if v1_path.is_file():
                self.releases.publish_from_json_file(v1_path, activate=True, switch_reason="bootstrap_v1")
            if v2_path.is_file():
                self.releases.publish_from_json_file(v2_path, activate=True, switch_reason="bootstrap_v2")

    def execute_full_rewrite(
        self,
        raw_query: str,
        requester: str = "lab-client",
        query_id: str | None = None,
        candidate_logits: list[float] | None = None,
        record_audit: bool = True,
    ) -> dict[str, Any]:
        """跨 M1..M7 执行端到端试剂检索纠错、危化品规则拦截、表达式改写与台账落盘。"""
        qid = query_id or f"Q-{uuid.uuid4().hex[:10].upper()}"
        active_release = self.releases.get_active_release()
        parsed = self.parser.parse_query(raw_query)
        resolution = self.clusters.resolve_parsed_query(parsed, active_release)
        purity = self.purity_binder.bind_slots(parsed, candidate_logits=candidate_logits)
        decision = self.blocker.evaluate_query(
            resolution=resolution,
            release=active_release,
            purity_binding=purity,
            candidate_logits=candidate_logits,
        )
        rewrite = self.builder.build_rewrite(
            parsed=parsed,
            resolution=resolution,
            purity=purity,
            decision=decision,
            release=active_release,
            policy_digest=self.policy.digest(),
        )

        ledger_entry_dict: dict[str, Any] | None = None
        ticket_dict: dict[str, Any] | None = None
        if record_audit:
            entry, ticket = self.ledger.record_execution(
                query_id=qid,
                requester=requester,
                rewrite=rewrite,
                decision=decision,
                release=active_release,
            )
            ledger_entry_dict = entry.to_dict()
            ticket_dict = ticket.to_dict() if ticket is not None else None

        return {
            "query_id": qid,
            "requester": requester,
            "active_lexicon": {
                "version": active_release.version,
                "digest": active_release.digest,
                "scope": active_release.scope,
            },
            "parsed": parsed.to_dict(),
            "resolution": resolution.to_dict(),
            "purity_binding": purity.to_dict(),
            "decision": decision.to_dict(),
            "rewrite": rewrite.to_dict(),
            "ledger_entry": ledger_entry_dict,
            "block_ticket": ticket_dict,
        }

    def dispatch(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        """纯 Python 路由分发接口，可直接用于离线单测与 HTTP Handler 复用。"""
        verb = method.upper().strip()
        parsed_url = urlparse(path)
        route = parsed_url.path.rstrip("/") or "/"
        qs = parse_qs(parsed_url.query)
        body = payload or {}

        try:
            if verb == "GET" and route == "/healthz":
                active_ver = None
                active_dig = None
                try:
                    rel = self.releases.get_active_release()
                    active_ver = rel.version
                    active_dig = rel.digest
                except LookupError:
                    pass
                return 200, {
                    "status": "ok",
                    "service": "lab-cas-query",
                    "journal_mode": self.db.journal_mode(),
                    "active_lexicon_version": active_ver,
                    "active_lexicon_digest": active_dig,
                    "policy_version": self.policy.policy_version,
                }

            if verb == "GET" and route == "/routes":
                return 200, {"routes": [dict(r) for r in ROUTE_CATALOG], "count": len(ROUTE_CATALOG)}

            if verb == "POST" and route == "/api/parse":
                query_text = str(body.get("query", ""))
                parsed = self.parser.parse_query(query_text)
                return 200, parsed.to_dict()

            if verb == "POST" and route == "/api/clusters/resolve":
                query_text = str(body.get("query", ""))
                release = self.releases.get_active_release()
                parsed = self.parser.parse_query(query_text)
                res = self.clusters.resolve_parsed_query(parsed, release)
                return 200, res.to_dict()

            if verb == "POST" and route == "/api/lexicon/publish":
                lexicon_payload = body.get("lexicon") if isinstance(body.get("lexicon"), dict) else body
                activate = bool(body.get("activate", False))
                outcome = self.releases.publish_release(lexicon_payload, activate=activate)
                status_code = 200 if outcome.accepted else 409
                return status_code, outcome.to_dict()

            if verb == "POST" and route == "/api/lexicon/activate":
                version = str(body.get("version", "")).strip()
                reason = str(body.get("reason", "api_switch"))
                receipt = self.releases.activate_version(version, reason=reason)
                return 200, receipt.to_dict()

            if verb == "POST" and route == "/api/lexicon/rollback":
                scope = body.get("scope")
                reason = str(body.get("reason", "api_rollback"))
                receipt = self.releases.rollback_version(scope=scope, reason=reason)
                return 200, receipt.to_dict()

            if verb == "POST" and route == "/api/lexicon/revoke":
                version = str(body.get("version", "")).strip()
                revocation_id = str(body.get("revocation_id", "")).strip()
                reason = str(body.get("reason", "mislisted_compliant_reagent"))
                operator = str(body.get("operator", "lab-safety-committee"))
                replacement = body.get("replacement_version")
                receipt = self.ledger.revoke_lexicon(
                    version=version,
                    revocation_id=revocation_id,
                    reason=reason,
                    operator=operator,
                    replacement_version=str(replacement).strip() if replacement else None,
                )
                return 200, receipt.to_dict()

            if verb == "GET" and route == "/api/lexicon/revocations":
                ver = qs.get("version", [None])[0]
                items = self.ledger.list_revocations(version=ver)
                return 200, {"count": len(items), "revocations": [r.to_dict() for r in items]}

            if verb == "GET" and route == "/api/lexicon/active":
                release = self.releases.get_active_release()
                return 200, release.to_dict()

            if verb == "GET" and route == "/api/lexicon/releases":
                scope = qs.get("scope", [None])[0]
                items = self.releases.list_releases(scope=scope)
                return 200, {
                    "count": len(items),
                    "releases": [
                        {
                            "version": r.version,
                            "scope": r.scope,
                            "effective_from": r.window.effective_from,
                            "effective_until": r.window.effective_until,
                            "digest": r.digest,
                            "status": r.status,
                            "compound_count": len(r.compounds),
                        }
                        for r in items
                    ],
                }

            if verb == "POST" and route == "/api/purity/bind":
                query_text = str(body.get("query", ""))
                logits = body.get("candidate_logits")
                parsed = self.parser.parse_query(query_text)
                bound = self.purity_binder.bind_slots(parsed, candidate_logits=logits)
                return 200, bound.to_dict()

            if verb == "POST" and route == "/api/blocker/evaluate":
                query_text = str(body.get("query", ""))
                logits = body.get("candidate_logits")
                release = self.releases.get_active_release()
                parsed = self.parser.parse_query(query_text)
                resolution = self.clusters.resolve_parsed_query(parsed, release)
                purity = self.purity_binder.bind_slots(parsed, candidate_logits=logits)
                decision = self.blocker.evaluate_query(
                    resolution=resolution,
                    release=release,
                    purity_binding=purity,
                    candidate_logits=logits,
                )
                return 200, decision.to_dict()

            if verb == "POST" and route == "/api/query/rewrite":
                query_text = str(body.get("query", ""))
                requester = str(body.get("requester", "http-client"))
                query_id = body.get("query_id")
                logits = body.get("candidate_logits")
                record_audit = bool(body.get("record_audit", True))
                result = self.execute_full_rewrite(
                    raw_query=query_text,
                    requester=requester,
                    query_id=str(query_id) if query_id else None,
                    candidate_logits=logits,
                    record_audit=record_audit,
                )
                return 200, result

            if verb == "GET" and route == "/api/audit/summary":
                summary = self.ledger.get_summary()
                chain = self.ledger.verify_integrity_chain()
                return 200, {"summary": summary.to_dict(), "chain": chain.to_dict()}

            if verb == "GET" and route == "/api/audit/tickets":
                ver = qs.get("version", [None])[0]
                tickets = self.ledger.list_block_tickets(lexicon_version=ver)
                return 200, {"count": len(tickets), "tickets": [t.to_dict() for t in tickets]}

            if verb == "POST" and route == "/api/audit/tickets/review":
                ticket_id = str(body.get("ticket_id", "")).strip()
                review_status = str(body.get("review_status", "")).strip()
                reviewer = str(body.get("reviewer", "qa-reviewer"))
                review_note = str(body.get("review_note", ""))
                ticket = self.ledger.review_block_ticket(
                    ticket_id=ticket_id,
                    review_status=review_status,
                    reviewer=reviewer,
                    review_note=review_note,
                )
                return 200, ticket.to_dict()

            return 404, {"error": "NOT_FOUND", "method": verb, "path": route}
        except KeyError as exc:
            return 404, {"error": "RESOURCE_NOT_FOUND", "detail": str(exc)}
        except (ValueError, TypeError, LookupError) as exc:
            return 400, {"error": "BAD_REQUEST", "detail": str(exc)}


def create_default_app(db_path: str | Path | None = None, bootstrap: bool = True) -> LabCasQueryApplication:
    resolved_db = db_path or os.environ.get("LAB_CAS_DB_PATH", ":memory:")
    db = ReagentVaultDB(resolved_db)
    policy = load_policy_config()
    return LabCasQueryApplication(db=db, policy=policy, bootstrap_sample_lexicon=bootstrap)


_DEFAULT_APP: LabCasQueryApplication | None = None


def dispatch(method: str, path: str, payload: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    """模块级纯分发函数，便于测试与嵌入式调用。"""
    global _DEFAULT_APP
    if _DEFAULT_APP is None:
        _DEFAULT_APP = create_default_app(":memory:", bootstrap=True)
    return _DEFAULT_APP.dispatch(method=method, path=path, payload=payload)


def create_http_server(
    app: LabCasQueryApplication,
    host: str = "0.0.0.0",
    port: int = 8000,
) -> ThreadingHTTPServer:
    """基于 Python 标准库 ThreadingHTTPServer 创建并发 HTTP 服务实例。"""

    class CasQueryRequestHandler(BaseHTTPRequestHandler):
        def _send_json(self, status_code: int, data: dict[str, Any]) -> None:
            encoded = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self) -> None:
            code, data = app.dispatch("GET", self.path, None)
            self._send_json(code, data)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                body = json.loads(raw.decode("utf-8")) if raw else {}
            except json.JSONDecodeError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "INVALID_JSON", "detail": str(exc)})
                return
            if not isinstance(body, dict):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "JSON_OBJECT_REQUIRED"})
                return
            code, data = app.dispatch("POST", self.path, body)
            self._send_json(code, data)

        def log_message(self, format: str, *args: Any) -> None:
            return

    return ThreadingHTTPServer((host, port), CasQueryRequestHandler)


def main() -> None:
    host = os.environ.get("LAB_CAS_HOST", "0.0.0.0")
    port = int(os.environ.get("LAB_CAS_PORT", "8000"))
    db_path = os.environ.get("LAB_CAS_DB_PATH", "./data/reagent_vault.sqlite3")
    app = create_default_app(db_path=db_path, bootstrap=True)
    server = create_http_server(app, host=host, port=port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        app.db.close()


if __name__ == "__main__":
    main()
