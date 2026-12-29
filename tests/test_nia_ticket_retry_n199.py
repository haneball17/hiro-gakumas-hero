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


def _declined_r2(monkeypatch):
    """12-03 千奈本战 R2：第 2 名、离第 1 差 95 万（本轮分 4.25 万），_finals_retry 决定不再挑戦，然后点「次へ」弹出「再挑戦確認」。"""
    from types import SimpleNamespace as NS

    import hiro.produce.hif as hif

    c, texts = _core("あと1回")
    c.s = NS(note=lambda m: None)
    c._handoff_retry = lambda label: False
    c._retry_gap_max = lambda: 0.3
    c._gap_to_first = lambda f: (951_414, 22.37)
    final = {"kind": "final", "rank": 2, "outcome": "敗退", "score": 942_000, "round_score": 42_537}
    monkeypatch.setattr("hiro.vision.pages.classify_page", lambda img: ("HIF_FINALS_RANKING", final))
    monkeypatch.setattr("hiro.vision.ocr.screen_texts", lambda img: texts)
    monkeypatch.setattr(hif, "screen_texts", lambda img: texts)
    assert c._finals_retry(None, "r2") is False
    return c


def test_end_produce_blocked_after_declined_retry_says_why(monkeypatch):
    """程序自己决定不再挑戦（差距太大）后，停机说明不能写「程序没有点上再挑戦」，要写决定了不再挑戦和原因；照旧不替用户点「プロデュース終了」。"""
    c = _declined_r2(monkeypatch)
    why = c._end_produce_blocked("r2", None)
    assert why
    assert "没有点上" not in why
    assert "不再挑戦" in why and "差距太大" in why and "951,414" in why
    assert "プロデュース終了" in why


def test_end_produce_blocked_declined_other_exam_keeps_default(monkeypatch):
    """不再挑戦是 R2 定的：R1 的确认框照旧按「没点上」说。"""
    c = _declined_r2(monkeypatch)
    why = c._end_produce_blocked("r1", None)
    assert why and "没有点上" in why


def test_end_produce_blocked_declined_left_unreadable(monkeypatch):
    """已决定不再挑戦、读不出「あと N回」：照样说明是程序决定的、不替用户点。"""
    from types import SimpleNamespace as NS

    import hiro.produce.hif as hif

    c = _declined_r2(monkeypatch)
    monkeypatch.setattr("hiro.vision.ocr.screen_texts", lambda img: [NS(text="リザルト")])
    monkeypatch.setattr(hif, "device", NS(screenshot=lambda: None))
    why = c._end_produce_blocked("r2", None)
    assert why and "读不出" in why and "差距太大" in why and "没有点上" not in why


def test_end_produce_blocked_on_confirm_dialog_frame_keeps_reason(monkeypatch):
    """收尾循环的真实顺序：结算页上决定不再挑戦 → 点「次へ」→ 下一轮先拿「再挑戦確認」框那一帧过 _finals_retry（实测认成
    DIALOG / retry_confirm，12-03 frames/00672）→ _end_produce_blocked：要沿用结算页上的决定和原因。"""
    c = _declined_r2(monkeypatch)
    monkeypatch.setattr("hiro.vision.pages.classify_page", lambda img: ("DIALOG", {"kind": "retry_confirm"}))
    assert c._finals_retry(None, "r2") is False
    why = c._end_produce_blocked("r2", None)
    assert why and "差距太大" in why and "没有点上" not in why


def test_end_produce_blocked_ignores_decision_from_older_page(monkeypatch):
    """上一张结算页的「不再挑戦」不能套到这一次：认出了一张新的结算页、这张页上没做决定（没找到再挑戦按钮），停机说明照旧。"""
    c = _declined_r2(monkeypatch)
    c._gap_to_first = lambda f: (10_000, 0.1)
    newer = {"kind": "final", "rank": 2, "outcome": "敗退", "score": 990_000, "round_score": 90_000}
    monkeypatch.setattr("hiro.vision.pages.classify_page", lambda img: ("HIF_FINALS_RANKING", newer))
    assert c._finals_retry(None, "r2") is False
    why = c._end_produce_blocked("r2", None)
    assert why and "没有点上" in why and "差距太大" not in why


def test_exam_reentry_forgets_last_final_page(monkeypatch):
    """再挑戦重开 / 进下一场考试时清掉「刚看过的结算页」，旧决定不会带进新的一场。"""
    from types import SimpleNamespace as NS

    import hiro.produce.hif as hif

    c = _declined_r2(monkeypatch)
    c._battle_label = lambda ctx: "r2"
    c.brain = c.advisor = None
    c.rec = NS(log=lambda *a, **k: None)
    c.s = NS(state=NS(exam_session=NS(label=None)))
    monkeypatch.setattr(hif, "device", NS(screenshot=lambda: None))
    monkeypatch.setattr(hif, "run_exam", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("stop")))
    with pytest.raises(RuntimeError):
        c.on_exam_entered(None)
    assert c._declined_why("r2") == ""


def test_end_produce_blocked_after_handoff_says_handed(monkeypatch):
    """交给人处理过再挑戦、交回后不再自动挑戦：停机说明写这个原因。"""
    c = _declined_r2(monkeypatch)
    c._retry_declined = None
    c._handoff_retry = lambda label: True
    c._handoff_in_exam = False
    assert c._finals_retry(None, "r2") is False
    why = c._end_produce_blocked("r2", None)
    assert why and "交给你处理过" in why and "没有点上" not in why


def test_end_produce_blocked_retry_tap_not_taken_is_not_a_decision(monkeypatch):
    """点了再挑戦但没生效（DMM 后台点击丢了）是没做成，不是程序决定不打：停机说明照旧说「没有点上」，结尾要补逻辑，不说「等你决定」。"""
    from types import SimpleNamespace as NS

    import hiro.produce.hif as hif

    c, texts = _core("あと1回")
    c.s = NS(note=lambda m: None)
    c._handoff_retry = lambda label: False
    c._retry_gap_max = lambda: 0.3
    c._gap_to_first = lambda f: (10_000, 0.1)
    texts = [*texts, NS(text="再挑戦", rect=NS(center=NS(x=360, y=1100)))]
    clicked = []
    c._click_retry = lambda label, btn, texts, **kw: clicked.append(label) or "free"
    c._retry_took_effect = lambda label: False
    final = {"kind": "final", "rank": 2, "outcome": "敗退", "score": 990_000, "round_score": 90_000}
    monkeypatch.setattr("hiro.vision.pages.classify_page", lambda img: ("HIF_FINALS_RANKING", final))
    monkeypatch.setattr("hiro.vision.ocr.screen_texts", lambda img: texts)
    monkeypatch.setattr(hif, "screen_texts", lambda img: texts)
    assert c._finals_retry(None, "r2") is False
    assert clicked == ["r2"]
    assert c._declined_why("r2") == ""
    why = c._end_produce_blocked("r2", None)
    assert why and "没有点上" in why and "没生效" not in why
