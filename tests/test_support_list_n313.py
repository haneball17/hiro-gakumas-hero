"""N313（12-10 三台设备扫描专项）：支援卡列表的突破数，MuMu / Air 偶尔少数 1 个或读不出。
真值（Air 列表帧肉眼）：1-0004 突破 4、2-0003 4、2-0010 4、2-0020 3、2-0033 3、2-0054 0。
根因：等级是一位数却没认出时，突破标记的采样点整排右移 19 px，最后一个只采到标记边缘（亮像素占比约 0.3），数成 3。
现在 4 个位置有分不清亮暗的，就按另一种位数再读一次，那边分得清就用那边。改前改后全量 91 帧 727 格：13 处翻转全是错 → 对。"""

from pathlib import Path

from hiro.vision import support_screens as ss

import pytest

FIX = Path(__file__).with_name("fixtures") / "support"


def test_strong_lit_beats_all_dark_and_misaligned():
    """两种位数都分得清又不一致：亮标记全 ≥ BREAK_LIT_STRONG 的读法优先；都不够亮时取误差小的。"""
    assert ss._mark_error([0.86, 0.86, 0.0, 0.0]) < ss._mark_error([0.43, 0.56, 0.58, 0.01])


def test_clean_count():
    assert ss._clean_count([0.9, 0.88, 0.86, 0.85]) == 4
    assert ss._clean_count([0.9, 0.88, 0.86, 0.05]) == 3
    assert ss._clean_count([0.02, 0.01, 0.0, 0.03]) == 0
    assert ss._clean_count([0.66, 0.61, 0.64, 0.3]) is None  # 第 4 个采到边缘：分不清，不硬数
    assert ss._clean_count([0.9, 0.05, 0.9, 0.05]) is None  # 亮的不连续


def _tile(name: str, idx: int) -> dict:
    p = FIX / name
    if not p.exists():
        pytest.skip(f"需要实机截图 support/{name}")
    import cv2

    img = cv2.imread(str(p))
    if img.shape[:2] != (1280, 720):
        img = cv2.resize(img, (720, 1280))
    r = ss.read_support_list(img)
    assert r is not None
    return r["cards"][idx]


@pytest.mark.parametrize(
    ("name", "idx", "card", "breaks"),
    [
        ("list-mac-n313-1-0004.jpg", 9, "s_card-1-0004", 4),  # Air：一位数没认出，原来 3
        ("list-mac-n313-1-0004.jpg", 0, None, 3),  # 同帧另一张（认不出卡号），原来 2
        ("list-mac-n313-3-0004.jpg", 1, "s_card-3-0004", 2),  # Lv50 两位数，原来读不出
        ("list-mumu-n313-2-0056.jpg", 8, "s_card-2-0056", 0),  # MuMu，原来读不出
        ("list-mumu-n313-four.jpg", 2, None, 4),  # MuMu，原来 3
        # v2（12-13 MuMu 2-0003 偶发 3）：一位数没认出时两位数位置「干净地」少 1（前三格采到边缘 0.53–0.68）
        ("list-mumu-n313v2-3-0067.jpg", 6, "s_card-3-0067", 4),  # 原来 3
        ("list-mumu-n313v2-3-0067.jpg", 5, "s_card-3-0061", 3),  # 原来 2
        ("list-mac-n313-3-0004.jpg", 2, "s_card-3-0017", 2),  # Lv50 读成「5」，原来 3
        ("list-mumu-n313v2-one-lit.jpg", 0, None, 1),  # 只亮 1 个：全暗的读法误差更小，不能压过对准的亮标记
    ],
)
def test_real_frames(name, idx, card, breaks):
    t = _tile(name, idx)
    assert t["support_card_id"] == card and t["breaks"] == breaks
