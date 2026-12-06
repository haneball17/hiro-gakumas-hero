"""N183：考试分数读数超过上限（认错名次列、两个 NPC 分数拼成 9 位数）不采信，也不污染「只增不减」的基准。"""

from hiro.brain.state import SCORE_MAX, ExamMemory


def test_absurd_score_rejected_and_does_not_poison_monotonic_check():
    m = ExamMemory("tower-23")
    assert m.check_score(42213) == (42213, None)
    v, note = m.check_score(582_675_553)
    assert v is None and note and "超过" in note
    assert m.last_score == 42213
    assert m.check_score(50000) == (50000, None)  # 之后正常增长的读数照常采信


def test_cap_is_above_real_scores():
    assert SCORE_MAX > 2_000_000
