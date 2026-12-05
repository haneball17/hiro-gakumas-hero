"""N211（12-04 Windows，和明日方舟 MuMu 同屏）：任务结束时把 DMM 窗口一律挪到屏幕正中，压进了右半边 MuMu 的区域、
被 MAA 窗口盖住。改成挪回开局前的位置；开局前没记到（或那时就不在屏幕上）时，只在窗口出屏 / 最小化时才居中。"""

import sys
import threading
import time

from hiro.cli import jobs
from hiro.devices import win_window

WORK = (0, 0, 1920, 1032)
START = (380, 0, 955, 1032)  # 开局前：左半边
NOW_MID = (680, 0, 1255, 1032)  # 跑完：被点击挪到别处


def test_restore_pos_back_to_start():
    assert win_window.restore_pos(START, NOW_MID, WORK, iconic=False) == (380, 0)


def test_restore_pos_no_move_when_already_there():
    assert win_window.restore_pos(START, START, WORK, iconic=False) is None


def test_restore_pos_without_start_leaves_visible_window_alone():
    assert win_window.restore_pos(None, NOW_MID, WORK, iconic=False) is None  # 不再默认居中


def test_restore_pos_without_start_centers_only_offscreen_or_minimized():
    off_left = (-500, 100, 75, 1132)  # 大半在屏幕左边外、标题栏只剩一点
    off_top = (300, -400, 875, 632)  # 标题栏在屏幕上边外
    assert win_window.restore_pos(None, off_left, WORK, iconic=False) == win_window.center_pos(575, 1032, WORK)
    assert win_window.restore_pos(None, off_top, WORK, iconic=False) == win_window.center_pos(575, 1032, WORK)
    assert win_window.restore_pos(None, START, WORK, iconic=True) == win_window.center_pos(575, 1032, WORK)


def test_restore_pos_ignores_start_that_was_offscreen():
    bad_start = (-500, 100, 75, 1132)
    assert win_window.restore_pos(bad_start, NOW_MID, WORK, iconic=False) is None
    assert win_window.restore_pos(bad_start, bad_start, WORK, iconic=False) == win_window.center_pos(575, 1032, WORK)


def test_job_remembers_start_rect_and_restores_it(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(jobs, "dmm_window_rect", lambda: START)
    monkeypatch.setattr(jobs, "restore_dmm_window", lambda start: seen.append(start))
    kind = jobs.Kind("t", "测试", lambda p, d: [sys.executable, "-c", "print('hi')"], lambda p: "测试任务")
    home = tmp_path / "home"
    home.mkdir()
    j = jobs.Job(home, kind, {})
    j.start()
    deadline = time.time() + 10
    while j.state == "running" and time.time() < deadline:
        time.sleep(0.05)
    assert j.state == "done" and seen == [START]


def test_restore_dmm_window_only_for_dmm(monkeypatch):
    calls = []
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(win_window, "restore", lambda start, **k: calls.append(start) or (0, 0))
    monkeypatch.setenv("HIRO_DEVICE", "mumu")
    jobs.restore_dmm_window(START)
    assert calls == []
    monkeypatch.delenv("HIRO_DEVICE")  # 初星助手不设：Windows 上就是 DMM
    jobs.restore_dmm_window(START)
    assert calls == [START]

    def boom(*a, **k):
        raise OSError("拒绝访问")

    monkeypatch.setattr(win_window, "restore", boom)
    jobs.restore_dmm_window(START)  # 不抛


def test_blocked_restore_does_not_keep_job_running(tmp_path, monkeypatch):
    hold = threading.Event()
    monkeypatch.setattr(jobs, "dmm_window_rect", lambda: None)
    monkeypatch.setattr(jobs, "restore_dmm_window", lambda start: hold.wait(30))
    monkeypatch.setattr(jobs, "CENTER_TIMEOUT_S", 0.2)
    monkeypatch.setattr(jobs, "_CENTERING", None)
    kind = jobs.Kind("t", "测试", lambda p, d: [sys.executable, "-c", "print('hi')"], lambda p: "测试任务")
    home = tmp_path / "home"
    home.mkdir()
    j = jobs.Job(home, kind, {})
    j.start()
    deadline = time.time() + 10
    while j.state == "running" and time.time() < deadline:
        time.sleep(0.05)
    hold.set()
    assert j.state == "done"
