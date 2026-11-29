"""实时画面（游戏运行现状页）：设备截图按节流存进 HIRO_LIVE_DIR，任务服务读 live.jsonl 发 frame 事件。"""

import json

from hiro.devices import base
from hiro.devices.base import LogicalScreen, live_tap, settled_frame

import numpy as np
import pytest

pytestmark = pytest.mark.synthetic  # 不读样例截图（自己造的图）


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    monkeypatch.setattr(base, "_live_at", None)
    monkeypatch.setattr(base, "_live_warned", False)


def img(value=100):
    a = np.zeros((1280, 720, 3), np.uint8)
    a[...] = value
    return a


def test_no_env_does_nothing(tmp_path):
    assert live_tap(img(), env={}) is None
    assert list(tmp_path.iterdir()) == []


def test_throttled_and_indexed(tmp_path):
    t = {"now": 0.0}
    env = {"HIRO_LIVE_DIR": str(tmp_path / "live")}
    first = live_tap(img(), clock=lambda: t["now"], env=env)
    assert first and (tmp_path / "live" / first).is_file()
    t["now"] = 1.0  # 不到 1.5 秒：不存
    assert live_tap(img(), clock=lambda: t["now"], env=env) is None
    t["now"] = 1.6
    second = live_tap(img(), clock=lambda: t["now"], env=env)
    assert second and second != first
    rows = [json.loads(x) for x in (tmp_path / "live" / "live.jsonl").read_text().splitlines()]
    assert [r["file"] for r in rows] == [first, second]
    assert all(isinstance(r["t"], float) for r in rows)
    assert not list((tmp_path / "live").glob("*.part"))


def test_keeps_only_latest(tmp_path, monkeypatch):
    t = {"now": 0.0}
    env = {"HIRO_LIVE_DIR": str(tmp_path), "HIRO_LIVE_EVERY": "0"}
    ns = iter(range(1, 100))
    monkeypatch.setattr(base.time, "time", lambda: 1_700_000_000 + next(ns))  # 文件名按时间排序
    names = [live_tap(img(i), clock=lambda: t["now"], env=env) for i in range(base.LIVE_KEEP + 4)]
    left = sorted(p.name for p in tmp_path.glob("live-*.jpg"))
    assert left == sorted(names[-base.LIVE_KEEP :])


def test_write_error_never_breaks_screenshot(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")  # 目录位置被一个文件占着：mkdir 失败
    env = {"HIRO_LIVE_DIR": str(blocker / "live")}
    assert live_tap(img(), env=env) is None
    assert base._live_warned


def test_settled_frame_feeds_live_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("HIRO_LIVE_DIR", str(tmp_path))
    out = settled_frame(lambda: img(), LogicalScreen())
    assert out.shape == (1280, 720, 3)
    assert len(list(tmp_path.glob("live-*.jpg"))) == 1
