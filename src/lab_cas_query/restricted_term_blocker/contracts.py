"""M5 危化品管控裁决、规则冲突报告与 OOD 校准数据结构契约。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class RuleConflictItem:
    """被更高优先级规则覆盖的次级管控规则明细。"""

    rule_id: str
    action: str
    priority: int
    action_rank: int
    category: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "action": self.action,
            "priority": self.priority,
            "action_rank": self.action_rank,
            "category": self.category,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class RuleConflictReport:
    """多条规则命中同一化学实体时的显式裁决与冲突记录。"""

    conflict_detected: bool
    matched_rule_count: int
    winning_rule_id: str
    winning_action: str
    winning_priority: int
    winning_rank: int
    resolution_basis: str
    overridden_rules: tuple[RuleConflictItem, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "conflict_detected": self.conflict_detected,
            "matched_rule_count": self.matched_rule_count,
            "winning_rule_id": self.winning_rule_id,
            "winning_action": self.winning_action,
            "winning_priority": self.winning_priority,
            "winning_rank": self.winning_rank,
            "resolution_basis": self.resolution_basis,
            "overridden_rules": [item.to_dict() for item in self.overridden_rules],
        }


@dataclass(frozen=True)
class OodAssessment:
    """温度缩放校准概率与能量/相似度 OOD 拒识评估结果。"""

    temperature: float
    uncalibrated_confidence: float
    calibrated_confidence: float
    energy_score: float
    lexicon_similarity: float
    is_ood: bool
    abstain_reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "temperature": round(self.temperature, 6),
            "uncalibrated_confidence": round(self.uncalibrated_confidence, 6),
            "calibrated_confidence": round(self.calibrated_confidence, 6),
            "energy_score": round(self.energy_score, 6),
            "lexicon_similarity": round(self.lexicon_similarity, 6),
            "is_ood": self.is_ood,
            "abstain_reason": self.abstain_reason,
        }


@dataclass(frozen=True)
class CalibrationSummary:
    """验证集温度缩放校准前后 ECE 对账指标。"""

    fitted_temperature: float
    uncalibrated_ece: float
    calibrated_ece: float
    ece_reduction: float
    sample_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "fitted_temperature": round(self.fitted_temperature, 6),
            "uncalibrated_ece": round(self.uncalibrated_ece, 6),
            "calibrated_ece": round(self.calibrated_ece, 6),
            "ece_reduction": round(self.ece_reduction, 6),
            "sample_count": self.sample_count,
        }


@dataclass(frozen=True)
class BlockDecision:
    """单次化学试剂检索的管控裁决与易制毒拦截决策。"""

    raw_query: str
    lexicon_version: str
    lexicon_digest: str
    canonical_cas: str | None
    canonical_name: str | None
    hazard_class: str
    verdict_action: str
    is_blocked: bool
    is_ood: bool
    reason: str
    conflict_report: RuleConflictReport
    ood_assessment: OodAssessment

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw_query": self.raw_query,
            "lexicon_version": self.lexicon_version,
            "lexicon_digest": self.lexicon_digest,
            "canonical_cas": self.canonical_cas,
            "canonical_name": self.canonical_name,
            "hazard_class": self.hazard_class,
            "verdict_action": self.verdict_action,
            "is_blocked": self.is_blocked,
            "is_ood": self.is_ood,
            "reason": self.reason,
            "conflict_report": self.conflict_report.to_dict(),
            "ood_assessment": self.ood_assessment.to_dict(),
        }
