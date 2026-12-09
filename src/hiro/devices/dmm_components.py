"""Windows DMM GakuLoader / GakuAutoTools 固定组件清单与事务型安装、升级、恢复管理（任务 4）。

设计要点：
- 固定组件清单钉住版本、资产文件名、SHA256 与兼容能力；
  基线资产为 GakuLoader v1.1.0 和 GakuAutoTools v0.1.0，同时记录正式切换所需的候选能力门槛；
- 安装前检查：确认游戏与相关任务已退出，清点现有 Loader / 插件 / 配置；
  发现第三方 version.dll、同名插件或冲突配置（含非原版日文改字插件）时列出涉及文件，由玩家决定接管或取消；
- 校验后暂存安装：先校验 SHA256、路径越界与布局，仅写清单列出的文件与配置键；
  改动前在运行环境目录之外持久化账本（dmm-install-ledger.json）并备份上一套可用运行环境与游戏目录原值
  （首次切换也记录原本不存在的文件，供退回旧版时还原）；
- 就绪后提交：文件落地后标记为 pending_verify，仅允许启动验证流程；
  通过插件版本、API、UI 树、抓帧与虚拟输入就绪验证后原子提交 committed；
  验证明确失败自动恢复上一套组合；登录中断 / UAC 取消 / 用户关游戏保留 pending_verify 等下次启动重验；
- 版本回滚与冲突保护：恢复前逐项比对账本记录的安装结果 SHA256 与当前磁盘文件，
  用户事后改动的文件原样保留，报告具体冲突并暂停版本切换。
"""

from __future__ import annotations

import configparser
import hashlib
import json
import os
import shutil
import tempfile
import time
import zipfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from hiro.devices.gaku_autotools import ReadinessReport, normalize_install_dir

LEDGER_FILENAME = "dmm-install-ledger.json"

# 正式切换所需的全套能力；v0.1.0 基线缺少 formation_rename_text、bound_graceful_exit、r2_exam_direct 等候选能力
REQUIRED_SWITCH_CAPABILITIES = frozenset(
    {
        "present_capture",
        "unity_ui_snapshot",
        "virtual_input",
        "virtual_input_ready_signal",
        "bound_graceful_exit",
        "formation_rename_text",
        "r2_exam_direct",
    }
)

# 已知与原版日文 OCR 冲突的第三方插件特征名
KNOWN_NON_JP_CONFLICTS = frozenset({"localify", "gakumas-localify", "gaku-localify", "xunity.autotranslator"})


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
    """候选组件处于 pending_verify 状态，仅允许运行验证流程，禁止启动常规任务。"""


class UserModifiedConflictError(ComponentError):
    """回滚/降级前发现用户事后自行改动了文件，原样保留并暂停版本切换。"""

    def __init__(self, modified_paths: list[str]):
        super().__init__("检测到用户事后改动了以下文件，已原样保留并暂停本次版本切换：" + "、".join(modified_paths))
        self.modified_paths = list(modified_paths)


@dataclass(frozen=True)
class AssetSpec:
    """单个固定发行资产的校验与部署规范。"""

    name: str
    version: str
    asset_filename: str
    sha256: str
    download_url: str
    # 目标相对游戏目录的部署清单：{zip内路径或""表示单文件: 游戏目录相对路径}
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


# 已核对 GitHub Release 资产的基线清单（v0.1.0 缺改名/R2直读等候选能力，不能直接用于正式切换）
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


@dataclass
class PreflightResult:
    game_dir: str
    conflicts: list[str] = field(default_factory=list)
    non_jp_conflicts: list[str] = field(default_factory=list)
    existing_managed: list[str] = field(default_factory=list)

    @property
    def has_conflicts(self) -> bool:
        return bool(self.conflicts or self.non_jp_conflicts)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _safe_target_path(game_dir: Path, rel_path: str) -> Path:
    root = game_dir.resolve()
    target = (game_dir / rel_path).resolve()
    if root != target and root not in target.parents:
        raise AssetChecksumError(f"目标路径越界：{rel_path!r}")
    return target


def _safe_extract_zip(zip_path: Path, out_dir: Path) -> None:
    root = out_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            dest = (out_dir / info.filename).resolve()
            if root != dest and root not in dest.parents:
                raise AssetChecksumError(f"压缩包内存在越界路径：{info.filename!r}")
        zf.extractall(out_dir)


def _load_ini(path: Path) -> configparser.ConfigParser:
    cp = configparser.ConfigParser(interpolation=None)
    cp.optionxform = str  # type: ignore[assignment]
    if path.is_file():
        cp.read_string(path.read_text(encoding="utf-8-sig"))
    return cp


def _write_ini(path: Path, cp: configparser.ConfigParser) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".hiro.part")
    with part.open("w", encoding="utf-8", newline="\n") as f:
        cp.write(f)
    os.replace(part, path)


def _split_cfg_key(full_key: str) -> tuple[str, str]:
    if "." in full_key:
        sec, opt = full_key.split(".", 1)
        return sec.strip(), opt.strip()
    return "GakuAutoTools", full_key.strip()


def default_ledger_dir(home: Path | None = None) -> Path:
    base = Path(home) if home is not None else Path(os.environ.get("HIRO_HOME") or (Path.home() / ".hiro"))
    return base / "dmm-ledger"


def assert_dmm_tasks_allowed(home: Path | None = None, game_dir: Path | None = None) -> None:
    """若存在未完成或待验证的 DMM 组件账本（applying / pending_verify），阻止普通自动任务启动。"""
    ledger_dir = default_ledger_dir(home)
    ledger_path = ledger_dir / LEDGER_FILENAME
    if not ledger_path.is_file():
        return
    try:
        ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    status = ledger.get("status")
    if status in ("applying", "pending_verify"):
        raise PendingVerificationBlockedError(f"DMM 组件处于 {status} 状态，请先完成就绪验证或恢复上一套组合")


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

    def __init__(self, state_dir: Path, game_dir: Path) -> None:
        self.state_dir = Path(state_dir)
        self.game_dir = Path(game_dir)
        self.ledger_path = self.state_dir / LEDGER_FILENAME
        self.backup_root = self.state_dir / "dmm-backups"

    def _lease(self, owner_token: str | None = None):
        from hiro.devices.dmm_lifecycle import DmmOperationLease

        token = owner_token or f"dmm-comp-{os.getpid()}"
        return DmmOperationLease(self.game_dir, owner_token=token, lock_root=self.state_dir / "locks")

    def load_ledger(self) -> dict[str, Any] | None:
        if not self.ledger_path.is_file():
            return None
        return json.loads(self.ledger_path.read_text(encoding="utf-8"))

    def _save_ledger(self, data: dict[str, Any]) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.ledger_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.ledger_path)

    def assert_normal_tasks_allowed(self) -> None:
        """若存在待验证候选组件，阻止普通自动任务启动（仅允许验证流程）。"""
        ledger = self.load_ledger()
        if ledger and ledger.get("status") in ("applying", "pending_verify"):
            raise PendingVerificationBlockedError(
                f"DMM 组件处于 {ledger['status']} 状态，请先完成就绪验证或恢复上一套组合"
            )

    def preflight_check(
        self,
        manifest: ComponentManifest,
        *,
        is_game_or_task_running: Callable[[], bool] | None = None,
    ) -> PreflightResult:
        """安装前检查：确认游戏与任务已退出，清点第三方 Loader、同名插件与非原版日文冲突。"""
        running = (
            is_game_or_task_running() if is_game_or_task_running is not None else _is_dmm_game_running(self.game_dir)
        )
        if running:
            raise GameRunningConflictError("请先退出 DMM 游戏及相关自动任务后再执行组件变更")
        if not self.game_dir.is_dir():
            raise ComponentError(f"DMM 游戏目录不存在：{self.game_dir}")

        ledger = self.load_ledger()
        managed_hashes: dict[str, str] = {}
        if ledger and ledger.get("status") == "committed":
            managed_hashes = {
                entry["rel_path"]: entry["installed_sha256"]
                for entry in ledger.get("files", [])
                if entry.get("installed_sha256")
            }

        res = PreflightResult(game_dir=normalize_install_dir(self.game_dir))

        # 检查非原版日文改字冲突插件（扫描根目录与 GakuLoader/plugins）
        for cand in list(self.game_dir.glob("*.dll")) + list((self.game_dir / "GakuLoader" / "plugins").glob("*.dll")):
            stem = cand.stem.lower()
            if any(marker in stem for marker in KNOWN_NON_JP_CONFLICTS):
                rel = cand.relative_to(self.game_dir).as_posix()
                res.non_jp_conflicts.append(rel)

        # 检查清单涉及的目标文件是否已有外部第三方文件
        for asset in manifest.assets:
            for rel in asset.target_files.values():
                target = _safe_target_path(self.game_dir, rel)
                if not target.exists():
                    continue
                cur_sha = sha256_file(target)
                if rel in managed_hashes and managed_hashes[rel] == cur_sha:
                    res.existing_managed.append(rel)
                else:
                    res.conflicts.append(rel)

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
    ) -> dict[str, Any]:
        """校验后暂存安装，持久化账本与完整备份，落地后标记为 pending_verify。"""
        with self._lease():
            return self._stage_and_install_locked(
                manifest,
                fetch_asset=fetch_asset,
                previous_runtime_version=previous_runtime_version,
                takeover_conflicts=takeover_conflicts,
                is_game_or_task_running=is_game_or_task_running,
                fail_after_first_write=fail_after_first_write,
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
    ) -> dict[str, Any]:
        pre = self.preflight_check(manifest, is_game_or_task_running=is_game_or_task_running)
        if pre.non_jp_conflicts:
            raise ThirdPartyConflictError(
                "检测到可能修改游戏日文界面的插件，请先移除以保持原版日文界面：" + "、".join(pre.non_jp_conflicts),
                conflicts=pre.non_jp_conflicts,
                non_jp_conflict=True,
            )
        if pre.conflicts and not takeover_conflicts:
            raise ThirdPartyConflictError(
                "检测到第三方文件冲突，请确认是否接管：" + "、".join(pre.conflicts),
                conflicts=pre.conflicts,
                non_jp_conflict=False,
            )

        self.state_dir.mkdir(parents=True, exist_ok=True)
        work_dir = Path(tempfile.mkdtemp(prefix="dmm-stage-", dir=self.state_dir))
        tx_id = f"tx-{int(time.time() * 1000)}"
        backup_dir = self.backup_root / tx_id
        backup_dir.mkdir(parents=True, exist_ok=True)

        try:
            # 1. 下载到暂存目录并校验 SHA256 与文件布局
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
                    _safe_extract_zip(downloaded, extract_dir)
                    for inner, rel in asset.target_files.items():
                        src = extract_dir / inner
                        if not src.is_file():
                            raise AssetChecksumError(f"压缩包缺少布局文件：{inner}")
                        _safe_target_path(self.game_dir, rel)
                        staged_files.append((src, rel))
                else:
                    for _inner, rel in asset.target_files.items():
                        _safe_target_path(self.game_dir, rel)
                        staged_files.append((downloaded, rel))

            # 2. 持久化改动前账本与备份（首次安装也记录原本不存在的文件）
            prev_ledger = self.load_ledger()
            file_records: list[dict[str, Any]] = []
            for src, rel in staged_files:
                dst = _safe_target_path(self.game_dir, rel)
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

            # 2b. 记录并备份即将改动的配置键（只写清单列出的配置键，保留原值供回滚）
            config_records: list[dict[str, Any]] = []
            for rel_cfg, updates in (manifest.config_updates or {}).items():
                cfg_dst = _safe_target_path(self.game_dir, rel_cfg)
                existed_cfg = cfg_dst.is_file()
                cp_before = _load_ini(cfg_dst) if existed_cfg else configparser.ConfigParser(interpolation=None)
                cp_before.optionxform = str  # type: ignore[assignment]
                key_records: list[dict[str, Any]] = []
                for full_key, new_val in updates.items():
                    sec, opt = _split_cfg_key(full_key)
                    had_key = cp_before.has_option(sec, opt)
                    old_val = cp_before.get(sec, opt) if had_key else None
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
                        "keys": key_records,
                    }
                )

            ledger = {
                "tx_id": tx_id,
                "status": "applying",
                "game_dir": normalize_install_dir(self.game_dir),
                "manifest_id": manifest.manifest_id,
                "target_runtime_version": manifest.runtime_version,
                "previous_runtime_version": previous_runtime_version
                or (prev_ledger.get("target_runtime_version", "") if prev_ledger else ""),
                "previous_manifest_id": prev_ledger.get("manifest_id", "") if prev_ledger else "",
                "backup_dir": str(backup_dir),
                "files": file_records,
                "configs": config_records,
                "updated_at": time.time(),
            }
            self._save_ledger(ledger)

            # 3. 按清单写入目标文件（先写 .part 再原子替换）
            for idx, (src, rel) in enumerate(staged_files):
                dst = _safe_target_path(self.game_dir, rel)
                dst.parent.mkdir(parents=True, exist_ok=True)
                part = dst.with_name(dst.name + ".hiro.part")
                shutil.copy2(src, part)
                os.replace(part, dst)
                if fail_after_first_write and idx == 0:
                    raise OSError("模拟替换中途崩溃")

            # 3b. 按清单写入配置键（仅改动清单列出的键）
            for cfg_entry in config_records:
                cfg_dst = _safe_target_path(self.game_dir, cfg_entry["rel_path"])
                cp = _load_ini(cfg_dst)
                for krec in cfg_entry["keys"]:
                    sec, opt = krec["section"], krec["option"]
                    if not cp.has_section(sec):
                        cp.add_section(sec)
                    cp.set(sec, opt, krec["installed_value"])
                _write_ini(cfg_dst, cp)

            # 4. 文件全部落地 -> 标为 pending_verify，等待就绪验证后提交
            ledger["status"] = "pending_verify"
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
        """验证候选组件就绪状态：
        - 登录中断 / UAC 取消 / 用户关游戏（defer_reason 非空）：保留 pending_verify 等下次启动重验；
        - 验证通过：提交 committed；
        - 验证明确失败：确认游戏退出后自动恢复上一套组合并验证。
        """
        ledger = self.load_ledger()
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
            ledger["committed_at"] = time.time()
            ledger["verified_version"] = report.version
            ledger["verified_frame_source"] = report.frame_source
            self._save_ledger(ledger)
            return ledger

        # 验证明确失败 -> 确认游戏已退出后自动回滚上一套组合
        running = is_game_running() if is_game_running is not None else _is_dmm_game_running(self.game_dir)
        if running:
            raise GameRunningConflictError("候选组件验证失败，但游戏仍在运行，请先退出游戏再执行自动恢复")
        restored = self.rollback_to_previous(allow_from_pending=True, is_game_or_task_running=lambda: False)
        if verify_restored is not None and not verify_restored():
            raise ComponentError("自动恢复上一套组合后验证未通过")
        restored["rollback_reason"] = "; ".join(report.errors) or "readiness_check_failed"
        self._save_ledger(restored)
        return restored

    def recover_unfinished_transaction(self) -> dict[str, Any] | None:
        """助手重启时优先处理未完成事务：
        - applying（替换中途崩溃）→ 自动恢复上一套组合；
        - pending_verify → 保留待验证状态，不跳过验证。
        """
        ledger = self.load_ledger()
        if not ledger:
            return None
        status = ledger.get("status")
        if status == "applying":
            return self.rollback_to_previous(
                allow_from_pending=True,
                skip_user_mod_check=True,
                is_game_or_task_running=lambda: _is_dmm_game_running(self.game_dir),
            )
        return ledger

    def rollback_to_previous(
        self,
        *,
        allow_from_pending: bool = False,
        skip_user_mod_check: bool = False,
        is_game_or_task_running: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        """恢复上一套可用运行环境及游戏目录状态（含首次引入 GakuAutoTools 后退回旧版）。

        恢复前确认游戏已退出并获取同安装目录操作权，再比对账本记录与当前磁盘文件；
        用户事后改动的文件原样保留，报告具体冲突并暂停切换。
        """
        with self._lease():
            running = (
                is_game_or_task_running()
                if is_game_or_task_running is not None
                else _is_dmm_game_running(self.game_dir)
            )
            if running:
                raise GameRunningConflictError("请先退出 DMM 游戏及相关自动任务后再执行组件回滚")
            return self._rollback_to_previous_locked(
                allow_from_pending=allow_from_pending,
                skip_user_mod_check=skip_user_mod_check,
            )

    def _rollback_to_previous_locked(
        self,
        *,
        allow_from_pending: bool = False,
        skip_user_mod_check: bool = False,
    ) -> dict[str, Any]:
        ledger = self.load_ledger()
        if not ledger:
            raise ComponentError("没有可恢复的安装账本记录")
        if ledger.get("status") == "pending_verify" and not allow_from_pending:
            pass  # 允许玩家主动从 pending_verify 退回

        backup_dir = Path(ledger["backup_dir"])
        files: list[dict[str, Any]] = list(ledger.get("files") or [])
        configs: list[dict[str, Any]] = list(ledger.get("configs") or [])

        # 1. 恢复前检查用户是否事后改动了已安装文件或配置键
        if not skip_user_mod_check:
            modified: list[str] = []
            for entry in files:
                rel = entry["rel_path"]
                dst = _safe_target_path(self.game_dir, rel)
                expected_sha = entry.get("installed_sha256")
                if not dst.is_file():
                    modified.append(f"{rel}（已被删除）")
                elif expected_sha and sha256_file(dst) != expected_sha:
                    modified.append(rel)
            for cfg_entry in configs:
                rel_cfg = cfg_entry["rel_path"]
                cfg_dst = _safe_target_path(self.game_dir, rel_cfg)
                if not cfg_dst.is_file():
                    modified.append(f"{rel_cfg}（已被删除）")
                    continue
                cp_cur = _load_ini(cfg_dst)
                for krec in cfg_entry.get("keys") or []:
                    sec, opt = krec["section"], krec["option"]
                    cur_val = cp_cur.get(sec, opt) if cp_cur.has_option(sec, opt) else None
                    if cur_val != krec["installed_value"]:
                        modified.append(f"{rel_cfg}[{sec}.{opt}]")
            if modified:
                raise UserModifiedConflictError(modified)

        # 2. 按记录逐项恢复配置键（原本不存在的文件删除，原本存在的只还原清单列出的键）
        for cfg_entry in reversed(configs):
            rel_cfg = cfg_entry["rel_path"]
            cfg_dst = _safe_target_path(self.game_dir, rel_cfg)
            if not cfg_entry.get("existed_before"):
                if cfg_dst.exists():
                    cfg_dst.unlink()
                continue
            if cfg_dst.is_file():
                cp = _load_ini(cfg_dst)
                for krec in cfg_entry.get("keys") or []:
                    sec, opt = krec["section"], krec["option"]
                    if krec.get("existed_before"):
                        if not cp.has_section(sec):
                            cp.add_section(sec)
                        cp.set(sec, opt, str(krec["before_value"]))
                    elif cp.has_option(sec, opt):
                        cp.remove_option(sec, opt)
                        if not cp.options(sec):
                            cp.remove_section(sec)
                _write_ini(cfg_dst, cp)

        # 2b. 按记录逐项恢复文件（原本不存在的文件删除，原本存在的文件从备份还原）
        for entry in reversed(files):
            rel = entry["rel_path"]
            dst = _safe_target_path(self.game_dir, rel)
            if entry.get("existed_before"):
                bpath = backup_dir / entry["backup_rel"]
                if not bpath.is_file():
                    raise ComponentError(f"缺少备份文件，无法恢复 {rel}：{bpath}")
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(bpath, dst)
            else:
                if dst.exists():
                    dst.unlink()

        ledger["status"] = "rolled_back"
        ledger["active_runtime_version"] = ledger.get("previous_runtime_version", "")
        ledger["rolled_back_at"] = time.time()
        self._save_ledger(ledger)
        return ledger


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


def _download_asset_http(asset: AssetSpec, work_dir: Path) -> Path:
    import urllib.request

    dest = work_dir / asset.asset_filename
    req = urllib.request.Request(asset.download_url, headers={"User-Agent": "hiro-dmm-components/1.0"})
    with urllib.request.urlopen(req, timeout=120) as resp:  # noqa: S310
        data = resp.read()
    dest.write_bytes(data)
    return dest


def main(argv: list[str] | None = None) -> int:
    """供初星助手（Go 桌面端）与独立 CLI 调用的 DMM 组件管理入口。"""
    import argparse

    parser = argparse.ArgumentParser(description="Windows DMM GakuLoader/GakuAutoTools 组件事务管理")
    parser.add_argument("action", choices=("status", "preflight", "install", "verify", "recover", "rollback"))
    parser.add_argument("--game-dir", default="", help="DMM 游戏安装目录（省略时自动从配置解析）")
    parser.add_argument("--ledger-dir", default="", help="安装账本与备份目录（位于运行环境目录之外）")
    parser.add_argument("--takeover-conflicts", action="store_true", help="install：确认接管冲突的第三方文件")
    parser.add_argument("--defer-reason", default="", help="verify：延后原因（如 uac_cancelled / login_interrupted）")
    parser.add_argument("--json", action="store_true", dest="as_json", help="输出 JSON")
    args = parser.parse_args(argv)

    game_dir = Path(args.game_dir) if args.game_dir else discover_dmm_game_dir()
    if game_dir is None:
        payload = {
            "ok": False,
            "action": args.action,
            "error": "未能定位 DMM 游戏安装目录",
            "error_type": "GameDirNotFound",
        }
        print(json.dumps(payload, ensure_ascii=False) if args.as_json else f"ERROR: {payload['error']}")
        return 1
    ledger_dir = Path(args.ledger_dir) if args.ledger_dir else default_ledger_dir()

    mgr = DmmComponentManager(state_dir=ledger_dir, game_dir=game_dir)
    try:
        if args.action == "status":
            ledger = mgr.load_ledger()
            payload = {
                "ok": True,
                "action": "status",
                "game_dir": normalize_install_dir(game_dir),
                "status": ledger.get("status") if ledger else "unmanaged",
                "manifest_id": ledger.get("manifest_id") if ledger else None,
                "baseline_missing_capabilities": BASELINE_MANIFEST_V0_1_0.missing_switch_capabilities(),
                "ledger": ledger,
            }
        elif args.action == "preflight":
            pre = mgr.preflight_check(BASELINE_MANIFEST_V0_1_0)
            payload = {
                "ok": not pre.has_conflicts,
                "action": "preflight",
                "game_dir": pre.game_dir,
                "conflicts": pre.conflicts,
                "non_jp_conflicts": pre.non_jp_conflicts,
                "existing_managed": pre.existing_managed,
            }
        elif args.action == "install":
            res = mgr.stage_and_install(
                BASELINE_MANIFEST_V0_1_0,
                fetch_asset=_download_asset_http,
                takeover_conflicts=bool(args.takeover_conflicts),
            )
            payload = {"ok": True, "action": "install", "ledger": res}
        elif args.action == "verify":
            from hiro.devices.gaku_autotools import GakuAutoToolsDevice, resolve_local_port_identity

            def _probe() -> ReadinessReport:
                dev = GakuAutoToolsDevice(install_dir=game_dir, identity_resolver=resolve_local_port_identity)
                try:
                    return dev.diagnose_readiness()
                finally:
                    dev.close()

            res = mgr.verify_and_commit(
                probe_readiness=_probe,
                defer_reason=(args.defer_reason or None),
            )
            payload = {"ok": res.get("status") == "committed", "action": "verify", "ledger": res}
        elif args.action == "recover":
            res = mgr.recover_unfinished_transaction()
            payload = {"ok": True, "action": "recover", "ledger": res}
        else:
            res = mgr.rollback_to_previous()
            payload = {"ok": True, "action": "rollback", "ledger": res}
    except ComponentError as exc:
        payload = {"ok": False, "action": args.action, "error": str(exc), "error_type": type(exc).__name__}
        if args.as_json:
            print(json.dumps(payload, ensure_ascii=False))
        else:
            print(f"ERROR: {exc}")
        return 1

    if args.as_json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
