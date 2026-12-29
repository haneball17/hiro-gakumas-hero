"""MuMu 截图走模拟器自带的 external_renderer_ipc.dll（N346，12-15 用户定：缺省关，拿不到帧退回 adb）。

adb exec-out screencap 一帧约 166 ms；MuMu 自带的截图接口（nemu_capture_display）约 5 ms（12-15 Windows MuMu 6.8.8 实测，
记录在私有库 .temp/collect-all-25min-20261213/n346-nemu-api-notes.md）。这里自己用 ctypes 调这个 dll 的 C 接口，不含第三方代码。
只换截图；点击、滑动照旧走 adb。

    HIRO_MUMU_IPC   1 / on = 开（缺省关）；只在 Windows + HIRO_DEVICE=mumu 时生效
    HIRO_MUMU_ROOT  MuMu 安装根目录（放 nx_main、nx_device 的那层）；不设就从 hiro.devices.mumu 找到的目录往上推

接口（MuMu 安装目录下 nx_device\\<安卓版本>\\shell\\sdk、shell\\sdk 或 nx_main\\sdk 里的 external_renderer_ipc.dll）：
- int nemu_connect(const wchar_t* root, int index)：返回句柄，0 = 失败
- void nemu_disconnect(int handle)
- int nemu_get_display_id(int handle, const char* package, int app_index)：游戏所在的显示，< 0 = 失败
  （12-15 实测 MuMu 后台运行时游戏在单独的显示 2 上，显示 0 是模拟器桌面。用它给的号；取不到时不拿 0 顶上——
  0 不一定是游戏。adb 截一张之后的第一张帧还要和 adb 的比内容，对不上退回 adb）
- int nemu_capture_display(int handle, unsigned display, int size, int* w, int* h, unsigned char* pixels)：
  size=0 先问宽高，再给 w*h*4 的缓冲区取帧，返回 0 = 成功；像素是 RGBA、上下颠倒
任何一步失败（连不上、取不到显示、截图出错、宽高和 adb 截的不一样）这一张就退回 adb、下次重连；连续 MAX_FAILS 次失败
先停 COOLDOWN_S 秒；拿得到帧时也每 RECHECK_S 秒让 adb 截一张核对。实例号和 adb 地址对不上时不开（截一个实例、点另一个最危险）。
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import sys
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import PureWindowsPath

import numpy as np

logger = logging.getLogger(__name__)

SWITCH = "HIRO_MUMU_IPC"
DLL = "external_renderer_ipc.dll"
DLL_DIRS = (r"nx_device\15.0\shell\sdk", r"nx_device\12.0\shell\sdk", r"shell\sdk", r"nx_main\sdk")  # 新到旧
MAX_FAILS = 3
COOLDOWN_S = 60  # 连续出错后这么久只用 adb，过后再试
RECHECK_S = 10  # 一直拿得到帧时，每这么久让 adb 截一张核对宽高、重新取显示
MAX_MAD = 20.0  # adb 截一张之后的第一张 IPC 帧和它比：缩小后平均绝对差超过这个就当不是同一个画面（d23553b 复核 1）
SMALL = (36, 64)  # 比内容时缩到的宽 × 高


def small(img: np.ndarray) -> np.ndarray:
    import cv2

    return cv2.resize(img, SMALL, interpolation=cv2.INTER_AREA).astype(np.int16)


def looks_same(a: np.ndarray, b: np.ndarray, *, max_mad: float = MAX_MAD) -> bool:
    """两张图是不是同一个画面：缩小后比平均绝对差。动画（12-15 实测 TAP TO START 和水波那块约 10% 的面积）不算不同；
    桌面、别的显示、黑屏这类整张不一样的算不同。b 可以是已经缩小过的。"""
    sa = small(a)
    sb = b if b.shape[:2] == (SMALL[1], SMALL[0]) else small(b)
    return float(np.abs(sa - sb).mean()) <= max_mad


def enabled(env: Mapping[str, str] | None = None, *, platform: str | None = None) -> bool:
    env = env if env is not None else os.environ
    on = (env.get(SWITCH) or "").strip().lower() in ("1", "on", "true", "yes")
    return on and (platform or sys.platform) == "win32"


def roots(install_dirs: Iterable[str]) -> list[str]:
    """hiro.devices.mumu.install_dirs（放 adb.exe 的 …\\nx_main、…\\shell）→ MuMu 安装根目录。"""
    out: list[str] = []
    for d in install_dirs:
        p = PureWindowsPath(d)
        r = str(p.parent) if p.name.lower() in ("nx_main", "shell") else str(p)
        if r.lower() not in {x.lower() for x in out}:
            out.append(r)
    return out


def find_dll(candidates: Iterable[str], *, exists: Callable[[str], bool] = os.path.exists) -> tuple[str, str] | None:
    """(根目录, dll 路径)：按根目录顺序、每个根目录按新到旧的目录找；都没有返回 None。"""
    for root in candidates:
        for sub in DLL_DIRS:
            path = str(PureWindowsPath(root) / sub / DLL)
            if exists(path):
                return root, path
    return None


class CtypesLib:
    """external_renderer_ipc.dll 的 ctypes 绑定（只在 Windows 上能用）。"""

    def __init__(self, dll: str):
        import ctypes

        self._ct = ctypes
        add = getattr(os, "add_dll_directory", None)  # 只有 Windows 有
        if add is not None:
            add(str(PureWindowsPath(dll).parent))
        lib = ctypes.CDLL(dll)
        lib.nemu_connect.argtypes = [ctypes.c_wchar_p, ctypes.c_int]
        lib.nemu_connect.restype = ctypes.c_int
        lib.nemu_disconnect.argtypes = [ctypes.c_int]
        lib.nemu_disconnect.restype = None
        lib.nemu_get_display_id.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
        lib.nemu_get_display_id.restype = ctypes.c_int
        lib.nemu_capture_display.argtypes = [ctypes.c_int, ctypes.c_uint, ctypes.c_int, ctypes.POINTER(ctypes.c_int),
                                             ctypes.POINTER(ctypes.c_int), ctypes.c_void_p]  # fmt: skip
        lib.nemu_capture_display.restype = ctypes.c_int
        self._lib = lib

    def connect(self, root: str, index: int) -> int:
        return int(self._lib.nemu_connect(root, index))

    def disconnect(self, h: int) -> None:
        self._lib.nemu_disconnect(h)

    def display_id(self, h: int, package: str) -> int:
        return int(self._lib.nemu_get_display_id(h, package.encode(), 0))

    def capture(self, h: int, display: int) -> tuple[int, int, bytes] | None:
        ct = self._ct
        w, hh = ct.c_int(0), ct.c_int(0)
        if self._lib.nemu_capture_display(h, display, 0, ct.byref(w), ct.byref(hh), None) != 0:
            return None
        if w.value <= 0 or hh.value <= 0:
            return None
        buf = (ct.c_ubyte * (w.value * hh.value * 4))()
        if self._lib.nemu_capture_display(h, display, len(buf), ct.byref(w), ct.byref(hh), buf) != 0:
            return None
        return w.value, hh.value, bytes(buf)


class NemuCapture:
    """一个 MuMu 实例的截图：frame(expect) 给 BGR 图，拿不到（或宽高不是 expect）给 None，调用方退回 adb。
    出错时断开、下次重连并重新按包名取显示；连续 MAX_FAILS 次出错先停 COOLDOWN_S 秒（这段时间全走 adb）再试；
    一直拿得到帧时也每 RECHECK_S 秒让 adb 截一张（核宽高 / 横竖屏），并重新取显示（游戏重启后可能换了显示）。"""

    def __init__(self, lib, *, root: str, index: int, package: str, clock: Callable[[], float] = time.monotonic):
        self.lib, self.root, self.index, self.package = lib, root, index, package
        self.clock = clock
        self.handle = 0
        self.display: int | None = None
        self.fails = 0
        self.retry_at = 0.0
        self.checked_at: float | None = None
        # 截图可能被不同线程调（主循环、实时画面保存在同一线程，但接管 / 工具可能另开）：句柄和显示号的读写加锁（d23553b 复核 3）
        self._lock = threading.RLock()

    @property
    def disabled(self) -> bool:
        return self.clock() < self.retry_at

    def _fail(self, why: str) -> None:
        self.fails += 1
        self.display = None
        self.close()  # 下次重新连（MuMu 重启后旧句柄不能用）
        if self.fails >= MAX_FAILS:
            self.fails = 0
            self.retry_at = self.clock() + COOLDOWN_S
            # 进冷却记一次降级（最多 60 秒一次）：一直截不出时任务卡上看得到
            _degraded(f"连续 {MAX_FAILS} 次拿不到帧（{why}），{COOLDOWN_S} 秒内只用 adb")
        else:
            logger.info("MuMu 截图接口这张没拿到（%s）：退回 adb", why)  # 不算降级：单张，每张都可能走

    def accept(self) -> None:
        """调用方确认这张能用（没要求比内容，或内容和 adb 截的对得上）：连续失败计数清零。"""
        with self._lock:
            self.fails = 0

    def reject(self, why: str) -> None:
        """调用方核对后不要这张（内容和 adb 截的对不上）：算一次失败。"""
        with self._lock:
            self._fail(why)

    def frame(self, expect: tuple[int, ...] | None) -> np.ndarray | None:
        with self._lock:
            return self._frame(expect)

    def _frame(self, expect: tuple[int, ...] | None) -> np.ndarray | None:
        if expect is None or self.disabled:
            return None
        now = self.clock()
        if self.checked_at is not None and now - self.checked_at >= RECHECK_S:
            self.checked_at = None
            self.display = None
            return None  # 定期让 adb 截一张（不算失败）
        try:
            if not self.handle:
                self.handle = self.lib.connect(self.root, self.index)
                if not self.handle:
                    self._fail("连不上")
                    return None
            if self.display is None:
                d = self.lib.display_id(self.handle, self.package)
                if d < 0:
                    self._fail(f"找不到游戏所在的显示（{d}）")
                    return None
                self.display = d
            got = self.lib.capture(self.handle, self.display)
        except OSError as e:
            self._fail(str(e))
            return None
        if got is None:
            self._fail("截图出错")
            return None
        w, h, pixels = got
        if len(pixels) != w * h * 4 or (h, w) != tuple(expect[:2]):
            self._fail(f"宽高 {w}×{h} 和 adb 的 {expect[1]}×{expect[0]} 不一样")
            return None
        # fails 不在这里清零：内容还没核（宽高一样但不是游戏时调用方会 reject），等调用方 accept 再清（#609 CodeRabbit）
        if self.checked_at is None:
            self.checked_at = now
        rgba = np.frombuffer(pixels, np.uint8).reshape(h, w, 4)[::-1]
        return np.ascontiguousarray(rgba[..., 2::-1])

    def close(self) -> None:
        with self._lock:
            if self.handle:
                with contextlib.suppress(OSError):
                    self.lib.disconnect(self.handle)
                self.handle = 0


def instance_for(serial: str | None, env: Mapping[str, str]) -> int | None:
    """截图要连的 MuMu 实例号：必须和点击走的 adb 是同一个实例（N346 审查）。adb 地址是 MuMu 的
    127.0.0.1:(16384 + 32·N) 就用 N，和 HIRO_EMULATOR_INSTANCE 对不上返回 None（不开）；地址认不出实例时，
    自己指定了 HIRO_ADB 也返回 None，否则用 HIRO_EMULATOR_INSTANCE。"""
    from hiro.devices import mumu

    explicit = (env.get("HIRO_EMULATOR_INSTANCE") or "").strip()
    m = re.fullmatch(r"(?:127\.0\.0\.1|localhost):(\d+)", (serial or "").strip())
    port_idx = None
    if m and (port := int(m.group(1))) >= mumu.BASE_PORT and (port - mumu.BASE_PORT) % mumu.PORT_STEP == 0:
        port_idx = (port - mumu.BASE_PORT) // mumu.PORT_STEP
    if port_idx is not None:
        return None if explicit and explicit != str(port_idx) else port_idx
    if env.get("HIRO_ADB"):
        return None
    return mumu.instance(env)


def _degraded(why: str) -> None:
    """开了 HIRO_MUMU_IPC 却用不上：记进任务结果（outcome.degraded 会打日志，同一件事只显眼提示第一次）。"""
    from hiro import outcome

    outcome.degraded("MuMu 截图接口", why, fallback="adb 截图", where="hiro.devices.mumu_ipc")


def capture_for(serial: str | None, package: str, env: Mapping[str, str] | None = None) -> NemuCapture | None:
    """开关开着、在 Windows 上、实例对得上、找得到 dll 时给一个 NemuCapture；否则 None（照旧只用 adb）。"""
    env = env if env is not None else os.environ
    if not enabled(env):
        return None
    index = instance_for(serial, env)
    if index is None:
        _degraded(f"adb 地址 {serial} 和 HIRO_EMULATOR_INSTANCE 对不上实例")
        return None
    from hiro.devices import mumu

    cands = [env["HIRO_MUMU_ROOT"]] if env.get("HIRO_MUMU_ROOT") else roots(mumu.install_dirs(env))
    found = find_dll(cands)
    if found is None:
        _degraded(f"在 {'、'.join(cands)} 下没找到 {DLL}")
        return None
    root, dll = found
    try:
        lib = CtypesLib(dll)
    except OSError as e:
        _degraded(f"{dll} 加载不了（{e}）")
        return None
    logger.info("MuMu 截图走 %s（实例 %d），拿不到帧时退回 adb", dll, index)  # 不算降级：是开起来了
    return NemuCapture(lib, root=root, index=index, package=package)
