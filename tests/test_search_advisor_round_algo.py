"""N182（12-03 Mac 第 40 张偶像之路）：这一场换成自己会搜的算法（偶像之路 TowerGnrpa、初 / N.I.A ExamGnrpa）时，
外层 SearchAdvisor 不再每步写「这一步不搜：没有对齐过画面的引擎局面」、也不在步骤上挂「搜索没用上，退回 bench 中转层」。"""

from types import SimpleNamespace

from hiro.contracts import Action, Decision


def _adv(monkeypatch):
    monkeypatch.setenv("HIRO_BENCH_ADVISOR", "0")
    from hiro.bench_bridge.advisor import BenchAdvisor
    from hiro.brain.state import CAMPUS_HIRO
    from hiro.search import advisor as sa

    monkeypatch.setattr(
        BenchAdvisor, "decide", lambda self, *a, **k: Decision(Action.skip(), "TowerGnrpa", "bench", None)
    )
    monkeypatch.setattr(sa, "_rs", lambda: None)
    return sa.SearchAdvisor(CAMPUS_HIRO, None)


def _state():
    return SimpleNamespace(hand=[], drinks=[], sim_game=None, sim_exact_exam=False)


def test_round_with_own_search_algo_defers_without_fallback_note(monkeypatch):
    a = _adv(monkeypatch)
    a.round_algo = object()  # 这一场的算法 ≠ H.I.F 的兜底算法
    d = a.decide(_state(), SimpleNamespace(turn=1), None, [Action.skip()])
    assert d.reason == "TowerGnrpa"
    assert not any("搜索没用上" in w for w in d.warnings)
    assert a.search_stats["fallback"] == 0


def test_fallback_algo_still_says_why(monkeypatch):
    a = _adv(monkeypatch)
    a.round_algo = a.algo  # 这一场用的就是兜底算法：外层照旧写明为什么没搜
    d = a.decide(_state(), SimpleNamespace(turn=1), None, [Action.skip()])
    assert any("搜索没用上" in w for w in d.warnings)
    assert a.search_stats["fallback"] == 1
