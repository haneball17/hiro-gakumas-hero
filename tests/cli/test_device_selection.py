import json
from types import SimpleNamespace as NS

from hiro.devices import device_name
from hiro.devices import selection as sel
from hiro.devices.scrcpy_session import is_scrcpy_device

import pytest


@pytest.fixture(autouse=True)
def isolated(hiro_home, monkeypatch):
    monkeypatch.setattr(sel, "_startup", None)
    for key in (
        "HIRO_DEVICE",
        "HIRO_ADB",
        "HIRO_SCRCPY_SESSION",
        "HIRO_SCRCPY_SESSION_OWNER",
        "HIRO_SCRCPY_DISPLAY",
        "HIRO_SCRCPY_START_APP",
    ):
        monkeypatch.setenv(key, "")
    from hiro.devices import scrcpy_session as ss

    monkeypatch.setattr(ss, "find_active_session", lambda **kw: None)


def inventory():
    return {
        "backends": [{"id": "scrcpy", "available": True}, {"id": "adb", "available": True}],
        "devices": [
            {"serial": "USB-ONE", "name": "Xiaomi", "state": "device"},
            {"serial": "USB-TWO", "name": "Tablet", "state": "unauthorized"},
        ],
    }


def test_discovery_parses_all_states_without_connecting(monkeypatch):
    calls = []
    monkeypatch.setenv("HIRO_ADB_PATH", "owned-adb")
    text = b"List of devices attached\nUSB-ONE device product:x model:Xiaomi_14 device:x\nUSB-TWO unauthorized\n192.168.0.9:5555 offline\n"

    def run(argv, **kw):
        calls.append(argv)
        return NS(returncode=0, stdout=text, stderr=b"")

    monkeypatch.setattr(sel.subprocess, "run", run)
    out = sel.discover()
    assert calls == [["owned-adb", "devices", "-l"]]
    assert [d["state"] for d in out["devices"]] == ["device", "unauthorized", "offline"]
    assert out["devices"][0]["name"] == "Xiaomi 14"


def test_save_selection_reaches_device_factory_and_preserves_matching_session(hiro_home, monkeypatch):
    monkeypatch.setattr(sel, "discover", inventory)
    mgr = NS(home=hiro_home, current=None)
    sel.select(mgr, {"backend": "scrcpy", "serial": "USB-ONE"})
    assert json.loads((hiro_home / "device.json").read_text(encoding="utf-8"))["serial"] == "USB-ONE"
    assert device_name() == "scrcpy" and is_scrcpy_device()
    env = {"HIRO_DEVICE": "scrcpy", "HIRO_ADB": "USB-ONE", "HIRO_SCRCPY_SESSION": "owned-session"}
    sel.apply_selected(env=env)
    assert env["HIRO_SCRCPY_SESSION"] == "owned-session"
    env["HIRO_ADB"] = "other"
    sel.apply_selected(env=env)
    assert "HIRO_SCRCPY_SESSION" not in env and env["HIRO_ADB"] == "USB-ONE"
    env.update(HIRO_SCRCPY_DISPLAY="main", HIRO_SCRCPY_SESSION="main-session")
    sel.apply_selected(env=env)
    assert "HIRO_SCRCPY_SESSION" not in env and env["HIRO_SCRCPY_DISPLAY"] == "virtual"
    assert device_name("adb") == "adb"


@pytest.mark.parametrize("state", ["running", "paused", "takeover", "stopping"])
def test_switch_rejects_live_job_without_saving(hiro_home, monkeypatch, state):
    mgr = NS(home=hiro_home, current=NS(state=state))
    with pytest.raises(ValueError, match="有任务"):
        sel.select(mgr, {"backend": "scrcpy", "serial": "USB-ONE"})
    assert not (hiro_home / "device.json").exists()


def test_switch_rejects_active_clients_and_unauthorized_device(hiro_home, monkeypatch):
    from hiro.devices import scrcpy_session as ss

    monkeypatch.setattr(sel, "discover", inventory)
    monkeypatch.setenv("HIRO_DEVICE", "scrcpy")
    mgr = NS(home=hiro_home, current=None)
    monkeypatch.setattr(ss, "find_active_session", lambda **kw: (None, {"clients": 1}))
    with pytest.raises(ValueError, match="停止串流"):
        sel.select(mgr, {"backend": "scrcpy", "serial": "USB-ONE"})
    monkeypatch.setattr(ss, "find_active_session", lambda **kw: (None, {"clients": 0}))
    with pytest.raises(ValueError, match="尚未授权"):
        sel.select(mgr, {"backend": "scrcpy", "serial": "USB-TWO"})
    sel.select(mgr, {"backend": "scrcpy", "serial": "USB-ONE"})


def test_bad_config_keeps_startup_settings_and_service_can_start(hiro_home, caplog):
    from hiro.cli.service import Manager

    hiro_home.mkdir(exist_ok=True)
    target = hiro_home / "device.json"
    target.write_text("{bad", encoding="utf-8")
    env = {"HIRO_DEVICE": "mumu", "HIRO_ADB": "127.0.0.1:5555"}
    sel.apply_selected(env=env)
    assert Manager(hiro_home).current is None
    assert env == {"HIRO_DEVICE": "mumu", "HIRO_ADB": "127.0.0.1:5555"}
    assert "育成设备配置无效" in caplog.text
    assert target.read_text(encoding="utf-8") == "{bad"


def test_auto_restores_launch_settings_after_explicit_android_selection(hiro_home, monkeypatch):
    monkeypatch.setenv("HIRO_DEVICE", "mumu")
    monkeypatch.setenv("HIRO_ADB", "127.0.0.1:5555")
    monkeypatch.setenv("HIRO_SCRCPY_DISPLAY", "main")
    monkeypatch.setenv("HIRO_SCRCPY_START_APP", "0")
    found = inventory()
    found["backends"].append({"id": "mumu", "available": True})
    monkeypatch.setattr(sel, "discover", lambda: found)
    mgr = NS(home=hiro_home, current=None)
    sel.select(mgr, {"backend": "mumu"})
    assert sel.os.environ["HIRO_ADB"] == "127.0.0.1:5555"
    sel.select(mgr, {"backend": "scrcpy", "serial": "USB-ONE"})
    assert sel.os.environ["HIRO_ADB"] == "USB-ONE"
    assert sel.service_env()["HIRO_ADB"] == "127.0.0.1:5555"
    out = sel.select(mgr, {"backend": "auto"})["current"]
    assert out == {"backend": "mumu", "serial": "127.0.0.1:5555", "automatic": True}
    assert sel.os.environ["HIRO_SCRCPY_DISPLAY"] == "main"
    assert sel.os.environ["HIRO_SCRCPY_START_APP"] == "0"
    assert not (hiro_home / "device.json").exists()


def test_prepare_pins_session_independently_of_jobs(monkeypatch):
    from hiro.devices import scrcpy_session as ss

    monkeypatch.setenv("HIRO_DEVICE", "scrcpy")
    from hiro.devices.scrcpy import ScrcpyDevice

    monkeypatch.setattr(ScrcpyDevice, "_select_device", lambda _: None)
    monkeypatch.setattr(ScrcpyDevice, "_game_tasks", lambda _: [])
    monkeypatch.setattr(ss, "find_active_session", lambda **_: None)
    calls = []
    monkeypatch.setattr(ss, "acquire_session", lambda **kw: (calls.append(kw), {"serial": "USB-ONE"}, True))
    assert sel.prepare()["serial"] == "USB-ONE"
    assert calls == [{"pin": True, "persistent": True}]


def test_authenticated_service_select_and_prepare(hiro_home, monkeypatch):
    import threading

    from hiro.cli import client, service

    monkeypatch.setattr(sel, "discover", inventory)
    srv, token = service.make_server(hiro_home)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    info = {"port": srv.server_port, "token": token}
    try:
        out = client._post(info, "device/select", {"backend": "scrcpy", "serial": "USB-ONE"})
        assert out["ok"] and out["data"]["current"]["serial"] == "USB-ONE"
        calls = []
        monkeypatch.setattr(sel, "prepare", lambda **kw: calls.append(kw) or {"prepared": True})
        out = client._post(info, "device/prepare", {"confirm_restart": True})
        assert out == {"ok": True, "data": {"prepared": True}}
        assert calls == [{"confirm_restart": True}]
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=3)


def test_existing_game_is_untouched_until_confirmed(monkeypatch):
    from hiro.devices import scrcpy_session as ss
    from hiro.devices.scrcpy import ScrcpyDevice

    monkeypatch.setenv("HIRO_DEVICE", "scrcpy")
    monkeypatch.setenv("HIRO_ADB", "USB-ONE")
    monkeypatch.setattr(ScrcpyDevice, "_select_device", lambda _: None)
    monkeypatch.setattr(ScrcpyDevice, "_game_tasks", lambda _: [(11, 0)])
    monkeypatch.setattr(ss, "find_active_session", lambda **_: None)
    monkeypatch.setattr(ss, "acquire_session", lambda **_: pytest.fail("must wait for confirmation"))
    monkeypatch.setattr(ScrcpyDevice, "_adb", lambda *_a, **_k: pytest.fail("must not stop existing game"))
    assert sel.prepare()["confirmation_required"] is True


@pytest.mark.parametrize("exit_delay_reads", [0, 2, None], ids=["immediate", "delayed", "timeout"])
def test_confirmed_rebuild_uses_activity_exit_not_background_pid(monkeypatch, exit_delay_reads):
    from types import SimpleNamespace

    from hiro.devices import scrcpy_session as ss
    from hiro.devices.base import DeviceUnavailable
    from hiro.devices.scrcpy import PACKAGE, ScrcpyDevice

    monkeypatch.setenv("HIRO_DEVICE", "scrcpy")
    monkeypatch.setenv("HIRO_ADB", "USB-ONE")
    monkeypatch.setattr(ScrcpyDevice, "_select_device", lambda _: None)
    monkeypatch.setattr(ss, "find_active_session", lambda **_: None)
    calls = []
    task_reads_after_stop = 0
    now = 0.0

    def sleep(seconds):
        nonlocal now
        now += seconds

    monkeypatch.setattr(sel, "time", SimpleNamespace(monotonic=lambda: now, sleep=sleep))

    def adb(argv, _timeout):
        nonlocal task_reads_after_stop
        assert argv[1:3] == ["-s", "USB-ONE"]
        args = tuple(argv[3:])
        if args == ("shell", "am", "stack", "list"):
            task = f"RootTask id=11 displayId=0\n taskId=11: {PACKAGE}/.MainActivity\n"
            if not calls:
                return 0, task.encode(), b""
            task_reads_after_stop += 1
            visible = exit_delay_reads is None or task_reads_after_stop <= exit_delay_reads
            return 0, task.encode() if visible else b"", b""
        if args == ("shell", "pidof", PACKAGE):
            return 0, b"26603\n", b""  # force-stop 后已重生的 Unity 通知进程
        assert args == ("shell", "am", "force-stop", PACKAGE)
        calls.append("force-stop")
        return 0, b"", b""

    monkeypatch.setattr(ScrcpyDevice, "_subprocess", staticmethod(adb))
    monkeypatch.setattr(ss, "acquire_session", lambda **kw: (calls.append("pin"), {"serial": "USB-ONE"}, True))
    if exit_delay_reads is None:
        with pytest.raises(DeviceUnavailable, match="等待旧游戏退出超时"):
            sel.prepare(confirm_restart=True)
        assert calls == ["force-stop"]
    else:
        assert sel.prepare(confirm_restart=True)["prepared"] is True
        assert calls == ["force-stop", "pin"]
        assert task_reads_after_stop == exit_delay_reads + 1


def test_prepared_game_reuses_hub_without_restart(monkeypatch):
    from hiro.devices import scrcpy_session as ss
    from hiro.devices.scrcpy import ScrcpyDevice

    monkeypatch.setenv("HIRO_DEVICE", "scrcpy")
    monkeypatch.setattr(ScrcpyDevice, "_select_device", lambda _: None)
    monkeypatch.setattr(ScrcpyDevice, "_game_tasks", lambda _: [(11, 42)])
    info = {"serial": "USB-ONE", "display_id": 42}
    monkeypatch.setattr(ss, "find_active_session", lambda **_: (None, info))
    monkeypatch.setattr(ss, "acquire_session", lambda **_: (None, info, False))
    monkeypatch.setattr(ScrcpyDevice, "close_app", lambda _: pytest.fail("ready game must stay open"))
    calls = []
    monkeypatch.setattr(ss, "_rpc_once", lambda _info, req, **kw: calls.append(req) or {"ok": True})
    assert sel.prepare()["created"] is False
    assert calls == [{"op": "prepare_app"}]


def test_device_start_failure_is_failed_not_left_running(hiro_home, monkeypatch):
    from hiro.cli import service
    from hiro.devices.base import DeviceUnavailable

    def fail(_):
        raise DeviceUnavailable(sel.RESTART_MESSAGE)

    monkeypatch.setattr(service.Job, "start", fail)
    manager = service.Manager(hiro_home)
    result = manager.start("selftest", {})
    assert result["error"]["code"] == "start_failed"
    assert manager.current is None
    assert next(iter(manager.jobs.values())).state == "failed"


def test_discovery_uses_mumu_bundled_adb_and_labels_instances(monkeypatch):
    from hiro.devices import mumu

    calls = []
    monkeypatch.delenv("HIRO_ADB_PATH", raising=False)
    monkeypatch.setattr("shutil.which", lambda _name: None)  # adb.find_adb 查 PATH
    monkeypatch.setattr(mumu, "bundled_adb", lambda env=None, **kw: r"C:\Program Files\Netease\MuMu\nx_main\adb.exe")
    monkeypatch.setattr(
        mumu,
        "instances",
        lambda env=None, **kw: {
            "127.0.0.1:16384": {"index": 0, "name": "MuMu模拟器12"},
            "127.0.0.1:16448": {"index": 2, "name": "学マス小号"},
        },
    )
    text = (
        b"List of devices attached\n"
        b"127.0.0.1:16384 device product:x model:2304FPN6DC device:x\n"
        b"127.0.0.1:16448 device product:x model:DCO_AL00 device:x\n"
    )

    def run(argv, **kw):
        calls.append(argv)
        return NS(returncode=0, stdout=text, stderr=b"")

    monkeypatch.setattr(sel.subprocess, "run", run)
    out = sel.discover()
    assert calls == [[r"C:\Program Files\Netease\MuMu\nx_main\adb.exe", "devices", "-l"]]
    assert out["search_error"] == ""
    assert out["devices"] == [
        {"serial": "127.0.0.1:16384", "state": "device", "name": "MuMu 实例 0（MuMu模拟器12）", "backend": "mumu"},
        {"serial": "127.0.0.1:16448", "state": "device", "name": "MuMu 实例 2（学マス小号）", "backend": "mumu"},
    ]


def test_discovery_labels_mumu_instances_from_port_when_manager_unavailable(monkeypatch):
    from hiro.devices import mumu

    monkeypatch.setenv("HIRO_ADB_PATH", "mumu-adb")
    monkeypatch.setattr(mumu, "instances", lambda env=None, **kw: {})
    text = (
        b"List of devices attached\n"
        b"127.0.0.1:16384 device product:x model:2304FPN6DC device:x\n"
        b"127.0.0.1:16448 device product:x model:DCO_AL00 device:x\n"
        b"USB-ONE device product:x model:Xiaomi_14 device:x\n"
    )
    monkeypatch.setattr(sel.subprocess, "run", lambda argv, **kw: NS(returncode=0, stdout=text, stderr=b""))
    out = sel.discover()
    assert out["devices"] == [
        {"serial": "127.0.0.1:16384", "state": "device", "name": "MuMu 实例 0（2304FPN6DC）", "backend": "mumu"},
        {"serial": "127.0.0.1:16448", "state": "device", "name": "MuMu 实例 2（DCO AL00）", "backend": "mumu"},
        {"serial": "USB-ONE", "state": "device", "name": "Xiaomi 14"},
    ]


def test_cli_device_list_respects_caller_adb_path_when_service_lacks_it(monkeypatch):
    from hiro.cli import client, cmd_device

    monkeypatch.setenv("HIRO_ADB_PATH", r"D:\custom\adb.exe")
    monkeypatch.setattr(
        client,
        "data",
        lambda path, body=None: {
            "current": {"backend": "auto", "serial": "", "automatic": True},
            "backends": [{"id": "mumu", "name": "MuMu 模拟器", "available": True}],
            "devices": [],
            "search_error": "未找到 adb",
        },
    )
    monkeypatch.setattr(
        sel,
        "discover",
        lambda: {
            "current": {"backend": "auto", "serial": "", "automatic": True},
            "backends": [],
            "devices": [
                {"serial": "127.0.0.1:16448", "state": "device", "name": "MuMu 实例 2（DCO AL00）", "backend": "mumu"}
            ],
            "search_error": "",
        },
    )
    out = cmd_device._list({})
    assert out["current"] == {"backend": "auto", "serial": "", "automatic": True}
    assert out["search_error"] == ""
    assert out["devices"][0]["serial"] == "127.0.0.1:16448"


@pytest.mark.parametrize("backend", ["scrcpy", "adb"])
def test_device_connect_uses_same_adb_as_discovery(monkeypatch, backend):
    """#414 CodeRabbit：只装了 MuMu、PATH 里没有 adb 的 Windows，搜索用 MuMu 自带 adb 能搜到手机、能保存，
    「连接游戏」时 ScrcpyDevice / AdbDevice 却只认 HIRO_ADB_PATH 和 PATH，报找不到 adb。三处用同一条 adb 查找规则。"""
    import shutil

    from hiro.devices import mumu, selection
    from hiro.devices.adb import AdbDevice
    from hiro.devices.scrcpy import ScrcpyDevice

    bundled = r"C:\Program Files\Netease\MuMu\nx_main\adb.exe"
    monkeypatch.delenv("HIRO_ADB_PATH", raising=False)
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: None)
    monkeypatch.setattr(mumu, "bundled_adb", lambda env=None, **kw: bundled)
    dev = ScrcpyDevice("R52W300HUB") if backend == "scrcpy" else AdbDevice("R52W300HUB")
    assert selection._find_adb() == bundled
    assert dev.adb == bundled
    monkeypatch.setenv("HIRO_ADB_PATH", "/opt/adb")  # 显式路径照旧优先
    dev = ScrcpyDevice("R52W300HUB") if backend == "scrcpy" else AdbDevice("R52W300HUB")
    assert selection._find_adb() == dev.adb == "/opt/adb"


def test_select_allowed_after_video_drop_when_no_client(hiro_home, monkeypatch):
    """#414 CodeRabbit：拔掉手机、视频断了，任务已结束、没有画面连接，也要能改选设备 / 恢复自动。
    原来 find_active_session() 碰到 alive=False 的会话直接抛错，切换被视频故障挡住；还有连接时照样拒绝。"""
    from hiro.devices import scrcpy_session as ss
    from hiro.devices.base import DeviceUnavailable

    clients = {"n": 0}

    def find(include_dead=False, **_):
        if not include_dead:
            raise DeviceUnavailable("scrcpy 视频已断开")
        return hiro_home / "session.json", {"alive": False, "clients": clients["n"]}

    monkeypatch.setattr(ss, "is_scrcpy_device", lambda *a, **k: True)
    monkeypatch.setattr(ss, "find_active_session", find)
    mgr = NS(current=None, home=hiro_home)
    assert sel.select(mgr, {"backend": "auto"})["current"]["automatic"] is True
    clients["n"] = 1
    with pytest.raises(ValueError, match="连接"):
        sel.select(mgr, {"backend": "auto"})


def test_prepare_checks_emulator_before_closing_game(monkeypatch):
    """#414 CodeRabbit：把 MuMu / 雷电当 scrcpy 选了、确认重建时，原来先 force-stop 游戏，之后 acquire_session 才发现
    模拟器不开虚拟屏：游戏关了却连不上。现在关游戏之前就按 check_emulator 拒绝，什么都不动。"""
    from hiro.devices import scrcpy_session as ss
    from hiro.devices.scrcpy import EmulatorUnsupported, ScrcpyDevice

    monkeypatch.setenv("HIRO_DEVICE", "scrcpy")
    monkeypatch.setenv("HIRO_ADB", "127.0.0.1:16384")
    monkeypatch.delenv("HIRO_SCRCPY_EMULATOR_OK", raising=False)  # conftest 统一放行模拟器，这条要测拦截
    monkeypatch.setattr(ScrcpyDevice, "_select_device", lambda _: None)
    monkeypatch.setattr(ScrcpyDevice, "_game_tasks", lambda _: [(11, 0)])  # 游戏在主屏上
    monkeypatch.setattr(ScrcpyDevice, "_adb", lambda *_a, **_k: pytest.fail("must not stop game on an emulator"))
    monkeypatch.setattr(ss, "find_active_session", lambda **_: None)
    monkeypatch.setattr(ss, "close_session", lambda *a, **k: pytest.fail("must not close session on an emulator"))
    monkeypatch.setattr(ss, "acquire_session", lambda **kw: pytest.fail("must not create a session on an emulator"))
    with pytest.raises(EmulatorUnsupported):
        sel.prepare(confirm_restart=True)


def test_unreadable_device_config_still_lets_task_control_through(monkeypatch):
    """#414 CodeRabbit：device.json 读不了时，原来所有命令都先报 device_config，连「run stop」都发不到服务。
    停止 / 暂停 / 接手 / 继续和改选设备照常走；其他命令照旧报 device_config（不能用错的设备去开局）。"""
    from hiro.cli import client
    from hiro.cli import main as cli_main

    def broken(*a, **k):
        raise OSError("Permission denied")

    monkeypatch.setattr(sel, "apply_selected", broken)
    sent = []
    monkeypatch.setattr(client, "data", lambda path, body=None: sent.append(path) or {"ok": True})
    code, env = cli_main.run(["run", "stop"])
    assert sent == ["stop"] and env.get("ok") is not False, env
    code, env = cli_main.run(["run", "start", "daily"])
    assert code == 1 and env["error"]["code"] == "device_config"
