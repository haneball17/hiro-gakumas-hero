"""支援卡升级消耗（N278）：编成方案里自有卡「现在等级 < 不用重复卡能升到的等级（level_reach）」时，要先升级；
算升到 level_reach 要多少支援卡强化 Pt。用户 12-10：「拉满」= 当前突破段的等级上限（只花 Pt，不做上限解放）。

消耗 = 主数据 SupportCardLevel 里两级的 totalExp 差值（1 Pt = 1 经验；KAA 实机帧 SR Lv1→2 扣 48 佐证）。
卡 → 等级表：SupportCard.supportCardLevelId（R / SR / SSR 各一张表）。只给信息，不改选卡、不改开局。"""

from __future__ import annotations

_RARITY = {"SupportCardRarity_R": "R", "SupportCardRarity_Sr": "SR", "SupportCardRarity_Ssr": "SSR"}
_RARITY_BY_ID = {"1": "R", "2": "SR", "3": "SSR"}  # s_card-<稀有度>-<编号>：主数据查不到时按卡号认


def _card(card_id: str) -> dict | None:
    try:
        from hiro.state.context import catalog

        return catalog().one("SupportCard", str(card_id))
    except Exception:  # noqa: BLE001  主数据拿不到 / 没有这张卡
        return None


def card_name(card_id: str) -> str | None:
    """主数据里的卡名（游戏里详情页右上角显示的就是它）；查不到 None。"""
    card = _card(card_id)
    return str(card["name"]) if card and card.get("name") else None


def exp_table(rarity_level_id: str) -> dict[int, int]:
    """等级表（SupportCard.supportCardLevelId）→ {等级: 累计经验 totalExp}；查不到给 {}。"""
    try:
        from hiro.state.context import catalog

        rows = catalog().by_id("SupportCardLevel", str(rarity_level_id))
    except Exception:  # noqa: BLE001
        return {}
    return {
        int(r["level"]): int(r["totalExp"])
        for r in rows
        if r.get("level") is not None and r.get("totalExp") is not None
    }


def cost(card_id: str, now: int, target: int) -> int | None:
    """这张卡从 now 级升到 target 级要多少 Pt（totalExp 差值）；卡、等级表或这两级查不到给 None，已到 target 给 0。"""
    if now >= target:
        return 0
    card = _card(card_id)
    if not card or not card.get("supportCardLevelId"):
        return None
    table = exp_table(card["supportCardLevelId"])
    if now not in table or target not in table:
        return None
    return table[target] - table[now]


def _rarity(card_id: str) -> str | None:
    card = _card(card_id)
    if card and card.get("rarity"):
        raw = str(card["rarity"])
        return _RARITY.get(raw, raw.removeprefix("SupportCardRarity_").upper())
    parts = str(card_id).split("-")
    return _RARITY_BY_ID.get(parts[1]) if len(parts) >= 3 else None


def upgrade_items(support_plan: dict | None) -> list[dict]:
    """方案的 support 段 → 要先升级的自有卡 [{support_card_id, name, rarity, level_now, level_target, pt}]。
    只看 own 里的自有卡（租借不是自己的卡，own 里带 rental 标记的也跳过；missing 是没有 / 要重复卡的卡）；
    条件 level_now < level_reach，目标 = level_reach。
    旧方案没有 level_reach（level 本身就是能升到的等级）不算。pt 查不到给 None（卡照样列出）。"""
    out = []
    for o in (support_plan or {}).get("own") or []:
        if o.get("rental"):
            continue
        reach = o.get("level_reach")
        now = o.get("level_now") if o.get("level_now") is not None else o.get("level")
        if reach is None or now is None or int(now) >= int(reach):
            continue
        cid = str(o.get("support_card_id"))
        out.append({"support_card_id": cid, "name": o.get("name"), "rarity": _rarity(cid), "level_now": int(now),
                    "level_target": int(reach), "pt": cost(cid, int(now), int(reach))})  # fmt: skip
    return out


def total_pt(items: list[dict]) -> int | None:
    """合计 Pt；有一张查不到就给 None（不写一个偏小的数）。没有要升级的卡给 0。"""
    if any(i.get("pt") is None for i in items):
        return None
    return sum(i["pt"] for i in items)
