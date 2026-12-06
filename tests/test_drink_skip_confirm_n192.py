"""N192（12-03 Mac 第 42 张【学園生活】十王星南 初 MASTER，13:13）：活動支給的饮料三选一决定「不拿」，点「受け取らない」后弹
「報酬スキップ」确认框；确认决策读的 overflow_skip 还是 40 秒前另一次饮料溢出（PDRINK_MAX）留下的「丢旧收新」，于是点了キャンセル。
SELECT_DRINK 的决策也要更新 overflow_skip：不拿 → 确认跳过；拿 → 不跳过。"""

from hiro.brain.deciders import ProduceDeciders, action_key
from hiro.brain.state import CAMPUS_HIRO
from hiro.contracts import Action, ActionKind, Decision, GameState


def _deciders(monkeypatch, select_decision):
    d = ProduceDeciders(CAMPUS_HIRO, None)
    monkeypatch.setattr(d, "select_drink", lambda state, **kw: select_decision)
    d.overflow_skip = False  # 之前一次 PDRINK_MAX 决定了丢旧收新，没有确认框来消费
    return d


def test_select_drink_skip_then_confirm_yes(monkeypatch):
    skip = Decision(Action(ActionKind.EXCLUDE_CARD, {"pick_index": 0}), "不拿", "rule", 0.9, decider="select_drink")
    d = _deciders(monkeypatch, skip)
    d.decide("SELECT_DRINK", GameState(page_fields={"candidates": []}))
    assert action_key(d.decide("PDRINK_MAX_CONFIRM", GameState()).action) == "dialog:reward_skip:yes"


def test_select_drink_take_then_confirm_no(monkeypatch):
    take = Decision(Action.activate_effect(1), "拿第 2 瓶", "rule", 0.9, decider="select_drink")
    d = _deciders(monkeypatch, take)
    d.overflow_skip = True
    d.decide("SELECT_DRINK", GameState(page_fields={"candidates": []}))
    assert action_key(d.decide("PDRINK_MAX_CONFIRM", GameState()).action) == "dialog:reward_skip:no"


def test_select_drink_reentry_under_confirm_hands_off(monkeypatch):
    """点过「受け取らない」后确认框盖上来、背景又判成选饮料页：交给确认处理，不重新决策、不抛异常。"""
    from types import SimpleNamespace as NS

    import hiro.produce.hif as hif

    strat = hif.HifCore.__new__(hif.HifCore)
    strat._skip_incoming_drink = True
    confirms = []
    strat.on_pdrink_max_confirm = lambda ctx: confirms.append(1)
    monkeypatch.setattr(strat, "_drink_full_skip", lambda: False, raising=False)
    monkeypatch.setattr(hif, "device", NS(screenshot=lambda: None))
    monkeypatch.setattr(hif, "_confirm_on_top", lambda img: True)
    strat.on_select_drink(None)
    assert confirms == [1]


def test_skip_commit_without_dont_claim_returns_false(monkeypatch):
    from types import SimpleNamespace as NS

    from hiro.produce import card_ops

    monkeypatch.setattr(card_ops, "device", NS(screenshot=lambda: None, click=lambda *a: None))
    monkeypatch.setattr("hiro.vision.ui_templates.tpl", lambda name: NS(find=lambda img: None))
    assert card_ops.drink_select_commit(None, sleep=lambda s: None) is False


def test_skip_commit_miss_is_recorded_not_executed(monkeypatch):
    """不拿但找不到「受け取らない」：执行记录写没生效（不被 trust_commit 改成成功），只提交一次、不反复点（CodeRabbit #338）。"""
    from types import SimpleNamespace as NS

    import hiro.produce.card_ops as card_ops
    import hiro.produce.hif as hif
    from hiro.contracts import ExecutionResult

    strat = hif.HifCore.__new__(hif.HifCore)
    strat._skip_incoming_drink = False
    records, commits = [], []
    skip = Decision(Action(ActionKind.EXCLUDE_CARD, {"pick_index": 0}), "不拿", "rule", 0.9, decider="select_drink")

    def verify(action, **kw):
        return ExecutionResult(action=action, ok=False, taps=[], waited_s=0.0, page_before="SELECT_DRINK",
                               page_after="SELECT_DRINK", expected_transition=True, retries=0, error="页面没变")  # fmt: skip

    strat.s = NS(
        observe=lambda **kw: NS(), state=NS(page_fields={"candidates": [1, 2, 3]}), verify=verify,
        record=lambda obs, decision=None, execution=None, **kw: records.append(execution),
        note=lambda *a: None, recover=lambda *a: None,
    )  # fmt: skip
    deciders = NS(overflow_skip=None)

    def decide(*a, **kw):
        deciders.overflow_skip = True  # 同 ProduceDeciders：SELECT_DRINK 决定不拿就写「确认跳过」
        return skip

    deciders.decide = decide
    strat.deciders = deciders
    strat._note_fallback = lambda *a: None
    monkeypatch.setattr(strat, "_drink_full_skip", lambda: False, raising=False)
    monkeypatch.setattr(hif, "device", NS(screenshot=lambda: None))
    monkeypatch.setattr(card_ops, "drink_select_can_skip", lambda img: True)
    monkeypatch.setattr(card_ops, "drink_select_commit", lambda i, **kw: commits.append(i) or False)
    strat.on_select_drink(None)
    assert commits == [None]
    assert len(records) == 1 and records[0].ok is False and "受け取らない" in records[0].error
    assert strat._skip_incoming_drink is False  # 没提交「不拿」：不给之后的確認框放行
    assert deciders.overflow_skip is None  # 决策器那边这次写的「确认跳过」也撤回


def test_take_decision_retires_skip_permission(monkeypatch):
    """之前留下的「不拿」放行，这次决定拿时作废（CodeRabbit #338）。"""
    from types import SimpleNamespace as NS

    import hiro.produce.card_ops as card_ops
    import hiro.produce.hif as hif
    from hiro.contracts import ExecutionResult

    strat = hif.HifCore.__new__(hif.HifCore)
    strat._skip_incoming_drink = True
    take = Decision(Action.activate_effect(1), "拿第 2 瓶", "rule", 0.9, decider="select_drink")
    ok = ExecutionResult(action=take.action, ok=True, taps=[], waited_s=0.0, page_before="SELECT_DRINK",
                         page_after="X", expected_transition=True, retries=0, error=None)  # fmt: skip
    strat.s = NS(observe=lambda **kw: NS(), state=NS(page_fields={"candidates": [1, 2, 3]}),
                 verify=lambda action, **kw: ok, record=lambda *a, **kw: None, note=lambda *a: None, recover=lambda *a: None)  # fmt: skip
    strat.deciders = NS(decide=lambda *a, **kw: take)
    strat._note_fallback = lambda *a: None
    strat._confirm_acquire = lambda: None
    monkeypatch.setattr(strat, "_drink_full_skip", lambda: False, raising=False)
    monkeypatch.setattr(hif, "device", NS(screenshot=lambda: None))
    monkeypatch.setattr(hif, "_confirm_on_top", lambda img: False)
    monkeypatch.setattr(hif, "ops", NS(fast_acquire=lambda pos: True))
    monkeypatch.setattr(card_ops, "drink_select_can_skip", lambda img: True)
    strat.on_select_drink(None)
    assert strat._skip_incoming_drink is False
