"""N151（12-02 Mac 探索第 16 张）：日切换后续跑，游戏停在每日登录奖励页（ログインボーナス，送サポート強化Pt 等），
续跑入口判页认成 DIALOG（area produce）就当「已在培育内」开主循环；主循环里没有首页处理器，LLM 把首页的「課題」TAP 横幅
当成「プロデュース中」点进初星課題，一路点到「挑戦する」弹窗才停（181 s 停机）。续跑入口先认每日登录奖励、点空白翻掉。"""

from hiro.loop.date_change import BLANK_TAP
from hiro.runtime import finish
from hiro.vision.classify import PageHit
from hiro.vision.ocr import Box, Text

from test_opening import HOME, frame, rig  # 同目录

BONUS = ["LOGINBONUS", "ログインボーナス", "サポート強化Pt", "300日ログインまで", "あと12日", "1,000"]


def T(text, x, y):
    return Text(text, Box(x - 20, y - 10, x + 20, y + 10))


def test_resume_taps_through_daily_login_bonus_first(monkeypatch):
    monkeypatch.setattr("hiro.vision.quick.quick_page", lambda img: None)
    monkeypatch.setattr("hiro.vision.classify.classify_scene", lambda img: PageHit("DIALOG", "pixel"))  # 实机判成这样
    bonus = frame({}, [T(t, 360, 100 + 80 * i) for i, t in enumerate(BONUS)])
    dlg = frame({}, [T("プロデュース再開", 360, 500), T("キャンセル", 200, 1160), T("再開する", 500, 1160)])

    def on_tap(taps):
        return {1: [frame(HOME)], 2: [dlg]}.get(len(taps), [frame({})])

    rt, _ = rig(monkeypatch, [bonus], on_tap=on_tap)
    assert finish.resume_produce(rt) == "resumed"  # 原来：第一帧就 already，开主循环
    assert rt.raw_device.taps[0] == BLANK_TAP


def test_real_frame_is_daily_login_bonus():
    """实机帧（12-02 04:08 Mac）：OCR 读出来走每日登录奖励这条。"""
    from pathlib import Path

    from hiro.runtime import nav
    from hiro.runtime.frame import Frame

    import cv2
    import pytest

    p = Path(__file__).with_name("fixtures") / "pages" / "login-bonus-daily-resume-mac-20261202.png"
    if not p.exists():
        pytest.skip(f"没有 {p.name}")
    assert nav._login_bonus_step(Frame(cv2.imread(str(p)), 0.0)) == BLANK_TAP
