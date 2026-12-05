"""N165（12-03 Mac 探索第 34 张初 LEGEND 紫雲清夏）：三选一选了レジェンドスキルカード（王者の風格）后弹「レジェンドスキルカード獲得確認」
（所持上限说明、「次回以降表示しない」已勾、キャンセル / 決定），没有处理器，LLM 判「程序操作做到一半的确认」选 stop，180 s 停机。
这是程序自己选卡的确认、不花东西：中断层认出就点「決定」；带ジュエル / 購入字样的不点。"""

import os
from pathlib import Path

from hiro.runtime import interrupts

import pytest
from test_runtime import T, frame, runtime  # 同目录

DLG = {"kind": "other", "title": "レジェンドスキルカード獲得確認", "danger": False, "y": 210}
BODY = [
    T("レジェンドスキルカード獲得確認", 300, 208),
    T("獲得しますか？", 120, 378),
    T("キャンセル", 240, 1160),
    T("決定", 523, 1160),
]


def test_taps_decide():
    rt, _ = runtime([frame()])
    assert "決定" in interrupts.legend_card_confirm(frame(BODY, dialog=DLG), rt)
    assert rt.raw_device.taps == [(523, 1160)]


def test_not_other_dialogs_or_purchase():
    rt, _ = runtime([frame()])
    assert (
        interrupts.legend_card_confirm(
            frame([T("確認", 360, 300), T("決定", 523, 1160)], dialog={**DLG, "title": "確認"}), rt
        )
        is None
    )
    assert interrupts.legend_card_confirm(frame([*BODY, T("ジュエル", 360, 600)], dialog=DLG), rt) is None
    assert rt.raw_device.taps == []


def test_real_frame_goes_through_interrupt_layer():
    """实机帧真跑 OCR（12-03 Mac）：整条中断层走到这里，点「決定」。"""
    from hiro.runtime.frame import Frame

    import cv2

    path = (
        Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures"))
        / "pages"
        / "legend-card-confirm-mac-20261203.png"
    )
    if not path.exists():
        pytest.skip(f"需要实机截图 {path.name}")
    rt, _ = runtime([frame()])
    assert "レジェンドスキルカード" in interrupts.check(Frame(cv2.imread(str(path)), 0.0), rt)
    x, y = rt.raw_device.taps[0]
    assert abs(x - 500) <= 80 and abs(y - 1160) <= 30
