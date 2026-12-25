from hiro.devices.base import DeviceUnavailable
from hiro.devices.scrcpy import PACKAGE, ScrcpyDevice, pack_start_app, package_root_tasks, scrcpy_displays

import pytest


def test_android_display_and_root_task_inventory_is_precise():
    assert scrcpy_displays('DisplayInfo{"scrcpy", displayId 42, ...} DisplayInfo{"other", displayId 3, ...}') == {42}
    text = f"RootTask id=11 displayId=0\n taskId=11: {PACKAGE}/.MainActivity\nRootTask id=20 displayId=0\n taskId=20: {PACKAGE}.other/.Other"
    assert package_root_tasks(text, PACKAGE) == [(11, 0)]
    mixed = f"RootTask id=11 displayId=0\n taskId=11: {PACKAGE}/.MainActivity\n taskId=20: com.other/.Other"
    assert package_root_tasks(mixed, PACKAGE) == [(11, 0)]


def test_running_game_requires_confirmation_and_never_moves_or_kills(monkeypatch):
    dev = ScrcpyDevice(serial="USB-ONE", run=lambda *_: (0, b"", b""))
    monkeypatch.setattr(dev, "_display_ids", lambda: {2, 42})
    monkeypatch.setattr(dev, "_game_tasks", lambda: [(11, 0)])
    monkeypatch.setattr(dev, "_adb", lambda *_args, **_kw: pytest.fail("must not move or kill game"))
    monkeypatch.setattr(dev, "_send_control", lambda data: pytest.fail("must not restart game"))
    with pytest.raises(DeviceUnavailable, match="请先在助手中确认"):
        dev._prepare_game({2})


def test_background_process_without_game_task_can_start_on_ready_display(monkeypatch):
    def adb(argv, _timeout):
        assert argv[-2:] == ["pidof", PACKAGE]
        return 0, b"26603\n", b""

    dev = ScrcpyDevice(serial="USB-ONE", run=adb)
    monkeypatch.setattr(dev, "_display_ids", lambda: {42})
    states = iter([[], [(11, 42)], [(11, 42)]])
    monkeypatch.setattr(dev, "_game_tasks", lambda: next(states))
    controls = []
    monkeypatch.setattr(dev, "_send_control", controls.append)
    dev._prepare_game(set())
    assert controls == [pack_start_app(PACKAGE)]
    assert "vd_destroy_content=false" in dev._server_args("123")


def test_unknown_display_does_not_start_or_kill_game(monkeypatch):
    dev = ScrcpyDevice(serial="USB-ONE", run=lambda *_: (0, b"", b""))
    monkeypatch.setattr(dev, "_display_ids", lambda: {42})
    monkeypatch.setattr(dev, "_adb", lambda *_a, **_kw: pytest.fail("must not kill game"))
    monkeypatch.setattr(dev, "_send_control", lambda _: pytest.fail("must not start game"))
    with pytest.raises(DeviceUnavailable, match="未能确认新建的 scrcpy 虚拟屏"):
        dev._prepare_game({42})
