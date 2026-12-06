"""编成方案页的回忆摘要（cmd_plan.summarize）：按使用率排时带上每张的使用率 / 理由、缺的回忆和库存读得全不全
（12-01 用户：回忆也要像支援卡一样告诉玩家还差什么）。"""

from hiro.cli import cmd_plan

PLAN = {
    "idol": {"idol_card_id": "i_card-kcna-3-019", "name": "千奈", "plan": "ProducePlanType_Plan3"},
    "support": {},
    "memory": {
        "set": 4,
        "method": "rate",
        "share_source": "排行榜前 100（这张偶像卡）",
        "cards": ["p_card-03-act-1_042"],
        "chosen": [
            {
                "id": 5,
                "card_id": "p_card-03-act-1_042",
                "name": "積み重ね",
                "upgrade": 1,
                "timing": "start",
                "share": 0.87,
                "share_eff": 0.87,
                "why": ["排行榜 87%", "推荐定制：x", "a", "b", "c"],
            }
        ],
        "missing": [
            {
                "card_id": "p_card-03-act-3_189",
                "name": "羽ばたけ！",
                "share": 0.95,
                "have": None,
                "why": ["库存没有这张卡的回忆"],
                "in_plan": False,
                "fills_empty": False,
                "instead": "トレンドリーダー",
                "instead_id": "p_card-03-act-2_082",
                "alone_instead": None,
            },
        ],
        "unsure": 20,
        "scan_incomplete": False,
    },
    "notes": [],
}


def test_summary_carries_memory_rate_and_missing():
    mem = cmd_plan.summarize(PLAN)["memory"]
    assert mem["method"] == "rate" and mem["share_source"] == "排行榜前 100（这张偶像卡）"
    c = mem["chosen"][0]
    assert (
        c["share"] == 0.87
        and c["share_eff"] == 0.87
        and c["ranked"] is True
        and c["why"] == ["排行榜 87%", "推荐定制：x", "a", "b"]
    )  # 理由最多 4 条，同支援卡
    m = mem["missing"][0]
    assert m["card_id"] == "p_card-03-act-3_189" and m["share"] == 0.95 and m["have"] is None
    assert m["instead_id"] == "p_card-03-act-2_082" and m["why"] == ["库存没有这张卡的回忆"]
    assert mem["unsure"] == 20 and mem["scan_incomplete"] is False


def test_summary_old_plan_without_memory_rate_fields():
    """旧方案文件（按估值、没有 missing 等键）：照样出摘要，方法记 value。"""
    mem = cmd_plan.summarize({"idol": {}, "support": {}, "memory": {"chosen": [{"card_id": "x"}]}})["memory"]
    assert mem["method"] == "value" and mem["missing"] == [] and mem["unsure"] == 0
    assert mem["chosen"][0]["share"] is None and mem["chosen"][0]["why"] == [] and mem["chosen"][0]["ranked"] is False


def test_summary_low_share_is_not_ranked():
    """使用率不到 RANKED_MIN_SHARE（同流派平均里很低）的按流派表补位：ranked = False。"""
    plan = {"memory": {"method": "rate", "chosen": [{"card_id": "x", "share": 0.004}, {"card_id": "y", "share": 0.05}]}}
    chosen = cmd_plan.summarize(plan)["memory"]["chosen"]
    assert [c["ranked"] for c in chosen] == [False, True]
