"""M7 化学改写审计台账与易制毒禁搜拦截单数据结构契约。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# 拦截单复核状态机：待复核 -> 确认合规 / 规格未核清 / 确认违规
REVIEW_STATUSES: tuple[str, ...] = (
    "PENDING_REVIEW",
    "CONFIRMED_COMPLIANT",
    "SPEC_UNVERIFIED",
    "CONFIRMED_VIOLATION",
)

# 撤销裁定去向：放行（恢复领料）/ 挂起（维持拦截待核）
DISPOSITION_RELEASED = "RELEASED"
DISPOSITION_HELD = "HELD"
DISPOSITIONS: tuple[str, ...] = (DISPOSITION_RELEASED, DISPOSITION_HELD)


@dataclass(frozen=True)
class RewriteLedgerEntry:
    """持久化在 SQLite WAL 中的单条改写与拦截审计链记录。"""

    entry_id: str
    query_id: str
    raw_query: str
    normalized_expression: str
    canonical_cas: str | None
    lexicon_version: str
    lexicon_digest: str
    verdict_action: str
    is_blocked: bool
    is_ood: bool
    cache_hit: bool
    conflict_count: int
    prev_hash: str
    entry_hash: str
    recorded_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "entry_id": self.entry_id,
            "query_id": self.query_id,
            "raw_query": self.raw_query,
            "normalized_expression": self.normalized_expression,
            "canonical_cas": self.canonical_cas,
            "lexicon_version": self.lexicon_version,
            "lexicon_digest": self.lexicon_digest,
            "verdict_action": self.verdict_action,
            "is_blocked": self.is_blocked,
            "is_ood": self.is_ood,
            "cache_hit": self.cache_hit,
            "conflict_count": self.conflict_count,
            "prev_hash": self.prev_hash,
            "entry_hash": self.entry_hash,
            "recorded_at": self.recorded_at,
        }


@dataclass(frozen=True)
class PrecursorBlockTicket:
    """易制毒/剧毒/OOD 禁搜拦截单，绑定词典版本摘要与规则冲突明细。"""

    ticket_id: str
    entry_id: str
    query_id: str
    requester: str
    raw_query: str
    canonical_cas: str
    canonical_name: str
    verdict_action: str
    winning_rule_id: str
    lexicon_version: str
    lexicon_digest: str
    conflict_summary: dict[str, Any]
    created_at: str
    review_status: str = "PENDING_REVIEW"
    reviewer: str | None = None
    review_note: str | None = None
    reviewed_at: str | None = None
    disposition: str | None = None
    disposition_basis: str | None = None
    disposition_revocation_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ticket_id": self.ticket_id,
            "entry_id": self.entry_id,
            "query_id": self.query_id,
            "requester": self.requester,
            "raw_query": self.raw_query,
            "canonical_cas": self.canonical_cas,
            "canonical_name": self.canonical_name,
            "verdict_action": self.verdict_action,
            "winning_rule_id": self.winning_rule_id,
            "lexicon_version": self.lexicon_version,
            "lexicon_digest": self.lexicon_digest,
            "conflict_summary": dict(self.conflict_summary),
            "created_at": self.created_at,
            "review_status": self.review_status,
            "reviewer": self.reviewer,
            "review_note": self.review_note,
            "reviewed_at": self.reviewed_at,
            "disposition": self.disposition,
            "disposition_basis": self.disposition_basis,
            "disposition_revocation_id": self.disposition_revocation_id,
        }


@dataclass(frozen=True)
class ChainVerificationResult:
    """审计链防篡改哈希逐条核验结果。"""

    valid: bool
    checked_entries: int
    broken_entry_ids: tuple[str, ...] = field(default_factory=tuple)
    latest_hash: str = "GENESIS"

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "checked_entries": self.checked_entries,
            "broken_entry_ids": list(self.broken_entry_ids),
            "latest_hash": self.latest_hash,
        }


@dataclass(frozen=True)
class LedgerAuditSummary:
    """按词典版本与处置动作聚合的台账审计汇总。"""

    total_entries: int
    blocked_entries: int
    ood_entries: int
    cache_hit_entries: int
    ticket_count: int
    by_lexicon_version: dict[str, int]
    by_verdict_action: dict[str, int]
    chain_valid: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_entries": self.total_entries,
            "blocked_entries": self.blocked_entries,
            "ood_entries": self.ood_entries,
            "cache_hit_entries": self.cache_hit_entries,
            "ticket_count": self.ticket_count,
            "by_lexicon_version": dict(self.by_lexicon_version),
            "by_verdict_action": dict(self.by_verdict_action),
            "chain_valid": self.chain_valid,
        }


@dataclass(frozen=True)
class TicketDisposition:
    """词典撤销时对单张历史拦截单的裁定去向与可核实依据。"""

    ticket_id: str
    revocation_id: str
    canonical_cas: str
    canonical_name: str
    review_status: str
    disposition: str
    basis: str
    decided_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "ticket_id": self.ticket_id,
            "revocation_id": self.revocation_id,
            "canonical_cas": self.canonical_cas,
            "canonical_name": self.canonical_name,
            "review_status": self.review_status,
            "disposition": self.disposition,
            "basis": self.basis,
            "decided_at": self.decided_at,
        }


@dataclass(frozen=True)
class LexiconRevocationReceipt:
    """危化品词典撤销回执：标清原被该版拦下的历史拦截单去向。"""

    revocation_id: str
    version: str
    scope: str
    digest: str
    reason: str
    operator: str
    status: str
    active_version_after: str | None
    dispositions: tuple[TicketDisposition, ...]
    released_count: int
    held_count: int
    created_at: str
    idempotent_replay: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "revocation_id": self.revocation_id,
            "version": self.version,
            "scope": self.scope,
            "digest": self.digest,
            "reason": self.reason,
            "operator": self.operator,
            "status": self.status,
            "active_version_after": self.active_version_after,
            "dispositions": [d.to_dict() for d in self.dispositions],
            "released_count": self.released_count,
            "held_count": self.held_count,
            "created_at": self.created_at,
            "idempotent_replay": self.idempotent_replay,
        }


@dataclass(frozen=True)
class AuditExportManifest:
    """原子 JSON 审计导出清单与文件校验摘要。"""

    export_path: str
    entry_count: int
    ticket_count: int
    bundle_sha256: str
    exported_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "export_path": self.export_path,
            "entry_count": self.entry_count,
            "ticket_count": self.ticket_count,
            "bundle_sha256": self.bundle_sha256,
            "exported_at": self.exported_at,
        }
