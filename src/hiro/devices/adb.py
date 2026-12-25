"""MuMu / 雷电 / 真机等安卓设备：直接调 adb 命令（不经 KAA），设备统一接口的实现。

    HIRO_ADB       adb 地址 ip:port（缺省 127.0.0.1:5555；MuMu 12 一般是 127.0.0.1:16384），也可以是 USB 序列号
    HIRO_ADB_PATH  adb 可执行文件（没设时按 find_adb：MuMu 自带的 adb.exe → PATH 里的 adb）

- 截图：`adb exec-out screencap`（不压 PNG，原始 RGBA，比 `-p` 快），头 12 字节（宽、高、格式；安卓 12 起多 4 字节
  色彩空间），转成 BGR 再拉伸到逻辑分辨率。
- 点击：`input tap`。滑动：hold = 0 用 `input swipe … 毫秒`；hold > 0 用一条 shell 串起
  `input motionevent DOWN / MOVE / UP`（安卓 10 起），中间 `sleep hold`，到终点停住再松手，列表不带惯性。
  每条 input 命令要起一次进程（约 0.1 秒），所以 MOVE 只发几个点。
- 失败：设备掉线 / 找不到抛 DeviceGone（地址是 ip:port 时先 adb connect 重连一次再试）；格式不对、命令出错抛 DeviceUnavailable。
- alive()：`dumpsys window` 的 mCurrentFocus 是不是学マス的包名。
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import struct
import subprocess

import numpy as np

from .base import DeviceGone, DeviceUnavailable, LogicalScreen, settled_frame

logger = logging.getLogger(__name__)

PACKAGE = "com.bandainamcoent.idolmaster_gakuen"


def find_adb(env=None) -> str | None:
    """adb 查找规则：HIRO_ADB_PATH → MuMu 自带的 adb.exe → PATH 里的 adb；都没有返回 None。
    设备搜索（selection.discover）、ScrcpyDevice、AdbDevice 共用这一条（#414 CodeRabbit：原来只有搜索认 MuMu 自带的 adb，
    只装了 MuMu、PATH 里没有 adb 的 Windows 搜得到手机，「连接游戏」却报找不到 adb）。"""
    from . import mumu

    env = os.environ if env is None else env
    return env.get("HIRO_ADB_PATH") or mumu.bundled_adb(env) or shutil.which("adb")


DEFAULT_SERIAL = "127.0.0.1:5555"
GONE_WORDS = ("offline", "not found", "no devices", "unauthorized", "closed", "cannot connect", "failed to connect")


SCREENCAP_TIMEOUT = 8.0  # 本机模拟器截图平时约 0.2 秒（MuMu 实测）；卡住时别等满 15 秒（N289）
SCREENCAP_TIMEOUT_REMOTE = 15.0  # 真机 / 局域网 adb：高分辨率原始帧可能本来就要好几秒（#506 review），照旧 15 秒


def screencap_timeout(serial: str, env=None) -> float:
    """截图超时：HIRO_ADB_SCREENCAP_TIMEOUT → 本机模拟器（127.0.0.1 / localhost / emulator-）8 秒 → 其他 15 秒。"""
    env = env if env is not None else os.environ
    try:
        if v := env.get("HIRO_ADB_SCREENCAP_TIMEOUT"):
            return max(1.0, float(v))
    except ValueError:
        pass
    local = serial.startswith(("127.0.0.1:", "localhost:", "emulator-"))
    return SCREENCAP_TIMEOUT if local else SCREENCAP_TIMEOUT_REMOTE


class AdbTimeout(DeviceGone):
    """adb 命令超时（N289，12-08 MuMu：exec-out screencap 偶发卡满 15 秒）。是 DeviceGone：重试一次还超时就照旧交给上层。"""


def focus_package(text: str) -> str | None:
    """「mCurrentFocus=Window{… u0 包名/Activity}」→ 包名（和 hiro.loop.game_app 同一写法）。"""
    m = re.search(r"mCurrentFocus=Window\{\S+ \S+ ([\w.]+)/", text or "")
    return m.group(1) if m else None


def parse_screencap(data: bytes) -> np.ndarray:
    """`screencap` 的原始输出 → BGR。头是 宽、高、格式（小端 uint32），安卓 12 起再多一个色彩空间。"""
    if len(data) < 12:
        raise DeviceUnavailable(f"screencap 输出太短（{len(data)} 字节）")
    w, h, fmt = struct.unpack("<III", data[:12])
    n = w * h * 4
    header = len(data) - n
    if w <= 0 or h <= 0 or header not in (12, 16) or fmt not in (1, 2):  # 1 RGBA_8888，2 RGBX_8888
        raise DeviceUnavailable(f"screencap 格式不认识：{w}x{h} 格式 {fmt}，头 {header} 字节")
    rgba = np.frombuffer(data, np.uint8, count=n, offset=header).reshape(h, w, 4)
    return np.ascontiguousarray(rgba[:, :, 2::-1])  # RGBA → BGR


class AdbDevice:
    """设备统一接口：安卓设备 / 模拟器（adb）。"""

    name = "adb"

    def __init__(
        self, serial: str | None = None, *, adb: str | None = None, package: str = PACKAGE, run=None, capture=None
    ):
        self.serial = serial or os.environ.get("HIRO_ADB") or DEFAULT_SERIAL
        # 另一种截图方式（N346：MuMu 的 external_renderer_ipc）：capture.frame(上一张 adb 截图的宽高) 给 BGR 或 None；
        # None 时照旧 adb screencap。第一张、拿不到帧、宽高对不上都走 adb
        self.capture = capture
        self._adb_shape: tuple[int, ...] | None = None
        self._adb_ref = None  # 最近一张 adb 截图（缩小的）：之后的第一张 IPC 帧和它比内容，比过就清掉
        self.adb = adb or find_adb() or "adb"
        self.package = package
        self._run = run or self._subprocess  # 测试注入：run(argv, timeout) -> (returncode, stdout, stderr)
        self.screen = LogicalScreen()

    @property
    def orientation(self) -> str:
        return self.screen.orientation

    @staticmethod
    def _subprocess(argv, timeout):
        try:
            p = subprocess.run(
                argv,
                capture_output=True,
                timeout=timeout,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except FileNotFoundError as e:
            raise DeviceUnavailable(f"找不到 adb：{argv[0]}（装 platform-tools，或设 HIRO_ADB_PATH）") from e
        except subprocess.TimeoutExpired as e:
            raise AdbTimeout(f"adb 超时（{timeout}s）：{' '.join(argv[3:])}") from e
        return p.returncode, p.stdout, p.stderr

    def _networked(self) -> bool:
        return ":" in self.serial

    def _reconnect(self) -> None:
        if self._networked():
            self._run([self.adb, "connect", self.serial], 10)

    def _cmd(self, *args: str, timeout: float = 15.0, retry_timeout: bool = False) -> bytes:
        """跑一条 adb 命令；掉线时（地址是 ip:port）先 adb connect 一次再试。"""
        argv = [self.adb, "-s", self.serial, *args]
        for attempt in (0, 1):
            try:
                code, out, err = self._run(argv, timeout)
            except AdbTimeout:
                # N289（12-08 MuMu e6ea）：偶发卡死，原来直接抛、整步失败；先重连（ip:port）再试一次，还超时才交上层。
                # 只给只读命令（截图、查前台）重试：点击 / 滑动 / 打字超时不代表没送到，再发一次可能点两下（決定 等）
                if attempt == 0 and retry_timeout:
                    logger.warning(
                        "adb %s 超时，%s再试一次", " ".join(args)[:40], "重连后" if self._networked() else ""
                    )
                    self._reconnect()
                    continue
                raise
            if code == 0:
                return out
            text = (err or b"").decode("utf-8", "replace").strip().lower()
            gone = any(w in text for w in GONE_WORDS)
            if gone and attempt == 0 and self._networked():
                self._reconnect()
                continue
            if gone:
                raise DeviceGone(f"adb 设备 {self.serial} 不在了：{text[:200]}")
            raise DeviceUnavailable(f"adb {' '.join(args)[:80]} 失败（{code}）：{text[:200]}")
        raise DeviceGone(f"adb 设备 {self.serial} 重连后还是不行")

    # -- 连接
    def connect(self) -> None:
        if self._networked():
            code, out, err = self._run([self.adb, "connect", self.serial], 10)
            text = ((out or b"") + (err or b"")).decode("utf-8", "replace").lower()
            if code != 0 or ("connected" not in text and "already" not in text):
                raise DeviceUnavailable(f"adb connect {self.serial} 失败：{text.strip()[:200]}")
        code, out, err = self._run([self.adb, "-s", self.serial, "get-state"], 10)
        state = (out or b"").decode("utf-8", "replace").strip()
        if code != 0 or state != "device":
            raise DeviceUnavailable(
                f"adb 设备 {self.serial} 状态 {state or (err or b'').decode('utf-8', 'replace').strip()}"
            )
        self.screenshot()

    def close(self) -> None:
        # 不 adb disconnect：别的程序可能也在用这台设备；MuMu 截图接口的连接断开（N346 审查：原来一直不断，重开设备时句柄越积越多）
        if self.capture is not None and hasattr(self.capture, "close"):
            self.capture.close()

    def shell(self, cmd: str, *, timeout: float = 15.0) -> str:
        """可选方法（不在统一接口里）：跑一条 adb shell 命令，返回输出文本。
        只给一个调用方用：hiro.loop.game_app 的 foreground(shell) / relaunch(shell)（查前台应用、闪退后拉起游戏）。"""
        return self._cmd("shell", cmd, timeout=timeout).decode("utf-8", "replace")

    def alive(self) -> bool:
        try:
            out = self._cmd("shell", "dumpsys window | grep mCurrentFocus", retry_timeout=True)  # 只读：超时可重试
            return focus_package(out.decode("utf-8", "replace")) == self.package
        except (DeviceGone, DeviceUnavailable):
            return False

    # -- 打字（可选方法，只给编成改名用）。adb 的 input text 只认 ASCII；空格写成 %s。没在模拟器上实机试过
    def type_text(self, text: str) -> None:
        if any(not (ch.isascii() and (ch.isalnum() or ch in " ._-")) for ch in text):
            raise ValueError(f"只能打英文、数字、空格和 . _ -：{text!r}")
        self._cmd("shell", "input text " + text.replace(" ", "%s"))

    def backspace(self, n: int = 1) -> None:
        if n > 0:
            self._cmd("shell", "input keyevent " + " ".join(["67"] * n))  # KEYCODE_DEL

    # -- 截图 / 输入
    def screenshot(self) -> np.ndarray:
        """截图 → 逻辑分辨率；进 LIVE 横竖屏切换时重截（base.settled_frame）。"""
        return settled_frame(self._grab, self.screen)

    def _grab(self) -> np.ndarray:
        if self.capture is not None and (img := self.capture.frame(self._adb_shape)) is not None:
            ref, self._adb_ref = self._adb_ref, None
            from .mumu_ipc import looks_same

            if ref is None or looks_same(img, ref):
                self.capture.accept()
                return img
            self.capture.reject("和 adb 截的不是同一个画面")  # 宽高一样但不是游戏（桌面 / 换了显示，d23553b 复核 1）
        img = parse_screencap(
            self._cmd("exec-out", "screencap", timeout=screencap_timeout(self.serial), retry_timeout=True)
        )
        self._adb_shape = img.shape
        if self.capture is not None:
            from .mumu_ipc import small

            self._adb_ref = small(img)
        return img

    def _native(self, x: float, y: float) -> tuple[int, int]:
        if self.screen.native is None:
            self.screenshot()
        return self.screen.to_native(x, y)

    def tap(self, x: int, y: int) -> None:
        nx, ny = self._native(x, y)
        self._cmd("shell", f"input tap {nx} {ny}")

    def swipe(self, x1: int, y1: int, x2: int, y2: int, *, duration: float = 0.3, hold: float = 0.0) -> None:
        a1, b1 = self._native(x1, y1)
        a2, b2 = self.screen.to_native(x2, y2)
        duration = duration if duration and duration > 0 else 0.3
        if hold <= 0:
            self._cmd("shell", f"input swipe {a1} {b1} {a2} {b2} {max(1, round(duration * 1000))}")
            return
        steps = max(2, min(8, round(duration / 0.1)))
        parts = [f"input motionevent DOWN {a1} {b1}"]
        for i in range(1, steps + 1):
            t = i / steps
            parts.append(f"input motionevent MOVE {round(a1 + (a2 - a1) * t)} {round(b1 + (b2 - b1) * t)}")
        parts += [f"sleep {hold:.2f}", f"input motionevent MOVE {a2} {b2}", f"input motionevent UP {a2} {b2}"]
        self._cmd("shell", "; ".join(parts), timeout=15.0 + duration + hold)
