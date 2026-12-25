"""回忆选择页的「ソート・フィルタ」弹窗（资料库扫描设计 5.4 / D10）：设成某一片的筛选 + 按「入手」排序，扫完恢复。

11-26 实机（Mac）：
- 选择页底部右侧的胶囊按钮显示当前排序名（「プロデュースク…」「入手」），点它打开弹窗；偶尔点了没反应，要看到「ソート・フィルタ」再往下走。
- 「ソート」页：表示順 4 个单选 プロデュースクリアランク / 入手 / アイドル / タグ。
- 「フィルタ」页要往下滑：「プラン」组（共通 / センス / ロジック / アノマリー）在「スキルカードタイプ」上面；
  更下面「プロデュース」组（定期公演『初』/ NEXT IDOL AUDITION / Hatsuboshi IDOL FESTIVAL）；底部「フィルタをリセット」。
  复选框灰勾 = 没选，点一下变橙 = 选中；一组里都没选 = 不按这组筛（11-26 实机）。
  「タグ」组里也有 センス / ロジック / アノマリー，只点「プラン」标题和「スキルカードタイプ」标题之间的。
- 排序和筛选退出选择页后会保留，所以扫完必须恢复。
恢复：排序改回扫描前的那种（按钮上有字）；筛选点「フィルタをリセット」回到默认（游戏读不出扫描前勾了哪些，玩家原来自己设的筛选会被重置）。
"""

from __future__ import annotations

import logging

from hiro.state.memory_slices import PLAN_LABELS, PRODUCE_LABELS
from hiro.vision.textnorm import contains, distance, fold

import numpy as np

logger = logging.getLogger(__name__)

SORTS = ("プロデュースクリアランク", "入手", "アイドル", "タグ")
PILL = (485, 1051)
# 弹窗底部两个页签（720x1280）。选中的页签是橙字白底，RapidOCR 认不出（G2 11-26 Mac rc.7：Vision 坏了换 RapidOCR 后
# 只读出「-」和「フィルタ」，一直找不到「ソート」）：认不出就按位置点
TABS = {"ソート": (205, 1029), "フィルタ": (514, 1029)}
TAB_MARK = {"ソート": "表示順", "フィルタ": "リセット"}  # 已经在这一页的标志：看得到就不用点页签
SORT_ZONE = (240, 400)
DIR_BTN = (653, 1051)  # 选择页右下的升降序按钮
DIR_ICON = (
    628,
    1030,
    680,
    1072,
)  # 按钮图标（x1, y1, x2, y2）：左边是箭头，↓ = 新的在前（缺省），↑ = 旧的在前（11-26 实机）  # 「ソート」页 4 个单选所在的高度（选项前有单选圆点，OCR 读成「•入手」，按包含找）  # 认不出按钮文字时点这里
OPEN_TRIES = 3
CONFIRM_LOOKS, CONFIRM_GAP = 3, 0.6  # 点「決定」后看几帧、每帧间隔（N53）
EMPTY_WORDS = ("条件に当てはまる", "メモリーがありません")
SCROLL_TRIES = 10
TOP_SWIPES = 12  # 从最底向上回顶的最多滑动次数（看到顶部「アイドル」或画面不动就提前停）
TOP_CHECK_EVERY = 2
# 筛选复选框 OCR 常见形近字（Windows RapidOCR 常把「ロジック」读成「口ジック / ロジツク」、「アノマリー」读成「アノマリ一」）
_LABEL_NORM = str.maketrans({"口": "ロ", "ツ": "ッ", "一": "ー"})


class MemoryFilterError(RuntimeError):
    pass


class EmptySlice(MemoryFilterError):
    """这一片没有回忆：点「決定」后游戏提示「条件に当てはまるメモリーがありません」，弹窗不关（11-26 实机）。"""


class PickerGone(MemoryFilterError):
    """画面已经回到编成页（底部同时有「サポート編成」「メモリー編成」页签）：回忆选择页关了，编成可能被改，什么都别再点。
    12-04 Mac：选择页关了以后还在编成页上找「プラン」滑了 10 次，报成「没找到那一组」，收尾又对着编成页点了两次排序按钮的位置。"""


PICKER_GONE = "回忆选择页已经关了（画面回到了编成页），编成可能被改了；已停下、没再点任何东西，请到游戏里看一下这个编成"
FORMATION_TABS = (
    "サポート編成",
    "メモリー編成",
)  # 编成页底部的两个页签；回忆选择页和筛选弹窗上没有（761 帧 OCR 缓存核对过）
FORMATION_TAB_Y = (1000, 1160)


def on_formation_page(boxes) -> bool:
    """boxes 是 _boxes 的 (规整过的文字, 框)：底部同时有两个编成页签，并且筛选弹窗没开。"""

    def at(word: str) -> bool:
        w = fold(word)
        return any(t == w and FORMATION_TAB_Y[0] <= _center(b)[1] <= FORMATION_TAB_Y[1] for t, b in boxes)

    return all(at(w) for w in FORMATION_TABS) and not _popup_open(boxes)


def _check_not_gone(p, boxes) -> None:
    """这一帧像编成页就重截一帧核对，两帧都是就抛 PickerGone（一帧读错不算）。"""
    if on_formation_page(boxes) and on_formation_page(_boxes(p)):
        raise PickerGone(PICKER_GONE)


BLANK_SCREEN = "读不到游戏画面（一个字都没认出来）：电脑是不是锁屏了，或者游戏窗口被挡住 / 最小化了？解锁、把游戏窗口露出来后点「再试一次」"


def _boxes(p) -> list[tuple[str, tuple[int, int, int, int]]]:
    return [(fold(t), (int(b[0]), int(b[1]), int(b[2]), int(b[3]))) for t, _, b in p.ocr(p.shoot())]


def _center(b) -> tuple[int, int]:
    return (b[0] + b[2]) // 2, (b[1] + b[3]) // 2


def _find(boxes, word: str, *, exact: bool = False, y_min: int = 0, y_max: int = 1280):
    w = fold(word)
    for t, b in boxes:
        cy = (b[1] + b[3]) // 2
        if y_min <= cy <= y_max and (t == w if exact else w in t):
            return b
    return None


def _sort_of(text: str) -> str | None:
    """按钮上的排序名。长的截成「プロデュースク…」，前面常带图标杂字（11-26 实机「TE プロデュースク…」「7入手」）：
    含完整名字，或含名字的前 6 个字，就算。"""
    t = fold(text)
    return next((s for s in SORTS if fold(s) in t or (len(fold(s)) > 6 and fold(s)[:6] in t)), None)


def read_state(p) -> dict:
    """选择页上当前的排序名和升降序（弹窗没开时读按钮）。"""
    d, img = _look_direction(p)  # 一帧认不出就多看几帧（N62 review：扫描开始时读成 None，恢复时就不会把方向改回去）
    for t, _, b in p.ocr(img):
        x, y = _center(b)
        if 1030 <= y <= 1075 and 380 <= x <= 620 and (s := _sort_of(t)):
            return {"sort": s, "dir": d}
    return {"sort": None, "dir": d}


def _popup_open(boxes) -> bool:
    return _find(boxes, "ソート・フィルタ", y_max=200) is not None


def _open(p) -> bool:
    """打开「ソート・フィルタ」弹窗；返回进来时弹窗是不是本来就开着（例如上一片是空片）。"""
    return _open_seen(p)[0]


def _open_seen(p) -> tuple[bool, list, str | None]:
    """同 _open，另外返回 (…, 弹窗打开后读到的那帧文字, 打开前按钮上的排序名)：调用方拿来核对页签、找「リセット」，
    不再对同一画面重读（12-08 一键全收集提速）；排序名已经是「入手」就不用再设排序。弹窗本来就开着时排序名是 None。"""
    seen_text = False
    for attempt in range(OPEN_TRIES):
        boxes = _boxes(p)
        seen_text |= bool(boxes)
        if _popup_open(boxes):
            return attempt == 0, boxes, None
        _check_not_gone(p, boxes)  # 已经回到编成页：别按缺省位置盲点排序按钮（会点在编成页的页签 / 圆点上）
        hit = next(((t, b) for t, b in boxes if 1030 <= _center(b)[1] <= 1075 and _sort_of(t)), None)
        pill, sort = (hit[1], _sort_of(hit[0])) if hit else (None, None)
        p.click(*(_center(pill) if pill else PILL))
        p.sleep(1.5)
        after = _boxes(p)
        seen_text |= bool(after)
        if _popup_open(after):
            return False, after, sort
    if not seen_text:  # N60：每一帧都读不到字（锁屏 / 窗口被挡），别报成弹窗没出来（#189 review）
        raise MemoryFilterError(BLANK_SCREEN)
    raise MemoryFilterError("点了排序按钮，「ソート・フィルタ」弹窗没出来")


def _tap(
    p, word: str, *, exact: bool = False, y_min: int = 0, y_max: int = 1280, why: str = "", boxes: list | None = None
) -> None:
    """点弹窗里的 word。boxes：调用方刚读过、画面没动过的那帧文字（省一次 OCR）；在里面找不到就照旧重读一帧再找。"""
    b = _find(boxes, word, exact=exact, y_min=y_min, y_max=y_max) if boxes else None
    if b is None:
        b = _find(_boxes(p), word, exact=exact, y_min=y_min, y_max=y_max)
    if b is None:
        raise MemoryFilterError(f"弹窗里找不到「{word}」{why}")
    p.click(*_center(b))
    p.sleep(0.6)


def _on_sort(boxes) -> bool:
    return _find(boxes, TAB_MARK["ソート"], y_max=300) is not None


def _on_tab(boxes, name: str) -> bool:
    if name == "ソート":
        return _on_sort(boxes)
    if name == "フィルタ":
        return _find(boxes, TAB_MARK["フィルタ"], y_min=900, y_max=1000) is not None and not _on_sort(boxes)
    return False


def _tab(p, name: str, boxes: list | None = None) -> list | None:
    """切到弹窗的某个页签：已经在目标页直接返回；OCR 认不出（选中态橙字）时按位置点，切过去后按页签标志核对，没切过去最多补点 1 次。
    boxes：调用方刚读过的这一帧文字（省一次 OCR）。返回最后读到、之后没再点过的那帧文字（补点过就是 None），给下一步复用。"""
    boxes = boxes or _boxes(p)
    if _on_tab(boxes, name):
        return boxes
    b = _find(boxes, name, exact=True, y_min=1000)
    p.click(*(_center(b) if b is not None else TABS[name]))
    p.sleep(0.6)
    after = _boxes(p)
    if (name == "フィルタ" and _on_sort(after)) or (name == "ソート" and not _on_sort(after)):
        b2 = _find(after, name, exact=True, y_min=1000)
        p.click(*(_center(b2) if b2 is not None else TABS[name]))
        p.sleep(0.6)
        return None
    return after


def _list_sig(boxes) -> tuple[tuple[str, int], ...]:
    """筛选列表区内的文字与大致纵坐标，用来判断列表已经滑到顶 / 滑到底不再移动。"""
    return tuple((t, ((b[1] + b[3]) // 2) // 20) for t, b in boxes if 150 <= (b[1] + b[3]) // 2 <= 920)


def _scroll_top(p) -> None:
    """滑回「フィルタ」列表顶部：加大单次滑动距离（260→880），看到顶部「アイドル」或列表不动就提前停。"""
    prev_sig = None
    for i in range(1, TOP_SWIPES + 1):
        p.swipe(360, 260, 360, 880)
        if i % TOP_CHECK_EVERY == 0:
            boxes = _boxes(p)
            if _on_sort(boxes) or _header(boxes, "アイドル", y_min=140, y_max=360) is not None:
                break
            sig = _list_sig(boxes)
            if sig and sig == prev_sig:
                break
            prev_sig = sig
    p.sleep(0.6)


def _find_label(boxes, word: str, *, y_min: int = 0, y_max: int = 1280):
    """找组内选项复选框：先精确子串匹配；再做形近字折叠（口→ロ / ツ→ッ / 一→ー）；3 字及以上允许错 1 个字。
    只在 header..stop 之间找，同组选项字形差异大（共通 / センス / ロジック / アノマリー），不会点错。"""
    if (b := _find(boxes, word, y_min=y_min, y_max=y_max)) is not None:
        return b
    wn = fold(word).translate(_LABEL_NORM)
    for t, b in boxes:
        cy = (b[1] + b[3]) // 2
        if y_min <= cy <= y_max and wn in t.translate(_LABEL_NORM):
            return b
    if len(wn) >= 3:
        for t, b in boxes:
            cy = (b[1] + b[3]) // 2
            if y_min <= cy <= y_max and contains(t.translate(_LABEL_NORM), wn, max_err=1):
                return b
    return None


def _header(boxes, word: str, *, y_min: int = 0, y_max: int = 1280):
    """组标题：整个框就是 word，允许读错一个字（「プラン」只有 3 个字，textnorm 不给容错；11-29 千奈写编成在这里停下）。"""
    w = fold(word)
    for t, b in boxes:
        cy = (b[1] + b[3]) // 2
        if y_min <= cy <= y_max and (t == w or (len(t) == len(w) and distance(t, w) <= 1)):
            return b
    return None


SECTION_ROUNDS = 2  # 第 1 轮从当前位置往下找；没找到时第 2 轮先回顶再从头找
TAB_RECOVER_MAX = 2  # 每轮最多从「ソート」切回「フィルタ」这么多次，防止无限循环


def _section(p, header: str, labels: tuple[str, ...], stop: str | None):
    """往下滑到 header 标题和它下面的 labels 都在画面里（只认 header 和 stop 标题之间的），返回 (标题框, {label: 框})。
    labels 只给要点的那几项（11-29：原来要求一组 4 个选项同时在画面里，读歪一个就找不到）。
    第 1 轮直接从当前位置往下找（重置后已在顶、下一组在下方，省去盲目回顶），第 2 轮再 _scroll_top 兜底；
    扫描中若误切回「ソート」页（看到「表示順」），立即切回「フィルタ」重读而不空滑。找不到时存一帧截图（有 snap 时）。"""
    blank, tries, img = 0, 0, None
    seen_missing: list[str] | None = None
    seen_texts: list[str] = []
    for round_idx in range(SECTION_ROUNDS):
        if round_idx > 0:
            _scroll_top(p)
        tab_recovers = 0
        prev_sig, still = None, 0
        for _ in range(SCROLL_TRIES):
            boxes = []
            for _ in range(TAB_RECOVER_MAX + 1):
                img = p.shoot()
                boxes = [(fold(t), (int(b[0]), int(b[1]), int(b[2]), int(b[3]))) for t, _, b in p.ocr(img)]
                tries += 1
                blank += not boxes
                if not _on_sort(boxes) or tab_recovers >= TAB_RECOVER_MAX:
                    break
                tab_recovers += 1
                logger.warning("「%s」查找时弹窗切到了「ソート」页，第 %d 次切回「フィルタ」", header, tab_recovers)
                _tab(p, "フィルタ")
            if _on_sort(boxes):
                continue
            _check_not_gone(p, boxes)  # 选择页已经关了：别在编成页上滑着找筛选项
            h = _header(boxes, header, y_min=140, y_max=930)
            if h is not None:
                end = _header(boxes, stop, y_min=h[3]) if stop else None
                y_end = end[1] if end else 930
                got = {w: _find_label(boxes, w, y_min=h[3], y_max=y_end) for w in labels}
                if all(got.values()):
                    return h, got
                seen_missing = [w for w, b in got.items() if b is None]
                seen_texts = [t for t, b in boxes if h[3] <= (b[1] + b[3]) // 2 <= y_end]
            sig = _list_sig(boxes)
            still = still + 1 if sig and sig == prev_sig else 0
            prev_sig = sig
            if still >= 2:
                break  # 连续两次下滑画面文本都没动：已经到底，直接进下一轮回顶或结束
            p.swipe(360, 850, 360, 550)
            p.sleep(0.6)
    if blank == tries:
        # N60（G1 第 5 轮 11-26）：本机锁屏时 MaaTools 只给空帧（拿黑帧顶上），一个字都读不到，原来报成「没找到那一组」像是筛选的问题
        raise MemoryFilterError(BLANK_SCREEN)
    if img is not None and hasattr(p, "snap"):
        p.snap(img, f"filter-no-{header}")
    if seen_missing:
        logger.warning("筛选没找到「%s」组的目标选项 %s，该组读到文字=%s", header, seen_missing, seen_texts)
        raise MemoryFilterError(
            f"滑了 {SCROLL_TRIES} 次没找到「{header}」那一组（看到了标题但没认出选项：{'、'.join(seen_missing)}）"
        )
    raise MemoryFilterError(f"滑了 {SCROLL_TRIES} 次没找到「{header}」那一组")


def _confirm(p) -> None:
    # 弹窗的「決定」和选择页的「決定」几乎在同一位置：弹窗不在了就别点（会把选中的回忆装进编成，终审 I5）
    # 用核对过弹窗还在的那一帧找「決定」；那帧漏认了「決定」时重读，新帧也要再核对一次弹窗还在（复核 12-09：原来重读后不核对）
    for _ in range(2):
        boxes = _boxes(p)
        if not _popup_open(boxes):
            raise MemoryFilterError("要点「決定」时弹窗已经不在了，没点")
        b = _find(boxes, "決定", y_min=1100)
        if b is not None:
            break
    else:
        raise MemoryFilterError("弹窗里找不到「決定」（确认）")
    p.click(*_center(b))
    p.sleep(0.6)
    # 空片的提示条一闪就没、RapidOCR 也常读错字（N53，G1 第 4 轮 11-26 Mac：sense:hif 疑似空片被当成设筛选出错）：
    # 连看几帧、容错认「条件に当てはまる」「メモリーがありません」；还判不出就存一帧再报
    img = None
    for _ in range(CONFIRM_LOOKS):
        p.sleep(CONFIRM_GAP)
        img = p.shoot()
        boxes = [(fold(t), (int(b[0]), int(b[1]), int(b[2]), int(b[3]))) for t, _, b in p.ocr(img)]
        if not _popup_open(boxes):
            return
        if any(contains(t, w) for t, _ in boxes for w in EMPTY_WORDS):
            raise EmptySlice("条件に当てはまるメモリーがありません")
    snap = getattr(p, "snap", None)
    if callable(snap) and img is not None:
        snap(img, "filter-confirm-popup-stays")
    raise MemoryFilterError("点了決定，弹窗没关")


def close_popup(p) -> bool:
    """弹窗还开着就点它的「キャンセル」关掉（不改设置）；返回弹窗是不是已经不在了。"""
    if not _popup_open(_boxes(p)):
        return True
    b = _find(_boxes(p), "キャンセル", y_min=1100)
    if b is None:
        return False
    p.click(*_center(b))
    p.sleep(1.0)
    return not _popup_open(_boxes(p))


def sort_direction(img) -> str | None:
    """升降序按钮的方向：desc = 新的在前（箭头尖在下），asc = 旧的在前（尖在上）；认不出 None。
    只看图标左边箭头那一列的亮像素：尖那一头的亮像素多得多（实机 28 比 10）。"""
    if img is None:
        return None
    x1, y1, _x2, y2 = DIR_ICON
    g = img[y1:y2, x1 : x1 + 22].min(axis=2) > 200  # 白色像素（三个通道都亮）
    rows = _arrow_rows(np.nonzero(g.sum(axis=1))[0])
    if len(rows) == 0:
        return None
    # 只数箭头那一段、按它的中点分上下（按钮偏几个像素时圆角外的白底会成整行进取样框，跟着投票会把方向读反，12-20 审查）
    seg = g[int(rows[0]) : int(rows[-1]) + 1]
    h = seg.shape[0] // 2
    top, bottom = int(seg[:h].sum()), int(seg[h:].sum())
    if bottom >= 10 and bottom >= 2 * top:
        return "desc"
    if top >= 10 and top >= 2 * bottom:
        return "asc"
    return _direction_by_tip(g)


def _direction_by_tip(g) -> str | None:
    """按箭头尖认方向：尖是箭头里最宽的那几行，看它在箭头上下哪一头（G3 11-29 Windows DMM：窗口大、竖线粗，
    上下亮像素只差 1.9 倍（18 比 34），上面那条 2 倍的规则认不出，整个按片扫描第一片就停了）。"""
    w = g.sum(axis=1)
    rows = _arrow_rows(np.nonzero(w)[0])
    if len(rows) < 8:
        return None
    first, last = int(rows[0]), int(rows[-1])
    w = w[first : last + 1]  # 只看箭头那一段（段外的杂点不算尖）
    peak = int(w.max())
    if peak < max(3, 1.8 * float(np.median(w[w > 0]))):  # 没有明显比竖线宽的一段：不是箭头
        return None
    at = first + float(np.nonzero(w >= 0.8 * peak)[0].mean())
    pos = (at - first) / max(1, last - first)
    if pos > 0.65:
        return "desc"
    if pos < 0.35:
        return "asc"
    return None


ARROW_GAP = 2  # 箭头那一列亮行之间最多断这么多行还算同一段（细线偶尔一行读不到白）


def _arrow_rows(rows):
    """亮行里最长的连续一段（断开不超过 ARROW_GAP 行）= 箭头（假设箭头是最长的一段：实机箭头约 20 行，杂点 1–4 行）；
    离得远的零星亮行不算。
    12-20 实机（Windows DMM，写编成 6ce2 / 12f1）：取样框最底下一行有 2 个亮像素（按钮下方白底），离箭头 10 行，
    原来按最上 ~ 最下亮行算箭头长度，尖的位置被拉到中间，认不出方向。"""
    if len(rows) == 0:
        return rows
    runs, start = [], 0
    for i in range(1, len(rows) + 1):
        if i == len(rows) or rows[i] - rows[i - 1] > ARROW_GAP + 1:
            runs.append(rows[start:i])
            start = i
    return max(runs, key=len)


DIR_LOOKS, DIR_GAP = 3, 0.5  # 读升降序图标：一帧认不出就隔一会儿再看，最多看几帧
DIR_SETTLE_LOOKS = 5  # 点完升降序按钮后最多看几帧等它刷新（加上点完先等的 1.5 秒，约 3.5 秒）


def _look_direction(p) -> tuple[str | None, object]:
    """连看 DIR_LOOKS 帧，返回第一个认得出的方向和那一帧；都认不出返回 (None, 最后一帧)。"""
    img = None
    for i in range(DIR_LOOKS):
        if i:
            p.sleep(DIR_GAP)
        img = p.shoot()
        if (d := sort_direction(img)) is not None:
            return d, img
    return None, img


def _look_after_click(p) -> tuple[str | None, object]:
    """点完升降序按钮后读方向：看满 DIR_SETTLE_LOOKS 帧，只认最后两帧、而且两帧一样的读数（N62 review / #190 CodeRabbit）。
    渲染慢时头几帧还是点之前的样子——取头几帧会把旧方向当结果，点之前方向不知道时连「变没变」都没法判断；
    等满窗口再看最后两帧，延迟不超过 DIR_SETTLE_LOOKS - 2 帧就一定是点完的样子。读不出、最后两帧不一样返回 None。"""
    img, reads = None, []
    for i in range(DIR_SETTLE_LOOKS):
        if i:
            p.sleep(DIR_GAP)
        img = p.shoot()
        reads.append(sort_direction(img))
    a, b = reads[-2:]
    return (a if a is not None and a == b else None), img


def ensure_newest_first(p) -> None:
    """入手排序要新的在前（增量补扫读到已知就停，反了会读旧回忆就停、漏掉新的，终审 C2；写编成按这个顺序下的行号找格子）。
    G1 第 5 轮（11-27 Mac rc.9）：写第 3 格回忆时一帧读成 None 就停了（实机图标亮像素上 10 下 28，余量小）。现在：
    - 连看几帧；还认不出就再读一遍状态（read_state），读到 desc 直接返回；连排序按钮都读不到（不一定在选择页）就停，不盲点。
    - 还在选择页、方向读不出：点一下，等画面稳定后（_look_after_click）读出现在的方向；还读不出就停。
    - 方向是 asc：点一下，等稳定后要是 desc；还是 asc 当作没点上，再点一次。
    认不出、改不过来就存帧再停。"""
    d, img = _look_direction(p)
    seen = [d]

    def stop():
        snap = getattr(p, "snap", None)
        if callable(snap) and img is not None:
            snap(img, "sort-direction-unknown")
        raise MemoryFilterError(f"认不出 / 改不过来排序方向（读到 {' → '.join(str(x) for x in seen)}），停下，不扫")

    def flip() -> str | None:
        nonlocal img
        p.click(*DIR_BTN)
        p.sleep(1.5)
        got, img = _look_after_click(p)
        seen.append(got)
        return got

    if d is None:
        st = read_state(p)  # 再读一遍方向和排序按钮（#190 CodeRabbit：读到 desc 就别再点，会翻回 asc）
        if st["dir"] == "desc":
            return
        if st["sort"] is None:
            stop()  # 连排序按钮都读不到：不一定还在选择页，别盲点那个位置
        d = st["dir"]
    if d is None:
        d = flip()
        if d is None:
            stop()
    if d == "asc":
        d = flip()
        if d == "asc":  # 稳定后还是 asc：多半没点上，再点一次
            d = flip()
    if d != "desc":
        stop()


def apply_slice(p, slice_key: str) -> None:
    """排序改成「入手」（新的在前），筛选只选这一片的プラン和プロデュース。先点「フィルタをリセット」：重置后全是灰勾 = 都没选、
    不筛选（11-26 实机：灰勾不是「全勾」，点一下变橙才是选中）；再在两组里各点目标那一个。"""
    plan, produce = slice_key.split(":")
    was_open, boxes, sort = _open_seen(p)
    if sort != "入手":  # 按钮上已经是「入手」（上一片设的，退出弹窗也保留）：不再切「ソート」页设排序（12-08 提速）
        _tab(p, "ソート", boxes)
        _tap(p, "入手", y_min=SORT_ZONE[0], y_max=SORT_ZONE[1], why="（排序）")
        boxes = None
    boxes = _tab(p, "フィルタ", boxes)
    _tap(p, "リセット", y_min=900, y_max=1000, why="（フィルタをリセット）", boxes=boxes)
    if was_open:
        _scroll_top(p)  # 上一片空片没关弹窗时列表停在「プロデュース」附近：先回顶再找「プラン」
    _, got = _section(p, "プラン", (PLAN_LABELS[plan],), "スキルカードタイプ")
    p.click(*_center(got[PLAN_LABELS[plan]]))
    p.sleep(0.4)
    _, got = _section(p, "プロデュース", (PRODUCE_LABELS[produce],), "保護済みメモリー")
    p.click(*_center(got[PRODUCE_LABELS[produce]]))
    p.sleep(0.4)
    _confirm(p)
    ensure_newest_first(p)


def restore(p, state: dict, *, report: dict | None = None) -> bool:
    """排序改回 state["sort"]（不知道就不动），筛选点「フィルタをリセット」。返回按钮上的排序是不是已经恢复。"""
    _open(p)
    if state.get("sort"):
        _tab(p, "ソート")
        _tap(p, state["sort"], y_min=SORT_ZONE[0], y_max=SORT_ZONE[1], why="（排序）")
    _tab(p, "フィルタ")
    _tap(p, "リセット", y_min=900, y_max=1000, why="（フィルタをリセット）")
    _confirm(p)
    if report is not None:
        report["filter_reset"] = True  # 点了重置并且弹窗关了：筛选确实回到默认（#116 第二轮审查：没重置时别说重置了）
    want = state.get("dir")
    if want and _look_direction(p)[0] not in (want, None):
        p.click(*DIR_BTN)
        p.sleep(1.5)
    now = read_state(p)
    # 扫描前没认出排序 / 方向：恢复不了原样，也确认不了，如实返回 False（#116 审查重要 4）
    return bool(state.get("sort") and want and now["sort"] == state["sort"] and now["dir"] == want)
