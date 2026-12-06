"""M2 化学俗名等价类与标准 CAS 代表元数据结构契约。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class AliasEdge:
    """表示两个化学名称、分子式或 CAS 编号之间的同义等价边。"""

    left_term: str
    right_term: str
    source: str = "lexicon"


@dataclass(frozen=True)
class SynonymCluster:
    """经过等价类归并后的化学同义簇与确定性代表元。"""

    cluster_id: str
    canonical_cas: str
    canonical_name: str
    formula: str
    members: tuple[str, ...]
    cas_members: tuple[str, ...]
    lexicon_version: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "cluster_id": self.cluster_id,
            "canonical_cas": self.canonical_cas,
            "canonical_name": self.canonical_name,
            "formula": self.formula,
            "members": list(self.members),
            "cas_members": list(self.cas_members),
            "lexicon_version": self.lexicon_version,
        }


@dataclass(frozen=True)
class CasCandidateScore:
    """单个候选标准 CAS 的归约评分与命中方式。"""

    canonical_cas: str
    canonical_name: str
    formula: str
    matched_token: str
    matched_alias: str
    match_method: str
    similarity: float
    cluster_id: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "canonical_cas": self.canonical_cas,
            "canonical_name": self.canonical_name,
            "formula": self.formula,
            "matched_token": self.matched_token,
            "matched_alias": self.matched_alias,
            "match_method": self.match_method,
            "similarity": round(self.similarity, 6),
            "cluster_id": self.cluster_id,
        }


@dataclass(frozen=True)
class CasResolutionResult:
    """查询经激活词典等价类归约后的最终标准 CAS 定位结果。"""

    raw_query: str
    lexicon_version: str
    lexicon_digest: str
    resolved: bool
    canonical_cas: str | None
    canonical_name: str | None
    formula: str | None
    match_method: str
    best_similarity: float
    candidates: tuple[CasCandidateScore, ...] = field(default_factory=tuple)
    unresolved_terms: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw_query": self.raw_query,
            "lexicon_version": self.lexicon_version,
            "lexicon_digest": self.lexicon_digest,
            "resolved": self.resolved,
            "canonical_cas": self.canonical_cas,
            "canonical_name": self.canonical_name,
            "formula": self.formula,
            "match_method": self.match_method,
            "best_similarity": round(self.best_similarity, 6),
            "candidates": [c.to_dict() for c in self.candidates],
            "unresolved_terms": list(self.unresolved_terms),
        }
