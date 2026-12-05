"""N143（CodeRabbit #285）：点按钮的中断处理器点了框没关，会每拍重复点、吃掉这一拍，看门狗永远等不到「没进展」。
同一个处理器连着处理超过 STREAK_MAX_S 就不再拦。"""

import logging
from types import SimpleNamespace as NS

from hiro.runtime import interrupts

MAX = interrupts.STREAK_MAX_S
STEP = 2.0  # 一拍约 2 秒（小于 STREAK_GAP_S，算「连着」）


def _rt(now):
    return NS(clock=lambda: now[0])


def _run(rt, chain, now, until, step=STEP):
    """从 now 起每 step 秒走一拍，走到 until（含）；返回 [(时刻, check 结果)]。"""
    out = []
    while now[0] <= until:
        out.append((now[0], interrupts.check(None, rt, chain)))
        now[0] += step
    now[0] -= step
    return out


def stuck_box(frame, rt):
    return "点了某个框"


def other(frame, rt):
    return None


def test_stuck_handler_released_after_cap():
    now = [0.0]
    rt = _rt(now)
    chain = (stuck_box, other)
    out = _run(rt, chain, now, MAX)
    assert all(r == "点了某个框" for _, r in out)
    now[0] += STEP
    assert interrupts.check(None, rt, chain) is None  # 不再拦：交回判页 / 看门狗


def test_streak_resets_when_handler_stops():
    now, state = [0.0], {"on": True}
    rt = _rt(now)

    def flaky(frame, rt):
        return "点了" if state["on"] else None

    chain = (flaky,)
    _run(rt, chain, now, 80.0)
    now[0] += STEP
    state["on"] = False
    assert interrupts.check(None, rt, chain) is None  # 有一拍没处理：重新计时
    state["on"] = True
    now[0] += STEP
    out = _run(rt, chain, now, now[0] + MAX - 2 * STEP)
    assert all(r == "点了" for _, r in out)


def test_exempt_handlers_not_capped():
    now = [0.0]
    rt = _rt(now)

    def comm(frame, rt):  # 名字在 STREAK_EXEMPT 里：自己有上限
        return "点リトライ"

    out = _run(rt, (comm,), now, 3 * MAX)
    assert all(r == "点リトライ" for _, r in out)


def test_capped_handler_not_called_during_cooldown_then_rearmed():
    """超时后冷却期内不再调用它（调用就会点按钮：主循环判页 / 兜底同一帧再点一次，一拍两方动手，#292 review）；
    冷却完重新给它机会。"""
    now, calls = [0.0], []
    rt = _rt(now)

    def stuck(frame, rt):
        calls.append(now[0])
        return "点了"

    chain = (stuck,)
    _run(rt, chain, now, MAX)
    n = len(calls)
    now[0] += STEP
    cooldown = _run(rt, chain, now, now[0] + MAX - STEP)
    assert all(r is None for _, r in cooldown) and len(calls) == n  # 冷却中：不调用、不拦
    now[0] += 2 * STEP
    assert interrupts.check(None, rt, chain) == "点了" and len(calls) == n + 1  # 冷却完：重新计时、照常处理


def test_warning_logged_again_for_a_second_stuck_episode(caplog):
    now, state = [0.0], {"on": True}
    rt = _rt(now)

    def flaky(frame, rt):
        return "点了" if state["on"] else None

    chain = (flaky,)
    with caplog.at_level(logging.WARNING, logger=interrupts.__name__):
        _run(rt, chain, now, MAX + 2 * STEP)  # 第一次卡住
        now[0] += 2 * MAX  # 冷却过去
        state["on"] = False
        interrupts.check(None, rt, chain)  # 框关了
        state["on"] = True
        now[0] += STEP
        _run(rt, chain, now, now[0] + MAX + 2 * STEP)  # 第二次卡住
    assert sum("不再拦" in r.getMessage() for r in caplog.records) == 2


def test_gap_where_handler_was_not_reached_breaks_the_streak():
    """前面的处理器把拍拿走（或抛异常、日切恢复）期间它没被调用：这段时间不算「连着处理」（CodeRabbit #292）。"""
    now, state = [0.0], {"first": False}
    rt = _rt(now)

    def first(frame, rt):
        return "前面的处理器" if state["first"] else None

    calls = []

    def later(frame, rt):
        calls.append(now[0])
        return "后面的处理器"

    chain = (first, later)
    assert interrupts.check(None, rt, chain) == "后面的处理器"
    state["first"] = True
    now[0] += STEP
    _run(rt, chain, now, 120.0)
    state["first"] = False
    now[0] += STEP
    assert interrupts.check(None, rt, chain) == "后面的处理器" and calls[-1] == now[0]


def test_safety_handlers_are_exempt():
    """带停机 / 婉拒判断的确认框处理器不跳过：跳过就少了一层「花钻 / 没读到取消就停」的保护（CodeRabbit #292）。"""
    for name in ("customize_confirm", "reroll_confirm", "decision_confirm"):
        assert name in interrupts.STREAK_EXEMPT
        assert any(getattr(fn, "__name__", "") == name for fn in interrupts.DEFAULT)


def test_daily_popup_is_exempt():
    """日常的 Popup（实例，不是函数）管「含ジュエル的确认框马上点キャンセル」：不能被冷却跳过（CodeRabbit #292）。"""
    from hiro.daily.common import Popup

    now, calls = [0.0], []
    rt = _rt(now)
    popup = Popup()

    def fake(f, rt):
        calls.append(now[0])
        return "要花钻石的确认框 → 取消"

    popup.__class__ = type("P", (Popup,), {"__call__": lambda self, f, rt: fake(f, rt)})
    out = _run(rt, (popup,), now, 3 * MAX)
    assert all(r is not None for _, r in out) and len(calls) == len(out)
