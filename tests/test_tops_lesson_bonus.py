import tops_samples


def test_lesson_bonus_window_and_duplicate_result():
    state = tops_samples.from_formation_2()
    state.breakthroughs = ["S1:016(全属性)", "S3:013(Vo)"]
    state.bonus_pct = [477, 282, 250]
    for sec, expected in [
        (2, [627, 332, 300]),
        (3, [777, 382, 350]),
        (4, [1052, 432, 400]),
        (5, [1277, 432, 400]),
        (6, [1502, 432, 400]),
        (7, [1602, 432, 400]),
    ]:
        state.section = sec
        state.in_lesson_phase = True
        for _ in range(2):
            state.apply_lesson_result(cleared=True, perfect=True)
            assert state.bonus_pct == expected
