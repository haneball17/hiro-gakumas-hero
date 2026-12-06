"""N198（12-03 Mac 第 45 张【カワイイ♡はじめました】藤田ことね N.I.A MASTER）：N.I.A 考试顶部的 6 人名次条也有橙色 1st / 2nd / 3rd
徽章，is_finals_strip（H.I.F 本战 3 人条）判成 True，read_ranking 走本战读法：自己分数读成 34 → 43,830 卡死（实际 400 / 1,189）。
6 人条右边（4th–6th）有 NPC 卡的黄绿底，本战 3 人条那里没有卡：有黄绿底就不是本战条。"""

from pathlib import Path

import pytest

FIX = Path(__file__).parent / "fixtures"


def _img(rel):
    import cv2

    p = FIX / rel
    if not p.exists():
        pytest.skip(f"需要实机截图 tests/fixtures/{rel}")
    return cv2.imread(str(p))


@pytest.mark.parametrize(("rel", "rank", "score"), [
    ("nia/exam-rank3-divider-after-2nd-finals-badge-mac-20261203.jpg", 3, 400),
    ("nia/exam-rank3-score111-finals-badge-mac-20261203.jpg", 3, 111),
])  # fmt: skip
def test_nia_six_strip_is_not_finals(rel, rank, score):
    from hiro.vision import hif

    img = _img(rel)
    assert not hif.is_finals_strip(img)
    r = hif.read_ranking(img)
    assert r["my_rank_index"] == rank and r["my_score"] == score


@pytest.mark.parametrize("rel", [
    "finals/exam-r1-t8.jpg", "finals/exam-r2-t12.jpg", "finals/exam-r2seg-00143.jpg", "finals/hud-score-main9-00198.jpg",
    "finals/score-overhang-gkms4-196.jpg", "finals/badge-6digit-main8-00155.jpg",
    # 亮色舞台（黄绿灯光）的本战帧：按黄绿比例判时会被误当成 6 人条（PR #351 审查）
    "dmm/maindmm1m-20261110-205150-r3-00074.jpg", "drink_timing/g25-r1-play-anim.jpg",
])  # fmt: skip
def test_finals_frames_still_finals(rel):
    from hiro.vision import hif

    assert hif.is_finals_strip(_img(rel))


DS = Path.home() / "github" / "hiro-ocr-dataset"


@pytest.mark.parametrize("rel", [
    "hard/dmm-maindmmt1-20261112-103317-00154.jpg", "hard/dmm-mainverify2-20261117-110813-00368.jpg",
    "hard/mac-hif-mac-p15-main-00939.jpg",
])  # fmt: skip
def test_bright_stage_finals_from_ocr_dataset(rel):
    """OCR 测试集里亮色舞台的 H.I.F 本战帧仍是本战条（没有这个数据集就跳过）。"""
    from hiro.vision import hif

    import cv2

    p = DS / rel
    if not p.exists():
        pytest.skip(f"需要 hiro-ocr-dataset/{rel}")
    img = cv2.imread(str(p))
    if img.shape[:2] != (1280, 720):
        img = cv2.resize(img, (720, 1280))
    assert hif.is_finals_strip(img)


def test_full_dark_right_is_not_six_strip():
    """右边整片发黑（暂停 / 转场）是一整段深色，不算 6 人条的竖条。"""
    from hiro.vision import hif

    import numpy as np

    img = np.full((1280, 720, 3), 200, np.uint8)
    img[:, 480:] = 10
    assert not hif.six_strip_right(img)
