"""三选一选卡：从跳转表外的页面（N.I.A 営業话题）进来，页面要防抖几帧；决策前要等候选真的进了 state（11-17 N.I.A：读空停了）。"""

from pathlib import Path
from types import SimpleNamespace as NS

from hiro.contracts import Action, ActionKind, Decision  # noqa: F401

import cv2
import pytest

FIX = Path(__file__).with_name("fixtures") / "pages" / "nia-sales-reward-select-card.png"


def test_select_card_waits_for_debounce(tmp_path, monkeypatch):
    if not FIX.exists():
        pytest.skip("需要实机截图 pages/nia-sales-reward-select-card.png")
    import hiro.produce.hif as hif
    from hiro.contracts import TraceWriter
    from hiro.loop.session import Session

    img = cv2.imread(str(FIX))
    monkeypatch.setattr(hif, "device", NS(screenshot=lambda: img, click=lambda *a: None))
    monkeypatch.setattr(hif, "sleep", lambda s: None)
    session = Session(TraceWriter(name="sel", root=tmp_path), shoot=lambda: img)
    for _ in range(3):  # 前一页：N.I.A 営業话题（稳定）
        session.observe(scene="NIA_SALES_EVENT", img=img, fields={"choices": []}, ready=True)
    seen = []

    class Stop(Exception):
        pass

    def decide(page, state, **kw):
        seen.append([c["card_id"] for c in state.page_fields.get("candidates") or []])
        raise Stop

    core = hif.HifCore.__new__(hif.HifCore)
    core.s, core.deciders, core.rec = session, NS(decide=decide), NS(log=lambda *a, **k: None)
    with pytest.raises(Stop):
        core.on_select_card()
    assert seen and len(seen[-1]) == 3  # 决策时 state 里已经有三张候选


def _residual_core(monkeypatch, ids, last=("a", "b", "c")):
    import time

    import hiro.produce.hif as hif
    import hiro.vision.card_select as cs
    import hiro.vision.extract as ex

    import numpy as np

    clicks = []
    blank = np.zeros((1280, 720, 3), np.uint8)  # 不是获得演出（read_acquire_popup 认不出）
    monkeypatch.setattr(hif, "device", NS(screenshot=lambda: blank, click=lambda *a: clicks.append(a)))
    monkeypatch.setattr(hif, "sleep", lambda s: None)
    monkeypatch.setattr(cs, "select_card_options", lambda img: [NS(card=None, rect=NS(center=NS(x=222, y=937)))] * 3)
    monkeypatch.setattr(cs, "recommended_index", lambda img, options: None)
    monkeypatch.setattr(
        ex, "extract", lambda page, img: ({"options": [{"card_id": c, "upgrade": 1} for c in ids]}, None)
    )

    class Stop(Exception):
        pass

    def decide(page, state, **kw):
        raise Stop

    notes = []
    core = hif.HifCore.__new__(hif.HifCore)
    core.deciders, core.rec = NS(decide=decide), NS(log=lambda *a, **k: None)
    core.s = NS(recover=lambda k, d: notes.append((k, d)), observe=lambda **k: None, state=NS(page_fields={}))
    core._last_pick = (tuple(last), time.monotonic())
    return core, clicks, notes, Stop


def test_select_card_residual_overlay_is_not_picked_again(monkeypatch):
    """mainz3 r3（11-18 04:20）：拿了 イメトレ、获得页过后，「スター性獲得」动画叠在原选卡页上，判成又一次选卡，
    同样三张候选（イメトレ 读成 イメトレ+）又「选」了一次，账本多记一张 イメトレ+。刚拿过、候选完全相同 → 当残留画面，不再选。"""
    core, clicks, notes, _Stop = _residual_core(monkeypatch, ["a", "b", "c"])
    core.on_select_card()
    assert clicks == [core.RESIDUAL_TAP] and notes and notes[0][0] == "page_misjudged"


def test_select_card_different_candidates_still_decides(monkeypatch):
    core, _clicks, _notes, Stop = _residual_core(monkeypatch, ["a", "b", "d"])
    with pytest.raises(Stop):
        core.on_select_card()  # 候选不同：正常决策


def test_select_card_residual_with_unknown_card(monkeypatch):
    """11-28 DMM 初 LEGEND：第 1 张卡认不出（None），拿完 立ち位置チェック+ 后淡出帧又被判成选卡；原来要求候选全认出才算残留，
    又「选」了一次、序号越界停机。认出的都在刚才那页里就算残留。"""
    core, clicks, notes, _Stop = _residual_core(monkeypatch, [None, "b", "c"], last=(None, "b", "c"))
    core.on_select_card()
    assert clicks == [core.RESIDUAL_TAP] and notes[0][0] == "page_misjudged"


def test_select_card_all_unknown_is_not_residual(monkeypatch):
    core, _clicks, _notes, Stop = _residual_core(monkeypatch, [None, None, None], last=(None, None, None))
    with pytest.raises(Stop):
        core.on_select_card()  # 一张都没认出：比不了，照常决策


def test_select_card_short_read_out_of_range_reobserves(monkeypatch):
    """候选只读到 1 张、决策给的序号越界：回主循环重新观测（几次都这样才停），不停机。"""
    import hiro.produce.hif as hif
    import hiro.vision.card_select as cs

    core, _clicks, notes, _Stop = _residual_core(monkeypatch, ["x"], last=("q", "r", "s"))
    monkeypatch.setattr(cs, "select_card_options", lambda img: [NS(card=None, rect=NS(center=NS(x=222, y=937)))])
    core.deciders = NS(
        decide=lambda page, state, **kw: Decision(
            Action(ActionKind.ACTIVATE_EFFECT, {"pick_indexes": [2]}), source="fallback", reason="r"
        )
    )
    core._note_fallback = lambda *a: None
    core._rerolls_this_page = 0
    core._pick_index = lambda d, n, default: 2
    stops = []
    monkeypatch.setattr(core, "_stop", lambda *a, **k: stops.append(a), raising=False)
    for _ in range(hif.HifCore.SHORT_READ_RETRIES):
        core.on_select_card()
    assert not stops and [n[0] for n in notes] == ["missing_fields"] * hif.HifCore.SHORT_READ_RETRIES


ACQUIRE_OVER = Path(__file__).with_name("fixtures") / "pages" / "hajime-acquire-over-select-card.jpg"


def _acquire_core(monkeypatch, img, popup):
    import hiro.produce.hif as hif
    import hiro.vision.card_select as cs
    import hiro.vision.deck as deck

    clicks = []
    monkeypatch.setattr(hif, "device", NS(screenshot=lambda: img, click=lambda *a: clicks.append(a)))
    monkeypatch.setattr(hif, "sleep", lambda s: None)
    if popup is not None:
        monkeypatch.setattr(deck, "read_acquire_popup", lambda im, art=True: popup)
    monkeypatch.setattr(cs, "select_card_options", lambda im: [NS(card=None, rect=NS(center=NS(x=222, y=937)))] * 3)

    class Stop(Exception):
        pass

    def decide(page, state, **kw):
        raise Stop

    notes = []
    core = hif.HifCore.__new__(hif.HifCore)
    core.deciders, core.rec = NS(decide=decide), NS(log=lambda *a, **k: None)
    core.s = NS(recover=lambda k, d: notes.append((k, d)), observe=lambda **k: None, state=NS(page_fields={}))
    return core, clicks, notes, Stop


def test_select_card_under_acquire_popup_taps_blank(monkeypatch):
    """11-25 初レギュラー：拿了 楽観的 后获得演出（放大的卡 + 名称栏）盖住三张候选，底下「受け取る」还在，
    判成又一次选卡；候选一张都认不出，决策 Wait → 停机。获得演出在上面就点空白等它过去，不决策。"""
    import numpy as np

    core, clicks, notes, _Stop = _acquire_core(
        monkeypatch, np.zeros((1280, 720, 3), np.uint8), {"kind": "card", "name": "楽観的"}
    )
    core.on_select_card()
    assert clicks == [core.RESIDUAL_TAP] and notes and notes[0][0] == "page_misjudged" and "楽観的" in notes[0][1]


def test_select_card_under_acquire_popup_real_frame(monkeypatch):
    if not ACQUIRE_OVER.exists():
        pytest.skip("需要实机截图 pages/hajime-acquire-over-select-card.jpg")
    core, clicks, notes, _Stop = _acquire_core(monkeypatch, cv2.imread(str(ACQUIRE_OVER)), None)
    core.on_select_card()
    assert clicks == [core.RESIDUAL_TAP] and "楽観的" in notes[0][1]


def test_select_card_under_acquire_popup_native_resolution(monkeypatch):
    """设备截图是原始分辨率（1080×1920 等），read_acquire_popup 按 720×1280 的坐标读名称栏：先缩放再判（16:51 实机复测没生效的原因）。"""
    if not ACQUIRE_OVER.exists():
        pytest.skip("需要实机截图 pages/hajime-acquire-over-select-card.jpg")
    big = cv2.resize(cv2.imread(str(ACQUIRE_OVER)), (1080, 1920))
    core, clicks, notes, _Stop = _acquire_core(monkeypatch, big, None)
    core.on_select_card()
    assert clicks == [core.RESIDUAL_TAP] and "楽観的" in notes[0][1]


ACQUIRE_OVER_LIVE = Path(__file__).with_name("fixtures") / "pages" / "hajime-acquire-over-select-card-live.png"


def test_select_card_under_acquire_popup_live_png(monkeypatch):
    """实机原始截图（PNG，没压缩）：Vision 把名称栏「楽観的」读成「楽観」，精确匹配认不出 → 前两次修实机没生效。
    JPEG 样例碰巧读得全，不能代替这一张。"""
    if not ACQUIRE_OVER_LIVE.exists():
        pytest.skip("需要实机截图 pages/hajime-acquire-over-select-card-live.png")
    core, clicks, notes, _Stop = _acquire_core(monkeypatch, cv2.imread(str(ACQUIRE_OVER_LIVE)), None)
    core.on_select_card()
    assert clicks == [core.RESIDUAL_TAP] and "楽観的" in notes[0][1]


def test_acquire_name_missing_one_char():
    """名称栏 OCR 少读一个字（「楽観的」→「楽観」）：主数据里少一个字能对上、且只有一个时认作那一项；太短或对上多个不认。"""
    from hiro.vision.deck import _item_from_name

    item = _item_from_name("楽観")
    assert item is not None and item["kind"] == "card" and item["name"] == "楽観的"
    assert _item_from_name("楽") is None
