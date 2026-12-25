"""开局编成方案：支援卡 + 回忆一起按社区规则选，写成 conf/formation-plan.json，开局时按它用编成号、做核对、告诉决策器回忆带哪些卡。

流程（用户 2026-11-06：选择 + 方案 + 开局核对；自动写编成位留到下一步）：
1. 读库存：支援卡 reports/live/support-inventory.json（tools.support_inventory），回忆 reports/live/memory-inventory.json
   （tools.memory_inventory）。
2. 按偶像卡定方案（プラン）、流派（memory_priority.profile_for_idol）和默认主属性，
   支援卡有排行榜统计时按推荐率排再保证 SP 卡（support_rank.choose_by_rate），没有时走 support_select.choose_main
   （三属性各组一次，ep02 逆练门槛）；回忆有排行榜统计时按使用率排（formation.select_memories 的 rate，用户 12-01），
   没有时按流派表 + A/B 栏。HIRO_PLAN_METHOD=value 两样都退回估值选法。
3. 写方案：选了哪几张、理由、次优方案差多少，以及要存进的编成号（--support-set / --memory-set，用户在游戏里把方案存进这两个编成位）。
4. 开局：hiro.formation_env 读到方案就用它的编成号和回忆卡；kaa_patches 在第 2 步核对支援卡、第 3 步核对回忆编成号，对不上就停（不开局）。

租借格：库存里没有实机租借列表时，按「可租到的满级 SSR」（support_select.virtual_rentals：方案一致的全部 SSR，Lv60）
当候选，和自己的卡一起评估 6 格（主属性 4 张 [ep08]、最多 1 张租借；协调 11-17）。开局第 2 步按编成价值从实际租借列表挑（rental.py）。

用法：
    PYTHONPATH=src .venv/bin/python -m hiro.brain.formation_plan --idol i_card-skin-shro-3-007 --support-set 20 --memory-set 20
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

PLAN_PATH = "conf/formation-plan.json"
REPORT_PATH = "reports/live/formation-plan.md"
SUPPORT_INVENTORY = "reports/live/support-inventory.json"
MEMORY_INVENTORY = "reports/live/memory-inventory.json"
ATTRS = ("Vo", "Da", "Vi")
GROWTH_KEY = {
    "Vo": "produceVocalGrowthRatePermil",
    "Da": "produceDanceGrowthRatePermil",
    "Vi": "produceVisualGrowthRatePermil",
}
# 项目里已经定过的主属性（用户 / 决策-07：Campus 広 主 Da，虽然成长率 Vo 最高）；其他偶像默认按成长率最高的属性
DEFAULT_MAIN = {"i_card-shro-3-007": "Da"}
# 按模式的默认主属性，优先于 DEFAULT_MAIN（用户 11-20：Campus 広 在初里主 Vo，初 LEGEND 排行榜 89% 是 Vo 最高；
# 主 Da（决策-07）是 H.I.F 的决定，H.I.F 和 N.I.A 照旧，N.I.A 等用户再定）
DEFAULT_MAIN_BY_MODE = {("i_card-shro-3-007", "hajime"): "Vo"}


def default_main(idol_card: str, mode: str | None = None) -> str | None:
    """项目已定的默认主属性：按模式的（DEFAULT_MAIN_BY_MODE）> DEFAULT_MAIN；都没有 None。mode 是 produce id（produce-002）或家族名（hajime）。"""
    from hiro.state.modes import family

    cid = idol_card.replace("i_card-skin-", "i_card-")
    fam = family(mode) or mode
    return DEFAULT_MAIN_BY_MODE.get((cid, fam)) or DEFAULT_MAIN.get(cid)


# 回忆属性词条的作用基数（memory_priority.PARAM_GAINS / PARAM_FINALS 按主属性 / 第二 / 第三属性重排；数值取自 main8，粗估）
GAIN_BY_RANK = (2900, 1900, 950)
FINAL_BY_RANK = (3150, 2170, 1170)


def idol_info(idol: str, main_attr: str | None = None, mode: str | None = None) -> dict:
    """偶像卡（可以是 skin id）→ {idol_card_id, name, plan, effect, profile, profile_caveat, default_main, attr_order, main_why}。
    默认主属性：显式指定 > 偶像卡攻略的 formation.main_attr（mode 给了初 / N.I.A 的 produce id 时；广要 HIRO_GUIDES_HIRO=1）>
    DEFAULT_MAIN > 成长率最高。"""
    from hiro.brain.idol_know import main_attr as guide_main
    from hiro.state.context import catalog
    from hiro.state.memory_priority import profile_for_idol

    cid = idol.replace("i_card-skin-", "i_card-")
    row = catalog().one("IdolCard", cid)
    growth = {a: row.get(GROWTH_KEY[a]) or 0 for a in ATTRS}
    guided = None if main_attr else guide_main(mode, cid)
    fixed = default_main(cid, mode)
    default = main_attr or (guided[0] if guided else None) or fixed or max(ATTRS, key=lambda a: growth[a])
    main_why = (
        "指定" if main_attr else f"攻略 {guided[1]}" if guided else "项目已定（按模式）" if fixed else "成长率最高"
    )
    profile, caveat = profile_for_idol(cid)
    order = [default] + sorted((a for a in ATTRS if a != default), key=lambda a: -growth[a])
    return {"idol_card_id": cid, "name": row.get("name"), "plan": row["planType"], "effect": row.get("examEffectType"),
            "profile": profile, "profile_caveat": caveat, "default_main": default, "attr_order": order, "growth": growth, "main_why": main_why}  # fmt: skip


def _fam_diff(mode: str | None) -> tuple[str | None, str | None]:
    from hiro.state.modes import MODES

    m = MODES.get(mode or "")
    return (m.family, m.difficulty) if m is not None else (None, None)


def _plan_lookup(mode: str | None, idol_card: str, decision: str):
    """出方案用的攻略查询：同 idol_know.lookup，但 H.I.F 不看 HIRO_HIF_GUIDES（那个开关管培育里按攻略做决定；
    编成类条目是排行榜数据，出方案时直接用，同 guides.ranking_stats）。HIRO_PLAN_GUIDES=0 不读攻略包。"""
    from hiro.brain import guides

    fam, diff = _fam_diff(mode)
    if fam is None or os.environ.get("HIRO_PLAN_GUIDES", "1") == "0":
        return []
    try:
        return guides.lookup(mode=fam, difficulty=diff, idol_card=idol_card, decision=decision)
    except Exception:  # noqa: BLE001  攻略包坏了不影响出方案
        return []


def guide_shares(mode: str | None, idol_card: str, decision: str) -> dict[str, float]:
    """攻略推荐 → {卡 id: 排行榜占比}（formation.support / formation.memory）。这张卡没有条目时用同流派的合并条目
    （guides.style_average）；写死权重的条目（written）按 weight / 100 折成占比。没给模式、HIRO_PLAN_GUIDES=0 返回 {}。
    只给估值选法（没有排行榜统计或 HIRO_PLAN_METHOD=value）加分用，照旧经 idol_know.lookup（H.I.F 受 HIRO_HIF_GUIDES 管），
    保持 value 选法的结果不变；按使用率排见 guides.ranking_stats。"""
    import os

    if not mode or os.environ.get("HIRO_PLAN_GUIDES", "1") == "0":
        return {}
    from hiro.brain import guides
    from hiro.brain.idol_know import lookup

    out: dict[str, float] = {}
    for it in guides.merge(lookup(mode, idol_card, decision)):
        if it.side != "prefer":
            continue
        st = it.fields.get("stat")
        share = st.get("share") if isinstance(st, dict) else None  # 条目坏了（stat 不是 dict）：当没有
        if share is None and it.fields.get("weight") is not None:
            share = float(it.fields["weight"]) / 100
        if share:
            out[it.id] = round(float(share), 4)
    return out


def param_bases(attr_order: list[str]) -> tuple[dict, dict]:
    """主属性 / 第二 / 第三属性 → 回忆词条的作用基数与预计结束值。"""
    return dict(zip(attr_order, GAIN_BY_RANK)), dict(zip(attr_order, FINAL_BY_RANK))


def _load(path: str | Path | None):
    if not path:
        return None
    p = Path(path)
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None


def build(idol: str, *, support_inventory: dict | None, memory_inventory: dict | list | None, support_set: int | None = None,
          memory_set: int | None = None, main_attr: str | None = None, fixed_main: bool = False, mode: str | None = None,
          sp_main: int | None = None, sp_sub: int | None = None, support_levels: str = "reach") -> dict:  # fmt: skip
    """库存 → 编成方案（dict，写进 conf/formation-plan.json 的就是它）。main_attr：默认主属性（fixed_main 时不比较逆练）。
    mode：初 / N.I.A / H.I.F 的 produce id（给了就查偶像卡攻略：默认主属性 + 支援卡 / 回忆推荐对照，见 guide_check）。
    支援卡：这个模式有排行榜统计时按推荐率排、再保证 SP 卡数量（support_rank；sp_main / sp_sub 缺省 2 / 1，用户 11-27），
    没有统计（或 HIRO_PLAN_METHOD=value）时照旧按估值选（support_select.choose_main）。
    support_levels：推荐率选法按哪个等级排（support_rank.choose_by_rate 的 levels）；"now" = 玩家选了不升级，方案记 support.levels。"""
    from hiro.brain import support_select as ss
    from hiro.brain.formation import select_memories

    info = idol_info(idol, main_attr, mode)
    out = {
        "version": PLAN_VERSION,
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        "idol": info,
        "profile": info["profile"],
        "mode": mode,
        "notes": [],
    }
    if info["profile_caveat"]:
        out["notes"].append(info["profile_caveat"])

    # ---- 支援卡
    sup: dict = {"set": support_set}
    if support_inventory:
        inv = ss.normalize_inventory(support_inventory)
        has_rentals = bool(inv.get("rentals"))
        if not has_rentals:  # 没有实机租借列表：按可租到的满级 SSR 估租借格，一起评估 6 格（协调 11-17）
            inv = dict(inv, rentals=ss.virtual_rentals())
        size, main_count = 6, 4
        # 主属性来自攻略站（formation.main_attr 是前 100 名的统计，已经含成长率 / 审查基准）时不逆练：
        # 11-24 標 麻央 攻略 Vo，按支援卡价值逆练成 Da（Da 卡价值高 309），但麻央成长率 Vo 22% / Vi 18% / Da 6%、
        # 选拔审查基准 Vo 45% / Vi 30% / Da 25%，Da 是最差的主属性，选拔第 3 场只打到过线的 57%
        guided = str(info.get("main_why") or "").startswith("攻略")
        sup_guide = guide_shares(mode, info["idol_card_id"], "formation.support")
        from hiro.brain import support_rank as sr
        from hiro.state.modes import MODES

        m = MODES.get(mode or "")
        shares, share_src = (
            sr.ranking_shares(m.family, m.difficulty, info["idol_card_id"]) if m is not None else ({}, "")
        )
        use_rate = bool(shares) and os.environ.get("HIRO_PLAN_METHOD", "rate") != "value"
        if sup_guide and not use_rate:
            out["notes"].append(f"支援卡按攻略推荐加分（{len(sup_guide)} 张有排行榜占比，占比 × {ss.GUIDE_WEIGHT:g}）")
        if support_levels == "now" and not use_rate:
            out["notes"].append(
                "支援卡没升级：这次按估值选（没有排行榜统计或指定了估值选法），估值本来就按现在的等级算"
            )
        if use_rate:
            main = info["default_main"]
            sub = next(a for a in info["attr_order"] if a != main)
            need_main = sr.NEED_MAIN if sp_main is None else sp_main
            need_sub = sr.NEED_SUB if sp_sub is None else sp_sub
            with ss.using(main, info["plan"]):
                r = sr.choose_by_rate(inv, shares, main=main, sub=sub, need_main=need_main, need_sub=need_sub, size=size,
                                      levels=support_levels)  # fmt: skip
            r = dict(r, main_attr_why=f"{info['main_why']} 主属性 {main}，副属性 {sub}（成长率第二）")
            out["notes"].append(f"支援卡按{share_src}的推荐率排，再保证 SP 卡：{main} 至少 {need_main} 张、{sub} 至少 {need_sub} 张"
                                "（全属性 SP 两边都算）")  # fmt: skip
            if support_levels == "now":
                out["notes"].append(
                    f"支援卡没升级：按现在的等级排，补 SP 不用等级低（低于满级的 {sr.LOW_LEVEL:.0%}）的卡"
                )
            out["notes"].extend(r.get("shortages") or [])
        elif fixed_main or guided:
            with ss.using(info["default_main"], info["plan"], main_count, guide=sup_guide):
                r = ss.choose(inv, size=size)
            r = dict(
                r,
                main_attr_why=f"{'指定' if fixed_main else info['main_why']} 主属性 {info['default_main']}（不比较逆练）",
            )
        else:
            with ss.using(guide=sup_guide):
                r = ss.choose_main(
                    inv,
                    plan=info["plan"],
                    default_attr=info["default_main"],
                    size=size,
                    main_count=main_count,
                    growth=info.get("growth"),
                )
        if "error" in r:
            sup["error"] = r["error"]
            sup["main_attr_candidates"] = r.get("main_attr_candidates")
        else:
            sup.update(main_attr=r["main_attr"], value=r["value"], own=r["own"], rental=r.get("rental"), counts=r["counts"],
                       sp_lessons=r.get("sp_lessons"), runner_up=r.get("runner_up"), excluded=r.get("excluded"),
                       main_attr_candidates=r.get("main_attr_candidates"), main_attr_why=r.get("main_attr_why"))  # fmt: skip
            if use_rate:
                sup.update(method="rate", share_source=share_src, sub_attr=r["sub_attr"], sp_cards=r["sp_cards"],
                           sp_need=r["need"], swaps=r["swaps"], shortages=r["shortages"])  # fmt: skip
                if support_levels != "reach":  # 缺省不记，旧方案文件逐字节不变
                    sup["levels"] = support_levels
                ids = {str(o.get("support_card_id")) for o in r["own"] if isinstance(o, dict)}
                with ss.using(r["main_attr"], info["plan"]):  # プラン不一致的判断按这个偶像的方案（不是缺省的广）
                    sup["missing"] = sr.missing(shares, support_inventory, ids)
            if not has_rentals:
                sup["rental_estimated"] = True
                sup["rental_rule"] = {"attr": (r.get("rental") or {}).get("attr") or r["main_attr"],
                                      "why": "租借格按「可租到的满级 SSR」估（Lv60，偏乐观）；开局第 2 步按编成价值从实际租借列表挑 [ep08]"}  # fmt: skip
            out["notes"].extend(r.get("notes") or [])
            if all(all(w.startswith("事件") for w in o.get("why") or []) for o in r["own"]):
                out["notes"].append(
                    "支援卡技能数据缺失（只算到支援事件收益）：支援卡方案只按事件、属性、等级排，不可靠，建议手动挑"
                )
    else:
        sup["error"] = "没有支援卡库存：先到「资料库 → 扫描」点「扫描支援卡」（或一键全收集）"
    out["support"] = sup
    out["main_attr"] = sup.get("main_attr") or info["default_main"]

    # ---- 回忆（词条基数按最终主属性排）
    order = [out["main_attr"]] + [a for a in info["attr_order"] if a != out["main_attr"]]
    gains, finals = param_bases(order)
    mem: dict = {"set": memory_set}
    if memory_inventory:
        # 回忆也按排行榜使用率排（用户 12-01，同支援卡；千奈按借来的强气表选成 4 张メンタル、选拔①没有打分卡），
        # 没有统计或 HIRO_PLAN_METHOD=value 时照旧按流派表 + 估值（攻略占比加分）
        from hiro.brain import guides

        fam, diff = _fam_diff(mode)
        rate, rate_src = guides.ranking_stats(fam, diff, info["idol_card_id"], "formation.memory") if fam else ({}, "")
        by_rate = bool(rate) and os.environ.get("HIRO_PLAN_METHOD", "rate") != "value"
        mem_guide = {} if by_rate else guide_shares(mode, info["idol_card_id"], "formation.memory")
        r = select_memories(memory_inventory, gains=gains, finals=finals, plan=info["plan"], profile=info["profile"],
                            guide=mem_guide, rate=rate if by_rate else None)  # fmt: skip
        mem.update(chosen=r.get("chosen") or [], total=r.get("total"), runner_up=r.get("runner_up"), notes=r.get("notes") or [],
                   farm=r.get("farm") or [], skipped=r.get("skipped") or [], not_chosen=r.get("not_chosen") or [],
                   missing=r.get("missing") or [], unsure=r.get("unsure") or 0,
                   scan_incomplete=bool(r.get("scan_incomplete")))  # fmt: skip
        if by_rate:
            mem.update(method="rate", share_source=rate_src)
            out["notes"].append(
                f"回忆按{rate_src}的使用率排（前排多半带强化过的、你这份没强化时打折），排行里没有的卡按流派表补位"
            )
        mem["cards"] = [c["card_id"] for c in mem["chosen"]]
        if not mem["chosen"]:
            mem["error"] = "回忆库存里没有能用的回忆"
    else:
        mem["error"] = "没有回忆库存：先到「资料库 → 扫描」点「扫描回忆」（或一键全收集）"
        mem["cards"] = []
    out["memory"] = mem
    if mode:
        out["guide_check"] = guide_check(mode, info["idol_card_id"], sup, mem, support_inventory, memory_inventory)
        out["notes"].extend(out["guide_check"].get("notes") or [])
    return out


def _share(v) -> float:
    """攻略包里的 share 可能是数字字符串（guides._ranking_stats 照收）：转成数，转不了按 0。"""
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _card_name(cid: str, decision: str) -> str:
    """提醒里写卡名，不把 p_card-… / s_card-… 露给玩家；主数据里查不到时退回 id。"""
    from hiro.state.context import catalog

    try:
        if decision == "formation.support":
            return catalog().one("SupportCard", cid)["name"]
        return catalog().card(cid, 0)["name"]
    except Exception:  # noqa: BLE001
        return cid


def guide_check(mode: str, idol_card: str, sup: dict, mem: dict, support_inventory, memory_inventory) -> dict:
    """偶像卡攻略的 formation.support / formation.memory 推荐 和 这份方案对照（设计文档 4.9-3：具体选哪张由数字小广按库存和估值算，
    攻略只给推荐、卡池要求和依据）。列出：推荐里库存有、方案也选了的；推荐里库存有、方案没选的（写进 notes 提醒人看）；推荐里库存没有的。"""
    from hiro.brain import guides
    from hiro.brain import support_select as ss
    from hiro.brain.formation import owned_memory_cards

    chosen_sup = {o.get("support_card_id") for o in (sup.get("own") or []) if isinstance(o, dict)} - {None}
    owned_sup = {
        c.get("support_card_id") for c in ss.normalize_inventory(support_inventory or {}).get("cards") or []
    } - {None}
    chosen_mem = set(mem.get("cards") or [])
    owned_mem = owned_memory_cards(memory_inventory) if memory_inventory else None  # 没给库存：不知道有没有（None）
    out = {"notes": []}
    for decision, chosen, owned in (
        ("formation.support", chosen_sup, owned_sup),
        ("formation.memory", chosen_mem, owned_mem),
    ):
        rows = []
        for it in guides.merge(_plan_lookup(mode, idol_card, decision)):
            if it.side != "prefer":
                continue
            have = None if owned is None else it.id in owned
            st = it.fields.get("stat")
            share = st.get("share") if isinstance(st, dict) else None  # 条目坏了（stat 不是 dict）：当不知道使用率
            rows.append({"id": it.id, "chosen": it.id in chosen, "owned": have, "role": it.fields.get("role"), "entry": it.entry.id,
                         "share": share})  # fmt: skip
        out[decision] = rows
        miss = [r for r in rows if r["owned"] and not r["chosen"]]
        if decision == "formation.memory" and mem.get("method") == "rate":
            # 按使用率排时有、没选的多半只是使用率比方案里的都低（意料之中，不提醒）；
            # 使用率更高却没选的（这份没强化 / 中间试验后才入手）才提醒（「缺的回忆」里写了差在哪）
            low = min((_share(c.get("share")) for c in mem.get("chosen") or []), default=0.0)
            miss = [r for r in miss if r["share"] is None or _share(r["share"]) > low]  # 不知道使用率的照旧提醒
        miss = [_card_name(r["id"], decision) for r in miss][:5]
        if miss:
            what = {"formation.support": "支援卡", "formation.memory": "回忆"}[decision]
            rate = (sup if decision == "formation.support" else mem).get("method") == "rate"
            how = (
                {"formation.support": "按推荐率 / SP 数量没选", "formation.memory": "按使用率没选"}[decision]
                if rate
                else "按估值没选"
            )
            out["notes"].append(f"{what}：攻略推荐、库存里有但方案没选的：{'、'.join(miss)}（{how}，人看一下）")
    return out


def _missing_dest(m: dict) -> str:
    """缺的回忆拿到后放哪（formation.missing_memories 的 in_plan / fills_empty / instead / alone_instead）。"""
    if m.get("in_plan"):
        return "（这张卡已在方案里，换成更好的一份）"
    if m.get("fills_empty"):
        return "；拿到就放进空位"
    if m.get("instead"):
        return f"；现在顶替它的：{m['instead']}"
    if m.get("alone_fills_empty"):
        return "；只拿到它时放进空位（上面几张也拿到的话排不进）"
    if m.get("alone_instead"):
        return f"；只拿到它时顶替：{m['alone_instead']}（上面几张也拿到的话排不进）"
    return "；比方案里的卡使用率都低，拿到也排不进"


def format_report(plan: dict) -> str:
    """方案 → 给人看的 markdown（编成截图确认时对照用）。"""
    from hiro.state.memory_priority import PROFILES

    info, sup, mem = plan["idol"], plan["support"], plan["memory"]
    prof = PROFILES[plan["profile"]]
    lines = [f"# 开局编成方案：{info['name']}（{info['idol_card_id']}）", "",
             f"- 方案 {info['plan'].replace('ProducePlanType_', '')}，流派 {prof['name']}（社区依据 {'、'.join(prof['sources'])}）",
             f"- 主属性 {plan['main_attr']}" + (f"（{sup['main_attr_why']}）" if sup.get("main_attr_why") else ""), ""]  # fmt: skip
    lines += ["## 支援卡" + (f"（存进编成 {sup['set']}）" if sup.get("set") else "（编成号未指定）"), ""]
    if sup.get("error"):
        lines.append(f"没有方案：{sup['error']}")
    else:
        from hiro.brain import support_upgrade

        rate = sup.get("method") == "rate"
        upgrade = support_upgrade.upgrade_items(sup) if rate else []
        pt_of = {u["support_card_id"]: u["pt"] for u in upgrade}
        for i, o in enumerate(sup["own"], 1):
            if rate:
                sp = f"，{'/'.join(o['sp_attrs'])} SP" if o.get("sp_attrs") else ""
                share = f"推荐率 {o['share']:.0%}" if o.get("share") else "排行榜里没有"
                swapped = "（为补 SP 换上）" if o.get("swapped_in") else ""
                lv = f"Lv{o['level']}"
                now = o["level_now"] if o.get("level_now") is not None else o["level"]
                reach = o.get("level_reach") or o["level"]  # 旧方案没有 level_reach、level 是能升到的等级
                if now < reach:
                    pt = pt_of.get(str(o.get("support_card_id")))
                    tail = "没升级，按现在的等级排）" if sup.get("levels") == "now" else "先升级）"
                    lv = f"Lv{now}（能升到 {reach}" + (f"，约 {pt:,} Pt" if pt is not None else "") + f"，{tail}"
                lines.append(f"{i}. {o['attr']} **{o['name']}** {lv}，{share}{sp}{swapped}")
            else:
                lines.append(
                    f"{i}. {o['attr']} **{o['name']}** Lv{o['level']}，价值 {o['value']}：{'；'.join(o['why'][:4])}"
                )
        if sup.get("rental"):
            est = "（估：按满级 SSR，开局按实际列表挑）" if sup.get("rental_estimated") else ""
            lines.append(f"6. 租借 {sup['rental']['name']}（价值 {sup['rental']['value']}）{est}")
        elif sup.get("rental_rule"):
            lines.append(f"6. 租借格：{sup['rental_rule']['why']}")
        lines.append(
            f"\n总价值 {sup['value']}，属性分布 {sup['counts']}，主属性课程走 SP 约 {sup.get('sp_lessons')} 次"
        )
        if sup.get("main_attr_candidates"):
            lines.append("各属性当主属性：" + "，".join(f"{a} {v}" for a, v in sup["main_attr_candidates"].items()))
        if sup.get("runner_up"):
            ru = sup["runner_up"]
            lines.append(f"次优：不带 {ru['without']}、换 {ru['replace_with']}，低 {ru['gap']}")
        if sup.get("excluded"):
            lines.append("プラン不一致、不能带：" + "、".join(str(e["support_card_id"]) for e in sup["excluded"]))
        if rate:
            need = sup.get("sp_need") or {}
            have = sup.get("sp_cards") or {}
            lines.append("SP 卡：" + "，".join(f"{a} {have.get(a, 0)} / {n}" for a, n in need.items()))
            for w in sup.get("swaps") or []:
                lines.append(f"为补 {w['for']} SP：{w['out']} → {w['in']}")
            if upgrade and (total := support_upgrade.total_pt(upgrade)) is not None:
                lines.append(f"先升级的卡合计约 {total:,} Pt（支援卡强化 Pt，升到当前突破上限）")
        if sup.get("missing"):
            lines += ["", "### 缺的卡（推荐率高，你没有或要重复卡才能升上去）", ""]
            for m in sup["missing"]:
                have = (
                    f"有，现在最高只能到 Lv{m['reach']}/{m['full']}（再往上要重复卡突破）" if m.get("have") else "没有"
                )
                sp = f"，{'/'.join(m['sp_attrs'])} SP" if m.get("sp_attrs") else ""
                inst = f"；现在顶替它的：{m['instead']}" if m.get("instead") else ""
                lines.append(f"- {m['attr']} {m['name']}：推荐率 {m['share']:.0%}{sp}，{have}{inst}")
    lines += ["", "## 回忆" + (f"（存进メモリー編成 {mem['set']}）" if mem.get("set") else "（编成号未指定）"), ""]
    if mem.get("error"):
        lines.append(f"没有方案：{mem['error']}")
    else:
        mem_rate = mem.get("method") == "rate"
        target = None if mem_rate else prof["ab_target"]
        if mem_rate:
            lines.append(f"按{mem.get('share_source') or '排行榜'}的使用率排\n")
        if target:
            lines.append(
                f"社区配比：A 栏（一次性压缩 / 过牌）{target[0]} 张、B 栏（循环核心，要强化 / 定制）{target[1]} 张\n"
            )
        for i, c in enumerate(mem["chosen"], 1):
            col = f"{c['slot']} 栏，" if c.get("slot") else ""
            when = "开局" if c["timing"] == "start" else "中间试验后" if c["timing"] == "mid" else "时机未读出"
            lines.append(
                f"{i}. **{c['name']}{'+' * (c['upgrade'] or 0)}**（回忆 {c['id']}，{col}{c.get('role') or '表外卡'}；{when}入手）"
            )
            if mem_rate:
                lines.append(f"   - 回忆质量 {c['quality']}；{'；'.join(c['why']) or '无定制 / 能力信息'}")
            else:
                lines.append(
                    f"   - 社区 {'、'.join(c['sources']) or '—'}；优先度 {c['weight']}，回忆质量 {c['quality']}；{'；'.join(c['why']) or '无定制 / 能力信息'}"
                )
        if mem.get("runner_up"):
            ru = mem["runner_up"]
            lines.append(f"\n次优：{ru['swap']}，总分低 {ru['gap']}")
        if mem.get("notes"):
            lines.append("注意：" + "；".join(mem["notes"]))
        if mem.get("farm"):
            lines += [
                "",
                "值得刷的回忆：",
                *[f"- {f['name']}（现有 {f['owned']} 份）：{'；'.join(f['want'])}" for f in mem["farm"][:6]],
            ]
    if mem.get("missing"):  # 一张能用的回忆都没有（上面写「没有方案」）时也列：这时最需要知道缺什么、要不要重扫
        lines += ["", "### 缺的回忆（使用率高，你没有或你的那份不够好）", ""]
        if any(m.get("have") is None for m in mem["missing"]):  # 有「库存没有」的卡时，库存读得不全要提醒
            doubt = (["回忆库存扫描没读完 / 有漏行（重扫回忆库存）"] if mem.get("scan_incomplete") else []) + (
                [
                    f"有 {mem['unsure']} 条扫描可疑 / 卡名读不出的记录（可疑的重扫可能读对；卡名读不出的要人在游戏里看一眼）"
                ]
                if mem.get("unsure")
                else []
            )
            if doubt:
                lines.append(f"下面「库存没有」的卡可能其实有：{'；'.join(doubt)}。\n")
        for m in mem["missing"]:
            lines.append(f"- {m['name']}：使用率 {m['share']:.0%}，{'；'.join(m['why'])}{_missing_dest(m)}")
    if plan.get("notes"):
        lines += ["", "## 说明", "", *[f"- {n}" for n in plan["notes"]]]
    lines += ["", "## 开局前", "",
              "1. 在游戏里把上面的支援卡、回忆存进对应编成位（不要覆盖自己常用的编成），截图确认。",
              "2. 开局时程序读 conf/formation-plan.json：用这两个编成号，回忆带的卡交给决策器；第 2 步核对支援卡、第 3 步核对回忆编成号，对不上就停。"]  # fmt: skip
    return "\n".join(lines) + "\n"


def write(plan: dict, path: str | Path = PLAN_PATH, report: str | Path | None = REPORT_PATH) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
    if report:
        r = Path(report)
        r.parent.mkdir(parents=True, exist_ok=True)
        r.write_text(format_report(plan), encoding="utf-8")


def load(path: str | Path | None = None) -> dict | None:
    """读方案；没有文件、坏文件返回 None（开局沿用原来的编成号）。"""
    try:
        return _load(path or PLAN_PATH)
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------- 按「偶像卡 × 模式」存方案（2026-11-26）
# 方案存在 <目录>/plans/<模式>/<偶像卡>.json；<目录>/formation-plan.json 是「当前方案」（开局核对、写编成都读它），
# 开局前把这一局用的那份复制过去。version 2 的方案要写进游戏后（mark_written）才放行开局；以前的方案（没有 version 2）照旧。
PLAN_VERSION = 2
CURRENT = "formation-plan.json"
PRODUCE_OF = {("hajime", None): "produce-001", ("hajime", "regular"): "produce-001", ("hajime", "pro"): "produce-002",
              ("hajime", "master"): "produce-003", ("hajime", "legend"): "produce-006", ("nia", None): "produce-004",
              ("nia", "pro"): "produce-004", ("nia", "master"): "produce-005", ("hif", None): "produce-007"}  # fmt: skip


def produce_of(family: str, difficulty: str | None = None) -> str | None:
    """模式 + 难度 → produce id（查攻略用）。H.I.F 不分难度，按选拔。"""
    return PRODUCE_OF.get((family, None if family == "hif" else difficulty)) or PRODUCE_OF.get((family, None))


def plan_family(plan: dict) -> str | None:
    """方案是给哪个模式出的（plan["family"]，旧方案没写时按 plan["mode"] 的 produce id 推）。"""
    from hiro.state.modes import family

    return (
        plan.get("family")
        or family(plan.get("mode"))
        or (plan.get("mode") if plan.get("mode") in ("hajime", "nia", "hif") else None)
    )


def plan_key_path(root: Path, idol: str, fam: str) -> Path:
    return Path(root) / "plans" / fam / f"{idol.replace('i_card-skin-', 'i_card-')}.json"


def home_of(plan_file: str | Path) -> Path:
    """方案文件所在的 HIRO_HOME：当前方案 <目录>/formation-plan.json → <目录>；按偶像卡存的 <目录>/plans/<模式>/<偶像卡>.json → <目录>。
    11-29：开局任务改读按偶像卡存的那份（jobs.child_env 固定下来），登记编成位、改名记录要回到 HIRO_HOME 根上。"""
    p = Path(plan_file).resolve().parent
    return p.parent.parent if p.parent.name == "plans" else p


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def activate(root: Path, plan: dict) -> None:
    """设为当前方案。当前方案原来是别的偶像的、又没有按模式存过的副本（旧格式，或不带 --mode 出的）时，
    先收进 plans/_legacy/<偶像卡>.json 免得丢（_legacy 里已有同一张卡的旧文件就用这份更新的覆盖）。"""
    root = Path(root)
    cur = load(root / CURRENT)
    old = ((cur or {}).get("idol") or {}).get("idol_card_id")
    if cur and old and old != (plan.get("idol") or {}).get("idol_card_id"):
        fam = cur.get("family")
        if not fam or not plan_key_path(root, old, fam).is_file():
            _write_json(plan_key_path(root, old, "_legacy"), cur)
    _write_json(root / CURRENT, plan)


def save_plan(root: Path, plan: dict, fam: str) -> Path:
    """存进 plans/<模式>/<偶像卡>.json 并设为当前方案。"""
    plan = dict(plan, family=fam)
    path = plan_key_path(Path(root), (plan.get("idol") or {}).get("idol_card_id") or "", fam)
    _write_json(path, plan)
    activate(root, plan)
    return path


def find_plan(root: Path, idol: str, fam: str) -> tuple[dict, Path] | None:
    """这张卡 × 这个模式的方案：plans/<模式>/<偶像卡>.json；没有时看当前方案 / 收起来的旧方案（旧格式、同一张卡、没标模式或同模式）。"""
    root, cid = Path(root), idol.replace("i_card-skin-", "i_card-")
    path = plan_key_path(root, cid, fam)
    if (plan := load(path)) is not None:
        return plan, path
    for p in (root / CURRENT, plan_key_path(root, cid, "_legacy")):
        plan = load(p)
        if plan and (plan.get("idol") or {}).get("idol_card_id") == cid and plan_family(plan) in (None, fam):
            return plan, p
    return None


def inherited_sets(root: Path, fam: str) -> tuple[int | None, int | None]:
    """新方案的编成位号：这个模式最近一份方案用的；没有时用旧格式的当前方案（它没标模式）的。都没有 (None, None)。"""
    root = Path(root)
    cands = list((root / "plans" / fam).glob("*.json")) if (root / "plans" / fam).is_dir() else []
    plans = [x for x in (load(p) for p in cands) if x]
    cur = load(root / CURRENT)
    if cur and plan_family(cur) in (None, fam):
        plans.append(cur)
    plans = [x for x in plans if (x.get("support") or {}).get("set") and (x.get("memory") or {}).get("set")]
    if not plans:
        return None, None
    best = max(plans, key=lambda x: x.get("created") or "")
    return int(best["support"]["set"]), int(best["memory"]["set"])


def needs_write(plan: dict, fam: str, parts=("support", "memory")) -> bool:
    """新格式的方案还没把 parts（缺省支援卡和回忆都算）写进这个模式的游戏编成位（旧方案按以前的做法：认为玩家自己写好了）。"""
    done = set(((plan.get("written") or {}).get(fam) or {}).get("what") or ())
    return plan.get("version") == PLAN_VERSION and not set(parts) <= done


def unwritten(plan: dict, fam: str, parts=("support", "memory")) -> list[str]:
    """parts 里还没写进游戏的那几样（按 support、memory 的顺序）。旧方案不算。"""
    if plan.get("version") != PLAN_VERSION:
        return []
    done = set(((plan.get("written") or {}).get(fam) or {}).get("what") or ())
    return [w for w in ("support", "memory") if w in parts and w not in done]


USED_SLOTS = "formation-slots.json"  # 初星助手写进游戏过的编成号（按模式 × 支援卡 / 回忆），和当前方案放在同一个目录


def record_slots(root: str | Path, fam: str, sets: dict) -> None:
    """把初星助手写进游戏的编成号记一笔。方案文件会被同一位偶像的新方案盖掉（written 跟着丢），这里单独留底。
    D26（11-26 用户本人定）：「记录初星助手使用过的编号，都可以自己覆盖」——编成位都满了时，记过的号直接拿来覆盖。"""
    path = Path(root) / USED_SLOTS
    data = load(path) or {}
    fam_rec = dict(data.get(fam) or {})
    for what, n in sets.items():
        if n is None:
            continue
        fam_rec[what] = sorted({*map(int, fam_rec.get(what) or ()), int(n)})
    data[fam] = fam_rec
    _write_json(path, data)


def forget_slot(root: str | Path, fam: str, what: str, n: int) -> None:
    """撤掉 record_slots 记的一个号（N63 review：动手前记了号，结果一格都没改就失败，不能留着「初星助手写过」的记录）。"""
    path = Path(root) / USED_SLOTS
    data = load(path) or {}
    nums = [x for x in ((data.get(fam) or {}).get(what) or ()) if int(x) != int(n)]
    data.setdefault(fam, {})[what] = sorted({int(x) for x in nums})
    _write_json(path, data)


def recorded_slots(root: str | Path, fam: str, what: str) -> list[int]:
    """record_slots 记过的这个模式的支援卡 / 回忆编成号（从小到大）。"""
    rec = ((load(Path(root) / USED_SLOTS) or {}).get(fam) or {}).get(what) or ()
    return sorted({int(n) for n in rec})


RESERVED_SETS = (18, 19, 20)  # 初星助手固定编成位（11-29 用户本人定）


def reserved_on(root: str | Path) -> bool:
    """11-29 用户本人定：开局要写编成时一律写进 18–20 号（初星助手固定编成位），允许覆盖里面原来的卡，不再二次确认；
    确认卡和对话里写明写进几号、原来的卡会被换掉。支援卡、回忆，「初」/ N.I.A / H.I.F 都一样。
    缺省开；环境变量 HIRO_FORMATION_RESERVED=0、或初星助手设置里关掉（settings.json 的 formation_any_slot=true），
    回到原来的做法：挑空位 / 初星助手写过的号，都满了停下问玩家。"""
    v = os.environ.get("HIRO_FORMATION_RESERVED", "").strip()
    if v:
        return v.lower() not in ("0", "off", "false", "no")
    try:
        s = json.loads((Path(root) / "settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    return not (isinstance(s, dict) and s.get("formation_any_slot") is True)


def holders(root: str | Path, fam: str, what: str, n: int, *, skip: str | None = None) -> list[str]:
    """plans/<模式>/ 里哪些方案的 written 记着「what 写在 n 号」（返回写入时刻，从早到晚）。skip：不算这张偶像卡自己的方案。"""
    d = Path(root) / "plans" / fam
    out = []
    for f in sorted(d.glob("*.json")) if d.is_dir() else ():
        p = load(f) or {}
        if skip and (p.get("idol") or {}).get("idol_card_id") == skip:
            continue
        rec = (p.get("written") or {}).get(fam) or {}
        if what in (rec.get("what") or ()) and rec.get(f"{what}_set") == n:
            out.append(str(rec.get("at") or ""))
    return sorted(out)


def release_slots(root: str | Path, fam: str, cid: str | None, sets: dict) -> None:
    """这几个号要被这张偶像卡的方案写掉：别的偶像卡方案里「写在这个号」的记录作废（下次开局要重写，不会拿别人的编成开局）。
    11-29：18–20 号轮流给几位偶像用，原来只看自己方案的 written，会以为还在、直接开局。
    动手改格之前就调（claim_slot），不等整套写完：支援卡写进去、回忆失败 / 中途停下时，别人的记录也已经作废（#227 CodeRabbit）。"""
    root = Path(root)
    d = root / "plans" / fam
    for f in sorted(d.glob("*.json")) if d.is_dir() else ():
        p = load(f) or {}
        if cid and (p.get("idol") or {}).get("idol_card_id") == cid:
            continue
        w = dict(p.get("written") or {})
        rec = dict(w.get(fam) or {})
        gone = [
            x for x, n in sets.items() if n is not None and x in (rec.get("what") or ()) and rec.get(f"{x}_set") == n
        ]
        if not gone:
            continue
        rec["what"] = [x for x in rec.get("what") or () if x not in gone]
        w[fam] = rec
        p["written"] = w
        _write_json(f, p)


def claim_slot(root: str | Path, fam: str, cid: str | None, what: str, n: int):
    """写编成动手改 what n 号的格子之前调（tools/write_formation.py 的 on_write）：别的偶像方案对这个号的记录先作废，
    再记「这个号初星助手写过」（N63）。返回撤销函数：一格都没改就失败时撤掉这条记录；本来就记着的号返回 None。
    作废的记录不恢复：真没改动时，那位偶像下次开局重写一遍，核对出卡都对就直接记 written。"""
    release_slots(root, fam, cid, {what: n})
    if n in recorded_slots(root, fam, what):
        return None
    record_slots(root, fam, {what: n})
    return lambda: forget_slot(root, fam, what, n)


def apply_consent(plan: dict, fam: str, consent: dict) -> tuple[dict, bool]:
    """玩家点名同意覆盖的编成位（--overwrite memory=13）套到方案上（不存盘）：这一样改用这个号；号变了就把这一样从
    written[模式] 里去掉（开局前要重写）。返回 (新方案, 有没有改)。N65：开局检查只在内存里套，玩家点了确认、任务开始后才存盘。"""
    if not consent:
        return plan, False
    out = dict(plan)
    written = dict(out.get("written") or {})
    fam_rec = dict(written.get(fam) or {})
    changed = False
    for w, n in consent.items():
        if (out.get(w) or {}).get("set") != n:
            out[w] = dict(out.get(w) or {}, set=n)
            fam_rec["what"] = [x for x in fam_rec.get("what") or () if x != w]
            changed = True
    if changed and fam_rec:
        written[fam] = fam_rec
        out["written"] = written
    return out, changed


def mark_written(current: str | Path, fam: str, what, *, expected: dict | None = None) -> bool:
    """写编成任务写完、回读核对通过后调：当前方案和 plans/<模式>/<偶像卡>.json 都记上 written[模式]。
    传了 expected 时先校验当前文件仍是同一份方案（避免写编成耗时期间用户重生成方案，把旧写入记到新方案上）。"""
    current = Path(current)
    plan = load(current)
    if not plan:
        return False
    if expected is not None:
        if expected.get("created") is not None:
            if not _same_plan(plan, expected):
                return False
        elif (
            plan.get("created") is not None
            or (plan.get("idol") or {}).get("idol_card_id") != (expected.get("idol") or {}).get("idol_card_id")
            or plan_family(plan) != plan_family(expected)
        ):
            return False
    w = dict(plan.get("written") or {})
    prev = set((w.get(fam) or {}).get("what") or ())  # 分次写（先支援卡、后回忆）：合并写过的部分
    w[fam] = {"what": sorted(prev | set(what)), "at": time.strftime("%Y-%m-%d %H:%M:%S"),
              "support_set": (plan.get("support") or {}).get("set"), "memory_set": (plan.get("memory") or {}).get("set")}  # fmt: skip
    plan["written"] = w
    _write_json(current, plan)
    root = home_of(current)
    record_slots(root, fam, {x: (plan.get(x) or {}).get("set") for x in what})
    cid = (plan.get("idol") or {}).get("idol_card_id")
    release_slots(root, fam, cid, {x: (plan.get(x) or {}).get("set") for x in what})
    if cid and plan.get("version") == PLAN_VERSION:
        key = plan_key_path(root, cid, plan_family(plan) or fam)
        if key.is_file() and key.resolve() != current.resolve():
            _write_json(key, plan)
        _sync_current(root, plan, current)
    return True


def forget_written(current: str | Path, fam: str, what, idol: str | None = None) -> bool:
    """开局核对发现游戏里的编成和方案对不上（玩家改过、写错了号…）：把这几样从 written[模式] 里去掉，下次开局会重写，
    不会一直跳过写编成、在核对那一步停下（11-29 审查：written 记上就从来不清）。idol 给了且方案不是这位偶像的不动。返回改没改。"""
    current = Path(current)
    plan = load(current)
    if not plan or (idol and (plan.get("idol") or {}).get("idol_card_id") != idol.replace("i_card-skin-", "i_card-")):
        return False
    w = dict(plan.get("written") or {})
    rec = dict(w.get(fam) or {})
    left = [x for x in rec.get("what") or () if x not in set(what)]
    if left == list(rec.get("what") or ()):
        return False
    if left:
        w[fam] = dict(rec, what=left)
    else:
        w.pop(fam, None)
    plan["written"] = w
    _write_json(current, plan)
    root = home_of(current)
    cid = (plan.get("idol") or {}).get("idol_card_id")
    if cid and plan.get("version") == PLAN_VERSION:
        key = plan_key_path(root, cid, plan_family(plan) or fam)
        if key.is_file() and key.resolve() != current.resolve():
            _write_json(key, plan)
        _sync_current(root, plan, current)
    return True


def _same_plan(cur: dict | None, plan: dict) -> bool:
    if not cur:
        return False
    created = plan.get("created")
    if created is None or cur.get("created") != created:
        return False
    return (cur.get("idol") or {}).get("idol_card_id") == (plan.get("idol") or {}).get("idol_card_id") and plan_family(
        cur
    ) == plan_family(plan)


def _sync_current(root: Path, plan: dict, written_to: Path, *, full: bool = False) -> None:
    """当前方案（formation-plan.json）就是同一份方案（同一张偶像卡、同模式、同一个出方案时刻）时同步更新；
    不是同一份（期间给别的偶像或同偶像新出了方案）就不动。"""
    cur_path = Path(root) / CURRENT
    if cur_path.resolve() == Path(written_to).resolve():
        return
    cur = load(cur_path)
    if not _same_plan(cur, plan):
        return
    assert cur is not None
    _write_json(cur_path, dict(plan) if full else dict(cur, written=plan.get("written")))


def update_plan(path: str | Path, plan: dict, fam: str) -> Path:
    """写回方案文件本身（及对应的 plans/<模式>/<偶像卡>.json），仅当当前方案 formation-plan.json 仍是同一份方案时同步更新，
    不再无条件 activate 覆写用户在助手里切走的当前方案。"""
    target = Path(path)
    updated: dict = {**plan, "family": fam}
    _write_json(target, updated)
    root = home_of(target)
    cid = (updated.get("idol") or {}).get("idol_card_id")
    if cid and updated.get("version") == PLAN_VERSION:
        key = plan_key_path(root, cid, fam)
        if key.resolve() != target.resolve():
            _write_json(key, updated)
        _sync_current(root, updated, target, full=True)
    return target


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="按社区规则选支援卡和回忆，写开局编成方案")
    ap.add_argument("--idol", required=True, help="偶像卡 id 或 skin id")
    ap.add_argument("--support-inventory", default=SUPPORT_INVENTORY)
    ap.add_argument("--memory-inventory", default=MEMORY_INVENTORY)
    ap.add_argument("--support-set", type=int, default=None, help="方案要存进的支援卡编成号（1–20）")
    ap.add_argument("--memory-set", type=int, default=None, help="方案要存进的メモリー编成号（1–20）")
    ap.add_argument("--main-attr", choices=ATTRS, default=None, help="默认主属性（不给按项目已定 / 成长率最高）")
    ap.add_argument("--fixed-main", action="store_true", help="只用 --main-attr，不比较逆练")
    ap.add_argument(
        "--mode",
        default=None,
        help="初 / N.I.A 的 produce id（produce-002 等）：查偶像卡攻略（默认主属性、支援卡 / 回忆推荐对照）",
    )
    ap.add_argument("--out", default=PLAN_PATH)
    ap.add_argument("--report", default=REPORT_PATH)
    args = ap.parse_args(argv)
    plan = build(args.idol, support_inventory=_load(args.support_inventory), memory_inventory=_load(args.memory_inventory),
                 support_set=args.support_set, memory_set=args.memory_set, main_attr=args.main_attr, fixed_main=args.fixed_main, mode=args.mode)  # fmt: skip
    write(plan, args.out, args.report)
    print(format_report(plan))
    print(f"→ {args.out}\n→ {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
