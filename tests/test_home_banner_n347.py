"""N347（12-15 MuMu 账号 2，学マス 3.7.1）：登录后首页连弹公告，活动横幅「千王邦矢のアイドル強化月間」（底部橙色「イベントへ」+
下方白色圆形 ×，没有「閉じる」）关不掉，一键全收集 57c4 第 1 步「进プロフィール读プロデューサーID：30s 没完成」。
认横幅的 date_change.banner_close_button 只在日切换恢复里用；现在进中断层，任何一段 rt.drive 碰到都点 ×。"""

from pathlib import Path
from types import SimpleNamespace as NS

from hiro.runtime import interrupts

import pytest

FIX = Path(__file__).with_name("fixtures") / "date_change"
BANNERS = [
    "event-banner-ibentohe-mumu-371-20261215.png",
    "gacha-banner-misuzu-mumu-371-20261215.png",
    "gacha-banner-tops-mumu-371-20261215.png",
    "banner-quiz-dmm-20261208.jpg",
]


class FakeRt:
    def __init__(self):
        self.device = NS(taps=[])
        self.device.tap = lambda x, y: self.device.taps.append((x, y))

    def clock(self):
        return 0.0


def _frame(name):
    p = FIX / name
    if not p.exists():
        pytest.skip(f"私有实机帧 {name} 不在")
    from hiro.runtime.frame import Frame

    import cv2

    img = cv2.imread(str(p))
    if img.shape[:2] != (1280, 720):
        img = cv2.resize(img, (720, 1280))
    return Frame(img, 0.0)


@pytest.mark.parametrize("name", BANNERS)
def test_real_banners_tap_close(name):
    rt = FakeRt()
    msg = interrupts.home_banner(_frame(name), rt)
    assert msg and "×" in msg
    ((x, y),) = rt.device.taps
    assert 300 < x < 420 and y > 1150  # 底部正中的白色圆形 ×


def test_home_banner_registered():
    assert interrupts.home_banner in interrupts.DEFAULT


def test_no_close_button_pixels_no_ocr():
    """底部没有白色圆形 ×：不碰 texts（中断层每拍都跑，不能每拍整屏 OCR）。"""
    import numpy as np

    class NoOcr:
        img = np.zeros((1280, 720, 3), np.uint8)

        @property
        def boxes(self):
            raise AssertionError("不该 OCR")

    assert interrupts.home_banner(NoOcr(), FakeRt()) is None


def test_tapped_once_then_waits():
    rt = FakeRt()
    f = _frame(BANNERS[0])
    interrupts.home_banner(f, rt)
    msg = interrupts.home_banner(f, rt)
    assert len(rt.device.taps) == 1 and "等" in (msg or "")


START_CONFIRM = [  # 本战「開始確認」页：底部橙色「H.I.F本戦へ」也以「へ」结尾、居中，下方地板像浅色圆钮面
    ("formation_menu", "start-confirm-hif-finals-dmm-20261208.jpg"),
    ("pages", "finals-start-confirm-boost-dmm-20261208.jpg"),
]


@pytest.mark.parametrize(("sub", "name"), START_CONFIRM)
def test_start_confirm_page_is_not_a_banner(sub, name):
    """N347 扫私有库 936 张竖屏实机帧：命中 10 张，8 张是横幅 / 生日「メディアへ」浮层，2 张是本战开始确认页。
    中断层在这一页点 ×，每拍都「处理了」，开局点不到「H.I.F本戦へ」，要等 90 s 才放行；日切恢复里也会误点。"""
    p = FIX.parent / sub / name
    if not p.exists():
        pytest.skip(f"私有实机帧 {name} 不在")
    from hiro.loop import date_change as dc
    from hiro.runtime.frame import Frame

    import cv2

    img = cv2.resize(cv2.imread(str(p)), (720, 1280))
    f = Frame(img, 0.0)
    rt = FakeRt()
    assert interrupts.home_banner(f, rt) is None and rt.device.taps == []
    assert dc.banner_close_button(img, f.boxes) is None


ORDINARY = [  # (360,1195) 附近是浅色背景、但不是白色 ✕ 圆钮的普通页面（#612 审查：close_face 预检在 936 张里过了 353 张）
    ("action_select", "class-no-cost-win6-011.jpg"),
    ("exam", "tower-exam-last-turn-mac-20261208.jpg"),
    ("home", "hj-home2.png"),
]


@pytest.mark.parametrize(("sub", "name"), ORDINARY)
def test_light_background_without_close_ring_skips_ocr(sub, name):
    """中断层每拍都跑：底部只是亮、没有 ✕ 圆钮（白环 + 深色叉）时不能整屏 OCR（每张 2–3 s）。"""
    p = FIX.parent / sub / name
    if not p.exists():
        pytest.skip(f"私有实机帧 {name} 不在")
    import cv2

    img = cv2.resize(cv2.imread(str(p)), (720, 1280))

    class NoOcr:
        def __init__(self):
            self.img = img

        @property
        def boxes(self):
            raise AssertionError("不该 OCR")

        @property
        def texts(self):
            raise AssertionError("不该 OCR")

    assert interrupts.home_banner(NoOcr(), FakeRt()) is None
