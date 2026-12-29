"""编成第 1 步：在偶像一览里找到要培育的偶像（不依赖 KAA；旧主循环经 kaa_patches.locate_idol_by_swipe 用它）。

固定 4 列、滑动行的网格裁剪，逐格查偶像卡图库（hiro.vision.idols，和 KAA idols 库同一套描述子）。
KAA 自己的 extract_idols 轮廓检测会漏掉部分卡位（2026-10-31 实测漏掉 Campus 広），所以不用它。
先回到列表顶部，再逐页上滑，到底（画面不再变化）为止。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from itertools import pairwise
from typing import TYPE_CHECKING

from hiro.devices.active import sleep as _sleep
from hiro.vision import idols
from hiro.vision.ocr import Box
from hiro.vision.ui_templates import box

if TYPE_CHECKING:
    from hiro.state.idol_thumbs import LearnedThumbs

logger = logging.getLogger(__name__)

MAX_PAGES = 40  # 100 张卡约 25 行，一页挪约 1 行：原来 20 页翻不到底（11-28 用户 100 张）
TOP_SWIPES = 8
SWIPE_PX = 220  # 约 1 行，页间有重叠
SETTLE = 1.2
COLS = (30, 200, 371, 541)  # 720x1280 下四列卡片的左边缘
CARD_W, CARD_H = 149, 197
MIN_H = 120  # 裁剪高度不足时不查（被底部遮住的行）
ROW_STEP = 16
MATCH_THRESHOLD = 12  # 实测命中距离 2–8，误匹配 ≥ 10
# 确定的命中（N253）：距离 < SURE_HIT，或比别的卡近 MIN_MARGIN 以上。12-06 Windows 第 32 张找【初心】姫崎莉波，
# 一览靠上的【雪解けに】月村手毬那格（窗口没对齐）各卡距离挤在 11.6–14，莉波恰好最小、领先 0.3，被当成命中点了进去
# （真卡在列表下面，对齐后 5.4）；第 1 步核对出不对后按名字逐张点开找，多花 4 分半。
# 只认确定的命中会漏掉盖着锁图标的卡（实测 11.3、领先约 1.0）：所以第一遍只认确定的，翻到底没有再回顶部按原规则找一遍
SURE_HIT = 8.0
MIN_MARGIN = 1.5


def card_key(name: str) -> str:
    """图库文件名（i_card-skin-shro-3-007_1.png）或偶像卡编号（i_card-shro-3-007 / i_card-skin-shro-3-007）→ 统一的卡号 shro-3-007。"""
    name = name.rsplit("/", 1)[-1]
    if name.endswith(".png"):
        name = name[: -len(".png")].rsplit("_", 1)[0]
    return name.replace("i_card-skin-", "").replace("i_card-", "")


def has_image(skin_id: str) -> bool:
    """偶像卡图库里有没有这张卡的图。图库是 kaa-game-data b9577da 版，之后的新卡没有图（11-28：【標】有村麻央等 11 张），
    只能按名字认（tap_and_read / selected_by_name）。"""
    want = card_key(skin_id)
    return any(card_key(k) == want for k in idols._db()[0])


def _bare(t: str) -> str:
    return t.strip().strip("[]【】［］「」 ").strip()


def card_names(skin_id: str) -> tuple[str, str] | None:
    """主数据里这张卡的 (卡名, 角色姓名)，都按 idol_scan 的比法规整过；主数据不在或没这张卡 None。"""
    from hiro.produce.idol_scan import _title_key
    from hiro.vision.textnorm import fold

    try:
        from hiro.state.context import catalog

        cat = catalog()
        want = card_key(skin_id)
        card = next((r for r in cat.rows_merged("IdolCard") if card_key(r["id"]) == want), None)
        if card is None:
            return None
        ch = next((r for r in cat.rows_merged("Character") if r["id"] == card["characterId"]), None)
    except Exception as e:  # noqa: BLE001  主数据不在：认不了名字
        logger.info("主数据不可用，没法按名字认偶像卡：%s", e)
        return None
    if ch is None:
        return None
    return _title_key(_bare(card["name"])), fold(f"{ch['lastName']}{ch['firstName']}")


_BRACKETED = re.compile(r"^\s*[\[【［「](.+?)[\]】］」]")


def _title_part(t: str) -> str:
    """卡名那一行去掉外面的括号；带换装皮肤时括号后面还跟着皮肤名（「[Fluorite] '25アニメイト」，N134 12-01 Mac），只取括号里的。"""
    m = _BRACKETED.match(t)
    return m.group(1).strip() if m else _bare(t)


def names_match(texts, names: tuple[str, str]) -> bool:
    """一组文字里同时有这张卡的卡名和角色名（卡名可带 [] / 【】，后面可跟皮肤名）。"""
    from hiro.produce.idol_scan import _title_key
    from hiro.vision.textnorm import fold

    title, chara = names
    return any(_title_key(_title_part(t)) == title for t in texts) and any(fold(t) == chara for t in texts)


def sibling_titles(skin_id: str) -> frozenset[str]:
    """同一角色其他卡（id 不同）的卡名，按 _title_key 规整；主数据不在或没这张卡时空集。"""
    from hiro.produce.idol_scan import _title_key

    try:
        from hiro.state.context import catalog

        rows = catalog().rows_merged("IdolCard")
        want = card_key(skin_id)
        card = next((r for r in rows if card_key(r["id"]) == want), None)
        if card is None:
            return frozenset()
        return frozenset(
            _title_key(_bare(r["name"]))
            for r in rows
            if r["characterId"] == card["characterId"] and r["id"] != card["id"]
        )
    except Exception as e:  # noqa: BLE001  主数据不在：认不了兄弟卡，不否决
        logger.info("主数据不可用，没法列同角色的其他卡：%s", e)
        return frozenset()


def _all_charas() -> frozenset[str]:
    """主数据里所有角色姓名（按 fold 规整）；主数据不在时空集（不缓存，下次再试）。"""
    global _CHARAS
    if _CHARAS is None:
        from hiro.vision.textnorm import fold

        try:
            from hiro.state.context import catalog

            _CHARAS = frozenset(fold(f"{r['lastName']}{r['firstName']}") for r in catalog().rows_merged("Character"))
        except Exception as e:  # noqa: BLE001  主数据不在：认不了名字，不否决
            logger.info("主数据不可用，没法按名字核对选中的偶像卡：%s", e)
            return frozenset()
    return _CHARAS


_CHARAS: frozenset[str] | None = None


def selected_name_contradicts(texts, skin_id: str) -> bool:
    """第 1 步右上读得到的「[卡名] / 角色名」明确是另一张卡（N233）：读到的角色名是别的偶像；或角色名对、卡名读到了但是别的卡。
    读不到 / 主数据不在都返回 False（不否决）。texts：[(文字, (x1, y1, x2, y2))]。"""
    from difflib import SequenceMatcher

    from hiro.produce.idol_scan import FUZZY_MIN, _title_key
    from hiro.vision.textnorm import fold

    names = card_names(skin_id)
    if names is None:
        return False
    title, chara = names
    top = [t for t, b in texts if (b[1] + b[3]) // 2 < 200 and (b[0] + b[2]) // 2 > 300]
    charas = {fold(t) for t in top} & _all_charas()
    if charas and chara not in charas:
        return True
    if not charas:
        return False
    # 角色名对：卡名只在读到的卡名「精确等于同角色另一张卡」且和目标不像时才否决；读错一个字（找不到对应的卡）或和目标模糊相似都不否决
    titles = [_title_key(_title_part(t)) for t in top if _BRACKETED.match(t)]
    siblings = sibling_titles(skin_id)
    return any(t != title and t in siblings and SequenceMatcher(None, t, title).ratio() < FUZZY_MIN for t in titles)


def selected_by_name(texts, skin_id: str) -> bool:
    """第 1 步右上的「[卡名] / 角色名」是不是 skin_id（图库没这张卡时用）。texts：[(文字, (x1, y1, x2, y2))]。"""
    names = card_names(skin_id)
    if names is None:
        return False
    top = [t for t, b in texts if (b[1] + b[3]) // 2 < 200 and (b[0] + b[2]) // 2 > 300]
    return names_match(top, names)


TAP_SETTLE = 0.8  # 点卡后顶部换成这张卡的时间（同 idol_scan）
TAP_STEP = 100  # 点击点的行距：小于卡高（约 190），每行至少点到一次
KNOWN_SURE = 6.0  # 点击点的裁剪图（不一定对齐）和图库这么近才算「认得出、不是目标」不点（11-28 实测错位的裁剪图对别的卡也有 9–10）
TRIED_SAME = 3.0  # 和点过的格这么近才算同一张、不再点（11-28：用 MATCH_THRESHOLD 12 时同系列的【標】紫雲清夏点过后，【標】有村麻央被当成点过跳过）


def _tap_points():
    _x0, y0, _w, h = box("Produce.BoxIdolOverviewIdols").xywh
    return [(x + CARD_W // 2, y) for y in range(y0 + 60, y0 + h - 60, TAP_STEP) for x in COLS]


# 记一览缩略图（N304）要对齐到卡：点击点为中心的裁剪图一般错位半张卡，下次滚动位置不同就对不上。按卡之间的空白行量卡的上下边：
# 空白行在格子中段（左右各去 GAP_EDGE，选中卡的橙色角框伸到格外）灰度标准差 < GAP_STD、均值 > GAP_BRIGHT。
# 实测（12-09 Windows 一览 7 帧）：空白 0–3；卡面里的浅色行放宽到 8 会被当成空白（换算出的卡高对不上就不学）
GAP_EDGE = 40
GAP_STD = 4.0
GAP_BRIGHT = 225
GAP_MIN_RUN = 4  # 连续这么多行才算一道空白
CELL_H_TOL = 8  # 量出的卡高（实测 194–197）和 CARD_H 差这么多以内才算量准了


def _gap_runs(img, col: int) -> list[tuple[int, int]]:
    """第 col 列（左边缘 x）一览区域里的空白行段 [(起, 止)]（含两端），从上到下。"""
    import numpy as np

    _x0, y0, _w, h = box("Produce.BoxIdolOverviewIdols").xywh
    top = max(0, y0 - ROW_STEP)
    strip = img[top : y0 + h, col + GAP_EDGE : col + CARD_W - GAP_EDGE]
    if strip.size == 0:
        return []
    gray = strip.astype(np.float32).mean(axis=2) if strip.ndim == 3 else strip.astype(np.float32)
    flat = (gray.std(axis=1) < GAP_STD) & (gray.mean(axis=1) > GAP_BRIGHT)
    runs: list[tuple[int, int]] = []
    start = None
    for i, v in enumerate([*flat.tolist(), False]):
        if v and start is None:
            start = i
        elif not v and start is not None:
            if i - start >= GAP_MIN_RUN:
                runs.append((top + start, top + i - 1))
            start = None
    return runs


def cell_at(img, x: int, y: int) -> tuple[int, int] | None:
    """点击点 (x, y) 所在那张卡的 (左边缘, 上边缘)：按上下两道空白量；卡被上下盖住、空白读不出、量出的卡高不对时 None（不学）。
    同一行的卡上下边一样，这一列量不出时借别的列量。"""
    col = x - CARD_W // 2
    if col not in COLS:
        return None
    for c in (col, *(c for c in COLS if c != col)):
        runs = _gap_runs(img, c)
        for (_a0, a1), (b0, _b1) in pairwise(runs):
            if a1 < y < b0 and abs((b0 - a1 - 1) - CARD_H) <= CELL_H_TOL:
                return col, a1 + 1
    return None


def _learn(img, x: int, y: int, want: str, learned: LearnedThumbs) -> None:
    """按名字认出 want 在 (x, y)：把对齐的那一格记下来（N304），下次按图就认得出。"""
    cell = cell_at(img, x, y)
    if cell is None:
        logger.info("偶像 %s 的卡位量不准（卡被盖住 / 卡间空白读不出），这次不记缩略图", want)
        return
    cx, cy = cell
    learned.learn(want, idols.descriptor(img[cy : cy + CARD_H, cx : cx + CARD_W]))
    logger.info("记下偶像 %s 在一览里的缩略图（卡位 (%d, %d)），下次按图找", want, cx, cy)


def _extra(learned: LearnedThumbs | None):
    return learned.table() if learned is not None else None


def tap_and_read(img, names: tuple[str, str], *, tap: Callable, ocr: Callable, sleep: Callable,
                 tried: list, want: str | None = None, learned: LearnedThumbs | None = None) -> Box | None:  # fmt: skip
    """图库认不出的卡挨个点开，读顶部卡名 / 角色名（同 idol_scan 扫描）；是目标就返回卡位。
    认得出的卡（图库里有，肯定不是目标）不点；点过的卡（描述子和 tried 里的很近）也不再点。
    want：目标的 card_key（目标本身在图库里有图时给，按名字找 / 按图没找到的兜底）——认出来是目标的格照样点开读名字核对。
    learned：记下的一览缩略图（N304）——记下的别的卡同图库一样当「认得出」不点；认出目标时把那一格记进去（要给 want）。"""
    from hiro.produce.idol_scan import read_header

    extra = _extra(learned)
    for x, y in _tap_points():
        crop = img[max(0, y - CARD_H // 2) : y + CARD_H // 2, x - CARD_W // 2 : x + CARD_W // 2]
        if crop.shape[0] < MIN_H:
            continue
        # 没有记下的缩略图时照原来只传两个参数（测试替身、插件包装的 query 签名不变）
        known = idols.query(crop, threshold=KNOWN_SURE) if extra is None else idols.query(crop, KNOWN_SURE, extra)
        if known is not None and card_key(known[0]) != want:
            continue
        desc = idols.descriptor(crop)
        if any(0.5 * float(((d - desc) ** 2 / (d + desc + 1e-10)).sum()) < TRIED_SAME for d in tried):
            continue
        tried.append(desc)
        tap(x, y)
        sleep(TAP_SETTLE)
        head = read_header(ocr())
        if head is not None and names_match([head["title"], head["character"]], names):
            # N304：want 有图库图时（换了衣装 / 卡面对不上）原来也写「图库没有」，误导排查
            why = "按图没认出" if want is not None and has_image(want) else "图库没有"
            logger.info("偶像 %s（%s）按名字认出：【%s】%s，在 (%d, %d)", "/".join(names), why, head["title"],
                        head["character"], x, y)  # fmt: skip
            if learned is not None and want is not None:
                _learn(img, x, y, want, learned)
            return Box(x - CARD_W // 2, y - CARD_H // 2, x + CARD_W // 2, y + CARD_H // 2)
    return None


def find_on_page(img, skin_id: str, *, sure: bool = False, learned: LearnedThumbs | None = None) -> Box | None:
    """这一屏里 skin_id 那张卡的位置（整帧坐标）；没有 None。skin_id 带不带 skin- 都行（资料库和初星助手传的是不带的）。
    sure：只认确定的命中（SURE_HIT / MIN_MARGIN，N253）。learned：记下的一览缩略图（N304），和图库一起比、阈值相同。"""
    want = card_key(skin_id)
    extra = _extra(learned)
    _x0, y0, _w, h = box("Produce.BoxIdolOverviewIdols").xywh
    bottom = y0 + h
    best = None  # (距离, x, y, 高)：所有窗口里这张卡距离最小的（对得最齐的）
    for x in COLS:
        for y in range(y0 - 8, bottom - MIN_H, ROW_STEP):
            crop = img[y : min(y + CARD_H, bottom), x : x + CARD_W]
            if crop.shape[0] < MIN_H:
                continue
            hit = idols.query_margin(crop) if extra is None else idols.query_margin(crop, extra)
            if hit is None or card_key(hit[0]) != want or hit[1] >= MATCH_THRESHOLD:
                continue
            if sure and hit[1] >= SURE_HIT and hit[2] - hit[1] < MIN_MARGIN:  # 哪张都不太像、只是恰好最小
                continue
            if best is None or hit[1] < best[0]:
                best = (hit[1], x, y, crop.shape[0])
    if best is None:
        return None
    # 取最小的，不取第一个过线的：窗口一半盖着上一行时距离 10–12 也会过线，点它的中心就落到上一行别的卡上
    # （11-25：Our Chant 在第 2 行，y=704 的窗口 11.8 先过线，点成了第 1 行的花海咲季；对齐的 y=800 是 4.0）
    d, x, y, hh = best
    logger.info("偶像 %s 在 (%d, %d)，距离 %.1f", skin_id, x, y, d)
    return Box(x, y, x + CARD_W, y + hh)


def locate(skin_id: str, *, shoot: Callable, swipe: Callable, sleep: Callable[[float], None] = _sleep,
           progress: Callable[[str], None] = lambda why: None, tap: Callable | None = None,
           ocr: Callable | None = None, by_name: bool = False,
           learned: LearnedThumbs | None = None) -> Box | None:  # fmt: skip
    """从当前画面开始逐页上滑找 skin_id；找到返回卡位（整帧坐标）。偶像一览打开时就在最上面（11-27 用户：原来每次先往下拉
    TOP_SWIPES 下回顶部，毫无必要），所以先不回顶；翻到底还没有，才回顶部再从头找一遍（万一打开时不在顶上）。
    翻到底 / 翻满 MAX_PAGES 页仍没有返回 None。swipe(x1, y1, x2, y2, duration)。
    图库里没有这张卡的图时（新卡），给了 tap(x, y) 和 ocr()（→ [(文字, (x1, y1, x2, y2))]）就把图库认不出的卡点开读名字。
    learned：记下的一览缩略图（N304，load_learned()）——按图时一起比；按名字认出目标时记下那一格，下次按图就认得出。"""
    x0, y0, w, h = box("Produce.BoxIdolOverviewIdols").xywh
    cx, bottom = x0 + w // 2, y0 + h
    names = None
    if by_name and tap is not None and ocr is not None and (names := card_names(skin_id)) is not None:
        # 上一次按图选到的不是它（N141）：这次直接点开读名字
        logger.info("偶像 %s 按名字找（上一次按图选错了）：%s", skin_id, " / ".join(names))
    elif not has_image(skin_id) and not (learned is not None and learned.has(card_key(skin_id))):
        names = card_names(skin_id) if tap is not None and ocr is not None else None
        if names is None:
            logger.warning("偶像卡图库里没有 %s 的图，又没法按名字认（主数据没这张卡或没给点击 / OCR）", skin_id)
            return None
        logger.info("偶像卡图库里没有 %s 的图：图库认不出的卡挨个点开读名字（%s）", skin_id, " / ".join(names))
    tried: list = []

    def go_top() -> None:
        """往下拉到画面不变为止（上限 MAX_PAGES）。原来固定拉 TOP_SWIPES 下，卡多的账号回不到顶；N253 后顶部的锁卡要靠回顶后的
        第二遍才认得出，回不到顶就漏了（CodeRabbit #418，同 rental._scroll_top）。"""
        last_sig = shoot()[y0:bottom:8, x0 : x0 + w : 8].tobytes()
        for _ in range(MAX_PAGES):
            swipe(cx, y0 + 60, cx, bottom - 40, 0.4)
            sleep(0.5)
            sig = shoot()[y0:bottom:8, x0 : x0 + w : 8].tobytes()
            if sig == last_sig:  # 拉了画面不动 = 到顶
                break
            last_sig = sig
        sleep(0.8)

    def scan(first_page: int, sure: bool = False) -> tuple[Box | None, bool, int]:
        """往下翻着找：(卡位, 第一屏是不是就已经在底, 翻了几页)。sure：按图时只认确定的命中（N253）。"""
        last_sig = None
        for page in range(MAX_PAGES):
            img = shoot()
            if names is None and (hit := find_on_page(img, skin_id, sure=sure, learned=learned)) is not None:
                return hit, False, page
            if names is not None and tap is not None and ocr is not None:
                n0 = len(tried)
                if hit := tap_and_read(
                    img, names, tap=tap, ocr=ocr, sleep=sleep, tried=tried, want=card_key(skin_id), learned=learned
                ):
                    return hit, False, page
                if len(tried) > n0:  # 点过卡：选中框变了，按点完的画面判到没到底（11-28 review）
                    img = shoot()
            sig = img[y0:bottom:8, x0 : x0 + w : 8].tobytes()
            if sig == last_sig:
                return None, page == 1, page
            last_sig = sig
            progress(f"找偶像：第 {first_page + page + 1} 页没有")
            swipe(cx, bottom - 40, cx, bottom - 40 - SWIPE_PX, 0.6)
            sleep(SETTLE)
        return None, False, MAX_PAGES

    hit, _, pages = scan(0, sure=True)
    if hit is not None:
        return hit
    if pages >= MAX_PAGES:
        logger.info("翻了 %d 页仍未找到 %s", MAX_PAGES, skin_id)
    else:
        # 第一次上滑画面就没变：可能只有一屏，也可能打开时就停在底部、上面还有卡（CodeRabbit #211），一样回顶再找一遍；
        # 第一遍只认确定的命中（N253），这一遍放宽到原来的规则（盖着锁图标的卡只有这样认得出）
        logger.info("翻到底没有确定的 %s：回到顶部再找一遍（放宽匹配；打开时也可能不在顶上）", skin_id)
        go_top()
        hit, _, pages2 = scan(pages)
        if hit is not None:
            return hit
        pages += pages2
    if names is None and tap is not None and ocr is not None and (names := card_names(skin_id)) is not None:
        # N134（12-01 Windows）：一览里的卡面和图库对不上（换了衣装 / 特训后的卡面等），按图从头到尾都找不到；
        # 库存里明明有这张卡。再从头点开读名字找一遍
        logger.info("偶像 %s 按图没找到：回顶部，点开读名字再找一遍（%s）", skin_id, " / ".join(names))
        go_top()
        hit, _, _ = scan(pages)
    if hit is None:
        logger.info("偶像列表从头翻到底仍未找到 %s", skin_id)
    return hit


def load_learned() -> LearnedThumbs:
    """当前账号记下的一览缩略图（HIRO_HOME/learned-idol-thumbs.json，N304）；读不了时是空表（照原来的找法）。"""
    from hiro.state import idol_thumbs

    return idol_thumbs.load(dim=idols.DIM)
