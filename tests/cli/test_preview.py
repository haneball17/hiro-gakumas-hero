from types import SimpleNamespace as NS

from hiro.cli import preview
from hiro.devices import scrcpy_session
from hiro.runtime import loop

import pytest


def test_manual_input_requires_takeover_and_checkpoint(tmp_path, monkeypatch):
    from hiro.devices.base import DeviceGone

    flag = tmp_path / "pause.flag"
    ready = flag.with_suffix(".flag.ready")
    job = NS(id="j1", state="running", flag=flag, pause_ready=ready.exists)
    mgr = NS(current=job, preview_session_file=None)
    body = {"job": "j1", "kind": "tap", "x": 0.5, "y": 0.25, "width": 720, "height": 1280}
    with pytest.raises(ValueError, match="接管"):
        preview.manual_input(mgr, body)
    mgr.current.state = "takeover"
    with pytest.raises(ValueError, match="检查点"):
        preview.manual_input(mgr, body)
    ready.touch()
    sent = []
    monkeypatch.setattr(preview, "session_info", lambda _path: (tmp_path / "session.json", {}))
    monkeypatch.setattr(preview, "_rpc_once", lambda info, req, **kw: sent.append(req) or {"ok": True})
    monkeypatch.setattr(scrcpy_session, "_rpc_once", lambda info, req, **kw: sent.append(req) or {"ok": True})
    assert preview.manual_input(mgr, body) == {"sent": True}
    assert sent == [
        {"op": "control_mode", "manual": True},
        {"op": "manual_tap", "width": 720, "height": 1280, "x": 360, "y": 320},
    ]
    manual = flag.with_suffix(".flag.manual")
    assert manual.exists()
    manual.unlink()
    with pytest.raises(ValueError, match="画面尺寸"):
        preview.manual_input(mgr, {**body, "width": 0})
    with pytest.raises(ValueError, match="超出"):
        preview.manual_input(mgr, {**body, "x": float("nan")})
    swipe = {**body, "kind": "swipe", "x2": 0.6, "y2": 0.6}
    with pytest.raises(ValueError, match="拖动时长"):
        preview.manual_input(mgr, {**swipe, "duration": 10})
    assert not manual.exists()

    def disconnect_after_send(info, req, **kw):
        if req["op"] == "control_mode":
            assert not manual.exists()
            return {"ok": True}
        assert req["op"] == "manual_swipe" and manual.exists()
        raise DeviceGone("拖动中断线")

    monkeypatch.setattr(preview, "_rpc_once", disconnect_after_send)
    with pytest.raises(DeviceGone, match="拖动中断线"):
        preview.manual_input(mgr, swipe)
    assert manual.exists()


def test_checkpoint_ack_exists_only_while_automation_is_waiting(tmp_path, monkeypatch):
    import threading

    flag = tmp_path / "pause.flag"
    flag.touch()
    monkeypatch.setattr(loop.pause_flag, "FLAG", flag)
    monkeypatch.setattr(loop.pause_flag, "ENABLED", True)
    monkeypatch.setattr(loop.pause_flag, "POLL", 0.01)
    monkeypatch.setattr(loop.pause_flag, "_state", {"since": None, "total": 0.0})
    flow = loop._Flow()
    entered = threading.Event()
    original = flow._go.wait

    def wait(timeout=None):
        entered.set()
        return original(timeout)

    monkeypatch.setattr(flow._go, "wait", wait)
    worker = threading.Thread(target=flow.wait)
    worker.start()
    try:
        assert entered.wait(2)
        assert flag.with_suffix(".flag.ready").exists()
    finally:
        flag.unlink(missing_ok=True)
        worker.join(2)
    assert not worker.is_alive()
    assert not flag.with_suffix(".flag.ready").exists()


def test_opening_checkpoint_pauses_without_run_watcher(tmp_path, monkeypatch):
    import threading

    flag = tmp_path / "pause.flag"
    flag.touch()
    monkeypatch.setattr(loop.pause_flag, "FLAG", flag)
    monkeypatch.setattr(loop.pause_flag, "ENABLED", True)
    monkeypatch.setattr(loop.pause_flag, "POLL", 0.01)
    monkeypatch.setattr(loop.pause_flag, "_state", {"since": None, "total": 0.0})
    rt = loop.Runtime(NS(name="test"), lambda img: None)
    ready = flag.with_suffix(".flag.ready")
    entered, passed = threading.Event(), threading.Event()
    touch = type(flag).touch

    def acknowledge(path, *args, **kwargs):
        touch(path, *args, **kwargs)
        if path == ready:
            entered.set()

    monkeypatch.setattr(type(flag), "touch", acknowledge)
    worker = threading.Thread(target=lambda: (rt.checkpoint(), passed.set()))
    worker.start()
    try:
        assert entered.wait(2)
        assert ready.exists() and not passed.is_set()
        assert loop.pause_flag.paused()
    finally:
        flag.unlink(missing_ok=True)
        worker.join(2)
    assert passed.is_set() and not ready.exists()
    assert not loop.pause_flag.paused()


def test_unavailable_stream_reports_chinese_error_as_json(monkeypatch):
    from hiro.devices.base import DeviceUnavailable

    def unavailable(_path):
        raise DeviceUnavailable("scrcpy 游戏会话尚未启动")

    sent = []
    monkeypatch.setattr(preview, "session_info", unavailable)
    preview.stream(NS(_send=lambda status, body: sent.append((status, body))))
    assert sent[0][0] == 503
    assert sent[0][1]["error"]["message"] == "scrcpy 游戏会话尚未启动"


@pytest.mark.parametrize("failure", [None, ConnectionResetError("连接重置"), EOFError("连接关闭")])
def test_resume_clears_the_pause_flag_when_preview_is_unavailable(tmp_path, monkeypatch, failure):
    from hiro.cli.jobs import KINDS, Job
    from hiro.cli.service import Manager

    manager = Manager(tmp_path)
    job = manager.current = Job(tmp_path, KINDS["selftest"], {})
    job.pause("用户接手", "takeover")
    assert job.flag.exists()
    job.scrcpy_session_file = tmp_path / "session.json"
    if failure is None:
        monkeypatch.setattr(preview, "ping_session", lambda _path: None)
    else:
        monkeypatch.setattr(preview, "ping_session", lambda _path: {})

        def disconnected(_info, req):
            assert req == {"op": "control_mode", "manual": False} and job.flag.exists()
            raise failure

        monkeypatch.setattr(scrcpy_session, "_rpc_once", disconnected)

    reply = manager.control("resume", None)

    assert reply["ok"] and reply["data"]["job"]["state"] == "running"
    assert not job.flag.exists()
    assert any(e["type"] == "log" and "无法通知 scrcpy" in e["text"] for e in job.events())


def test_failed_task_keeps_manual_game_control_without_rewriting_result(tmp_path, monkeypatch):
    job = NS(id="failed-job", state="failed")
    mgr = NS(current=job, preview_manual=False, preview_session_file=None)
    mode = []
    monkeypatch.setattr(preview, "set_takeover", lambda enabled, _path: mode.append(enabled))
    assert preview.control(mgr, {"manual": True}) == {"manual": True}
    monkeypatch.setattr(preview, "session_info", lambda _path: (tmp_path / "s.json", {}))
    sent = []
    monkeypatch.setattr(preview, "_rpc_once", lambda info, req, **kw: sent.append(req) or {"ok": True})
    monkeypatch.setattr(scrcpy_session, "_rpc_once", lambda info, req, **kw: sent.append(req) or {"ok": True})
    body = {"job": "failed-job", "kind": "tap", "x": 0.5, "y": 0.25, "width": 720, "height": 1280}
    assert preview.manual_input(mgr, body) == {"sent": True}
    assert sent[-1] == {"op": "manual_tap", "width": 720, "height": 1280, "x": 360, "y": 320}
    assert job.state == "failed"
    preview.control(mgr, {"manual": False})
    assert mode == [True, False]
    with pytest.raises(ValueError, match="接管"):
        preview.manual_input(mgr, body)


def test_idle_preview_control_cannot_bypass_a_live_task():
    mgr = NS(current=NS(id="live-job", state="running"), preview_manual=True)
    with pytest.raises(ValueError, match="自动任务仍在运行"):
        preview.control(mgr, {"manual": True})
    with pytest.raises(ValueError, match="接管"):
        preview.manual_input(mgr, {"job": "old-job"})


@pytest.mark.parametrize("existing", [None, "ephemeral", "persistent", "mismatched", "unreachable", "selftest"])
def test_job_start_matches_session_before_changing_it(tmp_path, monkeypatch, existing):
    from hiro.cli import jobs, keep_awake
    from hiro.devices.base import DeviceUnavailable
    from hiro.devices.scrcpy import PACKAGE

    kind = "selftest" if existing == "selftest" else "tower"
    job = jobs.Job(tmp_path, jobs.KINDS[kind], {})
    env = {"HIRO_DEVICE": "scrcpy", "HIRO_ADB": "TARGET", "HIRO_SCRCPY_CODEC": "hevc"}
    existing_path = tmp_path / "session-explicit.json"
    if existing:
        existing_path.touch()
        env[scrcpy_session.SESSION_ENV] = str(existing_path)
    monkeypatch.setattr(job, "child_env", lambda: env)
    acquired = {
        "serial": "TARGET",
        "display_mode": "virtual",
        "new_display": "720x1280/320",
        "codec": "h265",
        "package": PACKAGE,
        "alive": True,
        "persistent": True,
    }
    info = {"pid": 42, **acquired}
    if existing in ("mismatched", "selftest"):
        info.update(serial="OTHER", display_mode="main", persistent=False)
    elif existing == "ephemeral":
        info["persistent"] = False

    calls, spawns, children = [], [], []

    def spawn(path, **kw):
        assert kw["pin"] and kw["persistent"] and kw["codec"] == "h265"
        spawns.append(path)
        return acquired

    def popen(*a, **kw):
        children.append(kw["env"][scrcpy_session.SESSION_ENV])
        return NS(stdout=["finished\n"], wait=lambda *a: 0, pid=999)

    monkeypatch.setattr(scrcpy_session, "session_dir", lambda: tmp_path)
    monkeypatch.setattr(scrcpy_session, "_read_session_info", lambda _path: info)
    monkeypatch.setattr(scrcpy_session, "_pid_alive", lambda _pid: existing != "unreachable")
    monkeypatch.setattr(scrcpy_session, "_spawn_hub", spawn)
    monkeypatch.setattr(
        scrcpy_session,
        "ping_session",
        lambda path, **kw: info if path == existing_path and existing != "unreachable" else None,
    )
    monkeypatch.setattr(scrcpy_session, "_rpc_once", lambda info, req: calls.append((info, req)) or {"ok": True})
    monkeypatch.setattr(jobs.subprocess, "Popen", popen)
    monkeypatch.setattr(jobs.threading, "Thread", lambda *a, **k: NS(start=lambda: None))
    monkeypatch.setattr(keep_awake, "shared", lambda: None)
    monkeypatch.setattr(jobs, "dmm_window_rect", lambda: None)
    monkeypatch.setattr(job, "strategy_warnings", lambda: None)
    if existing == "mismatched":
        with pytest.raises(DeviceUnavailable, match="不匹配"):
            job.start()
        assert calls == spawns == children == []
        return

    job.start()
    if existing == "selftest":
        assert calls == spawns == [] and children == [str(existing_path)]
        assert job.scrcpy_session_file is None
        return
    reuse = existing in ("ephemeral", "persistent")
    assert job.scrcpy_session_file == (existing_path if reuse else spawns[0])
    assert children == [str(job.scrcpy_session_file)]
    expected = [(info, {"op": "pin", "owner_pid": None, "persistent": True})] if existing == "ephemeral" else []
    assert calls == [*expected, (info if reuse else acquired, {"op": "control_mode", "manual": False})]


def test_preview_never_falls_back_when_bound_session_is_gone(tmp_path, monkeypatch):
    from hiro.devices.base import DeviceUnavailable

    path = tmp_path / "task-session.json"
    monkeypatch.setattr(preview, "ping_session", lambda seen: None if seen == path else {"alive": True})
    monkeypatch.setattr(preview, "find_active_session", lambda: pytest.fail("不可重选设备"))
    with pytest.raises(DeviceUnavailable, match="任务的 scrcpy"):
        preview.set_takeover(False, path)
