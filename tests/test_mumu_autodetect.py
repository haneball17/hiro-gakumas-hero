"""N287（12-08 Windows MuMu，新用户从 Release 装）：设了 HIRO_DEVICE=mumu、HIRO_EMULATOR_INSTANCE=2 仍连不上：
1) AdbDevice 只找 HIRO_ADB_PATH / PATH 里的 adb，不找 MuMu 自带的（「找不到 adb：adb（装 platform-tools，或设 HIRO_ADB_PATH）」）；
2) 新设备层 mumu 不按实例号取端口，缺省连 127.0.0.1:5555（「积极拒绝」），HIRO_EMULATOR_INSTANCE 没人用；
3) 新版 MuMu 装在 C:\\Program Files\\Netease\\MuMu\\nx_main，close_game 写死的 MuMuPlayer 目录也对不上；
4) doctor 连不上时的提示写成「请确认 DMM 版游戏已启动…」。
现在 mumu 设备自己找模拟器自带的 adb、按实例号问 MuMuManager 要端口（问不到按 16384 + 32·N 推），提示按平台写。"""

import json

from hiro.devices import mumu

NEW_DIR = r"C:\Program Files\Netease\MuMu\nx_main"
OLD_DIR = r"C:\Program Files\Netease\MuMuPlayer\nx_main"


def _exists(*paths):
    ok = {p.lower() for p in paths}
    return lambda p: str(p).lower() in ok


def test_new_mumu_install_dir_is_a_candidate():
    assert any(d.lower() == NEW_DIR.lower() for d in mumu.install_dirs({}, registry=list))


def test_adb_prefers_env_then_mumu_bundled_then_path():
    env = {"HIRO_ADB_PATH": r"D:\tools\adb.exe"}
    assert mumu.adb_path(env, which=lambda n: r"C:\pt\adb.exe", exists=_exists(), registry=list) == env["HIRO_ADB_PATH"]
    bundled = NEW_DIR + r"\adb.exe"
    assert mumu.adb_path({}, which=lambda n: r"C:\pt\adb.exe", exists=_exists(bundled), registry=list) == bundled
    assert mumu.adb_path({}, which=lambda n: r"C:\pt\adb.exe", exists=_exists(), registry=list) == r"C:\pt\adb.exe"
    assert mumu.adb_path({}, which=lambda n: None, exists=_exists(), registry=list) == "adb"


def test_registry_install_location_is_used():
    custom = r"D:\Games\MuMu"
    bundled = custom + r"\nx_main\adb.exe"
    got = mumu.adb_path({}, which=lambda n: None, exists=_exists(bundled), registry=lambda: [custom])
    assert got == bundled


def test_manager_found_in_new_dir():
    mgr = NEW_DIR + r"\MuMuManager.exe"
    assert mumu.manager({}, exists=_exists(mgr), registry=list) == mgr
    old = OLD_DIR + r"\MuMuManager.exe"
    assert mumu.manager({}, exists=_exists(old), registry=list) == old


def test_serial_from_env_wins():
    assert mumu.serial({"HIRO_ADB": "127.0.0.1:7555", "HIRO_EMULATOR_INSTANCE": "2"}, run=None) == "127.0.0.1:7555"


def test_serial_asks_mumumanager_for_instance_port():
    mgr = NEW_DIR + r"\MuMuManager.exe"
    calls = []

    def run(argv):
        calls.append(argv)
        return json.dumps({"adb_host_ip": "127.0.0.1", "adb_port": 16448, "is_android_started": True, "index": "2"})

    env = {"HIRO_EMULATOR_INSTANCE": "2"}
    assert mumu.serial(env, run=run, exists=_exists(mgr), registry=list) == "127.0.0.1:16448"
    assert calls == [[mgr, "info", "-v", "2"]]


def test_serial_falls_back_to_port_rule():
    """问不到（没有 MuMuManager / 实例没开 / 输出不认识）：按 MuMu 12 规则 16384 + 32·实例号。"""
    env = {"HIRO_EMULATOR_INSTANCE": "2"}
    assert mumu.serial(env, run=lambda argv: "", exists=_exists(), registry=list) == "127.0.0.1:16448"
    mgr = NEW_DIR + r"\MuMuManager.exe"
    assert mumu.serial(env, run=lambda argv: '{"index": "2", "is_android_started": false}', exists=_exists(mgr),
                       registry=list) == "127.0.0.1:16448"  # fmt: skip
    assert mumu.serial({}, run=lambda argv: "", exists=_exists(), registry=list) == "127.0.0.1:16384"


def test_open_device_mumu_uses_autodetect(monkeypatch):
    from hiro.devices import open_device

    monkeypatch.setattr(mumu, "adb_path", lambda env=None, **k: r"C:\mumu\adb.exe")
    monkeypatch.setattr(mumu, "serial", lambda env=None, **k: "127.0.0.1:16448")
    d = open_device("mumu")
    assert d.adb == r"C:\mumu\adb.exe" and d.serial == "127.0.0.1:16448"


def test_open_device_plain_adb_unchanged(monkeypatch):
    """HIRO_DEVICE=adb（真机 / 别的模拟器）不走 MuMu 的自动查找。"""
    from hiro.devices import open_device

    monkeypatch.delenv("HIRO_ADB", raising=False)
    monkeypatch.setattr(mumu, "serial", lambda env=None, **k: (_ for _ in ()).throw(AssertionError("不该问 MuMu")))
    d = open_device("adb")
    assert d.serial == "127.0.0.1:5555"


def test_close_game_finds_manager_in_new_dir():
    from hiro.runtime import close_game

    mgr = NEW_DIR + r"\MuMuManager.exe"
    assert close_game.mumu_manager({}, exists=_exists(mgr)) == mgr


def test_doctor_hint_for_mumu_is_not_dmm(monkeypatch):
    from hiro.cli import cmd_doctor

    monkeypatch.setenv("HIRO_DEVICE", "mumu")
    monkeypatch.setattr(cmd_doctor.sys, "platform", "win32")

    def boom(name=None):
        raise RuntimeError("找不到 adb")

    import hiro.devices

    monkeypatch.setattr(hiro.devices, "open_device", boom)
    it = cmd_doctor._platform(True)
    assert it["ok"] is False and "DMM" not in it["next"] and "MuMu" in it["next"]


def test_non_object_json_falls_back():
    """MuMuManager 输出合法 JSON 但不是对象（#503 review）：当没问到，按规则推端口，不抛 AttributeError。"""
    mgr = NEW_DIR + r"\MuMuManager.exe"
    env = {"HIRO_EMULATOR_INSTANCE": "1"}
    assert mumu.serial(env, run=lambda argv: "[1]", exists=_exists(mgr), registry=list) == "127.0.0.1:16416"


def test_mumu_dir_env_and_registry_shell_subdir():
    assert mumu.install_dirs({"HIRO_MUMU_DIR": r"E:\MuMu\nx_main"}, registry=list)[0] == r"E:\MuMu\nx_main"
    old = r"D:\MuMuPlayer-12.0"
    bundled = old + r"\shell\adb.exe"
    assert mumu.adb_path({}, which=lambda n: None, exists=_exists(bundled), registry=lambda: [old]) == bundled


def test_registry_value_paths():
    assert (
        mumu._exe_path('"C:\\Program Files\\Netease\\MuMu\\uninstall.exe" /S')
        == r"C:\Program Files\Netease\MuMu\uninstall.exe"
    )
    assert mumu._exe_path(r"C:\MuMu\nx_main\MuMuNxMain.ico,0") == r"C:\MuMu\nx_main\MuMuNxMain.ico"


def test_posix_adb_path_is_not_joined_windows_style():
    """Mac / Linux 上 HIRO_ADB_PATH=/opt/pt/adb：同目录按 POSIX 拼（#503 review），不变成 \\opt\\pt。"""
    dirs = mumu.install_dirs({"HIRO_ADB_PATH": "/opt/pt/adb"}, registry=list)
    assert "/opt/pt" in dirs


def test_bundled_adb_returns_none_when_missing():
    bundled = NEW_DIR + r"\adb.exe"
    assert mumu.bundled_adb({}, exists=_exists(bundled), registry=list) == bundled
    assert mumu.bundled_adb({}, exists=_exists(), registry=list) is None


def test_instance_from_serial_follows_mumu12_port_rule():
    assert mumu.instance_from_serial("127.0.0.1:16384") == 0
    assert mumu.instance_from_serial("127.0.0.1:16448") == 2
    assert mumu.instance_from_serial("localhost:16416") == 1
    assert mumu.instance_from_serial("127.0.0.1:5555") is None
    assert mumu.instance_from_serial("127.0.0.1:16385") is None
    assert mumu.instance_from_serial("192.168.1.10:16384") is None
    assert mumu.instance_from_serial("USB-ONE") is None


def test_instances_parses_multi_and_single_manager_json():
    mgr = NEW_DIR + r"\MuMuManager.exe"
    multi = json.dumps(
        {
            "0": {"index": "0", "name": "MuMu模拟器12", "adb_host_ip": "127.0.0.1", "adb_port": 16384},
            "2": {"index": "2", "name": "学マス小号", "adb_host_ip": "127.0.0.1", "adb_port": 16448},
            "3": {"index": "3", "name": "未启动"},
        }
    )
    got = mumu.instances({}, run=lambda argv: multi, exists=_exists(mgr), registry=list)
    assert got == {
        "127.0.0.1:16384": {"index": 0, "name": "MuMu模拟器12"},
        "127.0.0.1:16448": {"index": 2, "name": "学マス小号"},
    }
    single = json.dumps({"index": "0", "name": "默认实例", "adb_host_ip": "127.0.0.1", "adb_port": 16384})
    assert mumu.instances({}, run=lambda argv: single, exists=_exists(mgr), registry=list) == {
        "127.0.0.1:16384": {"index": 0, "name": "默认实例"}
    }
    assert mumu.instances({}, run=lambda argv: "[1]", exists=_exists(mgr), registry=list) == {}
