"""支援卡编成：按排行榜推荐率排，再保证 SP 卡数量（用户 2026-11-27）。

做法（用户定的「第一种」）：
1. 自己有的卡按推荐率从高到低排。推荐率 = 游戏内排行榜前 100 名里用这张卡的比例（攻略包的 formation.support 统计），
   按等级 / 满级折算（Lv30 的满级 60 卡只算一半，同 support_select.card_value 的折算）；没有推荐率的卡排在后面，按估值排。
2. 取前 5 张（第 6 格是租借，开局时从租借列表挑）。
3. SP 卡不够数（缺省主属性 2 张、副属性 1 张）时：从排名靠后、不是保证 SP 数量所必需的卡开始，换成你有的、
   推荐率最高的这个属性的 SP 卡；还是凑不够就写进说明。
   SP 卡 = 技能里有「xx 课程 SP 发生率上升」的卡；「所有课程 SP 发生率上升」（全属性 SP）两个属性各算一张。
   数的是张数，不是 SP 率合计（用户：按张数更稳）。
4. 排行榜前排多是冲分玩家，SP 率低、翻车多：照搬前排编成不稳，所以这里只用推荐率排序，SP 数量作硬条件。

另外给「缺的卡」：推荐率高、你没有或等级低的卡，和现在方案里顶替它的那张。
"""

from __future__ import annotations

from hiro.brain import support_select as ss

NEED_MAIN = 2  # 主属性 SP 卡至少几张（用户：一般主 2 副 1）
NEED_SUB = 1
LOW_LEVEL = 0.75  # 等级 < 满级 × 这个比例算「等级低」（缺的卡里列出来）
MISSING_TOP = 12  # 缺的卡最多看推荐率前几张


def ranking_shares(fam: str | None, difficulty: str | None, idol_card: str) -> tuple[dict[str, float], str]:
    """攻略包里这张偶像卡在这个模式的支援卡排行榜统计 → ({卡 id: 推荐率}, 来源说明)。
    这是排行榜数据，出编成方案时直接用：不看 HIRO_HIF_GUIDES / HIRO_GUIDES_HIRO（那两个开关管的是培育里按攻略做决定）。
    这张卡没有统计时用同流派偶像卡的平均；都没有、或 HIRO_PLAN_GUIDES=0 返回 ({}, "")。见 guides.ranking_stats。"""
    from hiro.brain import guides

    stats, source = guides.ranking_stats(fam, difficulty, idol_card, "formation.support")
    return {cid: st["share"] for cid, st in stats.items()}, source


def sp_attrs(slot: ss.Slot) -> set[str]:
    """这张卡算哪几个属性的 SP 卡（全属性 SP 三个都算）。"""
    return {a for a, v in (slot.sp_rate or {}).items() if v > 0}


def _level_ratio(slot: ss.Slot) -> float:
    """推荐率按「排名用的等级 / 满级」折算（slot.level 缺省是能升到的等级，见 reachable_level；levels="now" 时是现在的等级）。"""
    full = ss.guide_full_level(slot.card_id)
    return min(1.0, max(slot.level, 1) / full) if full else 1.0


def reachable_level(entry: dict) -> int:
    """不用重复卡就能升到的等级 = 现在突破次数对应的等级上限（主数据 SupportCardLevelLimit：SSR 不突破 40、每突破一次 +5 到 60，
    SR 30 → 50，R 20 → 40）。用户 11-27：40 级以前很好升，难的是要重复卡的突破，所以排推荐率、算 SP 按这个等级，不按现在的等级。
    库存没记突破次数、主数据查不到时按现在的等级。"""
    level = int(entry.get("level") or 1)
    try:
        from hiro.state.context import catalog

        c = catalog()
        card = c.one("SupportCard", str(entry.get("support_card_id")))
        rows = sorted(c.by_id("SupportCardLevelLimit", card["supportCardLevelLimitId"]), key=lambda r: r["levelLimit"])
    except Exception:  # noqa: BLE001
        return level
    cap = None
    if isinstance(entry.get("breaks"), int) and 0 <= entry["breaks"] < len(rows):
        cap = rows[entry["breaks"]]["levelLimit"]
    elif entry.get("limit_rank"):
        cap = next((r["levelLimit"] for r in rows if r["rank"] == entry["limit_rank"]), None)
    return max(level, int(cap)) if cap else level


LEVELS = ("reach", "now")


def _low_level(slot: ss.Slot) -> bool:
    """现在等级 < 满级 × LOW_LEVEL（认不出满级的不算低）。"""
    full = ss.guide_full_level(slot.card_id)
    return bool(full) and slot.level < full * LOW_LEVEL


def choose_by_rate(inventory: dict, shares: dict[str, float], *, main: str, sub: str, need_main: int = NEED_MAIN,
                   need_sub: int = NEED_SUB, size: int = 6, levels: str = "reach") -> dict:  # fmt: skip
    """库存 + 推荐率 → 编成方案（和 support_select.choose 同样的字段，另带 method / sp_cards / need / swaps / shortages）。
    调用方先用 support_select.using(main, plan) 设好主属性和方案（プラン不一致的卡由 make_slot 过滤）。
    levels：排推荐率、补 SP 按哪个等级。"reach"（缺省）= 不用重复卡能升到的等级（照例拉满）；
    "now" = 现在的等级（玩家选了不升级，N278 用户 12-10），补 SP 时不换上等级低（< 满级 × LOW_LEVEL）且还能升的 SP 卡，凑不够写进 shortages。"""
    if levels not in LEVELS:
        raise ValueError(f"levels 只能是 {' / '.join(LEVELS)}：{levels!r}")
    inventory = ss.normalize_inventory(inventory)
    reach: dict[str, int] = {}  # 不用重复卡能升到的等级（方案里写「Lv1，能升到 40」）
    real: dict[
        str, ss.Slot
    ] = {}  # 按现在等级的卡位：写进方案的 level / 编成价值用它（考试搜索、租借估价按方案的 level 当真实等级）
    entries = []
    for e in inventory.get("cards") or []:
        cid = str(e.get("support_card_id"))
        reach[cid] = reachable_level(e)
        # 按不用重复卡能升到的等级排推荐率、算 SP；"now" 按现在的等级
        entries.append(dict(e, level=reach[cid] if levels == "reach" else int(e.get("level") or 1)))
        if (r := ss.make_slot(e)) is not None:
            real[cid] = r
    own = [s for s in (ss.make_slot(e) for e in entries) if s]
    excluded = [{"support_card_id": e.get("support_card_id"), "rental": False, "why": ss.plan_mismatch(e)}
                for e in inventory.get("cards") or [] if ss.plan_mismatch(e)]  # fmt: skip
    if not own:
        return {"error": "库存为空", "excluded": excluded}
    sp0 = ss.sp_counts([])
    value = {id(s): ss.card_value(s, sp0)[0] for s in own}
    eff = {id(s): shares.get(s.card_id, 0.0) * _level_ratio(s) for s in own}
    ranked = sorted(own, key=lambda s: (-eff[id(s)], -value[id(s)], s.card_id))
    rank = {id(s): i for i, s in enumerate(ranked)}
    n_own = size - 1 if size >= 6 else size
    picked = ranked[:n_own]
    needs = [(main, need_main), (sub, need_sub)]

    def count(cards: list[ss.Slot], a: str) -> int:
        return sum(a in sp_attrs(s) for s in cards)

    def _low_desc(s: ss.Slot) -> str:
        r = reach.get(s.card_id, s.level)
        return f"{s.name}（Lv{s.level}，能升到 {r}）"

    swaps, shortages = [], []
    for attr, need in needs:
        while count(picked, attr) < need:
            cands = [s for s in ranked if s not in picked and attr in sp_attrs(s)]
            # now：现在等级低（用户 12-10：< 满级 × LOW_LEVEL）、而且还能靠 Pt 升的 SP 卡不换上——低是因为玩家选了不升级；
            # 已到当前上限的低等级卡升级也没用，和 reach 一样照样能换上（90c9da8 12-10 ruling，不让 now 比缺省更严）
            low = [s for s in cands if levels == "now" and _low_level(s) and reach.get(s.card_id, s.level) > s.level]
            cands = [s for s in cands if s not in low]
            if not cands:
                why = (f"其余 {attr} SP 卡现在等级低于满级的 {LOW_LEVEL:.0%}：{'、'.join(map(_low_desc, low))}"
                       if low else f"你没有更多 {attr} SP 卡")  # fmt: skip
                shortages.append(f"{attr} SP 卡只有 {count(picked, attr)} 张（要 {need} 张）：{why}")
                break

            def keeps_needs(s: ss.Slot, cand: ss.Slot, picked=picked, attr=attr) -> bool:
                """换下 s、换上 cand 以后：这个属性的 SP 卡要真的变多（换下的不能也是这个属性的 SP 卡，
                否则两张同属性 SP 卡会来回换、死循环），已经够数的属性不能变得不够。"""
                rest = [x for x in picked if x is not s] + [cand]
                if count(rest, attr) <= count(picked, attr):
                    return False
                return all(count(rest, a) >= min(n, count(picked, a)) for a, n in needs)

            # 按推荐率依次试候选：排第一的换不进来（比如只有副属性 SP），后面的全属性 SP 可能换得进（CodeRabbit #214）
            cand, out_cands = None, []
            for c in cands:
                if out_cands := [s for s in picked if keeps_needs(s, c)]:
                    cand = c
                    break
            if cand is None:
                shortages.append(f"{attr} SP 卡凑不到 {need} 张：换谁都会让别的属性 SP 不够")
                break
            # 先换不是 SP 卡的，再换排名最靠后的
            drop = max(out_cands, key=lambda s: (not sp_attrs(s), rank[id(s)]))
            picked = [cand if s is drop else s for s in picked]
            swaps.append(
                {"out": drop.name, "out_id": drop.card_id, "in": cand.name, "in_id": cand.card_id, "for": attr}
            )
    picked.sort(key=lambda s: rank[id(s)])

    # 租借格：有实机租借列表时挑推荐率最高的；没有时按「可租到的满级 SSR」估一张（开局时 rental.py 照旧按价值从实际列表挑）
    rentals = [s for s in (ss.make_slot(e, rental=True) for e in inventory.get("rentals") or []) if s]
    estimated = False
    if not rentals and size >= 6:
        rentals = [s for s in (ss.make_slot(e, rental=True) for e in ss.virtual_rentals()) if s]
        estimated = True
    have = {s.card_id for s in picked}
    rental = max((s for s in rentals if s.card_id not in have),
                 key=lambda s: (shares.get(s.card_id, 0.0), ss.card_value(s, sp0)[0]), default=None)  # fmt: skip
    # 选卡按能升到的等级；写进方案的是现在的等级（11-28 review：原来写的是能升到的等级，Lv1 的卡在考试搜索里按 Lv40 模拟）
    picked_real = [real.get(s.card_id, s) for s in picked]
    full = picked_real + ([rental] if rental else [])
    total, sp = ss.formation_value(full)

    def describe(s: ss.Slot) -> dict:
        d = ss._describe(real.get(s.card_id, s) if not s.rental else s, sp)
        if not s.rental:
            d["level_now"] = d["level"]  # 旧字段：现在的等级（同 level）
            d["level_reach"] = reach.get(s.card_id, s.level)
        d.update(share=shares.get(s.card_id), share_eff=round(shares.get(s.card_id, 0.0) * _level_ratio(s), 4),
                 sp_attrs=sorted(sp_attrs(s)), swapped_in=any(w["in_id"] == s.card_id for w in swaps))  # fmt: skip
        return d

    return {
        "method": "rate",
        "main_attr": main,
        "sub_attr": sub,
        "value": round(total),
        "sp_lessons": {a: round(v, 1) for a, v in sp.items()},
        "own": [describe(s) for s in picked],
        "rental": describe(rental) if rental else None,
        "rental_estimated": estimated and rental is not None,
        "counts": {a: sum(s.attr == a for s in full) for a in ("Vo", "Da", "Vi")},
        "sp_cards": {a: count(picked, a) for a in ("Vo", "Da", "Vi")},
        "need": {main: need_main, sub: need_sub},
        "swaps": swaps,
        "shortages": shortages,
        "excluded": excluded,
    }


def missing(shares: dict[str, float], inventory: dict, plan_ids: set[str], *, top: int = MISSING_TOP) -> list[dict]:
    """推荐率前 top 张里你没有、或不用重复卡能升到的等级太低（< 满级 × LOW_LEVEL，要靠重复卡突破）的卡：
    [{id, name, attr, share, sp_attrs, have: None | 现在等级, reach: 能升到的等级, full, instead}]。
    instead = 方案里同属性、推荐率最低的那张（现在顶替它的）。光是等级低、升级就够的不算缺。"""
    from hiro.state.context import catalog

    inv = {e.get("support_card_id"): e for e in ss.normalize_inventory(inventory).get("cards") or []}
    cat = catalog()
    plan = []
    for cid in plan_ids:
        try:
            plan.append((cid, cat.one("SupportCard", cid)))
        except Exception:  # noqa: BLE001
            continue
    out = []
    for cid, share in sorted(shares.items(), key=lambda kv: -kv[1])[:top]:
        full = ss.guide_full_level(cid)
        mine = inv.get(cid)
        level = int(mine.get("level") or 1) if mine else None
        reach = reachable_level(mine) if mine else None
        if reach is not None and (not full or reach >= full * LOW_LEVEL):
            continue
        slot = ss.make_slot({"support_card_id": cid, "level": full or 60})
        if slot is None:  # プラン不一致：这个偶像用不了
            continue
        same = [(shares.get(p, 0.0), row["name"], p) for p, row in plan
                if p != cid and ss.ATTR_OF.get(row.get("type")) == slot.attr]  # fmt: skip
        # 已经在方案里（只是等级低）：没有谁在顶替它
        low = min(same) if same and cid not in plan_ids else None
        out.append({"id": cid, "name": slot.name, "attr": slot.attr, "share": share, "sp_attrs": sorted(sp_attrs(slot)),
                    "have": level, "reach": reach, "full": full, "instead": low[1] if low else None, "instead_id": low[2] if low else None})  # fmt: skip
    return out
