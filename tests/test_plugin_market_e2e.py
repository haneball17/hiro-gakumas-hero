"""插件市场端到端（设计稿 10.6）：桌面端（Go）从假市场装 examples/advisor-plugin、同意、打开「考试出牌 · H.I.F」；
hiro 按 advisors.json / strategy.json 选到这个外部插件，走 run_exam 同一条路（pick_advisor → GuardedAdvisor）打几步：
决策来自插件、记进 plugins.json；进程被杀能重起一次，再被杀交回原来的出招；超时也交回。没有 Go 时跳过。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from hiro import plugins, strategy
from hiro.brain.state import BattleState
from hiro.contracts.action import Action
from hiro.contracts.decision import Decision
from hiro.exec import exam as ex
from hiro.plugin_record import RECORD

import pytest

ROOT = Path(__file__).resolve().parents[1]
ID = "example-advisor"
LEGAL = [Action.play_card(1), Action.play_card(0), Action.skip()]

pytestmark = pytest.mark.skipif(shutil.which("go") is None, reason="端到端要 Go 工具链（桌面端那一半）")


class Fallback:
    def on_round_start(self, round_no, context): ...
    def on_round_end(self, result): ...

    def decide(self, state, memory, previews, legal):
        return Decision(action=legal[-1], reason="原来的出招")


@pytest.fixture(scope="module")
def home(tmp_path_factory) -> Path:
    h = tmp_path_factory.mktemp("e2e-home")
    env = {**os.environ, "HIRO_E2E_HOME": str(h)}
    r = subprocess.run(["go", "test", "./extplugin/", "-run", "TestE2EMarketSetup", "-count=1"], cwd=ROOT / "app",
                       env=env, capture_output=True, text=True, timeout=600)  # fmt: skip
    assert r.returncode == 0, r.stdout + r.stderr
    return h


@pytest.fixture(autouse=True)
def _env(home, monkeypatch, tmp_path):
    plugins.reset()
    strategy.reset()
    RECORD.reset()
    monkeypatch.setenv("HIRO_HOME", str(home))
    monkeypatch.setenv("HIRO_STRATEGY_FILE", str(home / "strategy.json"))
    strategy.reset()
    RECORD.bind(tmp_path / "trace")
    yield
    for p in plugins.available("exam_advisor"):
        obj = plugins.get_by_id("exam_advisor", p.id)
        if obj is not None and hasattr(obj, "close"):
            obj.close()
    plugins.reset()
    strategy.reset()
    RECORD.reset()


def advisor():
    """和 run_exam 一样：strategy.json 选到插件就包一层 GuardedAdvisor，原来的出招兜底。"""
    fb = Fallback()
    picked = ex.pick_advisor("r1", None, given=fb, idol="i_card-shro-3-007")
    assert picked is not fb, "strategy.json 的 exam.hif 应选到外部插件"
    pid = strategy.current().exam_for("hif", idol="i_card-shro-3-007")
    return picked, ex.GuardedAdvisor(picked, fb, plugins.label(picked), "exam.hif", plugin_id=pid, mode="hif")


def step(ga):
    st = BattleState(exam="r1", turn=1, remaining_turns=9, hp=30, max_hp=30, genki=0, hand=[])
    d = ga.decide(st, None, None, LEGAL)
    if d.plugin:
        ga.executed(d.action)
    return d


def test_desktop_side_wrote_files(home):
    adv = json.loads((home / "plugins" / "advisors.json").read_text(encoding="utf-8"))["plugins"]
    assert [a["id"] for a in adv] == [ID] and adv[0]["source"] == "market-community"
    assert json.loads((home / "strategy.json").read_text(encoding="utf-8"))["exam.hif"] == ID
    src = json.loads((home / "plugins" / "sources.json").read_text(encoding="utf-8"))
    assert src[ID]["type"] == "market"


def test_decisions_come_from_plugin(tmp_path):
    picked, ga = advisor()
    assert getattr(picked, "origin", None) == "external"
    ga.on_round_start(1, {"exam": "r1"})
    for _ in range(3):
        d = step(ga)
        assert d.action == LEGAL[0] and d.plugin == f"{ID}@0.1.0"
    ga.on_round_end({"score": 1})
    assert RECORD.points["exam.hif"]["decided"] == 3 and RECORD.points["exam.hif"]["errors"] == 0
    RECORD.flush()
    rec = json.loads((tmp_path / "trace" / "plugins.json").read_text(encoding="utf-8"))
    assert rec["points"]["exam.hif"]["plugin"] == f"{ID}@0.1.0"
    assert (tmp_path / "trace" / f"plugin-{ID}.log").exists()


def test_killed_process_restarts_once_then_falls_back():
    picked, ga = advisor()
    assert step(ga).plugin
    picked.process._proc.kill()
    picked.process._proc.wait(timeout=5)
    assert step(ga).plugin  # 重起一次
    picked.process._proc.kill()
    picked.process._proc.wait(timeout=5)
    d = step(ga)
    assert d.reason == "原来的出招" and RECORD.points["exam.hif"]["errors"] == 1  # 起过两次，不再起


def test_timeout_falls_back(home, tmp_path, monkeypatch):
    cfg = json.loads((home / "strategy.json").read_text(encoding="utf-8"))
    cfg["timeouts"] = {ID: 0}  # 0 秒：示例插件本机管道上不到 1 毫秒就回，只有 0 才必然超时
    p = tmp_path / "s.json"
    p.write_text(json.dumps(cfg), encoding="utf-8")
    monkeypatch.setenv("HIRO_STRATEGY_FILE", str(p))
    strategy.reset()
    picked, ga = advisor()
    d = step(ga)
    assert d.reason == "原来的出招" and RECORD.points["exam.hif"]["errors"] == 1
    assert not picked.process.alive()
