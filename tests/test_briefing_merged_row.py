"""考前说明页：SIMD 把一行的属性值、「>>」和倍率连成一个框（「568>>1413%」，briefing-1 / -2、dmm qualifydmm1 00252 / 00468），
原来属性值只认 x<230 的单独数字框，三项全给 None。替身框，不靠截图和 OCR 引擎，CI 上也跑。"""

from hiro.vision import pages

import numpy as np


def _brief(rows):
    boxes = [("選抜試験1突破ライン", (100, 600, 400, 630)), ("合格条件", (100, 560, 300, 590))]
    boxes += [(t, b) for t, b in rows]
    return pages.read_exam_briefing(np.zeros((1280, 720, 3), np.uint8), boxes)


def test_merged_value_and_multiplier_box_gives_params():
    # 框坐标照 briefing-1 SIMD 实测
    r = _brief(
        [
            ("568>>1413%", (107, 918, 456, 970)),
            ("县", (78, 927, 106, 961)),
            ("559>>1247%", (108, 1003, 453, 1046)),
            ("528>>1085%", (104, 1077, 453, 1128)),
        ]
    )
    assert r["params"] == {"Vo": 568, "Da": 559, "Vi": 528}


def test_separate_value_box_still_wins():
    """单独的属性值框照旧优先（Vision / RapidOCR 的读法），合框只在没有单独框时才用。"""
    r = _brief([("568", (110, 925, 170, 960)), ("999>>1413%", (107, 918, 456, 970))])
    assert r["params"]["Vo"] == 568


def test_merged_box_right_of_value_column_ignored():
    """从倍率列起的框（x≥230）不当属性值：「21247% ◎」这类只是倍率。"""
    r = _brief([("12>>1247%", (235, 1003, 453, 1046))])
    assert r["params"]["Da"] is None


def test_icon_read_as_number_not_taken():
    """SIMD 把 Vi 的属性图标单独读成「82」（框 x 79–106，q17-121），同一行的真值在合框「306>>447%」里：取 306。"""
    r = _brief([("306>>447%", (106, 1075, 438, 1131)), ("82", (79, 1089, 106, 1116))])
    assert r["params"]["Vi"] == 306
