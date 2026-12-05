"""日程表覆盖层（スケジュール / 育成目標 / 編成）：DMM dmm2 过渡页点 (12,12) 落进左上「選抜試験Nまで」框把它打开，
白色时间轴又被当成底部消息气泡、继续点 (12,12)，3 分钟停机。认出来点底部 ✕。"""

from pathlib import Path

from hiro.vision import quick

import cv2
import numpy as np
import pytest

FIX = Path(__file__).parent / "fixtures/schedule-overlay-dmm2.png"


@pytest.mark.skipif(not FIX.exists(), reason="需要实机截图 tests/fixtures/schedule-overlay-dmm2.png")
def test_schedule_overlay_closes_with_x():
    r = quick.quick_page(cv2.imread(str(FIX)))
    assert r["page"] == "TRANSITION" and r["fields"]["kind"] == "schedule" and tuple(r["tap"]) == quick.SCHEDULE_CLOSE


def test_schedule_needs_bar_and_button():
    hsv = np.zeros((1280, 720, 3), np.uint8)
    y1, y2 = quick.SCHEDULE_BAR_Y
    hsv[y1:y2, 20:700] = (92, 200, 220)  # 整条青色标签栏
    assert not quick._schedule_overlay(hsv)  # 没有 ✕ 圆钮
    x1, cy1, x2, cy2 = quick.SCHEDULE_CLOSE_BOX
    hsv[cy1:cy2, x1:x2] = (0, 0, 250)
    assert quick._schedule_overlay(hsv)
    hsv[y1:y2, 20:700] = (8, 200, 230)  # H.I.F 橙红栏也算（颜色关不看色相）
    assert quick._schedule_overlay(hsv)
    hsv[y1:y2, 20:700] = 0
    hsv[y1:y2, 230:490] = (8, 200, 230)  # 只有按钮那么宽的色块（「次へ」之类）不算
    assert not quick._schedule_overlay(hsv)


def _schedule_like(hue: int) -> np.ndarray:
    """合成日程表底部：整条饱和色标签栏（hue 任意）+ 下方白色 ✕ 圆钮。"""
    hsv = np.zeros((1280, 720, 3), np.uint8)
    y1, y2 = quick.SCHEDULE_BAR_Y
    hsv[y1:y2, 20:700] = (hue, 200, 230)
    x1, cy1, x2, cy2 = quick.SCHEDULE_CLOSE_BOX
    hsv[cy1:cy2, x1:x2] = (0, 0, 250)
    return cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)


@pytest.mark.parametrize("hue", [92, 8])  # 青（初）/ 橙红（H.I.F，12-02 千奈 H.I.F：橙红栏认不出，181 秒停机）
# OCR 会读错字（DMM 小窗口「編成」读成「錦成」）：标签字样按容错匹配
@pytest.mark.parametrize("text", ["スケジュール育成目標編成", "スケジユール育戍目標錦成"])
def test_schedule_overlay_any_bar_colour_confirmed_by_text(monkeypatch, hue, text):
    monkeypatch.setattr(quick, "day_countdown", lambda img: None)  # 合成图不走读字
    img = _schedule_like(hue)
    monkeypatch.setattr(quick, "_bar_texts", lambda img: text, raising=False)
    r = quick.quick_page(img)
    assert r is not None and r["page"] == "TRANSITION" and r["fields"]["kind"] == "schedule"
    assert tuple(r["tap"]) == quick.SCHEDULE_CLOSE


def test_schedule_overlay_needs_tab_text(monkeypatch):
    """颜色像但标签栏读不出「スケジュール / 育成目標」（彩色按钮条之类）：不算，不点 ✕ 那块。"""
    monkeypatch.setattr(quick, "day_countdown", lambda img: None)
    monkeypatch.setattr(quick, "_bar_texts", lambda img: "次へ", raising=False)
    r = quick.quick_page(_schedule_like(8))
    assert r is None or r["fields"].get("kind") != "schedule"
