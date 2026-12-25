"""支援卡编成：按排行榜推荐率排，再保证 SP 卡数量（hiro.brain.support_rank，用户 2026-11-27）。"""

from hiro.brain import support_rank as sr
from hiro.brain import support_select as ss

import pytest


def _slot(cid, attr, level=60, sp=()):
    rate = dict.fromkeys(sp, 200)
    return ss.Slot(cid, level, name=cid, attr=attr, sp_rate=rate)


@pytest.fixture
def cards(monkeypatch):
    """库存里的卡：id → Slot（make_slot 直接查这张表，不碰主数据）。"""
    table: dict[str, ss.Slot] = {}

    def make_slot(entry, rental=False):
        s = table.get(entry["support_card_id"])
        if s is None:
            return None
        return ss.Slot(s.card_id, int(entry.get("level") or s.level), rental=rental, name=s.name, attr=s.attr,
                       sp_rate=dict(s.sp_rate))  # fmt: skip

    monkeypatch.setattr(ss, "make_slot", make_slot)
    monkeypatch.setattr(ss, "plan_mismatch", lambda e: None)
    monkeypatch.setattr(ss, "card_value", lambda s, sp: (float(s.level), []))
    monkeypatch.setattr(ss, "formation_value", lambda slots: (0.0, {"Vo": 0.0, "Da": 0.0, "Vi": 0.0}))
    monkeypatch.setattr(ss, "virtual_rentals", list)

    def add(cid, attr, level=60, sp=()):
        table[cid] = _slot(cid, attr, level, sp)
        return {"support_card_id": cid, "level": level}

    return add


def _inv(*entries):
    return {"cards": list(entries), "rentals": []}


def _ids(r):
    return [o["support_card_id"] for o in r["own"]]


def test_ranks_by_share_and_level(cards):
    inv = _inv(cards("s_card-3-0001", "Da"), cards("s_card-3-0002", "Da", level=30), cards("s_card-3-0003", "Vi"),
               cards("s_card-3-0004", "Vo"), cards("s_card-3-0005", "Da"), cards("s_card-3-0006", "Da"))  # fmt: skip
    shares = {
        "s_card-3-0001": 0.9,
        "s_card-3-0002": 0.8,
        "s_card-3-0003": 0.5,
        "s_card-3-0004": 0.3,
        "s_card-3-0005": 0.2,
    }
    r = sr.choose_by_rate(inv, shares, main="Da", sub="Vi", need_main=0, need_sub=0)
    # 0002 推荐率 0.8 但 Lv30 / 60：有效 0.4，排在 0003（0.5）后面；没有推荐率的 0006 排最后，不进前 5
    assert _ids(r) == ["s_card-3-0001", "s_card-3-0003", "s_card-3-0002", "s_card-3-0004", "s_card-3-0005"]
    assert r["method"] == "rate" and not r["swaps"]


def test_swaps_in_sp_cards_until_counts_met(cards):
    inv = _inv(*(cards(f"s_card-3-00{i:02d}", "Da") for i in range(1, 6)),
               cards("s_card-3-0090", "Da", sp=("Da",)), cards("s_card-3-0091", "Da", sp=("Da",)),
               cards("s_card-3-0092", "Vi", sp=("Vi",)))  # fmt: skip
    shares = {f"s_card-3-00{i:02d}": 1 - i / 10 for i in range(1, 6)} | {"s_card-3-0090": 0.05}
    r = sr.choose_by_rate(inv, shares, main="Da", sub="Vi", need_main=2, need_sub=1)
    assert r["sp_cards"]["Da"] == 2 and r["sp_cards"]["Vi"] == 1 and not r["shortages"]
    # 换下的是排名最靠后的非 SP 卡（0005、0004、0003），推荐率高的前两张留着
    assert {"s_card-3-0001", "s_card-3-0002"} <= set(_ids(r))
    assert [w["out_id"] for w in r["swaps"]] == ["s_card-3-0005", "s_card-3-0004", "s_card-3-0003"]
    assert all(o["swapped_in"] == (o["support_card_id"] in ("s_card-3-0090", "s_card-3-0091", "s_card-3-0092"))
               for o in r["own"])  # fmt: skip


def test_all_attribute_sp_counts_for_both(cards):
    """全属性 SP（例如「我们也要继续成长啊！」）主、副属性各算一张。"""
    inv = _inv(cards("s_card-3-0001", "Da", sp=("Vo", "Da", "Vi")), cards("s_card-3-0002", "Da", sp=("Da",)),
               *(cards(f"s_card-3-00{i:02d}", "Vo") for i in range(3, 8)))  # fmt: skip
    shares = {
        "s_card-3-0001": 0.9,
        "s_card-3-0002": 0.8,
        "s_card-3-0003": 0.7,
        "s_card-3-0004": 0.6,
        "s_card-3-0005": 0.5,
    }
    r = sr.choose_by_rate(inv, shares, main="Da", sub="Vi", need_main=2, need_sub=1)
    assert r["sp_cards"]["Da"] == 2 and r["sp_cards"]["Vi"] == 1 and not r["swaps"]


def test_fixing_sub_never_breaks_main(cards):
    """补副属性 SP 时，不能把刚凑够的主属性 SP 卡换下去。"""
    inv = _inv(cards("s_card-3-0001", "Da", sp=("Da",)), cards("s_card-3-0002", "Da", sp=("Da",)),
               cards("s_card-3-0003", "Da"), cards("s_card-3-0004", "Da"), cards("s_card-3-0005", "Da"),
               cards("s_card-3-0006", "Vi", sp=("Vi",)))  # fmt: skip
    shares = {f"s_card-3-000{i}": 1 - i / 10 for i in range(1, 6)}
    r = sr.choose_by_rate(inv, shares, main="Da", sub="Vi", need_main=2, need_sub=1)
    assert r["sp_cards"] == {"Vo": 0, "Da": 2, "Vi": 1}
    assert r["swaps"][0]["out_id"] == "s_card-3-0005"


def test_shortage_is_reported(cards):
    inv = _inv(*(cards(f"s_card-3-000{i}", "Da") for i in range(1, 7)), cards("s_card-3-0090", "Da", sp=("Da",)))
    r = sr.choose_by_rate(inv, {"s_card-3-0001": 0.5}, main="Da", sub="Vi", need_main=2, need_sub=1)
    assert r["sp_cards"]["Da"] == 1
    assert any("Da SP 卡只有 1 张" in s for s in r["shortages"]) and any("Vi SP" in s for s in r["shortages"])


def test_ranking_shares_ignores_in_run_guide_switches(monkeypatch):
    """排行榜是数据：出编成方案时不看 HIRO_HIF_GUIDES / HIRO_GUIDES_HIRO（那两个管培育里按攻略做决定）。"""
    from hiro.brain import guides

    monkeypatch.delenv("HIRO_HIF_GUIDES", raising=False)
    monkeypatch.delenv("HIRO_GUIDES_HIRO", raising=False)
    monkeypatch.delenv("HIRO_PLAN_GUIDES", raising=False)
    monkeypatch.setattr(guides, "enabled", lambda: True)
    monkeypatch.setattr(guides, "idol_traits", lambda idol: (None, None))
    entry = guides.Entry({"id": "stat.hif.x", "kind": "stat", "scope": {"mode": "hif", "idol_card": guides.HIRO_IDOL},
                          "decision": "formation.support", "evidence": [{"kind": "ranking", "n": 100}],
                          "content": {"prefer": [{"id": "s_card-3-0079", "stat": {"share": 0.92}}]}})  # fmt: skip
    monkeypatch.setattr(guides, "entries", lambda mode: (entry,))
    shares, src = sr.ranking_shares("hif", None, guides.HIRO_IDOL)
    assert shares == {"s_card-3-0079": 0.92} and "这张偶像卡" in src
    monkeypatch.setenv("HIRO_PLAN_GUIDES", "0")
    assert sr.ranking_shares("hif", None, guides.HIRO_IDOL) == ({}, "")


def test_no_endless_swap_between_same_attr_sp(cards):
    """自检：前 5 张全是 SP 卡、主属性 SP 还差时，不能把同属性的 SP 卡换来换去（原来会死循环）。"""
    inv = _inv(cards("s_card-3-0001", "Vi", sp=("Vi",)), cards("s_card-3-0002", "Vi", sp=("Vi",)),
               cards("s_card-3-0003", "Vi", sp=("Vi",)), cards("s_card-3-0004", "Vo", sp=("Vo",)),
               cards("s_card-3-0005", "Da", sp=("Da",)), cards("s_card-3-0006", "Vo", sp=("Vo",)),
               cards("s_card-3-0007", "Vo", sp=("Vo",)))  # fmt: skip
    shares = {f"s_card-3-000{i}": 1 - i / 10 for i in range(1, 6)}
    r = sr.choose_by_rate(inv, shares, main="Vo", sub="Da", need_main=3, need_sub=1)
    assert r["sp_cards"]["Vo"] == 3 and r["sp_cards"]["Da"] == 1
    assert all(w["out_id"] in ("s_card-3-0001", "s_card-3-0002", "s_card-3-0003") for w in r["swaps"])


def test_impossible_demand_reports_shortage(cards):
    """主 4 + 副 3 超过 5 张、又没有全属性 SP：能凑多少凑多少，不够写进说明，不卡住。"""
    inv = _inv(*(cards(f"s_card-3-000{i}", "Vo", sp=("Vo",)) for i in range(1, 6)),
               *(cards(f"s_card-3-001{i}", "Da", sp=("Da",)) for i in range(1, 4)))  # fmt: skip
    r = sr.choose_by_rate(inv, {}, main="Vo", sub="Da", need_main=4, need_sub=3)
    assert r["sp_cards"]["Vo"] == 4 and r["sp_cards"]["Da"] == 1 and r["shortages"]


def test_reachable_level_uses_break_cap(monkeypatch):
    """用户 11-27：40 级以前很好升，难的是要重复卡的突破。按现在突破次数对应的等级上限算，不按现在的等级。"""
    import hiro.state.context as ctx

    rows = [{"rank": r, "levelLimit": lv} for r, lv in (("SupportCardLevelLimitRank_Unknown", 40),
            ("SupportCardLevelLimitRank__1", 45), ("SupportCardLevelLimitRank__2", 50),
            ("SupportCardLevelLimitRank__3", 55), ("SupportCardLevelLimitRank__4", 60))]  # fmt: skip

    class Cat:
        def one(self, table, cid):
            return {"supportCardLevelLimitId": "lim"}

        def by_id(self, table, lid):
            return rows

    monkeypatch.setattr(ctx, "catalog", lambda: Cat())
    assert sr.reachable_level({"support_card_id": "s_card-3-0001", "level": 1, "breaks": 0}) == 40
    assert sr.reachable_level({"support_card_id": "s_card-3-0001", "level": 1, "breaks": 4}) == 60
    assert sr.reachable_level({"support_card_id": "s_card-3-0001", "level": 52, "breaks": 2}) == 52
    assert sr.reachable_level({"support_card_id": "s_card-3-0001", "level": 1}) == 1  # 没记突破次数：按现在的等级


def test_plan_writes_current_level_and_ranks_by_reachable(cards, monkeypatch):
    """11-28 review：选卡按不用重复卡能升到的等级排，但写进方案的 level 是现在的等级（考试搜索、租借估价把它当真实等级），
    能升到的等级另记 level_reach。"""
    monkeypatch.setattr(
        sr, "reachable_level", lambda e: 60 if e["support_card_id"] == "s_card-3-0002" else int(e["level"])
    )
    inv = _inv(cards("s_card-3-0001", "Da", level=60), cards("s_card-3-0002", "Da", level=1))
    r = sr.choose_by_rate(
        inv, {"s_card-3-0001": 0.5, "s_card-3-0002": 0.9}, main="Da", sub="Vi", need_main=0, need_sub=0
    )
    assert _ids(r)[0] == "s_card-3-0002"  # 按能升到的 60 级排：推荐率 0.9 在前
    own = {o["support_card_id"]: o for o in r["own"]}
    assert own["s_card-3-0002"]["level"] == 1 and own["s_card-3-0002"]["level_reach"] == 60
    assert own["s_card-3-0002"]["level_now"] == 1 and own["s_card-3-0001"]["level"] == 60


def test_tries_next_candidate_when_first_cannot_swap_in(cards):
    """主 4 / 副 2：前 5 张是 4 张主属性 SP + 1 张副属性 SP。排第 6 的副属性 SP 换谁都会让主属性不够，
    排第 7 的全属性 SP 换下一张主属性 SP 就两边都够（CodeRabbit #214）。"""
    inv = _inv(*(cards(f"s_card-3-000{i}", "Da", sp=("Da",)) for i in range(1, 5)), cards("s_card-3-0005", "Vi", sp=("Vi",)),
               cards("s_card-3-0006", "Vi", sp=("Vi",)), cards("s_card-3-0007", "Vo", sp=("Vo", "Da", "Vi")))  # fmt: skip
    shares = {f"s_card-3-000{i}": 1 - i / 10 for i in range(1, 8)}
    r = sr.choose_by_rate(inv, shares, main="Da", sub="Vi", need_main=4, need_sub=2)
    assert r["sp_cards"]["Da"] == 4 and r["sp_cards"]["Vi"] == 2 and not r["shortages"]
    assert [w["in_id"] for w in r["swaps"]] == ["s_card-3-0007"]


def _reach60(monkeypatch, *low_ids):
    """low_ids 这几张卡不用重复卡能升到 60（现在等级低），其余按现在等级。"""
    monkeypatch.setattr(sr, "reachable_level", lambda e: 60 if e["support_card_id"] in low_ids else int(e["level"]))


def test_default_levels_is_reach_and_unchanged(cards, monkeypatch):
    """N278 PR 2：缺省 levels="reach"，和不给参数的输出逐字节一样（按能升到的等级排、补 SP 不看等级）。"""
    import json

    _reach60(monkeypatch, "s_card-3-0002", "s_card-3-0090")
    inv = _inv(cards("s_card-3-0001", "Da", level=60), cards("s_card-3-0002", "Da", level=1),
               *(cards(f"s_card-3-001{i}", "Da") for i in range(1, 5)),
               cards("s_card-3-0090", "Da", level=1, sp=("Da",)))  # fmt: skip
    shares = {"s_card-3-0001": 0.5, "s_card-3-0002": 0.9, "s_card-3-0090": 0.01}
    kw = {"main": "Da", "sub": "Vi", "need_main": 1, "need_sub": 0}
    default = sr.choose_by_rate(inv, shares, **kw)
    reach = sr.choose_by_rate(inv, shares, levels="reach", **kw)
    assert json.dumps(default, ensure_ascii=False, sort_keys=True) == json.dumps(
        reach, ensure_ascii=False, sort_keys=True
    )
    assert "levels" not in default  # 旧方案的字段不变
    assert _ids(default)[0] == "s_card-3-0002"  # 按能升到的 60 级排
    assert "s_card-3-0090" in _ids(default) and not default["shortages"]  # 补 SP 不看等级：Lv1 的 SP 卡照样换上


def test_now_ranks_by_current_level(cards, monkeypatch):
    """levels="now"（玩家选了不升级）：按现在的等级排，Lv1 / 能升到 60 的卡不排第一；level_reach 照写。"""
    _reach60(monkeypatch, "s_card-3-0002")
    inv = _inv(cards("s_card-3-0001", "Da", level=60), cards("s_card-3-0002", "Da", level=1))
    r = sr.choose_by_rate(
        inv, {"s_card-3-0001": 0.5, "s_card-3-0002": 0.9}, main="Da", sub="Vi", need_main=0, need_sub=0, levels="now"
    )
    assert _ids(r) == ["s_card-3-0001", "s_card-3-0002"]
    own = {o["support_card_id"]: o for o in r["own"]}
    assert own["s_card-3-0002"]["level"] == 1 and own["s_card-3-0002"]["level_reach"] == 60
    assert own["s_card-3-0002"]["share_eff"] == round(0.9 * 1 / 60, 4)  # 推荐率按现在的等级折算


def test_now_sp_fill_skips_low_level_cards(cards, monkeypatch):
    """levels="now" 补 SP：现在等级 < 满级 × LOW_LEVEL 的 SP 卡不换上（用户 12-10 定），凑不够写进 shortages、照样出方案。"""
    _reach60(monkeypatch, "s_card-3-0090")
    inv = _inv(*(cards(f"s_card-3-000{i}", "Da") for i in range(1, 7)),
               cards("s_card-3-0090", "Da", level=1, sp=("Da",)),
               cards("s_card-3-0091", "Da", level=45, sp=("Da",)))  # fmt: skip
    shares = {f"s_card-3-000{i}": 1 - i / 10 for i in range(1, 7)} | {"s_card-3-0090": 0.05}
    r = sr.choose_by_rate(inv, shares, main="Da", sub="Vi", need_main=2, need_sub=0, levels="now")
    # Lv45 = 60 × 0.75，不算低，换得上；Lv1 那张排除
    assert "s_card-3-0091" in _ids(r) and "s_card-3-0090" not in _ids(r)
    assert r["sp_cards"]["Da"] == 1 and len(r["own"]) == 5
    assert any("Da SP 卡只有 1 张" in s and "等级低" in s and "s_card-3-0090" in s for s in r["shortages"])
    # 同一份库存按能升到的等级：Lv1 那张照样换上，不缺
    reach = sr.choose_by_rate(inv, shares, main="Da", sub="Vi", need_main=2, need_sub=0)
    assert {"s_card-3-0090", "s_card-3-0091"} <= set(_ids(reach)) and not reach["shortages"]


def test_bad_levels_rejected(cards):
    with pytest.raises(ValueError):
        sr.choose_by_rate(_inv(cards("s_card-3-0001", "Da")), {}, main="Da", sub="Vi", levels="full")


def test_summarize_carries_levels():
    from hiro.cli.cmd_plan import summarize

    assert summarize({"support": {"method": "rate", "levels": "now"}})["support"]["levels"] == "now"
    assert summarize({"support": {"method": "rate"}})["support"]["levels"] == "reach"  # 旧方案 / 缺省：按能升到的等级


def test_reach_sp_fill_keeps_capped_low_level_card(cards, monkeypatch):
    """reach（缺省）补 SP 不看等级：Lv40 / 当前上限 40 的 SSR SP 卡（能升到的等级也 < 满级 × 0.75）照样换上，不缺。
    钉住「低等级过滤只在 now 时生效」（review：只比缺省 == 显式 reach 抓不到 reach 也被过滤）。"""
    _reach60(monkeypatch)  # 都按现在等级：0090 能升到的也是 40
    inv = _inv(
        *(cards(f"s_card-3-000{i}", "Da") for i in range(1, 7)), cards("s_card-3-0090", "Da", level=40, sp=("Da",))
    )
    shares = {f"s_card-3-000{i}": 1 - i / 10 for i in range(1, 7)}
    r = sr.choose_by_rate(inv, shares, main="Da", sub="Vi", need_main=1, need_sub=0)
    assert "s_card-3-0090" in _ids(r) and not r["shortages"]


def test_now_sp_fill_keeps_capped_low_level_card(cards, monkeypatch):
    """now 补 SP 只排除「低、而且还能靠 Pt 升」的卡（玩家选了不升级才低的）；已到当前上限的低等级卡（升级也没用）
    和 reach 一样照样换上（90c9da8 12-10 ruling：「不升级」只影响能升的卡，不让 now 比缺省更严）。"""
    _reach60(monkeypatch, "s_card-3-0090")
    inv = _inv(*(cards(f"s_card-3-000{i}", "Da") for i in range(1, 7)),
               cards("s_card-3-0090", "Da", level=1, sp=("Da",)),
               cards("s_card-3-0091", "Da", level=40, sp=("Da",)))  # fmt: skip
    shares = {f"s_card-3-000{i}": 1 - i / 10 for i in range(1, 7)}
    r = sr.choose_by_rate(inv, shares, main="Da", sub="Vi", need_main=1, need_sub=0, levels="now")
    assert "s_card-3-0090" not in _ids(r) and "s_card-3-0091" in _ids(r)
    assert not r["shortages"]


def test_now_shortage_text_says_upgradable_level(cards, monkeypatch):
    """now 补 SP 凑不够时，缺卡说明写被排除的卡能升到几级，不写「没升级」。"""
    _reach60(monkeypatch, "s_card-3-0090")
    inv = _inv(*(cards(f"s_card-3-000{i}", "Da") for i in range(1, 7)),
               cards("s_card-3-0090", "Da", level=1, sp=("Da",)))  # fmt: skip
    shares = {f"s_card-3-000{i}": 1 - i / 10 for i in range(1, 7)}
    r = sr.choose_by_rate(inv, shares, main="Da", sub="Vi", need_main=1, need_sub=0, levels="now")
    assert "s_card-3-0090" not in _ids(r)
    (msg,) = r["shortages"]
    assert "没升级" not in msg and "s_card-3-0090（Lv1，能升到 60）" in msg


def test_summarize_levels_only_for_rate():
    """估值选法本来就按现在等级算，没有 reach / now 之分：levels 给 None，不报成 reach。"""
    from hiro.cli.cmd_plan import summarize

    assert summarize({"support": {"method": "value"}})["support"]["levels"] is None
    assert summarize({"support": {"own": []}})["support"]["levels"] is None


def test_summarize_carries_upgrade(monkeypatch):
    """N278：方案摘要带出要先升级的自有卡和合计 Pt（界面编成页、agent 用；support_upgrade.upgrade_items）。"""
    import hiro.state.context as ctx
    from hiro.brain import support_upgrade as su
    from hiro.cli import cmd_plan

    def no_master():
        raise RuntimeError("没有主数据")

    monkeypatch.setattr(ctx, "catalog", no_master)  # 稀有度按卡号认
    monkeypatch.setattr(su, "cost", lambda cid, now, target: {"s_card-3-0001": 207_700}.get(cid))
    own = [{"support_card_id": "s_card-3-0001", "name": "A", "level": 1, "level_now": 1, "level_reach": 60},
           {"support_card_id": "s_card-3-0002", "name": "B", "level": 60, "level_now": 60, "level_reach": 60}]  # fmt: skip
    s = cmd_plan.summarize({"support": {"method": "rate", "own": own}, "memory": {}})["support"]
    assert s["upgrade"] == [{"support_card_id": "s_card-3-0001", "name": "A", "rarity": "SSR", "level_now": 1,
                             "level_target": 60, "pt": 207_700}]  # fmt: skip
    assert s["upgrade_pt"] == 207_700
    s = cmd_plan.summarize({"support": {"own": own[1:]}, "memory": {}})["support"]
    assert s["upgrade"] == [] and s["upgrade_pt"] == 0
