"""束搜索防重复长度归一改写引擎与词典指纹缓存失效 DAG 控制器。"""

from __future__ import annotations

import hashlib
import json
from collections import OrderedDict
from typing import Mapping, Sequence

from lab_cas_query.cas_synonym_cluster.contracts import CasResolutionResult
from lab_cas_query.chem_span_parser.contracts import ParsedQueryResult, TokenKind
from lab_cas_query.hazard_dict_release.contracts import LexiconRelease
from lab_cas_query.purity_slot_binder.contracts import PurityBindingResult
from lab_cas_query.restricted_term_blocker.contracts import BlockDecision

from .contracts import BeamCandidate, BioDecodeResult, CacheProbeStats, RewriteExpressionResult

DEFAULT_PIPELINE_DAG: dict[str, tuple[str, ...]] = {
    "chem_span_parser": (),
    "hazard_dict_release": (),
    "cas_synonym_cluster": ("chem_span_parser", "hazard_dict_release"),
    "purity_slot_binder": ("chem_span_parser",),
    "restricted_term_blocker": ("cas_synonym_cluster", "hazard_dict_release", "purity_slot_binder"),
    "formula_query_builder": ("chem_span_parser", "cas_synonym_cluster", "purity_slot_binder", "restricted_term_blocker"),
}

BIO_TAGS: tuple[str, ...] = (
    "O",
    "B-CHEM",
    "I-CHEM",
    "B-CAS",
    "I-CAS",
    "B-PURITY",
    "I-PURITY",
    "B-GRADE",
    "I-GRADE",
    "B-CONC",
    "I-CONC",
)


def validate_pipeline_dag(dependencies: Mapping[str, Sequence[str]]) -> list[str]:
    """对多阶段查询改写依赖图执行环检测与确定性拓扑排序。"""
    state: dict[str, int] = {}
    stack: list[str] = []
    order: list[str] = []

    all_nodes = sorted(set(dependencies.keys()) | {dep for deps in dependencies.values() for dep in deps})

    def dfs(node: str) -> None:
        state[node] = 1
        stack.append(node)
        for dep in sorted(dependencies.get(node, ())):
            dep_state = state.get(dep, 0)
            if dep_state == 1:
                idx = stack.index(dep)
                cycle_path = " -> ".join(stack[idx:] + [dep])
                raise ValueError(f"Cyclic stage dependency detected: {cycle_path}")
            if dep_state == 0:
                dfs(dep)
        stack.pop()
        state[node] = 2
        order.append(node)

    for node in all_nodes:
        if state.get(node, 0) == 0:
            dfs(node)
    return order


def is_legal_bio_transition(prev_tag: str | None, next_tag: str) -> bool:
    """校验 BIO 序列标注转移合法性：禁止序列起点或 O 直接进入 I-*，禁止跨类 B-X -> I-Y。"""
    if not next_tag.startswith("I-"):
        return True
    if prev_tag is None or prev_tag == "O":
        return False
    next_entity = next_tag[2:]
    if prev_tag.startswith("B-") or prev_tag.startswith("I-"):
        return prev_tag[2:] == next_entity
    return False


def count_illegal_bio_transitions(tags: Sequence[str]) -> int:
    """统计任意标签序列中的非法 BIO 转移数量。"""
    illegal = 0
    prev: str | None = None
    for tag in tags:
        if not is_legal_bio_transition(prev, tag):
            illegal += 1
        prev = tag
    return illegal


def decode_legal_bio_sequence(
    tokens: Sequence[str],
    emission_scores: Sequence[Mapping[str, float]],
    tagset: Sequence[str] = BIO_TAGS,
) -> BioDecodeResult:
    """带硬转移掩码的 Viterbi BIO 解码，确保输出序列零非法转移。"""
    if not tokens:
        return BioDecodeResult(tokens=(), tags=(), total_score=0.0, illegal_transition_count=0)

    neg_inf = float("-inf")
    dp: list[dict[str, float]] = []
    backptr: list[dict[str, str | None]] = []

    first_dp: dict[str, float] = {}
    first_bp: dict[str, str | None] = {}
    first_emit = emission_scores[0]
    for tag in tagset:
        if is_legal_bio_transition(None, tag):
            first_dp[tag] = float(first_emit.get(tag, -10.0))
            first_bp[tag] = None
        else:
            first_dp[tag] = neg_inf
            first_bp[tag] = None
    dp.append(first_dp)
    backptr.append(first_bp)

    for step in range(1, len(tokens)):
        step_dp: dict[str, float] = {}
        step_bp: dict[str, str | None] = {}
        emit = emission_scores[step]
        prev_dp = dp[step - 1]
        for curr_tag in tagset:
            best_score = neg_inf
            best_prev: str | None = None
            curr_emit = float(emit.get(curr_tag, -10.0))
            for prev_tag in tagset:
                if prev_dp[prev_tag] == neg_inf:
                    continue
                if not is_legal_bio_transition(prev_tag, curr_tag):
                    continue
                trans_bonus = 0.25 if (prev_tag != "O" and curr_tag.startswith("I-")) else 0.0
                cand = prev_dp[prev_tag] + curr_emit + trans_bonus
                if cand > best_score:
                    best_score = cand
                    best_prev = prev_tag
            step_dp[curr_tag] = best_score
            step_bp[curr_tag] = best_prev
        dp.append(step_dp)
        backptr.append(step_bp)

    final_tag = max(tagset, key=lambda t: dp[-1][t])
    total_score = dp[-1][final_tag]
    decoded = [final_tag]
    curr = final_tag
    for step in range(len(tokens) - 1, 0, -1):
        prev_t = backptr[step][curr]
        curr = prev_t if prev_t is not None else "O"
        decoded.append(curr)
    decoded.reverse()
    return BioDecodeResult(
        tokens=tuple(tokens),
        tags=tuple(decoded),
        total_score=total_score,
        illegal_transition_count=count_illegal_bio_transitions(decoded),
    )


def wu_length_penalty(length: int, alpha: float) -> float:
    """Wu 长度惩罚系数 ((5 + L) / 6)^alpha，消除束搜索偏好极短残缺句的偏置。"""
    safe_len = max(1, length)
    return ((5.0 + safe_len) / 6.0) ** max(0.0, alpha)


def _violates_ngram_block(seq: tuple[str, ...], next_clause: str, ngram_size: int) -> bool:
    if next_clause in seq:
        return True
    if ngram_size <= 1 or len(seq) < ngram_size - 1:
        return False
    candidate_seq = seq + (next_clause,)
    new_ngram = candidate_seq[-ngram_size:]
    for idx in range(len(seq) - ngram_size + 1):
        if seq[idx:idx + ngram_size] == new_ngram:
            return True
    return False


def beam_search_rewrite_clauses(
    step_candidates: Sequence[Sequence[tuple[str, float]]],
    beam_width: int = 4,
    length_alpha: float = 0.72,
    no_repeat_ngram_size: int = 2,
    max_clauses: int = 6,
) -> list[BeamCandidate]:
    """执行带长度归一化与 n-gram 重复阻断的化学子句束搜索。"""
    if not step_candidates:
        return [
            BeamCandidate(
                clauses=(),
                raw_log_score=0.0,
                normalized_score=0.0,
                length_penalty=1.0,
                blocked_repetitions=0,
            )
        ]

    # 状态元组：(clauses, raw_score, blocked_repetitions)
    beams: list[tuple[tuple[str, ...], float, int]] = [((), 0.0, 0)]

    for options in step_candidates[:max_clauses]:
        next_beams: list[tuple[tuple[str, ...], float, int]] = []
        for seq, score, blocked_cnt in beams:
            expanded = False
            for clause, clause_score in options:
                if _violates_ngram_block(seq, clause, no_repeat_ngram_size):
                    blocked_cnt_next = blocked_cnt + 1
                    next_beams.append((seq, score, blocked_cnt_next))
                    continue
                expanded = True
                next_beams.append((seq + (clause,), score + float(clause_score), blocked_cnt))
            if not expanded and not options:
                next_beams.append((seq, score, blocked_cnt))

        # 去重相同子句序列，保留得分最高者
        deduped: dict[tuple[str, ...], tuple[float, int]] = {}
        for seq, sc, blk in next_beams:
            prev = deduped.get(seq)
            if prev is None or sc > prev[0]:
                deduped[seq] = (sc, blk)

        scored = []
        for seq, (sc, blk) in deduped.items():
            lp = wu_length_penalty(len(seq), length_alpha)
            norm_sc = sc / lp if seq else float("-inf")
            scored.append((norm_sc, len(seq), seq, sc, blk))

        scored.sort(key=lambda item: (-item[0], -item[1], item[2]))
        beams = [(seq, sc, blk) for _, _, seq, sc, blk in scored[: max(1, beam_width)]]

    results: list[BeamCandidate] = []
    for seq, raw_sc, blk in beams:
        lp = wu_length_penalty(len(seq), length_alpha)
        norm_sc = raw_sc / lp if seq else 0.0
        results.append(
            BeamCandidate(
                clauses=seq,
                raw_log_score=raw_sc,
                normalized_score=norm_sc,
                length_penalty=lp,
                blocked_repetitions=blk,
            )
        )
    results.sort(key=lambda item: (-item.normalized_score, -len(item.clauses), item.clauses))
    return results


def compute_rewrite_cache_key(
    normalized_query: str,
    lexicon_version: str,
    lexicon_digest: str,
    policy_digest: str,
    beam_signature: str,
) -> str:
    """构造绑定词典版本摘要与策略指纹的缓存失效键。"""
    payload = {
        "normalized_query": normalized_query,
        "lexicon_version": lexicon_version,
        "lexicon_digest": lexicon_digest,
        "policy_digest": policy_digest,
        "beam_signature": beam_signature,
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class FingerprintRewriteCache:
    """基于上游词典指纹与策略哈希自动失效陈旧条目的 LRU 缓存。"""

    def __init__(self, max_entries: int = 256) -> None:
        self.max_entries = max(16, int(max_entries))
        self._store: OrderedDict[str, tuple[str, RewriteExpressionResult]] = OrderedDict()
        self._last_lexicon_digest: str | None = None

    def invalidate_on_digest_change(self, active_lexicon_digest: str) -> int:
        """词典指纹变更时立即清理全部绑定旧指纹的缓存条目并返回失效计数。"""
        if self._last_lexicon_digest is None:
            self._last_lexicon_digest = active_lexicon_digest
            return 0
        if self._last_lexicon_digest == active_lexicon_digest:
            return 0
        stale_keys = [k for k, (dig, _) in self._store.items() if dig != active_lexicon_digest]
        for key in stale_keys:
            self._store.pop(key, None)
        self._last_lexicon_digest = active_lexicon_digest
        return len(stale_keys)

    def get(self, key: str, expected_lexicon_digest: str) -> RewriteExpressionResult | None:
        entry = self._store.get(key)
        if entry is None:
            return None
        stored_digest, value = entry
        if stored_digest != expected_lexicon_digest:
            self._store.pop(key, None)
            return None
        self._store.move_to_end(key)
        return value

    def put(self, key: str, lexicon_digest: str, value: RewriteExpressionResult) -> None:
        self._store[key] = (lexicon_digest, value)
        self._store.move_to_end(key)
        while len(self._store) > self.max_entries:
            self._store.popitem(last=False)

    def size(self) -> int:
        return len(self._store)


def build_bio_emissions_from_parsed(parsed: ParsedQueryResult) -> tuple[list[str], list[dict[str, float]]]:
    """根据 M1 解析片段构造 BIO 序列解码发射分表。"""
    tokens: list[str] = []
    emissions: list[dict[str, float]] = []
    for span in parsed.spans:
        tokens.append(span.normalized_text)
        base = {tag: -4.0 for tag in BIO_TAGS}
        if span.kind == TokenKind.CAS_NUMBER:
            base["B-CAS"] = 4.5
        elif span.kind in {TokenKind.GREEK_CHEM_TERM, TokenKind.CHEM_FORMULA, TokenKind.REAGENT_TERM}:
            base["B-CHEM"] = 3.8
            base["I-CHEM"] = 2.6
        elif span.kind == TokenKind.PURITY_PERCENT:
            base["B-PURITY"] = 4.2
        elif span.kind == TokenKind.GRADE_MARKER:
            base["B-GRADE"] = 4.0
        elif span.kind == TokenKind.CONCENTRATION:
            base["B-CONC"] = 4.0
        else:
            base["O"] = 3.0
        emissions.append(base)
    return tokens, emissions


def assemble_clause_steps(
    resolution: CasResolutionResult,
    purity: PurityBindingResult,
    decision: BlockDecision,
    release: LexiconRelease,
) -> list[list[tuple[str, float]]]:
    """基于归一化 CAS、化学式与规格槽位构造束搜索各步候选子句。"""
    if decision.is_ood:
        return [[(f"OOD_REJECTED:QUERY_ABSTAIN", 1.0)]]
    if decision.is_blocked:
        cas_label = decision.canonical_cas or "UNKNOWN"
        return [
            [(f"BLOCKED:{decision.verdict_action}", 4.0)],
            [(f"CAS:{cas_label}", 3.5)],
            [(f"RULE:{decision.conflict_report.winning_rule_id}", 2.8)],
            [(f"LEXICON:{release.version}", 2.0)],
        ]

    steps: list[list[tuple[str, float]]] = []
    if resolution.canonical_cas:
        cas_options = [(f"CAS:{resolution.canonical_cas}", 4.6)]
        for alt in resolution.candidates[1:3]:
            cas_options.append((f"CAS:{alt.canonical_cas}", 2.2 + alt.similarity))
        steps.append(cas_options)

    if resolution.formula:
        steps.append([(f"FORMULA:{resolution.formula}", 3.1)])

    for grade in purity.grades:
        steps.append([(f"GRADE:{grade}", 2.9)])

    if purity.purity_min_percent is not None:
        steps.append([(f"PURITY:>={purity.purity_min_percent:g}%", 3.3)])

    if purity.concentration:
        steps.append([(f"CONC:{purity.concentration}", 2.7)])

    if purity.packaging:
        steps.append([(f"PACK:{purity.packaging}", 2.3)])

    if decision.verdict_action == "RESTRICT_LICENSE":
        steps.append([("CONTROL:RESTRICT_LICENSE", 2.5)])
    elif decision.verdict_action == "REVIEW_HOLD":
        steps.append([("CONTROL:REVIEW_HOLD", 2.5)])

    return steps
