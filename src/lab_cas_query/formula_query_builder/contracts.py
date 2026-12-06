"""M6 化学查询改写表达式构造与指纹缓存数据结构契约。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class BeamCandidate:
    """束搜索解码过程中保留的一条候选改写子句序列及其长度归一得分。"""

    clauses: tuple[str, ...]
    raw_log_score: float
    normalized_score: float
    length_penalty: float
    blocked_repetitions: int

    def to_expression(self) -> str:
        return " AND ".join(self.clauses)

    def to_dict(self) -> dict[str, Any]:
        return {
            "expression": self.to_expression(),
            "clauses": list(self.clauses),
            "raw_log_score": round(self.raw_log_score, 6),
            "normalized_score": round(self.normalized_score, 6),
            "length_penalty": round(self.length_penalty, 6),
            "blocked_repetitions": self.blocked_repetitions,
        }


@dataclass(frozen=True)
class BioDecodeResult:
    """带合法转移掩码的化学实体序列标注解码结果。"""

    tokens: tuple[str, ...]
    tags: tuple[str, ...]
    total_score: float
    illegal_transition_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "tokens": list(self.tokens),
            "tags": list(self.tags),
            "total_score": round(self.total_score, 6),
            "illegal_transition_count": self.illegal_transition_count,
        }


@dataclass(frozen=True)
class CacheProbeStats:
    """改写缓存命中、失效与当前指纹统计。"""

    cache_hit: bool
    cache_key: str
    lexicon_version: str
    lexicon_digest: str
    policy_digest: str
    invalidated_stale_entries: int
    active_cache_size: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "cache_hit": self.cache_hit,
            "cache_key": self.cache_key,
            "lexicon_version": self.lexicon_version,
            "lexicon_digest": self.lexicon_digest,
            "policy_digest": self.policy_digest,
            "invalidated_stale_entries": self.invalidated_stale_entries,
            "active_cache_size": self.active_cache_size,
        }


@dataclass(frozen=True)
class RewriteExpressionResult:
    """最终归一化 CAS 检索表达式（或禁搜/OOD 拦截占位表达式）。"""

    raw_query: str
    normalized_expression: str
    canonical_cas: str | None
    canonical_name: str | None
    verdict_action: str
    is_blocked: bool
    is_ood: bool
    lexicon_version: str
    lexicon_digest: str
    selected_beam: BeamCandidate
    alternative_beams: tuple[BeamCandidate, ...]
    bio_sequence: BioDecodeResult
    cache_stats: CacheProbeStats
    dag_topology: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw_query": self.raw_query,
            "normalized_expression": self.normalized_expression,
            "canonical_cas": self.canonical_cas,
            "canonical_name": self.canonical_name,
            "verdict_action": self.verdict_action,
            "is_blocked": self.is_blocked,
            "is_ood": self.is_ood,
            "lexicon_version": self.lexicon_version,
            "lexicon_digest": self.lexicon_digest,
            "selected_beam": self.selected_beam.to_dict(),
            "alternative_beams": [b.to_dict() for b in self.alternative_beams],
            "bio_sequence": self.bio_sequence.to_dict(),
            "cache_stats": self.cache_stats.to_dict(),
            "dag_topology": list(self.dag_topology),
        }
