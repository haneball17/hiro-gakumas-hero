"""支援卡详情页和「Lv強化」面板（N278 PR 5，开局前把方案里的支援卡升到当前突破上限）。

12-10 Windows DMM 实机帧（720x1280 逻辑坐标，tests/fixtures/support_upgrade/）：
- 详情页：「選択」列表里长按一张卡打开。右上角卡名（白字压在卡图上），头部左下「SSR Lv 1/40」（现在等级 / 当前突破上限），
  底部「Lv強化」「上限解放」两个橙色按钮，再下面「⌂ ? ≪」。
- Lv強化 面板：详情页上点「Lv強化」从底部升起（不是弹窗，头部整体上移）。「Lv a → Lv b」一行（右边「>」+1 级、「>>」直接到当前上限，
  到上限时 b 上方标 MAX、「>」「>>」消失，左边出现「<<」「<」）；Pt 一行「持有 → 剩余」，右上红字「-消耗」；按钮「キャンセル」「Lv強化」。
- 已到上限的卡：照样弹面板，只有「MAX Lv N」和「最大までLv強化されています」，没有 Pt 行，面板「Lv強化」变暗。

整帧 OCR 常读歪大号数字（「Lv 1/40」读成「Lv1740」，「Lv1 → Lv3」的箭头丢了、红字的「-」丢了），数字一律另裁区域按几种倍数各读一次，
至少两次读数一致才算（整帧读数也算一票）；Pt 的消耗按「持有 − 剩余」算，再和红字核对。页面判断只看整帧文字（tests 里全量帧扫过误判）。
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Iterable
from difflib import SequenceMatcher

import cv2
from cv2.typing import MatLike

# 详情页（720x1280）
DETAIL_LV_BOX = (105, 330, 320, 405)  # 「Lv 1/40」（x1, y1, x2, y2）
DETAIL_TITLE_BOX = (380, 5, 715, 50)  # 右上角卡名（白字压在卡图上，实机读数框约 x 485–695、y 13–39）
# 卡名相似度门槛：主数据 218 张支援卡两两最像 0.67（あったかいね / やさしさ、あったかい），实机读错一字 0.88
TITLE_MATCH = 0.75
DETAIL_UPGRADE = (215, 1083)  # 「Lv強化」按钮
DETAIL_BACK = (300, 1212)  # 底部「≪」（同 formation_writer.SUPPORT_DETAIL_BACK）
# Lv強化 面板
PANEL_LV_BOX = (215, 912, 505, 1000)  # 「MAX」+「Lv a → Lv b」
PANEL_HELD_BOX = (185, 1035, 370, 1085)  # 持有 Pt
PANEL_LEFT_BOX = (440, 1035, 625, 1085)  # 升级后剩余 Pt
PANEL_COST_BOX = (500, 1003, 665, 1048)  # 红字「-消耗」
PANEL_MINUS = (155, 966)  # 「<」
PANEL_PLUS = (566, 966)  # 「>」+1 级
PANEL_MAX = (650, 966)  # 「>>」到当前上限
PANEL_CANCEL = (218, 1160)
PANEL_CONFIRM = (500, 1160)  # 面板「Lv強化」：点下去就扣 Pt、原地升级，没有二次确认

CONTEXT_WORDS = ("サポートアビリティ", "サポートイベント", "スキルカードサポート")  # 详情页正文（面板升起后头部还露着）
VOTES = 2  # 一个读数至少这么多票才算
_LV_CAP = re.compile(r"(\d{1,2})\s*[/／]\s*(\d{2})(?!\d)")
_MAX = re.compile(r"[MN]A[XK]")
_PT = re.compile(r"\d{1,3}(?:[,.]\d{3})+|\d+")

Boxes = list[tuple[str, tuple[int, int, int, int]]]


def _norm_img(img: MatLike) -> MatLike:
    return cv2.resize(img, (720, 1280), interpolation=cv2.INTER_CUBIC) if img.shape[:2] != (1280, 720) else img


def screen_boxes(img: MatLike) -> Boxes:
    """整帧文字 [(文字, (x1, y1, x2, y2))]（hiro.vision.ocr.screen_texts）。"""
    from hiro.vision.ocr import screen_texts

    return [(t.text, tuple(int(v) for v in t.rect)) for t in screen_texts(_norm_img(img))]  # type: ignore[misc]


def _texts(texts: Iterable) -> Boxes:
    """(文字, 框) 或 (文字, 置信度, 框)（formation_writer.Device.ocr）→ [(去空格的文字, 框)]。"""
    out = []
    for t in texts:
        text, box = (t[0], t[-1])
        out.append((str(text).replace(" ", "").replace("サボート", "サポート"), tuple(int(v) for v in box)))
    return out  # type: ignore[return-value]


def _center(b) -> tuple[int, int]:
    return (b[0] + b[2]) // 2, (b[1] + b[3]) // 2


def _hits(texts: Boxes, word: str, y: tuple[int, int], x: tuple[int, int] = (0, 720)) -> list:
    return [b for t, b in texts if word in t and y[0] <= _center(b)[1] <= y[1] and x[0] <= _center(b)[0] <= x[1]]


def _context(texts: Boxes) -> bool:
    return any(w in t for t, _ in texts for w in CONTEXT_WORDS)


def _panel_buttons(texts: Boxes) -> bool:
    return bool(_hits(texts, "ャンセル", (1120, 1200), (0, 360)) and _hits(texts, "強化", (1120, 1200), (400, 720)))


def is_detail(texts: Iterable) -> bool:
    """支援卡详情页（面板没升起）：底部「Lv強化」「上限解放」两个按钮 + 详情正文。"""
    t = _texts(texts)
    return bool(
        _hits(t, "上限解放", (1040, 1130), (380, 720))
        and _hits(t, "強化", (1040, 1130), (0, 360))
        and _context(t)
        and not _panel_buttons(t)
    )


def is_capped_panel(texts: Iterable) -> bool:
    """已到当前上限的卡点「Lv強化」弹出的面板：「最大までLv強化されています」。"""
    t = _texts(texts)
    return bool(
        _panel_buttons(t)
        and _context(t)
        and (_hits(t, "最大まで", (1020, 1100)) or _hits(t, "されています", (1020, 1100)))
    )


def is_panel(texts: Iterable) -> bool:
    """Lv強化 面板（包括已到上限的那种）：底部「キャンセル」「Lv強化」+ 详情正文 + Pt 一行的数字或「最大まで」。"""
    t = _texts(texts)
    if not (_panel_buttons(t) and _context(t)):
        return False
    pt_row = any(_pt(s) is not None and 1030 <= _center(b)[1] <= 1095 and len(s) >= 3 for s, b in t)
    return pt_row or is_capped_panel(t)


def jewel_prompt(texts: Iterable) -> tuple[int, int] | tuple[()] | None:
    """画面上有「ジュエル」字样（升级本来只花 Pt，出现了就是走错了）：返回「キャンセル」的位置；认不出キャンセル返回 ()；没有 None。"""
    t = _texts(texts)
    if not any("ジュエル" in s for s, _ in t):
        return None
    cancel = next((b for s, b in t if "キャンセル" in s), None)
    return _center(cancel) if cancel is not None else ()


def _pt(s: str) -> int | None:
    """「1,403,028」「-75,900」→ 整数；带别的字的读数不算（None）。逗号读成句点也认。"""
    s = s.strip().lstrip("-−ー+").strip()
    if not s or not _PT.fullmatch(s):
        return None
    return int(re.sub(r"[,.]", "", s))


def _crop_texts(img: MatLike, box, scale: float) -> str:
    from hiro.vision.ocr import ocr_boxes

    x1, y1, x2, y2 = box
    return "".join(t for t, _c, _b in ocr_boxes(img[y1:y2, x1:x2], scale=scale)).replace(" ", "")


def _crop_native(raw: MatLike, box, scale: float) -> str:
    """同 _crop_texts，但从原分辨率的帧上裁（框按 720 宽换算）。MuMu 900×1600 缩到 720 宽再放大读，小号斜体「60」常读成「80」、
    剩余 Pt 开头的「3」会丢（N278 12-13 MuMu 帧）；原分辨率裁图多给几票。"""
    k = raw.shape[1] / 720
    return _crop_texts(raw, tuple(int(v * k) for v in box), scale)


def _native_reads(raw: MatLike, box, parse, scales=(1, 1.5, 3)) -> list:
    """帧比 720 宽时，原分辨率裁图的读数（惰性，给 _vote）；本来就是 720 宽的不加。"""
    if raw.shape[1] <= 720:
        return []
    return [lambda sc=sc: parse(_crop_native(raw, box, sc)) for sc in scales]


def _vote(first, reads) -> object | None:
    """first（整帧读数，可为 None）+ 逐个裁图读数：某个值先拿到 VOTES 票就是它；都不够返回 None。"""
    votes: Counter = Counter()
    if first is not None:
        votes[first] += 1
    for read in reads:
        r = read()
        if r is not None:
            votes[r] += 1
            if votes[r] >= VOTES:
                return r
    return next((v for v, n in votes.items() if n >= VOTES), None)


def _lv_cap(s: str) -> tuple[int, int] | None:
    m = _LV_CAP.search(s)
    if not m:
        return None
    a, c = int(m.group(1)), int(m.group(2))
    return (a, c) if 1 <= a <= c <= 60 else None


def read_detail(img: MatLike, texts: Iterable | None = None) -> dict | None:
    """详情页 → {level, cap}（读不出的给 None）；不是详情页 None。"""
    raw, img = img, _norm_img(img)
    t = _texts(screen_boxes(img) if texts is None else texts)
    if not is_detail(t):
        return None
    _x1, y1, x2, y2 = DETAIL_LV_BOX
    full = next((v for s, b in t if y1 <= _center(b)[1] <= y2 and _center(b)[0] <= x2 and (v := _lv_cap(s))), None)
    reads = [lambda sc=sc: _lv_cap(_crop_texts(img, DETAIL_LV_BOX, sc)) for sc in (3, 2, 1)]
    got = _vote(full, reads + _native_reads(raw, DETAIL_LV_BOX, _lv_cap))
    level, cap = got if isinstance(got, tuple) else (None, None)
    return {"level": level, "cap": cap}


def _name_key(s: str) -> str:
    """比卡名用：NFKC、只留文字和数字（去掉「！」「…」「。」这类标点，整帧常丢 / 读歪）。"""
    return "".join(c for c in unicodedata.normalize("NFKC", str(s)) if unicodedata.category(c)[0] in "LN")


def title_match(name: str, read: str) -> bool:
    """读到的卡名 read 是不是 name（允许 OCR 读错个别字）。"""
    a, b = _name_key(name), _name_key(read)
    return bool(a and b) and SequenceMatcher(None, a, b).ratio() >= TITLE_MATCH


def detail_title(img: MatLike, texts: Iterable | None, name: str) -> tuple[bool, str | None]:
    """详情页右上角的卡名是不是 name（N278 PR 5：长按可能按到旁边那张同稀有度、同等级、同上限的卡，等级和消耗都比不出来）。
    整帧读数先比，不像再裁图按 1、2、3 倍各读一次，有一次像就算。返回 (是不是, 读到的卡名：给人看，读不出 None)。"""
    img = _norm_img(img)
    t = _texts(screen_boxes(img) if texts is None else texts)
    x1, y1, x2, y2 = DETAIL_TITLE_BOX
    inside = sorted((b[0], s) for s, b in t if y1 <= _center(b)[1] <= y2 and x1 <= _center(b)[0] <= x2)
    reads = ["".join(s for _x, s in inside)]
    if not title_match(name, reads[0]):
        for sc in (1, 2, 3):
            reads.append(_crop_texts(img, DETAIL_TITLE_BOX, sc))
            if title_match(name, reads[-1]):
                break
    seen = next((r for r in reversed(reads) if _name_key(r)), None)
    return title_match(name, reads[-1]), seen


def _panel_lv(s: str) -> tuple[int, int, bool] | None:
    """「Lv1>lv2」「MAXLv1Lv40」「MAXLv40」→ (a, b, MAX)；只有一个数（已到上限的面板）a = b。"""
    mx = bool(_MAX.search(s))
    nums = [int(n) for n in re.findall(r"\d+", _MAX.sub("", s))]
    if len(nums) == 2 and 1 <= nums[0] < nums[1] <= 60:
        return nums[0], nums[1], mx
    if len(nums) == 1 and 1 <= nums[0] <= 60 and mx:
        return nums[0], nums[0], mx
    return None


def _red_cost(img: MatLike) -> int | None:
    """红字消耗（「-80」，整帧常丢「-」）：裁图按 1、2 倍各读一次，取第一个干净的数。"""
    for sc in (1, 2):
        v = _pt(_crop_texts(img, PANEL_COST_BOX, sc))
        if v is not None:
            return v
    return None


def read_panel(img: MatLike, texts: Iterable | None = None) -> dict | None:
    """Lv強化 面板 → {capped, from, to, max, held, left, cost}；不是面板 None。
    capped：已到上限（只有「MAX Lv N」）。cost = 持有 − 剩余，红字读得出又对不上时给 None（不拿可能读错的数去比）。读不出的字段 None。
    投票选出的剩余和红字对不上时，别的读数里有正好「持有 − 红字」的就用它（两个字段各自读出来对上了；MuMu 上剩余开头的「3」
    放大读会丢，12-13）。"""
    raw, img = img, _norm_img(img)
    t = _texts(screen_boxes(img) if texts is None else texts)
    if not is_panel(t):
        return None
    capped = is_capped_panel(t)
    x1, y1, x2, y2 = PANEL_LV_BOX
    row = "".join(s for s, b in t if y1 <= _center(b)[1] <= y2 and x1 <= _center(b)[0] <= x2)
    lv = _vote(_panel_lv(row), [lambda sc=sc: _panel_lv(_crop_texts(img, PANEL_LV_BOX, sc)) for sc in (2, 1, 3)])
    a, b, mx = lv if isinstance(lv, tuple) else (None, None, bool(_MAX.search(row)))
    out = {"capped": capped, "from": a, "to": b, "max": mx or capped, "held": None, "left": None, "cost": None}
    if capped:
        out["from"] = out["to"] = b
        return out

    def full(box) -> int | None:
        bx1, by1, bx2, by2 = box
        return next((v for s, bb in t if by1 <= _center(bb)[1] <= by2 and bx1 <= _center(bb)[0] <= bx2
                     and len(s) >= 3 and (v := _pt(s)) is not None), None)  # fmt: skip

    def pt_reads(box) -> list:
        return [lambda sc=sc: _pt(_crop_texts(img, box, sc)) for sc in (2, 3, 1)] + _native_reads(raw, box, _pt)

    held = _vote(full(PANEL_HELD_BOX), pt_reads(PANEL_HELD_BOX))
    left = _vote(full(PANEL_LEFT_BOX), pt_reads(PANEL_LEFT_BOX))
    if isinstance(held, int) and isinstance(left, int) and held > left:
        red = _red_cost(img)
        if red is not None and red != held - left and red < held:
            seen = [full(PANEL_LEFT_BOX), *(r() for r in pt_reads(PANEL_LEFT_BOX))]
            if held - red in seen:
                left = held - red
        out["cost"] = held - left if red is None or red == held - left else None
    out["held"], out["left"] = held, left
    return out
