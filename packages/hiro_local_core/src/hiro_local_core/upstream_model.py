"""Pure-Python domain model for upstream change detection, dependency impact mapping, and safety gating."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

CheckMode = Literal["manual", "scheduled"]
ImpactCategory = Literal[
    "no_adaptation",
    "adapter_only",
    "core_contract_change",
    "safety_conflict",
    "indeterminate",
]
ChangeKind = Literal[
    "added",
    "removed",
    "renamed",
    "signature_changed",
    "body_changed",
    "file_moved",
    "file_deleted",
    "analysis_failed",
]
KNOWN_CHANGE_KINDS: frozenset[str] = frozenset(
    {
        "added",
        "removed",
        "renamed",
        "signature_changed",
        "body_changed",
        "file_moved",
        "file_deleted",
        "analysis_failed",
    }
)
SafetySeverity = Literal["warn", "block"]

CATEGORY_PRECEDENCE: dict[ImpactCategory, int] = {
    "no_adaptation": 0,
    "adapter_only": 1,
    "indeterminate": 2,
    "core_contract_change": 3,
    "safety_conflict": 4,
}

SAFETY_RULE_MAP: dict[str, tuple[str, ...]] = {
    "src/hiro/runtime/guard.py": ("REDLINE_JEWEL", "REDLINE_RETIRE_DISCARD", "REDLINE_OTHER_DEVICE_START"),
    "src/hiro/loop/ap_refill.py": ("REDLINE_JEWEL",),
    "src/hiro/runtime/opening.py": ("REDLINE_OTHER_DEVICE_START",),
    "src/hiro/loop/comm_error.py": ("REDLINE_COMM_ERROR_TITLE",),
    "src/hiro/devices/gaku_autotools.py": ("REDLINE_INPUT_FREEZE_MANUAL_RECOVERY",),
    "src/hiro/devices/exam_direct.py": ("REDLINE_ATOMIC_R2_SOURCE",),
    "src/hiro/defaults/exam_state.py": ("REDLINE_ATOMIC_R2_SOURCE",),
    "src/hiro/defaults/exam_bridge.py": ("REDLINE_ATOMIC_R2_SOURCE",),
    "src/hiro/loop/reduce.py": ("REDLINE_ATOMIC_R2_SOURCE",),
    "src/hiro/brain/state.py": ("REDLINE_ATOMIC_R2_SOURCE",),
}

AREA_ADAPTER_MAP: dict[str, tuple[str, ...]] = {
    "device_factory": ("src/hiro_local/bridge/device_bridge.py",),
    "local_module": ("src/hiro_local/bridge/", "src/hiro_local/gaku_client/"),
    "r2_exam_direct": ("src/hiro_local/bridge/exam_r2.py", "src/hiro_local/gaku_client/r2.py"),
    "observation_boundary": ("src/hiro_local/bridge/exam_r2.py",),
    "lifecycle_admission": ("src/hiro_local/bridge/components_bridge.py",),
    "lifecycle_exit": ("src/hiro_local/bridge/device_bridge.py",),
    "runtime_handoff": ("src/hiro_local/bridge/device_bridge.py",),
    "unity_menu": ("src/hiro/devices/unity_menu.py",),
    "cli_components": ("src/hiro_local/bridge/components_bridge.py",),
    "desktop_component": ("src/hiro_local/bridge/components_bridge.py", "app/wire.go"),
    "safety_policy": ("src/hiro/runtime/guard.py", "src/hiro/loop/comm_error.py"),
    "host_bridge": ("src/hiro_local/bridge/",),
    "gaku_client": ("src/hiro_local/gaku_client/",),
    "local_store": ("src/hiro_local/store/",),
    "local_core": ("packages/hiro_local_core/src/hiro_local_core/",),
}

AREA_CONTRACT_MAP: dict[str, tuple[str, ...]] = {
    "r2_exam_direct": ("hiro_local_core.r2.R2Selector", "hiro_local_core.contracts.R2Sample"),
    "observation_boundary": ("hiro_local_core.r2.R2Selector", "hiro.contracts"),
    "device_factory": ("hiro_local_core.session.SessionBinder", "hiro.devices.base.Device"),
    "lifecycle_admission": ("hiro_local_core.components.ComponentCommandResult", "hiro_local_core.lease.LeaseRegistry"),
    "lifecycle_exit": ("hiro_local_core.session.Binding",),
    "cli_components": ("hiro_local_core.components.ComponentCommandResult",),
    "desktop_component": ("hiro_local_core.components.COMPONENT_RESULT_SCHEMA_VERSION",),
    "safety_policy": ("hiro.loop.errors.ResumeBlocked", "hiro.runtime.guard.DangerBlocked"),
    "local_core": ("hiro_local_core",),
}


@dataclass(frozen=True)
class UpstreamTrackingState:
    """Explicit pointer state separating checked, adopted, and candidate upstream commits."""

    last_checked_sha: str
    last_adopted_sha: str
    candidate_sha: str
    fork_sha: str
    previous_merge_base_sha: str
    current_merge_base_sha: str
    history_rewritten: bool
    merge_base_changed: bool
    already_adopted: bool
    check_mode: CheckMode = "manual"
    incremental_stats_paused: bool = False
    rewrite_basis: str = "linear_merge_base"

    def to_dict(self) -> dict[str, Any]:
        return {
            "last_checked_sha": self.last_checked_sha,
            "last_adopted_sha": self.last_adopted_sha,
            "candidate_sha": self.candidate_sha,
            "fork_sha": self.fork_sha,
            "previous_merge_base_sha": self.previous_merge_base_sha,
            "current_merge_base_sha": self.current_merge_base_sha,
            "history_rewritten": self.history_rewritten,
            "merge_base_changed": self.merge_base_changed,
            "already_adopted": self.already_adopted,
            "check_mode": self.check_mode,
            "incremental_stats_paused": self.incremental_stats_paused,
            "rewrite_basis": self.rewrite_basis,
        }


@dataclass(frozen=True)
class SymbolChange:
    """Detected symbol, signature, or file-level change between two commits."""

    file_path: str
    symbol: str
    change_kind: ChangeKind
    old_signature: str | None = None
    new_signature: str | None = None
    old_path: str | None = None
    details: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "file_path": self.file_path,
            "symbol": self.symbol,
            "change_kind": self.change_kind,
            "old_signature": self.old_signature,
            "new_signature": self.new_signature,
            "old_path": self.old_path,
            "details": self.details,
        }


@dataclass(frozen=True)
class SafetyRegressionSignal:
    """Safety redline regression detected on candidate upstream code."""

    rule_id: str
    file_path: str
    symbol: str
    severity: SafetySeverity
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "file_path": self.file_path,
            "symbol": self.symbol,
            "severity": self.severity,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class CouplingPoint:
    """Normalized dependency mapping entry derived from compat/patches.toml."""

    coupling_id: str
    area: str
    language: str
    host_file: str
    host_symbols: tuple[str, ...]
    local_imports: tuple[str, ...] = ()
    tests: tuple[str, ...] = ()
    migration_phase: str = ""
    reason: str = ""
    expected_call_order: str = ""
    affected_adapters: tuple[str, ...] = ()
    affected_contracts: tuple[str, ...] = ()
    affected_safety_rules: tuple[str, ...] = ()


@dataclass(frozen=True)
class ImpactItem:
    """Single actionable impact finding with affected files, symbols, and remediation."""

    category: ImpactCategory
    upstream_file: str
    upstream_symbol: str
    coupling_id: str | None
    affected_adapters: tuple[str, ...]
    affected_contracts: tuple[str, ...]
    affected_tests: tuple[str, ...]
    affected_safety_rules: tuple[str, ...]
    reason: str
    remediation: str
    blocks_upgrade: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "upstream_file": self.upstream_file,
            "upstream_symbol": self.upstream_symbol,
            "coupling_id": self.coupling_id,
            "affected_adapters": list(self.affected_adapters),
            "affected_contracts": list(self.affected_contracts),
            "affected_tests": list(self.affected_tests),
            "affected_safety_rules": list(self.affected_safety_rules),
            "reason": self.reason,
            "remediation": self.remediation,
            "blocks_upgrade": self.blocks_upgrade,
        }


@dataclass(frozen=True)
class ImpactAnalysisSummary:
    """Aggregated impact verdict distinguishing benefit, risk, and upgrade blocking."""

    overall_category: ImpactCategory
    upgrade_blocked: bool
    block_reasons: tuple[str, ...]
    benefit_level: str
    adaptation_risk: str
    items: tuple[ImpactItem, ...]
    safety_signals: tuple[SafetyRegressionSignal, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "overall_category": self.overall_category,
            "upgrade_blocked": self.upgrade_blocked,
            "block_reasons": list(self.block_reasons),
            "benefit_level": self.benefit_level,
            "adaptation_risk": self.adaptation_risk,
            "items": [item.to_dict() for item in self.items],
            "safety_signals": [sig.to_dict() for sig in self.safety_signals],
        }


def parse_coupling_points(raw_couplings: Sequence[Mapping[str, Any]]) -> tuple[CouplingPoint, ...]:
    """Parse raw compat/patches.toml coupling entries into typed CouplingPoint values."""
    points: list[CouplingPoint] = []
    for raw in raw_couplings:
        host_file = str(raw.get("host_file") or "").replace("\\", "/")
        area = str(raw.get("area") or "")
        adapters = tuple(str(x) for x in raw.get("affected_adapters") or AREA_ADAPTER_MAP.get(area, ()))
        contracts = tuple(str(x) for x in raw.get("affected_contracts") or AREA_CONTRACT_MAP.get(area, ()))
        safety = tuple(str(x) for x in raw.get("affected_safety_rules") or SAFETY_RULE_MAP.get(host_file, ()))
        points.append(
            CouplingPoint(
                coupling_id=str(raw.get("id") or ""),
                area=area,
                language=str(raw.get("language") or "python"),
                host_file=host_file,
                host_symbols=tuple(str(x) for x in raw.get("host_symbols") or ()),
                local_imports=tuple(str(x) for x in raw.get("local_imports") or ()),
                tests=tuple(str(x) for x in raw.get("tests") or ()),
                migration_phase=str(raw.get("migration_phase") or ""),
                reason=str(raw.get("reason") or ""),
                expected_call_order=str(raw.get("expected_call_order") or ""),
                affected_adapters=adapters,
                affected_contracts=contracts,
                affected_safety_rules=safety,
            )
        )
    return tuple(points)


def _match_coupling(
    file_path: str,
    symbol: str,
    old_path: str | None,
    couplings: Sequence[CouplingPoint],
) -> CouplingPoint | None:
    candidates = [file_path]
    if old_path:
        candidates.append(old_path)
    by_file = [c for c in couplings if c.host_file in candidates]
    if not by_file:
        return None
    for cp in by_file:
        if symbol and any(
            s == symbol or s.startswith(f"{symbol}.") or symbol.startswith(f"{s}.") for s in cp.host_symbols
        ):
            return cp
    return by_file[0]


def _is_contract_file(file_path: str) -> bool:
    return file_path == "src/hiro/plugins.py" or file_path.startswith(
        ("src/hiro/contracts", "packages/hiro_local_core/")
    )


def _is_interface_rename_or_sig(change: SymbolChange) -> bool:
    return change.change_kind in ("renamed", "signature_changed", "file_moved")


def _is_contract_breaking(change: SymbolChange, cp: CouplingPoint | None) -> bool:
    if _is_contract_file(change.file_path) and change.change_kind in (
        "removed",
        "renamed",
        "signature_changed",
        "file_deleted",
    ):
        return True
    if (
        cp is not None
        and change.change_kind in ("removed", "file_deleted")
        and (change.symbol in cp.host_symbols or change.change_kind == "file_deleted")
    ):
        return True
    return (
        change.file_path in ("src/hiro/loop/reduce.py", "src/hiro/brain/state.py", "src/hiro/loop/session.py")
        and change.change_kind in ("removed", "signature_changed", "body_changed")
        and change.symbol
        in (
            "_hold_remaining",
            "plausible_remaining",
            "Session.observe",
            "read_sources",
        )
    )


def derive_adaptation_risk(
    overall_category: ImpactCategory,
    items: Sequence[ImpactItem],
    overlap_paths: Sequence[str],
    overlap_hotspots: Sequence[str],
) -> str:
    """Compute adaptation risk independently from upstream benefit level."""
    if overall_category == "safety_conflict":
        return "阻断风险"
    if overall_category in ("core_contract_change", "indeterminate"):
        return "高风险"
    if overall_category == "adapter_only" or len(overlap_hotspots) >= 3 or len(overlap_paths) >= 8:
        return "高风险" if len(overlap_hotspots) >= 3 else "中风险"
    if items or overlap_paths:
        return "低至中风险"
    return "低风险"


def classify_impact(
    *,
    changed_files: Iterable[str],
    symbol_changes: Sequence[SymbolChange],
    safety_signals: Sequence[SafetyRegressionSignal],
    couplings: Sequence[CouplingPoint],
    tracking_state: UpstreamTrackingState | None = None,
    benefit_level: str = "中收益",
    overlap_paths: Sequence[str] = (),
    overlap_hotspots: Sequence[str] = (),
    unresolved_rewrite_paths: Sequence[str] = (),
) -> ImpactAnalysisSummary:
    """Classify upstream changes into 5 explicit categories with concrete files, symbols, and remediations."""
    items: list[ImpactItem] = []
    block_reasons: list[str] = []

    for sig in safety_signals:
        cp = _match_coupling(sig.file_path, sig.symbol, None, couplings)
        is_block = sig.severity == "block"
        if is_block:
            block_reasons.append(f"安全红线冲突[{sig.rule_id}]@{sig.file_path}:{sig.symbol}: {sig.reason}")
        items.append(
            ImpactItem(
                category="safety_conflict",
                upstream_file=sig.file_path,
                upstream_symbol=sig.symbol,
                coupling_id=cp.coupling_id if cp else None,
                affected_adapters=cp.affected_adapters if cp else AREA_ADAPTER_MAP.get("safety_policy", ()),
                affected_contracts=cp.affected_contracts if cp else AREA_CONTRACT_MAP.get("safety_policy", ()),
                affected_tests=cp.tests if cp else ("tests/test_pstack_guards.py",),
                affected_safety_rules=tuple(sorted({sig.rule_id, *(cp.affected_safety_rules if cp else ())})),
                reason=sig.reason,
                remediation="立即阻断升级并保留本地安全守卫实现；仅允许在隔离同步分支恢复红线拦截后再重新评估。",
                blocks_upgrade=is_block,
            )
        )

    if tracking_state is not None and tracking_state.history_rewritten and unresolved_rewrite_paths:
        sample = ", ".join(unresolved_rewrite_paths[:5])
        reason = f"上游发生历史重写/强制推送且存在 {len(unresolved_rewrite_paths)} 个非等价重写路径无法按线性增量判断（{sample}）"
        block_reasons.append(reason)
        items.append(
            ImpactItem(
                category="indeterminate",
                upstream_file=unresolved_rewrite_paths[0],
                upstream_symbol="*",
                coupling_id=None,
                affected_adapters=("src/hiro_local/bridge/",),
                affected_contracts=("hiro_local_core",),
                affected_tests=("tests/test_adr0003_m4_compat.py", "tests/test_upstream_triage.py"),
                affected_safety_rules=(),
                reason=reason,
                remediation="暂停自动增量统计，按树差异与补丁等价重建映射并人工复核全部非等价路径。",
                blocks_upgrade=True,
            )
        )

    covered_files: set[str] = {sig.file_path for sig in safety_signals}
    for ch in symbol_changes:
        cp = _match_coupling(ch.file_path, ch.symbol, ch.old_path, couplings)
        covered_files.add(ch.file_path)
        safety_rules = cp.affected_safety_rules if cp else SAFETY_RULE_MAP.get(ch.file_path, ())
        adapters = cp.affected_adapters if cp else ()
        contracts = cp.affected_contracts if cp else ()
        tests = cp.tests if cp else ()

        if ch.change_kind == "analysis_failed" or ch.change_kind not in KNOWN_CHANGE_KINDS:
            reason = f"上游变更分析失败或遇到未知变更类型（{ch.change_kind}）：{ch.file_path}:{ch.symbol}" + (
                f" ({ch.details})" if ch.details else ""
            )
            block_reasons.append(reason)
            items.append(
                ImpactItem(
                    category="indeterminate",
                    upstream_file=ch.file_path,
                    upstream_symbol=ch.symbol,
                    coupling_id=cp.coupling_id if cp else None,
                    affected_adapters=adapters or ("src/hiro_local/bridge/",),
                    affected_contracts=contracts or ("hiro_local_core",),
                    affected_tests=tests or ("tests/test_upstream_triage.py", "tests/test_adr0003_m4_compat.py"),
                    affected_safety_rules=safety_rules,
                    reason=reason,
                    remediation="静态分析失败或输入格式未知，已按 fail-closed 阻断升级，请人工核对原始文件。",
                    blocks_upgrade=True,
                )
            )
        elif _is_contract_breaking(ch, cp):
            reason = f"核心/插件契约变更（{ch.change_kind}）：{ch.file_path}:{ch.symbol}" + (
                f" ({ch.details})" if ch.details else ""
            )
            block_reasons.append(reason)
            items.append(
                ImpactItem(
                    category="core_contract_change",
                    upstream_file=ch.file_path,
                    upstream_symbol=ch.symbol,
                    coupling_id=cp.coupling_id if cp else None,
                    affected_adapters=adapters or ("src/hiro_local/bridge/",),
                    affected_contracts=contracts or ("hiro.plugins", "hiro_local_core"),
                    affected_tests=tests or ("tests/test_adr0003_m0_compat.py", "tests/test_adr0003_m4_compat.py"),
                    affected_safety_rules=safety_rules,
                    reason=reason,
                    remediation="核对契约版本与接线顺序，先更新桥接契约测试与独立核心（如确需变更）后再放行。",
                    blocks_upgrade=True,
                )
            )
        elif cp is not None or _is_interface_rename_or_sig(ch):
            if ch.change_kind == "body_changed" and cp is None:
                continue
            detail_msg = ch.details or (
                f"{ch.old_signature} -> {ch.new_signature}" if ch.old_signature or ch.new_signature else ch.change_kind
            )
            items.append(
                ImpactItem(
                    category="adapter_only",
                    upstream_file=ch.file_path,
                    upstream_symbol=ch.symbol,
                    coupling_id=cp.coupling_id if cp else None,
                    affected_adapters=adapters
                    or ("src/hiro_local/bridge/device_bridge.py", "src/hiro_local/bridge/exam_r2.py"),
                    affected_contracts=contracts,
                    affected_tests=tests or ("tests/test_adr0003_m4_compat.py",),
                    affected_safety_rules=safety_rules,
                    reason=f"上游宿主接口/行为变化（{ch.change_kind}）：{detail_msg}",
                    remediation="仅更新 hiro_local.bridge / 宿主接线映射并重跑兼容矩阵与桥接测试，hiro_local_core 与 GakuAutoTools 保持零改动。",
                    blocks_upgrade=False,
                )
            )

    for rel in sorted(set(changed_files)):
        norm = rel.replace("\\", "/")
        if norm in covered_files:
            continue
        cp = _match_coupling(norm, "", None, couplings)
        if cp is not None:
            items.append(
                ImpactItem(
                    category="adapter_only",
                    upstream_file=norm,
                    upstream_symbol=", ".join(cp.host_symbols) or "*",
                    coupling_id=cp.coupling_id,
                    affected_adapters=cp.affected_adapters,
                    affected_contracts=cp.affected_contracts,
                    affected_tests=cp.tests,
                    affected_safety_rules=cp.affected_safety_rules,
                    reason=f"触及已登记耦合文件 {norm}（{cp.area}），需复核接线与调用顺序",
                    remediation=f"运行耦合测试 {', '.join(cp.tests) or 'compat_verify'}，必要时仅调整适配层 {cp.affected_adapters or ('bridge',)}。",
                    blocks_upgrade=False,
                )
            )

    if not items:
        overall: ImpactCategory = "no_adaptation"
    else:
        overall = max((it.category for it in items), key=lambda c: CATEGORY_PRECEDENCE[c])

    upgrade_blocked = any(it.blocks_upgrade for it in items)
    risk = derive_adaptation_risk(overall, items, overlap_paths, overlap_hotspots)
    return ImpactAnalysisSummary(
        overall_category=overall,
        upgrade_blocked=upgrade_blocked,
        block_reasons=tuple(dict.fromkeys(block_reasons)),
        benefit_level=benefit_level,
        adaptation_risk=risk,
        items=tuple(items),
        safety_signals=tuple(safety_signals),
    )
