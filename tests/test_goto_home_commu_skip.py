"""N257（12-07 01:55 Windows 第 37 张）：过 0 点后游戏放偶像生日剧情（底栏 SKIP / ログ / AUTO / 早送り），回首页只认首页按钮 / ✕，
60 秒一下没点。现在照主循环点剧情底栏的 SKIP（scenes.commu_skip）。"""

from pathlib import Path
from types import SimpleNamespace as NS

from hiro.runtime import nav, scenes
from hiro.vision.ocr import Box, Text

import pytest


def T(text, x, y):
    return Text(text, Box(x - 30, y - 12, x + 30, y + 12))


BAR = [
    T("早送り", 640, 1200),
    T("ログ", 470, 1200),
    T("AUTO", 560, 1200),
    T("SKIP", 200, 1200),
    T("お誕生日おめでとう", 360, 1000),
]


def _drive_through(monkeypatch, frames, screen):
    taps = []
    monkeypatch.setattr(nav, "at_home", lambda f: bool(f.texts) and f.texts[0].text == "ホーム")
    monkeypatch.setattr(nav, "at_title_screen", lambda f: False)
    monkeypatch.setattr(nav, "home_button", lambda f: None)
    monkeypatch.setattr(nav, "tower_back", lambda f: None)
    monkeypatch.setattr(scenes, "screen_texts", lambda img: screen)

    t = [0.0]

    def drive(step, timeout, what):
        for f in frames:
            t[0] += nav.SKIP_SETTLE_S  # 每帧隔开一个等待窗口：这里只测点不点 SKIP
            if (r := step(f)) is not None:
                return r
        raise AssertionError("没回到首页")

    rt = NS(drive=drive, clock=lambda: t[0], device=NS(tap=lambda x, y: taps.append((x, y))),
            screen=NS(shot=lambda: NS(img=None)))  # fmt: skip
    return nav.goto_home(rt), taps


def test_commu_skip_tapped_then_home(monkeypatch):
    home, taps = _drive_through(
        monkeypatch, [NS(texts=BAR, img=None), NS(texts=[T("ホーム", 360, 1200)], img=None)], BAR
    )
    assert home.texts[0].text == "ホーム" and taps == [(200, 1200)]


def test_no_skip_bar_nothing_tapped(monkeypatch):
    plain = [T("お誕生日おめでとう", 360, 1000)]
    _, taps = _drive_through(
        monkeypatch, [NS(texts=plain, img=None), NS(texts=[T("ホーム", 360, 1200)], img=None)], plain
    )
    assert taps == []


def test_real_birthday_commu_frame():
    """实机帧（Windows DMM 12-07，十王星南誕生日剧情）：commu_skip 认得出底栏、点 SKIP。"""
    import os

    from hiro.runtime.frame import Frame

    import cv2

    p = (
        Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures"))
        / "pages"
        / "birthday-commu-skip-win-dmm-20261207.jpg"
    )
    if not p.exists():
        pytest.skip(f"没有 {p.name}")
    img = cv2.imread(str(p))
    taps = []
    rt = NS(device=NS(tap=lambda x, y: taps.append((x, y))), screen=NS(shot=lambda: NS(img=img)))
    assert scenes.commu_skip(rt, Frame(img, 0.0)) and len(taps) == 1 and taps[0][1] > 1120 and taps[0][0] < 360


CONFIRM = [
    T("スキップ確認", 360, 500),
    T("未読のコミュです", 360, 600),
    T("キャンセル", 200, 800),
    T("決定", 520, 800),
]


def test_unread_skip_confirm_then_home(monkeypatch):
    """生日剧情多半没看过：点 SKIP 后弹「スキップ確認：未読のコミュです」。回首页的 rt.drive 中断层不处理它（主循环靠 play.py 里的
    first_run_settings），原来会卡在确认框上 60 秒停（#422 review）。HIRO_UNREAD_STORY 缺省 skip：点「決定」再回首页。"""
    monkeypatch.delenv("HIRO_UNREAD_STORY", raising=False)
    taps = []
    shown = {"screen": BAR}
    monkeypatch.setattr(nav, "at_home", lambda f: bool(f.texts) and f.texts[0].text == "ホーム")
    monkeypatch.setattr(nav, "at_title_screen", lambda f: False)
    monkeypatch.setattr(nav, "home_button", lambda f: None)
    monkeypatch.setattr(nav, "tower_back", lambda f: None)
    monkeypatch.setattr(scenes, "screen_texts", lambda img: shown["screen"])
    frames = [NS(texts=BAR, img=None), NS(texts=CONFIRM, img=None), NS(texts=[T("ホーム", 360, 1200)], img=None)]

    t = [0.0]

    def drive(step, timeout, what):
        for f in frames:
            t[0] += nav.SKIP_SETTLE_S
            shown["screen"] = f.texts
            if (r := step(f)) is not None:
                return r
        raise AssertionError("没回到首页")

    rt = NS(drive=drive, clock=lambda: t[0], device=NS(tap=lambda x, y: taps.append((x, y))),
            screen=NS(shot=lambda: NS(img=None)), sleep=lambda s: None, session=None)  # fmt: skip
    home = nav.goto_home(rt)
    assert home.texts[0].text == "ホーム" and taps == [(200, 1200), (520, 800)]


def test_home_right_after_skip_waits_for_birthday_overlay(monkeypatch):
    """N257 实机（9580c0c 12-07）：生日剧情 SKIP 后约 5 s，首页上盖出「メディアへ」浮层（橙色按钮压在「プロデュース」上、下方白色 ✕）。
    SKIP 后马上认到首页就返回的话，浮层随后盖上来，开局点「プロデュース」会点进メディア页。SKIP 后 SKIP_SETTLE_S 内的首页不算，
    浮层出来时 home_button（✕，实测 0.98）点掉，之后的首页才返回。"""
    t = [0.0]
    taps = []
    HOME = [T("ホーム", 360, 1200)]
    OVERLAY = [T("メディアへ", 383, 1056), T("×", 359, 1193)]
    monkeypatch.setattr(nav, "at_home", lambda f: f.texts is HOME)
    monkeypatch.setattr(nav, "at_title_screen", lambda f: False)
    monkeypatch.setattr(nav, "home_button", lambda f: "x" if f.texts is OVERLAY else None)
    monkeypatch.setattr(nav, "tap_match", lambda rt, m: taps.append("✕"))
    monkeypatch.setattr(nav, "tower_back", lambda f: None)
    monkeypatch.setattr(scenes, "screen_texts", lambda img: BAR)
    frames = [(0.0, BAR), (1.0, HOME), (5.0, OVERLAY), (6.0, HOME), (nav.SKIP_SETTLE_S + 0.5, HOME)]

    def drive(step, timeout, what):
        for at, texts in frames:
            t[0] = at
            if (r := step(NS(texts=texts, img=None))) is not None:
                return r
        raise AssertionError("没回到首页")

    rt = NS(drive=drive, clock=lambda: t[0], device=NS(tap=lambda x, y: taps.append((x, y))),
            screen=NS(shot=lambda: NS(img=None)), sleep=lambda s: None, session=None)  # fmt: skip
    home = nav.goto_home(rt)
    assert home.texts is HOME and t[0] == nav.SKIP_SETTLE_S + 0.5 and taps == [(200, 1200), "✕"]


def test_birthday_overlay_close_is_home_button_on_real_frame():
    """实机（Windows DMM 12-07，整屏截图裁出游戏区缩到 720x1280）：浮层不是首页，home_button 认的是下方 ✕（不是「メディアへ」）。"""
    import os

    from hiro.runtime.frame import Frame

    import cv2

    p = (
        Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures"))
        / "pages"
        / "birthday-media-overlay-win-dmm-20261207.png"
    )
    if not p.exists():
        pytest.skip(f"没有 {p.name}")
    f = Frame(cv2.imread(str(p)), 0.0)
    m = nav.home_button(f)
    assert not nav.at_home(f) and m is not None and abs(m.rect.center.x - 360) < 30 and m.rect.center.y > 1150
