"""M4 纯度与规格槽位绑定数据结构契约。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class PuritySpecSlot:
    """单个结构化试剂规格槽位（等级、纯度下限、浓度或包装量）。"""

    slot_type: str
    canonical_value: str
    numeric_value: float | None
    unit: str
    operator: str
    raw_text: str
    raw_start: int
    raw_end: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "slot_type": self.slot_type,
            "canonical_value": self.canonical_value,
            "numeric_value": self.numeric_value,
            "unit": self.unit,
            "operator": self.operator,
            "raw_text": self.raw_text,
            "raw_start": self.raw_start,
            "raw_end": self.raw_end,
        }


@dataclass(frozen=True)
class SlotFusionMetrics:
    """基于稳定 LogSumExp 的槽位候选置信度融合指标。"""

    raw_logits: tuple[float, ...]
    log_partition: float
    posterior_probs: tuple[float, ...]
    top_confidence: float
    shannon_entropy: float
    is_numerically_finite: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw_logits": [round(x, 6) for x in self.raw_logits],
            "log_partition": round(self.log_partition, 8),
            "posterior_probs": [round(p, 8) for p in self.posterior_probs],
            "top_confidence": round(self.top_confidence, 8),
            "shannon_entropy": round(self.shannon_entropy, 8),
            "is_numerically_finite": self.is_numerically_finite,
        }


@dataclass(frozen=True)
class BoundSlotEvidence:
    """槽位与主试剂实体间的绑定距离与打分明细。"""

    slot_type: str
    canonical_value: str
    char_distance: int
    attachment_logit: float
    attachment_prob: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "slot_type": self.slot_type,
            "canonical_value": self.canonical_value,
            "char_distance": self.char_distance,
            "attachment_logit": round(self.attachment_logit, 6),
            "attachment_prob": round(self.attachment_prob, 6),
        }


@dataclass(frozen=True)
class PurityBindingResult:
    """查询的完整纯度、规格、浓度槽位绑定结果。"""

    raw_query: str
    grades: tuple[str, ...]
    purity_min_percent: float | None
    concentration: str | None
    packaging: str | None
    slots: tuple[PuritySpecSlot, ...]
    evidence: tuple[BoundSlotEvidence, ...]
    fusion_metrics: SlotFusionMetrics
    warnings: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw_query": self.raw_query,
            "grades": list(self.grades),
            "purity_min_percent": self.purity_min_percent,
            "concentration": self.concentration,
            "packaging": self.packaging,
            "slots": [s.to_dict() for s in self.slots],
            "evidence": [e.to_dict() for e in self.evidence],
            "fusion_metrics": self.fusion_metrics.to_dict(),
            "warnings": list(self.warnings),
        }
