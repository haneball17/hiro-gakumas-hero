"""N187（12-03 Windows 倉本千奈 H.I.F 选拔）：牌组一览把 Legend 卡「エキスパート」（p_card-03-men-100_015，主数据只有 +0 一档）
读成 upgrade=1（红色「+」检测误判），之后每次 deck_summary 调 catalog().card(id, 1) 都 KeyError，选卡 / 选饮料决策器一路走兜底。
源头：牌组一览读到的强化档在主数据里不存在就记成 0；catalog.card 精确档查不到时退回同 id 已有的档。"""

import sqlite3

import pytest

pytestmark = pytest.mark.synthetic


def _db():
    db = sqlite3.connect(":memory:")
    db.execute('CREATE TABLE "ProduceCard" (id TEXT, upgradeCount INTEGER, name TEXT)')
    db.executemany(
        'INSERT INTO "ProduceCard" VALUES (?, ?, ?)',
        [
            ("p_card-03-men-100_015", 0, "エキスパート"),
            ("p_card-01-act-1_001", 0, "アピールの基本"),
            ("p_card-01-act-1_001", 1, "アピールの基本+"),
        ],
    )
    return db


def test_card_stays_strict_and_card_nearest_falls_back(monkeypatch):
    """card() 照旧精确（强化 / 换卡决策靠 KeyError 判断能不能强化，CodeRabbit #341）；摘要用的 card_nearest 才退回已有档。"""
    from hiro.state import catalog as m

    monkeypatch.setattr(m, "_sim_catalog", lambda: None)
    c = m.Catalog(_db())
    with pytest.raises(KeyError):
        c.card("p_card-03-men-100_015", 1)
    assert c.card_nearest("p_card-03-men-100_015", 1)["upgradeCount"] == 0  # 没有 +1：退回 +0
    assert c.card_nearest("p_card-01-act-1_001", 1)["name"] == "アピールの基本+"  # 有 +1：照旧精确
    assert c.card_nearest("p_card-01-act-1_001", 2)["upgradeCount"] == 1  # 要 +2：退回不超过它的最高档
    with pytest.raises(KeyError):
        c.card_nearest("p_card-xx-none", 0)  # id 本身不存在：照旧报错


def test_clamp_on_production_path(monkeypatch):
    """不替换存在性检查：走 card_version → master.card → catalog 的真实路径，只有 +0 的卡读成 +1 时记成 0（CodeRabbit #341）。"""
    from hiro import master
    from hiro.state import catalog as m
    from hiro.vision import cards, deck

    monkeypatch.setattr(m, "_sim_catalog", lambda: None)
    cat = m.Catalog(_db())
    monkeypatch.setattr(master, "rows", lambda sql, *a: [])  # game.db 查不到：走 catalog 退路
    monkeypatch.setattr(master, "catalog", lambda: cat, raising=False)
    monkeypatch.setattr(m, "catalog", lambda: cat)
    cards.card_version.cache_clear()
    try:
        assert deck._clamp_upgrade("p_card-03-men-100_015", 1) == 0
    finally:
        cards.card_version.cache_clear()


def test_deck_reader_clamps_upgrade_that_does_not_exist(monkeypatch):
    from hiro.vision import deck

    versions = {("p_card-03-men-100_015", 0), ("p_card-01-act-1_001", 0), ("p_card-01-act-1_001", 1)}
    monkeypatch.setattr(deck, "_has_version", lambda cid, up: (cid, up) in versions)
    assert deck._clamp_upgrade("p_card-03-men-100_015", 1) == 0
    assert deck._clamp_upgrade("p_card-01-act-1_001", 1) == 1
    assert deck._clamp_upgrade("p_card-01-act-1_001", None) is None  # 看不清的照旧交给后面补
    assert deck._clamp_upgrade("p_card-03-men-100_015", 0) == 0
