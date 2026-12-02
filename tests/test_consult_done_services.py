"""验证相談（CONSULT）服务取消/用过后，done_services 会同步为 available=False 传给决策器。"""

from __future__ import annotations

from hiro.contracts import Action, ActionKind, Decision, ExecutionResult, GameState, Observation
from hiro.produce import hif as hif_mod


def test_consult_done_services_marks_service_unavailable_for_next_decision(monkeypatch) -> None:
    core = object.__new__(hif_mod.HifCore)
    seen_services: list[dict] = []

    class _DummySession:
        def __init__(self):
            self.state = GameState(
                page="CONSULT",
                produce={"step": 17, "produce_point": 380},
                page_fields={
                    "shelf": [{"index": 0, "name": "cardA", "price": 100, "purchased": False}],
                    "services": {"delete": {"available": True, "price": 125}},
                },
            )

        def observe_complete(self, scene, keys, tries=4, interval=0.8):
            return Observation(seq=1, t=0.0, page=scene, fields=dict(self.state.page_fields))

        def left_page(self, scene, obs, keys):
            return None

        def observe(self, scene=None):
            return Observation(seq=2, t=0.0, page=scene or "CONSULT", fields=dict(self.state.page_fields))

        def record(self, obs, decision=None, execution=None, timings_ms=None):
            pass

        def recover(self, kind, reason):
            pass

    class _DummyDeciders:
        def decide(self, scene, state):
            svcs = (state.page_fields or {}).get("services") or {}
            seen_services.append(dict(svcs.get("delete") or {}))
            if (svcs.get("delete") or {}).get("available", True):
                return Decision(
                    action=Action(ActionKind.SHOP_BUY, {"service": "delete", "card_index": 16}),
                    source="rule",
                    reason="try delete",
                )
            return Decision(action=Action(ActionKind.SHOP_END, {}), source="rule", reason="skip delete and leave")

    core.s = _DummySession()
    core.deciders = _DummyDeciders()
    core._consult_open_dialog = lambda d, _done: d
    core._deck_size = lambda: 20
    core._choose_dialog_card = lambda *_a, **_kw: None

    calls = {"n": 0}

    def fake_execute_shop(action, pf, **_kw):
        calls["n"] += 1
        if action.kind is ActionKind.SHOP_BUY:
            # 模拟删除对话框取消（没打开或取消失败）-> 标记 done_services
            return ExecutionResult(action=action, ok=False, error="已取消")
        return ExecutionResult(action=action, ok=True)

    monkeypatch.setattr("hiro.produce.shop.execute_shop", fake_execute_shop)
    monkeypatch.setattr(hif_mod, "sleep", lambda _s: None)

    core.on_consult(None)

    assert len(seen_services) == 2
    assert seen_services[0].get("available") is True
    assert seen_services[1].get("available") is False
    assert calls["n"] == 2  # 第 1 步 try delete，第 2 步直接 SHOP_END，不再重复 3 次 delete
