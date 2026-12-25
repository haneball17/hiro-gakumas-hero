"""12-08 Windows DMM H.I.F 本战续跑 5b49：首页「思ひ出衣装」活动介绍横幅（只有底部白色圆钮 ✕，没有「〜へ」导航按钮）。
OCR 把 ✕ 读成文字框「×」：pages.event_dialogue 把横幅判成台词（commu），续跑当成已在培育内进主循环；LLM 兜底认出是介绍覆盖层，
tap_close 却因为「(360, 1195) 处有文字框「×」」被拦，181 s 停机。实机帧真跑 OCR。"""

from pathlib import Path

from hiro.loop import rescue
from hiro.vision import pages

import pytest

FIX = Path(__file__).parent / "fixtures" / "date_change"
FRAME = "banner-event-intro-dmm-20261208.jpg"


def _frame():
    import cv2

    p = FIX / FRAME
    if not p.exists():
        pytest.skip(f"私有实机帧 {FRAME} 不在")
    return cv2.imread(str(p))


def _ocr(img):
    from hiro.produce.ops import ocr_boxes

    return ocr_boxes(img)


def test_real_banner_not_event_dialogue():
    img = _frame()
    boxes = _ocr(img)
    assert pages.close_glyph_box(boxes)
    assert pages.event_dialogue([(t, b) for t, _, b in boxes]) is None


def test_real_banner_tap_close_allowed():
    img = _frame()
    boxes = _ocr(img)
    act, why = rescue.check({"action": "tap_close"}, boxes)
    assert act["action"] == "tap_close" and why is None
    assert rescue.close_face(img, rescue.CLOSE_TAP)


@pytest.mark.parametrize("text, box, hit", [
    ("×", (346, 1174, 374, 1201), True),
    ("X", (348, 1176, 372, 1200), True),
    ("×", (100, 1174, 128, 1201), False),  # 不在底部中间
    ("決定", (300, 1170, 420, 1210), False),  # 文字按钮
    ("×", (300, 1150, 420, 1230), False),  # 框太大（不是单个图标）
])  # fmt: skip
def test_close_glyph_box_rules(text, box, hit):
    assert pages.close_glyph_box([(text, 0.9, box)]) is hit


def test_text_button_at_close_still_blocks_tap_close():
    boxes = [("次へ", 0.99, (300, 1170, 420, 1215))]
    act, why = rescue.check({"action": "tap_close"}, boxes)
    assert act["action"] == "stop" and "文字框" in why
