"""危化品词典半开生效窗口冲突检测、摘要签名与 SQLite WAL 持久化引擎。"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from lab_cas_query.core.reagent_vault_db import ReagentVaultDB, canonical_sha256

from .contracts import (
    EffectiveWindow,
    HazardCompoundEntry,
    LexiconRelease,
    WindowOverlapConflict,
)


def parse_utc_timestamp(ts_text: str) -> datetime:
    """将 ISO-8601 时间戳统一归一化为带 UTC 时区的 datetime 对象。"""
    cleaned = ts_text.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def format_utc_timestamp(dt: datetime) -> str:
    """统一输出标准 UTC Z 后缀 ISO-8601 字符串。"""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_now_iso() -> str:
    """返回当前 UTC 时刻的 ISO-8601 字符串。"""
    return format_utc_timestamp(datetime.now(timezone.utc))


def validate_half_open_window(effective_from: str, effective_until: str) -> EffectiveWindow:
    """校验半开区间 [effective_from, effective_until) 合法性并归一为 UTC。"""
    start_dt = parse_utc_timestamp(effective_from)
    end_dt = parse_utc_timestamp(effective_until)
    if start_dt >= end_dt:
        raise ValueError(
            f"Invalid half-open effective window: start {effective_from} must be strictly before end {effective_until}"
        )
    return EffectiveWindow(
        effective_from=format_utc_timestamp(start_dt),
        effective_until=format_utc_timestamp(end_dt),
        boundary_semantics="HALF_OPEN_[start,end)",
    )


def detect_window_overlaps(
    candidate_version: str,
    candidate_scope: str,
    candidate_window: EffectiveWindow,
    existing_releases: list[LexiconRelease],
) -> list[WindowOverlapConflict]:
    """在半开区间 [start, end) 语义下检测同作用域已发布版本的生效时间窗重叠。"""
    cand_start = parse_utc_timestamp(candidate_window.effective_from)
    cand_end = parse_utc_timestamp(candidate_window.effective_until)
    conflicts: list[WindowOverlapConflict] = []

    for release in existing_releases:
        if release.scope != candidate_scope:
            continue
        if release.version == candidate_version:
            continue
        if release.status == "REVOKED":
            continue
        ex_start = parse_utc_timestamp(release.window.effective_from)
        ex_end = parse_utc_timestamp(release.window.effective_until)
        # 半开区间 [a, b) 与 [c, d) 重叠的充要条件为 max(a, c) < min(b, d)；
        # 端点相接（如 b == c）属于连续衔接，不构成重叠冲突。
        overlap_start = max(cand_start, ex_start)
        overlap_end = min(cand_end, ex_end)
        if overlap_start < overlap_end:
            conflicts.append(
                WindowOverlapConflict(
                    candidate_version=candidate_version,
                    existing_version=release.version,
                    scope=candidate_scope,
                    overlap_start=format_utc_timestamp(overlap_start),
                    overlap_end=format_utc_timestamp(overlap_end),
                )
            )
    conflicts.sort(key=lambda item: (item.overlap_start, item.existing_version))
    return conflicts


def compute_lexicon_digest(
    version: str,
    scope: str,
    window: EffectiveWindow,
    compounds: tuple[HazardCompoundEntry, ...],
) -> str:
    """对词典内容按 CAS 与规则 ID 排序后计算确定性 SHA-256 指纹。"""
    normalized_compounds = []
    for entry in sorted(compounds, key=lambda c: c.cas):
        sorted_rules = sorted(
            (r.to_dict() for r in entry.control_rules),
            key=lambda r: (r["rule_id"], r["priority"], r["action"]),
        )
        normalized_compounds.append(
            {
                "cas": entry.cas,
                "canonical_name": entry.canonical_name,
                "iupac_name": entry.iupac_name,
                "formula": entry.formula,
                "aliases": sorted(set(entry.aliases)),
                "hazard_class": entry.hazard_class,
                "control_rules": sorted_rules,
            }
        )
    return canonical_sha256(
        {
            "version": version,
            "scope": scope,
            "effective_from": window.effective_from,
            "effective_until": window.effective_until,
            "compounds": normalized_compounds,
        }
    )


def build_release_from_payload(payload: dict[str, Any], status: str = "PUBLISHED") -> LexiconRelease:
    """将词典字典负载构造成带签名指纹与校验窗口的 LexiconRelease。"""
    version = str(payload["version"]).strip()
    scope = str(payload.get("scope", "CN-LAB-HAZARD")).strip()
    window = validate_half_open_window(
        str(payload["effective_from"]),
        str(payload["effective_until"]),
    )
    compounds = tuple(HazardCompoundEntry.from_dict(item) for item in payload.get("compounds", []))
    if not compounds:
        raise ValueError(f"Lexicon release {version} must contain at least one compound entry")
    digest = compute_lexicon_digest(version, scope, window, compounds)
    return LexiconRelease(
        version=version,
        scope=scope,
        window=window,
        digest=digest,
        published_by=str(payload.get("published_by", "system")).strip(),
        notes=str(payload.get("notes", "")).strip(),
        status=status,
        compounds=compounds,
        created_at=str(payload.get("created_at") or utc_now_iso()),
    )


class LexiconReleaseRepository:
    """面向 SQLite WAL 的词典版本与生效指针仓储。"""

    def __init__(self, db: ReagentVaultDB) -> None:
        self.db = db

    def save_release(self, release: LexiconRelease) -> None:
        payload_json = json.dumps(release.to_dict(), ensure_ascii=False, sort_keys=True)
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO lexicon_releases (
                    version, scope, effective_from, effective_until, digest,
                    published_by, notes, status, payload_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    release.version,
                    release.scope,
                    release.window.effective_from,
                    release.window.effective_until,
                    release.digest,
                    release.published_by,
                    release.notes,
                    release.status,
                    payload_json,
                    release.created_at,
                ),
            )

    def _row_to_release(self, row: Any) -> LexiconRelease:
        payload = json.loads(row["payload_json"])
        compounds = tuple(HazardCompoundEntry.from_dict(item) for item in payload.get("compounds", []))
        return LexiconRelease(
            version=str(row["version"]),
            scope=str(row["scope"]),
            window=EffectiveWindow(
                effective_from=str(row["effective_from"]),
                effective_until=str(row["effective_until"]),
            ),
            digest=str(row["digest"]),
            published_by=str(row["published_by"]),
            notes=str(row["notes"]),
            status=str(row["status"]),
            compounds=compounds,
            created_at=str(row["created_at"]),
        )

    def get_release(self, version: str) -> LexiconRelease | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM lexicon_releases WHERE version = ?",
                (version,),
            ).fetchone()
            return self._row_to_release(row) if row is not None else None

    def list_releases(self, scope: str | None = None) -> list[LexiconRelease]:
        with self.db.connection() as conn:
            if scope:
                rows = conn.execute(
                    "SELECT * FROM lexicon_releases WHERE scope = ? ORDER BY effective_from ASC, version ASC",
                    (scope,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM lexicon_releases ORDER BY scope ASC, effective_from ASC, version ASC"
                ).fetchall()
            return [self._row_to_release(row) for row in rows]

    def get_active_pointer(self, scope: str) -> dict[str, str | None] | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT scope, active_version, previous_version, switched_at, switch_reason "
                "FROM lexicon_active_pointer WHERE scope = ?",
                (scope,),
            ).fetchone()
            if row is None:
                return None
            return {
                "scope": str(row["scope"]),
                "active_version": str(row["active_version"]),
                "previous_version": str(row["previous_version"]) if row["previous_version"] else None,
                "switched_at": str(row["switched_at"]),
                "switch_reason": str(row["switch_reason"]),
            }

    def set_active_pointer(
        self,
        scope: str,
        active_version: str,
        previous_version: str | None,
        reason: str,
    ) -> str:
        switched_at = utc_now_iso()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO lexicon_active_pointer (
                    scope, active_version, previous_version, switched_at, switch_reason
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(scope) DO UPDATE SET
                    active_version = excluded.active_version,
                    previous_version = excluded.previous_version,
                    switched_at = excluded.switched_at,
                    switch_reason = excluded.switch_reason
                """,
                (scope, active_version, previous_version, switched_at, reason),
            )
            conn.execute(
                "UPDATE lexicon_releases SET status = CASE WHEN version = ? THEN 'ACTIVE' ELSE 'PUBLISHED' END "
                "WHERE scope = ? AND status != 'REVOKED'",
                (active_version, scope),
            )
        return switched_at
