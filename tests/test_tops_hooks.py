"""用本地 JSON、真实子进程和模拟设备验证 TOPS 策略边界。"""

import json
import time
from pathlib import Path
from types import SimpleNamespace as NS

from hiro import plugins, plugins_external, strategy
from hiro.brain import plugin_gate, tops_hooks
from hiro.brain.tops import TopsRunState, choose_card_to_enhance, choose_setup_customize_card
from hiro.contracts import Action, ActionKind, Decision
from hiro.plugin_record import RECORD
from hiro.runtime import tops_play

import pytest

pytestmark = pytest.mark.play_free
EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "tops-advisor"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    plugins.reset()
    strategy.reset()
    plugin_gate.reset()
    RECORD.reset(closers=True)
    monkeypatch.setenv("HIRO_HOME", str(tmp_path))
    monkeypatch.delenv("HIRO_STRATEGY_FILE", raising=False)
    yield
    plugins_external.close_all()
    plugins.reset()
    strategy.reset()
    plugin_gate.reset()
    RECORD.reset(closers=True)


def configure(pid="tops_priority", **extra):
    cfg = strategy.from_dict({"version": 1, "produce.tops": dict.fromkeys(strategy.TOPS_PAGES, pid), **extra})
    assert not cfg.warnings
    strategy._current = cfg


def test_external_example_process(tmp_path):
    manifest = json.loads((EXAMPLE / "plugin.json").read_text())
    entry = {**manifest, "advisors": manifest["contributes"]["advisors"], "dir": str(EXAMPLE)}
    path = plugins_external.advisors_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"plugins": [entry]}))
    configure(entry["id"])
    s = TopsRunState(bonus_pct=[350, 180, 270])
    assert tops_hooks.choose("TOPS_LESSON_SELECT", s, [{"keys": [a]} for a in ("Vo", "Da", "Vi")]) == 1
    assert tops_hooks.pick_reward(s, [{"items": []}, {"items": [{"name": "アドリブ"}]}], [0, 1]) == 1
    assert tops_hooks.pick_breakthrough(s, [{"code": "unknown"}, {"code": "062", "label": "x"}], [0, 1]) == 1
    assert tops_hooks.choose("TOPS_SETUP", s, [{"keys": ["default"]}]) == 0
    for page in ("TOPS_SETUP_ENHANCE", "TOPS_SETUP_CUSTOMIZE"):
        assert tops_hooks.pick_card(page, s, [{"name": "other"}, {"name": "アドリブ"}], [0, 1], 0) == 1
    assert tops_hooks.pick_reward(s, [{"items": [{"name": "other"}]}], [0]) is None
    # 在数据目录替换偏好，不改插件代码。
    data = tmp_path / "plugin-data" / entry["id"]
    data.mkdir(parents=True, exist_ok=True)
    (data / "preferences.json").write_text(json.dumps({"TOPS_LESSON_SELECT": ["Vi"]}))
    assert tops_hooks.choose("TOPS_LESSON_SELECT", s, [{"keys": [a]} for a in ("Vo", "Da", "Vi")]) == 2


def test_lesson_per_idol_and_resume(tmp_path, monkeypatch):
    configure(
        **{
            "options.tops": {"tops_priority": {"TOPS_LESSON_SELECT": ["Da"]}},
            "idols": {"abc": {"options.tops": {"tops_priority": {"TOPS_LESSON_SELECT": ["Vi"]}}}},
        }
    )
    game = tops_play.TopsPlay(None, scratch_dir=tmp_path)
    taps = []
    rt = NS(device=NS(tap=lambda *xy: taps.append(xy), screenshot=lambda: None), sleep=lambda _: None)
    hit = NS(
        name="TOPS_LESSON_SELECT",
        fields={"vo_pos": (1, 1), "vi_pos": (3, 3), "da_pos": (2, 2), "vi_select_btn": (3, 4)},
    )
    monkeypatch.setattr(tops_play, "tops_classify", lambda _: hit)
    for idol, attr, expected, bonus in [
        ("i_card-abc-3-001", "Vi", [(3, 3)], [0, 0, 100]),
        ("i_card-def-3-001", "Da", [(2, 2), (2, 2)], [0, 100, 0]),
    ]:
        game._acted = None
        game.state.idol_id = idol
        taps.clear()
        game.on_lesson_select(rt, None, hit)
        assert taps == expected
        state = TopsRunState.load(game.state_path)
        assert state.lesson_attr == attr
        state.apply_lesson_result(cleared=True, perfect=True)
        assert state.bonus_pct == bonus


def test_shop_policy_and_page_change(tmp_path, monkeypatch):
    configure(**{"options.tops": {"tops_priority": {"TOPS_SETUP": ["recover"]}}})
    game = tops_play.TopsPlay(None, scratch_dir=tmp_path)
    taps = []
    rt = NS(device=NS(tap=lambda *xy: taps.append(xy), screenshot=lambda: None), sleep=lambda _: None)
    hit = NS(name="TOPS_SETUP", fields={"hp": 35, "max_hp": 35, "p_points": 120, "exit_btn": (4, 5), "custom_left": 2})
    monkeypatch.setattr(tops_play, "tops_classify", lambda _: NS(name="TOPS_DATA_DISCARD"))
    assert game.on_setup(rt, None, hit) == tops_play.STAY
    assert not taps
    monkeypatch.setattr(tops_play, "tops_classify", lambda _: hit)
    game.on_setup(rt, None, hit)
    assert taps == [(4, 5)] and game.state.p_points == 120


def test_cards_filtered_before_plugin():
    s = TopsRunState()
    cards = [{"name": "A", "dimmed": True}, {"name": "B", "upgrade": 1}, {"name": "C", "upgrade": 0}]
    eligible = []
    choose_card_to_enhance(cards, eligible=eligible)
    assert eligible == [2]
    configure(**{"options.tops": {"tops_priority": {"TOPS_SETUP_ENHANCE": ["A", "B", "C"]}}})
    assert tops_hooks.pick_card("TOPS_SETUP_ENHANCE", s, cards, eligible, None) == 2
    eligible = []
    choose_setup_customize_card(cards, set(), eligible=eligible)
    assert eligible == [1]


@pytest.mark.parametrize("bad", ["timeout", "error", "tap", "negative", "range", "bool", "extra", "defer"])
def test_bad_decision_defers_without_mutating_state(bad):
    class Bad(tops_hooks.PriorityAdvisor):
        id = "broken"

        def decide(self, page, state, *, n_options, kw):
            state["deck"].clear()
            kw["choices"].clear()
            if bad == "timeout":
                time.sleep(0.2)
            if bad == "error":
                raise ValueError("invalid")
            if bad == "defer":
                return None
            kind = ActionKind.RECOVER if bad == "tap" else ActionKind.EVENT_SELECT
            args = {"select": {"negative": -1, "range": 1, "bool": False}.get(bad, 0)}
            if bad == "extra":
                args["x"] = 100
            return Decision(Action(kind, args))

    plugins.register("produce_advisor", Bad, id="broken")
    configure("broken", timeouts={"broken": 0.05})
    s = TopsRunState(deck=[{"name": "a"}])
    choices = [{"keys": ["Vo"]}]
    assert tops_hooks.choose("TOPS_LESSON_SELECT", s, choices) is None
    assert s.deck == [{"name": "a"}] and choices == [{"keys": ["Vo"]}]


def test_tops_scope_never_claims_exam_or_other_pages():
    cfg = strategy.from_dict(
        {"version": 1, "exam.tops": "x", "produce.tops": {"STUDY": "x"}, "produce.hif": {"TOPS_SETUP": "x"}}
    )
    assert len(cfg.warnings) == 3
    assert cfg.produce_for("STUDY", "tops") is None
    assert cfg.produce_for("TOPS_SETUP", "hif") is None
    assert cfg.exam_for("tops") is None


@pytest.mark.parametrize("page", ["TOPS_REWARD", "TOPS_BREAKTHROUGH"])
def test_matching_choice_skips_reroll_and_taps_original_slot(page, tmp_path, monkeypatch):
    from hiro.brain import tops

    configure(**{"options.tops": {"tops_priority": {page: ["B", "062"]}}})
    game = tops_play.TopsPlay(None, scratch_dir=tmp_path)
    taps = []
    rt = NS(device=NS(tap=lambda *xy: taps.append(xy), screenshot=lambda: None), sleep=lambda _: None)
    slots = [(100, 200), (200, 200), (300, 200)]
    hit = NS(
        name=page,
        fields={"tickets": 10, "slots": slots, "accept": (350, 1000), "rerolls": [(100, 100), (200, 100), (300, 100)]},
    )
    monkeypatch.setattr(tops_play, "tops_classify", lambda _: hit)
    if page == "TOPS_REWARD":
        names = iter(["A", "B", "C"])
        monkeypatch.setattr(
            tops_play, "read_reward_slot_detail", lambda _: {"items": [{"name": next(names)}], "raw": "read"}
        )
        monkeypatch.setattr(tops_play, "score_reward_pair", lambda *_: 1)
        monkeypatch.setattr(tops, "_is_master_pitem", lambda _: None)
        monkeypatch.setattr(
            game.state.__class__, "add_reward_by_name", lambda self, name, desc: self.item_names.append(name)
        )
        game.on_reward(rt, None, hit)
        assert game.state.item_names == ["B"]
    else:
        codes = iter(["061", "062", "063"])
        monkeypatch.setattr(tops_play, "read_breakthrough_slot_detail", lambda _: {"text": next(codes), "clean": True})
        monkeypatch.setattr(tops_play, "parse_breakthrough", lambda code: {"code": code, "label": "test"})
        monkeypatch.setattr(tops_play, "score_breakthrough", lambda *_: 1)
        monkeypatch.setattr(tops_play, "should_reroll_breakthrough", lambda *_: 0)
        game.on_breakthrough(rt, None, hit)
        assert "062" in game.state.breakthroughs[0]
    assert taps == [*slots, slots[1], hit.fields["accept"]]
    assert game.state.tickets == 10
