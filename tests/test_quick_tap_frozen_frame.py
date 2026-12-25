"""快速判页「点一下就过」的页：画面和上次点的那帧一模一样（游戏卡住、截图一直是旧帧）就先不再点。
（12-13 Windows DMM 第 87 张：课程 PERFECT 页的 P 道具说明浮条，游戏卡了约 5 秒，WGC 一直给同一帧，
快速判页每 0.1 秒点一次 (360,250)，共 54 下全排进卡住窗口的消息队列，之后才报「応答なし」。）"""

from types import SimpleNamespace as NS

import numpy as np

NOTE = {"page": "TRANSITION", "tap": (360, 250), "fields": {"kind": "pitem_note"}}


def _rt():
    taps = []
    rt = NS(session=NS(state=NS(produce={})), device=NS(tap=lambda *a: taps.append(a)), _quick_wait=None)
    return rt, taps


def _img(v=0):
    img = np.zeros((1280, 720, 3), np.uint8)
    img[100:200, 100:200] = v
    return img


def test_same_frozen_frame_not_retapped_until_interval():
    from hiro.runtime.play import QUICK_RETAP_FROZEN_S, _quick_tap

    rt, taps = _rt()
    frozen = _img(50)
    assert _quick_tap(rt, NOTE, 10.0, frozen)
    for i in range(1, 15):  # 0.1 秒一拍，截图一直是同一帧
        assert not _quick_tap(rt, NOTE, 10.0 + i * 0.1, frozen.copy())
    assert taps == [(360, 250)]
    assert _quick_tap(rt, NOTE, 10.0 + QUICK_RETAP_FROZEN_S + 0.01, frozen.copy())  # 等够了再补一下
    assert taps == [(360, 250)] * 2


def test_changed_frame_or_other_page_still_tapped():
    from hiro.runtime.play import _quick_tap

    rt, taps = _rt()
    assert _quick_tap(rt, NOTE, 0.0, _img(50))
    assert _quick_tap(rt, NOTE, 0.1, _img(90))  # 画面在动（游戏没卡）：照旧点
    other = {"page": "ACQUIRE", "tap": (12, 12), "fields": {}}
    assert _quick_tap(rt, other, 0.2, _img(90))  # 换了一种页：照旧点
    assert taps == [(360, 250), (360, 250), (12, 12)]


def test_without_image_keeps_old_behaviour():
    from hiro.runtime.play import _quick_tap

    rt, taps = _rt()
    assert _quick_tap(rt, NOTE, 0.0)
    assert _quick_tap(rt, NOTE, 0.1)
    assert taps == [(360, 250)] * 2
