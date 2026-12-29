"""examples/advisor-plugin（插件市场设计稿第 9 节）：真示例按 advisors.json 那样起进程跑一遍——考试选第一个合法动作、
授業页选第一项、别的页不管；环境变量和初星助手（Go 的 pluginEnv）同一份允许列表。"""

from __future__ import annotations

import json
from pathlib import Path

from hiro import plugins, strategy
from hiro.brain.state import BattleState
from hiro.contracts.action import Action, ActionKind
from hiro.contracts.decision import Decision
from hiro.exec import exam as ex
from hiro.plugin_record import RECORD
from hiro.plugins_external import make_proxy, plugin_env

import pytest

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "advisor-plugin"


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


def entry() -> dict:
    man = json.loads((EXAMPLE / "plugin.json").read_text(encoding="utf-8"))
    return {"id": man["id"], "name": man["name"], "version": man["version"], "dir": str(EXAMPLE), "command": man["command"],
            "advisors": man["contributes"]["advisors"], "uses_hidden": man.get("uses_hidden", False), "source": "local"}  # fmt: skip


class Fallback:
    def on_round_start(self, round_no, context): ...
    def on_round_end(self, result): ...

    def decide(self, state, memory, previews, legal):
        return Decision(action=legal[-1], reason="内置")


def test_example_exam_picks_first_legal():
    p = make_proxy("exam_advisor", entry())
    ga = ex.GuardedAdvisor(p, Fallback(), plugins.label(p), "exam.hif", plugin_id=p.id, mode="hif")
    try:
        ga.on_round_start(1, {"exam": "r1"})
        st = BattleState(exam="r1", turn=1, remaining_turns=9, hp=30, max_hp=30, genki=0, hand=[])
        d = ga.decide(st, None, None, [Action.play_card(2), Action.skip()])
        assert d.action == Action.play_card(2) and d.plugin == f"{p.id}@{p.version}"
        ga.executed(d.action)
        ga.on_round_end({"score": 1})
    finally:
        p.close()


def test_example_produce_study_only():
    p = make_proxy("produce_advisor", entry())
    try:
        p.begin({"idol": "shro"})
        d = p.decide("STUDY", {"turn": 3}, n_options=3, kw={})
        assert isinstance(d, Decision) and d.action.kind == ActionKind.EVENT_SELECT and d.action.args == {"select": 0}
        assert p.pages == frozenset({"STUDY"})
        p.end(None)
    finally:
        p.close()


def test_plugin_env_matches_go_allowlist(monkeypatch, tmp_path):
    """和 app/extplugin/ext.go 的 pluginEnv 同一份：只带起程序要的系统变量 + 插件四个变量，别的（模型 Key、HIRO_*、自定义）都不带。"""
    monkeypatch.setenv("DEEPSEEK_API_KEY", "x")
    monkeypatch.setenv("HIRO_LLM", "claude:sonnet")
    monkeypatch.setenv("SOME_TOOL_HOME", "/opt/x")
    env = plugin_env("demo", tmp_path, "advisor")
    assert {"HIRO_HOME", "HIRO_PLUGIN_ID", "HIRO_PLUGIN_DATA", "HIRO_PLUGIN_ROLE", "PATH"} <= set(env)
    assert not {"DEEPSEEK_API_KEY", "HIRO_LLM", "SOME_TOOL_HOME"} & set(env)
