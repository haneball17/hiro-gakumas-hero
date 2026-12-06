"""N160（12-02 Windows 第 12 张葛城リーリヤ）：用户在界面上点暂停、再点停止，任务一直显示「停止中」，游戏却接着被打完了最终考试。
stop() 先删暂停旗标，再 `taskkill /PID <任务进程> /T`（不带 /F）：任务进程没有窗口，不带 /F 的 taskkill 结束不了，返回失败；
原来退到 proc.terminate()——只结束最外层那一个（uv 的 venv python 是个启动壳，下面还有真正的解释器、SIMD OCR 的 dotnet），
孙子进程成了孤儿接着点游戏，还拿着 stdout 管道，_pump 收不到 EOF，任务永远「停止中」。
不带 /F 失败时改成 taskkill /T /F 结束整棵树；还失败才 proc.kill()。"""

from types import SimpleNamespace as NS

from hiro.cli import jobs


def _run(monkeypatch, codes):
    calls = []

    def fake_run(argv, **kw):
        calls.append(argv)
        return NS(returncode=codes[min(len(calls), len(codes)) - 1])

    monkeypatch.setattr(jobs.sys, "platform", "win32")
    monkeypatch.setattr(jobs.subprocess, "run", fake_run)
    proc = NS(
        pid=37336,
        terminated=[],
        kill=lambda: proc.terminated.append("kill"),
        terminate=lambda: proc.terminated.append("terminate"),
    )
    return calls, proc


def test_graceful_taskkill_failure_falls_back_to_forced_tree_kill(monkeypatch):
    calls, proc = _run(monkeypatch, [1, 0])
    jobs._signal_tree(proc, kill=False)
    assert calls == [["taskkill", "/PID", "37336", "/T"], ["taskkill", "/PID", "37336", "/T", "/F"]]
    assert proc.terminated == []  # 不再只结束最外层


def test_forced_tree_kill_failure_kills_direct_child_as_last_resort(monkeypatch):
    calls, proc = _run(monkeypatch, [1, 1])
    jobs._signal_tree(proc, kill=False)
    assert calls[-1][-1] == "/F" and proc.terminated == ["kill"]


def test_kill_true_goes_straight_to_forced_tree_kill(monkeypatch):
    calls, proc = _run(monkeypatch, [0])
    jobs._signal_tree(proc, kill=True)
    assert calls == [["taskkill", "/PID", "37336", "/T", "/F"]] and proc.terminated == []


def test_taskkill_hang_falls_back_to_kill(monkeypatch):
    """taskkill 卡住（超时）不能把停止流程卡住：按失败处理，强制那次也超时就结束直接子进程（CodeRabbit #313）。"""
    import subprocess

    calls = []

    def hang(argv, **kw):
        calls.append((argv, kw.get("timeout")))
        raise subprocess.TimeoutExpired(argv, kw.get("timeout") or 0)

    monkeypatch.setattr(jobs.sys, "platform", "win32")
    monkeypatch.setattr(jobs.subprocess, "run", hang)
    proc = NS(pid=1, terminated=[], kill=lambda: proc.terminated.append("kill"), terminate=lambda: None)
    jobs._signal_tree(proc, kill=False)
    assert [c[0][-1] for c in calls] == ["/T", "/F"] and all(c[1] for c in calls)
    assert proc.terminated == ["kill"]
