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
from pathlib import Path

logger = logging.getLogger(__name__)
_KIND_NAME = {"support": "支援卡", "memory": "回忆"}  # 日志会显示在游戏运行现状页上：不写内部名（#226 CodeRabbit）

SETS = range(1, 21)


def support_row(page: dict) -> tuple[int, list]:
    slots = page.get("slots") or []
    filled = [s for s in slots if s.get("support_card_id") or s.get("level")]
    return len(filled), [s.get("support_card_id") for s in slots]


def memory_row(reads: list[dict]) -> tuple[int, list]:
    return sum(1 for r in reads if not r.get("empty")), [r.get("card") if r.get("known") else None for r in reads]


def survey(
    dev, mode: str, *, kinds=("support", "memory"), read_formation=None, read_icons=None, sets=SETS, stop_at_blank=False
) -> dict:
    """dev：formation_writer.Device。按 kinds 顺序翻遍 sets，返回输出 dict（一个编成号读不到就记 filled=None，接着翻下一个）。
    stop_at_blank：每样读到第一个空着的编成就不往下翻（开局前只要找一个空位，N33：G1 第 3 轮 40 组全读用了 8 分钟）；
    这时 complete=False、stopped_at_blank=True，没读的编成号不出现在 sets 里（按「不知道」处理，不会被当成空的）。"""
    from hiro.produce import formation_menu as fm
    from hiro.produce.formation_writer import FormationWriteError, _settled_step2

    menu = fm.Menu(dev)
    menu.open()
    menu.ensure_mode(mode)
    rows, complete, stopped = [], True, False
    for kind in kinds:
        menu.ensure_tab(kind)
        for n in sets:
            name = None
            try:
                menu.ensure_set(n)
                name = fm.header_name(getattr(menu, "last_texts", None) or [])
                if kind == "support":
                    page = _settled_step2(dev, read_formation, view="formation")
                    filled, cards = support_row(page) if page else (None, [])
                else:
                    filled, cards = memory_row(fm._settle_icons(dev) if read_icons is None else read_icons(dev.shoot()))
            except FormationWriteError as e:
                logger.warning("编成位：%s编成 %d 读不到：%s", _KIND_NAME.get(kind, kind), n, e)
                filled, cards = None, []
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
                if n != list(sets)[-1]:
                    complete, stopped = False, True
                break
    out = {"scanned_at": time.strftime("%Y-%m-%d %H:%M:%S"), "mode": mode, "complete": complete, "sets": rows}
    if stopped:
        out["stopped_at_blank"] = True
    return out


def survey_modes(dev, modes, arch: dict, *, survey_fn=None, **kw) -> dict:
    """读几个模式的编成位（低等级账号设计 5.1）：档案里锁着的不去切；切的时候撞到锁（ModeLocked）回写档案、跳过；
    切不过去（原因认不出）截帧后跳过，接着读下一个模式。每行带 mode；skipped 写明哪个模式、为什么（locked / failed）。
    complete：读了的模式都读全、且没有因为「切不过去」漏掉开放的模式（锁住的不算漏）。"""
    from hiro.produce import formation_menu as fm
    from hiro.produce.formation_writer import FormationWriteError
    from hiro.state import unlocks

    survey_fn = survey_fn or survey
    rows, read, skipped, complete = [], [], [], True
    for mode in modes:
        if unlocks.state_of(arch, f"modes.{mode}") == unlocks.LOCKED:
            skipped.append({"mode": mode, "reason": "locked", "hint": unlocks.hint_of(arch, f"modes.{mode}")})
            logger.info("编成位：%s 没解锁，跳过", fm.MODE_NAMES[mode])
            continue
        try:
            out = survey_fn(dev, mode, **kw)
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
    failed = [s for s in skipped if s["reason"] == "failed"]
    if not read and failed:
        # 一个开放的模式都没读成 = 编成菜单整个进不去（设计 8.1-6，低等级账号可能还没开放编成）：合成一条，不算失败
        skipped = [s for s in skipped if s["reason"] == "locked"] + [
            {"mode": "all", "reason": "menu", "hint": failed[0]["hint"]}
        ]
        complete = False
    return {"scanned_at": time.strftime("%Y-%m-%d %H:%M:%S"), "mode": "open", "modes": read, "complete": complete,
            "sets": rows, "skipped": skipped}  # fmt: skip


KEEP_SCENE_EXIT = 5  # 同 hiro.memory_scan / hiro.collect_all：要保留现场


def main() -> int:
    ap = argparse.ArgumentParser(description="编成位现状（只读：翻编成号、读图，不点格子）")
    ap.add_argument("--mode", required=True, choices=["hajime", "nia", "hif", "open"])  # open：所有已开放的模式
    ap.add_argument("--out", default="reports/live/formation-survey.json")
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

            out = survey_modes(dev, formation_menu.MODES, unlocks.load(), read_formation=read_support_formation)
        else:
            out = survey(dev, args.mode, read_formation=read_support_formation)
    except DangerBlocked as e:
        # 危险点击拦截：保留现场给人看（退出码 5，一键全收集据此整体停下，#371 CodeRabbit）
        print(f"停下：{e}（画面留着，请到游戏里看一下）", flush=True)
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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
