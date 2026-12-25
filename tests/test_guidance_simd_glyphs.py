"""特別指導（定制）页的 SIMD 读法（q10 实测框）：卡名右边的小图标读成「4」「金」拼进卡名、价格前的 P 图标和数字连成「P40」、
定制项名末尾的「+」单独成框读成「十」。替身框，不靠截图。"""

from hiro.vision import customize

import numpy as np
import pytest

IMG = np.zeros((1280, 720, 3), np.uint8)
# q10-done2 的 SIMD 实测框（菜单部分）
MENU = [("カスタマイズメニュー", (254, 758, 463, 781)), ("元気分パラメータ", (275, 813, 440, 837)),
        ("やる気コスト値", (49, 821, 228, 849)), ("好印象追加", (515, 821, 642, 849)), ("十", (352, 840, 367, 853)),
        ("P40", (72, 869, 164, 895)), ("P70", (508, 869, 602, 895)), ("70", (346, 870, 383, 893)), ("P", (294, 874, 316, 891)),
        ("カスタマイズ上限", (54, 893, 223, 917)), ("カスタマイズ上限", (275, 893, 442, 917)), ("カスタマイズ上限", (492, 893, 662, 917))]  # fmt: skip


def test_menu_price_with_p_icon_glyph_and_plus_read_as_ju():
    m = customize.read_menu(IMG, MENU)
    assert [(i["name"], i["price"], i["maxed"]) for i in m["items"]] == [
        ("やる気コスト値", 40, True),
        ("元気分パラメータ+", 70, True),
        ("好印象追加", 70, True),
    ]


@pytest.mark.master
@pytest.mark.parametrize("glyph", ["4", "金"])
def test_detail_name_ignores_small_icon_box(glyph):
    """卡名框高 32；右边小图标框高 11（x 652），不拼进卡名。"""
    boxes = [
        ("きらきら紙吹雪+", (193, 168, 409, 200)),
        (glyph, (652, 204, 662, 215)),
        ("一覧に戻る", (300, 1150, 420, 1180)),
    ]
    sel = customize.read_special_guidance(IMG, boxes + MENU)["selected_card"]
    assert sel is not None and sel["name"] == "きらきら紙吹雪" and sel["upgrade"] == 1
