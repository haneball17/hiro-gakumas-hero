from types import SimpleNamespace as NS

from hiro.exec import exam

import pytest


@pytest.mark.parametrize(
    "title,danger,x,expected",
    [
        ("スキルカード詳細", False, 381, [(381, 1160)]),
        ("スキルカード詳細", False, 400, []),
        ("スキルカード詳細", True, 380, []),
        ("スキルカード移動", False, 380, []),
        ("スキルカード詳細", False, None, []),
    ],
)
def test_detail_double_check(monkeypatch, title, danger, x, expected):
    clicks = []
    first = {"title": "スキルカード詳細", "danger": False, "x": 380}
    second = {"title": title, "danger": danger, "x": x}
    monkeypatch.setattr(exam, "_top_dialog", lambda img: img)
    monkeypatch.setattr(exam, "device", NS(click=lambda *xy: clicks.append(xy), screenshot=lambda: second))
    monkeypatch.setattr(exam, "ops", NS(wait_stable=lambda **kwargs: None))
    monkeypatch.setattr(exam, "sleep", lambda _: None)

    def button(img, match, rect):
        if img["x"] and match("閉じる"):
            return NS(rect=NS(center=NS(x=img["x"], y=1160)))

    monkeypatch.setattr(exam, "find_text", button)
    assert exam._close_skill_detail(first)
    assert clicks == expected


def test_effects_list_requires_cross_and_text(monkeypatch):
    import numpy as np

    img = np.full((1280, 720, 3), 255, dtype=np.uint8)
    monkeypatch.setattr(exam, "_top_dialog", lambda _: None)
    lines = [NS(text="好調 スコア上昇量 ターン終了時 再演", rect=NS(center=NS(y=100)))]
    monkeypatch.setattr(exam, "screen_texts", lambda _: lines)
    assert exam._effects_close_point(img) is None
    i = np.arange(32)
    img[738 + i, 344 + i] = 100
    assert exam._effects_close_point(img) is None
    img[738 + i, 375 - i] = 100
    assert exam._effects_close_point(img) == (360, 754)
    lines.clear()
    assert exam._effects_close_point(img) is None


def test_sleep_during_score_animation(monkeypatch):
    from hiro.search.tops import CID_SLEEP
    from hiro.vision import hand_slots

    state = NS(hand=[NS(card_id=CID_SLEEP)])
    monkeypatch.setattr(hand_slots, "raised_card", lambda img: (360, 804) if img else None)
    assert exam._tops_sleep_transition("tops-s5-exam", state, True)
    assert not exam._tops_sleep_transition("tops-s5-exam", state, False)
    assert not exam._tops_sleep_transition("hif-exam", state, True)
    state.hand.append(NS(card_id="other"))
    assert not exam._tops_sleep_transition("tops-s5-exam", state, True)
