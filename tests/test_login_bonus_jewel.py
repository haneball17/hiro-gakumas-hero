"""N119（11-30 Mac G1r10 rc.18）：开局途中 JST 05:00 换日 → 点「タイトルへ」→ 回首页路上「ログインボーナス」页送 100 ジュエル，
「ジュエル」命中购买字样，程序「不点空白，等閉じる」——这一页没有閉じる，240 秒停机。登录奖励页的ジュエル是奖励，点空白翻页；
真有購入 / 円 / ガシャ 之类再不点。"""

from hiro.loop import date_change

import pytest

LOGIN_BONUS = ["LOGIN BONUS", "ログインボーナス", "100", "ジュエル", "300日ログインまで", "あと14日", "1,000", "5,000"]


def _boxes(texts):
    return [(t, 0.9, (100, 100 + 60 * i, 600, 140 + 60 * i)) for i, t in enumerate(texts)]


def _recover(texts):
    clicks = []
    seen = iter([False, True])
    date_change.recover_to_home(
        lambda: object(),
        lambda x, y: clicks.append((x, y)),
        lambda img: _boxes(texts),
        lambda img: next(seen),
        clock=lambda: 0.0,
        sleep=lambda s: None,
    )
    return clicks


def test_login_bonus_with_jewel_reward_taps_blank():
    assert _recover(LOGIN_BONUS) == [date_change.BLANK_TAP]


def test_login_bonus_with_purchase_button_waits():
    assert _recover([*LOGIN_BONUS, "購入する"]) == []


def test_plain_jewel_page_still_waits():
    assert _recover(["ジュエル", "ショップ"]) == []


def test_real_login_bonus_frame():
    """实机帧（Mac PlayCover 11-30）：OCR 读出来的字走登录奖励这条，点空白。"""
    from pathlib import Path

    from hiro.vision.ocr import ocr_boxes

    import cv2

    p = Path(__file__).with_name("fixtures") / "pages" / "login-bonus-jewel-mac-20261130.jpg"
    if not p.exists():
        pytest.skip(f"没有 {p.name}")
    texts = [t for t, _, _ in ocr_boxes(cv2.imread(str(p)))]
    assert _recover(texts) == [date_change.BLANK_TAP]
