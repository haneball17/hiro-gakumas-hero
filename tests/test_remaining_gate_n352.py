"""N352（12-15 Windows DMM N.I.A PRO，job 1d2f 最終試験）：一拍把剩余回合 10 读成 1，决策当成最后一回合（12/12）打了收尾牌，
memory.observe_turn 换回合、ScreenTracker 把整手牌移进弃牌；下一拍读回 10，复盘按「剩余回合上跳」多切出一场 final_score 10 的假考试。

现在单拍读数要先过一致性检查：同一场考试里剩余回合只会不变、少 1，或加回合多 1。对不上的这一拍按未识别处理、沿用上一次的值，
下一拍再读到同一个数才采信（连续两拍确认）。开考第一拍 / 手动接管后的校准（resync）直接采信。"""

import json

from hiro.bench_bridge.screen import ScreenTracker, from_screen
from hiro.brain.state import CAMPUS_HIRO, ExamMemory, plausible_remaining
from hiro.contracts import GameState, Observation, PageObs
from hiro.defaults.exam_state import screen_state
from hiro.loop.reduce import reduce


# ---------------------------------------------------------------- 纯函数
def test_accepts_same_minus_one_plus_one():
    assert plausible_remaining(10, 10, None) == (10, None, None)
    assert plausible_remaining(10, 9, None) == (9, None, None)
    assert plausible_remaining(10, 11, None) == (11, None, None)  # 加回合（ターン追加）
    assert plausible_remaining(10, 9, 1)[:2] == (9, None)  # 读对了：上一拍挂起的读数作废


def test_first_reading_and_resync_accept_anything():
    assert plausible_remaining(None, 12, None) == (12, None, None)
    # 手动接管后：按画面校准，漏掉的回合由 observe_turn 计
    got, pending, _ = plausible_remaining(10, 4, None, resync=True)
    assert (got, pending) == (4, None)


def test_big_jump_held_then_confirmed():
    got, pending, why = plausible_remaining(10, 1, None)
    assert got is None and pending == 1 and why and "1" in why and "10" in why
    got, pending, why = plausible_remaining(10, 1, pending)  # 下一拍还是 1：采信
    assert got == 1 and pending is None and why
    got, pending, _ = plausible_remaining(10, 7, 1)  # 换了个数：重新挂起
    assert got is None and pending == 7


def test_chain_confirms_when_next_reading_fits_pending():
    # 读数稀疏、真的连跳了几回合（rc013 trace 8 → 5 → 4）：5 挂起，下一拍 4 和 5 对得上就采信，不用等两拍一模一样
    got, pending, _ = plausible_remaining(8, 5, None)
    assert got is None and pending == 5
    got, pending, why = plausible_remaining(8, 4, pending)
    assert got == 4 and pending is None and why


def test_unread_beats_allow_bigger_drop():
    # 中间有拍没读到（12-04～12-08 trace：11、空 ×3、9）：每拍可能过了一回合，不挂起；紧挨着的大跌（1d2f 的 10 → 1）照样挂起
    assert plausible_remaining(11, 9, None, unread=1) == (9, None, None)
    assert plausible_remaining(11, 8, None, unread=1)[0] is None
    assert plausible_remaining(10, 1, None, unread=3)[0] is None


def test_upward_jump_is_a_new_exam():
    # 再挑戦 / 下一场不一定经过非考试页面（结算页算考试页），exam_session 不清空：1 → 12 直接采信
    got, pending, why = plausible_remaining(1, 12, None)
    assert got == 12 and pending is None and why and "新的一场" in why


def test_none_reading_keeps_pending():
    assert plausible_remaining(10, None, 7) == (None, 7, None)
    assert plausible_remaining(10, None, None) == (None, None, None)


# ---------------------------------------------------------------- reduce
def _obs(seq, rem, **fields):
    return Observation(seq, float(seq), PageObs("HIF_EXAM", "produce"), fields={"remaining_turns": rem, **fields})


def _run(rems):
    s, out = GameState(), []
    for i, r in enumerate(rems, start=1):
        s = reduce(s, _obs(i, r, hp=20))
        out.append(s)
    return out


def test_reduce_holds_single_beat_outlier():
    states = _run([10, 10, 1, 10, 9])
    assert [st.exam["remaining_turns"] for st in states] == [10, 10, 10, 10, 9]
    assert [st.exam_session.turn for st in states] == [1, 1, 1, 1, 2]
    assert [st.exam_session.last_remaining for st in states] == [10, 10, 10, 10, 9]
    held = states[2]
    assert held.exam_session.pending_remaining == 1
    assert held.sources["exam.remaining_turns"].seq == 2  # 这一拍没写剩余回合：screen_fields 不会把旧值当本拍读数
    assert held.sources["exam.hp"].seq == 3  # 别的字段照常写
    assert any("seq 3" in c and "1" in c and "剩余回合" in c for c in held.conflicts)
    assert states[3].exam_session.pending_remaining is None


def test_reduce_held_beat_still_merges_attr_permil():
    s = reduce(GameState(), _obs(1, 10))
    s = reduce(s, _obs(2, 1, attr="Vo", multiplier_permil=30000))
    assert (s.exam or {}).get("remaining_turns") == 10 and (s.exam or {})["attr_permil"]["Vo"] == 30000
    assert (s.exam or {})["multiplier_permil"] == 30000


def test_reduce_confirms_real_jump_on_second_beat():
    states = _run([10, 7, 7])
    assert [st.exam["remaining_turns"] for st in states] == [10, 10, 7]
    assert [st.exam_session.turn for st in states] == [1, 1, 2]
    assert states[2].exam_session.pending_remaining is None


def test_reduce_unread_beats_counted():
    states = _run([11, None, 9, 1])
    assert [st.exam["remaining_turns"] for st in states] == [11, 11, 9, 9]
    assert [st.exam_session.unread_remaining for st in states] == [0, 1, 0, 0]
    assert states[-1].exam_session.pending_remaining == 1


def test_reduce_retry_without_reset_is_accepted_at_once():
    states = _run([2, 1, 12, 12, 11])
    assert [st.exam["remaining_turns"] for st in states] == [2, 1, 12, 12, 11]
    assert [st.exam_session.turn for st in states] == [1, 2, 2, 2, 3]  # 上跳不算换回合（和原来一样）


def test_reduce_extra_turn_accepted_and_not_a_new_turn():
    states = _run([10, 9, 10, 9])
    assert [st.exam["remaining_turns"] for st in states] == [10, 9, 10, 9]
    assert [st.exam_session.turn for st in states] == [1, 2, 2, 3]


def test_reduce_exam_entry_resets_pending():
    s = reduce(GameState(), _obs(1, 10))
    s = reduce(s, _obs(2, 1))
    assert s.exam_session.pending_remaining == 1
    s = reduce(s, Observation(3, 3.0, PageObs("commu", "produce")))  # 离开考试（和 test_reduce 的换场路径一样）
    assert s.page.name == "commu"
    s = reduce(s, _obs(4, 12))  # 下一场考试：第一拍直接采信
    assert (s.exam or {}).get("remaining_turns") == 12 and s.exam_session.pending_remaining is None


def test_game_state_round_trip_with_pending():
    s = _run([10, 1])[-1]
    back = GameState.from_dict(json.loads(json.dumps(s.to_dict())))
    assert back.exam_session.pending_remaining == 1
    es = GameState().to_dict()["exam_session"]
    assert "pending_remaining" not in es and "unread_remaining" not in es  # 默认值不写：旧记录格式不变


# ---------------------------------------------------------------- screen_state
class _Frame:
    def __init__(self, remaining):
        self.raw, self.img, self.cards, self.drinks = {}, None, [], []
        self.remaining, self.hp, self.genki, self.hand = remaining, 18, 5, None


def _mem():
    m = ExamMemory(exam="final")
    m.observe_turn(10)
    m.turn = 3
    return m


def test_screen_state_prefers_plausible_frame_reading():
    m, notes = _mem(), []
    st = screen_state(m, CAMPUS_HIRO, {"remaining_turns": 1, "hand": []}, _Frame(10), conflicts=notes)
    assert st.remaining_turns == 10 and m.turn == 3 and m.last_remaining == 10 and m.pending_remaining is None
    assert any("1" in n and "10" in n for n in notes)


def test_screen_state_holds_then_confirms():
    m, notes = _mem(), []
    st = screen_state(m, CAMPUS_HIRO, {"remaining_turns": 1, "hand": []}, _Frame(1), conflicts=notes)
    assert st.remaining_turns == 10 and m.turn == 3 and m.last_remaining == 10 and m.pending_remaining == 1
    assert notes
    st = screen_state(m, CAMPUS_HIRO, {"remaining_turns": 1, "hand": []}, _Frame(1), conflicts=notes)
    assert st.remaining_turns == 1 and m.turn == 4 and m.last_remaining == 1 and m.pending_remaining is None


def test_screen_state_unread_beat_allows_two_turn_drop():
    m = _mem()
    assert screen_state(m, CAMPUS_HIRO, {"hand": []}, _Frame(None)).remaining_turns is None and m.unread_remaining == 1
    st = screen_state(m, CAMPUS_HIRO, {"remaining_turns": 8, "hand": []}, _Frame(8))
    assert st.remaining_turns == 8 and m.turn == 4 and m.unread_remaining == 0


def test_screen_state_resync_accepts_big_drop():
    m = _mem()
    m.resync_turn = True
    st = screen_state(m, CAMPUS_HIRO, {"remaining_turns": 6, "hand": []}, _Frame(6))
    assert st.remaining_turns == 6 and m.turn == 7  # 接管期间过了 4 回合


def test_memory_round_trip_pending():
    m = _mem()
    m.pending_remaining = 1
    assert ExamMemory.from_dict(m.to_dict()).pending_remaining == 1
    assert "pending_remaining" not in _mem().to_dict()  # 默认值不写
    assert ExamMemory.from_dict({"exam": "r1"}).pending_remaining is None  # 旧记忆文件照常读


# ---------------------------------------------------------------- 1d2f 整条链：识别 → reduce → screen_state → UIObs
class _Session:
    """screen_fields 要的最小会话：observe 走 reduce，state 是主循环状态。"""

    def __init__(self):
        self.state, self.seq = GameState(), 0

    def observe(self, scene, area, img, fields):
        from hiro.vision.observe import observation

        self.seq += 1
        obs = observation(self.seq, float(self.seq), scene, fields, area=area)
        self.state = reduce(self.state, obs)
        return obs


def test_1d2f_sequence_keeps_turn_3_of_12():
    from hiro.defaults.exam_state import screen_fields

    sess, m = _Session(), ExamMemory(exam="final")
    tracker = ScreenTracker([], trend=("Vo", "Da", "Vi"))
    turns, rems = [], []
    for rem in (10, 10, 1, 10):  # 02531 / 02532 / 02533（识别读成 1，Frame.remaining 是 10）/ 02534
        fields = screen_fields({"remaining_turns": rem, "hand": []}, sess)
        st = screen_state(m, CAMPUS_HIRO, fields, _Frame(10), conflicts=sess.state.conflicts)
        tracker.observe(st, m)
        obs, _ = from_screen(st, m, st.legal_actions(), tracker, {"turns": 12})
        turns.append(obs["exam"]["turn"])
        rems.append((sess.state.exam or {}).get("remaining_turns"))
    assert turns == [3, 3, 3, 3] and rems == [10, 10, 10, 10] and m.turn == 1


# ---------------------------------------------------------------- 复盘 / 报告：不再多切一场
def test_report_single_exam_after_gated_outlier(tmp_path):
    from hiro.cli import report

    s, steps = GameState(), []
    for seq, rem in enumerate([12, 11, 10, 1, 10, 9, 8], start=1):
        o = _obs(seq, rem, score=100 * seq)
        s = reduce(s, o)
        s.exam_session.label = "nia-final"
        steps.append({"seq": seq, "state": s.to_dict(), "observation": o.to_dict(),
                      "decision": {"action": {"kind": "play_card"}, "source": "algo"}})  # fmt: skip
    seg = tmp_path / "20261215-181500-1d2f"
    seg.mkdir()
    (seg / "steps.jsonl").write_text("\n".join(json.dumps(x) for x in steps) + "\n", encoding="utf-8")
    assert report.exam_scores(seg.name, tmp_path) == [{"label": "nia-final", "score": 700}]


# ---------------------------------------------------------------- 第二轮（协调 12-15）：上跳也要有依据，读数不超过回合上限
# 上跳（比上一次采信的多 2 以上）只在两种情况下直接当新的一场：(a) 上一次采信的 ≤ 2（考试快结束了）；(b) 上一次采信之后见过结算 /
# 名次 / 再挑戦确认 / 过场 / 加载页（hiro.loop.reduce.LEFT_EXAM_PAGES）。别的上跳和大跌一样先挂起，下一拍对得上（相同或差 1）才采信。
# 超过任何模式回合数上限（hiro.brain.state.REMAINING_MAX）的读数按没读到处理，也不挂起。
def test_upward_jump_mid_exam_held_then_confirmed():
    got, pending, why = plausible_remaining(3, 13, None)
    assert got is None and pending == 13 and why and "3" in why and "13" in why
    assert plausible_remaining(3, 13, 13)[:2] == (13, None)
    assert plausible_remaining(3, 12, 13)[:2] == (12, None)
    assert plausible_remaining(3, 3, 13)[:2] == (3, None)  # 读回原来的数：挂起的作废


def test_upward_jump_near_end_accepted_at_once():
    for last in (0, 1, 2):
        got, pending, why = plausible_remaining(last, 12, None)
        assert got == 12 and pending is None and why and "新的一场" in why
    assert plausible_remaining(3, 12, None)[0] is None


def test_upward_jump_after_left_exam_accepted_at_once():
    got, pending, why = plausible_remaining(5, 15, None, left_exam=True)
    assert got == 15 and pending is None and why and "新的一场" in why
    assert plausible_remaining(5, 15, None)[0] is None


def test_reading_above_cap_never_accepted():
    from hiro.brain.state import REMAINING_MAX

    assert REMAINING_MAX == 28  # 主数据最长 25 回合（偶像之路）+ 开考前最多 3 个追加回合
    big = REMAINING_MAX + 1
    for kw in ({}, {"resync": True}, {"left_exam": True}):
        got, pending, why = plausible_remaining(None, big, None, **kw)
        assert got is None and pending is None and why and str(REMAINING_MAX) in why
    assert plausible_remaining(10, big, 9)[:2] == (None, 9)  # 不挂起，原来挂起的照旧
    assert plausible_remaining(1, 70, None)[:2] == (None, None)  # 上跳条件满足也不行
    assert plausible_remaining(None, REMAINING_MAX, None)[0] == REMAINING_MAX


def _page(seq, name):
    return Observation(seq, float(seq), PageObs(name, "produce"))


def test_reduce_upward_jump_mid_exam_held_then_confirmed():
    states = _run([5, 4, 3, 13, 12])
    assert [st.exam["remaining_turns"] for st in states] == [5, 4, 3, 3, 12]
    assert states[3].exam_session.pending_remaining == 13 and states[3].sources["exam.remaining_turns"].seq == 3
    assert [st.exam_session.turn for st in states] == [1, 2, 3, 3, 3]  # 上跳不算换回合
    assert any("seq 4" in c and "13" in c for c in states[3].conflicts)
    states = _run([5, 4, 3, 13, 13])
    assert [st.exam["remaining_turns"] for st in states][-2:] == [3, 13]


def test_reduce_upward_jump_near_end_accepted_at_once():
    states = _run([2, 1, 12])
    assert [st.exam["remaining_turns"] for st in states] == [2, 1, 12]


def test_reduce_upward_jump_after_transition_accepted_at_once():
    s = reduce(GameState(), _obs(1, 5))
    s = reduce(s, _page(2, "TRANSITION"))  # 瞬态页面：reduce 不改页面和字段，只记「离开过考试」
    assert s.page.name == "HIF_EXAM" and s.exam_session.left_exam is True
    s = reduce(s, _obs(3, 15))
    assert (s.exam or {}).get("remaining_turns") == 15 and s.exam_session.pending_remaining is None
    assert s.exam_session.left_exam is False  # 采信后清掉
    s = reduce(s, _obs(4, 14))
    s = reduce(s, _obs(5, 24))  # 之后再上跳：没有新的依据，挂起
    assert (s.exam or {}).get("remaining_turns") == 14 and s.exam_session.pending_remaining == 24


def test_reduce_upward_jump_after_result_page_accepted_on_first_exam_beat():
    s = reduce(GameState(), _obs(1, 5))
    s = reduce(s, _page(2, "HIF_EXAM_RESULT"))
    assert s.page.name == "HIF_EXAM_RESULT" and s.exam_session.left_exam is True
    # HIF_EXAM_RESULT → HIF_EXAM 要防抖 3 帧（test_reduce.test_exam_entry_resets_and_counts_turns），结算页算考试页、exam_session 不清空
    for seq in (3, 4, 5):
        s = reduce(s, _obs(seq, 15))
    assert s.page.name == "HIF_EXAM" and s.exam_session.last_remaining == 15
    assert (s.exam or {}).get("remaining_turns") == 15


def test_reduce_single_debounced_ranking_frame_counts_as_left_exam():
    s = reduce(GameState(), _obs(1, 5))
    s = reduce(s, _page(2, "TOWER_RANKING"))  # 不在转移图里：只这一帧，页面没换过去
    assert s.page.name == "HIF_EXAM" and s.exam_session.left_exam is True
    s = reduce(s, _obs(3, 15))
    assert (s.exam or {}).get("remaining_turns") == 15


def test_reduce_other_pages_do_not_count_as_left_exam():
    s = reduce(GameState(), _obs(1, 5))
    s = reduce(s, _page(2, "unknown"))  # 没认出：不算离开考试
    s = reduce(s, _obs(3, 15))
    assert s.exam_session.left_exam is False and (s.exam or {}).get("remaining_turns") == 5


def test_reduce_reading_above_cap_is_unread():
    states = _run([10, 70, 8])
    assert [st.exam["remaining_turns"] for st in states] == [10, 10, 8]  # 70 那拍按没读到算：下一拍少 2 也放行
    assert states[1].exam_session.pending_remaining is None and states[1].exam_session.unread_remaining == 1
    assert [st.exam_session.turn for st in states] == [1, 1, 2]
    first = _run([70])[0]
    assert (first.exam or {}).get("remaining_turns") is None and first.exam_session.last_remaining is None


def test_reduce_left_exam_round_trip_and_reset():
    s = reduce(GameState(), _obs(1, 5))
    s = reduce(s, _page(2, "LOADING"))
    back = GameState.from_dict(json.loads(json.dumps(s.to_dict())))
    assert back.exam_session.left_exam is True
    assert "left_exam" not in GameState().to_dict()["exam_session"]  # 默认值不写
    s = reduce(s, _page(3, "commu"))
    s = reduce(s, _obs(4, 12))  # 从非考试页面进考试：exam_session 清空
    assert s.exam_session.left_exam is False and (s.exam or {}).get("remaining_turns") == 12


def _mem_at(remaining):
    m = ExamMemory(exam="final")
    m.observe_turn(remaining)
    return m


def test_screen_state_upward_jump_mid_exam_held_then_confirmed():
    m = _mem_at(3)
    st = screen_state(m, CAMPUS_HIRO, {"remaining_turns": 13, "hand": []}, _Frame(13))
    assert st.remaining_turns == 3 and m.pending_remaining == 13 and m.last_remaining == 3
    st = screen_state(m, CAMPUS_HIRO, {"remaining_turns": 12, "hand": []}, _Frame(12))
    assert st.remaining_turns == 12 and m.pending_remaining is None


def test_screen_state_upward_jump_near_end_accepted():
    m = _mem_at(1)
    assert screen_state(m, CAMPUS_HIRO, {"remaining_turns": 12, "hand": []}, _Frame(12)).remaining_turns == 12


def test_screen_state_reading_above_cap_is_unread():
    m = _mem_at(10)
    st = screen_state(m, CAMPUS_HIRO, {"remaining_turns": 70, "hand": []}, _Frame(10))
    assert st.remaining_turns == 10 and m.pending_remaining is None  # 执行器读数对得上：取它
    st = screen_state(m, CAMPUS_HIRO, {"remaining_turns": 70, "hand": []}, _Frame(None))
    assert st.remaining_turns is None and m.unread_remaining == 1 and m.pending_remaining is None
