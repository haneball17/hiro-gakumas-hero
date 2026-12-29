"""#35 上游同局策略对照。无设备、模型或真实模拟。"""

from hiro.brain import deciders, drinks
from hiro.brain.state import CAMPUS_HIRO
from hiro.contracts import Event, GameState

import pytest

A, B = "pdrink_02-3-010", "pdrink_02-1-008"


@pytest.mark.master
@pytest.mark.parametrize("recorded", [1, 2])
def test_selection_after_conflicting_result(monkeypatch, recorded):
    from hiro.bench_bridge import hif_permil
    from hiro.sim import interval, resource

    stages = []
    monkeypatch.setattr(deciders, "_sim_ready", lambda: True)
    monkeypatch.setattr(drinks, "SIM", True)
    requests = []

    def base_for(card, stage, params):
        stages.append(stage)
        return {"Vo": 10000, "Da": 12000, "Vi": 9000}

    def setup_for(exam, drinks, **ctx):
        return interval.R2Setup(**ctx, drinks=drinks), []

    def simulate(setups, threshold, workers):
        requests.append(([s.drinks for s in setups], threshold, workers))
        return [{"mean": 1000 + g, "gain": g, "gain_se": 1, "n": 100} for g in [0, 10, -10]]

    monkeypatch.setattr(hif_permil, "base_for", base_for)
    monkeypatch.setattr(resource, "setup_for", setup_for)
    monkeypatch.setattr(resource, "adaptive_eval", simulate)
    monkeypatch.setattr(drinks, "log_deviation", lambda rec: None)
    picks = []
    for _ in range(2):
        st = GameState(
            produce={
                "mode": "produce-007",
                "stamina": 20,
                "max_stamina": 30,
                "produce_point": 160,
                "step": 3,
                "idol_card_id": "i_card-shro-3-016",
                "star": 180,
                "params": {"Vo": 453, "Da": 654, "Vi": 314},
                "drinks": [],
                "deck": [{"card_id": "p_card-02-act-0_037", "upgrade": 0}],
                "deck_size": 1,
            },
            page_fields={"candidates": [{"drink_id": A}, {"drink_id": B}]},
        )
        st.exam_session.brief_exam_no = 1
        st.exam_session.label = "qualify-1"
        st.ledger.append(
            Event(
                seq=1,
                kind="EXAM_RESULT",
                origin="observed",
                args={"exam": recorded},
                basis="observe_only",
                confirmed=True,
            )
        )
        d = deciders.ProduceDeciders(CAMPUS_HIRO, None).decide("SELECT_DRINK", st)
        picks.append((d.source, deciders.action_key(d.action)))
    assert stages == ["qualify-2", "qualify-2"]
    assert requests == [([[A], [B], []], 2, 4)] * 2
    assert picks == [("sim", "pick:1")] * 2


@pytest.mark.master
def test_model_replay(monkeypatch):
    import json

    from hiro.brain.llm import MockLLM

    monkeypatch.setattr(drinks, "SIM", False)
    monkeypatch.setenv("HIRO_PRODUCE_LLM", "select_drink")
    requests = []
    for reply, expected in [
        ({"choice": 1}, ("llm", "pick:1")),
        ({"choice": 7}, ("fallback", "pick:0")),
        (TimeoutError(), ("fallback", "pick:0")),
    ]:
        for _ in range(2):
            llm = MockLLM(replies=[reply])
            st = GameState(page_fields={"candidates": [{"drink_id": B}, {"drink_id": "pdrink_02-3-007"}]})
            d = deciders.ProduceDeciders(CAMPUS_HIRO, llm).decide("SELECT_DRINK", st)
            assert (d.source, deciders.action_key(d.action)) == expected
            assert len(llm.calls) == 1
            requests.extend(llm.calls)
    assert len(set(requests)) == 1
    options = json.loads(requests[0][1])["候选"]
    assert [o["社区排名"] for o in options] == [1, 2, 3]


def test_search_replay(monkeypatch):
    from types import SimpleNamespace as NS

    from hiro.bench_bridge.advisor import BenchAdvisor
    from hiro.contracts import Action, Decision
    from hiro.search.advisor import SearchAdvisor

    monkeypatch.setenv("HIRO_BENCH_ADVISOR", "0")
    monkeypatch.setenv("HIRO_SEARCH_KNOWN_TURNS", "0")
    requests, fallbacks = [], []

    def search(start, offset, free, **options):
        requests.append((start.current_turn, offset, free, options))
        if best is None:
            raise TimeoutError
        return {"best": best, "votes": [(best, 1, 100)], "worlds": [(0, 0, 1)]}

    def fallback(self, state, memory, previews, legal):
        fallbacks.append([a.legal_key() for a in legal])
        return Decision(Action.skip(), "bench", "bench", None)

    monkeypatch.setattr(BenchAdvisor, "decide", fallback)
    for best in [("skip",), ("play", 9), None]:
        for _ in range(2):
            rx = NS(
                current_turn=1,
                limit_turn=6,
                turn_card_play_count=0,
                drinks=[],
                ended=False,
                zone=lambda zone: [],
                advance=lambda: None,
                legal_actions=lambda: [("skip",)],
            )
            rx.clone = lambda rx=rx: NS(**vars(rx))
            state = NS(hand=[], drinks=[], sim_game=NS(env=NS(rx=rx)), sim_exact_exam=True)
            adv = SearchAdvisor(CAMPUS_HIRO, None)
            adv.rs = NS(search=search)
            d = adv.decide(state, NS(turn=1), None, [Action.skip()])
            assert d.source == ("search" if best == ("skip",) else "bench")
            assert d.action == Action.skip()
    assert requests == [requests[0]] * 6
    assert requests[0][:3] == (1, 0, [1, 2])
    assert requests[0][3] == {"seconds": 15, "worlds": 8, "threads": 0, "seed": requests[0][3]["seed"]}
    assert fallbacks == [[Action.skip().legal_key()]] * 4
