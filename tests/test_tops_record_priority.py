from hiro.brain.tops import score_reward_single

import tops_samples


def test_record_priority_requires_late_alpha_deck():
    state = tops_samples.from_formation_2()
    state.section = 7
    state.deck = [{"id": "p_card-01-ref-1_096"} for _ in range(5)]
    record = {"name": "レッスンの記録"}
    ema = {"name": "絵馬（紫）"}
    assert score_reward_single(record, state) < score_reward_single(ema, state)
    state.add_item_by_name("TOPS辞典（紫）")
    assert score_reward_single(record, state) > score_reward_single(ema, state)
    state.section = 6
    assert score_reward_single(record, state) == 360
    state.section = 7
    state.add_item_by_name(record["name"])
    assert score_reward_single(record, state) == 30


def test_s6_hiyaku_reward_with_loop_scorer():
    state = tops_samples.from_formation_2()
    state.section = 6
    state.deck = []
    card = {"name": "飛躍++", "desc": "好調2ターン"}
    original = score_reward_single(card, state)
    state.deck = [{"name": "アドリブ", "id": "p_card-01-act-2_030"}]
    assert score_reward_single(card, state) == 170 < original
    assert score_reward_single(dict(card, desc="レッスン中1回"), state) == original
    state.section = 5
    assert score_reward_single(card, state) == original


def test_s4_prioritizes_removing_fansa_without_touching_core():
    from hiro.brain.tops import choose_card_to_delete

    state = tops_samples.from_formation_2()
    cards = [{"name": n} for n in ("あなたがくれた夢+", "応用力α", "成就", "ファンサ")]
    state.section = 4
    assert choose_card_to_delete(cards, state) == 3
    cards[3]["dimmed"] = True
    assert choose_card_to_delete(cards, state) == 2
    assert choose_card_to_delete(cards[:2], state) is None


def test_s5_reroll_preserves_best_and_reserve():
    from hiro.brain.tops import should_reroll_breakthrough

    st = tops_samples.from_formation_2()
    st.section = 5
    st.tickets = 16
    scores = [1030, 940, 1080]
    assert should_reroll_breakthrough(scores, 3, st) == 1
    assert should_reroll_breakthrough(scores, 8, st) is None
    assert should_reroll_breakthrough([1030, 1160, 1080], 3, st) is None
    assert should_reroll_breakthrough([1030, 1145, 1080], 3, st) is None
    st.tickets = 8
    assert should_reroll_breakthrough(scores, 3, st) is None
    st.tickets = 16
    st.breakthroughs = ["S2:018(test)"]
    assert should_reroll_breakthrough(scores, 3, st) is None


def test_run28_s3_keep_gold_dragon_while_seeking_purple_pen():
    from hiro.brain.tops import TopsRunState, should_reroll_breakthrough

    st = TopsRunState(section=3, tickets=15, breakthroughs=["S1:018(x)", "S2:009(x)", "S3:079(x)"])
    scores = [250, 980, 1080]
    assert should_reroll_breakthrough(scores, 0, st) == 0
    assert should_reroll_breakthrough(scores, 3, st) is None
    assert should_reroll_breakthrough([1135, 980, 1080], 1, st) is None
    st.tickets = 12
    assert should_reroll_breakthrough(scores, 1, st) is None
    st.tickets = 15
    st.breakthroughs.pop()
    assert should_reroll_breakthrough(scores, 0, st) is None


def test_run36_seek_dream_when_three_purple_items_already_present():
    from hiro.brain.tops import should_reroll_breakthrough

    st = tops_samples.from_formation_2()
    st.section = 5
    st.tickets = 16
    for name in ("プロデュース専門書（紫）", "ガラスペン（紫）", "龍の置物（紫）"):
        st.add_item_by_name(name)
    scores = [825, 690, 950]
    assert should_reroll_breakthrough(scores, 4, st) == 1
    assert should_reroll_breakthrough(scores, 8, st) is None
    assert should_reroll_breakthrough([825, 1145, 950], 4, st) is None
    st.tickets = 8
    assert should_reroll_breakthrough(scores, 4, st) is None
    st.tickets = 16
    st.breakthroughs = ["S2:018(test)"]
    assert should_reroll_breakthrough(scores, 4, st) is None
