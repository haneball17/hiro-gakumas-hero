"""验证 on_select_card 在候选未识别且已离开 SELECT_CARD 时安全恢复而不停机。"""

from __future__ import annotations

from types import SimpleNamespace

import hiro.vision.classify as classify_mod
from hiro.contracts import Action, ActionKind, Decision, GameState, Observation
from hiro.produce import hif as hif_mod

import numpy as np
import pytest


def _run_select_card(monkeypatch, current_page: str):
    core = object.__new__(hif_mod.HifCore)
    recovers: list[tuple[str, str]] = []
    stops: list[tuple[str, str]] = []

    class _DummySession:
        def __init__(self):
            self.state = GameState(page="SELECT_CARD", produce={"step": 10})

        def observe(self, scene=None, **_kw):
            return Observation(seq=1, t=0.0, page=scene or "SELECT_CARD", fields={})

        def recover(self, kind, reason):
            recovers.append((kind, reason))

    class _DummyDeciders:
        def decide(self, scene, state, **_kw):
            return Decision(
                action=Action(ActionKind.WAIT, {"why": "选卡候选未识别"}),
                source="fallback",
                reason="选卡候选未识别",
            )

    core.s = _DummySession()
    core.deciders = _DummyDeciders()
    core._short_reads = 0
    core._rerolls_this_page = 0
    core._pick_index = lambda _d, _n, default=-1: default

    def _stop(page, reason, **_kw):
        stops.append((page, reason))
        raise RuntimeError(f"stopped:{page}")

    core._stop = _stop

    fake_img = np.zeros((1280, 720, 3), dtype=np.uint8)
    fake_opt = SimpleNamespace(rect=SimpleNamespace(center=SimpleNamespace(x=100, y=500)))
    monkeypatch.setattr(hif_mod, "device", SimpleNamespace(screenshot=lambda: fake_img, click=lambda *_a: None))
    monkeypatch.setattr(hif_mod, "_acquire_overlay", lambda _im: None)
    monkeypatch.setattr("hiro.vision.card_select.select_card_options", lambda _im: [fake_opt, fake_opt, fake_opt])
    monkeypatch.setattr("hiro.vision.card_select.recommended_index", lambda _im, _opts: None)
    monkeypatch.setattr(
        "hiro.vision.extract.extract",
        lambda _scene, _im: ({"options": [{"card_id": None}, {"card_id": None}, {"card_id": None}]}, {}),
    )
    monkeypatch.setattr(hif_mod, "sleep", lambda _s: None)
    monkeypatch.setattr(classify_mod, "classify", lambda _im: SimpleNamespace(name=current_page))

    if current_page == "SELECT_CARD":
        with pytest.raises(RuntimeError, match="stopped:SELECT_CARD"):
            core.on_select_card()
    else:
        core.on_select_card()

    return recovers, stops


def test_select_card_misjudged_recovers_when_page_is_upgrade_result(monkeypatch) -> None:
    recovers, stops = _run_select_card(monkeypatch, "UPGRADE_RESULT")
    assert stops == []
    misjudged = [r for r in recovers if r[0] == "page_misjudged"]
    assert len(misjudged) == 1
    assert "UPGRADE_RESULT" in misjudged[0][1]


def test_select_card_still_stops_when_still_on_select_card(monkeypatch) -> None:
    recovers, stops = _run_select_card(monkeypatch, "SELECT_CARD")
    assert [r for r in recovers if r[0] == "page_misjudged"] == []
    assert len(stops) == 1
    assert stops[0][0] == "SELECT_CARD"
