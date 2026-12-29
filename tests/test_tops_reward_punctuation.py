from hiro.brain.tops import score_reward_single

import tops_samples


def test_reward_ocr_and_grid_names_match():
    state = tops_samples.from_formation_2()
    state.deck = []
    for spelling in ("練習再開!+", "練習再開！+", "練習再開!＋"):
        assert score_reward_single({"name": spelling}, state) == 310
    state.add_reward_by_name("練習再開!+")
    state.add_custom_to_card("練習再開！", "p_card_custom-refine_plan1-001")
    assert state.deck == [
        {
            "id": "p_card-01-sup-3_109",
            "name": "練習再開！",
            "upgrade": 1,
            "customizations": [{"id": "p_card_custom-refine_plan1-001", "count": 1}],
        }
    ]
    assert state.remove_card_by_name("練習再開!＋")
