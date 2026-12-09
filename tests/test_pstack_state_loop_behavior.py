"""Phase 2 Batch 2：state/ 与 loop/ 可观察行为与可空边界测试。"""

from __future__ import annotations

from hiro.contracts import GameState, Observation, PageObs
from hiro.loop.reduce import DEBOUNCE, reduce
from hiro.state.invariants import check_invariants, filter_observation

import pytest

pytestmark = [pytest.mark.synthetic, pytest.mark.play_free]


def _obs(
    seq: int,
    page: str,
    fields: dict | None = None,
    *,
    area: str = "produce",
    source: str = "screen",
    trust: str = "screen",
    hidden: dict | None = None,
) -> Observation:
    return Observation(
        seq=seq,
        t=float(seq),
        page=PageObs(name=page, area=area),
        fields=fields or {},
        source=source,
        trust=trust,
        hidden=hidden or {},
    )


def test_reduce_nullable_fields_and_page_transitions() -> None:
    """None 字段不清空旧值；瞬态页不改状态；换页清空 page_fields 与 hidden；弱页需防抖。"""
    s = reduce(
        GameState(), _obs(1, "ACTION_SELECT", {"stamina": 20, "options": ["rest"]}, hidden={"deck_order": [1, 2]})
    )
    assert s.page.name == "ACTION_SELECT"
    assert s.produce is not None and s.produce["stamina"] == 20
    assert s.page_fields["options"] == ["rest"]
    assert s.hidden == {"deck_order": [1, 2]}

    # 观测含 None 不清空旧值，瞬态页不改当前页
    s = reduce(s, _obs(2, "ACTION_SELECT", {"stamina": None, "produce_point": 150}))
    assert s.produce is not None and s.produce["stamina"] == 20 and s.produce["produce_point"] == 150
    s_loading = reduce(s, _obs(3, "LOADING", {"stamina": 99}))
    assert s_loading.page.name == "ACTION_SELECT" and s_loading.produce["stamina"] == 20

    # 进考试页清空 page_fields 与 hidden
    s = reduce(s_loading, _obs(4, "HIF_EXAM", {"remaining_turns": 6, "score": 0, "drinks": [{"drink_id": "d1"}]}))
    assert s.page.name == "HIF_EXAM"
    assert s.page_fields == {} and s.hidden == {}
    assert s.exam is not None and s.exam["score"] == 0

    # 离考同步饮料：未知饮料（缺 drink_id）时保留 produce.drinks 原值；经结算页回 ACTION_SELECT
    s = reduce(s, _obs(5, "HIF_EXAM", {"drinks": [{"drink_id": None}]}))
    s = reduce(s, _obs(6, "HIF_EXAM_RESULT", {"score": 100}))
    assert s.page.name == "HIF_EXAM_RESULT"
    assert s.produce is not None and s.produce.get("drinks") is None

    s_keep = reduce(s, _obs(7, "ACTION_SELECT", {"stamina": 15}))
    assert s_keep.page.name == "ACTION_SELECT"

    # 弱页 IDLE 需连续 DEBOUNCE 帧才接受
    s_idle_1 = reduce(s_keep, _obs(8, "IDLE", area="common"))
    assert s_idle_1.page.name == "ACTION_SELECT"
    s_idle_n = s_idle_1
    for i in range(1, DEBOUNCE):
        s_idle_n = reduce(s_idle_n, _obs(8 + i, "IDLE", area="common"))
    assert s_idle_n.page.name == "IDLE"


def test_invariants_filter_read_errors_and_preserve_clean_fields() -> None:
    """掉位/多一位/分数回退/名次矛盾/元气首位掉位被 filter_observation 拦下，不污染后续状态。"""
    s = reduce(
        GameState(),
        _obs(
            1,
            "HIF_EXAM",
            {"remaining_turns": 6, "score": 2890, "genki": 1388, "my_rank_index": 2, "npc_scores": [5000, 1000]},
        ),
    )

    # 掉位 (2890 -> 289) + 元气四位掉首位 (1388 -> 388)
    bad = _obs(
        2,
        "HIF_EXAM",
        {"remaining_turns": 5, "score": 289, "genki": 388, "my_rank_index": 2, "npc_scores": [5000, 1000]},
    )
    checks = check_invariants(s, bad)
    rules = {(c.field, c.rule, c.verdict) for c in checks}
    assert ("exam.score", "digit_count", "read_error") in rules
    assert ("exam.genki", "digit_count", "read_error") in rules

    filtered = filter_observation(bad, checks, s)
    assert "score" not in filtered.fields and "genki" not in filtered.fields
    assert filtered.fields["remaining_turns"] == 5

    s_next = reduce(s, filtered)
    assert s_next.exam is not None
    assert s_next.exam["score"] == 2890 and s_next.exam["genki"] == 1388 and s_next.exam["remaining_turns"] == 5
