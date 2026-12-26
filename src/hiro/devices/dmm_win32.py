# 部分逻辑基于 KAA（kotones-auto-assistant / kotonebot，GPL-3.0）的 Windows 后台截图与点击（PrintWindow、SendMessageImpl）
"""DMM 版（Windows）：设备统一接口的实现，自己调 Win32（ctypes），不依赖 MaaFramework / KAA / pywin32。

截图（HIRO_DMM_CAPTURE）：
    printwindow  缺省。PrintWindow(PW_CLIENTONLY | PW_RENDERFULLCONTENT)，和 KAA 现在的 DMM 截图同一种，窗口不用在前台。
                 游戏以管理员运行，hiro 也要以管理员跑（点击本来就要），2026-11-11 管理员下约 0.19 秒一张。
    gdi          BitBlt 窗口 DC。2026-11-11 普通权限实测约 11 ms 一张、画面正常；窗口被挡住 / 挪出屏幕的部分截不到，先作实验选项。
    wgc          Windows.Graphics.Capture（hiro.devices.wgc_capture，N191，缺省关）：DWM 出帧、不经游戏窗口线程，游戏「応答なし」时
                 截图不跟着卡；遮挡 / 部分出屏也截得到。要装 windows-capture（不进可选组，setup.ps1 --no-deps 装 + 自检）。
点击 / 滑动：DMM 版游戏认的是真实光标位置。做法同 KAA（SendMessageImpl）：等光标停稳 → 把窗口挪到「目标点落在光标下」→
    PostMessage 发鼠标消息，不动真实鼠标。滑动到终点原地停 hold 秒再松手（列表不按松手速度惯性多滑，原 hiro.loop.win_desktop 的做法）。
    读光标报「拒绝访问」（UAC / 锁屏 / 远程切桌面）时等桌面恢复再做这一下，最多 hiro.devices.desktop.DESKTOP_WAIT_S 秒。

截图给窗口原生尺寸，LogicalScreen 一次拉伸到 720x1280（同 KAA）；点击按比例换回原生像素 = 客户区坐标。

2026-11-25 hiro-w4 实机（管理员，客户区 541x960，游戏窗口被别的窗口挡着）：PrintWindow 约 34 ms 一张、画面正确；GDI 截到的是挡在上面的窗口
（普通权限）或全黑（管理员），所以不当缺省。点击：标题页 → 登录奖励 → 关弹窗 → 首页一路点通；底部导航アイドル ↔ ホーム 3/3、
首页横幅滑动 2/2（tools/devices_live_navswipe.py）。
"""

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
SWIPE_FPS = 60
CURSOR_IDLE_SPEED = 50  # 像素 / 秒：光标比这慢就算停稳（同 KAA）
CURSOR_SAMPLE_S = 0.05
# 游戏窗口「応答なし」（IsHungAppWindow：窗口线程 5 秒没处理消息）时等它恢复的时限和查询间隔。PrintWindow（WM_PRINT）、
# SetWindowPos 都要等游戏窗口线程处理，窗口无响应时会一直卡着、没有超时（12-03 Windows 扫回忆无声卡死 24 分钟，
# 把游戏切到前台后才恢复）。所以截图 / 点击前先查，等不到就报清楚的错停下（N181）
HUNG_WAIT_S = 60.0
HUNG_POLL_S = 2.0
# 一次截图最多等这么久（N190）：游戏窗口在 PrintWindow 进行中变「応答なし」时，调用前的 IsHungAppWindow 检查兜不住，
# 截图会一直卡在游戏窗口线程上（12-03 Windows 第 20 张写回忆时）。截图放守护线程里，超时就按无响应处理
CAPTURE_TIMEOUT_S = 10.0
# 游戏是前台活动窗口时，PostMessage 发的点击 / 滑动会被游戏当成长按（进回忆 / 支援卡详情页；12-03 Windows：之前 11 局 0 次，
# 把游戏切到前台后扫描 13 次、写编成直接失败）。发输入前先把焦点交给任务栏；交不出去就记警告（N185）。
FOREGROUND_WARN_EVERY_S = 300.0
# 初星助手主窗口标题。游戏被它盖住时，HIRO_DMM_RAISE_COVERED=1 才在 Z 序上把游戏提上来（不激活，N189）。
# 缺省不提：助手在前台时每点一下游戏就盖到助手上面，运行时没法看助手（12-15 用户）。提上来也没防住「応答なし」
# （12-15 job 165609-c614 前面反复提过照样卡住），但「被盖住容易卡」（N181）也没被否定。被挡着时 PostMessage 点击能不能生效
# 没专门测过（N189 之前没提 Z 序也跑过局），要实机确认。gdi 截图截不到被挡住的部分，所以 gdi 缺省照旧提
HELPER_TITLE = "初星助手"
COVER_WARN_EVERY_S = 300.0

logger = logging.getLogger(__name__)

WM_ACTIVATE, WA_ACTIVE = 0x0006, 1
WM_KEYDOWN, WM_KEYUP, WM_CHAR, VK_BACK = 0x0100, 0x0101, 0x0102, 0x08
WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0200, 0x0201, 0x0202
MK_LBUTTON = 0x0001


def _lparam(x: int, y: int) -> int:
    return (y << 16) | (x & 0xFFFF)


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
        self.user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        self.user32.PostMessageW.restype = wintypes.BOOL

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

    def is_foreground(self, hwnd: int) -> bool:
        return int(self.user32.GetForegroundWindow() or 0) == int(hwnd)

    def release_foreground(self, hwnd: int) -> bool:
        """把前台活动窗口从游戏交给任务栏（不最小化、不挪游戏）。返回游戏是否已经不是前台窗口。
        后台进程的 SetForegroundWindow 可能被系统拒绝，这时只返回 False 由调用方记警告；不用 AttachThreadInput 挂到游戏的
        输入线程上重试：游戏窗口线程卡住时那一步会跟着卡死，正是要躲开的情况。"""
        u = self.user32
        tray = u.FindWindowW("Shell_TrayWnd", None)
        if tray:
            u.SetForegroundWindow(tray)
        return not self.is_foreground(hwnd)

    def covering_helper(self, hwnd: int) -> int | None:
        """Z 序在游戏之上、和游戏窗口矩形相交、看得见的初星助手窗口句柄；没有返回 None。只读窗口信息，不发消息。"""
        u, ct, wt = self.user32, self._ct, self._wt
        g = wt.RECT()
        if not u.GetWindowRect(hwnd, ct.byref(g)):
            return None
        buf = ct.create_unicode_buffer(64)
        h = u.GetWindow(hwnd, 3)  # GW_HWNDPREV：Z 序在它上面的窗口，一路往上
        while h:
            if u.IsWindowVisible(h) and not u.IsIconic(h):
                u.GetWindowTextW(h, buf, 64)
                if buf.value == HELPER_TITLE:
                    r = wt.RECT()
                    if (
                        u.GetWindowRect(h, ct.byref(r))
                        and r.left < g.right
                        and g.left < r.right
                        and r.top < g.bottom
                        and g.top < r.bottom
                    ):
                        return int(h)
            h = u.GetWindow(h, 3)
        return None

    # SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE | SWP_ASYNCWINDOWPOS：异步，游戏窗口线程卡住时只是投递、不等它（CodeRabbit #336）
    _ZORDER_FLAGS = 0x0001 | 0x0002 | 0x0010 | 0x4000

    def raise_no_activate(self, hwnd: int) -> None:
        """把游戏窗口提到 Z 序最上（非置顶层），不激活、不挪、不改大小。
        先设置顶再取消置顶：12-03 Windows 实测，初星助手是前台窗口时，后台进程直接 SetWindowPos(HWND_TOP) 不生效（游戏照样被盖着），
        HWND_TOPMOST → HWND_NOTOPMOST 能把游戏提到助手上面，前台窗口仍是助手。"""
        self.user32.SetWindowPos(hwnd, self._ct.c_void_p(-1), 0, 0, 0, 0, self._ZORDER_FLAGS)
        self.demote(hwnd)

    def demote(self, hwnd: int) -> None:
        """取消置顶（HWND_NOTOPMOST）。raise_no_activate 的第二步；上次第二步没做成、游戏一直置顶时也用它补（CodeRabbit #336）。"""
        self.user32.SetWindowPos(hwnd, self._ct.c_void_p(-2), 0, 0, 0, 0, self._ZORDER_FLAGS)

    def is_topmost(self, hwnd: int) -> bool:
        """游戏窗口带着置顶（WS_EX_TOPMOST）。"""
        return bool(self.user32.GetWindowLongW(hwnd, -20) & 0x0008)  # GWL_EXSTYLE

    def is_hung(self, hwnd: int) -> bool:
        """窗口无响应（任务管理器里的「応答なし / 未响应」）。只看窗口线程多久没处理消息，不给它发消息，所以自己不会卡住，
        游戏以管理员运行（UIPI 挡消息）时也照样能查。"""
        return bool(self.user32.IsHungAppWindow(hwnd))

    def restore_if_minimized(self, hwnd: int) -> bool:
        """窗口最小化了就还原（SW_SHOWNOACTIVATE：不抢焦点）。返回原来是不是最小化的。
        最小化的窗口客户区是 0x0，截不了图（11-25：日常任务「客户区尺寸不对：0x0」退出）。"""
        if not self.user32.IsIconic(hwnd):
            return False
        self.user32.ShowWindow(hwnd, 4)
        return True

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

    def window_rect(self, hwnd: int) -> tuple[int, int, int, int]:
        r = self._wt.RECT()
        if not self.user32.GetWindowRect(hwnd, self._ct.byref(r)):
            raise self._err("GetWindowRect")
        return r.left, r.top, r.right - r.left, r.bottom - r.top

    def move_window(self, hwnd: int, x: int, y: int, w: int, h: int) -> None:
        # SWP_NOREDRAW | NOACTIVATE | NOZORDER | NOCOPYBITS | NOSENDCHANGING | NOOWNERZORDER（同 KAA）
        flags = 0x0008 | 0x0010 | 0x0004 | 0x0100 | 0x0400 | 0x0200
        if not self.user32.SetWindowPos(hwnd, None, x, y, w, h, flags):
            raise self._err("SetWindowPos")

    def cursor_pos(self) -> tuple[int, int]:
        p = self._wt.POINT()
        if not self.user32.GetCursorPos(self._ct.byref(p)):
            raise self._err("GetCursorPos")
        return p.x, p.y

    def post(self, hwnd: int, msg: int, wparam: int, lparam: int) -> None:
        # 成功时 PostMessage 不清错误码，只看返回值（原 hiro.loop.win_desktop.post_message 的教训）
        if not self.user32.PostMessageW(hwnd, msg, wparam, lparam):
            raise self._err("PostMessage")

    def frame_bounds(self, hwnd: int) -> tuple[int, int, int, int]:
        """窗口可见边框（DWMWA_EXTENDED_FRAME_BOUNDS，不含看不见的缩放边）：WGC 出的整窗画面就是这块。"""
        r = self._wt.RECT()
        dwm = getattr(self._ct, "WinDLL")("dwmapi")  # noqa: B009  同 __init__：按名字取
        if dwm.DwmGetWindowAttribute(self._wt.HWND(hwnd), 9, self._ct.byref(r), self._ct.sizeof(r)) != 0:
            left, top, w, h = self.window_rect(hwnd)
            return left, top, left + w, top + h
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
    """设备统一接口：DMM 版学マス（Windows，自己调 Win32）。"""

    # 截图时窗口最小化了就还原（任务要用）。只看一眼画面的（hiro game screen，游戏运行现状页没任务时）设 False：
    # 不动玩家的窗口，最小化时直接报「游戏窗口最小化了」（11-29 复审）
    restore_minimized = True

    name = "dmm-win32"

    def __init__(self, *, capture: str | None = None, title: str = WINDOW_TITLE, api=None,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
                 raise_covered: bool | None = None) -> None:  # fmt: skip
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
        if raise_covered is None:
            env = os.environ.get("HIRO_DMM_RAISE_COVERED", "").strip().lower()
            # gdi 截的是窗口 DC：被助手挡住的部分会截成助手的画面，所以没设时照旧提上来
            raise_covered = env in ("1", "true", "on", "yes") if env else self.capture == "gdi"
        self.raise_covered = raise_covered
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
        self._clock = clock  # 滑动按真实时间推进（N300）；测试注入假时钟
        self.screen = LogicalScreen()
        self._stuck: threading.Thread | None = None  # 卡在游戏窗口线程上、还没返回的截图线程（N190）
        self._fg_warned_at: float | None = None
        self._cover_warned_at: float | None = None
        self._cover_noted = False  # 缺省不提 Z 序时「盖住了」只提示一次
        self._raise_failed_at: float | None = None  # 上次提 Z 序没提上去的时间：COVER_WARN_EVERY_S 内不再重试
        self._promoted = (
            False  # 我们设过置顶、还没确认取消（只补自己留下的置顶，不动用户 / 别的程序设的，CodeRabbit #336）
        )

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

    def _uncover(self, hwnd: int) -> bool:
        """游戏被初星助手窗口盖住时：缺省只提示一次、照常点；raise_covered（HIRO_DMM_RAISE_COVERED=1）才把游戏在 Z 序上提到上面
        （不激活），提不上去记警告（每 COVER_WARN_EVERY_S 秒最多一条），照常点。不替用户改助手窗口大小、不动光标（N189）。
        只补本实例自己设过、没取消掉的置顶。接口没有 covering_helper（测试替身）就不查。
        返回这次有没有动过 Z 序 / 等过：动过的话调用方要重新对齐光标下的点（等的那一下光标可能挪了，CodeRabbit #336）。"""
        a = self.api()
        topmost, demote = getattr(a, "is_topmost", None), getattr(a, "demote", None)
        if self._promoted and topmost is not None and demote is not None:
            if topmost(hwnd):
                demote(hwnd)  # 上次我们设的置顶没取消掉：补上（只补自己留下的）
                logger.info("游戏窗口还带着我们设的置顶，已取消")
            else:
                self._promoted = False
        if not self.raise_covered and self._cover_noted:
            return False  # 已经提示过：不再每次沿 Z 序读窗口标题
        covering = getattr(a, "covering_helper", None)
        if covering is None or covering(hwnd) is None:
            return False
        if not self.raise_covered:
            if not self._cover_noted:
                self._cover_noted = True
                logger.info(
                    "初星助手盖住了游戏：不把游戏提到上面，照常在后台点。游戏被盖住时偶发卡成「未响应」（N181），"
                    "卡了就把助手挪开，或设 HIRO_DMM_RAISE_COVERED=1 让程序每次点击前把游戏提上来"
                )  # 不算降级：缺省做法
            return False
        raise_ = getattr(a, "raise_no_activate", None)
        # 游戏本来就置顶（用户或 PowerToys 设的）：不走 TOPMOST→NOTOPMOST，末尾的 NOTOPMOST 会去掉用户的置顶
        was_topmost = bool(topmost(hwnd)) if topmost is not None else False
        moved = False
        if raise_ is not None and not was_topmost and not self._raise_cooling_down():
            self._promoted = True
            raise_(hwnd)
            moved = True
            self._sleep(0.05)  # Z 序改动是异步投递的：等一下再核对
            if topmost is not None and not topmost(hwnd):
                self._promoted = False
            if covering(hwnd) is None:
                self._raise_failed_at = None
                logger.info("初星助手窗口盖住了游戏，已把游戏提到上面（没有激活游戏）")
                return True
            self._raise_failed_at = time.monotonic()  # 提不上去：冷却期内不再每次点击都重试
        now = time.monotonic()
        if self._cover_warned_at is None or now - self._cover_warned_at >= COVER_WARN_EVERY_S:
            self._cover_warned_at = now
            logger.warning(
                "初星助手窗口盖住了游戏：游戏被盖住时可能卡成「未响应」。请把初星助手缩小或挪开，别盖住游戏窗口（程序不会替你改窗口大小）"
            )
        return moved

    def _raise_cooling_down(self) -> bool:
        return self._raise_failed_at is not None and time.monotonic() - self._raise_failed_at < COVER_WARN_EVERY_S

    def _leave_foreground(self, hwnd: int) -> None:
        """游戏是前台活动窗口就先把焦点交出去（N185）；交不出去记警告（每 FOREGROUND_WARN_EVERY_S 秒最多一条），照常点。
        接口没有 is_foreground（测试替身）就不查。"""
        a = self.api()
        is_fg = getattr(a, "is_foreground", None)
        if is_fg is None or not is_fg(hwnd):
            return
        release = getattr(a, "release_foreground", None)
        if release is not None and release(hwnd):
            logger.info("游戏是前台活动窗口，已把焦点交给任务栏再点")
            return
        now = time.monotonic()
        if self._fg_warned_at is None or now - self._fg_warned_at >= FOREGROUND_WARN_EVERY_S:
            self._fg_warned_at = now
            logger.warning(
                "游戏是前台活动窗口，焦点交不出去：这时 DMM 的点击 / 滑动容易被当成长按（误进详情页）。"
                "请点一下别的窗口，让游戏留在后台"
            )

    # -- 截图
    def _grab(self) -> np.ndarray:
        """截一张客户区；失败时重新找窗口再截一次。窗口没了抛 DeviceGone，还在但截不了抛 DeviceUnavailable。"""
        err: Exception | None = None
        for _ in (0, 1):
            hwnd = self._window()
            if not self.restore_minimized:
                minimized = getattr(self.api(), "is_minimized", None)
                if minimized is not None and minimized(hwnd):
                    raise DeviceUnavailable("游戏窗口最小化了（只看画面时不去还原它）")
                restore = None
            else:
                restore = getattr(self.api(), "restore_if_minimized", None)
            self._wait_responsive(hwnd)  # 最小化先报（不白等 60 秒）；还原窗口也要等窗口线程，所以放在还原前
            if restore is not None and restore(hwnd):
                self._sleep(1.0)  # 等还原动画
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

    # -- 打字（可选方法，不在统一接口里；只给编成改名用，hiro.produce.formation_menu.rename）
    def type_text(self, text: str) -> None:
        """往游戏里有焦点的输入框打字。11-28 实测：PostMessage WM_CHAR 发英文能打进去（不用管理员）；中文 / 日文无论 WM_CHAR、
        WM_UNICHAR、WM_IME_CHAR 还是剪贴板粘贴都打不进去（系统代码页 1252），所以只收 ASCII。"""
        if any(not 0x20 <= ord(ch) <= 0x7E for ch in text):
            raise ValueError(f"只能打英文、数字和符号：{text!r}")
        hwnd, a = self._window(), self.api()
        for ch in text:
            a.post(hwnd, WM_CHAR, ord(ch), 1)
            self._sleep(0.05)

    def backspace(self, n: int = 1) -> None:
        """删 n 个字。退格要发按键消息（WM_KEYDOWN / UP VK_BACK）；发 WM_CHAR 0x08 游戏不认（11-28 实测）。"""
        hwnd, a = self._window(), self.api()
        for _ in range(n):
            a.post(hwnd, WM_KEYDOWN, VK_BACK, 0x000E0001)
            self._sleep(0.03)
            a.post(hwnd, WM_KEYUP, VK_BACK, 0xC00E0001)
            self._sleep(0.04)

    # -- 点击 / 滑动
    def _native(self, x: float, y: float) -> tuple[int, int]:
        if self.screen.native is None:
            self.screenshot()
        return self.screen.to_native(x, y)

    def _cursor(self) -> tuple[int, int]:
        """读真实光标；桌面暂时不可用（拒绝访问）时等它恢复，等不到抛 DesktopUnavailable（hiro.devices.desktop）。"""
        from hiro.devices.desktop import DESKTOP_WAIT_S, DesktopUnavailable, access_denied, wait_desktop

        a = self.api()
        try:
            return a.cursor_pos()
        except Exception as e:  # noqa: BLE001
            if not access_denied(e):
                raise
        if not wait_desktop(a.cursor_pos, sleep=self._sleep):
            raise DesktopUnavailable(f"Windows 桌面 {DESKTOP_WAIT_S:.0f} 秒都不可用（UAC 确认框 / 锁屏 / 远程连接切桌面？），"
                                     "DMM 点击读不到光标。处理掉后用 resume 续跑")  # fmt: skip
        return a.cursor_pos()

    def _wait_cursor_idle(self) -> None:
        """等真实光标停稳：窗口跟着光标挪，光标还在动时点会偏（同 KAA 的 _wait_cursor_idle）。"""
        prev, t0 = self._cursor(), time.monotonic()
        for _ in range(200):  # 最多约 10 秒：一直有人在动鼠标就不等了
            self._sleep(CURSOR_SAMPLE_S)
            cur, t1 = self._cursor(), time.monotonic()
            dt = max(t1 - t0, CURSOR_SAMPLE_S)
            if ((cur[0] - prev[0]) ** 2 + (cur[1] - prev[1]) ** 2) ** 0.5 / dt <= CURSOR_IDLE_SPEED:
                return
            prev, t0 = cur, t1

    def _align(self, hwnd: int, x: int, y: int) -> None:
        """挪窗口，让客户区 (x, y) 正好落在真实光标下。"""
        a = self.api()
        cx, cy = self._cursor()
        wx, wy, ww, wh = a.window_rect(hwnd)
        ox, oy = a.client_origin(hwnd)
        a.move_window(hwnd, cx - x - (ox - wx), cy - y - (oy - wy), ww, wh)

    def _input(self, what: str, fn: Callable[[int], None]) -> None:
        """发一组输入；失败时重新找窗口再来一次。窗口没了抛 DeviceGone。"""
        from hiro.devices.desktop import DesktopUnavailable

        err: Exception | None = None
        for _ in (0, 1):
            hwnd = self._window()
            self._wait_responsive(hwnd)  # 挪窗口（SetWindowPos）会等游戏窗口线程：无响应时先等它，不在这里卡死
            self._leave_foreground(hwnd)
            try:
                fn(hwnd)
                return
            except DesktopUnavailable:
                raise
            except Exception as e:  # noqa: BLE001
                err, self._hwnd = e, None
        self._window()
        raise DeviceUnavailable(f"{what}失败：{err}")

    def tap(self, x: int, y: int) -> None:
        nx, ny = self._native(x, y)

        def go(hwnd: int) -> None:
            a = self.api()
            a.post(hwnd, WM_ACTIVATE, WA_ACTIVE, 0)
            self._wait_cursor_idle()
            self._align(hwnd, nx, ny)
            if self._uncover(hwnd):  # 挪完位置再看有没有被助手盖住（盖不盖取决于挪到哪）
                self._align(hwnd, nx, ny)  # 提 Z 序时等了一下：光标可能动了，按下前重新对齐
            a.post(hwnd, WM_LBUTTONDOWN, MK_LBUTTON, _lparam(nx, ny))
            a.post(hwnd, WM_LBUTTONUP, 0, _lparam(nx, ny))

        self._input("点击", go)

    def swipe(self, x1: int, y1: int, x2: int, y2: int, *, duration: float = 0.3, hold: float = 0.0) -> None:
        a1, b1 = self._native(x1, y1)
        a2, b2 = self.screen.to_native(x2, y2)
        duration = duration if duration and duration > 0 else 0.3

        def go(hwnd: int) -> None:
            a = self.api()
            a.post(hwnd, WM_ACTIVATE, WA_ACTIVE, 0)
            self._wait_cursor_idle()
            self._align(hwnd, a1, b1)
            if self._uncover(hwnd):
                self._align(hwnd, a1, b1)
            a.post(hwnd, WM_LBUTTONDOWN, MK_LBUTTON, _lparam(a1, b1))
            # 按真实时间推进（N300）：原来按步数每步睡 1/60 s，可 Windows 上 Python 3.10 的 time.sleep 按系统时钟 15.6 ms 取整
            # （12-09 实测 sleep(1/60) 每次 31.3 ms），再加上每步挪窗口（_align），名义 1.0 s + 停 0.4 s 的滑动实际 4.3 s，
            # 起步太慢被游戏当成长按、打开起点那张卡的详情页（12-09 Windows 第 62 张：支援卡 N291、回忆 N300）。
            # 现在每步按已过的时间算该到的位置、睡到下一步的时刻（睡过头了下一步就不睡）：总时长贴近名义 duration，
            # 每步耗时短时和原来一样一步 1/60 s；步数上限不变（时钟不走时也会结束）
            steps = max(2, int(duration * SWIPE_FPS))
            start = self._clock()
            for i in range(1, steps + 1):
                t = min(1.0, max(i / steps, (self._clock() - start) / duration))
                px, py = round(a1 + (a2 - a1) * t), round(b1 + (b2 - b1) * t)
                a.post(hwnd, WM_MOUSEMOVE, MK_LBUTTON, _lparam(px, py))
                self._align(hwnd, px, py)
                if t >= 1.0:
                    break
                self._sleep(max(0.0, start + (i + 1) * duration / steps - self._clock()))
            # 原地停：继续发同一位置的移动，让滚动列表的速度衰减到 0；同样按真实时间停够 hold 秒
            start = self._clock()
            for k in range(int(hold * SWIPE_FPS)):
                a.post(hwnd, WM_MOUSEMOVE, MK_LBUTTON, _lparam(a2, b2))
                self._align(hwnd, a2, b2)
                left = start + hold - self._clock()
                if left <= 0:
                    break
                self._sleep(min(left, max(0.0, start + (k + 1) / SWIPE_FPS - self._clock())))
            a.post(hwnd, WM_LBUTTONUP, 0, _lparam(a2, b2))

        self._input("滑动", go)
