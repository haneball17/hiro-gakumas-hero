"""卡格认卡（deck.match_grid_card，三选一选卡弹窗 / 删卡框 / 牌组卡格共用）：卡面图库票数临界时要用卡图相关核对。

千奈 H.I.F（11-30 20261130-181114-73be 第 338、414 帧）：带「おすすめ」的 R アクティブ卡 積み重ね（act-1_042）大片平涂、
特征点少，又被左侧效果图标 / 费用徽章盖住，DMM 实机帧只有 2–3 票，压在 card_db.MIN_VOTES=3 线上 → 认成 None，
连续两次三选一都没拿到这张火力卡。同一帧卡图相关 0.838、次佳 0.468，差得很开。
積み重ね 那几条的票数 / 相关分照那一帧（缩到 547 宽再放大，模拟 DMM PrintWindow）离线读出来的数；ノンストップ 那几条照 12-04 删卡框；
别的卡的 asset id 是占位。
"""

import numpy as np

STACK = "img_general_skillcard_act-1_042"  # 積み重ね


def _fake_db(monkeypatch, hits, art):
    from hiro import master
    from hiro.vision import card_db, deck

    monkeypatch.setattr(card_db, "query", lambda img: list(hits))
    monkeypatch.setattr(deck, "grid_art_scores", lambda crop: list(art))
    monkeypatch.setattr(master, "card_by_asset", lambda a: a)  # 不依赖主数据：直接返回 asset id


def test_dialog_card_low_votes_uses_art(monkeypatch):
    """票数不到 MIN_VOTES、卡图相关明显领先：认成卡图第一（以前给 None）。"""
    from hiro.vision import card_db
    from hiro.vision.card_select import _dialog_card

    _fake_db(
        monkeypatch,
        [card_db.Hit("img_general_skillcard_act-2_045", 2, 9000.0), card_db.Hit(STACK, 1, 15000.0)],
        [(STACK, 0.838), ("img_general_skillcard_act-3_020", 0.468)],
    )
    assert _dialog_card(np.zeros((120, 120, 3), np.uint8)) == STACK


def test_dialog_card_wrong_three_votes_overridden_by_art(monkeypatch):
    """别的卡刚好 3 票（JPEG 画质下 情熱ターン 3 票）、卡图相关明显是 積み重ね：不能照票数认成别的卡。"""
    from hiro.vision import card_db
    from hiro.vision.card_select import _dialog_card

    _fake_db(
        monkeypatch,
        [card_db.Hit("img_general_skillcard_act-1_015", 3, 9000.0), card_db.Hit(STACK, 2, 15000.0)],
        [(STACK, 0.832), ("img_general_skillcard_act-3_020", 0.455)],
    )
    assert _dialog_card(np.zeros((120, 120, 3), np.uint8)) == STACK


def test_dialog_card_many_votes_trusts_votes(monkeypatch):
    """票数多（≥ GRID_SURE_VOTES 且不并列）照旧采信票数，不被卡图相关带偏。"""
    from hiro.vision import card_db
    from hiro.vision.card_select import _dialog_card

    _fake_db(
        monkeypatch,
        [card_db.Hit("img_general_skillcard_men-2_077", 18, 3000.0), card_db.Hit(STACK, 1, 15000.0)],
        [(STACK, 0.9), ("img_general_skillcard_men-2_077", 0.5)],
    )
    assert _dialog_card(np.zeros((120, 120, 3), np.uint8)) == "img_general_skillcard_men-2_077"


def test_dialog_card_nothing_sure_gives_none(monkeypatch):
    """票数少、卡图第一是另一张、也分不开：两路证据不一致，仍然给 None，不硬猜。
    （12-04 前这条是 STACK 2:0 + 卡图第一也是 STACK 0.50 / 0.45 → None；新规则下这种两路一致的会认出 STACK，见下面 ノンストップ 那条。）"""
    from hiro.vision import card_db
    from hiro.vision.card_select import _dialog_card

    _fake_db(
        monkeypatch,
        [card_db.Hit(STACK, 2, 15000.0)],
        [("img_general_skillcard_act-3_020", 0.50), (STACK, 0.45)],
    )
    assert _dialog_card(np.zeros((120, 120, 3), np.uint8)) is None


NONSTOP = "img_general_skillcard_act-1_073"  # ノンストップ


def test_grid_card_unique_top_votes_agreeing_with_art(monkeypatch):
    """12-04 千奈本战相談删卡框（job 20261204-121857-c04b）：新拿的 ノンストップ+ 没认出来——卡图低纹理（白底淡橙漩涡）、
    框里格子小、效果图标盖着：票数 2:1（唯一最高）、卡图第一也是它但只领先 0.034（0.425 / 0.391），三条路都不过 → None。
    两路独立证据指向同一张、卡图分够 GRID_AGREE_MIN：认。"""
    from hiro.vision import card_db, deck

    _fake_db(
        monkeypatch,
        [card_db.Hit(NONSTOP, 2, 12000.0), card_db.Hit("img_general_skillcard_act-1_015", 1, 14000.0)],
        [(NONSTOP, 0.425), ("img_general_skillcard_act-3_020", 0.391)],
    )
    assert deck.match_grid_card(np.zeros((118, 118, 3), np.uint8)) == NONSTOP
    _fake_db(
        monkeypatch, [card_db.Hit(NONSTOP, 2, 12000.0)], [(NONSTOP, 0.425), ("img_general_skillcard_act-3_020", 0.391)]
    )
    assert deck.match_grid_card(np.zeros((118, 118, 3), np.uint8)) == NONSTOP  # 2:0 也一样


def test_grid_card_tied_votes_or_weak_art_still_none(monkeypatch):
    """放宽只对「票数唯一最高 + 卡图第一同一张 + 卡图 ≥ GRID_AGREE_MIN、领先 ≥ GRID_UNIQUE_MARGIN」：平票、卡图分不够、分不开都照旧给 None。"""
    from hiro.vision import card_db, deck

    other = "img_general_skillcard_act-1_015"
    _fake_db(
        monkeypatch,
        [card_db.Hit(NONSTOP, 2, 12000.0), card_db.Hit(other, 2, 14000.0)],
        [(NONSTOP, 0.425), ("img_general_skillcard_act-3_020", 0.391)],
    )
    assert deck.match_grid_card(np.zeros((118, 118, 3), np.uint8)) is None
    _fake_db(
        monkeypatch,
        [card_db.Hit(NONSTOP, 2, 12000.0), card_db.Hit(other, 1, 14000.0)],
        [(NONSTOP, 0.38), ("img_general_skillcard_act-3_020", 0.36)],
    )
    assert deck.match_grid_card(np.zeros((118, 118, 3), np.uint8)) is None
    _fake_db(
        monkeypatch,
        [card_db.Hit(NONSTOP, 2, 12000.0), card_db.Hit(other, 1, 14000.0)],
        [(NONSTOP, 0.425), ("img_general_skillcard_act-3_020", 0.415)],
    )
    assert deck.match_grid_card(np.zeros((118, 118, 3), np.uint8)) is None  # 卡图完全分不开（差 < GRID_UNIQUE_MARGIN）
