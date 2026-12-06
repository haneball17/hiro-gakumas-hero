"""N164（12-03 Mac 探索第 34 张初 LEGEND 紫雲清夏）：饮料满了换饮料，点「捨てる」时「Pドリンク詳細」面板还在往上滑
（存帧里「捨てる」在 y≈997，停稳后在 y≈938），点下去落在「元気+7」那行，开了效果说明页（只有「閉じる」），3 s 没出「廃棄確認」停机。
点之前等「捨てる」两帧位置一致；开了效果说明页就先「閉じる」再点。实机帧测试真跑 OCR。"""

import os
from pathlib import Path

from hiro.produce import drink_swap as ds

import cv2
import pytest

FIX = Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures")) / "pages"


def _img(name):
    p = FIX / name
    if not p.exists():
        pytest.skip(f"需要实机截图 {name}")
    return cv2.imread(str(p))


class R:
    """假 Run：shoot 依次给 frames（用完重复最后一帧），ocr 走真 OCR。"""

    def __init__(self, frames):
        from hiro.vision.ocr import ocr_boxes

        self.frames, self.ocr, self.taps, self.slept = list(frames), ocr_boxes, [], 0.0

    def shoot(self):
        return self.frames.pop(0) if len(self.frames) > 1 else self.frames[0]

    def sleep(self, s):
        self.slept += s

    def tap(self, xy):
        self.taps.append(tuple(int(v) for v in xy))


def test_waits_for_sliding_panel_to_settle():
    sliding, settled = _img("drink-detail-sliding-mac-20261203.jpg"), _img("drink-detail-settled-mac-20261203.png")
    r = R([settled, settled])
    _x, y = ds.settled_text(r, sliding, ds.DISCARD_TEXT)
    assert abs(y - 938) <= 15 and r.slept > 0  # 原来直接按滑动帧的 y≈997 点


def test_already_settled_panel_taps_right_away():
    settled = _img("drink-detail-settled-mac-20261203.png")
    r = R([settled])
    _, y = ds.settled_text(r, settled, ds.DISCARD_TEXT)
    assert abs(y - 938) <= 15


def test_effect_detail_page_is_closed():
    eff = _img("drink-effect-detail-mac-20261203.png")
    r = R([eff])
    assert ds.close_effect_detail(r, eff) is True
    x, y = r.taps[0]
    assert abs(x - 360) <= 60 and abs(y - 1160) <= 30
    assert (
        ds.close_effect_detail(
            R([_img("drink-detail-settled-mac-20261203.png")]), _img("drink-detail-settled-mac-20261203.png")
        )
        is False
    )


def test_retry_after_closing_effect_page_needs_a_read_discard_button(monkeypatch):
    """关掉效果说明页后重试：读不到「捨てる」就不按固定坐标盲点，照旧报错停下（CodeRabbit #317）。"""
    import numpy as np

    img = np.zeros((1280, 720, 3), np.uint8)
    reads = iter([(360, 938), None])
    monkeypatch.setattr(ds, "settled_text", lambda r, im, words: next(reads))
    monkeypatch.setattr(ds, "close_effect_detail", lambda r, im: True)
    monkeypatch.setattr(ds, "slot_empty", lambda im, c: False)
    monkeypatch.setattr(ds, "occupied", lambda im, slots=None: 3)
    tapped = []

    class Run:
        label, real_click, real_taps = "t", None, 0

        def shoot(self):
            return img

        def tap(self, xy):
            pass

        def until_text(self, words, timeout):
            return (360, 300), img

        def snap(self, im, name):
            pass

        def sleep(self, s):
            pass

        def tap_confirmed(self, xy, check, timeout, what=""):
            tapped.append(tuple(xy))
            return False, img

    err = ds.discard_owned(Run(), 0)
    assert err is not None and tapped == [(360, 938)]  # 只点了读到的那一次，没有按 DISCARD_TAP 盲点
