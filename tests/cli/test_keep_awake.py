"""任务运行时防休眠（11-27 用户）：有任务在跑时持有；最后一个结束后再撑 grace 秒（跑完关游戏要几秒）才放开。"""

from hiro.cli import keep_awake


class _B:
    def __init__(self):
        self.calls = []

    def hold(self):
        self.calls.append("hold")
        return True

    def release(self):
        self.calls.append("release")


def test_hold_while_running_and_grace_after():
    now = [0.0]
    b = _B()
    k = keep_awake.KeepAwake(b, grace=120, clock=lambda: now[0])
    k._ensure_thread = lambda: None  # 测试里手动 step
    k.acquire()
    k.acquire()  # 两个任务
    k.step()
    assert b.calls == ["hold"]
    k.release()
    k.step()
    assert b.calls == ["hold"]  # 还有一个在跑
    k.release()
    now[0] = 60
    k.step()
    assert b.calls == ["hold"]  # 结束不到 2 分钟：照样撑着（关游戏、下一项）
    now[0] = 121
    k.step()
    assert b.calls == ["hold", "release"]
    k.acquire()
    k.step()
    assert b.calls == ["hold", "release", "hold"]


def test_disabled_by_env(monkeypatch):
    monkeypatch.setenv("HIRO_KEEP_AWAKE", "0")
    assert keep_awake.shared() is None


def test_backend_failure_does_not_break(monkeypatch):
    class Bad:
        def hold(self):
            raise OSError("不支持")

    k = keep_awake.KeepAwake(Bad(), clock=lambda: 0.0)
    k._ensure_thread = lambda: None
    k.acquire()
    k.step()  # 不抛
    assert not k._held


def test_thread_holds_and_releases_for_real():
    """常驻线程真的会持有、到时放开（grace 设 0）。"""
    import time

    b = _B()
    k = keep_awake.KeepAwake(b, grace=0, poll=0.05)
    k.acquire()
    for _ in range(100):
        if b.calls == ["hold"]:
            break
        time.sleep(0.02)
    assert b.calls == ["hold"]
    k.release()
    for _ in range(100):
        if b.calls == ["hold", "release"]:
            break
        time.sleep(0.02)
    assert b.calls == ["hold", "release"]


def test_backend_falls_back_when_windows_api_missing(monkeypatch):
    """sys.platform 被改成 win32、却没有 ctypes.windll（Linux CI 上测 Windows 分支）：不防睡眠，不让任务起不来。"""
    import ctypes

    from hiro.cli import keep_awake

    monkeypatch.setattr(keep_awake.sys, "platform", "win32")
    monkeypatch.delattr(ctypes, "windll", raising=False)
    assert keep_awake._backend() is None


def test_mac_caffeinate_follows_service_pid(monkeypatch):
    """caffeinate 带 -w 服务进程号：服务被杀时它也结束（CodeRabbit #216）。"""
    import os

    from hiro.cli import keep_awake

    seen = []

    class P:
        def poll(self):
            return None

    monkeypatch.setattr(keep_awake.shutil, "which", lambda name: "/usr/bin/caffeinate")
    monkeypatch.setattr(keep_awake.subprocess, "Popen", lambda argv, **kw: seen.append(argv) or P())
    assert keep_awake._Mac().hold()
    assert seen == [["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())]]


def test_start_failure_releases_keep_awake(hiro_home, monkeypatch):
    """#216 review：取得防睡眠之后存盘 / 起线程出错（磁盘满等），_pump 没跑起来：要当场释放，不然机器一直不睡。"""
    from hiro.cli import jobs

    import pytest

    k = keep_awake.KeepAwake(_B(), grace=0, clock=lambda: 0.0)
    k._ensure_thread = lambda: None
    monkeypatch.setattr(keep_awake, "shared", lambda: k)
    killed = []

    class P:
        pid, stdout = 1, None

        def wait(self, timeout=None):
            return -9

    monkeypatch.setattr(jobs.subprocess, "Popen", lambda *a, **kw: P())
    monkeypatch.setattr(jobs, "_signal_tree", lambda proc, kill=False: killed.append(kill))
    job = jobs.Job(hiro_home, jobs.KINDS["selftest"], {})

    def boom():
        raise OSError("磁盘满")

    monkeypatch.setattr(job, "_save", boom)
    with pytest.raises(OSError):
        job.start()
    assert k._n == 0 and killed == [True]  # 子进程先结束（不留孤儿），再放开防睡眠


def test_dmm_keeps_display_on(monkeypatch):
    """11-29 实机：DMM 跑着时接电源 10 分钟关屏、关屏即锁屏，后台点击读不到光标，任务停下。DMM 要显示器亮着，adb 的不用。"""
    monkeypatch.setattr(keep_awake.sys, "platform", "win32")
    assert keep_awake._needs_display({"HIRO_DEVICE": "dmm"})
    assert keep_awake._needs_display({})  # auto：Windows 上就是 DMM
    assert not keep_awake._needs_display({"HIRO_DEVICE": "mumu"})
    assert not keep_awake._needs_display({"HIRO_DEVICE": "adb"})


def test_windows_flags(monkeypatch):
    """DMM：ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED；其他：不带 ES_DISPLAY_REQUIRED。放开只留 ES_CONTINUOUS。"""
    import ctypes
    import types

    calls = []

    def fake(flags):
        calls.append(flags)
        return 1

    monkeypatch.setattr(
        ctypes,
        "windll",
        types.SimpleNamespace(kernel32=types.SimpleNamespace(SetThreadExecutionState=fake)),
        raising=False,
    )
    assert keep_awake._Windows(display=True).hold()
    assert keep_awake._Windows(display=False).hold()
    keep_awake._Windows().release()
    es = keep_awake.ES_CONTINUOUS | keep_awake.ES_SYSTEM_REQUIRED
    assert calls == [es | keep_awake.ES_DISPLAY_REQUIRED, es, keep_awake.ES_CONTINUOUS]
