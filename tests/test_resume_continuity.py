"""N324（d23553b 审 #581 时提）：续打接上一段 trace 之后核对局面是不是同一局。

续打接链放宽到 14 天后，「上一段在别处手动打完、同一偶像又开了新局再点续打」会把旧局的牌组账本 / 拿过的卡 / 考完场数 / 本战上下文
接到新局上，错账本比空账本更隐蔽。读回照旧先生效（续跑进相談 / 课程中途要用，D43），第一次从画面读到 produce.step 时和上一段
最后记下的比：不早于就接着用；比它早就整体撤掉、记日志，之后懒读的（课程读数 / exam_next 等）也只看当前这一段。"""

import json
from types import SimpleNamespace as NS

from hiro.contracts import Observation, TraceWriter

import pytest

pytestmark = pytest.mark.synthetic  # 只用临时目录里手写的 trace 步骤，不读截图

PREV = {"step": 30, "mode": "produce-006", "produce_point": 300, "stamina": 10, "max_stamina": 32,
        "deck": [{"card_id": "old-card", "upgrade": 0}], "items": ["old-item"]}  # fmt: skip
LESSON = {"kind": "normal", "turns_total": 8, "clear_target": 280}
PICK = {"seq": 38, "observation": {"page": {"name": "SELECT_CARD"}},  # 上一段三选一拿到 old-card、在第 2 场选拔里（真实读回路径用）
        "state": {"page_fields": {"candidates": [{"card_id": "old-card"}]}, "exam_session": {"label": "qualify-2"}},
        "decision": {"action": {"kind": "ActivateEffect", "args": {"pick_indexes": [0]}}}, "execution": {"ok": True}}  # fmt: skip
ROWS = [PICK, {"seq": 39, "state": {"produce": PREV, "page_fields": {"exam_next": "mid2"}}},
        {"seq": 40, "state": {"produce": PREV, "exam_session": {"label": "hajime-lesson-da", "lesson": LESSON}}}]  # fmt: skip


@pytest.fixture
def core(tmp_path):
    """初 LEGEND 的 Core（续跑打底在 HifCore 里，初 / N.I.A 共用），上一段 trace 停在第 30 周的 Da 课里；按 __init__ 的顺序读回。"""
    pytest.importorskip("kaa")
    from collections import Counter

    from hiro.loop.session import Session
    from hiro.runtime import hajime
    from hiro.state.finals_context import CONTEXT

    prev = tmp_path / "base"
    prev.mkdir()
    (prev / "steps.jsonl").write_text("".join(json.dumps(r) + "\n" for r in ROWS), encoding="utf-8")
    (prev / "finals_context.json").write_text(json.dumps({"max_hp": 32}), encoding="utf-8")
    tw = TraceWriter(root=tmp_path, name="base-r1")
    Core = hajime.hajime_core("produce-006")
    h = Core.__new__(Core)
    h.s = Session(
        tw, shoot=lambda: None, classify=lambda: ("ACTION_SELECT", "produce"), extract=lambda sc, img: ({}, 0.0)
    )
    h.scenario, h.exam_count = "qualify", 0
    h.profile = NS(idol_id=None)  # 固有道具另测（test_drop_reseeds_idol_item）
    h.deciders = NS(picked_musts={"memory-card"}, farm_picked=Counter())
    CONTEXT.clear()
    # 同 HifCore.__init__：拿过的卡 → 刷回忆名单 → 本战上下文 → produce 打底 → 考完场数 → 挂核对
    h.deciders.picked_musts |= {"old-card"}  # 上一段记账拿到的（真实路径由 _picked_cards_from_trace 从事件记账）
    h.deciders.farm_picked = Counter({"old-card": 1})
    h._load_finals_context()
    h._seed_produce_from_trace()
    type(h).exams_done = h.exam_count = 2  # 选拔场数从上一段数出来的
    h._arm_resume_check({"old-card"}, 2)
    yield NS(h=h, prev=prev, cur=tw.dir)
    type(h).exams_done = 0
    CONTEXT.clear()


def _screen_step(h, step):
    """选行动页从画面读到 step（契约字段，来源 screen；初 / N.I.A 真实路径是页头 exam_next + weeks_left 换算）。"""
    h.s.observe(scene="ACTION_SELECT", img=None, fields={"step": step}, ready=True, save_frame=False)


def test_restored_state_before_check(core):
    """前提：读回先生效（续跑进课程 / 相談时就要用）。"""
    h = core.h
    assert h.s.state.produce["deck"] == PREV["deck"] and h.s.state.sources["produce.deck"].origin == "infer"
    assert h._lesson_from_trace("hajime-lesson-da") == LESSON and h._exam_next_from_trace() == "mid2"


def test_same_game_keeps_restored_state(core):
    from hiro.state.finals_context import CONTEXT

    h = core.h
    _screen_step(h, 31)  # 同一局：比上一段最后多走了一周
    assert h.s.state.produce["deck"] == PREV["deck"] and h.s.state.produce["produce_point"] == 300
    assert "old-card" in h.deciders.picked_musts and h.deciders.farm_picked["old-card"] == 1
    assert CONTEXT.get("max_hp") == 32 and type(h).exams_done == 2
    assert core.prev in h._prior_trace_dirs()
    assert h._lesson_from_trace("hajime-lesson-da", reenter=True) == LESSON and h._exam_next_from_trace() == "mid2"
    assert h.s.listeners == []  # 核对过一次就摘掉
    _screen_step(h, 30)  # 相等也算接得上（之后不再核对）
    assert h.s.state.produce["deck"] == PREV["deck"]


def test_new_game_drops_restored_state_once(core):
    from hiro.state.finals_context import CONTEXT

    h = core.h
    _screen_step(h, 3)  # 新开的一局：第 3 周，比上一段最后的第 30 周早
    assert h.s.state.produce["deck"] == PREV["deck"]  # 只读到一次：先不撤（防 OCR 读错误撤）
    _screen_step(h, 3)  # 再一次观测仍是第 3 周：撤
    p = h.s.state.produce
    assert "deck" not in p and "produce_point" not in p and "max_stamina" not in p and "stamina" not in p
    assert p["mode"] == "produce-006" and p["step"] == 3  # mode 不撤（set_mode 按本次参数写），step 是画面读数
    assert h.deciders.picked_musts == {"memory-card"}  # 回到读回之前：回忆带的卡留着，旧局拿的卡撤掉
    assert h.deciders.farm_picked == {} and CONTEXT == {}
    assert type(h).exams_done == 0 and h.exam_count == 0
    assert core.prev not in h._prior_trace_dirs()  # 之后懒读的也只看当前这一段
    assert h._lesson_from_trace("hajime-lesson-da", reenter=True) is None and h._exam_next_from_trace() is None
    msgs = [n for n in h.s.notes if "对不上" in n]
    assert len(msgs) == 1 and "第 30 周" in msgs[0] and "第 3 周" in msgs[0] and "已撤回" in msgs[0]
    _screen_step(h, 2)  # 只撤一次：之后不再核对、不再记
    assert len([n for n in h.s.notes if "对不上" in n]) == 1 and h.s.listeners == []


def _init_like_hifcore(h):
    """同 HifCore.__init__ 的读回顺序，用真实的 trace 读回函数（同一进程崩溃重启 _supervised_resume 重建 Core 时就是这样）。"""
    from collections import Counter

    h.deciders = NS(picked_musts={"memory-card"} | h._picked_cards_from_trace(), farm_picked=Counter())
    h.deciders.farm_picked = h._farm_picked_from_trace()
    h._load_finals_context()
    h._seed_produce_from_trace()
    seeded = 0
    if not type(h).exams_done:
        type(h).exams_done = seeded = h._exams_done_from_trace()
    h._arm_resume_check(h.deciders.picked_musts, seeded)
    h.exam_count = type(h).exams_done


def test_rebuilt_core_after_drop_does_not_reload_previous_segment(core):
    """撤回之后同一进程崩溃重启（重建 Core、沿用 Session）：新 Core 不再从旧段读回，画面 step 升到上一段之后也不会接回旧账本（d23553b 审 #583）。"""
    from hiro.state.finals_context import CONTEXT

    h = core.h
    _screen_step(h, 3)
    _screen_step(h, 3)  # 撤回
    h2 = type(h).__new__(type(h))
    h2.s, h2.scenario, h2.profile = h.s, "qualify", h.profile
    _init_like_hifcore(h2)
    assert core.prev not in h2._prior_trace_dirs() and h2.s.listeners == []
    assert "old-card" not in h2.deciders.picked_musts and not h2.deciders.farm_picked
    assert type(h2).exams_done == 0 and h2.exam_count == 0 and CONTEXT == {}
    assert "deck" not in h2.s.state.produce
    _screen_step(h2, 31)  # 新局打到第 31 周（超过上一段的第 30 周）：仍不接旧段
    assert "old-card" not in h2.deciders.picked_musts and core.prev not in h2._prior_trace_dirs()
    assert h2._lesson_from_trace("hajime-lesson-da", reenter=True) is None


def test_real_readers_pick_up_previous_segment(core):
    """对照：没撤回时重建 Core，真实读回函数从旧段读到 old-card 和 2 场选拔（上一个测试的断言不是空转）。"""
    h = core.h
    type(h).exams_done = 0
    h2 = type(h).__new__(type(h))
    h2.s, h2.scenario, h2.profile = h.s, "qualify", h.profile
    _init_like_hifcore(h2)
    assert "old-card" in h2.deciders.picked_musts and h2.deciders.farm_picked["old-card"] == 1
    assert type(h2).exams_done == 2 and core.prev in h2._prior_trace_dirs()


def test_drop_reseeds_idol_item(core, monkeypatch):
    """打底的 P 道具（旧局的）撤掉后补放偶像固有道具：初始化时账本非空没放（d23553b 审 #583）。"""
    import hiro.state.modes as modes

    h = core.h
    h.profile = NS(idol_id="i_card-kcna-3-000")
    monkeypatch.setattr(modes, "master", lambda: NS(one=lambda table, key: {"beforeProduceItemId": "idol-item"}))
    assert h.s.state.produce["items"] == ["old-item"]
    _screen_step(h, 3)
    _screen_step(h, 3)
    assert h.s.state.produce["items"] == ["idol-item"] and h.s.state.sources["produce.items"].origin == "infer"


def test_one_week_low_or_single_misread_keeps_restored_state(core):
    """误撤比漏撤代价大（d23553b 审 #583）：只低一周算 OCR 误差、接得上；单独一次读低、下一次接得上，也不撤。"""
    h = core.h
    _screen_step(h, 29)  # 上一段第 30 周、读到 29：余量内
    assert h.s.state.produce["deck"] == PREV["deck"] and h.s.listeners == []

    h2 = core.h
    h2.s.listeners[:] = []
    h2._arm_resume_check({"old-card"}, 2)
    _screen_step(h2, 5)  # 一次读低
    _screen_step(h2, 31)  # 下一次接得上：同一局
    assert h2.s.state.produce["deck"] == PREV["deck"] and "old-card" in h2.deciders.picked_musts
    assert h2.s.listeners == [] and not any("对不上" in n for n in h2.s.notes)


def test_same_observation_counts_once(core):
    """同一次观测（step 来源 seq 没变）回调多次只算一次读数。"""
    h = core.h
    _screen_step(h, 3)
    h._resume_watch(h.s.state)
    h._resume_watch(h.s.state)
    assert h.s.state.produce["deck"] == PREV["deck"] and h.s.listeners == [h._resume_watch]


def test_step_never_read_keeps_restored_state(core):
    """一直读不到 step（续跑进课程 / 相談，还没到选行动页）：读回照旧生效（D43、第 87 张续打进课程要用牌组账本）。"""
    h = core.h
    h.s.observe(scene="CONSULT", img=None, fields={"produce_point": 280}, ready=True, save_frame=False)
    assert h.s.state.produce["deck"] == PREV["deck"] and h.s.state.produce["produce_point"] == 280
    assert core.prev in h._prior_trace_dirs() and h.s.listeners == [h._resume_watch]


def test_seeded_step_does_not_count_as_screen_reading(core):
    """打底带过来的 step（来源 infer）不算画面读数：不拿它核对。"""
    h = core.h
    assert h.s.state.produce["step"] == 30 and h.s.state.sources["produce.step"].origin == "infer"
    h._resume_watch(h.s.state)
    assert h.s.listeners == [h._resume_watch]


def test_rebuilt_core_replaces_stale_listener(core):
    """同一进程崩溃重启重建 Core（沿用同一个 Session）：旧 Core 没触发的核对回调摘掉，只留新的。"""
    h = core.h
    h2 = type(h).__new__(type(h))
    h2.s = h.s
    h2._arm_resume_check(set(), 0)
    assert h.s.listeners == [h2._resume_watch]


def test_no_previous_segment_no_check(tmp_path):
    pytest.importorskip("kaa")
    from hiro.loop.session import Session
    from hiro.produce.hif import HifCore

    h = HifCore.__new__(HifCore)
    h.s = Session(TraceWriter(root=tmp_path, name="fresh"), shoot=lambda: None, classify=lambda: ("IDLE", "produce"),
                  extract=lambda sc, img: ({}, 0.0))  # fmt: skip
    h._arm_resume_check(set(), 0)
    assert h.s.listeners == [] and not h.s.resume_broken


def test_session_listener_errors_do_not_break_observe(tmp_path):
    from hiro.loop.session import Session

    s = Session(TraceWriter(root=tmp_path, name="x"), shoot=lambda: None, classify=lambda: ("IDLE", "produce"),
                extract=lambda sc, img: ({}, 0.0))  # fmt: skip
    s.listeners.append(lambda st: 1 / 0)
    obs = s.observe(scene="IDLE", img=None, fields=False, save_frame=False)
    assert isinstance(obs, Observation) and any("状态回调出错" in n for n in s.notes)
