"""Offline contract & behavioral tests for formation rename composed over GakuAutoTools primitives.

Validates option 1: Hiro composes G's real exported `input_text` and `input_backspace`
primitives inside `hiro.produce.formation_menu.rename`, preserving name protection,
read-back verification, cancel-on-error, exception recovery, and zero-write guards when
frozen, identity-mismatched, or missing capabilities.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from hiro.devices.gaku_autotools import (
    GakuAutoToolsDevice,
    InputFrozenError,
    SessionMismatchError,
)
from hiro.produce.formation_menu import NAME_FIELD, NAME_MAX, NAME_PENCIL, rename
from hiro.produce.formation_writer import Device as WriterDevice
from hiro_local_core import REQUIRED_SWITCH_CAPABILITIES

import numpy as np
import pytest

pytestmark = [pytest.mark.synthetic, pytest.mark.play_free]

ROOT = Path(__file__).resolve().parents[1]
R4G_VECTORS = ROOT / "compat/fixtures/r4g_protocol_vectors.json"


class _StubLease:
    def __init__(self, install_dir: Path, is_held: bool = True) -> None:
        self.install_dir = install_dir
        self.is_held = is_held

    def assert_held(self) -> None:
        if not self.is_held:
            raise RuntimeError("lease not held")


class _RenameSimTransport:
    """In-memory HTTP transport reproducing G's real exported status/tools and input endpoints."""

    def __init__(
        self,
        status_body: dict[str, Any],
        *,
        initial_header: str = "メモリー編成 1",
        corrupt_typed_to: str | None = None,
        hide_decide: bool = False,
        fail_type_with_timeout: bool = False,
        session_pid: int | None = None,
    ) -> None:
        self.status_body = dict(status_body)
        if session_pid is not None:
            self.status_body["pid"] = session_pid
        self.header = initial_header
        self.buffer = initial_header
        self.dialog_open = False
        self.corrupt_typed_to = corrupt_typed_to
        self.hide_decide = hide_decide
        self.fail_type_with_timeout = fail_type_with_timeout
        self.write_attempts: list[tuple[str, dict[str, Any] | None]] = []
        self.taps: list[tuple[int, int]] = []
        self.decisions_clicked = 0
        self.cancels_clicked = 0
        self.page = "menu"
        self._frame_seq = 0

    def request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        timeout: float = 5.0,
    ) -> tuple[int, dict[str, str], bytes]:
        if method == "GET" and path == "/health":
            return 200, {}, json.dumps({"ok": True}).encode("utf-8")
        if method == "GET" and path == "/status":
            return 200, {}, json.dumps(self.status_body).encode("utf-8")
        if method == "GET" and path.split("?", 1)[0] == "/frame.raw":
            self._frame_seq += 1
            raw = np.full((1280, 720, 3), 128, dtype=np.uint8).tobytes()
            return (
                200,
                {
                    "x-frame-format": "bgr24",
                    "x-frame-width": "720",
                    "x-frame-height": "1280",
                    "x-frame-source": "present",
                    "x-unity-frame": str(self._frame_seq),
                    "x-client-width": "720",
                    "x-client-height": "1280",
                    "x-game-pid": str(self.status_body.get("pid", 12345)),
                    "x-process-start-time": str(self.status_body.get("processStartTime", "2026-12-19T00:00:00Z")),
                },
                raw,
            )
        if method == "GET" and path == "/tools":
            tools = [
                {"name": "base.status"},
                {"name": "base.ui_snapshot"},
                {"name": "base.tap"},
                {"name": "base.swipe"},
            ]
            caps = set(self.status_body.get("capabilities") or [])
            if "input_text" in caps:
                tools.append({"name": "base.input_text"})
            if "input_backspace" in caps:
                tools.append({"name": "base.input_backspace"})
            return 200, {}, json.dumps({"ok": True, "tools": tools}).encode("utf-8")
        if method == "POST" and path.startswith("/input/"):
            self.write_attempts.append((path, body))
            if path == "/input/tap" and body is not None:
                x, y = int(body["x"]), int(body["y"])
                self.taps.append((x, y))
                if not self.dialog_open and abs(x - NAME_PENCIL[0]) < 30 and abs(y - NAME_PENCIL[1]) < 30:
                    self.dialog_open = True
                    self.page = "dialog"
                    self.buffer = self.header
                elif self.dialog_open and 1000 <= y <= 1200:
                    if x < 360:
                        self.cancels_clicked += 1
                        self.dialog_open = False
                        self.page = "menu"
                    else:
                        self.decisions_clicked += 1
                        self.header = self.buffer
                        self.dialog_open = False
                        self.page = "menu"
            elif path == "/input/backspace" and body is not None:
                n = int(body.get("count", 1))
                self.buffer = self.buffer[:-n] if n < len(self.buffer) else ""
            elif path == "/input/text" and body is not None:
                if self.fail_type_with_timeout:
                    raise TimeoutError("simulated timeout after POST /input/text")
                text = str(body.get("text", ""))
                self.buffer = self.corrupt_typed_to if self.corrupt_typed_to is not None else self.buffer + text
            return 200, {}, json.dumps({"ok": True, "accepted": True}).encode("utf-8")
        return 404, {}, json.dumps({"ok": False, "error": f"unhandled {method} {path}"}).encode("utf-8")

    def ocr_texts(self) -> list[tuple[str, float, tuple[int, int, int, int]]]:
        if self.page == "menu":
            return [
                ("メモリー編成", 0.99, (30, 30, 180, 60)),
                ("おまかせ", 0.99, (560, 940, 660, 970)),
                ("サポート編成", 0.99, (120, 1080, 280, 1120)),
                ("メモリー編成", 0.99, (420, 1080, 580, 1120)),
                ("1/20", 0.99, (60, 940, 130, 970)),
                (self.header, 0.99, (220, 110, 460, 140)),
            ]
        # Dialog open
        counter_y = NAME_FIELD[1] + 47
        rows = [
            ("編成名変更", 0.99, (260, 200, 460, 240)),
            ("キャンセル", 0.99, (120, 1080, 280, 1120)),
            (f"{len(self.buffer)}/14", 0.99, (480, counter_y - 12, 560, counter_y + 12)),
        ]
        if self.buffer:
            rows.append((self.buffer, 0.99, (196, NAME_FIELD[1] - 12, 430, NAME_FIELD[1] + 12)))
        if not self.hide_decide:
            rows.append(("決定", 0.99, (440, 1080, 600, 1120)))
        return rows


def _real_status_body(*, runtime_ready: bool = False) -> dict[str, Any]:
    bundle = json.loads(R4G_VECTORS.read_text(encoding="utf-8"))
    (sample,) = [item for item in bundle["samples"] if item["id"] == "status.ok"]
    body = dict(sample["body"])
    if runtime_ready:
        body.update(
            {
                "runtimeReady": True,
                "windowFound": True,
                "virtualInputReady": True,
                "textInputReady": True,
                "clientWidth": 720,
                "clientHeight": 1280,
                "pid": 12345,
                "processStartTime": "2026-12-19T00:00:00Z",
            }
        )
    return body


def _build_device(
    tmp_path: Path,
    transport: _RenameSimTransport,
    *,
    require_capabilities: bool = True,
) -> tuple[GakuAutoToolsDevice, WriterDevice]:
    gaku_dev = GakuAutoToolsDevice(
        host="127.0.0.1",
        port=1,
        token="test-token",
        install_dir=tmp_path,
        pending_dir=tmp_path / "pending",
        require_lease=True,
        require_guard_approval=False,
        keep_bottom=None,
        read_retries=0,
    )
    gaku_dev.attach_lease(_StubLease(tmp_path, is_held=True))
    gaku_dev._http = transport  # type: ignore[assignment]
    gaku_dev.connect()

    caps = gaku_dev.probe_capabilities()
    can_type = (not require_capabilities) or {"input_text", "input_backspace"}.issubset(caps)

    writer_dev = WriterDevice(
        shoot=gaku_dev.screenshot,
        click=lambda x, y: gaku_dev.tap(x, y),
        swipe=lambda x1, y1, x2, y2, dur: gaku_dev.swipe(x1, y1, x2, y2, dur),
        sleep=lambda _s: None,
        ocr=lambda _img: transport.ocr_texts(),
        calib=lambda _img, _tag: None,
        type_text=gaku_dev.type_text if can_type else None,
        backspace=gaku_dev.backspace if can_type else None,
    )
    return gaku_dev, writer_dev


def test_required_switch_capabilities_match_real_g_export() -> None:
    status = _real_status_body()
    exported = frozenset(status["capabilities"])
    assert "formation_rename_text" not in exported
    assert {"input_text", "input_backspace"}.issubset(REQUIRED_SWITCH_CAPABILITIES)
    assert "formation_rename_text" not in REQUIRED_SWITCH_CAPABILITIES
    assert REQUIRED_SWITCH_CAPABILITIES.issubset(exported)


def test_rename_happy_path_over_real_g_primitives(tmp_path: Path) -> None:
    transport = _RenameSimTransport(_real_status_body(runtime_ready=True), initial_header="メモリー編成 1")
    _gaku, writer = _build_device(tmp_path, transport)

    result = rename(writer, "Hiro HIF Vo")

    assert result == "renamed"
    assert transport.header == "Hiro HIF Vo"
    assert transport.decisions_clicked == 1
    assert transport.cancels_clicked == 0
    paths = [p for p, _ in transport.write_attempts]
    assert "/input/backspace" in paths
    assert "/input/text" in paths
    bs_body = next(b for p, b in transport.write_attempts if p == "/input/backspace")
    txt_body = next(b for p, b in transport.write_attempts if p == "/input/text")
    assert bs_body == {"count": NAME_MAX + 4, "activate": False}
    assert txt_body == {"text": "Hiro HIF Vo", "activate": False}


def test_rename_protects_custom_and_invalid_names_with_zero_writes(tmp_path: Path) -> None:
    transport = _RenameSimTransport(_real_status_body(runtime_ready=True), initial_header="My Custom Deck")
    _gaku, writer = _build_device(tmp_path, transport)

    assert "不改" in rename(writer, "Hiro HIF Vo")
    assert rename(writer, "My Custom Deck") == "same"
    assert "只" in rename(writer, "中文名") or "改" in rename(writer, "中文名") or rename(writer, "中文名") != "renamed"
    assert transport.write_attempts == []
    assert transport.header == "My Custom Deck"


def test_rename_readback_mismatch_cancels_without_saving(tmp_path: Path) -> None:
    transport = _RenameSimTransport(
        _real_status_body(runtime_ready=True),
        initial_header="メモリー編成 1",
        corrupt_typed_to="Hiro HIF Vi",
    )
    _gaku, writer = _build_device(tmp_path, transport)

    result = rename(writer, "Hiro HIF Vo")

    assert "没保存" in result
    assert transport.decisions_clicked == 0
    assert transport.cancels_clicked == 1
    assert transport.header == "メモリー編成 1"
    assert not transport.dialog_open


def test_rename_missing_decide_button_closes_dialog_without_saving(tmp_path: Path) -> None:
    transport = _RenameSimTransport(
        _real_status_body(runtime_ready=True),
        initial_header="メモリー編成 1",
        hide_decide=True,
    )
    _gaku, writer = _build_device(tmp_path, transport)

    result = rename(writer, "Hiro HIF Vo")

    assert "改名框" in result
    assert transport.decisions_clicked == 0
    assert transport.cancels_clicked == 1
    assert transport.header == "メモリー編成 1"
    assert not transport.dialog_open


def test_rename_missing_capabilities_writes_nothing(tmp_path: Path) -> None:
    status = _real_status_body(runtime_ready=True)
    status["textInputReady"] = False
    status["capabilities"] = [c for c in status["capabilities"] if c not in ("input_text", "input_backspace")]
    transport = _RenameSimTransport(status, initial_header="メモリー編成 1")
    _gaku, writer = _build_device(tmp_path, transport)

    result = rename(writer, "Hiro HIF Vo")

    assert "不能打字" in result
    assert transport.write_attempts == []
    assert transport.header == "メモリー編成 1"


def test_rename_frozen_or_identity_mismatch_stops_with_zero_further_writes(tmp_path: Path) -> None:
    # 1) Frozen device: zero writes before even clicking pencil
    t_frozen = _RenameSimTransport(_real_status_body(runtime_ready=True), initial_header="メモリー編成 1")
    gaku_frozen, writer_frozen = _build_device(tmp_path / "frozen", t_frozen)
    gaku_frozen._freeze_session("type_text", {"text": "prior"}, "simulated_prior_ambiguous_write")
    with pytest.raises(InputFrozenError):
        rename(writer_frozen, "Hiro HIF Vo")
    assert t_frozen.write_attempts == []

    # 2) Identity mismatch after connect: zero writes
    t_id = _RenameSimTransport(_real_status_body(runtime_ready=True), initial_header="メモリー編成 1")
    gaku_id, writer_id = _build_device(tmp_path / "id", t_id)
    t_id.status_body["pid"] = int(t_id.status_body["pid"]) + 999
    with pytest.raises(SessionMismatchError):
        gaku_id.type_text("Hiro")
    assert t_id.write_attempts == []
    assert writer_id.type_text is not None
