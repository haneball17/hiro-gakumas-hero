"""12-08 Windows DMM H.I.F：同屏两张卡面一样的卡（落ち着きの基本+ / 気合十分！）卡图认反了，点「要换的」那格详情栏是另一张，
原来点キャンセル 绕回阶段 1，连着 3 次后看门狗停机。现在改点卡图认作详情栏那张的格子，核对对了就换。"""

from hiro.produce import card_ops

import pytest

T, X = "p_card-00-men-1_005", "p_card-01-men-0_026"  # 気合十分！ / 落ち着きの基本


def _cards():
    # 格子 6 被认成 T（其实是 X），格子 7 被认成 X（其实是 T）
    return [{"index": 6, "card_id": T, "upgrade": 1, "name": "気合十分！", "center": [434, 888]},
            {"index": 7, "card_id": X, "upgrade": 1, "name": "落ち着きの基本", "center": [580, 888]},
            {"index": 8, "card_id": "p_card-00-men-3_005", "upgrade": 1, "name": "仕切り直し", "center": [141, 1034]}]  # fmt: skip


def test_twin_of_finds_other_cell_read_as_chosen():
    assert card_ops.twin_of(_cards(), X, selected=6, tapped=6)["index"] == 7
    assert card_ops.twin_of(_cards(), X, selected=7, tapped=6) is None  # 选中的就是那格：不算
    assert card_ops.twin_of(_cards(), None, selected=6, tapped=6) is None


def _rig(monkeypatch, reads):
    from hiro.vision import deck, ui_templates

    clicks, seq = [], list(reads)
    monkeypatch.setattr(card_ops, "_poll", lambda cond, timeout: True)
    monkeypatch.setattr(card_ops, "_sleep", lambda s: None)
    monkeypatch.setattr(card_ops, "CHANGE_STAGE_TIMEOUT", 5.0)
    monkeypatch.setattr(card_ops, "_change_run", lambda: type("R", (), {"snap": staticmethod(lambda *a, **k: None)})())
    monkeypatch.setattr(card_ops, "change2_layout", lambda img: {"event": False, "area": "A"})
    monkeypatch.setattr(card_ops, "protected_card_ids", lambda: set())
    monkeypatch.setattr(card_ops, "confirm_change_dialog", lambda img, run=None: False)
    monkeypatch.setattr(card_ops, "_tap_change2_confirm", lambda img, event: False)
    monkeypatch.setattr(ui_templates, "tpl", lambda name: type("T", (), {"exists": staticmethod(lambda img: False)})())
    monkeypatch.setattr(card_ops, "device", type("D", (), {"screenshot": staticmethod(lambda: "img"),
                                                           "click": staticmethod(lambda x, y: clicks.append((x, y)))})())  # fmt: skip
    monkeypatch.setattr(deck, "read_card_dialog", lambda img, area, **kw: seq.pop(0) if seq else seq_last[0])
    seq_last = [reads[-1]]
    card_ops._STAGE2_CANCELS.clear()
    return clicks


def test_swapped_twin_is_tapped_and_change_goes_on(monkeypatch):
    first = {"cards": _cards()}
    picked = {"cards": _cards(), "selected": 6, "selected_card": {"card_id": X, "upgrade": 1}, "agree": True}
    again = {"cards": _cards(), "selected": 7, "selected_card": {"card_id": T, "upgrade": 1}, "agree": True}
    clicks = _rig(monkeypatch, [first, picked, again])
    assert card_ops.change_stage2(None, 0, card_id=T) is True
    assert clicks[:2] == [(434, 888), (580, 888)] and card_ops.CHANGE_CANCEL_TAP not in clicks
    assert card_ops.LAST_CHANGED == {"card_id": T, "upgrade": 1}


def test_twin_also_wrong_still_cancels(monkeypatch):
    first = {"cards": _cards()}
    picked = {"cards": _cards(), "selected": 6, "selected_card": {"card_id": X, "upgrade": 1}, "agree": True}
    again = {"cards": _cards(), "selected": 7, "selected_card": {"card_id": X, "upgrade": 1}, "agree": True}
    clicks = _rig(monkeypatch, [first, picked, again])
    assert card_ops.change_stage2(None, 0, card_id=T) is False
    assert clicks[-1] == card_ops.CHANGE_CANCEL_TAP and card_ops._STAGE2_CANCELS[(T, None)] == 1
    assert card_ops.LAST_MISSING == T  # 选错、改点也不对：记成找不到


@pytest.mark.parametrize("twin_card", [None, "p_card-99-xxx"])
def test_no_twin_cancels_like_before(monkeypatch, twin_card):
    cards = _cards()
    cards[1]["card_id"] = twin_card
    first = {"cards": cards}
    picked = {"cards": cards, "selected": 6, "selected_card": {"card_id": X, "upgrade": 1}, "agree": True}
    clicks = _rig(monkeypatch, [first, picked])
    assert card_ops.change_stage2(None, 0, card_id=T) is False
    # 那格认不出（None）时 12-08 0cfd 起会点它看一次详情栏（还是 X）再取消；认成别的卡就不点
    probed = [(580, 888)] if twin_card is None else []
    assert clicks == [(434, 888), *probed, card_ops.CHANGE_CANCEL_TAP]


def test_no_twin_tries_cells_most_like_target(monkeypatch):
    """12-08 第二次续跑：同屏没有另一格认作详情栏那张。按卡图像要换的那张排，试第一格，详情栏核对对了就换。"""
    cards = _cards()
    cards[1]["card_id"] = None  # 真正的 気合十分！ 那格认不出
    first = {"cards": cards}
    picked = {"cards": cards, "selected": 6, "selected_card": {"card_id": X, "upgrade": 1}, "agree": True}
    again = {"cards": cards, "selected": 7, "selected_card": {"card_id": T, "upgrade": 1}, "agree": True}
    clicks = _rig(monkeypatch, [first, picked, again])
    seen = []
    monkeypatch.setattr(card_ops, "rank_by_target_art",
                        lambda img, cs, cid, exclude: seen.append((cid, set(exclude))) or [{**cs[1], "art": 0.61}])  # fmt: skip
    assert card_ops.change_stage2(None, 0, card_id=T) is True
    assert clicks[:2] == [(434, 888), (580, 888)] and card_ops.CHANGE_CANCEL_TAP not in clicks
    assert seen and seen[0][0] == T and 6 in seen[0][1]  # 已经点过的那格不再试


def test_ranked_cells_all_wrong_then_cancel(monkeypatch):
    cards = _cards()
    cards[1]["card_id"] = None
    wrong = {"cards": cards, "selected": 7, "selected_card": {"card_id": X, "upgrade": 1}, "agree": True}
    first = {"cards": cards}
    picked = {"cards": cards, "selected": 6, "selected_card": {"card_id": X, "upgrade": 1}, "agree": True}
    clicks = _rig(monkeypatch, [first, picked, wrong, wrong, wrong])
    monkeypatch.setattr(
        card_ops,
        "rank_by_target_art",
        lambda img, cs, cid, exclude: [{**cs[1], "art": 0.6}, {**cs[2], "art": 0.5}, {**cs[0], "art": 0.4}],
    )
    assert card_ops.change_stage2(None, 0, card_id=T) is False
    assert clicks == [(434, 888), (580, 888), (141, 1034), card_ops.CHANGE_CANCEL_TAP]  # 最多再试 ART_RETRY_MAX 格
