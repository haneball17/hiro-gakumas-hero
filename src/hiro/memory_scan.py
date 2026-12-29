"""回忆库存扫描（只读）：在实机上跑。先在编成页点开任意一格回忆，停在回忆选择页，再运行：

    python -m hiro.memory_scan explore      # 拍筛选 / 排序对话框、详情第 2 页、翻到底 → reports/live/memory-explore/<时间>/
    python -m hiro.memory_scan scan         # 先滑回顶部，逐格读卡 / 时机 / 属性 / 能力 → reports/live/memory-inventory.json（覆盖，旧文件留 .bak）

两条命令最后都会点「キャンセル」退出选择页，不会点「決定」，不改编成。
"""

import argparse
import json
import logging
import os
import sys
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

from hiro import outcome
from hiro.produce.memory_picker import SWIPE_DURATION, SWIPE_HOLD, Picker, explore, picker_open, scan
from hiro.tool_device import open_tool_device

FORMATION_CHANGED_EXIT = (
    5  # 选择页在扫描中关了（编成可能被改）：保留现场，以这个退出码告诉调用方别接着往下做（#116 审查重要 3）
)
# 按片扫描设筛选出错（N43：Vision 坏了换 RapidOCR 后读不准「ソート・フィルタ」弹窗）：已经收尾、恢复过排序和筛选，
# 结果里 filter_reset 写明筛选有没有确认重置。调用方（一键全收集）据此决定能不能改用整表扫描（#173 review）
SLICE_FILTER_EXIT = 6
# 滑动被当成长按进了回忆详情页、退不回选择页（N123，#255）：没点过格子，编成没被改；停在原地不再点，请人回到游戏看一下
LEFT_PICKER_EXIT = 7


def scan_context(where: dict, rows: list[dict]) -> dict:
    """这次从哪个编成进的选择页（入库时比上下文用，设计 5.3 / D11）：empty=True 时属性是回忆本身的；
    否则带着那套编成其余几格的偏移，记下模式、编成号和那套编成里的卡（编成快照里的），偏移一样才能合并（#116 第三轮）。"""
    mode = where.get("used_mode") or where.get("mode")
    n = where.get("used") or where.get("set")
    ctx = {"mode": mode, "formation_set": n, "empty": bool(where.get("empty"))}
    if not ctx["empty"]:
        row = next((r for r in rows if r.get("mode") == mode and r.get("kind") == "memory" and r.get("set") == n), None)
        ctx["cards"] = list((row or {}).get("cards") or [])
    return ctx


def split_locked(keys: list[str], arch: dict) -> tuple[list[str], list[dict]]:
    """按片扫描前把档案里没解锁的模式的片拿出来（低等级账号设计 5.1）：这些片不扫，记 skipped（不当空片、也不算没扫完）。"""
    from hiro.state import unlocks

    scan, skipped = [], []
    for key in keys:
        feat = f"modes.{key.rpartition(':')[2]}"
        if unlocks.state_of(arch, feat) == unlocks.LOCKED:
            skipped.append({"key": key, "reason": "locked", "hint": unlocks.hint_of(arch, feat)})
        else:
            scan.append(key)
    return scan, skipped


def make_reopen(dev, where: dict, *, ready):
    """N218：扫描中途选择页被关了，能确认编成没被改时重新点开（返回 True），确认不了返回 False、一下都不点。
    确认的条件：是从全空的编成进来的（where.empty），现在停在同一个模式、同一个编成号的「メモリー編成」页，4 格仍然全空。
    dev 是 formation_writer.Device；ready(截图) 判断选择页开了没有（同 open_picker）。"""
    from hiro.produce import formation_menu as fm

    def same_empty_set() -> bool:
        img = dev.shoot()
        m = fm.read_menu(img, fm._texts(img, dev.ocr))
        want = (where.get("used_mode") or where.get("mode"), where.get("used") or where.get("set"))
        if m is None or m.get("tab") != "memory" or None in want or (m.get("mode"), m.get("number")) != want:
            return False  # 模式没认出（None）也不算同一个：编成号各模式重复（#380 CodeRabbit）
        return all(t.get("empty") for t in fm.read_memory_icons(img))  # 空编成里多了回忆：可能被「決定」写进去了

    def reopen() -> bool:
        if not where.get("empty"):
            return False  # 编成里本来就有东西：看不出有没有被改，不重开
        if not same_empty_set():
            return False
        for attempt in range(fm.PICKER_TRIES):
            if attempt == fm.PICKER_TRIES // 2 and not same_empty_set():
                return False  # 补点前再核对一次：画面变了就不补点（#380 CodeRabbit）
            if attempt in (0, fm.PICKER_TRIES // 2):
                dev.click(*fm.MEMORY_TILES[0])
            dev.sleep(1.5)
            if ready(dev.shoot()):
                return True
        return False

    return reopen


def pick_empty_set(
    rows: list[dict], mode: str | None, arch: dict | None = None, *, unknown: bool = True
) -> tuple[str, int] | None:
    """编成快照里全空的回忆编成 → (模式, 编成号)，取号最大的；当前模式有就用当前模式的，没有就用别的模式的
    （11-26 实机：「初」没有全空的回忆编成；回忆列表各模式一样，切过去扫、扫完切回）。都没有返回 None（设计 5.3）。
    #478：哪个模式都没有确认空的（filled == 0）时，unknown=True 再挑快照里不知道空不空的（filled 是 None：编成补读失败），
    由 open_picker 现场读 4 格图标核对，不空就换下一个。"""
    from hiro.produce.formation_menu import MODES
    from hiro.state import unlocks

    def pick(m, want):
        if unlocks.state_of(arch or {}, f"modes.{m}") == unlocks.LOCKED:  # 没解锁的模式切不过去（低等级账号设计 5.1）
            return None
        sets = [
            r["set"]
            for r in rows
            if r.get("mode") == m
            and r.get("kind") == "memory"
            and (r.get("filled") is None if want is None else r.get("filled") == want)
        ]
        return max(sets) if sets else None

    order = ([mode] if mode else []) + [m for m in MODES if m != mode]
    for want in (0, None) if unknown else (0,):
        for m in order:
            if (n := pick(m, want)) is not None:
                return m, n
    return None


UNKNOWN_TRIES = 3  # 快照里不知道空不空的回忆编成最多现场核对几个（每个要切过去、点开选择页再退出，#478）


def _set_label(mode: str | None, n) -> str:
    from hiro.produce.formation_menu import MODE_NAMES

    return f"{MODE_NAMES.get(mode or '', mode or '?')} {n} 号"


def _sets_label(sets: list[tuple[str, int]]) -> str:
    """[(nia, 17), (nia, 16), (hajime, 9)] →「N.I.A 17、16 号，初 9 号」。"""
    from hiro.produce.formation_menu import MODE_NAMES

    groups: dict[str, list[str]] = {}
    for m, n in sets:
        groups.setdefault(m, []).append(str(n))
    return "，".join(f"{MODE_NAMES.get(m, m)} {'、'.join(ns)} 号" for m, ns in groups.items())


def _snapshot_unknown(rows: list[dict], target: tuple[str, int]) -> bool:
    row = next((r for r in rows if r.get("kind") == "memory" and (r.get("mode"), r.get("set")) == tuple(target)), None)
    return row is not None and row.get("filled") is None


def not_empty_note(where: dict | None) -> str | None:
    """续扫 / 跳过刚读过的片 / 增量补扫都要从空回忆编成读（数值才是回忆本身的）；这次用不上时给玩家看的一句（#478）。
    从空编成进的返回 None。"""
    tail = "读数带其余几格的偏移，不接着上次读、也不跳过 12 小时内读过的片，每片从头读"
    if where is None:
        return f"回忆扫描：不是从首页进的选择页，不知道是哪套编成、空不空：{tail}"
    if where.get("empty"):
        return None
    at = _set_label(where.get("used_mode") or where.get("mode"), where.get("used") or where.get("set"))
    why = where.get("not_empty_why")
    return f"回忆扫描：这次从 {at}回忆编成进，不是空编成" + (f"（{why}）" if why else "") + f"：{tail}"


def _formation_rows() -> list[dict]:
    """资料库里最新的编成快照（挑空编成用）；读不到就当没有（照旧从当前编成进）。"""
    try:
        from hiro.cli.store import open_store

        return open_store().latest("formations")[1]
    except Exception as e:  # noqa: BLE001  资料库不可用不影响扫描
        logging.getLogger(__name__).info("读不到编成快照，不挑空编成：%s", e)
        return []


def open_scan_picker(d, picker, rows: list[dict], arch: dict, *, sliced: bool) -> dict | None:
    """快照里的空编成被占用时尝试下一个；现场候选均不空时退回当前编成带偏移全量读取。"""
    from hiro.produce import formation_menu

    eligible = list(rows)
    tried = False
    original = None
    picked: list[tuple[str, int]] = []
    busy: list[tuple[str, int]] = []  # 现场核对有回忆的候选（#478：原因写进 where，进度里给玩家看）
    unreachable: list[tuple[str, int]] = []  # 切不过去的候选
    unknown_tried = 0

    def choose(mode):
        picked.clear()
        choice = pick_empty_set(eligible, mode, arch, unknown=unknown_tried < UNKNOWN_TRIES)
        if choice is not None:
            picked.append(choice)
            if _snapshot_unknown(rows, choice):
                logging.getLogger(__name__).info(
                    "编成快照里不知道 %s回忆编成空不空，切过去现场核对", _set_label(*choice)
                )
        elif tried:
            outcome.degraded(
                "空回忆编成扫描",
                "记录中的空回忆编成都没通过现场核对（不清空或改写编成）",
                fallback="当前编成带偏移全量读取",
            )
        return choice

    def why_not_empty() -> str:
        if not rows:
            return "读不到编成快照"
        parts = []
        if busy:
            parts.append(f"快照里的 {_sets_label(busy)}现场核对有回忆")
        if unreachable:
            parts.append(f"切不到 {_sets_label(unreachable)}")
        left = [r for r in eligible if r.get("kind") == "memory" and r.get("filled") is None]
        if left and unknown_tried >= UNKNOWN_TRIES:
            parts.append(f"还有 {len(left)} 个快照里不知道空不空的没核对")
        return "，".join(parts) or "编成快照里没有空的回忆编成"

    while True:
        picked.clear()
        where: dict | None = formation_menu.open_picker(
            formation_menu.tool_device(d),
            "memory",
            ready=lambda img: picker_open(picker.ocr(img)),
            use_set=choose if sliced else None,
        )
        if where is None:
            return None
        if original is None:
            original = where["mode"], where["set"]
        at = (where.get("used_mode") or where.get("mode"), where.get("used") or where.get("set"))  # 实际从哪个编成进的
        if not sliced or where.get("empty") or not picked:
            if where.get("used") is None and (where.get("mode"), where.get("set")) != original:
                where.update(used_mode=where.get("mode"), used=where.get("set"))
            where.update(mode=original[0], set=original[1])
            if sliced and not where.get("empty"):
                where["not_empty_why"] = why_not_empty()
            return where
        target = picked[0]
        reached = at == tuple(target)
        (busy if reached else unreachable).append(target)
        if _snapshot_unknown(rows, target):
            unknown_tried += 1
        logging.getLogger(__name__).warning(
            "候选空回忆编成 %s %s 号未通过现场全空核对（%s），尝试下一个；不清空或改写编成",
            *target,
            "现场有回忆" if reached else "没切过去",
        )
        if not picker.cancel():
            raise RuntimeError("切换空编成前未能退出回忆选择页，保留现场")
        eligible = [r for r in eligible if (r.get("mode"), r.get("set"), r.get("kind")) != (*target, "memory")]
        tried = True


def known_for_slice(
    store, key: str, *, empty: bool | None = True, full_after: timedelta | None = None, now: datetime | None = None
):
    """增量补扫用的「资料库里已有的」。下面几种都返回 None = 这一片全读：
    - 从没完整读过（终审 I3：没读完的片增量会读到已知就停、永远补不全）；
    - 给了 full_after、距上次完整全读（full_at）已超过这么久（N344：一键全收集缺省增量，7 天全读一次，卖掉 / 强化的变化也能收进来）；
      或者整表扫描快照比 full_at 新（按片筛选出错后改用了整表：出方案 / 资料库在片的 full_at 追上整表前都用整表，增量补进片里的看不到，N344 审查）；
    - 最近一次没读完（被预算打断，#116 第二轮审查：中断处以下的新回忆补不进来）；
    - 库里是带偏移读的，或者和这次的编成上下文不同（empty 不一样：签名对不上，终审 I4 / 第二轮审查）。"""
    from hiro.produce.memory_sig import KnownSet

    cov = store.slice_coverage().get(key) or {}
    stored_empty = bool((cov.get("context") or {}).get("empty"))
    reason = (
        "没有完整基线"
        if not cov.get("full_at")
        else f"距上次完整全读已超过 {_days(full_after)} 天"
        if full_after is not None and _older_than(cov["full_at"], full_after, now)
        else "整表扫描比这片的完整基线新"
        if full_after is not None and _whole_newer(store, cov["full_at"])
        else "最近一次没有读完"
        if not cov.get("complete")
        else "旧基线从非空编成读取，含属性偏移"
        if not stored_empty
        else "本次编成上下文与基线不同"
        if empty is not None and empty != stored_empty
        else None
    )
    if reason:
        logging.getLogger(__name__).info("回忆分片 %s：%s，本次全量读取", key, reason)
        return None
    return KnownSet(store.slice_entries(key))


def _days(d: timedelta) -> str:
    return f"{d.total_seconds() / 86400:g}"


def _older_than(at: str, age: timedelta, now: datetime | None) -> bool:
    try:
        return (now or datetime.now()) - datetime.strptime(at, "%Y-%m-%d %H:%M:%S") > age
    except ValueError:
        return True  # full_at 读不懂：当作太旧，全读一次重建


def _whole_newer(store, full_at: str) -> bool:
    meta, _ = store.latest("memories")
    whole_at = (meta or {}).get("scanned_at")
    return bool(whole_at) and whole_at > full_at


def _known_for(key: str, empty: bool, full_after: timedelta | None = None):
    from hiro.cli.store import open_store

    return known_for_slice(open_store(), key, empty=empty, full_after=full_after)


RESUME_SWITCH = "HIRO_MEMORY_SCAN_RESUME"
FRESH_FOR = timedelta(hours=12)  # 全读时，这么久以内完整读过的片跳过（一键全收集中途停了再点，不从第 1 片重来）


def resume_enabled() -> bool:
    """「回忆扫描从断点接着扫」开关（#454；12-08 matto 定缺省开）：环境变量 HIRO_MEMORY_SCAN_RESUME 设了以它为准；
    没设看初星助手设置（HIRO_HOME/settings.json）：设置页取消勾选记 memory_scan_resume_off=true，手写 memory_scan_resume=false 也算关。"""
    v = os.environ.get(RESUME_SWITCH)
    if v is not None and v.strip():
        return v.strip().lower() in ("1", "on", "true", "yes")
    try:
        from hiro.cli.home import hiro_home

        st = json.loads((hiro_home() / "settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True  # 没有设置文件（命令行直接用、初星助手还没存过设置）：按缺省开
    if not isinstance(st, dict):
        return True
    return not st.get("memory_scan_resume_off") and st.get("memory_scan_resume", True) is not False


def resume_for_slice(store, key: str, *, empty: bool) -> dict | None:
    """这一片上次全读没读完时读到哪（store.slice_resume），开关开着、两次都从空编成读（签名对得上）才给；否则 None = 从头读。"""
    if not resume_enabled() or not empty:
        return None
    if not ((store.slice_coverage().get(key) or {}).get("context") or {}).get("empty"):
        return None
    return store.slice_resume(key)


def fresh_slices(store, keys: list[str], *, empty: bool, now: datetime | None = None) -> dict[str, str]:
    """全读时可以跳过的片（开关开着）：FRESH_FOR 以内完整全读过、最近一次也读完了、和这次一样从空编成读的。返回 {片: 「2 小时前」}。"""
    if not resume_enabled() or not empty:
        return {}
    now = now or datetime.now()
    cov = store.slice_coverage()
    out = {}
    for k in keys:
        c = cov.get(k) or {}
        if not (c.get("complete") and c.get("full_at") and (c.get("context") or {}).get("empty")):
            continue
        if (c.get("context") or {}).get("locked_skip"):
            continue  # 模式没解锁记的「全读 0 份」不算读过
        try:
            age = now - datetime.strptime(c["full_at"], "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        if timedelta(0) <= age <= FRESH_FOR:
            mins = int(age.total_seconds() // 60)
            out[k] = f"{mins // 60} 小时前" if mins >= 60 else f"{max(mins, 1)} 分钟前"
    return out


def _sort_confirmed(picker) -> tuple[bool, str]:
    """设完这一片的筛选后，排序按钮读到「入手」、方向是新的在前（12-08 matto：续读的断点、增量补扫的「读到已知就停」都靠这个顺序）。
    返回 (确认了, 没确认的原因)；读出错也算没确认。"""
    from hiro.produce import memory_filter

    try:
        st = memory_filter.read_state(picker)
    except Exception as e:  # noqa: BLE001  核对不了就当没确认：这一片从头读，不影响扫描
        return False, f"读排序按钮出错：{e}"
    if st.get("sort") == "入手" and st.get("dir") == "desc":
        return True, ""
    dirs = {"desc": "新的在前", "asc": "旧的在前"}
    return False, f"排序按钮读到「{st.get('sort') or '读不出'}」、{dirs.get(st.get('dir') or '', '方向读不出')}"


def _merge_resumed(prior: list[dict], new: list[dict], row: int, offset: dict | None = None) -> list[dict]:
    """续读的结果 = 上次读的 1..row-1 行 + 这次读的（第 0 行、第 row 行起），按格子排好。offset（续读核对出的属性偏移，
    这次 − 上次，memory_picker._resume_offset）：上次读的行加上它，换成这次的读法，一片里只有一种偏移（N315 审查）。"""
    keep = [_shift_stats(e, offset) for e in prior if e.get("cell") and 0 < e["cell"][0] < row]
    return sorted(keep + list(new), key=lambda e: e.get("slot", 0))


def _shift_stats(e: dict, offset: dict | None) -> dict:
    if not offset or not any(offset.values()) or not isinstance(e.get("stats"), dict):
        return e
    stats = {k: v + int(offset.get(k) or 0) if isinstance(v, int | float) else v for k, v in e["stats"].items()}
    return {**e, "stats": stats}


def _resume_for(key: str, empty: bool):
    from hiro.cli.store import open_store

    return resume_for_slice(open_store(), key, empty=empty)


def _fresh_for(keys: list[str], empty: bool) -> dict[str, str]:
    from hiro.cli.store import open_store

    return fresh_slices(open_store(), keys, empty=empty)


def _pager(on_progress, key: str, mode: str, resume: dict | None) -> Callable[[dict], None] | None:
    """正在读的这一片每页交给 on_progress 一次（标没读完；续读时拼好上次读的行，#454）；没有 on_progress 时返回 None。"""
    if on_progress is None:
        return None

    def page(cur: dict) -> None:
        part = cur.get("entries") or []
        if resume:
            part = _merge_resumed(resume["entries"], part, resume["row"], cur.get("resume_offset"))
        on_progress(
            {"key": key, "mode": mode, "complete": False, "entries": part, "new": None, "stopped": "interrupted"}
        )

    return page


def _back_to_set(d, where: dict) -> None:
    """扫完（选择页已经キャンセル）把编成页切回进来时的模式和编成号；切不回只记日志，不影响扫描结果。"""
    if not where.get("used") or not where.get("set"):
        return
    from hiro.produce import formation_menu

    try:
        formation_menu.back_to(formation_menu.tool_device(d), where)
    except Exception as e:  # noqa: BLE001
        logging.getLogger(__name__).warning("扫完没能切回 %s 编成 %s：%s", where.get("mode"), where["set"], e)


def slices_progress_writer(out: Path, context: dict | None):
    """每扫完一片就把到目前为止的结果写进 out（partial=True）：后面的片出错 / 任务被停，扫完的片照样入库（终审 I2）。
    final=False：正在读的这一片目前读到的（#454，每页一次），只留最新一份，排在扫完的片后面；这一片扫完（final）就换掉。"""
    done: list[dict] = []
    current: list[dict] = []

    def write(rec: dict, final: bool = True) -> None:
        current.clear()
        if final:
            done.append(rec)
        else:
            current.append(rec)
        inv = {"slices": done + current, "partial": True, "scanned_at": time.strftime("%Y-%m-%d %H:%M:%S")}
        if context is not None:
            inv["context"] = context
        out.write_text(json.dumps(inv, ensure_ascii=False, indent=1), encoding="utf-8")

    return write


def slice_hooks(out: Path, context: dict | None, *, resume_on: bool):
    """按片扫描每片 / 每页的落盘（on_slice, on_progress）：写任务目录的 out.json，同时直接写进信息库。
    12-08 实机（job 20261208-164836-4f2a）：一键全收集、开局前补扫被停，或关掉初星助手时，外层进程跟着被结束，
    没人去导入 out.json，读完的片和停下那片的断点都没进信息库，再扫又从第 1 片从头读。现在扫描进程自己边读边写：
    - 每读完一片（不管全读还是增量）就入库；
    - 全读的片每页把目前读到的写进去（没读完，资料库记下断点）。增量补扫读到一半不写：写了会把这片标成没读完、下次得全读。
    写成功的记录带 stored（读了几份、新的几份），之后导入 out.json 时跳过，不再写一遍。写信息库出错不影响扫描。
    resume_on 关着时只在每片读完时落盘（同原来）。"""
    writer = slices_progress_writer(out, context)
    added: dict[
        str, int
    ] = {}  # 每片这次扫描各次写库新增的累计：全读的片每页先写，读完再写那次新增是 0（CodeRabbit #493）

    def store(rec: dict) -> None:
        if rec.get("rejected"):
            return  # 流派核对没过的片不入库（终审 C2）
        try:
            from hiro.cli.cmd_info import import_inventory

            rec.pop("stored", None)
            r = import_inventory("memories", {"slices": [rec], "context": context,
                                              "scanned_at": time.strftime("%Y-%m-%d %H:%M:%S")}, source="scan-progress")  # fmt: skip
            key = rec.get("key") or ""
            added[key] = added.get(key, 0) + int(r["added"] or 0)
            rec["stored"] = {"read": r["count"], "added": added[key]}
        except Exception as e:  # noqa: BLE001  写不进信息库：照样写 out.json，结束后的导入再补
            rec.pop("stored", None)
            logging.getLogger(__name__).warning("回忆片 %s：边扫边写信息库失败，结束后再导入：%s", rec.get("key"), e)

    def on_slice(rec: dict) -> None:
        store(rec)
        writer(rec)

    def on_progress(rec: dict) -> None:
        if rec.get("mode") == "full":
            store(rec)
        writer(rec, final=False)

    return on_slice, (on_progress if resume_on else None)


_PLAN_CODES = {"sense": "ProducePlanType_Plan1", "logic": "ProducePlanType_Plan2", "anomaly": "ProducePlanType_Plan3",
               "common": "ProducePlanType_Common"}  # fmt: skip


_PRODUCE_NAMES = {"hajime": "初", "nia": "N.I.A", "hif": "H.I.F"}


def slice_label(key: str) -> str:
    """「logic:hajime」→「ロジック · 初」（扫描进度里给玩家看的片名）。"""
    from hiro.state.memory_slices import PLAN_LABELS

    plan, _, produce = key.partition(":")
    return f"{PLAN_LABELS.get(plan, plan)} · {_PRODUCE_NAMES.get(produce, produce)}"


def new_in_store(slices: list[dict]) -> int | None:
    """这次扫描往信息库里新增了几份：各片写库时记的 stored.added 加起来（流派核对没过、不入库的片不算）。
    有片没写成（要等结束后导入）时还不知道，返回 None。不用片上的 new：全读时每格都算「新」，那是这次读到的格数（#489 实机）。"""
    kept = [x for x in slices if not x.get("rejected")]
    if any(not x.get("stored") for x in kept):
        return None
    return sum(int(x["stored"].get("added") or 0) for x in kept)


def finish_line(inv: dict, total: int) -> str:
    """按片扫描结束时的一句话（#454）：读完几片、这次读了多少张、还剩哪几片、为什么停。初星助手把最后一行当进度 / 结果显示。"""
    slices = [s for s in inv.get("slices") or [] if not s.get("rejected")]
    fresh = list(inv.get("fresh") or [])
    done = sum(1 for s in slices if s.get("complete")) + len(fresh)
    read = sum(len(s.get("entries") or []) for s in slices)
    skip = f"（{len(fresh)} 片刚读过、跳过）" if fresh else ""
    added = new_in_store(inv.get("slices") or []) if slices else None
    got = f"这次读了 {read} 张" + (f"、新入库 {added} 份" if added is not None else "")
    pending = list(inv.get("pending") or [])
    if inv.get("complete") and not pending:
        return f"回忆扫描结束：{total} 片全部读完{skip}，{got}"
    why = (
        "进了回忆详情页、退不回选择页"
        if inv.get("left_picker")
        else "回忆选择页被关了，编成可能被改"
        if inv.get("formation_may_have_changed")
        else f"设筛选出错（{inv['filter_error']}）"
        if inv.get("filter_error")
        else "读到的卡和这一片的流派对不上，筛选可能没设对"
        if any(s.get("rejected") for s in inv.get("slices") or [])
        else "到了时间预算"
        if any(s.get("stopped") == "budget" for s in slices)
        else "有一片翻页对不上、没读到底"
        if any(not s.get("complete") for s in slices)
        else ""
    )
    left = "、".join(slice_label(k) for k in pending)
    return (f"回忆扫描结束：{total} 片里读完 {done} 片{skip}，{got}；还有 {len(pending)} 片没扫完（{left}）"
            + (f"，停下原因：{why}" if why else "") + "。再扫一次会接着补")  # fmt: skip


def _card_plan(card_id: str) -> str | None:
    try:
        from hiro import master

        c = master.card(card_id)
    except Exception:  # noqa: BLE001  主数据不在：不核对
        return None
    return c.plan_type if c else None


def _plan_mismatch(key: str, entries: list[dict], plan_of) -> str | None:
    """这一片读到的技能卡流派核对（终审 C2）：筛选「プラン」只留一种，读到别的流派的卡说明筛选没设对。
    卡名偶尔认错，容 1 格或一成以内。返回原因，没问题返回 None。"""
    want = _PLAN_CODES[key.split(":")[0]]
    plans = [plan_of(cid) for e in entries if (cid := (e.get("card") or {}).get("card_id"))]
    plans = [p for p in plans if p]
    wrong = sum(p != want for p in plans)
    if wrong > 1 and wrong > len(plans) * 0.1:
        return f"流派对不上（{wrong}/{len(plans)} 格不是 {want}），筛选可能没设对"
    return None


def scan_slices(
    picker,
    keys: list[str],
    out_dir: Path,
    *,
    known_for,
    budget_s: float | None = None,
    plan_of=None,
    on_slice=None,
    reopen=None,
    resume_for=None,
    fresh: dict[str, str] | None = None,
    on_progress=None,
    state: dict | None = None,
    forced_title=None,
) -> dict:
    """在回忆选择页里逐片扫（设计 5.4）：记下原来的排序 → 每片设筛选（入手排序）→ 扫（不退出选择页）→ 最后恢复排序、重置筛选、
    点キャンセル。known_for(片) 给 KnownSet 时这一片增量补扫，给 None 时全读。budget_s 到了就停，没扫的片记在 pending。
    #454：resume_for(片) 给 {"row", "entries"}（上次全读没读完）时全读改成从那一行接着读，对不上就从头读；
    fresh {片: 多久前}：刚完整读过的片跳过（记 fresh，不算没扫完）；on_progress(rec)：正在读的片每页交一次（标没读完）。
    N74：state 给了就不再读排序（日切换后重开选择页时沿用扫描前的，最后恢复成玩家原来的）；forced_title() 判画面上有没有
    日付変更 / データ更新 框：没扫完就停下（或出了异常）时框正盖在上面，就不恢复排序、不点キャンセル（框上盲点），也不当成
    「选择页被关 / 进了详情页」，异常不往外抛，结果里 forced_title=True，交给 scan_slices_recovering 回标题重开。"""
    from hiro.produce import memory_filter, memory_picker

    state = memory_filter.read_state(picker) if state is None else state
    deadline = picker.clock() + budget_s if budget_s else None
    done: list[dict] = []
    pending = list(keys)
    restored = closed = False
    filter_error = None
    left: str | None = None  # 进了回忆详情页退不回的原因（LeftPicker）
    skipped_fresh: list[str] = []
    dialog = False  # N74：停下时画面上是日付変更 / データ更新 框
    try:
        for idx, key in enumerate(keys, 1):
            if deadline is not None and picker.clock() >= deadline:
                break
            where = f"第 {idx} / {len(keys)} 片（{slice_label(key)}）"
            head = f"回忆扫描 {where}"
            if key in (fresh or {}):
                print(f"{head}：{(fresh or {})[key]}刚完整读过，这次跳过", flush=True)
                skipped_fresh.append(key)
                pending.remove(key)
                continue
            try:
                memory_filter.apply_slice(picker, key)
            except memory_filter.EmptySlice:  # 这一片没有回忆（弹窗还开着，下一片接着设）：记成全读 0 份
                rec = {
                    "key": key,
                    "mode": "full",
                    "complete": True,
                    "entries": [],
                    "new": 0,
                    "stopped": None,
                    "empty": True,
                }
                done.append(rec)
                if on_slice:
                    on_slice(rec)
                pending.remove(key)
                print(f"{head}：这一片没有回忆", flush=True)
                continue
            except memory_filter.PickerGone as e:
                # 选择页已经关了、画面在编成页（编成可能被改）：按「选择页被关」处理，finally 里不再恢复排序 / 点キャンセル
                filter_error = str(e)
                picker.formation_may_have_changed = True
                closed = True
                logging.getLogger(__name__).warning("回忆片 %s：%s", key, e)
                break
            except memory_filter.MemoryFilterError as e:
                # 设筛选出错：不再往下扫，交给 finally 恢复排序 / 重置筛选，结果里记下原因（N43，#173 review）
                filter_error = str(e)
                logging.getLogger(__name__).warning("回忆片 %s：设筛选出错（%s），停止按片扫描", key, e)
                break
            sorted_ok, sort_why = _sort_confirmed(picker)
            if sorted_ok:
                known = known_for(key)
                resume = resume_for(key) if known is None and resume_for is not None else None
            else:  # 断点（第几行）和增量补扫都靠入手排序：核对不了就从头全读（12-08 matto）
                known = resume = None
                print(f"{head}：排序没确认是入手时间（{sort_why}），这片从头读", flush=True)
            logging.getLogger(__name__).info(
                "回忆分片 %s：开始%s",
                key,
                "全量读取（建立完整基线）" if known is None else "增量补扫（连续 3 格已知后停止）",
            )
            # #454：每片都会设一次筛选、从头读到底，大库存一片就一百多张；写清第几片，免得片与片之间看着像出错重来
            if resume:
                print(f"{head}：接着上次读到的第 {resume['row'] + 1} 行往下读", flush=True)
            else:
                print(f"{head}：开始{'从头读' if known is None else '补扫新入手的'}", flush=True)
            slice_out = out_dir / f"slice-{key.replace(':', '-')}.json"
            # 这一片开扫前的文件状态：出事时只认这次扫描写过的（同名旧文件不能当成这次读到的，CodeRabbit #255）
            before = slice_out.stat().st_mtime_ns if slice_out.exists() else None
            mode = "full" if known is None else "incremental"

            try:
                inv = memory_picker.scan(picker, slice_out, known=known, deadline=deadline, close=False, label=where,
                                         resume=resume, on_page=_pager(on_progress, key, mode, resume))  # fmt: skip
                if resume and inv.get("stopped") == "resume_mismatch":
                    print(f"{head}：回忆有增减，和上次读到的对不上，改从头读", flush=True)
                    resume = None
                    inv = memory_picker.scan(picker, slice_out, known=known, deadline=deadline, close=False, label=where,
                                             on_page=_pager(on_progress, key, mode, None))  # fmt: skip
            except memory_picker.LeftPicker as e:
                # 进了回忆详情页退不回（N123，#255）：这一片已读的照样交出去（标没读完），然后停，收尾什么都不点
                left = str(e)
                part, off = [], None
                if slice_out.exists() and slice_out.stat().st_mtime_ns != before:
                    try:
                        got = json.loads(slice_out.read_text(encoding="utf-8"))
                        part, off = got.get("entries") or [], got.get("resume_offset")
                    except (OSError, ValueError):
                        part = []
                if resume:  # 续读中：拼上上次读的行，下次续读才不缺中间几行（#454）
                    part = _merge_resumed(resume["entries"], part, resume["row"], off)
                rec = {"key": key, "mode": "full" if known is None else "incremental", "complete": False,
                       "entries": part, "new": None, "stopped": "left_picker"}  # fmt: skip
                done.append(rec)
                if on_slice:
                    on_slice(rec)
                break
            entries = inv["entries"]
            if resume and inv.get("resumed_from") is not None:  # 续读：拼上上次读到的（#454）
                entries = _merge_resumed(resume["entries"], entries, resume["row"], inv.get("resume_offset"))
            rec = {"key": key, "mode": mode, "complete": bool(inv.get("complete")),
                   "entries": entries, "new": inv.get("new"), "stopped": inv.get("stopped")}  # fmt: skip
            if resume and inv.get("resumed_from") is not None:
                rec["resumed_from"] = inv["resumed_from"]
            if inv.get("formation_may_have_changed") or getattr(picker, "formation_may_have_changed", False):
                # 选择页在扫描中关了（多半点成了「決定」，编成可能被改）：立即停，什么都不再点，保留现场（#116 审查严重 1）
                closed = True
                picker.formation_may_have_changed = True
                rec.update(complete=False, formation_may_have_changed=True)
                done.append(rec)
                if on_slice:
                    on_slice(rec)
                break
            bad = _plan_mismatch(key, inv["entries"], plan_of or _card_plan)
            if inv.get("picker_closed"):
                # N218（12-04 rc.1，偶发）：扫到列表底时选择页被关了。这一片留待补扫（流派核对照做）；
                # reopen() 能确认编成没被改并重新点开选择页就接着扫下一片。确认不了（或出异常）就按「编成可能被改」停下、
                # 保留现场给人核对（退出码 5，补扫外层不会接着开局）。标记先打上再写进度 / 试重开（#380 CodeRabbit）
                picker.formation_may_have_changed = True
                rec["aborted"] = inv["aborted"]
                if bad:
                    rec["rejected"] = bad
                done.append(rec)
                if on_slice:
                    on_slice(rec)
                ok = False
                if not bad and reopen is not None:
                    try:
                        ok = bool(reopen())
                    except Exception as e:  # noqa: BLE001  重开出错和确认不了一样：停下交给人
                        logging.getLogger(__name__).warning("回忆片 %s：重开选择页出错：%s", key, e)
                if ok:
                    picker.formation_may_have_changed = False
                    logging.getLogger(__name__).info("回忆片 %s：选择页被关了，已重新打开，接着扫下一片", key)
                    continue
                closed = True
                rec["formation_may_have_changed"] = True
                break
            if bad:  # 终审 C2：筛选点错了，读到的不是这一片：不入库、停下
                rec["rejected"] = bad
                logging.getLogger(__name__).warning("回忆片 %s：%s，不入库、停止扫描", key, bad)
            done.append(rec)
            if on_slice:
                on_slice(rec)
            if not bad:
                n_new = f"，新的 {rec['new']} 份" if known is not None and rec.get("new") is not None else ""
                print(f"{head}：读了 {len(rec['entries'])} 份{n_new}{'' if rec['complete'] else '（没读完，下次接着补）'}",
                      flush=True)  # fmt: skip
            if rec["complete"] and not bad:  # 没读完（预算到了）的片留在待补里（终审 I3）
                pending.remove(key)
            if bad or inv.get("stopped") == "budget":
                break
        if (pending or closed or left is not None or filter_error is not None) and _forced_title_now(forced_title):
            dialog = True
    except Exception:
        if not _forced_title_now(forced_title):
            raise
        dialog = True
        logging.getLogger(__name__).warning("回忆扫描：游戏弹了日付変更 / データ更新，扫描被打断", exc_info=True)
    finally:
        reset = False
        if dialog:
            # 选择页是被框盖住的，不是点成了「決定」/ 进了详情页：撤掉这两个标记，交给外层回标题重开（N74）
            closed, left = False, None
            picker.formation_may_have_changed = False
            if getattr(picker, "left_picker", False):
                picker.left_picker = False
        # 进了回忆详情页退不回（LeftPicker，#255）：不在选择页了，恢复排序 / 筛选、点キャンセル都会在详情页上盲点
        elif not (
            closed or getattr(picker, "formation_may_have_changed", False) or getattr(picker, "left_picker", False)
        ):
            restored, reset = _leave_picker(picker, state)
    return {"slices": done, "pending": pending, "fresh": skipped_fresh, "restored": restored, "forced_title": dialog,
            "sort_state": state,
            "scanned_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "formation_may_have_changed": closed, "filter_reset": reset, "filter_error": filter_error, "left_picker": left,
            "complete": not closed and left is None and not pending and filter_error is None and all(s["complete"] for s in done)}  # fmt: skip


def _forced_title_now(forced_title) -> bool:
    """forced_title() 判出错也当没有框（照原来的路走）。"""
    if forced_title is None:
        return False
    try:
        return bool(forced_title())
    except Exception as e:  # noqa: BLE001
        logging.getLogger(__name__).warning("回忆扫描：判日付変更框出错：%s", e)
        return False


FORCED_TITLE_RETRIES = 2  # 一次回忆扫描里最多为日付変更 / データ更新 回标题重开几次（N74），免得反复回标题打转
DATE_CHANGE_FAILED = "游戏弹了「日付変更 / データ更新」，回标题后没能重新打开同一个空编成的回忆选择页"


def scan_slices_recovering(run, keys: list[str], *, picker, recover, tries: int = FORCED_TITLE_RETRIES) -> dict:
    """N74：run(keys, state) 是 scan_slices。扫描被日付変更 / データ更新 框打断（结果 forced_title）时调 recover()
    （回标题进首页、重开同一个空编成的选择页），没读完的片接着扫；最多 tries 次。几次的结果按片合并（后读的盖前读的），
    最后恢复的排序是第一次读到的。恢复不了：结果里写 date_change_failed，已读的片照样交出去（下次扫描接着读）。"""
    merged: dict | None = None
    state = None
    todo = list(keys)
    for attempt in range(tries + 1):
        inv = run(todo, state)
        state = state if state is not None else inv.get("sort_state")
        merged = _merge_runs(merged, inv)
        if not inv.get("forced_title"):
            break
        logging.getLogger(__name__).warning(
            "回忆扫描：游戏弹了日付変更 / データ更新（第 %d 次），回标题再进首页", attempt + 1
        )
        if attempt == tries or not recover():
            merged.update(date_change_failed=DATE_CHANGE_FAILED, filter_error=None)
            merged["complete"] = False
            break
        print("回忆扫描：游戏弹了日付変更 / データ更新，已回标题再进首页、重新打开选择页，接着扫没读完的片", flush=True)
        todo = [k for k in todo if k in inv["pending"]]
    assert merged is not None
    merged.pop("sort_state", None)
    merged.pop("forced_title", None)
    return merged


def _merge_runs(merged: dict | None, inv: dict) -> dict:
    """两次 scan_slices 的结果合起来：片按 key 合并（后读的盖前读的，位置照第一次），其余字段用后一次的。"""
    if merged is None:
        return dict(inv)
    by_key = {s["key"]: s for s in merged["slices"]}
    order = [s["key"] for s in merged["slices"]]
    for s in inv["slices"]:
        if s["key"] not in by_key:
            order.append(s["key"])
        by_key[s["key"]] = s
    out = {**inv, "slices": [by_key[k] for k in order], "fresh": [*merged.get("fresh", []), *inv.get("fresh", [])]}
    out["complete"] = bool(inv["complete"]) and all(s["complete"] for s in out["slices"])
    return out


def _at(where: dict) -> tuple:
    """实际从哪个编成进的选择页（同 open_scan_picker）。"""
    return where.get("used_mode") or where.get("mode"), where.get("used") or where.get("set")


def make_recover(d, picker, rows: list[dict], arch: dict, where: dict | None, *, open_picker=None):
    """N74：日付変更 / データ更新 框打断扫描后的恢复：从当前画面重开回忆选择页（open_scan_picker → open_picker → Menu.open；
    Menu.open 自己会点「タイトルへ」回标题再进首页，N311）。只有回到同一个编成、仍是空编成才算成功（属性偏移和断点都按它算），
    这时撤掉「选择页被关」的标记；不是从首页进来的、换了编成、重开出错都返回 False。"""
    open_picker = open_picker or open_scan_picker

    def recover() -> bool:
        if where is None:
            return False
        try:
            again = open_picker(d, picker, rows, arch, sliced=True)
        except Exception as e:  # noqa: BLE001  回不去首页 / 开不了选择页：停下，已读的片照样存
            logging.getLogger(__name__).warning("回忆扫描：日切换后重开选择页出错：%s", e)
            return False
        if again is None or _at(again) != _at(where) or bool(again.get("empty")) != bool(where.get("empty")):
            logging.getLogger(__name__).warning(
                "回忆扫描：日切换后重开的不是同一个空编成（%s → %s），不接着扫", where, again
            )
            return False
        picker.formation_may_have_changed = False
        return True

    return recover


def _forced_title_screen(dev) -> bool:
    """dev（formation_writer.Device）当前画面上是不是日付変更 / データ更新 框。"""
    from hiro.produce import formation_menu as fm

    img = dev.shoot()
    return fm.forced_title_on(fm._texts(img, dev.ocr))


def _leave_picker(picker, state: dict) -> tuple[bool, bool]:
    """恢复排序 / 方向、重置筛选，关弹窗，点キャンセル退出选择页；返回 (排序和方向确认恢复了, 筛选确实重置了)。"""
    from hiro.produce import memory_filter

    restored, report = False, {}
    try:
        restored = memory_filter.restore(picker, state, report=report)
    except Exception as e:  # noqa: BLE001  恢复失败要写明，但不丢已经扫到的
        logging.getLogger(__name__).warning("回忆列表的排序 / 筛选没能恢复：%s", e)
    try:  # 恢复失败时弹窗可能还开着：先关弹窗，下面的キャンセル才是退出选择页（终审 I6）
        memory_filter.close_popup(picker)
    except Exception as e:  # noqa: BLE001
        logging.getLogger(__name__).warning("关「ソート・フィルタ」弹窗失败：%s", e)
    picker.cancel()
    return restored, bool(report.get("filter_reset"))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["explore", "scan"])
    parser.add_argument("--out", default="reports/live/memory-inventory.json")
    parser.add_argument("--max-pages", type=int, default=400)
    parser.add_argument("--no-calib", action="store_true", help="scan 时不存每页截图")
    parser.add_argument(
        "--slices", help="按片扫（设计 5.4）：片键逗号分隔（如 sense:hif,common:hif）或 all；不给就照旧整表扫"
    )
    parser.add_argument("--incremental", action="store_true", help="按片扫时增量补扫：连续 3 格资料库里有的就停")
    parser.add_argument(
        "--budget-s", type=float, default=None, help="按片扫的总时间预算（秒），到了就停、没扫的片记 pending"
    )
    parser.add_argument(
        "--from-home",
        action="store_true",
        help="从首页 / 编成菜单开始：先进回忆编成页、点第 1 格打开选择页（初星助手的扫描按钮用）",
    )
    parser.add_argument(
        "--full-after-days",
        type=float,
        default=None,
        help="增量补扫时，距上次完整全读超过这么多天的片改为全读（一键全收集传 7，N344）；不给就不按时间全读",
    )
    parser.add_argument(
        "--skip-fresh",
        action="store_true",
        help="全读时 12 小时内完整读过的片跳过（一键全收集 --full 中途停了再点用）；手动「全读回忆」不给，12 片全部重读",
    )
    return parser


def slice_deciders(args, keys: list[str], now_empty: bool, resume_on: bool):
    """按片扫描每片怎么读：(known_for, fresh)。known_for(片) 给已知集合 = 增量、None = 全读；fresh 是这次跳过的片。"""
    full_after = timedelta(days=args.full_after_days) if args.full_after_days else None
    known_for = (lambda key: _known_for(key, now_empty, full_after)) if args.incremental else (lambda key: None)
    fresh = _fresh_for(keys, now_empty) if resume_on and args.skip_fresh and not args.incremental else {}
    return known_for, fresh


def main():
    args = build_parser().parse_args()
    # 不配的话扫描过程的 logger.info 全被丢掉：初星助手里只看到「开始」，半小时没有进度
    logging.basicConfig(level=logging.INFO, format="[%(asctime)s] [%(levelname)s] [%(name)s] %(message)s")
    d = open_tool_device()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    from hiro.imgio import calib_root

    calib = None if args.no_calib else calib_root() / f"{stamp}-回忆扫描"
    # 慢滑、终点停住再抬起：列表不带惯性滚动，扫描靠行重叠核对不漏行（以前只在 MaaTools 上停，现在各设备一样）
    picker = Picker(d.screenshot, d.tap,
                    lambda x1, y1, x2, y2: d.swipe(x1, y1, x2, y2, duration=SWIPE_DURATION, hold=SWIPE_HOLD), calib_dir=calib)  # fmt: skip
    where, rows = None, []
    filter_error = None  # 按片扫描设筛选出错的原因（N43）
    keep_scene = False  # 编成可能被改了：保留现场给人核对，收尾不再点
    left: str | None = None  # 进了回忆详情页退不回（LeftPicker，#255）：停下的原因；收尾同样不再点
    date_failed: str | None = None  # N74：撞日切换没能接着扫的原因（正常退出时记成降级）
    from hiro.state import unlocks

    arch = unlocks.load()  # 开放档案（低等级账号设计 5.1）：没解锁模式的片不扫、不挑那里的空编成
    try:
        if args.from_home:
            rows = _formation_rows()
            where = open_scan_picker(d, picker, rows, arch, sliced=bool(args.slices))
        ctx = None
        if where is not None:
            # 从哪个编成进去的：empty=True 时属性是回忆本身的；否则带着其余 3 格的常数偏移（设计 5.3 / D11）
            ctx = scan_context(where, rows)
            logging.getLogger(__name__).info(
                "回忆扫描上下文：%s %s 号，%s",
                ctx["mode"],
                ctx["formation_set"],
                "现场已确认空编成，无其他回忆属性偏移" if ctx["empty"] else "非空编成，不能作为无偏移增量基线",
            )
        if args.command == "explore":
            out = Path(f"reports/live/memory-explore/{stamp}")
            explore(picker, out)
            print(out)
        elif args.slices:
            from hiro.state.memory_slices import SLICES

            keys = list(SLICES) if args.slices == "all" else [k.strip() for k in args.slices.split(",") if k.strip()]
            keys, skipped = split_locked(keys, arch)
            for s in skipped:
                print(f"跳过回忆片 {s['key']}：模式未解锁" + (f"（{s['hint']}）" if s.get("hint") else ""), flush=True)
            now_empty = bool(ctx and ctx.get("empty"))  # 这次是不是从空编成进的：和库里不一样就全读（签名对不上）
            from hiro.produce import formation_menu as fm_reopen

            fdev = fm_reopen.tool_device(d)
            reopen = None
            if where is not None:  # 从首页进来的才知道是哪个编成，才能确认没被改（N218）
                reopen = make_reopen(fdev, where, ready=lambda img: picker_open(picker.ocr(img)))
            # #454 从断点接着扫（开关 HIRO_MEMORY_SCAN_RESUME，缺省开）：没读完的片接着读；全读时刚读完的片跳过；正在读的片每页落盘
            resume_on = resume_enabled()
            if (resume_on or args.incremental) and (note := not_empty_note(where)):
                print(note, flush=True)  # #478：续扫 / 跳过 / 增量因为不是空编成用不上，写明原因（原来静默关掉）
            known_for, fresh = slice_deciders(args, keys, now_empty, resume_on)
            on_slice, on_progress = slice_hooks(Path(args.out), ctx, resume_on=resume_on)

            def run(todo: list[str], state: dict | None) -> dict:
                return scan_slices(picker, todo, Path(args.out).parent, known_for=known_for, budget_s=args.budget_s,
                                   on_slice=on_slice, reopen=reopen, fresh=fresh,
                                   resume_for=(lambda key: _resume_for(key, now_empty)) if resume_on else None,
                                   on_progress=on_progress, state=state,
                                   forced_title=lambda: _forced_title_screen(fdev))  # fmt: skip

            # N74：中途撞日切换（日付変更 / データ更新）就回标题、重开同一个空编成的选择页，接着扫没读完的片
            inv = scan_slices_recovering(run, keys, picker=picker, recover=make_recover(d, picker, rows, arch, where))
            inv["skipped"] = skipped
            keep_scene = bool(inv.get("formation_may_have_changed"))
            left = inv.get("left_picker")  # 进了回忆详情页退不回：已读的片照样存，停在原地
            filter_error = inv.get("filter_error")
            if ctx is not None:
                inv["context"] = ctx
            if not keep_scene and left is None:
                # 筛选按「フィルタをリセット」回到默认（玩家原来自己设的筛选会被清掉）；排序 / 方向确认不了时也说清楚（#116 审查重要 4）
                if inv.get("filter_reset"):
                    print("提示：回忆列表的筛选已重置为默认（扫描前自己设过筛选的，要在游戏里重新设）", flush=True)
                else:
                    print("注意：回忆列表的筛选可能没恢复（还停在扫描时设的那一片），请到游戏里看一下", flush=True)
                if not inv.get("restored"):
                    print(
                        "注意：回忆列表的排序 / 升降序可能被改了，请到游戏里看一下（选择页右下的排序按钮）", flush=True
                    )
            Path(args.out).write_text(json.dumps(inv, ensure_ascii=False, indent=1), encoding="utf-8")
            n = sum(len(x["entries"]) for x in inv["slices"])
            new = new_in_store(inv["slices"])
            logging.getLogger(__name__).info("%d 片、%d 格（新入库 %s）→ %s（complete=%s）", len(inv["slices"]), n,
                                             "结束后导入时算" if new is None else f"{new} 份", args.out, inv["complete"])  # fmt: skip
            if date_failed := inv.get("date_change_failed"):
                print(f"{date_failed}：已读的片已存，下次扫描接着读", flush=True)
            print(finish_line(inv, len(keys)), flush=True)  # 最后一行：初星助手当进度 / 结果显示（#454）
        else:
            inv = scan(picker, Path(args.out), max_pages=args.max_pages)
            keep_scene = bool(inv.get("formation_may_have_changed"))
            if ctx is not None:
                inv["context"] = ctx
                Path(args.out).write_text(json.dumps(inv, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"{len(inv['entries'])} 份回忆 → {args.out}（complete={inv.get('complete')}）")
    except Exception as e:
        from hiro.produce.memory_picker import LeftPicker

        if isinstance(e, LeftPicker):
            left = str(e)
        # 选择页关了的标记打上之后又出错（存盘失败之类）：照样按「编成可能被改」退出，别让调用方当普通失败接着开局（#116 第二轮审查）
        elif not getattr(picker, "formation_may_have_changed", False):
            raise
        else:
            logging.getLogger(__name__).exception("回忆扫描：选择页关了之后又出错")
    finally:
        # 从首页进来的就回首页（G1-F1：读完停在メモリー編成页，下一个任务开头不在首页）。
        # 但选择页在扫描中关了（多半点成了「決定」，编成可能被改）时 scan 已经停手要人核对，不能再点回首页离开现场；
        # 这个标记在发现的当下就打在 picker 上，存盘出错时也看得到（#108 / #110 review）
        # 进了回忆详情页退不回：直接看 picker 上的标记（left 还没赋值就又出错时也要停在原地，CodeRabbit #255）
        keep_scene = (
            keep_scene
            or bool(getattr(picker, "formation_may_have_changed", False))
            or left is not None
            or bool(getattr(picker, "left_picker", False))
        )
        if where is not None and not keep_scene:
            _back_to_set(d, where)  # 先切回进来时的模式和编成号（设计 5.3）
        if args.from_home and not keep_scene:
            from hiro.runtime import nav

            nav.back_home(d)
    if left is not None:
        outcome.stop(f"{left}；停在原地，请回到游戏看一下")
        return LEFT_PICKER_EXIT
    if keep_scene:
        outcome.stop("选择页在扫描中关了，编成可能被改：停在原地，请到游戏里核对编成")
        return FORMATION_CHANGED_EXIT
    if filter_error is not None:
        outcome.stop(f"按片扫描回忆时设筛选出错（{filter_error}）")
        return SLICE_FILTER_EXIT
    if date_failed:  # 任务照常结束，但没读完的片这次没扫：按「功能没用上」记进任务结果（N74 / CodeRabbit #638）
        outcome.degraded(
            "补扫回忆", date_failed, fallback="已读到的片（其余下次扫描接着读）", where="日付変更 / データ更新"
        )
    return 0


if __name__ == "__main__":
    sys.exit(outcome.main(main))
