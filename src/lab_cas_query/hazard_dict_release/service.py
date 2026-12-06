"""M3 危化品管控词典换版与回切公开服务。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from lab_cas_query.core.reagent_vault_db import ReagentVaultDB

from .contracts import (
    LexiconRelease,
    ReleasePublishOutcome,
    VersionSwitchReceipt,
    WindowOverlapConflict,
)
from .lexicon_release_engine import (
    LexiconReleaseRepository,
    build_release_from_payload,
    detect_window_overlaps,
    parse_utc_timestamp,
)


class HazardDictReleaseService:
    """管理危化品词典发布、生效时间窗冲突拒绝、版本切换与原子回切。"""

    def __init__(self, db: ReagentVaultDB, default_scope: str = "CN-LAB-HAZARD") -> None:
        self.db = db
        self.default_scope = default_scope
        self._repo = LexiconReleaseRepository(db)

    def publish_release(
        self,
        payload: dict[str, Any],
        activate: bool = False,
        switch_reason: str = "release_publish",
    ) -> ReleasePublishOutcome:
        """校验半开生效时间窗无冲突后落盘发布词典，可选立即激活。"""
        release = build_release_from_payload(payload, status="PUBLISHED")
        existing_same = self._repo.get_release(release.version)
        if existing_same is not None and existing_same.status == "REVOKED":
            return ReleasePublishOutcome(
                accepted=False,
                version=release.version,
                digest=release.digest,
                status="REJECTED_VERSION_REVOKED",
                conflicts=(),
                message=f"Rejected {release.version}: version was revoked and must not be re-enabled",
            )
        existing = self._repo.list_releases(scope=release.scope)
        conflicts = detect_window_overlaps(
            candidate_version=release.version,
            candidate_scope=release.scope,
            candidate_window=release.window,
            existing_releases=existing,
        )
        if conflicts:
            return ReleasePublishOutcome(
                accepted=False,
                version=release.version,
                digest=release.digest,
                status="REJECTED_WINDOW_CONFLICT",
                conflicts=tuple(conflicts),
                message=f"Rejected {release.version}: overlaps with {len(conflicts)} existing release window(s)",
            )

        self._repo.save_release(release)
        status = "PUBLISHED"
        if activate or self._repo.get_active_pointer(release.scope) is None:
            self.activate_version(release.version, reason=switch_reason)
            status = "ACTIVE"

        return ReleasePublishOutcome(
            accepted=True,
            version=release.version,
            digest=release.digest,
            status=status,
            conflicts=(),
            message=f"Published lexicon {release.version} ({len(release.compounds)} compounds)",
        )

    def publish_from_json_file(
        self,
        json_path: str | Path,
        activate: bool = False,
        switch_reason: str = "file_import",
    ) -> ReleasePublishOutcome:
        """从本地 JSON 词典文件导入并发布。"""
        payload = json.loads(Path(json_path).read_text(encoding="utf-8"))
        return self.publish_release(payload, activate=activate, switch_reason=switch_reason)

    def activate_version(self, version: str, reason: str = "manual_switch") -> VersionSwitchReceipt:
        """将已发布版本切换为当前作用域激活词典，记录上一版本以支持一键回切。

        已撤销（REVOKED）版本禁止重新启用；目标版本缺失或已撤销时在写入任何
        指针前抛出异常，当前生效版本保持不变（切版失败保留上一版）。
        """
        target = self._repo.get_release(version)
        if target is None:
            raise KeyError(f"Lexicon version not found: {version}")
        if target.status == "REVOKED":
            raise ValueError(f"Lexicon version {version} is REVOKED and cannot be re-activated")
        pointer = self._repo.get_active_pointer(target.scope)
        previous = pointer["active_version"] if pointer and pointer["active_version"] != version else (
            pointer["previous_version"] if pointer else None
        )
        switched_at = self._repo.set_active_pointer(target.scope, version, previous, reason)
        return VersionSwitchReceipt(
            scope=target.scope,
            active_version=version,
            previous_version=previous,
            active_digest=target.digest,
            switched_at=switched_at,
            reason=reason,
        )

    def rollback_version(self, scope: str | None = None, reason: str = "operator_rollback") -> VersionSwitchReceipt:
        """将当前生效词典原子回切到上一激活版本。

        上一版本若已被撤销（已知错版）则拒绝回切并保持当前版本不变，
        确保连续回退不会切回已知错版。
        """
        target_scope = scope or self.default_scope
        pointer = self._repo.get_active_pointer(target_scope)
        if pointer is None or not pointer.get("previous_version"):
            raise ValueError(f"No previous lexicon version recorded for rollback in scope {target_scope}")
        prev_version = str(pointer["previous_version"])
        prev_release = self._repo.get_release(prev_version)
        if prev_release is None:
            raise ValueError(f"Rollback target {prev_version} missing in scope {target_scope}")
        if prev_release.status == "REVOKED":
            raise ValueError(
                f"Rollback target {prev_version} is REVOKED (known-bad); keeping {pointer['active_version']} active"
            )
        return self.activate_version(prev_version, reason=reason)

    def get_active_release(self, scope: str | None = None) -> LexiconRelease:
        """获取当前持久化激活的危化品词典快照。"""
        target_scope = scope or self.default_scope
        pointer = self._repo.get_active_pointer(target_scope)
        if pointer is None:
            raise LookupError(f"No active lexicon release found for scope {target_scope}")
        release = self._repo.get_release(str(pointer["active_version"]))
        if release is None:
            raise LookupError(f"Active lexicon pointer references missing version {pointer['active_version']}")
        return release

    def get_release(self, version: str) -> LexiconRelease | None:
        return self._repo.get_release(version)

    def list_releases(self, scope: str | None = None) -> list[LexiconRelease]:
        return self._repo.list_releases(scope=scope)

    def inspect_window_conflicts(self, payload: dict[str, Any]) -> list[WindowOverlapConflict]:
        """预检候选词典与存量版本的时间窗冲突而不落盘。"""
        candidate = build_release_from_payload(payload, status="CANDIDATE")
        existing = self._repo.list_releases(scope=candidate.scope)
        return detect_window_overlaps(
            candidate_version=candidate.version,
            candidate_scope=candidate.scope,
            candidate_window=candidate.window,
            existing_releases=existing,
        )

    def resolve_release_for_timestamp(
        self,
        query_timestamp: str,
        scope: str | None = None,
    ) -> LexiconRelease | None:
        """按半开生效时间窗 [start, end) 检索指定 UTC 时刻对应的词典版本。"""
        target_scope = scope or self.default_scope
        ts = parse_utc_timestamp(query_timestamp)
        for release in self._repo.list_releases(scope=target_scope):
            if release.status == "REVOKED":
                continue
            start_dt = parse_utc_timestamp(release.window.effective_from)
            end_dt = parse_utc_timestamp(release.window.effective_until)
            if start_dt <= ts < end_dt:
                return release
        return None
