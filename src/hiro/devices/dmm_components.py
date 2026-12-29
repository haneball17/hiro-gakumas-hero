"""Windows DMM GakuLoader / GakuAutoTools 固定组件清单与事务型安装、升级、恢复管理（ADR-0003 M3）。"""

from __future__ import annotations

import contextlib
import importlib.metadata
import json
import os
import shutil
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from hiro.devices.dmm_locale import resolve_dmm_locale
from hiro.devices.gaku_autotools import ReadinessReport, normalize_install_dir
from hiro.devices.localify_migration import (
    GAKULOADER_V1_2_2_LOADER_SHA256,
    GAKULOCALIFY_HOSTED_V3_6_2_GAKU2_DLL_SHA256,
    LOCALIFY_DATA_TOOL_SHA256,
    classify_localify_installation,
)
from hiro_local.bridge.components_bridge import build_status_result, inspect_component_directory
from hiro_local.store.component_store import (
    LEDGER_FILENAME,
    ComponentStorePathError,
    IniFormatError,
    JsonLedgerStore,
    compute_disk_and_backup_state,
    copy_file_atomic,
    has_active_pending_input,
    is_pe_x64,
    read_ini_document,
    restore_ini_keys_atomic,
    safe_extract_zip,
    safe_target_path,
    sha256_file,
    split_cfg_key,
    update_ini_keys_atomic,
)
from hiro_local_core import (
    KNOWN_COMPONENT_PHASES,
    KNOWN_NON_JP_CONFLICTS,
    LEDGER_SCHEMA_VERSION,
    RECOVERY_POLICY,
    REQUIRED_SWITCH_CAPABILITIES,
    SUPPORTED_PROTOCOLS,
    CombinationManifest,
    ComponentAssetDigest,
    ComponentCommandResult,
    ConflictFinding,
    DmmLocale,
    ProtocolRange,
    evaluate_combination_compatibility,
    evaluate_mutation_preconditions,
    verify_rollback_preconditions,
)


class ComponentError(RuntimeError):
    """组件安装/升级/恢复过程中的基础异常。"""


class GameRunningConflictError(ComponentError):
    """游戏或相关自动任务仍在运行，拒绝改动游戏目录。"""


class ThirdPartyConflictError(ComponentError):
    """发现第三方 Loader/插件/配置冲突且玩家未授权接管。"""

    def __init__(self, message: str, *, conflicts: list[str], non_jp_conflict: bool = False):
        super().__init__(message)
        self.conflicts = list(conflicts)
        self.non_jp_conflict = non_jp_conflict


class AssetChecksumError(ComponentError):
    """组件资产 SHA256 校验失败或路径越界。"""


class PendingVerificationBlockedError(ComponentError):
    """候选组件处于未收口事务状态，仅允许运行验证或恢复流程，禁止启动常规任务。"""


class UserModifiedConflictError(ComponentError):
    """回滚/降级前发现用户事后自行改动了文件，原样保留并暂停版本切换。"""

    def __init__(self, modified_paths: list[str]):
        super().__init__("检测到用户事后改动了以下文件，已原样保留并暂停本次版本切换：" + "、".join(modified_paths))
        self.modified_paths = list(modified_paths)


class OldCombinationUnverifiableError(ComponentError):
    """回滚前无法验证上一套组合（备份缺失或 SHA256 校验失败），保持阻断。"""

    def __init__(self, missing_paths: list[str]):
        super().__init__("无法验证上一套组合，已阻止回滚并保留现场：" + "、".join(missing_paths))
        self.missing_paths = list(missing_paths)


class PendingInputConflictError(ComponentError):
    """存在未决或已冻结的 M2 输入记录，禁止执行组件变更或清除未决记录。"""


class CombinationIncompatibleError(ComponentError):
    """组件组合不兼容或缺少必需能力，拒绝切换。"""

    def __init__(
        self,
        message: str,
        *,
        missing_capabilities: Sequence[str] = (),
        reasons: Sequence[str] = (),
    ) -> None:
        super().__init__(message)
        self.missing_capabilities = list(missing_capabilities)
        self.reasons = list(reasons)


@dataclass(frozen=True)
class AssetSpec:
    """单个固定发行资产的校验与部署规范。"""

    name: str
    version: str
    asset_filename: str
    sha256: str
    download_url: str
    target_files: dict[str, str]


@dataclass(frozen=True)
class ComponentManifest:
    """与初星助手版本绑定的完整 DMM 组件清单。"""

    manifest_id: str
    runtime_version: str
    assets: tuple[AssetSpec, ...]
    capabilities: frozenset[str]
    config_updates: dict[str, dict[str, str]] = field(default_factory=dict)

    def missing_switch_capabilities(self) -> list[str]:
        return sorted(REQUIRED_SWITCH_CAPABILITIES - self.capabilities)

    def eligible_for_switch(self) -> bool:
        return not self.missing_switch_capabilities()


BASELINE_MANIFEST_V0_1_0 = ComponentManifest(
    manifest_id="dmm-baseline-gl1.1.0-gat0.1.0",
    runtime_version="baseline-v0.1.0",
    assets=(
        AssetSpec(
            name="GakuLoader",
            version="v1.1.0",
            asset_filename="version.dll",
            sha256="6c7e3e0c445067137321e6584b84744d21164230e31ff519c1008338142fda5a",
            download_url="https://github.com/Gaku-Mod-Tools/GakuLoader/releases/download/v1.1.0/version.dll",
            target_files={"": "version.dll"},
        ),
        AssetSpec(
            name="GakuAutoTools",
            version="v0.1.0",
            asset_filename="GakuAutoTools.dll",
            sha256="c5b4f123f1d0ec506240888cc704847f8a593c0e7a475bc45692375fe9608901",
            download_url="https://github.com/crested-ezios/GakuAutoTools/releases/download/v0.1.0/GakuAutoTools.dll",
            target_files={"": "GakuLoader/plugins/GakuAutoTools.dll"},
        ),
    ),
    capabilities=frozenset({"present_capture", "unity_ui_snapshot", "virtual_input"}),
)

HOSTED_GAKULOADER_VERSION = "v1.2.2"
HOSTED_GAKULOADER_V1_2_2_ZIP_SHA256 = "6dc140296b29630180e6e4dc11938a53c44229044467a163340564d492026d87"
HOSTED_GAKULOADER_V1_2_2_FILES: dict[str, str] = {
    "version.dll": GAKULOADER_V1_2_2_LOADER_SHA256,
    "WebView2Loader.dll": "d3fce90bdeecb08596e377dea6a316354dd8949e32ff09b89d51be00c14e21b6",
    "GakuLoader/tools/GakuUpdater.exe": "b0f91baf3d9a02cf8cbe3345db187e01cdcd63a3551fd4f45ed76dc2d1f49596",
}

HOSTED_GAKULOCALIFY_PLUGIN_ID = "gakumas.localify"
HOSTED_GAKULOCALIFY_VERSION = "v3.6.2+gaku.2"
HOSTED_GAKULOCALIFY_REL_PATH = "GakuLoader/plugins/GakuLocalify.dll"
HOSTED_GAKULOCALIFY_V3_6_2_GAKU2_ZIP_SHA256 = "03bfef9a978e1c7417bb95470ddf71a27f961df5c0ebf9150ce04acf3d8670cf"
HOSTED_GAKULOCALIFY_V3_6_2_GAKU2_DLL_SHA256 = GAKULOCALIFY_HOSTED_V3_6_2_GAKU2_DLL_SHA256

HOSTED_LOCALIFY_DATA_TOOL_SHA256 = LOCALIFY_DATA_TOOL_SHA256

# Verified G1 local build of GakuAutoTools.dll (commit 3d888fa (integrate/upstream-dmm-zh-g1) in D:\code\hiro-migration\GakuAutoTools,
# 13/13 native tests PASS; size 799232 bytes). download_url stays empty until official release is published.
GAKU_AUTOTOOLS_ZH_VERSION = "3d888fa"
GAKU_AUTOTOOLS_ZH_DLL_SIZE = 799232
GAKU_AUTOTOOLS_ZH_DLL_SHA256 = "f8a2d12ab190d89a402fa2a83cd7d9ed117b749631abe1e9ef440d98c733e504"

GAKU_AUTOTOOLS_ZH_CANDIDATE_ASSET = AssetSpec(
    name="GakuAutoTools",
    version=GAKU_AUTOTOOLS_ZH_VERSION,
    asset_filename="GakuAutoTools.dll",
    sha256=GAKU_AUTOTOOLS_ZH_DLL_SHA256,
    download_url="",  # Local G1 build provenance: commit 3d888fa (integrate/upstream-dmm-zh-g1) (no official release URL yet)
    target_files={"": "GakuLoader/plugins/GakuAutoTools.dll"},
)

HOSTED_GAKULOADER_INI_REL = "GakuLoader/Configs/gakuloader.ini"
HOSTED_GAKULOADER_INI_UPDATES: dict[str, dict[str, str]] = {
    HOSTED_GAKULOADER_INI_REL: {
        "plugins.GakuAutoTools.dll": "true",
        "plugins.GakuLocalify.dll": "true",
    }
}

APPROVED_HOSTED_LOADER_SHA256S: frozenset[str] = frozenset({GAKULOADER_V1_2_2_LOADER_SHA256})
APPROVED_HOSTED_LOCALIFY_SHA256S: frozenset[str] = frozenset({HOSTED_GAKULOCALIFY_V3_6_2_GAKU2_DLL_SHA256})
_APPROVED_HOSTED_ZH_FILE_SHA256S: dict[str, str] = {
    **HOSTED_GAKULOADER_V1_2_2_FILES,
    "GakuLoader/plugins/GakuAutoTools.dll": GAKU_AUTOTOOLS_ZH_DLL_SHA256,
}

HOSTED_GAKULOADER_V1_2_2_ASSET = AssetSpec(
    name="GakuLoader",
    version=HOSTED_GAKULOADER_VERSION,
    asset_filename="GakuLoader-v1.2.2-win-x64.zip",
    sha256=HOSTED_GAKULOADER_V1_2_2_ZIP_SHA256,
    download_url="https://github.com/Gaku-Mod-Tools/GakuLoader/releases/download/v1.2.2/GakuLoader-v1.2.2-win-x64.zip",
    target_files={
        "version.dll": "version.dll",
        "WebView2Loader.dll": "WebView2Loader.dll",
        "GakuLoader/tools/GakuUpdater.exe": "GakuLoader/tools/GakuUpdater.exe",
    },
)

HOSTED_GAKULOCALIFY_V3_6_2_GAKU2_ASSET = AssetSpec(
    name="GakuLocalify",
    version=HOSTED_GAKULOCALIFY_VERSION,
    asset_filename="GakuLocalify-v3.6.2+gaku.2-win-x64.zip",
    sha256=HOSTED_GAKULOCALIFY_V3_6_2_GAKU2_ZIP_SHA256,
    download_url="https://gitee.com/Abstergo_Ezios/gkms-localify-dmm/releases/download/v3.6.2+gaku.2/GakuLocalify-v3.6.2+gaku.2-win-x64.zip",
    target_files={
        "GakuLoader/plugins/GakuLocalify.dll": HOSTED_GAKULOCALIFY_REL_PATH,
    },
)


def build_hosted_zh_manifest(
    *,
    gaku_autotools_asset: AssetSpec | None = None,
    manifest_id: str = "dmm-hosted-zh-gl1.2.2-loc3.6.2gaku2",
    runtime_version: str = "hosted-zh-candidate",
    capabilities: frozenset[str] = frozenset({"present_capture", "unity_ui_snapshot", "virtual_input"}),
    ini_rel_path: str = HOSTED_GAKULOADER_INI_REL,
) -> ComponentManifest:
    """Build the verified Hosted GakuLoader v1.2.2 + GakuLocalify v3.6.2+gaku.2 candidate manifest."""
    assets: list[AssetSpec] = [HOSTED_GAKULOADER_V1_2_2_ASSET, HOSTED_GAKULOCALIFY_V3_6_2_GAKU2_ASSET]
    if gaku_autotools_asset is not None:
        assets.insert(1, gaku_autotools_asset)
    return ComponentManifest(
        manifest_id=manifest_id,
        runtime_version=runtime_version,
        assets=tuple(assets),
        capabilities=capabilities,
        config_updates={
            ini_rel_path: {
                "plugins.GakuAutoTools.dll": "true",
                "plugins.GakuLocalify.dll": "true",
            }
        },
    )


HOSTED_ZH_CANDIDATE_MANIFEST = build_hosted_zh_manifest()

HOSTED_ZH_FULL_CANDIDATE_MANIFEST = build_hosted_zh_manifest(
    gaku_autotools_asset=GAKU_AUTOTOOLS_ZH_CANDIDATE_ASSET,
    manifest_id="dmm-hosted-zh-gl1.2.2-gat3d888fa-loc3.6.2gaku2",
)

DMM_STAGE_LABELS: dict[str, str] = {
    "not_installed": "未安装",
    "plugin_not_active": "插件未激活",
    "resources_not_ready": "翻译资源未就绪",
    "screen_unverified": "画面未核对",
    "ready": "可以运行",
    "manual_required": "需要人工接管",
}

_SENSITIVE_KEY_MARKERS: frozenset[str] = frozenset(
    {
        "token",
        "secret",
        "api_key",
        "apikey",
        "password",
        "passwd",
        "authorization",
        "cookie",
        "account",
        "account_id",
        "screenshot",
        "screenshots",
        "snapshot",
        "raw_snapshot",
        "translation_pack",
        "master_db",
        "game_db",
    }
)


def redact_path_for_log(raw: str | Path | None) -> str:
    """Replace absolute Windows/POSIX user paths with redacted placeholders."""
    text = str(raw or "").strip()
    if not text:
        return ""
    norm = text.replace("\\", "/")
    # Strip Windows drive letters or POSIX home prefixes, keeping only at most the last 2 segments.
    if len(norm) >= 2 and norm[1] == ":" and norm[0].isalpha():
        parts = [p for p in norm[2:].split("/") if p]
        tail = "/".join(parts[-2:]) if len(parts) >= 2 else (parts[-1] if parts else "")
        return f"<PATH>/{tail}" if tail else "<PATH>"
    if norm.startswith("/"):
        parts = [p for p in norm.split("/") if p]
        tail = "/".join(parts[-2:]) if len(parts) >= 2 else (parts[-1] if parts else "")
        return f"<PATH>/{tail}" if tail else "<PATH>"
    return text


def redact_diagnostic_payload(value: Any) -> Any:
    """Recursively strip secrets, raw snapshots, account IDs, and full user paths."""
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for k, v in value.items():
            key = str(k)
            low = key.lower()
            if any(marker in low for marker in _SENSITIVE_KEY_MARKERS):
                continue
            if low in ("path", "game_dir", "ledger_dir", "backup_path", "log_path", "root", "user_dir"):
                out[key] = redact_path_for_log(v)
            elif low == "modified_paths" and isinstance(v, Sequence) and not isinstance(v, (str, bytes)):
                out[key] = [redact_path_for_log(item) for item in v]
            else:
                out[key] = redact_diagnostic_payload(v)
        return out
    if isinstance(value, (list, tuple)):
        return [redact_diagnostic_payload(item) for item in value]
    if isinstance(value, str):
        # Mask obvious absolute Windows paths embedded in messages (e.g. C:\Users\alice\...)
        import re

        redacted = re.sub(
            r"[A-Za-z]:[\\/](?:[^\\/\s\"'（）()]+[\\/])+[^\\/\s\"'（）()]*",
            lambda m: redact_path_for_log(m.group(0)),
            value,
        )
        redacted = re.sub(
            r"/(?:Users|home|var|tmp|opt|mnt)/[^\s\"'（）()]+",
            lambda m: redact_path_for_log(m.group(0)),
            redacted,
        )
        return redacted
    return value


def classify_dmm_stage(
    *,
    phase: str,
    locale: str = "ja",
    tasks_allowed: bool = True,
    recovery_required: bool = False,
    pending_input_blocked: bool = False,
    plugin_active: bool | None = None,
    resources_ready: bool | None = None,
    screen_verified: bool | None = None,
    has_conflicts: bool = False,
    migration_state: str = "",
) -> tuple[str, str]:
    """Map DMM installation/session/task status into one of the 6 H5 stage codes & labels.

    Unknown phases or inconsistent flags ALWAYS fail closed to ('manual_required', '需要人工接管').
    """
    if phase not in KNOWN_COMPONENT_PHASES:
        return "manual_required", DMM_STAGE_LABELS["manual_required"]
    if pending_input_blocked or recovery_required or phase in ("blocked_recovery", "rolling_back"):
        return "manual_required", DMM_STAGE_LABELS["manual_required"]
    if has_conflicts:
        return "manual_required", DMM_STAGE_LABELS["manual_required"]
    if phase in ("staged", "backed_up", "applying"):
        return "manual_required", DMM_STAGE_LABELS["manual_required"]
    if phase == "pending_verify":
        return "screen_unverified", DMM_STAGE_LABELS["screen_unverified"]
    if not tasks_allowed:
        return "manual_required", DMM_STAGE_LABELS["manual_required"]
    if phase == "unmanaged":
        if locale == "zh-CN":
            if migration_state == "fresh_install" or not migration_state:
                return "not_installed", DMM_STAGE_LABELS["not_installed"]
            if migration_state in ("legacy_standalone", "coexisting_both", "interrupted_migration"):
                return "manual_required", DMM_STAGE_LABELS["manual_required"]
        else:
            if not migration_state or migration_state == "fresh_install":
                return "ready", DMM_STAGE_LABELS["ready"]
            return "manual_required", DMM_STAGE_LABELS["manual_required"]
    if locale == "zh-CN":
        if resources_ready is False:
            return "resources_not_ready", DMM_STAGE_LABELS["resources_not_ready"]
        if plugin_active is False:
            return "plugin_not_active", DMM_STAGE_LABELS["plugin_not_active"]
        if screen_verified is False:
            return "screen_unverified", DMM_STAGE_LABELS["screen_unverified"]
        if plugin_active is None or resources_ready is None or screen_verified is None:
            return "screen_unverified", DMM_STAGE_LABELS["screen_unverified"]
    elif plugin_active is False or screen_verified is False:
        return "screen_unverified", DMM_STAGE_LABELS["screen_unverified"]
    return "ready", DMM_STAGE_LABELS["ready"]


def _is_hosted_zh_manifest(manifest: ComponentManifest) -> bool:
    for asset in manifest.assets:
        if asset.name.lower() == "gakulocalify" or HOSTED_GAKULOCALIFY_REL_PATH.lower() in {
            v.lower() for v in asset.target_files.values()
        }:
            return True
    return False


@dataclass
class PreflightResult:
    game_dir: str
    conflicts: list[str] = field(default_factory=list)
    non_jp_conflicts: list[str] = field(default_factory=list)
    conflict_details: list[ConflictFinding] = field(default_factory=list)
    existing_managed: list[str] = field(default_factory=list)
    unmanaged_matching: list[str] = field(default_factory=list)
    approved_hosted_plugins: list[str] = field(default_factory=list)
    locale: str = "ja"
    migration_state: str = "fresh_install"
    index_rebuilt: bool = False
    index_cache_hit: bool = False

    @property
    def has_conflicts(self) -> bool:
        return bool(self.conflicts or self.non_jp_conflicts)


def _safe_target(game_dir: Path, rel_path: str) -> Path:
    try:
        return safe_target_path(game_dir, rel_path)
    except ComponentStorePathError as exc:
        raise AssetChecksumError(str(exc)) from exc


def _safe_zip(zip_path: Path, out_dir: Path) -> None:
    try:
        safe_extract_zip(zip_path, out_dir)
    except ComponentStorePathError as exc:
        raise AssetChecksumError(str(exc)) from exc


def default_ledger_dir(home: Path | None = None) -> Path:
    base = Path(home) if home is not None else Path(os.environ.get("HIRO_HOME") or (Path.home() / ".hiro"))
    return base / "dmm-ledger"


def assert_dmm_tasks_allowed(
    home: Path | None = None,
    game_dir: Path | None = None,
    *,
    allow_verify: bool = False,
    locale: str | None = None,
) -> None:
    """若存在未收口组件事务、损坏账本、M2 未决输入或语言模式冲突，阻止普通自动任务启动。

    当 allow_verify=True 且账本处于 pending_verify（无 M2 未决输入、账本未损坏）时，仅放行专用只读验证入口。
    """
    resolve_dmm_locale(locale)
    ledger_dir = default_ledger_dir(home)
    resolved_game = game_dir if game_dir is not None else Path(os.environ.get("HIRO_DMM_GAME_DIR") or "")
    insp, _raw = inspect_component_directory(ledger_dir, resolved_game)
    if not insp.tasks_allowed:
        if (
            allow_verify
            and insp.phase == "pending_verify"
            and insp.reason != "pending_input_active"
            and not str(insp.reason or "").startswith(("unsupported_ledger_schema", "corrupt_ledger", "json_decode:"))
        ):
            return
        raise PendingVerificationBlockedError(
            f"DMM 组件处于 {insp.phase} 状态（{insp.reason or insp.recovery_action}），请先完成验证或恢复"
        )


def _is_dmm_game_running(game_dir: Path | None = None) -> bool:
    """检测目标 DMM 游戏目录是否存在仍在运行的 gakumas.exe。"""
    if os.name != "nt":
        return False
    import ctypes
    from ctypes import wintypes

    norm_target = normalize_install_dir(game_dir) if game_dir else ""
    TH32CS_SNAPPROCESS = 0x00000002
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.windll.kernel32
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == INVALID_HANDLE_VALUE or not snap:
        return False
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if not kernel32.Process32FirstW(snap, ctypes.byref(entry)):
            return False
        known_dir = normalize_install_dir(discover_dmm_game_dir() or "")
        while True:
            if entry.szExeFile.lower() == "gakumas.exe" and entry.th32ProcessID > 0:
                if not norm_target:
                    return True
                h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, entry.th32ProcessID)
                if not h:
                    if known_dir and norm_target == known_dir:
                        return True
                else:
                    try:
                        buf_len = wintypes.DWORD(32768)
                        buf = ctypes.create_unicode_buffer(buf_len.value)
                        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(buf_len)):
                            proc_dir = normalize_install_dir(Path(buf.value).parent)
                            if proc_dir == norm_target:
                                return True
                        elif known_dir and norm_target == known_dir:
                            return True
                    finally:
                        kernel32.CloseHandle(h)
            if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                break
    finally:
        kernel32.CloseHandle(snap)
    return False


class DmmComponentManager:
    """事务型 DMM 组件安装、升级、验证提交与降级恢复管理器。"""

    def __init__(
        self,
        state_dir: Path,
        game_dir: Path,
        *,
        pending_dir: Path | None = None,
        lock_root: Path | None = None,
    ) -> None:
        self.state_dir = Path(state_dir)
        self.game_dir = Path(game_dir)
        self.pending_dir = pending_dir
        self.lock_root = Path(lock_root) if lock_root is not None else None
        self._ledger_store = JsonLedgerStore(self.state_dir, LEDGER_FILENAME)
        self.ledger_path = self._ledger_store.ledger_path
        self.backup_root = self.state_dir / "dmm-backups"
        self._preflight_cache_path = self.state_dir / "dmm-preflight-cache.json"
        self._stat_cache: dict[str, tuple[int, int, str, bool]] = {}
        self._stat_cache_loaded = False

    def _load_preflight_cache(self) -> None:
        if self._stat_cache_loaded:
            return
        self._stat_cache_loaded = True
        if not self._preflight_cache_path.is_file():
            return
        try:
            raw = json.loads(self._preflight_cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(raw, Mapping) or raw.get("schema_version") != 1:
            return
        entries = raw.get("entries")
        if not isinstance(entries, Mapping):
            return
        for key, rec in entries.items():
            if (
                isinstance(rec, list)
                and len(rec) == 4
                and isinstance(rec[0], int)
                and isinstance(rec[1], int)
                and isinstance(rec[2], str)
                and isinstance(rec[3], bool)
            ):
                self._stat_cache[str(key)] = (rec[0], rec[1], rec[2], rec[3])

    def _save_preflight_cache(self) -> None:
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            payload = {
                "schema_version": 1,
                "entries": {k: list(v) for k, v in self._stat_cache.items()},
            }
            part = self._preflight_cache_path.with_name(self._preflight_cache_path.name + ".tmp")
            part.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.replace(part, self._preflight_cache_path)
        except OSError:
            pass

    def _cached_digest_and_arch(self, path: Path) -> tuple[str, bool, bool]:
        """Return (sha256, is_x64, cache_hit) keyed on resolved path + size + mtime_ns."""
        self._load_preflight_cache()
        st = path.stat()
        key = str(path.resolve())
        cached = self._stat_cache.get(key)
        if cached is not None and cached[0] == st.st_size and cached[1] == st.st_mtime_ns:
            return cached[2], cached[3], True
        digest = sha256_file(path)
        x64 = is_pe_x64(path)
        self._stat_cache[key] = (st.st_size, st.st_mtime_ns, digest, x64)
        return digest, x64, False

    def _lease(self, owner_token: str | None = None):
        from hiro.devices.dmm_lifecycle import DmmOperationLease

        token = owner_token or f"dmm-comp-{os.getpid()}"
        return DmmOperationLease(self.game_dir, owner_token=token, lock_root=self.lock_root)

    @staticmethod
    def _extract_committed_snapshot(prev_ledger: Mapping[str, Any] | None) -> dict[str, Any] | None:
        if not isinstance(prev_ledger, Mapping):
            return None
        phase = str(prev_ledger.get("phase") or prev_ledger.get("status") or "")
        if phase == "committed":
            comb = str(
                prev_ledger.get("active_combination_id")
                or prev_ledger.get("combination_id")
                or prev_ledger.get("manifest_id")
                or ""
            )
            return {
                "manifest_id": str(prev_ledger.get("manifest_id") or ""),
                "combination_id": str(prev_ledger.get("combination_id") or comb),
                "active_combination_id": comb,
                "target_runtime_version": str(
                    prev_ledger.get("target_runtime_version") or prev_ledger.get("active_runtime_version") or ""
                ),
                "files": [dict(f) for f in (prev_ledger.get("files") or ()) if isinstance(f, Mapping)],
                "configs": [dict(c) for c in (prev_ledger.get("configs") or ()) if isinstance(c, Mapping)],
                "verified_version": prev_ledger.get("verified_version"),
                "verified_frame_source": prev_ledger.get("verified_frame_source"),
            }
        if phase == "rolled_back":
            nested = prev_ledger.get("previous_committed_ledger")
            if isinstance(nested, Mapping) and (
                nested.get("manifest_id") or nested.get("files") or nested.get("active_combination_id")
            ):
                return {
                    "manifest_id": str(nested.get("manifest_id") or ""),
                    "combination_id": str(nested.get("combination_id") or nested.get("active_combination_id") or ""),
                    "active_combination_id": str(nested.get("active_combination_id") or ""),
                    "target_runtime_version": str(nested.get("target_runtime_version") or ""),
                    "files": [dict(f) for f in (nested.get("files") or ()) if isinstance(f, Mapping)],
                    "configs": [dict(c) for c in (nested.get("configs") or ()) if isinstance(c, Mapping)],
                    "verified_version": nested.get("verified_version"),
                    "verified_frame_source": nested.get("verified_frame_source"),
                }
        return None

    @staticmethod
    def _managed_file_hashes(ledger: Mapping[str, Any] | None) -> dict[str, str]:
        if not isinstance(ledger, Mapping):
            return {}
        phase = str(ledger.get("phase") or ledger.get("status") or "")
        source: Mapping[str, Any] | None = None
        if phase == "committed":
            source = ledger
        elif phase == "rolled_back":
            nested = ledger.get("previous_committed_ledger")
            if isinstance(nested, Mapping):
                source = nested
        if source is None:
            return {}
        return {
            str(entry["rel_path"]): str(entry["installed_sha256"])
            for entry in (source.get("files") or ())
            if isinstance(entry, Mapping) and entry.get("rel_path") and entry.get("installed_sha256")
        }

    def _apply_rollback_metadata(self, ledger: dict[str, Any]) -> None:
        cur_manifest = str(ledger.get("manifest_id") or "")
        if cur_manifest and not ledger.get("rolled_back_manifest_id"):
            ledger["rolled_back_manifest_id"] = cur_manifest
        ledger["status"] = "rolled_back"
        ledger["phase"] = "rolled_back"
        ledger["recovery_required"] = False
        ledger["rolled_back_at"] = time.time()
        prev_committed = ledger.get("previous_committed_ledger")
        if isinstance(prev_committed, Mapping) and (
            prev_committed.get("active_combination_id") or prev_committed.get("manifest_id")
        ):
            prev_comb = str(
                prev_committed.get("active_combination_id")
                or prev_committed.get("combination_id")
                or prev_committed.get("manifest_id")
                or ""
            )
            ledger["active_combination_id"] = prev_comb
            ledger["combination_id"] = str(prev_committed.get("combination_id") or prev_comb)
            ledger["manifest_id"] = str(prev_committed.get("manifest_id") or prev_comb)
            ledger["active_runtime_version"] = str(prev_committed.get("target_runtime_version") or "")
        else:
            ledger["active_combination_id"] = ""
            ledger["active_runtime_version"] = ledger.get("previous_runtime_version", "")

    @staticmethod
    def _assert_ledger_readable(insp: Any, ledger: Mapping[str, Any] | None) -> None:
        if (insp.phase == "blocked_recovery" and ledger is None) or str(insp.reason or "").startswith(
            "unsupported_ledger_schema"
        ):
            raise PendingVerificationBlockedError(
                f"组件账本已损坏或版本不受支持（{insp.reason}），已进入 blocked_recovery，请人工恢复"
            )

    def load_ledger(self) -> dict[str, Any] | None:
        data, corrupt, err = self._ledger_store.load_checked()
        if corrupt:
            raise PendingVerificationBlockedError(
                f"组件账本已损坏或无法解析（{err}），已进入 blocked_recovery，请人工恢复"
            )
        return data

    def _save_ledger(self, data: Mapping[str, Any]) -> None:
        self._ledger_store.save_atomic(data)

    def _check_pending_input(self) -> tuple[bool, str | None]:
        return has_active_pending_input(self.pending_dir, self.game_dir)

    def _assert_mutation_allowed(
        self,
        phase: str,
        *,
        action: Any,
        game_running: bool,
    ) -> None:
        has_pending, detail = self._check_pending_input()
        decision = evaluate_mutation_preconditions(
            phase,
            action=action,
            game_running=game_running,
            lease_held=True,
            has_pending_input=has_pending,
        )
        if decision.allowed:
            return
        if decision.error_code == "PendingInputConflictError":
            raise PendingInputConflictError(f"{decision.reason}（{detail}）")
        if decision.error_code == "GameRunningConflictError":
            raise GameRunningConflictError(decision.reason)
        if decision.error_code == "PendingVerificationBlockedError":
            raise PendingVerificationBlockedError(decision.reason)
        raise ComponentError(decision.reason)

    def assert_normal_tasks_allowed(self) -> None:
        """若存在未收口事务、损坏账本或 M2 未决输入，阻止普通自动任务启动。"""
        insp, _raw = inspect_component_directory(self.state_dir, self.game_dir, pending_dir=self.pending_dir)
        if not insp.tasks_allowed:
            raise PendingVerificationBlockedError(
                f"DMM 组件处于 {insp.phase} 状态（{insp.reason or insp.recovery_action}），请先完成验证或恢复"
            )

    def preflight_check(
        self,
        manifest: ComponentManifest,
        *,
        is_game_or_task_running: Callable[[], bool] | None = None,
        locale: str | None = None,
        allow_hosted_localify: bool = False,
    ) -> PreflightResult:
        """安装前检查：确认游戏与任务已退出，清点第三方 Loader、同名插件与非原版日文冲突。"""
        eff_locale: DmmLocale = resolve_dmm_locale(locale)
        running = (
            is_game_or_task_running() if is_game_or_task_running is not None else _is_dmm_game_running(self.game_dir)
        )
        if running:
            raise GameRunningConflictError("请先退出 DMM 游戏及相关自动任务后再执行组件变更")
        if not self.game_dir.is_dir():
            raise ComponentError(f"DMM 游戏目录不存在：{self.game_dir}")

        insp, ledger = inspect_component_directory(self.state_dir, self.game_dir, pending_dir=self.pending_dir)
        self._assert_ledger_readable(insp, ledger)
        if insp.phase not in KNOWN_COMPONENT_PHASES:
            raise PendingVerificationBlockedError(f"组件账本状态异常（{insp.reason or insp.phase}），拒绝安装前检查")
        managed_hashes = self._managed_file_hashes(ledger)

        cache_dirty = False
        any_cache_hit = False
        any_cache_miss = False

        def _hash_and_arch(p: Path) -> tuple[str, bool]:
            nonlocal cache_dirty, any_cache_hit, any_cache_miss
            d, x, h = self._cached_digest_and_arch(p)
            any_cache_hit = any_cache_hit or h
            any_cache_miss = any_cache_miss or (not h)
            cache_dirty = cache_dirty or (not h)
            return d, x

        mig_state, _mig_reasons = classify_localify_installation(
            self.game_dir,
            approved_loader_sha256s=APPROVED_HOSTED_LOADER_SHA256S,
            approved_hosted_dll_sha256s=APPROVED_HOSTED_LOCALIFY_SHA256S,
            hash_and_arch=_hash_and_arch,
        )
        res = PreflightResult(
            game_dir=normalize_install_dir(self.game_dir),
            locale=eff_locale,
            migration_state=mig_state,
        )

        hosted_allowed = eff_locale == "zh-CN" and (allow_hosted_localify or _is_hosted_zh_manifest(manifest))
        root_dlls = sorted(p for p in self.game_dir.iterdir() if p.is_file() and p.suffix.lower() == ".dll")
        plugins_dir = self.game_dir / "GakuLoader" / "plugins"
        plugin_dlls = (
            sorted(p for p in plugins_dir.iterdir() if p.is_file() and p.suffix.lower() == ".dll")
            if plugins_dir.is_dir()
            else []
        )

        # Detect root proxy conflicts in zh-CN Hosted mode (unknown/standalone version.dll or wrong arch)
        root_proxy_conflict = False
        for cand in root_dlls:
            if cand.name.lower() == "version.dll":
                cur_sha, x64_ok, hit = self._cached_digest_and_arch(cand)
                any_cache_hit = any_cache_hit or hit
                any_cache_miss = any_cache_miss or (not hit)
                cache_dirty = cache_dirty or (not hit)
                if eff_locale == "zh-CN" and (cur_sha not in APPROVED_HOSTED_LOADER_SHA256S or not x64_ok):
                    rel = cand.relative_to(self.game_dir).as_posix()
                    root_proxy_conflict = True
                    res.non_jp_conflicts.append(rel)
                    res.conflict_details.append(
                        ConflictFinding(
                            path=rel,
                            classification="wrong_arch" if not x64_ok else "legacy_proxy",
                            reason=(
                                "根目录 version.dll 不是 x64 PE"
                                if not x64_ok
                                else "根目录 version.dll 与已核定 GakuLoader v1.2.2 摘要不一致（疑似独立代理或旧版）"
                            ),
                            action="备份后先迁移/移除独立代理，再安装已核定 GakuLoader v1.2.2；禁止改名放入 plugins/",
                            needs_manual=True,
                            blocking=True,
                        )
                    )

        # Detect duplicate localify-related plugins across root + plugins (case-insensitive)
        localify_candidates: list[Path] = []
        seen_plugin_names: dict[str, list[Path]] = {}
        for cand in plugin_dlls:
            seen_plugin_names.setdefault(cand.name.lower(), []).append(cand)
        for low_name, group in seen_plugin_names.items():
            if len(group) > 1:
                for dup in group:
                    rel = dup.relative_to(self.game_dir).as_posix()
                    if rel not in res.non_jp_conflicts:
                        res.non_jp_conflicts.append(rel)
                    res.conflict_details.append(
                        ConflictFinding(
                            path=rel,
                            classification="duplicate_plugin",
                            reason=f"plugins 目录存在大小写重复插件：{low_name}",
                            action="仅保留一份已核定插件，手动清理重复副本",
                            needs_manual=True,
                            blocking=True,
                        )
                    )

        for cand in root_dlls + plugin_dlls:
            stem = cand.stem.lower()
            if any(marker in stem for marker in KNOWN_NON_JP_CONFLICTS) or cand.name.lower() == "gakulocalify.dll":
                localify_candidates.append(cand)

        duplicate_localify = len(localify_candidates) > 1
        for cand in localify_candidates:
            rel = cand.relative_to(self.game_dir).as_posix()
            in_plugins = cand.parent == plugins_dir
            cur_sha, x64_ok, hit = self._cached_digest_and_arch(cand)
            any_cache_hit = any_cache_hit or hit
            any_cache_miss = any_cache_miss or (not hit)
            cache_dirty = cache_dirty or (not hit)

            exact_approved_hosted = (
                hosted_allowed
                and in_plugins
                and cand.name.lower() == "gakulocalify.dll"
                and x64_ok
                and cur_sha in APPROVED_HOSTED_LOCALIFY_SHA256S
                and not root_proxy_conflict
                and not duplicate_localify
            )
            if exact_approved_hosted:
                res.approved_hosted_plugins.append(rel)
                res.conflict_details.append(
                    ConflictFinding(
                        path=rel,
                        classification="approved_hosted_plugin",
                        reason=f"已核定 Hosted {HOSTED_GAKULOCALIFY_PLUGIN_ID} {HOSTED_GAKULOCALIFY_VERSION}（x64 + SHA256 匹配）",
                        action="allow_hosted_zh",
                        needs_manual=False,
                        blocking=False,
                    )
                )
                continue

            if rel not in res.non_jp_conflicts:
                res.non_jp_conflicts.append(rel)
            if duplicate_localify:
                classification = "duplicate_plugin"
                reason = "检测到多个 Localify/改字插件并存"
                action = "仅保留唯一已核定 Hosted GakuLocalify.dll，移除其余副本或独立代理"
            elif not x64_ok:
                classification = "wrong_arch"
                reason = "插件不是有效的 x64 PE 文件"
                action = "移除损坏或错误架构的 DLL，重新获取已核定 x64 候选包"
            elif not in_plugins:
                classification = "legacy_proxy"
                reason = "游戏根目录存在独立汉化代理或改字 DLL"
                action = "保留原始数据并执行迁移流程，禁止把旧代理改名放入 plugins/"
            elif eff_locale == "ja":
                classification = "non_jp_plugin"
                reason = "当前为日文模式（HIRO_DMM_LOCALE=ja），检测到汉化/改字插件"
                action = "若需日文自动化请先停用/移除汉化插件；若需中文请显式切换并核定 HIRO_DMM_LOCALE=zh-CN"
            elif root_proxy_conflict:
                classification = "incompatible_combination"
                reason = "根目录代理冲突导致 Hosted 插件组合不兼容"
                action = "先清理/迁移根目录非托管 version.dll 再重新预检"
            else:
                classification = "unrecognized_proxy"
                reason = "GakuLoader/plugins/ 下插件摘要与已核定 Hosted 清单不一致"
                action = "替换为已核定版本与 SHA256 的 Hosted GakuLocalify.dll 或切回日文模式"
            res.conflict_details.append(
                ConflictFinding(
                    path=rel,
                    classification=classification,
                    reason=reason,
                    action=action,
                    needs_manual=True,
                    blocking=True,
                )
            )

        for asset in manifest.assets:
            for rel in asset.target_files.values():
                target = _safe_target(self.game_dir, rel)
                if not target.exists():
                    continue
                cur_sha, _x64_ok, hit = self._cached_digest_and_arch(target)
                any_cache_hit = any_cache_hit or hit
                any_cache_miss = any_cache_miss or (not hit)
                cache_dirty = cache_dirty or (not hit)
                if rel in res.approved_hosted_plugins or (rel in managed_hashes and managed_hashes[rel] == cur_sha):
                    res.existing_managed.append(rel)
                elif hosted_allowed and _x64_ok and cur_sha == _APPROVED_HOSTED_ZH_FILE_SHA256S.get(rel):
                    res.unmanaged_matching.append(rel)
                    res.conflict_details.append(
                        ConflictFinding(
                            path=rel,
                            classification="approved_hosted_unmanaged",
                            reason="磁盘文件 SHA256 与已核定 Hosted zh-CN 目标清单精确匹配，但尚未记入当前账本",
                            action="require_takeover_on_install",
                            needs_manual=False,
                            blocking=False,
                        )
                    )
                else:
                    res.conflicts.append(rel)

        if cache_dirty:
            self._save_preflight_cache()
        res.index_cache_hit = any_cache_hit and not any_cache_miss
        res.index_rebuilt = any_cache_miss
        return res

    def stage_and_install(
        self,
        manifest: ComponentManifest,
        *,
        fetch_asset: Callable[[AssetSpec, Path], Path],
        previous_runtime_version: str = "",
        takeover_conflicts: bool = False,
        is_game_or_task_running: Callable[[], bool] | None = None,
        fail_after_first_write: bool = False,
        fail_at_phase: str | None = None,
        combination: CombinationManifest | None = None,
        game_version: str = "",
        allow_candidate: bool = False,
        required_capabilities: frozenset[str] | None = None,
        host_hiro_version: str | None = None,
        host_core_version: str | None = None,
        locale: str | None = None,
        migration_id: str = "",
        require_pe_x64: bool = False,
    ) -> dict[str, Any]:
        """校验后暂存安装，持久化分阶段账本与完整备份，落地后标记为 pending_verify。"""
        with self._lease():
            return self._stage_and_install_locked(
                manifest,
                fetch_asset=fetch_asset,
                previous_runtime_version=previous_runtime_version,
                takeover_conflicts=takeover_conflicts,
                is_game_or_task_running=is_game_or_task_running,
                fail_after_first_write=fail_after_first_write,
                fail_at_phase=fail_at_phase,
                combination=combination,
                game_version=game_version,
                allow_candidate=allow_candidate,
                required_capabilities=required_capabilities,
                host_hiro_version=host_hiro_version,
                host_core_version=host_core_version,
                locale=locale,
                migration_id=migration_id,
                require_pe_x64=require_pe_x64,
            )

    def _stage_and_install_locked(
        self,
        manifest: ComponentManifest,
        *,
        fetch_asset: Callable[[AssetSpec, Path], Path],
        previous_runtime_version: str = "",
        takeover_conflicts: bool = False,
        is_game_or_task_running: Callable[[], bool] | None = None,
        fail_after_first_write: bool = False,
        fail_at_phase: str | None = None,
        combination: CombinationManifest | None = None,
        game_version: str = "",
        allow_candidate: bool = False,
        required_capabilities: frozenset[str] | None = None,
        host_hiro_version: str | None = None,
        host_core_version: str | None = None,
        locale: str | None = None,
        migration_id: str = "",
        require_pe_x64: bool = False,
    ) -> dict[str, Any]:
        eff_locale = resolve_dmm_locale(locale)
        insp, prev_ledger = inspect_component_directory(self.state_dir, self.game_dir, pending_dir=self.pending_dir)
        self._assert_ledger_readable(insp, prev_ledger)
        running = (
            is_game_or_task_running() if is_game_or_task_running is not None else _is_dmm_game_running(self.game_dir)
        )
        self._assert_mutation_allowed(insp.phase, action="install", game_running=running)

        resolved_comb_id = manifest.manifest_id
        if combination is not None:
            def_hiro, def_core = _host_versions()
            verdict = evaluate_combination_compatibility(
                combination,
                host_hiro_version=host_hiro_version if host_hiro_version is not None else def_hiro,
                host_core_version=host_core_version if host_core_version is not None else def_core,
                game_version=game_version,
                required_capabilities=required_capabilities,
                allow_candidate=allow_candidate,
            )
            if not verdict.compatible:
                raise CombinationIncompatibleError(
                    "组件组合不兼容：" + "、".join(verdict.reasons or verdict.missing_capabilities),
                    missing_capabilities=verdict.missing_capabilities,
                    reasons=verdict.reasons,
                )
            resolved_comb_id = verdict.combination_id

        pre = self.preflight_check(
            manifest,
            is_game_or_task_running=lambda: False,
            locale=eff_locale,
            allow_hosted_localify=_is_hosted_zh_manifest(manifest),
        )
        if pre.non_jp_conflicts:
            raise ThirdPartyConflictError(
                "检测到可能修改游戏日文界面或未核定的插件，请先移除或完成迁移：" + "、".join(pre.non_jp_conflicts),
                conflicts=pre.non_jp_conflicts,
                non_jp_conflict=True,
            )
        takeover_needed = list(pre.conflicts) + [p for p in pre.unmanaged_matching if p not in pre.conflicts]
        if takeover_needed and not takeover_conflicts:
            raise ThirdPartyConflictError(
                "检测到第三方文件冲突，请确认是否接管：" + "、".join(takeover_needed),
                conflicts=takeover_needed,
                non_jp_conflict=False,
            )

        self.state_dir.mkdir(parents=True, exist_ok=True)
        work_dir = Path(tempfile.mkdtemp(prefix="dmm-stage-", dir=self.state_dir))
        tx_id = f"tx-{int(time.time() * 1000)}"
        backup_dir = self.backup_root / tx_id
        backup_dir.mkdir(parents=True, exist_ok=True)
        enforce_x64 = require_pe_x64 or _is_hosted_zh_manifest(manifest)

        try:
            # 1. 下载并校验 SHA256、架构与路径安全
            staged_files: list[tuple[Path, str]] = []
            for asset in manifest.assets:
                downloaded = fetch_asset(asset, work_dir)
                if not downloaded.is_file():
                    raise AssetChecksumError(f"资产文件缺失：{downloaded}")
                got_sha = sha256_file(downloaded)
                if got_sha != asset.sha256:
                    raise AssetChecksumError(
                        f"资产 {asset.asset_filename} SHA256 校验失败：实际 {got_sha}，期望 {asset.sha256}"
                    )
                if downloaded.suffix.lower() == ".zip":
                    extract_dir = work_dir / f"extract-{asset.name}"
                    extract_dir.mkdir(parents=True, exist_ok=True)
                    _safe_zip(downloaded, extract_dir)
                    for inner, rel in asset.target_files.items():
                        src = extract_dir / inner
                        if not src.is_file():
                            raise AssetChecksumError(f"压缩包缺少布局文件：{inner}")
                        if enforce_x64 and src.suffix.lower() in (".dll", ".exe") and not is_pe_x64(src):
                            raise AssetChecksumError(f"资产 {inner} 不是有效的 x64 PE 文件")
                        _safe_target(self.game_dir, rel)
                        staged_files.append((src, rel))
                else:
                    if enforce_x64 and downloaded.suffix.lower() in (".dll", ".exe") and not is_pe_x64(downloaded):
                        raise AssetChecksumError(f"资产 {asset.asset_filename} 不是有效的 x64 PE 文件")
                    for _inner, rel in asset.target_files.items():
                        _safe_target(self.game_dir, rel)
                        staged_files.append((downloaded, rel))

            prev_committed = self._extract_committed_snapshot(prev_ledger)
            prev_comb = (
                str(prev_committed.get("active_combination_id") or "")
                if prev_committed
                else (str(prev_ledger.get("active_combination_id") or "") if prev_ledger else "")
            )
            prev_runtime = previous_runtime_version or (
                str(prev_committed.get("target_runtime_version") or "")
                if prev_committed
                else (str(prev_ledger.get("target_runtime_version") or "") if prev_ledger else "")
            )
            prev_manifest = (
                str(prev_committed.get("manifest_id") or "")
                if prev_committed
                else (str(prev_ledger.get("manifest_id") or "") if prev_ledger else "")
            )
            ledger: dict[str, Any] = {
                "schema_version": LEDGER_SCHEMA_VERSION,
                "tx_id": tx_id,
                "status": "staged",
                "phase": "staged",
                "game_dir": normalize_install_dir(self.game_dir),
                "manifest_id": manifest.manifest_id,
                "combination_id": resolved_comb_id,
                "active_combination_id": prev_comb,
                "target_runtime_version": manifest.runtime_version,
                "previous_runtime_version": prev_runtime,
                "previous_manifest_id": prev_manifest,
                "locale_mode": eff_locale,
                "migration_id": migration_id,
                "backup_dir": str(backup_dir),
                "files": [],
                "configs": [],
                "recovery_required": True,
                "updated_at": time.time(),
            }
            if prev_committed is not None:
                ledger["previous_committed_ledger"] = prev_committed
            self._save_ledger(ledger)
            if fail_at_phase == "staged":
                raise OSError("模拟 staged 阶段崩溃")

            # 2. 备份原值并校验/记录配置前状态（保留 BOM/注释/未知节，重复键在写入前拒绝）
            file_records: list[dict[str, Any]] = []
            for src, rel in staged_files:
                dst = _safe_target(self.game_dir, rel)
                existed_before = dst.is_file()
                backup_rel = None
                before_sha = None
                if existed_before:
                    before_sha = sha256_file(dst)
                    bpath = backup_dir / rel
                    bpath.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(dst, bpath)
                    backup_rel = rel
                file_records.append(
                    {
                        "rel_path": rel,
                        "existed_before": existed_before,
                        "before_sha256": before_sha,
                        "backup_rel": backup_rel,
                        "installed_sha256": sha256_file(src),
                    }
                )

            config_records: list[dict[str, Any]] = []
            for rel_cfg, updates in (manifest.config_updates or {}).items():
                cfg_dst = _safe_target(self.game_dir, rel_cfg)
                existed_cfg = cfg_dst.is_file()
                cfg_before_sha = sha256_file(cfg_dst) if existed_cfg else None
                try:
                    doc_before = read_ini_document(cfg_dst)
                except IniFormatError as exc:
                    raise ComponentError(f"配置文件 {rel_cfg} 格式异常或存在大小写重复键，已拒绝写入：{exc}") from exc
                key_records: list[dict[str, Any]] = []
                for full_key, new_val in updates.items():
                    sec, opt = split_cfg_key(full_key)
                    had_key = doc_before.has_option(sec, opt)
                    old_val = doc_before.get(sec, opt) if had_key else None
                    key_records.append(
                        {
                            "section": sec,
                            "option": opt,
                            "existed_before": had_key,
                            "before_value": old_val,
                            "installed_value": str(new_val),
                        }
                    )
                config_records.append(
                    {
                        "rel_path": rel_cfg,
                        "existed_before": existed_cfg,
                        "before_sha256": cfg_before_sha,
                        "keys": key_records,
                    }
                )

            ledger["files"] = file_records
            ledger["configs"] = config_records
            ledger["status"] = "backed_up"
            ledger["phase"] = "backed_up"
            ledger["updated_at"] = time.time()
            self._save_ledger(ledger)
            if fail_at_phase == "backed_up":
                raise OSError("模拟 backed_up 阶段崩溃")

            # 3. 写入应用阶段账本，再按清单原子替换文件与配置键
            ledger["status"] = "applying"
            ledger["phase"] = "applying"
            ledger["updated_at"] = time.time()
            self._save_ledger(ledger)

            for idx, (src, rel) in enumerate(staged_files):
                dst = _safe_target(self.game_dir, rel)
                dst.parent.mkdir(parents=True, exist_ok=True)
                part = dst.with_name(dst.name + ".hiro.part")
                shutil.copy2(src, part)
                with part.open("r+b") as pfh:
                    pfh.flush()
                    os.fsync(pfh.fileno())
                os.replace(part, dst)
                if (fail_after_first_write or fail_at_phase == "applying") and idx == 0:
                    raise OSError("模拟替换中途崩溃")

            for cfg_entry in config_records:
                cfg_dst = _safe_target(self.game_dir, cfg_entry["rel_path"])
                kv = {(krec["section"], krec["option"]): krec["installed_value"] for krec in cfg_entry["keys"]}
                update_ini_keys_atomic(cfg_dst, kv)

            ledger["status"] = "pending_verify"
            ledger["phase"] = "pending_verify"
            ledger["recovery_required"] = True
            ledger["updated_at"] = time.time()
            self._save_ledger(ledger)
            return ledger
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

    def verify_and_commit(
        self,
        *,
        probe_readiness: Callable[[], ReadinessReport],
        defer_reason: str | None = None,
        is_game_running: Callable[[], bool] | None = None,
        verify_restored: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        """验证候选组件就绪状态，通过提交 committed，明确失败后自动恢复上一套组合。"""
        with self._lease():
            insp, ledger = inspect_component_directory(self.state_dir, self.game_dir, pending_dir=self.pending_dir)
            self._assert_ledger_readable(insp, ledger)
            self._assert_mutation_allowed(insp.phase, action="verify", game_running=False)
            if not ledger or ledger.get("status") != "pending_verify":
                raise ComponentError("当前没有处于 pending_verify 状态的候选组件")

            if defer_reason:
                ledger["last_defer_reason"] = defer_reason
                ledger["updated_at"] = time.time()
                self._save_ledger(ledger)
                return ledger

            report = probe_readiness()
            if report.ready:
                ledger["status"] = "committed"
                ledger["phase"] = "committed"
                ledger["active_combination_id"] = ledger.get("combination_id") or ledger.get("manifest_id")
                ledger["recovery_required"] = False
                ledger["committed_at"] = time.time()
                ledger["verified_version"] = report.version
                ledger["verified_frame_source"] = report.frame_source
                self._save_ledger(ledger)
                return ledger

            running = is_game_running() if is_game_running is not None else _is_dmm_game_running(self.game_dir)
            self._assert_mutation_allowed(insp.phase, action="rollback", game_running=running)
            restored = self._rollback_to_previous_locked(allow_from_pending=True)
            if verify_restored is not None and not verify_restored():
                raise ComponentError("自动恢复上一套组合后验证未通过")
            restored_to_save = {k: v for k, v in restored.items() if k != "idempotent_noop"}
            restored_to_save["rollback_reason"] = "; ".join(report.errors) or "readiness_check_failed"
            self._save_ledger(restored_to_save)
            restored["rollback_reason"] = restored_to_save["rollback_reason"]
            return restored

    def recover_unfinished_transaction(
        self,
        *,
        is_game_or_task_running: Callable[[], bool] | None = None,
    ) -> dict[str, Any] | None:
        """重启恢复：按核心 RECOVERY_POLICY 对每个阶段执行确定性恢复。"""
        with self._lease():
            insp, ledger = inspect_component_directory(self.state_dir, self.game_dir, pending_dir=self.pending_dir)
            self._assert_ledger_readable(insp, ledger)
            if insp.phase not in KNOWN_COMPONENT_PHASES:
                raise PendingVerificationBlockedError(f"未知账本阶段 {insp.phase!r}，拒绝自动恢复")
            if ledger is None:
                return None
            action = RECOVERY_POLICY.get(insp.phase, "manual_recovery_required")
            running = (
                is_game_or_task_running()
                if is_game_or_task_running is not None
                else _is_dmm_game_running(self.game_dir)
            )
            if action == "cleanup_stage_and_reset":
                self._assert_mutation_allowed(insp.phase, action="recover", game_running=running)
                bdir = Path(str(ledger.get("backup_dir") or ""))
                if bdir.is_dir():
                    shutil.rmtree(bdir, ignore_errors=True)
                self._apply_rollback_metadata(ledger)
                self._save_ledger(ledger)
                return ledger
            if action in ("rollback_from_backup", "resume_rollback"):
                self._assert_mutation_allowed(insp.phase, action="rollback", game_running=running)
                return self._rollback_to_previous_locked(
                    allow_from_pending=True,
                    skip_user_mod_check=True,
                )
            self._assert_mutation_allowed(insp.phase, action="recover", game_running=running)
            return ledger

    def rollback_to_previous(
        self,
        *,
        allow_from_pending: bool = False,
        skip_user_mod_check: bool = False,
        is_game_or_task_running: Callable[[], bool] | None = None,
        fail_during_rollback: bool = False,
    ) -> dict[str, Any]:
        """幂等安全回滚上一套组合：校验备份存在与完整性、保护用户改动、支持中断续回。"""
        with self._lease():
            running = (
                is_game_or_task_running()
                if is_game_or_task_running is not None
                else _is_dmm_game_running(self.game_dir)
            )
            insp, raw_ledger = inspect_component_directory(self.state_dir, self.game_dir, pending_dir=self.pending_dir)
            self._assert_ledger_readable(insp, raw_ledger)
            self._assert_mutation_allowed(insp.phase, action="rollback", game_running=running)
            return self._rollback_to_previous_locked(
                allow_from_pending=allow_from_pending,
                skip_user_mod_check=skip_user_mod_check,
                fail_during_rollback=fail_during_rollback,
            )

    def _rollback_to_previous_locked(
        self,
        *,
        allow_from_pending: bool = False,
        skip_user_mod_check: bool = False,
        fail_during_rollback: bool = False,
    ) -> dict[str, Any]:
        del allow_from_pending
        ledger = self.load_ledger()
        if not ledger:
            raise ComponentError("没有可恢复的安装账本记录")

        try:
            disk_hashes, backup_hashes, disk_cfg = compute_disk_and_backup_state(self.game_dir, ledger)
        except IniFormatError as exc:
            raise UserModifiedConflictError([f"配置文件格式损坏（{exc}）"]) from exc
        ok, reason, details = verify_rollback_preconditions(
            ledger,
            disk_hashes=disk_hashes,
            backup_hashes=backup_hashes,
            disk_config_values=disk_cfg,
            skip_user_mod_check=skip_user_mod_check,
        )
        if not ok:
            if reason == "old_combination_unverifiable":
                ledger["status"] = "blocked_recovery"
                ledger["phase"] = "blocked_recovery"
                ledger["recovery_required"] = True
                ledger["updated_at"] = time.time()
                self._save_ledger(ledger)
                raise OldCombinationUnverifiableError(details)
            raise UserModifiedConflictError(details)

        if reason == "idempotent_noop":
            return {**ledger, "idempotent_noop": True}

        backup_dir = Path(str(ledger["backup_dir"]))
        files: list[dict[str, Any]] = list(ledger.get("files") or [])
        configs: list[dict[str, Any]] = list(ledger.get("configs") or [])

        ledger["status"] = "rolling_back"
        ledger["phase"] = "rolling_back"
        ledger["recovery_required"] = True
        ledger["updated_at"] = time.time()
        self._save_ledger(ledger)
        if fail_during_rollback:
            raise OSError("模拟回滚中途崩溃")

        # 1. 按记录逐项恢复配置键（保留 BOM、注释、未知节与用户热键）
        for cfg_entry in reversed(configs):
            rel_cfg = cfg_entry["rel_path"]
            cfg_dst = _safe_target(self.game_dir, rel_cfg)
            if not cfg_entry.get("existed_before"):
                if cfg_dst.exists():
                    cfg_dst.unlink()
                continue
            if cfg_dst.is_file():
                try:
                    restore_ini_keys_atomic(cfg_dst, cfg_entry.get("keys") or [])
                except IniFormatError as exc:
                    raise UserModifiedConflictError([f"{rel_cfg}（{exc}）"]) from exc

        # 2. 按记录逐项恢复文件（原本不存在的文件删除，原本存在的文件从备份原子还原并核验哈希）
        for entry in reversed(files):
            rel = entry["rel_path"]
            dst = _safe_target(self.game_dir, rel)
            if entry.get("existed_before"):
                bpath = backup_dir / entry["backup_rel"]
                if not bpath.is_file():
                    raise OldCombinationUnverifiableError([rel])
                want_sha = entry.get("before_sha256")
                try:
                    copy_file_atomic(bpath, dst, expected_sha256=want_sha)
                except ValueError as exc:
                    raise OldCombinationUnverifiableError([f"{rel}（回滚写入校验失败：{exc}）"]) from exc
            elif dst.exists():
                dst.unlink()

        self._apply_rollback_metadata(ledger)
        self._save_ledger(ledger)
        return {**ledger, "idempotent_noop": False}


def discover_dmm_game_dir(env: Mapping[str, str] | None = None) -> Path | None:
    """从 HIRO_DMM_GAME_DIR 或 DMM Game Player 配置（dmmgame.cnf）解析学园偶像大师安装目录。"""
    env_map = env if env is not None else os.environ
    explicit = (env_map.get("HIRO_DMM_GAME_DIR") or "").strip()
    if explicit:
        return Path(explicit)
    appdata = env_map.get("APPDATA") or os.environ.get("APPDATA") or ""
    if not appdata:
        return None
    cnf = Path(appdata) / "dmmgameplayer5" / "dmmgame.cnf"
    if not cnf.is_file():
        return None
    try:
        data = json.loads(cnf.read_text(encoding="utf-8"))
        for item in data.get("contents") or []:
            if item.get("productId") == "gakumas":
                p = (item.get("detail") or {}).get("path")
                if p:
                    return Path(p)
    except Exception:  # noqa: BLE001
        return None
    return None


def _host_versions() -> tuple[str, str]:
    try:
        hiro_ver = importlib.metadata.version("hiro-gakumas-hero")
    except importlib.metadata.PackageNotFoundError:
        hiro_ver = "0.2.0"
    try:
        core_ver = importlib.metadata.version("hiro-local-core")
    except importlib.metadata.PackageNotFoundError:
        core_ver = "0.1.0"
    return hiro_ver, core_ver


def combination_manifest_from_component_manifest(
    manifest: ComponentManifest,
    *,
    channel: Literal["approved", "candidate"] = "approved",
    hiro_version: str = "",
    core_version: str = "",
    protocol_ranges: tuple[ProtocolRange, ...] = SUPPORTED_PROTOCOLS,
    game_version_spec: str = "*",
    required_capabilities: frozenset[str] = REQUIRED_SWITCH_CAPABILITIES,
    combination_id: str = "",
) -> CombinationManifest:
    """将 ComponentManifest 映射为用于核心兼容性判定的 CombinationManifest。"""
    def_hiro, def_core = _host_versions()
    loader_ver = ""
    loader_sha = ""
    plugin_ver = ""
    plugin_sha = ""
    asset_digests: list[ComponentAssetDigest] = []
    for asset in manifest.assets:
        low_name = asset.name.lower()
        if "loader" in low_name or asset.asset_filename.lower() == "version.dll":
            loader_ver = asset.version
            loader_sha = asset.sha256
        elif "autotools" in low_name or "gaku" in low_name:
            plugin_ver = asset.version
            plugin_sha = asset.sha256
        asset_digests.append(
            ComponentAssetDigest(
                name=asset.name,
                version=asset.version,
                asset_filename=asset.asset_filename,
                sha256=asset.sha256,
                target_files=tuple(sorted(asset.target_files.items())),
            )
        )
    return CombinationManifest(
        manifest_id=manifest.manifest_id,
        channel=channel,
        hiro_version=hiro_version or def_hiro,
        core_version=core_version or def_core,
        loader_version=loader_ver,
        loader_sha256=loader_sha,
        plugin_version=plugin_ver,
        plugin_sha256=plugin_sha,
        protocol_ranges=protocol_ranges,
        declared_capabilities=manifest.capabilities,
        required_capabilities=required_capabilities,
        game_version_spec=game_version_spec,
        assets=tuple(asset_digests),
        combination_id=combination_id,
    )


def load_install_manifest_file(path: Path) -> tuple[ComponentManifest, CombinationManifest]:
    """从 JSON 组合清单文件加载 ComponentManifest 与 CombinationManifest。"""
    if not path.is_file():
        raise CombinationIncompatibleError(f"组件组合清单文件不存在：{path}", reasons=["manifest_not_found"])
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise CombinationIncompatibleError(f"组件组合清单解析失败：{exc}", reasons=["manifest_invalid_json"]) from exc
    if not isinstance(raw, Mapping):
        raise CombinationIncompatibleError("组件组合清单必须是 JSON 对象", reasons=["manifest_not_object"])

    manifest_id = str(raw.get("manifest_id") or "").strip()
    runtime_version = str(raw.get("runtime_version") or manifest_id).strip()
    raw_assets = raw.get("assets")
    if not manifest_id or not isinstance(raw_assets, list) or not raw_assets:
        raise CombinationIncompatibleError("组件组合清单缺少 manifest_id 或 assets", reasons=["manifest_incomplete"])

    assets: list[AssetSpec] = []
    for item in raw_assets:
        if not isinstance(item, Mapping):
            raise CombinationIncompatibleError("组件资产条目必须是对象", reasons=["manifest_invalid_asset"])
        target_files_raw = item.get("target_files")
        if not isinstance(target_files_raw, Mapping) or not target_files_raw:
            raise CombinationIncompatibleError("组件资产缺少 target_files", reasons=["manifest_invalid_target_files"])
        assets.append(
            AssetSpec(
                name=str(item.get("name") or ""),
                version=str(item.get("version") or ""),
                asset_filename=str(item.get("asset_filename") or ""),
                sha256=str(item.get("sha256") or ""),
                download_url=str(item.get("download_url") or ""),
                target_files={str(k): str(v) for k, v in target_files_raw.items()},
            )
        )

    caps_raw = raw.get("declared_capabilities") or raw.get("capabilities") or []
    req_raw = raw.get("required_capabilities")
    declared_caps = frozenset(str(c) for c in caps_raw) if isinstance(caps_raw, list) else frozenset()
    required_caps = frozenset(str(c) for c in req_raw) if isinstance(req_raw, list) else REQUIRED_SWITCH_CAPABILITIES

    proto_raw = raw.get("protocol_ranges")
    proto_ranges: list[ProtocolRange] = []
    if isinstance(proto_raw, list) and proto_raw:
        for pr in proto_raw:
            if isinstance(pr, list) and len(pr) == 3:
                proto_ranges.append(ProtocolRange(major=int(pr[0]), min_minor=int(pr[1]), max_minor=int(pr[2])))
            elif isinstance(pr, Mapping):
                proto_ranges.append(
                    ProtocolRange(
                        major=int(pr["major"]),
                        min_minor=int(pr["min_minor"]),
                        max_minor=int(pr["max_minor"]),
                    )
                )
    if not proto_ranges:
        proto_ranges = list(SUPPORTED_PROTOCOLS)

    cfg_raw = raw.get("config_updates")
    config_updates: dict[str, dict[str, str]] = {}
    if isinstance(cfg_raw, Mapping):
        for fname, kmap in cfg_raw.items():
            if isinstance(kmap, Mapping):
                config_updates[str(fname)] = {str(k): str(v) for k, v in kmap.items()}

    comp_manifest = ComponentManifest(
        manifest_id=manifest_id,
        runtime_version=runtime_version,
        assets=tuple(assets),
        capabilities=declared_caps,
        config_updates=config_updates,
    )
    channel_val = str(raw.get("channel") or "approved")
    channel_lit: Literal["approved", "candidate"] = "candidate" if channel_val == "candidate" else "approved"
    if channel_val not in ("approved", "candidate"):
        raise CombinationIncompatibleError(f"未知组合通道：{channel_val}", reasons=[f"unknown_channel:{channel_val}"])

    comb_manifest = combination_manifest_from_component_manifest(
        comp_manifest,
        channel=channel_lit,
        hiro_version=str(raw.get("hiro_version") or ""),
        core_version=str(raw.get("core_version") or ""),
        protocol_ranges=tuple(proto_ranges),
        game_version_spec=str(raw.get("game_version_spec") or "*"),
        required_capabilities=required_caps,
        combination_id=str(raw.get("combination_id") or ""),
    )
    return comp_manifest, comb_manifest


def _download_asset_http(asset: AssetSpec, work_dir: Path) -> Path:
    import urllib.request

    dest = work_dir / asset.asset_filename
    req = urllib.request.Request(asset.download_url, headers={"User-Agent": "hiro-dmm-components/1.0"})
    with urllib.request.urlopen(req, timeout=120) as resp:  # noqa: S310
        data = resp.read()
    dest.write_bytes(data)
    return dest


def _json_dumps_for_stdout(payload: Mapping[str, Any]) -> str:
    enc = (getattr(sys.stdout, "encoding", None) or "").lower()
    ensure_ascii = "utf" not in enc
    return json.dumps(dict(payload), ensure_ascii=ensure_ascii)


def main(argv: list[str] | None = None) -> int:
    """供初星助手（Go 桌面端）与独立 CLI 调用的 DMM 组件管理入口（输出 Schema v1 JSON）。"""
    import argparse

    parser = argparse.ArgumentParser(description="Windows DMM GakuLoader/GakuAutoTools 组件事务管理")
    parser.add_argument("action", choices=("status", "preflight", "install", "verify", "recover", "rollback"))
    parser.add_argument("--game-dir", default="", help="DMM 游戏安装目录（省略时自动从配置解析）")
    parser.add_argument("--ledger-dir", default="", help="安装账本与备份目录（位于运行环境目录之外）")
    parser.add_argument("--pending-dir", default="", help="M2 未决输入记录目录（可选，默认读 HIRO_DMM_PENDING_DIR）")
    parser.add_argument(
        "--manifest", default="", help="install/preflight：组件组合清单 JSON 路径（可选，默认 HIRO_DMM_MANIFEST）"
    )
    parser.add_argument("--game-version", default="", help="install：目标游戏版本（可选）")
    parser.add_argument("--allow-candidate", action="store_true", help="install：允许安装 candidate 通道组合")
    parser.add_argument("--takeover-conflicts", action="store_true", help="install：确认接管冲突的第三方文件")
    parser.add_argument("--locale", default="", help="语言模式（ja|zh-CN，默认读 HIRO_DMM_LOCALE，缺省 ja）")
    parser.add_argument("--defer-reason", default="", help="verify：延后原因（如 uac_cancelled / login_interrupted）")
    parser.add_argument("--json", action="store_true", dest="as_json", help="输出 JSON")
    args = parser.parse_args(argv)

    game_dir = Path(args.game_dir) if args.game_dir else discover_dmm_game_dir()
    if game_dir is None:
        err_res = ComponentCommandResult(
            ok=False,
            action=args.action,
            status="unmanaged",
            phase="unmanaged",
            tasks_allowed=False,
            recovery_required=False,
            error="未能定位 DMM 游戏安装目录",
            error_type="GameDirNotFound",
        ).to_dict()
        print(_json_dumps_for_stdout(err_res) if args.as_json else f"ERROR: {err_res['error']}")
        return 1

    ledger_dir = Path(args.ledger_dir) if args.ledger_dir else default_ledger_dir()
    pending_dir = Path(args.pending_dir) if args.pending_dir else None
    mgr = DmmComponentManager(state_dir=ledger_dir, game_dir=game_dir, pending_dir=pending_dir)

    def _emit(res_dict: dict[str, Any], code: int) -> int:
        if args.as_json:
            print(_json_dumps_for_stdout(res_dict))
        else:
            print(res_dict if code == 0 else f"ERROR: {res_dict.get('error')}")
        return code

    def _attach_stage(
        payload: dict[str, Any],
        *,
        locale: str = "ja",
        has_conflicts: bool = False,
        migration_state: str = "",
        plugin_active: bool | None = None,
        resources_ready: bool | None = None,
        screen_verified: bool | None = None,
    ) -> dict[str, Any]:
        phase = str(payload.get("phase") or payload.get("status") or "")
        stage, stage_label = classify_dmm_stage(
            phase=phase,
            locale=locale,
            tasks_allowed=bool(payload.get("tasks_allowed", False)),
            recovery_required=bool(payload.get("recovery_required", False)),
            pending_input_blocked=bool(payload.get("pending_input_blocked", False)),
            plugin_active=plugin_active,
            resources_ready=resources_ready,
            screen_verified=screen_verified,
            has_conflicts=has_conflicts,
            migration_state=migration_state,
        )
        payload["stage"] = stage
        payload["stage_label"] = stage_label
        payload["diagnosis"] = redact_diagnostic_payload(
            {
                "stage": stage,
                "stage_label": stage_label,
                "locale": locale,
                "phase": phase,
                "tasks_allowed": bool(payload.get("tasks_allowed", False)),
                "recovery_required": bool(payload.get("recovery_required", False)),
                "recovery_action": str(payload.get("recovery_action") or "none"),
                "counts": {
                    "conflicts": len(payload.get("conflicts") or ()),
                    "non_jp_conflicts": len(payload.get("non_jp_conflicts") or ()),
                    "modified_paths": len(payload.get("modified_paths") or ()),
                    "missing_capabilities": len(payload.get("missing_capabilities") or ()),
                },
            }
        )
        return payload

    try:
        manifest_arg = (args.manifest or os.environ.get("HIRO_DMM_MANIFEST") or "").strip()
        eff_locale = resolve_dmm_locale(args.locale or None)
        if args.action == "status":
            insp, ledger = inspect_component_directory(ledger_dir, game_dir, pending_dir=pending_dir)
            res = build_status_result(
                action="status", game_dir=game_dir, inspection=insp, ledger=ledger, ok=True, locale=eff_locale
            )
            payload = res.to_dict()
            payload["baseline_missing_capabilities"] = BASELINE_MANIFEST_V0_1_0.missing_switch_capabilities()
            payload = _attach_stage(payload, locale=eff_locale)
            return _emit(payload, 0)

        if args.action == "preflight":
            if manifest_arg:
                comp_manifest, _ = load_install_manifest_file(Path(manifest_arg))
            elif eff_locale == "zh-CN":
                comp_manifest = HOSTED_ZH_FULL_CANDIDATE_MANIFEST
            else:
                comp_manifest = BASELINE_MANIFEST_V0_1_0
            pre = mgr.preflight_check(comp_manifest, locale=eff_locale)
            insp, ledger = inspect_component_directory(ledger_dir, game_dir, pending_dir=pending_dir)
            res = build_status_result(
                action="preflight",
                game_dir=game_dir,
                inspection=insp,
                ledger=ledger,
                ok=not pre.has_conflicts,
                conflicts=tuple(pre.conflicts),
                non_jp_conflicts=tuple(pre.non_jp_conflicts),
                conflict_details=tuple(pre.conflict_details),
                locale=eff_locale,
                existing_managed=tuple(pre.existing_managed),
            )
            payload = res.to_dict()
            payload["migration_state"] = pre.migration_state
            payload["unmanaged_matching"] = list(pre.unmanaged_matching)
            payload = _attach_stage(
                payload,
                locale=eff_locale,
                has_conflicts=pre.has_conflicts,
                migration_state=pre.migration_state,
            )
            return _emit(payload, 0)

        if args.action == "install":
            if manifest_arg:
                comp_manifest, comb_manifest = load_install_manifest_file(Path(manifest_arg))
            else:
                comp_manifest = BASELINE_MANIFEST_V0_1_0
                comb_manifest = combination_manifest_from_component_manifest(comp_manifest)
            ledger_res = mgr.stage_and_install(
                comp_manifest,
                fetch_asset=_download_asset_http,
                takeover_conflicts=bool(args.takeover_conflicts),
                combination=comb_manifest,
                game_version=args.game_version,
                allow_candidate=bool(args.allow_candidate),
                required_capabilities=REQUIRED_SWITCH_CAPABILITIES,
                locale=eff_locale,
            )
            insp, _ = inspect_component_directory(ledger_dir, game_dir, pending_dir=pending_dir)
            res = build_status_result(action="install", game_dir=game_dir, inspection=insp, ledger=ledger_res, ok=True)
            return _emit(res.to_dict(), 0)

        if args.action == "verify":
            from hiro.devices.gaku_autotools import GakuAutoToolsDevice, resolve_local_port_identity

            def _probe() -> ReadinessReport:
                dev = GakuAutoToolsDevice(install_dir=game_dir, identity_resolver=resolve_local_port_identity)
                try:
                    return dev.diagnose_readiness()
                finally:
                    with contextlib.suppress(Exception):
                        dev.close()

            ledger_res = mgr.verify_and_commit(
                probe_readiness=_probe,
                defer_reason=(args.defer_reason or None),
            )
            insp, _ = inspect_component_directory(ledger_dir, game_dir, pending_dir=pending_dir)
            res = build_status_result(
                action="verify",
                game_dir=game_dir,
                inspection=insp,
                ledger=ledger_res,
                ok=(ledger_res.get("status") == "committed"),
            )
            return _emit(res.to_dict(), 0)

        if args.action == "recover":
            ledger_res = mgr.recover_unfinished_transaction()
            insp, raw_after = inspect_component_directory(ledger_dir, game_dir, pending_dir=pending_dir)
            res = build_status_result(
                action="recover",
                game_dir=game_dir,
                inspection=insp,
                ledger=ledger_res or raw_after,
                ok=True,
            )
            return _emit(res.to_dict(), 0)

        ledger_res = mgr.rollback_to_previous()
        insp, raw_after = inspect_component_directory(ledger_dir, game_dir, pending_dir=pending_dir)
        res = build_status_result(
            action="rollback",
            game_dir=game_dir,
            inspection=insp,
            ledger=raw_after,
            ok=True,
            idempotent_noop=bool(ledger_res.get("idempotent_noop")),
        )
        return _emit(res.to_dict(), 0)

    except ValueError as exc:
        err_res = ComponentCommandResult(
            ok=False,
            action=args.action,
            status="blocked_recovery",
            phase="blocked_recovery",
            tasks_allowed=False,
            recovery_required=True,
            recovery_action="manual_recovery_required",
            error=str(exc),
            error_type="InvalidLocaleError",
        ).to_dict()
        err_res["stage"] = "manual_required"
        err_res["stage_label"] = DMM_STAGE_LABELS["manual_required"]
        return _emit(err_res, 2)

    except ComponentError as exc:
        insp, ledger = inspect_component_directory(ledger_dir, game_dir, pending_dir=pending_dir)
        conflicts: tuple[str, ...] = ()
        non_jp: tuple[str, ...] = ()
        mod_paths: tuple[str, ...] = ()
        missing_caps: tuple[str, ...] = ()
        if isinstance(exc, ThirdPartyConflictError):
            if exc.non_jp_conflict:
                non_jp = tuple(exc.conflicts)
            else:
                conflicts = tuple(exc.conflicts)
        elif isinstance(exc, UserModifiedConflictError):
            mod_paths = tuple(exc.modified_paths)
        elif isinstance(exc, OldCombinationUnverifiableError):
            mod_paths = tuple(exc.missing_paths)
        elif isinstance(exc, CombinationIncompatibleError):
            missing_caps = tuple(exc.missing_capabilities)
        res = build_status_result(
            action=args.action,
            game_dir=game_dir,
            inspection=insp,
            ledger=ledger,
            ok=False,
            conflicts=conflicts,
            non_jp_conflicts=non_jp,
            modified_paths=mod_paths,
            missing_capabilities=missing_caps,
            pending_input_blocked=isinstance(exc, PendingInputConflictError) or insp.reason == "pending_input_active",
            error=str(exc),
            error_type=type(exc).__name__,
        )
        payload = _attach_stage(res.to_dict(), has_conflicts=bool(conflicts or non_jp))
        return _emit(payload, 1)


if __name__ == "__main__":
    raise SystemExit(main())
