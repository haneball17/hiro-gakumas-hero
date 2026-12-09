"""验证 SKILL_CARD_CHANGE_2 目标核对不符失败后，下次自动跳过该目标改选其他非保护卡。"""

from __future__ import annotations

from types import SimpleNamespace

from hiro.contracts import Action, ActionKind, Decision, ExecutionResult, GameState, Observation
from hiro.produce import hif as hif_mod

import pytest


def _make_core(cards: list[dict]):
    core = object.__new__(hif_mod.HifCore)
    recovers: list[tuple[str, str]] = []
    stops: list[tuple[str, str]] = []
    records: list[tuple[Decision | None, object]] = []

    class _DummySession:
        def __init__(self):
            self.state = GameState(
                page="SKILL_CARD_CHANGE_2",
                produce={"step": 8, "deck": list(cards)},
                page_fields={"cards": list(cards)},
            )

        def observe(self, scene=None, **_kw):
            return Observation(seq=1, t=0.0, page=scene or "SKILL_CARD_CHANGE_2", fields=dict(self.state.page_fields))

        def observe_complete(self, scene, keys, tries=4, interval=0.8):
            return Observation(seq=1, t=0.0, page=scene, fields=dict(self.state.page_fields))

        def recover(self, kind, reason):
            recovers.append((kind, reason))

        def verify(self, action, page_before=None, taps=(), retries=0):
            return ExecutionResult(action=action, ok=True, error=None)

        def record(self, obs, decision=None, execution=None, timings_ms=None):
            records.append((decision, execution))

    class _DummyDeciders:
        def decide(self, scene, state):
            return Decision(
                action=Action(
                    ActionKind.CHANGE_CARD, {"stage": 2, "remove_card_id": "p_card-02-men-2_050", "remove_upgrade": 1}
                ),
                source="rule",
                reason="换出 p_card-02-men-2_050",
            )

        def produce_state(self, state):
            return SimpleNamespace(deck=list((state.produce or {}).get("deck") or []))

    core.s = _DummySession()
    core.deciders = _DummyDeciders()
    core._scan_change_deck = lambda: False

    def _stop(page, reason, **_kw):
        stops.append((page, reason))
        raise RuntimeError(f"stopped:{page}")

    core._stop = _stop
    return core, recovers, stops, records


def test_card_change_skips_failed_target_on_retry_and_succeeds(monkeypatch) -> None:
    cards = [
        {"card_id": "p_card-02-men-2_050", "upgrade": 1, "center": (140, 614)},
        {"card_id": "p_card-01-men-2_034", "upgrade": 0, "center": (287, 909)},
    ]
    core, recovers, stops, _ = _make_core(cards)
    tried_ids: list[str | None] = []

    def fake_change_stage2(_self, _idx=0, card_id=None, cancel=False, **_kw):
        tried_ids.append(card_id)
        return card_id != "p_card-02-men-2_050"

    monkeypatch.setattr("hiro.produce.card_ops.change_stage2", fake_change_stage2)
    monkeypatch.setattr(hif_mod, "sleep", lambda _s: None)
    monkeypatch.setattr("hiro.produce.card_ops.LAST_CHANGED", {"card_id": "p_card-01-men-2_034", "upgrade": 0})

    # 第 1 次：目标 p_card-02-men-2_050 核对失败
    core.on_skill_card_change(stage=2)
    assert tried_ids == ["p_card-02-men-2_050"]
    assert getattr(core, "_change_failed_ids", set()) == {"p_card-02-men-2_050"}
    assert any(k == "tap_no_effect" for k, _ in recovers)
    assert stops == []

    # 第 2 次：即使决策器仍返回 p_card-02-men-2_050，应自动改选 p_card-01-men-2_034 并成功清空失败集合
    core.on_skill_card_change(stage=2)
    assert tried_ids == ["p_card-02-men-2_050", "p_card-01-men-2_034"]
    assert getattr(core, "_change_failed_ids", set()) == set()
    assert getattr(core, "_change_fail_count", 0) == 0
    assert stops == []


def test_card_change_stops_safely_when_no_alternative_card_left(monkeypatch) -> None:
    cards = [{"card_id": "p_card-02-men-2_050", "upgrade": 1, "center": (140, 614)}]
    core, _recovers, stops, _ = _make_core(cards)

    monkeypatch.setattr("hiro.produce.card_ops.change_stage2", lambda *_a, **_kw: False)
    monkeypatch.setattr(hif_mod, "sleep", lambda _s: None)

    core.on_skill_card_change(stage=2)
    with pytest.raises(RuntimeError, match="stopped:SKILL_CARD_CHANGE_2"):
        core.on_skill_card_change(stage=2)
    assert len(stops) == 1
    assert "p_card-02-men-2_050" in stops[0][1]
