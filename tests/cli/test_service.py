"""hiro 服务：真起一个后台进程（127.0.0.1），用内置的 selftest 任务种类（只打印几行，不碰游戏）。"""

import json
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import pytest

pytestmark = pytest.mark.synthetic


@pytest.fixture
def service(hiro_home):
    yield
    from hiro.cli import client

    client.shutdown()


def start(run_cli, *argv):
    code, env = run_cli("run", "start", *argv)
    assert code == 3, env
    return run_cli("confirm", env["data"]["pending"]["id"])


def wait_state(run_cli, want, timeout=15, *, pause_ready=None):
    t0 = time.time()
    while time.time() - t0 < timeout:
        _, env = run_cli("run", "status")
        cur = env["data"]["current"] or (env["data"]["recent"] or [None])[0]
        if cur and cur["state"] in want and (pause_ready is None or cur["pause_ready"] is pause_ready):
            return cur
        time.sleep(0.2)
    raise AssertionError(f"等不到 {want}：{env}")


def test_status_spawns_the_service(run_cli, service, hiro_home):
    code, env = run_cli("run", "status")
    assert code == 0 and env["data"]["current"] is None
    info = json.loads((hiro_home / "service.json").read_text())
    assert info["port"] and info["token"]


def test_prepare_start_creates_the_same_pending_without_starting_a_job(run_cli, service, hiro_home):
    from hiro.cli import client

    _, cli = run_cli("run", "start", "selftest", "--seconds", "1")
    env = client.call("run/prepare-start", {"args": ["selftest", "--seconds", "1"]})
    assert env["ok"] and env["exit"] == 3
    rec = env["data"]["pending"]
    old = cli["data"]["pending"]
    assert {k: rec[k] for k in ("command", "args", "summary", "access")} == {
        k: old[k] for k in ("command", "args", "summary", "access")
    }
    assert client.data("status") == {"current": None, "recent": [], "preview_manual": False}
    assert (hiro_home / "pending" / f"{rec['id']}.json").is_file()
    assert run_cli("confirm", rec["id"])[1]["data"]["job"]["kind"] == "selftest"
    assert run_cli("confirm", rec["id"])[1]["error"]["code"] == "pending_unknown"


def test_prepare_start_rejects_invalid_input_without_writing_pending(service, hiro_home):
    from hiro.cli import client

    client.call("ping")
    with pytest.raises(urllib.error.HTTPError) as exc:
        client._post(client._info(), "run/prepare-start", {"args": ["selftest", 1]})
    assert exc.value.code == 400
    env = client.call("run/prepare-start", {"args": ["hajime", "--command", "new"]})
    assert env["ok"] is False and env["exit"] == 2 and env["error"]["code"] == "bad_args"
    assert not list((hiro_home / "pending").glob("*.json"))


def test_prepare_start_serializes_requests_without_blocking_status(hiro_home, monkeypatch):
    from hiro.cli import client, main
    from hiro.cli.service import make_server

    first_started, second_received, second_started, release_first = (threading.Event() for _ in range(4))

    def run(argv):
        if argv[-1] == "daily":
            first_started.set()
            assert release_first.wait(5)
        else:
            second_started.set()
        return 3, {"ok": True, "data": {"kind": argv[-1]}}

    monkeypatch.setattr(main, "run", run)
    srv, token = make_server(hiro_home)
    handle = srv.RequestHandlerClass.do_POST

    def signal_dispatch(handler):
        if handler.path == "/run/prepare-start" and first_started.is_set():
            second_received.set()
        return handle(handler)

    monkeypatch.setattr(srv.RequestHandlerClass, "do_POST", signal_dispatch)
    worker = threading.Thread(target=srv.serve_forever)
    worker.start()
    info = {"port": srv.server_port, "token": token}
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(client._post, info, "run/prepare-start", {"args": ["daily"]})
            try:
                assert first_started.wait(3)
                second = pool.submit(client._post, info, "run/prepare-start", {"args": ["selftest"]})
                assert second_received.wait(3)
                assert not second_started.wait(0.25)
                assert client._post(info, "status", {}, timeout=2)["data"]["current"] is None
            finally:
                release_first.set()
            assert first.result(timeout=3)["data"]["kind"] == "daily"
            assert second.result(timeout=3)["data"]["kind"] == "selftest"
    finally:
        srv.shutdown()
        worker.join()
        srv.server_close()


def test_prepare_start_streams_preview_and_checks_resident_without_http(hiro_home, monkeypatch):
    from hiro.bench_bridge import resident
    from hiro.cli import main
    from hiro.cli.service import make_server

    finish_check = threading.Event()
    monkeypatch.setattr(resident.preflight, "builtin_uinet", lambda: True)
    monkeypatch.delenv("GKMS_UINET_MODEL", raising=False)

    def no_loopback(*_args, **_kw):
        raise AssertionError("服务请求不应回连自己的 UINet 接口")

    def ready(self, *, wait):
        assert wait and finish_check.wait(3)
        return {"spec": resident.algo_spec(), "generation": 3}

    def run(argv, *, on_exam_pending):
        assert argv == ["run", "start", "hajime"]
        on_exam_pending({"ok": True, "data": {"exam_check_pending": True, "pending": {"id": "first"}}})
        assert resident.ready(wait=True) == 3
        return 3, {"ok": True, "data": {"pending": {"id": "first"}, "exam_warning": ""}}

    monkeypatch.setattr(resident.client, "post_if_running", no_loopback)
    monkeypatch.setattr(resident.ResidentUINet, "ready", ready)
    monkeypatch.setattr(main, "run", run)
    srv, token = make_server(hiro_home)
    worker = threading.Thread(target=srv.serve_forever, daemon=True)
    worker.start()
    try:
        req = urllib.request.Request(  # noqa: S310 仅本机测试服务
            f"http://127.0.0.1:{srv.server_port}/run/prepare-start",
            data=b'{"args":["hajime"],"preview":true}',
            headers={"X-Hiro-Token": token},
        )
        with urllib.request.urlopen(req, timeout=5) as response:  # noqa: S310 仅本机测试服务
            assert json.loads(response.readline())["data"]["exam_check_pending"] is True
            finish_check.set()
            final = json.loads(response.readline())
            assert final["exit"] == 3 and final["data"]["pending"]["id"] == "first"
    finally:
        finish_check.set()
        srv.shutdown()
        worker.join()
        srv.server_close()


def test_selftest_job_streams_events_until_done(run_cli, service):
    code, env = start(run_cli, "selftest", "--seconds", "1")
    assert code == 0 and env["data"]["job"]["kind"] == "selftest"
    job = env["data"]["job"]["id"]
    wait_state(run_cli, {"done"})
    _, env = run_cli("run", "events", "--job", job)
    evs = env["data"]["events"]
    assert any(e["type"] == "log" and "selftest 1" in e["text"] for e in evs)
    assert evs[-1]["type"] == "done"
    assert [e["seq"] for e in evs] == list(range(len(evs)))
    _, env = run_cli("run", "events", "--job", job, "--since", str(len(evs) - 1))
    assert len(env["data"]["events"]) == 1


def test_second_job_is_busy(run_cli, service):
    start(run_cli, "selftest", "--seconds", "5")
    _code, env = start(run_cli, "selftest", "--seconds", "1")
    assert env["ok"] is False and env["error"]["code"] == "busy"
    run_cli("run", "stop")
    wait_state(run_cli, {"stopped"})


def test_pause_takeover_resume_use_the_flag(run_cli, service):
    from pathlib import Path

    _, env = start(run_cli, "selftest", "--seconds", "5")
    flag = Path(env["data"]["job"]["pause_flag"])
    run_cli("run", "pause")
    assert flag.exists() and wait_state(run_cli, {"paused"}, pause_ready=True)
    run_cli("run", "takeover")
    assert flag.exists() and wait_state(run_cli, {"takeover"}, pause_ready=True)
    run_cli("run", "resume")
    assert not flag.exists() and wait_state(run_cli, {"running"}, pause_ready=False)
    run_cli("run", "stop")
    assert wait_state(run_cli, {"stopped"})


def test_requests_without_token_are_refused(run_cli, service, hiro_home):
    run_cli("run", "status")
    info = json.loads((hiro_home / "service.json").read_text())
    req = urllib.request.Request(f"http://127.0.0.1:{info['port']}/status", data=b"{}", method="POST")
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req, timeout=5)
    assert e.value.code == 401


def test_unknown_kind_is_a_usage_error(run_cli, service):
    code, env = run_cli("run", "start", "no-such-kind")
    assert code == 2 and env["error"]["code"] == "bad_args"


def test_trace_steps_become_step_events(run_cli, service):
    _, env = start(run_cli, "selftest", "--seconds", "1")
    job = env["data"]["job"]["id"]
    wait_state(run_cli, {"done"})
    _, env = run_cli("run", "events", "--job", job)
    steps = [e for e in env["data"]["events"] if e["type"] == "step"]
    assert steps, env["data"]["events"]
    s = steps[0]
    assert s["page"] == "SELFTEST" and s["action"] == "Wait" and s["source"] == "rule"
    assert s["text"] == "自检：不碰游戏" and s["frame"].endswith("00001.jpg")


def test_finished_job_state_is_not_overwritten(hiro_home):
    """进程退得快、_pump 已经写了最终状态以后，停止 / 暂停 / 继续都不能把状态改回去
    （原来 control("stop") 先起线程再写 stopping，任务一直停在「停止中」，CI 上这几条测试时好时坏）。"""
    from hiro.cli.jobs import KINDS, Job

    job = Job(hiro_home, KINDS["selftest"], {})
    job.proc = type("P", (), {"poll": lambda self: None})()  # 假装进程还在
    job.state = "stopping"
    with job._end_lock:
        job._finish(-15, [], [])
    assert job.state == "stopped"
    assert job.request_stop() is False and job.state == "stopped"
    job.pause("用户暂停", "paused")
    job.resume()
    assert job.state == "stopped"


def test_live_frames_become_frame_events(run_cli, service):
    """每个任务都设 HIRO_LIVE_DIR；设备层写进 live/ 的画面发成 frame 事件（游戏运行现状的实时画面，11-29）。"""
    _, env = start(run_cli, "selftest", "--seconds", "2")
    job = env["data"]["job"]["id"]
    wait_state(run_cli, {"done"})
    _, env = run_cli("run", "events", "--job", job)
    frames = [e for e in env["data"]["events"] if e["type"] == "frame"]
    assert frames, env["data"]["events"]
    assert frames[-1]["frame"].replace("\\", "/").endswith("/live/live-0000000000001-0.jpg")


def test_short_job_still_sends_its_last_frame(run_cli, service):
    """任务退出时补读画面、不等节流（#221 评审）：自检在退出前一刻才写画面，跟读线程来不及读，只能靠收尾补发。"""
    _, env = start(run_cli, "selftest", "--seconds", "1")
    job = env["data"]["job"]["id"]
    wait_state(run_cli, {"done"})
    _, env = run_cli("run", "events", "--job", job)
    assert any(e["type"] == "frame" for e in env["data"]["events"]), env["data"]["events"]


def test_events_rejects_path_traversal_job_id(run_cli, service):
    for bad in ("..", ".", "../secret", r"a\b", "a/b"):
        code, env = run_cli("run", "events", "--job", bad)
        assert code != 0 or not env["ok"], (bad, code, env)
        assert env["error"]["code"] == "not_found", (bad, env)


def test_shutdown_waits_for_service_file_cleanup(hiro_home, service):
    from hiro.cli import client
    from hiro.cli.lock import held_elsewhere

    client.call("ping")
    assert held_elsewhere(hiro_home / "service.lock")
    client.shutdown()
    assert not (hiro_home / "service.json").exists()
    assert not held_elsewhere(hiro_home / "service.lock")
