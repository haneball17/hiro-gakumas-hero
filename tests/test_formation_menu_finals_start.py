"""N282（12-08 Windows DMM，rc.3 C 第一次写编成 3c27）：H.I.F 选拔打完，游戏停在本战「開始確認」页（选拔回忆概要、
「H.I.F本戦へ」、获得量上升道具默认勾着「使う」）。写编成 / 扫回忆 / 扫支援卡进编成菜单时只认首页和编成页，
这一页左下角的 ⌂ 是图标（OCR 读不到「ホーム」），退不回来 →「游戏不在首页，也没能自己退回首页」。
现在：认出这一页就点左下 ⌂，弹「ホーム移動確認」点 OK（只是回首页，本战之后仍可从「プロデュース > 本戦」开），绝不点「本戦へ」。"""

from pathlib import Path

from hiro.loop.resume_rules import HOME_MOVE_OK
from hiro.produce import formation_menu as fm

import pytest

FIX = Path(__file__).with_name("fixtures")

# 实机帧（finals-start-confirm-boost-dmm-20261208.jpg）rapidocr 读到的字，坐标取近似框
FINALS_START = [
    ("開始確認", (20, 30, 180, 66)),
    ("選択中の選抜試験メモリー", (30, 560, 330, 596)),
    ("獲得量上昇", (410, 940, 520, 974)),
    ("使う", (540, 1005, 590, 1040)),
    ("H.I F本戦へ", (290, 1060, 440, 1094)),
    ("育成情報", (80, 1075, 190, 1108)),
]
HOME_MOVE = [
    ("ホーム移動確認", (40, 700, 300, 740)),
    ("ホームに移動しますか？", (60, 800, 400, 836)),
    ("※ホームに移動後は「プロデュース > 本戦」から開始す", (40, 860, 680, 896)),
    ("閉じる", (110, 1140, 260, 1180)),
    ("OK", (470, 1140, 540, 1180)),
]
HOME = [("ホーム", (40, 1200, 120, 1230)), ("コンテスト", (500, 1200, 640, 1230)), ("アイドル", (220, 1200, 330, 1230))]
MENU = [("MENU", (0, 0, 10, 10))]


class Dev:
    """点了才换到下一屏（没点就一直是这一屏）：测试能看出是点击让画面离开这一页的。"""

    def __init__(self, screens):
        self.screens, self.i, self.clicks = screens, 0, []

    def shoot(self):
        return self.i

    def ocr(self, img):
        return [(t, 1.0, b) for t, b in self.screens[img]]

    def click(self, x, y):
        self.clicks.append((x, y))
        self.i = min(self.i + 1, len(self.screens) - 1)

    def sleep(self, s):
        pass

    def snap(self, img, tag):
        pass


@pytest.fixture(autouse=True)
def _menu_on_marker(monkeypatch):
    monkeypatch.setattr(
        fm, "read_menu", lambda img, texts: {"mode": "hif"} if any(t == "MENU" for t, _ in texts) else None
    )


def _hits_finals_button(xy) -> bool:
    x, y = xy
    return 230 <= x <= 490 and 1040 <= y <= 1130  # 「H.I.F本戦へ」大橙按钮的范围


def test_finals_start_page_goes_home_via_icon_and_ok():
    dev = Dev([FINALS_START, HOME_MOVE, HOME, MENU])
    assert fm.Menu(dev).open() == {"mode": "hif"}
    assert dev.clicks[0] == fm.HOME_ICON  # 左下 ⌂
    assert dev.clicks[1] == (505, 1160)  # ホーム移動確認 的 OK
    assert not any(_hits_finals_button(xy) for xy in dev.clicks)


def test_home_move_ok_falls_back_to_fixed_point_when_ok_unread():
    dialog = [b for b in HOME_MOVE if b[0] != "OK"]
    dev = Dev([dialog, HOME, MENU])
    fm.Menu(dev).open()
    assert dev.clicks[0] == HOME_MOVE_OK


def test_popup_over_finals_start_is_closed_first():
    """开始确认页上叠着「詳細」之类的弹窗（背后的页头还读得到）：先点弹窗的「閉じる」，再点 ⌂。"""
    popup = [*FINALS_START, ("選抜試験メモリー詳細", (120, 300, 600, 340)), ("閉じる", (280, 1140, 440, 1180))]
    dev = Dev([popup, FINALS_START, HOME_MOVE, HOME, MENU])
    fm.Menu(dev).open()
    assert dev.clicks[:3] == [(360, 1160), fm.HOME_ICON, (505, 1160)]


def test_slow_home_move_dialog_does_not_use_up_back_tries():
    """点了 ⌂ 框没马上出来（DMM 慢）又点一次 ⌂、再点 OK：开始确认页这几下另计，不占 BACK_TRIES。"""
    dialog = [*HOME_MOVE]
    dev = Dev([FINALS_START, FINALS_START, dialog, HOME, MENU])
    assert fm.Menu(dev).open() == {"mode": "hif"}
    assert dev.clicks[:3] == [fm.HOME_ICON, fm.HOME_ICON, (505, 1160)]  # 之后是首页 → 点「アイドル」进编成菜单


class TransitDev(Dev):
    """点了 ⌂ 之后先截到过场空帧，再自己换到确认框（不靠点击）：模拟 DMM 回首页的过场。"""

    def shoot(self):
        if self.screens[self.i] == [] and self.i < len(self.screens) - 1:
            img = self.i
            self.i += 1  # 空帧只出现一拍，下一拍确认框弹出来
            return img
        return self.i


def test_blank_transition_frame_then_home_move_dialog_still_tapped():
    """CodeRabbit #494：点 ⌂ 后一拍 OCR 是空的（过场），原来主循环直接退出、后面只等首页，确认框出来没人点 OK。"""
    dev = TransitDev([FINALS_START, [], HOME_MOVE, HOME, MENU])
    assert fm.Menu(dev).open() == {"mode": "hif"}
    assert dev.clicks[:2] == [fm.HOME_ICON, (505, 1160)]


def test_other_start_confirm_without_selection_memory_is_not_touched():
    """只有页头「開始確認」、没有选拔回忆概要（比如别的确认框）：不当成本战开始页，照旧停下。"""
    dev = Dev([[("開始確認", (20, 30, 180, 66)), ("開始する", (300, 1060, 440, 1094))]])
    with pytest.raises(fm.FormationWriteError, match="首页"):
        fm.Menu(dev).open()
    assert dev.clicks == []


@pytest.mark.parametrize(
    "name",
    [
        "pages/finals-start-confirm-boost-dmm-20261208.jpg",  # 12-08 3c27 那一帧（两个加成都勾着）
        "pages/finals-start-dmm-540.png",
        "dmm/start-confirm-dmm1.png",
    ],
)
def test_real_finals_start_frames_route_to_home_icon(name):
    """实机帧真跑 OCR（HIRO_OCR=rapidocr）：认成本战开始页、给的是 ⌂ 不是「本戦へ」。"""
    p = FIX / name
    if not p.exists():
        pytest.skip(f"没有 {name}")
    from hiro.vision.ocr import screen_texts

    import cv2

    texts = [(t.text, tuple(int(v) for v in t.rect)) for t in screen_texts(cv2.imread(str(p)))]
    assert fm._is_finals_start(texts)


def test_goto_home_taps_ok_on_home_move_confirm(monkeypatch):
    """nav.goto_home（开局前准备、日常、扫描用）：开始确认页点 ⌂ 后弹「ホーム移動確認」，框后面变暗的 ⌂ 也认得出——
    要先点 OK，不能再点 ⌂（原来一直停在框上，60 秒「回首页没完成」）。"""
    from types import SimpleNamespace as NS

    from hiro.runtime import nav
    from hiro.vision.ocr import Box, Text

    def frame(boxes):
        return NS(texts=[Text(t, Box(*b)) for t, b in boxes], img=None)

    taps = []
    monkeypatch.setattr(nav, "at_home", lambda f: bool(f.texts) and f.texts[0].text == "ホーム")
    monkeypatch.setattr(nav, "at_title_screen", lambda f: False)
    monkeypatch.setattr(nav, "home_button", lambda f: "dim-home")  # 框后面的 ⌂ 也命中
    monkeypatch.setattr(nav, "tap_match", lambda rt, m: taps.append(("home", m)))
    monkeypatch.setattr(nav, "tower_back", lambda f: None)
    frames = [frame(HOME_MOVE), frame(HOME)]

    def drive(step, timeout, what):
        for f in frames:
            if (r := step(f)) is not None:
                return r
        raise AssertionError("没回到首页")

    home = nav.goto_home(NS(drive=drive, device=NS(tap=lambda x, y: taps.append((x, y)))))
    assert home.texts[0].text == "ホーム"
    assert taps == [(505, 1160)]
