"""编成页 5 格是不是都是空格（深灰底 + 白「＋」）：像素判，不做 OCR（12-09 一键全收集提速：空编成原来要连读 4 次整屏 OCR）。"""

import os
from pathlib import Path

from hiro.vision import support_screens as ss

import cv2
import pytest

FIX = Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures")) / "formation_menu"


def frame(name):
    p = FIX / name
    if not p.exists():
        pytest.skip(f"需要实机截图 formation_menu/{name}")
    return cv2.resize(cv2.imread(str(p)), (720, 1280))


@pytest.mark.parametrize("name", ["hajime-support13.jpg", "hajime-support8.jpg", "hif-support20.jpg"])
def test_empty_support_set_by_pixels(name):
    assert ss.formation_tiles_empty(frame(name))


@pytest.mark.parametrize("name", ["hajime-support1.jpg", "hajime-support7.jpg"])
def test_filled_support_set_is_not_empty(name):
    assert not ss.formation_tiles_empty(frame(name))


def test_one_card_among_empties_is_not_empty():
    """只有一格有卡（其余 4 格「＋」）：不是空编成。每一格都换过一遍。"""
    empty, full = frame("hajime-support13.jpg"), frame("hajime-support1.jpg")
    for x, y in ss.FORMATION_TILES:
        img = empty.copy()
        img[y : y + 118, x : x + ss.TILE_W] = full[y : y + 118, x : x + ss.TILE_W]
        assert not ss.formation_tiles_empty(img)


def test_blank_or_black_frame_is_not_empty():
    """黑帧 / 读不到画面（锁屏、DMM 偶发黑帧）没有「＋」：不能当空编成。"""
    import numpy as np

    assert not ss.formation_tiles_empty(np.zeros((1280, 720, 3), np.uint8))
    assert not ss.formation_tiles_empty(np.full((1280, 720, 3), 255, np.uint8))
