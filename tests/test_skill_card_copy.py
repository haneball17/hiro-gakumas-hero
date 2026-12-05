"""N171（12-03 Windows 探索第 13 张 N.I.A MASTER）：第 1 场试镜结束时 P 道具（ポーチ）「スキルカードを選択してコピー」弹出「コピー」
选卡页，没有处理器，15 秒停机。现在：认出页面（左上「コピー」+ 底部「コピー」键），排除「重複不可」的卡（选中后コピー键是灰的），
剩下的交选卡决策器选一张，核对选中再点「コピー」；对不上就停，不乱点。"""

import os
from pathlib import Path
from types import SimpleNamespace as NS

from hiro.contracts import Action, ActionKind, Decision

import pytest

_DECK = [
    ("p_card-00-men-3_005", "仕切り直し"),
    ("p_card-01-men-2_035", "静かな意志"),
    ("p_card-01-men-2_040", "意地"),
    ("p_card-01-act-0_005", "挑戦"),
]
CARDS = [
    {"card_id": cid, "name": n, "upgrade": 1, "rect": (80 + 147 * (i % 4), 400 + 147 * (i // 4), 120, 120)}
    for i, (cid, n) in enumerate(_DECK)
]
NO_DUP = {"p_card-00-men-3_005"}


def _core(monkeypatch, pick: int, select_reads, stuck: bool = False, cards=CARDS):
    import hiro.produce.hif as hif
    import hiro.vision.deck as deck
    import hiro.vision.ocr as ocr

    clicks, recorded, stops, decided = [], [], [], []
    reads = iter(select_reads)
    state = {"selected": None, "done": False}

    def click(x, y):
        clicks.append((x, y))
        if y < 1100:
            state["selected"] = next(reads, None)
        else:
            state["selected"] = None
            state["done"] = not stuck

    monkeypatch.setattr(
        deck, "read_card_dialog", lambda img, *a, **k: {"cards": cards, "selected_card": state["selected"]}
    )
    button = [NS(text="コピー", rect=NS(center=NS(x=360, y=1160)))]
    monkeypatch.setattr(ocr, "screen_texts", lambda img: [] if state["done"] else button)
    monkeypatch.setattr(hif, "device", NS(screenshot=lambda: None, click=click))
    monkeypatch.setattr(hif, "sleep", lambda s: None)
    monkeypatch.setattr(hif.HifCore, "_no_dup", staticmethod(lambda cid: cid in NO_DUP))
    core = hif.HifCore.__new__(hif.HifCore)
    core.s = NS(observe=lambda **k: decided.append(k["fields"]) or "obs", state=NS(page_fields={"candidates": [1]}),
                recover=lambda *a: None, record=lambda *a, **k: recorded.append(k))  # fmt: skip
    core.deciders = NS(
        decide=lambda page, st, **kw: Decision(
            Action(ActionKind.ACTIVATE_EFFECT, {"pick_indexes": [pick]}), "选它", "rule", 0.9
        ),
        picked_musts=set(),
    )
    core.rec = NS(log=lambda *a, **k: None)
    core._note_fallback = lambda *a: None
    core._pick_index = lambda d, n, default: d.action.args["pick_indexes"][0]

    class Stop(Exception):
        pass

    def stop(*a, **k):
        stops.append(a)
        raise Stop(a)

    core._stop = stop
    return core, clicks, recorded, stops, decided, Stop


def test_excludes_no_dup_then_copies_decided_card(monkeypatch):
    """决策器看到的候选不含重複不可的 仕切り直し；选第 2 个（意地）→ 点它、核对、点「コピー」。"""
    core, clicks, recorded, stops, decided, _ = _core(monkeypatch, 1, [CARDS[2]])
    core.on_skill_card_copy()
    assert [o["card_id"] for o in decided[0]["options"]] == [c["card_id"] for c in CARDS[1:]]
    x, y, w, h = CARDS[2]["rect"]
    assert clicks == [(x + w // 2, y + h // 2), (360, 1160)] and not stops
    assert recorded and recorded[0]["execution"].ok


def test_stops_when_selected_card_differs(monkeypatch):
    core, clicks, _, stops, _, Stop = _core(monkeypatch, 1, [CARDS[1], CARDS[1]])
    with pytest.raises(Stop):
        core.on_skill_card_copy()
    assert stops and all(y < 1100 for _, y in clicks)  # 没点「コピー」


def test_stops_when_nothing_copyable(monkeypatch):
    core, clicks, _, stops, _, Stop = _core(monkeypatch, 0, [], cards=CARDS[:1])
    with pytest.raises(Stop):
        core.on_skill_card_copy()
    assert stops and clicks == []


def test_copy_not_confirmed_when_button_still_there(monkeypatch):
    core, _, recorded, stops, _, _ = _core(monkeypatch, 1, [CARDS[2]], stuck=True)
    core.on_skill_card_copy()
    assert not stops and recorded and not recorded[0]["execution"].ok


def _fixture(name):
    path = Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures")) / "pages" / name
    if not path.exists():
        pytest.skip(f"需要实机截图 pages/{name}")
    import cv2

    return cv2.imread(str(path))


@pytest.mark.parametrize("name", ["card-copy-win-20261203.jpg", "card-copy-selected-win-20261203.jpg"])
def test_real_frames_classified_as_copy(name):
    """实机帧（Windows 12-03 03:39 停机那一帧；03:44 人工选中 意地+ 的帧）判成 SKILL_CARD_COPY。"""
    from hiro.vision import pages

    hit = pages._classify_page(_fixture(name))
    assert hit is not None and hit[0] == "SKILL_CARD_COPY"


@pytest.mark.master  # 卡名 / 重複不可要跟主数据对：没有主数据库时跳过（不是失败）
def test_real_frame_deck_and_no_dup():
    """停机帧的牌组读得出；仕切り直し / 存在感 是重複不可，意地 / 静かな意志 不是（主数据 noDeckDuplication）。"""
    import hiro.produce.hif as hif
    from hiro.vision.deck import read_card_dialog

    dlg = read_card_dialog(_fixture("card-copy-win-20261203.jpg"))
    ids = {c.get("card_id") for c in dlg["cards"]}
    assert {"p_card-00-men-3_005", "p_card-01-men-2_040", "p_card-01-men-2_035"} <= ids and dlg["selected_card"] is None
    assert hif.HifCore._no_dup("p_card-00-men-3_005") and hif.HifCore._no_dup("p_card-01-men-2_037")
    assert not hif.HifCore._no_dup("p_card-01-men-2_040") and not hif.HifCore._no_dup("p_card-01-men-2_035")
    sel = read_card_dialog(_fixture("card-copy-selected-win-20261203.jpg"))["selected_card"]
    assert sel and sel["card_id"] == "p_card-01-men-2_040"


def test_copy_done_toast_tapped_by_nia_bubble():
    """复制完的 toast「意地+を1枚コピーしました」（实机帧）：N.I.A 采样的底部气泡认出、点一下，不用等 LLM 兜底。"""
    from types import SimpleNamespace as NS

    from hiro.runtime import nia_sample as ns
    from hiro.runtime.frame import Frame

    taps = []
    rt = NS(device=NS(tap=lambda x, y: taps.append((x, y))))
    assert ns._nia_bubble(rt, Frame(_fixture("card-copy-done-toast-win-20261203.jpg"), 0.0))
    assert taps == [ns.BUBBLE_TAP]
