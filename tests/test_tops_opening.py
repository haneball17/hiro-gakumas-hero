"""开局确认页读取回归。真实首屏与模拟滚动分开验证。"""

import os
from pathlib import Path

from hiro.vision import tops_opening as opening

import cv2
import numpy as np
import pytest

SHOTS = Path(os.getenv("HIRO_TOPS_SHOTS", Path(__file__).parent / "fixtures/tops/shots"))


@pytest.fixture
def top():
    shot = SHOTS / "03213.png"
    if not shot.is_file():
        pytest.skip("无 TOPS 开局截图")
    return cv2.imread(str(shot))


def test_initial_items_and_visible_cards(top):
    assert [item[0] for item in opening.read_items(top)] == [
        "pitem_01-3-313-0",
        "pitem_00-3-059-0",
        "pitem_01-3-056-0",
    ]
    assert [(card["id"], card["upgrade"]) for card in opening.read_cards(top, 570)] == [
        ("p_card-01-ido-3_215", 1),
        ("p_card-00-sup-3_152", 0),
        ("p_card-01-act-1_074", 0),
        ("p_card-01-act-3_029", 1),
    ]


def test_scrolled_rows_and_unknown_cell(top):
    # 用同一张截图的两张已知卡构造第二行，验证滚动拼接及重复卡，不声称读到实机隐藏卡。
    bottom = top.copy()
    bottom[400:587] = top[442:629]
    bottom[565:631, 405:680] = (118, 117, 70)
    bottom[565:631, 405:540] = top[537:603, 405:540]
    cards, items = opening.read_opening(top, bottom, 6)
    assert len(items) == 3 and len(cards) == 6 and cards[4:] == cards[:2]
    bottom[570:623, 475:538] = np.random.default_rng(42).integers(0, 255, (53, 63, 3), dtype=np.uint8)
    with pytest.raises(opening.UnreadableOpening):
        opening.read_opening(top, bottom, 6)


def test_no_scroll_rejected():
    img = np.random.default_rng(1).integers(0, 255, (1280, 720, 3), dtype=np.uint8)
    with pytest.raises(opening.UnreadableOpening):
        opening.read_opening(img, img, 6)


def test_saki_real_scroll():
    from hiro.vision.tops import tops_classify

    folder = SHOTS.parent / "mba"
    before, after = folder / "saki-top.jpg", folder / "saki-bottom.png"
    if not before.exists() or not after.exists():
        pytest.skip("无花海咲季实机滚动前后截图")
    top = cv2.imread(str(before))
    hit = tops_classify(top)
    assert hit.name == "TOPS_PREP_3"
    assert hit.fields["idol_id"] == "i_card-hski-3-008"
    assert hit.fields["max_hp"] == 35
    assert hit.fields["bonus_pct"] == [224.9, 274.9, 315.5]
    cards, items = opening.read_opening(top, cv2.imread(str(after)), 6)
    assert [c["name"] for c in cards] == [
        "これまでもこれからも",
        "紅葉ランニング",
        "ペース配分",
        "演出計画",
        "静かな意志",
        "天賦の才",
    ]
    assert [key for key, _ in items] == ["pitem_01-3-069-0", "pitem_01-3-322-0", "pitem_00-3-119-0"]
