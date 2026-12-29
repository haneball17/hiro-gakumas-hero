"""偶像卡库存扫描（只读）：首页 →「アイドル」→「Pアイドル」→「一覧」，逐张点卡读顶部的卡名 / 角色 / 稀有度 / プラン / 推荐效果，
往下滑到底，最后点左下「<<」退出（不点「決定」，选中的偶像不会变）。

    python -m hiro.produce.idol_scan --out reports/live/idol-inventory.json

一览页（720x1280 逻辑坐标，11-19 Mac 实测）：上方是选中卡的详情（卡名 y≈39、角色名 y≈73、稀有度 x≈84 y≈58、
プラン x≈650 y≈89、推荐效果 x>480 y≈164），下方 4 列网格（列中心 x 105 / 275 / 445 / 615，可见区 y≈590–960，行距 220），
再往下被筛选按钮（y≈975–1025）和「決定」挡住。卡名 + 角色名在主数据里唯一（140 张实测无重复），入库时按资料库对上 idol_card_id。
输出：{scanned_at, complete, idols: [{title, character, rarity, plan, effect, idol_card_id?}]}。
"""

from __future__ import annotations

import argparse
import json
import logging
import time
from pathlib import Path

from hiro import outcome
from hiro.devices.active import sleep as _sleep
from hiro.vision.textnorm import CHAR_VARIANTS, fold

logger = logging.getLogger(__name__)

NAV_IDOL = (225, 1150)  # 首页底栏「アイドル」
NAV_P_IDOL = (571, 925)  # アイドル页「Pアイドル」（育成）
LIST_BUTTON = (75, 880)  # 偶像详情页左下「一覧」
BACK = (85, 1210)  # 一览页左下「<<」：不点決定直接退出
HOME = (75, 1215)  # 偶像详情页左下「⌂」
COL_X = (105, 275, 445, 615)
# 到没到偶像详情页 / 一览页：认出其中任意一个字就算（G3 11-26 Windows DMM：游戏窗口 540x960，整屏 OCR 读不出左下带图标的小字「一覧」，
# 其实已经在详情页，扫描却停下）；整屏读不出时再把按钮那一小块放大读一次
DETAIL_MARKS = ("一覧", "才能開花", "特訓", "おすすめ効果")
DETAIL_CROP = (10, 845, 230, 915)  # 详情页左下「一覧」按钮附近（LIST_BUTTON (75, 880)）
LIST_MARKS = ("決定",)
LIST_CROP = (150, 1060, 570, 1230)  # 一览页底部「決定」附近
GRID_TOP, GRID_BOTTOM = 590, 960  # 卡片网格可见区（上面是「現在状態」，下面是筛选按钮和「決定」）
# 滑完卡片不一定停在固定位置（带惯性，实测挪动约为手指距离的 1.5 倍），所以每屏按 4 个高度把可见区点一遍；
# 点到卡片之间的缝没反应，点到同一张卡靠卡名去重
ROW_Y = (620, 730, 840, 940)
SWIPE = (110, 900, 110, 700)  # 在最左列里滑（x=110 在筛选按钮左边），一次挪约 300 像素，小于点击覆盖的高度
MAX_SCREENS = 40
PLANS = {"センス": "sense", "ロジック": "logic", "アノマリー": "anomaly"}
RARITIES = ("SSR", "SR", "R")


def _at(boxes, pred) -> list[str]:
    return [t for t, b in boxes if pred((b[0] + b[2]) // 2, (b[1] + b[3]) // 2)]


def read_header(boxes) -> dict | None:
    """一览页 / 详情页顶部的选中卡：{title, character, rarity, plan, effect}；卡名或角色名读不到时 None（不猜）。
    boxes：[(文字, (x1, y1, x2, y2))]，720x1280 坐标。"""
    names = sorted(
        ((b[1], t.strip()) for t, b in boxes if (b[1] + b[3]) // 2 < 90 and (b[0] + b[2]) // 2 > 120 and t.strip()),
        key=lambda x: x[0],
    )
    names = [t for _, t in names if t not in RARITIES and not any(p in t for p in PLANS)]
    # 详情页右上角的「L」等单个英文字母图标不是卡名；单个汉字 / 假名的卡名照收（11-28：【標】有村麻央、【め】篠澤広原来被当成图标漏掉）
    names = [t for t in names if len(t.replace(" ", "")) >= 2 or not t.strip().isascii()]
    if len(names) < 2:
        return None
    plan_at = _at(boxes, lambda x, y: x > 560 and y < 110)
    rarity_at = _at(boxes, lambda x, y: x < 130 and y < 90)
    if not any(k in t for t in plan_at for k in PLANS) and not any(
        t.replace(" ", "") == r for t in rarity_at for r in RARITIES
    ):
        # 一张偶像卡的顶部总有プラン（稀有度 R 卡常读不到）；两样都没有就不是卡的详情（11-25 DMM：扫到最后读出「【rr】LL」「【-9】3J」）
        return None
    rarity = next(
        (r for t in _at(boxes, lambda x, y: x < 130 and y < 90) for r in RARITIES if t.replace(" ", "") == r), None
    )
    plan = next((v for t in _at(boxes, lambda x, y: x > 560 and y < 110) for k, v in PLANS.items() if k in t), None)
    effect = next((t.strip() for t in _at(boxes, lambda x, y: x > 480 and 145 < y < 185) if t.strip()), None)
    return {
        "title": names[0],
        "character": names[1].replace(" ", "").replace("　", ""),
        "rarity": rarity,
        "plan": plan,
        "effect": effect,
    }


# 卡片行露出来至少这么高才点：能点到的行顶范围要不窄于原来固定 4 个高度（620–940）的（复核 12-09）
TAP_MIN_VISIBLE = 12
ROW_FG_MIN, ROW_GAP_MIN = (
    0.10,
    8,
)  # 分行：每条横线「不是背景」占比 ≥ 这个算有卡；空白带至少这么高才算行缝（实机行缝约 26）


def tap_points(img) -> list[tuple[int, int]]:
    """这一屏要点的位置：按像素找出露出来的卡片行（行高约 193、行缝约 26），每行在露出部分的中间点一次，空格（白底）不点。
    12-09 探索（Mac 2ebf）：原来每屏固定 4 个高度 × 4 列 = 16 下，240 下只认出 74 张，69% 点在已读的卡或卡缝上。
    每次滑动挪约 300 像素、可见区约 370 像素，每一行总有一屏露出 ≥ 70 像素，不会漏。不是图片（离线假截图）时照旧固定 16 下。"""
    if img is None or not hasattr(img, "shape"):
        return [(x, y) for y in ROW_Y for x in COL_X]
    import cv2  # pyright: ignore[reportMissingImports]
    import numpy as np

    if img.shape[:2] != (1280, 720):
        img = cv2.resize(img, (720, 1280))
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    fg = (hsv[:, :, 1] >= 30) | (hsv[:, :, 2] <= 180)
    cols = np.array([fg[:, cx - 40 : cx + 40].mean(1) for cx in COL_X])  # 每列中间 80 像素
    filled = cols.max(axis=0) >= ROW_FG_MIN
    bands, start, gap = [], None, 0
    for y in range(GRID_TOP - 40, GRID_BOTTOM + 40):
        if filled[y]:
            if start is None:
                start = y
            gap = 0
        elif start is not None:
            gap += 1
            if gap >= ROW_GAP_MIN:
                bands.append((start, y - gap + 1))
                start, gap = None, 0
    if start is not None:
        bands.append((start, GRID_BOTTOM + 40))
    out = []
    for top, bottom in bands:
        y1, y2 = max(top, GRID_TOP + 5), min(bottom, GRID_BOTTOM - 5)
        if y2 - y1 < TAP_MIN_VISIBLE:
            continue
        y = (y1 + y2) // 2
        out += [(x, y) for i, x in enumerate(COL_X) if cols[i, y1:y2].mean() >= ROW_FG_MIN]
    return out or [
        (x, y) for y in ROW_Y for x in COL_X
    ]  # 一行都没认出（不像一览页）：照旧固定 16 下（点前 on_list 会核）


def _needs_retap(head: dict | None, prev_key) -> bool:
    """这一下没读成：卡头读不出，或和上一下（同一屏另一个位置 = 另一张卡）读到同一张——卡头还没换过来。"""
    return head is None or card_key(head) == prev_key


SWIPE_RETRIES = 2  # 滑了列表没动时再滑几次
MOVE_DIFF = 3.0  # 网格灰度平均差到这个数算动了


def _grid(img):
    """卡片网格那一块的灰度缩略图（比滑动前后有没有动）；不是图片（离线测试的假截图）时 None。"""
    if img is None or not hasattr(img, "shape"):
        return None
    import cv2  # pyright: ignore[reportMissingImports]  # CI 的类型检查环境不装 opencv

    return cv2.resize(cv2.cvtColor(img[GRID_TOP:GRID_BOTTOM], cv2.COLOR_BGR2GRAY), (90, 46)).astype("float32")


def _moved(a, b) -> bool:
    if a is None or b is None:
        return True  # 比不了：当动了（照旧按「连续两屏没新卡」判到底）
    return float(abs(a - b).mean()) >= MOVE_DIFF


def card_key(c: dict) -> tuple[str, str]:
    return c["title"], c["character"]


class ListLost(RuntimeError):
    """扫描中画面离开了偶像一览（N203）：不再按网格坐标盲点。partial 是已经读到的结果（同 scan 的返回）。"""

    def __init__(self, partial: dict):
        super().__init__(f"偶像卡扫描中画面离开了偶像一览（已读到 {len(partial['idols'])} 张），不再盲点")
        self.partial = partial


LIST_ORANGE = (250, 1070, 470, 1135)  # 一览底部「決定」橙色大按钮
# 两条一起判（12-04 全量 1221 帧标定）：一览橙色 0.936–0.937、白色 0.82–0.85。
# 起作用的余量看「另一条也过了」的帧：白色 ≥ 0.7 的非一览帧 221 张，橙色最高 0.729（特別指導选卡页）；
# 橙色 ≥ 0.83 的非一览帧白色最高 0.28。橙色阈值取 0.729 和 0.936 的中间，两边各留约 0.1（DMM 颜色偏一点也不掉）
LIST_ORANGE_MIN = 0.83
LIST_PANEL = (20, 200, 700, 500)  # 一览上半屏的白色信息面板（选中卡的属性 / 技能卡 / P道具）
LIST_PANEL_MIN = 0.7


def on_idol_list(img) -> bool:
    """画面是偶像一览（N212）：底部「決定」橙色大按钮 + 上半屏白色信息面板，零 OCR。「決定」字样太通用（确认框 / 支援卡或回忆
    选择页都有），详情页又读得出卡头，所以按像素认这一页；弹窗压暗时两样都过不了线，也算离开。"""
    if img is None or not hasattr(img, "shape"):
        return False
    import cv2  # pyright: ignore[reportMissingImports]

    if img.shape[:2] != (1280, 720):
        img = cv2.resize(img, (720, 1280))
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    x1, y1, x2, y2 = LIST_ORANGE
    b = hsv[y1:y2, x1:x2]
    orange = float(((b[..., 0] >= 5) & (b[..., 0] <= 22) & (b[..., 1] >= 150) & (b[..., 2] >= 200)).mean())
    if orange < LIST_ORANGE_MIN:
        return False
    x1, y1, x2, y2 = LIST_PANEL
    t = hsv[y1:y2, x1:x2]
    return float(((t[..., 1] < 40) & (t[..., 2] >= 225)).mean()) >= LIST_PANEL_MIN


def scan(shoot, tap, swipe, ocr, sleep=_sleep, *, max_screens: int = MAX_SCREENS, on_list=None) -> dict:
    """停在一览页：逐行逐列点卡、读顶部；往下滑，连续两屏没有新卡算到底。最后点「<<」退出。返回输出 dict。
    on_list(img) -> bool：每次点击前核一下还在不在一览，不在就抛 ListLost（N203：12-03 Mac 读完第 1 张后画面回了首页，
    继续盲点点开了活动页、差点点进培育；N212：改成点之前核，离开一览后第一下也不点）。不给时照旧不核。"""
    from hiro.produce.scan_pipeline import enabled

    if enabled() and on_list is not None:
        return _scan_batched(shoot, tap, swipe, ocr, sleep, max_screens, on_list)
    seen: dict[tuple[str, str], dict] = {}
    idle, complete = 0, False
    master: list = []  # 进度日志补稀有度用：第一次要时才读主数据

    def rarity_for_log(head: dict) -> str | None:
        # 稀有度角标常读不到（12-06 Windows 96 张里 80 张日志写 None）；结果里 attach_ids 会按主数据补，日志这里先补上，不改 head
        if head["rarity"]:
            return head["rarity"]
        if not master:
            master.append(_Master.load())
        mst = master[0]
        cid = mst.resolve(head) if mst is not None else None
        return mst.rarity.get(cid) if mst is not None and cid else None

    def check() -> None:
        if on_list is not None and not on_list(shoot()):
            raise ListLost({"scanned_at": time.strftime("%Y-%m-%d %H:%M:%S"), "complete": False,
                            "idols": list(seen.values())})  # fmt: skip

    for _ in range(max_screens):
        new = 0
        prev_key = None
        for x, y in tap_points(shoot()):
            check()
            tap(x, y)
            sleep(0.8)
            head = read_header(ocr(shoot()))
            if _needs_retap(head, prev_key):  # 每张卡大多只点一次：这一下没读成就原位补点一次（复核 12-09）
                check()
                tap(x, y)
                sleep(0.8)
                head = read_header(ocr(shoot())) or head
            prev_key = card_key(head) if head else None
            if head is None:
                continue
            if card_key(head) not in seen:
                seen[card_key(head)] = head
                new += 1
                logger.info(
                    "偶像卡 %d：【%s】%s %s %s %s",
                    len(seen),
                    head["title"],
                    head["character"],
                    rarity_for_log(head),
                    head["plan"],
                    head["effect"],
                )
        # 这一屏最后一下点完可能已经离开一览（读不到卡头就 continue）：先核，不然会把「没新卡」算进到底、点 BACK、报完整（CodeRabbit #367）
        check()
        idle = idle + 1 if new == 0 else 0
        if idle >= 2:
            complete = True
            break
        check()  # 滑动前
        before = _grid(shoot())
        swipe(*SWIPE)
        sleep(1.2)
        # 11-28 DMM：滑动偶尔没生效（列表没动），点的还是同一屏、两屏没新卡就当成到底，99 张只扫了 28 张。
        # 滑完比一下网格有没有动：没动就再滑，几次都不动才是真到底
        for _ in range(SWIPE_RETRIES):
            if _moved(before, _grid(shoot())):
                break
            logger.info("偶像卡列表没动，再滑一次")
            check()  # N214：再滑之前也核（离开一览时会一直「没动」，不再往别的页面上滑）
            swipe(*SWIPE)
            sleep(1.2)
        else:
            if not _moved(before, _grid(shoot())):
                logger.info("偶像卡列表滑不动了：到底")
                complete = True
                break
    check()  # 点「<<」前：滑动中离开一览会被当成滑不动 = 到底，这里拦下，不盲点 BACK、不报完整
    tap(*BACK)
    sleep(1.0)
    return {"scanned_at": time.strftime("%Y-%m-%d %H:%M:%S"), "complete": complete, "idols": list(seen.values())}


def _scan_batched(shoot, tap, swipe, ocr, sleep, max_screens, on_list):
    from hiro.produce.scan_pipeline import ScanQueue

    seen: dict[tuple[str, str], dict] = {}
    futures = []

    queue: ScanQueue | None = None

    def collect(*, allow_cancelled: bool = False) -> int:
        added = 0
        while futures and futures[0].done():
            fut = futures.pop(0)
            if allow_cancelled and fut.cancelled():
                continue
            head = fut.result()
            if head and card_key(head) not in seen:
                seen[card_key(head)] = head
                added += 1
        return added

    def check(img=None):
        frame = shoot() if img is None else img
        if not on_list(frame):
            if queue is not None:
                queue.close(cancel_pending=True)
                collect(allow_cancelled=True)
            raise ListLost({"scanned_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                            "complete": False, "idols": list(seen.values())})  # fmt: skip
        return frame

    complete = False
    with ScanQueue() as q:
        queue = q
        for n in range(max_screens):
            screen = []
            for x, y in tap_points(shoot()):  # 每下点击前照旧 check()；取点只截一帧
                check()
                tap(x, y)
                sleep(0.8)
                img = check()
                fut = queue.submit(lambda im: read_header(ocr(im)), img)
                futures.append(fut)
                screen.append((x, y, fut))
                collect()
            # 滑走前等这一屏读完：没读成的那几下原位补点一次（复核 12-09：每张卡大多只点一次，读失败就漏、还报完整）。
            # 先按点击顺序收完这一屏的读数，补点读到的新卡排在后面
            for _, _, fut in screen:
                fut.result()
            collect()
            prev_key = None
            for x, y, fut in screen:
                got = fut.result()
                if _needs_retap(got, prev_key):
                    check()
                    tap(x, y)
                    sleep(0.8)
                    again = read_header(ocr(check()))
                    if again and card_key(again) not in seen:
                        seen[card_key(again)] = again
                    got = again or got
                prev_key = card_key(got) if got else None
            logger.info("偶像卡：第 %d 屏采集完成（已认出 %d 张）", n + 1, len(seen))
            before = _grid(check())
            for _ in range(SWIPE_RETRIES + 1):
                check()
                swipe(*SWIPE)
                sleep(1.2)
                after = check()
                if _moved(before, _grid(after)):
                    break
            else:
                complete = True
                break

    for future in futures:
        head = future.result()
        if head and card_key(head) not in seen:
            seen[card_key(head)] = head
    check()
    tap(*BACK)
    sleep(1.0)
    return {"scanned_at": time.strftime("%Y-%m-%d %H:%M:%S"), "complete": complete, "idols": list(seen.values())}


# 汉字「一」和长音「ー」字形一样，OCR 会互认（11-26「【一つ踏み出した先に】」读成「ーつ」）：卡名两边都统一成长音再比
_DASHES = str.maketrans({"一": "ー", "－": "ー", "-": "ー", "―": "ー", "ｰ": "ー"})


# 异体字：OCR 会读成旧字形 / 异体（12-01 Windows：「仮装狂騒曲」读成「騷」，N132）。和技能卡名共用一份（hiro.vision.deck）
_VARIANTS = CHAR_VARIANTS


def _title_key(title: str) -> str:
    """卡名比对用的键：fold 之后长音 / 异体统一，再去掉标点和符号（「ミラクルナナウ(ﾟ∀ﾟ)！」OCR 读成「(∀°)!」，N132）。"""
    import unicodedata

    t = fold(title).translate(_DASHES).translate(_VARIANTS)
    # 颜文字里孤立的组合浊点 / 半浊点（「ﾟ∀ﾟ」）：能和前一个假名合成的 NFKC 已经合了，剩下的是残留，去掉（不放宽到所有 Mn）
    t = t.replace("\u3099", "").replace("\u309a", "")
    return "".join(ch for ch in t if unicodedata.category(ch)[0] not in "PSZ" or ch == "ー")


FUZZY_MIN = 0.75  # 精确对不上时，同一偶像的卡里卡名相似度到这个数、且比第二像的高出 FUZZY_MARGIN 才认
FUZZY_MARGIN = 0.15


def _fuzzy_title(key: str, candidates: dict[str, str]) -> str | None:
    """同一偶像的卡 {卡名键: id} 里找和 key 最像的一张；不够像或有两张差不多像时 None（不猜）。"""
    from difflib import SequenceMatcher

    if not key or not candidates:
        return None
    scored = sorted(((SequenceMatcher(None, key, k).ratio(), cid) for k, cid in candidates.items()), reverse=True)
    best = scored[0]
    second = scored[1][0] if len(scored) > 1 else 0.0
    return best[1] if best[0] >= FUZZY_MIN and best[0] - second >= FUZZY_MARGIN else None


class _Master:
    """主数据里偶像卡的索引（attach_ids / 扫描进度日志共用）：角色姓名 → 角色 id、(卡名键, 角色 id) → 卡 id、卡 id → 稀有度 / 卡名。
    主数据取 game.db + 模拟器主数据里 game.db 没有的新卡；不可用时 load() 返回 None。"""

    def __init__(self, cat):
        self.chars = {fold(f"{r['lastName']}{r['firstName']}"): r["id"] for r in cat.rows_merged("Character")}
        cards = cat.rows_merged("IdolCard")
        self.index = {(_title_key(r["name"]), r["characterId"]): r["id"] for r in cards}
        self.by_char: dict[str, dict[str, str]] = {}
        for (k, ch), cid in self.index.items():
            self.by_char.setdefault(ch, {})[k] = cid
        self.rarity = {r["id"]: str(r.get("rarity") or "").rsplit("_", 1)[-1].upper() or None for r in cards}
        self.names = {r["id"]: fold(r["name"]) for r in cards}

    @staticmethod
    def load() -> _Master | None:
        try:
            from hiro.state.context import catalog

            return _Master(catalog())
        except Exception as e:  # noqa: BLE001  主数据不在：只出原文
            logger.info("主数据不可用，idol_card_id 留空：%s", e)
            return None

    def resolve(self, c: dict) -> str | None:
        cid = self.chars.get(fold(c["character"]))
        key = _title_key(c["title"])
        return (self.index.get((key, cid)) or _fuzzy_title(key, self.by_char.get(cid) or {})) if cid else None

    def exact(self, c: dict) -> bool:
        """读到的卡名（只 fold）和主数据卡名一字不差：同一张卡读了两条时优先留这条。"""
        return bool(c.get("idol_card_id")) and fold(c["title"]) == self.names.get(c["idol_card_id"])


def dedupe_ids(idols: list[dict], master: _Master | None = None) -> list[dict]:
    """同一个 idol_card_id 只留一条（N254：12-06 Windows【わたしが一番!】花海咲季一次读成「わたしがー番!」，
    扫描按卡名原文去重、两条都留下，又都对上 i_card-hski-2-000，入库 96 条、实际 95 张）。
    卡名和主数据一字不差的优先，都一样就留先读到的；没对上 id 的照留（不知道是不是同一张）。"""
    keep: dict[str, int] = {}
    out: list[dict] = []
    for c in idols:
        cid = c.get("idol_card_id")
        if not cid:
            out.append(c)
            continue
        if cid not in keep:
            keep[cid] = len(out)
            out.append(c)
            continue
        first = out[keep[cid]]
        if master is not None and master.exact(c) and not master.exact(first):
            out[keep[cid]] = c
            first, c = c, first
        logger.info("偶像卡重复：【%s】%s 和【%s】%s 是同一张 %s，只留前者", first["title"], first["character"], c["title"],
                    c["character"], cid)  # fmt: skip
    return out


def attach_ids(inv: dict) -> dict:
    """按主数据对上 idol_card_id：IdolCard.name == 卡名、角色姓名 == 读到的角色名，两边都 fold（去空格、全角半角统一）再比；
    主数据取 game.db + 模拟器主数据里 game.db 没有的新卡。对上后稀有度没读到的按主数据补，同一张卡读了两条的只留一条（N254）。
    主数据有的卡名用全角标点（「Yellow Big Bang！」），OCR 读成半角「!」，不 fold 就对不上、卡面出不来（11-25）。对不上的留空，入库时再按资料库对。"""
    master = _Master.load()
    if master is None:
        return inv
    for c in inv["idols"]:
        # 对不上时留着原来的编号（入库合并上一份时，旧记录里已经对上的不能被清空）
        c["idol_card_id"] = master.resolve(c) or c.get("idol_card_id")
        if c["idol_card_id"] and not c.get("rarity"):  # 稀有度角标 OCR 常读不到（R 卡几乎全空）：按主数据补
            c["rarity"] = master.rarity.get(c["idol_card_id"])
    inv["idols"] = dedupe_ids(inv["idols"], master)
    return inv


# 「お知らせ」详情框底下有「一覧に戻る」，整屏 OCR 会被当成详情页的「一覧」（G1 第 3 轮 11-26：
# 回忆扫完回首页，游戏弹出新公告，扫偶像卡以为进了详情页，最后报「找不到決定」）
NOT_MARKS = ("戻る",)


def _hit(text: str, marks) -> bool:
    return any(m in text for m in marks) and not any(n in text for n in NOT_MARKS)


def page_seen(img, ocr, marks, crop=None, crop_ocr=None) -> bool:
    """img 上认得出 marks 里任意一个字：先看整屏 OCR（ocr(img) → [(文字, 框)]），没有再对 crop 那块放大读（crop_ocr(块) → [(文字, …)]）。"""
    if any(_hit(t, marks) for t, _ in ocr(img)):
        return True
    if crop is None or crop_ocr is None or img is None:
        return False
    x1, y1, x2, y2 = crop
    return any(_hit(t, marks) for t, *_ in crop_ocr(img[y1:y2, x1:x2]))


def close_info_popups(shoot, tap, ocr, *, sleep=_sleep, rounds: int = 3, settle: float = 1.0) -> int:
    """把「お知らせ」「〜獲得」这类只有「閉じる」的说明框关掉（判据同日常 hiro.daily_guard.classify_popup，含ジュエル的框只认キャンセル）。
    回首页后游戏可能过一两秒才弹新公告，所以没看到框也再等 settle 秒看一眼，连着两眼都没有才算干净。返回关掉了几个。"""
    from hiro.daily_guard import classify_popup

    closed = quiet = 0
    for _ in range(rounds + 2):
        hit = classify_popup([(t, 1.0, r) for t, r in ocr(shoot())])
        if hit is None:
            quiet += 1
            if quiet >= 2 or closed >= rounds:
                break
        else:
            quiet = 0
            logger.info("关掉弹窗（%s）", hit[0])
            tap(*hit[1])
            closed += 1
        sleep(settle)
    return closed


def main() -> int:
    ap = argparse.ArgumentParser(description="偶像卡库存扫描（只读，从首页开始）")
    ap.add_argument("--out", default="reports/live/idol-inventory.json")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="[%(asctime)s] [%(levelname)s] [%(name)s] %(message)s")

    from hiro.tool_device import open_tool_device
    from hiro.vision.ocr import ocr as ocr_crop
    from hiro.vision.ocr import screen_texts

    d = open_tool_device()

    def ocr(img):
        return [(t.text, tuple(int(v) for v in t.rect)) for t in screen_texts(img)]

    def has(marks, crop, tries=8):
        # N288（12-08 MuMu 新装）：第一次进アイドル游戏要下资源（「データダウンロード中」），等它下完、不占这 8 次
        from hiro.produce.download_wait import wait_marks

        return wait_marks(d.screenshot, ocr, marks, sleep=_sleep, tries=tries,
                          seen=lambda im, o: page_seen(im, o, marks, crop, lambda c: ocr_crop(c, scale=3)))  # fmt: skip

    from hiro.runtime import nav

    if not nav.back_home(
        d
    ):  # 底栏「アイドル」按坐标点，先确保在首页（G1-F1：上一个扫描停在メモリー編成页，盲点后 12 秒失败）
        outcome.stop("游戏不在首页，也没能自己退回首页；回到首页后再扫一次")
        return 3
    close_info_popups(d.screenshot, d.tap, ocr)  # 回首页后弹出的新公告（G1 第 3 轮）
    d.tap(*NAV_IDOL)
    _sleep(2.0)
    close_info_popups(d.screenshot, d.tap, ocr, rounds=2, settle=0.5)
    d.tap(*NAV_P_IDOL)
    if not has(DETAIL_MARKS, DETAIL_CROP):
        outcome.stop("没进到偶像详情页（找不到「一覧」）")
        return 3
    d.tap(*LIST_BUTTON)
    if not has(LIST_MARKS, LIST_CROP):
        outcome.stop("没打开偶像一览（找不到「決定」）")
        return 3

    def on_list(img) -> bool:
        # 一闪而过的过场 / 点完卡头刷新中：像素判据不过时隔一会儿再看两眼，都不过才算离开
        for i in range(3):
            if on_idol_list(img):
                return True
            if i < 2:
                _sleep(0.6)
                img = d.screenshot()
        return False

    try:
        inv = attach_ids(
            scan(
                d.screenshot, d.tap, lambda x1, y1, x2, y2: d.swipe(x1, y1, x2, y2, duration=0.6), ocr, on_list=on_list
            )
        )
    except ListLost as e:
        outcome.stop(f"{e}；回到首页后再扫一次")
        return 3
    d.tap(*HOME)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(inv, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(inv['idols'])} 张偶像卡 → {args.out}（complete={inv['complete']}）", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(outcome.main(main))
