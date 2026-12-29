"""GakuAutoTools 设备层与输入安全冻结机制的模拟 HTTP 回归测试（任务 2）。"""

from __future__ import annotations

import http.server
import json
import threading
from typing import Any

from hiro.devices.gaku_autotools import (
    CapabilityMissingError,
    ErrorCode,
    FrameValidationError,
    GakuAutoToolsDevice,
    GakuConnectionLost,
    GakuDeviceError,
    GeometryChangedError,
    InputFrozenError,
    InputOutcome,
    PluginNotReadyError,
    SessionIdentity,
    SessionMismatchError,
    TokenRejectedError,
)

import numpy as np
import pytest


def _solid_bgr(w: int, h: int, color: tuple[int, int, int] = (20, 40, 80)) -> bytes:
    arr = np.empty((h, w, 3), dtype=np.uint8)
    arr[:, :] = color
    return arr.tobytes()


class _FakeGakuServer:
    """可控的本机 HTTP 模拟服务端，覆盖认证、BGR 帧、断连、响应丢失、进程切换、尺寸变化。"""

    def __init__(self, *, token: str = "secret-token-xyz"):
        self.token = token
        self.pid = 4242
        self.start_time = "2026-12-01T10:00:00Z"
        self.install_dir = r"E:\game\gakumas"
        self.runtime_ready = True
        self.version = "0.2.0-candidate"
        self.virtual_ready = True
        self.swipe = True
        self.window_found = True
        self.client_w = 540
        self.client_h = 960
        self.frame_w = 540
        self.frame_h = 960
        self.frame_format = "bgr24"
        self.frame_source = "present"
        self.unity_frame: int | None = 100
        self.frame_bytes = _solid_bgr(540, 960, (10, 20, 30))
        self.drop_next_input_response = False
        self.input_500_once = False
        self.support_text_input = False
        self.window_minimized = False
        self.keep_bottom = False
        self.active_scene = "Home"
        self.frame_503_remaining = 0
        self.frame_queue: list[bytes] = []
        self.received_inputs: list[tuple[str, dict[str, Any]]] = []
        self.request_log: list[tuple[str, str]] = []

        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _check_token(self) -> bool:
                got = self.headers.get("X-Gaku-Token", "")
                if parent.token and got != parent.token:
                    self.send_response(401)
                    self.end_headers()
                    self.wfile.write(b'{"error":"unauthorized"}')
                    return False
                return True

            def _send_json(self, code: int, obj: dict[str, Any]) -> None:
                raw = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:  # noqa: N802
                parent.request_log.append(("GET", self.path))
                if not self._check_token():
                    return
                if self.path.startswith("/health"):
                    self._send_json(200, {"ok": parent.runtime_ready, "ticks": parent.unity_frame or 0})
                    return
                if self.path.startswith("/status"):
                    self._send_json(
                        200,
                        {
                            "runtimeReady": parent.runtime_ready,
                            "windowFound": parent.window_found,
                            "clientWidth": parent.client_w,
                            "clientHeight": parent.client_h,
                            "frameProvider": parent.frame_source,
                            "pid": parent.pid,
                            "processStartTime": parent.start_time,
                            "gameRoot": parent.install_dir,
                            "version": parent.version,
                            "capabilities": [
                                "present_capture",
                                "unity_ui_snapshot",
                                "virtual_input",
                                "virtual_input_ready_signal",
                            ],
                            "virtualInputReady": parent.virtual_ready,
                            "textInputReady": parent.support_text_input,
                            "windowMinimized": parent.window_minimized,
                            "windowGuard": {
                                "keepBottom": parent.keep_bottom,
                                "unityMinimized": parent.window_minimized,
                            },
                        },
                    )
                    return
                if self.path.startswith("/tools"):
                    tools = [{"name": "base.tap"}]
                    if parent.swipe:
                        tools.append({"name": "base.swipe"})
                    if parent.support_text_input:
                        tools.extend([{"name": "input.text"}, {"name": "input.backspace"}])
                    self._send_json(200, {"tools": tools})
                    return
                if self.path.startswith("/ui/snapshot"):
                    self._send_json(
                        200, {"activeScene": parent.active_scene, "topScreen": parent.active_scene, "nodes": []}
                    )
                    return
                if self.path.startswith("/frame.raw"):
                    if parent.frame_503_remaining > 0:
                        parent.frame_503_remaining -= 1
                        self._send_json(503, {"ok": False, "error": "present capture busy"})
                        return
                    raw = parent.frame_queue.pop(0) if parent.frame_queue else parent.frame_bytes
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(len(raw)))
                    self.send_header("X-Frame-Format", parent.frame_format)
                    self.send_header("X-Frame-Width", str(parent.frame_w))
                    self.send_header("X-Frame-Height", str(parent.frame_h))
                    self.send_header("X-Frame-Source", parent.frame_source)
                    self.send_header("X-Game-Pid", str(parent.pid))
                    if parent.unity_frame is not None:
                        self.send_header("X-Unity-Frame", str(parent.unity_frame))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self._send_json(404, {"error": "not_found"})

            def do_POST(self) -> None:  # noqa: N802
                parent.request_log.append(("POST", self.path))
                if not self._check_token():
                    return
                length = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(length) if length > 0 else b"{}"
                payload = json.loads(raw.decode("utf-8"))

                if self.path == "/window/fit":
                    parent.client_w, parent.client_h = 720, 1280
                    parent.frame_w, parent.frame_h = 720, 1280
                    parent.frame_bytes = _solid_bgr(720, 1280, (25, 35, 45))
                    parent.unity_frame = (parent.unity_frame or 100) + 1
                    self._send_json(200, {"ok": True, "width": 720, "height": 1280})
                    return

                if self.path == "/input/guard":
                    parent.received_inputs.append((self.path, payload))
                    self._send_json(200, {"ok": True, "enabled": payload.get("enabled")})
                    return

                if self.path == "/window/guard":
                    if "keepBottom" in payload:
                        parent.keep_bottom = bool(payload["keepBottom"])
                    parent.received_inputs.append((self.path, payload))
                    self._send_json(200, {"ok": True, "keepBottom": parent.keep_bottom})
                    return

                if self.path in ("/input/text", "/input/backspace") and not parent.support_text_input:
                    self._send_json(404, {"error": "not_supported"})
                    return

                parent.received_inputs.append((self.path, payload))

                if parent.drop_next_input_response:
                    parent.drop_next_input_response = False
                    # 模拟输入已被服务端收到并执行，但连接突然断开导致响应丢失
                    self.connection.close()
                    return

                if parent.input_500_once:
                    parent.input_500_once = False
                    self._send_json(502, {"error": "ambiguous_gateway"})
                    return

                self._send_json(200, {"ok": True})

        self._httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


@pytest.fixture()
def server(tmp_path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HIRO_HOME", str(tmp_path))
    monkeypatch.delenv("HIRO_DMM_PENDING_DIR", raising=False)
    GakuAutoToolsDevice.clear_all_freezes()
    srv = _FakeGakuServer()
    try:
        yield srv
    finally:
        srv.close()
        GakuAutoToolsDevice.clear_all_freezes()


def _raw_dev(server: _FakeGakuServer, **kwargs: Any) -> GakuAutoToolsDevice:
    """Construct GakuAutoToolsDevice for low-level HTTP protocol tests without GuardedDevice/lease wrapper."""
    kwargs.setdefault("require_guard_approval", False)
    kwargs.setdefault("require_lease", False)
    return GakuAutoToolsDevice(host="127.0.0.1", port=server.port, token=server.token, **kwargs)


def test_rejects_non_localhost_and_redacts_token(server: _FakeGakuServer) -> None:
    with pytest.raises(GakuDeviceError) as exc_info:
        GakuAutoToolsDevice(host="192.168.1.5", port=server.port, token="super-secret-token")
    assert exc_info.value.code is ErrorCode.INVALID_HOST
    assert "super-secret-token" not in str(exc_info.value)

    bad = GakuAutoToolsDevice(host="127.0.0.1", port=server.port, token="wrong-secret-token")
    with pytest.raises(TokenRejectedError) as tok_exc:
        bad.connect()
    assert tok_exc.value.code is ErrorCode.TOKEN_REJECTED
    assert "wrong-secret-token" not in str(tok_exc.value)


def test_bgr_frame_validation_and_orientation_mapping(server: _FakeGakuServer) -> None:
    dev = _raw_dev(server)
    dev.connect()

    # 竖屏 540x960 -> 逻辑 720x1280
    img = dev.screenshot()
    assert img.shape == (1280, 720, 3)
    assert dev.orientation == "portrait"
    assert dev.last_frame_meta is not None
    assert dev.last_frame_meta.frame_source == "present"
    assert dev.last_frame_meta.unity_frame == 100
    assert dev.last_frame_meta.is_duplicate is False

    # 相同帧号 -> 标记重复帧
    dev.screenshot()
    assert dev.last_frame_meta.is_duplicate is True

    # 点击逻辑坐标 (360, 640) -> 客户区 (270, 480)，且 activate=False
    dev.tap(360, 640)
    assert dev.last_input_outcome is InputOutcome.SUBMITTED
    assert server.received_inputs[-1] == (
        "/input/tap",
        {"x": 270, "y": 480, "holdMs": 60, "activate": False},
    )

    # 滑动保留 durationMs 和 holdMs，且 activate=False（每次操作后需重新观测）
    dev.screenshot()
    dev.swipe(360, 1000, 360, 300, duration=0.45, hold=0.3)
    assert server.received_inputs[-1] == (
        "/input/swipe",
        {"x1": 270, "y1": 750, "x2": 270, "y2": 225, "durationMs": 450, "holdMs": 300, "fps": 60, "activate": False},
    )

    # 切到横屏 1280x720
    server.client_w, server.client_h = 1280, 720
    server.frame_w, server.frame_h = 1280, 720
    server.unity_frame = 101
    server.frame_bytes = _solid_bgr(1280, 720, (50, 60, 70))
    land = dev.screenshot()
    assert land.shape == (720, 1280, 3)
    assert dev.orientation == "landscape"

    # 非法帧格式
    server.frame_format = "rgba32"
    with pytest.raises(FrameValidationError) as fmt_exc:
        dev.screenshot()
    assert fmt_exc.value.code is ErrorCode.FRAME_ERROR
    server.frame_format = "bgr24"

    # 字节长度不匹配
    server.frame_bytes = b"\x01" * 100
    with pytest.raises(FrameValidationError):
        dev.screenshot()


def test_geometry_change_and_session_switch_invalidate_coordinates(server: _FakeGakuServer) -> None:
    dev = _raw_dev(server, require_identity=True)
    dev.connect()
    dev.screenshot()

    # 客户区尺寸在抓帧后发生 DPI/窗口缩放变化 -> 拒绝使用旧坐标点击
    server.client_w, server.client_h = 720, 1280
    with pytest.raises(GeometryChangedError) as geo_exc:
        dev.tap(360, 640)
    assert geo_exc.value.code is ErrorCode.GEOMETRY_CHANGED
    assert len(server.received_inputs) == 0

    # 重新抓帧后坐标恢复一致
    server.frame_w, server.frame_h = 720, 1280
    server.frame_bytes = _solid_bgr(720, 1280, (15, 25, 35))
    server.unity_frame = 105
    dev.screenshot()
    dev.tap(360, 640)
    assert len(server.received_inputs) == 1

    # 进程切换（PID 变化）-> 废弃当前会话与旧帧
    server.pid = 9999
    with pytest.raises(SessionMismatchError) as ses_exc:
        dev.screenshot()
    assert ses_exc.value.code is ErrorCode.SESSION_MISMATCH
    assert dev.last_frame_meta is None


@pytest.mark.parametrize("evidence", ["provider", "present", "hash", "sequence_only"])
def test_pre_send_change_cannot_clear_freeze(server: _FakeGakuServer, evidence: str) -> None:
    if evidence == "hash":
        server.unity_frame = None
    if evidence == "provider":
        server.frame_source = "external"
    dev = _raw_dev(server)
    dev.connect()
    dev.screenshot()

    if evidence != "sequence_only":
        server.frame_bytes = _solid_bgr(540, 960, (120, 180, 220))
    if evidence == "provider":
        server.unity_frame = 101
    server.drop_next_input_response = True
    with pytest.raises(InputFrozenError):
        dev.tap(360, 640)
    if evidence in ("present", "sequence_only"):
        server.unity_frame = 101

    with pytest.raises(InputFrozenError) as exc:
        dev.verify_frozen_outcome(
            lambda img, _: evidence == "sequence_only" or int(img[0, 0, 0]) > 100,
            timeout_s=0,
        )
    assert exc.value.outcome is InputOutcome.OUTCOME_UNKNOWN
    assert dev.is_input_frozen
    with pytest.raises(InputFrozenError):
        dev.tap(360, 640)
    assert len(server.received_inputs) == 1


def test_normal_input_request_budget(server: _FakeGakuServer) -> None:
    server.support_text_input = True
    dev = _raw_dev(server)
    dev.connect()
    dev.screenshot()
    server.request_log.clear()
    dev.tap(360, 640)
    dev.screenshot()
    dev.swipe(360, 900, 360, 300)
    dev.screenshot()
    dev.type_text("A")
    dev.screenshot()
    dev.backspace()
    assert server.request_log == [
        ("GET", "/status"),
        ("POST", "/input/tap"),
        ("GET", "/status"),
        ("GET", "/frame.raw"),
        ("GET", "/status"),
        ("GET", "/status"),
        ("POST", "/input/swipe"),
        ("GET", "/status"),
        ("GET", "/frame.raw"),
        ("GET", "/status"),
        ("POST", "/input/text"),
        ("GET", "/status"),
        ("GET", "/frame.raw"),
        ("GET", "/status"),
        ("POST", "/input/backspace"),
    ]


def test_ambiguous_input_freezes_session_until_manual_recovery(server: _FakeGakuServer) -> None:
    dev = _raw_dev(server)
    dev.connect()
    dev.screenshot()

    # 模拟点击生效但 HTTP 响应丢失
    server.drop_next_input_response = True
    with pytest.raises(InputFrozenError) as exc_info:
        dev.tap(360, 640)
    assert exc_info.value.outcome is InputOutcome.OUTCOME_UNKNOWN
    assert dev.is_input_frozen is True
    assert len(server.received_inputs) == 1

    # 覆盖：考试补点 / 改名取消 / 日常后续步骤 / 救援 / 重连同一会话 -> 全部被冻结拦截，原动作只发出一次！
    for follow_up in (
        lambda: dev.tap(360, 640),  # 考试补点 / 主循环重试
        lambda: dev.tap(200, 1150),  # 改名取消
        lambda: dev.swipe(360, 900, 360, 300),  # 日常后续滑动
        lambda: dev.tap(100, 100),  # 救援点击
    ):
        with pytest.raises(InputFrozenError) as blocked:
            follow_up()
        assert blocked.value.outcome is InputOutcome.PRE_SEND_REJECTED
    assert len(server.received_inputs) == 1

    # 重连同一会话仍受同一冻结约束
    reconnected = _raw_dev(server)
    reconnected.connect()
    assert reconnected.is_input_frozen is True
    with pytest.raises(InputFrozenError):
        reconnected.tap(360, 640)
    assert len(server.received_inputs) == 1

    # 只读预览在冻结期间仍可并行查询，且不会解除冻结
    preview_img, preview_meta = reconnected.preview_screenshot()
    assert preview_img.shape == (1280, 720, 3)
    assert preview_meta.frame_source == "present"
    assert reconnected.is_input_frozen is True

    server.unity_frame = 101
    server.frame_bytes = _solid_bgr(540, 960, (120, 180, 220))
    with pytest.raises(InputFrozenError) as refused:
        dev.verify_frozen_outcome(lambda img, _: int(img[0, 0, 0]) > 100)
    assert refused.value.frozen_action == exc_info.value.frozen_action
    assert reconnected.is_input_frozen
    with pytest.raises(InputFrozenError):
        reconnected.backspace()
    assert len(server.received_inputs) == 1

    assert dev.pending_action_record is not None
    dev.confirm_manual_recovery(dev.pending_action_record.action_id)
    assert not reconnected.is_input_frozen
    with pytest.raises(GeometryChangedError):
        dev.tap(180, 320)
    verified_img, verified_meta = dev.verify_frozen_outcome(lambda *_: False)
    assert verified_meta.unity_frame == 101
    assert int(verified_img[0, 0, 0]) > 100
    dev.tap(180, 320)
    assert len(server.received_inputs) == 2


def test_ambiguous_input_rejects_verification_without_polling(server: _FakeGakuServer) -> None:
    dev = _raw_dev(server)
    dev.connect()
    dev.screenshot()

    # 服务端返回 502（非确定错误）-> 冻结
    server.input_500_once = True
    with pytest.raises(InputFrozenError):
        dev.tap(360, 640)
    assert len(server.received_inputs) == 1

    server.request_log.clear()
    with pytest.raises(InputFrozenError) as refused:
        dev.verify_frozen_outcome(lambda *_: pytest.fail("unexpected callback"), timeout_s=0.5, poll_s=0.1)
    assert refused.value.outcome is InputOutcome.OUTCOME_UNKNOWN
    assert server.request_log == []
    assert dev.is_input_frozen is True
    assert len(server.received_inputs) == 1

    # 玩家确认恢复后解除冻结，且强制要求重新抓帧后再输入
    assert dev.pending_action_record is not None
    dev.confirm_manual_recovery(dev.pending_action_record.action_id)
    assert dev.is_input_frozen is False
    with pytest.raises(GeometryChangedError):
        dev.tap(360, 640)
    dev.screenshot()
    dev.tap(360, 640)
    assert len(server.received_inputs) == 2


def test_text_input_capability_gate_and_ascii_constraint(server: _FakeGakuServer) -> None:
    dev = _raw_dev(server)
    dev.connect()
    dev.screenshot()

    # v0.1.0 基线不支持 /input/text 和 /input/backspace -> 明确报 CapabilityMissingError
    with pytest.raises(CapabilityMissingError):
        dev.type_text("Hiro HIF Da")
    with pytest.raises(CapabilityMissingError):
        dev.backspace(3)

    # 启用候选包能力后支持受限改名输入，仍拦截非法字符
    server.support_text_input = True
    with pytest.raises(ValueError):
        dev.type_text("广编成")
    dev.type_text("Hiro HIF Da")
    dev.screenshot()
    dev.backspace(2)
    assert server.received_inputs[-2] == ("/input/text", {"text": "Hiro HIF Da", "activate": False})
    assert server.received_inputs[-1] == ("/input/backspace", {"count": 2, "activate": False})


def test_disconnect_and_not_ready_classification(server: _FakeGakuServer) -> None:
    server.runtime_ready = False
    dev = _raw_dev(server, read_retries=0)
    with pytest.raises(PluginNotReadyError) as exc_info:
        dev.connect()
    assert exc_info.value.code is ErrorCode.PLUGIN_NOT_READY

    server.runtime_ready = True
    dev.connect()
    server.close()
    with pytest.raises(GakuConnectionLost) as lost_exc:
        dev.screenshot()
    assert lost_exc.value.code is ErrorCode.CONNECTION_LOST


def test_identity_resolver_binds_when_status_omits_pid(server: _FakeGakuServer) -> None:
    from hiro.devices.gaku_autotools import SessionIdentity

    server.pid = 0
    server.start_time = ""
    server.install_dir = ""

    def fake_resolver(_port: int) -> SessionIdentity:
        return SessionIdentity(pid=8888, start_time="133700000000", install_dir=r"E:\game\gakumas")

    dev = _raw_dev(
        server,
        require_identity=True,
        identity_resolver=fake_resolver,
    )
    dev.connect()
    assert dev.session_identity is not None
    assert dev.session_identity.pid == 8888
    assert dev.session_identity.start_time == "133700000000"


def test_fit_window_and_input_guard(server: _FakeGakuServer) -> None:
    dev = _raw_dev(server)
    dev.connect()
    dev.screenshot()

    before, after = dev.fit_window()
    assert before == (540, 960)
    assert after == (720, 1280)
    assert dev.last_frame_meta is not None
    assert dev.last_frame_meta.native_size == (720, 1280)

    res = dev.set_input_guard(True)
    assert res["enabled"] is True
    assert server.received_inputs[-1] == ("/input/guard", {"enabled": True})


def test_formation_rename_propagates_input_frozen_without_cancel_click() -> None:
    from hiro.produce import formation_menu
    from hiro.produce.formation_writer import Device as WriterDevice

    clicks: list[tuple[int, int]] = []
    img = np.zeros((1280, 720, 3), dtype=np.uint8)

    def fake_ocr(_img):
        return [
            ("メモリー編成 1", 0.99, (220, 110, 420, 140)),
            ("サポート編成", 0.99, (80, 1080, 260, 1120)),
            ("メモリー編成", 0.99, (400, 1080, 580, 1120)),
            ("1/20", 0.99, (80, 930, 150, 960)),
            ("おまかせ", 0.99, (520, 930, 640, 960)),
        ]

    def frozen_click(x: int, y: int) -> None:
        clicks.append((x, y))
        raise InputFrozenError("点击铅笔响应丢失，已冻结", outcome=InputOutcome.OUTCOME_UNKNOWN)

    writer_dev = WriterDevice(
        shoot=lambda: img,
        click=frozen_click,
        swipe=lambda *a, **kw: None,
        sleep=lambda _s: None,
        ocr=fake_ocr,
        type_text=lambda _t: None,
        backspace=lambda _n: None,
    )
    with pytest.raises(InputFrozenError):
        formation_menu.rename(writer_dev, "Hiro HIF Da")
    # 关键：冻结后绝不触发 _close_rename_dialog 再次发点击
    assert len(clicks) == 1


def test_open_device_factory_gate_and_fit_dmm_window(
    tmp_path, monkeypatch: pytest.MonkeyPatch, server: _FakeGakuServer
) -> None:
    from hiro.devices import dmm_backend_name, open_device
    from hiro.runtime import play

    monkeypatch.delenv("HIRO_DMM_BACKEND", raising=False)
    monkeypatch.setenv("HIRO_GAKU_PORT", str(server.port))
    monkeypatch.setenv("HIRO_GAKU_TOKEN", server.token)
    assert dmm_backend_name({}) == "gaku-autotools"
    dev_gaku = open_device("dmm")
    assert isinstance(dev_gaku, GakuAutoToolsDevice)

    monkeypatch.setenv("HIRO_DMM_BACKEND", "dmm-win32")
    with pytest.raises(ValueError, match="迁移"):
        open_device("dmm")
    monkeypatch.delenv("HIRO_DMM_BACKEND", raising=False)

    # fit_dmm_window 在 GakuAutoToolsDevice 上自动调用 device.fit_window()
    notes: list[str] = []

    class _Session:
        def note(self, s: str) -> None:
            notes.append(s)

    monkeypatch.setenv("HIRO_DEVICE", "dmm")
    monkeypatch.delenv("HIRO_DMM_FIT", raising=False)
    from hiro.devices.dmm_lifecycle import prepare_gaku_task_device

    server.install_dir = str(tmp_path)
    lease = prepare_gaku_task_device(dev_gaku)
    assert lease is not None
    try:
        dev_gaku.screenshot()
        err = play.fit_dmm_window(dev_gaku, _Session())
    finally:
        lease.release()
    assert err is None
    assert any("540x960" in n and "720x1280" in n for n in notes)


def test_doctor_reports_separate_ui_frame_and_input_readiness(
    monkeypatch: pytest.MonkeyPatch, server: _FakeGakuServer
) -> None:
    from hiro.cli import cmd_doctor

    monkeypatch.setenv("HIRO_DEVICE", "dmm")
    monkeypatch.setenv("HIRO_DMM_BACKEND", "gakuautotools")
    monkeypatch.setenv("HIRO_GAKU_PORT", str(server.port))
    monkeypatch.setenv("HIRO_GAKU_TOKEN", server.token)

    item = cmd_doctor._platform(probe=True)
    assert item["ok"] is True
    assert "UI树=就绪" in item["detail"]
    assert "虚拟输入=就绪" in item["detail"]
    assert item["readiness"]["ui_readable"] is True
    assert item["readiness"]["virtual_input_ready"] is True
    assert item["readiness"]["text_input_ready"] is False


def test_close_game_uses_bound_exit_without_taskkill_in_gakuautotools_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    from hiro.runtime import close_game

    called_taskkill: list[list[str]] = []
    bound_called: list[str] = []

    monkeypatch.setattr(
        close_game,
        "_close_dmm_bound_instance",
        lambda env, *, why="": (bound_called.append(why), True)[1],
    )
    ok = close_game.close(
        "emulator",
        why="test",
        env={"HIRO_DEVICE": "dmm", "HIRO_DMM_BACKEND": "gakuautotools"},
        run=lambda cmd: (called_taskkill.append(cmd), 0)[1],
    )
    assert ok is True
    assert bound_called == ["test"]
    assert called_taskkill == []


def test_p2_live_transition_short_black_frame_recovers_without_exposing_black_frame(server: _FakeGakuServer) -> None:
    fake_now = [0.0]

    def clock() -> float:
        return fake_now[0]

    def sleep(dt: float) -> None:
        fake_now[0] += dt

    server.active_scene = "env_3d_live"
    server.frame_w, server.frame_h = 1280, 720
    server.client_w, server.client_h = 1280, 720
    black = _solid_bgr(1280, 720, (0, 0, 0))
    valid_live = _solid_bgr(1280, 720, (40, 80, 120))
    # 连续 3 帧全黑转场后恢复正常画面
    server.frame_queue = [black, black, black, valid_live, valid_live]
    server.frame_bytes = valid_live

    dev = _raw_dev(
        server,
        clock=clock,
        sleep=sleep,
        live_black_wait_s=5.0,
    )
    dev.connect()
    img = dev.screenshot()
    assert img.shape == (720, 1280, 3)
    assert img.any()
    assert dev.is_input_frozen is False
    assert dev.input_send_count == 0


def test_p2_live_persistent_black_frame_and_non_live_black_frame_distinguished(server: _FakeGakuServer) -> None:
    fake_now = [0.0]

    def clock() -> float:
        return fake_now[0]

    def sleep(dt: float) -> None:
        fake_now[0] += dt

    dev = _raw_dev(
        server,
        clock=clock,
        sleep=sleep,
        live_black_wait_s=1.0,
    )
    dev.connect()

    # 1. 非 LIVE 场景全黑帧 -> 立即区分报错，不盲目等待
    server.active_scene = "Home"
    server.frame_bytes = _solid_bgr(540, 960, (0, 0, 0))
    with pytest.raises(FrameValidationError) as non_live_exc:
        dev.screenshot()
    assert non_live_exc.value.details.get("kind") == "black_frame_outside_live"

    # 2. LIVE 转场持续全黑超时 -> 报 black_frame_live_timeout
    server.active_scene = "env_3d_live"
    server.frame_w, server.frame_h = 1280, 720
    server.client_w, server.client_h = 1280, 720
    server.frame_bytes = _solid_bgr(1280, 720, (0, 0, 0))
    with pytest.raises(FrameValidationError) as live_exc:
        dev.screenshot()
    assert live_exc.value.details.get("kind") == "black_frame_live_timeout"


def test_p2_frame_503_readonly_retry_and_minimized_invalidates_coords_without_freezing(server: _FakeGakuServer) -> None:
    dev = _raw_dev(
        server,
        sleep=lambda _s: None,
        capture_503_retries=2,
    )
    dev.connect()
    dev.screenshot()

    # 1. 抓帧 503 只读重查 2 次后恢复，绝不触发 InputFrozenError
    server.frame_503_remaining = 2
    img = dev.screenshot()
    assert img.any()
    assert dev.is_input_frozen is False

    # 2. 持续抓帧 503 耗尽重试 -> 报 capture_503_exhausted，仍不触发 InputFrozenError
    server.frame_503_remaining = 10
    with pytest.raises(FrameValidationError) as exc_503:
        dev.screenshot()
    assert exc_503.value.details.get("kind") == "capture_503_exhausted"
    assert dev.is_input_frozen is False

    # 3. 窗口最小化 -> 抓帧区分 window_minimized，作废旧坐标，且发送前拦截 tap（发送次数=0）
    server.frame_503_remaining = 0
    server.window_minimized = True
    server.client_w, server.client_h = 0, 0
    with pytest.raises(FrameValidationError) as min_exc:
        dev.screenshot()
    assert min_exc.value.details.get("kind") == "window_minimized"
    assert dev.last_frame_meta is None

    with pytest.raises(GeometryChangedError):
        dev.tap(360, 640)
    assert dev.input_send_count == 0
    assert dev.is_input_frozen is False

    # 4. 窗口还原并重新抓帧确认会话、几何与新画面后才允许发送输入
    server.window_minimized = False
    server.client_w, server.client_h = 540, 960
    dev.screenshot()
    dev.tap(360, 640)
    assert dev.input_send_count == 1


def test_p2_keep_bottom_config_and_never_unfreezes_unknown_input(server: _FakeGakuServer) -> None:
    # 1. keep_bottom=True / False 可作为候选配置切换
    dev_true = _raw_dev(server, keep_bottom=True)
    dev_true.connect()
    assert server.keep_bottom is True

    dev_true.set_keep_bottom(False)
    assert server.keep_bottom is False

    # 2. 输入结果不明冻结后，即使窗口最小化再还原、或重连/切换 keepBottom，也绝不自动解除冻结
    dev_true.screenshot()
    server.drop_next_input_response = True
    with pytest.raises(InputFrozenError):
        dev_true.tap(360, 640)
    assert dev_true.input_send_count == 1
    assert dev_true.is_input_frozen is True

    before_reconnect = len(server.received_inputs)
    dev_re = _raw_dev(server, keep_bottom=True)
    dev_re.connect()
    assert dev_re.is_input_frozen is True
    # connect 时冻结中不会主动发 /window/guard
    assert server.received_inputs[before_reconnect:] == []
    with pytest.raises(InputFrozenError) as blocked:
        dev_re.tap(360, 640)
    assert blocked.value.outcome is InputOutcome.PRE_SEND_REJECTED
    assert dev_re.input_send_count == 0  # 未再次发出输入


def test_non_live_transient_black_frame_recovers_and_persistent_fails(server: _FakeGakuServer) -> None:
    fake_now = [100.0]

    def clock() -> float:
        return fake_now[0]

    def sleep(dt: float) -> None:
        fake_now[0] += dt

    dev = _raw_dev(
        server,
        clock=clock,
        sleep=sleep,
        non_live_black_wait_s=0.6,
    )
    dev.connect()

    # 1. 非 LIVE 过场瞬时全黑（前 2 次全黑，第 3 次恢复正常帧）-> 自动恢复不冻结
    server.active_scene = "Home"
    normal_frame = _solid_bgr(540, 960, (12, 34, 56))
    black_frame = _solid_bgr(540, 960, (0, 0, 0))
    calls = {"n": 0}
    orig_frame = server.frame_bytes

    def _next_bytes():
        calls["n"] += 1
        return black_frame if calls["n"] <= 2 else normal_frame

    class _SeqServer:
        def __init__(self, srv):
            self.srv = srv

        def __enter__(self):
            self.orig = self.srv.frame_bytes
            return self

        def __exit__(self, *args):
            self.srv.frame_bytes = self.orig

    orig_grab = dev._grab_raw_bgr

    def _seq_grab(*, update_screen: bool = True):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise FrameValidationError("抓到全黑帧（像素全为 0）", details={"kind": "black_frame"})
        return orig_grab(update_screen=update_screen)

    dev._grab_raw_bgr = _seq_grab
    img = dev.screenshot()
    assert img.any()
    assert calls["n"] >= 3
    assert dev.is_input_frozen is False

    # 2. 非 LIVE 持续全黑超过 non_live_black_wait_s -> 仍抛出 black_frame_outside_live
    dev._grab_raw_bgr = orig_grab
    server.frame_bytes = black_frame
    with pytest.raises(FrameValidationError) as exc:
        dev.screenshot()
    assert exc.value.details.get("kind") == "black_frame_outside_live"
    server.frame_bytes = orig_frame


def test_freeze_survives_pid_upgrade_and_reconnect_when_status_initially_omits_pid(server: _FakeGakuServer) -> None:
    real_pid = server.pid
    server.pid = 0
    server.start_time = ""

    dev = _raw_dev(server)
    dev.connect()
    dev.screenshot()
    assert dev.session_identity is not None and dev.session_identity.pid is None

    server.drop_next_input_response = True
    with pytest.raises(InputFrozenError):
        dev.tap(360, 640)
    assert dev.is_input_frozen is True
    assert len(server.received_inputs) == 1

    # /status 随后补全真实 PID -> 冻结必须被单调迁移并持续阻断输入
    server.pid = real_pid
    server.start_time = "2026-12-11T00:00:00Z"
    dev.fetch_status()
    assert dev.session_identity is not None and dev.session_identity.pid == real_pid
    assert dev.is_input_frozen is True
    with pytest.raises(InputFrozenError):
        dev.tap(360, 640)
    assert len(server.received_inputs) == 1

    # 新连接实例以完整 PID 连入 -> 同样继承冻结
    reconnected = _raw_dev(server)
    reconnected.connect()
    assert reconnected.is_input_frozen is True
    with pytest.raises(InputFrozenError):
        reconnected.tap(360, 640)
    assert len(server.received_inputs) == 1

    assert reconnected.pending_action_record is not None
    reconnected.confirm_manual_recovery(reconnected.pending_action_record.action_id)
    assert dev.is_input_frozen is False
    reconnected.screenshot()
    reconnected.tap(360, 640)
    assert len(server.received_inputs) == 2


def test_text_without_baseline_requires_manual_recovery(server: _FakeGakuServer) -> None:
    server.support_text_input = True
    dev = _raw_dev(server)
    dev.connect()
    dev.screenshot()

    server.drop_next_input_response = True
    with pytest.raises(InputFrozenError):
        dev.type_text("A")
    assert dev.is_input_frozen is True

    with pytest.raises(InputFrozenError) as verify_same:
        dev.verify_frozen_outcome(lambda *_: True, timeout_s=0.1, poll_s=0.05)
    assert verify_same.value.outcome is InputOutcome.OUTCOME_UNKNOWN
    assert dev.is_input_frozen is True

    server.unity_frame = 101
    server.frame_bytes = _solid_bgr(540, 960, (120, 180, 220))
    with pytest.raises(InputFrozenError) as verify_later:
        dev.verify_frozen_outcome(lambda *_: True, timeout_s=0.1, poll_s=0.05)
    assert verify_later.value.outcome is InputOutcome.OUTCOME_UNKNOWN
    assert dev.is_input_frozen is True

    assert dev.pending_action_record is not None
    dev.confirm_manual_recovery(dev.pending_action_record.action_id)
    assert dev.is_input_frozen is False


@pytest.mark.parametrize("fault", ["directory", "start", "pid", "missing_directory"])
def test_factory_rejects_uncertain_identity_before_write(server, fault):
    from hiro_local.bridge.device_bridge import create_gaku_device

    dev = create_gaku_device(
        port=server.port, token=server.token, install_dir=server.install_dir, identity_resolver=lambda _: None
    )
    if fault == "directory":
        server.install_dir = r"E:\different"
    elif fault == "start":
        server.start_time = ""
    elif fault == "pid":
        server.pid = 0
    else:
        server.install_dir = ""
    with pytest.raises(SessionMismatchError):
        dev.connect()
    assert server.received_inputs == []


@pytest.mark.parametrize("failure", ["missing_loader", "wrong_gaku", "missing_gaku", "stale_log", "conflict", "ok"])
def test_prepare_hosted_first_post_requires_live_bundle(server, tmp_path, monkeypatch, failure):
    import shutil
    import time

    from hiro.devices.dmm_lifecycle import DmmAdmissionError, prepare_gaku_task_device
    from hiro_local.bridge.device_bridge import create_gaku_device

    from test_localify_migration import _setup_approved_hosted_game_dir
    from test_zh_h5_config import VERIFIED_G1_DLL

    game = tmp_path / "game"
    _setup_approved_hosted_game_dir(game)
    dll = game / "GakuLoader/plugins/GakuAutoTools.dll"
    shutil.copyfile(VERIFIED_G1_DLL, dll)
    log = game / "GakuLoader/Logs/gakuloader.log"
    server.install_dir = str(game)
    server.start_time = str((int(time.time()) + 11644473600 - 2) * 10_000_000)
    if failure == "missing_loader":
        (game / "version.dll").unlink()
    if failure == "wrong_gaku":
        dll.write_bytes(b"bad")
    if failure == "missing_gaku":
        log.write_text("Session started\n[ActivateSummary] order=[gakumas.localify]")
    if failure == "stale_log":
        server.start_time = str((int(time.time()) + 11644473600 + 15) * 10_000_000)
    if failure == "conflict":
        (game / "gakumas-local").mkdir()
        (game / "gakumas-local" / "config.json").write_text("{}")
    dev = create_gaku_device(port=server.port, token=server.token, install_dir=game, keep_bottom=True)

    def prepare():
        return prepare_gaku_task_device(dev, locale="zh-CN")

    if failure != "ok":
        with pytest.raises(DmmAdmissionError):
            prepare()
        assert not [r for r in server.request_log if r[0] == "POST"]
        return
    lease = prepare()
    assert server.keep_bottom
    lease.release()
    server.request_log.clear()
    for fn in (lambda: dev.set_keep_bottom(False), lambda: dev.set_input_guard(True), dev.fit_window):
        with pytest.raises(GakuDeviceError):
            fn()
    assert not [r for r in server.request_log if r[0] == "POST"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("version", ""),
        ("version", "unsupported"),
        ("virtual_ready", "false"),
        ("swipe", False),
        ("active_scene", ""),
        ("client_w", 123),
        ("frame_format", "bad"),
    ],
)
def test_task_requires_readiness_before_first_write(server, tmp_path, monkeypatch, field, value):
    from hiro.devices.dmm_lifecycle import DmmAdmissionError, prepare_gaku_task_device
    from hiro_local.bridge.device_bridge import create_gaku_device

    monkeypatch.setenv("HIRO_HOME", str(tmp_path))
    server.install_dir = str(tmp_path)
    setattr(server, field, value)
    dev = create_gaku_device(port=server.port, token=server.token, install_dir=tmp_path, keep_bottom=True)
    with pytest.raises(DmmAdmissionError):
        prepare_gaku_task_device(dev)
    assert dev.lease is None
    assert not [r for r in server.request_log if r[0] == "POST"]
