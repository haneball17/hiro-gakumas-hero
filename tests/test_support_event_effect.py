"""N138（12-01 随机偶像探索）：培育里「サポートイベント効果」通知框（効果による影響がないため、イベント効果は発揮されませんでした。/ OK）
没有处理器，一天里 6 次都靠 LLM 兜底点 OK。中断层认出就点「OK」。"""

import os
from pathlib import Path

from hiro.runtime import interrupts

import pytest
from test_runtime import T, frame, runtime  # 同目录（pytest 把测试目录放进 sys.path）

DLG = {"kind": "other", "title": "サポートイベント効果", "danger": False, "y": 940}


def test_taps_ok():
    rt, _ = runtime([frame()])
    f = frame([T("サポートイベント効果", 220, 936), T("効果による影響がないため、イベント効果は発揮されませんでした。", 360, 1020),
               T("OK", 382, 1160)], dialog=DLG)  # fmt: skip
    assert "OK" in interrupts.support_event_effect(f, rt) and rt.raw_device.taps == [(382, 1160)]


def test_ok_fallback_position_and_not_other_dialogs():
    rt, _ = runtime([frame()])
    body = T("効果による影響がないため、イベント効果は発揮されま", 359, 1021)
    assert interrupts.support_event_effect(frame([T("サポートイベント効果", 220, 936), body], dialog=DLG), rt)
    assert rt.raw_device.taps == [interrupts.SUPPORT_EVENT_OK]
    # 读不到「OK」、正文也不是「効果は発揮されませんでした」：不按固定坐标盲点，交给兜底（#285 review）
    rt, _ = runtime([frame()])
    assert interrupts.support_event_effect(frame([T("サポートイベント効果", 220, 936)], dialog=DLG), rt) is None
    assert rt.raw_device.taps == []
    rt, _ = runtime([frame()])
    assert interrupts.support_event_effect(frame([T("確認", 360, 400), T("OK", 382, 1160)], dialog=DLG), rt) is None
    assert rt.raw_device.taps == []


def test_real_frame_goes_through_interrupt_layer():
    """实机帧（Mac 12-01 有村麻央，LLM 兜底那一帧）：整条中断层走到这里，点「OK」。"""
    from hiro.runtime.frame import Frame

    import cv2

    path = (
        Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures"))
        / "pages"
        / "support-event-effect-mac-20261201.jpg"
    )
    if not path.exists():
        pytest.skip("需要实机截图 pages/support-event-effect-mac-20261201.jpg")
    rt, _ = runtime([frame()])
    assert "サポートイベント効果" in interrupts.check(Frame(cv2.imread(str(path)), 0.0), rt)
    x, y = rt.raw_device.taps[0]
    assert abs(x - 382) <= 60 and abs(y - 1160) <= 30
