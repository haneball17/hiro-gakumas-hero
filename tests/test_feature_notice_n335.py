"""N335（12-15 MuMu 账号 2 偶像之路 c51d）：进「アイドルへの道」弹新内容介绍卡（「アイドルへの道」に香名江が登場），整屏插图、
底部只有一个白色圆形 ×，没有「閉じる」。判页 unknown，没开 LLM 兜底时 180 秒停机（N283 当时靠 LLM 兜底关掉）。
现在中断层认「…登場」+ 底部 × 就点 ×；× 只关介绍，有购买类字样不点。"""

from pathlib import Path

from hiro.runtime import interrupts

import pytest

FIX = Path(__file__).with_name("fixtures")
REAL = FIX / "dialogs" / "feature-notice-tower-kana-mumu-20261215.png"
EVENT_INTRO = FIX / "date_change" / "banner-event-intro-dmm-20261208.jpg"


class FakeDevice:
    def __init__(self):
        self.taps = []

    def tap(self, x, y):
        self.taps.append((x, y))


class FakeRt:
    def __init__(self):
        self.device = FakeDevice()

    def clock(self):
        return 0.0


def _frame(path):
    if not path.exists():
        pytest.skip(f"需要实机截图 {path.name}")
    from hiro.runtime.frame import Frame

    import cv2

    img = cv2.imread(str(path))
    if img.shape[:2] != (1280, 720):
        img = cv2.resize(img, (720, 1280))
    return Frame(img, 0.0)


@pytest.mark.parametrize("path", [REAL, EVENT_INTRO])
def test_real_intro_cards_tap_close(path):
    rt = FakeRt()
    msg = interrupts.feature_notice(_frame(path), rt)
    assert msg and "×" in msg
    ((x, y),) = rt.device.taps
    assert 300 < x < 420 and y > 1150  # 底部正中的白色圆形 ×


def test_feature_notice_registered():
    assert interrupts.feature_notice in interrupts.DEFAULT


def test_not_on_purchase_pages_or_without_close(monkeypatch):
    """底部像素看着像 ×，但字不对：有购买类字样、没有「×」字框都不点。"""
    from types import SimpleNamespace as NS

    monkeypatch.setattr(interrupts, "_close_button", lambda img, center=None: True)

    def T(text, x, y):
        return NS(text=text, rect=NS(center=NS(x=x, y=y)))

    rt = FakeRt()
    gacha = NS(img=None, texts=[T("新アイドル登場", 360, 300), T("10回引く", 500, 1000), T("×", 360, 1185)])
    no_close = NS(img=None, texts=[T("香名江", 360, 400), T("が登場", 360, 450)])
    assert interrupts.feature_notice(gacha, rt) is None
    assert interrupts.feature_notice(no_close, rt) is None
    assert rt.device.taps == []


def test_no_close_button_pixels_no_ocr():
    """底部没有白色圆形 ×：不碰 texts（中断层每拍都跑，不能每拍整屏 OCR）。"""
    from types import SimpleNamespace as NS

    import numpy as np

    class F:
        img = np.zeros((1280, 720, 3), np.uint8)

        @property
        def texts(self):
            raise AssertionError("不该 OCR")

    assert interrupts.feature_notice(F(), NS()) is None
