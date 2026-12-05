"""N174（12-03 Windows 第 13 / 17 张 N.I.A 最终试镜）：选档页点开第 4 档（FINALE）后，「オーディション開始」压在 FINALE 字样上，
SIMD 读成「オイNAイ開始」，认不出展开（要「…ション開始」）→ 整页认不出，被 N.I.A 采样点 (12,12) 收起，再点开……
第 17 张转了 34 分钟（652 次「选第 4 档」）。展开键只认「開始」结尾、紧挨在某档标签上方的字（不是「営業開始」）。"""

from pathlib import Path

from hiro.vision import nia

import numpy as np
import pytest

TIERS = [("57,000以上", (300, 755, 460, 777)), ("40,000以上", (300, 870, 460, 892)),
         ("28,000以上", (300, 987, 460, 1009)), ("条件なし", (300, 1103, 420, 1125))]  # fmt: skip


@pytest.mark.parametrize("start", ["オイNAイ開始", "カディシヨン開始", "オーディション開始"])
def test_expanded_finale_start_read_variants(start):
    texts = [("最終", (40, 90, 80, 110)), *TIERS, (start, (240, 705, 480, 730))]
    f = nia.read_audition_select(texts, np.zeros((1280, 720, 3), np.uint8))
    assert f is not None and f["expanded"] and f["chosen_need"] == 57000 and f["start"][1] == 717


def test_start_far_from_labels_not_taken():
    """「開始」不在任何档位标签正上方（比如别处的说明文字）：不当成展开键。"""
    texts = [("オーディションを選択してください", (150, 560, 570, 590)), *TIERS, ("開始", (300, 300, 360, 320))]
    f = nia.read_audition_select(texts, np.zeros((1280, 720, 3), np.uint8))
    assert f is not None and not f["expanded"]


def test_sales_start_not_audition():
    """営業页的「営業開始」：不当成试镜选档的展开键。"""
    texts = [*TIERS[:1], ("営業開始", (240, 705, 480, 730))]
    f = nia.read_audition_select(texts, np.zeros((1280, 720, 3), np.uint8))
    assert f is None or not f["expanded"]


def test_real_frame_finale_expanded():
    """实机帧（Windows 12-03 07:57:29，FINALE 档展开）：整帧 OCR 后认出展开、选中的是 57,000 那档。"""
    path = Path(__file__).parent / "fixtures" / "nia" / "audition-finale-expanded-win-20261203.jpg"
    if not path.exists():
        pytest.skip(f"需要实机截图 {path}")
    from hiro.vision.ocr import screen_texts

    import cv2

    img = cv2.imread(str(path))
    f = nia.read_audition_select(screen_texts(img), img)
    assert f is not None and f["expanded"] and f["chosen_need"] == 57000
