"""跨模块改写与易制毒禁搜拦截台账 SQLite WAL 持久化与哈希链核验引擎。"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from lab_cas_query.core.reagent_vault_db import ReagentVaultDB, atomic_write_json, canonical_sha256
from lab_cas_query.formula_query_builder.contracts import RewriteExpressionResult
from lab_cas_query.hazard_dict_release.contracts import LexiconRelease
from lab_cas_query.restricted_term_blocker.contracts import BlockDecision

from .contracts import (
    REVIEW_STATUSES,
    AuditExportManifest,
    ChainVerificationResult,
    LedgerAuditSummary,
    PrecursorBlockTicket,
    RewriteLedgerEntry,
)

GENESIS_HASH = "0" * 64


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def compute_ledger_entry_hash(
    entry_id: str,
    query_id: str,
    raw_query: str,
    normalized_expression: str,
    canonical_cas: str | None,
    lexicon_version: str,
    lexicon_digest: str,
    verdict_action: str,
    is_blocked: bool,
    is_ood: bool,
    prev_hash: str,
    recorded_at: str,
) -> str:
    """对单条审计台账及其前驱哈希计算防篡改 SHA-256 链签名。"""
    return canonical_sha256(
        {
            "entry_id": entry_id,
            "query_id": query_id,
            "raw_query": raw_query,
            "normalized_expression": normalized_expression,
            "canonical_cas": canonical_cas,
            "lexicon_version": lexicon_version,
            "lexicon_digest": lexicon_digest,
            "verdict_action": verdict_action,
            "is_blocked": bool(is_blocked),
            "is_ood": bool(is_ood),
            "prev_hash": prev_hash,
            "recorded_at": recorded_at,
        }
    )


class AuditLedgerStore:
    """面向 SQLite WAL 的改写审计链与禁搜拦截单仓储引擎。"""

    def __init__(self, db: ReagentVaultDB) -> None:
        self.db = db

    def _latest_entry_hash(self, conn: Any) -> str:
        row = conn.execute(
            "SELECT entry_hash FROM rewrite_audit_ledger ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        return str(row["entry_hash"]) if row is not None else GENESIS_HASH

    def append_rewrite_and_ticket(
        self,
        query_id: str,
        requester: str,
        rewrite: RewriteExpressionResult,
        decision: BlockDecision,
        release: LexiconRelease,
    ) -> tuple[RewriteLedgerEntry, PrecursorBlockTicket | None]:
        """在单个 SQLite WAL 事务内原子写入改写台账及易制毒/剧毒禁搜拦截单。"""
        entry_id = f"LED-{uuid.uuid4().hex[:12].upper()}"
        recorded_at = _utc_now()
        conflict_count = len(decision.conflict_report.overridden_rules)

        with self.db.transaction() as conn:
            prev_hash = self._latest_entry_hash(conn)
            entry_hash = compute_ledger_entry_hash(
                entry_id=entry_id,
                query_id=query_id,
                raw_query=rewrite.raw_query,
                normalized_expression=rewrite.normalized_expression,
                canonical_cas=rewrite.canonical_cas,
                lexicon_version=release.version,
                lexicon_digest=release.digest,
                verdict_action=decision.verdict_action,
                is_blocked=decision.is_blocked,
                is_ood=decision.is_ood,
                prev_hash=prev_hash,
                recorded_at=recorded_at,
            )
            payload_json = json.dumps(
                {
                    "rewrite": rewrite.to_dict(),
                    "decision": decision.to_dict(),
                    "requester": requester,
                },
                ensure_ascii=False,
                sort_keys=True,
            )
            conn.execute(
                """
                INSERT INTO rewrite_audit_ledger (
                    entry_id, query_id, raw_query, normalized_expression, canonical_cas,
                    lexicon_version, lexicon_digest, verdict_action, is_blocked, is_ood,
                    cache_hit, conflict_count, prev_hash, entry_hash, payload_json, recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry_id,
                    query_id,
                    rewrite.raw_query,
                    rewrite.normalized_expression,
                    rewrite.canonical_cas,
                    release.version,
                    release.digest,
                    decision.verdict_action,
                    1 if decision.is_blocked else 0,
                    1 if decision.is_ood else 0,
                    1 if rewrite.cache_stats.cache_hit else 0,
                    conflict_count,
                    prev_hash,
                    entry_hash,
                    payload_json,
                    recorded_at,
                ),
            )

            ticket: PrecursorBlockTicket | None = None
            if decision.is_blocked:
                ticket_id = f"BLK-{uuid.uuid4().hex[:12].upper()}"
                conflict_summary = decision.conflict_report.to_dict()
                cas_label = decision.canonical_cas or "UNRESOLVED-OOD"
                name_label = decision.canonical_name or "未知试剂"
                conn.execute(
                    """
                    INSERT INTO block_tickets (
                        ticket_id, entry_id, query_id, requester, raw_query,
                        canonical_cas, canonical_name, verdict_action, winning_rule_id,
                        lexicon_version, lexicon_digest, conflict_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ticket_id,
                        entry_id,
                        query_id,
                        requester,
                        rewrite.raw_query,
                        cas_label,
                        name_label,
                        decision.verdict_action,
                        decision.conflict_report.winning_rule_id,
                        release.version,
                        release.digest,
                        json.dumps(conflict_summary, ensure_ascii=False, sort_keys=True),
                        recorded_at,
                    ),
                )
                ticket = PrecursorBlockTicket(
                    ticket_id=ticket_id,
                    entry_id=entry_id,
                    query_id=query_id,
                    requester=requester,
                    raw_query=rewrite.raw_query,
                    canonical_cas=cas_label,
                    canonical_name=name_label,
                    verdict_action=decision.verdict_action,
                    winning_rule_id=decision.conflict_report.winning_rule_id,
                    lexicon_version=release.version,
                    lexicon_digest=release.digest,
                    conflict_summary=conflict_summary,
                    created_at=recorded_at,
                )

        entry = RewriteLedgerEntry(
            entry_id=entry_id,
            query_id=query_id,
            raw_query=rewrite.raw_query,
            normalized_expression=rewrite.normalized_expression,
            canonical_cas=rewrite.canonical_cas,
            lexicon_version=release.version,
            lexicon_digest=release.digest,
            verdict_action=decision.verdict_action,
            is_blocked=decision.is_blocked,
            is_ood=decision.is_ood,
            cache_hit=rewrite.cache_stats.cache_hit,
            conflict_count=conflict_count,
            prev_hash=prev_hash,
            entry_hash=entry_hash,
            recorded_at=recorded_at,
        )
        return entry, ticket

    def _row_to_entry(self, row: Any) -> RewriteLedgerEntry:
        return RewriteLedgerEntry(
            entry_id=str(row["entry_id"]),
            query_id=str(row["query_id"]),
            raw_query=str(row["raw_query"]),
            normalized_expression=str(row["normalized_expression"]),
            canonical_cas=str(row["canonical_cas"]) if row["canonical_cas"] is not None else None,
            lexicon_version=str(row["lexicon_version"]),
            lexicon_digest=str(row["lexicon_digest"]),
            verdict_action=str(row["verdict_action"]),
            is_blocked=bool(row["is_blocked"]),
            is_ood=bool(row["is_ood"]),
            cache_hit=bool(row["cache_hit"]),
            conflict_count=int(row["conflict_count"]),
            prev_hash=str(row["prev_hash"]),
            entry_hash=str(row["entry_hash"]),
            recorded_at=str(row["recorded_at"]),
        )

    def _row_to_ticket(self, row: Any) -> PrecursorBlockTicket:
        keys = set(row.keys())
        return PrecursorBlockTicket(
            ticket_id=str(row["ticket_id"]),
            entry_id=str(row["entry_id"]),
            query_id=str(row["query_id"]),
            requester=str(row["requester"]),
            raw_query=str(row["raw_query"]),
            canonical_cas=str(row["canonical_cas"]),
            canonical_name=str(row["canonical_name"]),
            verdict_action=str(row["verdict_action"]),
            winning_rule_id=str(row["winning_rule_id"]),
            lexicon_version=str(row["lexicon_version"]),
            lexicon_digest=str(row["lexicon_digest"]),
            conflict_summary=json.loads(row["conflict_json"]),
            created_at=str(row["created_at"]),
            review_status=str(row["review_status"]) if "review_status" in keys and row["review_status"] else "PENDING_REVIEW",
            reviewer=str(row["reviewer"]) if "reviewer" in keys and row["reviewer"] else None,
            review_note=str(row["review_note"]) if "review_note" in keys and row["review_note"] else None,
            reviewed_at=str(row["reviewed_at"]) if "reviewed_at" in keys and row["reviewed_at"] else None,
            disposition=str(row["d_disposition"]) if "d_disposition" in keys and row["d_disposition"] else None,
            disposition_basis=str(row["d_basis"]) if "d_basis" in keys and row["d_basis"] else None,
            disposition_revocation_id=(
                str(row["d_revocation_id"]) if "d_revocation_id" in keys and row["d_revocation_id"] else None
            ),
        )

    def list_entries(self, lexicon_version: str | None = None, limit: int = 200) -> list[RewriteLedgerEntry]:
        with self.db.connection() as conn:
            if lexicon_version:
                rows = conn.execute(
                    "SELECT * FROM rewrite_audit_ledger WHERE lexicon_version = ? ORDER BY rowid ASC LIMIT ?",
                    (lexicon_version, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM rewrite_audit_ledger ORDER BY rowid ASC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [self._row_to_entry(r) for r in rows]

    _TICKET_SELECT = (
        "SELECT t.*, d.disposition AS d_disposition, d.basis AS d_basis, "
        "d.revocation_id AS d_revocation_id "
        "FROM block_tickets t "
        "LEFT JOIN block_ticket_dispositions d ON d.ticket_id = t.ticket_id"
    )

    def list_tickets(self, lexicon_version: str | None = None, limit: int = 200) -> list[PrecursorBlockTicket]:
        with self.db.connection() as conn:
            if lexicon_version:
                rows = conn.execute(
                    f"{self._TICKET_SELECT} WHERE t.lexicon_version = ? ORDER BY t.rowid ASC LIMIT ?",
                    (lexicon_version, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    f"{self._TICKET_SELECT} ORDER BY t.rowid ASC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [self._row_to_ticket(r) for r in rows]

    def get_ticket(self, ticket_id: str) -> PrecursorBlockTicket | None:
        with self.db.connection() as conn:
            row = conn.execute(
                f"{self._TICKET_SELECT} WHERE t.ticket_id = ?",
                (ticket_id,),
            ).fetchone()
            return self._row_to_ticket(row) if row is not None else None

    def update_ticket_review(
        self,
        ticket_id: str,
        review_status: str,
        reviewer: str,
        review_note: str = "",
    ) -> PrecursorBlockTicket:
        """登记拦截单复核状态（确认合规/规格未核清/确认违规），供撤销裁定采信。"""
        status = str(review_status).strip().upper()
        if status not in REVIEW_STATUSES:
            raise ValueError(
                f"Invalid review_status {review_status!r}; expected one of {', '.join(REVIEW_STATUSES)}"
            )
        reviewed_at = _utc_now()
        with self.db.transaction() as conn:
            cursor = conn.execute(
                """
                UPDATE block_tickets
                SET review_status = ?, reviewer = ?, review_note = ?, reviewed_at = ?
                WHERE ticket_id = ?
                """,
                (status, str(reviewer).strip(), str(review_note).strip(), reviewed_at, ticket_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(f"Block ticket not found: {ticket_id}")
        ticket = self.get_ticket(ticket_id)
        assert ticket is not None
        return ticket

    def verify_chain(self) -> ChainVerificationResult:
        """按落盘顺序逐条重算哈希链，识别任何篡改或断链记录。"""
        entries = self.list_entries(limit=100000)
        expected_prev = GENESIS_HASH
        broken: list[str] = []
        for item in entries:
            recomputed = compute_ledger_entry_hash(
                entry_id=item.entry_id,
                query_id=item.query_id,
                raw_query=item.raw_query,
                normalized_expression=item.normalized_expression,
                canonical_cas=item.canonical_cas,
                lexicon_version=item.lexicon_version,
                lexicon_digest=item.lexicon_digest,
                verdict_action=item.verdict_action,
                is_blocked=item.is_blocked,
                is_ood=item.is_ood,
                prev_hash=item.prev_hash,
                recorded_at=item.recorded_at,
            )
            if item.prev_hash != expected_prev or item.entry_hash != recomputed:
                broken.append(item.entry_id)
            expected_prev = item.entry_hash
        return ChainVerificationResult(
            valid=len(broken) == 0,
            checked_entries=len(entries),
            broken_entry_ids=tuple(broken),
            latest_hash=expected_prev if entries else "GENESIS",
        )

    def summarize(self) -> LedgerAuditSummary:
        entries = self.list_entries(limit=100000)
        tickets = self.list_tickets(limit=100000)
        by_version: dict[str, int] = {}
        by_action: dict[str, int] = {}
        for item in entries:
            by_version[item.lexicon_version] = by_version.get(item.lexicon_version, 0) + 1
            by_action[item.verdict_action] = by_action.get(item.verdict_action, 0) + 1
        chain = self.verify_chain()
        return LedgerAuditSummary(
            total_entries=len(entries),
            blocked_entries=sum(1 for e in entries if e.is_blocked),
            ood_entries=sum(1 for e in entries if e.is_ood),
            cache_hit_entries=sum(1 for e in entries if e.cache_hit),
            ticket_count=len(tickets),
            by_lexicon_version=by_version,
            by_verdict_action=by_action,
            chain_valid=chain.valid,
        )

    def export_atomic_bundle(
        self,
        output_path: str | Path,
        lexicon_version: str | None = None,
    ) -> AuditExportManifest:
        """将台账与拦截单以原子写入方式导出为可对账 JSON 审计包。"""
        entries = self.list_entries(lexicon_version=lexicon_version, limit=100000)
        tickets = self.list_tickets(lexicon_version=lexicon_version, limit=100000)
        chain = self.verify_chain()
        exported_at = _utc_now()
        bundle = {
            "exported_at": exported_at,
            "filter_lexicon_version": lexicon_version,
            "chain_verification": chain.to_dict(),
            "summary": self.summarize().to_dict(),
            "entries": [e.to_dict() for e in entries],
            "block_tickets": [t.to_dict() for t in tickets],
        }
        dest = atomic_write_json(output_path, bundle)
        return AuditExportManifest(
            export_path=str(dest),
            entry_count=len(entries),
            ticket_count=len(tickets),
            bundle_sha256=canonical_sha256(bundle),
            exported_at=exported_at,
        )
