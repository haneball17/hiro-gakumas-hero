"""Pure-Python DMM component version compatibility, transaction ledger inspection, and rollback safety."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from .contracts import SUPPORTED_PROTOCOLS, ApprovedCombination, ProtocolRange, StatusV1, negotiate

COMPONENT_RESULT_SCHEMA_VERSION = 1
LEDGER_SCHEMA_VERSION = 2

VALID_DMM_LOCALES: tuple[str, ...] = ("ja", "zh-CN")
DmmLocale = Literal["ja", "zh-CN"]


def resolve_dmm_locale(raw: str | None = None, *, env: Mapping[str, str] | None = None) -> DmmLocale:
    """Resolve HIRO_DMM_LOCALE ('ja' default, 'zh-CN'); raise ValueError on invalid values."""
    if raw is None:
        val = str(env.get("HIRO_DMM_LOCALE") or "").strip() if env is not None else ""
    else:
        val = str(raw).strip()
    if not val or val == "ja":
        return "ja"
    if val == "zh-CN":
        return "zh-CN"
    raise ValueError(f"不支持的 HIRO_DMM_LOCALE 值：{val!r}（仅支持 'ja' 或 'zh-CN'）")


@dataclass(frozen=True)
class ConflictFinding:
    """Structured preflight finding distinguishing approved Hosted plugins from blocking conflicts."""

    path: str
    classification: str
    reason: str
    action: str
    needs_manual: bool
    blocking: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "classification": self.classification,
            "reason": self.reason,
            "action": self.action,
            "needs_manual": self.needs_manual,
            "blocking": self.blocking,
        }


REQUIRED_SWITCH_CAPABILITIES: frozenset[str] = frozenset(
    {
        "present_capture",
        "unity_ui_snapshot",
        "virtual_input",
        "virtual_input_ready_signal",
        "bound_graceful_exit",
        "input_text",
        "input_backspace",
        "r2_exam_direct",
    }
)

KNOWN_NON_JP_CONFLICTS: frozenset[str] = frozenset(
    {"localify", "gakumas-localify", "gaku-localify", "xunity.autotranslator"}
)

ComponentPhase = Literal[
    "unmanaged",
    "staged",
    "backed_up",
    "applying",
    "pending_verify",
    "committed",
    "rolling_back",
    "rolled_back",
    "blocked_recovery",
]

RecoveryAction = Literal[
    "none",
    "cleanup_stage_and_reset",
    "rollback_from_backup",
    "retain_pending_verify",
    "resume_rollback",
    "manual_recovery_required",
]

KNOWN_COMPONENT_PHASES: frozenset[str] = frozenset(
    {
        "unmanaged",
        "staged",
        "backed_up",
        "applying",
        "pending_verify",
        "committed",
        "rolling_back",
        "rolled_back",
        "blocked_recovery",
    }
)

UNFINISHED_COMPONENT_PHASES: frozenset[str] = frozenset(
    {
        "staged",
        "backed_up",
        "applying",
        "pending_verify",
        "rolling_back",
        "blocked_recovery",
    }
)

RECOVERY_POLICY: dict[str, RecoveryAction] = {
    "unmanaged": "none",
    "staged": "cleanup_stage_and_reset",
    "backed_up": "rollback_from_backup",
    "applying": "rollback_from_backup",
    "pending_verify": "retain_pending_verify",
    "rolling_back": "resume_rollback",
    "committed": "none",
    "rolled_back": "none",
    "blocked_recovery": "manual_recovery_required",
}


@dataclass(frozen=True)
class ComponentAssetDigest:
    """Immutable pinned asset descriptor for a managed DMM component."""

    name: str
    version: str
    asset_filename: str
    sha256: str
    target_files: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class CombinationManifest:
    """Versioned cross-component combination manifest pinning Hiro, core, loader, and plugin."""

    manifest_id: str
    channel: Literal["approved", "candidate"]
    hiro_version: str
    core_version: str
    loader_version: str
    loader_sha256: str
    plugin_version: str
    plugin_sha256: str
    protocol_ranges: tuple[ProtocolRange, ...]
    declared_capabilities: frozenset[str]
    required_capabilities: frozenset[str] = frozenset()
    game_version_spec: str = "*"
    master_schema_version: str = "1"
    assets_version: str = "1"
    assets: tuple[ComponentAssetDigest, ...] = ()
    evidence_digest: str = ""
    combination_id: str = ""
    min_core_version: str = ""
    max_core_version: str = ""


def _parse_version_tuple(raw: str) -> tuple[int, ...] | None:
    cleaned = raw.strip().lstrip("v")
    if not cleaned:
        return None
    parts = cleaned.split(".", 3)
    out: list[int] = []
    for p in parts:
        digits = ""
        for ch in p:
            if ch.isdigit():
                digits += ch
            else:
                break
        if not digits:
            return None
        out.append(int(digits))
    return tuple(out) if out else None


def _version_in_range(actual: str, *, min_ver: str = "", max_ver: str = "") -> bool:
    if not min_ver and not max_ver:
        return True
    act_t = _parse_version_tuple(actual)
    if act_t is None:
        return False
    if min_ver:
        min_t = _parse_version_tuple(min_ver)
        if min_t is None or act_t < min_t:
            return False
    if max_ver:
        max_t = _parse_version_tuple(max_ver)
        if max_t is None or act_t > max_t:
            return False
    return True


def _game_version_matches(spec: str, game_version: str) -> bool:
    cleaned = (spec or "*").strip()
    if not cleaned or cleaned == "*":
        return True
    if not game_version:
        return False
    if cleaned.endswith("*"):
        return game_version.startswith(cleaned[:-1])
    return game_version == cleaned


def compute_combination_id(manifest: CombinationManifest) -> str:
    """Compute a deterministic SHA-256 combination ID from canonical manifest fields."""
    proto_str = ",".join(f"{r.major}:{r.min_minor}-{r.max_minor}" for r in manifest.protocol_ranges)
    caps_str = ",".join(sorted(manifest.declared_capabilities))
    req_str = ",".join(sorted(manifest.required_capabilities))
    assets_str = ";".join(f"{a.name}@{a.version}:{a.sha256}" for a in manifest.assets)
    canonical = "|".join(
        (
            manifest.manifest_id,
            manifest.channel,
            manifest.hiro_version,
            manifest.core_version,
            manifest.loader_version,
            manifest.loader_sha256,
            manifest.plugin_version,
            manifest.plugin_sha256,
            proto_str,
            caps_str,
            req_str,
            manifest.game_version_spec,
            manifest.master_schema_version,
            manifest.assets_version,
            assets_str,
        )
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


@dataclass(frozen=True)
class CompatibilityVerdict:
    """Result of checking a CombinationManifest against host core, protocol, and asset digests."""

    compatible: bool
    combination_id: str
    channel: str
    negotiated_protocol: tuple[int, int] | None
    missing_capabilities: tuple[str, ...]
    reasons: tuple[str, ...] = ()


def evaluate_combination_compatibility(
    manifest: CombinationManifest,
    *,
    host_hiro_version: str,
    host_core_version: str,
    host_protocols: tuple[ProtocolRange, ...] = SUPPORTED_PROTOCOLS,
    game_version: str = "",
    required_capabilities: frozenset[str] | None = None,
    allow_candidate: bool = False,
    observed_digests: Mapping[str, str] | None = None,
) -> CompatibilityVerdict:
    """Evaluate version, protocol, capability, game-version, and SHA256 compatibility."""
    comb_id = manifest.combination_id or compute_combination_id(manifest)
    reasons: list[str] = []

    if manifest.channel == "candidate" and not allow_candidate:
        reasons.append("candidate_channel_not_allowed")
    elif manifest.channel not in ("approved", "candidate"):
        reasons.append(f"unknown_channel:{manifest.channel}")

    if manifest.combination_id and manifest.combination_id != compute_combination_id(
        replace(manifest, combination_id="")
    ):
        reasons.append("combination_id_digest_mismatch")

    if (
        manifest.core_version
        and host_core_version
        and manifest.core_version != host_core_version
        and not (manifest.min_core_version or manifest.max_core_version)
    ):
        reasons.append(f"core_version_mismatch:{host_core_version}!={manifest.core_version}")
    elif not _version_in_range(
        host_core_version,
        min_ver=manifest.min_core_version,
        max_ver=manifest.max_core_version,
    ):
        reasons.append(f"core_version_out_of_range:{host_core_version}")

    if manifest.hiro_version and host_hiro_version and manifest.hiro_version != host_hiro_version:
        reasons.append(f"hiro_version_mismatch:{host_hiro_version}!={manifest.hiro_version}")

    if not _game_version_matches(manifest.game_version_spec, game_version):
        reasons.append(f"game_version_mismatch:{game_version or 'unknown'}!={manifest.game_version_spec}")

    if observed_digests is not None:
        if manifest.loader_sha256 and observed_digests.get("loader") != manifest.loader_sha256:
            reasons.append("loader_sha256_mismatch")
        if manifest.plugin_sha256 and observed_digests.get("plugin") != manifest.plugin_sha256:
            reasons.append("plugin_sha256_mismatch")
        for asset in manifest.assets:
            obs = observed_digests.get(asset.asset_filename)
            if obs is not None and obs != asset.sha256:
                reasons.append(f"asset_sha256_mismatch:{asset.asset_filename}")

    eff_required = required_capabilities if required_capabilities is not None else manifest.required_capabilities
    status = StatusV1(
        protocol=manifest.protocol_ranges,
        version=manifest.plugin_version,
        capabilities=manifest.declared_capabilities,
        readiness=True,
    )
    approved = ApprovedCombination(
        combination_id=comb_id,
        allowed_capabilities=manifest.declared_capabilities | eff_required,
    )
    neg = negotiate(status, approved, eff_required, supported=host_protocols)
    missing = tuple(sorted(eff_required - neg.capabilities))
    if not neg.ready and neg.reason:
        reasons.append(neg.reason)

    return CompatibilityVerdict(
        compatible=not reasons,
        combination_id=comb_id,
        channel=manifest.channel,
        negotiated_protocol=neg.negotiated_protocol,
        missing_capabilities=missing,
        reasons=tuple(reasons),
    )


@dataclass(frozen=True)
class MutationGateDecision:
    """Result of checking whether a component mutation action may proceed."""

    allowed: bool
    reason: str = ""
    error_code: str = ""


def evaluate_mutation_preconditions(
    phase: str,
    *,
    action: Literal["install", "verify", "rollback", "recover"],
    game_running: bool,
    lease_held: bool,
    has_pending_input: bool,
) -> MutationGateDecision:
    """Enforce mutual exclusion, M2 pending-input protection, and unfinished-transaction gates."""
    if not lease_held:
        return MutationGateDecision(
            allowed=False,
            reason="DMM 操作权租约未持有，禁止执行组件变更",
            error_code="OperationLeaseBusyError",
        )
    if has_pending_input:
        return MutationGateDecision(
            allowed=False,
            reason="存在未决或已冻结的 M2 输入记录，禁止执行组件安装、升级或回滚",
            error_code="PendingInputConflictError",
        )
    if action in ("install", "rollback", "recover") and game_running:
        return MutationGateDecision(
            allowed=False,
            reason="请先退出 DMM 游戏及相关自动任务后再执行组件变更",
            error_code="GameRunningConflictError",
        )
    if phase not in KNOWN_COMPONENT_PHASES:
        return MutationGateDecision(
            allowed=False,
            reason=f"未知账本阶段 {phase!r}，拒绝继续操作",
            error_code="PendingVerificationBlockedError",
        )
    elif action == "install" and phase in UNFINISHED_COMPONENT_PHASES:
        return MutationGateDecision(
            allowed=False,
            reason=f"存在未收口事务（{phase}），请先完成验证或恢复后再安装新组件",
            error_code="PendingVerificationBlockedError",
        )
    elif action == "verify" and phase != "pending_verify":
        return MutationGateDecision(
            allowed=False,
            reason="当前没有处于 pending_verify 状态的候选组件",
            error_code="ComponentError",
        )
    return MutationGateDecision(allowed=True)


@dataclass(frozen=True)
class LedgerInspection:
    """Normalized read-only inspection of the DMM component ledger and task admission."""

    schema_version: int
    phase: str
    manifest_id: str | None
    combination_id: str | None
    active_combination_id: str | None
    tasks_allowed: bool
    recovery_required: bool
    recovery_action: str
    reason: str = ""


def inspect_ledger_summary(
    raw_ledger: Mapping[str, Any] | None,
    *,
    corrupt: bool = False,
    has_pending_input: bool = False,
) -> LedgerInspection:
    """Inspect a raw ledger dict into deterministic status, admission, and recovery decisions."""
    if corrupt:
        return LedgerInspection(
            schema_version=LEDGER_SCHEMA_VERSION,
            phase="blocked_recovery",
            manifest_id=None,
            combination_id=None,
            active_combination_id=None,
            tasks_allowed=False,
            recovery_required=True,
            recovery_action="manual_recovery_required",
            reason="corrupt_ledger",
        )

    if raw_ledger is None:
        if has_pending_input:
            return LedgerInspection(
                schema_version=LEDGER_SCHEMA_VERSION,
                phase="unmanaged",
                manifest_id=None,
                combination_id=None,
                active_combination_id=None,
                tasks_allowed=False,
                recovery_required=True,
                recovery_action="manual_recovery_required",
                reason="pending_input_active",
            )
        return LedgerInspection(
            schema_version=LEDGER_SCHEMA_VERSION,
            phase="unmanaged",
            manifest_id=None,
            combination_id=None,
            active_combination_id=None,
            tasks_allowed=True,
            recovery_required=False,
            recovery_action="none",
        )

    raw_ver = raw_ledger.get("schema_version", 1)
    if isinstance(raw_ver, bool) or not isinstance(raw_ver, int) or raw_ver > LEDGER_SCHEMA_VERSION or raw_ver < 1:
        return LedgerInspection(
            schema_version=raw_ver if isinstance(raw_ver, int) and not isinstance(raw_ver, bool) else 0,
            phase="blocked_recovery",
            manifest_id=str(raw_ledger.get("manifest_id")) if raw_ledger.get("manifest_id") else None,
            combination_id=str(raw_ledger.get("combination_id")) if raw_ledger.get("combination_id") else None,
            active_combination_id=None,
            tasks_allowed=False,
            recovery_required=True,
            recovery_action="manual_recovery_required",
            reason=f"unsupported_ledger_schema:{raw_ver!r}",
        )

    phase = str(raw_ledger.get("phase") or raw_ledger.get("status") or "unmanaged")
    manifest_id = str(raw_ledger["manifest_id"]) if raw_ledger.get("manifest_id") else None
    combination_id = str(raw_ledger["combination_id"]) if raw_ledger.get("combination_id") else None
    active_comb = (
        str(raw_ledger["active_combination_id"])
        if raw_ledger.get("active_combination_id")
        else (combination_id if phase == "committed" else None)
    )

    if phase not in KNOWN_COMPONENT_PHASES:
        return LedgerInspection(
            schema_version=raw_ver,
            phase=phase,
            manifest_id=manifest_id,
            combination_id=combination_id,
            active_combination_id=active_comb,
            tasks_allowed=False,
            recovery_required=True,
            recovery_action="manual_recovery_required",
            reason=f"unknown_ledger_phase:{phase}",
        )

    recovery_flagged = bool(raw_ledger.get("recovery_required"))
    if phase in UNFINISHED_COMPONENT_PHASES or recovery_flagged or has_pending_input:
        action = RECOVERY_POLICY.get(phase, "manual_recovery_required")
        if has_pending_input and action == "none":
            action = "manual_recovery_required"
        reason = "pending_input_active" if has_pending_input else f"phase:{phase}"
        return LedgerInspection(
            schema_version=raw_ver,
            phase=phase,
            manifest_id=manifest_id,
            combination_id=combination_id,
            active_combination_id=active_comb,
            tasks_allowed=False,
            recovery_required=True,
            recovery_action=action,
            reason=reason,
        )

    return LedgerInspection(
        schema_version=raw_ver,
        phase=phase,
        manifest_id=manifest_id,
        combination_id=combination_id,
        active_combination_id=active_comb,
        tasks_allowed=True,
        recovery_required=False,
        recovery_action="none",
    )


def verify_rollback_preconditions(
    ledger: Mapping[str, Any],
    *,
    disk_hashes: Mapping[str, str | None],
    backup_hashes: Mapping[str, str | None],
    disk_config_values: Mapping[tuple[str, str, str], str | None],
    skip_user_mod_check: bool = False,
) -> tuple[bool, str, list[str]]:
    """Verify backup integrity, idempotency on rolled_back, and user modifications before mutating disk."""
    status = str(ledger.get("phase") or ledger.get("status") or "")
    files: Sequence[Mapping[str, Any]] = ledger.get("files") or ()
    configs: Sequence[Mapping[str, Any]] = ledger.get("configs") or ()

    unverifiable: list[str] = []
    for entry in files:
        rel = str(entry["rel_path"])
        if entry.get("existed_before"):
            got_bak = backup_hashes.get(rel)
            want_bak = entry.get("before_sha256")
            if got_bak is None:
                unverifiable.append(f"{rel}（缺少备份）")
            elif want_bak and got_bak != want_bak:
                unverifiable.append(f"{rel}（备份校验不匹配）")
    if unverifiable:
        return False, "old_combination_unverifiable", unverifiable

    if status == "rolled_back":
        drift: list[str] = []
        for entry in files:
            rel = str(entry["rel_path"])
            cur = disk_hashes.get(rel)
            if entry.get("existed_before"):
                want = entry.get("before_sha256")
                if cur is None or (want and cur != want):
                    drift.append(rel)
            elif cur is not None:
                drift.append(rel)
        for cfg_entry in configs:
            rel_cfg = str(cfg_entry["rel_path"])
            for krec in cfg_entry.get("keys") or ():
                sec, opt = str(krec["section"]), str(krec["option"])
                cur_val = disk_config_values.get((rel_cfg, sec, opt))
                want_val = str(krec["before_value"]) if krec.get("existed_before") else None
                if cfg_entry.get("existed_before") and cur_val != want_val:
                    drift.append(f"{rel_cfg}[{sec}.{opt}]")
        if drift:
            return False, "user_modified", drift
        return True, "idempotent_noop", []

    if not skip_user_mod_check and status not in ("staged", "backed_up", "applying", "rolling_back"):
        modified: list[str] = []
        for entry in files:
            rel = str(entry["rel_path"])
            cur = disk_hashes.get(rel)
            expected_sha = entry.get("installed_sha256")
            if cur is None:
                modified.append(f"{rel}（已被删除）")
            elif expected_sha and cur != expected_sha:
                modified.append(rel)
        for cfg_entry in configs:
            rel_cfg = str(cfg_entry["rel_path"])
            if disk_hashes.get(rel_cfg) is None:
                modified.append(f"{rel_cfg}（已被删除）")
                continue
            for krec in cfg_entry.get("keys") or ():
                sec, opt = str(krec["section"]), str(krec["option"])
                cur_val = disk_config_values.get((rel_cfg, sec, opt))
                if cur_val != krec.get("installed_value"):
                    modified.append(f"{rel_cfg}[{sec}.{opt}]")
        if modified:
            return False, "user_modified", modified

    return True, "ready_to_rollback", []


@dataclass(frozen=True)
class ComponentCommandResult:
    """Versioned schema v1 CLI and Go desktop result contract."""

    ok: bool
    action: str
    schema_version: int = COMPONENT_RESULT_SCHEMA_VERSION
    game_dir: str = ""
    status: str = ""
    phase: str = ""
    manifest_id: str | None = None
    combination_id: str | None = None
    active_combination_id: str | None = None
    tasks_allowed: bool = True
    recovery_required: bool = False
    recovery_action: str = "none"
    conflicts: tuple[str, ...] = ()
    non_jp_conflicts: tuple[str, ...] = ()
    conflict_details: tuple[ConflictFinding, ...] = ()
    locale: str = ""
    modified_paths: tuple[str, ...] = ()
    missing_capabilities: tuple[str, ...] = ()
    existing_managed: tuple[str, ...] = ()
    pending_input_blocked: bool = False
    idempotent_noop: bool = False
    error: str = ""
    error_type: str = ""
    ledger: Mapping[str, Any] | None = field(default=None)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "schema_version": self.schema_version,
            "ok": self.ok,
            "action": self.action,
            "game_dir": self.game_dir,
            "status": self.status,
            "phase": self.phase or self.status,
            "manifest_id": self.manifest_id,
            "combination_id": self.combination_id,
            "active_combination_id": self.active_combination_id,
            "tasks_allowed": self.tasks_allowed,
            "recovery_required": self.recovery_required,
            "recovery_action": self.recovery_action,
        }
        if self.locale:
            out["locale"] = self.locale
        if self.conflicts:
            out["conflicts"] = list(self.conflicts)
        if self.non_jp_conflicts:
            out["non_jp_conflicts"] = list(self.non_jp_conflicts)
        if self.conflict_details:
            out["conflict_details"] = [c.to_dict() for c in self.conflict_details]
        if self.modified_paths:
            out["modified_paths"] = list(self.modified_paths)
        if self.missing_capabilities:
            out["missing_capabilities"] = list(self.missing_capabilities)
        if self.existing_managed:
            out["existing_managed"] = list(self.existing_managed)
        if self.pending_input_blocked:
            out["pending_input_blocked"] = True
        if self.idempotent_noop:
            out["idempotent_noop"] = True
        if self.error:
            out["error"] = self.error
        if self.error_type:
            out["error_type"] = self.error_type
        if self.ledger is not None:
            out["ledger"] = dict(self.ledger)
        return out
