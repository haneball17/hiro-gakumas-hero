"""编成第 1 步：在偶像一览里找到要培育的偶像（不依赖 KAA；旧主循环经 kaa_patches.locate_idol_by_swipe 用它）。

固定 4 列、滑动行的网格裁剪，逐格查偶像卡图库（hiro.vision.idols，和 KAA idols 库同一套描述子）。
KAA 自己的 extract_idols 轮廓检测会漏掉部分卡位（2026-10-31 实测漏掉 Campus 広），所以不用它。
先回到列表顶部，再逐页上滑，到底（画面不再变化）为止。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable

from hiro.devices.active import sleep as _sleep
from hiro.vision import idols
from hiro.vision.ocr import Box
from hiro.vision.ui_templates import box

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


def tap_and_read(img, names: tuple[str, str], *, tap: Callable, ocr: Callable, sleep: Callable,
                 tried: list, want: str | None = None) -> Box | None:  # fmt: skip
    """图库认不出的卡挨个点开，读顶部卡名 / 角色名（同 idol_scan 扫描）；是目标就返回卡位。
    认得出的卡（图库里有，肯定不是目标）不点；点过的卡（描述子和 tried 里的很近）也不再点。
    want：目标的 card_key（目标本身在图库里有图时给，按名字找 / 按图没找到的兜底）——认出来是目标的格照样点开读名字核对。"""
    from hiro.produce.idol_scan import read_header

    for x, y in _tap_points():
        crop = img[max(0, y - CARD_H // 2) : y + CARD_H // 2, x - CARD_W // 2 : x + CARD_W // 2]
        if crop.shape[0] < MIN_H:
            continue
        known = idols.query(crop, threshold=KNOWN_SURE)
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
            logger.info("偶像 %s（图库没有）按名字认出：【%s】%s，在 (%d, %d)", "/".join(names), head["title"],
                        head["character"], x, y)  # fmt: skip
            return Box(x - CARD_W // 2, y - CARD_H // 2, x + CARD_W // 2, y + CARD_H // 2)
    return None


def find_on_page(img, skin_id: str) -> Box | None:
    """这一屏里 skin_id 那张卡的位置（整帧坐标）；没有 None。skin_id 带不带 skin- 都行（资料库和初星助手传的是不带的）。"""
    want = card_key(skin_id)
    _x0, y0, _w, h = box("Produce.BoxIdolOverviewIdols").xywh
    bottom = y0 + h
    best = None  # (距离, x, y, 高)：所有窗口里这张卡距离最小的（对得最齐的）
    for x in COLS:
        for y in range(y0 - 8, bottom - MIN_H, ROW_STEP):
            crop = img[y : min(y + CARD_H, bottom), x : x + CARD_W]
            if crop.shape[0] < MIN_H:
                continue
            hit = idols.query(crop, threshold=MATCH_THRESHOLD)
            if hit is not None and card_key(hit[0]) == want and (best is None or hit[1] < best[0]):
                best = (hit[1], x, y, crop.shape[0])
    if best is None:
        return None
    # 取最小的，不取第一个过线的：窗口一半盖着上一行时距离 10–12 也会过线，点它的中心就落到上一行别的卡上
    # （11-25 账号 3：Our Chant 在第 2 行，y=704 的窗口 11.8 先过线，点成了第 1 行的花海咲季；对齐的 y=800 是 4.0）
    d, x, y, hh = best
    logger.info("偶像 %s 在 (%d, %d)，距离 %.1f", skin_id, x, y, d)
    return Box(x, y, x + CARD_W, y + hh)


def locate(skin_id: str, *, shoot: Callable, swipe: Callable, sleep: Callable[[float], None] = _sleep,
           progress: Callable[[str], None] = lambda why: None, tap: Callable | None = None,
           ocr: Callable | None = None, by_name: bool = False) -> Box | None:  # fmt: skip
    """从当前画面开始逐页上滑找 skin_id；找到返回卡位（整帧坐标）。偶像一览打开时就在最上面（11-27 用户：原来每次先往下拉
    TOP_SWIPES 下回顶部，毫无必要），所以先不回顶；翻到底还没有，才回顶部再从头找一遍（万一打开时不在顶上）。
    翻到底 / 翻满 MAX_PAGES 页仍没有返回 None。swipe(x1, y1, x2, y2, duration)。
    图库里没有这张卡的图时（新卡），给了 tap(x, y) 和 ocr()（→ [(文字, (x1, y1, x2, y2))]）就把图库认不出的卡点开读名字。"""
    x0, y0, w, h = box("Produce.BoxIdolOverviewIdols").xywh
    cx, bottom = x0 + w // 2, y0 + h
    names = None
    if by_name and tap is not None and ocr is not None and (names := card_names(skin_id)) is not None:
        # 上一次按图选到的不是它（N141）：这次直接点开读名字
        logger.info("偶像 %s 按名字找（上一次按图选错了）：%s", skin_id, " / ".join(names))
    elif not has_image(skin_id):
        names = card_names(skin_id) if tap is not None and ocr is not None else None
        if names is None:
            logger.warning("偶像卡图库里没有 %s 的图，又没法按名字认（主数据没这张卡或没给点击 / OCR）", skin_id)
            return None
        logger.info("偶像卡图库里没有 %s 的图：图库认不出的卡挨个点开读名字（%s）", skin_id, " / ".join(names))
    tried: list = []

    def go_top() -> None:
        for _ in range(TOP_SWIPES):
            swipe(cx, y0 + 60, cx, bottom - 40, 0.4)
            sleep(0.5)
        sleep(0.8)

    def scan(first_page: int) -> tuple[Box | None, bool, int]:
        """往下翻着找：(卡位, 第一屏是不是就已经在底, 翻了几页)。"""
        last_sig = None
        for page in range(MAX_PAGES):
            img = shoot()
            if names is None and (hit := find_on_page(img, skin_id)) is not None:
                return hit, False, page
            if names is not None and tap is not None and ocr is not None:
                n0 = len(tried)
                if hit := tap_and_read(img, names, tap=tap, ocr=ocr, sleep=sleep, tried=tried, want=card_key(skin_id)):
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

    hit, _, pages = scan(0)
    if hit is not None:
        return hit
    if pages >= MAX_PAGES:
        logger.info("翻了 %d 页仍未找到 %s", MAX_PAGES, skin_id)
    else:
        # 第一次上滑画面就没变：可能只有一屏，也可能打开时就停在底部、上面还有卡（CodeRabbit #211），一样回顶再找一遍
        logger.info("翻到底没找到 %s：回到顶部再找一遍（打开时可能不在顶上）", skin_id)
        go_top()
        hit, _, pages2 = scan(pages)
        if hit is not None:
            return hit
        pages += pages2
    if names is None and tap is not None and ocr is not None and (names := card_names(skin_id)) is not None:
        # N134（12-01 Windows 账号 1）：一览里的卡面和图库对不上（换了衣装 / 特训后的卡面等），按图从头到尾都找不到；
        # 库存里明明有这张卡。再从头点开读名字找一遍
        logger.info("偶像 %s 按图没找到：回顶部，点开读名字再找一遍（%s）", skin_id, " / ".join(names))
        go_top()
        hit, _, _ = scan(pages)
    if hit is None:
        logger.info("偶像列表从头翻到底仍未找到 %s", skin_id)
    return hit
