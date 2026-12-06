"""N136（12-01 Windows 秦谷美鈴）：属性满值 1000 被读成 10、当读错丢掉，规则照选 Vo SP 课程，游戏弹
「レッスンパラメータ上限 / レッスンを開始してよろしいですか？ キャンセル / 開始する」；没有处理器，180 秒停机。
中断层认出就点「キャンセル」，把刚选那门课的属性记成上限值，决策器的上限过滤下次就跳过它。"""

import os
from pathlib import Path
from types import SimpleNamespace as NS

from hiro.contracts.action import Action
from hiro.runtime import interrupts

import pytest
from test_runtime import T, frame, runtime  # 同目录（pytest 把测试目录放进 sys.path）

DLG = {"kind": "other", "title": "レッスンパラメータ上限", "danger": False, "y": 760}
TEXTS = [
    T("レッスンパラメータ上限", 300, 760),
    T("選択したレッスンで上昇するパラメータは", 360, 815),
    T("すでに上限に到達しています。", 340, 840),
    T("キャンセル", 236, 1160),
    T("開始する", 515, 1160),
]


def _session(attr="Vo", option="training", produce=None):
    decision = NS(action=Action.produce_next(option, attr=attr, sp=True))
    state = NS(
        produce=produce if produce is not None else {"mode": "produce-001", "step": 9, "params": {"Vo": 881, "Da": 368}}
    )
    return NS(last_decision=("ACTION_SELECT", decision), state=state)


def test_cancels_and_marks_attr_capped():
    rt, _ = runtime([frame()])
    rt.session = _session()
    msg = interrupts.lesson_param_cap(frame(TEXTS, dialog=DLG), rt)
    assert "キャンセル" in msg and "Vo 记成上限 1000" in msg
    assert rt.raw_device.taps == [(236, 1160)]  # 不点「開始する」
    assert rt.session.state.produce["params"] == {"Vo": 1000, "Da": 368}


def test_uses_cap_read_from_page():
    rt, _ = runtime([frame()])
    rt.session = _session(produce={"mode": "produce-002", "param_cap": 1500, "params": {"Vo": 900}})
    interrupts.lesson_param_cap(frame(TEXTS, dialog=DLG), rt)
    assert rt.session.state.produce["params"]["Vo"] == 1500


def test_unknown_attr_declines_lessons_this_week():
    """续跑后第一拍没有最近的决策：只点キャンセル，这一周不再选课程。"""
    rt, _ = runtime([frame()])
    rt.session = NS(last_decision=None, state=NS(produce={"mode": "produce-001", "step": 9, "params": {"Vo": 881}}))
    msg = interrupts.lesson_param_cap(frame(TEXTS, dialog=DLG), rt)
    assert "不知道是哪门课" in msg and rt.raw_device.taps == [(236, 1160)]
    assert rt.session.state.produce["declined_options"] == {"options": ["training"], "step": 9}
    assert rt.session.state.produce["params"] == {"Vo": 881}


def test_cancel_fallback_position_and_no_double_tap():
    rt, _clock = runtime([frame()])
    rt.session = _session()
    texts = [t for t in TEXTS if t.text != "キャンセル"]
    interrupts.lesson_param_cap(frame(texts, dialog=DLG), rt)
    assert rt.raw_device.taps == [interrupts.LESSON_CONFIRM_CANCEL]
    assert "刚点过" in interrupts.lesson_param_cap(frame(texts, dialog=DLG), rt)  # 框淡出期间不再点
    assert len(rt.raw_device.taps) == 1


def test_other_dialogs_untouched():
    rt, _ = runtime([frame()])
    rt.session = _session()
    plain = {"kind": "other", "title": "レッスン開始確認", "danger": False, "y": 760}
    assert interrupts.lesson_param_cap(frame([T("体力が低下しています", 360, 840)], dialog=plain), rt) is None
    assert interrupts.lesson_param_cap(frame([T("レッスンパラメータ上限", 300, 760)]), rt) is None  # 没有弹窗
    assert rt.raw_device.taps == []


def test_capped_attr_skipped_by_lesson_rule():
    """记成上限后，初的选课规则（hajime_nia._uncapped）不再选这门属性的课。"""
    from hiro.brain import hajime_nia

    p = NS(st=NS(mode="produce-001", params={"Vo": 1000, "Da": 368, "Vi": 366}), notes=[],
           opts=[{"option": "training", "attr": "Vo", "sp": True}, {"option": "training", "attr": "Vi"}])  # fmt: skip
    assert hajime_nia._uncapped(p, [0, 1]) == [1]


def test_real_frame_goes_through_interrupt_layer():
    """实机帧（Windows 12-01 秦谷美鈴【ツキノカメ】job 20261201-130058-9332，180 秒停机那一帧）：整条中断层走到这里，点「キャンセル」。"""
    from hiro.runtime.frame import Frame

    import cv2

    path = (
        Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures"))
        / "pages"
        / "lesson-param-cap-win-20261201.jpg"
    )
    if not path.exists():
        pytest.skip("需要实机截图 pages/lesson-param-cap-win-20261201.jpg")
    rt, _ = runtime([frame()])
    rt.session = _session()
    assert "レッスンパラメータ上限" in interrupts.check(Frame(cv2.imread(str(path)), 0.0), rt)
    x, y = rt.raw_device.taps[0]
    assert abs(x - 236) <= 80 and abs(y - 1160) <= 30
    assert rt.session.state.produce["params"]["Vo"] == 1000


def _state(params, cap=1000):
    from hiro.contracts import GameState

    return GameState(produce={"mode": "produce-001", "params": params, "param_cap": cap})


def _obs(params, cap=1000):
    from hiro.contracts.observation import Observation, PageObs

    return Observation(seq=2, t=0.0, page=PageObs(name="ACTION_SELECT"), fields={"params": params, "param_cap": cap})


def test_full_value_read_without_trailing_zeros_counts_as_cap():
    """N136 的另一半：满值 1000 读成 10（上一拍已 881）当成读到了上限，进状态，不再当读错丢掉。"""
    from hiro.loop import events

    st = _state({"Vo": 881, "Da": 368, "Vi": 366})
    for misread in (10, 100, 1):
        state, checks = events.reduce_checked(st, _obs({"Vo": misread, "Da": 368, "Vi": 366}), [])
        assert state.produce["params"]["Vo"] == 1000, misread
        assert not [c for c in checks if c.field == "produce.params.Vo" and c.verdict == "read_error"]


def test_small_reads_far_from_cap_still_discarded():
    """上一拍离上限远（526）时读到 8 / 10：照旧当读错丢掉（12-01 同一局 Vo 526 读成 8）；不是上限前几位的（38）也丢。"""
    from hiro.loop import events

    state, checks = events.reduce_checked(_state({"Vo": 526}), _obs({"Vo": 10}), [])
    assert state.produce["params"]["Vo"] == 526 and any(c.verdict == "read_error" for c in checks)
    state, _ = events.reduce_checked(_state({"Vo": 881}), _obs({"Vo": 38}), [])
    assert state.produce["params"]["Vo"] == 881
    state, _ = events.reduce_checked(_state({"Vo": 1400}, cap=1500), _obs({"Vo": 15}, cap=1500), [])
    assert state.produce["params"]["Vo"] == 1500
