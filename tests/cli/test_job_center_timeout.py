"""CodeRabbit #337：任务结束时把 DMM 窗口挪回中间（restore_dmm_window → SetWindowPos）在游戏窗口无响应时会卡住；
原来同步调用，任务就一直停在「运行中」。现在放线程里最多等 CENTER_TIMEOUT_S 秒。"""

import sys
import threading
import time

from hiro.cli import jobs


def test_blocked_window_centering_does_not_keep_job_running(tmp_path, monkeypatch):
    hold = threading.Event()
    monkeypatch.setattr(jobs, "restore_dmm_window", lambda start: hold.wait(30))
    monkeypatch.setattr(jobs, "dmm_window_rect", lambda: None)
    monkeypatch.setattr(jobs, "CENTER_TIMEOUT_S", 0.2)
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


def test_no_second_centering_while_first_is_stuck(monkeypatch):
    hold = threading.Event()
    calls = []

    def blocked(start):
        calls.append(1)
        hold.wait(30)

    monkeypatch.setattr(jobs, "restore_dmm_window", blocked)
    monkeypatch.setattr(jobs, "CENTER_TIMEOUT_S", 0.1)
    monkeypatch.setattr(jobs, "_CENTERING", None)
    try:
        jobs._center_dmm_once()
        jobs._center_dmm_once()  # 第一次还卡着：不再开
        assert calls == [1]
    finally:
        hold.set()
