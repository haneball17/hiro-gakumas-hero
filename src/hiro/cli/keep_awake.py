"""任务运行时不让系统睡眠（11-27 用户：只在运行时；跑完关游戏 / 关助手要一两秒，别一跑完就睡）。

助手服务里每个任务开始时 acquire()、结束时 release()；最后一个任务结束后再撑 GRACE_S 秒才放开，
留给「跑完关游戏」（任务结束后约 5 秒才关）和「全部开始」排着的下一项。

- Windows：SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)，由一个常驻线程持有（这个状态按线程算，
  线程结束就失效）。放开后系统的空闲计时从那一刻重新算，要再空闲满「睡眠」设置的时间才睡，不会立刻睡。
  只挡自动睡眠：合盖、按电源键、手动睡眠照常。
  DMM 版另加 ES_DISPLAY_REQUIRED，不让显示器空闲关掉（11-29 实机：接电源 10 分钟关屏、关屏即锁屏，
  锁屏后后台点击读不到光标，程序等满 10 分钟停下）。MuMu / 雷电走 adb，不需要，照旧只挡睡眠。
- macOS：起一个 `caffeinate -i`（挡空闲睡眠），放开时结束它。合盖照样睡。
- 其他系统：不做。

HIRO_KEEP_AWAKE=0 关掉。
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import threading
import time

logger = logging.getLogger(__name__)

GRACE_S = 120.0  # 最后一个任务结束后再撑多久
POLL_S = 5.0

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002


def enabled(env: dict | None = None) -> bool:
    v = ((env if env is not None else os.environ).get("HIRO_KEEP_AWAKE") or "1").strip().lower()
    return v not in ("0", "off", "false", "no")


def _needs_display(env=None) -> bool:
    """DMM 版要显示器亮着：关屏后系统锁屏，后台点击读不到光标（hiro.devices.desktop）。按 device_name 判（auto 在 Windows 上就是 DMM）。"""
    try:
        from hiro.devices import device_name

        return device_name(env=env if env is not None else os.environ) == "dmm"
    except Exception:  # noqa: BLE001  判断不了按 DMM 算：多亮着屏幕没有坏处，锁屏会让任务停下
        return True


class _Windows:
    def __init__(self, display: bool = False):
        import ctypes

        self._set = ctypes.windll.kernel32.SetThreadExecutionState  # type: ignore[attr-defined]
        self._set.restype = ctypes.c_uint
        self._flags = ES_CONTINUOUS | ES_SYSTEM_REQUIRED | (ES_DISPLAY_REQUIRED if display else 0)

    def hold(self) -> bool:
        return bool(self._set(self._flags))

    def release(self) -> None:
        self._set(ES_CONTINUOUS)


class _Mac:
    def __init__(self):
        self._proc: subprocess.Popen | None = None

    def hold(self) -> bool:
        if self._proc is None or self._proc.poll() is not None:
            exe = shutil.which("caffeinate")
            if exe is None:
                return False
            # -w 服务进程号：服务被杀、没走到 release 时 caffeinate 也跟着结束（CodeRabbit #216）
            self._proc = subprocess.Popen([exe, "-i", "-w", str(os.getpid())], stdin=subprocess.DEVNULL,
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # fmt: skip
        return True

    def release(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            self._proc.terminate()
        self._proc = None


def _backend():
    try:
        if sys.platform == "win32":
            return _Windows(display=_needs_display())
        if sys.platform == "darwin":
            return _Mac()
    except (AttributeError, OSError) as e:  # 拿不到系统接口（测试里改了 sys.platform 之类）：不防睡眠，不影响任务
        logger.info("防睡眠用不了：%r", e)
    return None


class KeepAwake:
    """引用计数：有任务在跑或刚结束不到 grace 秒时持有。持有 / 放开都在同一个常驻线程里做（Windows 的要求）。"""

    def __init__(self, backend=None, *, grace: float = GRACE_S, clock=time.monotonic, poll: float = POLL_S):
        self._backend = backend
        self._grace, self._clock, self._poll = grace, clock, poll
        self._n = 0
        self._until = 0.0
        self._held = False
        self._cv = threading.Condition()
        self._thread: threading.Thread | None = None

    def acquire(self) -> None:
        with self._cv:
            self._n += 1
            self._ensure_thread()
            self._cv.notify()

    def release(self) -> None:
        with self._cv:
            self._n = max(0, self._n - 1)
            if self._n == 0:
                self._until = self._clock() + self._grace
            self._cv.notify()

    def wanted(self) -> bool:
        return self._n > 0 or self._clock() < self._until

    def step(self) -> None:
        """按现在要不要持有，改一次状态（常驻线程里调；测试直接调）。"""
        want = self.wanted()
        if want and not self._held:
            try:
                self._held = bool(self._backend.hold()) if self._backend else False
            except Exception as e:  # noqa: BLE001  防休眠失败不影响任务
                logger.warning("防休眠没开成：%s", e)
                self._backend = None
            if self._held:
                logger.info("任务运行中：防止系统自动睡眠")
        elif not want and self._held:
            try:
                if self._backend is not None:
                    self._backend.release()
            except Exception as e:  # noqa: BLE001
                logger.warning("放开防休眠出错：%s", e)
            self._held = False
            logger.info("任务都结束了：不再阻止系统睡眠")

    def _ensure_thread(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._loop, name="keep-awake", daemon=True)
            self._thread.start()

    def _loop(self) -> None:
        while True:
            with self._cv:
                self.step()
                if not self._held and self._n == 0 and self._clock() >= self._until:
                    self._cv.wait()  # 没事做：等下一个 acquire
                else:
                    self._cv.wait(self._poll)


_shared: KeepAwake | None = None
_lock = threading.Lock()


def shared() -> KeepAwake | None:
    """服务里共用的一个；HIRO_KEEP_AWAKE=0 或这个系统不支持时返回 None。"""
    global _shared
    if not enabled():
        return None
    with _lock:
        if _shared is None:
            b = _backend()
            if b is None:
                return None
            _shared = KeepAwake(b)
        return _shared
