"""`hiro plan …`：开局编成方案（hiro.brain.formation_plan）。用信息库里最新的支援卡 / 回忆库存，按社区规则选，
方案写到 HIRO_HOME/formation-plan.json；开局任务和写编成任务都读它（HIRO_FORMATION_PLAN）。只算、不碰游戏。"""

from __future__ import annotations

import json

from hiro.cli import paths
from hiro.cli.home import ensure_home
from hiro.cli.registry import Arg, CliError, Risk, command
from hiro.cli.store import open_store

ATTRS = ("Vo", "Da", "Vi")


_DECISION_LABEL = {"formation.support": "支援卡", "formation.memory": "回忆"}


def _plain_note(note: str) -> str:
    """方案备注给人看：内部决策键换成「支援卡 / 回忆」，卡号换成卡名（旧方案文件里存的备注也一样换）。"""
    from hiro.cli import reason_text

    for key, label in _DECISION_LABEL.items():
        if note.startswith(key + "："):
            note = label + note[len(key) :]
    return reason_text.plain(note)


def with_current_levels(plan: dict) -> dict:
    """N339（12-15 第 93 张）：方案按偶像卡存、不分账号；开局前升级（prepare_start._record_upgrades）只改当时那张偶像卡的方案，
    手动升级后重扫支援卡也只改信息库。别的偶像卡早先存下的方案里还是旧等级，开局检查和编成方案页会照着再列一遍已经升好的卡。
    这里按信息库里当前账号最新的支援卡快照，把自有卡的现在等级（level_now / level）往上换，返回新的方案（原方案不改、不存盘：
    方案不分账号，存进去会把一个账号的等级带到另一个账号）。信息库更低的不往下改；旧方案没有 level_reach（那时 level 是能升到的
    等级）、租借卡不动；读不到信息库原样返回。开局检查问不问、plan show、确认卡摘要、开局前升级出的 Item（现在等级和 Pt）都按它算，
    几处的等级和 Pt 合计一致。"""
    from hiro.cli.store import open_store

    sup = plan.get("support") or {}
    if not sup.get("own"):
        return plan
    try:
        raw = open_store().latest_raw("supports")
    except Exception:  # noqa: BLE001  信息库打不开：照方案原来的等级
        return plan
    cards = raw.get("cards") if isinstance(raw, dict) else None
    if not isinstance(cards, dict):
        return plan
    own, raised = [], False
    for o in sup["own"]:
        c = cards.get(str(o.get("support_card_id")))
        lv = c.get("level") if isinstance(c, dict) else None
        now = o.get("level_now") if o.get("level_now") is not None else o.get("level")
        if (not o.get("rental") and o.get("level_reach") is not None and isinstance(lv, int) and isinstance(now, int)
                and lv > now):  # fmt: skip
            o, raised = dict(o, level_now=lv, level=lv), True
        own.append(o)
    return dict(plan, support=dict(sup, own=own)) if raised else plan


def summarize(plan: dict) -> dict:
    """方案 → 界面编成卡和 agent 用的摘要。"""
    from hiro.brain import formation_plan as fp
    from hiro.brain import support_upgrade
    from hiro.brain.formation import RANKED_MIN_SHARE

    info, sup, mem = plan.get("idol") or {}, plan.get("support") or {}, plan.get("memory") or {}
    rental = sup.get("rental")
    upgrade = support_upgrade.upgrade_items(sup)  # 要先升级的自有卡和 Pt（N278；只给信息，选卡、开局不变）

    return {
        "created": plan.get("created"),
        "mode": fp.plan_family(plan),  # 方案是给哪个模式出的（hajime / nia / hif；和 set-slots / 写入状态同一个判断）
        "idol": {
            "id": info.get("idol_card_id"),
            "name": info.get("name"),
            "plan": info.get("plan"),
            "profile": plan.get("profile"),
        },
        "main_attr": plan.get("main_attr"),
        "support": {
            "set": sup.get("set"),
            "error": sup.get("error"),
            "value": sup.get("value"),
            "counts": sup.get("counts"),
            "main_attr_why": sup.get("main_attr_why"),
            "own": [
                {
                    "id": o.get("support_card_id"),
                    "name": o.get("name"),
                    "attr": o.get("attr"),
                    "level": o.get("level"),
                    "level_now": o.get("level_now"),
                    "level_reach": o.get("level_reach"),
                    "value": o.get("value"),
                    "why": (o.get("why") or [])[:4],
                    "share": o.get("share"),
                    "sp_attrs": o.get("sp_attrs") or [],
                    "swapped_in": bool(o.get("swapped_in")),
                }
                for o in sup.get("own") or []
            ],
            "method": sup.get("method") or "value",
            # 推荐率选法按哪个等级排：reach = 能升到的等级（缺省 / 旧方案），now = 玩家选了不升级、按现在的等级；
            # 估值选法本来就按现在的等级算，没有这一说，给 None
            "levels": (sup.get("levels") or "reach") if sup.get("method") == "rate" else None,
            "share_source": sup.get("share_source"),
            "sub_attr": sup.get("sub_attr"),
            "sp_cards": sup.get("sp_cards"),
            "sp_need": sup.get("sp_need"),
            "swaps": sup.get("swaps") or [],
            "shortages": sup.get("shortages") or [],
            "missing": sup.get("missing") or [],
            "upgrade": upgrade,
            "upgrade_pt": support_upgrade.total_pt(upgrade),  # 有一张查不到消耗就是 None
            "rental": None
            if not rental and not sup.get("rental_rule")
            else {
                "id": (rental or {}).get("support_card_id"),
                "name": (rental or {}).get("name"),
                "attr": (rental or {}).get("attr") or (sup.get("rental_rule") or {}).get("attr"),
                "value": (rental or {}).get("value"),
                "estimated": bool(sup.get("rental_estimated")),
            },
        },
        "memory": {
            "set": mem.get("set"),
            "error": mem.get("error"),
            "cards": mem.get("cards") or [],
            "chosen": [
                {
                    "id": c.get("id"),
                    "card_id": c.get("card_id"),
                    "name": c.get("name"),
                    "upgrade": c.get("upgrade") or 0,
                    "timing": c.get("timing"),
                    "slot": c.get("slot"),
                    "role": c.get("role"),
                    "share": c.get("share"),
                    "share_eff": c.get("share_eff"),  # 没强化打折后按多少算（选卡用的）
                    # 使用率够不够格（< RANKED_MIN_SHARE 的按流派表补位，界面要写明，不然像「排行里有、没人用」）
                    "ranked": c.get("share") is not None and c["share"] >= RANKED_MIN_SHARE,
                    "why": (c.get("why") or [])[:4],
                }
                for c in mem.get("chosen") or []
            ],
            # 按使用率排时：排行出处、缺的回忆（formation.missing_memories）、库存可疑 / 没扫完（「库存没有」可能不准）
            "method": mem.get("method") or "value",
            "share_source": mem.get("share_source"),
            "missing": mem.get("missing") or [],
            "unsure": mem.get("unsure") or 0,
            "scan_incomplete": bool(mem.get("scan_incomplete")),
        },
        "notes": [_plain_note(n) for n in plan.get("notes") or []],
        # 写没写进游戏（编成页的状态标签）：方案自己这个模式的 written；旧格式的方案（没有 version）不记，给 None
        "written": _written(plan),
    }


def _written(plan: dict) -> dict | None:
    from hiro.brain import formation_plan as fp

    fam = fp.plan_family(plan)
    if plan.get("version") != fp.PLAN_VERSION or not fam:  # 旧格式、或没标模式的方案：写入记录按模式记，说不清
        return None
    rec = (plan.get("written") or {}).get(fam) or {}
    return {"what": sorted(rec.get("what") or ()), "at": rec.get("at")}


MODES = ("hajime", "nia", "hif")
SUPPORT_LEVELS = ("reach", "now")  # 同 support_rank.LEVELS（本模块的 brain 依赖都在函数里才 import）


def memory_inventory(st, style: str | None):
    """出方案用的回忆库存：开了「回忆按片扫描」按流派取片（D16）；缺省（关）照旧用最新的整表扫描快照（#116 审查重要 5）。"""
    from hiro.state import memory_slices

    return st.memories_for_plan(style) if memory_slices.enabled() else st.latest_raw("memories")


def _plan_style(fp, idol: str) -> str | None:
    """偶像卡的流派（sense / logic / anomaly），决定出方案要哪几片回忆（设计 D16）；认不出（主数据缺、编号不对）时 None = 12 片全要。"""
    from hiro.brain.guides import PLAN_OF

    try:
        return PLAN_OF.get(fp.idol_info(idol).get("plan"))
    except Exception:  # noqa: BLE001  认不出交给后面 build 报 bad_idol
        return None


@command(
    "plan formation",
    Risk.READ,
    "按社区规则出开局编成方案：用信息库里最新的支援卡和回忆库存选支援卡 5 张 + 租借 1 张、回忆 4 份，写成方案文件"
    "（开局时按它核对，写编成任务按它写进游戏）。只计算，不碰游戏。",
    args=(
        Arg("--idol", "偶像卡编号（i_card-… 或 i_card-skin-…）", required=True),
        Arg("--support-set", "方案存进游戏里第几号支援卡编成（1–20）", type="int"),
        Arg("--memory-set", "方案存进第几号メモリー编成（1–20）", type="int"),
        Arg("--main-attr", "默认主属性（不给按偶像成长率）", choices=ATTRS),
        Arg("--fixed-main", "只用 --main-attr，不比较逆练", type="bool"),
        Arg(
            "--mode",
            "给哪个模式出（hajime / nia / hif）：按这个模式查社区攻略，方案按「偶像卡 × 模式」存",
            choices=MODES,
        ),
        Arg("--difficulty", "难度（初 regular / pro / master / legend，N.I.A pro / master），查攻略用；不给按默认难度"),
        Arg("--sp-main", "支援卡里主属性 SP 卡至少几张（缺省 2；全属性 SP 两边都算）", type="int"),
        Arg("--sp-sub", "副属性 SP 卡至少几张（缺省 1）", type="int"),
        Arg(
            "--support-levels",
            "支援卡按哪个等级排：reach = 不用重复卡能升到的等级（缺省，照例拉满）；now = 现在的等级（不升级），"
            "补 SP 不用等级低的卡",
            choices=SUPPORT_LEVELS,
            default="reach",
        ),
    ),
)
def _formation(a: dict) -> dict:
    if bad := [n for n in (a["support_set"], a["memory_set"]) if n is not None and not 1 <= n <= SET_MAX]:
        raise CliError("bad_slot", f"编成号要在 1–{SET_MAX}：{bad[0]}", "游戏编成页左下「N/20」里的 N")
    home = ensure_home()
    plan, path = make_plan(home, a["idol"], a.get("mode"), difficulty=a.get("difficulty"), support_set=a["support_set"],
                           memory_set=a["memory_set"], main_attr=a["main_attr"], fixed_main=a["fixed_main"],
                           sp_main=a.get("sp_main"), sp_sub=a.get("sp_sub"),
                           support_levels=a.get("support_levels") or "reach")  # fmt: skip
    from hiro.brain import formation_plan as fp

    return {**summarize(plan), "path": str(path), "report": fp.format_report(plan)}


def make_plan(home, idol: str, fam: str | None, *, difficulty: str | None = None, support_set: int | None = None,
              memory_set: int | None = None, main_attr: str | None = None, fixed_main: bool = False,
              source: str | None = None, sp_main: int | None = None, sp_sub: int | None = None,
              support_levels: str = "reach") -> tuple[dict, object]:  # fmt: skip
    """读信息库里最新的库存 → 出方案 → 存（给了模式按「偶像卡 × 模式」存并设为当前方案，没给只写当前方案）。
    plan formation 和开局前自动出方案（hiro run start）共用。support_levels 见 formation_plan.build（"now" = 不升级、按现在的等级）。"""
    st = open_store()
    paths.apply_to_process(home)  # 主数据路径
    from hiro.brain import formation_plan as fp
    from hiro.state.catalog import CatalogUnavailable

    sup, mem = st.latest_raw("supports"), memory_inventory(st, _plan_style(fp, idol))
    if sup is None and mem is None:
        raise CliError(
            "no_inventory",
            "尚未扫描支援卡与回忆库存",
            "请先前往「资料库 → 扫描」扫描支援卡与回忆",
        )

    try:
        plan = fp.build(
            idol,
            support_inventory=sup,
            memory_inventory=mem,
            support_set=support_set,
            memory_set=memory_set,
            main_attr=main_attr,
            fixed_main=fixed_main,
            mode=fp.produce_of(fam, difficulty) if fam else None,
            sp_main=sp_main,
            sp_sub=sp_sub,
            support_levels=support_levels,
        )
    except CatalogUnavailable:
        raise CliError(
            "no_master_data", "缺少游戏主数据，无法生成编成方案", "请前往「设置 → 运行环境」重装运行环境"
        ) from None
    except (KeyError, ValueError) as e:
        raise CliError("bad_idol", f"未识别的偶像卡：{idol}（{e}）", "请在「资料库 → 搜索」核对偶像卡") from None
    if source:
        plan = dict(plan, source=source)
    if fam:
        path = fp.save_plan(home, plan, fam)
        plan = fp.load(path) or plan
    else:  # 没给模式：照以前只写当前方案
        path = paths.plan_path(home)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(path)
    return plan, path


@command(
    "plan show",
    Risk.READ,
    "看开局编成方案：缺省是当前方案（上一次出的 / 上一局用的）；给 --idol 和 --mode 看那张卡在那个模式的方案。",
    args=(
        Arg("--idol", "偶像卡编号"),
        Arg("--mode", "模式（hajime / nia / hif）", choices=MODES),
    ),
)
def _show(a: dict) -> dict:
    from hiro.brain import formation_plan as fp

    home = ensure_home()
    if a.get("idol") and a.get("mode"):
        found = fp.find_plan(home, a["idol"], a["mode"])
        if found is None:
            raise CliError(
                "no_plan",
                f"{a['idol']} 在 {a['mode']} 尚无编成方案",
                "请在「编成方案」页生成，或直接发起开局自动生成",
            )
        plan, path = found
        return {**summarize(with_current_levels(plan)), "path": str(path)}
    path = paths.plan_path(home)
    if not path.exists():
        raise CliError("no_plan", "尚未生成编成方案", "请前往「编成方案」页生成方案")
    try:
        plan = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        # 文件在、但读不出来：不算「没方案」（编成方案页会画成「还没有方案」引导重新生成，覆盖掉它，#270 CodeRabbit）
        raise CliError("plan_unreadable", "编成方案文件读不出来", f"重新生成会覆盖它；要留着先备份 {path}") from None
    return {**summarize(with_current_levels(plan)), "path": str(path)}


SET_MAX = 20  # 游戏里每种编成 20 个号


@command(
    "plan set-slots",
    Risk.READ,
    "改当前编成方案存进游戏里的第几号编成（不重新选卡）：编成页「写入游戏」前选的号。号变了的那一样记成「还没写进游戏」，"
    "只改本机的方案文件，不碰游戏。",
    args=(
        Arg("--mode", "方案是哪个模式的（hajime / nia / hif）：和当前方案对不上时不改", choices=MODES, required=True),
        Arg("--support-set", "支援卡编成号（1–20）", type="int"),
        Arg("--memory-set", "回忆编成号（1–20）", type="int"),
    ),
)
def _set_slots(a: dict) -> dict:
    from hiro.brain import formation_plan as fp

    want = {w: a[f"{w}_set"] for w in ("support", "memory") if a.get(f"{w}_set") is not None}
    if not want:
        raise CliError("no_slot", "没给编成号", "带上 --support-set 和 / 或 --memory-set")
    if bad := [n for n in want.values() if not 1 <= n <= SET_MAX]:
        raise CliError("bad_slot", f"编成号要在 1–{SET_MAX}：{bad[0]}", "游戏编成页左下「N/20」里的 N")
    home = ensure_home()
    path = paths.plan_path(home)
    try:
        plan = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise CliError("no_plan", "尚未生成编成方案", "请前往「编成方案」页生成方案") from None
    except (OSError, ValueError):
        plan = None
    if not isinstance(plan, dict):
        raise CliError("plan_unreadable", "编成方案文件读不出来", f"重新生成会覆盖它；要留着先备份 {path}")
    fam = fp.plan_family(plan)
    if fam not in (None, a["mode"]):
        raise CliError("wrong_mode", f"当前方案是 {fam} 的，不是 {a['mode']} 的", "先给这个模式生成方案")
    # 号变了的那一样从 written[模式] 里去掉（开局前要重写），同开局时玩家点名覆盖的号（apply_consent）
    plan, changed = fp.apply_consent(plan, a["mode"], want)
    if changed:
        if (plan.get("idol") or {}).get("idol_card_id"):
            fp.save_plan(home, plan, a["mode"])  # 按「偶像卡 × 模式」存的那份也跟着改，不然下次找方案又是旧号
            plan = fp.load(path) or plan
        else:  # 旧格式、没有偶像卡编号：只改当前方案
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(path)
    return {**summarize(plan), "path": str(path), "changed": changed}


@command(
    "plan slots",
    Risk.READ,
    "编成登记：这个模式的支援卡 / 回忆编成，每个登记过的号放的是谁的什么卡、编成名、是不是程序写的（读编成位时记下游戏里的名字）。",
    args=(Arg("--mode", "模式（hajime / nia / hif）", choices=MODES, required=True),),
)
def _slots(a: dict) -> dict:
    from hiro.brain import formation_names as fnames
    from hiro.brain import formation_plan as fp
    from hiro.cli.catalog import idol_name

    root = paths.plan_path(ensure_home()).parent
    out = fnames.slots(root, a["mode"])
    for kind, rows in out.items():
        have = {r["set"] for r in rows}
        for n in fp.recorded_slots(root, a["mode"], kind):  # 登记之前程序写过的号（formation-slots.json 只记了号）
            if n not in have:
                rows.append({"set": n, "state": "program", "source": "program"})
        rows.sort(key=lambda r: r["set"])
        for r in rows:
            if r.get("idol_card_id"):
                r["idol_name"] = idol_name(r["idol_card_id"])
    return {"mode": a["mode"], **out}
