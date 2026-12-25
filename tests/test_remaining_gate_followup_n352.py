"""N352 跟进（#633 合入后 CodeRabbit 的两条 Minor）：

1. ExamMemory.to_dict 用假值判断省略默认字段，挂起的读数 0（10 → 0 的错读）会被当成默认值删掉，崩溃 / 续跑读回记忆后
   pending_remaining 变成 None，待确认状态丢失。只在 pending_remaining is None、unread_remaining == 0 时省略。
2. 数据来源插件的补充观测和画面那份是同一张截图（同 seq、同页面）。它没带 remaining_turns 时不是「这一拍没读到」，
   不能把 exam_session.unread_remaining 加 1，否则下一拍误读少 2 会被当成「中间漏读了一拍」放行。"""

import json

from hiro.brain.state import ExamMemory
from hiro.contracts import GameState, Observation, PageObs
from hiro.loop.reduce import reduce


# ---------------------------------------------------------------- 1. 记忆落盘保留挂起的 0
def _mem():
    m = ExamMemory(exam="final")
    m.observe_turn(10)
    return m


def test_memory_round_trip_keeps_pending_zero():
    m = _mem()
    m.pending_remaining = 0
    back = ExamMemory.from_dict(json.loads(json.dumps(m.to_dict())))
    assert back.pending_remaining == 0


def test_memory_round_trip_keeps_unread_count_and_omits_defaults():
    m = _mem()
    m.unread_remaining = 2
    assert ExamMemory.from_dict(m.to_dict()).unread_remaining == 2
    d = _mem().to_dict()
    assert "pending_remaining" not in d and "unread_remaining" not in d  # 默认值照旧不写：旧记忆文件格式不变


# ---------------------------------------------------------------- 2. 插件补充观测不算漏读
def _screen(seq, rem):
    return Observation(seq, float(seq), PageObs("HIF_EXAM", "produce"), fields={"remaining_turns": rem, "hp": 20})


def _plugin(seq, fields=None, hidden=None):
    return Observation(
        seq,
        float(seq),
        PageObs("HIF_EXAM", "produce"),
        fields=dict(fields or {}),
        source="plugin",
        by="deck@1",
        trust="screen",
        hidden=dict(hidden or {}),
    )


def _rem(s):
    return (s.exam or {}).get("remaining_turns")


def test_reduce_hidden_only_plugin_observation_is_not_unread():
    s = reduce(GameState(), _screen(1, 10))
    s = reduce(s, _plugin(1, hidden={"deck_order": ["a", "b"]}))  # 同一张截图的插件补充：只给隐藏信息
    assert s.exam_session.unread_remaining == 0
    s = reduce(s, _screen(2, 8))  # 紧挨着读成少 2：照旧挂起，不当成中间漏读了一拍
    assert _rem(s) == 10 and s.exam_session.pending_remaining == 8
    assert s.exam_session.turn == 1


def test_reduce_plugin_fields_without_remaining_are_not_unread():
    s = reduce(GameState(), _screen(1, 10))
    s = reduce(s, _plugin(1, fields={"hp": 20}))  # 插件给了别的考试字段、没给剩余回合
    assert s.exam_session.unread_remaining == 0
    s = reduce(s, _screen(2, 8))
    assert _rem(s) == 10 and s.exam_session.pending_remaining == 8


def test_reduce_plugin_does_not_double_count_a_real_unread_beat():
    s = reduce(GameState(), _screen(1, 11))
    s = reduce(s, _screen(2, None))  # 画面真没读到：算一拍
    s = reduce(s, _plugin(2, hidden={"deck_order": ["a"]}))  # 同一拍的插件补充不再加
    assert s.exam_session.unread_remaining == 1
    s = reduce(s, _screen(3, 9))  # 漏读一拍后少 2：照旧放行（N352 原有行为）
    assert _rem(s) == 9 and s.exam_session.unread_remaining == 0
    s2 = reduce(GameState(), _screen(1, 11))
    s2 = reduce(s2, _screen(2, None))
    s2 = reduce(s2, _plugin(2, hidden={"deck_order": ["a"]}))
    s2 = reduce(s2, _screen(3, 8))  # 只漏了一拍：少 3 照样挂起
    assert _rem(s2) == 11 and s2.exam_session.pending_remaining == 8


def test_reduce_plugin_remaining_reading_still_gated():
    s = reduce(GameState(), _screen(1, 10))
    s = reduce(s, _screen(2, None))
    s = reduce(s, _plugin(2, fields={"remaining_turns": 1}))  # 插件在画面没读到时补了个对不上的数：照样挂起
    assert _rem(s) == 10 and s.exam_session.pending_remaining == 1
    s = reduce(s, _plugin(2, fields={"remaining_turns": 9}))  # 对得上的插件读数采信，清零漏读计数
    assert _rem(s) == 9 and s.exam_session.unread_remaining == 0
