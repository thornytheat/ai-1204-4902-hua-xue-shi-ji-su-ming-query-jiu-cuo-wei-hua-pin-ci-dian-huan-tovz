"""试剂纯度/浓度/等级槽位抽取与数值稳定 LogSumExp 置信融合引擎。"""

from __future__ import annotations

import decimal
import math
import re
from typing import Mapping, Sequence

from lab_cas_query.chem_span_parser.contracts import ChemSpan, ParsedQueryResult, TokenKind

from .contracts import (
    BoundSlotEvidence,
    PurityBindingResult,
    PuritySpecSlot,
    SlotFusionMetrics,
)

DEFAULT_GRADE_LOOKUP: dict[str, str] = {
    "ar": "AR",
    "ar级": "AR",
    "a.r.": "AR",
    "分析纯": "AR",
    "analytical reagent": "AR",
    "gr": "GR",
    "gr级": "GR",
    "g.r.": "GR",
    "优级纯": "GR",
    "保证试剂": "GR",
    "guaranteed reagent": "GR",
    "hplc": "HPLC",
    "hplc级": "HPLC",
    "色谱纯": "HPLC",
    "液相色谱纯": "HPLC",
    "chromatographic grade": "HPLC",
    "cp": "CP",
    "cp级": "CP",
    "c.p.": "CP",
    "化学纯": "CP",
    "chemically pure": "CP",
    "acs": "ACS",
    "acs级": "ACS",
    "acs reagent": "ACS",
    "无水": "ANHYDROUS",
    "超干": "ANHYDROUS",
    "anhydrous": "ANHYDROUS",
    "extra dry": "ANHYDROUS",
}

PURITY_NUM_RE = re.compile(r"(>=|≥|>)?\s*(\d{2,3}(?:\.\d{1,3})?)%")
CONC_NUM_RE = re.compile(r"(\d+(?:\.\d+)?)\s*([μu]?mol/L|mmol/L|mM|μM|uM|mol/L|M|mg/mL|g/L|wt%|v/v%|w/v%)", re.I)
PACK_NUM_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(mL|ml|L|kg|mg|g|μL|uL)\b")


def stable_logsumexp(logits: Sequence[float]) -> float:
    """减去局部极大值 max(x) 的数值稳定 LogSumExp，避免 ±500 极端 Logits 指数溢出或下溢。"""
    if not logits:
        return float("-inf")
    finite_vals = [float(x) for x in logits if not math.isnan(x)]
    if not finite_vals:
        return float("-inf")
    max_val = max(finite_vals)
    if math.isinf(max_val):
        return max_val
    shifted_sum = 0.0
    for val in finite_vals:
        diff = val - max_val
        if diff > -745.0:
            shifted_sum += math.exp(diff)
    if shifted_sum <= 0.0:
        return max_val
    return max_val + math.log(shifted_sum)


def stable_softmax(logits: Sequence[float]) -> tuple[float, ...]:
    """基于稳定 LogSumExp 计算后验概率分布，确保概率和为 1 且无 NaN/Inf。"""
    if not logits:
        return ()
    lse = stable_logsumexp(logits)
    if math.isinf(lse):
        uniform = 1.0 / len(logits)
        return tuple(uniform for _ in logits)
    probs: list[float] = []
    for val in logits:
        diff = float(val) - lse
        probs.append(0.0 if diff < -745.0 else math.exp(diff))
    total = sum(probs)
    if total <= 0.0 or not math.isfinite(total):
        uniform = 1.0 / len(logits)
        return tuple(uniform for _ in logits)
    return tuple(p / total for p in probs)


def reference_decimal_logsumexp(logits: Sequence[float], precision: int = 50) -> float:
    """使用高精度 Decimal 算术作为参考基线，核验稳定 LogSumExp 数值误差。"""
    if not logits:
        return float("-inf")
    with decimal.localcontext() as ctx:
        ctx.prec = precision
        dec_vals = [decimal.Decimal(str(float(x))) for x in logits]
        max_dec = max(dec_vals)
        acc = decimal.Decimal(0)
        for val in dec_vals:
            diff = val - max_dec
            if diff > decimal.Decimal("-1000"):
                acc += diff.exp()
        return float(max_dec + acc.ln())


def build_grade_lookup(grade_synonyms: Mapping[str, Sequence[str]] | None = None) -> dict[str, str]:
    """合并策略配置中的试剂等级别名表。"""
    lookup = dict(DEFAULT_GRADE_LOOKUP)
    if grade_synonyms:
        for canonical, aliases in grade_synonyms.items():
            lookup[canonical.lower()] = canonical.upper()
            for alias in aliases:
                lookup[alias.strip().lower()] = canonical.upper()
    return lookup


def canonicalize_grade(text: str, grade_lookup: Mapping[str, str]) -> str:
    key = text.strip().lower()
    if key in grade_lookup:
        return grade_lookup[key]
    return text.strip().upper()


def _parse_slot_from_span(span: ChemSpan, grade_lookup: Mapping[str, str]) -> PuritySpecSlot | None:
    if span.kind == TokenKind.GRADE_MARKER:
        canonical = canonicalize_grade(span.normalized_text, grade_lookup)
        return PuritySpecSlot(
            slot_type="GRADE",
            canonical_value=canonical,
            numeric_value=None,
            unit="",
            operator="=",
            raw_text=span.raw_text,
            raw_start=span.raw_start,
            raw_end=span.raw_end,
        )
    if span.kind == TokenKind.PURITY_PERCENT:
        match = PURITY_NUM_RE.search(span.normalized_text)
        if not match:
            return None
        op_raw = match.group(1) or ">="
        op = ">=" if op_raw in {">=", "≥"} else op_raw
        val = float(match.group(2))
        if val > 100.0:
            val = 100.0
        return PuritySpecSlot(
            slot_type="PURITY",
            canonical_value=f"{op}{val:g}%",
            numeric_value=val,
            unit="%",
            operator=op,
            raw_text=span.raw_text,
            raw_start=span.raw_start,
            raw_end=span.raw_end,
        )
    if span.kind == TokenKind.CONCENTRATION:
        match = CONC_NUM_RE.search(span.normalized_text)
        if not match:
            return None
        val = float(match.group(1))
        unit = match.group(2).replace("umol/L", "μmol/L").replace("uM", "μM")
        return PuritySpecSlot(
            slot_type="CONCENTRATION",
            canonical_value=f"{val:g} {unit}",
            numeric_value=val,
            unit=unit,
            operator="=",
            raw_text=span.raw_text,
            raw_start=span.raw_start,
            raw_end=span.raw_end,
        )
    if span.kind == TokenKind.VOLUME_MASS:
        match = PACK_NUM_RE.search(span.normalized_text)
        if not match:
            return None
        val = float(match.group(1))
        unit_raw = match.group(2)
        unit = "mL" if unit_raw.lower() == "ml" else ("μL" if unit_raw.lower() == "ul" else unit_raw)
        return PuritySpecSlot(
            slot_type="PACKAGING",
            canonical_value=f"{val:g} {unit}",
            numeric_value=val,
            unit=unit,
            operator="=",
            raw_text=span.raw_text,
            raw_start=span.raw_start,
            raw_end=span.raw_end,
        )
    return None


def bind_purity_slots(
    parsed: ParsedQueryResult,
    candidate_logits: Sequence[float] | None = None,
    grade_synonyms: Mapping[str, Sequence[str]] | None = None,
) -> PurityBindingResult:
    """将纯度、等级、浓度与包装槽位绑定到试剂实体，并执行稳定 LogSumExp 置信融合。"""
    grade_lookup = build_grade_lookup(grade_synonyms)
    slots: list[PuritySpecSlot] = []
    warnings: list[str] = []

    anchor_positions = [
        (span.raw_start + span.raw_end) // 2
        for span in parsed.spans
        if span.kind in {TokenKind.CAS_NUMBER, TokenKind.GREEK_CHEM_TERM, TokenKind.CHEM_FORMULA, TokenKind.REAGENT_TERM}
    ]
    anchor_center = anchor_positions[0] if anchor_positions else 0

    for span in parsed.spans:
        slot = _parse_slot_from_span(span, grade_lookup)
        if slot is not None:
            slots.append(slot)
        elif span.kind == TokenKind.REAGENT_TERM and (
            span.normalized_text.startswith("无水") or span.normalized_text.startswith("超干")
        ):
            slots.append(
                PuritySpecSlot(
                    slot_type="GRADE",
                    canonical_value="ANHYDROUS",
                    numeric_value=None,
                    unit="",
                    operator="=",
                    raw_text=span.raw_text[:2],
                    raw_start=span.raw_start,
                    raw_end=min(span.raw_end, span.raw_start + 2),
                )
            )

    attachment_logits: list[float] = []
    distances: list[int] = []
    for slot in slots:
        slot_center = (slot.raw_start + slot.raw_end) // 2
        dist = abs(slot_center - anchor_center)
        distances.append(dist)
        base_bonus = 2.2 if slot.slot_type in {"PURITY", "GRADE"} else 1.6
        attachment_logits.append(base_bonus - 0.04 * dist)

    slot_probs = stable_softmax(attachment_logits) if attachment_logits else ()
    evidence: list[BoundSlotEvidence] = []
    for slot, dist, logit, prob in zip(slots, distances, attachment_logits, slot_probs):
        evidence.append(
            BoundSlotEvidence(
                slot_type=slot.slot_type,
                canonical_value=slot.canonical_value,
                char_distance=dist,
                attachment_logit=logit,
                attachment_prob=prob,
            )
        )

    fusion_input = tuple(float(x) for x in candidate_logits) if candidate_logits else (
        tuple(attachment_logits) if attachment_logits else (0.0,)
    )
    log_part = stable_logsumexp(fusion_input)
    post_probs = stable_softmax(fusion_input)
    top_conf = max(post_probs) if post_probs else 0.0
    entropy = -sum(p * math.log(p) for p in post_probs if p > 0.0)
    is_finite = (
        math.isfinite(log_part)
        and math.isfinite(top_conf)
        and math.isfinite(entropy)
        and all(math.isfinite(p) for p in post_probs)
    )

    grades_ordered: list[str] = []
    purity_values: list[float] = []
    concentration: str | None = None
    packaging: str | None = None
    for slot in slots:
        if slot.slot_type == "GRADE" and slot.canonical_value not in grades_ordered:
            grades_ordered.append(slot.canonical_value)
        elif slot.slot_type == "PURITY" and slot.numeric_value is not None:
            purity_values.append(slot.numeric_value)
        elif slot.slot_type == "CONCENTRATION" and concentration is None:
            concentration = slot.canonical_value
        elif slot.slot_type == "PACKAGING" and packaging is None:
            packaging = slot.canonical_value

    if len(purity_values) > 1:
        warnings.append("MULTIPLE_PURITY_VALUES_DETECTED_USING_MAX")
    purity_min = max(purity_values) if purity_values else None

    return PurityBindingResult(
        raw_query=parsed.raw_query,
        grades=tuple(grades_ordered),
        purity_min_percent=purity_min,
        concentration=concentration,
        packaging=packaging,
        slots=tuple(slots),
        evidence=tuple(evidence),
        fusion_metrics=SlotFusionMetrics(
            raw_logits=fusion_input,
            log_partition=log_part,
            posterior_probs=post_probs,
            top_confidence=top_conf,
            shannon_entropy=entropy,
            is_numerically_finite=is_finite,
        ),
        warnings=tuple(warnings),
    )
