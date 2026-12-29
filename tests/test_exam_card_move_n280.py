"""N280（12-07 N.I.A MASTER，Windows DMM）：考试里喝初星黒酢（「山札か捨札にあるスキルカードを選択し、手札に移動」）弹出
技能卡移动选卡页（标题 / 按钮「移動」），考试循环不认识：在舞台空白处空点 13 秒，然后判页当成删卡页（SKILL_CARD_REMOVAL）
交回主循环，按删卡规则选了「勢い任せ」点了「移動」（卡被移到手牌，账本却记成删了）。

- 判页：标题读到「移動」的选卡页判 EXAM_CARD_MOVE，不判 SKILL_CARD_REMOVAL；
- 考试循环：认出这一页，读候选交给决策 card_move（目的地按触发它的饮料 / 卡的效果），点卡、核对选中、点「移動」；选不出来停机；
- 考试里判成删卡 / 强化页不再算离开考试；交回后主循环把 EXAM_CARD_MOVE 交给考试处理器、不进删卡；账本不动。"""

from pathlib import Path
from types import SimpleNamespace as NS

import pytest

pytest.importorskip("hiro.brain.battle")
pytest.importorskip("hiro.perception.lesson")

import hiro.exec.exam as ex  # noqa: E402
from hiro.brain.cards import DrinkView  # noqa: E402
from hiro.contracts import Action, ActionKind, Decision  # noqa: E402
from hiro.loop.errors import ResumeBlocked  # noqa: E402
from hiro.vision import card_move as cm  # noqa: E402

FIX = Path(__file__).parent / "fixtures"
MOVE = FIX / "exam_card_move"
MOVE_NONE = MOVE / "kurozu-move-none-02110.jpg"
MOVE_FIRST = MOVE / "kurozu-move-none-02085.jpg"
MOVE_SEL0 = MOVE / "kurozu-move-sel0-02115.jpg"
EXAM_AFTER = MOVE / "kurozu-exam-after-02119.jpg"
EXAM_BEFORE = MOVE / "kurozu-exam-before-02079.jpg"
REMOVALS = [
    FIX / "events" / n for n in ("removal-none-00141.jpg", "removal-sel0-00142.jpg", "removal-sel6-00146.jpg")
] + [FIX / "deck_dialog" / "dmm-remove-art-loaded.jpg"]
need_frames = pytest.mark.skipif(not MOVE_NONE.exists(), reason="没有 N280 实机帧（私有样例）")

HAND = {"what": "初星黒酢", "dest": "hand", "count": 1}
KUROZU_EFFECT = "p_drink_effect-e_effect-exam_card_move-p_card_search-deck_grave-hand-select-1_1"
KUROZU_TEXT = "山札か捨札にあるスキルカードを選択し、手札に移動\n次に使用したスキルカードの消費体力を0にする（2回）"


def _img(p: Path):
    import cv2

    return cv2.imread(str(p))


# ---------------------------------------------------------------- 目的地：看触发它的效果
@pytest.mark.parametrize(
    ("eid", "want"),
    [
        (KUROZU_EFFECT, ("hand", 1)),
        ("e_effect-exam_card_move-p_card_search-deck_all-hold-select-1_1", ("hold", 1)),
        ("e_effect-exam_card_move-p_card_search-hand-hold-select-1_1", ("hold", 1)),
        ("e_effect-exam_card_move-p_card_search-deck_grave-deck_first-select-0_2", ("deck_top", 2)),
        ("e_effect-exam_card_move-p_card_search-deck_grave-hand-random-1_1", None),  # 随机移动不出选卡页
        ("e_effect-exam_stamina_reduce_fix-0002", None),
    ],
)
def test_spec_from_effects(eid, want):
    assert cm.spec_from_effects([eid]) == want


def test_spec_from_text():
    assert cm.spec_from_text(KUROZU_TEXT) == ("hand", 1)
    assert cm.spec_from_text("山札か捨札にあるスキルカードを2枚選択し、保留に移動") == ("hold", 2)
    assert cm.spec_from_text("パラメータ+10") is None


def test_move_source_drink_by_text():
    """饮料没有 id（读不到主数据）时按说明文字：初星黒酢 → 手牌、1 张。"""
    state = NS(drinks=[DrinkView(0, "初星黒酢", None, KUROZU_TEXT)], hand=[])
    assert ex.move_source(state, NS(kind="drink", slot=0)) == {"what": "初星黒酢", "dest": "hand", "count": 1}
    assert ex.move_source(state, NS(kind="drink", slot=1)) is None
    assert ex.move_source(state, NS(kind="skip", slot=None)) is None


# ---------------------------------------------------------------- 判页
@need_frames
@pytest.mark.parametrize("p", [MOVE_FIRST, MOVE_NONE, MOVE_SEL0])
def test_move_page_recognized(p):
    img = _img(p)
    assert cm.is_card_move(img)
    from hiro.vision.classify import classify

    assert classify(img).name == "EXAM_CARD_MOVE"


@need_frames
@pytest.mark.parametrize("p", [EXAM_BEFORE, EXAM_AFTER])
def test_exam_frames_not_move_page(p):
    img = _img(p)
    assert not cm.bubble(img)  # 像素预检就挡掉：考试循环每拍都查，不能每拍 OCR
    assert not cm.is_card_move(img)


@pytest.mark.parametrize("p", REMOVALS, ids=lambda p: p.name)
def test_removal_pages_stay_removal(p):
    """培育的删卡页（标题 / 按钮「削除」）照旧判 SKILL_CARD_REMOVAL。"""
    if not p.exists():
        pytest.skip("没有删卡页样例")
    img = _img(p)
    assert not cm.is_card_move(img)
    from hiro.vision.classify import classify

    assert classify(img).name == "SKILL_CARD_REMOVAL"


# ---------------------------------------------------------------- 考试循环处理这一页
class Deciders:
    def __init__(self, pick=(0,)):
        self.pick, self.calls = pick, []

    def decide(self, page, state):
        self.calls.append((page, dict(state.page_fields)))
        if not self.pick:
            return Decision(Action.ui(ActionKind.WAIT, why="候选没读出"), "停", "fallback", 0.1, decider="card_move")
        return Decision(Action(ActionKind.ACTIVATE_EFFECT, {"pick_indexes": list(self.pick)}), "选", "rule", 0.8,
                        decider="card_move")  # fmt: skip


def _device(monkeypatch, shots):
    clicks = []
    it = iter(shots)
    last = {"img": None}

    def screenshot():
        last["img"] = next(it, last["img"])
        return last["img"]

    monkeypatch.setattr(ex, "device", NS(screenshot=screenshot, click=lambda x, y: clicks.append((x, y))))
    monkeypatch.setattr(ex.ops, "wait_stable", lambda **kw: None)
    monkeypatch.setattr(ex, "sleep", lambda s: None)
    return clicks


@need_frames
def test_exam_loop_moves_by_decision(monkeypatch):
    """认出移动页：候选 4 张交给 card_move（目的地 hand，来自刚喝的初星黒酢），点第 1 张、核对选中、点「移動」，等页面消失。"""
    none, sel0, after = _img(MOVE_NONE), _img(MOVE_SEL0), _img(EXAM_AFTER)
    clicks = _device(monkeypatch, [sel0, sel0, after])
    dec = Deciders((0,))
    ex._RUN.update(session=None, saved=set(), deciders=dec, brain=None,
                   move_src={"what": "初星黒酢", "dest": "hand", "count": 1})  # fmt: skip
    assert ex._handle_dialogs(none) is True
    page, pf = dec.calls[0]
    assert page == "EXAM_CARD_MOVE"
    assert pf["destination"] == "hand" and pf["count"] == 1
    assert [c["card_id"] for c in pf["candidates"]] == [
        "p_card-01-act-1_023", "p_card-01-act-1_074", "p_card-01-act-2_001", "p_card-01-men-2_037"]  # fmt: skip
    assert clicks[0] == (140, 457)  # 第 1 张卡（勢い任せ+）
    x, y = clicks[-1]
    assert 280 < x < 440 and 1130 < y < 1190  # 「移動」按钮
    assert len(clicks) == 2
    assert ex._RUN["move_src"] is None


@need_frames
def test_exam_loop_stops_when_no_choice(monkeypatch):
    """决策给不出（WAIT）：停机交给人，一下都不点。"""
    none = _img(MOVE_NONE)
    clicks = _device(monkeypatch, [none] * 5)
    ex._RUN.update(session=None, saved=set(), deciders=Deciders(()), brain=None, move_src=HAND)
    with pytest.raises(ResumeBlocked, match="选不出来"):
        ex._handle_dialogs(none)
    assert clicks == []


@need_frames
def test_exam_loop_stops_when_tap_not_selecting(monkeypatch):
    """点了卡一直没出选中框：点 CARD_MOVE_TAP_TRIES 次后停机，不点「移動」。"""
    none = _img(MOVE_NONE)
    clicks = _device(monkeypatch, [none] * 10)
    ex._RUN.update(session=None, saved=set(), deciders=Deciders((0,)), brain=None, move_src=HAND)
    with pytest.raises(ResumeBlocked, match="没选中"):
        ex._handle_dialogs(none)
    assert clicks == [(140, 457)] * ex.CARD_MOVE_TAP_TRIES


def _real_deciders():
    pytest.importorskip("hiro.brain.deciders")
    from hiro.brain.deciders import ProduceDeciders
    from hiro.brain.state import CAMPUS_HIRO

    return ProduceDeciders(CAMPUS_HIRO, None)


def test_dests_match_decider():
    """执行层认的目的地和决策器 card_move 认的一致。"""
    from hiro.brain.deciders import ProduceDeciders

    assert set(ex.CARD_MOVE_DESTS) == {*ProduceDeciders.MOVE_OUT, *ProduceDeciders.MOVE_KEEP}


@need_frames
@pytest.mark.parametrize(
    "src", [None, {"what": "?", "dest": None, "count": 1}, {"what": "?", "dest": "deck", "count": 1}]
)
def test_unknown_destination_stops_with_real_decider(monkeypatch, src):
    """目的地推不出（不是刚执行的动作触发的 / 主数据没有 / deck 这类决策器不认的）：真决策器会按老办法选最后一张（fallback），
    执行层在点任何东西之前停机（#473 review：原来会点第 4 张「存在感」再点「移動」）。"""
    none = _img(MOVE_NONE)
    clicks = _device(monkeypatch, [none] * 5)
    ex._RUN.update(session=None, saved=set(), deciders=_real_deciders(), brain=None, move_src=src)
    with pytest.raises(ResumeBlocked, match="不知道移到哪里"):
        ex._handle_dialogs(none)
    assert clicks == []


@need_frames
def test_fallback_decision_stops(monkeypatch):
    """决策器给了 fallback（兜底选的）也不点：停机。"""

    class Fallback(Deciders):
        def decide(self, page, state):
            self.calls.append((page, dict(state.page_fields)))
            return Decision(Action(ActionKind.ACTIVATE_EFFECT, {"pick_indexes": [3]}), "兜底选最后一张", "fallback", 0.3,
                            decider="card_move")  # fmt: skip

    none = _img(MOVE_NONE)
    clicks = _device(monkeypatch, [none] * 5)
    ex._RUN.update(session=None, saved=set(), deciders=Fallback(), brain=None, move_src=HAND)
    with pytest.raises(ResumeBlocked, match="选不出来"):
        ex._handle_dialogs(none)
    assert clicks == []


# ---------------------------------------------------------------- 交回主循环那条路
@pytest.mark.parametrize("page", ["SKILL_CARD_REMOVAL", "SKILL_CARD_ENHANCE", "EXAM_CARD_MOVE"])
def test_card_dialog_pages_are_not_leaving_exam(monkeypatch, page):
    """考试里判成删卡 / 强化 / 移动页都不算离开考试（以前 SKILL_CARD_REMOVAL 会交回，主循环按删卡处理）。"""
    assert page not in ex.LEFT_EXAM_PAGES
    left = ex._LeftExam()
    monkeypatch.setattr(ex, "page_name", lambda img: page, raising=False)
    assert all(left.check("img", 100.0 + i) is None for i in range(5))


def _core(called):
    names = ("on_consult", "on_skill_card_enhance", "on_skill_card_removal", "on_pdrink_max", "on_pdrink_max_confirm",
             "on_hif_round_interval", "on_select_pitem", "on_select_drink", "on_select_card", "on_skill_card_copy",
             "on_legend_card_pick", "on_action_select", "on_study", "on_outing", "on_skill_card_change", "on_practice_entered",
             "on_finals_ranking", "on_outing_stamina_max", "on_event_choice", "on_special_guidance", "on_exam_entered")  # fmt: skip
    return NS(**{n: (lambda *a, _n=n, **k: called.append(_n)) for n in names}, exam_resume_label=None)


def test_main_loop_sends_move_page_to_exam():
    """交回后主循环看到 EXAM_CARD_MOVE：交给考试处理器（重进考试，考试循环先处理这一页），不是删卡处理器；场次沿用。"""
    from hiro.produce import handlers

    assert "EXAM_CARD_MOVE" in handlers.RESUME_PAGES
    called = []
    core = _core(called)
    core.on_exam_entered = lambda ctx: called.append("exam")
    core.exam_resume_label = "audition-2"
    hs = handlers.make_handlers(core)
    assert hs["EXAM_CARD_MOVE"] is hs["HIF_EXAM"]
    assert hs["EXAM_CARD_MOVE"](None, NS(), NS(name="EXAM_CARD_MOVE")) is not None
    assert called == ["exam"]  # 进的是考试，不是删卡
    assert core.exam_resume_label == "audition-2"


@pytest.mark.parametrize(
    "page", ["SKILL_CARD_REMOVAL", "SKILL_CARD_ENHANCE", "SKILL_CARD_CHANGE_1", "SKILL_CARD_CHANGE_2"]
)
def test_card_edit_pages_stop_right_after_exam_handback(page):
    """考试刚交回主循环（exam_resume_label 还在）就判成删卡 / 强化页：停机，不调培育的删卡 / 强化处理器（#473 review）。
    守卫在 forget_resume 之前（不然标签先被清掉）。"""
    from hiro.loop.errors import ResumeBlocked as RB
    from hiro.produce import handlers

    called = []
    core = _core(called)
    core.exam_resume_label = "audition-2"
    hs = handlers.make_handlers(core)
    with pytest.raises(RB, match=page):
        hs[page](None, NS(), NS(name=page))
    assert called == []
    assert core.exam_resume_label == "audition-2"
    core.exam_resume_label = None  # 不是刚交回（中间处理过别的页）：照常处理
    hs[page](None, NS(), NS(name=page))
    assert len(called) == 1


def test_transitions_keep_exam_session():
    """考试 ↔ 移动页是正常跳转；从移动页回到考试不算新的一场（不清本场考试记录）。"""
    from hiro.loop import transitions as tr

    assert tr.allowed("HIF_EXAM", "EXAM_CARD_MOVE") and tr.allowed("EXAM_CARD_MOVE", "HIF_EXAM")
    assert "EXAM_CARD_MOVE" in tr.EXAM_PAGES


def test_ledger_ignores_move_page():
    """账本：移动页上的选择不是删卡，牌组不变（N280 那局把「勢い任せ」记成删了）。"""
    from hiro.loop.ledger import owned_cards

    a = "p_card-01-act-1_023"
    step = {
        "observation": {"page": {"name": "EXAM_CARD_MOVE"}},
        "state": {"page": {"name": "EXAM_CARD_MOVE"}, "page_fields": {"candidates": [{"card_id": a}]}, "produce": {}},
        "decision": {"action": {"kind": "ActivateEffect", "args": {"pick_indexes": [0], "card_id": a}}},
        "execution": {"ok": True},
    }
    assert owned_cards([step], memory_cards=[a])[a] == 1


def test_move_dialog_template_without_readable_move_stops_not_blind(monkeypatch):
    """CodeRabbit #473：is_card_move 要标题和按钮都读到「移動」，读漏一处就返回 False；原来接着按 IconTitleSkillCardMove 模板
    走 KAA 的 _skill_card_move——双击找到的最后一张、点 ✔，盲选不经决策。现在模板命中但认不出是哪种移动页：重读一次，
    还认不出就停下交给人，不调 _skill_card_move。"""
    import numpy as np

    img = np.zeros((1280, 720, 3), np.uint8)
    monkeypatch.setattr(ex, "_comm_error_dialog", lambda img: False)
    monkeypatch.setattr(ex, "_deck_list_open", lambda img: False)
    monkeypatch.setattr(ex, "_card_move_page", lambda img: False)
    monkeypatch.setattr(ex, "tpl", lambda name: NS(exists=lambda img: name == "InProduce.IconTitleSkillCardMove"))
    monkeypatch.setattr(ex.device, "screenshot", lambda: img, raising=False)
    blind = []
    monkeypatch.setattr(ex, "_skill_card_move", lambda: blind.append(1) or True)
    with pytest.raises(ResumeBlocked, match="移動"):
        ex._handle_dialogs(img)
    assert blind == []
