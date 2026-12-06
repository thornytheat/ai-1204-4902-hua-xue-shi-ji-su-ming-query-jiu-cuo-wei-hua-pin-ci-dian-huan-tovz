"""M2 俗名等价类归并与标准 CAS 解析公开服务。"""

from __future__ import annotations

from typing import Sequence

from lab_cas_query.chem_span_parser.contracts import ParsedQueryResult, TokenKind
from lab_cas_query.hazard_dict_release.contracts import LexiconRelease

from .contracts import AliasEdge, CasResolutionResult, SynonymCluster
from .equivalence_merger import (
    UnionFindMerger,
    build_lexicon_clusters,
    char_ngram_similarity,
    match_tokens_against_clusters,
)


class CasSynonymClusterService:
    """在当前激活危化品词典下执行同义等价类合并与标准 CAS 代表元解析。"""

    def __init__(self, fuzzy_threshold: float = 0.55) -> None:
        self.fuzzy_threshold = fuzzy_threshold

    def build_clusters(
        self,
        release: LexiconRelease,
        extra_edges: Sequence[AliasEdge] = (),
    ) -> list[SynonymCluster]:
        """构造当前词典版本下全部化学试剂等价类簇。"""
        clusters, _ = build_lexicon_clusters(release, extra_edges=extra_edges)
        return clusters

    def merge_arbitrary_edges(
        self,
        edges: Sequence[AliasEdge],
        release: LexiconRelease | None = None,
    ) -> list[SynonymCluster]:
        """独立归并外部同义边列表，确保打乱输入顺序后代表元与簇成员完全一致。"""
        merger = UnionFindMerger()
        for edge in edges:
            merger.union(edge.left_term, edge.right_term)
        official = release.compound_by_cas() if release is not None else {}
        version = release.version if release is not None else "standalone"
        return merger.build_clusters(official, version)

    def resolve_parsed_query(
        self,
        parsed: ParsedQueryResult,
        release: LexiconRelease,
        extra_edges: Sequence[AliasEdge] = (),
    ) -> CasResolutionResult:
        """基于 M1 解析结果与 M3 激活词典，将化学俗名/化学式/CAS 归约为标准 CAS 代表元。"""
        clusters, key_index = build_lexicon_clusters(release, extra_edges=extra_edges)
        candidate_tokens: list[str] = []
        for span in parsed.spans:
            if span.kind in {
                TokenKind.CAS_NUMBER,
                TokenKind.GREEK_CHEM_TERM,
                TokenKind.CHEM_FORMULA,
                TokenKind.REAGENT_TERM,
            }:
                candidate_tokens.append(span.normalized_text)

        ranked, unresolved = match_tokens_against_clusters(
            tokens=candidate_tokens,
            clusters=clusters,
            key_index=key_index,
            fuzzy_threshold=self.fuzzy_threshold,
        )
        if ranked:
            top = ranked[0]
            return CasResolutionResult(
                raw_query=parsed.raw_query,
                lexicon_version=release.version,
                lexicon_digest=release.digest,
                resolved=True,
                canonical_cas=top.canonical_cas,
                canonical_name=top.canonical_name,
                formula=top.formula,
                match_method=top.match_method,
                best_similarity=top.similarity,
                candidates=tuple(ranked),
                unresolved_terms=tuple(unresolved),
            )

        best_fallback_sim = 0.0
        for tok in candidate_tokens:
            for cluster in clusters:
                for alias in (*cluster.members, cluster.canonical_name):
                    best_fallback_sim = max(best_fallback_sim, char_ngram_similarity(tok, alias))

        return CasResolutionResult(
            raw_query=parsed.raw_query,
            lexicon_version=release.version,
            lexicon_digest=release.digest,
            resolved=False,
            canonical_cas=None,
            canonical_name=None,
            formula=None,
            match_method="UNRESOLVED",
            best_similarity=best_fallback_sim,
            candidates=(),
            unresolved_terms=tuple(unresolved),
        )
