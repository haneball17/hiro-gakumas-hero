from types import SimpleNamespace as NS

from hiro.search.tops import CID_YUME, _prefer_final_chain


def test_final_chain_when_deep_breath_would_end_exam():
    dream = NS(slot=1, card_id=CID_YUME, available=True, badge_score=780219)
    breath = NS(slot=2, card_id="p_card-01-men-1_008", available=True, badge_score=None)
    state = NS(hand=[dream, breath], hp=33, max_hp=33, remaining_turns=1)
    assert _prefer_final_chain(state, "play:1", "play:2")
    assert not _prefer_final_chain(state, "play:1", "drink:0")
    for obj, field, new in [
        (state, "hp", 26),
        (state, "remaining_turns", 2),
        (dream, "available", False),
        (dream, "badge_score", None),
        (breath, "badge_score", 1),
    ]:
        old = getattr(obj, field)
        setattr(obj, field, new)
        assert not _prefer_final_chain(state, "play:1", "play:2")
        setattr(obj, field, old)


def test_lone_sleep_only_instead_of_wasted_full_hp_skip():
    from hiro.search.tops import CID_SLEEP, _lone_sleep_key

    card = NS(slot=0, card_id=CID_SLEEP, available=True)
    state = NS(hand=[card], hp=33, remaining_turns=8)
    keys = {"skip", "play:0"}
    assert _lone_sleep_key(state, keys, 33) == "play:0"
    for actions in ({"skip"}, keys | {"drink:0"}, {"play:0"}):
        assert _lone_sleep_key(state, actions, 33) is None
    for obj, field, value in [
        (state, "hp", 32),
        (state, "hp", None),
        (state, "remaining_turns", 1),
        (state, "hand", [card, card]),
        (card, "available", False),
        (card, "card_id", CID_YUME),
    ]:
        old = getattr(obj, field)
        setattr(obj, field, value)
        assert _lone_sleep_key(state, keys, 33) is None
        setattr(obj, field, old)


def test_safe_vo_chain_run28_s6_30801():
    from hiro.search.tops import CID_ADLIB, CID_ALPHA, _safe_vo_chain

    cards = [
        NS(slot=i, available=True, card_id=cid) for i, cid in enumerate([CID_ALPHA, CID_ALPHA, CID_YUME, CID_ADLIB])
    ]
    state = NS(hand=cards, remaining_turns=4, genki=85, hp=33)
    legal = {f"play:{i}" for i in range(4)}
    assert _safe_vo_chain(state, "play:3", legal, CID_ADLIB, 33) == ["play:2", "play:0", "play:1"]
    cards[2].available = False
    assert _safe_vo_chain(state, "play:3", legal - {"play:0"}, CID_ADLIB, 33) == ["play:1"]
    for key in ("play:0", "skip", "drink:1"):
        assert not _safe_vo_chain(state, key, legal, CID_ADLIB, 33)
    for field, value in (("genki", 4), ("hp", 26), ("remaining_turns", 2)):
        assert not _safe_vo_chain(NS(**(vars(state) | {field: value})), "play:3", legal, CID_ADLIB, 33)


def test_tops_rank_consistency_run28_s6_30686():
    from hiro.search.tops import _apply_tops_ranking
    from hiro.state.invariants import _rank_check

    raw = {"npc_scores": [None, 3, None, None, None]}
    for rank, score, other in [(2, 7375, 428574), (1, 428574, 7375), (1, 0, 0), (2, 7375, None)]:
        _apply_tops_ranking(raw, {"my_rank": rank, "my_score": score, "rival_score": other}, 17429570)
        assert raw["my_rank_index"] == rank
        assert raw["npc_scores"] == ([] if other is None else [other])
        assert not _rank_check(30686, dict(raw, score=raw["my_score"]), {}, False)
    assert _rank_check(30686, {"score": 7375, "my_rank_index": 1, "npc_scores": [428574]}, {}, False)


def test_opening_plan_does_not_topdeck_innate_dream():
    from hiro.brain.tops import TopsRunState
    from hiro.search.tops import CID_NEGAI, TopsDeciders

    st = TopsRunState()
    st.add_item_by_name("TOPS計画表")
    for name in ("あなたがくれた夢+", "演出計画+", "願いの力+++"):
        st.add_card_by_name(name)
    source = NS(last_raw={}, last_remaining_turns=None)
    d = TopsDeciders(run_state=st, exam_source=source)
    pf = {
        "destination": "deck_top",
        "hp": 32,
        "max_hp": 33,
        "candidates": [{"index": i, "card_id": c} for i, c in enumerate((CID_YUME, "p_card-01-men-2_034", CID_NEGAI))],
    }

    def pick():
        return d._card_move(NS(page_fields=pf)).action.args["pick_indexes"]

    assert pick() == [2]
    for name in ("静かな意志++", "わたしだけの思い出+"):
        st.add_card_by_name(name)
        pf["candidates"].append({"index": len(pf["candidates"]), "card_id": st.deck[-1]["id"]})
    assert pick() == [1]
    st.deck.extend([dict(st.deck[1]) for _ in range(17)])
    pf["candidates"].extend({"index": i, "card_id": None} for i in range(5, 20))
    assert len(st.deck) == 22 and pick() == [1]
    pf["destination"] = "hand"
    assert pick() == [0]
    pf["destination"] = "deck_top"
    source.last_remaining_turns = 4
    assert pick() == [0]


def test_s5_second_place_rejects_impossible_fallback_only():
    from hiro.search.tops import _apply_tops_ranking

    rank = {"my_rank": 2, "my_score": None, "rival_score": None}
    for score, expected in [(1413561, None), (410097, 410097)]:
        raw = {"my_score": score, "my_score_votes": [score]}
        _apply_tops_ranking(raw, rank, 1280175, npc_cap=1280175)
        assert raw["my_score"] == expected
        if expected is None:
            assert "my_score_votes" not in raw


def test_sleep_macro_keeps_extra_action_and_requires_live_legal_slot():
    from hiro.search.tops import CID_SLEEP, _free_sleep_action

    probe = NS(
        ended=False, current_turn=4, remaining_actions=1, stamina=33, step=lambda action: None, advance=lambda: None
    )
    rx = NS(
        current_turn=4,
        stamina=33,
        zone=lambda name: [7],
        card_info=lambda guid: (CID_SLEEP, 0, None),
        clone=lambda: probe,
    )

    def allowed(keys):
        return _free_sleep_action(rx, ("play", 0), "play:0", {"play:0"}, keys)

    assert allowed({"play:0", "play:1", "skip", "drink:0"})
    assert not allowed({"play:1", "skip"})
    probe.current_turn = 5
    assert not allowed({"play:0"})
    probe.current_turn = 4
    rx.card_info = lambda guid: (CID_YUME, 1, None)
    assert not allowed({"play:0"})
