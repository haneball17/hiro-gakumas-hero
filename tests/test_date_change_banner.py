"""12-08 Windows DMM H.I.F 本战 1afa：游戏更新后日切换回首页，首页上叠着「年末初星クイズ」「標ガシャ」公告横幅
（底部橙色「お知らせへ / ガシャへ」+ 下方白色圆形 ×，没有「閉じる」）。recover_to_home 看到购买类字样（背后首页的
「ショップ」、OCR 把「アイドル」读成「アイ円ル」）就只等「閉じる」，240 s 后「日切换后没回到首页」停机。
现在认出公告横幅就点下方 ×（真跑 OCR 的实机帧）。"""

from pathlib import Path

from hiro.loop import date_change as dc

import pytest

FIX = Path(__file__).parent / "fixtures" / "date_change"
BANNERS = ["banner-quiz-dmm-20261208.jpg", "banner-gacha-mac-20261208.png", "banner-quiz-mac-20261208.png"]
OTHERS = [
    "date-change-20261030.png",
    "data-update-win4-206.jpg",
    "data-download-win17.png",
    "event-login-bonus-jewel-dmm2.png",
]


def _load(name):
    import cv2

    p = FIX / name
    if not p.exists():
        pytest.skip(f"私有实机帧 {name} 不在")
    img = cv2.imread(str(p))
    return img if img.shape[1] == 720 else cv2.resize(img, (720, 1280))


def _ocr(img):
    from hiro.produce.ops import ocr_boxes

    return ocr_boxes(img)


@pytest.mark.parametrize("name", BANNERS)
def test_real_banner_frames_close_with_x(name):
    img = _load(name)
    assert dc.banner_close_button(img, _ocr(img)) == dc._banner_x()


@pytest.mark.parametrize("name", OTHERS)
def test_other_date_change_frames_not_banner(name):
    img = _load(name)
    assert dc.banner_close_button(img, _ocr(img)) is None


def test_next_or_title_button_is_not_banner():
    img = _load(BANNERS[0])
    for word in ("次へ", "タイトルへ"):
        assert dc.banner_close_button(img, [(word, 0.99, (314, 1038, 451, 1065))]) is None


def test_no_white_x_circle_is_not_banner():
    import numpy as np

    img = _load(BANNERS[0]).copy()
    img[1140:1230, 315:405] = 40  # × 那块涂暗：没有白色圆形 × 就不点
    assert dc.banner_close_button(img, [("お知らせへ", 0.99, (314, 1038, 451, 1065))]) is None
    assert np is not None


def test_recover_to_home_taps_banner_x_before_purchase_wait():
    """横幅帧（OCR 里还有「ショップ」）→ 点 ×，下一帧到首页。原来停在「画面有购买相关字样」一直等。"""
    banner = _load(BANNERS[0])
    frames = [banner, "home"]
    clicks = []
    boxes = [("お知らせへ", 0.99, (314, 1038, 451, 1065)), ("ショップ", 0.9, (585, 980, 690, 1005))]
    ok = dc.recover_to_home(
        shoot=lambda: frames.pop(0) if len(frames) > 1 else frames[0],
        click=lambda x, y: clicks.append((x, y)),
        ocr=lambda img: boxes if img is banner else [],
        at_home=lambda img: isinstance(img, str),
        clock=iter(range(0, 10_000, 1)).__next__,
        sleep=lambda s: None,
        timeout=30,
    )
    assert ok and clicks == [dc._banner_x()]


def test_danger_word_near_x_is_not_banner():
    img = _load(BANNERS[0])
    boxes = [("お知らせへ", 0.99, (314, 1038, 451, 1065)), ("購入する", 0.9, (300, 1170, 420, 1200))]
    assert dc.banner_close_button(img, boxes) is None
