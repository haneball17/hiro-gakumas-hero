# 部分逻辑基于 KAA（kotones-auto-assistant，GPL-3.0）的 tasks/daily/assignment
"""工作（お仕事），移植 KAA tasks/daily/assignment：首页工作入口有红点就进去领奖励，再给ミニライブ、ライブ配信各派一位偶像。

- 先找好調图标的偶像，点上去看名字框变没变（没变 = 这位已经派出去了，换下一位）；看了 3 次都没有好調图标、
  或 4 次都选不上，就用默认选中的那位（同 KAA）。
- 时长按 KAA 配置的缺省 12 小时（run_daily 一直用缺省，没改过）。
- 「時短」按钮（可能花ジュエル）绝不点；含ジュエル的确认框由日常中断 Popup 只点キャンセル。
"""

from __future__ import annotations

import logging
import time

from hiro.daily import common
from hiro.loop.skip_settings import is_ok_text
from hiro.runtime import nav
from hiro.vision.ocr import Box
from hiro.vision.textnorm import contains
from hiro.vision.ui_templates import box, tpl

import numpy as np

logger = logging.getLogger(__name__)

ENTRY = "Daily.ButtonAssignmentPartial"
HOME_BOX = "Daily.BoxHomeAssignment"
COMPLETION = "Common.ButtonCompletion"
TITLE = "Daily.IconTitleAssign"
SHORTEN = "Daily.ButtonAssignmentShortenTime"
ICONS = {"mini": "Daily.IconAssignMiniLive", "online": "Daily.IconAssignOnlineLive"}
NAMES = {"mini": "迷你演唱会", "online": "直播"}  # 给人看的（界面中文）
SELECT = "Common.ButtonSelect"
KOUCHOU = "Daily.IconAssignKouchou"
NAME_BOX = "Daily.Assignment.BoxCharName"
CONFIRM = "Common.ButtonConfirmNoIcon"
START = "Common.ButtonStart"
HOURS = {4: "Daily.Assignment.Button4Hours", 8: "Daily.Assignment.Button8Hours", 12: "Daily.Assignment.Button12Hours"}
COMPLETED, DOT = "#ff6085", "#ff134a"  # 入口上「完了」的粉色和通知红点（同 KAA）
SKIP_POINT = (12, 12)  # 空白处：点一下跳过动画（同 KAA skip()）
DURATION = 12
ATTEMPTS = 4  # 选人最多试 4 轮翻页（同 KAA max_attempts=4）
TIMEOUT = 30.0
# 只认这个确认框自己的问句（「好調状態のアイドル」单独出现不算：别的画面 / 卡面文字里也有）
KOUCHOU_CONFIRM_WORDS = ("他に選択可能な好調", "好調状態のアイドルがいます")
# 点了「決定」后框还在：等这么多秒再补点（DMM 有时 3–4 秒才响应，同 runtime.interrupts），免得框刚关、连点到下面的按钮。
# 按秒不按拍：每拍要截图 + 整屏 OCR，DMM 上一拍 1 秒多，按拍数等会拖过 drive 的 30 秒超时
RETAP_SECONDS = 6.0
_now = time.monotonic  # 测试换成假时钟
CLEAR_FRAMES = 2  # 见过这个框之后，要连续这么多拍都读不到问句才算框关了（一帧 OCR 读漏不当关）
# 真实的框（11-30 停机时存的 reports/live/daily/20261130-174711 里 assignment-after 那张）是底部弹出的：标题条「確認」y≈936，
# 问句 y≈1017、下一行「このまま次へ進んでよろしいですか?」y≈1053，「キャンセル」/「✓決定」按钮 y≈1158
BUTTON_TOP = 950  # 「決定」只在这以下、问句以下认（真实布局里问句本身就在这以下，取问句的 y）
MESSAGE_SPAN = 120  # 问句最多拆两三行：只认第一行往下这么多像素内的行（框后面透出来的字不算）
DIALOG_ANCHORS = ("確認", "よろしいですか")  # 问句逐行认不出时，要有框自己的标题 / 第二句才算这个框


def at_assignment(f) -> bool:
    """在工作页（标题出来后还有一段动画，不能只看标题，同 KAA）。"""
    return any(nav.find(f, n) is not None for n in (SHORTEN, *ICONS.values()))


def _crop(f, b) -> np.ndarray:
    return f.img[b.y1 : b.y2, b.x1 : b.x2].copy()


def _grid_box() -> Box:
    r = tpl(KOUCHOU).region
    if r is None:
        return Box(9, 692, 713, 1023)
    x, y, w, h = r
    return Box(x, y, x + w, y + h)


def _grid_crop(f) -> np.ndarray | None:
    img = getattr(f, "img", None)
    if img is None or getattr(img, "ndim", 0) < 2:
        return None
    b = _grid_box()
    h, w = img.shape[:2]
    x1, y1, x2, y2 = max(0, b.x1), max(0, b.y1), min(w, b.x2), min(h, b.y2)
    if x2 <= x1 or y2 <= y1:
        return None
    crop = img[y1:y2, x1:x2]
    if crop.size == 0 or int(crop.max()) == int(crop.min()):
        return None
    return crop.copy()


def _pick_idol(rt) -> bool:
    """选好調的偶像；返回选上没有（没选上就用默认选中的那位）。"""
    name_box = box(NAME_BOX)
    prev_grid: np.ndarray | None = None
    for attempt in range(ATTEMPTS):
        f = common.frame(rt)
        cur_grid = _grid_crop(f)
        if prev_grid is not None and cur_grid is not None and common.same(prev_grid, cur_grid):
            logger.info("好調偶像列表已滑到底（画面无变化），用默认的那位")
            return False
        icons = sorted(common.find_all(f, KOUCHOU), key=lambda m: (m.rect.x1, m.rect.y1))
        if attempt == 0 and not icons:
            rt.sleep(0.5)
            f = common.frame(rt)
            cur_grid = _grid_crop(f)
            icons = sorted(common.find_all(f, KOUCHOU), key=lambda m: (m.rect.x1, m.rect.y1))
        logger.info("选偶像第 %d 屏：找到 %d 个好調图标", attempt + 1, len(icons))
        for m in icons:
            before = _crop(common.frame(rt), name_box)
            nav.tap_match(rt, m)
            rt.sleep(1)
            if common.same(before, _crop(common.frame(rt), name_box)):
                logger.info("好調图标 (%d, %d) 点完名字未变，可能已派出，试下一个", *m.rect.center)
                continue
            logger.info("已选上好調偶像 (%d, %d)（第 %d 屏）", *m.rect.center, attempt + 1)
            return True
        if attempt < ATTEMPTS - 1:
            prev_grid = cur_grid
            logger.info("第 %d 屏未选上好調偶像，向左翻页", attempt + 1)
            rt.device.swipe(432, 896, 144, 896, duration=0.3)  # 可能在第二页（同 KAA swipe_scaled(0.6, 0.7, 0.2, 0.7)）
            rt.sleep(0.5)
    logger.info("好調的偶像都选不上或没有，用默认的那位")
    return False


def _has_jewel(texts) -> bool:
    joined = "".join(t.text.replace(" ", "").replace("　", "") for t in texts)
    return any(contains(t.text, "ジュエル") for t in texts) or contains(joined, "ジュエル")


def _norm_joined(texts) -> str:
    return "".join(t.text.replace(" ", "").replace("　", "") for t in texts)


def _kouchou_message_y(texts) -> int | None:
    """「他に選択可能な好調状態のアイドルがいます」确认框的问句在哪一行（最下面那行的 y）；不是这个框返回 None。
    问句可能被 OCR 拆成两行，所以先整体拼起来认，再找含问句片段的行。"""
    if not texts or not any(contains(_norm_joined(texts), kw) for kw in KOUCHOU_CONFIRM_WORDS):
        return None
    lines = [(t.rect.center.y, _norm_joined([t])) for t in texts]
    heads = [y for y, s in lines if "他に選択" in s or "選択可能" in s] or [y for y, s in lines if "がいます" in s]
    if not heads:
        # 整体认出来了、逐行读歪（错字 / 拆成三段）找不到问句行：有框自己的标题 / 第二句才仍当这个框（按钮只在按钮行里认）；
        # 光是近似匹配上（比如页面上的「…アイドルがいません」）不算
        return BUTTON_TOP if any(a in s for _, s in lines for a in DIALOG_ANCHORS) else None
    top = min(heads)
    frags = ("他に選択", "選択可能", "好調状態", "がいます")
    return max(y for y, s in lines if top <= y <= top + MESSAGE_SPAN and any(w in s for w in frags))


def _is_kouchou_confirm(texts) -> bool:
    return _kouchou_message_y(texts) is not None


def _is_dialog_button(texts, m) -> bool:
    """模板认到的「決定」是不是确认框自己的按钮：同一行 OCR 读到「決定」（不是「決定する」），或同一行有「キャンセル」。
    CONFIRM 模板也认「決定する」（finish 里就拿它点「決定する」），光凭模板会把页面底部的「決定する」当成框的按钮。"""
    cy = m.rect.center.y
    row = [t for t in texts if abs(t.rect.center.y - cy) < 40]
    return any(is_ok_text(t.text) and abs(t.rect.center.x - m.rect.center.x) < 80 for t in row) or any(
        "キャンセル" in _norm_joined([t]) for t in row
    )


def _still_at(rt, x: int, y: int) -> bool:
    """补点前重截一帧（只认模板，不再整屏 OCR）：「決定」按钮还在原处才点，把「看到框 → 点下去」的空档缩到一次截图。"""
    m = nav.find(common.frame(rt), CONFIRM)
    return m is not None and abs(m.rect.center.x - x) < 30 and abs(m.rect.center.y - y) < 30


def _ocr_still_at(rt, x: int, y: int) -> bool:
    """OCR 路径的补点核对：新截一帧，OCR 重新读到问句、没有ジュエル、原位置附近仍有「決定」才算框还在。"""
    texts = common.frame(rt).texts
    if _kouchou_message_y(texts) is None or _has_jewel(texts):
        return False
    return any(is_ok_text(t.text) and abs(t.rect.center.x - x) < 30 and abs(t.rect.center.y - y) < 30 for t in texts)


def _maybe_confirm_kouchou_dialog(rt, f, warn=logger.warning, *, retap: bool = False) -> bool:
    """点「選択」后若弹出「他に選択可能な好調状態のアイドルがいます」确认框，且不含ジュエル，点问句下方、按钮行里的「決定」放行。
    warn：记日志用（_KouchouGate 传去重的，同一句只记一次）；retap：这是补点（框点过还没关），点之前重截一帧核对按钮还在。"""
    texts = f.texts
    msg_y = _kouchou_message_y(texts)
    if msg_y is None:
        return False
    if _has_jewel(texts):
        warn("好調提示确认框含「ジュエル」，严守红线不点击「決定」")
        return False
    floor = max(BUTTON_TOP, msg_y)  # 只认按钮行里、问句下方的「決定」
    if (m := nav.find(f, CONFIRM)) is not None and m.rect.center.y > floor and _is_dialog_button(texts, m):
        if retap and not _still_at(rt, *m.rect.center):
            return False
        logger.warning("出现「他に選択可能な好調状態のアイドルがいます」确认框，点「決定」继续")
        nav.tap_match(rt, m)
        rt.sleep(0.5)
        return True
    ok = next((t for t in texts if is_ok_text(t.text) and t.rect.center.y > floor), None)
    if ok is not None:
        if retap and not _ocr_still_at(rt, *ok.rect.center):
            return False
        logger.warning(
            "出现「他に選択可能な好調状態のアイドルがいます」确认框，按 OCR 点「決定」%s 继续",
            tuple(ok.rect.center),
        )
        rt.device.tap(*ok.rect.center)
        rt.sleep(0.5)
        return True
    warn("出现「他に選択可能な好調状態のアイドルがいます」确认框，但问句下方的按钮行没找到「決定」按钮")
    return False


class _KouchouGate:
    """好調确认框挡着时别的点击先停：框开着就处理框（点了「決定」后等 RETAP_SECONDS 秒才补点），
    见过框之后要连续 CLEAR_FRAMES 拍读不到问句才放行（一帧 OCR 读漏不能当框关了，去点框后面的按钮）。"""

    def __init__(self, rt):
        self.rt, self.clear = rt, 0
        self.now = getattr(rt, "clock", None) or _now  # 运行时的时钟（暂停时不走，同 drive 的计时口径）
        self.tapped_at: float | None = None  # 上次点框「決定」的时刻
        self.warned: set[str] = set()  # 挡着点不了（含ジュエル / 找不到按钮）时每拍都会走到：同一句只记一次

    def _warn(self, msg: str) -> None:
        if msg not in self.warned:
            self.warned.add(msg)
            logger.warning(msg)

    def blocking(self, f) -> bool:
        now = self.now()
        if _is_kouchou_confirm(f.texts):
            self.clear = CLEAR_FRAMES
            # 按上次点的时刻等（淡出时漏读一帧问句不会把等待清零、马上补点）
            last = self.tapped_at
            due = last is None or now - last >= RETAP_SECONDS
            if due and _maybe_confirm_kouchou_dialog(self.rt, f, self._warn, retap=last is not None):
                self.tapped_at = now
            return True
        if self.clear > 0:
            self.clear -= 1
            return True
        self.tapped_at = None  # 连续 CLEAR_FRAMES 拍没见到框：框关了，放行
        return False


def _tap_when(rt, name: str, what: str, timeout: float = TIMEOUT) -> None:
    def step(f):
        if (m := nav.find(f, name)) is not None:
            nav.tap_match(rt, m)
            return True
        return None

    rt.drive(step, timeout, what, every=0.5)


def _tap_hours(rt, duration: int) -> None:
    """选时长：模板认不出时按字点「12時間」（11-27 DMM：缺省选中的 12 小时带橙色角框，模板 30 秒没认出，工作派遣整项失败）。"""
    word = f"{duration}時間"
    gate = _KouchouGate(rt)

    def step(f):
        if gate.blocking(f):  # 框还开着 / 刚关：先处理框，不点时长（按钮 / 字可能是框后面透出来的）
            return None
        if (m := nav.find(f, HOURS[duration])) is not None:
            nav.tap_match(rt, m)
            return True
        t = next((t for t in f.texts if t.text.replace(" ", "") == word and t.rect.center.y > 700), None)
        if t is not None:
            rt.device.tap(*t.rect.center)
            return True
        return None

    rt.drive(step, TIMEOUT, f"选 {duration} 小时", every=0.5)


def assign(rt, kind: str, duration: int = DURATION) -> bool:
    """在工作页给 kind（mini / online）派一位偶像；那一栏已经派出去了返回 False。"""
    f = rt.drive(lambda f: f if nav.find(f, TITLE) is not None else None, 10, "等工作页标题", every=0.5)
    icon = nav.find(f, ICONS[kind])
    if icon is None:
        logger.info("%s 已经派出去了", NAMES[kind])
        return False
    nav.tap_match(rt, icon)
    rt.drive(lambda f: True if nav.find(f, SELECT) is not None else None, 20, "等选偶像页", every=0.5)
    _pick_idol(rt)
    rt.sleep(0.5)
    _tap_when(rt, SELECT, "点「選択」")
    _tap_hours(rt, duration)
    rt.sleep(0.5)

    gate = _KouchouGate(rt)  # 好調确认框也可能在点「決定する」之后才弹（没有真实截图，两处都防）

    def finish(f):
        if at_assignment(f):
            return True
        if gate.blocking(f):
            return None
        texts = f.texts
        if _has_jewel(texts) and any("キャンセル" in _norm_joined([t]) for t in texts):
            # 红线：含ジュエル的确认框（有キャンセル）不点「決定」类按钮，交给中断层 Popup 取消；
            # 没有キャンセル的画面（不是确认框）照以前的行为点
            gate._warn("派出时出现含「ジュエル」的确认框，不点「決定する」/「開始する」")
            return None
        for name in (CONFIRM, START):  # 決定する → 開始する
            if (m := nav.find(f, name)) is not None:
                nav.tap_match(rt, m)
                rt.sleep(0.5)
                return None
        return None

    rt.drive(finish, TIMEOUT, f"派出{NAMES[kind]}", every=0.5)
    return True


def run(rt, *, home: bool = True, duration: int = DURATION) -> str:
    if home:
        nav.goto_home(rt)
    f = common.frame(rt)
    area = box(HOME_BOX)
    completed = common.has_color(f.img, COMPLETED, area)
    if not completed and not common.has_color(f.img, DOT, area):
        return "工作不用处理"
    claimed = {"n": 0}

    def enter(f):
        if at_assignment(f):
            return True
        if completed and (m := nav.find(f, COMPLETION)) is not None:
            nav.tap_match(rt, m)
            claimed["n"] += 1
            rt.sleep(1)
            return None
        if (m := nav.find(f, ENTRY)) is not None:
            nav.tap_match(rt, m)
            rt.sleep(2)
        return None

    rt.drive(enter, 60, "进工作页", every=0.5)
    out = ["领了工作奖励"] if claimed["n"] else []
    for kind in ("mini", "online"):
        found = rt.wait_until(
            lambda f, k=kind: nav.find(f, ICONS[k]) is not None or nav.find(f, SHORTEN) is not None, 10
        )[1]
        if nav.find(found, ICONS[kind]) is None:
            out.append(f"{NAMES[kind]}在派")
            continue
        if assign(rt, kind, duration):
            out.append(f"派出{NAMES[kind]}")
        rt.wait_until(at_assignment, TIMEOUT)
    if home:
        nav.goto_home(rt)
    return "；".join(out)
