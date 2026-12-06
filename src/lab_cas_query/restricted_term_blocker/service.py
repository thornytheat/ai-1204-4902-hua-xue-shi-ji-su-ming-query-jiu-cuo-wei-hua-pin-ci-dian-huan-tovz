"""M5 易制毒/剧毒管控拦截与 OOD 拒识公开服务。"""

from __future__ import annotations

from typing import Mapping, Sequence

from lab_cas_query.cas_synonym_cluster.contracts import CasResolutionResult
from lab_cas_query.hazard_dict_release.contracts import HazardRuleEntry, LexiconRelease
from lab_cas_query.purity_slot_binder.contracts import PurityBindingResult

from .contracts import BlockDecision, CalibrationSummary, RuleConflictReport
from .precursor_rule_arbiter import (
    BLOCKING_ACTIONS,
    arbitrate_control_rules,
    compute_expected_calibration_error,
    evaluate_ood_guard,
    fit_temperature_scaler,
)


class RestrictedTermBlockerService:
    """基于当前激活危化品词典执行管控规则显式裁决与 OOD 未知化学词拒识。"""

    def __init__(
        self,
        temperature: float = 1.65,
        ood_energy_threshold: float = -1.45,
        ood_similarity_floor: float = 0.28,
        action_ranks: Mapping[str, int] | None = None,
    ) -> None:
        self.temperature = float(temperature)
        self.ood_energy_threshold = float(ood_energy_threshold)
        self.ood_similarity_floor = float(ood_similarity_floor)
        self.action_ranks = dict(action_ranks) if action_ranks else None

    def arbitrate_rules(
        self,
        rules: Sequence[HazardRuleEntry],
    ) -> tuple[HazardRuleEntry | None, RuleConflictReport]:
        """独立执行多规则显式优先级裁决并输出冲突明细。"""
        return arbitrate_control_rules(rules, action_ranks=self.action_ranks)

    def calibrate_temperature(
        self,
        logits_batch: Sequence[Sequence[float]],
        true_labels: Sequence[int],
        num_bins: int = 10,
    ) -> CalibrationSummary:
        """在验证集上拟合温度缩放系数并返回校准前后 ECE 对比。"""
        return fit_temperature_scaler(logits_batch, true_labels, num_bins=num_bins)

    def measure_ece(
        self,
        logits_batch: Sequence[Sequence[float]],
        true_labels: Sequence[int],
        temperature: float = 1.0,
    ) -> float:
        return compute_expected_calibration_error(logits_batch, true_labels, temperature=temperature)

    def evaluate_query(
        self,
        resolution: CasResolutionResult,
        release: LexiconRelease,
        purity_binding: PurityBindingResult | None = None,
        candidate_logits: Sequence[float] | None = None,
    ) -> BlockDecision:
        """对归约后的化学实体结合激活词典规则与 OOD 门限输出最终拦截/放行决策。"""
        logits = (
            tuple(float(x) for x in candidate_logits)
            if candidate_logits is not None
            else (purity_binding.fusion_metrics.raw_logits if purity_binding else (0.0,))
        )
        ood = evaluate_ood_guard(
            logits=logits,
            lexicon_similarity=resolution.best_similarity,
            resolved=resolution.resolved,
            temperature=self.temperature,
            ood_energy_threshold=self.ood_energy_threshold,
            ood_similarity_floor=self.ood_similarity_floor,
        )

        if ood.is_ood:
            _, empty_conflict = arbitrate_control_rules((), action_ranks=self.action_ranks)
            return BlockDecision(
                raw_query=resolution.raw_query,
                lexicon_version=release.version,
                lexicon_digest=release.digest,
                canonical_cas=resolution.canonical_cas,
                canonical_name=resolution.canonical_name,
                hazard_class="UNKNOWN_OOD",
                verdict_action="OOD_REJECTED",
                is_blocked=True,
                is_ood=True,
                reason=f"OOD拒识：{ood.abstain_reason}",
                conflict_report=empty_conflict,
                ood_assessment=ood,
            )

        compound_map = release.compound_by_cas()
        entry = compound_map.get(resolution.canonical_cas or "")
        rules = entry.control_rules if entry is not None else ()
        hazard_class = entry.hazard_class if entry is not None else "UNCLASSIFIED"

        winner, conflict_report = arbitrate_control_rules(rules, action_ranks=self.action_ranks)
        action = winner.action.upper() if winner is not None else "ALLOW"
        is_blocked = action in BLOCKING_ACTIONS
        reason = winner.reason if winner is not None else "词典未配置拦截规则，允许标准检索"

        return BlockDecision(
            raw_query=resolution.raw_query,
            lexicon_version=release.version,
            lexicon_digest=release.digest,
            canonical_cas=resolution.canonical_cas,
            canonical_name=entry.canonical_name if entry is not None else resolution.canonical_name,
            hazard_class=hazard_class,
            verdict_action=action,
            is_blocked=is_blocked,
            is_ood=False,
            reason=reason,
            conflict_report=conflict_report,
            ood_assessment=ood,
        )
