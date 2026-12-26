"""ScrcpyDevice 协议、真 H.265/H.264 回环解码与控制通道测试。"""

from __future__ import annotations

import contextlib
import socket
import struct
import subprocess
import threading
import time
from fractions import Fraction
from pathlib import Path

from hiro.devices import Device, DeviceError, DeviceGone, DeviceUnavailable, mumu, open_device, scrcpy_session
from hiro.devices.scrcpy import (
    CODEC_H264,
    CODEC_H265,
    PACKAGE,
    POINTER_ID_VIRTUAL_FINGER,
    ScrcpyDevice,
    pack_display_power,
    pack_keycode,
    pack_start_app,
    pack_text,
    pack_touch,
    parse_online_devices,
    resolve_server_path,
)
from tools.assets import scrcpy_server as scrcpy_asset

import numpy as np
import pytest

_PACKET_FLAG_SESSION = 1 << 63
_PACKET_FLAG_CONFIG = 1 << 62
_PACKET_FLAG_KEY_FRAME = 1 << 61


@pytest.fixture(autouse=True)
def isolated_device_config(tmp_path, monkeypatch):
    monkeypatch.setenv("HIRO_HOME", str(tmp_path / "hiro-home"))


def test_windows_scrcpy_hub_launch_does_not_disable_no_window(monkeypatch):
    monkeypatch.setattr(scrcpy_session.sys, "platform", "win32")
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200, raising=False)
    assert scrcpy_session._hub_popen_kwargs()["creationflags"] == 0x08000200


@pytest.mark.parametrize(
    ("backend", "manager"),
    [("scrcpy", None), ("adb", None), ("mumu", None), ("mumu", "MuMuManager.exe"), ("leidian", None)],
    ids=["scrcpy", "adb", "mumu", "mumu-installed", "leidian"],
)
def test_windows_android_backends_run_adb_without_a_console(monkeypatch, backend, manager):
    monkeypatch.delenv("HIRO_ADB", raising=False)
    monkeypatch.setenv("HIRO_ADB_PATH", "adb")
    monkeypatch.setenv("HIRO_EMULATOR_INSTANCE", "0")
    monkeypatch.setenv("HIRO_MUMU_IPC", "0")
    monkeypatch.setattr(mumu, "manager", lambda *a, **kw: manager)
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    argv = ["adb", "-s", "test-device", "get-state"]

    def run(args, *, creationflags, capture_output, timeout, check):
        assert creationflags == 0x08000000 and capture_output and timeout == 10 and not check
        if manager and args == [manager, "info", "-v", "0"]:
            return subprocess.CompletedProcess(args, 0, b'{"adb_host_ip":"127.0.0.1","adb_port":17000}', b"")
        assert args == argv
        return subprocess.CompletedProcess(args, 0, b"device\n", b"")

    monkeypatch.setattr(subprocess, "run", run)
    dev = open_device(backend)
    if backend == "mumu":
        assert dev.serial == ("127.0.0.1:17000" if manager else "127.0.0.1:16384")
    assert dev._subprocess(argv, 10) == (0, b"device\n", b"")


def _encode_frame(width: int, height: int, bgr_color: tuple[int, int, int], codec: str) -> bytes:
    """用真实 PyAV 编码器把纯色 BGR 帧编码为单帧 Annex-B H.265 或 H.264 数据。"""
    av = pytest.importorskip("av")
    enc_name = "libx265" if codec == "h265" else "libx264"
    enc = av.CodecContext.create(enc_name, "w")
    enc.width = width
    enc.height = height
    enc.pix_fmt = "yuv420p"
    enc.time_base = Fraction(1, 30)
    if codec == "h265":
        enc.options = {"preset": "ultrafast", "x265-params": "log-level=none:bframes=0:repeat-headers=1"}
    else:
        enc.options = {"preset": "ultrafast", "tune": "zerolatency", "x264-params": "bframes=0:repeat-headers=1"}
    enc.open()
    img = np.full((height, width, 3), bgr_color, dtype=np.uint8)
    frame = av.VideoFrame.from_ndarray(img, format="bgr24")
    packets = list(enc.encode(frame)) + list(enc.encode(None))
    assert packets, f"{enc_name} 未输出数据包"
    return b"".join(bytes(p) for p in packets)


def _split_annexb_config(bitstream: bytes, codec: str) -> tuple[bytes, bytes]:
    """把 Annex-B 中的参数集（VPS/SPS/PPS）与图像片拆开，模拟 MediaCodec 的 CONFIG + KEYFRAME 分包。"""
    marker = b"\x00\x00\x00\x01"
    parts = bitstream.split(marker)
    config = bytearray()
    vcl = bytearray()
    for unit in parts[1:]:
        if not unit:
            continue
        if codec == "h265":
            nal_type = (unit[0] >> 1) & 0x3F
            is_cfg = nal_type in (32, 33, 34, 39)  # VPS / SPS / PPS / SEI
        else:
            nal_type = unit[0] & 0x1F
            is_cfg = nal_type in (6, 7, 8)  # SEI / SPS / PPS
        target = config if is_cfg else vcl
        target.extend(marker)
        target.extend(unit)
    return bytes(config), bytes(vcl)


class _FakeScrcpyServer:
    """实现 scrcpy v5.0.1 线协议的本地回环桩服务。"""

    def __init__(self, codec_id: int, initial_w: int, initial_h: int, initial_config: bytes, initial_frame: bytes):
        self.codec_id = codec_id
        self.initial_w = initial_w
        self.initial_h = initial_h
        self.initial_config = initial_config
        self.initial_frame = initial_frame
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", 0))
        self.port = self._srv.getsockname()[1]
        self._srv.listen(4)
        self._srv.settimeout(5.0)
        self._video: socket.socket | None = None
        self._control: socket.socket | None = None
        self.control_bytes = bytearray()
        self._lock = threading.Lock()
        self.ready = threading.Event()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        try:
            video, _ = self._srv.accept()
            self._video = video
            video.sendall(b"\x00")
            control, _ = self._srv.accept()
            self._control = control
            video.sendall(struct.pack(">I", self.codec_id))
            self.send_session(self.initial_w, self.initial_h)
            if self.initial_config:
                self.send_packet(_PACKET_FLAG_CONFIG, self.initial_config)
            self.send_packet(_PACKET_FLAG_KEY_FRAME | 1, self.initial_frame)
            self.ready.set()
            control.settimeout(0.1)
            while not self._stop.is_set():
                try:
                    chunk = control.recv(4096)
                except TimeoutError:
                    continue
                if not chunk:
                    break
                with self._lock:
                    self.control_bytes.extend(chunk)
        except OSError:
            pass

    def send_session(self, width: int, height: int) -> None:
        assert self._video is not None
        self._video.sendall(struct.pack(">III", 0x80000000, width, height))

    def send_packet(self, pts_and_flags: int, payload: bytes) -> None:
        assert self._video is not None
        self._video.sendall(struct.pack(">QI", pts_and_flags, len(payload)) + payload)

    def read_control(self) -> bytes:
        with self._lock:
            return bytes(self.control_bytes)

    def drop_video(self) -> None:
        if self._video is not None:
            with contextlib.suppress(OSError):
                self._video.shutdown(socket.SHUT_RDWR)
            self._video.close()

    def close(self) -> None:
        self._stop.set()
        for s in (self._video, self._control, self._srv):
            if s is not None:
                with contextlib.suppress(OSError):
                    s.close()
        self._thread.join(timeout=2.0)


class _FakeProc:
    def __init__(self, cmd: list[str]):
        self.cmd = cmd
        self.returncode: int | None = None
        self.stdout = None

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.returncode = 0

    def kill(self) -> None:
        self.returncode = -9

    def wait(self, timeout: float | None = None) -> int:
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


def test_open_device_scrcpy_protocol(monkeypatch: pytest.MonkeyPatch):
    for key in ("HIRO_SCRCPY_CODEC", "HIRO_SCRCPY_DISPLAY", "HIRO_SCRCPY_NEW_DISPLAY", "HIRO_ADB"):
        monkeypatch.delenv(key, raising=False)
    dev = open_device("scrcpy")
    assert isinstance(dev, ScrcpyDevice)
    assert isinstance(dev, Device)
    assert dev.codec == "h265"
    assert dev.virtual is True


def test_parse_online_devices_and_packers():
    out = "List of devices attached\nR52W300ABCD\tdevice\n192.168.1.9:5555\toffline\n192.168.1.8:5555\tdevice\n"
    assert parse_online_devices(out) == ["R52W300ABCD", "192.168.1.8:5555"]

    t = pack_touch(0, 120, 340, 720, 1280)
    assert len(t) == 32
    assert struct.unpack(">BBqiiHHHII", t) == (2, 0, POINTER_ID_VIRTUAL_FINGER, 120, 340, 720, 1280, 0xFFFF, 0, 0)
    assert pack_keycode(0, 67) == struct.pack(">BBIII", 0, 0, 67, 0, 0)
    assert pack_text("abc") == b"\x01\x00\x00\x00\x03abc"
    assert pack_display_power(True) == b"\x0a\x01"
    assert pack_start_app(PACKAGE) == struct.pack(">BB", 16, len(PACKAGE)) + PACKAGE.encode("utf-8")


def test_resolve_server_path(tmp_path: Path):
    srv = tmp_path / "scrcpy-server-v5.0.1"
    srv.write_bytes(b"jar")
    assert resolve_server_path(srv) == srv
    assert resolve_server_path(env={"HIRO_SCRCPY_SERVER": str(srv)}) == srv
    with pytest.raises(DeviceUnavailable, match="找不到指定的 scrcpy-server"):
        resolve_server_path(tmp_path / "missing")


def test_h265_virtual_display_end_to_end_rotation_and_controls(tmp_path: Path):
    srv_file = tmp_path / "scrcpy-server-v5.0.1"
    srv_file.write_bytes(b"fake-server")

    portrait_cfg, portrait_vcl = _split_annexb_config(_encode_frame(720, 1280, (20, 180, 40), "h265"), "h265")
    land_cfg, land_vcl = _split_annexb_config(_encode_frame(1280, 720, (210, 40, 30), "h265"), "h265")

    fake = _FakeScrcpyServer(CODEC_H265, 720, 1280, portrait_cfg, portrait_vcl)
    adb_calls: list[list[str]] = []
    launched: list[_FakeProc] = []

    android = {"displays": 0, "tasks": 0}

    def fake_run(argv: list[str], timeout: float):
        if argv[-2:] == ["dumpsys", "display"]:
            android["displays"] += 1
            return (
                0,
                (b"" if android["displays"] == 1 else b'DisplayInfo{"scrcpy", displayId 42, real 720 x 1280}'),
                b"",
            )
        if argv[-3:] == ["am", "stack", "list"]:
            android["tasks"] += 1
            return (
                0,
                (
                    b""
                    if android["tasks"] == 1
                    else f"RootTask id=11 displayId=42\n taskId=11: {PACKAGE}/.MainActivity".encode()
                ),
                b"",
            )

        adb_calls.append(argv)
        if argv[1:] == ["devices"]:
            return 0, b"List of devices attached\nR52W300TEST\tdevice\n", b""
        if "get-state" in argv:
            return 0, b"device\n", b""
        if "forward" in argv and "--remove" in argv:
            return 1, b"", b"already removed"  # close() 应容忍移除转发失败
        if "forward" in argv:
            return 0, f"{fake.port}\n".encode(), b""
        return 0, b"", b""

    def fake_popen(cmd: list[str], **_kwargs):
        proc = _FakeProc(cmd)
        launched.append(proc)
        return proc

    dev = ScrcpyDevice(adb="adb", server_path=srv_file, run=fake_run, popen=fake_popen)
    try:
        dev.connect()
        assert dev.serial == "R52W300TEST"
        assert dev.alive() is True
        # 校验唤醒与 server 启动参数
        assert any(c[-3:] == ["input", "keyevent", "224"] for c in adb_calls)
        assert len(launched) == 1
        cmd_str = " ".join(launched[0].cmd)
        assert "video_codec=h265" in cmd_str
        assert "new_display=720x1280/320" in cmd_str
        assert "display_ime_policy=hide" in cmd_str
        assert "power_on=true" in cmd_str
        assert "stay_awake=true" in cmd_str

        # 竖屏 H.265 解码结果
        frame = dev.screenshot()
        assert frame.shape == (1280, 720, 3)
        assert dev.orientation == "portrait"
        mean_bgr = frame.mean(axis=(0, 1))
        assert mean_bgr[1] > mean_bgr[0] + 80 and mean_bgr[1] > mean_bgr[2] + 80

        # 触发控制事件
        dev.tap(100, 200)
        dev.swipe(100, 200, 300, 400, duration=0.03, hold=0.02)
        dev.type_text("A1")
        dev.backspace(1)
        dev.finish_text_input()

        # 模拟横屏旋转（SESSION + H.265 横屏帧）
        fake.send_session(1280, 720)
        if land_cfg:
            fake.send_packet(_PACKET_FLAG_CONFIG, land_cfg)
        fake.send_packet(_PACKET_FLAG_KEY_FRAME | 2, land_vcl)

        deadline = time.monotonic() + 3.0
        while dev._video_size != (1280, 720) and time.monotonic() < deadline:
            time.sleep(0.02)
        assert dev._video_size == (1280, 720)
        with pytest.raises(ValueError, match="横竖屏"):
            dev.tap(100, 200)  # 新视频已横屏，但最后一张定位帧仍是竖屏：不能点，也不能当断线停机。

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            cur = dev.screenshot()
            if cur.shape == (720, 1280, 3):
                break
            time.sleep(0.02)
        assert dev.screenshot().shape == (720, 1280, 3)
        assert dev.orientation == "landscape"

        # 等待所有控制字节落盘到桩服务
        expected_prefix = pack_display_power(True) + pack_start_app(PACKAGE)
        expected_tail = pack_keycode(0, 66)
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            cur_ctrl = fake.read_control()
            if cur_ctrl.startswith(expected_prefix) and expected_tail in cur_ctrl:
                break
            time.sleep(0.02)
        ctrl = fake.read_control()
        assert ctrl.startswith(expected_prefix)
        assert pack_touch(0, 100, 200, 720, 1280) in ctrl
        assert pack_touch(1, 300, 400, 720, 1280) in ctrl
        assert pack_text("A1") in ctrl
        assert pack_keycode(0, 67) in ctrl
        assert pack_keycode(0, 66) in ctrl
    finally:
        dev.close()
        dev.close()  # 幂等
        fake.close()

    assert dev.alive() is False


def test_h264_main_display_no_start_app_and_stream_drop(tmp_path: Path):
    srv_file = tmp_path / "scrcpy-server-v5.0.1"
    srv_file.write_bytes(b"fake-server")

    cfg, vcl = _split_annexb_config(_encode_frame(720, 1280, (180, 30, 180), "h264"), "h264")
    fake = _FakeScrcpyServer(CODEC_H264, 720, 1280, cfg, vcl)
    launched: list[_FakeProc] = []

    def fake_run(argv: list[str], timeout: float):
        if "get-state" in argv:
            return 0, b"device\n", b""
        if "forward" in argv and "--remove" not in argv:
            return 0, f"{fake.port}\n".encode(), b""
        return 0, b"", b""

    def fake_popen(cmd: list[str], **_kwargs):
        proc = _FakeProc(cmd)
        launched.append(proc)
        return proc

    dev = ScrcpyDevice(
        serial="SER001",
        adb="adb",
        server_path=srv_file,
        display="main",
        codec="h264",
        wake=False,
        run=fake_run,
        popen=fake_popen,
    )
    try:
        dev.connect()
        cmd_str = " ".join(launched[0].cmd)
        assert "video_codec=h264" in cmd_str
        assert "display_id=0" in cmd_str
        assert "power_on=false" in cmd_str
        assert dev.screenshot().shape == (1280, 720, 3)

        time.sleep(0.05)
        assert pack_start_app(PACKAGE) not in fake.read_control()
        assert pack_display_power(True) not in fake.read_control()

        # 断开视频流后 screenshot 应抛 DeviceGone，alive 返回 False
        fake.drop_video()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and dev.alive():
            time.sleep(0.02)
        assert dev.alive() is False
        with pytest.raises(DeviceGone):
            dev.screenshot()
    finally:
        dev.close()
        fake.close()


def test_validation_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("HIRO_ADB", raising=False)
    monkeypatch.delenv("HIRO_SCRCPY_CODEC", raising=False)
    srv_file = tmp_path / "scrcpy-server-v5.0.1"
    srv_file.write_bytes(b"fake-server")

    # 模拟未安装 PyAV 的 .[dev] CI 环境，确认参数与多设备校验仍先于 PyAV 报错
    monkeypatch.setattr("hiro.devices.scrcpy._import_av", lambda: (_ for _ in ()).throw(DeviceUnavailable("no-av")))

    dev_bad_codec = ScrcpyDevice(serial="S1", server_path=srv_file, codec="vp9", _direct=True)
    with pytest.raises(DeviceUnavailable, match="HIRO_SCRCPY_CODEC"):
        dev_bad_codec.connect()

    def two_devices(argv: list[str], timeout: float):
        return 0, b"List of devices attached\nA\tdevice\nB\tdevice\n", b""

    dev_multi = ScrcpyDevice(server_path=srv_file, run=two_devices, _direct=True)
    with pytest.raises(DeviceUnavailable, match="HIRO_ADB"):
        dev_multi.connect()


def test_scrcpy_asset_cached_skip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    payload = b"dummy-scrcpy-server"
    target = tmp_path / scrcpy_asset.SERVER_NAME
    target.write_bytes(payload)
    digest = scrcpy_asset.sha256_file(target)
    monkeypatch.setattr(scrcpy_asset, "SERVER_SHA256", digest)
    monkeypatch.setattr(
        scrcpy_asset.urllib.request,
        "urlopen",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("缓存有效时不应发起下载")),
    )
    assert scrcpy_asset.ensure_server(tmp_path) == target


@pytest.mark.synthetic
def test_probe_wait_and_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    import hiro.devices.scrcpy as mod

    slept: list[float] = []
    frame = np.zeros((1280, 720, 3), dtype=np.uint8)

    class _StubDev:
        def __init__(self, display=None, codec=None):
            self.serial = "STUB01"
            self.display_mode = display or "virtual"
            self.codec = codec or "h265"
            self.virtual = self.display_mode == "virtual"
            self._frame_seq = 12

        def connect(self):
            pass

        def screenshot(self):
            return frame

        def close(self):
            pass

    monkeypatch.setattr(mod, "ScrcpyDevice", _StubDev)
    monkeypatch.setattr(mod.time, "sleep", slept.append)

    out_png = tmp_path / "probe.png"
    assert mod.main(["--probe", "--wait", "2.5", "--out", str(out_png)]) == 0
    assert slept == [2.5]
    assert out_png.is_file()
    out = capsys.readouterr().out
    assert "min/avg/max" in out
    assert "已解码 12 帧" in out
    assert "--wait 10" not in out

    assert mod.main(["--probe", "--out", str(out_png)]) == 0
    assert "--wait 10" in capsys.readouterr().out


def _make_hub_rig(tmp_path: Path, *, pin: bool = False, persistent: bool = False, filename: str = "session.json"):
    from hiro.devices.scrcpy_session import ScrcpySessionHub

    srv_file = tmp_path / "scrcpy-server-v5.0.1"
    srv_file.write_bytes(b"fake-server")
    cfg, vcl = _split_annexb_config(_encode_frame(720, 1280, (40, 160, 80), "h265"), "h265")
    fake = _FakeScrcpyServer(CODEC_H265, 720, 1280, cfg, vcl)
    events: list[str] = []
    inventory = {"displays": 0, "tasks": 0}

    def fake_run(argv: list[str], timeout: float):
        if "dumpsys" in argv and "display" in argv:
            inventory["displays"] += 1
            return 0, b"" if inventory["displays"] == 1 else b'DisplayInfo{"scrcpy", displayId 42, ...}', b""
        if "stack" in argv and "list" in argv:
            inventory["tasks"] += 1
            return (
                0,
                b""
                if inventory["tasks"] == 1
                else f"RootTask id=11 displayId=42\n taskId=11: {PACKAGE}/.MainActivity".encode(),
                b"",
            )
        if "get-state" in argv:
            return 0, b"device\n", b""
        if "forward" in argv and "--remove" in argv:
            events.append("forward_remove")
            return 0, b"", b""
        if "forward" in argv:
            return 0, f"{fake.port}\n".encode(), b""
        if "force-stop" in argv:
            events.append("force_stop")
            return 0, b"", b""
        return 0, b"", b""

    def fake_popen(cmd: list[str], **_kwargs):
        proc = _FakeProc(cmd)
        orig_term = proc.terminate

        def tracked_term():
            events.append("server_terminate")
            orig_term()

        proc.terminate = tracked_term  # type: ignore[method-assign]
        return proc

    dev = ScrcpyDevice(
        serial="R52W300HUB", adb="adb", server_path=srv_file, run=fake_run, popen=fake_popen, _direct=True
    )
    session_file = tmp_path / filename
    hub = ScrcpySessionHub(dev, session_file, pin=pin, persistent=persistent)
    hub.start()
    return hub, session_file, fake, events


def test_scrcpy_session_hub_reuse_and_shutdown_order(tmp_path: Path):
    from hiro.devices.scrcpy_session import ScrcpySessionClient, ping_session

    hub, session_file, fake, events = _make_hub_rig(tmp_path, pin=False)
    try:
        info = ping_session(session_file)
        assert info is not None and info["serial"] == "R52W300HUB"
        c1 = ScrcpySessionClient(session_file, info)
        c2 = ScrcpySessionClient(session_file, info)
        h, w, blob = c1.shot()
        assert (h, w) == (1280, 720) and len(blob) == 1280 * 720 * 3
        c2.tap(120, 340)

        # 关闭第二个客户端后，第一个仍在运行，不应提前关应用或虚拟屏
        c2.close()
        assert "force_stop" not in events
        assert hub._done.is_set() is False

        # 关闭最后一个非固定客户端后，先关应用再关虚拟屏
        c1.close()
        assert hub._done.wait(timeout=3.0)
        assert "force_stop" in events
        assert "server_terminate" in events
        assert events.index("force_stop") < events.index("server_terminate")
        assert not session_file.exists()
    finally:
        hub.shutdown(close_app=False)
        fake.close()


@pytest.mark.parametrize("op", ["direct", "shutdown", "bye"])
def test_hub_shutdown_finishes_cleanup_and_reply_before_done(tmp_path, monkeypatch, op):
    from concurrent.futures import ThreadPoolExecutor

    from hiro.devices import scrcpy_session as ss

    sf = tmp_path / "session.json"
    dev = ScrcpyDevice(serial="TEST", display="virtual")
    hub = ss.ScrcpySessionHub(dev, sf)
    closing_app, finish_app, waiting = threading.Event(), threading.Event(), threading.Event()
    events = []
    wait, send = hub._done.wait, ss._send_msg

    def close_app():
        events.append("app")
        closing_app.set()
        finish_app.wait(5)

    def wait_for_done(timeout=None):
        waiting.set()
        assert wait(5 if timeout is None else timeout)

    def track_reply(sock, meta, blob=b""):
        send(sock, meta, blob)
        if meta == {"ok": True}:
            events.append(("reply", sf.exists(), hub._srv.fileno(), hub._done.is_set()))

    def connect(stack, *, attach=False):
        conn = stack.enter_context(socket.create_connection(("127.0.0.1", hub.port), timeout=5))
        ss._send_msg(conn, {"op": "hello", "token": hub.token, "attach": attach})
        assert ss._recv_msg(conn)[0]["ok"]
        return conn

    def request(conn, operation):
        ss._send_msg(conn, {"op": operation})
        return ss._recv_msg(conn)[0]

    monkeypatch.setattr(dev, "connect", lambda: None)
    monkeypatch.setattr(dev, "close_app", close_app)
    monkeypatch.setattr(dev, "close", lambda: events.append("stream"))
    monkeypatch.setattr(hub._done, "wait", wait_for_done)
    monkeypatch.setattr(ss, "_send_msg", track_reply)
    hub.start()
    with contextlib.ExitStack() as stack, ThreadPoolExecutor(2) as workers:
        other = connect(stack) if op == "shutdown" else None
        if op == "direct":
            first = workers.submit(hub.shutdown)
        else:
            first = workers.submit(request, connect(stack, attach=op == "bye"), op)
        try:
            assert closing_app.wait(3)
            assert not hub._done.is_set() and sf.exists()
            second = workers.submit(hub.shutdown) if other is None else workers.submit(request, other, "shutdown")
            assert waiting.wait(3)
            assert not second.done()
        finally:
            finish_app.set()
        assert first.result(timeout=5) == (None if op == "direct" else {"ok": True})
        assert second.result(timeout=5) == (None if other is None else {"ok": True})
    assert hub._done.is_set() and not sf.exists() and hub._srv.fileno() == -1
    replies = {"direct": 0, "shutdown": 2, "bye": 1}[op]
    assert events == ["app", "stream"] + [("reply", False, -1, False)] * replies


def test_scrcpy_pinned_session_survives_sequential_clients(tmp_path: Path):
    from hiro.devices.scrcpy_session import ScrcpySessionClient, close_session, ping_session, scrcpy_session

    hub, session_file, fake, events = _make_hub_rig(tmp_path, pin=True)
    try:
        info = ping_session(session_file)
        assert info is not None

        # 模拟跨子进程连续调用（先断开 c1，再连 c2）
        c1 = ScrcpySessionClient(session_file, info)
        assert c1.shot()[:2] == (1280, 720)
        c1.close()
        assert hub._done.is_set() is False
        assert "force_stop" not in events

        # 嵌套 scrcpy_session 继承已有会话时不应销毁外层会话
        with scrcpy_session({"HIRO_DEVICE": "scrcpy", "HIRO_SCRCPY_SESSION": str(session_file)}) as nested:
            assert nested is None
            c2 = ScrcpySessionClient(session_file, info)
            assert c2.shot()[:2] == (1280, 720)
            c2.close()

        assert hub._done.is_set() is False
        assert "force_stop" not in events

        assert close_session(session_file) is True
        assert hub._done.wait(timeout=3.0)
        assert events.index("force_stop") < events.index("server_terminate")
    finally:
        hub.shutdown(close_app=False)
        fake.close()


def test_scrcpy_session_noop_for_other_devices():
    from hiro.devices.scrcpy_session import scrcpy_session

    with scrcpy_session({"HIRO_DEVICE": "dmm"}) as sf:
        assert sf is None


def test_find_active_session_preserves_dead_hub_and_matches_new_display(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from hiro.devices import scrcpy_session as ss

    monkeypatch.setattr(ss, "session_dir", lambda: tmp_path)
    hub, session_file, fake, _events = _make_hub_rig(tmp_path, pin=True)
    try:
        # 1) 虚拟屏规格不匹配时不复用
        assert (
            ss.find_active_session(
                env={"HIRO_SCRCPY_SESSION": str(session_file)},
                display_mode="virtual",
                new_display="1080x1920/420",
            )
            is None
        )
        assert (
            ss.find_active_session(
                env={"HIRO_SCRCPY_SESSION": str(session_file)},
                display_mode="virtual",
                new_display="720x1280/320",
            )
            is not None
        )

        # 2) 非正常断线时保留现场，不擅自结束应用或虚拟屏；但显式停止 / 查状态仍可定位该会话。
        monkeypatch.setattr(hub.dev, "alive", lambda: False)
        with pytest.raises(DeviceUnavailable, match="现场已保留"):
            ss.find_active_session(env={"HIRO_SCRCPY_SESSION": str(session_file)})
        assert ss.find_active_session(env={"HIRO_SCRCPY_SESSION": str(session_file)}, include_dead=True) is not None
        assert not hub._done.is_set()
        assert session_file.exists()

        # 显式关闭即使视频流已断开也能回收 Hub，不卡死 --session stop
        assert ss.close_session(env={"HIRO_SCRCPY_SESSION": str(session_file)}, close_app=False) is True
        assert hub._done.wait(timeout=3.0)
        assert not session_file.exists()
    finally:
        hub.shutdown(close_app=False)
        fake.close()


def test_scrcpy_session_preserves_scene_on_unhandled_exception(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from hiro.devices import scrcpy_session as ss

    sf = tmp_path / "session-err.json"
    dev = ScrcpyDevice(serial="TEST", display="virtual")
    stopped = []
    monkeypatch.setattr(dev, "connect", lambda: None)
    monkeypatch.setattr(dev, "close_app", lambda: stopped.append(True))
    hub = ss.ScrcpySessionHub(dev, sf, pin=True, owner_pid=1)
    # 模拟看门狗已读出旧 PID，等 pin 完成后才进入 shutdown。
    monkeypatch.setattr(hub, "_ensure_owner_watcher", lambda: None)
    hub.start()
    monkeypatch.setattr(ss, "acquire_session", lambda **_kw: (sf, hub.info(), True))

    try:
        with pytest.raises(RuntimeError, match="boom"), ss.scrcpy_session({"HIRO_DEVICE": "scrcpy"}):
            raise RuntimeError("boom")
        assert hub._persistent and hub._owner_pid is None
        hub.shutdown(close_app=True, only_if_ephemeral=True)
        assert not hub._done.is_set() and stopped == [] and sf.exists()
    finally:
        hub.shutdown(close_app=False)


def test_scrcpy_session_keeps_persistent_or_preserved_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from hiro.devices import scrcpy_session as ss

    monkeypatch.setattr(ss, "session_dir", lambda: tmp_path)
    hub, session_file, fake, events = _make_hub_rig(tmp_path, pin=True, filename="session-hub.json")
    try:
        hub._persistent = True
        env = {"HIRO_DEVICE": "scrcpy"}
        with ss.scrcpy_session(env) as sf:
            assert sf == session_file
        assert hub._done.is_set() is False
        assert "force_stop" not in events

        hub._persistent = False
        with ss.scrcpy_session(env, preserve_if=lambda: True) as sf2:
            assert sf2 == session_file
        assert hub._done.is_set() is False
        assert "force_stop" not in events
    finally:
        hub.shutdown(close_app=False)
        fake.close()


def test_close_session_keeps_file_when_ping_times_out_for_live_pid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import json
    import os

    from hiro.devices import scrcpy_session as ss

    sf = tmp_path / "session-live.json"
    sf.write_text(json.dumps({"pid": os.getpid(), "port": 1, "token": "tok"}), encoding="utf-8")
    monkeypatch.setattr(ss, "ping_session", lambda *_a, **_kw: None)
    assert ss.close_session(sf) is False
    assert sf.exists()


@pytest.mark.parametrize("config_before_eof", [False, True])
def test_scrcpy_connect_stream_failure_does_not_force_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config_before_eof: bool
):
    pytest.importorskip("av")
    srv_file = tmp_path / "scrcpy-server-v5.0.1"
    srv_file.write_bytes(b"fake-server")
    adb_calls: list[list[str]] = []

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    port = srv.getsockname()[1]
    stop = threading.Event()
    accepted_both = threading.Event()

    def accept_and_drop():
        accepted: list[socket.socket] = []
        while not stop.is_set():
            try:
                srv.settimeout(0.2)
                conn, _ = srv.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            if not accepted:
                conn.sendall(b"\x00")
                if config_before_eof:
                    # 仅有编码及配置包，不代表虚拟屏 SESSION 已建立。
                    conn.sendall(struct.pack(">IQI", 0x68323635, _PACKET_FLAG_CONFIG, 1) + b"\x00")
            accepted.append(conn)
            if len(accepted) == 2:
                accepted_both.set()
                for c in accepted:
                    with contextlib.suppress(OSError):
                        c.close()
                return

    t = threading.Thread(target=accept_and_drop, daemon=True)
    t.start()

    def fake_run(argv: list[str], timeout: float):
        adb_calls.append(argv)
        if "get-state" in argv:
            return 0, b"device\n", b""
        if "forward" in argv and "--remove" not in argv:
            return 0, f"{port}\n".encode(), b""
        if "pidof" in argv:
            return 0, b"12345\n", b""
        return 0, b"", b""

    dev = ScrcpyDevice(
        serial="R52W300FAIL",
        adb="adb",
        server_path=srv_file,
        display="virtual",
        wake=False,
        start_app=True,
        run=fake_run,
        popen=lambda cmd, **_kw: _FakeProc(cmd),
        _direct=True,
    )
    published_errors = []
    ready = dev._session_ready.set

    def publish():
        published_errors.append(dev._stream_error)
        ready()

    monkeypatch.setattr(dev._session_ready, "set", publish)
    try:
        with pytest.raises(DeviceError, match="scrcpy 视频流启动失败"):
            dev.connect()
        assert accepted_both.is_set()
        assert isinstance(published_errors[0], EOFError)
        assert not any("force-stop" in argv for argv in adb_calls)
    finally:
        stop.set()
        with contextlib.suppress(OSError):
            srv.close()
        t.join(timeout=2.0)
        dev.close()


def test_acquire_session_refuses_mismatched_live_hub_on_explicit_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from hiro.devices import scrcpy_session as ss

    monkeypatch.setattr(ss, "session_dir", lambda: tmp_path)
    hub, session_file, fake, _events = _make_hub_rig(tmp_path, pin=True, filename="session-explicit.json")
    try:
        with pytest.raises(DeviceUnavailable, match="不匹配"):
            ss.acquire_session(
                env={"HIRO_DEVICE": "scrcpy", "HIRO_SCRCPY_SESSION": str(session_file)},
                serial="OTHER_SERIAL",
                new_display="1080x1920/420",
            )
    finally:
        hub.shutdown(close_app=False)
        fake.close()


def test_acquire_session_with_defaults_does_not_reuse_main(tmp_path, monkeypatch):
    from hiro.devices import scrcpy_session as ss

    main = tmp_path / "session-main.json"
    main.touch()
    monkeypatch.setattr(ss, "session_dir", lambda: tmp_path)
    monkeypatch.setattr(ss, "ping_session", lambda path: {"display_mode": "main", "alive": True})
    spawned = []

    def spawn(path, *, display, new_display, codec, **_kw):
        spawned.append((path, display, new_display, codec))
        return {"display_mode": display}

    monkeypatch.setattr(ss, "_spawn_hub", spawn)
    assert ss.find_active_session(env={})[0] == main  # 直接查状态仍允许空过滤条件
    path, info, created = ss.acquire_session(env={})
    assert path == ss.default_session_file(env={})
    assert created and info["display_mode"] == "virtual"
    assert spawned == [(path, "virtual", "720x1280/320", "h265")]


@pytest.mark.parametrize(
    "meta_len,blob_len,limits",
    [(1_048_577, 0, {}), (2, 64 * 1024 * 1024 + 1, {}), (2, 1, {"max_meta": 16_384, "max_blob": 0})],
)
def test_recv_msg_checks_lengths_before_payload(meta_len, blob_len, limits):
    from hiro.devices.scrcpy_session import _recv_msg

    tx, rx = socket.socketpair()
    with tx, rx:
        tx.sendall(struct.pack(">II", meta_len, blob_len))
        tx.shutdown(socket.SHUT_WR)
        with pytest.raises(ValueError, match="消息过大"):
            _recv_msg(rx, **limits)


@pytest.mark.parametrize("transition", ["before", "during", "other"])
def test_retained_session_rechecks_actual_rotation_without_closing(transition):
    from hiro.devices.scrcpy_session import ScrcpySessionClient

    c = ScrcpySessionClient.__new__(ScrcpySessionClient)
    c._frame_size = (720, 1280)
    calls = []

    def call(req, **kw):
        calls.append(req["op"])
        if req["op"] == "shot":
            rotated = transition == "before" or (transition == "during" and len(calls) > 1)
            return {"width": 1280 if rotated else 720, "height": 720 if rotated else 1280}, b""
        raise DeviceUnavailable("旧会话报告输入暂不可用")

    c._call = call
    error = DeviceUnavailable if transition == "other" else ValueError
    with pytest.raises(error):
        c.tap(100, 200)
    assert calls == (["shot"] if transition == "before" else ["shot", "tap", "shot"])


@pytest.mark.parametrize("code,state", [(0, "done"), (3, "failed"), (1, "stopped")])
def test_job_exit_does_not_close_service_owned_scrcpy(tmp_path, monkeypatch, code, state):
    from types import SimpleNamespace as NS

    from hiro.cli import jobs, keep_awake
    from hiro.devices import scrcpy_session

    job = jobs.Job(tmp_path, jobs.KINDS["tower"], {})
    monkeypatch.setattr(job, "child_env", lambda: {"HIRO_DEVICE": "scrcpy"})
    owners, closed = [], []

    def acquire(**kw):
        owners.append(kw.get("persistent"))
        return tmp_path / "session.json", {"persistent": False}, True

    monkeypatch.setattr(scrcpy_session, "acquire_session", acquire)
    monkeypatch.setattr(scrcpy_session, "_rpc_once", lambda *_a, **_kw: {"ok": True})
    monkeypatch.setattr(scrcpy_session, "close_session", lambda *a, **k: closed.append(True))
    monkeypatch.setattr(
        jobs.subprocess, "Popen", lambda *a, **k: NS(stdout=["finished\n"], wait=lambda *a: code, pid=999)
    )
    monkeypatch.setattr(jobs.threading, "Thread", lambda *a, **k: NS(start=lambda: None))
    monkeypatch.setattr(keep_awake, "shared", lambda: None)
    monkeypatch.setattr(jobs, "dmm_window_rect", lambda: None)
    monkeypatch.setattr(jobs, "_center_dmm_once", lambda *a: None)
    monkeypatch.setattr(job, "strategy_warnings", lambda: None)
    monkeypatch.setattr(job, "_read_steps", lambda: None)
    monkeypatch.setattr(job, "_read_frames", lambda **kw: None)
    job.start()
    if state == "stopped":
        job.state = "stopping"
    job._pump()
    assert job.state == state
    assert owners == [True]
    assert closed == []


def test_play_game_close_game_at_exit_skips_nonzero_exit(monkeypatch):
    import sys

    tools_dir = str(Path(__file__).resolve().parents[1] / "tools")
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    import play_game

    ran = []
    monkeypatch.setenv("HIRO_CLOSE_GAME", "game")
    monkeypatch.setattr(play_game.subprocess, "call", lambda cmd, **_kw: ran.append(cmd) or 0)
    play_game.close_game_at_exit(3)
    assert ran == []
    play_game.close_game_at_exit(0)
    assert len(ran) == 1


def test_scrcpy_status_and_stop_work_when_video_is_disconnected(tmp_path, monkeypatch, capsys):
    from hiro.devices import scrcpy, scrcpy_session

    sf = tmp_path / "session-dead.json"
    info = {"pid": 123, "port": 1, "token": "tok", "serial": "R52DEAD", "display_mode": "virtual", "alive": False}
    monkeypatch.setattr(scrcpy_session, "find_active_session", lambda **_kw: (sf, info))
    assert scrcpy.main(["--session", "status"]) == 1
    out = capsys.readouterr().out
    assert "视频已断开" in out and "现场已保留" in out

    closed = []
    monkeypatch.setattr(scrcpy_session, "close_session", lambda **kw: closed.append(kw) or True)
    assert scrcpy.main(["--session", "stop"]) == 0
    assert closed == [{"session_file": sf, "close_app": True}]


def test_persistent_hub_recovers_dropped_video_in_background(tmp_path, monkeypatch):
    from hiro.devices import scrcpy_session as ss

    monkeypatch.setattr(ss, "_RECOVERY_COOLDOWN", 0.02)
    hub, sf, first, events = _make_hub_rig(tmp_path, pin=True, persistent=True)
    second = _FakeScrcpyServer(
        first.codec_id, first.initial_w, first.initial_h, first.initial_config, first.initial_frame
    )
    adb, reconnect = hub.dev._adb, hub.dev.reconnect_stream
    recovering, proceed, recovered = threading.Event(), threading.Event(), threading.Event()
    calls = []

    def forward(*args, **kw):
        if args[:2] == ("forward", "tcp:0"):
            return f"{second.port}\n".encode()
        return adb(*args, **kw)

    def recover():
        calls.append("reconnect")
        recovering.set()
        assert proceed.wait(2)
        reconnect()
        recovered.set()

    monkeypatch.setattr(hub.dev, "_adb", forward)
    monkeypatch.setattr(hub.dev, "reconnect_stream", recover)
    info = ss.ping_session(sf)
    assert info is not None
    client = ss.ScrcpySessionClient(sf, info)
    try:
        client.shot()
        old_seq = client.frame_seq
        first.drop_video()
        assert recovering.wait(2)  # 未发 ping，Hub 也开始恢复。
        assert not client.alive() and sf.is_file()
        proceed.set()
        assert recovered.wait(3)
        assert client.alive()
        assert client.shot()[:2] == (1280, 720) and client.frame_seq > old_seq
        current = ss.ping_session(sf)
        assert current == {**info, "clients": 1, "display_id": None}
        assert calls == ["reconnect"]
        assert events == ["server_terminate", "forward_remove"]
        assert "vd_destroy_content=false" in hub.dev._proc.cmd
        assert pack_start_app(PACKAGE) not in second.read_control()
    finally:
        proceed.set()
        client.close()
        hub.shutdown(close_app=False)
        first.close()
        second.close()


@pytest.mark.parametrize("stop", [["--session", "stop"], ["--close-session"]])
def test_scrcpy_stop_respects_display_and_codec(tmp_path, monkeypatch, stop):
    from hiro.devices import scrcpy
    from hiro.devices import scrcpy_session as ss

    for key in (ss.SESSION_ENV, "HIRO_ADB", "HIRO_SCRCPY_DISPLAY", "HIRO_SCRCPY_NEW_DISPLAY", "HIRO_SCRCPY_CODEC"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(ss, "session_dir", lambda: tmp_path)
    virtual, main = tmp_path / "session-0-virtual.json", tmp_path / "session-1-main.json"
    virtual.touch()
    main.touch()
    monkeypatch.setattr(
        ss, "ping_session", lambda path: {"display_mode": "main" if path == main else "virtual", "codec": "h265"}
    )
    closed = []
    monkeypatch.setattr(ss, "close_session", lambda **kw: closed.append(kw) or True)

    assert scrcpy.main([*stop, "--display", "main"]) == 0
    assert scrcpy.main([*stop, "--display", "main", "--codec", "h264"]) == 0
    assert closed == [{"session_file": main, "close_app": True}]


@pytest.mark.parametrize(
    "op,args", [("tap", (100, 200)), ("type_text", ("A1",)), ("backspace", (2,)), ("finish_text_input", ())]
)
def test_takeover_keeps_video_live_and_serializes_manual_input(tmp_path, monkeypatch, op, args):
    from hiro.devices.scrcpy_session import ScrcpySessionClient, _rpc_once, ping_session

    hub, path, fake, _ = _make_hub_rig(tmp_path, pin=True)
    client = None
    waiting, done = threading.Event(), threading.Event()
    wait = hub._input.wait
    sent = []

    def wait_for_release(timeout=None):
        waiting.set()
        return wait(timeout)

    monkeypatch.setattr(hub._input, "wait", wait_for_release)
    try:
        info = ping_session(path)
        assert info is not None
        client = ScrcpySessionClient(path, info)
        assert _rpc_once(info, {"op": "control_mode", "manual": True})["ok"]
        assert _rpc_once(info, {"op": "manual_tap", "x": 90, "y": 180})["ok"]
        assert client.shot()[:2] == (1280, 720)
        monkeypatch.setattr(hub.dev, op, lambda *a: sent.append(a))
        worker = threading.Thread(target=lambda: (getattr(client, op)(*args), done.set()), daemon=True)
        worker.start()
        assert waiting.wait(2)
        assert not done.is_set() and sent == []
        assert _rpc_once(info, {"op": "control_mode", "manual": False})["ok"]
        assert done.wait(2)
        worker.join(2)
        assert sent == [args]
        assert not _rpc_once(info, {"op": "manual_tap", "x": 90, "y": 180})["ok"]
    finally:
        hub.shutdown(close_app=False)
        if client is not None:
            client.close()
        fake.close()


def test_preview_cannot_replace_automation_orientation_basis(tmp_path, monkeypatch):
    import json

    from hiro.devices.scrcpy_session import ScrcpySessionClient, ping_session

    import numpy as np

    case = json.loads(
        (Path(__file__).parents[1] / "examples/cases/scrcpy-rotation-preserves-session.json").read_text(
            encoding="utf-8"
        )
    )
    hub, sf, fake, _events = _make_hub_rig(tmp_path, pin=True)
    auto = viewer = None
    try:
        info = ping_session(sf)
        auto, viewer = ScrcpySessionClient(sf, info), ScrcpySessionClient(sf, info)
        auto.shot()
        monkeypatch.setattr(
            hub.dev,
            "screenshot",
            lambda: np.zeros((case["after"]["height"], case["after"]["width"], 3), dtype=np.uint8),
        )
        viewer.shot()  # 预览已读到横屏，自动操作仍拿着上一张竖屏定位帧。
        taps = []
        monkeypatch.setattr(hub.dev, "tap", lambda x, y: taps.append((x, y)))
        with pytest.raises(ValueError, match="横竖屏"):
            auto.tap(100, 200)
        assert taps == [] and not hub._done.is_set()
        auto.shot()
        auto.tap(100, 200)
        assert taps == [(100, 200)]
    finally:
        if auto is not None:
            auto.close()
        if viewer is not None:
            viewer.close()
        hub.shutdown(close_app=False)
        fake.close()


def test_manual_tap_checks_current_orientation_before_injecting(tmp_path, monkeypatch):
    from hiro.devices import scrcpy_session as ss

    dev = ScrcpyDevice(serial="TEST", display="main")
    path = tmp_path / "session.json"
    hub = ss.ScrcpySessionHub(dev, path, pin=True)
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    taps = []

    monkeypatch.setattr(dev, "connect", lambda: None)
    monkeypatch.setattr(dev, "screenshot", lambda: frame)
    monkeypatch.setattr(dev, "tap", lambda x, y: taps.append((x, y)))
    hub.start()
    try:
        info = hub.info()
        assert ss._rpc_once(info, {"op": "control_mode", "manual": True})["ok"]
        req = {"op": "manual_tap", "width": 1280, "height": 720, "x": 13, "y": 27}
        stale = ss._rpc_once(info, {**req, "width": 720, "height": 1280})
        assert not stale["ok"] and "横竖屏" in stale["error"] and taps == []
        assert ss._rpc_once(info, req)["ok"] and taps == [(13, 27)]
    finally:
        hub.shutdown(close_app=False)


@pytest.mark.parametrize("close_app", [True, False])
def test_explicit_scrcpy_stop_reports_force_stop_error_but_releases_stream(tmp_path, monkeypatch, capsys, close_app):
    from hiro.devices import scrcpy
    from hiro.devices import scrcpy_session as ss

    commands = []

    def adb(argv, timeout):
        commands.append(argv[3:])
        return 1, b"", b"force-stop denied"

    dev = ScrcpyDevice(serial="TEST", display="virtual", run=adb)
    path = tmp_path / "session.json"
    hub = ss.ScrcpySessionHub(dev, path, pin=True)
    closed = []
    monkeypatch.setattr(dev, "connect", lambda: None)
    monkeypatch.setattr(dev, "close", lambda: closed.append("stream"))
    monkeypatch.setattr(ss, "find_active_session", lambda **_: (path, hub.info()))
    hub.start()
    try:
        args = ["--session", "stop"]
        if not close_app:
            args.append("--no-close-app")
        assert scrcpy.main(args) == int(close_app)
        assert hub._done.wait(3) and closed == ["stream"] and not path.exists()
        output = capsys.readouterr()
        if close_app:
            assert commands == [["shell", "am", "force-stop", PACKAGE]]
            assert "未能确认停止" in output.err and "会话已关闭" not in output.out
        else:
            assert commands == [] and "仅释放虚拟屏" in output.out
    finally:
        hub.shutdown(close_app=False)


def test_hub_reconnect_identifies_new_virtual_display_without_starting_app(tmp_path, monkeypatch):
    """#414 CodeRabbit：视频自动重连（start_app=False）原来把 display_id 清空又不识别新虚拟屏，之后「连接游戏」
    （selection.prepare → prepare_app）一直报「scrcpy 虚拟屏尚未建立」。重连照样认出新建的虚拟屏，但不启动 / 迁移游戏。"""
    from hiro.devices import scrcpy_session as ss

    monkeypatch.setattr(ss, "_RECOVERY_COOLDOWN", 0.02)
    hub, sf, first, _events = _make_hub_rig(tmp_path, pin=True, persistent=True)
    second = _FakeScrcpyServer(
        first.codec_id, first.initial_w, first.initial_h, first.initial_config, first.initial_frame
    )
    adb = hub.dev._adb
    dumps = {"n": 0}

    def forward(*args, **kw):
        if args[:2] == ("forward", "tcp:0"):
            return f"{second.port}\n".encode()
        if args[-2:] == ("dumpsys", "display"):  # 重连：起 server 前旧屏已随旧 server 关掉，之后多出新屏 43
            dumps["n"] += 1
            return b"" if dumps["n"] == 1 else b'DisplayInfo{"scrcpy", displayId 43, ...}'
        return adb(*args, **kw)

    monkeypatch.setattr(hub.dev, "_adb", forward)
    info = ss.ping_session(sf)
    assert info is not None
    client = ss.ScrcpySessionClient(sf, info)
    try:
        client.shot()
        first.drop_video()
        deadline = time.monotonic() + 3
        while not (client.alive() and getattr(hub.dev, "display_id", None) == 43):
            assert time.monotonic() < deadline, f"display_id={getattr(hub.dev, 'display_id', None)}"
            time.sleep(0.05)
        assert ss.ping_session(sf)["display_id"] == 43
        assert pack_start_app(PACKAGE) not in second.read_control()
    finally:
        client.close()
        hub.shutdown(close_app=False)
        first.close()
        second.close()
