"""支援卡库存（用户 2026-11-02：支援卡不再用おまかせ）→ reports/live/support-inventory.json，给决策的支援卡选择系统用。

两种来源（hiro.vision.support_screens）：
- --list（全量，推荐）：编成页点一个空格进入支援卡「選択」列表（3 列网格，按 Lv 排序），从顶滚到底，按卡 ID 合并；
  只读，最后点「キャンセル」，不点決定。
- --live：翻遍 20 个编成看到的卡（不在编成里的看不到）。

用法：
  # 实机：先进「選択」列表（编成页点空格），停在列表顶部
  python tools/support_inventory.py --list
  # 实机：先进「サポートカード編成」页，从编成 1 开始
  python tools/support_inventory.py --live [--formations 20]
  # 离线：给编成页截图（540x960 会放大到 720x1280）
  python tools/support_inventory.py --offline reports/live/rental/01-formation.png
"""

from __future__ import annotations

import argparse
import json
import logging
import time
from pathlib import Path

from hiro import outcome

import cv2

TILE_KEYS = ("support_card_id", "name", "type", "attr", "rarity", "level", "breaks")


logger = logging.getLogger(__name__)


def _load(path: str):
    img = cv2.imread(path)
    return (
        cv2.resize(img, (720, 1280), interpolation=cv2.INTER_CUBIC) if img is not None and img.shape[1] != 720 else img
    )


def aggregate(formations: list[dict]) -> dict:
    """各编成读数 → {cards: {support_card_id: {..., seen_in: [编成号]}}, formations: [...], unknown: [(编成号, 格)]}。
    同一张卡在不同编成读到的等级 / 突破取最大（编成里放的是同一张实卡，读不到的格不覆盖）。"""
    cards, unknown = {}, []
    for f in formations:
        for s in f["slots"]:
            cid = s.get("support_card_id")
            if not cid:
                unknown.append([f.get("number"), s["slot"]])
                continue
            c = cards.setdefault(cid, {k: s.get(k) for k in TILE_KEYS} | {"seen_in": []})
            for k in ("level", "breaks"):
                if s.get(k) is not None and (c[k] is None or s[k] > c[k]):
                    c[k] = s[k]
            if f.get("number") not in c["seen_in"]:
                c["seen_in"].append(f.get("number"))
    return {"cards": cards, "formations": [{k: f.get(k) for k in ("number", "name")} | {"slots": [s.get("support_card_id") for s in f["slots"]]}
                                           for f in formations], "unknown": unknown}  # fmt: skip


LIST_SWIPE = (
    360,
    960,
    360,
    685,
)  # 网格内上滑约 2 行（行距 137.5）：每张卡至少有一屏落在中间完整可见（上滑 2.5 行时有 3 张只出现在被盖住的首末行）
LIST_SETTLE, LIST_MAX_SCREENS = 1.2, 40
CONTROL_RETRIES = 3  # 读不到列表按钮时重截重读几次（N40）


def aggregate_list(screens: list[dict]) -> dict:
    """「選択」列表各屏读数（read_support_list，按滚动顺序）→ {cards: {id: {..., new, seen_in: ["list"]}}, unknown, screens}。
    partial（插画被分页栏挡住）的格不计；认不出卡的格记进 unknown（等级 / 突破 / 属性 + 第几屏），不当新卡。"""
    cards, unknown = {}, []
    for n, scr in enumerate(screens):
        for c in scr["cards"]:
            if c["partial"]:
                continue
            cid = c.get("support_card_id")
            if not cid:
                unknown.append(
                    {
                        "screen": n,
                        "page": scr.get("page"),
                        "level": c.get("level"),
                        "breaks": c.get("breaks"),
                        "attr": c.get("attr"),
                    }
                )
                continue
            e = cards.setdefault(cid, {k: c.get(k) for k in TILE_KEYS} | {"new": c.get("new"), "seen_in": ["list"]})
            for k in ("level", "breaks"):
                if e[k] is None and c.get(k) is not None:
                    e[k] = c[k]  # 被底部按钮压住的那一屏读不到等级，换一屏补上
    return {"cards": cards, "unknown": unknown, "screens": len(screens)}


def list_scan(_status: dict | None = None, *, batched: bool = False) -> list[dict]:
    """实机：「選択」列表从顶部滚到底（连续两屏没有新卡 = 到底），最后点キャンセル。"""
    from hiro.tool_device import LIST_HOLD_S, open_tool_device
    from hiro.vision.support_screens import read_support_list

    if _status is not None:
        _status["completed"] = False
    d = open_tool_device()
    screens, seen = [], set()
    try:
        if batched:
            return _list_batched(d, _status=_status)

        def read():
            """读一屏；读出来缺「キャンセル」按钮（文字识别那一帧读空，比如 Vision 刚坏、正在换 RapidOCR）就重截重读几次。
            N40（G2 11-26 Mac rc.7）：这一帧读空时 controls 是 None，直接取按钮坐标会崩。"""
            got = read_support_list(d.screenshot())
            for _ in range(CONTROL_RETRIES):
                if got is not None and got.get("controls"):
                    break  # 读空的帧可能整屏认不出（None），也重截重读（#170 review）
                time.sleep(1.0)
                got = read_support_list(d.screenshot())
            return got

        r = read()
        if r is None:
            _why(_status, "不在支援卡「選択」列表")
            return screens
        # 顶部的 1/2 页码属于上方选中卡详情，不是下方库存网格的分页。
        idle = 0
        for _ in range(LIST_MAX_SCREENS):
            r = read()
            if r is None:
                break
            screens.append(r)
            new = {c["support_card_id"] for c in r["cards"] if c.get("support_card_id")} - seen
            seen |= new
            # 进度：桌面版的进度栏显示最后一行日志，原来这里直接打印卡表（G3 11-26：「1 4 +6 [('すっかり秋色ですね！', 50, 2), …]」）
            print(f"支援卡扫描：第 {len(screens)} 屏，这屏新认出 {len(new)} 张，一共 {len(seen)} 张", flush=True)
            logger.debug("读数 %s", [(c["name"], c["level"], c["breaks"]) for c in r["cards"] if not c["partial"]])
            idle = idle + 1 if not new else 0
            if idle >= 2:
                break
            d.swipe(*LIST_SWIPE, duration=1.0, hold=LIST_HOLD_S)  # 终点停住再松手：不带惯性
            time.sleep(LIST_SETTLE)
        if r is not None and (r.get("controls") or {}).get("cancel"):
            d.tap(*r["controls"]["cancel"])  # 只读：不点決定
            if _status is not None:
                _status["completed"] = True
        else:
            _why(_status, "读不到キャンセル，保留当前画面")
        return screens
    finally:
        _close_device(d)


def _why(status: dict | None, why: str) -> None:
    """扫描没做完的原因：记进状态（结束时写进结果），日志里也打一行。"""
    print(f"支援卡扫描没做完：{why}", flush=True)
    if status is not None:
        status["why"] = why


def _close_device(d) -> None:
    close = getattr(d, "close", None)
    if callable(close):
        close()


def _list_batched(d, *, _status: dict | None = None) -> list[dict]:
    from hiro.produce.ops import roi_diff
    from hiro.produce.scan_pipeline import ScanQueue
    from hiro.tool_device import LIST_HOLD_S
    from hiro.vision.support_screens import (
        LIST_BOTTOM,
        LIST_TOP,
        support_list_cards,
        support_list_meta,
        support_list_texts,
    )

    grid_roi = (42, LIST_TOP, 636, LIST_BOTTOM - LIST_TOP)
    entries = []
    texts: list = []

    def capture():
        nonlocal texts
        for _ in range(CONTROL_RETRIES + 1):
            img = d.screenshot()
            # 只 OCR 一次：页面判据和认卡时找「編成中」标记共用（N272：原来认卡那边不给文字，带标记的卡认不出）
            texts = support_list_texts(img)
            meta = support_list_meta(img, texts)
            if meta:
                return img, meta
            time.sleep(0.4)
        return None, None

    img, meta = capture()
    if img is None or meta is None:
        _why(_status, "不在支援卡「選択」列表")
        return []
    with ScanQueue() as queue:
        prev_img, prev_keys = None, None
        repeats = 0
        for n in range(LIST_MAX_SCREENS):
            still = prev_img is not None and roi_diff(prev_img, img, grid_roi, pad=0) < 2.0
            if still:
                repeats += 1
                if repeats >= 2:
                    break
            job = None if still else queue.submit(support_list_cards, img, texts)
            # 识别当前屏时先做下一次滑动；上限是采集屏数，最后一屏不再滑出范围。
            if n + 1 < LIST_MAX_SCREENS:
                d.swipe(*LIST_SWIPE, duration=1.0, hold=LIST_HOLD_S)
                time.sleep(LIST_SETTLE)
            if job is not None:
                cards = job.result()
                # SSR 闪光能改变卡面像素。位置和卡 ID 都一致才算同屏；有没认出的卡时不凭读数停。
                keys = [(c["col"], c["row_y"], c["support_card_id"]) for c in cards if not c["partial"]]
                repeats = repeats + 1 if keys and all(key[-1] for key in keys) and keys == prev_keys else 0
                prev_keys = keys
                # 同屏的后一次识别仍可能补上等级或突破，留给 aggregate_list 合并。
                entries.append({**meta, "cards": cards})
                print(f"支援卡扫描：已采集第 {len(entries)} 屏", flush=True)
            prev_img = img
            if repeats >= 2 or n + 1 == LIST_MAX_SCREENS:
                break
            img, meta = capture()
            if img is None or meta is None:
                break
    if meta is not None:
        _, meta = capture()  # 滑动或等待识别后，不能用旧帧决定要点キャンセル
    if meta is not None and (meta.get("controls") or {}).get("cancel"):
        d.tap(*meta["controls"]["cancel"])
        if _status is not None:
            _status["completed"] = True
    else:
        _why(_status, "读不到キャンセル，保留当前画面")
    return entries


def offline(paths: list[str]) -> list[dict]:
    from hiro.vision.support_screens import read_support_formation

    out = []
    for p in paths:
        r = read_support_formation(_load(p))
        if r is not None:
            out.append(r)
    return out


def live(n: int, _status: dict | None = None) -> list[dict]:
    from hiro.tool_device import open_tool_device
    from hiro.vision.support_screens import read_support_formation

    d = open_tool_device()
    if _status is not None:
        _status["completed"] = False
    out, seen = [], set()
    try:
        for _ in range(n):
            r = read_support_formation(d.screenshot())
            if r is None:
                print("不在支援卡编成页，停止", flush=True)
                return out
            if r["number"] in seen:
                break  # 翻了一圈回到起点
            seen.add(r["number"])
            out.append(r)
            from hiro.produce.formation_survey import support_row

            filled = support_row(r)[
                0
            ]  # 同编成位调查：认出卡或读得到等级就算有卡（认不出的卡 name 是 None，#145 review）
            print(f"支援卡编成 {r['number']} 号（{r['name']}）：{filled} 格有卡", flush=True)
            logger.debug("读数 %s", [(s["name"], s["level"], s["breaks"]) for s in r["slots"]])
            d.tap(*r["arrows"]["next"])
            time.sleep(1.5)
        if _status is not None:
            _status["completed"] = True
        return out
    finally:
        _close_device(d)


def main() -> None:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--live", action="store_true")
    g.add_argument("--offline", nargs="+", metavar="PNG")
    g.add_argument("--list", action="store_true", help="「選択」列表全量扫描")
    g.add_argument("--list-offline", nargs="+", metavar="PNG", help="「選択」列表截图离线汇总")
    ap.add_argument("--formations", type=int, default=20)
    ap.add_argument("--out", default="reports/live/support-inventory.json")
    ap.add_argument(
        "--from-home",
        action="store_true",
        help="和 --list 一起用：从首页 / 编成菜单开始，先进支援卡编成页、点第 1 格打开「選択」列表",
    )
    a = ap.parse_args()
    from contextlib import nullcontext

    from hiro.devices.scrcpy_session import is_scrcpy_device, scrcpy_session
    from hiro.produce.scan_pipeline import enabled

    completed, why = False, None
    scope = nullcontext() if (a.offline or a.list_offline) else scrcpy_session(preserve_if=lambda: not completed)
    with scope:
        if a.list or a.list_offline:
            from hiro.vision.support_screens import read_support_list

            list_status = {}
            try:
                if a.list and a.from_home:
                    from hiro.produce import formation_menu
                    from hiro.tool_device import open_tool_device
                    from hiro.vision.support_screens import read_support_formation

                    d_pick = open_tool_device()
                    try:
                        formation_menu.open_picker(
                            formation_menu.tool_device(d_pick),
                            "support",
                            ready=lambda img: read_support_list(img) is not None,
                            read_formation=read_support_formation,
                        )
                    finally:
                        _close_device(d_pick)
                screens = (
                    list_scan(_status=list_status, batched=enabled())
                    if a.list
                    else [r for p in a.list_offline if (r := read_support_list(_load(p))) is not None]
                )
            finally:
                if a.list and a.from_home and (list_status.get("completed", True) or not is_scrcpy_device()):
                    # 正常扫完或没打开列表时回首页；扫描中止时 scrcpy 保留现场，其他设备照旧回首页（与原来一致，#395 review）。
                    from hiro.runtime import nav
                    from hiro.tool_device import open_tool_device

                    d_home = open_tool_device()
                    try:
                        nav.back_home(d_home)
                    finally:
                        _close_device(d_home)
            inv = {"generated": time.time(), "source": "list", **aggregate_list(screens)}
            completed = not a.list or list_status["completed"]
            why = list_status.get("why")
        else:
            live_status = {}
            formations = offline(a.offline) if a.offline else live(a.formations, _status=live_status)
            inv = {
                "generated": time.time(),
                "source": "formations",
                "note": "只含编成里出现过的卡；全量用 --list",
                **aggregate(formations),
            }
            completed = bool(a.offline) or live_status["completed"]
            why = live_status.get("why")
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(json.dumps(inv, ensure_ascii=False, indent=1), encoding="utf-8")
    state = "完成" if completed else f"中止（{why + '；' if why else ''}已保存部分结果）"
    outcome.result(f"支援卡扫描{state}：{len(inv['cards'])} 张")
    logger.info("写入 %s", a.out)


if __name__ == "__main__":
    raise SystemExit(outcome.main(main))
