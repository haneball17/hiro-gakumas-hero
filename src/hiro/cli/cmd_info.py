"""`hiro info …`：查本机信息库里的账号信息（最新一次扫描）。导入现有扫描工具的输出。"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from hiro.cli.registry import Arg, CliError, Risk, command
from hiro.cli.store import KINDS, open_store
from hiro.state.memory_slices import SLICES

SCAN_HINT = {
    "account": "尚未读取首页数值，请前往「资料库 → 扫描」执行。",
    "idols": "尚未扫描偶像卡，请前往「资料库 → 扫描」执行。",
    "supports": "尚未扫描支援卡，请前往「资料库 → 扫描」执行。",
    "memories": "尚未扫描回忆，请前往「资料库 → 扫描」执行。",
    "affection": "尚未扫描好感度（该项暂未支持自动扫描）。",
    "game_settings": "尚未检查游戏设置，请前往「资料库 → 扫描」执行。",
    "formations": "尚未读取编成位，请前往「编成方案」点击「读取编成位」。",
}

logger = logging.getLogger(__name__)


def _rarity(raw) -> str | None:
    """SupportCardRarity_Ssr / IdolCardRarity_Ssr / ssr → SSR。"""
    if not raw:
        return None
    return str(raw).rsplit("_", 1)[-1].upper()


def normalize_supports(inv: dict) -> list[dict]:
    """tools/support_inventory.py 的输出（cards: {id: {...}}）→ 每张卡一行。"""
    out = []
    for cid, c in (inv.get("cards") or {}).items():
        out.append(
            {
                "id": c.get("support_card_id") or cid,
                "name": c.get("name"),
                "rarity": _rarity(c.get("rarity")),
                "attr": c.get("attr"),
                "type": c.get("type"),
                "level": c.get("level"),
                "breaks": c.get("breaks"),
            }
        )
    return out


def normalize_idols(inv: dict) -> list[dict]:
    """偶像卡扫描（hiro.produce.idol_scan）→ 每张一行；idol_card_id 扫描时按主数据对上。
    有没对上的（旧扫描、当时主数据旧）入库时再对一次，顺带按主数据补稀有度；主数据里也没有的（新卡）留空。"""
    if any(not c.get("idol_card_id") or not c.get("rarity") for c in inv.get("idols") or []):
        from hiro.produce.idol_scan import attach_ids

        inv = attach_ids({**inv, "idols": [dict(c) for c in inv["idols"]]})
    else:  # 都对上了也按编号去重一次：N254 修之前的扫描结果里同一张卡可能有两条
        from hiro.produce.idol_scan import dedupe_ids

        inv = {**inv, "idols": dedupe_ids(list(inv.get("idols") or []))}
    out = []
    for c in inv.get("idols") or []:
        title, chara = c.get("title") or "", c.get("character") or ""
        out.append({"id": c.get("idol_card_id"), "name": f"【{title}】{chara}", "title": title, "idol": chara, "rarity": _rarity(c.get("rarity")),
                    "plan": c.get("plan"), "effect": c.get("effect")})  # fmt: skip
    return out


def normalize_formations(inv: dict) -> list[dict]:
    """编成位现状（hiro.produce.formation_survey）→ 每个编成号一行（模式写在每行里，换模式读会覆盖整份）。
    read_at：这一行是什么时候读的（N345：分级刷新时没读的号沿用上次的行，carried=True，read_at 是上次的时间）。"""
    at = inv.get("scanned_at")
    return [{"mode": r.get("mode") or inv.get("mode"), "kind": r.get("kind"), "set": r.get("set"), "filled": r.get("filled"), "cards": r.get("cards"),
             "read_at": r.get("read_at") or at, **({"carried": True} if r.get("carried") else {})}
            for r in inv.get("sets") or []]  # fmt: skip


def normalize_memories(inv: dict) -> list[dict]:
    """hiro.memory_scan 的输出（entries: [...]）→ 每份回忆一行。"""
    out = []
    for e in inv.get("entries") or []:
        card = e.get("card") or {}
        if not card.get("card_id") and e.get(
            "card_text"
        ):  # 扫描时卡名没对上：入库时按现在的规则再对一次（11-24「200％スマイル＋」）
            from hiro.vision import deck

            card = deck.card_from_name(e["card_text"], allow_prefix=True) or {}
        out.append(
            {
                "card_id": card.get("card_id"),
                "card": card.get("name") or e.get("card_text"),
                "timing": e.get("timing"),
                "timing_text": e.get("timing_text"),
                "stats": e.get("stats"),
                "abilities": [a.get("text") for a in e.get("abilities") or [] if not a.get("disabled")],
                "page": e.get("page"),
                "slot": e.get("slot"),
            }
        )
    return out


def normalize_game_settings(inv: dict) -> list[dict]:
    """tools/check_settings.py --json 的输出 → 每项一行（state：ON / OFF / null = 读不到；want：要的状态，null = 不管；
    旧输出没有 goal 时按要 ON）。"""
    goal = inv.get("goal") or {}
    return [{"item": k, "state": v, "want": goal.get(k, "ON")} for k, v in (inv.get("items") or {}).items()]


def normalize_account(inv: dict) -> list[dict]:
    """读首页数值（hiro.daily.account_scan）的输出 → 一行（プロデューサーID / 名字读不到时为 None）。"""
    return [{k: inv.get(k) for k in ("plv", "ap", "ap_max", "jewel", "producer_id", "name")}]


NORMALIZE = {
    "account": normalize_account,
    "idols": normalize_idols,
    "supports": normalize_supports,
    "memories": normalize_memories,
    "game_settings": normalize_game_settings,
    "formations": normalize_formations,
}


def _merge_idols(st, inv: dict) -> dict:
    """偶像卡只会多不会少：这次扫描没读到、上次有的卡照留（11-28：一次扫描滑动没生效只读了 28 张，整份盖掉 99 张，编成页只剩这 28 张）。
    按 idol_card_id（没有时按卡名 + 角色）去重，这次读到的优先。"""
    prev = st.latest_raw("idols") or {}
    old = prev.get("idols") if isinstance(prev, dict) else None
    if not old:
        return inv

    def keys(c):  # id 和卡名 + 角色都算：旧记录没 id、新的补上了 id 时也认成同一张（CodeRabbit #211）
        return {k for k in (c.get("idol_card_id"), (c.get("title"), c.get("character"))) if k and k != (None, None)}

    new = list(inv.get("idols") or [])
    seen = set().union(*(keys(c) for c in new)) if new else set()

    # 旧记录只留像样的：有编号的，或卡名（至少 2 个字）和角色都有的（主数据里还没有的新卡）。没编号又读得像乱码的
    # （「【rr】LL」、单个字）不再一直留着——以前只影响那一次扫描，「只增不减」以后会永久留在资料库（#211 review）
    def sane(c) -> bool:
        if c.get("idol_card_id"):
            return True
        title, who = str(c.get("title") or "").strip(), str(c.get("character") or "").strip()
        return len(title) >= 2 and bool(who)

    kept = [c for c in old if not (keys(c) & seen) and sane(c)]
    if kept:
        logger.info("偶像卡：这次没读到、上次有的 %d 张照留", len(kept))
    return {**inv, "idols": new + kept, "kept_from_previous": len(kept)}


def _merge_formations(st, inv: dict) -> dict:
    """N345 分级刷新（输出带 not_refreshed）：这次没读的号沿用上一份快照里的行（带上它原来的 read_at，记 carried），
    其余照这次读的。不带 not_refreshed 的（全读、开局前准备读到第一个空位就停）照旧整份替换。"""
    nr = inv.get("not_refreshed")
    if nr is None:
        return inv
    meta, prev = st.latest("formations")
    at = inv.get("scanned_at")
    rows = [{**r, "read_at": r.get("read_at") or at} for r in inv.get("sets") or []]
    have = {(r.get("mode"), r.get("kind"), r.get("set")) for r in rows}
    want = {(x.get("mode"), x.get("kind"), n) for x in nr for n in x.get("sets") or []} - have
    old_at = (meta or {}).get("scanned_at")
    kept = [{**r, "read_at": r.get("read_at") or old_at, "carried": True}
            for r in prev if (r.get("mode"), r.get("kind"), r.get("set")) in want]  # fmt: skip
    order = {"support": 0, "memory": 1}
    merged = sorted(
        rows + kept, key=lambda r: (str(r.get("mode")), order.get(str(r.get("kind")), 2), r.get("set") or 0)
    )
    return {**inv, "sets": merged}


def import_inventory(kind: str, inv: dict, source: str) -> dict:
    if kind == "memories" and "slices" in inv:  # 按片扫的回忆（设计 5.1）：每片存进片表，不动整表快照
        st, read, added = open_store(), 0, 0
        for sl in [x for x in inv["slices"] if not x.get("rejected")]:  # 流派核对没过的片不入库（终审 C2）
            if done := sl.get("stored"):  # 扫描进程边扫边写过了（memory_scan.slice_hooks）：不再写一遍，数照扫描时的报
                read, added = read + int(done.get("read") or 0), added + int(done.get("added") or 0)
                continue
            # 增量补扫一路读到列表底（没因为「连续已知」停下）= 整片都读了，算全读（第一次扫的片资料库是空的，就是这样）
            mode = "full" if sl["mode"] == "full" or (sl["complete"] and not sl.get("stopped")) else sl["mode"]
            r = st.save_slice(sl["key"], sl["entries"], mode=mode, complete=sl["complete"],
                              context=inv.get("context"), scanned_at=inv.get("scanned_at"))  # fmt: skip
            read, added = read + r["read"], added + r["added"]
        from hiro.state import unlocks as u

        arch, cov = st.unlocks(), st.slice_coverage()
        for x in inv.get("skipped") or []:
            # 入库前复查（#371 CodeRabbit）：档案里这个模式现在还锁着才写；已经有条目的片不拿空片覆盖
            if u.state_of(arch, f"modes.{x['key'].rpartition(':')[2]}") != u.LOCKED or (cov.get(x["key"]) or {}).get(
                "count"
            ):
                continue
            # 模式没解锁的片（低等级账号设计 5.1）：这个模式还玩不了，不会有它的回忆，记成全读、0 份，
            # 覆盖率、出方案、开局补扫才不会一直当它「没扫过」（终审 Important 2）
            ctx = {**(inv.get("context") or {}), "locked_skip": True}  # 模式解锁时据此清掉（#371 CodeRabbit）
            st.save_slice(x["key"], [], mode="full", complete=True, context=ctx, scanned_at=inv.get("scanned_at"))
        return {
            "kind": kind,
            "slices": sum(not x.get("rejected") for x in inv["slices"]),
            "count": read,
            "added": added,
            "pending": inv.get("pending") or [],
            "skipped": [x["key"] for x in inv.get("skipped") or []],  # 模式没解锁、没扫的片（低等级账号设计 5.1）
        }
    st = open_store()
    if kind == "idols":
        inv = _merge_idols(st, inv)
    if kind == "formations":
        inv = _merge_formations(st, inv)
    rows = NORMALIZE[kind](inv)
    complete = inv.get("complete")
    if kind == "game_settings":
        complete = all(r["state"] is not None for r in rows)
    if complete is None and kind == "supports":
        complete = inv.get("source") == "list"  # 编成页扫描只含编成里出现过的卡
    scanned_at = inv.get("scanned_at")
    if not scanned_at and isinstance(inv.get("generated"), (int, float)):  # support_inventory：epoch 秒
        from datetime import datetime

        scanned_at = datetime.fromtimestamp(inv["generated"]).strftime("%Y-%m-%d %H:%M:%S")
    out: dict = {}
    if kind == "account" and (pid := inv.get("producer_id")):
        # 默认切换：读到哪个账号，信息库就切到哪个账号（之后的扫描记在它名下、查询只看它的）
        if st.switch_account(pid):
            logger.info("信息库切到账号 %s（%s）", pid, inv.get("name") or "?")
        out["account"] = pid
    if (
        kind == "account" and inv.get("unlocks") and "account" in out
    ):  # 没认出账号（没切）就不写，免得记到别的号  # 开放档案（低等级账号设计 4.1）：切到这个账号之后再写，记在它名下
        st.save_unlocks(inv["unlocks"])
    sid = st.save_snapshot(kind, rows, source=source, scanned_at=scanned_at, complete=complete, raw=inv)
    return {"kind": kind, "snapshot": sid, "count": len(rows), **out}


def _listing(kind: str, keep=lambda r: True) -> dict:
    meta, rows = open_store().latest(kind)
    if meta is None:
        return {"kind": kind, "scanned_at": None, "complete": None, "items": [], "hint": SCAN_HINT[kind]}
    items = [r for r in rows if keep(r)]
    # counts 放在 items 前面：模型按它报数量，不用自己数列表；结果太长被截断时统计也还在
    return {
        "kind": kind,
        "scanned_at": meta["scanned_at"],
        "complete": meta["complete"],
        "source": meta["source"],
        "total": meta["count"],
        "counts": counts(items),
        "items": items,
    }


COUNT_KEYS = {"rarity": "by_rarity", "attr": "by_attr", "timing": "by_timing", "idol": "by_idol"}


def counts(items: list[dict]) -> dict:
    """这次筛出来的条数，按稀有度 / 属性 / 获得时机 / 偶像分组（只统计有这个字段的类别）。"""
    out: dict = {"total": len(items)}
    for key, name in COUNT_KEYS.items():
        if any(key in r for r in items):
            c: dict = {}
            for r in items:
                v = r.get(key) if r.get(key) is not None else "未知"
                c[v] = c.get(v, 0) + 1
            out[name] = dict(sorted(c.items(), key=lambda kv: -kv[1]))
    return out


def _match(value, want) -> bool:
    return want is None or (value is not None and str(value).lower() == str(want).lower())


def _contains(value, want) -> bool:
    return want is None or (value is not None and want.lower() in str(value).lower())


@command("info summary", Risk.READ, "账号概况：首页数值（PLv / AP / 钻石）和每类信息的数量、上次扫描时间。")
def _summary(args: dict) -> dict:
    st = open_store()
    kinds = {}
    for k in KINDS:
        meta, rows = st.latest(k)
        kinds[k] = {
            "count": meta["count"] if meta else 0,
            "scanned_at": meta["scanned_at"] if meta else None,
            "complete": meta["complete"] if meta else None,
        }
    cov = st.slice_coverage()
    if cov and kinds["memories"]["scanned_at"] is None:  # 只按片扫过（终审 I7）：回忆算扫过
        kinds["memories"] = {"count": sum(v["count"] for v in cov.values()), "complete": st.slice_summary()["done"] == len(SLICES),
                             "scanned_at": max(v["scanned_at"] for v in cov.values())}  # fmt: skip
    meta, rows = st.latest("account")
    return {"account": rows[0] if rows else None, "kinds": kinds}


@command(
    "info supports",
    Risk.READ,
    "支援卡库存（最新一次扫描）：名字、稀有度、属性、等级、突破。",
    args=(
        Arg("--rarity", "只看这个稀有度", choices=("SSR", "SR", "R")),
        Arg("--attr", "只看这个属性", choices=("Vo", "Da", "Vi", "Assist")),
        Arg("--name", "名字包含这几个字"),
    ),
)
def _supports(a: dict) -> dict:
    return _listing(
        "supports",
        lambda r: (
            _match(r.get("rarity"), a["rarity"])
            and _match(r.get("attr"), a["attr"])
            and _contains(r.get("name"), a["name"])
        ),
    )


@command(
    "info memories",
    Risk.READ,
    "回忆库存（最新一次扫描）：回忆技能卡、获得时机、参数、能力。",
    args=(Arg("--timing", "获得时机", choices=("start", "mid", "final")), Arg("--card", "回忆技能卡名字包含这几个字")),
)
def _memories(a: dict) -> dict:
    keep = lambda r: _match(r.get("timing"), a["timing"]) and _contains(r.get("card"), a["card"])  # noqa: E731
    st = open_store()
    summary = st.slice_summary()
    cov = st.slice_coverage()
    whole, _ = st.latest("memories")
    whole_at = (whole or {}).get("scanned_at")
    # 用 full_at（只在完整全读时更新）比：没读完的重扫会刷新 scanned_at，但证明不了片数据完整（#173 review）
    slices_newer = bool(cov) and (whole_at is None or min((v.get("full_at") or "") for v in cov.values()) >= whole_at)
    # 整表比片新（按片扫描失败后改用整表扫描，N43 / #173 review）：列表用整表，旧片不遮住新整表
    if (summary["done"] == summary["total"] and slices_newer) or (cov and whole is None):
        # 12 片都完整全读过：列表用片数据（D16：不和旧整表混用）；没有整表、只按片扫过：列出已有的片（终审 I7）
        entries = [e for k in SLICES for e in st.slice_entries(k)]
        items = [r for r in normalize_memories({"entries": entries}) if keep(r)]
        out = {"kind": "memories", "scanned_at": min(v["scanned_at"] for v in cov.values()), "source": "slices",
               "complete": summary["done"] == summary["total"], "total": len(entries), "counts": counts(items), "items": items}  # fmt: skip
    else:
        out = _listing("memories", keep)
    return {**out, "slices": summary}


@command(
    "info idols",
    Risk.READ,
    "偶像卡（最新一次扫描）：卡名、偶像、稀有度、突破、潜力。",
    args=(Arg("--idol", "偶像名字包含这几个字"), Arg("--rarity", "只看这个稀有度", choices=("SSR", "SR", "R"))),
)
def _idols(a: dict) -> dict:
    return _listing("idols", lambda r: _contains(r.get("idol"), a["idol"]) and _match(r.get("rarity"), a["rarity"]))


@command("info affection", Risk.READ, "每位偶像的好感度（親愛度，最新一次扫描）。")
def _affection(a: dict) -> dict:
    return _listing("affection")


@command(
    "info formations",
    Risk.READ,
    "编成位现状（最近一次读的结果；读了几个模式时每行带 mode）：每个编成号几格有东西、是哪些卡；0 是空的。"
    "carried=true 的行是这次没刷新、沿用 read_at 那天的读数（一键全收集 1–17 号 7 天读一次），不算进 empty，列在 not_refreshed。",
)
def _formations(a: dict) -> dict:
    out = _listing("formations")
    # 空位直接算好给出来：11-25 助手里的模型自己从 40 行里数，把回忆的空位说成 7–14（实际 7–18，支援卡是 11–18）
    # 一次读了几个模式（N246：读编成位缺省读所有已开放模式）：键带上模式（hajime.support），各模式的空位不混在一起
    multi = len({r.get("mode") for r in out["items"]}) > 1
    empty: dict[str, list[int]] = {}
    stale: dict[str, list[dict]] = {}
    for r in out["items"]:
        if not (r.get("kind") and r.get("set") is not None):
            continue
        key = f"{r.get('mode')}.{r['kind']}" if multi else r["kind"]
        if r.get("carried"):  # N345：这次没刷新、沿用上次读数的号：不算进「空位」，单独列出上次哪天读的
            stale.setdefault(key, []).append(r)
        elif r.get("filled") == 0:
            empty.setdefault(key, []).append(r["set"])
    out = {**out, "empty": {k: {"sets": sorted(v), "text": _ranges(sorted(v))} for k, v in empty.items()}}
    if stale:
        out["not_refreshed"] = {
            k: {"sets": sorted(r["set"] for r in v), "text": _ranges(sorted(r["set"] for r in v)),
                "read_at": min(str(r.get("read_at") or "") for r in v) or None}
            for k, v in stale.items()
        }  # fmt: skip
    return out


def _ranges(nums: list[int]) -> str:
    """[7, 8, 9, 12] → 「7–9、12」。"""
    parts: list[str] = []
    for n in nums:
        if parts and n == int(parts[-1].split("–")[-1]) + 1:
            parts[-1] = f"{parts[-1].split('–')[0]}–{n}"
        else:
            parts.append(str(n))
    return "、".join(parts)


@command(
    "info game-settings",
    Risk.READ,
    "游戏设置里快进 / 跳过演出那 5 项开没开（最近一次检查的结果，ON / OFF / null 读不到）。",
)
def _game_settings(a: dict) -> dict:
    out = _listing("game_settings")
    raw = open_store().latest_raw("game_settings") or {}
    out["verdict"] = raw.get("verdict")
    return out


@command(
    "info import",
    Risk.READ,
    "把扫描工具的输出 JSON 导入信息库（扫描任务结束时自动调用）。",
    args=(Arg("--kind", "类别", choices=tuple(NORMALIZE), required=True), Arg("file", "扫描输出的 JSON 文件")),
    agent=False,
)
def _import(a: dict) -> dict:
    p = Path(a["file"])
    try:
        inv = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise CliError("bad_file", f"读不了 {p}：{e}", "确认文件存在、是扫描工具写出的 JSON") from None
    return import_inventory(a["kind"], inv, source=f"import:{p.name}")
