"""设备统一接口（去 KAA，设计稿第 4 节）：不依赖 kotonebot / KAA 的三个设备实现。

    from hiro.devices import open_device
    dev = open_device()          # 按 HIRO_DEVICE 选：maatools（Mac）、dmm（自己调 Win32）、adb / mumu / leidian（adb）
    dev.connect()
    img = dev.screenshot()       # 720x1280 BGR（横屏 1280x720）
    dev.tap(360, 640)

主循环（hiro.runtime.play）开局时用它建设备；旧的 kotonebot 设备 hiro.device 2026-11-24 删了。
接口说明见 hiro.devices.base。
"""

from __future__ import annotations

import os
import sys

from .base import LANDSCAPE, PORTRAIT, Device, DeviceError, DeviceGone, DeviceUnavailable, LogicalScreen  # noqa: F401

NAMES = {
    "maatools": "maatools",
    "dmm": "dmm",
    "dmm-win32": "dmm-win32",
    "dmm-gaku": "gaku-autotools",
    "adb": "adb",
    "scrcpy": "scrcpy",
    "mumu": "adb",
    "leidian": "adb",
}


def enhanced_distribution() -> bool:
    from pathlib import Path

    return bool(os.getenv("HIRO_OFFLINE_REVISION")) or (Path(sys.prefix) / "hiro-offline").is_file()


def dmm_backend_name(env=None) -> str:
    """返回当前生效的 DMM 后端标识：'gaku-autotools'（正式默认）或 'dmm-win32'（紧急回退）。
    设置 HIRO_DMM_BACKEND=win32|dmm-win32|legacy 可切回旧版 dmm-win32。"""
    env = env if env is not None else os.environ
    raw = (env.get("HIRO_DMM_BACKEND") or "").strip().lower()
    if raw in ("win32", "dmm-win32", "dmm_win32", "legacy"):
        return "dmm-win32"
    return "gaku-autotools"


def is_gaku_autotools_device(device) -> bool:
    """判断设备（含 GuardedDevice 包装）是否为 GakuAutoToolsDevice。"""
    if device is None:
        return False
    return getattr(device, "name", "") == "dmm-gakuautotools"


def device_name(name: str | None = None, env=None) -> str | None:
    """要用的设备名：name，没有就 HIRO_DEVICE，都没有（或 auto）时按系统定——macOS 是 maatools（PlayCover），
    Windows 是 dmm（DMM 版）；别的系统认不出返回 None。
    G3（11-26 Windows 小白验收）：原来 auto 只认 macOS，桌面版在 Windows 上不设 HIRO_DEVICE 时试连显示「已连上」（doctor 把 auto 当 dmm），
    扫描、开局却抛「这台机器不是 macOS」，小白绕不过去。各处判断「是不是 DMM」都用这里。"""
    if env is None and (name is None or name.strip().lower() == "auto"):
        from .selection import apply_selected

        apply_selected()
    env = env if env is not None else os.environ
    key = (name or env.get("HIRO_DEVICE") or "auto").strip().lower()
    if key == "auto":
        return {"darwin": "maatools", "win32": "dmm"}.get(sys.platform)
    return key


def open_device(name: str | None = None) -> Device:
    """按名字（缺省 HIRO_DEVICE；auto 见 device_name）建设备，不连接。"""
    key = device_name(name)
    if key is None:
        raise ValueError("这个系统认不出用哪种游戏设备：请设 HIRO_DEVICE（maatools、dmm、adb、scrcpy、mumu、leidian）")
    impl = NAMES.get(key)
    if impl is None:
        raise ValueError(
            f"HIRO_DEVICE={key!r} 新设备层不支持；可选：{', '.join(NAMES)}（原版 PlayCover 的 quartz 已不支持）"
        )
    if impl == "maatools":
        from .maatools import MaaToolsDevice

        return MaaToolsDevice()
    if impl == "gaku-autotools" or (impl == "dmm" and dmm_backend_name() == "gaku-autotools"):
        from hiro_local.bridge.device_bridge import create_gaku_device

        return create_gaku_device()
    if impl in ("dmm-win32", "dmm"):
        from hiro_local.store.component_store import has_active_pending_input
        from hiro_local.store.pending_store import default_pending_dir

        from .dmm_components import PendingVerificationBlockedError, assert_dmm_tasks_allowed
        from .gaku_autotools import InputFrozenError

        pending_dir = default_pending_dir()
        game_dir = os.environ.get("HIRO_DMM_GAME_DIR")
        try:
            blocked = has_active_pending_input(pending_dir, game_dir)[0] if game_dir else False
            if not blocked and pending_dir.exists():
                blocked = any(p.is_file() for p in pending_dir.glob("pending-*.json"))
        except OSError as exc:
            raise InputFrozenError(f"无法检查 DMM 输入冻结目录，拒绝切换到 dmm-win32：{exc}") from exc
        if blocked:
            raise InputFrozenError("检测到活跃或损坏的 DMM 输入冻结记录，严禁切换到 dmm-win32 后端绕过冻结")
        from pathlib import Path

        try:
            raw_home = (os.environ.get("HIRO_HOME") or "").strip()
            assert_dmm_tasks_allowed(Path(raw_home) if raw_home else None)
        except PendingVerificationBlockedError as exc:
            raise InputFrozenError(f"DMM 组件处于未收口/待恢复状态，拒绝切换到 dmm-win32：{exc}") from exc

        from .dmm_win32 import DmmWin32Device

        return DmmWin32Device()
    if impl == "scrcpy":
        from .scrcpy import ScrcpyDevice

        return ScrcpyDevice()
    from .adb import AdbDevice

    if key == "mumu":
        # N287（12-08 MuMu 实机）：自己找 MuMu 自带的 adb、按 HIRO_EMULATOR_INSTANCE 要端口（原来缺省 5555、只找 PATH 里的 adb）
        from . import mumu
        from .adb import PACKAGE
        from .mumu_ipc import capture_for

        # N346：HIRO_MUMU_IPC=1 时截图走 MuMu 自带的 external_renderer_ipc（缺省关；拿不到帧退回 adb）
        serial = mumu.serial()
        return AdbDevice(serial, adb=mumu.adb_path(), capture=capture_for(serial, PACKAGE))
    return AdbDevice()


def prepare_task_device(device: Device, *, owner_prefix: str = "task"):
    """统一的任务设备准备入口：GakuAutoTools 走组件准入与跨进程租约，其余设备直接 connect。"""
    if is_gaku_autotools_device(device):
        from .dmm_lifecycle import prepare_gaku_task_device

        return prepare_gaku_task_device(device, owner_prefix=owner_prefix)
    device.connect()
    return None
