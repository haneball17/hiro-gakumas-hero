"""hiro game screen：没任务时截一张游戏画面给游戏运行现状页（11-29），只读、只留最近几张、连不上讲原因。"""

import numpy as np
import pytest

pytestmark = pytest.mark.synthetic  # 不读样例截图（自己造的图）


class FakeDev:
    def __init__(self, fail=None):
        self.fail, self.closed = fail, False

    def connect(self):
        if self.fail:
            raise RuntimeError(self.fail)

    def screenshot(self):
        return np.full((1280, 720, 3), 90, np.uint8)

    def close(self):
        self.closed = True


def _idle(monkeypatch):
    from hiro.cli import client

    monkeypatch.setattr(client, "data", lambda op, body=None: {"current": None, "recent": []})


def test_saves_screen_and_keeps_latest(run_cli, monkeypatch, hiro_home):
    import hiro.devices as devices
    from hiro.cli import cmd_run

    _idle(monkeypatch)
    dev = FakeDev()
    monkeypatch.setattr(devices, "open_device", lambda name=None: dev)
    paths = []
    for i in range(cmd_run.SCREEN_KEEP + 2):
        monkeypatch.setattr(cmd_run.time, "time", lambda i=i: 1_700_000_000 + i)
        code, env = run_cli("game", "screen")
        assert code == 0, env
        assert env["data"]["width"] == 720 and env["data"]["height"] == 1280
        paths.append(env["data"]["path"])
    assert dev.closed
    left = sorted(p.name for p in (hiro_home / "work" / "screen").glob("screen-*.jpg"))
    assert len(left) == cmd_run.SCREEN_KEEP and paths[-1].endswith(left[-1])


def test_unreachable_game_says_why(run_cli, monkeypatch):
    import hiro.devices as devices

    _idle(monkeypatch)
    monkeypatch.setattr(devices, "open_device", lambda name=None: FakeDev(fail="找不到游戏窗口"))
    code, env = run_cli("game", "screen")
    assert code == 1 and env["error"]["code"] == "unavailable"
    assert "找不到游戏窗口" in env["error"]["message"]


def test_refused_while_job_runs_on_legacy_win32(run_cli, monkeypatch):
    import hiro.devices as devices
    from hiro.cli import client

    monkeypatch.setenv("HIRO_DEVICE", "dmm")
    monkeypatch.setenv("HIRO_DMM_BACKEND", "dmm-win32")
    monkeypatch.setattr(client, "data", lambda op, body=None: {"current": {"id": "j1", "state": "running"}})
    monkeypatch.setattr(devices, "open_device", lambda name=None: FakeDev())
    code, env = run_cli("game", "screen")
    assert code == 1 and env["error"]["code"] == "busy"


def test_readonly_preview_allowed_while_job_runs_on_gaku_autotools(run_cli, monkeypatch, hiro_home):
    import hiro.devices as devices
    from hiro.cli import client

    class FakePreviewDev:
        def preview_screenshot(self):
            return np.full((1280, 720, 3), 90, np.uint8), {"frame_source": "present"}

    monkeypatch.setenv("HIRO_DEVICE", "dmm")
    monkeypatch.delenv("HIRO_DMM_BACKEND", raising=False)
    monkeypatch.setattr(client, "data", lambda op, body=None: {"current": {"id": "j1", "state": "running"}})
    monkeypatch.setattr(devices, "open_device", lambda name=None: FakePreviewDev())
    code, env = run_cli("game", "screen")
    assert code == 0, env
    assert env["data"]["width"] == 720 and env["data"]["height"] == 1280
