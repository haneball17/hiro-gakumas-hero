"""N161（12-03 Mac 探索，HIRO_LIVE=auto）：LIVE 跳过从没生效，整首播完。留下的帧显示：全屏横屏 LIVE 里点 (1201,67)，
点击波纹圆心在 (1201,96)；点画面中间 (640,360)，波纹在 (640,388)——全屏后点击整体往下偏约 29 像素（macOS 全屏没了标题栏，
PlayCover 的触摸坐标没跟着变），跳过图标（y≈50–85）一直点在它下面。全屏时 LIVE 里的点击 y 往上补 FULLSCREEN_TOUCH_DY。"""

from types import SimpleNamespace as NS

from hiro.runtime import scenes

import numpy as np


def _rt(fullscreen):
    taps = []
    rt = NS(device=NS(tap=lambda x, y: taps.append((x, y))), landscape=NS(fullscreen=fullscreen),
            screen=NS(shot=lambda: NS(img=np.zeros((720, 1280, 3), np.uint8), texts=[])))  # fmt: skip
    return rt, taps


def test_fullscreen_live_tap_corrected(monkeypatch):
    from hiro.runtime import live_mode

    monkeypatch.setattr(
        live_mode, "driver", lambda: NS(step=lambda w, h, items, tap, shoot, img=None: tap(1201, 67) or "skip")
    )
    rt, taps = _rt(True)
    f = NS(img=np.zeros((720, 1280, 3), np.uint8), texts=[])
    assert scenes.live_start(rt, f) and taps == [(1201, 67 - scenes.FULLSCREEN_TOUCH_DY)]


def test_windowed_live_tap_untouched(monkeypatch):
    from hiro.runtime import live_mode

    monkeypatch.setattr(
        live_mode, "driver", lambda: NS(step=lambda w, h, items, tap, shoot, img=None: tap(640, 612) or "start")
    )
    rt, taps = _rt(False)
    assert scenes.live_start(rt, NS(img=np.zeros((720, 1280, 3), np.uint8), texts=[])) and taps == [(640, 612)]
    rt.landscape = None  # Windows / 没有 LandscapeGuard
    assert scenes.live_start(rt, NS(img=np.zeros((720, 1280, 3), np.uint8), texts=[])) and taps[-1] == (640, 612)


def test_offset_from_env(monkeypatch):
    monkeypatch.setenv("HIRO_FULLSCREEN_TOUCH_DY", "20")
    assert scenes._fullscreen_dy(NS(landscape=NS(fullscreen=True))) == 20
    assert scenes._fullscreen_dy(NS(landscape=NS(fullscreen=False))) == 0
