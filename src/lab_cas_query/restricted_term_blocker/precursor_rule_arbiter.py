"""易制毒/剧毒管控规则显式优先级裁决与温度校准 OOD 拒识引擎。"""

from __future__ import annotations

import math
from typing import Mapping, Sequence

from lab_cas_query.hazard_dict_release.contracts import HazardRuleEntry

from .contracts import (
    CalibrationSummary,
    OodAssessment,
    RuleConflictItem,
    RuleConflictReport,
)

DEFAULT_ACTION_RANKS: dict[str, int] = {
    "BLOCK_BAN": 500,
    "BLOCK_PRECURSOR": 400,
    "RESTRICT_LICENSE": 300,
    "REVIEW_HOLD": 200,
    "ALLOW": 100,
}

BLOCKING_ACTIONS = {"BLOCK_BAN", "BLOCK_PRECURSOR"}


def _safe_logsumexp(values: Sequence[float]) -> float:
    if not values:
        return 0.0
    max_v = max(values)
    acc = sum(math.exp(v - max_v) for v in values if (v - max_v) > -745.0)
    return max_v + math.log(acc) if acc > 0.0 else max_v


def _safe_softmax(values: Sequence[float]) -> tuple[float, ...]:
    if not values:
        return ()
    lse = _safe_logsumexp(values)
    probs = [0.0 if (v - lse) < -745.0 else math.exp(v - lse) for v in values]
    total = sum(probs)
    if total <= 0.0:
        return tuple(1.0 / len(values) for _ in values)
    return tuple(p / total for p in probs)


def arbitrate_control_rules(
    rules: Sequence[HazardRuleEntry],
    action_ranks: Mapping[str, int] | None = None,
) -> tuple[HazardRuleEntry | None, RuleConflictReport]:
    """按显式全序键 (-action_rank, -priority, rule_id) 裁决多规则碰撞并生成冲突报告。"""
    ranks = dict(DEFAULT_ACTION_RANKS)
    if action_ranks:
        ranks.update({str(k).upper(): int(v) for k, v in action_ranks.items()})

    if not rules:
        return (
            None,
            RuleConflictReport(
                conflict_detected=False,
                matched_rule_count=0,
                winning_rule_id="R-DEFAULT-ALLOW",
                winning_action="ALLOW",
                winning_priority=0,
                winning_rank=ranks.get("ALLOW", 100),
                resolution_basis="NO_CONTROL_RULE_MATCHED",
                overridden_rules=(),
            ),
        )

    def sort_key(entry: HazardRuleEntry) -> tuple[int, int, str]:
        act_rank = ranks.get(entry.action.upper(), 0)
        return (-act_rank, -int(entry.priority), entry.rule_id)

    ordered = sorted(rules, key=sort_key)
    winner = ordered[0]
    winner_rank = ranks.get(winner.action.upper(), 0)

    overridden: list[RuleConflictItem] = []
    for loser in ordered[1:]:
        overridden.append(
            RuleConflictItem(
                rule_id=loser.rule_id,
                action=loser.action.upper(),
                priority=loser.priority,
                action_rank=ranks.get(loser.action.upper(), 0),
                category=loser.category,
                reason=loser.reason,
            )
        )

    distinct_actions = {entry.action.upper() for entry in ordered}
    conflict_detected = len(ordered) > 1 and (len(distinct_actions) > 1 or ordered[0].priority != ordered[1].priority)
    basis = (
        f"EXPLICIT_RANK_PRIORITY(rank={winner_rank},priority={winner.priority},rule_id={winner.rule_id})"
        if len(ordered) > 1
        else f"SINGLE_RULE({winner.rule_id})"
    )

    return (
        winner,
        RuleConflictReport(
            conflict_detected=conflict_detected,
            matched_rule_count=len(ordered),
            winning_rule_id=winner.rule_id,
            winning_action=winner.action.upper(),
            winning_priority=winner.priority,
            winning_rank=winner_rank,
            resolution_basis=basis,
            overridden_rules=tuple(overridden),
        ),
    )


def temperature_scale_logits(logits: Sequence[float], temperature: float) -> tuple[float, ...]:
    """对原始模型打分执行温度缩放 softmax(logits / T)。"""
    safe_temp = max(1e-3, float(temperature))
    scaled = [float(x) / safe_temp for x in logits]
    return _safe_softmax(scaled)


def compute_energy_ood_score(logits: Sequence[float], temperature: float) -> float:
    """计算自由能 OOD 分数 E(x) = -T * logsumexp(logits / T)；数值越大越偏离分布。"""
    if not logits:
        return 0.0
    safe_temp = max(1e-3, float(temperature))
    scaled = [float(x) / safe_temp for x in logits]
    return -safe_temp * _safe_logsumexp(scaled)


def compute_expected_calibration_error(
    logits_batch: Sequence[Sequence[float]],
    true_labels: Sequence[int],
    temperature: float = 1.0,
    num_bins: int = 10,
) -> float:
    """计算期望校准误差 ECE，衡量预测置信度与真实命中率之间的偏差。"""
    if not logits_batch or len(logits_batch) != len(true_labels):
        return 0.0
    bin_counts = [0] * num_bins
    bin_conf_sums = [0.0] * num_bins
    bin_acc_sums = [0.0] * num_bins
    n = len(logits_batch)

    for logits, label in zip(logits_batch, true_labels):
        probs = temperature_scale_logits(logits, temperature)
        if not probs:
            continue
        pred_idx = max(range(len(probs)), key=lambda i: probs[i])
        conf = probs[pred_idx]
        acc = 1.0 if pred_idx == label else 0.0
        bin_idx = min(num_bins - 1, int(conf * num_bins))
        bin_counts[bin_idx] += 1
        bin_conf_sums[bin_idx] += conf
        bin_acc_sums[bin_idx] += acc

    ece = 0.0
    for idx in range(num_bins):
        if bin_counts[idx] == 0:
            continue
        avg_conf = bin_conf_sums[idx] / bin_counts[idx]
        avg_acc = bin_acc_sums[idx] / bin_counts[idx]
        ece += (bin_counts[idx] / n) * abs(avg_acc - avg_conf)
    return ece


def fit_temperature_scaler(
    logits_batch: Sequence[Sequence[float]],
    true_labels: Sequence[int],
    num_bins: int = 10,
) -> CalibrationSummary:
    """在验证集上通过确定性网格搜索最小化 NLL 与 ECE 拟合最优温度 T。"""
    uncal_ece = compute_expected_calibration_error(logits_batch, true_labels, temperature=1.0, num_bins=num_bins)
    if not logits_batch or len(logits_batch) != len(true_labels):
        return CalibrationSummary(
            fitted_temperature=1.0,
            uncalibrated_ece=uncal_ece,
            calibrated_ece=uncal_ece,
            ece_reduction=0.0,
            sample_count=0,
        )

    def nll_for(temp: float) -> float:
        total = 0.0
        for logits, label in zip(logits_batch, true_labels):
            probs = temperature_scale_logits(logits, temp)
            p = max(1e-12, probs[label]) if 0 <= label < len(probs) else 1e-12
            total -= math.log(p)
        return total / len(logits_batch)

    best_temp = 1.0
    best_obj = (nll_for(1.0), uncal_ece)
    for step in range(5, 501):
        cand_temp = step * 0.05
        cand_nll = nll_for(cand_temp)
        cand_ece = compute_expected_calibration_error(
            logits_batch, true_labels, temperature=cand_temp, num_bins=num_bins
        )
        obj = (round(cand_nll, 8), round(cand_ece, 8))
        if obj < best_obj:
            best_obj = obj
            best_temp = cand_temp

    cal_ece = compute_expected_calibration_error(
        logits_batch, true_labels, temperature=best_temp, num_bins=num_bins
    )
    return CalibrationSummary(
        fitted_temperature=best_temp,
        uncalibrated_ece=uncal_ece,
        calibrated_ece=cal_ece,
        ece_reduction=uncal_ece - cal_ece,
        sample_count=len(logits_batch),
    )


def evaluate_ood_guard(
    logits: Sequence[float],
    lexicon_similarity: float,
    resolved: bool,
    temperature: float,
    ood_energy_threshold: float,
    ood_similarity_floor: float,
) -> OodAssessment:
    """结合温度缩放置信度、自由能门限与词典语义相似度执行 OOD 未知别名拒识。"""
    effective_logits = tuple(float(x) for x in logits) if logits else (0.0,)
    raw_probs = _safe_softmax(effective_logits)
    cal_probs = temperature_scale_logits(effective_logits, temperature)
    uncal_conf = max(raw_probs) if raw_probs else 0.0
    cal_conf = max(cal_probs) if cal_probs else 0.0
    energy = compute_energy_ood_score(effective_logits, temperature)

    reasons: list[str] = []
    if not resolved:
        reasons.append("UNRESOLVED_CHEMICAL_ENTITY")
    if lexicon_similarity < ood_similarity_floor:
        reasons.append(f"LOW_LEXICON_SIMILARITY({lexicon_similarity:.3f}<{ood_similarity_floor:.3f})")
    if not resolved and energy > ood_energy_threshold:
        reasons.append(f"HIGH_OOD_ENERGY({energy:.3f}>{ood_energy_threshold:.3f})")
    elif resolved and energy > ood_energy_threshold and lexicon_similarity < 0.72:
        reasons.append(f"AMBIGUOUS_OOD_ENERGY({energy:.3f}>{ood_energy_threshold:.3f})")

    is_ood = bool(reasons)
    abstain_reason = "|".join(reasons) if reasons else "IN_DISTRIBUTION"
    return OodAssessment(
        temperature=temperature,
        uncalibrated_confidence=uncal_conf,
        calibrated_confidence=cal_conf,
        energy_score=energy,
        lexicon_similarity=lexicon_similarity,
        is_ood=is_ood,
        abstain_reason=abstain_reason,
    )
