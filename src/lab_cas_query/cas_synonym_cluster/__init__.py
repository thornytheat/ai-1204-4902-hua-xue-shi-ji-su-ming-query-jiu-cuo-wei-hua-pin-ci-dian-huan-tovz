"""M2 俗名、IUPAC 与商品代号等价类合并及标准 CAS 代表元归约子包。"""

from .contracts import (
    AliasEdge,
    CasCandidateScore,
    CasResolutionResult,
    SynonymCluster,
)
from .service import CasSynonymClusterService

__all__ = [
    "AliasEdge",
    "CasCandidateScore",
    "CasResolutionResult",
    "CasSynonymClusterService",
    "SynonymCluster",
]
