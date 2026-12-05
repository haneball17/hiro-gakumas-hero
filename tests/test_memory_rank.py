"""回忆编成按排行榜使用率排（用户 12-01：和支援卡一样按前 100 的使用率；千奈 H.I.F 两把选拔①都缺打分卡）。

千奈（全力型）以前按借来的强气表（いおん）选成 巻き返し / フルスロットル / 仕切り直し / アイドルになります，全是メンタル卡；
前 100 名带的是 羽ばたけ！95% / 積み重ね 87% / 全身全霊 83% / 仕切り直し 65%：打分卡靠回忆带进来。"""

from hiro.brain import formation_plan as fp
from hiro.brain import guides
from hiro.brain.formation import missing_memories, select_memories
from hiro.state.context import catalog

import pytest

CHINA = "i_card-kcna-3-019"
PLAN3 = "ProducePlanType_Plan3"
MAKIKAESHI, FULL_THROTTLE = "p_card-03-men-1_050", "p_card-03-men-2_112"
SHIKIRI, IDOL_NI = "p_card-00-men-3_005", "p_card-03-men-3_058"
TSUMIKASANE, TREND = "p_card-03-act-1_042", "p_card-03-act-2_082"
HABATAKE, ZENSHIN = "p_card-03-act-3_189", "p_card-03-act-3_065"


def _have_master() -> bool:
    try:
        catalog().one("IdolCard", CHINA)
        return True
    except Exception:  # noqa: BLE001  没下载主数据
        return False


needs_master = pytest.mark.skipif(
    not _have_master(), reason="需要主数据（scripts/setup.sh 下载）"
)  # 读攻略包的纯函数用例不挂，CI 也跑


def _m(i, card_id, **kw):
    return dict(id=i, card_id=card_id, upgrade=kw.pop("upgrade", 1), **kw)


# 千奈 12-01 的库存里和这件事有关的几份（都强化过）
INV = {
    "memories": [
        _m(1, MAKIKAESHI),
        _m(2, FULL_THROTTLE),
        _m(3, SHIKIRI),
        _m(4, IDOL_NI),
        _m(5, TSUMIKASANE),
        _m(6, TREND),
    ]
}
# 攻略包 stat.hif.i_card-kcna-3-019.formation.memory（排行榜前 100，11-18）
RANKING = [
    {"id": HABATAKE, "stat": {"share": 0.95, "upgraded": 0.989}},
    {"id": TSUMIKASANE, "stat": {"share": 0.87, "upgraded": 1.0}},
    {"id": ZENSHIN, "stat": {"share": 0.83, "upgraded": 0.988}},
    {"id": SHIKIRI, "stat": {"share": 0.65, "upgraded": 1.0}},
    {"id": "p_card-03-men-3_060", "stat": {"share": 0.25, "upgraded": 1.0}},
    {"id": IDOL_NI, "stat": {"share": 0.14, "upgraded": 0.929}},
    {"id": TREND, "stat": {"share": 0.07, "upgraded": 1.0}},
]
RATE = {r["id"]: r["stat"] for r in RANKING}


@pytest.fixture
def pack(monkeypatch):
    """攻略包里只有千奈 H.I.F 的回忆排行；HIRO_HIF_GUIDES（培育里按攻略做决定的开关）缺省关。"""
    monkeypatch.delenv("HIRO_HIF_GUIDES", raising=False)
    monkeypatch.delenv("HIRO_PLAN_GUIDES", raising=False)
    monkeypatch.delenv("HIRO_PLAN_METHOD", raising=False)
    monkeypatch.setattr(guides, "enabled", lambda: True)
    entry = guides.Entry({"id": f"stat.hif.{CHINA}.formation.memory", "kind": "stat", "scope": {"mode": "hif", "idol_card": CHINA},
                          "decision": "formation.memory", "evidence": [{"kind": "ranking", "mode": "hif", "n": 100}],
                          "content": {"prefer": RANKING, "avoid": []}})  # fmt: skip
    monkeypatch.setattr(guides, "entries", lambda mode: (entry,) if mode == "hif" else ())


@needs_master
def test_hif_plan_ranks_memories_by_usage_rate_without_hif_guides_switch(pack):
    """12-01 复现：HIRO_HIF_GUIDES 关着时方案完全没用回忆排行，按强气表选了 巻き返し / フルスロットル（前 100 里都没有）。"""
    plan = fp.build(CHINA, support_inventory=None, memory_inventory=INV, mode="produce-007")
    mem = plan["memory"]
    assert set(mem["cards"]) == {TSUMIKASANE, SHIKIRI, IDOL_NI, TREND}
    assert mem["method"] == "rate" and "这张偶像卡" in mem["share_source"]
    tsumi = next(c for c in mem["chosen"] if c["card_id"] == TSUMIKASANE)
    assert tsumi["share"] == 0.87 and any("87%" in w for w in tsumi["why"])
    # 对照攻略时也查到了排行（以前回忆一栏是空的）
    assert {r["id"] for r in plan["guide_check"]["formation.memory"]} >= {TSUMIKASANE, HABATAKE}
    text = fp.format_report(plan)
    assert "使用率排" in text and "排行榜 87%" in text and "社区配比" not in text


@needs_master
def test_guide_check_rate_wording(pack):
    """按使用率选时，「库存里有但没选」的提醒不再说「按估值没选」（这里只看支援卡那条的措辞；回忆那条见 test_guide_check_memory_*）。"""
    sup = {"own": [], "method": "rate"}
    inv = {"cards": [{"support_card_id": "s_card-3-0069"}]}
    entry = guides.Entry({"id": f"stat.hif.{CHINA}.formation.support", "kind": "stat", "scope": {"mode": "hif", "idol_card": CHINA},
                          "decision": "formation.support", "evidence": [{"kind": "ranking", "n": 100}],
                          "content": {"prefer": [{"id": "s_card-3-0069", "stat": {"share": 0.97}}], "avoid": []}})  # fmt: skip
    mem_entries = guides.entries("hif")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(guides, "entries", lambda mode: (*mem_entries, entry) if mode == "hif" else ())
        rate = fp.guide_check("produce-007", CHINA, sup, {"cards": []}, inv, None)
        value = fp.guide_check("produce-007", CHINA, dict(sup, method=None), {"cards": []}, inv, None)
    assert any("按推荐率 / SP 数量没选" in n for n in rate["notes"]) and not any("按估值" in n for n in rate["notes"])
    assert any("按估值没选" in n for n in value["notes"])


def test_ranking_stats_bad_entry_falls_back(monkeypatch):
    """攻略包条目坏了（stat 不是 dict）：读不到排行，出方案退回估值选法，不报错。"""
    monkeypatch.delenv("HIRO_PLAN_GUIDES", raising=False)
    monkeypatch.setattr(guides, "enabled", lambda: True)
    bad = guides.Entry({"id": "stat.hif.bad", "kind": "stat", "scope": {"mode": "hif", "idol_card": CHINA}, "decision": "formation.memory",
                        "evidence": [{"kind": "ranking", "n": 100}], "content": {"prefer": [{"id": TSUMIKASANE, "stat": [0.87]}]}})  # fmt: skip
    monkeypatch.setattr(guides, "entries", lambda mode: (bad,))
    assert guides.ranking_stats("hif", None, CHINA, "formation.memory") == ({}, "")


@needs_master
def test_rate_ranking_beats_profile_table_weights():
    r = select_memories(INV, plan=PLAN3, profile="anomaly_tsuyoki", rate=RATE)
    assert {c["card_id"] for c in r["chosen"]} == {TSUMIKASANE, SHIKIRI, IDOL_NI, TREND}
    assert [c["card_id"] for c in r["chosen"]][:2] == [TSUMIKASANE, SHIKIRI]  # 按使用率从高到低列
    assert not any("栏" in n for n in r["notes"])  # 流派表的 A / B 栏配比不再管（排行里的卡多半不在表里）


@needs_master
def test_off_ranking_cards_fill_remaining_slots_by_profile_table():
    """排行里的卡凑不满 4 张：剩下的按流派表补（巻き返し 96 > フルスロットル 88）。"""
    inv = {
        "memories": [
            _m(1, MAKIKAESHI),
            _m(2, FULL_THROTTLE),
            _m(3, SHIKIRI),
            _m(5, TSUMIKASANE),
            _m(7, "p_card-03-men-2_078"),
        ]
    }
    r = select_memories(inv, plan=PLAN3, profile="anomaly_tsuyoki", rate=RATE)
    ids = [c["card_id"] for c in r["chosen"]]
    assert ids[:2] == [TSUMIKASANE, SHIKIRI] and set(ids[2:]) == {MAKIKAESHI, FULL_THROTTLE}
    assert any("前 100 里没有" in w for w in r["chosen"][2]["why"])


@needs_master
def test_not_upgraded_copy_is_discounted_when_top_players_upgrade_it():
    """前排 100% 带強化过的 積み重ね：自己只有没强化的，按折扣后的使用率算；同卡有强化过的一份时选那份。"""
    only_plain = select_memories(
        {"memories": [_m(5, TSUMIKASANE, upgrade=0)]}, plan=PLAN3, profile="anomaly_tsuyoki", rate=RATE
    )
    c = only_plain["chosen"][0]
    assert c["share"] == 0.87 and c["share_eff"] < 0.87 and any("没强化" in w for w in c["why"])
    both = select_memories({"memories": [_m(5, TSUMIKASANE, upgrade=0), _m(8, TSUMIKASANE, upgrade=1)]}, plan=PLAN3,
                           profile="anomaly_tsuyoki", rate=RATE)  # fmt: skip
    assert both["chosen"][0]["id"] == 8


@needs_master
def test_unknown_upgrade_is_not_discounted():
    r = select_memories(
        {"memories": [_m(5, TSUMIKASANE, upgrade=None)]}, plan=PLAN3, profile="anomaly_tsuyoki", rate=RATE
    )
    assert r["chosen"][0]["share_eff"] == 0.87


@needs_master
def test_tiny_style_average_share_does_not_outrank_off_ranking_cards():
    """同流派平均里的 0.x%（没用这张卡的偶像算 0）不算进了排行：和排行外的卡一起按流派表排。"""
    rate = {SHIKIRI: {"share": 0.65}, TREND: {"share": 0.004}}
    inv = {"memories": [_m(1, MAKIKAESHI), _m(2, FULL_THROTTLE), _m(3, SHIKIRI), _m(6, TREND), _m(4, IDOL_NI)]}
    ids = [c["card_id"] for c in select_memories(inv, plan=PLAN3, profile="anomaly_tsuyoki", rate=rate)["chosen"]]
    assert (
        ids[0] == SHIKIRI and TREND not in ids
    )  # 巻き返し 96 / フルスロットル 88 / アイドルになります 72（流派表）在前


@needs_master
def test_value_mode_farm_list_judges_ability_at_full_value():
    """按估值选时「值得刷的回忆」按能力原值判（按使用率选时不给 farm，见 test_rate_mode_replaces_profile_farm_list_with_missing）。"""
    ability = (
        "試験ごとに、以降2回まで、巻き返し使用後、スキルカード使用数追加+1"  # 强气表：巻き返し 再动 8 × 1.5 = 12 分
    )
    inv = {"memories": [_m(1, MAKIKAESHI, abilities=[ability])]}
    r = select_memories(inv, plan=PLAN3, profile="anomaly_tsuyoki")
    wants = [w for f in r["farm"] if f["card_id"] == MAKIKAESHI for w in f["want"]]
    assert not any(w.startswith("HIF 能力") for w in wants)
    assert select_memories(inv, plan=PLAN3, profile="anomaly_tsuyoki", rate=RATE)["farm"] == []


@needs_master
def test_value_method_switch_keeps_old_selection(pack, monkeypatch):
    """HIRO_PLAN_METHOD=value：照旧按流派表 + 估值选（和支援卡同一个开关）；H.I.F 的攻略占比加分照旧受 HIRO_HIF_GUIDES 管，
    关着时一分不加，结果和不给攻略时完全一样。"""
    monkeypatch.setenv("HIRO_PLAN_METHOD", "value")
    mem = fp.build(CHINA, support_inventory=None, memory_inventory=INV, mode="produce-007")["memory"]
    assert mem.get("method") != "rate" and MAKIKAESHI in mem["cards"]
    assert fp.guide_shares("produce-007", CHINA, "formation.memory") == {}
    plain = fp.build(CHINA, support_inventory=None, memory_inventory=INV)["memory"]  # 不给模式 = 不查攻略
    assert [c["id"] for c in mem["chosen"]] == [c["id"] for c in plain["chosen"]]
    monkeypatch.setenv("HIRO_HIF_GUIDES", "1")  # 开了开关才加分（以前就是这样）
    assert fp.guide_shares("produce-007", CHINA, "formation.memory")[TSUMIKASANE] == 0.87


@needs_master
def test_without_ranking_falls_back_to_profile_table(monkeypatch):
    monkeypatch.setattr(guides, "enabled", lambda: True)
    monkeypatch.setattr(guides, "entries", lambda mode: ())
    mem = fp.build(CHINA, support_inventory=None, memory_inventory=INV, mode="produce-007")["memory"]
    assert mem.get("method") != "rate" and MAKIKAESHI in mem["cards"]


def test_ranking_stats_accepts_numeric_string_share(monkeypatch):
    """share 写成数字字符串（旧 support_rank 用 float() 能吃）：照收，不在下游 st["share"] 抛 KeyError。"""
    monkeypatch.delenv("HIRO_PLAN_GUIDES", raising=False)
    monkeypatch.setattr(guides, "enabled", lambda: True)
    monkeypatch.setattr(guides, "idol_traits", lambda idol: (None, None))
    e = guides.Entry({"id": "stat.hif.s", "kind": "stat", "scope": {"mode": "hif", "idol_card": CHINA}, "decision": "formation.memory",
                      "evidence": [{"kind": "ranking", "n": 100}],
                      "content": {"prefer": [{"id": TSUMIKASANE, "stat": {"share": "0.87", "upgraded": 1.0}},
                                             {"id": TREND, "stat": {"share": "n/a"}}]}})  # fmt: skip
    monkeypatch.setattr(guides, "entries", lambda mode: (e,))
    stats, _ = guides.ranking_stats("hif", None, CHINA, "formation.memory")
    assert stats == {TSUMIKASANE: {"share": 0.87, "upgraded": 1.0}}


@needs_master
def test_start_copy_beats_mid_copy_with_better_params():
    """排行里的卡多半不在流派表里、流派表不给它们算入手时机：同卡两份，中间试验后入手的那份词条更好也选开局入手的。"""
    da = ["ダンスパラメータボーナス+3.5%", "初期ダンス上昇+25"]
    inv = {"memories": [_m(1, TREND, timing="mid", param_texts=da), _m(2, TREND, timing="start")]}
    r = select_memories(inv, plan=PLAN3, profile="anomaly_tsuyoki", rate=RATE)
    assert r["chosen"][0]["id"] == 2


# ---------------------------------------------------------------- 第二步：缺的回忆（同支援卡的「缺的卡」）


@needs_master
def test_missing_lists_high_share_cards_not_owned_with_replacement():
    """千奈：前 100 带得最多的 羽ばたけ！95% / 全身全霊 83% / 本領発揮 25% 库存里没有，列成「缺的回忆」，
    写明拿到它时换下哪张（各分一张、不重复：羽ばたけ！换 トレンドリーダー 7%，全身全霊 换 アイドルになります 14%，
    本領発揮 25% 比剩下的 仕切り直し 65% 低、不换）；有、而且开局入手 + 强化过的 積み重ね / 仕切り直し 不列。"""
    r = select_memories(INV, plan=PLAN3, profile="anomaly_tsuyoki", rate=RATE)
    miss = {m["card_id"]: m for m in r["missing"]}
    assert list(miss)[:3] == [HABATAKE, ZENSHIN, "p_card-03-men-3_060"]  # 按使用率从高到低
    assert TSUMIKASANE not in miss and SHIKIRI not in miss
    habatake = miss[HABATAKE]
    assert habatake["share"] == 0.95 and habatake["have"] is None and habatake["name"] == "羽ばたけ！"
    assert habatake["instead_id"] == TREND  # 方案里使用率最低的 7%
    assert miss[ZENSHIN]["instead_id"] == IDOL_NI  # 不再也写 トレンドリーダー
    assert miss["p_card-03-men-3_060"]["instead_id"] is None


@needs_master
def test_missing_says_rescan_when_scan_has_suspect_records(pack):
    """可疑记录多半读成了上一格的卡（same_as_prev / detail_not_refreshed），不能按它的卡名算有没有：
    数可疑 + 卡名读不出的条数（不按卡名归），报告「缺的回忆」开头提醒一次重扫（别叫人去刷一张其实有的卡）；
    库存全是可疑记录、一个方案都出不来（回忆一栏写「没有方案」）时报告里也照样列缺的回忆。"""
    inv = {"memories": [_m(1, SHIKIRI, suspect="same_as_prev"), _m(2, None, suspect="card_unread"),
                        {"id": 3, "card_name": "読めない"}]}  # fmt: skip
    r = select_memories(inv, plan=PLAN3, profile="anomaly_tsuyoki", rate=RATE)
    assert r["chosen"] == [] and r["method"] == "rate" and r["farm"] == [] and r["unsure"] == 3
    miss = {m["card_id"]: m for m in r["missing"]}
    assert miss[HABATAKE]["why"] == ["库存没有这张卡的回忆"] and SHIKIRI in miss
    plan = fp.build(CHINA, support_inventory=None, memory_inventory=inv, mode="produce-007")
    text = fp.format_report(plan)
    assert "没有方案" in text and "缺的回忆" in text and "羽ばたけ！" in text
    assert text.count("「库存没有」的卡可能其实有") == 1 and "有 3 条扫描可疑" in text
    clean = select_memories({"memories": [_m(3, TREND)]}, plan=PLAN3, profile="anomaly_tsuyoki", rate=RATE)
    assert clean["unsure"] == 0


@needs_master
def test_missing_fills_empty_slots_before_replacing():
    """方案没凑满 4 张：缺的卡先放进空位（不说顶替谁），空位用完才分顶替的卡。"""
    inv = {"memories": [_m(5, TSUMIKASANE), _m(3, SHIKIRI), _m(6, TREND)]}  # 3 张，空 1 格
    r = select_memories(inv, plan=PLAN3, profile="anomaly_tsuyoki", rate=RATE)
    miss = {m["card_id"]: m for m in r["missing"]}
    assert miss[HABATAKE]["fills_empty"] is True and miss[HABATAKE]["instead_id"] is None
    assert miss[ZENSHIN]["fills_empty"] is False and miss[ZENSHIN]["instead_id"] == TREND
    # 本領発揮 25%：空位已分给 羽ばたけ！、比它低的 トレンドリーダー 已经分给了 全身全霊；只拿到它一张时方案的空位还在，放进空位
    honryou = miss["p_card-03-men-3_060"]
    assert honryou["instead_id"] is None and honryou["fills_empty"] is False
    assert honryou["alone_fills_empty"] is True and honryou["alone_instead_id"] is None


@needs_master
def test_missing_compares_against_weight_of_plan_cards():
    """顶替按选卡权重比，不按原始使用率：
    - 方案里的 トレンドリーダー 是中间入手（7% 扣分后权重更低）、アイドルになります 强化过：照样按权重从低往高分；
    - 方案里的 仕切り直し 没强化（65% 打折后 95.5），但它自己也列在缺的回忆里（该换一份强化过的，换了是 115）：
      使用率 60%（110）的缺卡不能把它顶掉，不然就成了叫人去刷使用率更低的卡、不提 仕切り直し 该换一份。"""
    honryou = "p_card-03-men-3_060"
    rate = {**RATE, honryou: {"share": 0.60, "upgraded": 1.0}}
    inv = {"memories": [_m(5, TSUMIKASANE), _m(3, SHIKIRI, upgrade=0), _m(4, IDOL_NI), _m(6, TREND, timing="mid")]}
    r = select_memories(inv, plan=PLAN3, profile="anomaly_tsuyoki", rate=rate)
    miss = {m["card_id"]: m for m in r["missing"]}
    assert miss[HABATAKE]["instead_id"] == TREND and miss[ZENSHIN]["instead_id"] == IDOL_NI
    assert miss[SHIKIRI]["in_plan"] is True and any("没强化" in w for w in miss[SHIKIRI]["why"])
    assert miss[honryou]["instead_id"] is None and miss[honryou]["alone_instead"] == catalog().card(TREND, 0)["name"]
    assert TREND not in miss  # 中间入手的 トレンドリーダー 被 羽ばたけ！ 顶掉了：不再列「换成更好的一份」


@needs_master
def test_missing_in_plan_uses_the_copy_the_plan_chose():
    """已在方案里的卡按方案选的那一份说差在哪（不是库存里权重第一的那份）；
    库存里另有够好的一份（强化过、开局入手）时不列（方案按质量选了别的那份，不叫人去刷）。"""
    from hiro.brain.formation import missing_memories

    chosen = [{"card_id": TSUMIKASANE, "name": "積み重ね", "upgrade": 0, "timing": "start", "weight": 110.9}]
    mid_up = {"card_id": TSUMIKASANE, "name": "積み重ね", "upgrade": 1, "timing": "mid"}
    tsumi = next(
        m for m in missing_memories(RATE, {TSUMIKASANE: [mid_up, chosen[0]]}, chosen) if m["card_id"] == TSUMIKASANE
    )
    assert tsumi["have"] == {"count": 2, "upgrade": 0, "timing": "start"} and tsumi["why"] == [
        "你的没强化（前排 100% 带强化过的）"
    ]
    good = {"card_id": TSUMIKASANE, "name": "積み重ね", "upgrade": 1, "timing": "start"}
    assert TSUMIKASANE not in {m["card_id"] for m in missing_memories(RATE, {TSUMIKASANE: [good, chosen[0]]}, chosen)}


@needs_master
def test_missing_warns_when_scan_is_incomplete(pack):
    """库存扫描没读完（预算到了 / 对不齐停了）或有漏行：「库存没有」不可信，报告开头提醒重扫；没有「库存没有」的卡时不提醒。"""
    inv = {**INV, "complete": False}
    r = select_memories(inv, plan=PLAN3, profile="anomaly_tsuyoki", rate=RATE)
    assert r["scan_incomplete"] is True and r["unsure"] == 0
    text = fp.format_report(fp.build(CHINA, support_inventory=None, memory_inventory=inv, mode="produce-007"))
    assert "扫描没读完 / 有漏行" in text and text.count("「库存没有」的卡可能其实有") == 1
    gaps = {**INV, "gaps": [3]}  # 有漏行、又有「库存没有」的卡
    text = fp.format_report(fp.build(CHINA, support_inventory=None, memory_inventory=gaps, mode="produce-007"))
    assert "扫描没读完 / 有漏行" in text
    full = {"memories": [*INV["memories"], *(_m(10 + i, c) for i, c in enumerate(RATE))], "gaps": [3]}
    text = fp.format_report(fp.build(CHINA, support_inventory=None, memory_inventory=full, mode="produce-007"))
    assert "重扫" not in text  # 排行前排都有、全是强化过开局入手：没有缺的


@needs_master
def test_missing_lists_chosen_bad_copy_without_replacement():
    """手上只有中间试验后才入手、没强化的 羽ばたけ！：使用率高照样选上，但列进缺的回忆（差在哪），不说顶替谁。"""
    inv = {
        "memories": [
            _m(5, TSUMIKASANE),
            _m(3, SHIKIRI),
            _m(4, IDOL_NI),
            _m(6, TREND),
            _m(9, HABATAKE, timing="mid", upgrade=0),
        ]
    }
    r = select_memories(inv, plan=PLAN3, profile="anomaly_tsuyoki", rate=RATE)
    assert HABATAKE in {c["card_id"] for c in r["chosen"]}
    hab = next(m for m in r["missing"] if m["card_id"] == HABATAKE)
    assert hab["have"]["timing"] == "mid" and len(hab["why"]) == 2
    assert hab["instead_id"] is None and hab["fills_empty"] is False


def test_missing_respects_top_and_unknown_upgraded():
    """只看使用率前 top 张；没有强化率（同流派平均只有 share）时不判「没强化」。纯函数，不用主数据。"""
    rate = {f"c{i}": {"share": 0.9 - i * 0.1} for i in range(5)}
    by_card = {"c0": [{"name": "c0", "upgrade": 0, "timing": "start"}]}
    out = missing_memories(rate, by_card, [], top=3)
    assert [m["card_id"] for m in out] == ["c1", "c2"]  # c0 有、强化率未知不算缺；c3、c4 在前 3 以外


@needs_master
def test_missing_flags_owned_copy_that_is_not_upgraded_or_mid():
    """有这张卡，但最好的一份没强化（前排几乎都强化过）或中间试验后才入手：也列，写明差在哪。"""
    inv = {"memories": [_m(5, TSUMIKASANE, upgrade=0, timing="mid"), _m(3, SHIKIRI)]}
    r = select_memories(inv, plan=PLAN3, profile="anomaly_tsuyoki", rate=RATE)
    tsumi = next(m for m in r["missing"] if m["card_id"] == TSUMIKASANE)
    assert tsumi["have"] == {"count": 1, "upgrade": 0, "timing": "mid"}
    assert any("强化" in w for w in tsumi["why"]) and any("中间试验" in w for w in tsumi["why"])
    assert tsumi["instead_id"] is None  # 已经在方案里（只是这份不够好）：没有谁在顶替它
    assert SHIKIRI not in {m["card_id"] for m in r["missing"]}


@needs_master
def test_rate_mode_replaces_profile_farm_list_with_missing(pack):
    """按使用率排时「值得刷的回忆」不再按流派表列（会叫人去刷 巻き返し 这类用不上的）：只给缺的回忆。"""
    plan = fp.build(CHINA, support_inventory=None, memory_inventory=INV, mode="produce-007")
    mem = plan["memory"]
    assert mem["farm"] == [] and mem["missing"][0]["card_id"] == HABATAKE
    text = fp.format_report(plan)
    assert "缺的回忆" in text and "羽ばたけ！" in text and "值得刷的回忆" not in text


@needs_master
def test_guide_check_memory_knows_inventory(pack):
    """攻略对照的回忆一栏看库存：有没有这张卡的回忆（以前恒为 None，「库存里有但没选」的提醒出不来）。"""
    plan = fp.build(CHINA, support_inventory=None, memory_inventory=INV, mode="produce-007")
    rows = {r["id"]: r for r in plan["guide_check"]["formation.memory"]}
    assert rows[TSUMIKASANE]["owned"] is True and rows[HABATAKE]["owned"] is False


@needs_master
def test_guide_check_memory_note_skips_lower_share_unchosen(pack):
    """按使用率排时，有、没选、使用率又比方案里的都低的卡不提醒「库存里有但方案没选」（意料之中，否则每次都带这条）。"""
    honryou = "p_card-03-men-3_060"  # 本領発揮 25%
    inv = {"memories": [_m(5, TSUMIKASANE), _m(3, SHIKIRI), _m(7, honryou), _m(4, IDOL_NI), _m(6, TREND)]}
    plan = fp.build(CHINA, support_inventory=None, memory_inventory=inv, mode="produce-007")
    assert TREND not in plan["memory"]["cards"]  # 7%，比方案里最低的 14% 还低
    assert not [n for n in plan["guide_check"]["notes"] if n.startswith("回忆")]


def test_report_missing_lines():
    """报告里缺的回忆的去处：放进空位 / 顶替谁 / 已在方案里 / 只拿到它时顶替谁 / 拿到也排不进。"""
    plan = {"idol": {"name": "x", "idol_card_id": "i", "plan": "ProducePlanType_Plan3"}, "profile": "anomaly_tsuyoki",
            "main_attr": "Vo", "support": {"error": "无", "own": []},
            "memory": {"method": "rate", "share_source": "排行榜", "chosen": [], "missing": [
                {"name": "A", "share": 0.95, "why": ["库存没有这张卡的回忆"], "fills_empty": True, "instead": None},
                {"name": "B", "share": 0.83, "why": ["库存没有这张卡的回忆"], "fills_empty": False, "instead": "T"},
                {"name": "C", "share": 0.65, "why": ["你的没强化（前排 100% 带强化过的）"], "in_plan": True},
                {"name": "D", "share": 0.25, "why": ["库存没有这张卡的回忆"], "alone_instead": "T"},
                {"name": "E", "share": 0.06, "why": ["库存没有这张卡的回忆"]}]}}  # fmt: skip
    text = fp.format_report(plan)
    assert "- A：使用率 95%，库存没有这张卡的回忆；拿到就放进空位" in text
    assert "- B：使用率 83%，库存没有这张卡的回忆；现在顶替它的：T" in text
    assert "- C：使用率 65%，你的没强化（前排 100% 带强化过的）（这张卡已在方案里，换成更好的一份）" in text
    assert "- D：使用率 25%，库存没有这张卡的回忆；只拿到它时顶替：T（上面几张也拿到的话排不进）" in text
    assert "- E：使用率 6%，库存没有这张卡的回忆；比方案里的卡使用率都低，拿到也排不进" in text
    assert "重扫" not in text  # 没有可疑记录时不提醒


def test_guide_check_share_may_be_numeric_string(monkeypatch):
    """攻略包里 share 写成数字字符串（guides._ranking_stats 照收）：回忆对照比较使用率时不崩。"""
    it = guides.Item("memory.x", "prefer", {"stat": {"share": "0.9"}}, guides.Entry({"id": "e"}))
    monkeypatch.setattr(fp, "_plan_lookup", lambda mode, idol, decision: [it] if decision == "formation.memory" else [])
    monkeypatch.setattr(guides, "merge", lambda items: items)
    monkeypatch.setattr("hiro.brain.formation.owned_memory_cards", lambda inv: {"memory.x"})
    mem = {
        "method": "rate",
        "cards": ["c1"],
        "chosen": [{"card_id": "c1", "share": 0.5}],
    }  # 方案卡是数，攻略包里是字符串
    out = fp.guide_check("produce-007", CHINA, {"own": []}, mem, None, {"memories": [{}]})
    assert any("memory.x" in n for n in out["notes"])
    it.fields["stat"]["share"] = "abc"  # 读不出数：按 0，比方案里最低的低，不提醒
    assert not fp.guide_check("produce-007", CHINA, {"own": []}, mem, None, {"memories": [{}]})["notes"]
    mem["method"] = "value"  # 按估值选：回忆这栏现在也看库存，有、没选的都提醒（以前恒为不知道、不提醒）
    notes = fp.guide_check("produce-007", CHINA, {"own": []}, mem, None, {"memories": [{}]})["notes"]
    assert len(notes) == 1 and "按估值没选" in notes[0]


class _FakeCatalog:
    """没有主数据也能跑：回忆卡 / 支援卡名查表。"""

    def card(self, cid, upgrade=0):
        return {"name": {TSUMIKASANE: "積み重ね"}[cid]}

    def one(self, table, key, variant=None):
        return {"name": {"s_card-3-0069": "テスト支援卡"}[key]}


def test_guide_check_notes_show_card_names_not_ids(monkeypatch):
    """「库存里有但方案没选」的提醒写卡名，不把 p_card-… / s_card-… 露给玩家（取不到名字才退回 id）。"""
    items = {
        "formation.memory": [guides.Item(TSUMIKASANE, "prefer", {"stat": {"share": 0.87}}, guides.Entry({"id": "e"}))],
        "formation.support": [
            guides.Item("s_card-3-0069", "prefer", {"stat": {"share": 0.9}}, guides.Entry({"id": "e"}))
        ],
    }
    monkeypatch.setattr(fp, "_plan_lookup", lambda mode, idol, decision: items[decision])
    monkeypatch.setattr(guides, "merge", lambda its: its)
    monkeypatch.setattr("hiro.brain.formation.owned_memory_cards", lambda inv: {TSUMIKASANE})
    monkeypatch.setattr(
        "hiro.brain.support_select.normalize_inventory", lambda inv: {"cards": [{"support_card_id": "s_card-3-0069"}]}
    )
    monkeypatch.setattr("hiro.state.context.catalog", lambda: _FakeCatalog())
    mem = {"method": "rate", "cards": [], "chosen": [{"card_id": "c1", "share": 0.5}]}
    out = fp.guide_check("produce-007", CHINA, {"own": []}, mem, {"cards": [{}]}, {"memories": [{}]})
    assert len(out["notes"]) == 2
    assert not any("p_card-" in n or "s_card-" in n for n in out["notes"])
    assert any("積み重ね" in n for n in out["notes"]) and any("テスト支援卡" in n for n in out["notes"])
    monkeypatch.setattr("hiro.state.context.catalog", lambda: (_ for _ in ()).throw(RuntimeError("no master")))
    out = fp.guide_check("produce-007", CHINA, {"own": []}, mem, {"cards": [{}]}, {"memories": [{}]})
    assert any(TSUMIKASANE in n for n in out["notes"])  # 取不到名字：退回 id，不抛


def test_guide_check_skips_entry_with_non_dict_stat(monkeypatch):
    """攻略包条目坏了（stat 是列表）：guide_check 不抛，该条 share 当不知道。"""
    bad = guides.Item(TSUMIKASANE, "prefer", {"stat": [0.87]}, guides.Entry({"id": "e"}))
    monkeypatch.setattr(
        fp, "_plan_lookup", lambda mode, idol, decision: [bad] if decision == "formation.memory" else []
    )
    monkeypatch.setattr(guides, "merge", lambda its: its)
    monkeypatch.setattr("hiro.brain.formation.owned_memory_cards", lambda inv: {TSUMIKASANE})
    mem = {"method": "rate", "cards": [], "chosen": []}
    out = fp.guide_check("produce-007", CHINA, {"own": []}, mem, None, {"memories": [{}]})
    assert out["formation.memory"][0]["share"] is None


@needs_master
def test_build_survives_bad_stat_entry(monkeypatch):
    """经过 build：回忆排行条目的 stat 是列表时，出方案不抛（退回估值选法）。"""
    monkeypatch.delenv("HIRO_PLAN_GUIDES", raising=False)
    monkeypatch.delenv("HIRO_HIF_GUIDES", raising=False)
    monkeypatch.setattr(guides, "enabled", lambda: True)
    bad = guides.Entry({"id": f"stat.hif.{CHINA}.formation.memory", "kind": "stat", "scope": {"mode": "hif", "idol_card": CHINA},
                        "decision": "formation.memory", "evidence": [{"kind": "ranking", "n": 100}],
                        "content": {"prefer": [{"id": TSUMIKASANE, "stat": [0.87]}], "avoid": []}})  # fmt: skip
    monkeypatch.setattr(guides, "entries", lambda mode: (bad,) if mode == "hif" else ())
    plan = fp.build(CHINA, support_inventory=None, memory_inventory=INV, mode="produce-007")
    assert plan["memory"].get("method") != "rate"


def test_ranking_stats_drops_inf_and_nan(monkeypatch):
    """share 是 inf / nan（或数字字符串 'inf'）：不收，别的字段里的 inf / nan 也不收（round(inf) 之类下游会炸）。"""
    monkeypatch.delenv("HIRO_PLAN_GUIDES", raising=False)
    monkeypatch.setattr(guides, "enabled", lambda: True)
    monkeypatch.setattr(guides, "idol_traits", lambda idol: (None, None))
    inf, nan = float("inf"), float("nan")
    e = guides.Entry({"id": "stat.hif.s", "kind": "stat", "scope": {"mode": "hif", "idol_card": CHINA}, "decision": "formation.memory",
                      "evidence": [{"kind": "ranking", "n": 100}],
                      "content": {"prefer": [{"id": TSUMIKASANE, "stat": {"share": 0.87, "upgraded": inf}},
                                             {"id": TREND, "stat": {"share": inf}},
                                             {"id": HABATAKE, "stat": {"share": nan}},
                                             {"id": ZENSHIN, "stat": {"share": "inf"}}]}})  # fmt: skip
    monkeypatch.setattr(guides, "entries", lambda mode: (e,))
    stats, _ = guides.ranking_stats("hif", None, CHINA, "formation.memory")
    assert stats == {TSUMIKASANE: {"share": 0.87}}


def test_missing_alone_can_fill_initial_empty_slot():
    """方案只有 3 张（空 1 格）：第一张缺卡占了空位；第二张缺卡「只拿到它一张」时也能放进那格，不能写成排不进（CodeRabbit #306）。纯函数。"""
    chosen = [
        {"card_id": f"p{i}", "name": f"p{i}", "weight": 1000.0, "upgrade": 1, "timing": "start"} for i in range(3)
    ]
    rate = {"a": {"share": 0.95}, "b": {"share": 0.25}}
    out = {m["card_id"]: m for m in missing_memories(rate, {}, chosen)}
    assert out["a"]["fills_empty"] is True
    assert (
        out["b"]["fills_empty"] is False and out["b"]["alone_fills_empty"] is True and out["b"]["alone_instead"] is None
    )


def test_missing_alone_fills_empty_false_when_plan_is_full():
    chosen = [
        {"card_id": f"p{i}", "name": f"p{i}", "weight": 1000.0, "upgrade": 1, "timing": "start"} for i in range(4)
    ]
    out = missing_memories({"a": {"share": 0.95}}, {}, chosen)
    assert out[0]["alone_fills_empty"] is False
