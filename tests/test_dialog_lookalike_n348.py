"""N348（12-15 DMM 第 105 张 c3c9，9580c0c）：不是弹窗的演出帧被 read_dialog 当成弹窗（kind=other），没有处理器，
每次空等 3–5 s 再交 LLM，LLM 都回 tap_blank。12-01 以来 DMM 199 个 job 交 LLM 160 次，DIALOG 112 次，大头是这两种：
- 自主レッスン 后的「パラメータボーナス」演出：发光大字的橙色描边被当成标题条（标题读成「パラメータボー」「一」」「小」）；
- 选拔「オーディションクリア」1 位：台词框上的名牌（「星南」）被当成标题条。
判页时认出来，改判 TRANSITION（kind=dialog_lookalike），推进时点一下角落；画面上有按钮 / 危险字样就照旧当弹窗（宁可交 LLM）。"""

from pathlib import Path
from types import SimpleNamespace as NS

from hiro.vision import pages

import pytest

FIX = Path(__file__).with_name("fixtures")
LOOKALIKE = FIX / "dialog_lookalike"
SHOWS = {
    "c3c9-00140-150805-dmm-20261215.jpg": "param_bonus",
    "c3c9-01875-152318-dmm-20261215.jpg": "param_bonus",
    "c3c9-02084-152537-dmm-20261215.jpg": "param_bonus",
    "c3c9-00870-151432-dmm-20261215.jpg": "exam_clear",
    "c3c9-01782-152228-dmm-20261215.jpg": "exam_clear",
    "audition-clear-china-mac-20261203.jpg": "exam_clear",  # MBA LLM 兜底留档：オーディションクリア，名牌「千奈」
    "exam-clear-kotone-mac-20261202.jpg": "exam_clear",  # 初 最終試験「試験クリア」（OCR 读成「式験クリア」），名牌「ことね」
}
# 真弹窗 / 不能乱点的页（kind=other 的、正文带「ボーナス」「クリア」「オーディション」的）：都还是 DIALOG
REAL = [
    "ap_refill/ap-short-win12.png",
    "pages/support-event-effect-mac-20261201.jpg",
    "date_change/data-update-win4-206.jpg",
    "drink_discard/q8r1-03-discard-confirm.jpg",
    "support_upgrade/detail-capped-dmm.jpg",  # 正文「ダンスパラメータボーナス」
    "tower/pages/05_layer_info.png",  # 「1位でクリア」
    "pages/nia-sales-place-expanded.png",  # 「大成功ボーナス」，要选营业地点
    "pages/login-bonus-daily-mac-20261201.png",
    "pages/photo-confirm-over-page-dmm-20261130.jpg",  # 标题「確認」、下方白色框体只有 0.28
    "nia/n221-retry-dialog-mac-20261204.jpg",  # 正文「オーディション」
]


def _img(p):
    if not p.exists():
        pytest.skip(f"私有实机帧 {p.name} 不在")
    import cv2

    img = cv2.imread(str(p))
    assert img is not None, p
    return img if img.shape[:2] == (1280, 720) else cv2.resize(img, (720, 1280))


@pytest.mark.parametrize(("name", "what"), list(SHOWS.items()))
def test_show_frames_are_not_dialogs(name, what):
    hit = pages._classify_page(_img(LOOKALIKE / name))
    assert hit is not None and hit[0] == "TRANSITION"
    assert hit[1]["kind"] == "dialog_lookalike" and hit[1]["what"] == what


@pytest.mark.parametrize("rel", REAL)
def test_real_dialogs_stay_dialogs(rel):
    hit = pages._classify_page(_img(FIX / rel))
    assert hit is None or hit[0] != "TRANSITION" or hit[1].get("kind") != "dialog_lookalike"


def _box(text, y):
    return (text, (100, y - 15, 500, y + 15))


def test_button_or_danger_words_keep_it_a_dialog():
    """同样的字，画面上另有按钮（キャンセル / はい / 閉じる…）或危险字样：不认成演出。"""
    d = {"kind": "other", "danger": False, "y": 1025}
    bonus = [_box("パラメータボーナス", 1005)]
    assert pages.dialog_lookalike(d, bonus) == "param_bonus"
    for w in ("キャンセル", "はい", "閉じる", "決定", "購入", "リタイア"):
        assert pages.dialog_lookalike(d, [*bonus, _box(w, 1150)]) is None, w
    assert pages.dialog_lookalike({**d, "kind": "turn_end"}, bonus) is None  # 认出了是哪种框
    assert pages.dialog_lookalike({**d, "danger": True}, bonus) is None
    assert pages.dialog_lookalike({**d, "y": 600}, bonus) is None  # 字不在标题条那一行


def test_exam_clear_needs_title_on_top_and_band_below():
    d = {"kind": "other", "danger": False, "y": 929}
    top = [_box("オーディションクリア", 228)]
    assert pages.dialog_lookalike(d, top) == "exam_clear"
    for misread in ("オーディショ父クリア", "オーディショ父タリア", "式験クリア", "試験クリア"):  # 实机帧上的读法
        assert pages.dialog_lookalike(d, [_box(misread, 227)]) == "exam_clear", misread
    assert pages.dialog_lookalike(d, [_box("オーディションクリア", 700)]) is None  # 不在画面上方
    assert pages.dialog_lookalike({**d, "y": 300}, top) is None  # 标题条在上方：可能是真弹窗
    assert pages.dialog_lookalike(d, [_box("1次オーディション", 122)]) is None  # 左上角的徽章，不是「クリア」


def test_advance_taps_corner_on_lookalike_even_with_header(monkeypatch):
    """dialog_lookalike 帧上 dialog_header 仍然认得出「标题条」：burst 见到它就一下不点，要直接点角落。"""
    from hiro.loop import advance as adv
    from hiro.runtime import play

    taps = []
    rt = NS(device=NS(tap=lambda x, y: taps.append((x, y))), screen=NS(shot=lambda: None), sleep=lambda s: None)
    hit = NS(name="TRANSITION", fields={"kind": "dialog_lookalike", "what": "param_bonus"})
    import numpy as np

    frame = NS(img=np.zeros((1280, 720, 3), np.uint8), t=0.0, texts=[NS(text="パラメータボーナス")])
    assert play.advance(rt, frame, hit) is True and taps == [adv.ADVANCE_TAP]
    taps.clear()
    frame.texts = [NS(text="パラメータボーナス"), NS(text="キャンセル")]
    assert play.advance(rt, frame, hit) is False and taps == []


@pytest.mark.parametrize("ok", ["OK", "ＯＫ", "ok", "Ok", "ｏｋ"])
def test_stop_word_matched_after_nfkc_and_upper(ok):
    """停止词比之前先 NFKC + 大写：全角「ＯＫ」、小写「ok」也算按钮（CodeRabbit #624）。"""
    d = {"kind": "other", "danger": False, "y": 1025}
    bonus = [_box("パラメータボーナス", 1005)]
    assert pages.dialog_lookalike(d, [*bonus, _box(ok, 1150)]) is None, ok
    assert pages.lookalike_blocked(["パラメータボーナス", ok]) is not None, ok


def test_lookalike_blocked_none_on_show_texts():
    assert pages.lookalike_blocked(["パラメータボーナス", "Vo.+30", "オーディションクリア", "1位"]) is None


@pytest.mark.parametrize("word", ["OK", "ＯＫ", "ok", "スキップ", "使用", "開始する"])
def test_advance_recheck_uses_lookalike_stop_words(word, monkeypatch):
    """advance 的复核和判页用同一份停止词（含 adv.BLOCK_WORDS 没有的 OK / スキップ / 使用 / 開始する），同样归一化。"""
    from hiro.loop import advance as adv
    from hiro.runtime import play

    taps = []
    rt = NS(device=NS(tap=lambda x, y: taps.append((x, y))), screen=NS(shot=lambda: None), sleep=lambda s: None)
    hit = NS(name="TRANSITION", fields={"kind": "dialog_lookalike", "what": "param_bonus"})
    import numpy as np

    frame = NS(img=np.zeros((1280, 720, 3), np.uint8), t=0.0, texts=[NS(text="パラメータボーナス"), NS(text=word)])
    assert adv.blocked([word]) is None  # BLOCK_WORDS 里没有：只靠 adv.blocked 会点下去
    assert play.advance(rt, frame, hit) is False and taps == [], word
