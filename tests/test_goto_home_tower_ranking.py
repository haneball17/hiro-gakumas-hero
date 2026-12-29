"""N338（12-15 MuMu job 20261215-040856-683f）：上一个任务停在偶像之路过关名次页（N336 停机留下的，只有「次へ」），
下一个任务开局核对账号时回首页：goto_home 只认 ⌂ / ✕ / 「一覧に戻る」，这一页一个都没有，60 秒「回首页没完成」停。
现在认出过关名次页就点「次へ」（到 CLEAR 结果页，那里有「一覧に戻る」，照常回首页）。名次和分数早已结算，点「次へ」不改结果。

初 / N.I.A 的考试结果页也是 1st–6th + Pt +「次へ」：左上有「合格 / 不合格」、右上有建议气泡，这种页不点（培育里点「次へ」会往下走）。"""

from pathlib import Path
from types import SimpleNamespace as NS

from hiro.runtime import nav
from hiro.vision.ocr import Box, Text

import pytest

FIX = Path(__file__).with_name("fixtures")


def T(text, box):
    return Text(text, Box(*box))


# 实机 MuMu（Windows SIMD）过关名次页的整屏 OCR（同 tests/test_tower_ranking_badge_n336.py）：「2位」徽章读成「R」「8」
BADGE_UNREAD = [
    ("R", (54, 180, 67, 193)), ("8", (56, 193, 70, 207)), ("華月ゆりか", (214, 332, 358, 362)), ("1st", (38, 339, 130, 405)),
    ("61,725Pt", (213, 380, 335, 410)), ("篠澤広", (213, 475, 307, 509)), ("2nd", (31, 481, 146, 556)), ("ログ", (607, 502, 657, 531)),
    ("59,176Pt", (213, 524, 335, 554)), ("風間りおん", (214, 619, 360, 652)), ("3rd", (33, 622, 135, 696)),
    ("45,824Pt", (214, 668, 335, 698)), ("神崎けい", (212, 763, 333, 796)), ("4th", (38, 784, 127, 837)),
    ("29,813Pt", (214, 812, 335, 840)), ("白崎あいり", (216, 909, 356, 939)), ("5th", (33, 911, 133, 985)),
    ("14,943Pt", (214, 956, 335, 986)), ("宮地こはる", (214, 1053, 356, 1083)), ("次へ", (347, 1140, 413, 1178)),
]  # fmt: skip
BADGE_READ = [("2", (81, 147, 139, 219)), ("位", (128, 187, 157, 216))] + BADGE_UNREAD[2:]
# 初 / N.I.A 考试结果页（tests/fixtures/nia/n221-result-free-retry-mac-20261204.jpg 的样子）
PRODUCE_RESULT = [
    ("不合格", (40, 140, 170, 180)), ("ビジュアルに差があったみたいです", (280, 130, 600, 160)),
    ("ビジュアルレッスンで強化しましょう", (280, 160, 610, 190)),
    ("有馬りおん", (214, 292, 360, 322)), ("1st", (38, 300, 130, 366)), ("9,822Pt", (214, 340, 320, 370)),
    ("花海咲季", (214, 436, 330, 466)), ("2nd", (31, 442, 146, 516)), ("ログ", (607, 462, 657, 491)), ("9,492Pt", (214, 484, 320, 514)),
    ("波野蘭", (214, 580, 310, 610)), ("3rd", (33, 584, 135, 656)), ("6,272Pt", (214, 628, 320, 658)),
    ("鷹宮ミサ", (214, 724, 330, 754)), ("4th", (38, 744, 127, 797)), ("3,517Pt", (214, 772, 320, 802)),
    ("再挑戦", (95, 1118, 165, 1150)), ("次へ", (350, 1115, 412, 1150)),
]  # fmt: skip
RESULT_PAGE = [("CLEAR", (260, 200, 460, 260)), ("一覧に戻る", (420, 1180, 560, 1210))]
HOME = [("ホーム", (320, 1186, 400, 1214))]


def _frame(boxes):
    return NS(texts=[T(t, b) for t, b in boxes], img=None)


def _drive(monkeypatch, frames):
    taps = []
    monkeypatch.setattr(nav, "at_home", lambda f: bool(f.texts) and f.texts[0].text == "ホーム")
    monkeypatch.setattr(nav, "at_title_screen", lambda f: False)
    monkeypatch.setattr(nav, "home_button", lambda f: None)

    def drive(step, timeout, what):
        for f in frames:
            if (r := step(f)) is not None:
                return r
        raise AssertionError("没回到首页")

    rt = NS(drive=drive, device=NS(tap=lambda x, y: taps.append((x, y))))
    return nav.goto_home(rt), taps


def test_passed_ranking_taps_next_then_back(monkeypatch):
    for ranking in (BADGE_UNREAD, BADGE_READ):
        home, taps = _drive(monkeypatch, [_frame(ranking), _frame(RESULT_PAGE), _frame(HOME)])
        assert home.texts[0].text == "ホーム"
        assert taps == [(380, 1159), (490, 1195)]  # 「次へ」，再「一覧に戻る」


def test_produce_exam_result_is_not_tapped():
    """培育的考试结果页：不点「次へ」（也不点「再挑戦」）。"""
    assert nav._tower_ranking_next(_frame(PRODUCE_RESULT)) is None
    passed = [b for b in PRODUCE_RESULT if b[0] != "不合格"] + [("合格", (40, 140, 140, 180))]
    assert nav._tower_ranking_next(_frame(passed)) is None
    no_title = [b for b in PRODUCE_RESULT if b[0] != "不合格"]  # 标题没读到，只剩右上的建议气泡：照样不点
    assert nav._tower_ranking_next(_frame(no_title)) is None


def test_ranking_without_next_is_not_tapped():
    assert nav._tower_ranking_next(_frame([b for b in BADGE_UNREAD if b[0] != "次へ"])) is None


def test_produce_result_without_title_or_retry_needs_menu_key():
    """「合格」「再挑戦」都没读到时，右下的「≡」菜单键也能挡住（培育页才有）。"""
    boxes = [b for b in PRODUCE_RESULT if b[0] not in ("不合格", "再挑戦") and b[1][1] > 230]
    import numpy as np

    img = np.full((1280, 720, 3), 40, np.uint8)
    for y in (1190, 1205, 1220):
        img[y - 2 : y + 3, 630:680] = 255  # 三道白横条
    assert nav._tower_ranking_next(NS(texts=[T(t, b) for t, b in boxes], img=img)) is None
    assert nav._tower_ranking_next(NS(texts=[T(t, b) for t, b in boxes], img=np.full((1280, 720, 3), 90, np.uint8)))


@pytest.mark.parametrize(
    ("name", "tap"),
    [
        ("tower/pages/ranking-badge-unread-mumu-20261215.png", True),  # N338 那一页（MuMu 实机）
        ("tower/pages/40_after_r1_stop.png", True),  # 过关名次页（Mac）
        ("pages/hajime-exam-result.jpg", False),  # 初的考试结果页：有「1位」徽章、「再挑戦」和右下「≡」
        ("nia/n221-result-free-retry-mac-20261204.jpg", False),  # N.I.A 不合格结果页
    ],
)
def test_real_frames(name, tap):
    from hiro.runtime.frame import Frame

    import cv2

    p = FIX / name
    if not p.exists():
        pytest.skip(f"没有 {name}")
    img = cv2.resize(cv2.imread(str(p)), (720, 1280))
    assert (nav._tower_ranking_next(Frame(img, 0.0)) is not None) is tap
    assert nav._produce_menu_key(img) is (not tap)
