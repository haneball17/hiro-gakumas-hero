"""出牌搜索（hiro.search.advisor.SearchAdvisor）没搜成时记降级（12-09 日志重构）。不要模拟器主数据（BenchAdvisor 关掉、
Rust 包打桩），从 test_search_advisor.py（整个文件要模拟器主数据，CI 上跳过）挪出来，CI 上也跑（复审 #7）。"""

from types import SimpleNamespace

from hiro.contracts import Action

DECK = [("p_card-02-men-1_032", 1), ("p_card-02-act-2_062", 1), ("p_card-02-men-3_040", 0), ("p_card-02-ido-3_105", 1), ("p_card-02-men-2_004", 0),
        ("p_card-02-act-1_037", 1), ("p_card-00-sup-3_152", 1), ("p_card-02-men-2_100", 1), ("p_card-02-act-3_186", 0), ("p_card-02-men-1_031", 0),
        ("p_card-02-men-2_052", 1), ("p_card-02-sup-3_094", 1)] * 2  # fmt: skip


def _outcome_adv(monkeypatch, tmp_path, exam: str, *, rs=None):
    from hiro import outcome
    from hiro.bench_bridge.advisor import BenchAdvisor
    from hiro.brain.state import CAMPUS_HIRO
    from hiro.contracts import Decision
    from hiro.search import advisor as sa

    monkeypatch.setenv("HIRO_BENCH_ADVISOR", "0")
    monkeypatch.setenv(outcome.ENV, str(tmp_path / "outcome.jsonl"))
    outcome._reset_for_tests()
    monkeypatch.setattr(BenchAdvisor, "decide", lambda self, *a, **k: Decision(Action.skip(), "退回", "rule", None))
    monkeypatch.setattr(sa, "_rs", lambda: rs)
    a = sa.SearchAdvisor(CAMPUS_HIRO, None)
    a.on_round_start(1, {"exam": exam, "idol": "i_card-shro-3-007", "deck": [list(c) for c in DECK]})
    return a, lambda: outcome.read(tmp_path / "outcome.jsonl").degraded


def _step(a, n=1):
    for _ in range(n):
        a.decide(SimpleNamespace(sim_game=None), SimpleNamespace(turn=1), None, [Action.skip()])


def test_main_round_without_rust_records_degradation(monkeypatch, tmp_path):
    """12-09 日志重构：本战该搜却没搜（Rust 包不带 search）记成降级，任务结果里看得到。"""
    a, read = _outcome_adv(monkeypatch, tmp_path, "r2")
    _step(a, 2)
    [d] = read()
    assert d["what"] == "出牌搜索" and d["count"] == 2 and d["where"] == ["r2"]


def test_qualify_round_fallback_is_not_a_degradation(monkeypatch, tmp_path):
    """选拔考试本来就走 UINet，不算降级。"""
    a, read = _outcome_adv(monkeypatch, tmp_path, "q1")
    _step(a, 3)
    a.on_round_end(None)
    assert read() == []


def test_waiting_for_alignment_is_not_counted_until_round_never_searched(monkeypatch, tmp_path):
    """审查 #3：每场开头几步还没对齐引擎局面（审查日程探测前）是正常的，不逐步记；一整场一步都没搜成才记一条。"""
    a, read = _outcome_adv(monkeypatch, tmp_path, "r1", rs=object())
    _step(a, 4)
    assert read() == []
    a.on_round_end(None)
    [d] = read()
    assert d["count"] == 1 and "一步都没搜成" in next(iter(d["why"]))
