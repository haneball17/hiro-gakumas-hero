"""考试里的「技能卡移动」选卡页（N280，12-07 N.I.A 初星黒酢：「山札か捨札にあるスキルカードを選択し、手札に移動」）。

和培育的删卡页（SKILL_CARD_REMOVAL）同一个布局：左上白色标题气泡、详情栏、卡格、底部橙色按钮；区别只在文字：
移动页标题和按钮都是「移動」，删卡页是「削除」。签名判页（hiro.vision.signature）分不出这两页，所以单独读标题。
像素预检（白色标题气泡）先挡掉绝大多数考试帧，过了才 OCR 两小条（rapidocr 约 0.15 s）。"""

from __future__ import annotations

import re

import cv2
import numpy as np
from cv2.typing import MatLike

TITLE_BAND = (0, 25, 360, 90)  # 左上标题气泡（x1, y1, x2, y2）：「✦ 移動」/「山札の一番上へ移動」
BUTTON_BAND = (220, 1110, 640, 1210)  # 底部按钮「✔ 移動」（居中 (360,1158) 或带キャンセル时右置 (522,1158)）
FOOTER_BAND = (140, 1100, 660, 1220)  # 底部完整栏（含左侧「キャンセル」与「0/3」张数配额）
BUBBLE_BOX = (100, 42, 260, 72)  # 气泡中部区域
BUBBLE_TOP_BOX = (
    40,
    32,
    280,
    42,
)  # 气泡上沿留白（长标题如「山札の一番上へ移動」占满中部时上沿仍 >0.90 浅色，考试/课程帧 <0.35）
BUBBLE_MIN = 0.60
BUBBLE_TOP_MIN = 0.78
MOVE = "移動"


def _light_ratio(img: MatLike, box: tuple[int, int, int, int]) -> float:
    x1, y1, x2, y2 = box
    hsv = cv2.cvtColor(img[y1:y2, x1:x2], cv2.COLOR_BGR2HSV)
    light = (hsv[:, :, 1] < 40) & (hsv[:, :, 2] > 215)
    return float(np.mean(light))


def bubble(img: MatLike) -> bool:
    """左上是浅色标题气泡（约 0.1 ms）。考试帧这里是名次条 / 分数，过不了。"""
    if not isinstance(img, np.ndarray) or img.ndim != 3 or img.shape[0] < 1280 * 0.9 or img.shape[0] < img.shape[1]:
        return False
    return _light_ratio(img, BUBBLE_BOX) >= BUBBLE_MIN or _light_ratio(img, BUBBLE_TOP_BOX) >= BUBBLE_TOP_MIN


def _band_text(img: MatLike, band: tuple[int, int, int, int]) -> str:
    from hiro.vision.ocr import ocr_boxes

    x1, y1, x2, y2 = band
    return "".join(t for t, _, _ in ocr_boxes(img[y1:y2, x1:x2]))


def title(img: MatLike) -> str | None:
    """标题气泡里的字（没有气泡 None）。"""
    return _band_text(img, TITLE_BAND) if bubble(img) else None


def is_card_move(img: MatLike) -> bool:
    """技能卡移动页：标题和底部按钮都读到「移動」。删卡页（「削除」）、强化页不算。"""
    t = title(img)
    if not t or MOVE not in t:
        return False
    return MOVE in _band_text(img, BUTTON_BAND)


# ---------------------------------------------------------------- 移到哪里：看触发它的卡 / 饮料的效果
# 主数据效果 id：e_effect-exam_card_move-p_card_search-<从哪里 / 条件…>-<到哪里>-select-<最少>_<最多>
# （初星黒酢：…-deck_grave-hand-select-1_1）。只认要玩家选的（select），随机移动不出这一页。
MOVE_RE = re.compile(r"exam_card_move-p_card_search-([\w-]*?)-select-(\d+)_(\d+)")
DEST = {"hand": "hand", "hold": "hold", "deck_first": "deck_top", "grave": "grave", "lost": "lost"}
TEXT_DEST = (
    ("手札に移動", "hand"),
    ("保留に移動", "hold"),
    ("山札の一番上に移動", "deck_top"),
    ("山札のランダムな位置に移動", "deck_top"),
    ("捨札に移動", "grave"),
    ("除外に移動", "lost"),
    ("除外", "lost"),
)
TITLE_DEST = (
    ("手札へ移動", "hand"),
    ("保留へ移動", "hold"),
    ("山札の一番上へ移動", "deck_top"),
    ("ランダムな位置へ移動", "deck_top"),
    ("山札へ移動", "deck_top"),
    ("捨札へ移動", "grave"),
    ("除外へ移動", "lost"),
)


def footer_meta(img: MatLike) -> tuple[bool, int | None]:
    """读取移动页底部栏是否有『キャンセル』（可选 0..N 移动，如 TOPS計画表 / ミニホワイトボード）以及『0/N』配额上限。"""
    txt = _band_text(img, FOOTER_BAND).replace(" ", "")
    can_cancel = "キャンセル" in txt
    m = re.search(r"(\d+)/(\d+)", txt)
    quota = int(m.group(2)) if m else None
    return can_cancel, quota


def footer_selected_count(img: MatLike) -> int | None:
    """读取多选移动页底部『k/N』（如『0/3』→ 0，再タップ勾选后『1/3』→ 1）中的已勾选张数 k。"""
    txt = _band_text(img, FOOTER_BAND).replace(" ", "")
    m = re.search(r"(\d+)/(\d+)", txt)
    return int(m.group(1)) if m else None


def spec_from_title(title_text: str | None) -> tuple[str | None, int] | None:
    """移动页左上标题气泡（「手札へ移動」等，如 TOPS 龍の置物（紫）触发）→ (目的地, 张数)。"""
    if not title_text:
        return None
    clean = title_text.replace(" ", "")
    for key, dest in TITLE_DEST:
        if key in clean:
            m = re.search(r"(\d+)枚", clean)
            return dest, int(m.group(1)) if m else 1
    return None


def spec_from_effects(effect_ids) -> tuple[str | None, int] | None:
    """效果 id 里第一个「选卡移动」→ (目的地, 张数上限)；没有选卡移动 None。目的地认不出时 (None, n)。"""
    for eid in effect_ids or ():
        m = MOVE_RE.search(str(eid))
        if m is None:
            continue
        toks = m.group(1).split("-")
        dest = next((DEST[t] for t in reversed(toks) if t in DEST), None)
        return dest, max(1, int(m.group(3)))
    return None


def spec_from_text(text: str | None) -> tuple[str | None, int] | None:
    """效果说明文字（「…を選択し、手札に移動」）→ (目的地, 张数)；效果 id 读不到时的退路。"""
    if not text or "選択" not in text:
        return None
    for key, dest in TEXT_DEST:
        if key in text:
            m = re.search(r"(\d+)枚", text)
            return dest, int(m.group(1)) if m else 1
    return None


def tops_alpha_pair(img: MatLike) -> list[tuple[int, int]] | None:
    """Run27 S5 完成度α+ 触发的选择页，仅处理两张同质适应力。"""
    if title(img) != "選択" or footer_meta(img) != (True, 2) or footer_selected_count(img) != 0:
        return None
    from hiro.vision.deck import REMOVAL_GRID, read_card_dialog

    cards = read_card_dialog(img, REMOVAL_GRID, geometry="dialog")["cards"]
    if len(cards) != 2 or any(c.get("dimmed") or c.get("card_id") != "p_card-01-ref-1_099" for c in cards):
        return None
    centers = [tuple(c["center"]) for c in cards]
    return centers if len(set(centers)) == 2 else None
