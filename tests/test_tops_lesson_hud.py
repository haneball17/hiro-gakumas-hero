from types import SimpleNamespace

from hiro.brain.state import ExamMemory
from hiro.search import tops
from hiro.vision.tops import read_lesson_hud

import pytest
import tops_samples


def label(x, y, text):
    return SimpleNamespace(text=text, rect=SimpleNamespace(center=SimpleNamespace(x=x, y=y)))


@pytest.mark.parametrize("hp,expected", [(13, 13), (0, 0), (83, None), (None, None)])
def test_lesson_fields_reach_decision_state(monkeypatch, hp, expected):
    labels = [label(101, 89, "5"), label(663, 151, "0"), label(359, 145, "65"), label(359, 107, "PERFECTまで")]
    if hp is not None:
        labels.append(label(595, 189, str(hp)))
    hud = read_lesson_hud(None, labels)
    assert hud["perfect_remain"] == 65
    monkeypatch.setattr(tops, "read_lesson_hud", lambda img: hud)
    monkeypatch.setattr(tops, "read_screen", lambda img: {"hand": [], "drinks": []})
    src = tops.TopsExamStateSource(tops_samples.from_formation_2())
    src.begin({"exam": "tops-s1-lesson"})
    monkeypatch.setattr(src, "_probe_live_save", lambda: None)
    frame = SimpleNamespace(img=None, cards=[], drinks=[], hp=None, genki=None, remaining=None)
    state, _ = src.read(frame, ExamMemory("tops-s1-lesson"))
    assert (state.remaining_turns, state.hp, state.genki) == (5, expected, 0)


def test_perfect_banner_does_not_overwrite_hp(monkeypatch):
    hud = read_lesson_hud(None, [label(100, 90, "5"), label(345, 180, "PERFECT"), label(597, 190, "1")])
    assert hud["perfect_done"] and "hp" not in hud
    monkeypatch.setattr(tops, "read_lesson_hud", lambda img: hud)
    monkeypatch.setattr(tops, "read_screen", lambda img: {"hand": [], "drinks": [], "hp": 1})
    run = tops_samples.from_formation_2()
    run.hp = 31
    src = tops.TopsExamStateSource(run)
    src.begin({"exam": "tops-s2-lesson"})
    monkeypatch.setattr(src, "_probe_live_save", lambda: None)
    frame = SimpleNamespace(img=None, cards=[], drinks=[], hp=1, genki=None, remaining=None)
    state, _ = src.read(frame, ExamMemory("tops-s2-lesson"))
    assert state.hp is None and run.hp == 31
