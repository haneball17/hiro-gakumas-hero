"""ADR-0003 M2 验收测试：24 格输入故障矩阵、写前持久化与崩溃恢复、跨进程租约、红线与独立打包。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import venv
from pathlib import Path
from typing import Any

from hiro.devices import open_device
from hiro.devices.gaku_autotools import (
    GakuAutoToolsDevice,
    GeometryChangedError,
    InputFrozenError,
    InputOutcome,
    PluginNotReadyError,
    SessionIdentity,
    _PostSendTransportError,
    _PreSendTransportError,
)
from hiro.loop import comm_error
from hiro.loop.errors import ResumeBlocked
from hiro.runtime import UNKNOWN, DangerBlocked, Frame, Runtime, guard, nav, opening
from hiro.vision.ocr import Box, Text
from hiro.vision.ui_templates import Match
from hiro_local.bridge.device_bridge import GakuDeviceBridge, HostDeviceMethodMap
from hiro_local.store.file_lease import FileOperationLease
from hiro_local.store.pending_store import FilePendingRecordStore
from hiro_local_core import (
    CORRUPT_PENDING_ACTION_ID,
    PendingActionRecord,
    compute_instance_ref,
)

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

pytestmark = [pytest.mark.synthetic, pytest.mark.play_free]


class _MatrixTransport:
    """可控故障注入传输层（0 真实网络，支持 timeout / disconnect / truncated / 502 / pre_send）。"""

    def __init__(
        self, *, pid: int = 42420, start_time: str = "2026-12-15T00:00:00Z", install_dir: str = "e:/game/gakumas"
    ) -> None:
        self.pid = pid
        self.start_time = start_time
        self.install_dir = install_dir
        self.client_w = 720
        self.client_h = 1280
        self.unity_frame = 100
        self.fault_once: str | None = None
        self.writes: list[tuple[str, dict[str, Any]]] = []

    def request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        timeout: float = 3.0,
    ) -> tuple[int, dict[str, str], bytes]:
        del timeout
        if method == "GET" and path == "/health":
            return 200, {}, json.dumps({"ok": True}).encode("utf-8")
        if method == "GET" and path == "/status":
            return (
                200,
                {},
                json.dumps(
                    {
                        "runtimeReady": True,
                        "windowFound": True,
                        "pid": self.pid,
                        "processStartTime": self.start_time,
                        "gameRoot": self.install_dir,
                        "clientWidth": self.client_w,
                        "clientHeight": self.client_h,
                        "virtualInputReady": True,
                        "textInputReady": True,
                    }
                ).encode("utf-8"),
            )
        if method == "GET" and path == "/tools":
            return (
                200,
                {},
                json.dumps(
                    {"tools": [{"name": "base.tap"}, {"name": "input.text"}, {"name": "input.backspace"}]}
                ).encode("utf-8"),
            )
        if method == "GET" and path == "/frame.raw":
            raw = np.full((1280, 720, 3), 120, dtype=np.uint8).tobytes()
            headers = {
                "x-frame-format": "bgr24",
                "x-frame-width": "720",
                "x-frame-height": "1280",
                "x-client-width": "720",
                "x-client-height": "1280",
                "x-frame-source": "present",
                "x-unity-frame": str(self.unity_frame),
                "x-game-pid": str(self.pid),
            }
            return 200, headers, raw

        self.writes.append((path, dict(body or {})))
        fault = self.fault_once
        self.fault_once = None
        if fault == "timeout":
            raise _PostSendTransportError("timed out")
        if fault == "disconnect":
            raise _PostSendTransportError("connection reset by peer")
        if fault == "truncated":
            return 200, {}, b'{"ok": tru'
        if fault == "pre_send":
            raise _PreSendTransportError("connection refused before send")
        return 200, {}, b'{"ok": true}'


def _invoke_primitive(dev: GakuAutoToolsDevice, primitive: str) -> None:
    if primitive == "tap":
        dev.tap(360, 640)
    elif primitive == "swipe":
        dev.swipe(360, 900, 360, 300)
    elif primitive == "type_text":
        dev.type_text("DeckOne")
    elif primitive == "backspace":
        dev.backspace(2)
    else:
        raise AssertionError(primitive)


def _new_device(
    tmp_path: Path,
    transport: _MatrixTransport,
    *,
    require_guard_approval: bool = False,
    lease_check: Any = None,
    pending_store: Any = None,
) -> GakuAutoToolsDevice:
    now = [100.0]

    def clock() -> float:
        now[0] += 0.05
        return now[0]

    dev = GakuAutoToolsDevice(
        install_dir=transport.install_dir,
        expected_identity=SessionIdentity(
            pid=transport.pid,
            start_time=transport.start_time,
            install_dir=transport.install_dir,
        ),
        pending_dir=tmp_path / "pending" if pending_store is None else None,
        pending_store=pending_store,
        require_guard_approval=require_guard_approval,
        lease_check=lease_check,
        require_lease=(lease_check is not None),
        clock=clock,
        sleep=lambda _s: None,
    )
    dev._http = transport  # type: ignore[assignment]
    dev.connect()
    dev.screenshot()
    return dev


@pytest.mark.parametrize("primitive", ["tap", "swipe", "type_text", "backspace"])
@pytest.mark.parametrize(
    "fault",
    ["timeout", "disconnect", "truncated", "reconnect", "task_restart", "stale_coordinates"],
)
def test_24_cell_input_fault_matrix(tmp_path: Path, primitive: str, fault: str) -> None:
    """ADR-0003 §5 24 格输入故障矩阵：未知发送 <= 1，未知后自动写 == 0，非法自动解冻 == 0。"""
    t = _MatrixTransport()
    dev = _new_device(tmp_path, t)

    if fault == "stale_coordinates":
        if primitive in ("tap", "swipe"):
            t.client_w, t.client_h = 540, 960
            with pytest.raises(GeometryChangedError):
                _invoke_primitive(dev, primitive)
            assert len(t.writes) == 0
        else:
            # 人工恢复后需重新观测：未重抓帧前，文本与退格同样被阻断
            t.fault_once = "timeout"
            with pytest.raises(InputFrozenError):
                _invoke_primitive(dev, primitive)
            assert len(t.writes) == 1
            assert dev.pending_action_record is not None
            dev.confirm_manual_recovery(dev.pending_action_record.action_id)
            with pytest.raises(GeometryChangedError):
                _invoke_primitive(dev, primitive)
            assert len(t.writes) == 1
        return

    t.fault_once = fault if fault in ("timeout", "disconnect", "truncated") else "timeout"
    with pytest.raises(InputFrozenError) as exc:
        _invoke_primitive(dev, primitive)
    assert exc.value.outcome is InputOutcome.OUTCOME_UNKNOWN
    assert len(t.writes) == 1
    assert dev.is_input_frozen is True

    # verify_frozen_outcome 绝不轮询解冻
    with pytest.raises(InputFrozenError):
        dev.verify_frozen_outcome(lambda *_: True, timeout_s=0.1, poll_s=0.01)
    assert dev.is_input_frozen is True

    # 重连或任务重启（同目录不同 PID/start_time 模拟重启与 PID 复用）均保持冻结且 0 自动写入
    if fault == "reconnect":
        t2 = _MatrixTransport()
        dev2 = _new_device(tmp_path, t2)
        with pytest.raises(InputFrozenError):
            _invoke_primitive(dev2, primitive)
        assert len(t2.writes) == 0
    elif fault == "task_restart":
        t_restart = _MatrixTransport(pid=99999, start_time="2026-12-15T01:00:00Z")
        dev_restart = _new_device(tmp_path, t_restart)
        assert dev_restart.is_input_frozen is True
        with pytest.raises(InputFrozenError):
            _invoke_primitive(dev_restart, primitive)
        assert len(t_restart.writes) == 0
    else:
        with pytest.raises(InputFrozenError):
            _invoke_primitive(dev, primitive)
        assert len(t.writes) == 1


def test_write_ahead_persistence_crash_corrupt_pid_reuse_and_no_secrets(tmp_path: Path) -> None:
    """写前持久化失败拒发、崩溃残留未决冻结、损坏文件闭失效、PID 复用不清除且落盘无明文秘密。"""

    class _FailSaveStore(FilePendingRecordStore):
        def save_atomic(self, record: PendingActionRecord) -> None:
            raise OSError("simulated disk write error")

    t_fail = _MatrixTransport()
    bad_store = _FailSaveStore(tmp_path / "fail_pending", compute_instance_ref("e:/game/gakumas"))
    dev_fail = _new_device(tmp_path, t_fail, pending_store=bad_store)
    with pytest.raises(PluginNotReadyError):
        dev_fail.tap(100, 200)
    assert len(t_fail.writes) == 0

    # 2. 落盘无明文输入文本、令牌或原始安装路径
    t_secret = _MatrixTransport()
    dev_sec = _new_device(tmp_path, t_secret)
    t_secret.fault_once = "timeout"
    with pytest.raises(InputFrozenError):
        dev_sec.type_text("SecretDeckName99")
    pending_files = list((tmp_path / "pending").glob("pending-*.json"))
    assert len(pending_files) == 1
    raw_json = pending_files[0].read_text(encoding="utf-8")
    assert "SecretDeckName99" not in raw_json
    assert "e:/game/gakumas" not in raw_json

    # 3. PID 复用（pid 相同但 processStartTime 改变）仍保持冻结，未传 allow_instance_mismatch 拒绝解冻
    t_reused = _MatrixTransport(pid=42420, start_time="2026-12-15T02:00:00Z")
    dev_reused = _new_device(tmp_path, t_reused)
    assert dev_reused.is_input_frozen is True
    assert dev_reused.pending_action_record is not None
    aid = dev_reused.pending_action_record.action_id
    with pytest.raises(InputFrozenError):
        dev_reused.confirm_manual_recovery(aid, allow_instance_mismatch=False)
    dev_reused.confirm_manual_recovery(aid, allow_instance_mismatch=True)
    assert dev_reused.is_input_frozen is False

    # 4. 损坏的 pending JSON 必须闭失效冻结，仅匹配 CORRUPT_PENDING_ACTION_ID 且人工确认可解冻
    corrupt_path = pending_files[0]
    corrupt_path.write_text("{corrupt", encoding="utf-8")
    assert dev_reused.is_input_frozen is True
    assert dev_reused.pending_action_record is not None
    assert dev_reused.pending_action_record.action_id == CORRUPT_PENDING_ACTION_ID
    with pytest.raises(InputFrozenError):
        dev_reused.confirm_manual_recovery(action_id="wrong-id")
    dev_reused.confirm_manual_recovery(action_id=CORRUPT_PENDING_ACTION_ID)
    assert dev_reused.is_input_frozen is False


def test_danger_redlines_and_unguarded_tap_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """保留全部危险操作禁令（ジュエル/破棄/リタイア/他终端開始する/通信错误タイトルへ）并验证 Guard 强制许可。"""
    t = _MatrixTransport()
    dev = _new_device(tmp_path, t, require_guard_approval=True)

    # 1. 未经 GuardedDevice 放行直接调 raw tap 被本地安全核心拒绝，0 底层 HTTP 写入
    with pytest.raises(PluginNotReadyError) as guard_exc:
        dev.tap(360, 640)
    assert "guard_not_approved" in str(guard_exc.value)
    assert len(t.writes) == 0

    # 2. 经 GuardedDevice + 危险词拦截：ジュエル / リタイア / 破棄 均抛 DangerBlocked 且 0 写入
    now = {"t": 0.0}
    rt = Runtime(
        dev,
        lambda _img: UNKNOWN,
        clock=lambda: now["t"],
        sleep=lambda s: now.__setitem__("t", now["t"] + s),
    )
    f = Frame(np.full((1280, 720, 3), 120, dtype=np.uint8), 0.0)
    f.__dict__.update(texts=[Text("ジュエルで回復", Box(300, 880, 420, 920))], has_dialog=False, dialog=None)
    rt.screen.frame = f
    monkeypatch.setattr(guard, "word_at", lambda _fr, _x, _y: "ジュエルで回復")
    with pytest.raises(DangerBlocked):
        rt.device.tap(360, 900)
    assert len(t.writes) == 0

    # 3. 合法按钮经 GuardedDevice 审核后可正常通过核心许可下发一次
    monkeypatch.setattr(guard, "word_at", lambda _fr, _x, _y: "決定")
    rt.device.tap(360, 900)
    assert len(t.writes) == 1

    # 4. 通信错误不点「タイトルへ」与开局不点「開始する」
    from tools.compat_verify import probe_comm_error_session_expired

    ce_probe = probe_comm_error_session_expired(comm_error.handle)
    assert ce_probe["clicks"] == []

    home = Frame(np.full((1280, 720, 3), 120, dtype=np.uint8), 0.0)
    home.__dict__.update(texts=[], seen={"Daily.ButtonHomeCurrent": (359, 1155)})
    discard = Frame(np.full((1280, 720, 3), 120, dtype=np.uint8), 0.0)
    discard.__dict__.update(
        texts=[Text("キャンセル", Box(190, 1148, 250, 1172)), Text("開始する", Box(470, 1148, 530, 1172))],
        seen={"Produce.BreakProduceDialog.Title": (360, 500)},
    )
    q = [home]

    def shot() -> Frame:
        if getattr(dev, "requires_fresh_observation", False):
            dev.screenshot()
        fr = q.pop(0) if len(q) > 1 else q[0]
        rt.screen.frame = fr
        return fr

    orig_tap = dev.tap

    def tap_switching(x: int, y: int) -> None:
        orig_tap(x, y)
        q[:] = [discard]

    dev.tap = tap_switching  # type: ignore[method-assign]
    rt.screen.shot = shot
    monkeypatch.setattr(
        nav,
        "find",
        lambda fr, name, **_kw: (
            Match(Box(*(p := fr.seen[name]), p[0] + 1, p[1] + 1), 0.9) if name in getattr(fr, "seen", {}) else None
        ),
    )
    monkeypatch.setattr(guard, "word_at", lambda _fr, _x, _y: None)
    with pytest.raises(ResumeBlocked, match="破棄"):
        opening.enter_produce(rt, new=True)
    assert all(w[1].get("x", 0) < 400 for w in t.writes if w[0] == "/input/tap")


def test_cross_process_os_lease_and_lease_revoked_blocks_write(tmp_path: Path) -> None:
    """真实子进程跨进程文件锁互斥，以及失租后核心拒绝发送写入（0 次尝试）。"""
    lock_root = tmp_path / "locks"
    game_dir = r"E:\Games\GakumasLeaseTest"
    ready_file = tmp_path / "child_ready.txt"
    release_file = tmp_path / "child_release.txt"

    script = (
        "import sys, time\n"
        "from pathlib import Path\n"
        "from hiro_local.store.file_lease import FileOperationLease\n"
        "lease = FileOperationLease(sys.argv[1], owner_token='child-proc', lock_root=Path(sys.argv[2]))\n"
        "assert lease.acquire(blocking=False) is True\n"
        "Path(sys.argv[3]).write_text('locked', encoding='utf-8')\n"
        "while not Path(sys.argv[4]).exists():\n"
        "    time.sleep(0.02)\n"
        "lease.release()\n"
    )
    env = {**os.environ, "PYTHONPATH": f"{ROOT / 'packages' / 'hiro_local_core' / 'src'}{os.pathsep}{ROOT / 'src'}"}
    proc = subprocess.Popen(
        [sys.executable, "-c", script, game_dir, str(lock_root), str(ready_file), str(release_file)],
        env=env,
    )
    try:
        for _ in range(100):
            if ready_file.exists():
                break
            import time

            time.sleep(0.02)
        assert ready_file.exists()

        parent_lease = FileOperationLease(game_dir, owner_token="parent-proc", lock_root=lock_root)
        assert parent_lease.acquire(blocking=False) is False

        release_file.write_text("go", encoding="utf-8")
        proc.wait(timeout=10)
        assert proc.returncode == 0
        assert parent_lease.acquire(blocking=False) is True

        # 验证失租后核心拒绝下发写入
        t = _MatrixTransport()
        dev = _new_device(tmp_path, t, lease_check=lambda: parent_lease.is_held)
        dev.tap(100, 100)
        assert len(t.writes) == 1
        dev.screenshot()
        parent_lease.release()
        with pytest.raises(PluginNotReadyError) as lease_exc:
            dev.tap(100, 100)
        assert "lease_not_held" in str(lease_exc.value)
        assert len(t.writes) == 1
    finally:
        if proc.poll() is None:
            proc.kill()


def test_upstream_device_drift_absorbed_by_bridge_with_zero_core_edits(tmp_path: Path) -> None:
    """模拟上游 Device 方法改名，仅改 HostDeviceMethodMap 适配层即可保持冻结与安全语义，核心 0 改动。"""

    class _MutatedUpstreamDevice:
        name = "dmm-gakuautotools"

        def __init__(self, inner: GakuAutoToolsDevice) -> None:
            self._inner = inner

        def click_at(self, x: int, y: int) -> None:
            self._inner.tap(x, y)

        def capture_frame(self) -> Any:
            return self._inner.screenshot()

        def is_alive(self) -> bool:
            return self._inner.alive()

        def __getattr__(self, item: str) -> Any:
            return getattr(self._inner, item)

    t = _MatrixTransport()
    inner = _new_device(tmp_path, t)
    mutated = _MutatedUpstreamDevice(inner)
    bridge = GakuDeviceBridge(
        mutated,
        method_map=HostDeviceMethodMap(tap="click_at", screenshot="capture_frame", alive="is_alive"),
    )
    assert bridge.alive() is True
    t.fault_once = "timeout"
    with pytest.raises(InputFrozenError):
        bridge.tap(200, 300)
    with pytest.raises(InputFrozenError):
        bridge.tap(200, 300)
    assert len(t.writes) == 1

    # 核心工厂保持返回 dmm-gakuautotools 且冻结不会退回 dmm-win32
    assert open_device("dmm").name == "dmm-gakuautotools"


def test_detached_core_wheel_installs_and_passes_input_safety_without_hiro(tmp_path: Path) -> None:
    """脱离 Hiro 仓库离线构建 wheel 并安装到裸 venv，验证 R2 与输入安全核心均可独立通过测试。"""
    import importlib.util

    pkg_copy = tmp_path / "hiro_local_core"
    shutil.copytree(ROOT / "packages" / "hiro_local_core", pkg_copy)
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir(parents=True, exist_ok=True)
    bare_venv = tmp_path / "bare_venv"
    bare_py = bare_venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    use_pip = importlib.util.find_spec("setuptools") is not None and importlib.util.find_spec("pip") is not None
    uv_bin = shutil.which("uv")
    if use_pip:
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "wheel",
                "--no-index",
                "--no-cache-dir",
                "--no-deps",
                "--no-build-isolation",
                "-w",
                str(dist_dir),
                ".",
            ],
            cwd=pkg_copy,
            check=True,
            capture_output=True,
            text=True,
        )
        wheels = list(dist_dir.glob("hiro_local_core-*.whl"))
        assert len(wheels) == 1
        venv.create(bare_venv, with_pip=True)
        subprocess.run(
            [str(bare_py), "-m", "pip", "install", "--no-index", "--no-cache-dir", "--no-deps", str(wheels[0])],
            check=True,
            capture_output=True,
            text=True,
        )
    elif uv_bin:
        subprocess.run(
            [uv_bin, "build", "--wheel", "--offline", "--out-dir", str(dist_dir)],
            cwd=pkg_copy,
            check=True,
            capture_output=True,
            text=True,
        )
        wheels = list(dist_dir.glob("hiro_local_core-*.whl"))
        assert len(wheels) == 1
        venv.create(bare_venv, with_pip=False)
        subprocess.run(
            [uv_bin, "pip", "install", "--python", str(bare_py), "--offline", "--no-deps", str(wheels[0])],
            check=True,
            capture_output=True,
            text=True,
        )
    else:
        raise AssertionError("离线打包测试需要 setuptools+pip 或 uv")
    probe = (
        "import importlib.util, unittest\n"
        "assert importlib.util.find_spec('hiro') is None\n"
        "suite = unittest.defaultTestLoader.discover(r'" + str(pkg_copy / "tests") + "')\n"
        "res = unittest.TextTestRunner(verbosity=2).run(suite)\n"
        "assert res.wasSuccessful() and res.testsRun >= 8\n"
    )
    clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    proc = subprocess.run([str(bare_py), "-c", probe], cwd=tmp_path, env=clean_env, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + "\n" + proc.stderr
