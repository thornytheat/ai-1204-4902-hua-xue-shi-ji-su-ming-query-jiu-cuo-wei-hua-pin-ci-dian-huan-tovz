"""并查集等价类归并与顺序无关标准 CAS 代表元归约引擎。"""

from __future__ import annotations

import re
from typing import Iterable, Sequence

from lab_cas_query.hazard_dict_release.contracts import HazardCompoundEntry, LexiconRelease

from .contracts import AliasEdge, CasCandidateScore, SynonymCluster

CAS_RE = re.compile(r"^(\d{2,7})-(\d{2})-(\d)$")
SUBSCRIPT_TRANS = str.maketrans("₀₁₂₃₄₅₆₇₈₉⁰¹²³⁴⁵⁶⁷⁸⁹－", "01234567890123456789-")
GREEK_ALIAS_MAP = (
    ("alpha-", "α-"),
    ("beta-", "β-"),
    ("gamma-", "γ-"),
    ("delta-", "δ-"),
    ("omega-", "ω-"),
)


def normalize_alias_key(term: str) -> str:
    """将俗名、IUPAC 名、化学式与 CAS 归一化为可比对等价键。"""
    text = term.strip().translate(SUBSCRIPT_TRANS).lower()
    for latin_prefix, greek_prefix in GREEK_ALIAS_MAP:
        if text.startswith(latin_prefix):
            text = greek_prefix + text[len(latin_prefix):]
    text = re.sub(r"\s+", "", text)
    text = text.replace("（", "(").replace("）", ")")
    return text


def is_valid_cas_format(value: str) -> bool:
    """判断字符串是否为合法 CAS 登记号且校验位正确。"""
    match = CAS_RE.fullmatch(value.strip())
    if not match or match.group(1).startswith("0"):
        return False
    digits = match.group(1) + match.group(2)
    weighted = sum(int(d) * (idx + 1) for idx, d in enumerate(reversed(digits)))
    return (weighted % 10) == int(match.group(3))


def cas_sort_tuple(cas: str) -> tuple[int, int, int]:
    """将 CAS 编号转为数值三元组用于确定性代表元排序。"""
    match = CAS_RE.fullmatch(cas.strip())
    if not match:
        return (99999999, 99, 9)
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def _levenshtein_distance(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ch_a in enumerate(a, 1):
        curr = [i]
        for j, ch_b in enumerate(b, 1):
            cost = 0 if ch_a == ch_b else 1
            curr.append(min(curr[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


def char_ngram_similarity(a: str, b: str) -> float:
    """融合字符二元组 Jaccard 与归一化编辑距离的化学词相似度。"""
    na = normalize_alias_key(a)
    nb = normalize_alias_key(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    max_len = max(len(na), len(nb))
    edit_sim = 1.0 - (_levenshtein_distance(na, nb) / max_len)
    grams_a = {na[i:i + 2] for i in range(max(1, len(na) - 1))}
    grams_b = {nb[i:i + 2] for i in range(max(1, len(nb) - 1))}
    union = grams_a | grams_b
    jaccard = len(grams_a & grams_b) / len(union) if union else 0.0
    return max(0.0, min(1.0, 0.65 * edit_sim + 0.35 * jaccard))


class UnionFindMerger:
    """带路径压缩的等价类并查集与确定性代表元选举器。"""

    def __init__(self) -> None:
        self._parent: dict[str, str] = {}
        self._display: dict[str, str] = {}

    def _register(self, raw_term: str) -> str:
        key = normalize_alias_key(raw_term)
        if not key:
            return ""
        if key not in self._parent:
            self._parent[key] = key
            self._display[key] = raw_term.strip()
        else:
            # 保留字典序更小的原始展示名，避免受插入顺序影响
            candidate = raw_term.strip()
            if candidate and candidate < self._display[key]:
                self._display[key] = candidate
        return key

    def find(self, key: str) -> str:
        root = key
        while self._parent[root] != root:
            root = self._parent[root]
        curr = key
        while self._parent[curr] != root:
            nxt = self._parent[curr]
            self._parent[curr] = root
            curr = nxt
        return root

    def union(self, left_raw: str, right_raw: str) -> None:
        k1 = self._register(left_raw)
        k2 = self._register(right_raw)
        if not k1 or not k2:
            return
        r1 = self.find(k1)
        r2 = self.find(k2)
        if r1 == r2:
            return
        # 始终让字典序较小的根作为并查集代表根，消除合并次序漂移
        if r1 < r2:
            self._parent[r2] = r1
        else:
            self._parent[r1] = r2

    def build_clusters(
        self,
        official_entries: dict[str, HazardCompoundEntry],
        lexicon_version: str,
    ) -> list[SynonymCluster]:
        """按显式全序代表元规则归约每个连通分量，保证输入乱序结果严格一致。"""
        groups: dict[str, list[str]] = {}
        for key in sorted(self._parent):
            root = self.find(key)
            groups.setdefault(root, []).append(key)

        clusters: list[SynonymCluster] = []
        for keys in groups.values():
            members = tuple(sorted({self._display[k] for k in keys if self._display[k]}))
            cas_list = sorted(
                {self._display[k] for k in keys if CAS_RE.fullmatch(self._display[k].strip())},
                key=lambda c: (
                    0 if c in official_entries else 1,
                    0 if is_valid_cas_format(c) else 1,
                    cas_sort_tuple(c),
                    c,
                ),
            )
            if cas_list:
                canonical_cas = cas_list[0]
            else:
                canonical_cas = f"UNASSIGNED:{sorted(keys)[0]}"

            official = official_entries.get(canonical_cas)
            canonical_name = official.canonical_name if official else members[0]
            formula = official.formula if official else ""
            cluster_id = f"CLU-{canonical_cas}"
            clusters.append(
                SynonymCluster(
                    cluster_id=cluster_id,
                    canonical_cas=canonical_cas,
                    canonical_name=canonical_name,
                    formula=formula,
                    members=members,
                    cas_members=tuple(cas_list),
                    lexicon_version=lexicon_version,
                )
            )
        clusters.sort(key=lambda item: (cas_sort_tuple(item.canonical_cas), item.cluster_id))
        return clusters


def build_lexicon_clusters(
    release: LexiconRelease,
    extra_edges: Sequence[AliasEdge] = (),
) -> tuple[list[SynonymCluster], dict[str, SynonymCluster]]:
    """基于激活危化品词典与可选外部同义边构建顺序无关的等价类索引。"""
    merger = UnionFindMerger()
    official_by_cas = release.compound_by_cas()

    for entry in sorted(release.compounds, key=lambda c: c.cas):
        anchor = entry.cas
        for alias in (entry.canonical_name, entry.iupac_name, entry.formula, *entry.aliases):
            if alias and alias.strip():
                merger.union(anchor, alias)

    for edge in extra_edges:
        merger.union(edge.left_term, edge.right_term)

    clusters = merger.build_clusters(official_by_cas, release.version)
    key_index: dict[str, SynonymCluster] = {}
    for cluster in clusters:
        for member in (*cluster.members, cluster.canonical_cas, cluster.canonical_name, cluster.formula):
            norm_key = normalize_alias_key(member)
            if norm_key:
                key_index[norm_key] = cluster
    return clusters, key_index


def match_tokens_against_clusters(
    tokens: Iterable[str],
    clusters: Sequence[SynonymCluster],
    key_index: dict[str, SynonymCluster],
    fuzzy_threshold: float = 0.55,
) -> tuple[list[CasCandidateScore], list[str]]:
    """先做等价键精确命中，再对错别字/变形俗名执行字符模糊相似度归约。"""
    candidates_by_cas: dict[str, CasCandidateScore] = {}
    unresolved: list[str] = []

    for token in tokens:
        norm_tok = normalize_alias_key(token)
        if not norm_tok:
            continue
        exact_cluster = key_index.get(norm_tok)
        if exact_cluster is not None:
            method = "EXACT_CAS" if CAS_RE.fullmatch(token.strip()) else "EXACT_ALIAS_CLUSTER"
            score = CasCandidateScore(
                canonical_cas=exact_cluster.canonical_cas,
                canonical_name=exact_cluster.canonical_name,
                formula=exact_cluster.formula,
                matched_token=token,
                matched_alias=token,
                match_method=method,
                similarity=1.0,
                cluster_id=exact_cluster.cluster_id,
            )
            prev = candidates_by_cas.get(score.canonical_cas)
            if prev is None or (score.similarity, score.match_method == "EXACT_CAS") > (
                prev.similarity,
                prev.match_method == "EXACT_CAS",
            ):
                candidates_by_cas[score.canonical_cas] = score
            continue

        best_score = 0.0
        best_cluster: SynonymCluster | None = None
        best_alias = ""
        for cluster in clusters:
            for alias in (*cluster.members, cluster.canonical_name, cluster.formula):
                if not alias or CAS_RE.fullmatch(alias.strip()):
                    continue
                sim = char_ngram_similarity(token, alias)
                if sim > best_score or (
                    sim == best_score
                    and best_cluster is not None
                    and cluster.canonical_cas < best_cluster.canonical_cas
                ):
                    best_score = sim
                    best_cluster = cluster
                    best_alias = alias

        if best_cluster is not None and best_score >= fuzzy_threshold:
            candidate = CasCandidateScore(
                canonical_cas=best_cluster.canonical_cas,
                canonical_name=best_cluster.canonical_name,
                formula=best_cluster.formula,
                matched_token=token,
                matched_alias=best_alias,
                match_method="FUZZY_ALIAS_CORRECTION",
                similarity=best_score,
                cluster_id=best_cluster.cluster_id,
            )
            prev = candidates_by_cas.get(candidate.canonical_cas)
            if prev is None or candidate.similarity > prev.similarity:
                candidates_by_cas[candidate.canonical_cas] = candidate
        else:
            unresolved.append(token)

    ranked = sorted(
        candidates_by_cas.values(),
        key=lambda item: (
            -item.similarity,
            0 if item.match_method == "EXACT_CAS" else (1 if item.match_method == "EXACT_ALIAS_CLUSTER" else 2),
            cas_sort_tuple(item.canonical_cas),
        ),
    )
    return ranked, unresolved
