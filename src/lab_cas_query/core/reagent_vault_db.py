"""SQLite WAL 持久化存储、策略配置加载与原子 JSON 导出原语。"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sqlite3
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator


DEFAULT_ACTION_RANKS: dict[str, int] = {
    "BLOCK_BAN": 500,
    "BLOCK_PRECURSOR": 400,
    "RESTRICT_LICENSE": 300,
    "REVIEW_HOLD": 200,
    "ALLOW": 100,
}

DEFAULT_GRADE_SYNONYMS: dict[str, list[str]] = {
    "AR": ["分析纯", "AR级", "A.R.", "Analytical Reagent"],
    "GR": ["优级纯", "保证试剂", "GR级", "G.R.", "Guaranteed Reagent"],
    "HPLC": ["色谱纯", "液相色谱纯", "HPLC级", "Chromatographic Grade"],
    "CP": ["化学纯", "CP级", "C.P.", "Chemically Pure"],
    "ACS": ["ACS级", "美国化学会级", "ACS Reagent"],
    "ANHYDROUS": ["无水", "超干", "Anhydrous", "Extra Dry"],
}


def canonical_sha256(payload: Any) -> str:
    """对任意可 JSON 序列化结构生成确定性 SHA-256 摘要。"""
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def atomic_write_json(target_path: str | Path, payload: Any) -> Path:
    """使用同目录临时文件 + fsync + os.replace 原子写入 JSON 文件。"""
    dest = Path(target_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", suffix=".tmp", dir=str(dest.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, dest)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
    return dest


@dataclass(frozen=True)
class PolicyConfig:
    """集中管理校准温度、OOD 门限、束搜索参数与规则动作等级。"""

    policy_version: str = "2026.06-r1"
    temperature: float = 1.65
    ood_energy_threshold: float = -1.45
    ood_similarity_floor: float = 0.28
    beam_width: int = 4
    beam_length_alpha: float = 0.72
    no_repeat_ngram_size: int = 2
    max_rewrite_clauses: int = 6
    cache_max_entries: int = 256
    purity_default_confidence_floor: float = 0.45
    rule_action_ranks: dict[str, int] = field(default_factory=lambda: dict(DEFAULT_ACTION_RANKS))
    grade_synonyms: dict[str, list[str]] = field(
        default_factory=lambda: {k: list(v) for k, v in DEFAULT_GRADE_SYNONYMS.items()}
    )

    def digest(self) -> str:
        """返回策略参数指纹，用于驱动缓存失效键。"""
        return canonical_sha256(
            {
                "policy_version": self.policy_version,
                "temperature": self.temperature,
                "ood_energy_threshold": self.ood_energy_threshold,
                "ood_similarity_floor": self.ood_similarity_floor,
                "beam_width": self.beam_width,
                "beam_length_alpha": self.beam_length_alpha,
                "no_repeat_ngram_size": self.no_repeat_ngram_size,
                "max_rewrite_clauses": self.max_rewrite_clauses,
                "purity_default_confidence_floor": self.purity_default_confidence_floor,
                "rule_action_ranks": self.rule_action_ranks,
                "grade_synonyms": self.grade_synonyms,
            }
        )


def load_policy_config(policy_path: str | Path | None = None) -> PolicyConfig:
    """从 JSON 文件加载策略配置，若未提供路径则使用默认工程参数。"""
    if policy_path is None:
        env_path = os.environ.get("LAB_CAS_POLICY_PATH")
        if env_path and Path(env_path).is_file():
            policy_path = env_path
        else:
            default_candidate = Path(__file__).resolve().parents[3] / "configs" / "cas_lexicon_policy.json"
            if default_candidate.is_file():
                policy_path = default_candidate
    if policy_path is None:
        return PolicyConfig()
    raw = json.loads(Path(policy_path).read_text(encoding="utf-8"))
    return PolicyConfig(
        policy_version=str(raw.get("policy_version", "2026.06-r1")),
        temperature=float(raw.get("temperature", 1.65)),
        ood_energy_threshold=float(raw.get("ood_energy_threshold", -1.45)),
        ood_similarity_floor=float(raw.get("ood_similarity_floor", 0.28)),
        beam_width=int(raw.get("beam_width", 4)),
        beam_length_alpha=float(raw.get("beam_length_alpha", 0.72)),
        no_repeat_ngram_size=int(raw.get("no_repeat_ngram_size", 2)),
        max_rewrite_clauses=int(raw.get("max_rewrite_clauses", 6)),
        cache_max_entries=int(raw.get("cache_max_entries", 256)),
        purity_default_confidence_floor=float(raw.get("purity_default_confidence_floor", 0.45)),
        rule_action_ranks={
            str(k): int(v) for k, v in (raw.get("rule_action_ranks") or DEFAULT_ACTION_RANKS).items()
        },
        grade_synonyms={
            str(k): [str(item) for item in v]
            for k, v in (raw.get("grade_synonyms") or DEFAULT_GRADE_SYNONYMS).items()
        },
    )


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS lexicon_releases (
    version TEXT PRIMARY KEY,
    scope TEXT NOT NULL,
    effective_from TEXT NOT NULL,
    effective_until TEXT NOT NULL,
    digest TEXT NOT NULL,
    published_by TEXT NOT NULL,
    notes TEXT NOT NULL,
    status TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS lexicon_active_pointer (
    scope TEXT PRIMARY KEY,
    active_version TEXT NOT NULL,
    previous_version TEXT,
    switched_at TEXT NOT NULL,
    switch_reason TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS rewrite_audit_ledger (
    entry_id TEXT PRIMARY KEY,
    query_id TEXT NOT NULL,
    raw_query TEXT NOT NULL,
    normalized_expression TEXT NOT NULL,
    canonical_cas TEXT,
    lexicon_version TEXT NOT NULL,
    lexicon_digest TEXT NOT NULL,
    verdict_action TEXT NOT NULL,
    is_blocked INTEGER NOT NULL,
    is_ood INTEGER NOT NULL,
    cache_hit INTEGER NOT NULL,
    conflict_count INTEGER NOT NULL,
    prev_hash TEXT NOT NULL,
    entry_hash TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    recorded_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS block_tickets (
    ticket_id TEXT PRIMARY KEY,
    entry_id TEXT NOT NULL,
    query_id TEXT NOT NULL,
    requester TEXT NOT NULL,
    raw_query TEXT NOT NULL,
    canonical_cas TEXT NOT NULL,
    canonical_name TEXT NOT NULL,
    verdict_action TEXT NOT NULL,
    winning_rule_id TEXT NOT NULL,
    lexicon_version TEXT NOT NULL,
    lexicon_digest TEXT NOT NULL,
    conflict_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    review_status TEXT NOT NULL DEFAULT 'PENDING_REVIEW',
    reviewer TEXT,
    review_note TEXT,
    reviewed_at TEXT
);

CREATE TABLE IF NOT EXISTS lexicon_revocations (
    revocation_id TEXT PRIMARY KEY,
    version TEXT NOT NULL,
    scope TEXT NOT NULL,
    reason TEXT NOT NULL,
    operator TEXT NOT NULL,
    active_version_after TEXT,
    receipt_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS block_ticket_dispositions (
    ticket_id TEXT NOT NULL,
    revocation_id TEXT NOT NULL,
    disposition TEXT NOT NULL,
    basis TEXT NOT NULL,
    review_status TEXT NOT NULL,
    decided_at TEXT NOT NULL,
    PRIMARY KEY (ticket_id, revocation_id)
);

CREATE INDEX IF NOT EXISTS idx_ledger_version ON rewrite_audit_ledger(lexicon_version);
CREATE INDEX IF NOT EXISTS idx_ticket_cas ON block_tickets(canonical_cas);
CREATE INDEX IF NOT EXISTS idx_revocation_version ON lexicon_revocations(version);
CREATE INDEX IF NOT EXISTS idx_disposition_revocation ON block_ticket_dispositions(revocation_id);
"""

# 历史库迁移：为早期缺少复核列的 block_tickets 表补齐列（新库已由 SCHEMA_SQL 建全）。
_BLOCK_TICKET_MIGRATION_COLUMNS: dict[str, str] = {
    "review_status": "ALTER TABLE block_tickets ADD COLUMN review_status TEXT NOT NULL DEFAULT 'PENDING_REVIEW'",
    "reviewer": "ALTER TABLE block_tickets ADD COLUMN reviewer TEXT",
    "review_note": "ALTER TABLE block_tickets ADD COLUMN review_note TEXT",
    "reviewed_at": "ALTER TABLE block_tickets ADD COLUMN reviewed_at TEXT",
}


class ReagentVaultDB:
    """管理危化品词典发布表与审计拦截台账的 SQLite WAL 连接池。"""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        if str(db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._mem_conn: sqlite3.Connection | None = None
        if str(db_path) == ":memory:":
            self._mem_conn = self._open_raw(":memory:")
        self.initialize()

    def _open_raw(self, target: str) -> sqlite3.Connection:
        conn = sqlite3.connect(target, timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        if target != ":memory:":
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def initialize(self) -> None:
        with self.transaction() as conn:
            conn.executescript(SCHEMA_SQL)
            existing = {
                str(row["name"])
                for row in conn.execute("PRAGMA table_info(block_tickets)").fetchall()
            }
            for column, ddl in _BLOCK_TICKET_MIGRATION_COLUMNS.items():
                if column not in existing:
                    conn.execute(ddl)

    @contextlib.contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        if self._mem_conn is not None:
            yield self._mem_conn
            return
        conn = self._open_raw(str(self.db_path))
        try:
            yield conn
        finally:
            conn.close()

    @contextlib.contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self.connection() as conn:
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def journal_mode(self) -> str:
        with self.connection() as conn:
            row = conn.execute("PRAGMA journal_mode;").fetchone()
            return str(row[0]).lower() if row else "unknown"

    def close(self) -> None:
        if self._mem_conn is not None:
            self._mem_conn.close()
            self._mem_conn = None
