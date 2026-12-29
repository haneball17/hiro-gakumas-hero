"""执行层看门狗（hiro.runtime.loop.Runtime.checkpoint）：处理器里跑的执行层循环（考试循环、技能卡移动……）自己转，
主循环的空转看门狗 / 空闲停机 / 出错计数都只在主循环每一拍才查，管不到。12-04 千奈选拔①：考试里一个没有上限的内层循环
转了 13 分钟、没有日志，直到用户接手。

处理器连续 exec_stall_s 秒没有进展（会话没观测到新局面、没有报进展）→ 在检查点抛 HandBack，主循环接住、重新判页；
本局第 EXEC_STALL_LIMIT 次停机。检查点 = 执行层的 sleep / Loop 每拍（hiro.devices.active._tick）。"""

from types import SimpleNamespace as NS

from hiro.devices import active
from hiro.loop.errors import HandBack, ResumeBlocked
from hiro.runtime import DONE, STAY, Frame, PageHit, Runtime
from hiro.runtime import loop as rloop

import numpy as np
import pytest

CAP = 20000


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, s):
        self.now += s


class Dev:
    name = "fake"

    def __init__(self):
        self.taps = []

    def screenshot(self):
        return np.zeros((1280, 720, 3), np.uint8)

    def tap(self, x, y):
        self.taps.append((x, y))


def make(handler, *, session=None, **kw):
    clock = Clock()
    rt = Runtime(Dev(), lambda img: PageHit("HIF_EXAM"), handlers={"HIF_EXAM": handler}, session=session, clock=clock,
                 sleep=clock.sleep, **kw)  # fmt: skip

    def shot():
        f = Frame(np.zeros((1280, 720, 3), np.uint8), clock())
        rt.screen.frame = f
        return f

    rt.screen.shot = shot
    return rt, clock


def spinning(counter, *, via_active=False, progress=None):
    """不会自己停的执行层循环：每拍过检查点（直接调 rt.checkpoint，或经 hiro.devices.active.sleep）。"""

    def handler(rt, frame, hit):
        while counter["n"] < CAP:
            counter["n"] += 1
            if progress is not None:
                progress(rt, counter["n"])
            if via_active:
                active.sleep(1.0)
            else:
                rt.checkpoint()
                rt.sleep(1.0)
        return DONE

    return handler


def test_stuck_handler_is_interrupted():
    counter = {"n": 0}
    rt, clock = make(spinning(counter))
    rt.step()
    assert counter["n"] < CAP, "处理器一直转，检查点没有打断它"
    assert 299 <= clock.now <= 320


def test_interrupted_through_active_sleep():
    """执行层用的是 hiro.devices.active 的 sleep / Loop：同样能打断。"""
    counter = {"n": 0}
    rt, _ = make(spinning(counter, via_active=True))
    active.use(rt)
    try:
        rt.step()
    finally:
        active.use(None)
    assert counter["n"] < CAP


def test_progress_keeps_handler_running():
    """会话一直观测到新局面（考试每出一张牌）：不打断。"""
    counter = {"n": 0}
    guard = NS(progress_t=0.0)
    session = NS(guard=guard, observe=lambda **kw: None, note=lambda *a: None, recover=lambda *a: None)

    def progress(rt, n):
        if n % 30 == 0:
            guard.progress_t = rt.clock()

    rt, _ = make(spinning(counter, progress=progress), session=session)
    rt.step()
    assert counter["n"] == CAP


def test_stops_after_limit():
    """本局一再卡住：到 EXEC_STALL_LIMIT 次停机，不无限循环下去。"""
    counter = {"n": 0}

    def handler(rt, frame, hit):
        counter["n"] = 0
        return spinning(counter)(rt, frame, hit)

    rt, _ = make(handler)
    limit = getattr(rloop, "EXEC_STALL_LIMIT", 3)
    for _ in range(limit - 1):
        rt.step()
    with pytest.raises(ResumeBlocked):
        rt.step()


def test_off_when_disabled():
    counter = {"n": 0}
    rt, _ = make(spinning(counter), exec_stall_s=None)
    rt.step()
    assert counter["n"] == CAP


def test_not_armed_outside_handlers():
    """主循环自己、开局 / 收尾的 drive / wait_until（不在处理器里）不受它管。"""
    rt, clock = make(lambda rt, f, h: DONE)
    clock.now = 10_000.0
    rt.checkpoint()  # 不抛


def _session(recs):
    return NS(guard=NS(progress_t=0.0), observe=lambda **kw: None, note=lambda *a: None,
              recover=lambda cat, msg: recs.append(cat),
              trace=NS(next_seq=lambda: 1, save_frame=lambda seq, img: f"frame-{seq}"))  # fmt: skip


def test_handback_recorded_and_stops_at_limit():
    """处理器抛 HandBack（考试里画面离开考试）：这一拍 STAY、记一笔恢复、下一拍重新判页；同一类到 limit 次停机。"""
    recs = []

    def handler(rt, f, hit):
        raise HandBack("考试里画面变成 ACTION_SELECT", kind="exam_left", limit=3, category="page_misjudged")

    rt, _ = make(handler, session=_session(recs))
    assert rt.step() is STAY and rt.step() is STAY
    assert rt._base is None and rt._unknown_since is None
    with pytest.raises(ResumeBlocked):
        rt.step()
    assert recs == ["page_misjudged"] * 3


def test_handback_passes_through_wait_until():
    """drive / wait_until 的 _guarded 不吞 HandBack（不当普通异常重试 ERROR_LIMIT 次），一直传到 step。"""
    calls = {"n": 0}

    def pred(f):
        calls["n"] += 1
        raise HandBack("交回", kind="k")

    def handler(rt, f, hit):
        rt.wait_until(pred, 30.0)
        return DONE

    rt, _ = make(handler)
    rt.interrupts = ()
    assert rt.step() is STAY
    assert calls["n"] == 1 and rt._handbacks == {"k": 1}


def test_stall_interrupts_wait_until_inside_handler():
    """处理器里调 wait_until 一直等不到：每拍的检查点到 exec_stall_s 打断，不等它自己的超时。"""

    def handler(rt, f, hit):
        rt.wait_until(lambda f: False, 5000.0)
        return DONE

    rt, clock = make(handler)
    rt.interrupts = ()
    assert rt.step() is STAY
    assert clock.now < 1000 and rt._handbacks == {"exec_stall": 1}


def test_freeze_between_checkpoints_not_counted():
    """处理器跑到一半，进程 / 系统被卡住 20 分钟（N225），或一次很长的调用：两个检查点之间隔了很久，那段不算没进展，不打断。"""
    counter = {"n": 0}

    def handler(rt, frame, hit):
        while counter["n"] < 400:
            counter["n"] += 1
            if counter["n"] == 200:
                rt.sleep(1200.0)  # 卡住
            rt.checkpoint()
            rt.sleep(1.0)
        return DONE

    rt, _ = make(handler)
    assert rt.step() is DONE and counter["n"] == 400  # 卡住前后各 200s 没进展，都不到 300s


def test_long_call_every_round_still_interrupted():
    """每一轮都有一次长调用（Codex 一直超时，约 130s），局面一直不变：不当成系统卡住跳过，照样打断。"""
    counter = {"n": 0}

    def handler(rt, frame, hit):
        while counter["n"] < 50:
            counter["n"] += 1
            rt.sleep(130.0)
            rt.checkpoint()
        return DONE

    rt, clock = make(handler)
    assert rt.step() is STAY and counter["n"] < 50 and clock.now < 600
