"""12-04 千奈选拔① T2：考试里开着「所持スキルカード」一览（左上角和「技能卡移动」框同一个 ✦ 图标），
被当成技能卡移动框，_skill_card_move 没有上限地双击卡、点不存在的 ✔，13 分钟没有日志，直到用户接手。

- 第 1 层：一览不是技能卡移动框，就地点「閉じる」；
- 第 2 层：_skill_card_move 有时间上限；
- 第 4 层：考试循环里画面持续不像考试帧时问主判页，是别的已知页面就交回主循环（结果页按考试结束）；
- 交回时本场记忆不标成打完，H.I.F 重进同一场考试时沿用场次。
（第 3 层「执行层看门狗」在 tests/test_runtime_exec_watchdog.py。）"""

from pathlib import Path
from types import SimpleNamespace as NS

import pytest

pytest.importorskip("hiro.brain.battle")
pytest.importorskip("hiro.perception.lesson")

import hiro.exec.exam as ex  # noqa: E402
from hiro.contracts import Action  # noqa: E402
from hiro.contracts import Decision as DC  # noqa: E402
from hiro.loop import errors  # noqa: E402
from hiro.vision import deck  # noqa: E402
from hiro.vision.ocr import Box, Text  # noqa: E402

_REAL_HANDLE_DIALOGS = ex._handle_dialogs

HandBack = getattr(errors, "HandBack", RuntimeError)


class Done(Exception):
    pass


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


class FakeTpl:
    """模板替身：IconTitleSkillCardMove 一直在（一览的 ✦ 图标），卡上的字母 M 找得到一个。"""

    def __init__(self, name):
        self.name = name

    def exists(self, img):
        return self.name == "InProduce.IconTitleSkillCardMove"

    def find(self, img):
        return None

    def find_all(self, img):
        return [NS(center=(117, 650), rect=Box(100, 630, 134, 670))] if self.name == "InProduce.M" else []


def _cap_loop(clock, cap, counter):
    def loop(interval=0.3):
        while counter["n"] < cap:
            counter["n"] += 1
            clock.t += interval
            yield None

    return loop


# ---------------------------------------------------------------- 第 1 层
def test_deck_list_is_not_skill_card_move(monkeypatch):
    """一览的 ✦ 图标让技能卡移动模板命中（实机 8 帧 0.83）：不进 _skill_card_move，点「閉じる」。"""
    clicks, moved = [], []
    monkeypatch.setattr(ex, "tpl", FakeTpl)
    monkeypatch.setattr(deck, "is_deck_list", lambda img, **kw: True)
    monkeypatch.setattr(ex, "_skill_card_move", lambda: moved.append(1))
    monkeypatch.setattr(ex, "device", NS(screenshot=lambda: "img", click=lambda x, y: clicks.append((x, y))))
    monkeypatch.setattr(ex.ops, "wait_stable", lambda **kw: None)
    monkeypatch.setattr(ex, "_exam_dialogs", lambda img, **kw: False)
    monkeypatch.setattr(ex, "find_text", lambda img, word, rect=None: Text(word, Box(336, 1142, 423, 1175)))
    assert ex._handle_dialogs("img") is True
    assert moved == [] and clicks == [(379, 1158)]


def test_deck_list_title_without_close_button_not_closed(monkeypatch):
    """标题像一览、底部却没有「閉じる」（没见过真帧的选牌框万一同标题）：不盲点。#473 起移动框模板命中、又认不出是哪种移动页时
    停下交给人，不再走 KAA 的 _skill_card_move 盲选。"""
    clicks, moved = [], []
    monkeypatch.setattr(ex, "tpl", FakeTpl)
    monkeypatch.setattr(deck, "is_deck_list", lambda img, **kw: True)
    monkeypatch.setattr(ex, "_skill_card_move", lambda: moved.append(1))
    monkeypatch.setattr(ex, "_card_move_page", lambda img: False)
    monkeypatch.setattr(ex, "device", NS(screenshot=lambda: "img", click=lambda x, y: clicks.append((x, y))))
    monkeypatch.setattr(ex, "_exam_dialogs", lambda img, **kw: False)
    monkeypatch.setattr(ex, "find_text", lambda img, word, rect=None: None)
    with pytest.raises(errors.ResumeBlocked):
        ex._handle_dialogs("img")
    assert clicks == [] and moved == []


def test_real_move_dialog_still_handled(monkeypatch):
    """不是一览（技能卡移动 / 选牌进保留框）：读得到「移動」的由 _card_move_page 交决策（N280）；读不到的停下交给人，
    不再走 KAA 的 _skill_card_move 盲选最后一张（CodeRabbit #473）。"""
    moved = []
    monkeypatch.setattr(ex, "tpl", FakeTpl)
    monkeypatch.setattr(deck, "is_deck_list", lambda img, **kw: False)
    monkeypatch.setattr(ex, "_skill_card_move", lambda: moved.append(1))
    monkeypatch.setattr(ex, "_exam_dialogs", lambda img, **kw: False)
    monkeypatch.setattr(ex, "device", NS(screenshot=lambda: "img"))
    pages = []
    monkeypatch.setattr(ex, "_card_move_page", lambda img: pages.append(img) or len(pages) > 1)  # 重读那一下认出来
    assert ex._handle_dialogs("img") is True and moved == []
    monkeypatch.setattr(ex, "_card_move_page", lambda img: False)
    with pytest.raises(errors.ResumeBlocked):
        ex._handle_dialogs("img")
    assert moved == []


# ---------------------------------------------------------------- 第 2 层
def test_skill_card_move_gives_up(monkeypatch):
    """框一直不关（误判 / 点不到 ✔）：到时间上限就放手，不无限双击。"""
    clock, counter, cap = Clock(), {"n": 0}, 5000
    clicks = []
    monkeypatch.setattr(ex, "tpl", FakeTpl)
    monkeypatch.setattr(ex, "tap", lambda *a, **k: False)
    monkeypatch.setattr(ex, "Loop", _cap_loop(clock, cap, counter))
    monkeypatch.setattr(ex, "sleep", clock.sleep)
    monkeypatch.setattr(ex.time, "monotonic", clock)
    monkeypatch.setattr(
        ex,
        "device",
        NS(
            screenshot=lambda: "img",
            click=lambda x, y: clicks.append((x, y)),
            double_click=lambda x, y: clicks.append((x, y)),
        ),
    )
    ex._skill_card_move()
    assert counter["n"] < cap, "到上限也没放手"
    assert clock.t <= 60


# ---------------------------------------------------------------- 第 4 层
class Rec:
    def __init__(self):
        self.events = []

    def log(self, kind, **kw):
        self.events.append(kind)


class Memory:
    def __init__(self):
        self.turn, self.last_remaining, self.history, self.plan, self.blocked = 1, None, [], [], []

    def block(self, a):
        self.blocked.append(a)


class Brain:
    profile = NS(idol_id="i_test")

    def new_memory(self, exam):
        return Memory()

    def commit(self, state, memory, d):
        pass


class Source:
    def begin(self, ctx):
        pass

    def read(self, frame, memory):
        raise AssertionError("画面一直不是考试帧，不该读局面")

    def confidence(self):
        return "screen"

    def end(self, result):
        pass


class Advisor:
    def on_round_start(self, n, ctx):
        pass

    def decide(self, state, memory, previews, legal):
        return DC(Action.play_card(0), "测试", "rule")

    def on_round_end(self, result):
        pass


@pytest.fixture
def unusable(monkeypatch):
    """考试循环每一拍画面都不像考试帧（没有可用的 Frame），弹窗处理也不认识。"""
    clock, counter = Clock(), {"n": 0}
    monkeypatch.setattr(ex, "Loop", _cap_loop(clock, 400, counter))
    monkeypatch.setattr(ex, "device", NS(screenshot=lambda: "img", click=lambda *a: None))
    monkeypatch.setattr(ex, "_handle_dialogs", lambda img, slow=False: False)
    monkeypatch.setattr(ex, "_settle_fast", lambda img, **kw: None)
    monkeypatch.setattr(ex, "_stable_frame", lambda **kw: None)
    monkeypatch.setattr(ex.time, "monotonic", clock)
    monkeypatch.setattr(ex, "sleep", clock.sleep)
    saved = []
    monkeypatch.setattr(ex, "save_exam_memory", lambda d, m, finished: saved.append(finished))
    session = NS(state=NS(exam_session=NS(label=None), produce={}), trace=NS(dir="trace"), note=lambda *a: None,
                 recover=lambda *a: None, last=None)  # fmt: skip
    monkeypatch.setattr(ex, "load_exam_memory", lambda d, exam: None)
    monkeypatch.setattr(ex, "seed_max_hp", lambda *a: None)
    monkeypatch.setattr(ex, "pick_advisor", lambda exam, mode, given=None, idol=None: given)
    return NS(clock=clock, counter=counter, saved=saved, session=session)


def _run(session):
    return ex.run_exam(
        Brain(), "qualify-1", Rec(), lambda img: False, session=session, source=Source(), advisor=Advisor()
    )


def test_foreign_page_hands_back(unusable, monkeypatch):
    """画面一直是别的已知页面（例如没关掉的一览以外的框、跳到了选行动页）：交回主循环，不等满 180 秒；记忆不标成打完。"""
    monkeypatch.setattr(ex, "page_name", lambda img: "ACTION_SELECT", raising=False)
    with pytest.raises(HandBack, match="ACTION_SELECT"):
        _run(unusable.session)
    assert unusable.clock.t < 30
    assert unusable.saved == [False]


def test_result_page_ends_exam(unusable, monkeypatch):
    """画面是考试结果页（ended 没认出来）：按考试结束走，交给收尾处理。"""
    monkeypatch.setattr(ex, "page_name", lambda img: "HIF_EXAM_RESULT", raising=False)
    _run(unusable.session)
    assert unusable.clock.t < 30
    assert unusable.saved == [True]


@pytest.mark.parametrize("name", ["HIF_EXAM", "unknown", None, "PRACTICE", "commu", "DIALOG", "ACQUIRE", "SELECT_CARD"])
def test_exam_like_pages_keep_waiting(unusable, monkeypatch, name):
    """主判页也说是考试 / 认不出（动画、过场），或是考试帧上常见的误判名：不交回，照旧等（到 EXAM_STALL_S 由原来的看门狗管）。"""
    monkeypatch.setattr(ex, "page_name", lambda img: name, raising=False)
    try:
        _run(unusable.session)
    except HandBack as e:
        assert e.kind == "exam_stall"  # 原来的看门狗（EXAM_STALL_S）交回，不是 exam_left
    assert unusable.counter["n"] == 400 or unusable.clock.t >= ex.EXAM_STALL_S


def test_hif_reenters_same_exam_label_after_handback(monkeypatch):
    """考试中途交回主循环、关掉框后重进：沿用原来的场次，不再按入场计数 +1（选拔在 DMM 上常读不到突破线人数）。"""
    import hiro.produce.hif as hif

    st = hif.HifCore.__new__(hif.HifCore)
    st.s = NS(state=NS(exam_session=NS(label=None)), note=lambda *a: None)
    st.rec = NS(log=lambda *a, **k: None)
    st.brain, st.advisor = None, None
    labels = iter(["qualify-1", "qualify-2"])
    calls = []
    st._battle_label = lambda ctx: calls.append(1) or next(labels)
    monkeypatch.setattr(hif, "device", NS(screenshot=lambda: "img"))
    seen = []

    def run_exam(brain, label, rec, ended, **kw):
        seen.append(label)
        if len(seen) == 1:
            raise HandBack("考试里画面变成 ACTION_SELECT：交回主循环")
        raise Done  # 第二次进来只看场次

    monkeypatch.setattr(hif, "run_exam", run_exam)
    with pytest.raises(HandBack):
        st.on_exam_entered(None)
    with pytest.raises(Done):
        st.on_exam_entered(None)
    assert seen == ["qualify-1", "qualify-1"] and calls == [1]


def _hif_core(monkeypatch, labels):
    import hiro.produce.hif as hif

    monkeypatch.setattr(hif.HifCore, "exams_done", hif.HifCore.exams_done)
    monkeypatch.setattr(hif.HifCore, "lessons_done", hif.HifCore.lessons_done)
    monkeypatch.setattr(hif, "device", NS(screenshot=lambda: "img"))
    st = hif.HifCore.__new__(hif.HifCore)
    st.s = NS(state=NS(exam_session=NS(label=None)), note=lambda *a: None)
    st.rec = NS(log=lambda *a, **k: None)
    st.brain, st.advisor = None, None
    st.exam_count, st.lesson_count = 1, 0
    it = iter(labels)
    st._battle_label = lambda ctx: next(it)
    return hif, st


def test_hif_handback_keeps_panel_fixed_label(monkeypatch):
    """考试里按日程面板把场次改成了 qualify-2 后交回：计数照改，重进时沿用改后的场次。"""
    hif, st = _hif_core(monkeypatch, ["qualify-1"])

    def run_exam(brain, label, rec, ended, **kw):
        st.s.state.exam_session.label = "qualify-2"  # schedule_probe.exam_from_panel 改的
        raise HandBack("交回")

    monkeypatch.setattr(hif, "run_exam", run_exam)
    with pytest.raises(HandBack):
        st.on_exam_entered(None)
    assert st.exam_resume_label == "qualify-2" and st.exam_count == 2


def test_hif_handback_during_finish_keeps_label(monkeypatch):
    """考试打完、收尾（结果页 / 再挑戦）中途被打断：回到考试画面重进时同样沿用场次。"""
    hif, st = _hif_core(monkeypatch, ["final-1"])
    monkeypatch.setattr(hif, "run_exam", lambda *a, **k: None)

    def finish(label):
        raise HandBack("收尾卡住")

    st._finish_exam = finish
    with pytest.raises(HandBack):
        st.on_exam_entered(None)
    assert st.exam_resume_label == "final-1"


def test_hajime_practice_reenter_after_handback_not_counted(monkeypatch):
    """初练习课中途交回、回到课程画面重进：同一节，不重复计数。"""
    import hiro.devices.active as act
    from hiro.runtime import hajime
    from hiro.vision import hajime as hv

    labels = []

    def run_exam(brain, label, rec, ended, **kw):
        labels.append(label)
        raise HandBack("交回") if len(labels) == 1 else Done

    monkeypatch.setattr(ex, "run_exam", run_exam)  # hajime_core 建类时就 import 了 run_exam：先换
    Core = hajime.hajime_core("produce-001")
    monkeypatch.setattr(Core, "lessons_done", getattr(Core, "lessons_done", 0), raising=False)
    core = Core.__new__(Core)
    core._lesson_done, core.lesson_count = False, 0
    core.last_action_choice, core.last_action_options = NS(attr="Da", sp=True), []
    core.s = NS(state=NS(produce={"mode": "produce-001", "idol_card_id": "i_card-fktn-3-000"},
                         exam_session=NS(label=None, lesson=None)), note=lambda *a: None)  # fmt: skip
    core.rec = NS(log=lambda *a, **k: None)
    core.brain = core.advisor = None
    core._prior_trace_dirs = list
    monkeypatch.setattr(act, "device", NS(screenshot=lambda: None))
    monkeypatch.setattr(hv, "lesson_attr", lambda img: "Da")
    with pytest.raises(HandBack):
        core.on_practice_entered(None)
    assert core.exam_resume_label is not None and core.lesson_count == 1
    with pytest.raises(Done):
        core.on_practice_entered(None)
    assert core.lesson_count == 1 and core.exam_resume_label is None
    assert labels[0] == labels[1]


def test_tower_reenter_same_layer_after_handback_not_counted(monkeypatch, tmp_path):
    """偶像之路考试中途交回、重进同一层：场次（exam_no）不 +1；换了层照常 +1。"""
    import hiro.devices.active as act
    from hiro.runtime import tower_play as tp
    from hiro.runtime.tower import TowerRun

    monkeypatch.setenv("HIRO_TOWER_CACHE", str(tmp_path / "cache"))
    core = NS(s=NS(state=NS(exam_session=NS(label=None)), trace=NS(seq=0, dir=str(tmp_path))),
              rec=NS(log=lambda *a, **k: None), brain=None, advisor=None)  # fmt: skip
    p = tp.TowerPlay(core, TowerRun("t"), idol_name="月村手毬", layers=1, loadout_path=tmp_path / "lo.json")
    monkeypatch.setattr(p, "ensure_loadout", lambda: None)
    monkeypatch.setattr(p, "record_draws", lambda *a: None)
    monkeypatch.setattr(act, "device", NS(screenshot=lambda: None))
    plan = iter([HandBack("交回"), None, None])

    def run_exam(*a, **k):
        if (e := next(plan)) is not None:
            raise e

    monkeypatch.setattr(ex, "run_exam", run_exam)
    p.layer = 3
    with pytest.raises(HandBack):
        p.on_exam(None, None, None)
    p.on_exam(None, None, None)  # 重进同一层
    assert p.exam_no == 1
    p.layer = 4
    p.on_exam(None, None, None)
    assert p.exam_no == 2


def test_tower_reenter_same_layer_after_handback_keeps_first_after_seq(monkeypatch, tmp_path):
    """交回后重进同一层：抽牌记录从第一次开考的 after_seq 起算（不是重进时的 trace.seq，否则中途手牌被当开局手牌）；换了层用新的。"""
    import hiro.devices.active as act
    from hiro.runtime import tower_play as tp
    from hiro.runtime.tower import TowerRun

    monkeypatch.setenv("HIRO_TOWER_CACHE", str(tmp_path / "cache"))
    trace = NS(seq=5, dir=str(tmp_path))
    core = NS(s=NS(state=NS(exam_session=NS(label=None)), trace=trace),
              rec=NS(log=lambda *a, **k: None), brain=None, advisor=None)  # fmt: skip
    p = tp.TowerPlay(core, TowerRun("t"), idol_name="月村手毬", layers=1, loadout_path=tmp_path / "lo.json")
    monkeypatch.setattr(p, "ensure_loadout", lambda *a: None)
    recorded = []
    monkeypatch.setattr(p, "record_draws", lambda path, label, after_seq: recorded.append(after_seq))
    monkeypatch.setattr(act, "device", NS(screenshot=lambda: None))
    plan = iter([HandBack("交回"), None, None])

    def run_exam(*a, **k):
        if (e := next(plan)) is not None:
            raise e

    monkeypatch.setattr(ex, "run_exam", run_exam)
    p.layer = 3
    with pytest.raises(HandBack):
        p.on_exam(None, None, None)
    trace.seq = 9  # 重进时 trace 已经走了几步
    p.on_exam(None, None, None)  # 重进同一层
    assert recorded == [5]
    p.layer = 4
    trace.seq = 12
    p.on_exam(None, None, None)
    assert recorded == [5, 12]


def test_tower_handback_then_result_page_counts_next_exam(monkeypatch, tmp_path):
    """交回后没有直接重进考试，而是到了结果页、再挑戦同一层：之后那一场是新的一场，照常计场次（不被当成上一场的结果页重复）。"""
    import hiro.devices.active as act
    from hiro.runtime import tower_play as tp
    from hiro.runtime.tower import TowerRun

    monkeypatch.setenv("HIRO_TOWER_CACHE", str(tmp_path / "cache"))
    core = NS(s=NS(state=NS(exam_session=NS(label=None)), trace=NS(seq=0, dir=str(tmp_path))),
              rec=NS(log=lambda *a, **k: None), brain=None, advisor=None)  # fmt: skip
    p = tp.TowerPlay(core, TowerRun("t"), idol_name="月村手毬", layers=1, loadout_path=tmp_path / "lo.json")
    monkeypatch.setattr(p, "ensure_loadout", lambda *a: None)
    monkeypatch.setattr(p, "record_draws", lambda *a: None)
    monkeypatch.setattr(act, "device", NS(screenshot=lambda: None))
    plan = iter([HandBack("交回"), None])

    def run_exam(*a, **k):
        if (e := next(plan)) is not None:
            raise e

    monkeypatch.setattr(ex, "run_exam", run_exam)
    seen = []
    monkeypatch.setattr(p, "on_result", lambda rt, f, hit: seen.append(p.exam_no) or None)
    h = p.handlers()
    p.layer = 3
    with pytest.raises(HandBack):
        h["TOWER_EXAM"](None, None, None)
    h["TOWER_RESULT"](None, None, None)  # 交回后到了结果页（照常计这一场）
    h["TOWER_EXAM"](None, None, None)  # 再挑戦同一层
    assert seen == [1] and p.exam_no == 2


def test_hajime_resume_label_of_another_lesson_counts(monkeypatch):
    """沿用的标签不是这一节的（属性不同）：照常计数。"""
    import hiro.devices.active as act
    from hiro.runtime import hajime
    from hiro.vision import hajime as hv

    monkeypatch.setattr(ex, "run_exam", lambda *a, **k: (_ for _ in ()).throw(Done()))
    Core = hajime.hajime_core("produce-001")
    monkeypatch.setattr(Core, "lessons_done", getattr(Core, "lessons_done", 0), raising=False)
    core = Core.__new__(Core)
    core._lesson_done, core.lesson_count = False, 1
    core.exam_resume_label = "hajime-lesson-vo"
    core.last_action_choice, core.last_action_options = NS(attr="Da", sp=True), []
    core.s = NS(state=NS(produce={"mode": "produce-001", "idol_card_id": "i_card-fktn-3-000"},
                         exam_session=NS(label=None, lesson=None)), note=lambda *a: None)  # fmt: skip
    core.rec = NS(log=lambda *a, **k: None)
    core.brain = core.advisor = None
    core._prior_trace_dirs = list
    monkeypatch.setattr(act, "device", NS(screenshot=lambda: None))
    monkeypatch.setattr(hv, "lesson_attr", lambda img: "Da")
    with pytest.raises(Done):
        core.on_practice_entered(None)
    assert core.lesson_count == 2 and core.exam_resume_label is None


def test_same_exam_stalls_twice_stops(unusable, monkeypatch):
    """考试 EXAM_STALL_S 没有进展：第一次交回主循环（框关掉还能接着打）；重进同一场还是没有进展：直接停机，
    不再一次次交回、重进、连点跳过回合（复审：按全局次数要 15 分钟以上才停）。"""
    monkeypatch.setattr(ex, "page_name", lambda img: "HIF_EXAM", raising=False)
    monkeypatch.setattr(ex, "EXAM_STALL_S", 10.0)  # 假循环最多 400 拍，缩短看门狗
    with pytest.raises(HandBack) as e:
        _run(unusable.session)
    assert e.value.kind == "exam_stall"
    # 重进：读回交回时存的没打完的记忆（同一场）
    monkeypatch.setattr(ex, "load_exam_memory", lambda d, exam: (Memory(), Path("qualify-1.json")))
    with pytest.raises(errors.ResumeBlocked):
        _run(unusable.session)


def test_same_name_new_exam_does_not_inherit_stall(unusable, monkeypatch):
    """同名的新一场（交回后到了结算页、再挑戦同一场：没有没打完的记忆可读）：不接着上一场的没进展次数，先交回一次。"""
    monkeypatch.setattr(ex, "page_name", lambda img: "HIF_EXAM", raising=False)
    monkeypatch.setattr(ex, "EXAM_STALL_S", 10.0)
    for _ in range(2):
        with pytest.raises(HandBack):
            _run(unusable.session)


def test_exam_freeze_not_counted_as_stall(unusable, monkeypatch):
    """考试循环两拍之间隔了很久（进程 / 系统被卡住，N225）：那段不算没进展，不立刻交回；之后真的没进展照常交回。"""
    monkeypatch.setattr(ex, "page_name", lambda img: "HIF_EXAM", raising=False)
    monkeypatch.setattr(ex, "EXAM_STALL_S", 30.0)
    clock, counter = unusable.clock, unusable.counter

    def loop(interval=0.3):
        while counter["n"] < 400:
            counter["n"] += 1
            clock.t += 0.1 + (600.0 if counter["n"] == 50 else 0.0)  # 第 50 拍前卡住 10 分钟
            yield None

    monkeypatch.setattr(ex, "Loop", loop)
    with pytest.raises(HandBack):
        _run(unusable.session)
    assert counter["n"] > 300  # 卡住后又过了 30s 才交回（不算卡住的话第 50 拍就交回）


def test_forced_title_dialog_hands_back_at_once_not_as_stall(unusable, monkeypatch):
    """N342（12-15 Windows job 324e）：考试里弹「データ更新 / タイトルへ」：马上交回主循环（日切换处理回首页续跑），
    不等满 EXAM_STALL_S；不算一次「考试没有进展」（会话上的连续计数不涨、交回类别不是 exam_stall）；记忆不标成打完。"""
    monkeypatch.setattr(ex, "_handle_dialogs", _REAL_HANDLE_DIALOGS)  # unusable 换掉了弹窗处理：这里要真的那个
    monkeypatch.setattr(ex, "_comm_error_dialog", lambda img: False)
    monkeypatch.setattr(ex, "_forced_title_dialog", lambda img: True)
    with pytest.raises(HandBack) as e:
        _run(unusable.session)
    assert e.value.kind == "forced_title"
    assert unusable.clock.t < ex.EXAM_STALL_S / 10
    assert unusable.session.exam_stall[1] == 0
    assert unusable.saved == [False]
