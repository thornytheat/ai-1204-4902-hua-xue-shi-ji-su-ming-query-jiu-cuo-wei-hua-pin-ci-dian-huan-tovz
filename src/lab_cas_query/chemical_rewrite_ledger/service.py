"""M7 跨模块改写审计台账与易制毒禁搜拦截单公开服务。"""

from __future__ import annotations

from pathlib import Path

from lab_cas_query.core.reagent_vault_db import ReagentVaultDB
from lab_cas_query.formula_query_builder.contracts import RewriteExpressionResult
from lab_cas_query.hazard_dict_release.contracts import LexiconRelease
from lab_cas_query.restricted_term_blocker.contracts import BlockDecision

from .audit_ledger_store import AuditLedgerStore
from .contracts import (
    AuditExportManifest,
    ChainVerificationResult,
    LedgerAuditSummary,
    LexiconRevocationReceipt,
    PrecursorBlockTicket,
    RewriteLedgerEntry,
)
from .lexicon_revocation_store import LexiconRevocationStore


class ChemicalRewriteLedgerService:
    """提供改写结果与拦截单持久化落盘、版本追溯、哈希链核验及原子导出。"""

    def __init__(self, db: ReagentVaultDB) -> None:
        self.db = db
        self._store = AuditLedgerStore(db)
        self._revocations = LexiconRevocationStore(db)

    def record_execution(
        self,
        query_id: str,
        requester: str,
        rewrite: RewriteExpressionResult,
        decision: BlockDecision,
        release: LexiconRelease,
    ) -> tuple[RewriteLedgerEntry, PrecursorBlockTicket | None]:
        """写入单次检索改写台账，若命中管控拦截或 OOD 拒识则同步签发拦截单。"""
        return self._store.append_rewrite_and_ticket(
            query_id=query_id,
            requester=requester,
            rewrite=rewrite,
            decision=decision,
            release=release,
        )

    def list_entries(self, lexicon_version: str | None = None, limit: int = 200) -> list[RewriteLedgerEntry]:
        """按词典版本或全量列出改写审计记录。"""
        return self._store.list_entries(lexicon_version=lexicon_version, limit=limit)

    def list_block_tickets(
        self,
        lexicon_version: str | None = None,
        limit: int = 200,
    ) -> list[PrecursorBlockTicket]:
        """查询已签发的易制毒/剧毒/OOD 禁搜拦截单。"""
        return self._store.list_tickets(lexicon_version=lexicon_version, limit=limit)

    def verify_integrity_chain(self) -> ChainVerificationResult:
        """核验审计链 SHA-256 前驱链接完整性。"""
        return self._store.verify_chain()

    def get_summary(self) -> LedgerAuditSummary:
        """返回台账与拦截单分版本、分动作的汇总统计。"""
        return self._store.summarize()

    def export_audit_json(
        self,
        output_path: str | Path,
        lexicon_version: str | None = None,
    ) -> AuditExportManifest:
        """原子导出可复核 JSON 审计包。"""
        return self._store.export_atomic_bundle(output_path=output_path, lexicon_version=lexicon_version)

    def trace_cas_history(self, canonical_cas: str, limit: int = 100) -> list[RewriteLedgerEntry]:
        """按标准 CAS 号回溯不同词典版本下的历史改写与拦截处置轨迹。"""
        target = canonical_cas.strip()
        return [
            entry
            for entry in self._store.list_entries(limit=limit)
            if entry.canonical_cas == target
        ]

    def count_blocked_by_version(self) -> dict[str, int]:
        """按危化品词典版本号统计累计触发禁搜或 OOD 拦截的请求次数。"""
        counts: dict[str, int] = {}
        for ticket in self._store.list_tickets(limit=100000):
            counts[ticket.lexicon_version] = counts.get(ticket.lexicon_version, 0) + 1
        return counts

    def review_block_ticket(
        self,
        ticket_id: str,
        review_status: str,
        reviewer: str,
        review_note: str = "",
    ) -> PrecursorBlockTicket:
        """登记拦截单复核状态，作为撤销时放行/挂起裁定的输入。"""
        return self._store.update_ticket_review(
            ticket_id=ticket_id,
            review_status=review_status,
            reviewer=reviewer,
            review_note=review_note,
        )

    def revoke_lexicon(
        self,
        version: str,
        revocation_id: str,
        reason: str = "mislisted_compliant_reagent",
        operator: str = "lab-safety-committee",
        replacement_version: str | None = None,
    ) -> LexiconRevocationReceipt:
        """撤销误列合规试剂的词典版本，回执标清其历史拦截单逐单去向。

        同一撤销单号重试幂等返回原回执，不重复写入变更流水。
        """
        return self._revocations.revoke_release(
            version=version,
            revocation_id=revocation_id,
            reason=reason,
            operator=operator,
            replacement_version=replacement_version,
        )

    def get_revocation(self, revocation_id: str) -> LexiconRevocationReceipt | None:
        """按撤销单号查询撤销回执。"""
        return self._revocations.get_revocation(revocation_id)

    def list_revocations(self, version: str | None = None) -> list[LexiconRevocationReceipt]:
        """列出词典撤销变更流水。"""
        return self._revocations.list_revocations(version=version)
