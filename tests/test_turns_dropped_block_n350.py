"""N350（12-15 Windows DMM N.I.A PRO 1d2f 最終 T3）：出牌特效的浅色楔形粘在剩余回合「10」的「0」顶上，
「0」那块比「1」高 1.26 倍，align 按行对齐（ALIGN_H 上限 1.25）把它当背景丢掉，只剩「1」、字体比对 0.9 有把握，
不退 ddddocr：剩余回合读成 1 → turn 12/12，那一拍决策按最后一回合出了クライマックス+（点击没被接收）。
现在：被 align 丢掉、底边和这串数字对齐、高度像一个字、紧挨着这串的块，算「可能漏了字」，整串不确定，交 ddddocr。"""

import os
from pathlib import Path

from hiro.vision import digits, hif

import cv2
import pytest

FIX = Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures")) / "exam_turns_occluded"


def _img(name):
    p = FIX / f"{name}.jpg"
    if not p.exists():
        pytest.skip(f"需要实机截图 exam_turns_occluded/{p.name}")
    img = cv2.imread(str(p))
    assert img is not None, p
    return img if img.shape[:2] == (1280, 720) else cv2.resize(img, (720, 1280))


def test_wedge_on_zero_not_read_as_one():
    img = _img("nia-final-1d2f-02533")
    text, uncertain = digits.read_text(img, hif.BOX_TURNS, align=True)
    assert not (text == "1" and not uncertain)  # 原来：「1」且有把握
    assert digits.read_number(img, hif.BOX_TURNS, align=True) in (10, None)


@pytest.mark.parametrize(
    "name", ["nia-final-1d2f-02531", "nia-final-1d2f-02532", "nia-final-1d2f-02534", "nia-final-1d2f-02537"]
)
def test_neighbor_frames_still_read_ten(name):
    img = _img(name)
    assert digits.read_number(img, hif.BOX_TURNS, align=True) == 10


# 合成连通域 (id, x, y, w, h)：这串数字「1」在 x 40–60、y 100–150（字高 50）
ONE = (1, 40, 100, 20, 50)


@pytest.mark.synthetic
def test_dropped_glyph_with_effect_on_top_counts_as_missing():
    """「0」粘了顶上的特效：高 63（1.26 倍）、底边和「1」对齐、紧挨在右边。"""
    assert digits._dropped_neighbor([(2, 64, 87, 30, 63)], [ONE]) is True


@pytest.mark.synthetic
def test_dropped_background_off_row_ignored():
    """浅色地面 / 元气角标底边：不在这一行（底边差得远）、或离这串很远、或太高，不算漏字。"""
    assert digits._dropped_neighbor([(2, 64, 160, 30, 50)], [ONE]) is False  # 底边低了 60
    assert digits._dropped_neighbor([(2, 200, 100, 30, 50)], [ONE]) is False  # 离得远
    assert digits._dropped_neighbor([(2, 64, 40, 30, 110)], [ONE]) is False  # 高 2.2 倍
    assert digits._dropped_neighbor([], [ONE]) is False
