"""设备统一接口（去 KAA 设计稿第 4 节）：6 个方法 + 两种异常，坐标一律是逻辑坐标。

    connect() / close()
    screenshot() -> BGR ndarray       竖屏 720x1280，横屏（LIVE）1280x720；缩放在驱动里做
    tap(x, y)                         坐标和当前截图同一坐标系（竖屏 720x1280，横屏 1280x720）
    swipe(x1, y1, x2, y2, *, duration=0.3, hold=0.0)   hold > 0：到终点停这么久再松手（列表不带惯性）
    alive() -> bool                   游戏窗口 / 进程还在
    name、orientation（"portrait" | "landscape"，看最近一张截图）

失败时抛 DeviceGone（窗口没了 / 连接断了）或 DeviceUnavailable（连不上、截图全黑、设备离线）；驱动内部先重连一次。
不继承 kotonebot 的基类，也没有「不带参数的 click = 点上一次找到的东西」这种隐式状态。

缩放和 KAA 现在的做法保持一致，判页模板和 OCR 看到的画面不变：截图直接 cv2.resize 拉伸到逻辑分辨率（宽高比差
超过 10% 视为不能缩放，抛 DeviceUnavailable）。点击按 x、y 各自的比例换回原生像素（KAA 统一用短边比例；
DMM 客户区 1081x1921 不是严格 9:16，各自换算和截图的拉伸严格对应，误差在 1 像素内）。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Protocol, runtime_checkable

import numpy as np

PORTRAIT = (720, 1280)
LANDSCAPE = (1280, 720)
ASPECT_TOLERANCE = 0.1  # 和 KAA PortraitGameScaler 的缺省容差一样


class DeviceError(RuntimeError):
    """设备层的错误。"""


class DeviceGone(DeviceError):
    """窗口没了 / 连接断了（游戏关了、闪退、模拟器断开）。"""


class DeviceUnavailable(DeviceError):
    """连不上（端口不通、找不到窗口、设备离线、截图全黑）。"""


@runtime_checkable
class Device(Protocol):
    name: str

    def connect(self) -> None: ...

    def close(self) -> None: ...

    def screenshot(self) -> np.ndarray: ...

    def tap(self, x: int, y: int) -> None: ...

    def swipe(self, x1: int, y1: int, x2: int, y2: int, *, duration: float = 0.3, hold: float = 0.0) -> None: ...

    def alive(self) -> bool: ...


def logical_size(width: int, height: int) -> tuple[int, int]:
    """原生尺寸 → 逻辑尺寸：竖屏 720x1280，横屏 1280x720。"""
    return LANDSCAPE if width > height else PORTRAIT


LANDSCAPE_CROP_RATIO = (
    1.5,
    1.7,
)  # 横屏宽高比落在这里（Mac 全屏 16:10：PlayCover 横屏 LIVE 全屏后截到 2940x1838）：居中裁成 16:9


def crop_box(width: int, height: int) -> tuple[int, int, int, int] | None:
    """原生截图里要用的那一块 (x0, y0, w, h)：宽高比接近 9:16 用整张；横屏 16:10 左右（全屏 LIVE）居中裁出 16:9；
    都不是返回 None。"""
    if width <= 0 or height <= 0:
        return None
    lw, lh = logical_size(width, height)
    long_side, short_side = max(width, height), min(width, height)
    if abs(long_side / short_side - max(lw, lh) / min(lw, lh)) <= ASPECT_TOLERANCE:
        return 0, 0, width, height
    if width > height and LANDSCAPE_CROP_RATIO[0] <= width / height <= LANDSCAPE_CROP_RATIO[1]:
        ch = round(width * 9 / 16)
        return 0, (height - ch) // 2, width, ch
    return None


def check_aspect(width: int, height: int) -> None:
    """宽高比和 9:16 差太多（又不是能裁的横屏 16:10）时没法按 KAA 的方式拉伸（模板会变形），直接报错。"""
    if crop_box(width, height) is None:
        lw, lh = logical_size(width, height)
        raise DeviceUnavailable(f"画面尺寸 {width}x{height} 和 9:16 差太多，不能缩放到 {lw}x{lh}")


RESIZE_SETTLE_S = 3.0  # 截到的画面宽高比不对（横竖屏切换时窗口正在改尺寸）：最多重截这么久
RESIZE_RETRY_S = 0.2


def settled_frame(grab: Callable[[], np.ndarray], screen: LogicalScreen, *, settle_s: float | None = None,
                  sleep: Callable[[float], None] | None = None, clock: Callable[[], float] | None = None) -> np.ndarray:  # fmt: skip
    """截图 → 逻辑分辨率，三个设备共用。宽高比和 9:16 差太多时多半是窗口正在横竖屏切换（DMM 11-14：选拔③结束进 LIVE 时
    截到 540x572；Mac / MuMu 进 LIVE 也会转），每 RESIZE_RETRY_S 秒重截，settle_s（缺省 RESIZE_SETTLE_S）内恢复就用新的那张；
    一直不对再报 DeviceUnavailable。比例对的截图第一张就返回，不多等。"""
    sleep, clock = sleep or time.sleep, clock or time.monotonic
    deadline = clock() + (RESIZE_SETTLE_S if settle_s is None else settle_s)
    while True:
        image = grab()
        shape = getattr(image, "shape", None)
        if shape is not None and len(shape) >= 2:
            try:
                check_aspect(shape[1], shape[0])
            except DeviceUnavailable:
                if clock() >= deadline:
                    raise
                sleep(RESIZE_RETRY_S)
                continue
        out = screen.frame(image)
        live_tap(out)
        return out


# 实时画面（游戏运行现状页，设计 docs/ryugi/specs/2026-11-29-run-status-page-design.md §3）：设了 HIRO_LIVE_DIR 时，
# 三种设备的截图每隔 HIRO_LIVE_EVERY 秒（缺省 1.5）存一张 JPEG 到那个目录、live.jsonl 记一行，只留最近 LIVE_KEEP 张。
# 任务服务给每个任务设这个变量；没设时什么都不做。存不下来只记一次日志，不影响截图。
LIVE_EVERY_S = 1.5
LIVE_KEEP = 8
LIVE_QUALITY = 80
_live_at: float | None = None
_live_warned = False


def live_tap(image: np.ndarray, *, clock: Callable[[], float] = time.monotonic, env=None) -> str | None:
    """按节流把 image 存进 HIRO_LIVE_DIR；存了返回文件名，没存（没设、没到时间、出错）返回 None。"""
    global _live_at, _live_warned
    import os

    env = os.environ if env is None else env
    folder = env.get("HIRO_LIVE_DIR")
    if not folder:
        return None
    try:
        every = float(env.get("HIRO_LIVE_EVERY") or LIVE_EVERY_S)
    except ValueError:
        every = LIVE_EVERY_S
    now = clock()
    if _live_at is not None and now - _live_at < every:
        return None
    _live_at = now
    try:
        import json
        from pathlib import Path

        import cv2

        d = Path(folder)
        d.mkdir(parents=True, exist_ok=True)
        ok, buf = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, LIVE_QUALITY])
        if not ok:
            return None
        # 一键全收集的几个子扫描先后写同一个目录：文件名用毫秒时间 + 进程号，不会撞；按名字排序就是先后
        t = time.time()
        name = f"live-{int(t * 1000):013d}-{os.getpid()}.jpg"
        tmp = d / (name + ".part")
        tmp.write_bytes(buf.tobytes())
        os.replace(tmp, d / name)
        with (d / "live.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"t": t, "file": name}) + "\n")
        for old in sorted(d.glob("live-*.jpg"))[:-LIVE_KEEP]:
            old.unlink(missing_ok=True)
        return name
    except Exception as e:  # noqa: BLE001  实时画面只是给人看的，存不下来不能让截图失败
        if not _live_warned:
            _live_warned = True
            import logging

            logging.getLogger(__name__).warning("实时画面存不下来（之后不再提示）：%s", e)
        return None


# 最近一张逻辑帧和它的原生截图（OCR 测试集采集用，规格 docs/ryugi/specs/2026-11-23-ocr-dataset-design.md §6.6）：
# trace 存帧时认出「这张就是刚截的那一帧」，就能补 run.json 的原生尺寸；HIRO_TRACE_NATIVE=1 时另存原生 PNG。只留一帧，不攒内存。
_LAST: tuple | None = None  # (逻辑帧, 原生图或 None, (宽, 高))


def _remember(logical: np.ndarray, native: np.ndarray, size: tuple[int, int]) -> None:
    global _LAST
    import os

    keep = native.copy() if os.environ.get("HIRO_TRACE_NATIVE") == "1" else None
    _LAST = (logical, keep, size)


def native_for(image) -> tuple[np.ndarray | None, tuple[int, int] | None]:
    """image 是最近一张截图缩放出来的逻辑帧时返回 (原生图或 None, 原生尺寸)；不是返回 (None, None)。"""
    last = _LAST
    if last is None or last[0] is not image:
        return None, None
    return last[1], last[2]


def platform_meta() -> dict:
    """这次运行的设备 / 截图方式 / OCR 后端，写进 trace 的 run.json（原生尺寸等第一张截图存帧时补）。"""
    import os

    try:
        from hiro.vision.ocr import engine

        ocr = engine()
    except Exception:  # noqa: BLE001  识别层不可用（离线工具）时不记
        ocr = None
    env = os.environ.get
    from hiro.devices import device_name

    device = device_name()
    return {"device": device, "screenshot": env("HIRO_SCREENSHOT") or None, "ocr": ocr, "native": None}


class LogicalScreen:
    """原生截图 ↔ 逻辑坐标。每张截图都更新一次原生尺寸（窗口被拉大拉小、横竖屏切换时跟着变）。"""

    def __init__(self) -> None:
        self.native: tuple[int, int] | None = None  # 最近一张原生截图的 (宽, 高)
        self.crop: tuple[int, int, int, int] | None = (
            None  # 原生截图里用的那一块 (x0, y0, w, h)；横屏 16:10 时居中裁 16:9
        )

    @property
    def orientation(self) -> str:
        if self.native is None:
            return "portrait"
        w, h = self.native
        return "landscape" if w > h else "portrait"

    def frame(self, image: np.ndarray) -> np.ndarray:
        """原生 BGR 截图 → 逻辑分辨率（KAA 一样用 cv2.resize 缺省插值）。"""
        import cv2

        if image is None or image.ndim != 3 or image.shape[2] != 3 or not image.size:
            raise DeviceUnavailable(f"截图不是 BGR 三通道图像：{None if image is None else image.shape}")
        h, w = image.shape[:2]
        box = crop_box(w, h)
        if box is None:
            check_aspect(w, h)  # 抛 DeviceUnavailable
        self.native, self.crop = (w, h), box
        raw = image  # 裁之前的原生截图：HIRO_TRACE_NATIVE 另存的 PNG 要和 platform.native 的尺寸一致
        x0, y0, cw, ch = box
        if (cw, ch) != (w, h):
            image = image[y0 : y0 + ch, x0 : x0 + cw]
        size = logical_size(cw, ch)
        out = np.ascontiguousarray(image) if (cw, ch) == size else cv2.resize(image, size)
        _remember(out, raw, (w, h))
        return out

    def to_native(self, x: float, y: float) -> tuple[int, int]:
        """逻辑坐标 → 原生像素（x、y 各按各的比例，夹在画面内）。要先截过一张图。"""
        if self.native is None:
            raise DeviceUnavailable("还没截过图，不知道原生分辨率")
        w, h = self.native
        x0, y0, cw, ch = self.crop or (0, 0, w, h)
        lw, lh = logical_size(cw, ch)
        nx = min(w - 1, max(0, x0 + round(x * cw / lw)))
        ny = min(h - 1, max(0, y0 + round(y * ch / lh)))
        return nx, ny
