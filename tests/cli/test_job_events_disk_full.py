"""N147（12-01 Mac 探索第 14 张）：数据盘写满（ENOSPC），服务写 events.jsonl 抛 OSError，读子进程输出的 _pump 线程跟着退出，
再没人读管道：子进程日志写满 64 KB 管道后堵在 write，任务一直「运行中」，解开磁盘也回不来（22:39:38 起卡到 02:2x）。
写不进事件文件时丢这一条、照常往下读；恢复后补一条说明丢了几条。"""

import errno
import re
import sys
import time

from hiro.cli import jobs

# 子进程打 ~600 KB 日志（远超管道缓冲），正常退出
CHATTY = "import sys\nfor i in range(6000):\n    print('x' * 90, i, flush=True)\nprint('结果：打完了', flush=True)\n"


def _start(tmp_path, monkeypatch, fail_first: int):
    kind = jobs.Kind("t", "测试", lambda p, d: [sys.executable, "-c", CHATTY], lambda p: "测试任务")
    home = tmp_path / "home"
    home.mkdir()
    j = jobs.Job(home, kind, {})
    real = jobs.Job._append_event
    n = {"i": 0}

    def flaky(self, line):
        n["i"] += 1
        if 3 <= n["i"] < 3 + fail_first:  # 开局几条之后磁盘满一阵
            raise OSError(errno.ENOSPC, "No space left on device")
        real(self, line)

    monkeypatch.setattr(jobs.Job, "_append_event", flaky)
    j.start()
    deadline = time.time() + 30
    while j.state == "running" and time.time() < deadline:
        time.sleep(0.05)
    return j


def test_disk_full_while_pumping_does_not_hang_the_job(tmp_path, monkeypatch):
    j = _start(tmp_path, monkeypatch, fail_first=200)
    assert j.state == "done", j.state  # 原来：_pump 线程退出，子进程堵死，一直 running
    texts = [e["text"] for e in j.events()]
    note = next(t for t in texts if "没写进去" in t)  # 恢复后补一条说明
    m = re.search(r"有 (\d+) 条", note)
    assert m is not None, note
    lost = int(m.group(1))
    assert lost > 0 and sum(t.startswith("x") for t in texts) + lost == 6000  # 丢了几条就说几条
    assert texts[-1] == "打完了"  # 后面的事件照常写


def test_disk_full_to_the_end_still_finishes(tmp_path, monkeypatch):
    j = _start(tmp_path, monkeypatch, fail_first=10**9)  # 一直写不进
    assert j.state == "done", j.state


def test_recovery_note_has_its_own_seq(tmp_path, monkeypatch):
    """恢复时补的那条说明和紧跟着的事件不能同一个 seq：跟流客户端的游标停在两条中间，就会漏掉后面那条（CodeRabbit #301）。"""
    j = _start(tmp_path, monkeypatch, fail_first=5)
    seqs = [e["seq"] for e in j.events()]
    assert seqs == sorted(set(seqs)), "seq 有重复或乱序"


def test_partial_write_is_rolled_back(tmp_path, monkeypatch):
    """磁盘满时可能写进半行（没有换行）：要截回去，否则恢复后的下一条接在半行后面成了坏 JSON，events() 整个读不了（CodeRabbit #301）。"""
    kind = jobs.Kind("t", "测试", lambda p, d: [sys.executable, "-c", CHATTY], lambda p: "测试任务")
    home = tmp_path / "home"
    home.mkdir()
    j = jobs.Job(home, kind, {})
    real_open = jobs.Path.open
    n = {"i": 0}

    class Half:
        def __init__(self, f):
            self.f = f

        def __enter__(self):
            return self

        def __exit__(self, *a):
            self.f.close()

        def write(self, s):
            self.f.write(s[: len(s) // 2])
            self.f.flush()
            raise OSError(errno.ENOSPC, "No space left on device")

    def flaky_open(self, mode="r", *a, **kw):
        f = real_open(self, mode, *a, **kw)
        if self.name == "events.jsonl" and "a" in mode:
            n["i"] += 1
            if 3 <= n["i"] < 8:
                return Half(f)
        return f

    monkeypatch.setattr(jobs.Path, "open", flaky_open)
    j.start()
    deadline = time.time() + 30
    while j.state == "running" and time.time() < deadline:
        time.sleep(0.05)
    monkeypatch.setattr(jobs.Path, "open", real_open)
    assert j.state == "done", j.state
    texts = [e["text"] for e in j.events()]  # 不抛 JSONDecodeError
    assert texts[-1] == "打完了" and any("没写进去" in t for t in texts)


def test_disk_full_after_output_still_finishes(tmp_path, monkeypatch):
    """子进程输出读完后的收尾（读最后几步 / 最后一帧 / 存状态）碰到 OSError，_pump 线程也不能就此退出、任务一直「运行中」。"""

    def boom(self, *a, **kw):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(jobs.Job, "_read_frames", boom)
    monkeypatch.setattr(jobs.Job, "_read_steps", boom)
    j = _start(tmp_path, monkeypatch, fail_first=0)
    assert j.state == "done", j.state


def test_disk_full_with_stderr_also_failing_still_finishes(tmp_path, monkeypatch):
    """服务的 stderr 写在同一块盘的 service.log：磁盘满时诊断输出本身也抛 OSError，不能让 _pump 跟着退出（CodeRabbit #301）。"""

    class Broken:
        def write(self, s):
            raise OSError(errno.ENOSPC, "No space left on device")

        def flush(self):
            raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(sys, "stderr", Broken())

    def boom(self, *a, **kw):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(jobs.Job, "_read_frames", boom)
    j = _start(tmp_path, monkeypatch, fail_first=200)
    assert j.state == "done", j.state
