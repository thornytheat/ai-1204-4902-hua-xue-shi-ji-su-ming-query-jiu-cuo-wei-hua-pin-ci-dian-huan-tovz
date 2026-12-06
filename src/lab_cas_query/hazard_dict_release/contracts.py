"""M3 危化品管控词典换版与生效窗口数据结构契约。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class HazardRuleEntry:
    """绑定在特定化学品上的单条监管管控规则。"""

    rule_id: str
    action: str
    priority: int
    category: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "action": self.action,
            "priority": self.priority,
            "category": self.category,
            "reason": self.reason,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "HazardRuleEntry":
        return cls(
            rule_id=str(data["rule_id"]),
            action=str(data["action"]).upper(),
            priority=int(data.get("priority", 0)),
            category=str(data.get("category", "GENERAL")),
            reason=str(data.get("reason", "")),
        )


@dataclass(frozen=True)
class HazardCompoundEntry:
    """词典中单种化学试剂的标准 CAS、俗名集合、化学式与监管规则集。"""

    cas: str
    canonical_name: str
    iupac_name: str
    formula: str
    aliases: tuple[str, ...]
    hazard_class: str
    control_rules: tuple[HazardRuleEntry, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "cas": self.cas,
            "canonical_name": self.canonical_name,
            "iupac_name": self.iupac_name,
            "formula": self.formula,
            "aliases": list(self.aliases),
            "hazard_class": self.hazard_class,
            "control_rules": [rule.to_dict() for rule in self.control_rules],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "HazardCompoundEntry":
        return cls(
            cas=str(data["cas"]).strip(),
            canonical_name=str(data["canonical_name"]).strip(),
            iupac_name=str(data.get("iupac_name", "")).strip(),
            formula=str(data.get("formula", "")).strip(),
            aliases=tuple(str(item).strip() for item in data.get("aliases", []) if str(item).strip()),
            hazard_class=str(data.get("hazard_class", "NON_HAZARDOUS")).strip(),
            control_rules=tuple(HazardRuleEntry.from_dict(r) for r in data.get("control_rules", [])),
        )


@dataclass(frozen=True)
class EffectiveWindow:
    """严格半开生效时间窗 [effective_from, effective_until)（UTC ISO-8601）。"""

    effective_from: str
    effective_until: str
    boundary_semantics: str = "HALF_OPEN_[start,end)"

    def to_dict(self) -> dict[str, Any]:
        return {
            "effective_from": self.effective_from,
            "effective_until": self.effective_until,
            "boundary_semantics": self.boundary_semantics,
        }


@dataclass(frozen=True)
class WindowOverlapConflict:
    """两个词典版本生效时间窗重叠的冲突证据记录。"""

    candidate_version: str
    existing_version: str
    scope: str
    overlap_start: str
    overlap_end: str
    reason_code: str = "EFFECTIVE_WINDOW_OVERLAP"

    def to_dict(self) -> dict[str, Any]:
        return {
            "candidate_version": self.candidate_version,
            "existing_version": self.existing_version,
            "scope": self.scope,
            "overlap_start": self.overlap_start,
            "overlap_end": self.overlap_end,
            "reason_code": self.reason_code,
        }


@dataclass(frozen=True)
class LexiconRelease:
    """危化品管控词典单个不可变发布版本。"""

    version: str
    scope: str
    window: EffectiveWindow
    digest: str
    published_by: str
    notes: str
    status: str
    compounds: tuple[HazardCompoundEntry, ...]
    created_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "scope": self.scope,
            "effective_from": self.window.effective_from,
            "effective_until": self.window.effective_until,
            "boundary_semantics": self.window.boundary_semantics,
            "digest": self.digest,
            "published_by": self.published_by,
            "notes": self.notes,
            "status": self.status,
            "compound_count": len(self.compounds),
            "compounds": [entry.to_dict() for entry in self.compounds],
            "created_at": self.created_at,
        }

    def compound_by_cas(self) -> dict[str, HazardCompoundEntry]:
        return {entry.cas: entry for entry in self.compounds}


@dataclass(frozen=True)
class ReleasePublishOutcome:
    """发布词典版本的执行结果，含冲突拦截清单。"""

    accepted: bool
    version: str
    digest: str
    status: str
    conflicts: tuple[WindowOverlapConflict, ...] = field(default_factory=tuple)
    message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "accepted": self.accepted,
            "version": self.version,
            "digest": self.digest,
            "status": self.status,
            "conflicts": [c.to_dict() for c in self.conflicts],
            "message": self.message,
        }


@dataclass(frozen=True)
class VersionSwitchReceipt:
    """词典生效版本切换或回切的持久回执。"""

    scope: str
    active_version: str
    previous_version: str | None
    active_digest: str
    switched_at: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "scope": self.scope,
            "active_version": self.active_version,
            "previous_version": self.previous_version,
            "active_digest": self.active_digest,
            "switched_at": self.switched_at,
            "reason": self.reason,
        }
