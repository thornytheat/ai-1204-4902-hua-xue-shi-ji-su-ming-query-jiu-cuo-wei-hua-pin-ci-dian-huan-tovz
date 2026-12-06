"""M4 纯度与规格槽位绑定公开服务。"""

from __future__ import annotations

from typing import Mapping, Sequence

from lab_cas_query.chem_span_parser.contracts import ParsedQueryResult

from .contracts import PurityBindingResult, SlotFusionMetrics
from .slot_logsumexp_binder import (
    bind_purity_slots,
    reference_decimal_logsumexp,
    stable_logsumexp,
    stable_softmax,
)


class PuritySlotBinderService:
    """负责化学试剂纯度、等级、浓度、包装槽位绑定及极端 Logits 数值稳定融合。"""

    def __init__(self, grade_synonyms: Mapping[str, Sequence[str]] | None = None) -> None:
        self._grade_synonyms = grade_synonyms

    def bind_slots(
        self,
        parsed: ParsedQueryResult,
        candidate_logits: Sequence[float] | None = None,
    ) -> PurityBindingResult:
        """抽取并绑定规格槽位，返回稳定 LogSumExp 后验置信融合结果。"""
        return bind_purity_slots(
            parsed=parsed,
            candidate_logits=candidate_logits,
            grade_synonyms=self._grade_synonyms,
        )

    def fuse_candidate_logits(self, logits: Sequence[float]) -> SlotFusionMetrics:
        """独立运行稳定 LogSumExp + Softmax 候选分数融合。"""
        import math

        raw = tuple(float(x) for x in logits)
        log_part = stable_logsumexp(raw)
        probs = stable_softmax(raw)
        top_conf = max(probs) if probs else 0.0
        entropy = -sum(p * math.log(p) for p in probs if p > 0.0)
        is_finite = (
            math.isfinite(log_part)
            and math.isfinite(top_conf)
            and math.isfinite(entropy)
            and all(math.isfinite(p) for p in probs)
        )
        return SlotFusionMetrics(
            raw_logits=raw,
            log_partition=log_part,
            posterior_probs=probs,
            top_confidence=top_conf,
            shannon_entropy=entropy,
            is_numerically_finite=is_finite,
        )

    def verify_decimal_parity(self, logits: Sequence[float]) -> dict[str, float | bool]:
        """将稳定 LogSumExp 与 50 位 Decimal 高精度基线逐项对账。"""
        stable_val = stable_logsumexp(logits)
        ref_val = reference_decimal_logsumexp(logits, precision=50)
        abs_error = abs(stable_val - ref_val)
        return {
            "stable_logsumexp": stable_val,
            "decimal_reference": ref_val,
            "abs_error": abs_error,
            "within_tolerance": abs_error < 1e-6,
        }

    def meets_minimum_purity(
        self,
        binding: PurityBindingResult,
        required_percent: float,
    ) -> bool:
        """判断绑定结果中的纯度槽位是否满足最低实验纯度门槛。"""
        if binding.purity_min_percent is None:
            return False
        return binding.purity_min_percent >= float(required_percent)

    def summarize_spec_profile(self, binding: PurityBindingResult) -> dict[str, object]:
        """生成面向检索过滤器的结构化纯度、等级与浓度规格摘要。"""
        return {
            "grades": list(binding.grades),
            "purity_min_percent": binding.purity_min_percent,
            "concentration": binding.concentration,
            "packaging": binding.packaging,
            "slot_count": len(binding.slots),
            "top_confidence": round(binding.fusion_metrics.top_confidence, 6),
            "is_numerically_finite": binding.fusion_metrics.is_numerically_finite,
            "warning_count": len(binding.warnings),
        }
