"""基于 scrcpy-server（5.0.1）的 Android 低延迟虚拟屏 / 主屏设备后端。

    HIRO_DEVICE             scrcpy
    HIRO_ADB                设备序列号或 ip:port（仅连一台在线设备时可省略）
    HIRO_ADB_PATH           adb 可执行文件（没设时按 adb.find_adb：MuMu 自带的 adb.exe → PATH 中的 adb）
    HIRO_SCRCPY_SERVER      scrcpy-server-v5.0.1 路径（缺省 cache/scrcpy/scrcpy-server-v5.0.1）
    HIRO_SCRCPY_DISPLAY     virtual（缺省，创建独立虚拟屏）/ main（主屏 0）/ <数字显示 ID>
    HIRO_SCRCPY_NEW_DISPLAY 虚拟屏参数（缺省 720x1280/320）
    HIRO_SCRCPY_CODEC       视频编码（缺省 h265；可选 h264）
    HIRO_SCRCPY_BITRATE     视频码率 bps（缺省 16000000）
    HIRO_SCRCPY_FPS         最大帧率（缺省 30）
    HIRO_SCRCPY_START_APP   虚拟屏连接后自动启动游戏（缺省 1；设 0 关闭）
    HIRO_SCRCPY_WAKE        连接前唤醒设备并保持亮屏（缺省 1；设 0 关闭）
    HIRO_SCRCPY_EMULATOR_OK 认成模拟器也照样开虚拟屏（缺省不开；N294，见 emulator_reason）

工作方式：
- 通过 `adb push` 把官方 scrcpy-server 推到 `/data/local/tmp/scrcpy-server.jar`，用 `app_process` 启动；
- 视频流默认走 H.265（高码率）+ PyAV 后台解码，screenshot() 直接读取内存最新帧（< 1 ms），不依赖 `screencap -d`；
- 点击 / 滑动 / 输入走持久 control socket，避免逐次拉起 `adb shell input`。
"""

from __future__ import annotations

import argparse
import contextlib
import logging
import os
import re
import secrets
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np

from .adb import find_adb
from .base import PORTRAIT, DeviceError, DeviceGone, DeviceUnavailable, LogicalScreen, settled_frame

logger = logging.getLogger(__name__)

PACKAGE = "com.bandainamcoent.idolmaster_gakuen"
SCRCPY_VERSION = "5.0.1"
REMOTE_SERVER = "/data/local/tmp/scrcpy-server.jar"
DEFAULT_NEW_DISPLAY = f"{PORTRAIT[0]}x{PORTRAIT[1]}/320"
DEFAULT_CODEC = "h265"
DEFAULT_BITRATE = 16_000_000
DEFAULT_FPS = 30
POINTER_ID_VIRTUAL_FINGER = -2
CODEC_H264 = 0x68323634
CODEC_H265 = 0x68323635
_CODECS: dict[str, tuple[int, str]] = {
    "h265": (CODEC_H265, "hevc"),
    "h264": (CODEC_H264, "h264"),
}
_CODEC_ALIASES = {"hevc": "h265", "avc": "h264"}
_CODEC_BY_ID = dict(_CODECS.values())

# scrcpy v5.0.1 Streamer / ControlMessage 常量
_PACKET_FLAG_SESSION = 1 << 63
_PACKET_FLAG_CONFIG = 1 << 62
_TYPE_INJECT_KEYCODE = 0
_TYPE_INJECT_TEXT = 1
_TYPE_INJECT_TOUCH = 2
_TYPE_SET_DISPLAY_POWER = 10
_TYPE_START_APP = 16
_ACTION_DOWN = 0
_ACTION_UP = 1
_ACTION_MOVE = 2
_KEYCODE_DEL = 67
_KEYCODE_ENTER = 66
_KEYCODE_WAKEUP = 224


def parse_online_devices(text: str) -> list[str]:
    """解析 `adb devices` 输出中状态为 device 的序列号列表（兼容 USB 与无线调试）。"""
    out = []
    for line in text.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and parts[1] == "device":
            out.append(parts[0])
    return out


# N294（12-09 Windows MuMu 12 实例 2，A/B 实测）：scrcpy 虚拟屏在 MuMu 上整屏白图，扫描全失败；虚拟屏模式开头会
# force-stop 游戏再拉到虚拟屏，结束又 force-stop，主屏只剩安卓桌面。模拟器一律不开虚拟屏，提示改用 HIRO_DEVICE=mumu / adb。
EMULATOR_OK_ENV = "HIRO_SCRCPY_EMULATOR_OK"
# 模拟器的 adb 都在本机端口（MuMu 16384+32·N / 7555、雷电、夜神…）
_LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1", "[::1]")
# 模拟器自有属性前缀：MuMu / BlueStacks / 雷电 / 夜神 / 逍遥
_EMU_PROP_PREFIXES = ("nemud.", "ro.mumu", "mumu.", "bst.", "ro.ld.", "ro.nox", "ro.memu")
_EMU_HARDWARE = ("goldfish", "ranchu", "vbox86", "nox", "ttvm_x86", "android_x86")
_EMU_WORDS = ("mumu", "netease", "bluestacks", "ldplayer", "leidian", "genymotion", "sdk_gphone", "nox", "memu")
_EMU_PROP_KEYS = ("ro.product.brand", "ro.product.manufacturer", "ro.product.model", "ro.product.name",
                  "ro.product.device", "ro.build.product", "ro.build.flavor")  # fmt: skip
_GETPROP_LINE = re.compile(r"^\[([^\]]+)\]:\s*\[(.*)\]\s*$")


def parse_getprop(text: str) -> dict[str, str]:
    """`adb shell getprop` 的「[key]: [value]」输出 → dict。"""
    return {m.group(1): m.group(2) for line in text.splitlines() if (m := _GETPROP_LINE.match(line.strip()))}


def emulator_reason(serial: str, props: dict[str, str] | None = None) -> str | None:
    """像安卓模拟器就返回依据（给人看的一句），真机返回 None。先看 adb 序列号（emulator-N / 本机地址:端口），
    再看系统属性（qemu 标记、模拟器自有属性前缀、硬件名、品牌 / 型号里的模拟器名字）。"""
    s = (serial or "").strip().lower()
    if re.fullmatch(r"emulator-\d+", s):
        return f"adb 序列号 {serial}"
    if ":" in s and s.rsplit(":", 1)[0] in _LOCAL_HOSTS:
        return f"adb 地址是本机 {serial}"
    props = props or {}
    for key in ("ro.kernel.qemu", "ro.boot.qemu"):
        if props.get(key, "").strip() == "1":
            return f"{key}=1"
    if key := next((k for k in props if k.lower().startswith(_EMU_PROP_PREFIXES)), None):
        return f"系统属性 {key}"
    # MuMu 12（12-09 实机 getprop）把自己装成华为 DCO-AL00，没有 qemu / mumu 字样；露馅的是虚拟化平台和 x86 CPU（带 ARM 转译）
    if hv := props.get("ro.build.hv.platform", "").strip():
        return f"ro.build.hv.platform={hv}"
    if (abi := props.get("ro.product.cpu.abi", "").strip().lower()).startswith("x86"):
        return f"ro.product.cpu.abi={abi}（x86 安卓基本都是模拟器）"
    if (hw := props.get("ro.hardware", "").strip().lower()) in _EMU_HARDWARE:
        return f"ro.hardware={hw}"
    for key in _EMU_PROP_KEYS:
        v = props.get(key, "").lower()
        if any(re.search(rf"(?<![a-z]){w}(?![a-z])", v) for w in _EMU_WORDS):
            return f"{key}={props[key]}"
    return None


_EMU_SEEN: dict[tuple[str, str], str | None] = {}  # (adb, 序列号) → 读属性后的判定


def emulator_ok(env=None) -> bool:
    """设了 HIRO_SCRCPY_EMULATOR_OK=1：认成模拟器也照样开虚拟屏。"""
    on = ("1", "true", "yes", "on")
    return any((src.get(EMULATOR_OK_ENV) or "").strip().lower() in on for src in (os.environ, env or {}))


class EmulatorUnsupported(DeviceUnavailable):
    """认成安卓模拟器：scrcpy 虚拟屏不开（N294）。"""


def emulator_message(why: str) -> str:
    return (
        f"这台像是安卓模拟器（{why}）：scrcpy 虚拟屏在模拟器上是白屏（MuMu 实测），还会把游戏关掉挪走，所以不开。"
        "MuMu 请改用 HIRO_DEVICE=mumu，雷电用 HIRO_DEVICE=leidian，其它模拟器用 HIRO_DEVICE=adb；"
        f"确定是真机（比如经本机端口转发连的手机）可设 {EMULATOR_OK_ENV}=1"
    )


def default_server_path() -> Path:
    return Path(__file__).resolve().parents[3] / "cache" / "scrcpy" / f"scrcpy-server-v{SCRCPY_VERSION}"


def resolve_server_path(explicit: str | Path | None = None, env=None) -> Path:
    env = os.environ if env is None else env
    raw = explicit or env.get("HIRO_SCRCPY_SERVER")
    if raw:
        p = Path(raw)
        if p.is_file():
            return p
        raise DeviceUnavailable(f"找不到指定的 scrcpy-server：{p}")
    cached = default_server_path()
    if cached.is_file():
        return cached
    raise DeviceUnavailable(
        f"缺少 {cached.name}：请先运行 python tools/assets/scrcpy_server.py，或通过 HIRO_SCRCPY_SERVER 指定路径"
    )


def pack_touch(
    action: int, x: int, y: int, width: int, height: int, *, pointer_id: int = POINTER_ID_VIRTUAL_FINGER
) -> bytes:
    pressure = 0xFFFF if action in (_ACTION_DOWN, _ACTION_MOVE) else 0
    return struct.pack(">BBqiiHHHII", _TYPE_INJECT_TOUCH, action, pointer_id, x, y, width, height, pressure, 0, 0)


def pack_keycode(action: int, keycode: int, *, repeat: int = 0, meta_state: int = 0) -> bytes:
    return struct.pack(">BBIII", _TYPE_INJECT_KEYCODE, action, keycode, repeat, meta_state)


def pack_text(text: str) -> bytes:
    data = text.encode("utf-8")
    return struct.pack(">BI", _TYPE_INJECT_TEXT, len(data)) + data


def pack_display_power(on: bool) -> bytes:
    return struct.pack(">BB", _TYPE_SET_DISPLAY_POWER, 1 if on else 0)


def pack_start_app(package: str) -> bytes:
    data = package.encode("utf-8")
    if len(data) > 255:
        raise ValueError(f"应用包名过长：{package!r}")
    return struct.pack(">BB", _TYPE_START_APP, len(data)) + data


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise EOFError("scrcpy 视频流已断开")
        buf.extend(chunk)
    return bytes(buf)


def _normalize_codec(raw: str) -> str:
    key = raw.strip().lower()
    name = _CODEC_ALIASES.get(key, key)
    if name not in _CODECS:
        raise DeviceUnavailable(f"HIRO_SCRCPY_CODEC 不支持：{raw!r}（可选 h265 / h264）")
    return name


def _import_av():
    try:
        import av  # pyright: ignore[reportMissingImports]
    except ImportError as exc:
        raise DeviceUnavailable(
            "HIRO_DEVICE=scrcpy 需要 PyAV：请先运行 pip install av（或 uv pip install av）"
        ) from exc
    return av


def _create_decoder(av, pyav_codec: str):
    decoder = av.CodecContext.create(pyav_codec, "r")
    with contextlib.suppress(AttributeError):
        decoder.flags |= av.codec.context.Flags.low_delay
    return decoder


def scrcpy_displays(text: str) -> set[int]:
    return {int(i) for i in re.findall(r'DisplayInfo\{\s*"scrcpy",\s*displayId\s+(\d+)', text)}


def package_root_tasks(text: str, package: str) -> list[tuple[int, int]]:
    """am stack list 的 RootTaskInfo：只选精确包名所属的根任务。"""
    out = []
    blocks = re.split(r"(?m)^(?=(?:RootTask id=|Stack id=|stackId=))", text)
    for block in blocks:
        root = re.match(r"(?:RootTask id=|Stack id=|stackId=)(\d+)", block)
        display = re.search(r"\bdisplayId[= ]+(\d+)", block)
        if root and display and re.search(r"(?<![\w.])" + re.escape(package) + r"(?=/|[\s}]|$)", block):
            out.append((int(root[1]), int(display[1])))
    return out


class ScrcpyDevice:
    """设备统一接口：基于 scrcpy-server 5.0.1 的低延迟虚拟屏 / 主屏 Android 后端。"""

    name = "scrcpy"

    def __init__(
        self,
        serial: str | None = None,
        *,
        adb: str | None = None,
        server_path: str | Path | None = None,
        display: str | None = None,
        new_display: str | None = None,
        codec: str | None = None,
        bitrate: int | None = None,
        max_fps: int | None = None,
        package: str = PACKAGE,
        wake: bool | None = None,
        start_app: bool | None = None,
        run=None,
        popen=None,
        _direct: bool = False,
    ):
        env = os.environ
        self.serial = (serial or env.get("HIRO_ADB") or "").strip()
        self.adb = adb or find_adb(env) or "adb"  # 和设备搜索同一条查找规则（#414）
        self._server_path_arg = server_path
        self.display_mode = (display or env.get("HIRO_SCRCPY_DISPLAY") or "virtual").strip().lower()
        self.new_display = (new_display or env.get("HIRO_SCRCPY_NEW_DISPLAY") or DEFAULT_NEW_DISPLAY).strip()
        raw_codec = codec or env.get("HIRO_SCRCPY_CODEC") or DEFAULT_CODEC
        self.codec = _CODEC_ALIASES.get(raw_codec.strip().lower(), raw_codec.strip().lower())
        self.bitrate = int(bitrate if bitrate is not None else (env.get("HIRO_SCRCPY_BITRATE") or DEFAULT_BITRATE))
        self.max_fps = int(max_fps if max_fps is not None else (env.get("HIRO_SCRCPY_FPS") or DEFAULT_FPS))
        self.package = package
        self.wake = (env.get("HIRO_SCRCPY_WAKE", "1").strip() != "0") if wake is None else wake
        self.auto_start_app = (env.get("HIRO_SCRCPY_START_APP", "1").strip() != "0") if start_app is None else start_app
        self._run = run or self._subprocess
        self._popen = popen or subprocess.Popen
        self._direct = _direct or (run is not None) or (popen is not None)
        self.screen = LogicalScreen()

        self._client = None
        self.display_id: int | None = None
        self._proc: subprocess.Popen | None = None
        self._local_port: int | None = None
        self._video_sock: socket.socket | None = None
        self._control_sock: socket.socket | None = None
        self._control_lock = threading.Lock()
        self._frame_cond = threading.Condition()
        self._latest_frame: np.ndarray | None = None
        self._frame_seq = 0
        self._video_size: tuple[int, int] | None = None
        self._stream_error: BaseException | None = None
        self._session_ready = threading.Event()
        self._stop = threading.Event()
        self._reader_thread: threading.Thread | None = None

    @property
    def virtual(self) -> bool:
        return self.display_mode == "virtual"

    @property
    def orientation(self) -> str:
        return self.screen.orientation

    @staticmethod
    def _subprocess(argv: list[str], timeout: float) -> tuple[int, bytes, bytes]:
        try:
            p = subprocess.run(
                argv,
                capture_output=True,
                timeout=timeout,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except FileNotFoundError as exc:
            raise DeviceUnavailable(f"找不到 adb：{argv[0]}（装 platform-tools，或设 HIRO_ADB_PATH）") from exc
        except subprocess.TimeoutExpired as exc:
            raise DeviceGone(f"adb 超时（{timeout}s）：{' '.join(argv[3:])}") from exc
        return p.returncode, p.stdout, p.stderr

    def _adb(self, *args: str, timeout: float = 15.0) -> bytes:
        if not self.serial:
            raise DeviceUnavailable("尚未选择 Android 设备")
        code, out, err = self._run([self.adb, "-s", self.serial, *args], timeout)
        if code != 0:
            msg = (err or out or b"").decode("utf-8", "replace").strip()[:200]
            raise DeviceUnavailable(f"adb {' '.join(args)[:80]} 失败（{code}）：{msg}")
        return out

    def _select_device(self) -> None:
        if not self.serial:
            code, out, _ = self._run([self.adb, "devices"], 10.0)
            online = parse_online_devices(out.decode("utf-8", "replace")) if code == 0 else []
            if len(online) != 1:
                raise DeviceUnavailable("请连接并授权一台安卓设备；连接多台时请用 HIRO_ADB 指定序列号")
            self.serial = online[0]
        if ":" in self.serial:
            code, out, err = self._run([self.adb, "connect", self.serial], 10.0)
            text = ((out or b"") + (err or b"")).decode("utf-8", "replace").lower()
            if code != 0 or ("connected" not in text and "already" not in text):
                raise DeviceUnavailable(f"adb connect {self.serial} 失败：{text.strip()[:200]}")
        code, out, err = self._run([self.adb, "-s", self.serial, "get-state"], 10.0)
        state = (out or b"").decode("utf-8", "replace").strip()
        if code != 0 or state != "device":
            raise DeviceUnavailable(
                f"adb 设备 {self.serial} 状态 {state or (err or b'').decode('utf-8', 'replace').strip()}"
            )

    def validate_stream_config(self) -> None:
        """检查本机可验证的串流配置，不连接设备。"""
        _normalize_codec(self.codec)
        if self.virtual:
            if not re.fullmatch(r"\d+x\d+(?:/\d+)?", self.new_display):
                raise DeviceUnavailable(
                    f"HIRO_SCRCPY_NEW_DISPLAY 格式应为 宽x高/DPI（如 {DEFAULT_NEW_DISPLAY}）：{self.new_display!r}"
                )
        elif self.display_mode != "main" and not self.display_mode.isdigit():
            raise DeviceUnavailable(
                f"HIRO_SCRCPY_DISPLAY 不认识：{self.display_mode!r}（可选 virtual / main / 数字 ID）"
            )

    def check_emulator(self, serial: str | None = None, env=None) -> None:
        """虚拟屏模式下认成模拟器就抛 EmulatorUnsupported（N294），在推 server、唤醒、force-stop 游戏之前调用，什么都不动。
        serial 缺省用 self.serial；读系统属性失败当真机（不拦）。主屏 / 指定显示 ID 模式不拦（不挪游戏）。
        同一进程里同一台设备只读一次属性（_EMU_SEEN），会话复用时不每次多跑 adb。"""
        serial = (serial if serial is not None else self.serial).strip()
        if not self.virtual or not serial or emulator_ok(env):
            return
        why = emulator_reason(serial)
        if why is None:
            key = (self.adb, serial)
            if key in _EMU_SEEN:
                why = _EMU_SEEN[key]
            else:
                props: dict[str, str] | None = None
                with contextlib.suppress(DeviceError, OSError):
                    code, out, _ = self._run([self.adb, "-s", serial, "shell", "getprop"], 5.0)
                    if code == 0:
                        props = parse_getprop((out or b"").decode("utf-8", "replace"))
                why = emulator_reason(serial, props)
                if props:  # 读到了才记；读失败下次再试
                    _EMU_SEEN[key] = why
        if why is not None:
            raise EmulatorUnsupported(emulator_message(why))

    def _server_args(self, scid: str) -> list[str]:
        args = [
            f"CLASSPATH={REMOTE_SERVER}",
            "app_process",
            "/",
            "com.genymobile.scrcpy.Server",
            SCRCPY_VERSION,
            f"scid={scid}",
            "tunnel_forward=true",
            "video=true",
            "audio=false",
            "control=true",
            f"video_codec={self.codec}",
            f"video_bit_rate={self.bitrate}",
            f"max_fps={self.max_fps}",
            "send_device_meta=false",
            "send_dummy_byte=true",
            "send_stream_meta=true",
            "send_frame_meta=true",
            "clipboard_autosync=false",
            f"power_on={'true' if self.wake else 'false'}",
            f"stay_awake={'true' if self.wake else 'false'}",
            "log_level=warn",
        ]
        if self.virtual:
            # 串流断开释放虚拟屏时，让 Android 把任务移回主屏，不销毁任务。
            args.extend((f"new_display={self.new_display}", "display_ime_policy=hide", "vd_destroy_content=false"))
        else:
            args.append("display_id=0" if self.display_mode == "main" else f"display_id={self.display_mode}")
        return args

    def wake_device(self) -> None:
        """温和唤醒处于息屏或休眠状态的 Android 设备（含平板）。"""
        with contextlib.suppress(DeviceUnavailable, DeviceGone):
            self._adb("shell", "input", "keyevent", str(_KEYCODE_WAKEUP), timeout=8.0)

    def close_app(self) -> None:
        """关闭目标应用（am force-stop），通常在关闭虚拟屏前调用。"""
        if self.serial and self.package:
            self._adb("shell", "am", "force-stop", self.package, timeout=10.0)

    def connect(self) -> None:
        if self._client is not None or self._video_sock is not None:
            return
        if not self._direct:
            from .scrcpy_session import connect_client

            client = connect_client(
                serial=self.serial,
                adb=self.adb,
                server_path=self._server_path_arg,
                display=self.display_mode,
                new_display=self.new_display,
                codec=self.codec,
                bitrate=self.bitrate,
                max_fps=self.max_fps,
                package=self.package,
                wake=self.wake,
                start_app=self.auto_start_app,
            )
            self._client = client
            self.serial = client.serial
            self.display_mode = client.display_mode
            self.codec = client.codec
            try:
                self.screenshot()
            except Exception:
                self.close()
                raise
            return
        self._connect_stream(start_app=self.auto_start_app)

    def reconnect_stream(self) -> None:
        """Hub 重建直连视频和控制通道，不启动或强停游戏。"""
        self._close_stream()
        self._connect_stream(start_app=False)

    def _connect_stream(self, *, start_app: bool) -> None:
        self.validate_stream_config()
        self._select_device()
        self.check_emulator()  # N294：模拟器不开虚拟屏；在唤醒 / 推 server / force-stop 游戏之前
        server_path = resolve_server_path(self._server_path_arg)
        scid = f"{secrets.randbits(31):08x}"
        server_args = self._server_args(scid)
        av = _import_av()
        decoder = _create_decoder(av, _CODECS[self.codec][1])
        if self.wake:
            self.wake_device()
        self.display_id = None
        # 虚拟屏：起 server 前记下已有的屏，之后多出来的那块就是这次的虚拟屏。重连（start_app=False）也要认，
        # 否则 display_id 一直空着，之后「连接游戏」的 prepare_app 报「虚拟屏尚未建立」（#414 CodeRabbit）
        previous_displays = self._display_ids() if self.virtual and self.package else set()
        self._adb("push", str(server_path), REMOTE_SERVER, timeout=30.0)
        try:
            self._local_port = int(
                self._adb("forward", "tcp:0", f"localabstract:scrcpy_{scid}").decode("ascii").strip()
            )
            cmd = [self.adb, "-s", self.serial, "shell", *server_args]
            self._proc = self._popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self._video_sock, self._control_sock = self._open_sockets(self._local_port)
            if self.wake:
                self._send_control(pack_display_power(True))
            self._stop.clear()
            self._session_ready.clear()
            self._stream_error = None
            self._reader_thread = threading.Thread(
                target=self._video_loop, args=(av, decoder), name="scrcpy-video", daemon=True
            )
            self._reader_thread.start()
            # 先确认虚拟屏已创建，再启动或复用游戏
            ready = self._session_ready.wait(timeout=5.0)
            if self._stream_error is not None:
                err = self._stream_error
                raise err if isinstance(err, DeviceError) else DeviceUnavailable(f"scrcpy 视频流启动失败：{err}")
            if not ready:
                raise DeviceUnavailable("scrcpy 虚拟屏视频流启动超时（未收到首个 SESSION）")
            if self.virtual and self.package:
                if start_app:
                    self._prepare_game(previous_displays)
                else:
                    self._identify_display(previous_displays)  # 重连：只认屏，不启动 / 迁移游戏
            self._wait_first_frame(timeout=15.0)
            self.screenshot()
        except Exception:
            self._close_stream()
            raise

    def _display_ids(self) -> set[int]:
        return scrcpy_displays(self._adb("shell", "dumpsys", "display").decode("utf-8", "replace"))

    def _game_tasks(self) -> list[tuple[int, int]]:
        # Unity 通知广播可以在没有游戏界面时拉起同包进程：是否占屏以 Activity 任务为准。
        text = self._adb("shell", "am", "stack", "list").decode("utf-8", "replace")
        return package_root_tasks(text, self.package)

    def _identify_display(self, previous_displays: set[int]) -> None:
        """重连后认出新建的虚拟屏（不点不启动）；认不出只记日志，display_id 留空（prepare_app 会照常说明）。"""
        displays = self._display_ids() - previous_displays
        if len(displays) == 1:
            self.display_id = displays.pop()
        else:
            logger.warning("scrcpy 重连后没认出新建的虚拟屏（新增 %d 块）：之后「连接游戏」要重建虚拟屏", len(displays))

    def _prepare_game(self, previous_displays: set[int]) -> None:
        displays = self._display_ids() - previous_displays
        if len(displays) != 1:
            raise DeviceUnavailable("未能确认新建的 scrcpy 虚拟屏")
        self.display_id = displays.pop()
        self.prepare_app()

    def prepare_app(self) -> None:
        """在当前虚拟屏内启动或复用游戏；游戏在其他屏运行时需先由桌面确认重建。"""
        target = self.display_id
        if target is None:
            raise DeviceUnavailable("scrcpy 虚拟屏尚未建立")
        tasks = self._game_tasks()
        if tasks and any(display != target for _, display in tasks):
            raise DeviceUnavailable("检测到已有游戏，建议在虚拟屏重建游戏；请先在助手中确认")
        if not tasks:
            self._send_control(pack_start_app(self.package))
        deadline = time.monotonic() + 15
        while True:
            current = self._game_tasks()
            if current and all(display == target for _, display in current):
                return
            if time.monotonic() >= deadline:
                raise DeviceUnavailable(f"等待游戏进入虚拟屏（display {target}）超时")
            time.sleep(0.2)

    def _open_sockets(self, port: int, timeout: float = 10.0) -> tuple[socket.socket, socket.socket]:
        deadline = time.monotonic() + timeout
        last_err: BaseException | None = None
        while time.monotonic() < deadline:
            if self._proc is not None and self._proc.poll() is not None:
                out = ""
                if self._proc.stdout is not None:
                    out = self._proc.stdout.read().decode("utf-8", "replace").strip()[:300]
                raise DeviceUnavailable(f"scrcpy-server 提前退出（{self._proc.returncode}）：{out}")
            video = None
            try:
                video = socket.create_connection(("127.0.0.1", port), timeout=2.0)
                video.settimeout(2.0)
                dummy = video.recv(1)
                if len(dummy) != 1:
                    video.close()
                    time.sleep(0.05)
                    continue
                video.settimeout(10.0)
                control = socket.create_connection(("127.0.0.1", port), timeout=3.0)
                control.settimeout(10.0)
                return video, control
            except OSError as exc:
                last_err = exc
                if video is not None:
                    with contextlib.suppress(OSError):
                        video.close()
                time.sleep(0.05)
        raise DeviceUnavailable(f"无法连接 scrcpy-server 本地转发端口 {port}：{last_err}")

    def _video_loop(self, av, decoder) -> None:
        sock = self._video_sock
        assert sock is not None
        try:
            codec_id = struct.unpack(">I", _recv_exact(sock, 4))[0]
            pyav_codec = _CODEC_BY_ID.get(codec_id)
            if pyav_codec is None:
                raise DeviceUnavailable(f"不支持的 scrcpy 视频流编码（codec_id=0x{codec_id:08x}）")
            if decoder.name != pyav_codec:
                decoder = _create_decoder(av, pyav_codec)
            sock.settimeout(None)
            pending_config = b""
            while not self._stop.is_set():
                header = _recv_exact(sock, 12)
                pts_and_flags, size = struct.unpack(">QI", header)
                if pts_and_flags & _PACKET_FLAG_SESSION:
                    _flags, width, height = struct.unpack(">III", header)
                    with self._frame_cond:
                        self._video_size = (width, height)
                    decoder = _create_decoder(av, pyav_codec)
                    self._session_ready.set()
                    pending_config = b""
                    continue
                if not self.virtual:
                    self._session_ready.set()
                payload = _recv_exact(sock, size)
                if pts_and_flags & _PACKET_FLAG_CONFIG:
                    pending_config += payload
                    continue
                data = pending_config + payload
                pending_config = b""
                frames = decoder.decode(av.Packet(data))
                if not frames:
                    continue
                bgr = frames[-1].to_ndarray(format="bgr24")
                with self._frame_cond:
                    self._latest_frame = bgr
                    self._video_size = (int(bgr.shape[1]), int(bgr.shape[0]))
                    self._frame_seq += 1
                    self._frame_cond.notify_all()
        except BaseException as exc:  # noqa: BLE001
            if not self._stop.is_set():
                with self._frame_cond:
                    self._stream_error = exc
                    self._frame_cond.notify_all()
            self._session_ready.set()

    def _wait_first_frame(self, timeout: float = 15.0) -> None:
        deadline = time.monotonic() + timeout
        with self._frame_cond:
            while self._latest_frame is None and self._stream_error is None:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise DeviceUnavailable("scrcpy 虚拟屏未输出画面（请确认设备已解锁且游戏已启动）")
                self._frame_cond.wait(timeout=min(0.2, left))
            if self._stream_error is not None:
                raise DeviceGone(f"scrcpy 视频流中断：{self._stream_error}") from self._stream_error

    def _send_control(self, data: bytes) -> None:
        sock = self._control_sock
        if sock is None:
            raise DeviceUnavailable("尚未连接 scrcpy 控制通道")
        try:
            with self._control_lock:
                sock.sendall(data)
        except OSError as exc:
            raise DeviceGone(f"scrcpy 控制通道断开：{exc}") from exc

    def _grab_raw(self) -> np.ndarray:
        if self._client is not None:
            h, w, blob = self._client.shot()
            self._frame_seq = self._client.frame_seq
            return np.frombuffer(blob, np.uint8).reshape(h, w, 3).copy()
        with self._frame_cond:
            if self._stream_error is not None:
                raise DeviceGone(f"scrcpy 视频流已断开：{self._stream_error}") from self._stream_error
            if self._latest_frame is None:
                raise DeviceUnavailable("尚未收到 scrcpy 视频帧")
            return self._latest_frame.copy()

    def screenshot(self) -> np.ndarray:
        """从内存视频流取最新帧并映射到逻辑分辨率（720×1280 竖屏 / 1280×720 横屏）。"""
        return settled_frame(self._grab_raw, self.screen)

    def _target_coords(self, x: float, y: float) -> tuple[int, int, int, int]:
        if self.screen.native is None:
            self.screenshot()
        native = self.screen.native
        assert native is not None
        with self._frame_cond:
            live_size = self._video_size
        if live_size is not None and (live_size[0] > live_size[1]) != (native[0] > native[1]):
            # 连接仍正常，只是旧帧的坐标已失效；让主循环重新截图，不按设备断线结束任务。
            raise ValueError("设备横竖屏刚刚切换，请重新截图定位后再操作")
        nx, ny = self.screen.to_native(x, y)
        return nx, ny, native[0], native[1]

    def tap(self, x: int, y: int) -> None:
        if self._client is not None:
            self._client.tap(x, y)
            return
        nx, ny, w, h = self._target_coords(x, y)
        self._send_control(pack_touch(_ACTION_DOWN, nx, ny, w, h))
        time.sleep(0.02)
        self._send_control(pack_touch(_ACTION_UP, nx, ny, w, h))

    def swipe(self, x1: int, y1: int, x2: int, y2: int, *, duration: float = 0.3, hold: float = 0.0) -> None:
        if self._client is not None:
            self._client.swipe(x1, y1, x2, y2, duration=duration, hold=hold)
            return
        a1, b1, w, h = self._target_coords(x1, y1)
        a2, b2 = self.screen.to_native(x2, y2)
        duration = duration if duration and duration > 0 else 0.3
        self._send_control(pack_touch(_ACTION_DOWN, a1, b1, w, h))
        try:
            start = time.perf_counter()
            end = start + duration
            while (now := time.perf_counter()) < end:
                t = min(1.0, (now - start) / duration)
                mx = round(a1 + (a2 - a1) * t)
                my = round(b1 + (b2 - b1) * t)
                self._send_control(pack_touch(_ACTION_MOVE, mx, my, w, h))
                left = end - time.perf_counter()
                if left > 0:
                    time.sleep(min(0.016, left))
            self._send_control(pack_touch(_ACTION_MOVE, a2, b2, w, h))
            if hold > 0:
                time.sleep(hold)
        finally:
            self._send_control(pack_touch(_ACTION_UP, a2, b2, w, h))

    def type_text(self, text: str) -> None:
        if self._client is not None:
            self._client.type_text(text)
            return
        if any(not (ch.isascii() and (ch.isalnum() or ch in " ._-")) for ch in text):
            raise ValueError(f"只能打英文、数字、空格和 . _ -：{text!r}")
        self._send_control(pack_text(text))

    def backspace(self, n: int = 1) -> None:
        if self._client is not None:
            self._client.backspace(n)
            return
        for _ in range(max(0, n)):
            self._send_control(pack_keycode(_ACTION_DOWN, _KEYCODE_DEL))
            self._send_control(pack_keycode(_ACTION_UP, _KEYCODE_DEL))

    def finish_text_input(self) -> None:
        if self._client is not None:
            self._client.finish_text_input()
            return
        self._send_control(pack_keycode(_ACTION_DOWN, _KEYCODE_ENTER))
        self._send_control(pack_keycode(_ACTION_UP, _KEYCODE_ENTER))

    def alive(self) -> bool:
        if self._client is not None:
            return self._client.alive()
        if self._stream_error is not None or self._video_sock is None or self._latest_frame is None:
            return False
        return self._proc is None or self._proc.poll() is None

    def close(self) -> None:
        if self._client is not None:
            client, self._client = self._client, None
            client.close()
            return
        self._close_stream()

    def _close_stream(self) -> None:
        self._stop.set()
        self._session_ready.set()
        for sock_attr in ("_control_sock", "_video_sock"):
            sock = getattr(self, sock_attr)
            if sock is not None:
                setattr(self, sock_attr, None)
                with contextlib.suppress(OSError):
                    sock.shutdown(socket.SHUT_RDWR)
                with contextlib.suppress(OSError):
                    sock.close()
        if self._reader_thread is not None:
            self._reader_thread.join(timeout=2.0)
            self._reader_thread = None
        if self._proc is not None:
            proc = self._proc
            self._proc = None
            with contextlib.suppress(Exception):
                proc.terminate()
                proc.wait(timeout=3.0)
            if proc.poll() is None:
                with contextlib.suppress(Exception):
                    proc.kill()
                    proc.wait(timeout=2.0)
            if proc.stdout is not None:
                proc.stdout.close()
        if self._local_port is not None:
            port = self._local_port
            self._local_port = None
            with contextlib.suppress(Exception):
                self._adb("forward", "--remove", f"tcp:{port}", timeout=5.0)
        with self._frame_cond:
            self._latest_frame = None
            self._video_size = None
            self._frame_cond.notify_all()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="测试 scrcpy 虚拟屏连接、唤醒、单会话复用与截图耗时")
    ap.add_argument("--probe", action="store_true", help="连接、抓 5 帧测速并退出")
    ap.add_argument("--out", type=Path, default=None, help="可选：保存最后一张逻辑帧 PNG")
    ap.add_argument("--display", default=None, help="virtual / main / <display_id>")
    ap.add_argument("--codec", default=None, help="h265（缺省）/ h264")
    ap.add_argument("--wait", type=float, default=0.0, help="连接后等待秒数再采样与存图（虚拟屏首次启动游戏建议 8-15）")
    ap.add_argument("--session", choices=("start", "stop", "status"), default=None, help="显式管理持久化 scrcpy 单会话")
    ap.add_argument("--close-session", action="store_true", help="关闭当前活跃的 scrcpy 会话（默认先关应用再关虚拟屏）")
    ap.add_argument("--no-close-app", action="store_true", help="与 --close-session 配合：跳过关应用，仅关闭虚拟屏")
    ap.add_argument("--serve", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--session-file", type=Path, default=None, help=argparse.SUPPRESS)
    ap.add_argument("--package", default=PACKAGE, help=argparse.SUPPRESS)
    ap.add_argument("--pin", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--owner-pid", type=int, default=None, help=argparse.SUPPRESS)
    ap.add_argument("--persistent", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)

    if args.serve:
        from .scrcpy_session import ScrcpySessionHub, default_session_file

        dev = ScrcpyDevice(display=args.display, codec=args.codec, package=args.package, _direct=True)
        sf = args.session_file or default_session_file(
            display_mode=dev.display_mode, new_display=dev.new_display, codec=dev.codec, package=dev.package
        )
        hub = ScrcpySessionHub(dev, sf, pin=args.pin, owner_pid=args.owner_pid, persistent=args.persistent)
        try:
            hub.start()
            hub.serve_forever()
        except Exception as exc:  # noqa: BLE001
            print(f"scrcpy 会话启动失败：{exc}", file=sys.stderr)
            hub.shutdown(close_app=False)
            return 1
        return 0

    if args.close_session or args.session == "stop":
        from .scrcpy_session import close_session, find_active_session

        found = find_active_session(display_mode=args.display or "", codec=args.codec or "", include_dead=True)
        if found is not None and not close_session(session_file=found[0], close_app=not args.no_close_app):
            print("scrcpy 会话关闭失败（未能确认停止）", file=sys.stderr)
            return 1
        if args.session == "stop":
            if found is not None:
                tail = "（仅释放虚拟屏）" if args.no_close_app else "（已先关闭应用并释放虚拟屏）"
                print(f"scrcpy 会话已关闭{tail}")
            else:
                print("当前没有运行中的 scrcpy 会话")
        return 0

    if args.session == "start":
        from .scrcpy_session import ensure_session

        sf, info = ensure_session(display=args.display or "", codec=args.codec or "", pin=True, persistent=True)
        print(
            f"scrcpy 会话已启动：{info.get('serial')}（模式 {info.get('display_mode')}，编码 {info.get('codec')}，文件 {sf}）"
        )
        return 0

    if args.session == "status":
        from .scrcpy_session import find_active_session

        found = find_active_session(display_mode=args.display or "", codec=args.codec or "", include_dead=True)
        if found is None:
            print("scrcpy 会话：未运行")
            return 1
        sf, info = found
        if info.get("alive") is False:
            print(
                f"scrcpy 会话：视频已断开（游戏现场已保留；{info.get('serial')}，可用 --session stop 显式关闭，文件 {sf}）"
            )
            return 1
        print(
            f"scrcpy 会话运行中：{info.get('serial')}（模式 {info.get('display_mode')}，编码 {info.get('codec')}，文件 {sf}）"
        )
        return 0

    if not args.probe:
        ap.print_help()
        return 0
    dev = ScrcpyDevice(display=args.display, codec=args.codec)
    t0 = time.perf_counter()
    try:
        dev.connect()
        connect_ms = (time.perf_counter() - t0) * 1000
        if args.wait > 0:
            time.sleep(args.wait)
        times = []
        img = None
        for _ in range(5):
            ts = time.perf_counter()
            img = dev.screenshot()
            times.append((time.perf_counter() - ts) * 1000)
        assert img is not None
        avg_ms = sum(times) / len(times)
        print(
            f"连接成功（{dev.serial}，模式 {dev.display_mode}，编码 {dev.codec}，启动 {connect_ms:.0f} ms，"
            f"已解码 {dev._frame_seq} 帧）：逻辑帧 {img.shape[1]}x{img.shape[0]}，"
            f"5 次截图 min/avg/max = {min(times):.2f}/{avg_ms:.2f}/{max(times):.2f} ms"
        )
        if args.out is not None:
            import cv2

            args.out.parent.mkdir(parents=True, exist_ok=True)
            cv2.imwrite(str(args.out), img)
            print(f"样本帧已保存：{args.out}")
            if dev.virtual and args.wait <= 0:
                print("提示：虚拟屏首次启动游戏时可加 --wait 10，待画面加载后再存样本帧")
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"scrcpy 测试失败：{exc}", file=sys.stderr)
        return 1
    finally:
        dev.close()


if __name__ == "__main__":
    raise SystemExit(main())
