"""支援卡升级消耗（hiro.brain.support_upgrade，N278 PR 1）：方案里自有卡现在等级 < 不用重复卡能升到的等级时，
算出升到 level_reach 要多少支援卡强化 Pt（主数据 SupportCardLevel.totalExp 的差值；用户 12-10：拉满 = 当前突破上限，只花 Pt）。"""

from hiro.brain import support_upgrade as su

import pytest

# 假主数据：只放测试要用的几级（真表见 test_real_master_costs）
LEVELS = {
    "support_card_level-1-001": {1: 0, 2: 32, 20: 6080},
    "support_card_level-2-001": {1: 0, 2: 48, 30: 21600},
    "support_card_level-3-001": {1: 0, 2: 64, 40: 75900, 60: 207700},
}
CARDS = {
    "s_card-1-0001": ("SupportCardRarity_R", "support_card_level-1-001"),
    "s_card-2-0001": ("SupportCardRarity_Sr", "support_card_level-2-001"),
    "s_card-3-0001": ("SupportCardRarity_Ssr", "support_card_level-3-001"),
    "s_card-3-0002": ("SupportCardRarity_Ssr", "support_card_level-3-001"),
    "s_card-9-0001": ("SupportCardRarity_Ur", "support_card_level-9-001"),  # 主数据里没有这张等级表
}


class FakeCatalog:
    def one(self, table, key):
        assert table == "SupportCard"
        if key not in CARDS:
            raise KeyError(f"{table}:{key} 找到 0 行")
        rarity, lid = CARDS[key]
        return {"id": key, "name": f"卡{key[-4:]}", "rarity": rarity, "supportCardLevelId": lid}

    def by_id(self, table, key):
        assert table == "SupportCardLevel"
        return [{"id": key, "level": lv, "totalExp": exp} for lv, exp in LEVELS.get(key, {}).items()]


@pytest.fixture
def fake_master(monkeypatch):
    import hiro.state.context as ctx

    monkeypatch.setattr(ctx, "catalog", lambda: FakeCatalog())


def test_exp_table(fake_master):
    assert su.exp_table("support_card_level-2-001") == {1: 0, 2: 48, 30: 21600}
    assert su.exp_table("support_card_level-9-001") == {}


def test_cost_is_total_exp_difference(fake_master):
    assert su.cost("s_card-2-0001", 1, 2) == 48
    assert su.cost("s_card-3-0001", 1, 60) == 207_700
    assert su.cost("s_card-1-0001", 1, 20) == 6_080
    assert su.cost("s_card-3-0001", 40, 60) == 207_700 - 75_900
    assert su.cost("s_card-3-0001", 60, 60) == 0


def test_cost_unknown_returns_none(fake_master):
    assert su.cost("s_card-4-9999", 1, 40) is None  # 主数据没有这张卡
    assert su.cost("s_card-9-0001", 1, 40) is None  # 查不到这个稀有度的等级表
    assert su.cost("s_card-3-0001", 1, 55) is None  # 等级表里没有目标等级


def test_card_name(fake_master):
    """N278 PR 5：长按打开的详情页拿主数据卡名核对；查不到给 None。"""
    assert su.card_name("s_card-3-0001") == "卡0001"
    assert su.card_name("s_card-4-9999") is None


def test_cost_without_master_returns_none(monkeypatch):
    import hiro.state.context as ctx

    def boom():
        raise RuntimeError("没有主数据")

    monkeypatch.setattr(ctx, "catalog", boom)
    assert su.cost("s_card-3-0001", 1, 60) is None
    assert su.card_name("s_card-3-0001") is None


def _own(cid, name, now, reach, **kw):
    return {
        "support_card_id": cid,
        "name": name,
        "attr": "Da",
        "level": now,
        "level_now": now,
        "level_reach": reach,
        **kw,
    }


def test_upgrade_items_only_own_cards_below_reach(fake_master):
    sup = {
        "method": "rate",
        "own": [
            _own("s_card-3-0001", "SSR 卡", 1, 60),
            _own("s_card-2-0001", "SR 卡", 1, 2),
            _own("s_card-3-0002", "满级卡", 60, 60),  # 已到上限：不升
            {"support_card_id": "s_card-1-0001", "name": "旧方案", "level": 20},  # 旧方案没有 level_reach：不算
            _own("s_card-1-0001", "混进 own 的租借", 1, 20, rental=True),  # 租借不是自己的卡：不算
        ],
        # 租借、缺的卡都不算
        "rental": {"support_card_id": "s_card-1-0001", "name": "租借", "level": 1, "rental": True},
        "missing": [{"id": "s_card-1-0001", "name": "缺的卡", "have": 1, "reach": 20, "full": 40}],
    }
    items = su.upgrade_items(sup)
    assert items == [
        {"support_card_id": "s_card-3-0001", "name": "SSR 卡", "rarity": "SSR", "level_now": 1, "level_target": 60,
         "pt": 207_700},
        {"support_card_id": "s_card-2-0001", "name": "SR 卡", "rarity": "SR", "level_now": 1, "level_target": 2, "pt": 48},
    ]  # fmt: skip
    assert su.total_pt(items) == 207_748


def test_upgrade_items_unknown_cost_keeps_card(fake_master):
    """消耗查不到也要列出来（要升级这件事是真的），pt 给 None，合计也给 None（不写一个偏小的数）。"""
    items = su.upgrade_items({"own": [_own("s_card-9-0001", "新卡", 1, 40), _own("s_card-2-0001", "SR 卡", 1, 2)]})
    assert [(i["support_card_id"], i["rarity"], i["pt"]) for i in items] == [
        ("s_card-9-0001", "UR", None),
        ("s_card-2-0001", "SR", 48),
    ]
    assert su.total_pt(items) is None
    assert su.total_pt([]) == 0


def test_upgrade_items_empty_plan(fake_master):
    assert su.upgrade_items({}) == []
    assert su.upgrade_items({"error": "库存为空"}) == []
    assert su.upgrade_items(None) == []


def _report_plan(own):
    return {
        "idol": {"name": "篠澤広", "idol_card_id": "i_card-shro-3-007", "plan": "ProducePlanType_Plan2"},
        "profile": "yaruki",
        "main_attr": "Da",
        "support": {"method": "rate", "own": own, "value": 0, "counts": {}, "sp_need": {}, "sp_cards": {}},
        "memory": {"chosen": [], "method": "rate"},
    }


def test_report_shows_pt(fake_master):
    from hiro.brain import formation_plan as fp

    text = fp.format_report(
        _report_plan(
            [_own("s_card-3-0001", "SSR 卡", 1, 60, share=0.5), _own("s_card-2-0001", "SR 卡", 1, 2, share=0.4)]
        )
    )
    assert "Lv1（能升到 60，约 207,700 Pt，先升级）" in text
    assert "Lv1（能升到 2，约 48 Pt，先升级）" in text
    assert "先升级的卡合计约 207,748 Pt" in text


def test_report_unknown_pt(fake_master):
    from hiro.brain import formation_plan as fp

    text = fp.format_report(_report_plan([_own("s_card-9-0001", "新卡", 1, 40, share=0.5)]))
    assert "Lv1（能升到 40，先升级）" in text and "合计" not in text


@pytest.mark.master  # 真主数据 game.db 的 SupportCardLevel：CI 没有主数据时跳过
def test_real_master_costs():
    assert su.cost("s_card-2-0001", 1, 2) == 48
    assert su.cost("s_card-3-0001", 1, 60) == 207_700
    assert su.cost("s_card-1-0001", 1, 20) == 6_080
    sup = {"own": [_own("s_card-3-0001", "x", 1, 60), _own("s_card-1-0001", "y", 1, 20)]}
    items = su.upgrade_items(sup)
    assert [(i["rarity"], i["pt"]) for i in items] == [("SSR", 207_700), ("R", 6_080)]
    assert su.card_name("s_card-3-0079") == "やっと見つけたぞ！"  # 12-10 实机详情页右上角就是这个名字
