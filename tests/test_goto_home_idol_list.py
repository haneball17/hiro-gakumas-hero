"""N286（12-08 Windows DMM）：一键全收集第 2 步「扫偶像卡」刚进偶像卡一览页就被停（job c6d1），游戏留在一览页
（顶部选中卡的 SSR 详情、「現在状態」、卡片网格、底部「決定」，左下只有「≪」没有 ⌂）。下一个任务（f3e9）第 1 步回首页：
goto_home 只认 ⌂ / ✕ / 偶像之路的「一覧に戻る」，一下没点，60 秒「回首页没完成」停。
现在认出这一页就点左下「≪」（同 idol_scan 自己退出时点的 BACK），不点「決定」。退到 Pアイドル 详情页后有 ⌂，照常回首页。"""

from pathlib import Path
from types import SimpleNamespace as NS

from hiro.runtime import nav
from hiro.vision.ocr import Box, Text

import pytest

FIX = Path(__file__).with_name("fixtures")


def T(text, x, y):
    return Text(text, Box(x - 40, y - 14, x + 40, y + 14))


IDOL_LIST = [
    T("篠澤広", 200, 72),
    T("おすすめ効果", 577, 120),
    T("スキルカード", 188, 232),
    T("現在状態", 623, 551),
    T("プランALL", 371, 1010),
    T("決定", 360, 1102),
]
HOME = [T("ホーム", 360, 1200)]


def _drive(monkeypatch, frames):
    taps = []
    monkeypatch.setattr(nav, "at_home", lambda f: bool(f.texts) and f.texts[0].text == "ホーム")
    monkeypatch.setattr(nav, "at_title_screen", lambda f: False)
    monkeypatch.setattr(nav, "home_button", lambda f: None)
    monkeypatch.setattr(nav, "tower_back", lambda f: None)

    def drive(step, timeout, what):
        for f in frames:
            if (r := step(f)) is not None:
                return r
        raise AssertionError("没回到首页")

    return nav.goto_home(NS(drive=drive, device=NS(tap=lambda x, y: taps.append((x, y))))), taps


def test_idol_list_taps_back_not_decide(monkeypatch):
    home, taps = _drive(monkeypatch, [NS(texts=IDOL_LIST, img=None), NS(texts=HOME, img=None)])
    assert home.texts[0].text == "ホーム"
    assert taps == [nav.IDOL_LIST_BACK]  # 左下「≪」(85,1210)，不是底部中间的「決定」(360,1102)


def test_real_pidol_detail_frame_goes_by_home_button():
    """实机帧：手动点「≪」后到的 Pアイドル 详情页（12-08 DMM 截屏裁出、缩到 720x1280）——有「おすすめ効果」没有「現在状態」，
    左下是 ⌂：home_button 认得出，不当成一览页。"""
    p = FIX / "pages" / "pidol-detail-dmm-20261208.png"
    if not p.exists():
        pytest.skip(f"没有 {p.name}")
    from hiro.runtime.frame import Frame

    import cv2

    f = Frame(cv2.imread(str(p)), 0.0)
    assert nav.home_button(f) is not None
    assert nav._idol_list_back(f) is None


def test_detail_page_without_current_state_is_not_idol_list():
    """Pアイドル 详情页也有「おすすめ効果」，但没有「現在状態」（它左下是 ⌂，交给 home_button）。"""
    f = NS(texts=[T("おすすめ効果", 577, 120), T("特訓", 250, 655), T("才能開花", 450, 655)], img=None)
    assert nav._idol_list_back(f) is None


@pytest.mark.parametrize(
    "name",
    [
        "pages/idol-list-pidol-dmm-20261208.jpg",  # 12-08 f3e9 停下时那一帧（DMM）
        "pages/idol-overview-jsna-3-006-row2.jpg",
    ],
)
def test_real_idol_list_frames(name):
    """实机帧真跑 OCR（HIRO_OCR=rapidocr）：认成偶像卡一览页、给的是左下「≪」；这一页上认不出 ⌂。"""
    p = FIX / name
    if not p.exists():
        pytest.skip(f"没有 {name}")
    from hiro.runtime.frame import Frame

    import cv2

    f = Frame(cv2.imread(str(p)), 0.0)
    assert nav.home_button(f) is None
    assert nav._idol_list_back(f) == nav.IDOL_LIST_BACK
