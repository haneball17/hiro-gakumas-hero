"""DMM 版截图的 Windows.Graphics.Capture（WGC）后端：HIRO_DMM_CAPTURE=wgc 时用，缺省关（N191）。

PrintWindow 发 WM_PRINT 要游戏窗口线程处理，游戏窗口一「応答なし」就跟着卡住（N181 / N190，12-03 Windows 一天 4 次）。
WGC 由 DWM 合成层出帧，不经游戏窗口线程，窗口被遮挡、部分出屏也截得到（最小化截不到）。依赖 windows-capture
（MIT，Rust 实现的 WGC 绑定）。它声明依赖完整版 opencv-python，和基础依赖的 opencv-python-headless 冲突（同一个 cv2），
所以不进 pyproject 的可选组，只由 scripts/setup.ps1 在开关打开时 --no-deps 装，装完跑 `python -m hiro.devices.wgc_capture check`
（导入 + 游戏开着时截一帧），不过就卸掉、保持 PrintWindow。开关打开但没装上时 DmmWin32Device 退回 PrintWindow 并记日志。

做法：每个游戏窗口开一个常驻捕获会话（windows-capture 的独立线程），每来一帧就记下最新一帧；grab() 取最新一帧，
按游戏窗口的可见边框（DWMWA_EXTENDED_FRAME_BOUNDS）和客户区位置裁出客户区。画面没变化时 WGC 不出新帧，最新一帧仍然有效。
黄色捕获边框：会话请求 draw_border=False（Windows 11 上生效；部分 Windows 10 版本系统不允许关，会照样画边框——边框画在窗口外缘，
不在客户区里，不影响识别）。
"""

from __future__ import annotations

import contextlib
import logging
import threading
import time
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

FIRST_FRAME_TIMEOUT_S = 3.0  # 新会话等第一帧最多这么久
RESIZE_WAIT_S = 1.0  # 窗口刚变大小：等新尺寸的帧最多这么久，还不对就重开一次会话
PACKAGE = "windows-capture>=2.0.1,<3"  # setup.ps1 用 --no-deps 装的版本


def available() -> bool:
    """windows-capture 装了没有（只查能不能找到模块，不导入）。"""
    import importlib.util

    return importlib.util.find_spec("windows_capture") is not None


def opencv_conflict() -> bool:
    """同时装了 opencv-python 和 opencv-python-headless（同一个 cv2 包，会互相覆盖）。"""
    from importlib import metadata

    names = set()
    for d in metadata.distributions():
        name = (d.metadata["Name"] or "").lower().replace("_", "-")
        names.add(name)
    return "opencv-python" in names and "opencv-python-headless" in names


def client_crop(frame_shape: tuple[int, ...], bounds: tuple[int, int, int, int], client_origin: tuple[int, int],
                client_size: tuple[int, int]) -> tuple[slice, slice] | None:  # fmt: skip
    """WGC 出的整窗画面里客户区的切片。bounds = 可见边框 (left, top, right, bottom)（屏幕物理像素），
    client_origin = 客户区左上角屏幕坐标，client_size = (宽, 高)。画面和边框尺寸对不上（窗口正在变大小）或客户区越界返回 None。"""
    h, w = frame_shape[:2]
    left, top, right, bottom = bounds
    if (right - left, bottom - top) != (w, h):
        return None
    x0, y0 = client_origin[0] - left, client_origin[1] - top
    cw, ch = client_size
    if x0 < 0 or y0 < 0 or x0 + cw > w or y0 + ch > h or cw <= 0 or ch <= 0:
        return None
    return slice(y0, y0 + ch), slice(x0, x0 + cw)


class WgcSession:
    """一个窗口的常驻 WGC 捕获会话：后台线程收帧，latest() 取最新一帧（BGRA，拷贝）。"""

    def __init__(self, hwnd: int):
        try:
            from windows_capture import WindowsCapture  # pyright: ignore[reportMissingImports]  只在 Windows 的 wgc 组里装
        except ImportError as e:  # 没装 windows-capture
            raise RuntimeError(
                "HIRO_DMM_CAPTURE=wgc 需要 windows-capture：重跑 setup.ps1 并设 HIRO_DMM_CAPTURE=wgc（--no-deps 装、装完自检）"
            ) from e
        self.hwnd = hwnd
        self._lock = threading.Lock()
        self._frame: np.ndarray | None = None
        self._at = 0.0
        self.closed = False
        self.error: BaseException | None = None
        cap = WindowsCapture(cursor_capture=False, draw_border=False, window_hwnd=int(hwnd))

        @cap.event
        def on_frame_arrived(frame: Any, control: Any) -> None:  # noqa: ARG001  WGC 线程
            buf = np.array(frame.frame_buffer, copy=True)  # 底层缓冲区回调返回后就复用，必须拷贝
            with self._lock:
                self._frame, self._at = buf, time.monotonic()

        @cap.event
        def on_closed() -> None:
            self.closed = True

        self._control = cap.start_free_threaded()

    def latest(self, timeout: float = FIRST_FRAME_TIMEOUT_S) -> np.ndarray | None:
        deadline = time.monotonic() + timeout
        while True:
            with self._lock:
                if self._frame is not None:
                    return self._frame
            if self.closed or time.monotonic() >= deadline:
                return None
            time.sleep(0.02)

    def stop(self) -> None:
        with contextlib.suppress(Exception):  # 会话已经结束
            self._control.stop()
        self.closed = True


class WgcCapturer:
    """按窗口句柄复用会话；窗口换了 / 会话结束就重开。win32 给窗口几何（hiro.devices.dmm_win32.Win32）。"""

    def __init__(self, win32: Any):
        self.win32 = win32
        self.session: WgcSession | None = None

    def _session(self, hwnd: int) -> WgcSession:
        s = self.session
        if s is None or s.hwnd != hwnd or s.closed:
            if s is not None:
                s.stop()
            s = self.session = WgcSession(hwnd)
            logger.info("WGC 截图会话已开（窗口 %s）", hwnd)
        return s

    def _frame(self, hwnd: int) -> np.ndarray:
        frame = self._session(hwnd).latest()
        if frame is None:
            self.close()
            raise OSError("WGC 没有出帧（窗口最小化了？）")
        return frame

    def _crop(self, frame: np.ndarray, hwnd: int) -> tuple[slice, slice] | None:
        return client_crop(frame.shape, self.win32.frame_bounds(hwnd), self.win32.client_origin(hwnd),
                           self.win32.client_size(hwnd))  # fmt: skip

    def grab(self, hwnd: int) -> np.ndarray:
        """客户区画面（BGR）。窗口刚变大小时帧还是旧尺寸（12-06 Windows：开局 fit_dmm_window 调完窗口紧接着截图，
        「和窗口边框对不上」当设备错误停机）：等 RESIZE_WAIT_S 让新尺寸的帧出来；还不对就重开一次会话再截。"""
        import cv2

        frame = self._frame(hwnd)
        sl = self._crop(frame, hwnd)
        deadline = time.monotonic() + RESIZE_WAIT_S
        while sl is None and time.monotonic() < deadline:
            time.sleep(0.05)
            frame = self._frame(hwnd)
            sl = self._crop(frame, hwnd)
        if sl is None:
            logger.info("WGC 画面 %dx%d 和窗口边框对不上，重开截图会话", frame.shape[1], frame.shape[0])
            self.close()
            frame = self._frame(hwnd)
            sl = self._crop(frame, hwnd)
        if sl is None:
            raise OSError(f"WGC 画面 {frame.shape[1]}x{frame.shape[0]} 和窗口边框对不上（窗口正在变大小？）")
        return cv2.cvtColor(frame[sl], cv2.COLOR_BGRA2BGR)

    def close(self) -> None:
        if self.session is not None:
            self.session.stop()
            self.session = None


def self_check() -> tuple[bool, str]:
    """setup 装完的自检：能导入；游戏窗口开着就截一帧看尺寸对不对。返回 (通过, 说明)。"""
    if not available():
        return False, "windows-capture 没装上"
    try:
        import windows_capture  # noqa: F401  # pyright: ignore[reportMissingImports]
    except Exception as e:  # noqa: BLE001
        return False, f"windows-capture 导入失败：{e!r}"
    try:
        from hiro.devices.dmm_win32 import WINDOW_TITLE, Win32
    except Exception as e:  # noqa: BLE001  不在 Windows 上
        return False, f"拿不到窗口接口：{e!r}"
    w = Win32()
    hwnd = w.find(WINDOW_TITLE)
    if hwnd is None:
        return True, "能导入；游戏没开，没截图（开局时第一次截图再验）"
    c = WgcCapturer(w)
    try:
        img = c.grab(hwnd)
    except Exception as e:  # noqa: BLE001
        return False, f"截图失败：{e!r}"
    finally:
        c.close()
    cw, ch = w.client_size(hwnd)
    if img.shape[:2] != (ch, cw) or not img.any():
        return False, f"截出来的画面不对（{img.shape[1]}x{img.shape[0]}，客户区 {cw}x{ch}）"
    return True, f"能导入，截了一帧 {cw}x{ch}"


def main() -> None:
    import sys

    if sys.argv[1:] != ["check"]:
        raise SystemExit("用法：python -m hiro.devices.wgc_capture check")
    ok, msg = self_check()
    print(("WGC 自检通过：" if ok else "WGC 自检没过：") + msg)
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
