"""危化品词典撤销变更流水与历史拦截单去向裁定的 SQLite WAL 持久化引擎。

单个事务内原子完成：撤销单号幂等校验 -> 词典状态置为 REVOKED ->
生效指针安全切换（失败整体回滚保留上一版）-> 历史拦截单逐单放行/挂起
裁定落盘 -> 撤销回执写入变更流水。同一撤销单号重试不重复写入。
"""

from __future__ import annotations

import json
from typing import Any

from lab_cas_query.core.reagent_vault_db import ReagentVaultDB
from lab_cas_query.hazard_dict_release.contracts import LexiconRelease
from lab_cas_query.hazard_dict_release.lexicon_release_engine import LexiconReleaseRepository

from .audit_ledger_store import _utc_now
from .contracts import (
    DISPOSITION_RELEASED,
    LexiconRevocationReceipt,
    TicketDisposition,
)
from .revocation_adjudicator import adjudicate_ticket


class LexiconRevocationStore:
    """面向 SQLite WAL 的词典撤销变更流水与拦截单去向裁定仓储。"""

    def __init__(self, db: ReagentVaultDB) -> None:
        self.db = db
        self._releases = LexiconReleaseRepository(db)

    @staticmethod
    def _receipt_from_dict(data: dict[str, Any], idempotent_replay: bool) -> LexiconRevocationReceipt:
        return LexiconRevocationReceipt(
            revocation_id=str(data["revocation_id"]),
            version=str(data["version"]),
            scope=str(data["scope"]),
            digest=str(data["digest"]),
            reason=str(data["reason"]),
            operator=str(data["operator"]),
            status=str(data["status"]),
            active_version_after=data.get("active_version_after"),
            dispositions=tuple(
                TicketDisposition(
                    ticket_id=str(d["ticket_id"]),
                    revocation_id=str(d["revocation_id"]),
                    canonical_cas=str(d["canonical_cas"]),
                    canonical_name=str(d["canonical_name"]),
                    review_status=str(d["review_status"]),
                    disposition=str(d["disposition"]),
                    basis=str(d["basis"]),
                    decided_at=str(d["decided_at"]),
                )
                for d in data.get("dispositions", [])
            ),
            released_count=int(data.get("released_count", 0)),
            held_count=int(data.get("held_count", 0)),
            created_at=str(data["created_at"]),
            idempotent_replay=idempotent_replay,
        )

    def get_revocation(self, revocation_id: str) -> LexiconRevocationReceipt | None:
        """按撤销单号读取变更流水中的撤销回执。"""
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT receipt_json FROM lexicon_revocations WHERE revocation_id = ?",
                (revocation_id,),
            ).fetchone()
        if row is None:
            return None
        return self._receipt_from_dict(json.loads(row["receipt_json"]), idempotent_replay=False)

    def list_revocations(self, version: str | None = None) -> list[LexiconRevocationReceipt]:
        """列出撤销变更流水（可按词典版本过滤），供审计对账。"""
        with self.db.connection() as conn:
            if version:
                rows = conn.execute(
                    "SELECT receipt_json FROM lexicon_revocations WHERE version = ? ORDER BY rowid ASC",
                    (version,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT receipt_json FROM lexicon_revocations ORDER BY rowid ASC"
                ).fetchall()
        return [self._receipt_from_dict(json.loads(r["receipt_json"]), idempotent_replay=False) for r in rows]

    def _load_release_row(self, conn: Any, version: str) -> Any:
        return conn.execute(
            "SELECT version, scope, digest, status FROM lexicon_releases WHERE version = ?",
            (version,),
        ).fetchone()

    def revoke_release(
        self,
        version: str,
        revocation_id: str,
        reason: str,
        operator: str,
        replacement_version: str | None = None,
    ) -> LexiconRevocationReceipt:
        """撤销指定词典版本并逐单裁定其历史拦截单去向，返回持久化回执。

        - 同一 `revocation_id` 重试直接返回已存回执，不重复写入变更流水；
        - 被撤销版本为当前生效版时原子切换至替代版本，替代版本缺失或本身
          已撤销则整体回滚，保留原生效版本；
        - 被撤销版本若是回切指针的上一版本，则清空该指针，阻断连续回退
          切回已知错版。
        """
        rid = str(revocation_id).strip()
        if not rid:
            raise ValueError("revocation_id must be a non-empty revocation order number")

        # 快速幂等路径：撤销单号已存在则不产生任何写入
        existing = self.get_revocation(rid)
        if existing is not None:
            if existing.version != version:
                raise ValueError(
                    f"Revocation id {rid} already consumed by version {existing.version}, "
                    f"cannot reuse for {version}"
                )
            return self._receipt_from_dict(existing.to_dict(), idempotent_replay=True)

        target = self._releases.get_release(version)
        if target is None:
            raise KeyError(f"Lexicon version not found: {version}")
        if target.status == "REVOKED":
            raise ValueError(f"Lexicon version {version} is already REVOKED")

        pointer = self._releases.get_active_pointer(target.scope)
        is_active = bool(pointer and pointer.get("active_version") == version)

        # 解析撤销后生效版本（仅当被撤销版为当前生效版时才需要切换）
        active_after: str | None = pointer["active_version"] if pointer else None
        if is_active:
            candidate = replacement_version or (pointer.get("previous_version") if pointer else None)
            if not candidate:
                raise ValueError(
                    f"Cannot revoke active lexicon {version}: no replacement version available; "
                    "keeping it active"
                )
            replacement = self._releases.get_release(str(candidate))
            if replacement is None:
                raise KeyError(f"Replacement lexicon version not found: {candidate}")
            if replacement.status == "REVOKED":
                raise ValueError(
                    f"Replacement lexicon {candidate} is REVOKED; keeping {version} active"
                )
            active_after = replacement.version

        # 裁定所依据的「现行词典」为撤销完成后生效的版本
        active_release_after: LexiconRelease | None = (
            self._releases.get_release(active_after) if active_after else None
        )

        # 读取被撤销版本签发的全部历史拦截单及其复核状态
        with self.db.connection() as conn:
            ticket_rows = conn.execute(
                "SELECT ticket_id, canonical_cas, canonical_name, review_status "
                "FROM block_tickets WHERE lexicon_version = ? ORDER BY rowid ASC",
                (version,),
            ).fetchall()

        decided_at = _utc_now()
        dispositions: list[TicketDisposition] = []
        for row in ticket_rows:
            disposition, basis = adjudicate_ticket(
                canonical_cas=str(row["canonical_cas"]),
                review_status=str(row["review_status"]),
                active_release=active_release_after,
            )
            dispositions.append(
                TicketDisposition(
                    ticket_id=str(row["ticket_id"]),
                    revocation_id=rid,
                    canonical_cas=str(row["canonical_cas"]),
                    canonical_name=str(row["canonical_name"]),
                    review_status=str(row["review_status"]),
                    disposition=disposition,
                    basis=basis,
                    decided_at=decided_at,
                )
            )

        released_count = sum(1 for d in dispositions if d.disposition == DISPOSITION_RELEASED)
        receipt = LexiconRevocationReceipt(
            revocation_id=rid,
            version=target.version,
            scope=target.scope,
            digest=target.digest,
            reason=str(reason),
            operator=str(operator),
            status="REVOKED",
            active_version_after=active_after,
            dispositions=tuple(dispositions),
            released_count=released_count,
            held_count=len(dispositions) - released_count,
            created_at=decided_at,
            idempotent_replay=False,
        )
        receipt_json = json.dumps(receipt.to_dict(), ensure_ascii=False, sort_keys=True)

        replayed: LexiconRevocationReceipt | None = None
        with self.db.transaction() as conn:
            # 事务内二次幂等校验：并发下同号撤销仅首个写入生效
            raced = conn.execute(
                "SELECT receipt_json FROM lexicon_revocations WHERE revocation_id = ?",
                (rid,),
            ).fetchone()
            if raced is not None:
                raced_receipt = self._receipt_from_dict(json.loads(raced["receipt_json"]), idempotent_replay=True)
                if raced_receipt.version != version:
                    raise ValueError(
                        f"Revocation id {rid} already consumed by version {raced_receipt.version}, "
                        f"cannot reuse for {version}"
                    )
                replayed = raced_receipt
            else:
                # 1) 置为已撤销（REVOKED 状态此后不可逆，禁止再被切版启用）
                conn.execute(
                    "UPDATE lexicon_releases SET status = 'REVOKED' WHERE version = ?",
                    (version,),
                )
                # 2) 生效指针安全切换或清理回切目标
                if is_active and active_after is not None:
                    prev = pointer.get("previous_version") if pointer else None
                    new_previous = prev if prev and prev not in (version, active_after) else None
                    if new_previous:
                        prev_row = self._load_release_row(conn, new_previous)
                        if prev_row is None or str(prev_row["status"]) == "REVOKED":
                            new_previous = None
                    conn.execute(
                        """
                        UPDATE lexicon_active_pointer
                        SET active_version = ?, previous_version = ?, switched_at = ?, switch_reason = ?
                        WHERE scope = ?
                        """,
                        (
                            active_after,
                            new_previous,
                            decided_at,
                            f"revoke:{rid}",
                            target.scope,
                        ),
                    )
                    conn.execute(
                        "UPDATE lexicon_releases SET status = CASE WHEN version = ? THEN 'ACTIVE' "
                        "ELSE 'PUBLISHED' END WHERE scope = ? AND status != 'REVOKED'",
                        (active_after, target.scope),
                    )
                elif pointer and pointer.get("previous_version") == version:
                    conn.execute(
                        "UPDATE lexicon_active_pointer SET previous_version = NULL WHERE scope = ?",
                        (target.scope,),
                    )
                # 3) 历史拦截单去向逐单落盘（INSERT OR IGNORE 兜底幂等）
                for item in dispositions:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO block_ticket_dispositions (
                            ticket_id, revocation_id, disposition, basis, review_status, decided_at
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            item.ticket_id,
                            item.revocation_id,
                            item.disposition,
                            item.basis,
                            item.review_status,
                            item.decided_at,
                        ),
                    )
                # 4) 撤销回执写入变更流水
                conn.execute(
                    """
                    INSERT INTO lexicon_revocations (
                        revocation_id, version, scope, reason, operator,
                        active_version_after, receipt_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rid,
                        target.version,
                        target.scope,
                        str(reason),
                        str(operator),
                        active_after,
                        receipt_json,
                        decided_at,
                    ),
                )

        return replayed if replayed is not None else receipt
