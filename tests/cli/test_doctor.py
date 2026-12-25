import pytest


def items(env):
    return {i["id"]: i for i in env["data"]["items"]}


def test_doctor_on_fresh_home(run_cli):
    code, env = run_cli("doctor")
    assert code == 0
    it = items(env)
    assert list(it) == [
        "python",
        "platform",
        "sound",
        "game_settings",
        "model",
        "secrets",
        "catalog",
        "scan",
        "ocr",
        "game_images",
    ]
    assert it["python"]["ok"] is True
    assert it["catalog"]["ok"] is False and "更新资料库" in it["catalog"]["next"]
    assert it["scan"]["ok"] is False and "扫描" in it["scan"]["detail"]
    assert it["sound"]["ok"] is None  # 要用户自己确认
    assert it["secrets"]["optional"] is True
    for i in env["data"]["items"]:
        assert i["title"] and i["detail"]
    assert env["data"]["ready"] is False


def test_doctor_sees_catalog_and_scans(run_cli, hiro_home):
    import json

    (hiro_home / "catalog").mkdir(parents=True)
    (hiro_home / "catalog" / "catalog.ja.json").write_text(json.dumps({"cards": {"a": {}}}), encoding="utf-8")
    from pathlib import Path

    run_cli("info", "import", "--kind", "supports", str(Path(__file__).parent / "data" / "support-inventory.json"))
    _, env = run_cli("doctor")
    it = items(env)
    assert it["catalog"]["ok"] is True
    assert it["scan"]["ok"] is True and "支援卡" in it["scan"]["detail"]


def test_doctor_reports_model_from_settings(run_cli, hiro_home):
    import json

    hiro_home.mkdir(parents=True, exist_ok=True)
    (hiro_home / "settings.json").write_text(json.dumps({"provider": "deepseek", "has_key": True}), encoding="utf-8")
    _, env = run_cli("doctor")
    assert items(env)["model"]["ok"] is True and "DeepSeek" in items(env)["model"]["detail"]


def test_doctor_defaults_to_deepseek_and_asks_for_the_key(run_cli, hiro_home):
    _, env = run_cli("doctor")
    m = items(env)["model"]
    assert m["ok"] is False and "未填写 API Key" in m["detail"] and "AI 模型" in m["next"]


def test_doctor_reports_no_model_when_chosen(run_cli, hiro_home):
    import json

    hiro_home.mkdir(parents=True, exist_ok=True)
    (hiro_home / "settings.json").write_text(json.dumps({"provider": "none"}), encoding="utf-8")
    _, env = run_cli("doctor")
    assert "未启用模型" in items(env)["model"]["detail"]


def test_doctor_ocr_item_follows_hiro_ocr_and_platform(monkeypatch, tmp_path):
    from hiro.cli import cmd_doctor
    from hiro.vision import simd_deps

    monkeypatch.delenv("HIRO_OCR", raising=False)
    monkeypatch.setenv("HIRO_SIMD_DEPS", str(tmp_path / "deps"))
    monkeypatch.setattr(cmd_doctor.sys, "platform", "linux")
    it = cmd_doctor._ocr()
    assert it["id"] == "ocr" and it["ok"] is True and it["optional"] is True and it["detail"] == "RapidOCR"
    monkeypatch.setenv("HIRO_OCR", "rapidocr")
    assert "HIRO_OCR=rapidocr" in cmd_doctor._ocr()["detail"]

    # Windows：SIMD 没装好 → 说明原因并给出再装一次的办法；装好了 → 写 SIMD。不真的启动辅助进程
    monkeypatch.delenv("HIRO_OCR")
    monkeypatch.setattr(cmd_doctor.sys, "platform", "win32")
    it = cmd_doctor._ocr()
    assert it["ok"] is False and it["optional"] is True
    assert it["detail"].startswith("RapidOCR（备用模式，SIMD 未就绪：缺少") and "重装运行环境" in it["next"]
    monkeypatch.setattr(simd_deps, "unusable_reason", lambda deps: None)
    it = cmd_doctor._ocr()
    assert it["ok"] is True and it["detail"] == "SIMD OCR（PP-OCRv6 · Vulkan 加速）"


def test_doctor_simd_missing_is_optional_and_never_blocks_ready(run_cli, monkeypatch, tmp_path):
    from hiro.cli import cmd_doctor

    monkeypatch.delenv(
        "HIRO_OCR", raising=False
    )  # 不被本机环境带偏：不固定后端、依赖目录指向空目录（本机装过 SIMD 也一样）
    monkeypatch.setenv("HIRO_SIMD_DEPS", str(tmp_path / "no-deps"))
    monkeypatch.setattr(cmd_doctor.sys, "platform", "win32")
    _, env = run_cli("doctor")
    ocr = items(env)["ocr"]
    assert ocr["ok"] is False and ocr["optional"] is True
    blockers = [i["id"] for i in env["data"]["items"] if i["ok"] is False and not i["optional"] and i["id"] != "scan"]
    assert "ocr" not in blockers


def _dead_device(exc):
    class Dead:
        def connect(self):
            raise exc

    return lambda name=None: Dead()


def test_platform_says_need_admin_when_game_is_elevated(monkeypatch):
    """G3（11-26 Windows 小白验收）：DMM 游戏以管理员运行、初星助手不是，PrintWindow 报 WinError 5：
    给白话原因并标 need_admin（界面据此给「以管理员身份重新打开」按钮）。"""
    import hiro.devices
    from hiro.cli import cmd_doctor
    from hiro.devices.base import DeviceUnavailable

    monkeypatch.setattr(cmd_doctor.sys, "platform", "win32")
    monkeypatch.delenv("HIRO_DEVICE", raising=False)
    monkeypatch.setattr(cmd_doctor, "_is_admin", lambda: False)
    err = DeviceUnavailable("截图失败（printwindow）：[WinError 5] PrintWindow 失败（错误码 5）")
    monkeypatch.setattr(hiro.devices, "open_device", _dead_device(err))
    it = cmd_doctor._platform(True)
    assert it["ok"] is False and it.get("need_admin") is True
    assert "管理员" in it["detail"] and "WinError" not in it["detail"]

    # 已经是管理员还连不上：不是权限问题，照旧给原文和提示，不标 need_admin
    monkeypatch.setattr(cmd_doctor, "_is_admin", lambda: True)
    it = cmd_doctor._platform(True)
    assert not it.get("need_admin")

    # 别的错误（游戏没开）：不标 need_admin
    monkeypatch.setattr(cmd_doctor, "_is_admin", lambda: False)
    monkeypatch.setattr(hiro.devices, "open_device", _dead_device(DeviceUnavailable("找不到游戏窗口")))
    assert not cmd_doctor._platform(True).get("need_admin")


@pytest.mark.synthetic  # ADB 返回的是用例现场编码的 PNG，不读实机样例
def test_scrcpy_probe_without_session_only_reads_adb_screenshot(monkeypatch):
    from hiro.cli import cmd_doctor
    from hiro.devices import scrcpy, scrcpy_session

    import cv2
    import numpy as np

    monkeypatch.setenv("HIRO_DEVICE", "scrcpy")
    monkeypatch.setenv("HIRO_ADB_PATH", "test-adb")
    monkeypatch.delenv("HIRO_ADB", raising=False)
    calls = []
    monkeypatch.setattr(scrcpy, "resolve_server_path", lambda: calls.append("server"))
    monkeypatch.setattr(scrcpy, "_import_av", lambda: calls.append("av"))
    monkeypatch.setattr(scrcpy_session, "find_active_session", lambda **_: calls.append("session"))
    _, png = cv2.imencode(".png", np.zeros((20, 10, 3), dtype=np.uint8))
    replies = {
        ("devices",): b"List of devices attached\nUSB\tdevice\n",
        ("-s", "USB", "get-state"): b"device\n",
        ("-s", "USB", "exec-out", "screencap", "-p"): png.tobytes(),
    }

    def adb(argv, _timeout):
        assert argv[0] == "test-adb"
        cmd = tuple(argv[1:])
        calls.append(cmd)
        return 0, replies[cmd], b""

    def no_spawn(*_a, **_kw):
        pytest.fail("doctor 不应启动 scrcpy hub")

    monkeypatch.setattr(scrcpy.ScrcpyDevice, "_subprocess", staticmethod(adb))
    monkeypatch.setattr(scrcpy_session, "_spawn_hub", no_spawn)
    result = cmd_doctor._platform(True)
    assert result["ok"] is True and "10×20" in result["detail"]
    assert "手机已连接，尚未验证游戏实时画面" in result["detail"]
    assert calls == ["server", "av", "session", *replies]

    calls.clear()
    monkeypatch.setenv("HIRO_SCRCPY_CODEC", "vp9")
    invalid = cmd_doctor._platform(True)
    assert invalid["ok"] is False and "vp9" in invalid["detail"]
    assert calls == []


def test_scrcpy_probe_active_session_leaves_unpinned_hub_running(monkeypatch, tmp_path):
    from hiro.cli import cmd_doctor
    from hiro.devices import scrcpy
    from hiro.devices import scrcpy_session as ss

    import numpy as np

    monkeypatch.setenv("HIRO_DEVICE", "scrcpy")
    for key in (ss.SESSION_ENV, "HIRO_ADB", "HIRO_SCRCPY_DISPLAY", "HIRO_SCRCPY_NEW_DISPLAY", "HIRO_SCRCPY_CODEC"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(ss, "session_dir", lambda: tmp_path)
    monkeypatch.setattr(scrcpy, "resolve_server_path", lambda: None)
    monkeypatch.setattr(scrcpy, "_import_av", lambda: None)
    dev = scrcpy.ScrcpyDevice(serial="USB", display="virtual")
    ops = []
    monkeypatch.setattr(dev, "connect", lambda: None)
    monkeypatch.setattr(dev, "alive", lambda: True)
    monkeypatch.setattr(dev, "close_app", lambda: ops.append("force-stop"))
    monkeypatch.setattr(dev, "screenshot", lambda: ops.append("shot") or np.zeros((20, 10, 3), dtype=np.uint8))
    hub = ss.ScrcpySessionHub(dev, tmp_path / "session-test.json")
    hub.start()
    try:
        result = cmd_doctor._platform(True)
        assert result["ok"] is True and "10×20" in result["detail"]
        assert "已连接实时预览" in result["detail"]
        assert ops == ["shot"] and not hub._done.is_set()
    finally:
        hub.shutdown(close_app=False)


def test_doctor_ocr_item_on_mac_follows_engine_auto_rule(monkeypatch, tmp_path):
    """#182 起 Mac 缺省也先用 SIMD：装好了 doctor 要写 SIMD（原来一律写 Apple Vision，设置页和实际不一致，11-28 rc.12 真窗口）；
    没装好退回 Apple Vision，不算出错。"""
    from hiro.cli import cmd_doctor
    from hiro.vision import simd_deps

    monkeypatch.delenv("HIRO_OCR", raising=False)
    monkeypatch.setenv("HIRO_SIMD_DEPS", str(tmp_path / "deps"))
    monkeypatch.setattr(cmd_doctor.sys, "platform", "darwin")
    monkeypatch.setattr(cmd_doctor, "_vision_installed", lambda: True)
    it = cmd_doctor._ocr()
    assert it["ok"] is True and it["optional"] is True
    assert it["detail"].startswith("Apple Vision") and "SIMD 未就绪" in it["detail"]
    monkeypatch.setattr(simd_deps, "unusable_reason", lambda deps: None)
    it = cmd_doctor._ocr()
    assert it["ok"] is True and it["detail"] == "SIMD OCR（PP-OCRv6 · Metal 加速）"
    monkeypatch.setattr(simd_deps, "unusable_reason", lambda deps: "缺少 .NET 10 Runtime")
    monkeypatch.setattr(cmd_doctor, "_vision_installed", lambda: False)
    assert cmd_doctor._ocr()["detail"].startswith("RapidOCR")


def test_platform_says_need_accessibility_on_mac(monkeypatch, tmp_path):
    """N101（11-29 Mac G1r8）：连上游戏但初星助手没有「辅助功能」权限（横屏 LIVE 进全屏要用）：连接这一项不过，标 need_accessibility；
    有权限或判断不了（None）时照常算连上。"""
    import hiro.devices
    from hiro.cli import cmd_doctor
    from hiro.devices import mac_access

    import numpy as np

    class Live:
        def connect(self):
            pass

        def screenshot(self):
            return np.zeros((1280, 720, 3), np.uint8)

        def close(self):
            pass

    monkeypatch.setattr(cmd_doctor.sys, "platform", "darwin")
    monkeypatch.delenv("HIRO_DEVICE", raising=False)
    monkeypatch.setattr(cmd_doctor, "Path", lambda p: type("P", (), {"exists": lambda self: True})())
    monkeypatch.setattr(hiro.devices, "open_device", lambda name=None: Live())
    monkeypatch.setattr(mac_access, "trusted", lambda: False)
    it = cmd_doctor._platform(True)
    assert it["ok"] is False and it.get("need_accessibility") is True and "辅助功能" in it["detail"]
    assert "已经开着还不行" in it["next"] and "删掉" in it["next"]  # N113：换版本后开关记在旧签名上，要删掉再加
    for t in (True, None):
        monkeypatch.setattr(mac_access, "trusted", lambda t=t: t)
        it = cmd_doctor._platform(True)
        assert it["ok"] is True and not it.get("need_accessibility")
    # Mac 上用模拟器（MuMu 等）：不切全屏，不要这个权限（N101 审查）
    monkeypatch.setattr(mac_access, "trusted", lambda: False)
    monkeypatch.setenv("HIRO_DEVICE", "mumu")
    it = cmd_doctor._platform(True)
    assert not it.get("need_accessibility")


def _game_images(root, counts):
    for cat, n in counts.items():
        d = root / cat
        d.mkdir(parents=True, exist_ok=True)
        for i in range(n):
            (d / f"{i}.png").write_bytes(b"x")


# 设计 2026-12-04「查询工具」：识别用的原图包（技能卡 / 偶像卡 / 饮料）装没装全。12-03 群友：下载失败只打了一行警告，选饮料、选卡全部认不出
@pytest.mark.synthetic  # 原图是测试里现建的空文件
def test_doctor_game_images_missing(run_cli, tmp_path, monkeypatch):
    monkeypatch.setenv("HIRO_KAA_GAME_DATA", str(tmp_path / "gd"))
    _game_images(tmp_path / "gd", {"skill_cards": 1916, "idol_cards": 0})
    _, env = run_cli("doctor")
    g = items(env)["game_images"]
    assert g["ok"] is False
    assert g["counts"] == {"skill_cards": 1916, "idol_cards": 0, "drinks": 0}
    assert "重装运行环境" in g["next"] and "偶像卡" in g["detail"] and "饮料" in g["detail"]


@pytest.mark.synthetic
def test_doctor_game_images_ok(run_cli, tmp_path, monkeypatch):
    monkeypatch.setenv("HIRO_KAA_GAME_DATA", str(tmp_path / "gd"))
    _game_images(tmp_path / "gd", {"skill_cards": 1916, "idol_cards": 504, "drinks": 29})
    _, env = run_cli("doctor")
    g = items(env)["game_images"]
    assert g["ok"] is True and g["counts"]["drinks"] == 29
