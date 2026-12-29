# 部分逻辑基于 KAA（kotones-auto-assistant / kotonebot，GPL-3.0）的 Windows 后台截图与点击（PrintWindow、SendMessageImpl）
"""Win32 开发诊断仅截图，不恢复或移动窗口，不接收输入。"""

from __future__ import annotations

import logging
import os
import sys
import threading
import time
from collections.abc import Callable
from typing import Any

import numpy as np

from .base import DeviceGone, DeviceUnavailable, LogicalScreen, settled_frame

WINDOW_TITLE = "gakumas"
WINDOW_CLASS = "UnityWndClass"
CAPTURES = ("printwindow", "gdi", "wgc")
# 游戏窗口「応答なし」（IsHungAppWindow：窗口线程 5 秒没处理消息）时等它恢复的时限和查询间隔。PrintWindow（WM_PRINT）、
# SetWindowPos 都要等游戏窗口线程处理，窗口无响应时会一直卡着、没有超时（12-03 Windows 扫回忆无声卡死 24 分钟，
# 把游戏切到前台后才恢复）。所以截图 / 点击前先查，等不到就报清楚的错停下（N181）
HUNG_WAIT_S = 60.0
HUNG_POLL_S = 2.0
# 一次截图最多等这么久（N190）：游戏窗口在 PrintWindow 进行中变「応答なし」时，调用前的 IsHungAppWindow 检查兜不住，
# 截图会一直卡在游戏窗口线程上（12-03 Windows 第 20 张写回忆时）。截图放守护线程里，超时就按无响应处理
CAPTURE_TIMEOUT_S = 10.0
logger = logging.getLogger(__name__)


class Win32:
    """用到的几个 Win32 调用（ctypes）。只在 Windows 上能用；测试换成假的。"""

    _ct: Any
    _wt: Any
    user32: Any
    gdi32: Any
    _wgc: Any = None  # HIRO_DMM_CAPTURE=wgc 时第一次截图才建（hiro.devices.wgc_capture.WgcCapturer）

    def __init__(self) -> None:
        if not sys.platform.startswith("win"):  # 不写 != "win32"：类型检查按 Linux 分析时会把后面整段当成走不到
            raise DeviceUnavailable("DMM 版只能在 Windows 上用")
        import ctypes
        from ctypes import wintypes

        self._ct, self._wt = ctypes, wintypes
        dll = getattr(ctypes, "WinDLL")  # noqa: B009  按名字取：类型检查按 Linux 分析，静态访问会报不存在
        self.user32 = dll("user32", use_last_error=True)
        self.gdi32 = dll("gdi32", use_last_error=True)
        try:  # noqa: SIM105
            self.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2：拿物理像素
        except Exception:  # noqa: BLE001  老系统没有这个函数
            pass

    def _err(self, what: str) -> OSError:
        code = self._ct.get_last_error()
        e = OSError(code, f"{what} 失败（错误码 {code}）")
        e.winerror = code  # type: ignore[attr-defined]  hiro.devices.desktop.access_denied 按它认「拒绝访问」
        return e

    def find(self, title: str) -> int | None:
        return int(self.user32.FindWindowW(WINDOW_CLASS, title) or 0) or None

    def is_window(self, hwnd: int | None) -> bool:
        return bool(hwnd) and bool(self.user32.IsWindow(hwnd))

    def is_minimized(self, hwnd: int) -> bool:
        return bool(self.user32.IsIconic(hwnd))

    def is_hung(self, hwnd: int) -> bool:
        """窗口无响应（任务管理器里的「応答なし / 未响应」）。只看窗口线程多久没处理消息，不给它发消息，所以自己不会卡住，
        游戏以管理员运行（UIPI 挡消息）时也照样能查。"""
        return bool(self.user32.IsHungAppWindow(hwnd))

    def client_size(self, hwnd: int) -> tuple[int, int]:
        r = self._wt.RECT()
        if not self.user32.GetClientRect(hwnd, self._ct.byref(r)):
            raise self._err("GetClientRect")
        return r.right - r.left, r.bottom - r.top

    def client_origin(self, hwnd: int) -> tuple[int, int]:
        p = self._wt.POINT(0, 0)
        if not self.user32.ClientToScreen(hwnd, self._ct.byref(p)):
            raise self._err("ClientToScreen")
        return p.x, p.y

    def frame_bounds(self, hwnd: int) -> tuple[int, int, int, int]:
        """窗口可见边框（DWMWA_EXTENDED_FRAME_BOUNDS，不含看不见的缩放边）：WGC 出的整窗画面就是这块。"""
        r = self._wt.RECT()
        dwm = getattr(self._ct, "WinDLL")("dwmapi")  # noqa: B009  同 __init__：按名字取
        if dwm.DwmGetWindowAttribute(
            self._wt.HWND(hwnd), 9, self._ct.byref(r), self._ct.sizeof(r)
        ) != 0 and not self.user32.GetWindowRect(hwnd, self._ct.byref(r)):
            raise self._err("GetWindowRect")
        return r.left, r.top, r.right, r.bottom

    def capture(self, hwnd: int, method: str) -> np.ndarray:
        """客户区截图（BGR）。printwindow / gdi / wgc。"""
        if method == "wgc":
            if self._wgc is None:
                from .wgc_capture import WgcCapturer

                self._wgc = WgcCapturer(self)
            return self._wgc.grab(hwnd)
        import cv2

        ct, u, g = self._ct, self.user32, self.gdi32
        w, h = self.client_size(hwnd)
        if w <= 0 or h <= 0:
            raise OSError(f"客户区尺寸不对：{w}x{h}")
        hdc = u.GetDC(hwnd)
        if not hdc:
            raise self._err("GetDC")
        mem = bmp = old = None
        try:
            mem = g.CreateCompatibleDC(hdc)
            bmp = g.CreateCompatibleBitmap(hdc, w, h)
            if not mem or not bmp:
                raise self._err("CreateCompatibleDC / Bitmap")
            old = g.SelectObject(mem, bmp)
            if method == "printwindow":
                ok = u.PrintWindow(hwnd, mem, 0x1 | 0x2)  # PW_CLIENTONLY | PW_RENDERFULLCONTENT
            else:
                ok = g.BitBlt(mem, 0, 0, w, h, hdc, 0, 0, 0x00CC0020)  # SRCCOPY
            if not ok:
                raise self._err("PrintWindow" if method == "printwindow" else "BitBlt")

            class BITMAPINFOHEADER(ct.Structure):
                _fields_ = (("biSize", ct.c_uint32), ("biWidth", ct.c_int32), ("biHeight", ct.c_int32),
                            ("biPlanes", ct.c_uint16), ("biBitCount", ct.c_uint16), ("biCompression", ct.c_uint32),
                            ("biSizeImage", ct.c_uint32), ("biXPelsPerMeter", ct.c_int32), ("biYPelsPerMeter", ct.c_int32),
                            ("biClrUsed", ct.c_uint32), ("biClrImportant", ct.c_uint32))  # fmt: skip

            bi = BITMAPINFOHEADER(ct.sizeof(BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)  # 自上而下、BI_RGB
            buf = (ct.c_ubyte * (w * h * 4))()
            g.SelectObject(mem, old)  # GetDIBits 要求位图此时没有选进任何 DC
            old = None
            if not g.GetDIBits(mem, bmp, 0, h, buf, ct.byref(bi), 0):  # DIB_RGB_COLORS
                raise self._err("GetDIBits")
            img = np.frombuffer(buf, np.uint8).reshape(h, w, 4)
            return cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)
        finally:
            if mem and old:
                g.SelectObject(mem, old)
            if bmp:
                g.DeleteObject(bmp)
            if mem:
                g.DeleteDC(mem)
            u.ReleaseDC(hwnd, hdc)


class DmmWin32Device:
    """隔离的只读截图工具。"""

    name = "dmm-win32"

    def __init__(self, *, capture: str | None = None, title: str = WINDOW_TITLE, api=None,
                 sleep: Callable[[float], None] = time.sleep) -> None:  # fmt: skip
        from . import enhanced_distribution

        if enhanced_distribution():
            raise ValueError("离线增强版禁止 Win32 输入后端")
        self.capture = (capture or os.environ.get("HIRO_DMM_CAPTURE") or "printwindow").strip().lower()
        if self.capture not in CAPTURES:
            if capture:  # 代码里直接传错：照旧报错
                raise ValueError(f"HIRO_DMM_CAPTURE={self.capture!r} 不认识；可选：{' / '.join(CAPTURES)}")
            # N206（12-03 Windows）：应用内更新换掉了代码（新代码不认识这个值），环境变量还留着，原来每个任务一启动就失败。
            # 环境变量里不认识的值只记警告，按缺省 printwindow 照常截图
            logger.warning(
                "HIRO_DMM_CAPTURE=%r 不认识（可选：%s），这次按 printwindow 截图", self.capture, " / ".join(CAPTURES)
            )
            self.capture = "printwindow"
        if self.capture == "wgc":
            from .wgc_capture import available

            if not available():  # 开关开了但没装上 windows-capture：退回 PrintWindow，不停机（N191）
                logger.warning(
                    "HIRO_DMM_CAPTURE=wgc 但没装 windows-capture（setup 时设 HIRO_DMM_CAPTURE=wgc 才装）：这次用 PrintWindow 截图"
                )
                self.capture = "printwindow"
        self.title = title
        self._api_override = api  # 测试注入假的 Win32
        self._api = None
        self._hwnd: int | None = None
        self._sleep = sleep
        self.screen = LogicalScreen()
        self._stuck: threading.Thread | None = None  # 卡在游戏窗口线程上、还没返回的截图线程（N190）

    @property
    def orientation(self) -> str:
        return self.screen.orientation

    def api(self):
        if self._api is None:
            self._api = self._api_override or Win32()
        return self._api

    # -- 连接
    def _window(self) -> int:
        """游戏窗口句柄：上次的还在就用，否则重新找（游戏重开后句柄会变）。找不到抛 DeviceGone。"""
        a = self.api()
        if self._hwnd is not None and a.is_window(self._hwnd):
            return self._hwnd
        self._hwnd = a.find(self.title)
        if self._hwnd is None:
            raise DeviceGone(
                f"找不到游戏窗口（标题 {self.title!r}、类 {WINDOW_CLASS}）：先从 DMM Game Player 启动学マス"
            )
        return self._hwnd

    def connect(self) -> None:
        try:
            image = self._grab()
        except DeviceGone as e:  # 连接时找不到窗口算「连不上」
            raise DeviceUnavailable(str(e)) from e
        if not image.any():
            other = "gdi" if self.capture == "printwindow" else "printwindow"
            raise DeviceUnavailable(
                f"截图方式 {self.capture} 截出来全黑：游戏窗口最小化了？或者换 HIRO_DMM_CAPTURE={other} 试试"
            )
        first = [image]
        settled_frame(lambda: first.pop() if first else self._grab(), self.screen)  # 连上那一刻正在横竖屏切换也等一下

    def close(self) -> None:
        self._hwnd = None

    def alive(self) -> bool:
        try:
            self._window()
            return True
        except Exception:  # noqa: BLE001
            return False

    def _wait_responsive(self, hwnd: int) -> None:
        """游戏窗口无响应时先等它恢复（最多 HUNG_WAIT_S 秒），等不到抛 DeviceUnavailable。接口没有 is_hung（测试替身）就不查。
        放在截图 / 输入的重试循环外面调：无响应不是重找窗口能好的，不再白等第二轮。"""
        hung = getattr(self.api(), "is_hung", None)
        if hung is None or not hung(hwnd):
            return
        logger.warning(
            "游戏窗口无响应（Windows 判「応答なし」），先不截图 / 不点，等它恢复（最多 %.0f 秒）", HUNG_WAIT_S
        )
        for _ in range(max(1, round(HUNG_WAIT_S / HUNG_POLL_S))):
            self._sleep(HUNG_POLL_S)
            if not hung(hwnd):
                logger.info("游戏窗口恢复响应，继续")
                return
        raise DeviceUnavailable(
            f"游戏窗口 {HUNG_WAIT_S:.0f} 秒无响应（Windows 判「応答なし」）：截图和点击都会卡住。"
            "点一下任务栏里的游戏把它切到前台，通常就能恢复"
        )

    def _grab(self) -> np.ndarray:
        """截一张客户区；失败时重新找窗口再截一次。窗口没了抛 DeviceGone，还在但截不了抛 DeviceUnavailable。"""
        err: Exception | None = None
        for _ in (0, 1):
            hwnd = self._window()
            minimized = getattr(self.api(), "is_minimized", None)
            if minimized is not None and minimized(hwnd):
                raise DeviceUnavailable("游戏窗口最小化了（只看画面时不去还原它）")
            self._wait_responsive(hwnd)
            try:
                image = self._capture(hwnd)
            except DeviceUnavailable:
                raise
            except Exception as e:  # noqa: BLE001  GDI 资源、窗口正在关……都重试一次
                err, self._hwnd = e, None
                continue
            if image is None or not getattr(image, "size", 0):
                err, self._hwnd = DeviceUnavailable("截图是空的"), None
                continue
            return np.ascontiguousarray(image)
        self._window()  # 窗口没了：抛 DeviceGone
        raise DeviceUnavailable(f"截图失败（{self.capture}）：{err}")

    def _wait_stuck(self) -> None:
        """上一次截图还卡在游戏窗口线程上：等它返回（最多 HUNG_WAIT_S 秒），等不到抛 DeviceUnavailable。不开新的截图线程叠上去。"""
        t = self._stuck
        if t is None:
            return
        deadline = time.monotonic() + HUNG_WAIT_S
        while t.is_alive() and time.monotonic() < deadline:
            t.join(HUNG_POLL_S)
        if t.is_alive():
            raise DeviceUnavailable(
                f"游戏窗口 {HUNG_WAIT_S + CAPTURE_TIMEOUT_S:.0f} 秒无响应（截图卡在游戏窗口上没返回）：截图和点击都会卡住。"
                "点一下任务栏里的游戏把它切到前台，通常就能恢复"
            )
        self._stuck = None
        logger.info("卡住的截图返回了，游戏窗口恢复响应，继续")

    def _capture(self, hwnd: int, *, retry: bool = True) -> np.ndarray:
        """在守护线程里截图，CAPTURE_TIMEOUT_S 秒没返回就当游戏窗口无响应：记警告、等它返回后重截（N190）。"""
        self._wait_stuck()
        box: dict[str, Any] = {}
        api = self.api()

        def run() -> None:
            try:
                box["image"] = api.capture(hwnd, self.capture)
            except Exception as e:  # noqa: BLE001  交回调用线程按原来的方式处理
                box["error"] = e

        t = threading.Thread(target=run, name="dmm-capture", daemon=True)
        t.start()
        t.join(CAPTURE_TIMEOUT_S)
        if t.is_alive():
            self._stuck = t
            logger.warning(
                "截图 %.0f 秒没返回：游戏窗口多半无响应（Windows 判「応答なし」），等它恢复（最多 %.0f 秒）",
                CAPTURE_TIMEOUT_S,
                HUNG_WAIT_S,
            )
            self._wait_stuck()
            if not retry:
                raise DeviceUnavailable(
                    f"游戏窗口 {CAPTURE_TIMEOUT_S:.0f} 秒无响应（截图连着两次卡住）：点一下任务栏里的游戏把它切到前台，通常就能恢复"
                )
            return self._capture(hwnd, retry=False)  # 卡住的那张可能是很久以前的画面：重截一张（只重截一次）
        if "error" in box:
            raise box["error"]
        return box["image"]

    def screenshot(self) -> np.ndarray:
        """截图 → 逻辑分辨率；窗口正在横竖屏切换时重截（base.settled_frame）。"""
        return settled_frame(self._grab, self.screen)
