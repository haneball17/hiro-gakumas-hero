"""Windows DMM 统一游戏生命周期、会话归属绑定与跨进程操作权管理（任务 4）。

设计要点：
- 桌面任务、独立 CLI、scripts/play.ps1 按规范化游戏安装目录共用同一跨进程操作权锁；
- 启动、退出、组件变更与自动任务互斥；同一任务内部启动与收尾沿用同一操作权；只读预览不抢占写锁；
- 人工接管期间保留操作权占位，阻止其他自动任务抢占；
- 常规启动路径由程序全程自动处理；仅当必须由本人完成系统/认证交互（安全桌面 UAC、验证码、二次验证）
  或有界检查后仍无法安全继续时，抛出 ManualInterventionRequired，并支持完成后自动重查会话续跑；
- 正常退出只针对已绑定的游戏实例（PID + 启动时间 + 安装目录），禁用强制终止与注册表清理，
  DMM 的 game 与 emulator 均只关游戏、DMM Game Player 保持运行；插件离线后继续等待已绑定 PID 真实退出。
"""

from __future__ import annotations

import logging
import os
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hiro.cli.lock import FileLock
from hiro.devices.dmm_locale import resolve_dmm_locale
from hiro.devices.gaku_autotools import (
    ErrorCode,
    GakuDeviceError,
    ReadinessReport,
    SessionIdentity,
    SessionMismatchError,
    normalize_install_dir,
    session_ref,
)
from hiro.loop.errors import ResumeBlocked
from hiro_local.store.file_lease import FileOperationLease, lease_lock_path  # noqa: F401

logger = logging.getLogger(__name__)
_ACTIVATE_SUMMARY_RE = re.compile(r"\[ActivateSummary\].*order=\[([^\]]*)\]")


class DmmAdmissionError(GakuDeviceError):
    """DMM 运行时准入校验失败（语言模式冲突、配置损坏、资源更新中或缺少激活证据）。"""

    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(
            ErrorCode.PLUGIN_NOT_READY,
            message,
            details={"admission_code": code, **(details or {})},
        )
        self.admission_code = code


def parse_activated_plugins_from_log(log_path: Path) -> set[str] | None:
    """Parse plugin IDs from the latest session's [ActivateSummary] line in gakuloader.log."""
    if not log_path.is_file():
        return None
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    if "Session started" not in text:
        return None
    last_session = text.rsplit("Session started", 1)[-1]
    matches = _ACTIVATE_SUMMARY_RE.findall(last_session)
    if not matches:
        return None
    order_raw = matches[-1].strip()
    if not order_raw:
        return set()
    return {item.strip().lower() for item in re.split(r"\s*(?:->|,)\s*", order_raw) if item.strip()}


def _is_localify_plugin_id(plugin_id: str) -> bool:
    low = plugin_id.strip().lower()
    return "localify" in low


def verify_dmm_runtime_admission(
    game_dir: str | Path | None,
    *,
    locale: str | None = None,
    local_root: Path | None = None,
    activated_plugins: Sequence[str] | None = None,
    screen_shows_zh: bool = False,
    require_activation_evidence: bool | None = None,
    check_resources: bool = True,
    gakuloader_log_path: Path | None = None,
) -> str:
    """Enforce runtime locale, config integrity, update-in-progress, and plugin activation evidence checks."""
    from hiro.devices.dmm_components import (
        APPROVED_HOSTED_LOADER_SHA256S,
        APPROVED_HOSTED_LOCALIFY_SHA256S,
        GAKU_AUTOTOOLS_ZH_DLL_SHA256,
        HOSTED_GAKULOADER_INI_REL,
    )
    from hiro.devices.localify_migration import (
        classify_localify_installation,
        inspect_resource_readiness,
    )
    from hiro_local.store.component_store import IniFormatError, is_pe_x64, read_ini_document, sha256_file
    from hiro_local_core import KNOWN_NON_JP_CONFLICTS

    try:
        eff_locale = resolve_dmm_locale(locale)
    except ValueError as exc:
        raise DmmAdmissionError("invalid_locale", str(exc)) from exc

    # 1. Explicit screen observation mismatch check (always active, even without disk path)
    if screen_shows_zh and eff_locale == "ja":
        raise DmmAdmissionError(
            "ja_mode_screen_shows_zh",
            "当前为日文模式（HIRO_DMM_LOCALE=ja），但画面显示中文汉化界面，已阻止操作",
        )

    # 2. Explicit activated plugin list check
    eff_activated: set[str] | None = (
        {str(p).strip().lower() for p in activated_plugins if str(p).strip()} if activated_plugins is not None else None
    )
    if eff_activated is not None:
        zh_active = any(_is_localify_plugin_id(pid) for pid in eff_activated)
        if eff_locale == "ja" and zh_active:
            raise DmmAdmissionError(
                "ja_mode_zh_plugin_active",
                "当前为日文模式（HIRO_DMM_LOCALE=ja），但运行中会话已激活汉化插件，已阻止操作",
                details={"activated_plugins": sorted(eff_activated)},
            )
        if eff_locale == "zh-CN" and not {"gakumas.localify", "gaku.autotools"} <= eff_activated:
            raise DmmAdmissionError(
                "zh_mode_missing_activation_evidence",
                "当前为中文模式（HIRO_DMM_LOCALE=zh-CN），但未检测到 GakuLocalify 插件激活证据",
                details={"activated_plugins": sorted(eff_activated)},
            )

    raw_dir = str(game_dir or "").strip()
    if not raw_dir or raw_dir == "dmm-default":
        if eff_locale == "zh-CN":
            raise DmmAdmissionError(
                "zh_mode_game_dir_missing",
                "中文模式要求核对真实游戏安装目录与插件激活证据，但未提供有效目录",
            )
        return eff_locale

    gdir = Path(raw_dir)
    if not gdir.is_dir():
        if eff_locale == "zh-CN":
            raise DmmAdmissionError("zh_mode_game_dir_missing", f"中文模式游戏目录不存在：{gdir}")
        return eff_locale

    # 3. Validate gakuloader.ini syntax & duplicate keys (never treat =true as proof of activation!)
    for ini_rel in (HOSTED_GAKULOADER_INI_REL, "gakuloader.ini"):
        ini_path = gdir / ini_rel
        if ini_path.is_file():
            try:
                read_ini_document(ini_path)
            except IniFormatError as exc:
                raise DmmAdmissionError(
                    "corrupt_gakuloader_ini",
                    f"配置文件 {ini_rel} 损坏或存在大小写重复键，仅允许诊断：{exc}",
                    details={"ini_path": ini_rel},
                ) from exc

    # 4. Check pending updates / fresh-init / interrupted migrations
    _mig_state, mig_reasons = classify_localify_installation(
        gdir,
        approved_loader_sha256s=APPROVED_HOSTED_LOADER_SHA256S,
        approved_hosted_dll_sha256s=APPROVED_HOSTED_LOCALIFY_SHA256S,
    )
    blocking_update_reasons = [
        r
        for r in mig_reasons
        if r.startswith(
            (
                "pending_fresh_init:",
                "pending_update_sandbox",
                "unreadable_update_sandbox",
                "incomplete_migration_",
                "corrupt_migration_journal:",
            )
        )
    ]
    if blocking_update_reasons:
        raise DmmAdmissionError(
            "resource_update_in_progress",
            "检测到 GakuLocalify 资源初始化或更新尚未完成，仅允许诊断：" + "、".join(blocking_update_reasons),
            details={"reasons": blocking_update_reasons},
        )

    # 5. Inspect DLL presence against requested locale
    plugins_dir = gdir / "GakuLoader" / "plugins"
    root_dlls = [p for p in gdir.iterdir() if p.is_file() and p.suffix.lower() == ".dll"]
    plugin_dlls = (
        [p for p in plugins_dir.iterdir() if p.is_file() and p.suffix.lower() == ".dll"] if plugins_dir.is_dir() else []
    )
    zh_dlls = [
        p
        for p in root_dlls + plugin_dlls
        if p.name.lower() == "gakulocalify.dll" or any(m in p.stem.lower() for m in KNOWN_NON_JP_CONFLICTS)
    ]

    if eff_locale == "ja":
        if zh_dlls:
            raise DmmAdmissionError(
                "ja_mode_zh_plugin_active",
                "当前为日文模式（HIRO_DMM_LOCALE=ja），但游戏目录存在汉化插件，已阻止操作："
                + "、".join(p.relative_to(gdir).as_posix() for p in zh_dlls),
            )
        return eff_locale

    # zh-CN strict admission
    if not zh_dlls:
        raise DmmAdmissionError(
            "zh_mode_hosted_plugin_missing",
            "中文模式缺少已核定的 GakuLoader/plugins/GakuLocalify.dll",
        )
    if len(zh_dlls) > 1:
        raise DmmAdmissionError(
            "zh_mode_duplicate_localify",
            "中文模式检测到多个汉化/改字 DLL 并存：" + "、".join(p.relative_to(gdir).as_posix() for p in zh_dlls),
        )
    hosted_dll = zh_dlls[0]
    if hosted_dll.parent != plugins_dir or hosted_dll.name.lower() != "gakulocalify.dll":
        raise DmmAdmissionError(
            "zh_mode_legacy_proxy_detected",
            f"检测到非托管路径的汉化代理：{hosted_dll.relative_to(gdir).as_posix()}",
        )
    if not is_pe_x64(hosted_dll) or sha256_file(hosted_dll) not in APPROVED_HOSTED_LOCALIFY_SHA256S:
        raise DmmAdmissionError(
            "zh_mode_hosted_plugin_unapproved",
            "GakuLoader/plugins/GakuLocalify.dll 架构或 SHA256 与已核定候选清单不一致",
        )

    if not (gdir / "version.dll").is_file():
        raise DmmAdmissionError("zh_mode_root_proxy_missing", "缺少已核定的 GakuLoader")
    gat = plugins_dir / "GakuAutoTools.dll"
    if not gat.is_file() or not is_pe_x64(gat) or sha256_file(gat) != GAKU_AUTOTOOLS_ZH_DLL_SHA256:
        raise DmmAdmissionError("zh_mode_gaku_unapproved", "GakuAutoTools 缺失或与核定版本不一致")
    if _mig_state != "hosted_ready":
        raise DmmAdmissionError("zh_mode_conflict", "汉化状态冲突：" + "、".join(mig_reasons))
    for rd in root_dlls:
        if rd.name.lower() == "version.dll" and (
            not is_pe_x64(rd) or sha256_file(rd) not in APPROVED_HOSTED_LOADER_SHA256S
        ):
            raise DmmAdmissionError(
                "zh_mode_root_proxy_conflict",
                "根目录 version.dll 与已核定 GakuLoader v1.2.2 不一致或不是 x64 PE",
            )

    if check_resources:
        cand_roots = [local_root] if local_root is not None else [gdir / "GakuLoader", gdir / "gakumas-local"]
        checked_root = next(
            (r for r in cand_roots if r is not None and (r / "PluginData" / "gakumas.localify").is_dir()),
            None,
        )
        if checked_root is None:
            raise DmmAdmissionError(
                "zh_mode_resources_not_ready",
                "中文模式未找到 PluginData/gakumas.localify 资源目录，仅允许诊断",
            )
        readiness = inspect_resource_readiness(checked_root)
        if not readiness.ready:
            raise DmmAdmissionError(
                "zh_mode_resources_not_ready",
                "中文翻译资源尚未就绪：" + "、".join(readiness.blockers),
                details=readiness.to_dict(),
            )

    req_act = True if require_activation_evidence is None else bool(require_activation_evidence)
    if req_act and eff_activated is None:
        log_path = gakuloader_log_path or (gdir / "GakuLoader" / "Logs" / "gakuloader.log")
        parsed = parse_activated_plugins_from_log(log_path)
        if parsed is None or not {"gakumas.localify", "gaku.autotools"} <= parsed:
            raise DmmAdmissionError(
                "zh_mode_missing_activation_evidence",
                "未在当前会话 gakuloader.log 中确认 GakuLocalify 插件已激活（不能仅凭 INI 配置项放行）",
                details={
                    "log_path": str(log_path),
                    "activated_plugins": sorted(parsed) if parsed is not None else None,
                },
            )

    return eff_locale


DEFAULT_DMM_LAUNCH_URI = "dmmgameplayer://play/GCL/gakumas/cl/win"


def _resolve_dmm_player_exe() -> str | None:
    if os.name != "nt":
        return None
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"dmmgameplayer\shell\open\command") as k:
            cmd, _ = winreg.QueryValueEx(k, "")
        exe = cmd.split("%1")[0].strip().strip('"')
        if exe and os.path.isfile(exe):
            return exe
    except Exception:  # noqa: BLE001
        pass
    default_exe = r"C:\Program Files\DMMGamePlayer\DMMGamePlayer.exe"
    return default_exe if os.path.isfile(default_exe) else None


def _default_dmm_launch_target() -> str:
    explicit = (os.environ.get("HIRO_DMM_LAUNCH_LNK") or os.environ.get("HIRO_DMM_LAUNCH_URI") or "").strip()
    if explicit:
        return explicit
    desktop_lnk = Path(os.path.expanduser("~")) / "Desktop" / "gakumas.lnk"
    if os.name == "nt" and desktop_lnk.is_file():
        return str(desktop_lnk)
    return DEFAULT_DMM_LAUNCH_URI


def launch_official_dmm(uri: str | None = None, *, opener: Callable[[str], None] | None = None) -> str:
    """通过用户快捷方式 / 官方 DMM Game Player URI 协议启动《学园偶像大师》（不直接双开 gakumas.exe）。"""
    import subprocess

    target = (uri or _default_dmm_launch_target()).strip()
    if opener is not None:
        opener(target)
        return target
    if os.name == "nt":
        if target.lower().endswith(".lnk") or os.path.isfile(target):
            os.startfile(target)  # type: ignore[attr-defined]
            return target
        if exe := _resolve_dmm_player_exe():
            subprocess.Popen([exe, target], close_fds=True)  # noqa: S603
            return target
        os.startfile(target)  # type: ignore[attr-defined]
        return target
    raise RuntimeError("官方 DMM URI 启动仅支持 Windows")


class OperationLeaseBusyError(GakuDeviceError):
    """同一 DMM 游戏安装目录正由其他任务/进程持有操作权。"""

    def __init__(self, install_dir: str, owner: str = ""):
        msg = f"DMM 游戏目录 {install_dir} 的操作权正被其他任务占用" + (f"（{owner}）" if owner else "")
        super().__init__(ErrorCode.PLUGIN_NOT_READY, msg, details={"install_dir": install_dir, "owner": owner})


class ManualInterventionRequired(ResumeBlocked):
    """必须由玩家本人完成的系统/认证交互或无法安全自动继续的场景。"""

    def __init__(self, step: str, action_required: str, *, resumable: bool = True):
        super().__init__(f"需要玩家介入（{step}）：{action_required}")
        self.step = step
        self.action_required = action_required
        self.resumable = resumable


class GracefulExitTimeoutError(GakuDeviceError):
    """已发送正常退出请求但绑定进程在限时内未退出，交由玩家处理。"""

    def __init__(self, identity: SessionIdentity, timeout_s: float):
        super().__init__(
            ErrorCode.PLUGIN_NOT_READY,
            f"已绑定游戏进程 PID={identity.pid} 在 {timeout_s:.1f} 秒内未退出，请玩家手动关闭",
            details={"pid": identity.pid, "timeout_s": timeout_s},
        )


class _CliFileLockAdapter:
    """将 hiro.cli.lock.FileLock 适配为 OsLockPort，保持与现有外部 FileLock 测试兼容。"""

    def __init__(self, path: Path) -> None:
        self._lock = FileLock(path)

    def try_acquire(self) -> bool:
        return self._lock.acquire(blocking=False)

    def release(self) -> None:
        self._lock.release()


class DmmOperationLease(FileOperationLease):
    """跨进程 DMM 操作权租约，支持同一任务内按 owner_token 重入。"""

    def __init__(
        self,
        install_dir: str | Path,
        *,
        owner_token: str,
        lock_root: Path | None = None,
    ) -> None:
        super().__init__(
            normalize_install_dir(install_dir),
            owner_token=owner_token,
            lock_root=lock_root,
            lock_factory=_CliFileLockAdapter,
        )

    def covers_dir(self, path: str | Path) -> bool:
        return self.install_dir == normalize_install_dir(path)

    def __enter__(self) -> DmmOperationLease:
        if not self.acquire(blocking=False):
            raise OperationLeaseBusyError(self.install_dir)
        return self

    def __exit__(self, *exc: Any) -> None:
        self.release()


class _CompositeOperationLease:
    """在发现真实游戏安装目录时，同时持有占位租约与真实目录租约并在退出时一并释放。"""

    def __init__(self, primary: DmmOperationLease, secondary: DmmOperationLease) -> None:
        self._leases = [primary, secondary]
        self.install_dir = secondary.install_dir

    @property
    def is_held(self) -> bool:
        return all(lease.is_held for lease in self._leases)

    def covers_dir(self, path: str | Path) -> bool:
        return any(lease.covers_dir(path) for lease in self._leases)

    def release(self) -> None:
        for lease in reversed(self._leases):
            lease.release()


@dataclass
class LaunchStepResult:
    """官方 DMM 启动流程中每一步的观测结果。"""

    stage: str  # ready | launching | confirm_dialog | updating | title_screen | safety_popup | uac | captcha | mfa | unknown
    message: str = ""
    identity: SessionIdentity | None = None
    auto_handled: bool = False


@dataclass
class BoundExitResult:
    """绑定实例正常退出的结果记录。"""

    exited: bool
    pid: int | None
    dmm_player_kept_running: bool = True
    forced_kill_used: bool = False
    registry_cleaned: bool = False
    reason: str = ""


class DmmLifecycleManager:
    """统一管理 DMM 官方入口启动、会话就绪校验与绑定实例正常退出。"""

    def __init__(
        self,
        install_dir: str | Path,
        *,
        lock_root: Path | None = None,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self.install_dir = normalize_install_dir(install_dir)
        self.lock_root = lock_root
        self._clock = clock or time.monotonic
        self._sleep = sleep or time.sleep

    def lease(self, owner_token: str) -> DmmOperationLease:
        return DmmOperationLease(self.install_dir, owner_token=owner_token, lock_root=self.lock_root)

    def ensure_ready(
        self,
        *,
        owner_token: str,
        probe_existing: Callable[[], tuple[SessionIdentity | None, ReadinessReport | None]],
        launch_official: Callable[[], None],
        poll_launch_step: Callable[[], LaunchStepResult],
        handle_routine_step: Callable[[LaunchStepResult], None] | None = None,
        timeout_s: float = 120.0,
        poll_s: float = 0.5,
    ) -> tuple[SessionIdentity, ReadinessReport]:
        """确保目标安装目录的 DMM 会话已绑定且完全就绪。

        - 复用已存在且归属匹配的就绪会话；
        - 端口有响应但无法确认归属时直接抛 SessionMismatchError；
        - 常规启动阶段（确认框、更新加载、标题页、安全弹窗）全程自动处理；
        - 遇到必须本人完成的交互（uac / captcha / mfa）或超时未识别时抛 ManualInterventionRequired。
        """
        with self.lease(owner_token):
            existing_id, existing_report = probe_existing()
            if existing_id is not None:
                if existing_id.install_dir and normalize_install_dir(existing_id.install_dir) != self.install_dir:
                    raise SessionMismatchError(
                        f"现有会话安装目录不匹配：期望 {self.install_dir}，实际 {existing_id.install_dir}"
                    )
                if not existing_id.is_bound():
                    raise SessionMismatchError("端口有响应但无法确认游戏进程归属，拒绝复用")
                if existing_report is not None and existing_report.ready:
                    return existing_id, existing_report
            else:
                launch_official()

            deadline = self._clock() + max(0.0, timeout_s)
            while True:
                step = poll_launch_step()
                if step.stage == "ready":
                    bound_id, report = probe_existing()
                    if bound_id is None or not bound_id.is_bound():
                        raise SessionMismatchError("启动后端口有响应但无法确认游戏进程归属")
                    if bound_id.install_dir and normalize_install_dir(bound_id.install_dir) != self.install_dir:
                        raise SessionMismatchError(
                            f"启动后会话目录不匹配：期望 {self.install_dir}，实际 {bound_id.install_dir}"
                        )
                    if report is not None and report.ready:
                        return bound_id, report
                elif step.stage in ("confirm_dialog", "title_screen", "safety_popup"):
                    if handle_routine_step is not None:
                        handle_routine_step(step)
                elif step.stage in ("launching", "updating"):
                    pass
                elif step.stage == "uac":
                    raise ManualInterventionRequired(
                        "系统 UAC 提权确认",
                        step.message or "请在安全桌面 UAC 弹窗中确认启动 DMM 游戏，完成后任务将自动续跑",
                        resumable=True,
                    )
                elif step.stage in ("captcha", "mfa"):
                    raise ManualInterventionRequired(
                        "DMM 账号认证" if step.stage == "mfa" else "人机验证码",
                        step.message or "请在 DMM Game Player 完成本人认证，完成后任务将自动续跑",
                        resumable=True,
                    )
                else:
                    if self._clock() >= deadline:
                        raise ManualInterventionRequired(
                            f"未知启动状态（{step.stage}）",
                            step.message or "有界检查后仍无法安全继续，请玩家确认启动器/游戏状态",
                            resumable=True,
                        )

                if self._clock() >= deadline:
                    raise ManualInterventionRequired(
                        f"等待会话就绪超时（当前阶段：{step.stage}）",
                        step.message or "游戏在限时内未进入就绪状态，请玩家检查 DMM 启动器与游戏窗口",
                        resumable=True,
                    )
                self._sleep(poll_s)

    def graceful_exit(
        self,
        bound: SessionIdentity,
        *,
        owner_token: str,
        verify_process: Callable[[SessionIdentity], bool],
        send_graceful_close: Callable[[SessionIdentity], None],
        is_process_alive: Callable[[int], bool],
        timeout_s: float = 20.0,
        poll_s: float = 0.25,
    ) -> BoundExitResult:
        """仅针对已绑定的游戏进程执行正常退出，保持 DMM Game Player 运行。

        - 发送前重核进程归属（PID + start_time + install_dir）；
        - 禁用强制终止与注册表清理；
        - 即使插件先离线，仍持续轮询已绑定 PID 直至进程真正退出才报告成功。
        """
        if not bound.is_bound() or bound.pid is None:
            raise SessionMismatchError("缺少已绑定的游戏进程标识，拒绝执行退出")
        if bound.install_dir and normalize_install_dir(bound.install_dir) != self.install_dir:
            raise SessionMismatchError(f"退出目标目录不匹配：期望 {self.install_dir}，绑定 {bound.install_dir}")

        with self.lease(owner_token):
            if not is_process_alive(bound.pid):
                return BoundExitResult(exited=True, pid=bound.pid, reason="already_exited")
            if not verify_process(bound):
                raise SessionMismatchError(f"发送退出前核验失败：PID={bound.pid} 已不再归属原绑定会话，拒绝关闭")

            try:
                send_graceful_close(bound)
            except Exception as exc:  # noqa: BLE001  插件可能在收到关闭后立刻离线，继续等待 PID 退出
                logger.info("发送正常退出后插件已断开（继续等待 PID=%s 退出）：%s", bound.pid, exc)

            deadline = self._clock() + max(0.0, timeout_s)
            while True:
                if not is_process_alive(bound.pid):
                    return BoundExitResult(
                        exited=True,
                        pid=bound.pid,
                        dmm_player_kept_running=True,
                        forced_kill_used=False,
                        registry_cleaned=False,
                        reason="exited_gracefully",
                    )
                if self._clock() >= deadline:
                    raise GracefulExitTimeoutError(bound, timeout_s)
                self._sleep(poll_s)


# ------------------------------------------------------------------ Windows 绑定实例适配层（禁用强杀与注册表清理）
def _windows_process_info(pid: int) -> tuple[bool, str | None, str]:
    """查询 Windows 进程是否存活、启动时间 FILETIME 字符串与所在目录。"""
    if os.name != "nt" or pid <= 0:
        return False, None, ""
    import ctypes
    from ctypes import wintypes

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return False, None, ""
    try:
        code = wintypes.DWORD(0)
        alive = bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == STILL_ACTIVE
        start_str: str | None = None
        ct, et, kt, ut = (wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME())
        if kernel32.GetProcessTimes(handle, ctypes.byref(ct), ctypes.byref(et), ctypes.byref(kt), ctypes.byref(ut)):
            ft = (ct.dwHighDateTime << 32) | ct.dwLowDateTime
            if ft > 0:
                start_str = str(ft)
        install_dir = ""
        buf_len = wintypes.DWORD(32768)
        path_buf = ctypes.create_unicode_buffer(buf_len.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, path_buf, ctypes.byref(buf_len)):
            install_dir = normalize_install_dir(Path(path_buf.value).parent)
        return alive, start_str, install_dir
    finally:
        kernel32.CloseHandle(handle)


def is_windows_process_alive(pid: int) -> bool:
    alive, _start, _dir = _windows_process_info(pid)
    return alive


def verify_windows_process(bound: SessionIdentity) -> bool:
    """核验指定 PID 仍存活且启动时间、安装目录与已绑定会话一致。"""
    if not bound.is_bound() or bound.pid is None:
        return False
    alive, start_str, install_dir = _windows_process_info(bound.pid)
    if not alive:
        return False
    observed = SessionIdentity(pid=bound.pid, start_time=start_str, install_dir=install_dir)
    return bound.matches(observed)


def send_windows_graceful_close(
    bound: SessionIdentity,
    *,
    http_post: Callable[[str, dict[str, Any]], tuple[int, bytes]] | None = None,
    base_url: str | None = None,
    allow_wm_close: bool = True,
) -> None:
    """优先通过插件内进程端点 `/lifecycle/exit`（核对 PID/启动时间/目录）正常退出，否则对已绑定 PID 顶层窗口发 WM_CLOSE；严禁强杀或改注册表。"""
    if not bound.is_bound() or bound.pid is None:
        raise SessionMismatchError("仅支持对已绑定 PID 发送正常关闭")
    payload: dict[str, Any] = {"pid": int(bound.pid)}
    if bound.start_time:
        payload["startTime"] = bound.start_time
    if bound.install_dir:
        payload["installDir"] = bound.install_dir

    if http_post is not None or os.name == "nt":
        try:
            if http_post is not None:
                status, raw = http_post("/lifecycle/exit", payload)
            else:
                from urllib.parse import urlparse

                from hiro.devices.gaku_autotools import (
                    DEFAULT_HOST,
                    DEFAULT_PORT,
                    _LocalHttpTransport,
                )

                host = os.environ.get("HIRO_DMM_GAKU_HOST", DEFAULT_HOST)
                port = int(os.environ.get("HIRO_DMM_GAKU_PORT", str(DEFAULT_PORT)))
                if base_url:
                    parsed = urlparse(base_url)
                    if parsed.hostname:
                        host = parsed.hostname
                    if parsed.port:
                        port = int(parsed.port)
                token = os.environ.get("HIRO_DMM_GAKU_TOKEN")
                client = _LocalHttpTransport(host, port, token=token)
                status, _headers, raw = client.request("POST", "/lifecycle/exit", body=payload, timeout=3.0)
            if status in (200, 202):
                import json

                data = json.loads(raw.decode("utf-8")) if raw else {}
                if data.get("ok", True):
                    return
            if status == 409:
                raise SessionMismatchError("插件 /lifecycle/exit 拒绝退出：会话归属不匹配")
        except SessionMismatchError:
            raise
        except (OSError, ValueError, RuntimeError) as exc:  # v0.1.0 无此端点或连接已断开时退回 WM_CLOSE
            logger.debug("POST /lifecycle/exit 不可用，退回 WM_CLOSE：%s", exc)  # 不算降级

    if os.name != "nt" or not allow_wm_close:
        return
    import ctypes
    from ctypes import wintypes

    WM_CLOSE = 0x0010
    user32 = ctypes.windll.user32
    target_pid = int(bound.pid)
    hwnds: list[int] = []

    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd: int, _lparam: int) -> bool:
        proc_id = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(proc_id))
        if int(proc_id.value) == target_pid and user32.GetWindow(hwnd, 4) == 0:  # GW_OWNER == 0
            hwnds.append(int(hwnd))
        return True

    user32.EnumWindows(EnumWindowsProc(_cb), 0)
    for hwnd in hwnds:
        user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)


def prepare_gaku_task_device(
    device: Any,
    *,
    owner_prefix: str = "task",
    allow_launch: bool | None = None,
    allow_verify: bool = False,
    locale: str | None = None,
    activated_plugins: Sequence[str] | None = None,
    screen_shows_zh: bool = False,
    require_activation_evidence: bool | None = None,
    check_resources: bool = True,
    gakuloader_log_path: Path | None = None,
) -> DmmOperationLease | _CompositeOperationLease | None:
    """统一为任务连接设备：对 GakuAutoTools 设备先校验任务准入、语言模式与跨进程操作权租约，按需走官方 DMM 拉起再 connect。"""
    from hiro.devices import dmm_backend_name, is_gaku_autotools_device
    from hiro.devices.dmm_components import assert_dmm_tasks_allowed
    from hiro.devices.gaku_autotools import GameNotRunningError

    if not is_gaku_autotools_device(device):
        device.connect()
        return None

    dmm_backend_name()
    try:
        locale = resolve_dmm_locale(locale)
    except ValueError as exc:
        raise DmmAdmissionError("invalid_locale", str(exc)) from exc

    install_dir = getattr(device, "install_dir", "") or os.environ.get("HIRO_DMM_GAME_DIR", "") or "dmm-default"
    resolved_game_dir = Path(install_dir) if install_dir and install_dir != "dmm-default" else None
    assert_dmm_tasks_allowed(game_dir=resolved_game_dir, allow_verify=allow_verify, locale=locale)
    verify_dmm_runtime_admission(
        install_dir,
        locale=locale,
        activated_plugins=activated_plugins,
        screen_shows_zh=screen_shows_zh,
        require_activation_evidence=require_activation_evidence,
        check_resources=check_resources,
        gakuloader_log_path=gakuloader_log_path,
    )
    owner_token = f"{owner_prefix}-{os.getpid()}-{os.urandom(16).hex()}"
    lease = DmmOperationLease(install_dir, owner_token=owner_token)
    lease.__enter__()
    auto_launch = (os.environ.get("HIRO_DMM_AUTO_LAUNCH", "0") == "1") if allow_launch is None else bool(allow_launch)
    try:
        try:
            device.connect()
        except GameNotRunningError:
            if not auto_launch or os.environ.get("HIRO_DMM_INSTANCE_REF"):
                raise
            mgr = DmmLifecycleManager(install_dir)
            launched = [False]

            def _launch() -> None:
                launched[0] = True
                launch_official_dmm()

            def _probe() -> tuple[Any, Any]:
                if not launched[0]:
                    return None, None
                resolver = getattr(device, "identity_resolver", None)
                ident = getattr(device, "session_identity", None) or (resolver() if callable(resolver) else None)
                diag = getattr(device, "diagnose_readiness", None)
                rep = diag() if callable(diag) else None
                return ident, rep

            def _poll() -> LaunchStepResult:
                try:
                    device.connect()
                    return LaunchStepResult(stage="ready")
                except GameNotRunningError:
                    return LaunchStepResult(stage="launching")

            mgr.ensure_ready(
                owner_token=owner_token,
                probe_existing=_probe,
                launch_official=_launch,
                poll_launch_step=_poll,
            )
        actual_dir = normalize_install_dir(getattr(device, "install_dir", ""))
        if locale == "zh-CN":
            if not actual_dir or actual_dir != normalize_install_dir(install_dir):
                raise DmmAdmissionError("zh_mode_dir_changed", "会话安装目录不匹配")
            ident = getattr(device, "session_identity", None)
            log = gakuloader_log_path or Path(actual_dir) / "GakuLoader/Logs/gakuloader.log"
            if ident is None:
                raise DmmAdmissionError("zh_mode_stale_activation", "未绑定游戏进程")
            try:
                # G1 exposes the process start as Windows FILETIME, in 100 ns ticks.
                started_ns = (int(ident.start_time) - 116444736000000000) * 100
                activated = parse_activated_plugins_from_log(log) or set()
                if (
                    not ident.is_bound()
                    or started_ns <= 0
                    or log.stat().st_mtime_ns < started_ns
                    or not {"gakumas.localify", "gaku.autotools"} <= activated
                ):
                    raise ValueError
            except (OSError, ValueError, TypeError, AttributeError) as exc:
                raise DmmAdmissionError("zh_mode_stale_activation", "缺少当前进程的双插件激活记录") from exc
        if actual_dir:
            assert_dmm_tasks_allowed(game_dir=Path(actual_dir), allow_verify=allow_verify, locale=locale)
            verify_dmm_runtime_admission(
                actual_dir,
                locale=locale,
                activated_plugins=activated_plugins,
                screen_shows_zh=screen_shows_zh,
                require_activation_evidence=require_activation_evidence,
                check_resources=check_resources,
                gakuloader_log_path=gakuloader_log_path,
            )
        if not actual_dir or (resolved_game_dir and not lease.covers_dir(actual_dir)):
            raise SessionMismatchError("实际游戏目录与任务不符")
        if not lease.covers_dir(actual_dir):
            real_lease = DmmOperationLease(actual_dir, owner_token=owner_token)
            real_lease.__enter__()
            lease = _CompositeOperationLease(lease, real_lease)
        report = device.diagnose_readiness()
        ident = device.session_identity
        if not ident or not ident.is_bound() or not ident.start_time or not lease.covers_dir(ident.install_dir):
            raise SessionMismatchError("游戏实例未绑定或操作权不覆盖实际目录")
        expected = os.environ.get("HIRO_DMM_INSTANCE_REF")
        if expected and session_ref(ident) != expected:
            raise SessionMismatchError("排队时绑定的 DMM 实例已经更换")
        if not report.ready:
            raise DmmAdmissionError("not_ready", "请核对插件版本和能力、运行状态、虚拟输入、菜单和首帧坐标")
        if not allow_verify and hasattr(device, "attach_lease"):
            device.attach_lease(lease)
        if not allow_verify and hasattr(device, "apply_window_preferences"):
            device.apply_window_preferences()
        return lease
    except Exception:
        lease.release()
        raise
