from types import SimpleNamespace as NS

from hiro.exec import exam
from hiro.vision import card_move

import pytest


@pytest.mark.parametrize(
    "counts,success", [([0, 1, 1, 2, 2], True), ([1, 2, 2], True), ([0, 0], False), ([2], False), ([1, 2, 1], False)]
)
def test_alpha_pair_confirmation(monkeypatch, counts, success):
    clicks = []
    frames = iter([0, *counts, -1])
    monkeypatch.setattr(exam, "device", NS(click=lambda *xy: clicks.append(xy), screenshot=lambda: next(frames)))
    monkeypatch.setattr(exam, "ops", NS(wait_stable=lambda **kwargs: None))
    monkeypatch.setattr(exam, "sleep", lambda _: None)
    monkeypatch.setattr(exam, "_RUN", {})
    monkeypatch.setattr(card_move, "tops_alpha_pair", lambda img: [(100, 400), (240, 400)])
    monkeypatch.setattr(card_move, "title", lambda img: "選択" if img >= 0 else None)
    monkeypatch.setattr(card_move, "footer_meta", lambda img: (True, 2))
    monkeypatch.setattr(card_move, "footer_selected_count", lambda img: img)
    monkeypatch.setattr(exam, "find_text", lambda *args, **kwargs: NS(rect=NS(center=NS(x=500, y=1150))))
    if success:
        assert exam._tops_alpha_pair_page(0)
        assert clicks[-1] == (500, 1150)
    else:
        with pytest.raises(exam.ResumeBlocked):
            exam._tops_alpha_pair_page(0)
        assert (500, 1150) not in clicks
