"""词典撤销时历史禁搜拦截单的放行/挂起裁定引擎（纯函数）。

裁定原则：既不做整批放行（可能放过规格未核清的批次），也不做全部挂起
（拖住已确认合规的领料），而是按「拦截依据在现行词典下是否仍可核实」
与「拦截单复核状态」逐单裁定。
"""

from __future__ import annotations

from lab_cas_query.hazard_dict_release.contracts import LexiconRelease

from .contracts import DISPOSITION_HELD, DISPOSITION_RELEASED

# 构成禁搜拦截依据的管控动作等级
BLOCKING_ACTIONS: frozenset[str] = frozenset({"BLOCK_BAN", "BLOCK_PRECURSOR"})

# OOD 拒识拦截单的标准 CAS 占位标签（见 audit_ledger_store）
OOD_CAS_LABEL = "UNRESOLVED-OOD"


def find_verifiable_blocking_rules(
    canonical_cas: str,
    active_release: LexiconRelease | None,
) -> list[str]:
    """在现行生效词典中检索该 CAS 仍可核实的禁搜拦截规则 ID 列表。"""
    if active_release is None or canonical_cas == OOD_CAS_LABEL:
        return []
    entry = active_release.compound_by_cas().get(canonical_cas)
    if entry is None:
        return []
    return sorted(
        rule.rule_id for rule in entry.control_rules if rule.action in BLOCKING_ACTIONS
    )


def adjudicate_ticket(
    canonical_cas: str,
    review_status: str,
    active_release: LexiconRelease | None,
) -> tuple[str, str]:
    """按可核实拦截依据与复核状态裁定单张拦截单放行或挂起。

    返回 (disposition, basis)：
    - 拦截依据在现行词典仍可核实 -> 一律挂起（无论复核状态）；
    - 依据不可核实且复核确认合规 -> 放行，尽快恢复领料；
    - 依据不可核实但规格未核清/待复核/确认违规 -> 挂起。
    """
    verifiable_rules = find_verifiable_blocking_rules(canonical_cas, active_release)
    if verifiable_rules:
        return (
            DISPOSITION_HELD,
            f"拦截依据在现行词典 {active_release.version} 仍可核实"
            f"（命中规则 {', '.join(verifiable_rules)}），维持挂起",
        )

    basis_prefix = (
        f"原拦截依据在现行词典 {active_release.version} 不可核实"
        if active_release is not None
        else "当前无生效词典可核实原拦截依据"
    )
    if review_status == "CONFIRMED_COMPLIANT":
        return (
            DISPOSITION_RELEASED,
            f"{basis_prefix}，且复核状态为确认合规，放行恢复领料",
        )
    if review_status == "SPEC_UNVERIFIED":
        return (
            DISPOSITION_HELD,
            f"{basis_prefix}，但批次规格未核清，挂起待复核",
        )
    if review_status == "CONFIRMED_VIOLATION":
        return (
            DISPOSITION_HELD,
            f"{basis_prefix}，且复核确认违规，维持挂起",
        )
    return (
        DISPOSITION_HELD,
        f"{basis_prefix}，复核状态为待复核，暂缓放行",
    )
