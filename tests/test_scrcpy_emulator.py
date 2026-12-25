"""N294（12-09 Windows MuMu 12 实例 2）：scrcpy 虚拟屏在 MuMu 上整屏白图、扫描全失败，开头 force-stop 游戏拉到虚拟屏、
结束又 force-stop，主屏只剩安卓桌面。认出模拟器就在唤醒 / 推 server / 关游戏之前停下，提示改用 HIRO_DEVICE=mumu。"""

from pathlib import Path

from hiro.devices import scrcpy
from hiro.devices.scrcpy import EmulatorUnsupported, ScrcpyDevice, emulator_reason, parse_getprop

import pytest

MUMU_GETPROP = Path(__file__).with_name("fixtures") / "devices" / "mumu12-getprop.txt"


@pytest.fixture(autouse=True)
def _check_on(monkeypatch):
    """conftest 给别的用例放行了（HIRO_SCRCPY_EMULATOR_OK=1）；这里要测拦截，去掉放行、清掉按进程的判定缓存。"""
    monkeypatch.delenv(scrcpy.EMULATOR_OK_ENV, raising=False)
    monkeypatch.setattr(scrcpy, "_EMU_SEEN", {})


@pytest.mark.parametrize(
    "serial",
    ["emulator-5554", "127.0.0.1:16448", "127.0.0.1:16384", "localhost:5555", "127.0.0.1:7555", "[::1]:5555"],
)
def test_emulator_serials(serial):
    assert emulator_reason(serial) is not None


@pytest.mark.parametrize(
    "serial", ["R52W300TEST", "10ADBP29A300198", "192.168.5.30:5555", "adb-XYZ._adb-tls-connect._tcp"]
)
def test_real_phone_serials(serial):
    assert emulator_reason(serial) is None
    assert (
        emulator_reason(serial, {"ro.product.brand": "vivo", "ro.hardware": "qcom", "ro.product.model": "V2408A"})
        is None
    )


@pytest.mark.parametrize(
    "props",
    [
        {"ro.kernel.qemu": "1"},
        {"ro.boot.qemu": "1"},
        {"nemud.player_product_version": "4.1"},
        {"ro.hardware": "ranchu"},
        {"ro.hardware": "nox"},
        {"ro.product.manufacturer": "Netease"},
        {"ro.product.model": "MuMu"},
        {"ro.build.flavor": "sdk_gphone64_arm64-userdebug"},
        {"bst.version": "5.21"},
        {"ro.build.hv.platform": "vbox"},
        {"ro.product.cpu.abi": "x86_64"},
    ],
)
def test_emulator_props(props):
    assert emulator_reason("192.168.1.9:5555", props) is not None


def test_emulator_words_need_word_boundary():
    """品牌 / 型号里只是含有这几个字母（不是独立的词）不算。"""
    assert emulator_reason("R1", {"ro.product.model": "Phenomenox Pro", "ro.product.name": "camemu"}) is None


def test_parse_getprop():
    text = "[ro.product.brand]: [vivo]\n[ro.kernel.qemu]: [1]\n\n[empty]: []\ngarbage\n"
    assert parse_getprop(text) == {"ro.product.brand": "vivo", "ro.kernel.qemu": "1", "empty": ""}


def _fake_device(serial, props_text=b"", **kw):
    calls = []

    def run(argv, timeout):
        calls.append(argv[1:])
        if argv[1:] == ["devices"]:
            return 0, f"List of devices attached\n{serial}\tdevice\n".encode(), b""
        if "connect" in argv:
            return 0, f"already connected to {serial}\n".encode(), b""
        if "get-state" in argv:
            return 0, b"device\n", b""
        if argv[-2:] == ["shell", "getprop"]:
            return 0, props_text, b""
        return 0, b"", b""

    def popen(cmd, **_kw):
        pytest.fail(f"模拟器上不该起 scrcpy-server：{cmd}")

    dev = ScrcpyDevice(serial or None, adb="adb", run=run, popen=popen, **kw)
    return dev, calls


@pytest.mark.parametrize(
    ("serial", "props"),
    [("127.0.0.1:16448", b""), ("", b"[ro.kernel.qemu]: [1]\n"), ("ZY22ABC", b"[nemud.player_engine]: [MACRO]\n")],
)
def test_virtual_connect_refuses_emulator_before_touching_game(tmp_path, monkeypatch, serial, props):
    """虚拟屏模式连到模拟器：在唤醒、推 server、force-stop 游戏、起 server 之前就停，什么都不动。"""
    monkeypatch.delenv(scrcpy.EMULATOR_OK_ENV, raising=False)
    monkeypatch.delenv("HIRO_ADB", raising=False)
    monkeypatch.setattr(scrcpy, "_import_av", lambda: pytest.fail("不该走到解码器"))
    srv = tmp_path / "scrcpy-server-v5.0.1"
    srv.write_bytes(b"x")
    dev, calls = _fake_device(serial or "ZZEMU01", props, server_path=srv, display="virtual", start_app=True)
    if not serial:
        dev.serial = ""  # 不设 HIRO_ADB：走 adb devices 自动选
    with pytest.raises(EmulatorUnsupported, match="HIRO_DEVICE=mumu"):
        dev.connect()
    flat = [" ".join(c) for c in calls]
    assert not any(k in f for f in flat for k in ("push", "force-stop", "keyevent", "forward", "am start"))


def test_main_display_mode_not_refused(monkeypatch):
    """主屏模式不建虚拟屏、不挪游戏，不拦。"""
    monkeypatch.delenv(scrcpy.EMULATOR_OK_ENV, raising=False)
    dev, _ = _fake_device("127.0.0.1:16448", display="main")
    dev.check_emulator()


def test_emulator_ok_env_overrides(monkeypatch):
    monkeypatch.setenv(scrcpy.EMULATOR_OK_ENV, "1")
    dev, calls = _fake_device("127.0.0.1:16448", display="virtual")
    dev.check_emulator()
    assert calls == []


def test_real_phone_passes_and_getprop_failure_is_not_refused(monkeypatch):
    monkeypatch.delenv(scrcpy.EMULATOR_OK_ENV, raising=False)
    dev, calls = _fake_device("R52W300TEST", b"[ro.product.brand]: [samsung]\n", display="virtual")
    dev.check_emulator()
    assert calls == [["-s", "R52W300TEST", "shell", "getprop"]]

    def broken(argv, timeout):
        raise scrcpy.DeviceGone("adb 超时")

    dev._run = broken
    dev.check_emulator()  # 读不到属性当真机，不拦


def test_session_path_refuses_before_spawning_hub(monkeypatch):
    """任务 / 桌面走的会话路径（acquire_session → 起会话进程）：起进程之前在本进程就拦，报错类型保留。"""
    from hiro.devices import scrcpy_session

    monkeypatch.setenv("HIRO_ADB", "127.0.0.1:16448")
    monkeypatch.setattr(scrcpy_session, "find_active_session", lambda **kw: None)
    monkeypatch.setattr(scrcpy_session, "_spawn_hub", lambda *a, **kw: pytest.fail("不该起会话进程"))
    monkeypatch.setattr(ScrcpyDevice, "_subprocess", staticmethod(lambda argv, t: (0, b"already connected\n", b"")))
    with pytest.raises(EmulatorUnsupported):
        scrcpy_session.acquire_session(display="virtual")
    with pytest.raises(EmulatorUnsupported):  # ScrcpyDevice.connect（非直连）也走这条
        ScrcpyDevice(display="virtual").connect()


def test_session_path_refuses_by_props_on_lan_serial(monkeypatch):
    """局域网地址连的模拟器（序列号看不出）：先 adb connect 再读属性，按属性拦。"""
    from hiro.devices import scrcpy_session

    seen = []

    def adb(argv, _t):
        seen.append(argv[1:])
        if "connect" in argv:
            return 0, b"connected to 192.168.5.99:5555\n", b""
        if "get-state" in argv:
            return 0, b"device\n", b""
        if argv[-2:] == ["shell", "getprop"]:
            return 0, b"[nemud.player_engine]: [MACRO]\n", b""
        return 0, b"", b""

    monkeypatch.setattr(scrcpy_session, "find_active_session", lambda **kw: None)
    monkeypatch.setattr(scrcpy_session, "_spawn_hub", lambda *a, **kw: pytest.fail("不该起会话进程"))
    monkeypatch.setattr(ScrcpyDevice, "_subprocess", staticmethod(adb))
    with pytest.raises(EmulatorUnsupported, match="nemud"):
        scrcpy_session.acquire_session(env={"HIRO_ADB": "192.168.5.99:5555", "HIRO_ADB_PATH": "adb"}, display="virtual")
    assert ["connect", "192.168.5.99:5555"] in seen


def test_session_path_does_not_reuse_emulator_hub(monkeypatch, tmp_path):
    """升级前在模拟器上开着的虚拟屏会话（旧代码，结束会 force-stop 游戏）：不复用。"""
    from hiro.devices import scrcpy_session

    live = {"serial": "127.0.0.1:16448", "display_mode": "virtual", "pid": 1}
    monkeypatch.setattr(scrcpy_session, "find_active_session", lambda **kw: (tmp_path / "s.json", live))
    monkeypatch.setattr(ScrcpyDevice, "_subprocess", staticmethod(lambda argv, t: pytest.fail(f"不该调 adb：{argv}")))
    with pytest.raises(EmulatorUnsupported):
        scrcpy_session.acquire_session(env={}, display="virtual", session_file=tmp_path / "s.json")
    monkeypatch.setenv(scrcpy.EMULATOR_OK_ENV, "1")  # 放行时照常复用
    assert scrcpy_session.acquire_session(display="virtual", session_file=tmp_path / "s.json")[1] is live


def test_getprop_read_once_per_device():
    """同一进程同一台设备只读一次属性（会话复用时每次 connect 不多跑 adb）。"""
    dev, calls = _fake_device("R52W300TEST", b"[ro.product.brand]: [samsung]\n", display="virtual")
    dev.check_emulator()
    dev.check_emulator()
    assert calls.count(["-s", "R52W300TEST", "shell", "getprop"]) == 1


def test_doctor_real_probe_on_emulator(monkeypatch):
    """doctor 的 scrcpy 探测（不替换 _scrcpy_probe）：连到 127.0.0.1:16448 就给改用 HIRO_DEVICE=mumu 的提示，不截图。"""
    from hiro.cli import cmd_doctor
    from hiro.devices import scrcpy_session

    monkeypatch.setenv("HIRO_DEVICE", "scrcpy")
    monkeypatch.setenv("HIRO_ADB", "127.0.0.1:16448")
    monkeypatch.setattr(scrcpy, "resolve_server_path", lambda *a: None)
    monkeypatch.setattr(scrcpy, "_import_av", lambda: None)
    monkeypatch.setattr(scrcpy_session, "find_active_session", lambda **_: None)

    def adb(argv, _t):
        assert "screencap" not in argv
        return (0, b"device\n", b"") if "get-state" in argv else (0, b"already connected\n", b"")

    monkeypatch.setattr(ScrcpyDevice, "_subprocess", staticmethod(adb))
    it = cmd_doctor._platform(True)
    assert it["ok"] is False and "模拟器" in it["detail"] and "mumu" in it["next"]


def test_doctor_hint_for_emulator(monkeypatch):
    from hiro.cli import cmd_doctor

    monkeypatch.setenv("HIRO_DEVICE", "scrcpy")

    def probe():
        raise EmulatorUnsupported(scrcpy.emulator_message("adb 地址是本机 127.0.0.1:16448"))

    monkeypatch.setattr(cmd_doctor, "_scrcpy_probe", probe)
    it = cmd_doctor._platform(True)
    assert it["ok"] is False and "模拟器" in it["detail"] and "mumu" in it["next"]


def test_real_mumu_getprop_is_emulator():
    """实机：MuMu 12 实例 2 的 getprop 全量输出（12-09 抓，535 行）——装成华为 DCO-AL00、没有 qemu / mumu 字样；
    只看属性（序列号当成局域网地址）也认得出是模拟器（ro.build.hv.platform=vbox）。"""
    if not MUMU_GETPROP.exists():
        pytest.skip("需要实机 getprop 输出 devices/mumu12-getprop.txt")
    props = parse_getprop(MUMU_GETPROP.read_text(encoding="utf-8", errors="replace"))
    assert len(props) > 100
    assert props.get("ro.product.brand") == "HUAWEI"  # 伪装成真机品牌：品牌 / 型号规则抓不到
    assert emulator_reason("192.168.5.99:5555", props) is not None


def test_reuse_keeps_session_started_with_override(monkeypatch, tmp_path):
    """#520 review：经本机端口转发的真机用放行开关起的会话，别的进程（没设开关）复用时照常复用。"""
    from hiro.devices import scrcpy_session

    live = {"serial": "127.0.0.1:5555", "display_mode": "virtual", "pid": 1, "emulator_ok": True}
    monkeypatch.setattr(scrcpy_session, "find_active_session", lambda **kw: (tmp_path / "s.json", live))
    monkeypatch.setattr(ScrcpyDevice, "_subprocess", staticmethod(lambda argv, t: pytest.fail(f"不该调 adb：{argv}")))
    assert scrcpy_session.acquire_session(env={}, display="virtual", session_file=tmp_path / "s.json")[1] is live


def test_precheck_bad_bitrate_env_left_to_hub(monkeypatch):
    """码率环境变量填错：预检不抛裸 ValueError，交给会话进程照原样报。"""
    from hiro.devices import scrcpy_session

    monkeypatch.setenv("HIRO_SCRCPY_BITRATE", "abc")
    scrcpy_session._precheck_emulator({}, serial="R52W300TEST", adb="adb")


def test_reuse_old_lan_session_checks_props(monkeypatch, tmp_path):
    """CodeRabbit #520：升级前开的会话（info 里没有 emulator_ok）走局域网地址时补读属性；新版会话（有字段）不多跑 adb。"""
    from hiro.devices import scrcpy_session

    calls = []

    def adb(argv, _t):
        calls.append(argv[1:])
        return 0, b"[ro.build.hv.platform]: [vbox]\n", b""

    monkeypatch.setattr(ScrcpyDevice, "_subprocess", staticmethod(adb))
    old = {"serial": "192.168.5.99:5555", "display_mode": "virtual", "pid": 1, "adb": "adb"}
    monkeypatch.setattr(scrcpy_session, "find_active_session", lambda **kw: (tmp_path / "s.json", old))
    with pytest.raises(EmulatorUnsupported, match="--session stop"):
        scrcpy_session.acquire_session(env={}, display="virtual", session_file=tmp_path / "s.json")
    assert ["-s", "192.168.5.99:5555", "shell", "getprop"] in calls

    calls.clear()
    new = {**old, "serial": "192.168.5.98:5555", "emulator_ok": False}
    monkeypatch.setattr(scrcpy_session, "find_active_session", lambda **kw: (tmp_path / "s.json", new))
    assert scrcpy_session.acquire_session(env={}, display="virtual", session_file=tmp_path / "s.json")[1] is new
    assert calls == []
