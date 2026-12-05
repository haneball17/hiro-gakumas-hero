"""N118（11-30 Windows rc.17 清理局）：照片保存确认框弹出来后，上面还露着选照片页的「メモリーにするフォトを選んでください」。
结算收尾先判「选照片页」→ 找不到「次へ」就点 (360,1157)，正好落在キャンセル / 決定 中间的空隙，180 秒停机。确认框要先判。"""

from hiro.runtime import finish
from hiro.vision.ocr import Box, Text

import pytest
from test_opening import frame, rig  # 同目录（pytest 把测试目录放进 sys.path）


def _t(text, x1, y1, x2, y2):
    return Text(text, Box(x1, y1, x2, y2), 1.0)


# 实机那一帧的布局：上层是确认框，下层选照片页的标题还看得见
OVER = [
    _t("このフォトをアルバムに保存", 85, 352, 345, 378),
    _t("メモリーにするフォトを選んでください", 150, 438, 570, 462),
    _t("確認", 58, 482, 122, 514),
    _t("選択したフォトをメモリーとして保存しますか？", 98, 990, 622, 1018),
    _t("※保存していないフォトは削除されます", 148, 1040, 576, 1068),
    _t("キャンセル", 172, 1144, 308, 1176),
    _t("決定", 496, 1144, 552, 1176),
]


@pytest.fixture(autouse=True)
def _auto(monkeypatch):
    monkeypatch.delenv("HIRO_PHOTO_PICK", raising=False)
    monkeypatch.delenv("HIRO_LIVE", raising=False)
    monkeypatch.setattr("hiro.vision.quick.quick_page", lambda img: None)


def test_finish_taps_decide_when_confirm_covers_photo_page(monkeypatch):
    rt, _ = rig(monkeypatch, [frame({}, OVER)], on_tap=lambda taps: [frame({"Daily.ButtonHomeCurrent": (359, 1155)})])
    assert finish.finish_produce_end(rt, go_home=True) is True
    assert rt.raw_device.taps[0] == (524, 1160)  # 「決定」，不是 (360,1157)


def test_real_frame_confirm_wins():
    """实机帧（Windows DMM 11-30）：确认框认得出（SIMD 还会读到下层选照片页的标题，就是 N118 的成因；Vision 读不到那行）。"""
    from pathlib import Path

    from hiro.runtime import photo_pick
    from hiro.vision.ocr import screen_texts

    import cv2

    p = Path(__file__).with_name("fixtures") / "pages" / "photo-confirm-over-page-dmm-20261130.jpg"
    if not p.exists():
        pytest.skip(f"没有 {p.name}")
    texts = [t.text for t in screen_texts(cv2.imread(str(p)))]
    assert photo_pick.is_photo_confirm(texts)
