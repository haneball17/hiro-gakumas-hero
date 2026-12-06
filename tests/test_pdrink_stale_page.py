"""DMM qualifyverify4（11-17 14:37）：饮料溢出页刚出现、还没在状态里稳定（state.page 仍是上一页 DECK_LIST，page_fields 是牌组一览的），
处理器就决策了：决策器没读到 held / incoming，兜底「不换」→ 点「残す」（放弃新饮料）。下一拍主循环又把过渡帧判成 PDRINK_MAX，
处理器重入、观测写死 scene=PDRINK_MAX，「報酬スキップ」确认框已盖在上面，重新决策成「换」，点被挡住的勾选框，2 次没生效停机。"""

from types import SimpleNamespace as NS

from hiro.contracts import Action, ActionKind, Decision, GameState

import pytest

pytestmark = [pytest.mark.play]


def test_overflow_decider_waits_when_fields_are_from_another_page():
    from hiro.brain.deciders import ProduceDeciders
    from hiro.brain.state import CAMPUS_HIRO

    st = GameState(page={"name": "DECK_LIST"}, page_fields={"cards": [], "complete": True},
                   produce={"mode": "produce-007", "drink_capacity": 4, "drinks": ["pdrink_02-1-008", "pdrink_00-2-008", "pdrink_00-2-009", "pdrink_00-3-001"]})  # fmt: skip
    d = ProduceDeciders(CAMPUS_HIRO, None).decide("PDRINK_MAX", st)
    assert d.action.kind is ActionKind.WAIT, (d.action, d.reason)


def _strategy(monkeypatch, pages, confirm_on_top=lambda img: False):
    import hiro.produce.hif as hif

    seen, confirms = [], []
    st = {"i": 0}

    def observe(**k):
        st["i"] += 1
        name = pages[min(st["i"], len(pages)) - 1]
        sess.state = GameState(
            page={"name": name}, pending_page=None if name == "PDRINK_MAX" else {"name": "PDRINK_MAX", "stable": False}
        )
        return NS(fields={})

    class Deciders:
        def decide(self, page, state):
            seen.append(state.page.get("name") if isinstance(state.page, dict) else state.page.name)
            return Decision(Action(ActionKind.DISCARD_DRINK, {"discard": [], "receive": False}), "不收", "rule", 0.8)

    sess = NS(
        state=GameState(page={"name": "DECK_LIST"}),
        observe=observe,
        record=lambda *a, **k: None,
        recover=lambda *a, **k: None,
    )
    strat = hif.HifCore.__new__(hif.HifCore)
    strat.s, strat.deciders = sess, Deciders()
    strat.on_pdrink_max_confirm = lambda ctx: confirms.append(1)
    monkeypatch.setattr(hif, "sleep", lambda s: None)
    monkeypatch.setattr(hif, "device", NS(screenshot=lambda: None))
    monkeypatch.setattr(hif, "_confirm_on_top", confirm_on_top)
    monkeypatch.setattr("hiro.produce.drink_swap.skip_incoming", lambda **k: True)
    return strat, seen, confirms


def test_handler_waits_for_page_to_settle_before_deciding(monkeypatch):
    strat, seen, _ = _strategy(monkeypatch, ["DECK_LIST", "DECK_LIST", "PDRINK_MAX"])
    strat.on_pdrink_max(None)
    assert seen == ["PDRINK_MAX"]


def test_handler_hands_covering_confirm_to_confirm_handler(monkeypatch):
    strat, seen, confirms = _strategy(monkeypatch, ["PDRINK_MAX"], confirm_on_top=lambda img: True)
    strat.on_pdrink_max(None)
    assert seen == [] and confirms == [1]


def test_reentry_after_skip_waits_for_confirm_instead_of_redeciding(monkeypatch):
    calls = {"n": 0}

    def on_top(img):
        calls["n"] += 1
        return calls["n"] >= 3  # 「残す」点过，确认框过两拍才弹出

    strat, seen, confirms = _strategy(monkeypatch, ["PDRINK_MAX"], confirm_on_top=on_top)
    strat._skip_incoming_drink = True
    strat.on_pdrink_max(None)
    assert seen == [] and confirms == [1]


def _confirm_strategy(monkeypatch, on_top):
    import hiro.produce.hif as hif

    clicks, stops = [], []

    class Deciders:
        def decide(self, page, state):
            return Decision(
                Action(ActionKind.DIALOG, {"kind": "reward_skip", "confirm": False}),
                "没有放弃新饮料的决策",
                "rule",
                0.5,
            )

    sess = NS(
        state=GameState(), observe=lambda **k: NS(fields={}), record=lambda *a, **k: None, recover=lambda *a, **k: None
    )
    strat = hif.HifCore.__new__(hif.HifCore)
    strat.s, strat.deciders = sess, Deciders()
    strat._stop = lambda page, why, **k: stops.append(why)
    monkeypatch.setattr(hif, "sleep", lambda s: None)
    monkeypatch.setattr(hif, "device", NS(screenshot=lambda: None, click=lambda *a: clicks.append(a)))
    monkeypatch.setattr(hif, "_confirm_on_top", on_top)
    return strat, clicks, stops


def test_confirm_cancel_waits_for_dialog_to_close(monkeypatch):
    """qualifyverify4 续跑（14:58）：「報酬スキップ」没有对应决策 → 点キャンセル 就返回；DMM 约 4 秒后才响应，主循环又看到确认框，
    算成「连续出现」停机。点完等确认框关掉再返回（关掉之后真的又弹出来才算第二次，test_hook_takeover 管那条）。"""
    polls = {"n": 0}

    def on_top(img):
        polls["n"] += 1
        return polls["n"] <= 3  # 点完キャンセル 后确认框还在 3 拍才关

    strat, clicks, stops = _confirm_strategy(monkeypatch, on_top)
    strat.on_pdrink_max_confirm(None)
    assert clicks == [(218, 1160)] and stops == [] and polls["n"] == 4  # 等到关掉才返回


def test_reentry_after_skip_page_already_closed_without_confirm(monkeypatch):
    """12-02 千奈 H.I.F 18:42：饮料满、决策不收新饮料，点「残す」生效了（持有全勾、新饮料没勾：不弹「報酬スキップ」确认，
    直接关）。框滑出去那一帧又被判成 PDRINK_MAX，处理器重入等确认框没等到，重新决策、找「離れる」3 次（页面早没了）→ 停机。
    重入时确认框没出来、溢出页也已经不在了：当作已经跳过，不重新决策、不停机。"""
    strat, seen, confirms = _strategy(monkeypatch, ["PDRINK_MAX"])
    stops = []
    strat._stop = lambda page, why, **k: stops.append(why)
    monkeypatch.setattr("hiro.produce.drink_swap.skip_incoming", lambda **k: False)
    monkeypatch.setattr("hiro.produce.drink_swap.overflow_page", lambda img: (False, None), raising=False)
    strat._skip_incoming_drink = True
    strat.on_pdrink_max(None)
    assert seen == [] and stops == [] and confirms == [] and not strat._skip_incoming_drink


def test_reentry_after_skip_page_still_open_redecides(monkeypatch):
    """确认框没出来、溢出页还在（「残す」多半没点到）：照旧按画面重新决策。"""
    strat, seen, confirms = _strategy(monkeypatch, ["PDRINK_MAX"])
    monkeypatch.setattr("hiro.produce.drink_swap.overflow_page", lambda img: (True, None), raising=False)
    strat._skip_incoming_drink = True
    strat.on_pdrink_max(None)
    assert seen == ["PDRINK_MAX"] and confirms == []


def test_skip_loop_page_gone_after_recent_tap_is_not_a_stop(monkeypatch):
    """刚点过「残す」重入、等确认框时溢出页还在（框还在滑），重新决策后要点时页面已经没了：当作已跳过，不停机。"""
    strat, seen, _ = _strategy(monkeypatch, ["PDRINK_MAX"])
    stops = []
    strat._stop = lambda page, why, **k: stops.append(why)
    pages = iter([True])
    monkeypatch.setattr("hiro.produce.drink_swap.overflow_page", lambda img: (next(pages, False), None), raising=False)
    monkeypatch.setattr("hiro.produce.drink_swap.skip_incoming", lambda **k: False)
    strat._skip_incoming_drink = True
    strat.on_pdrink_max(None)
    assert seen == ["PDRINK_MAX"] and stops == []


def test_skip_loop_page_unrecognised_without_recent_tap_still_stops(monkeypatch):
    """没点过「残す」就三次都认不出溢出页（Mac h9 11-15 标题模板 0.33）：照旧停机说清楚，不当成已跳过反复重入。"""
    strat, seen, _ = _strategy(monkeypatch, ["PDRINK_MAX"])
    stops = []
    strat._stop = lambda page, why, **k: stops.append(why)
    monkeypatch.setattr("hiro.produce.drink_swap.overflow_page", lambda img: (False, None), raising=False)
    monkeypatch.setattr("hiro.produce.drink_swap.skip_incoming", lambda **k: False)
    strat.on_pdrink_max(None)
    assert seen == ["PDRINK_MAX"] and len(stops) == 1 and "離れる" in stops[0]
