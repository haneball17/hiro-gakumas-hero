"""N320（12-13 MuMu 账号 2 scan-account）：登录奖励页（送ジュエル 100）Windows 缺省 OCR（SIMD）把标题读成「ログインボーナズ」，
回首页的登录奖励步骤要求精确子串，一下不点，「回首页：60s 没完成」。现在标题按容错匹配。"""

from types import SimpleNamespace as NS

from hiro.loop.date_change import BLANK_TAP, is_login_bonus
from hiro.runtime import nav

# 12-13 Windows 上 SIMD 对这一帧（date_change/login-bonus-jewel-mumu-20261213.png）实际读到的字
SIMD_TEXTS = ["个", "口", "LOGINBONUS", "ログインボーナズ", "个", "火", "100", "ジュエル", "300日ログインまで", "あと7日",
              "1,000", "5,000", "1,300", "00", "1,500", "100", "100"]  # fmt: skip


def _frame(texts):
    return NS(texts=[NS(text=t) for t in texts])


def test_is_login_bonus_tolerates_one_char():
    assert is_login_bonus("ログインボーナス")
    assert is_login_bonus("ログインボーナズ")
    assert not is_login_bonus("300日ログインまで")
    assert not is_login_bonus("ボーナス")


def test_login_bonus_step_taps_on_simd_reading():
    assert nav._login_bonus_step(_frame(SIMD_TEXTS)) == BLANK_TAP


def test_login_bonus_step_still_refuses_purchase_pages():
    assert nav._login_bonus_step(_frame([*SIMD_TEXTS, "ガシャ", "10回引く"])) is None
    assert nav._login_bonus_step(_frame(["ホーム", "プロデュース"])) is None
