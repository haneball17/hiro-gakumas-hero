"""N290（12-09 Windows DMM H.I.F 本战）：本战 2d0e 在 R2 跳过回合时游戏是前台窗口（DMM 点击变长按），停下时画面留在「ターン終了」确认框
（还有牌可打时跳过回合：「まだスキルカードを使用することができますが本当にターン終了しますか？」いいえ / はい）。
续跑 7c14 一进来主循环判成 DIALOG（kind=turn_end），没有处理器——考试循环里 HIF_DIALOGS 会点「はい」，但续跑时还没进考试循环——
180 秒「DIALOG 页没有任何操作」停机。现在中断层点「いいえ」回考试画面，交给考试处理器按局面重新决定跳不跳。"""

import os
from pathlib import Path

from hiro.runtime import interrupts
from hiro.runtime.frame import Frame
from hiro.vision.ocr import Box, Text

import cv2
import numpy as np
import pytest
from test_runtime import frame as fake_frame
from test_runtime import runtime


def _dialog_frame(kind, title, texts):
    f = Frame(np.zeros((1280, 720, 3), np.uint8), 0.0)
    f.__dict__["has_dialog"] = True
    f.__dict__["dialog"] = {"kind": kind, "title": title, "body": "", "danger": False, "y": 780}
    f.__dict__["texts"] = [Text(t, Box(x - 60, y - 15, x + 60, y + 15)) for t, x, y in texts]
    return f


@pytest.mark.synthetic
def test_turn_end_dialog_outside_exam_taps_no():
    rt, _ = runtime([fake_frame()])
    f = _dialog_frame(
        "turn_end", "ターン終了", [("本当にターン終了しますか?", 360, 830), ("いいえ", 240, 1160), ("はい", 525, 1161)]
    )
    assert "ターン終了" in interrupts.check(f, rt)
    assert rt.raw_device.taps == [(240, 1160)]  # 「いいえ」，不是「はい」


@pytest.mark.synthetic
def test_turn_end_no_button_unread_uses_fixed_point():
    rt, _ = runtime([fake_frame()])
    f = _dialog_frame("turn_end", "夕ーン終了", [("本当にターン終了しますか?", 360, 830)])
    assert interrupts.turn_end_confirm(f, rt) is not None
    assert rt.raw_device.taps == [interrupts.TURN_END_NO]


@pytest.mark.synthetic
def test_other_dialog_untouched():
    rt, _ = runtime([fake_frame()])
    f = _dialog_frame(None, "使用確認", [("キャンセル", 240, 1161), ("決定", 524, 1161)])
    assert interrupts.turn_end_confirm(f, rt) is None and rt.raw_device.taps == []


def test_turn_end_real_frame():
    """实机帧（7c14 停下那一帧，DMM 540x960 → 720x1280）真跑 OCR：点左边的「いいえ」。"""
    path = (
        Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures"))
        / "pages"
        / "turn-end-dialog-resume-dmm-20261209.jpg"
    )
    if not path.exists():
        pytest.skip(f"需要实机截图 pages/{path.name}")
    rt, _ = runtime([fake_frame()])
    assert "ターン終了" in interrupts.check(Frame(cv2.imread(str(path)), 0.0), rt)
    ((x, y),) = rt.raw_device.taps
    assert x < 360 and abs(y - 1160) < 25
