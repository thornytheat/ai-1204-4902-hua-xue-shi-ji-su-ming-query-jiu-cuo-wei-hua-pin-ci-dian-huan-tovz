"""M6 化学查询改写表达式构造与词典指纹缓存公开服务。"""

from __future__ import annotations

from typing import Mapping, Sequence

from lab_cas_query.cas_synonym_cluster.contracts import CasResolutionResult
from lab_cas_query.chem_span_parser.contracts import ParsedQueryResult
from lab_cas_query.hazard_dict_release.contracts import LexiconRelease
from lab_cas_query.purity_slot_binder.contracts import PurityBindingResult
from lab_cas_query.restricted_term_blocker.contracts import BlockDecision

from .beam_rewrite_engine import (
    DEFAULT_PIPELINE_DAG,
    FingerprintRewriteCache,
    assemble_clause_steps,
    beam_search_rewrite_clauses,
    build_bio_emissions_from_parsed,
    compute_rewrite_cache_key,
    decode_legal_bio_sequence,
    validate_pipeline_dag,
)
from .contracts import (
    BeamCandidate,
    BioDecodeResult,
    CacheProbeStats,
    RewriteExpressionResult,
)


class FormulaQueryBuilderService:
    """构造标准 CAS 检索表达式，提供束搜索防循环解码与基于词典指纹的缓存自动失效。"""

    def __init__(
        self,
        beam_width: int = 4,
        length_alpha: float = 0.72,
        no_repeat_ngram_size: int = 2,
        max_clauses: int = 6,
        cache_max_entries: int = 256,
        policy_digest: str = "default-policy",
    ) -> None:
        self.beam_width = int(beam_width)
        self.length_alpha = float(length_alpha)
        self.no_repeat_ngram_size = int(no_repeat_ngram_size)
        self.max_clauses = int(max_clauses)
        self.policy_digest = str(policy_digest)
        self._cache = FingerprintRewriteCache(max_entries=cache_max_entries)

    def _beam_signature(self) -> str:
        return (
            f"bw={self.beam_width}|alpha={self.length_alpha:.4f}|"
            f"ngram={self.no_repeat_ngram_size}|max={self.max_clauses}"
        )

    def validate_stage_dag(self, dependencies: Mapping[str, Sequence[str]] | None = None) -> list[str]:
        """校验多阶段改写依赖图无环并返回拓扑执行序。"""
        return validate_pipeline_dag(dependencies or DEFAULT_PIPELINE_DAG)

    def run_beam_decode(
        self,
        step_candidates: Sequence[Sequence[tuple[str, float]]],
    ) -> list[BeamCandidate]:
        """直接调用束搜索解码器验证长度归一与重复子句阻断。"""
        return beam_search_rewrite_clauses(
            step_candidates=step_candidates,
            beam_width=self.beam_width,
            length_alpha=self.length_alpha,
            no_repeat_ngram_size=self.no_repeat_ngram_size,
            max_clauses=self.max_clauses,
        )

    def decode_bio_tags(
        self,
        tokens: Sequence[str],
        emission_scores: Sequence[Mapping[str, float]],
    ) -> BioDecodeResult:
        """执行强制合法转移掩码的 BIO 序列标注解码。"""
        return decode_legal_bio_sequence(tokens, emission_scores)

    def build_rewrite(
        self,
        parsed: ParsedQueryResult,
        resolution: CasResolutionResult,
        purity: PurityBindingResult,
        decision: BlockDecision,
        release: LexiconRelease,
        policy_digest: str | None = None,
    ) -> RewriteExpressionResult:
        """构造归一化 CAS 检索表达式或拦截表达式，命中当前指纹缓存则直接返回。"""
        effective_policy_digest = policy_digest or self.policy_digest
        dag_order = tuple(validate_pipeline_dag(DEFAULT_PIPELINE_DAG))
        invalidated = self._cache.invalidate_on_digest_change(release.digest)
        cache_key = compute_rewrite_cache_key(
            normalized_query=parsed.normalized_query,
            lexicon_version=release.version,
            lexicon_digest=release.digest,
            policy_digest=effective_policy_digest,
            beam_signature=self._beam_signature(),
        )

        cached = self._cache.get(cache_key, expected_lexicon_digest=release.digest)
        if cached is not None:
            return RewriteExpressionResult(
                raw_query=cached.raw_query,
                normalized_expression=cached.normalized_expression,
                canonical_cas=cached.canonical_cas,
                canonical_name=cached.canonical_name,
                verdict_action=cached.verdict_action,
                is_blocked=cached.is_blocked,
                is_ood=cached.is_ood,
                lexicon_version=cached.lexicon_version,
                lexicon_digest=cached.lexicon_digest,
                selected_beam=cached.selected_beam,
                alternative_beams=cached.alternative_beams,
                bio_sequence=cached.bio_sequence,
                cache_stats=CacheProbeStats(
                    cache_hit=True,
                    cache_key=cache_key,
                    lexicon_version=release.version,
                    lexicon_digest=release.digest,
                    policy_digest=effective_policy_digest,
                    invalidated_stale_entries=invalidated,
                    active_cache_size=self._cache.size(),
                ),
                dag_topology=dag_order,
            )

        tokens, emissions = build_bio_emissions_from_parsed(parsed)
        bio_res = decode_legal_bio_sequence(tokens, emissions)
        step_candidates = assemble_clause_steps(resolution, purity, decision, release)
        beams = beam_search_rewrite_clauses(
            step_candidates=step_candidates,
            beam_width=self.beam_width,
            length_alpha=self.length_alpha,
            no_repeat_ngram_size=self.no_repeat_ngram_size,
            max_clauses=self.max_clauses,
        )
        selected = beams[0]
        expression = selected.to_expression()

        fresh = RewriteExpressionResult(
            raw_query=parsed.raw_query,
            normalized_expression=expression,
            canonical_cas=decision.canonical_cas,
            canonical_name=decision.canonical_name,
            verdict_action=decision.verdict_action,
            is_blocked=decision.is_blocked,
            is_ood=decision.is_ood,
            lexicon_version=release.version,
            lexicon_digest=release.digest,
            selected_beam=selected,
            alternative_beams=tuple(beams[1:]),
            bio_sequence=bio_res,
            cache_stats=CacheProbeStats(
                cache_hit=False,
                cache_key=cache_key,
                lexicon_version=release.version,
                lexicon_digest=release.digest,
                policy_digest=effective_policy_digest,
                invalidated_stale_entries=invalidated,
                active_cache_size=self._cache.size() + 1,
            ),
            dag_topology=dag_order,
        )
        self._cache.put(cache_key, release.digest, fresh)
        return fresh

    def cache_size(self) -> int:
        return self._cache.size()
