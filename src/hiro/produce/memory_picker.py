# 部分逻辑基于 KAA（kotones-auto-assistant，GPL-3.0）
"""回忆（メモリー）选择页的点击路径与只读扫描：给总控在实机上跑，产出 reports/live/memory-inventory.json。

画面（编成页点某一格回忆打开的选择页，720x1280；依据 reports/live/memory-formation/cand-*.jpg、memscan2-*.jpg）：
- 顶部：所选回忆的属性 ボーカル / ダンス / ビジュアル / 体力（y≈70）与百分比（y≈103）。
- 详情栏两页（中间「1/2」(361,533)，左右箭头约 (230,530) / (485,530)）：
  1/2 = 獲得可能スキルカード：入手时机标签（「開始時に獲得」/「中間試験/1次オーディション後に獲得」，y≈198）、卡名（y≈240）、效果；
  2/2 = 能力（被动）列表。
- 回忆格：3 列（中心 x 140 / 360 / 580，宽约 210），行高约 118、行距约 137.5；行的上下沿按饱和度空隙找（滚动后位置会变）。
- 底栏 y≈1050：「編成詳細」(135)、筛选图标 (399) + 当前排序名「プロデュースク…」(495)、升降序图标 (653)；
  最底「キャンセル」(211,1162) /「決定」(475,1160)。
只读：选回忆不会改编成，只有「決定」才生效。扫描结束一律点「キャンセル」；筛选 / 排序对话框只用「キャンセル / 閉じる」关闭。
筛选 / 排序 / 关键词搜索的对话框还没有样本：explore() 负责去拍，拍完再补点击路径。
"""

import contextlib
import hashlib
import json
import logging
import re
import time
from collections.abc import Callable
from pathlib import Path

from hiro import imgio
from hiro.devices.active import sleep as _sleep
from hiro.produce.ops import find_text, ocr_boxes, roi_diff

import cv2
import numpy as np

logger = logging.getLogger(__name__)
PROGRESS_EVERY = 1  # 每页更新，避免分片全读时几分钟只有「开始」

COL_X = (140, 360, 580)
CELL_W, CELL_H_MIN = 210, 100
GRID_X = (35, 687)
GRID_Y = (560, 1040)  # 回忆格区（上面是详情栏，下面是底栏），用来判断画面变没变
ROW_BOTTOM_MAX = 995  # 完整行的下沿上限：再往下被浮在列表上的「編成詳細 / 筛选 / 排序」按钮（y≈1000–1060）挡住
ROW_H = (108, 128)  # 完整行高（实测 117–120）
GAP_MIN_H = 8  # 空白带至少这么高才算行间空隙（真空隙约 19 像素）；更薄的是卡面里的浅色横线，不能把一行切碎
FG_SAT_MIN, FG_VAL_MAX = 30, 180  # 分行用的「不是背景」像素：饱和度 ≥ 30 或亮度 ≤ 180
ROW_PROBE_W = 120  # 分行时每列只量中间这么宽
ROW_FG_MIN = 0.10  # 一条横线「不是背景」的占比 ≥ 这个算有内容（空隙实测 0.00，行内 ≥ 0.24）
CELL_EMPTY_SAT = 15  # 格子平均饱和度低于这个算空格（空格约 0；浅色卡面整格只有 41–50，以前用的 40 太贴近）
DETAIL_ROI = (40, 170, 640, 340)
DETAIL_OCR_BOTTOM = 560  # 详情栏 + 页码「1/2」（y≈535）的下沿；翻页 / 读详情只 OCR 这以上  # 详情栏 (x, y, w, h)：换选中回忆 / 换页时这里变
PICKER_BAR_TOP = 980  # 底栏「編成詳細 / 排序 / キャンセル / 決定」所在区域上沿（只 OCR 这 300px 比整屏快约 4 倍）
OPEN_BAR_DIFF = 2.0  # 底栏与刚 OCR 确认过「还在选择页」的帧平均像素差低于此值时复用结果（同页格间 / 翻详情页）
OPEN_BAR_STD_MIN = 5.0  # 纯色 / 黑帧（含离线测试零矩阵）不缓存，始终走 OCR
STATS_ROI = (100, 30, 600, 90)
PAGE_PREV, PAGE_NEXT = (230, 530), (485, 530)
CANCEL_TAP = (211, 1162)
FILTER_TAP, SORT_KEY_TAP, SORT_DIR_TAP = (399, 1050), (495, 1050), (653, 1050)
SWIPE_FROM, SWIPE_ROWS = 1000, 2  # 一次上滑 2 行（行距 137.5），可见 3 行 → 与上一页重叠 1 行，用来核对没有跳行
SCROLL_STEP_MAX = int(
    3 * 137.5
)  # 一次滑动最多这么多像素（3 行）：上滑 1000→588、下滑 600→1012，都在列表区（560–1040）里
SWIPE_DURATION, SWIPE_HOLD = (
    1.0,
    0.4,
)  # 慢滑 + 终点停住再抬起：不带惯性（2026-11-01 实机：3 行快滑一次滚过 4 行以上，整行漏扫）
CELL_MATCH_MAX = 14.0  # 两张格子缩略图（48x24 灰度）平均差 ≤ 这个算同一格（行带上下差 1–2 像素也能对上）
MAX_BACKTRACK = 3
ROW_PITCH = 137.5
SCROLL_TOP_TARGET = (
    585  # 读完一页把最后一行滑到这个上沿（11-26：滑到第一行原位 y≈605 时第 3 行下沿过 ROW_BOTTOM_MAX，每页只前进 1 行）
)
TIMING = {"開始時": "start", "中間試験": "mid", "オーディション後": "mid"}
CLOSE_TEXTS = ("キャンセル", "閉じる", "戻る")
ABILITY_GAP = 22  # 同一张能力卡片里相邻两行的间距 ≤ 这个；卡片之间更大

TAP_TIMEOUT = 3.0
SELECTED_BAND = (2, 14)  # 选中框（橙色四角）在格子外沿外侧这么多像素里
SELECTED_ARM = 40  # 每个角量横竖各这么长
SELECTED_MIN = (
    800  # 四角橙色像素合计 ≥ 这个算选中（11-19 实机：选中格 1350–1570，其他格 ≤ 约 380，邻格的框会漏进来一点）
)
SCROLL_SETTLE = 0.8
OFFER_MAX_AGE = 1.5  # offer_frame 留下的帧放超过这么久就不用（中间可能出了别的事）


def picker_open(boxes) -> bool:
    """在回忆选择页：底部有「キャンセル」「決定」，底栏有「編成詳細」。"""
    # 「編成詳細」RapidOCR 常读歪（半分辨率帧「成詳綱」），认中间的「成詳」也算；キャンセル / 決定 仍须都在
    return (
        all(find_text(boxes, t) is not None for t in ("キャンセル", "決定"))
        and find_text(boxes, ("編成詳細", "成詳")) is not None
    )


def grid_rows(img: np.ndarray) -> list[tuple[int, int]]:
    """可见的完整回忆行 [(y1, y2)]：按每条横线「不是背景」的像素占比找行间空隙，取高度够的段。"""
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    # 「不是背景」的像素：有颜色或偏暗。行间空隙是近白的底，占比≈0；浅色 / 薄荷绿锁格的平均饱和度只有 26–39，按平均饱和度分不开
    # （11-25：B+ / F 行被当成空隙切碎，只认出 1 行，翻 20 页后「对不上」中止）
    fg = (hsv[:, :, 1] >= FG_SAT_MIN) | (hsv[:, :, 2] <= FG_VAL_MAX)
    # 每列只看中间 ROW_PROBE_W 像素（选中格的橙色角框横臂 40 像素伸进空隙，量不到中间），3 列取最大（末行只有 1–2 格也认得出）
    frac = np.max([fg[:, cx - ROW_PROBE_W // 2 : cx + ROW_PROBE_W // 2].mean(1) for cx in COL_X], axis=0)
    filled = [bool(frac[y] >= ROW_FG_MIN) for y in range(GRID_Y[0], GRID_Y[1])]
    # 夹在两段有内容之间、不到 GAP_MIN_H 高的空白带是卡面里的浅色横线，不是行间空隙：填平
    i = 0
    while i < len(filled):
        if filled[i]:
            i += 1
            continue
        j = i
        while j < len(filled) and not filled[j]:
            j += 1
        if i > 0 and j < len(filled) and j - i < GAP_MIN_H:
            filled[i:j] = [True] * (j - i)
        i = j
    rows, start = [], None
    for off, f in enumerate(filled):
        y = GRID_Y[0] + off
        if f and start is None:
            start = y
        elif not f and start is not None:
            # 顶部被详情栏截断的半行、底部被浮动按钮挡住的行（2026-11-01 第二次扫描：最后一行被挡、对不上下一页）都不要
            if ROW_H[0] <= y - start <= ROW_H[1] and start > GRID_Y[0] and y <= ROW_BOTTOM_MAX:
                rows.append((start, y))
            start = None
    return rows


def grid_cells(img: np.ndarray) -> list[dict]:
    """可见的完整回忆格：[{row, col, center, rect, hash}]，从左到右、从上到下。hash 用于翻页去重。"""
    out = []
    for r, (y1, y2) in enumerate(grid_rows(img)):
        for c, cx in enumerate(COL_X):
            x1 = cx - CELL_W // 2
            crop = img[y1:y2, x1 : x1 + CELL_W]
            if float(cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)[:, :, 1].mean()) < CELL_EMPTY_SAT:
                continue  # 最后一行不满 3 格
            # 去掉外沿 8 像素（选中时的橙色框）再算指纹，选中与否不影响
            small = cv2.resize(cv2.cvtColor(crop[8:-8, 8:-8], cv2.COLOR_BGR2GRAY), (48, 24))
            out.append({"row": r, "col": c, "center": [cx, (y1 + y2) // 2], "rect": [x1, y1, CELL_W, y2 - y1],
                        "hash": hashlib.md5((small // 16).tobytes()).hexdigest()[:12]})  # fmt: skip
    return out


def detail_page(boxes) -> int | None:
    for t, _, (x1, y1, x2, y2) in boxes:
        # 斜杠 RapidOCR 常读成 1（「1/2」→「112」）或整个漏掉（11-19 Windows MuMu：「2/2」→「22」，翻不回第 1 页，195 格卡名全空）；
        # 页码只有 1/2、2/2：三位且中间是 1 / l / I / |、或两位「12」「22」都按页码算（只认详情栏页码那一行、居中的框）
        if not 480 <= (y1 + y2) // 2 <= 580:
            continue
        t = t.replace(" ", "")
        if m := re.fullmatch(r"([12])[/1lI|]2", t):
            return int(m.group(1))
        if 280 <= (x1 + x2) // 2 <= 440 and (m := re.fullmatch(r"([12])2", t)):
            return int(m.group(1))
    return None


def _lines(boxes, y1: int, y2: int) -> list[str]:
    return [
        t
        for t, _, b in sorted(boxes, key=lambda b: ((b[2][1] + b[2][3]) // 2, b[2][0]))
        if y1 <= (b[1] + b[3]) // 2 <= y2
    ]


def read_stats(boxes) -> dict:
    """顶部属性：{Vo, Da, Vi, hp}（「145+15」这类预览差值只取前面的数）。"""
    out = {}
    for key, x in (("Vo", 190), ("Da", 326), ("Vi", 468), ("hp", 630)):
        hit = next(
            (t for t, _, b in boxes if abs((b[0] + b[2]) // 2 - x) <= 45 and 55 <= (b[1] + b[3]) // 2 <= 90), None
        )
        m = re.match(r"\d+", hit.replace(" ", "")) if hit else None
        out[key] = int(m.group()) if m else None
    return out


def stats_with_fallback(img, boxes, ocr) -> dict:
    """顶栏属性；有一项没读出数字时退回整屏 OCR 再读（11-26 实机：Vo 只有一个「0」，只 OCR 上半部分读不出、整屏能读出）。"""
    s = read_stats(boxes)
    if img is not None and any(v is None for v in s.values()):
        full = read_stats(ocr(img))
        s = {k: v if v is not None else full.get(k) for k, v in s.items()}
    return s


OCR_SWAPS = (
    ("ヘ", "へ"),
    ("宜", "宣"),
    ("ー", "一"),
    ("一", "ー"),
    ("へ", "ヘ"),
)  # 实机扫描读错的：輝くキミヘ / アイドル宜言 / 精神統ー


def _name_variants(text: str) -> list[str]:
    """卡名原文 + 常见 OCR 混淆逐个替换后的写法（原文优先）。"""
    out = [text]
    for a, b in OCR_SWAPS:
        if a in text:
            out.append(text.replace(a, b))
    return out


FUZZY_NAME_MIN = 0.80  # 卡名精确 / 混淆替换都没命中时，和主数据卡名的相似度至少这么高
FUZZY_NAME_MARGIN = 0.05  # 而且要比第二像的高出这么多（同名不同强化「+」只差一个字，靠这个分开）


def fuzzy_card(text: str) -> dict | None:
    """卡名 OCR 漏字 / 错字时按相似度找主数据卡名（11-19：「アイドル宣言」读成「アイドル言」，写编成找不到这份回忆；
    「嬉しい誤算+」读成「嬌しい誤算＋」）。最像的不够像、或和第二像的分不开就给 None，不猜。"""
    from difflib import SequenceMatcher

    from hiro.vision.deck import _cards_by_full_name, card_from_name

    name = text.replace("＋", "+").replace(" ", "").strip()
    if len(name.rstrip("+")) < 3:
        return None
    scored = sorted(((SequenceMatcher(None, name, k).ratio(), k) for k in _cards_by_full_name()), reverse=True)
    if not scored or scored[0][0] < FUZZY_NAME_MIN:
        return None
    if len(scored) > 1 and scored[0][0] - scored[1][0] < FUZZY_NAME_MARGIN:
        return None
    return card_from_name(scored[0][1])


def read_card_page(boxes) -> dict:
    """详情 1/2：{timing: start|mid|None, timing_text, card_text（卡名原文）, card（主数据命中 {card_id, name, upgrade}）, effect}。"""
    from hiro.vision.deck import card_from_name

    timing_text = next((t for t in _lines(boxes, 180, 215) if "獲得" in t and "獲得可能" not in t), None)
    timing = next((v for k, v in TIMING.items() if timing_text and k in timing_text), None)
    names = list(_lines(boxes, 222, 260))
    card = next((c for t in names for v in _name_variants(t) if (c := card_from_name(v))), None)
    if card is None and names:
        card = fuzzy_card(names[0])
    return {"timing": timing, "timing_text": timing_text, "card_text": names[0] if names else None, "card": card,
            "effect": _lines(boxes, 270, 510)}  # fmt: skip


DISABLED_MARK = re.compile(r"^[発免癸]動不[可回司]")  # 能力卡角上的「発動不可」（含 Vision 的形近误读）


def read_ability_page(boxes) -> list[dict]:
    """详情 2/2：能力（被动）卡片，两列排布。按列、按纵向间距把 OCR 框拼成一张张卡片：
    [{text, disabled}]（disabled = 卡片角上有「発動不可」，例如别的偶像专用的能力），左列在前、各列从上到下。"""
    tiles = []
    for lo, hi in ((0, 360), (360, 720)):
        col = sorted(((b[1] + b[3]) // 2, b[1], b[3], t) for t, _, b in boxes
                     if lo <= (b[0] + b[2]) // 2 < hi and 120 <= (b[1] + b[3]) // 2 <= 515 and t != "獲得可能スキルカード")  # fmt: skip
        cur, last_bottom = [], None
        for _, top, bottom, t in col:
            if cur and top - last_bottom > ABILITY_GAP:
                tiles.append(cur)
                cur = []
            cur.append(t)
            last_bottom = bottom
        if cur:
            tiles.append(cur)
    out = []
    for parts in tiles:
        # 角标「発動不可」：以前单独一个框；macOS 27.2.1 的 Apple Vision 会把它和后面的文字并成一段、
        # 还读成「発動不回」「免動不可」（A16）。只认开头那一截
        disabled = any(DISABLED_MARK.match(p.replace(" ", "")) for p in parts)
        text = "".join(DISABLED_MARK.sub("", p.replace(" ", ""), count=1) for p in parts)
        if text:
            out.append({"text": text, "disabled": disabled})
    return out


CLOSED_CONFIRM, CLOSED_RECHECK_S = 3, 0.5  # 判定选择页关了之前重截核对的次数 / 间隔


class LeftPicker(RuntimeError):
    """滑动途中离开了回忆选择页、退不回来（N123：长按打开了回忆详情页，「《」也没退回去）。没点过格子，编成没被改。
    抛出前在 picker 上打 left_picker 标记：调用方的收尾（恢复排序 / 筛选、点キャンセル、回首页）看到它就什么都不点，
    免得在详情页上盲点（#255 审查）。"""


def _left_picker(picker, msg: str) -> LeftPicker:
    picker.left_picker = True
    return LeftPicker(msg)


DETAIL_HINTS = ("プロデュース振り返り", "プロデュース履歴")  # 回忆详情页（长按回忆格打开）才有的字
DETAIL_BACK = (85, 1213)  # 详情页左下「《」
TOP_CHECK_EVERY = 4  # 滑回顶部时每滑这么多次确认一次还在选择页


def detail_open(boxes) -> bool:
    """回忆详情页（不是选择页）：有「プロデュース振り返り / プロデュース履歴」，没有选择页的 キャンセル / 決定 / 編成詳細。"""
    return find_text(boxes, DETAIL_HINTS) is not None and not picker_open(boxes)


def back_to_picker(picker: "Picker", img: np.ndarray) -> np.ndarray | None:
    """是回忆详情页就点「《」退回：回到选择页返回新画面，退不回返回 None。不是详情页（选择页、黑帧、读不出字）原样返回 img，
    由原来的逻辑处理（单帧读不出不算离开，同 test_one_bad_frame_does_not_count_as_picker_closed）。"""
    boxes = picker.ocr(img)
    if not detail_open(boxes):
        return img
    logger.warning("回忆扫描：滑动被当成长按，打开了回忆详情页，点「《」退回选择页")  # 不算降级：导航
    for _ in range(2):
        picker.click(*DETAIL_BACK)
        picker.sleep(1.2)
        img = picker.shoot()
        if picker_open(picker.ocr(img)):
            return img
    return None


class PickerClosed(RuntimeError):
    """回忆选择页不见了（多半点成了「決定」，编成可能被改了）：扫描 / 读取立即停下，不再点任何东西。"""


class Picker:
    """回忆选择页上的操作。shoot / click / swipe / ocr / clock / sleep 可注入（离线测试）。"""

    def __init__(
        self, shoot, click, swipe, *, ocr=ocr_boxes, clock=time.monotonic, sleep=_sleep, calib_dir: Path | None = None
    ):
        self.shoot, self.click, self.swipe, self.ocr, self.clock, self.sleep = shoot, click, swipe, ocr, clock, sleep
        self.calib_dir, self._n = calib_dir, 0
        self.formation_may_have_changed = False  # 扫描中选择页关了（编成可能被改）：调用方收尾时保留现场
        self._selected_img = None  # select_checked 刚截到的稳定帧：紧接着 read_selected 复用，省一次截图
        self._open_bar = None  # 最近一次确认 picker_open 的底栏像素块（y >= PICKER_BAR_TOP）
        self._open_bar_boxes: list | None = None
        self._scrolls = 0  # 滑过几次列表（offer_frame 的帧只在同一屏里用）
        self._offered = None  # (滑动次数, 时刻, 帧)：上一格翻完详情页留下的帧，下一格 select_checked 当「点之前」用

    def snap(self, img, tag: str) -> None:
        if self.calib_dir is None:
            return
        self.calib_dir.mkdir(parents=True, exist_ok=True)
        self._n += 1
        imgio.imwrite(str(self.calib_dir / f"{self._n:04d}-{tag}.jpg"), img, [cv2.IMWRITE_JPEG_QUALITY, 90])

    def _wait_change(self, before, roi, timeout=TAP_TIMEOUT):
        t0 = self.clock()
        while True:
            img = self.shoot()
            if roi_diff(before, img, roi) > 6:
                self.sleep(0.3)  # 等文字渐入
                return True, self.shoot()
            if self.clock() - t0 >= timeout:
                return False, img
            self.sleep(0.15)

    def offer_frame(self, img) -> None:
        """上一格做完（详情页翻完、等稳）刚截的帧：同一屏、OFFER_MAX_AGE 秒内，下一格「点之前」直接用，不再截
        （12-09 探索：回忆逐格每格至少 5 次截图，MuMu adb 每次约 214 ms；这一张就是上一格刚截的，中间什么都没点）。"""
        self._offered = (self._scrolls, self.clock(), img) if img is not None else None

    def _take_offered(self):
        offered, self._offered = getattr(self, "_offered", None), None
        if offered is None:
            return None
        scrolls, t, img = offered
        if scrolls != getattr(self, "_scrolls", 0) or self.clock() - t > OFFER_MAX_AGE:
            return None
        return img

    def select(self, cell: dict) -> np.ndarray:
        """点一格；详情栏变了（或本来就是这格）后返回画面。"""
        return self.select_checked(cell)[1]

    def _bar_ocr(self, img) -> list:
        """只 OCR 底栏（キャンセル / 決定 / 編成詳細 都在 PICKER_BAR_TOP 以下）：比整屏 OCR 快约 4 倍。"""
        if img is not None and getattr(img, "shape", None) and img.shape[0] > PICKER_BAR_TOP:
            return self.ocr(img[PICKER_BAR_TOP:])
        return self.ocr(img)

    def _bar_matches_open(self, img) -> bool:
        """这一帧的底栏和刚用 OCR 确认过「还在选择页」的底栏几乎完全一样（同页读下一格 / 翻详情页）。"""
        prev = getattr(self, "_open_bar", None)
        if prev is None or img is None or not getattr(img, "shape", None) or img.shape[0] <= PICKER_BAR_TOP:
            return False
        cur = img[PICKER_BAR_TOP:]
        if cur.shape != prev.shape:
            return False
        return float(np.abs(cur.astype(np.int16) - prev.astype(np.int16)).mean()) < OPEN_BAR_DIFF

    def _remember_open_bar(self, img, boxes) -> None:
        if img is not None and getattr(img, "shape", None) and img.shape[0] > PICKER_BAR_TOP:
            bar = img[PICKER_BAR_TOP:]
            if float(bar.std()) >= OPEN_BAR_STD_MIN:
                self._open_bar = bar.copy()
                self._open_bar_boxes = boxes
                return
        self._open_bar = None
        self._open_bar_boxes = None

    def ensure_open(self, boxes=None, img=None) -> list:
        """还在回忆选择页（キャンセル / 決定 / 編成詳細 都在）；不在了抛 PickerClosed。返回用过的 OCR 结果。"""
        if boxes is None:
            frame = img if img is not None else self.shoot()
            if self._bar_matches_open(frame) and self._open_bar_boxes is not None:
                return self._open_bar_boxes
            boxes = self._bar_ocr(frame)
            if picker_open(boxes):
                self._remember_open_bar(frame, boxes)
                return boxes
        elif picker_open(boxes):
            return boxes
        # 单帧不在不算数：DMM 截图偶尔是黑帧 / 详情栏动画中间的帧（11-19 DMM：两次扫描都在页还开着时误判关闭停下）。
        # 隔一会儿重截核对，连续 CLOSED_CONFIRM 次都不在才算真关了
        self._open_bar = None
        self._open_bar_boxes = None
        for _ in range(CLOSED_CONFIRM):
            self.sleep(CLOSED_RECHECK_S)
            frame = self.shoot()
            boxes = self._bar_ocr(frame)
            if picker_open(boxes):
                self._remember_open_bar(frame, boxes)
                return boxes
        raise PickerClosed("回忆选择页不见了（可能点成了「決定」，编成可能被改了）")

    def _wait_select(self, before, cell: dict, timeout=TAP_TIMEOUT) -> tuple[bool, bool, np.ndarray]:
        """等点击目标格生效：详情栏变了或橙色选中框切到目标格即结束等待；若详情差值 <= 6，等文字渐入后如实返回 refreshed=False。"""
        if not cell.get("rect"):
            changed, img = self._wait_change(before, DETAIL_ROI, timeout=timeout)
            return changed, changed, img
        t0 = self.clock()
        while True:
            img = self.shoot()
            if roi_diff(before, img, DETAIL_ROI) > 6:
                self.sleep(0.3)
                return True, True, self.shoot()
            if cell_selected(img, cell):
                self.sleep(0.35)
                settled = self.shoot()
                changed = roi_diff(before, settled, DETAIL_ROI) > 6
                if not changed and roi_diff(img, settled, DETAIL_ROI) > 1.5:
                    # 详情栏还在淡入中，多等一拍避免截到半过渡帧
                    self.sleep(0.25)
                    settled = self.shoot()
                    changed = roi_diff(before, settled, DETAIL_ROI) > 6
                return True, changed, settled
            if self.clock() - t0 >= timeout:
                return False, False, img
            self.sleep(0.15)

    def select_checked(self, cell: dict) -> tuple[bool, np.ndarray]:
        """点一格（只点一次），返回 (详情栏变了没有, 画面)。点之前核对还在选择页。
        详情栏没变也不再点同一格：再点已选中的格子可能被游戏当成「決定」（11-16：扫描中选择页关了、编成第 1 格被换成
        ラブリーウインク），只多等一会儿。"""
        before = self._take_offered()
        if before is None:
            before = self.shoot()
        self.ensure_open(img=before)
        if cell.get("rect") and cell_selected(before, cell):
            # 已经是选中格（从空格子打开选择页时第一格默认选中）：再点会被当成「決定」（11-19 扫描一开始就关了选择页），只读不点
            logger.info("回忆选择页：第 %s 格已经选中，不点", cell.get("row", "?"))
            self._selected_img = before
            return True, before
        from hiro.produce.scan_pipeline import enabled

        self.click(*cell["center"])
        if enabled():
            confirmed, changed, img = self._wait_select(before, cell)
            if not confirmed:
                self.sleep(0.8)
                _, changed, img = self._wait_select(before, cell)
        else:
            changed, img = self._wait_change(before, DETAIL_ROI)
            if not changed:
                self.sleep(0.8)
                changed, img = self._wait_change(before, DETAIL_ROI)
        self._selected_img = img
        return changed, img

    def _detail_ocr(self, img) -> list:
        """只 OCR 画面上半部分（详情栏和页码「1/2」都在 DETAIL_OCR_BOTTOM 以上）：整屏 OCR 约 0.38 秒，读一格要好几次。
        选择页还开着没有的核对在点格子 / 翻页 / 读完时只看底栏（_bar_ocr + 同页像素复用）。"""
        return self.ocr(img[:DETAIL_OCR_BOTTOM])

    def to_page(self, page: int, *, img=None, boxes=None) -> tuple[np.ndarray, list]:
        """详情栏翻到第 page 页（1 / 2）。每次点翻页箭头前核对还在选择页、并且认出了页码（认不出页码就不盲点，等一下重读）。
        调用方刚截好画面 / 跑过详情栏 OCR 时可传入 img / boxes，省去重复截屏和 OCR。"""
        if img is None:
            img = self.shoot()
        if boxes is None:
            boxes = self._detail_ocr(img)
        for _ in range(3):
            cur = detail_page(boxes)
            if cur == page:
                self._page = page
                return img, boxes
            if cur is None:
                self.sleep(0.4)
                img = self.shoot()
                boxes = self._detail_ocr(img)
                continue
            # 点翻页箭头前对同一帧核对选择页还开着：选择页关了时编成页上的字可能被读成页码，不能在编成页上点（#116 第三轮）
            self.ensure_open(img=img)
            self.click(*(PAGE_NEXT if cur < page else PAGE_PREV))
            _, img = self._wait_change(img, DETAIL_ROI)
            boxes = self._detail_ocr(img)
        self._page = detail_page(boxes)
        return img, boxes

    def read_selected(self) -> dict:
        """读选中这一格的详情两页。从详情栏当前停的那页读起、读完不翻回去（11-26 实机：选另一格后详情栏停在原来那页），
        每格只翻一次页。复用 select_checked 刚截的帧和第 1 页刚跑好的详情 OCR，省去重复截屏与重复 OCR。"""
        first = 2 if getattr(self, "_page", None) == 2 else 1
        entry: dict = {}
        cur_img, cur_boxes = getattr(self, "_selected_img", None), None
        self._selected_img = None
        native_to_page = type(self).to_page is Picker.to_page
        for idx, page in enumerate((first, 3 - first)):
            if native_to_page and idx == 0 and cur_img is not None:
                cur_img, cur_boxes = self.to_page(page, img=cur_img)
            elif native_to_page and idx == 1 and cur_img is not None:
                # 刚读完上一页、期间没做任何点击：复用同一帧和详情栏 OCR，避免对同一页跑两次 OCR
                cur_img, cur_boxes = self.to_page(page, img=cur_img, boxes=cur_boxes)
            else:
                cur_img, cur_boxes = self.to_page(page)
            if page == 1:
                entry = {
                    "stats": stats_with_fallback(cur_img, cur_boxes, self.ocr),
                    **read_card_page(cur_boxes),
                    **entry,
                }
            else:
                entry["abilities"] = read_ability_page(cur_boxes)
        # 读完核对选择页还开着：点格子被当成「決定」时选择页会关、编成可能被改；翻页只 OCR 上半部分看不到底部按钮，
        # 这层核对不能省（#116 第二轮审查：一页最后一格 / 片尾 / 预算到时关了会发现不了）
        self.ensure_open(img=cur_img)
        return entry

    def scroll(
        self, rows: float = SWIPE_ROWS, *, px: int | None = None, x: int = 360, y_from: int | None = None
    ) -> np.ndarray:
        """上滑 rows 行（负数下滑；或直接给像素 px），慢滑、终点停住，返回滑后的画面。x / y_from：换个起点滑（原起点没让列表动时）。"""
        self._scrolls = getattr(self, "_scrolls", 0) + 1
        self._offered = None
        dy = int(px if px is not None else rows * ROW_PITCH)
        # 一次最多滑 SCROLL_STEP_MAX：起止点都留在列表区里（11-17 开局第 3 步：一次滑约 16 行，终点 y 成了负数，kotonebot swipe 报
        # argument out of range）。大距离拆成几次
        while abs(dy) > SCROLL_STEP_MAX:
            step = SCROLL_STEP_MAX if dy > 0 else -SCROLL_STEP_MAX
            y1 = y_from if y_from is not None else (SWIPE_FROM if step > 0 else GRID_Y[0] + 40)
            self.swipe(x, y1, x, y1 - step)
            self.sleep(SCROLL_SETTLE)
            dy -= step
        y1 = y_from if y_from is not None else (SWIPE_FROM if dy > 0 else GRID_Y[0] + 40)
        self.swipe(x, y1, x, y1 - dy)
        self.sleep(SCROLL_SETTLE)
        return self.shoot()

    def cancel(self) -> bool:
        """点「キャンセル」关掉选择页（按 OCR 找：编成菜单的选择页在 (211,1162)，开局第 3 步的多了 所持メモリー / レンタル 页签、
        在 (220,1160) 附近；找不到才点 CANCEL_TAP）。返回选择页关了没有。"""
        img = self.shoot()
        boxes = self.ocr(img)
        pos = find_text(boxes, "キャンセル", region=(0, 1080, 720, 1280))
        if pos is None and detail_open(boxes):
            # N300：停在回忆详情页（长按误开）时，CANCEL_TAP 落在详情页的「H.I.F 専用アビリティ」卡片上、弹出 アビリティ詳細：
            # 先点「《」退回选择页再找キャンセル；退不回就不点，返回没关
            back = back_to_picker(self, img)
            if back is None:
                return False
            pos = find_text(self.ocr(back), "キャンセル", region=(0, 1080, 720, 1280))
        self.click(*(pos or CANCEL_TAP))
        self.sleep(1.0)
        return not picker_open(self.ocr(self.shoot()))


def cell_selected(img: np.ndarray, cell: dict) -> bool:
    """格子是不是选中格：看格子四角外侧的橙色 L 形选中框（不看格子里面，卡面本身常有橙色）。"""
    x, y, w, h = cell["rect"]
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    m = (hsv[..., 0] >= 8) & (hsv[..., 0] <= 24) & (hsv[..., 1] > 140) & (hsv[..., 2] > 200)
    H, W = m.shape
    near, far = SELECTED_BAND
    total = 0
    for cx, cy, sx, sy in ((x, y, 1, 1), (x + w, y, -1, 1), (x, y + h, 1, -1), (x + w, y + h, -1, -1)):
        y1, y2 = sorted((cy - sy * far, cy - sy * near))
        x1, x2 = sorted((cx - sx * far, cx - sx * near))
        ax1, ax2 = sorted((cx, cx + sx * SELECTED_ARM))
        ay1, ay2 = sorted((cy, cy + sy * SELECTED_ARM))
        total += int(m[max(0, y1) : max(0, y2), max(0, ax1) : min(W, ax2)].sum())  # 横臂（格子外上 / 下方）
        total += int(m[max(0, ay1) : min(H, ay2), max(0, x1) : max(0, x2)].sum())  # 竖臂（格子外左 / 右方）
    return total >= SELECTED_MIN


def cell_thumb(img: np.ndarray, cell: dict) -> np.ndarray:
    """格子缩略图（去掉外沿 8 像素的选中框），用于跨页对齐。"""
    x, y, w, h = cell["rect"]
    return cv2.resize(cv2.cvtColor(img[y + 8 : y + h - 8, x + 8 : x + w - 8], cv2.COLOR_BGR2GRAY), (48, 24)).astype(
        np.float32
    )


def page_rows(img: np.ndarray) -> list[list[dict]]:
    """可见完整行：每行若干格（带 thumb）。"""
    rows: dict[int, list[dict]] = {}
    for c in grid_cells(img):
        rows.setdefault(c["row"], []).append({**c, "thumb": cell_thumb(img, c)})
    return [rows[k] for k in sorted(rows)]


def same_row(a: list[dict], b: list[dict]) -> bool:
    return len(a) == len(b) and all(
        float(np.abs(x["thumb"] - y["thumb"]).mean()) <= CELL_MATCH_MAX for x, y in zip(a, b)
    )


def row_overlap(prev: list[list[dict]], cur: list[list[dict]]) -> int:
    """cur 开头有几行就是 prev 结尾那几行（最大的 m）；0 = 没重叠（滚过头了，或到了别处）。"""
    for m in range(min(len(prev), len(cur)), 0, -1):
        if all(same_row(prev[len(prev) - m + i], cur[i]) for i in range(m)):
            return m
    return 0


def page_scroll_px(rows: list[list[dict]]) -> int:
    """读完一页往上滑多少：把最后一个完整行滑到 SCROLL_TOP_TARGET（它留在新页最上面当对齐锚点），下面 2 行都完整；
    只认出 1 行时照旧滑一行。"""
    if len(rows) < 2:
        return int(ROW_PITCH)
    return max(int(ROW_PITCH), rows[-1][0]["rect"][1] - SCROLL_TOP_TARGET)


TOP_MAX_SWIPES = 240  # 滑回顶部最多滑几次（一次 3 行）：720 行 ≈ 2160 份回忆。原来 80 次只够 240 行（#454：约一千份回忆就要三百多行）


def to_top(picker: "Picker", max_swipes: int | None = None) -> np.ndarray:
    """往下滑回列表顶部（画面不再变 = 到顶），返回顶部画面。滑满上限还在动：picker.top_unsure = True（调用方别当从头读）。"""
    max_swipes = TOP_MAX_SWIPES if max_swipes is None else max_swipes
    _set_attr(picker, "top_unsure", False)
    img = picker.shoot()
    still = 0
    next_progress = time.monotonic() + 10.0
    for i in range(1, max_swipes + 1):
        nxt = picker.scroll(-3)
        still = still + 1 if grid_still(img, nxt) else 0
        img = nxt
        if still >= 2 or i % TOP_CHECK_EVERY == 0:
            # N123（11-30 Windows G3r6）：一次滑动被当成长按，打开了回忆详情页；详情页的能力列表也会滚，原来照样滑满 80 次（8 分钟没日志）
            back = back_to_picker(picker, img)
            if back is None:
                raise _left_picker(
                    picker, "滑回回忆列表顶部时进了回忆详情页、退不回选择页，停止扫描（没点过格子，编成没被改）"
                )
            if back is not img:
                img, still = back, 0
                continue
        if still >= 2:
            break
        if (now := time.monotonic()) >= next_progress:
            logger.info("回忆列表：正在返回顶部，已滑动 %d 次", i)
            next_progress = now + 10.0
    else:
        logger.warning("回忆扫描：往回滑了 %d 次列表还在动，没确认滑到顶", max_swipes)
        _set_attr(picker, "top_unsure", True)
    return img


def entry_key(e: dict) -> str:
    """同一份回忆的内容键：卡（名 + 时机）+ 属性 + 能力文字（只用于统计重复，不再用来去重）。"""
    s = e.get("stats") or {}
    card = (e.get("card") or {}).get("card_id") or e.get("card_text")
    return json.dumps([card, (e.get("card") or {}).get("upgrade"), e.get("timing"), s.get("Vo"), s.get("Da"), s.get("Vi"), s.get("hp"),
                       e.get("abilities")], ensure_ascii=False)  # fmt: skip


def grid_still(a: np.ndarray, b: np.ndarray) -> bool:
    """回忆格区两帧几乎一样（滑动没让列表动）；开启异步流水线时另排 SSR 卡面闪光。"""
    if roi_diff(a, b, (GRID_X[0], GRID_Y[0], GRID_X[1] - GRID_X[0], GRID_Y[1] - GRID_Y[0])) < 2.0:
        return True
    from hiro.produce.scan_pipeline import enabled

    if not enabled():
        return False
    prev, cur = page_rows(a), page_rows(b)
    return (
        bool(prev)
        and len(prev) == len(cur)
        and all(abs(x[0]["rect"][1] - y[0]["rect"][1]) <= 2 and same_row(x, y) for x, y in zip(prev, cur))
    )


def content_key(e: dict) -> str:
    """一格读到的内容（卡 + 强化 + 时机 + 能力）：判断详情栏是不是没刷新（和上一格一模一样）。
    不含属性：选择页顶部是「当前编成合计 ± 这份回忆的增减」（如 Vo 20 -15），不是这份回忆自己的（协调 11-16）。"""
    card = e.get("card") or {}
    return json.dumps(
        [card.get("card_id") or e.get("card_text"), card.get("upgrade"), e.get("timing"), e.get("abilities")],
        ensure_ascii=False,
    )


ALT_SWIPES = (
    (150, 940),
    (570, 940),
    (360, 880),
)  # 原起点 (360, SWIPE_FROM) 没让列表动时换这几个起点再试（起点可能落在锁格 / 浮动按钮上）


def scroll_moved(picker: "Picker", before: np.ndarray, px: int) -> tuple[bool, np.ndarray]:
    """往上滑 px：列表区（整块像素，不靠认出的行）动了返回 (True, 画面)；原起点不动就换 ALT_SWIPES 的起点再试，都不动 (False, 最后一帧)。"""
    img = picker.scroll(px=px)
    if not grid_still(before, img):
        return True, img
    for x, y1 in ALT_SWIPES:
        img = picker.scroll(px=px, x=x, y_from=y1)
        if not grid_still(before, img):
            logger.info("回忆扫描：原起点滑不动，换起点 (%d, %d) 滑动了", x, y1)
            return True, img
    return False, img


def _at_end(picker: "Picker", inv: dict, img: np.ndarray, pages: int) -> None:
    """列表滑不动：还在回忆选择页才算到底（complete）；不在了（被别的画面挡住）记 aborted。都存帧。"""
    picker.snap(img, f"page{pages:03d}-end")
    if picker_open(picker.ocr(img)):
        inv["complete"] = True
    else:
        inv["aborted"] = f"第 {pages} 页后列表滑不动，而且画面不是回忆选择页了（被别的画面挡住？），停止扫描"
        inv["picker_closed"] = True  # 和「回滑后仍对不上」区分：只有这种是选择页不在了（N218，#380 CodeRabbit）
        logger.warning("回忆扫描：%s", inv["aborted"])


END_BLANK_H = 60  # 最后一个完整行下面这么高的一条（空隙之后）全是背景 = 列表到底；下一行在的话它的上半截会出现在这里


def list_ended(img: np.ndarray) -> bool:
    """列表到底了：最后一个完整行下面、本该露出下一行上半截的那条全是背景（实机到底后最后一行下面留约 2 行高的空白）。
    12-08 核对：18 次实机扫描 876 页帧，判到底的 26 页之后都没有新行；中间页一张没误判。这条落到浮动按钮里（量不了）时
    返回 False，照旧滑动确认。分行一样的「不是背景」像素、每列只量中间（选中框的角伸不进来）。"""
    rows = grid_rows(img)
    if not rows:
        return False
    y1 = rows[-1][1] + GAP_MIN_H
    y2 = y1 + END_BLANK_H
    if y2 > ROW_BOTTOM_MAX:
        return False
    hsv = cv2.cvtColor(img[y1:y2], cv2.COLOR_BGR2HSV)
    fg = (hsv[:, :, 1] >= FG_SAT_MIN) | (hsv[:, :, 2] <= FG_VAL_MAX)
    frac = np.max([fg[:, cx - ROW_PROBE_W // 2 : cx + ROW_PROBE_W // 2].mean(1) for cx in COL_X], axis=0)
    return bool((frac < ROW_FG_MIN).all())


def ran_out(prev: list[list[dict]], cur: list[list[dict]]) -> bool:
    """滑过去以后一个完整行都没有，而上一页已经见底（最后一行不满一行，或者整页只剩一两行）：像是列表到底后的回弹。
    只是触发条件：scan 里还要再滑一次、滑不动才算到底。
    G3（11-29 Windows DMM，814 份）：第 136 页最后一行只有 2 格，再滑一次回弹成只露半行的第 137 页 → 原来按「对不上」停、
    complete=False，整表 815 格一条都没入库。"""
    if cur or not prev:
        return False
    return len(prev[-1]) < len(COL_X) or len(prev) <= 2


def align(prev: list[list[dict]], cur: list[list[dict]]) -> int | None:
    """prev 的最后一行在 cur 里是第几行（往前能对上的行也都要对上）；找不到 None。
    不只看 cur 开头：滑多了 / 滑少了 / 没滑动，都能对上位置。"""
    if not prev or not cur:
        return None
    for k in range(len(cur) - 1, -1, -1):
        n = min(k + 1, len(prev))
        if all(same_row(prev[len(prev) - 1 - i], cur[k - i]) for i in range(n)):
            return k
    return None


def iter_rows(picker: "Picker", *, max_pages: int = 600):
    """从顶部往下逐页走，产出 (全局行号, 这一行的格子)，行号按页与页的重叠精确计数（同 scan：读完重截当上一页、align 找上一页最后一行、
    对不上一行一行往回滑），不按滑过的像素估算（11-17 编成菜单：按每屏行数累计会高估，第 70 行 ±30 行都找不到）。
    调用方可以在拿到一行后点格子读详情；走不下去（到底 / 对不上）就结束。
    结束原因记在 picker.iter_end：bottom（真到底）/ drift（数行对不上）/ pages（翻满 max_pages）——调用方据此区分
    「列表比库存记的短（库存过期）」和「行号数乱了」（rc.6 发版前审查）。"""
    _set_end(picker, None)
    img = to_top(picker)
    base, start = 0, 0
    for _ in range(max_pages):
        rows = page_rows(img)
        for i in range(start, len(rows)):
            yield base + i, rows[i]
        prev_img = picker.shoot()
        prev = page_rows(prev_img) or rows
        if not prev:
            return  # 读不出行不等于到底：结束原因留空，调用方照旧报（#159 review）
        # 滑多远和扫描用同一套（把上一页最后一个完整行滑到 SCROLL_TOP_TARGET 当锚点）：G3（11-26 Windows DMM）
        # 写回忆编成时这里按「最后一行 - 第一行」滑，第 5 行就对不上停了，同一台机器上扫描 814 份却都对得上
        dy = page_scroll_px(prev)
        moved, img = scroll_moved(picker, prev_img, dy)
        if not moved:
            _set_end(picker, "bottom")
            return  # 到底
        first = img  # 第一次翻过去的画面：回滑也对不上时和最后一帧一起存，方便对比（#148 review）
        k = align(prev, page_rows(img))
        back = 0
        while k is None and back < SCAN_BACKTRACK:
            back += 1
            img = picker.scroll(-1)
            k = align(prev, page_rows(img))
        if k is None:
            logger.warning(
                "回忆列表：第 %d 行之后对不上（往回滑了 %d 行），行号没法继续数，停", base + len(prev) - 1, back
            )
            snap = getattr(picker, "snap", None)  # 留证据（同扫描）：G3 这次对不上没留帧，查不了
            if callable(snap):
                tag = f"iter-row{base + len(prev) - 1:04d}"
                snap(prev_img, f"{tag}-prev")
                snap(first, f"{tag}-first")
                snap(img, f"{tag}-after-back")
            _set_end(picker, "drift")
            # N300（12-09 Windows 第 62 张）：对不上多半是滑动被当成长按、进了回忆详情页（回滑在详情页里滑，当然对不上）。
            # 原来直接结束、留在详情页，调用方接着点「キャンセル」找不到按钮，点了缺省坐标 (211,1162)，正落在详情页的
            # 「H.I.F 専用アビリティ」卡片上，弹出 アビリティ詳細。结束前先退回选择页，退不回就按「离开选择页」停
            if hasattr(picker, "ocr") and back_to_picker(picker, img) is None:
                raise _left_picker(
                    picker, "回忆列表行号对不上时停在了回忆详情页、退不回选择页，停止（没点过格子，编成没被改）"
                )
            return
        base, start = base + len(prev) - 1 - k, k + 1
    _set_end(picker, "pages")


def _set_end(picker, why: str | None) -> None:
    _set_attr(picker, "iter_end", why)


def _set_attr(picker, name: str, value) -> None:
    with contextlib.suppress(AttributeError):  # 测试替身可能不让设属性
        setattr(picker, name, value)


def mark_suspects(entries: list[dict]) -> int:
    """标可疑记录（suspect 写原因；formation_plan 不选可疑的）：
    - card_unread：卡名读不出；
    - same_as_prev：和按格子顺序的上一格内容一模一样、但格子缩略图不同（点了格子详情栏没刷新，读到的是上一格；2026-11-15）；
    - detail_not_refreshed：点了两次详情栏像素都没变，读到的内容也和上一格一样（缩略图不同的已经算 same_as_prev）。
    返回可疑条数。"""
    n = 0
    prev = None
    for e in sorted(entries, key=lambda x: x.get("slot", 0)):
        why = e.get("suspect")
        if why is None and not (e.get("card") or {}).get("card_id"):
            why = "card_unread"
        if (
            why is None
            and prev is not None
            and content_key(e) == content_key(prev)
            and e.get("thumb") != prev.get("thumb")
        ):
            why = "same_as_prev"
        # 像素没怎么变不等于没刷新：相邻两格详情栏长得像时变化过不了阈值（11-26 两次扫描都是同样 14 格误报，读到的内容和上一格不同、
        # 是对的）。只有读到的内容也和上一格一样时才算没刷新；第一格没有上一格可比，照旧按像素判断
        if why is None and e.get("refreshed") is False and (prev is None or content_key(e) == content_key(prev)):
            why = "detail_not_refreshed"
        if why is not None:
            e["suspect"] = why
            n += 1
        prev = e
    return n


def _resume_key(e: dict) -> list:
    """续读核对用：卡 + 强化 + 时机（能力文字 OCR 偶有出入，不比）。属性另外比（_resume_offset）。"""
    card = e.get("card") or {}
    return [card.get("card_id") or e.get("card_text"), card.get("upgrade"), e.get("timing")]


_STAT_KEYS = ("Vo", "Da", "Vi", "hp")


def _resume_offset(entries: list[dict], prior: dict, row: int) -> dict | None:
    """这次读到的第 row 行和上次的是不是同一批：上次读过的格子逐格比卡、强化、时机（这次没读到的格子不算，至少比上一格），
    属性逐格差同一个常数向量（N315：属性带着选中的支援卡编成的平加成，N312；隔一段时间再读，支援编成号多半变了）。
    是就返回偏移（这次 − 上次，属性没读全的格子不参与；都没读全时是 0），不是返回 None。"""
    now = {tuple(e["cell"]): e for e in entries if e.get("cell") and e["cell"][0] == row}
    pairs = [(now[c], prior[c]) for c in now if c in prior]
    if not pairs or any(_resume_key(a) != _resume_key(b) for a, b in pairs):
        return None
    diffs = set()
    for a, b in pairs:
        sa, sb = a.get("stats") or {}, b.get("stats") or {}
        both = [
            (x, y)
            for k in _STAT_KEYS
            if isinstance(x := sa.get(k), int | float) and isinstance(y := sb.get(k), int | float)
        ]
        if len(both) == len(_STAT_KEYS):
            diffs.add(tuple(x - y for x, y in both))
    if len(diffs) > 1:
        return None
    return dict(zip(_STAT_KEYS, diffs.pop() if diffs else (0, 0, 0, 0)))


STOP_AFTER_KNOWN = 3  # 增量补扫：连续这么多格都是资料库里有的就停（设计 D6）
SCAN_BACKTRACK = 6  # 新页里找不到上一页最后一行时，最多往回滑几行再找


def scan(
    picker: Picker,
    out: Path,
    *,
    max_pages: int = 600,
    on_entry: Callable[[dict], None] | None = None,
    known=None,
    stop_after_known: int = STOP_AFTER_KNOWN,
    deadline: float | None = None,
    close: bool = True,
    label: str | None = None,
    resume: dict | None = None,
    on_page: Callable[[dict], None] | None = None,
) -> dict:
    """从顶部开始逐行读。每页读完重新截一张图当「上一页」（读的时候点了格子，选中框会留在上一页最后一格，不重截会和新页对不上），
    再把最后一个完整行滑到最上面；新页里找上一页最后一行的位置（align），之后的行是新的。
    对不上：一行一行往回滑（最多 SCAN_BACKTRACK 行）找上一页最后一行；还找不到就停止扫描（gaps 记下，complete=False），不接着往下记
    （2026-11-15：对不上后往回滑了 3 行接着记，旧行被当成新行记了一遍又一遍，行号全偏）。
    到底的判定：连续 2 次滑动后回忆格区都完全不变。每格读完核对详情栏有没有刷新，最后 mark_suspects 标可疑记录。
    每个格子一条记录（slot = 全局行号 * 3 + 列，thumb = 格子缩略图指纹）；每读一格写一次 out。结束点「キャンセル」。只读。
    增量补扫（设计 5.4 / D6）：known（memory_sig.KnownSet，资料库这一片已有的）给了时，每格记 known，连续 stop_after_known 格
    都已知就停（stopped="known"，算读完）；new = 新的格数。deadline（picker.clock 的时刻）到了就停（stopped="budget"，complete=False，
    已读的照样输出）。close=False：结束时不点キャンセル（多片扫描在选择页里切筛选）。
    label：按片扫描时的片名（「第 3 / 12 片（ロジック · 初）」），写进每页的进度行（#454）。
    resume（#454）：{"row": R, "entries": 上次没读完时读到的}：先读第 0 行核对和上次一样，再滑过 1..R-1 行不点，从第 R 行
    （上次最后读的一行，当重叠核对）接着读。第 0 行或第 R 行对不上、或列表不到 R 行：stopped="resume_mismatch"、complete=False，
    调用方改从头全读。entries 只含这次读的格子（第 0 行和第 R 行起），合并由调用方做。
    on_page(inv)：每页存盘后调一次（任务被停时正在读的这一片也能入库）。"""
    img = picker.shoot()
    if not picker_open(picker.ocr(img)):
        raise RuntimeError("不在回忆选择页（没看到 キャンセル / 決定 / 編成詳細）：请先在编成页点开一格回忆")
    if out.exists():
        out.with_suffix(out.suffix + ".bak").write_text(out.read_text(encoding="utf-8"), encoding="utf-8")
    t0 = picker.clock()  # 已用时间从滑回顶部前算起（#146 review）
    img = to_top(picker)
    inv = {"entries": [], "gaps": [], "scanned_at": None, "complete": False, "new": 0}
    if getattr(picker, "top_unsure", False):  # #454：没确认滑到顶就读，会从中间读起还记 complete
        inv["aborted"] = "滑回列表顶部时滑满上限，列表还在动、没确认到顶，停止扫描"
        logger.warning("回忆扫描：%s", inv["aborted"])
        inv["scanned_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        out.write_text(json.dumps(inv, ensure_ascii=False, indent=1), encoding="utf-8")
        return inv
    resume_row = int((resume or {}).get("row") or 0)
    prior = {tuple(e["cell"]): e for e in (resume or {}).get("entries") or [] if e.get("cell")}
    if resume_row < 1 or not prior:
        resume_row = 0
    else:
        inv["resumed_from"] = resume_row
        logger.info("回忆扫描：上次读到第 %d 行，核对第 1 行后从第 %d 行接着读", resume_row + 1, resume_row + 1)
    checked_overlap = False
    overlap_off: dict | None = None  # 续读：第 1 行核对出的属性偏移，重叠行要一样（N315 审查）
    pages = new = 0
    streak, stop = 0, False
    row_base, start = 0, 0  # 当前页第 0 行的全局行号；本页从第几行开始读（前面的行上一页读过）
    last = None  # 上一条记录：判断详情栏是不是没刷新

    def save():
        inv["scanned_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        out.write_text(json.dumps(inv, ensure_ascii=False, indent=1), encoding="utf-8")

    from hiro.produce.scan_pipeline import enabled

    pipeline = None
    if (
        enabled()
        and getattr(picker, "native_memory", None) is None
        and known is None
        and deadline is None
        and on_entry is None
        and not resume_row
    ):
        from hiro.produce.memory_scan_pipeline import MemoryReads

        pipeline = MemoryReads(picker)
        pipeline.queue.start()
    closed = False
    recalling = False
    cur_cell = None
    try:
        while pages < max_pages:
            picker.snap(img, f"page{pages:03d}")
            rows = page_rows(img)
            if not rows:
                back = back_to_picker(picker, img)
                if back is None:
                    raise _left_picker(
                        picker, "扫描回忆时进了回忆详情页、退不回选择页，停止扫描（没点过格子，编成没被改）"
                    )
                if back is not img:
                    img = back  # 进了回忆详情页（N123）：退回选择页重读这一页
                    rows = page_rows(img)
            for r in range(start, len(rows)):
                if 0 < row_base + r < resume_row:  # 续读：上次读过的行滑过去、不点（#454）
                    last = None
                    continue
                for cell in rows[r]:
                    if pipeline is not None:
                        cur_cell = [row_base + r, cell["col"]]
                        pipeline.capture(cell, {"page": pages, "slot": (row_base + r) * 3 + cell["col"],
                                                "cell": cur_cell, "thumb": cell["hash"]})  # fmt: skip
                        new += 1
                        inv["new"] = new
                        continue
                    changed, _ = picker.select_checked(cell)
                    e = picker.read_selected()
                    if last is not None and content_key(e) == content_key(last) and cell["hash"] != last.get("thumb"):
                        # 详情栏还是上一格的内容：等一下重读（不再点同一格：再点已选中的格子可能被当成「決定」）
                        picker.sleep(1.0)
                        e = picker.read_selected()
                    e.update(page=pages, slot=(row_base + r) * 3 + cell["col"], cell=[row_base + r, cell["col"]], thumb=cell["hash"],
                             refreshed=changed)  # fmt: skip
                    if last is not None and content_key(e) == content_key(last) and cell["hash"] != last.get("thumb"):
                        e["suspect"] = "same_as_prev"
                        logger.warning("回忆扫描：第 %s 格读到的和上一格一模一样（缩略图不同），记为可疑", e["cell"])
                    if known is not None:
                        e["known"] = known.take(e)
                        streak = streak + 1 if e["known"] else 0
                    inv["new"] += not e.get("known")
                    inv["entries"].append(e)
                    last = e
                    new += 1
                    if on_entry:
                        on_entry(e)
                    if known is not None and streak >= stop_after_known:
                        inv["stopped"], inv["complete"], stop = "known", True, True
                    elif deadline is not None and picker.clock() >= deadline:
                        inv["stopped"], stop = "budget", True
                    if stop:
                        break
                if resume_row and row_base + r in (0, resume_row) and not stop:
                    checked_overlap = checked_overlap or row_base + r == resume_row
                    off = _resume_offset(inv["entries"], prior, row_base + r)
                    if off is not None and overlap_off is not None and off != overlap_off:
                        off = None  # 第 1 行和重叠行差的不是同一个偏移：中间有增减
                    if off is not None:
                        overlap_off = inv["resume_offset"] = off
                    else:
                        inv["stopped"], stop = "resume_mismatch", True
                        logger.warning(
                            "回忆扫描：第 %d 行和上次读到的不一样（回忆有增减），不接着读，改从头读", row_base + r + 1
                        )
                if stop:
                    break
            if pipeline is not None:
                inv["entries"] = pipeline.records()
            save()  # 按页落盘（退出时也会再写一次），避免上千格回忆每格重写整份 JSON
            if on_page:
                on_page(inv)
            if stop:
                if inv["stopped"] != "resume_mismatch":
                    logger.info("回忆扫描：%s，读了 %d 格、新的 %d 格", "连续已知、补扫完" if inv["stopped"] == "known" else "到预算时间", new, inv["new"])  # fmt: skip
                break
            pages += 1
            if pages % PROGRESS_EVERY == 0:  # 初星助手的驾驶舱靠日志看进度
                # G3（11-26 Windows 小白验收）：回忆多的库存 27 分钟才 86 页；界面只有「第 N 页、已读 M 格」，小白以为卡死了。
                # 回忆列表不显示总数，算不出剩余时间：写上已用多久，第一次全量扫描再说一句要多久、会自己停
                mins = int((picker.clock() - t0) // 60)
                if label:  # #454：按片扫描每片都要重设筛选、从头读，进度行写清是第几片、这片读了多少
                    logger.info("回忆扫描 %s：第 %d 页，这片已读 %d 张，已用 %d 分钟", label, pages, new, mins)
                else:
                    tail = (
                        "（第一次要把回忆全读一遍，回忆多的账号要半小时以上，扫完会自己停）"
                        if known is None and mins >= 3
                        else ""
                    )
                    logger.info("回忆扫描：第 %d 页，已读 %d 格，已用 %d 分钟%s", pages, new, mins, tail)
            prev_img = picker.shoot()  # 读完重截：选中框状态和下一页一致
            if pipeline is not None:
                picker.ensure_open(img=prev_img)
            prev, prev_base = page_rows(prev_img) or rows, row_base
            if not prev:  # 一行都没认出：不能直接算到底，按整块列表区像素看滑不滑得动
                moved, img = scroll_moved(picker, prev_img, int(SWIPE_ROWS * ROW_PITCH))
                if not moved:
                    _at_end(picker, inv, img, pages)
                    break
                row_base, start = prev_base, 0
                continue
            if list_ended(prev_img):
                # 最后一行下面已经是空白：到底，不再滑（原来原起点 + 3 个备用起点各滑一次才判，每片白等约 10 s，
                # 到底后的回弹还常多翻 1–2 页；12-08 一键全收集提速）。核对还在选择页用新截的一帧：prev_img 可能是
                # ensure_open 刚认定读不出、重截才确认的坏帧（复核 12-08），旧代码这里用的也是滑动后的新帧
                _at_end(picker, inv, picker.shoot(), pages)
                break
            dy = page_scroll_px(prev)
            moved, img = scroll_moved(picker, prev_img, dy)
            if not moved:  # 原起点和换的几个起点都滑不动，还在选择页：到底
                _at_end(picker, inv, img, pages)
                break
            cur = page_rows(img)
            if not cur:
                # 翻页这一滑被当成长按、进了回忆详情页（N123，#255 审查：原来在这里对不上页就中止，退回的分支走不到）
                back = back_to_picker(picker, img)
                if back is None:
                    raise _left_picker(picker, "翻页时进了回忆详情页、退不回选择页，停止扫描（没点过格子，编成没被改）")
                if back is not img:
                    img, cur = back, page_rows(back)
            if ran_out(prev, cur):
                # 像是到底后的回弹：再滑一次，滑不动才算到底（独立证据，#210 CodeRabbit：中间页只认出一两行时
                # 别凭这个就标 complete）；滑得动就用新画面照常对齐 / 回滑
                moved, img2 = scroll_moved(picker, img, dy)
                img, cur = img2, page_rows(img2)  # 一律按二次滑动后的画面重新认行（#210 CodeRabbit）
                if not moved and not cur:
                    _at_end(picker, inv, img, pages)
                    break
            k = align(prev, cur)
            if k is None:  # 留证据：读完重截的上一页、滑过去的这一页（11-15 那次对不上的原因没留帧，查不了）
                picker.snap(prev_img, f"page{pages - 1:03d}-after-read")
                picker.snap(img, f"page{pages:03d}-nomatch")
            back = 0
            while k is None and back < SCAN_BACKTRACK:  # 滑过头（惯性）：一行一行往回滑，直到看见上一页最后一行
                back += 1
                img = picker.scroll(-1)
                k = align(prev, page_rows(img))
            if k is None:
                inv["gaps"].append({"after_row": prev_base + len(prev) - 1, "page": pages})
                inv["aborted"] = f"第 {pages} 页和上一页对不上（往回滑了 {back} 行也找不到），停止扫描，后面没扫"
                logger.warning("回忆扫描：%s", inv["aborted"])
                break
            row_base = prev_base + len(prev) - 1 - k
            start = k + 1
        else:  # 翻满 max_pages 还没到底：原来不写原因，看着像扫一半自己退出（#454）
            inv["aborted"] = f"翻了 {max_pages} 页还没到底，停止扫描，后面没扫"
            logger.warning("回忆扫描：%s", inv["aborted"])
        if pipeline is not None:
            inv["entries"] = pipeline.records(drain=True)
            if inv["complete"] and mark_suspects(inv["entries"]):
                recalling = True
                pipeline.recall(inv["entries"])
    except PickerClosed as ex:
        # 选择页在扫描中关了：多半点成了「決定」，编成号的这一格可能被换成刚选中的回忆。立即停，不再点任何东西（不点キャンセル）
        # 先告诉调用方保留现场，再截图存证据：截图 / 存盘出错时收尾也不能点回首页（#110 review）
        picker.formation_may_have_changed = True
        closed = True
        if pipeline is not None and not recalling:
            inv["entries"] = pipeline.records()
        picker.snap(picker.shoot(), f"page{pages:03d}-picker-closed")
        last_cell = cur_cell if cur_cell is not None else (inv["entries"][-1]["cell"] if inv["entries"] else None)
        inv["aborted"] = (
            f"读格子时回忆选择页关了（最后一条记录 {last_cell}）：{ex}。编成可能被改成了刚选中的那份回忆，请人工核对编成"
        )
        inv["formation_may_have_changed"] = True
        inv["complete"] = False
        logger.error("回忆扫描：%s", inv["aborted"])
    finally:
        if pipeline is not None:
            pipeline.queue.close(cancel_pending=True)
    if resume_row and not checked_overlap and inv.get("complete"):
        # 列表到底了还没到上次读到的那一行：回忆变少了，跳过的行对不上（#454）
        inv["complete"], inv["stopped"] = False, "resume_mismatch"
        logger.warning("回忆扫描：列表不到上次读到的第 %d 行（回忆变少了），改从头读", resume_row + 1)
    inv["suspects"] = mark_suspects(inv["entries"])
    save()
    if close and not closed and picker_open(picker.ocr(picker.shoot())):
        picker.cancel()  # 只在还在选择页时点キャンセル（不在了就别在别的画面上乱点）
    logger.info("回忆扫描：%d 页，读了 %d 格，可疑 %d 格，漏行 %d 处，complete=%s → %s", pages, new, inv["suspects"], len(inv["gaps"]),
                inv["complete"], out)  # fmt: skip
    return inv


def explore(picker: Picker, out_dir: Path) -> list[dict]:
    """拍下筛选 / 排序对话框与翻到底的画面（含 OCR），给补点击路径用。只用「キャンセル / 閉じる / 戻る」关闭对话框。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    log = []

    def shot(tag: str):
        img = picker.shoot()
        boxes = picker.ocr(img)
        imgio.imwrite(str(out_dir / f"{len(log):02d}-{tag}.png"), img)
        log.append({"tag": tag, "texts": [[t, list(b)] for t, _, b in boxes]})
        (out_dir / "explore.json").write_text(json.dumps(log, ensure_ascii=False, indent=1), encoding="utf-8")
        return img, boxes

    img, boxes = shot("picker")
    if not picker_open(boxes):
        raise RuntimeError("不在回忆选择页")
    for tag, tap in (("filter", FILTER_TAP), ("sort-key", SORT_KEY_TAP)):
        picker.click(*tap)
        picker.sleep(1.2)
        img, boxes = shot(tag)
        if picker_open(boxes):
            continue  # 没弹对话框（可能是排序方向切换）
        close = next((p for t in CLOSE_TEXTS if (p := find_text(boxes, t))), None)
        if close is None:
            raise RuntimeError(f"{tag} 对话框里没找到 キャンセル / 閉じる / 戻る，停下（已拍 {out_dir}）")
        picker.click(*close)
        picker.sleep(1.0)
        _, boxes = shot(f"{tag}-closed")
        if not picker_open(boxes):
            raise RuntimeError(
                f"关掉 {tag} 对话框后不在回忆选择页了（可能点到了选择页自己的キャンセル），停下（已拍 {out_dir}）"
            )
    picker.to_page(2)
    shot("detail-p2")
    picker.to_page(1)
    img, still = picker.shoot(), 0
    for i in range(200):  # noqa: B007
        nxt = picker.scroll()
        still = still + 1 if grid_still(img, nxt) else 0
        img = nxt
        if still >= 2:
            break
    shot(f"bottom-after-{i + 1}-scrolls")
    picker.cancel()
    shot("after-cancel")
    return log
