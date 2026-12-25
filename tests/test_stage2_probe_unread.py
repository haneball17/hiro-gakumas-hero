"""12-08 Windows DMM H.I.F 第四次续跑 0cfd：要换的 気合十分！ 那格卡图认不出（None），卡图相似度也够不上 0.40：
选错后 #465 / #466 都没格子可试，没选错时「卡格里没找到」直接取消，绕回阶段 1、看门狗停机。
现在认不出的格子按离点过那格的远近挨个点、详情栏核对，对了才换（点格子只是选中，「チェンジ」前不生效）。"""

from hiro.produce import card_ops
from tests.test_stage2_twin_retry import T, X, _cards, _rig


def _row():
    # 同一行：格子 10 落ち着きの基本、格子 11 认不出（其实是 気合十分！），格子 8 仕切り直し
    return [{"index": 8, "card_id": "p_card-00-men-3_005", "upgrade": 1, "name": "仕切り直し", "center": [141, 888]},
            {"index": 10, "card_id": X, "upgrade": 1, "name": "落ち着きの基本", "center": [434, 888]},
            {"index": 11, "card_id": None, "upgrade": None, "name": None, "center": [580, 888]},
            {"index": 3, "card_id": None, "upgrade": None, "name": None, "center": [580, 300]}]  # fmt: skip


def test_unread_cells_nearest_first_and_excluded():
    got = card_ops.unread_cells(_row(), exclude={3}, near=[434, 888])
    assert [c["index"] for c in got] == [11]
    got = card_ops.unread_cells(_row(), exclude=set(), near=[580, 880])
    assert [c["index"] for c in got] == [11, 3]


def test_target_not_in_grid_probes_unread_cell(monkeypatch):
    """0cfd 第 2、3 次：卡格里没有认作 気合十分！ 的格子。点认不出的那格，详情栏是 気合十分！ 就换。"""
    cards = _row()
    first = {"cards": cards}
    probe = {"cards": cards, "selected": 11, "selected_card": {"card_id": T, "upgrade": 1}, "agree": True}
    picked = {"cards": cards, "selected": 11, "selected_card": {"card_id": T, "upgrade": 1}, "agree": True}
    clicks = _rig(monkeypatch, [first, probe, picked])
    monkeypatch.setattr(card_ops, "guess_unread_target", lambda *a, **k: None)
    monkeypatch.setattr("hiro.vision.deck.dialog_scroll", lambda img, area: {"scrollable": False})
    assert card_ops.change_stage2(None, 0, card_id=T) is True
    assert clicks[:2] == [(580, 888), (580, 888)] and card_ops.CHANGE_CANCEL_TAP not in clicks
    assert card_ops.LAST_CHANGED == {"card_id": T, "upgrade": 1} and card_ops.LAST_MISSING is None


def test_target_not_in_grid_probes_all_wrong_cancels(monkeypatch):
    cards = _row()
    first = {"cards": cards}
    wrong = {"cards": cards, "selected": 11, "selected_card": {"card_id": X, "upgrade": 1}, "agree": True}
    clicks = _rig(monkeypatch, [first, wrong, wrong])
    monkeypatch.setattr(card_ops, "guess_unread_target", lambda *a, **k: None)
    monkeypatch.setattr("hiro.vision.deck.dialog_scroll", lambda img, area: {"scrollable": False})
    assert card_ops.change_stage2(None, 0, card_id=T) is False
    assert clicks == [(580, 888), (580, 300), card_ops.CHANGE_CANCEL_TAP]
    assert card_ops._STAGE2_CANCELS[(T, None)] == 1
    assert card_ops.LAST_MISSING == T  # 调用方（hif）据此不再选它


def test_wrong_pick_without_twin_or_art_probes_unread(monkeypatch):
    """0cfd 第 1、4 次：点认作 気合十分！ 的那格、详情栏是 落ち着きの基本+；没有认反的另一格、卡图排不出格子。
    改点认不出的那格，详情栏核对对了就换。"""
    cards = _cards()
    cards[1]["card_id"] = None
    first = {"cards": cards}
    picked = {"cards": cards, "selected": 6, "selected_card": {"card_id": X, "upgrade": 1}, "agree": True}
    again = {"cards": cards, "selected": 7, "selected_card": {"card_id": T, "upgrade": 1}, "agree": True}
    clicks = _rig(monkeypatch, [first, picked, again])
    monkeypatch.setattr(card_ops, "rank_by_target_art", lambda *a, **k: [])
    assert card_ops.change_stage2(None, 0, card_id=T) is True
    assert clicks[:2] == [(434, 888), (580, 888)] and card_ops.CHANGE_CANCEL_TAP not in clicks


def test_upgrade_only_mismatch_not_marked_missing(monkeypatch):
    """12-08 review：同名卡在屏上、只是没有要的强化次数（或详情栏只差强化）——不记 LAST_MISSING，留给「改换强化最低的那张」兜底。"""
    cards = [{"index": 0, "card_id": X, "upgrade": 1, "name": "落ち着きの基本", "center": [141, 888]},
             {"index": 1, "card_id": X, "upgrade": 1, "name": "落ち着きの基本", "center": [434, 888]}]  # fmt: skip
    clicks = _rig(monkeypatch, [{"cards": cards}])
    assert card_ops.change_stage2(None, 0, card_id=X, remove_upgrade=0) is False
    assert clicks == [card_ops.CHANGE_CANCEL_TAP] and card_ops.LAST_MISSING is None
    first = {"cards": cards}
    picked = {"cards": cards, "selected": 0, "selected_card": {"card_id": X, "upgrade": 0}, "agree": True}
    clicks = _rig(monkeypatch, [first, picked])
    monkeypatch.setattr(card_ops, "rank_by_target_art", lambda *a, **k: [])
    assert card_ops.change_stage2(None, 0, card_id=X, remove_index=0, remove_upgrade=1) is False
    assert card_ops.LAST_MISSING is None
