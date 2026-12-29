"""5-state GakuLocalify migration classifier, preview diff, resource readiness checker, and LocalifyDataTool wrapper."""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from hiro_local.store.component_store import (
    ComponentStorePathError,
    has_reparse_point_or_symlink,
    is_pe_x64,
    safe_target_path,
    sha256_file,
)
from hiro_local_core import KNOWN_NON_JP_CONFLICTS

LOCALIFY_DATA_TOOL_SHA256 = "22ef847ef66e457e73363905e1c4cac37e6c2dfab5f2e70f8ae58283abef447f"

GAKULOADER_V1_2_2_LOADER_SHA256 = "e8cc49ee6b5566b6df8518929dda5fd955a0d5ae9bc56b1e54fc4467b06ab3e1"
GAKULOCALIFY_HOSTED_V3_6_2_GAKU2_DLL_SHA256 = "bbc2e9d61ee820d28d3fc23ed741c8aa8a49c4ed0e844629957b60702cfdcc44"

DEFAULT_APPROVED_LOADER_SHA256S: frozenset[str] = frozenset({GAKULOADER_V1_2_2_LOADER_SHA256})
DEFAULT_APPROVED_HOSTED_DLL_SHA256S: frozenset[str] = frozenset({GAKULOCALIFY_HOSTED_V3_6_2_GAKU2_DLL_SHA256})

MigrationState = Literal[
    "fresh_install",
    "legacy_standalone",
    "hosted_ready",
    "coexisting_both",
    "interrupted_migration",
]

MIGRATION_STATES: tuple[MigrationState, ...] = (
    "fresh_install",
    "legacy_standalone",
    "hosted_ready",
    "coexisting_both",
    "interrupted_migration",
)

_COMPLETE_JOURNAL_PHASES: frozenset[str] = frozenset({"verified", "active", "complete", "completed", "rolled_back"})
_MIGRATED_JOURNAL_PHASES: frozenset[str] = _COMPLETE_JOURNAL_PHASES - {"rolled_back"}
_FONT_EXTS: frozenset[str] = frozenset({".otf", ".ttf", ".ttc"})


class LocalifyMigrationError(RuntimeError):
    """Base error for GakuLocalify migration classification, safety checks, or tool execution."""


class LocalifyDataToolError(LocalifyMigrationError):
    """Raised when LocalifyDataTool.exe fails verification, safety checks, or returns non-zero."""


def _find_child_ci(parent: Path, name: str) -> Path | None:
    """Case-insensitive direct child lookup without assuming OS case semantics."""
    if not parent.is_dir():
        return None
    want = name.lower()
    for child in parent.iterdir():
        if child.name.lower() == want:
            return child
    return None


def _is_strictly_outside(path: Path, root: Path) -> bool:
    """Return True iff resolved path is neither equal to nor inside resolved root."""
    p = path.resolve()
    r = root.resolve()
    return p != r and r not in p.parents


def _safe_rel_under(root: Path, rel_path: str) -> Path:
    if not rel_path or rel_path.startswith(("/", "\\")) or ":" in rel_path.split("/")[0]:
        raise LocalifyMigrationError(f"非法相对路径（绝对路径或盘符）：{rel_path!r}")
    parts = rel_path.replace("\\", "/").split("/")
    if any(part == ".." for part in parts):
        raise LocalifyMigrationError(f"非法相对路径（路径越界）：{rel_path!r}")
    try:
        target = safe_target_path(root, rel_path)
    except ComponentStorePathError as exc:
        raise LocalifyMigrationError(str(exc)) from exc
    if has_reparse_point_or_symlink(target, stop_at=root):
        raise LocalifyMigrationError(f"检测到符号链接或重解析点，拒绝访问：{rel_path!r}")
    return target


def _check_interrupted_markers(base_root: Path, reasons: list[str]) -> tuple[bool, bool]:
    """Inspect a candidate data root for incomplete markers; returns (interrupted, has_completed_migration)."""
    found = False
    completed_migration = False
    if not base_root.is_dir():
        return False, False

    pdata = _find_child_ci(base_root, "PluginData")
    loc_pd = _find_child_ci(pdata, "gakumas.localify") if pdata else None
    if loc_pd and loc_pd.is_dir():
        fresh_flag = _find_child_ci(loc_pd, "fresh-initializing.json")
        if fresh_flag is not None:
            reasons.append(f"pending_fresh_init:{fresh_flag.name}")
            found = True
        updates_dir = _find_child_ci(loc_pd, "updates")
        if updates_dir is not None and updates_dir.is_dir():
            try:
                if any(updates_dir.iterdir()):
                    reasons.append("pending_update_sandbox")
                    found = True
            except OSError:
                reasons.append("unreadable_update_sandbox")
                found = True
        migrations_dir = _find_child_ci(loc_pd, "migrations")
        if migrations_dir is not None and migrations_dir.is_dir():
            for mig_sub in sorted(migrations_dir.iterdir()):
                if not mig_sub.is_dir():
                    continue
                journal = _find_child_ci(mig_sub, "journal.json")
                if journal is None:
                    reasons.append(f"incomplete_migration_dir:{mig_sub.name}")
                    found = True
                    continue
                try:
                    jdata = json.loads(journal.read_text(encoding="utf-8-sig"))
                except (OSError, ValueError):
                    reasons.append(f"corrupt_migration_journal:{mig_sub.name}")
                    found = True
                    continue
                phase = str(jdata.get("phase") or jdata.get("state") or "").strip().lower()
                if phase not in _COMPLETE_JOURNAL_PHASES:
                    reasons.append(f"incomplete_migration_journal:{mig_sub.name}:{phase or 'missing'}")
                    found = True
                elif phase in _MIGRATED_JOURNAL_PHASES:
                    completed_migration = True

    return found, completed_migration


def _scan_part_files(root: Path, reasons: list[str]) -> bool:
    found = False
    if not root.is_dir():
        return False
    for entry in root.iterdir():
        if entry.is_file() and entry.name.lower().endswith(".hiro.part"):
            reasons.append(f"leftover_part_file:{entry.name}")
            found = True
    return found


def classify_localify_installation(
    game_dir: Path,
    *,
    approved_loader_sha256s: frozenset[str] = DEFAULT_APPROVED_LOADER_SHA256S,
    approved_hosted_dll_sha256s: frozenset[str] = DEFAULT_APPROVED_HOSTED_DLL_SHA256S,
    hash_and_arch: Callable[[Path], tuple[str, bool]] | None = None,
) -> tuple[MigrationState, list[str]]:
    """Classify game_dir into one of the 5 migration states with structured evidence reasons."""
    _sha_and_x64 = hash_and_arch or (lambda p: (sha256_file(p), is_pe_x64(p)))
    reasons: list[str] = []
    if not game_dir.is_dir():
        return "fresh_install", ["game_dir_missing"]

    if has_reparse_point_or_symlink(game_dir):
        reasons.append("reparse_point_game_dir")

    interrupted = _scan_part_files(game_dir, reasons)
    legacy_root = _find_child_ci(game_dir, "gakumas-local")
    gaku_root = _find_child_ci(game_dir, "GakuLoader")

    gaku_completed_migration = False
    for cand_root in (gaku_root, legacy_root):
        if cand_root is not None and cand_root.is_dir():
            if has_reparse_point_or_symlink(cand_root, stop_at=game_dir):
                reasons.append(f"reparse_point:{cand_root.name}")
                interrupted = True
            cand_interrupted, cand_completed = _check_interrupted_markers(cand_root, reasons)
            if cand_interrupted:
                interrupted = True
            if cand_root is gaku_root and cand_completed:
                gaku_completed_migration = True

    plugins_dir = _find_child_ci(gaku_root, "plugins") if gaku_root else None
    if plugins_dir is not None and _scan_part_files(plugins_dir, reasons):
        interrupted = True

    has_legacy = False
    has_hosted = False

    if legacy_root is not None and legacy_root.is_dir():
        # Legacy data exists unless it only holds a completed layout marker without standalone files.
        legacy_cfg = _find_child_ci(legacy_root, "config.json")
        legacy_loc_cfg = _find_child_ci(legacy_root, "localizationConfig.json")
        legacy_files = _find_child_ci(legacy_root, "local-files")
        legacy_tex = _find_child_ci(legacy_root, "texture2d")
        legacy_ver = _find_child_ci(legacy_root, "version.txt")
        if any(x is not None for x in (legacy_cfg, legacy_loc_cfg, legacy_files, legacy_tex, legacy_ver)):
            if gaku_completed_migration:
                reasons.append(f"retained_legacy_data_root:{legacy_root.name}")
            else:
                has_legacy = True
                reasons.append(f"legacy_data_root:{legacy_root.name}")
        legacy_pd = _find_child_ci(legacy_root, "PluginData")
        legacy_loc_pd = _find_child_ci(legacy_pd, "gakumas.localify") if legacy_pd else None
        if legacy_loc_pd and _find_child_ci(legacy_loc_pd, "layout.json") is not None:
            has_hosted = True
            reasons.append("hosted_layout_in_legacy_root")

    # Root DLL scan (case-insensitive)
    root_version_dlls: list[Path] = []
    for entry in sorted(game_dir.iterdir()):
        if not entry.is_file() or not entry.name.lower().endswith(".dll"):
            continue
        low_name = entry.name.lower()
        if low_name == "version.dll":
            root_version_dlls.append(entry)
            sha, x64_ok = _sha_and_x64(entry)
            if sha not in approved_loader_sha256s:
                has_legacy = True
                reasons.append(f"root_non_hosted_proxy:{entry.name}:{sha[:12]}")
            elif not x64_ok:
                interrupted = True
                reasons.append(f"root_loader_wrong_arch:{entry.name}")
            else:
                reasons.append(f"approved_loader_present:{entry.name}")
        elif any(marker in entry.stem.lower() for marker in KNOWN_NON_JP_CONFLICTS):
            has_legacy = True
            reasons.append(f"root_localify_dll:{entry.name}")

    if len(root_version_dlls) > 1:
        reasons.append("case_insensitive_version_dll_collision")
        interrupted = True

    # Hosted plugin scan (case-insensitive)
    if plugins_dir is not None and plugins_dir.is_dir():
        hosted_matches: list[Path] = []
        for entry in sorted(plugins_dir.iterdir()):
            if not entry.is_file() or not entry.name.lower().endswith(".dll"):
                continue
            low_stem = entry.stem.lower()
            if entry.name.lower() == "gakulocalify.dll" or any(m in low_stem for m in KNOWN_NON_JP_CONFLICTS):
                hosted_matches.append(entry)
        if hosted_matches:
            has_hosted = True
            if len(hosted_matches) > 1:
                reasons.append("duplicate_localify_plugins:" + ",".join(p.name for p in hosted_matches))
                interrupted = True
            for p in hosted_matches:
                sha, x64_ok = _sha_and_x64(p)
                if sha in approved_hosted_dll_sha256s and x64_ok and p.name.lower() == "gakulocalify.dll":
                    reasons.append(f"approved_hosted_plugin:{p.name}")
                else:
                    reasons.append(f"unapproved_hosted_plugin:{p.name}:{sha[:12]}")

    if gaku_root is not None and gaku_root.is_dir():
        g_pd = _find_child_ci(gaku_root, "PluginData")
        g_loc_pd = _find_child_ci(g_pd, "gakumas.localify") if g_pd else None
        if g_loc_pd and _find_child_ci(g_loc_pd, "layout.json") is not None:
            has_hosted = True
            reasons.append("hosted_layout_in_gakuloader_root")

    if interrupted:
        return "interrupted_migration", reasons
    if has_legacy and has_hosted:
        return "coexisting_both", reasons
    if has_legacy:
        return "legacy_standalone", reasons
    if has_hosted:
        return "hosted_ready", reasons
    return "fresh_install", reasons


@dataclass(frozen=True)
class ResourceReadiness:
    """Read-only verification of Hosted GakuLocalify resource layout, active packs, fonts, and overrides."""

    ready: bool
    local_root: str
    layout_present: bool = False
    index_present: bool = False
    active_translation: str | None = None
    active_texture: str | None = None
    fonts: tuple[str, ...] = ()
    overrides_present: bool = False
    override_files: int = 0
    fresh_initializing: bool = False
    pending_updates: bool = False
    blockers: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "ready": self.ready,
            "local_root": self.local_root,
            "layout_present": self.layout_present,
            "index_present": self.index_present,
            "active_translation": self.active_translation,
            "active_texture": self.active_texture,
            "fonts": list(self.fonts),
            "overrides_present": self.overrides_present,
            "override_files": self.override_files,
            "fresh_initializing": self.fresh_initializing,
            "pending_updates": self.pending_updates,
            "blockers": list(self.blockers),
        }


def inspect_resource_readiness(local_root: Path) -> ResourceReadiness:
    """Verify PluginData/gakumas.localify layout, index, active packs, fonts, overrides, and no pending txn."""
    blockers: list[str] = []
    if not local_root.is_dir():
        return ResourceReadiness(ready=False, local_root=str(local_root), blockers=("local_root_missing",))

    pdata = _find_child_ci(local_root, "PluginData")
    loc_pd = _find_child_ci(pdata, "gakumas.localify") if pdata else None
    udata = _find_child_ci(local_root, "UserData")
    loc_ud = _find_child_ci(udata, "gakumas.localify") if udata else None

    layout_present = False
    index_present = False
    fresh_init = False
    pending_updates = False
    active_trans: str | None = None
    active_tex: str | None = None

    if loc_pd is None or not loc_pd.is_dir():
        blockers.append("missing_plugin_data_dir")
    else:
        if _find_child_ci(loc_pd, "fresh-initializing.json") is not None:
            fresh_init = True
            blockers.append("fresh_initializing_in_progress")

        updates_dir = _find_child_ci(loc_pd, "updates")
        if updates_dir is not None and updates_dir.is_dir():
            try:
                if any(updates_dir.iterdir()):
                    pending_updates = True
                    blockers.append("pending_update_sandbox")
            except OSError:
                pending_updates = True
                blockers.append("unreadable_update_sandbox")

        layout_file = _find_child_ci(loc_pd, "layout.json")
        if layout_file is not None and layout_file.is_file():
            try:
                ldata = json.loads(layout_file.read_text(encoding="utf-8-sig"))
                if isinstance(ldata, dict) and ldata.get("layoutVersion"):
                    layout_present = True
                else:
                    blockers.append("invalid_layout_json")
            except (OSError, ValueError):
                blockers.append("corrupt_layout_json")
        else:
            blockers.append("missing_layout_json")

        index_file = _find_child_ci(loc_pd, "resource-index.json")
        if index_file is not None and index_file.is_file():
            try:
                idata = json.loads(index_file.read_text(encoding="utf-8-sig"))
                if isinstance(idata, dict):
                    index_present = True
                    at = idata.get("activeTranslation")
                    if isinstance(at, dict) and at.get("id"):
                        active_trans = str(at["id"])
                    ax = idata.get("activeTexture")
                    if isinstance(ax, dict) and ax.get("id"):
                        active_tex = str(ax["id"])
                else:
                    blockers.append("invalid_resource_index")
            except (OSError, ValueError):
                blockers.append("corrupt_resource_index")
        else:
            blockers.append("missing_resource_index")

    if not active_trans:
        blockers.append("missing_active_translation")

    overrides_present = False
    override_files = 0
    fonts: list[str] = []
    if loc_ud is not None and loc_ud.is_dir():
        ov_dir = _find_child_ci(loc_ud, "overrides")
        if ov_dir is not None and ov_dir.is_dir():
            overrides_present = True
            for fp in sorted(ov_dir.rglob("*")):
                if fp.is_file():
                    override_files += 1
                    if fp.suffix.lower() in _FONT_EXTS:
                        fonts.append(fp.relative_to(local_root).as_posix())
        # Also detect fonts inside legacy-import or active pack directories
        for sub_name in ("legacy-import", "resources", "fonts"):
            sub = _find_child_ci(loc_ud, sub_name)
            if sub is not None and sub.is_dir():
                for fp in sorted(sub.rglob("*")):
                    if fp.is_file() and fp.suffix.lower() in _FONT_EXTS:
                        fonts.append(fp.relative_to(local_root).as_posix())

    if loc_pd is not None and loc_pd.is_dir():
        for sub_name in ("resources", "packs", "fonts"):
            sub = _find_child_ci(loc_pd, sub_name)
            if sub is not None and sub.is_dir():
                for fp in sorted(sub.rglob("*")):
                    if fp.is_file() and fp.suffix.lower() in _FONT_EXTS:
                        fonts.append(fp.relative_to(local_root).as_posix())

    ready = (
        layout_present
        and index_present
        and bool(active_trans)
        and not fresh_init
        and not pending_updates
        and not blockers
    )
    return ResourceReadiness(
        ready=ready,
        local_root=str(local_root),
        layout_present=layout_present,
        index_present=index_present,
        active_translation=active_trans,
        active_texture=active_tex,
        fonts=tuple(sorted(set(fonts))),
        overrides_present=overrides_present,
        override_files=override_files,
        fresh_initializing=fresh_init,
        pending_updates=pending_updates,
        blockers=tuple(blockers),
    )


@dataclass
class MigrationPreview:
    """Read-only diff summarizing source, target, SHA256s, space, conflicts, blockers, and recovery point."""

    state: MigrationState
    game_dir: str
    local_root: str
    migration_id: str
    recovery_point: str
    sources: list[dict[str, Any]] = field(default_factory=list)
    targets: list[dict[str, Any]] = field(default_factory=list)
    free_bytes: int = 0
    required_bytes: int = 0
    space_ok: bool = True
    conflicts: list[str] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    needs_manual: bool = False
    actions: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "game_dir": self.game_dir,
            "local_root": self.local_root,
            "migration_id": self.migration_id,
            "recovery_point": self.recovery_point,
            "sources": list(self.sources),
            "targets": list(self.targets),
            "free_bytes": self.free_bytes,
            "required_bytes": self.required_bytes,
            "space_ok": self.space_ok,
            "conflicts": list(self.conflicts),
            "blockers": list(self.blockers),
            "reasons": list(self.reasons),
            "needs_manual": self.needs_manual,
            "actions": list(self.actions),
        }


def build_migration_preview(
    game_dir: Path,
    *,
    local_root: Path | None = None,
    migration_id: str = "preview",
    recovery_point: str = "",
    max_hash_files: int = 5000,
) -> MigrationPreview:
    """Produce a strictly read-only migration preview diff without mutating the game directory."""
    state, reasons = classify_localify_installation(game_dir)
    resolved_local = local_root or (_find_child_ci(game_dir, "gakumas-local") or (game_dir / "gakumas-local"))
    preview = MigrationPreview(
        state=state,
        game_dir=str(game_dir),
        local_root=str(resolved_local),
        migration_id=migration_id,
        recovery_point=recovery_point,
        reasons=list(reasons),
    )

    if state == "interrupted_migration":
        preview.blockers.append("interrupted_migration_requires_recovery_first")
        preview.needs_manual = True
    if state == "coexisting_both":
        preview.conflicts.append("coexisting_legacy_and_hosted")
        preview.needs_manual = True

    if any(r.startswith(("root_non_hosted_proxy:", "root_localify_dll:")) for r in reasons):
        preview.actions.append("keep_legacy_proxy_out_of_plugins_backup_only")

    hashed_count = 0
    total_size = 0
    if resolved_local.is_dir():
        if has_reparse_point_or_symlink(resolved_local, stop_at=game_dir):
            preview.blockers.append("local_root_is_reparse_point")
            preview.needs_manual = True
        else:
            for item_name in ("config.json", "localizationConfig.json", "version.txt", "local-files", "texture2d"):
                cand = _find_child_ci(resolved_local, item_name)
                if cand is None:
                    continue
                files_iter = [cand] if cand.is_file() else sorted(p for p in cand.rglob("*") if p.is_file())
                for fp in files_iter:
                    rel = fp.relative_to(resolved_local).as_posix()
                    if has_reparse_point_or_symlink(fp, stop_at=resolved_local):
                        preview.blockers.append(f"reparse_point_in_source:{rel}")
                        preview.needs_manual = True
                        continue
                    size = fp.stat().st_size
                    total_size += size
                    entry: dict[str, Any] = {"rel_path": rel, "size": size}
                    if hashed_count < max_hash_files:
                        entry["sha256"] = sha256_file(fp)
                        hashed_count += 1
                    preview.sources.append(entry)

                    # Expected single-root destination under LocalifyDataTool layout v2
                    if rel.lower() == "config.json":
                        dst_rel = "Configs/gakumas.localify/program.json"
                    elif rel.lower() == "localizationconfig.json":
                        dst_rel = "Configs/gakumas.localify/localization.json"
                    else:
                        dst_rel = f"UserData/gakumas.localify/legacy-import/{migration_id}/{rel}"
                    dst = resolved_local / dst_rel
                    dst_entry: dict[str, Any] = {"rel_path": dst_rel, "exists": dst.is_file()}
                    if dst.is_file():
                        dst_sha = sha256_file(dst)
                        dst_entry["sha256"] = dst_sha
                        if entry.get("sha256") and dst_sha != entry["sha256"]:
                            preview.conflicts.append(f"target_hash_mismatch:{dst_rel}")
                            preview.needs_manual = True
                    preview.targets.append(dst_entry)

    # Space check (require at least 1x copy overhead + 64 MiB headroom)
    probe_dir = resolved_local if resolved_local.is_dir() else (game_dir if game_dir.is_dir() else Path.cwd())
    try:
        usage = shutil.disk_usage(probe_dir)
        preview.free_bytes = int(usage.free)
    except OSError:
        preview.free_bytes = 0
    preview.required_bytes = total_size + 64 * 1024 * 1024
    if preview.free_bytes and preview.free_bytes < preview.required_bytes:
        preview.space_ok = False
        preview.blockers.append("insufficient_disk_space")

    return preview


def verify_plan_report(plan_path: Path, *, local_root: Path) -> dict[str, Any]:
    """Validate a LocalifyDataTool plan JSON before apply: outside root, no blockers/conflicts, exact hashes."""
    if not _is_strictly_outside(plan_path, local_root):
        raise LocalifyMigrationError(f"迁移计划文件必须位于数据根目录之外：{plan_path}")
    if not plan_path.is_file():
        raise LocalifyMigrationError(f"迁移计划文件不存在：{plan_path}")
    try:
        plan = json.loads(plan_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise LocalifyMigrationError(f"迁移计划文件无法解析：{exc}") from exc
    if not isinstance(plan, dict):
        raise LocalifyMigrationError("迁移计划文件必须是 JSON 对象")

    if plan.get("state") != "planned":
        raise LocalifyMigrationError(f"迁移计划状态异常：{plan.get('state')!r}（期望 'planned'）")
    blockers = plan.get("blockers") or []
    conflicts = plan.get("conflicts") or []
    if blockers:
        raise LocalifyMigrationError("迁移计划包含阻断项：" + ", ".join(str(b) for b in blockers))
    if conflicts:
        raise LocalifyMigrationError("迁移计划包含冲突项：" + ", ".join(str(c) for c in conflicts))

    for item in plan.get("files") or []:
        if not isinstance(item, Mapping):
            raise LocalifyMigrationError("迁移计划 files 条目格式非法")
        src_rel = str(item.get("source") or "")
        dst_rel = str(item.get("target") or "")
        want_sha = str(item.get("sha256") or "")
        src_path = _safe_rel_under(local_root, src_rel)
        dst_path = _safe_rel_under(local_root, dst_rel)
        if not src_path.is_file():
            raise LocalifyMigrationError(f"迁移源文件缺失：{src_rel}")
        if want_sha and sha256_file(src_path) != want_sha:
            raise LocalifyMigrationError(f"迁移源文件摘要已变化：{src_rel}")
        if dst_path.is_file() and want_sha:
            got_dst_sha = sha256_file(dst_path)
            if got_dst_sha != want_sha:
                raise LocalifyMigrationError(f"目标文件已存在且内容摘要不一致，已中止写入以保护现有数据：{dst_rel}")
    return plan


@dataclass(frozen=True)
class DataToolResult:
    """Parsed JSON result from a single LocalifyDataTool.exe invocation."""

    ok: bool
    command: str
    returncode: int
    state: str
    payload: Mapping[str, Any]
    stdout: str = ""
    stderr: str = ""


class LocalifyDataToolRunner:
    """Safe wrapper around LocalifyDataTool.exe enforcing binary digest, x64 PE, and single-root rules."""

    def __init__(
        self,
        exe_path: Path,
        *,
        expected_sha256: str = LOCALIFY_DATA_TOOL_SHA256,
        verify_binary: bool = True,
        exec_fn: Callable[[Sequence[str]], tuple[int, str, str]] | None = None,
    ) -> None:
        self.exe_path = Path(exe_path)
        self.expected_sha256 = expected_sha256
        self.verify_binary = verify_binary
        self._exec_fn = exec_fn

    def _validate_binary(self) -> None:
        if self._exec_fn is not None and not self.verify_binary:
            return
        if not self.exe_path.is_file():
            raise LocalifyDataToolError(f"LocalifyDataTool 不存在：{self.exe_path}")
        if self.verify_binary:
            if not is_pe_x64(self.exe_path):
                raise LocalifyDataToolError(f"LocalifyDataTool 不是有效的 x64 PE 可执行文件：{self.exe_path}")
            got = sha256_file(self.exe_path)
            if self.expected_sha256 and got != self.expected_sha256:
                raise LocalifyDataToolError(f"LocalifyDataTool SHA256 不匹配：实际 {got}，期望 {self.expected_sha256}")

    def _run(self, command: str, args: Sequence[str]) -> DataToolResult:
        self._validate_binary()
        cmd = [str(self.exe_path), command, *args]
        if self._exec_fn is not None:
            rc, stdout, stderr = self._exec_fn(cmd)
        else:
            proc = subprocess.run(  # noqa: S603
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
                check=False,
            )
            rc, stdout, stderr = proc.returncode, proc.stdout, proc.stderr

        payload: dict[str, Any] = {}
        if stdout.strip():
            try:
                parsed = json.loads(stdout)
                if isinstance(parsed, dict):
                    payload = parsed
            except ValueError as exc:
                if rc == 0:
                    raise LocalifyDataToolError(
                        f"LocalifyDataTool {command} 输出不是合法 JSON：{stdout[:200]!r}"
                    ) from exc
        if rc != 0:
            detail = stderr.strip() or stdout.strip() or f"exit={rc}"
            raise LocalifyDataToolError(f"LocalifyDataTool {command} 执行失败（{detail}）")
        return DataToolResult(
            ok=True,
            command=command,
            returncode=rc,
            state=str(payload.get("state") or ""),
            payload=payload,
            stdout=stdout,
            stderr=stderr,
        )

    def status(self, local_root: Path) -> DataToolResult:
        return self._run("status", ["--local-root", str(local_root)])

    def recover_updates(self, local_root: Path) -> DataToolResult:
        return self._run("recover-updates", ["--local-root", str(local_root)])

    def plan(self, local_root: Path, migration_id: str, plan_path: Path) -> DataToolResult:
        if not migration_id.strip():
            raise LocalifyMigrationError("migration_id 不能为空")
        if not _is_strictly_outside(plan_path, local_root):
            raise LocalifyMigrationError(f"迁移计划文件必须输出到数据根目录之外：{plan_path}")
        if plan_path.exists():
            raise LocalifyMigrationError(f"迁移计划目标文件已存在（LocalifyDataTool 要求新文件）：{plan_path}")
        plan_path.parent.mkdir(parents=True, exist_ok=True)
        return self._run(
            "plan",
            ["--local-root", str(local_root), "--migration-id", migration_id, "--plan", str(plan_path)],
        )

    def apply(self, local_root: Path, plan_path: Path) -> DataToolResult:
        verify_plan_report(plan_path, local_root=local_root)
        return self._run("apply", ["--local-root", str(local_root), "--plan", str(plan_path)])


def execute_localify_migration(
    runner: LocalifyDataToolRunner,
    *,
    local_root: Path,
    migration_id: str,
    plan_path: Path,
    recover_pending: bool = True,
) -> dict[str, Any]:
    """Execute strict single-root LocalifyDataTool sequence: status -> recover -> plan -> verify -> apply -> status."""
    if not _is_strictly_outside(plan_path, local_root):
        raise LocalifyMigrationError(f"迁移计划文件必须位于数据根目录之外：{plan_path}")

    before = runner.status(local_root)
    recovered_txns = 0
    if recover_pending:
        pdata = _find_child_ci(local_root, "PluginData")
        loc_pd = _find_child_ci(pdata, "gakumas.localify") if pdata else None
        updates_dir = _find_child_ci(loc_pd, "updates") if loc_pd else None
        has_updates = bool(updates_dir and updates_dir.is_dir() and any(updates_dir.iterdir()))
        if has_updates:
            rec = runner.recover_updates(local_root)
            recovered_txns = int(rec.payload.get("recoveredTransactions") or 0)

    plan_res = runner.plan(local_root, migration_id, plan_path)
    verified_plan = verify_plan_report(plan_path, local_root=local_root)
    apply_res = runner.apply(local_root, plan_path)
    after = runner.status(local_root)
    if after.state != "active":
        raise LocalifyMigrationError(f"迁移应用后状态不是 active：{after.state!r}")

    raw_files = plan_res.payload.get("files")
    if isinstance(raw_files, (list, tuple)):
        planned_files = len(raw_files)
    elif isinstance(raw_files, bool):
        planned_files = len(verified_plan.get("files") or [])
    elif isinstance(raw_files, int):
        planned_files = raw_files
    elif raw_files is not None and str(raw_files).strip().isdigit():
        planned_files = int(str(raw_files).strip())
    else:
        planned_files = len(verified_plan.get("files") or [])

    return {
        "migration_id": migration_id,
        "local_root": str(local_root),
        "plan_path": str(plan_path),
        "before_state": before.state,
        "recovered_transactions": recovered_txns,
        "planned_files": planned_files,
        "applied_files_verified": int(apply_res.payload.get("filesVerified") or 0),
        "source_policy": str(apply_res.payload.get("sourcePolicy") or "retained"),
        "after_state": after.state,
        "after_payload": dict(after.payload),
    }
