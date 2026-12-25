"""继续自动打时删暂停旗标：Windows 上子进程正在读旗标（pause_flag.reason 每 0.1s 读一次）的那一瞬删不掉（WinError 32），
原来「继续」偶尔没生效、任务一直停着（12-09 全套检查 test_pause_takeover_resume_use_the_flag 时好时坏，负载下复现）。"""

import threading
import time

from hiro.cli import jobs


def test_unlink_waits_for_reader_to_close(tmp_path):
    flag = tmp_path / "pause.flag"
    flag.write_text("1 暂停", encoding="utf-8")
    f = flag.open(encoding="utf-8")  # 另一个进程正读着
    threading.Thread(target=lambda: (time.sleep(0.2), f.close()), daemon=True).start()
    jobs._unlink_flag(flag)
    assert not flag.exists()


def test_resume_uses_retrying_unlink(monkeypatch, tmp_path):
    """复审 #2：「继续」走带重试的删除（Linux / macOS 上打开着的文件也删得掉，上面那条只在 Windows 测得到重试）。"""
    import contextlib
    from types import SimpleNamespace

    calls = []
    monkeypatch.setattr(jobs, "_unlink_flag", lambda p: calls.append(p))
    job = SimpleNamespace(_end_lock=threading.Lock(), _note_external_takeover=lambda: None, flag=tmp_path / "pause.flag",
                          _ended=False, state="paused", emit=lambda *a, **k: None, _save=contextlib.nullcontext)  # fmt: skip
    jobs.Job.resume(job)  # type: ignore[arg-type]
    assert calls == [job.flag] and job.state == "running"
