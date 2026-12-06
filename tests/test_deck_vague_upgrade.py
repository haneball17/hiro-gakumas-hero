"""N156（12-02 Windows 花海咲季【GO MY WAY!!】）：牌组一览里固有技能卡的强化标记每次都读不出（「第 [1] 张强化标记看不清」），
三次放弃后两场考试都没有牌组。只差强化标记时按上一次牌组（没有就按未强化）补全，其它问题照旧不补。"""

from hiro.vision.deck import fill_vague_upgrades


def _page(cards, size=None):
    cards = [{"card_id": c, "upgrade": u, "customized": None} for c, u in cards]
    return {"deck": None, "deck_size": len(cards) if size is None else size, "cards": cards}


def test_vague_card_defaults_to_unupgraded():
    got = fill_vague_upgrades(_page([("ido", None), ("a", 0), ("b", 1)]))
    assert got["deck"] == [{"card_id": "ido", "upgrade": 0, "customized": None}, {"card_id": "a", "upgrade": 0, "customized": None},
                           {"card_id": "b", "upgrade": 1, "customized": None}]  # fmt: skip
    assert got["guessed"] == [0] and got["deck_size"] == 3


def test_vague_card_takes_previous_upgrade_of_same_card():
    prev = [{"card_id": "ido", "upgrade": 1}, {"card_id": "a", "upgrade": 0}, {"card_id": "a", "upgrade": 1}]
    got = fill_vague_upgrades(_page([("ido", None), ("a", 1), ("a", None)]), prev)
    assert [d["upgrade"] for d in got["deck"]] == [1, 1, 0]  # 读清楚的 a+1 先占掉上次的 1，看不清的 a 拿剩下的 0


def test_other_problems_not_filled():
    assert fill_vague_upgrades(_page([("ido", None), (None, 0)])) is None  # 有卡认不出
    assert fill_vague_upgrades(_page([("ido", None), ("a", 0)], size=3)) is None  # 张数对不上
    assert fill_vague_upgrades(_page([("ido", 0), ("a", 0)])) is None  # 没有看不清的
    assert fill_vague_upgrades({"deck": [{"card_id": "x"}], "deck_size": 1, "cards": []}) is None  # 已经读全了


def test_clear_upgrade_consumes_previous_record_regardless_of_order():
    prev = [{"card_id": "a", "upgrade": 1}, {"card_id": "a", "upgrade": 0}]
    got = fill_vague_upgrades(_page([("a", None), ("a", 1)]), prev)
    assert [d["upgrade"] for d in got["deck"]] == [0, 1]  # 后面读清楚的 a+1 先占掉记录，前面看不清的拿剩下的 0


def test_structural_problems_not_filled():
    page = _page([("ido", None), ("a", 0)])
    page["problems"] = ["第 [1] 张强化标记看不清", "没有重叠的行"]
    assert fill_vague_upgrades(page) is None  # 张数对但拼接有结构性问题
    page["problems"] = ["第 [1] 张强化标记看不清"]
    assert fill_vague_upgrades(page)["guessed"] == [0]
