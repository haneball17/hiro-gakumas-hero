"""N199（12-03 用户定）：N.I.A 试镜不合格，免费用完也自动用再挑戦チケット（同 H.I.F），绝不花ジュエル。
「再挑戦確認：再挑戦が可能ですが本当に終了しますか」框（程序决定不再挑戦后点了次へ）：不替用户选「プロデュース終了」，停下写明。"""

from pathlib import Path

from hiro.loop.errors import ResumeBlocked

import pytest

FIX = Path(__file__).parent / "fixtures"


def test_nia_click_retry_allows_ticket():
    import inspect

    from hiro.runtime import nia_sample

    src = inspect.getsource(nia_sample)
    assert "free_only=True" not in src


def test_retry_end_confirm_stops_with_reason():
    from hiro.runtime import interrupts
    from hiro.vision.ocr import screen_texts

    import cv2

    p = FIX / "nia" / "retry-end-confirm-mac-20261203.png"
    if not p.exists():
        pytest.skip("需要实机截图")
    img = cv2.imread(str(p))

    from types import SimpleNamespace as NS

    f = NS(has_dialog=True, dialog={"title": "再挑戦確認"}, texts=screen_texts(img))
    with pytest.raises(ResumeBlocked, match="プロデュース終了"):
        interrupts.retry_end_confirm(f, object())


def test_retry_end_confirm_ignores_other_dialogs():
    from types import SimpleNamespace as NS

    from hiro.runtime import interrupts

    f = NS(has_dialog=True, dialog={"title": "確認"}, texts=[])
    assert interrupts.retry_end_confirm(f, object()) is None


def _core(left_text, *, used=0, cap=3, allowed=True):
    from types import SimpleNamespace as NS

    import hiro.produce.hif as hif

    c = hif.HifCore.__new__(hif.HifCore)
    c.retry_allowed = lambda: allowed
    c._retries_so_far = lambda label: used
    c.retry_cap = lambda: cap
    return c, [NS(text=left_text)]


def test_end_produce_blocked_when_retry_left(monkeypatch):
    """N200：画面还有「あと1回」、没到上限、允许再挑戦：不替用户点「プロデュース終了」。"""
    c, texts = _core("あと1回")
    monkeypatch.setattr("hiro.vision.ocr.screen_texts", lambda img: texts)
    why = c._end_produce_blocked("nia-mid1", None)
    assert why and "プロデュース終了" in why


@pytest.mark.parametrize(
    ("text", "used", "allowed"), [("あと0回", 0, True), ("あと1回", 3, True), ("あと1回", 0, False)]
)
def test_end_produce_allowed_when_no_retry(monkeypatch, text, used, allowed):
    c, texts = _core(text, used=used, allowed=allowed)
    monkeypatch.setattr("hiro.vision.ocr.screen_texts", lambda img: texts)
    assert c._end_produce_blocked("nia-mid1", None) is None


def test_end_produce_blocked_when_left_unreadable(monkeypatch):
    """读不出「あと N回」（两次截图都读不出）：不替用户点「プロデュース終了」（CodeRabbit #351）。"""
    from types import SimpleNamespace as NS

    import hiro.produce.hif as hif

    c, _ = _core("リザルト")
    monkeypatch.setattr("hiro.vision.ocr.screen_texts", lambda img: [NS(text="リザルト")])
    monkeypatch.setattr(hif, "device", NS(screenshot=lambda: None))
    why = c._end_produce_blocked("nia-mid1", None)
    assert why and "读不出" in why


def _confirm_core(monkeypatch, frames):
    """_click_retry 的替身环境：frames 依次是每次截图读到的文字（(text, (x, y)) 列表），用完重复最后一帧。"""
    from types import SimpleNamespace as NS

    import hiro.produce.hif as hif

    c = hif.HifCore.__new__(hif.HifCore)
    c.retry_cap = lambda: 3
    c._retries_so_far = lambda label: 0
    c.RETRY_CONFIRM_WAIT = 0.3
    notes, clicks = [], []
    c.s = NS(note=notes.append)
    q = list(frames)

    from collections import namedtuple

    pt = namedtuple("pt", "x y")

    def box(t, x, y):
        return NS(text=t, rect=NS(center=pt(x, y)))

    def texts(img):
        cur = q.pop(0) if len(q) > 1 else q[0]
        return [box(t, x, y) for t, (x, y) in cur]

    monkeypatch.setattr(hif, "screen_texts", texts)
    monkeypatch.setattr(hif, "device", NS(screenshot=lambda: None, click=lambda x, y: clicks.append((x, y))))
    monkeypatch.setattr(hif, "sleep", lambda s: None)
    btn = box("再挑戦", 360, 1000)
    return c, btn, notes, clicks


def test_nia_confirm_without_known_cost_is_cancelled(monkeypatch):
    """N.I.A（require_cost）：确认框读不出用免费还是券（也没读出ジュエル）：不点「決定」，点キャンセル、不算再挑戦。"""
    frame = [("再挑戦しますか？", (360, 500)), ("キャンセル", (200, 900)), ("決定", (520, 900))]
    c, btn, notes, clicks = _confirm_core(monkeypatch, [frame])
    assert c._click_retry("nia-mid2", btn, [], require_cost=True) is None
    assert (520, 900) not in clicks and (200, 900) in clicks
    assert any("读不出" in n for n in notes)


def test_nia_confirm_with_ticket_cost_is_confirmed(monkeypatch):
    """读到要用券：照常点「決定」，记成 ticket。"""
    frame = [("再挑戦チケットを使用して再挑戦しますか？", (360, 500)), ("所持", (200, 640)), ("209", (420, 640)), ("208", (560, 640)),
             ("キャンセル", (200, 900)), ("決定", (520, 900))]  # fmt: skip
    c, btn, _notes, clicks = _confirm_core(monkeypatch, [frame, []])
    assert c._click_retry("nia-mid2", btn, [], require_cost=True) == "ticket"
    assert (520, 900) in clicks


def test_real_retry_confirm_frame_has_known_cost():
    """实机再挑戦确认框（免费那次：所持 267 → 267）真跑 OCR 能读出花费，require_cost 不会把正常的再挑戦拦下。"""
    from hiro.produce.hif import retry_cost
    from hiro.vision.ocr import screen_texts

    import cv2

    p = FIX / "pages" / "dialog-retry-confirm-main20.jpg"
    if not p.exists():
        pytest.skip("需要实机截图")
    assert retry_cost(screen_texts(cv2.imread(str(p)))) == "free"


def test_nia_result_page_free_hint_does_not_confirm_unknown_dialog(monkeypatch):
    """结果页有「無料」，但确认框读不出花费：仍不点「決定」（结果页的提示不替确认框作证，CodeRabbit #351）。"""
    from types import SimpleNamespace as NS

    frame = [("再挑戦しますか？", (360, 500)), ("キャンセル", (200, 900)), ("決定", (520, 900))]
    c, btn, _notes, clicks = _confirm_core(monkeypatch, [frame])
    result_page = [NS(text="本日あと1回無料")]
    assert c._click_retry("nia-mid2", btn, result_page, require_cost=True) is None
    assert (520, 900) not in clicks and (200, 900) in clicks


def test_nia_ticket_name_without_counts_is_confirmed(monkeypatch):
    """确认框读到「再挑戦チケット…」但漏读所持张数：认成用券、照常确认（CodeRabbit #351）。"""
    frame = [
        ("再挑戦チケットを消費して、試験に再挑戦しますか?", (360, 500)),
        ("キャンセル", (200, 900)),
        ("決定", (520, 900)),
    ]
    c, btn, _notes, clicks = _confirm_core(monkeypatch, [frame, []])
    assert c._click_retry("nia-mid2", btn, [], require_cost=True) == "ticket"
    assert (520, 900) in clicks


def test_jewel_dialog_with_ticket_words_is_cancelled(monkeypatch):
    """确认框同时有チケット和ジュエル：ジュエル优先，取消。"""
    frame = [("再挑戦チケットが不足しています ジュエルを消費して再挑戦しますか？", (360, 500)), ("キャンセル", (200, 900)),
             ("決定", (520, 900))]  # fmt: skip
    c, btn, _notes, clicks = _confirm_core(monkeypatch, [frame])
    assert c._click_retry("nia-mid2", btn, [], require_cost=True) is None
    assert (520, 900) not in clicks


def test_nia_known_cost_but_no_confirm_button_is_not_success(monkeypatch):
    """读到要用券，但时限内没找到「決定」：不算再挑戦成功，取消（CodeRabbit #351）。"""
    frame = [("再挑戦チケットを消費して、試験に再挑戦しますか?", (360, 500)), ("キャンセル", (200, 900))]
    c, btn, notes, clicks = _confirm_core(monkeypatch, [frame])
    assert c._click_retry("nia-mid2", btn, [], require_cost=True) is None
    assert (200, 900) in clicks and any("没找到确认键" in n for n in notes)
