"""外部策略插件的三种代理（插件市场设计稿 8.2）：考试回 legal 下标、null 交回内置、越界算非法、超时回退、
hidden 申报和 uses_hidden 标记；育成回 Decision 字典；数据来源回 SourceRead；BattleState.to_dict 只含公开字段。"""

from __future__ import annotations

import json
import time
from pathlib import Path

from hiro import plugins, strategy
from hiro.brain.state import BattleState
from hiro.contracts.action import Action
from hiro.contracts.decision import Decision
from hiro.exec import exam as ex
from hiro.plugin_record import RECORD
from hiro.plugins import SourceRead
from hiro.plugins_external import make_proxy

import pytest

FAKE = str(Path(__file__).parent / "data" / "fake_plugin.py")
LEGAL = [Action.play_card(0), Action.play_card(1), Action.skip()]


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    plugins.reset()
    strategy.reset()
    RECORD.reset()
    monkeypatch.delenv("HIRO_STRATEGY_FILE", raising=False)
    monkeypatch.setenv("HIRO_HOME", str(tmp_path))
    yield
    plugins.reset()
    strategy.reset()
    RECORD.reset()


def entry(tmp_path: Path, kind: str, *, uses_hidden: bool = False, args: tuple[str, ...] = (), **decl) -> dict:
    return {"id": "ext", "name": "外部", "version": "1.0.0", "dir": str(tmp_path), "command": ["${HIRO_PYTHON}", FAKE, *args],
            "advisors": [{"kind": kind, **decl}], "uses_hidden": uses_hidden, "source": "market-community"}  # fmt: skip


def state() -> BattleState:
    return BattleState(exam="r1", turn=3, remaining_turns=9, hp=20, max_hp=30, genki=5, hand=[], hidden={"seed": 1})


class Fallback:
    def on_round_start(self, round_no, context): ...
    def on_round_end(self, result): ...

    def decide(self, state, memory, previews, legal):
        return Decision(action=legal[0], reason="内置")


def guarded(tmp_path, *args: str, **kw):
    p = make_proxy("exam_advisor", entry(tmp_path, "exam_advisor", modes=["hif"], args=args, **kw))
    return p, ex.GuardedAdvisor(p, Fallback(), plugins.label(p), "exam.hif", plugin_id="ext", mode="hif")


def test_battle_state_to_dict_public_only():
    d = state().to_dict()
    assert "hidden" not in d and d["turn"] == 3 and d["hp"] == 20
    assert json.loads(json.dumps(d)) == d


def test_exam_proxy_returns_legal_action_and_notifies(tmp_path, monkeypatch):
    notes = tmp_path / "notes.jsonl"
    p, ga = guarded(tmp_path, f"notes={notes}")
    try:
        ga.on_round_start(1, {"exam": "r1", "not_json": object()})  # context 里不能序列化的跳过
        d = ga.decide(state(), None, None, LEGAL)
        assert d.action == Action.skip() and d.plugin == "ext@1.0.0" and d.reason == "选最后一个"
        ga.executed(d.action)
        time.sleep(0.3)
        assert '"exam.executed"' in notes.read_text()
        assert not RECORD.uses_hidden
    finally:
        p.close()


def test_exam_proxy_null_defers_to_builtin(tmp_path, monkeypatch):
    p, ga = guarded(tmp_path, "mode=null")
    try:
        d = ga.decide(state(), None, None, LEGAL)
        assert (
            d.reason == "内置"
            and RECORD.points["exam.hif"]["errors"] == 0
            and RECORD.points["exam.hif"]["deferred"] == 1
        )
    finally:
        p.close()


def test_exam_proxy_out_of_range_is_invalid(tmp_path, monkeypatch):
    p, ga = guarded(tmp_path, "mode=oob")
    try:
        d = ga.decide(state(), None, None, LEGAL)
        assert d.reason == "内置" and RECORD.points["exam.hif"]["errors"] == 1
    finally:
        p.close()


def test_exam_timeout_from_strategy_falls_back(tmp_path, monkeypatch):
    cfg = tmp_path / "s.json"
    cfg.write_text(json.dumps({"version": 1, "exam.hif": "ext", "timeouts": {"ext": 0.5}}))
    monkeypatch.setenv("HIRO_STRATEGY_FILE", str(cfg))
    strategy.reset()
    p, ga = guarded(tmp_path, "mode=sleep")
    try:
        t0 = time.monotonic()
        d = ga.decide(state(), None, None, LEGAL)
        assert d.reason == "内置" and time.monotonic() - t0 < 5
        assert not p.process.alive()
    finally:
        p.close()


def test_undeclared_hidden_is_marked_and_warned(tmp_path, monkeypatch):
    p, ga = guarded(tmp_path, "mode=hidden")
    try:
        d = ga.decide(state(), None, None, LEGAL)
        ga.executed(d.action)
        assert RECORD.uses_hidden and "seed" in RECORD.hidden_fields["ext@1.0.0"]
        assert any("没声明" in w for w in RECORD.warnings)
    finally:
        p.close()


def test_declared_uses_hidden_marks_after_executed_step(tmp_path):
    p, ga = guarded(tmp_path, uses_hidden=True)
    try:
        d = ga.decide(state(), None, None, LEGAL)
        assert not RECORD.uses_hidden  # 还没真的执行
        ga.executed(d.action)
        assert RECORD.uses_hidden
    finally:
        p.close()


def test_produce_proxy_decision_dict(tmp_path):
    p = make_proxy("produce_advisor", entry(tmp_path, "produce_advisor", modes=["hif"], pages=["CONSULT"]))
    try:
        want = Decision(action=Action.skip(), reason="插件定的")
        d = p.decide("CONSULT", {"turn": 1}, n_options=3, kw={"reply": want.to_dict()})
        assert isinstance(d, Decision) and d.action == Action.skip() and d.reason == "插件定的"
        assert p.decide("CONSULT", {"turn": 1}, n_options=3, kw={"reply": None}) is None
        assert p.pages == frozenset({"CONSULT"})
    finally:
        p.close()


def test_source_proxy_reads(tmp_path, monkeypatch):
    p = make_proxy("observation_source", entry(tmp_path, "observation_source", trust="save", pages=["HIF_EXAM"]))
    try:
        r = p.read("HIF_EXAM", 123.5, {"turn": 1})
        assert (
            isinstance(r, SourceRead)
            and r.t == 123.5
            and r.fields == {"score": 1234}
            and r.hidden == {"deck_order": ["a"]}
        )
        p.close()
        q = make_proxy("observation_source", entry(tmp_path, "observation_source", trust="save", args=("mode=null",)))
        try:
            assert q.read("HIF_EXAM", 1.0, None) is None
        finally:
            q.close()
        assert p.trust == "save"
    finally:
        p.close()


def test_inprocess_exam_plugin_respects_strategy_timeout(tmp_path, monkeypatch):
    """原来考试路径不看 timeouts：进程内的出招插件卡住时整局等着。写了超时就按它交回原来的出招。"""

    class Slow:
        id, version, contracts = "slow", "1", "1"

        def on_round_start(self, round_no, context): ...
        def on_round_end(self, result): ...

        def decide(self, state, memory, previews, legal):
            time.sleep(3)
            return Decision(action=legal[1], reason="慢")

    cfg = tmp_path / "s.json"
    cfg.write_text(json.dumps({"version": 1, "exam.hif": "slow", "timeouts": {"slow": 0.3}}))
    monkeypatch.setenv("HIRO_STRATEGY_FILE", str(cfg))
    strategy.reset()
    ga = ex.GuardedAdvisor(Slow(), Fallback(), "slow@1", "exam.hif", plugin_id="slow", mode="hif")
    t0 = time.monotonic()
    d = ga.decide(state(), None, None, LEGAL)
    assert d.reason == "内置" and time.monotonic() - t0 < 2 and RECORD.points["exam.hif"]["errors"] == 1

    # 没写超时：照旧不限时（不改现有插件的行为）——不套 call_with_timeout，直接调插件
    class Fast(Slow):
        id = "fast"

        def decide(self, state, memory, previews, legal):
            return Decision(action=legal[1], reason="快")

    def boom(*a, **k):
        raise AssertionError("没写超时时不该套线程计时")

    monkeypatch.setattr("hiro.brain.plugin_gate.call_with_timeout", boom)
    monkeypatch.delenv("HIRO_STRATEGY_FILE")
    strategy.reset()
    fast = ex.GuardedAdvisor(Fast(), Fallback(), "fast@1", "exam.hif", plugin_id="fast", mode="hif")
    d = fast.decide(state(), None, None, LEGAL)
    assert d.reason == "快" and d.action == LEGAL[1]
