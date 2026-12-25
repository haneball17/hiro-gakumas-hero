"""编成位现状（只读）：进编成菜单、切到模式，支援卡 / 回忆各翻 1–20 号，记下每个编成里有几格放了东西、是哪些卡。
给初星助手的编成方案页用：推荐空着的编成号；要写进去的编成号已经有东西时先提醒（可能是你自己常用的编成）。

    python -m hiro.produce.formation_survey --mode hif --out reports/live/formation-survey.json

输出：{scanned_at, mode, complete, sets: [{kind: support|memory, set, filled, name, cards: [卡 ID 或 null]}]}。
name 是游戏里的编成名（翻到这个号那一帧顺带读的，不多截图）；读完记进编成登记（hiro.brain.formation_names.record_seen）。
支援卡格：认出卡、或读到等级就算有东西（认不出的卡也算有，宁可少推荐）；回忆格：大图标不是「未設定」的灰底就算有。
只翻页、读图，不点格子，不点決定。
"""

from __future__ import annotations

import argparse
import json
import logging
import time
from datetime import datetime, timedelta
from pathlib import Path

from hiro import outcome

logger = logging.getLogger(__name__)
_KIND_NAME = {"support": "支援卡", "memory": "回忆"}  # 日志会显示在游戏运行现状页上：不写内部名（#226 CodeRabbit）

SETS = range(1, 21)
EMPTY_CONFIRM_GAP = (
    0.4  # 看着是空编成：隔这么久再截一帧核对（实机连拍 12-09：翻号后约 0.6 s 格子滑完，ensure_set 读稳编号时已过）
)
EMPTY_STABLE_DIFF = 2.0  # 两帧格区平均像素差不超过这个算不动
_SUPPORT_ROI = (640, 930)  # 支援卡 5 格所在的 y 范围（720x1280）；回忆用大图标的 MEMORY_ICON_Y..+SIZE
EMPTY_ICON_MEAN_MIN = 200  # 回忆「未設定」图标是亮灰白（实机均值 245–250）；黑帧（锁屏时拿黑帧顶上）是 0
EMPTY_ICON_STD_MIN = 5.0  # 空图标有一点纹理（实机标准差 11–12）；纯色帧是 0


def support_row(page: dict) -> tuple[int, list]:
    slots = page.get("slots") or []
    filled = [s for s in slots if s.get("support_card_id") or s.get("level")]
    return len(filled), [s.get("support_card_id") for s in slots]


def memory_row(reads: list[dict]) -> tuple[int, list]:
    return sum(1 for r in reads if not r.get("empty")), [r.get("card") if r.get("known") else None for r in reads]


def _looks_empty(kind: str, img, read_icons) -> list | None:
    """这一帧看着是空编成：支援卡 5 格都是「＋」（像素），回忆 4 个大图标都是「未設定」灰底。是就返回空的 cards，不是 None。"""
    import cv2
    import numpy as np

    if not isinstance(img, np.ndarray) or img.shape[:2] != (1280, 720):
        return None
    if kind == "support":
        from hiro.vision.support_screens import FORMATION_TILES, formation_tiles_empty

        return [None] * len(FORMATION_TILES) if formation_tiles_empty(img) else None
    from hiro.produce import formation_menu as fm

    if read_icons is not None:  # 调用方给了自己的读法（测试替身）：照它的 empty
        reads = read_icons(img)
        return memory_row(reads)[1] if reads and all(r.get("empty") for r in reads) else None
    # 只看 4 个大图标的灰度（不跑整套图标识别，复核 12-09：有卡的号每号多识别一遍约 0.14 s）：
    # 和 read_memory_icons 一样按标准差 < MEMORY_EMPTY_STD 判「未設定」，另外要亮（排除黑帧）、有点纹理（排除纯色帧）
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    y, size = fm.MEMORY_ICON_Y, fm.MEMORY_ICON_SIZE
    for x in fm.MEMORY_ICON_X:
        icon = gray[y : y + size, x : x + size]
        std = float(icon.std())
        if not (EMPTY_ICON_STD_MIN <= std < fm.MEMORY_EMPTY_STD and float(icon.mean()) >= EMPTY_ICON_MEAN_MIN):
            return None
    return [None] * len(fm.MEMORY_ICON_X)


def _confirmed_empty(dev, kind: str, img, read_icons) -> tuple[int, list] | None:
    """翻到号后那一帧看着是空编成：隔 EMPTY_CONFIRM_GAP 再截一帧，还是空、格区也没动，就确认是空编成（不做 OCR、不翻回去补读）。
    12-09 实机连拍（Mac，formation-burst）：编号读稳时格子已在过场或停稳，过场中的帧不像空格；没有「先空、过一会儿冒出卡」。
    B2（12-08）空支援卡编成原来约 17.5 s / 号（翻回去连读 4 次整屏 OCR）。"""
    import numpy as np

    if _looks_empty(kind, img, read_icons) is None:
        return None
    dev.sleep(EMPTY_CONFIRM_GAP)
    img2 = dev.shoot()
    cards = _looks_empty(kind, img2, read_icons)
    if cards is None:
        return None
    if kind == "support":
        y1, y2 = _SUPPORT_ROI
    else:
        from hiro.produce import formation_menu as fm

        y1, y2 = fm.MEMORY_ICON_Y, fm.MEMORY_ICON_Y + fm.MEMORY_ICON_SIZE
    if float(np.abs(img[y1:y2].astype(np.int16) - img2[y1:y2].astype(np.int16)).mean()) > EMPTY_STABLE_DIFF:
        return None
    return 0, cards


def _set_order(dev, sets) -> list:
    """从当前停的号就近读：游戏按「模式 × 页签」各记各的编成号，上次扫完都停在 20 号（12-09 探索：Mac 9077 / 67ce / 2ebf
    每趟开头从 20 翻回 1 白翻 26–48 s、没有日志）。底部圆点（像素，约 1 ms）读出当前号离末尾更近就倒着读；读不出照旧顺着读。"""
    from hiro.produce import formation_menu as fm

    order = list(sets)
    if len(order) < 2 or order != sorted(order):
        return order
    cur = fm._dot_number(dev.shoot())
    if cur is not None and cur - order[0] > order[-1] - cur:
        return order[::-1]
    return order


ALWAYS_SETS = (18, 19, 20)  # 初星助手的固定编成位（开局写编成用）：分级刷新时每次都读（N345）


def _sets_of(sets, kind: str) -> list[int]:
    """sets 可以是所有页签共用的一串号，也可以按页签给（{"support": [...], "memory": [...]}，N345 分级刷新）。"""
    return list(sets.get(kind) or []) if isinstance(sets, dict) else list(sets)


def _parse_at(at) -> datetime | None:
    try:
        return datetime.strptime(str(at), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def refresh_plan(meta: dict | None, prev: list[dict], *, days: float, now: datetime | None = None, wrote_since=None):
    """N345（12-15 用户定）：一键全收集读编成位时这次要读哪些号。返回 mode → {页签: [编成号]}。
    18–20 号每次读；1–17 号上次读到的时间（行上的 read_at，旧快照没有时用快照时间）超过 days 天、上次没读出来、
    快照里没有，或者读完之后写过这个模式的编成（wrote_since(读的时间, 模式)），才读。"""
    now = now or datetime.now()
    snap_at = (meta or {}).get("scanned_at")
    by = {(r.get("mode"), r.get("kind"), r.get("set")): r for r in prev or []}
    wrote: dict[tuple, bool] = {}

    def due(mode: str, kind: str, n: int) -> bool:
        if n in ALWAYS_SETS:
            return True
        r = by.get((mode, kind, n))
        if r is None or r.get("filled") is None:
            return True
        at = r.get("read_at") or snap_at
        t = _parse_at(at)
        if t is None or not timedelta(0) <= now - t <= timedelta(days=days):
            return True
        if wrote_since is not None:
            if (at, mode) not in wrote:
                wrote[(at, mode)] = bool(wrote_since(at, mode))
            if wrote[(at, mode)]:
                return True
        return False

    def plan(mode: str) -> dict[str, list[int]]:
        return {kind: [n for n in SETS if due(mode, kind, n)] for kind in ("support", "memory")}

    return plan


def _by_set(rows: list[dict], kinds) -> list[dict]:
    """输出照旧按（页签顺序，编成号）排：倒着读的趟也和原来一样。"""
    rank = {k: i for i, k in enumerate(kinds)}
    return sorted(rows, key=lambda r: (rank.get(r["kind"], len(rank)), r["set"]))


def _back_to_menu(menu) -> bool:
    """#479（12-08 Mac，job 2ee9）：读一格「等不到プロデュース編成页」后画面一直不是编成页，后面每格各等 10 秒再失败，
    回忆 9–17 号全成 filled=None；下一步开头的 Menu.open() 一调就回来了。失败后先 Menu.open()（只点閉じる / キャンセル / 戻る，
    不在编成页就从首页重进）再读下一格。回不去返回 False（照旧往下读，读不到的记 None）。"""
    from hiro.produce.formation_writer import FormationWriteError

    try:
        menu.open()
    except FormationWriteError as e:
        logger.warning("编成位：没能回到プロデュース編成页（%s）", e)
        return False
    logger.info("编成位：已回到プロデュース編成页，接着读下一格")
    return True


def survey(
    dev, mode: str, *, kinds=("support", "memory"), read_formation=None, read_icons=None, sets=SETS, stop_at_blank=False
) -> dict:
    """dev：formation_writer.Device。按 kinds 顺序翻遍 sets，返回输出 dict（一个编成号读不到就记 filled=None，接着翻下一个）。
    stop_at_blank：每样读到第一个空着的编成就不往下翻（开局前只要找一个空位，N33：G1 第 3 轮 40 组全读用了 8 分钟）；
    这时 complete=False、stopped_at_blank=True，没读的编成号不出现在 sets 里（按「不知道」处理，不会被当成空的）。"""
    from hiro.produce import formation_menu as fm
    from hiro.produce import scan_pipeline
    from hiro.produce.formation_writer import FormationWriteError, _settled_step2

    if scan_pipeline.enabled() and not stop_at_blank:
        return _survey_batched(dev, mode, kinds, read_formation, read_icons, sets)

    menu = fm.Menu(dev)
    menu.fast_steps = True  # 只读扫描：点箭头后按底部圆点快速确认到号（写编成不开）
    menu.open()
    menu.ensure_mode(mode)
    rows, complete, stopped = [], True, False
    for kind in kinds:
        menu.ensure_tab(kind)
        # 开局前找空编成（stop_at_blank）要从小号找起，不倒着读
        tab_sets = _sets_of(sets, kind)
        for n in tab_sets if stop_at_blank else _set_order(dev, tab_sets):
            name = None
            try:
                menu.ensure_set(n)
                name = fm.header_name(getattr(menu, "last_texts", None) or [])
                if (empty := _confirmed_empty(dev, kind, dev.shoot(), read_icons)) is not None:
                    filled, cards = empty  # 两帧都是空格：不做稳定读（12-09 提速；开局前找空编成也受益）
                elif kind == "support":
                    page = _settled_step2(dev, read_formation, view="formation")
                    filled, cards = support_row(page) if page else (None, [])
                else:
                    filled, cards = memory_row(fm._settle_icons(dev) if read_icons is None else read_icons(dev.shoot()))
            except FormationWriteError as e:
                logger.warning("编成位：%s编成 %d 读不到：%s", _KIND_NAME.get(kind, kind), n, e)
                filled, cards = None, []
                if _back_to_menu(menu):
                    try:
                        menu.ensure_mode(mode)
                        menu.ensure_tab(kind)
                    except FormationWriteError as e2:
                        logger.warning("编成位：回到编成页后没切回%s页签：%s", _KIND_NAME.get(kind, kind), e2)
            if filled is None:
                complete = False
            rows.append({"kind": kind, "set": n, "filled": filled, "name": name, "cards": cards})
            logger.info(
                "编成位：%s编成 %d：%s",
                _KIND_NAME.get(kind, kind),
                n,
                "读不到" if filled is None else f"{filled} 格有东西",
            )
            if stop_at_blank and filled == 0:
                if n != tab_sets[-1]:
                    complete, stopped = False, True
                break
    out = {"scanned_at": time.strftime("%Y-%m-%d %H:%M:%S"), "mode": mode, "complete": complete,
           "sets": rows if stop_at_blank else _by_set(rows, kinds)}  # fmt: skip
    if stopped:
        out["stopped_at_blank"] = True
    return out


def _survey_batched(dev, mode, kinds, read_formation, read_icons, sets):
    from hiro.produce import formation_menu as fm
    from hiro.produce.formation_writer import FormationWriteError, _settled_step2
    from hiro.produce.scan_pipeline import ScanQueue

    menu = fm.Menu(dev)
    menu.fast_steps = True  # 只读扫描：点箭头后按底部圆点快速确认到号（写编成不开）
    menu.open()
    menu.ensure_mode(mode)
    rows = []
    with ScanQueue() as queue:
        for kind in kinds:
            menu.ensure_tab(kind)

            def read(img, n, kind=kind):
                if kind == "support":
                    page = read_formation(img)
                    if not page or page["view"] != "formation" or page["number"] != n:
                        return None
                    filled, cards = support_row(page)
                    if sum(card is not None for card in cards) != filled:
                        return None
                    return filled, cards
                icons = (read_icons or fm.read_memory_icons)(img)
                if not icons or any(not r.get("known") and not r.get("empty") for r in icons):
                    return None
                return memory_row(icons)

            for number in _set_order(dev, _sets_of(sets, kind)):
                name, future = None, None
                try:
                    menu.ensure_set(number)
                    name = fm.header_name(getattr(menu, "last_texts", None) or [])
                    img = dev.shoot()
                    if img is not None and (empty := _confirmed_empty(dev, kind, img, read_icons)) is not None:
                        rows.append((kind, number, name, empty))
                        logger.info("编成位：%s %d 是空编成（两帧都是空格）", _KIND_NAME[kind], number)
                        continue
                    if img is not None:
                        future = queue.submit(read, img, number)
                except FormationWriteError as exc:
                    logger.info("编成位：%s %d 首扫待补读：%s", _KIND_NAME[kind], number, exc)
                rows.append((kind, number, name, future))
                logger.info("编成位：已采集 %s %d，继续翻页", _KIND_NAME[kind], number)

    out = []
    recalled_kind = None
    for kind, number, name, future in rows:
        if isinstance(future, tuple):  # 首扫时两帧像素确认过的空编成
            out.append({"kind": kind, "set": number, "filled": future[0], "name": name, "cards": future[1]})
            continue
        result = future.result() if future is not None else None
        # 切换编成号后，卡面还在过场时可能整排看起来是空的。只有同步稳定读（或首扫的两帧像素确认）能确认空位。
        if result is None or result[0] == 0:
            result = None
            try:
                if recalled_kind != kind:
                    menu.ensure_tab(kind)
                    recalled_kind = kind
                menu.ensure_set(number)
                name = fm.header_name(getattr(menu, "last_texts", None) or [])
                if kind == "support":
                    page = _settled_step2(dev, read_formation, view="formation")
                    result = support_row(page) if page and page["number"] == number else None
                else:
                    icons = fm._settle_icons(dev, read_icons=read_icons)
                    result = memory_row(icons) if icons else None
            except FormationWriteError as exc:
                logger.warning("编成位：%s %d 补读失败：%s", _KIND_NAME[kind], number, exc)
                if _back_to_menu(menu):
                    recalled_kind = None  # 回到编成页后页签不一定还是这一样：下一格重新切
            logger.info("编成位：%s %d %s", _KIND_NAME[kind], number, "已补读" if result is not None else "未认出")
        filled, cards = result if result is not None else (None, [])
        out.append({"kind": kind, "set": number, "filled": filled, "name": name, "cards": cards})
    return {"scanned_at": time.strftime("%Y-%m-%d %H:%M:%S"), "mode": mode,
            "complete": all(r["filled"] is not None for r in out), "sets": _by_set(out, kinds)}  # fmt: skip


def _locked_recently(arch: dict, feature: str) -> bool:
    """档案里记着锁、而且是最近（idol_locks.TTL_DAYS 天内）确认的：不去切，直接跳过。
    记录过期或没有时刻（旧记录）就照常去切一次（#535 CodeRabbit：玩家后来解锁了，原来永远跳过、一直报「未解锁」）；
    还锁着时切模式抛 ModeLocked，下面接住、回写新的时刻再跳过，不会让整个任务停下。同 prepare_start.difficulty_locked。"""
    from hiro.state import idol_locks, unlocks

    if unlocks.state_of(arch, feature) != unlocks.LOCKED:
        return False
    at = unlocks.checked_at_of(arch, feature)
    # 时刻在未来（本机时钟往回调过）超过 FUTURE_SLACK_S 按没有记录，同 idol_locks.locked（#535 review）
    return at is not None and -idol_locks.FUTURE_SLACK_S <= time.time() - at < idol_locks.TTL_DAYS * 86400


def survey_modes(dev, modes, arch: dict, *, survey_fn=None, sets_for=None, read_at=None, **kw) -> dict:
    """读几个模式的编成位（低等级账号设计 5.1）：档案里锁着的不去切；切的时候撞到锁（ModeLocked）回写档案、跳过；
    切不过去（原因认不出）截帧后跳过，接着读下一个模式。每行带 mode；skipped 写明哪个模式、为什么（locked / failed）。
    complete：读了的模式都读全、且没有因为「切不过去」漏掉开放的模式（锁住的不算漏）。
    sets_for（N345 分级刷新）：mode → {页签: 这次读的号}；给了时输出带 not_refreshed（每个模式、页签这次没读的号和
    read_at(mode, kind, 这些号) 给的上次读的时间），入库时这些号沿用上次的读数。"""
    from hiro.produce import formation_menu as fm
    from hiro.produce.formation_writer import FormationWriteError
    from hiro.state import unlocks

    survey_fn = survey_fn or survey
    rows, read, skipped, complete = [], [], [], True
    stale: list[dict] = []
    for mode in modes:
        if _locked_recently(arch, f"modes.{mode}"):
            skipped.append({"mode": mode, "reason": "locked", "hint": unlocks.hint_of(arch, f"modes.{mode}")})
            logger.info("编成位：%s 没解锁，跳过", fm.MODE_NAMES[mode])
            continue
        sets = sets_for(mode) if sets_for is not None else None
        try:
            out = survey_fn(dev, mode, **kw) if sets is None else survey_fn(dev, mode, sets=sets, **kw)
        except fm.ModeLocked as e:
            unlocks.record(e.feature, unlocks.LOCKED, e.hint)
            skipped.append({"mode": mode, "reason": "locked", "hint": e.hint})
            continue
        except FormationWriteError as e:
            logger.warning("编成位：%s 读不了（%s），跳过这个模式", fm.MODE_NAMES[mode], e)
            skipped.append({"mode": mode, "reason": "failed", "hint": str(e)})
            complete = False
            continue
        read.append(mode)
        if unlocks.state_of(arch, f"modes.{mode}") != unlocks.OPEN:
            unlocks.record(f"modes.{mode}", unlocks.OPEN)  # 读成功 = 开放的（档案里 unknown 的记下来）
        rows += [{**r, "mode": mode} for r in out["sets"]]
        complete = complete and bool(out.get("complete"))
        for kind in ("support", "memory"):
            if sets is not None and (left := [n for n in SETS if n not in sets.get(kind, ())]):
                stale.append({"mode": mode, "kind": kind, "sets": left,
                              "read_at": read_at(mode, kind, left) if read_at else None})  # fmt: skip
    failed = [s for s in skipped if s["reason"] == "failed"]
    if not read and failed:
        # 一个开放的模式都没读成 = 编成菜单整个进不去（设计 8.1-6，低等级账号可能还没开放编成）：合成一条，不算失败
        skipped = [s for s in skipped if s["reason"] == "locked"] + [
            {"mode": "all", "reason": "menu", "hint": failed[0]["hint"]}
        ]
        complete = False
    out = {"scanned_at": time.strftime("%Y-%m-%d %H:%M:%S"), "mode": "open", "modes": read, "complete": complete,
           "sets": rows, "skipped": skipped}  # fmt: skip
    if sets_for is not None:
        out["not_refreshed"] = stale
    return out


KEEP_SCENE_EXIT = 5  # 同 hiro.memory_scan / hiro.collect_all：要保留现场


def main() -> int:
    ap = argparse.ArgumentParser(description="编成位现状（只读：翻编成号、读图，不点格子）")
    ap.add_argument("--mode", required=True, choices=["hajime", "nia", "hif", "open"])  # open：所有已开放的模式
    ap.add_argument("--out", default="reports/live/formation-survey.json")
    ap.add_argument(
        "--refresh-days",
        type=float,
        default=None,
        help="只和 --mode open 一起用（一键全收集传 7，N345）：18–20 号每次读，1–17 号上次读到超过这么多天才读；不给就全读",
    )
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="[%(asctime)s] [%(levelname)s] [%(name)s] %(message)s")

    from hiro.produce import formation_menu
    from hiro.runtime.guard import DangerBlocked
    from hiro.tool_device import open_tool_device
    from hiro.vision.support_screens import read_support_formation

    dev = formation_menu.tool_device(open_tool_device())
    try:
        if args.mode == "open":
            from hiro.state import unlocks

            out = survey_modes(dev, formation_menu.MODES, unlocks.load(), read_formation=read_support_formation,
                               **_refresh_kw(args.refresh_days))  # fmt: skip
        else:
            out = survey(dev, args.mode, read_formation=read_support_formation)
    except DangerBlocked as e:
        # 危险点击拦截：保留现场给人看（退出码 5，一键全收集据此整体停下，#371 CodeRabbit）
        outcome.stop(f"{e}（画面留着，请到游戏里看一下）")
        return KEEP_SCENE_EXIT
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    import os

    from hiro.brain.formation_names import record_seen

    raw = (os.environ.get("HIRO_FORMATION_PLAN") or "conf/formation-plan.json").strip()
    try:  # 编成登记：游戏里每个号现在叫什么、有几格（用户 11-28）；方案关掉（off）时不记，免得写到当前目录
        if raw.lower() != "off":
            for mode in out.get("modes") or [args.mode]:
                record_seen(Path(raw).parent, mode, [r for r in out["sets"] if r.get("mode", mode) == mode])
    except OSError as e:
        logging.getLogger(__name__).warning("编成登记没写成：%s", e)
    for s in out.get("skipped") or []:
        if s["reason"] == "menu":  # 编成菜单整个进不去（mode=all，#371 CodeRabbit）
            print(f"跳过编成：编成菜单进不去（{s.get('hint')}）", flush=True)
            continue
        print(f"跳过 {formation_menu.MODE_NAMES[s['mode']]} 编成：{'未解锁' if s['reason'] == 'locked' else '读不了'}"
              + (f"（{s['hint']}）" if s.get("hint") else ""), flush=True)  # fmt: skip
    empty = [r["set"] for r in out["sets"] if r["filled"] == 0]
    print(
        f"读了 {len(out['sets'])} 个编成位，空的 {len(empty)} 个 → {args.out}（complete={out['complete']}）", flush=True
    )
    if note := not_refreshed_text(out.get("not_refreshed"), args.refresh_days):
        print(note, flush=True)
    return 0


def _refresh_kw(days: float | None, *, now: datetime | None = None, store=None) -> dict:
    """--refresh-days：按资料库里最近一次的编成位读数算这次要读的号（refresh_plan）。"""
    if not days:
        return {}
    from hiro.cli.cmd_run import _wrote_formation_since

    if store is None:
        from hiro.cli.store import open_store

        store = open_store()
    meta, prev = store.latest("formations")
    snap_at = (meta or {}).get("scanned_at")
    at = {(r.get("mode"), r.get("kind"), r.get("set")): r.get("read_at") or snap_at for r in prev}

    def last_read(mode: str, kind: str, left) -> str | None:
        """这次没刷新的那几个号里最早的读数时间（N345 审查：不算这次重读了的号）。"""
        ts = [t for n in left if (t := at.get((mode, kind, n)))]
        return min(ts) if ts else None

    plan = refresh_plan(meta, prev, days=days, now=now, wrote_since=_wrote_formation_since)
    return {"sets_for": plan, "read_at": last_read}


def _ranges(nums: list[int]) -> str:
    out, i = [], 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
            j += 1
        out.append(f"{nums[i]}–{nums[j]}" if j > i else str(nums[i]))
        i = j + 1
    return "、".join(out)


def not_refreshed_text(items, days) -> str | None:
    """「这次没刷新：初 支援卡 1–17 号（7 天内读过，上次 12-13）；…」。没有返回 None。"""
    if not items:
        return None
    from hiro.produce.formation_menu import MODE_NAMES

    parts = []
    for x in items:
        when = f"，上次 {x['read_at'][5:10]}" if x.get("read_at") else ""
        parts.append(f"{MODE_NAMES.get(x['mode'], x['mode'])} {_KIND_NAME.get(x['kind'], x['kind'])}"
                     f" {_ranges(sorted(x['sets']))} 号（{days:g} 天内读过{when}）")  # fmt: skip
    return "这次没刷新：" + "、".join(parts)  # 不用「；」：运行现状页按顶层「；」把结果拆行


if __name__ == "__main__":
    raise SystemExit(outcome.main(main))
