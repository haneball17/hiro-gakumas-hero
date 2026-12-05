"""N130（12-01 Mac 探索环境）：认证错误回标题再进来，停在每日「ログインボーナス」页（マニー 5,000、ジュエル 等，没有按钮），
回首页只认首页按钮 / ✕，60 秒「回首页没完成」。现在点上方空白翻页；有购买字样不点。"""

from pathlib import Path
from types import SimpleNamespace as NS

from hiro.loop.date_change import BLANK_TAP
from hiro.runtime import nav

import pytest


def _frame(texts):
    return NS(texts=[NS(text=t) for t in texts], img=None)


BONUS = ["LOGINBONUS", "ログインボーナス", "5,000", "マニー", "300日ログインまで", "あと13日", "1,000"]


def _drive_through(monkeypatch, frames):
    taps = []
    monkeypatch.setattr(nav, "at_home", lambda f: f.texts and f.texts[0].text == "ホーム")
    monkeypatch.setattr(nav, "at_title_screen", lambda f: False)
    monkeypatch.setattr(nav, "home_button", lambda f: None)
    monkeypatch.setattr(nav, "tower_back", lambda f: None)

    def drive(step, timeout, what):
        for f in frames:
            if (r := step(f)) is not None:
                return r
        raise AssertionError("没回到首页")

    return nav.goto_home(NS(drive=drive, device=NS(tap=lambda x, y: taps.append((x, y))))), taps


def test_login_bonus_tapped_then_home(monkeypatch):
    home, taps = _drive_through(monkeypatch, [_frame(BONUS), _frame(BONUS), _frame(["ホーム"])])
    assert home.texts[0].text == "ホーム" and taps == [BLANK_TAP, BLANK_TAP]


def test_login_bonus_with_purchase_not_tapped(monkeypatch):
    _, taps = _drive_through(monkeypatch, [_frame([*BONUS, "購入する"]), _frame(["ホーム"])])
    assert taps == []


def test_real_daily_login_bonus_frame():
    """实机帧（Mac 12-01，N130 那一页）：OCR 读出来走登录奖励这条。"""
    from hiro.runtime.frame import Frame

    import cv2

    p = Path(__file__).with_name("fixtures") / "pages" / "login-bonus-daily-mac-20261201.png"
    if not p.exists():
        pytest.skip(f"没有 {p.name}")
    assert nav._login_bonus_step(Frame(cv2.imread(str(p)), 0.0)) == BLANK_TAP
