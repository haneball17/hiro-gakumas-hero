"""公开课卡的体力消耗：SIMD 把 Vo 卡左上角的 SP 徽章读成「3」（action/00160：x 103，卡中心 173），它在卡宽内、又排在
真正的「-8」（x 227）前面，原来被当成消耗。消耗只在卡中心右侧（爱心右边）找。替身 OCR，不靠截图，CI 上也跑。"""

from hiro.vision import action

import numpy as np


def test_sp_badge_left_of_card_not_taken_as_cost(monkeypatch):
    y0 = action.BUTTON_BAND[0]
    # 框坐标照 00160 的 SIMD 实测，换成按钮带内的相对 y
    fake = [
        ("3", (74, 911 - y0, 132, 969 - y0)),
        ("-8", (213, 928 - y0, 241, 952 - y0)),
        ("-8", (396, 927 - y0, 429, 952 - y0)),
        ("-8", (586, 928 - y0, 614, 951 - y0)),
        ("Vo.公開レッスン", (89, 1082 - y0, 257, 1104 - y0)),
        ("Da.公開レッスン", (275, 1082 - y0, 443, 1105 - y0)),
        ("Vi.公開レッスン", (462, 1080 - y0, 629, 1106 - y0)),
    ]
    monkeypatch.setattr(action, "ocr_boxes", lambda img, *a, **k: [(t, 1.0, b) for t, b in fake])
    monkeypatch.setattr(action, "ocr_engine", lambda: "vision")  # 不走爱心像素核对（替身图上没有爱心）
    monkeypatch.setattr(action, "_sp_badges", lambda img: [])
    opts = action._options(np.zeros((1280, 720, 3), np.uint8))
    assert [(o.kind, o.attr, o.hp_cost) for o in opts] == [
        ("open_lesson", "vo", 8),
        ("open_lesson", "da", 8),
        ("open_lesson", "vi", 8),
    ]
