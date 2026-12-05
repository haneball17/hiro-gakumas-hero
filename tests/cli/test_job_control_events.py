"""N194（12-03 Windows 第 21 张）：助手「停止」点了两下，任务一直跑到看门狗才停，事后分不清是请求没送到、还是送到了没停下——
服务端收到停止请求不留任何记录。现在 pause / takeover / resume / stop 收到时都往任务 events 写一条，
停止另外写「已发结束信号」和「进程已退出」。"""

import sys
import time

from hiro.cli import jobs


def _job(tmp_path, script="import time; time.sleep(30)"):
    kind = jobs.Kind("t", "测试", lambda p, d: [sys.executable, "-c", script], lambda p: "测试任务")
    home = tmp_path / "home"
    home.mkdir()
    j = jobs.Job(home, kind, {})
    j.start()
    deadline = time.time() + 10
    while j.proc is None and time.time() < deadline:
        time.sleep(0.05)
    return j


def _texts(j):
    return [e.get("text") or "" for e in j.events()]


def test_stop_records_request_signal_and_exit(tmp_path):
    j = _job(tmp_path)
    j.note_control("stop")
    j.stop()
    deadline = time.time() + 15
    while j.state in ("running", "stopping") and time.time() < deadline:
        time.sleep(0.05)
    texts = _texts(j)
    i = next(i for i, t in enumerate(texts) if "收到停止请求" in t)
    k = next(i for i, t in enumerate(texts) if "已发结束信号" in t)
    m = next(i for i, t in enumerate(texts) if "进程已退出" in t)
    assert i < k < m


def test_other_control_requests_are_recorded(tmp_path):
    j = _job(tmp_path)
    try:
        for action in ("pause", "takeover", "resume"):
            j.note_control(action)
        texts = _texts(j)
        for word in ("收到暂停请求", "收到接手请求", "收到继续请求"):
            assert any(word in t for t in texts), word
    finally:
        j.stop()


def test_rejected_control_is_recorded(tmp_path):
    j = _job(tmp_path)
    try:
        j.note_control("pause", rejected="这个任务不能暂停或接手，只能停止")
        assert any("收到暂停请求" in t and "没执行" in t and "只能停止" in t for t in _texts(j))
    finally:
        j.stop()


def test_second_stop_while_stopping_is_recorded(tmp_path):
    """停止中再点停止：回 no_job，但事件里记下收到请求和被拒原因（CodeRabbit #345）。"""
    from hiro.cli.service import Manager

    home = tmp_path / "home"
    home.mkdir()
    kind = jobs.Kind(
        "t", "测试", lambda p, d: [sys.executable, "-c", "import time; time.sleep(30)"], lambda p: "测试任务"
    )
    m = Manager(home)  # 先建 Manager 再起任务：Manager 初始化时会把磁盘上「在跑」的旧记录标成 lost（CodeRabbit #345）
    j = jobs.Job(home, kind, {})
    j.start()
    try:
        m.jobs[j.id] = m.current = j
        j.state = "stopping"
        res = m.control("stop", j.id)
        assert res["ok"] is False
        assert any("收到停止请求" in t and "stopping" in t for t in _texts(j))
    finally:
        j.state = "running"
        j.stop()
