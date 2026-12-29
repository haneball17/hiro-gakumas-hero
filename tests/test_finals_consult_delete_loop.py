"""12-04 千奈 H.I.F 本战（job 20261204-121857-c04b）：相談规则选删 積み重ね+（回忆带来的定制卡），删卡框读到定制、不删、取消；
回到相談又选同一个删卡，3 次后被重复保护停机。① 牌组一览读到的「定制」要记进账；② 同一次相談删卡没做成就不再选删卡。"""

from hiro.contracts import Event, GameState
from hiro.loop.events import _apply_deck

import pytest

KCNA = "i_card-kcna-3-019"
TSUMI = "p_card-03-act-1_042"  # 積み重ね（千奈回忆带来的定制卡）


def test_deck_review_keeps_customized_mark():
    s = GameState(produce={"deck": []})
    deck = [{"card_id": TSUMI, "upgrade": 1, "customized": True}, {"card_id": "x", "upgrade": 0, "customized": False}]
    _apply_deck(s, Event(seq=1, kind="DECK_REVIEW", origin="observed", args={"deck": deck}))
    assert s.produce["deck"][0].get("customized") is True
    assert not s.produce["deck"][1].get("customized")


def _finals(deck, p=300):
    from hiro.state.produce import FINALS

    return {"idol_card_id": KCNA, "mode": FINALS, "step": 6, "stamina": 30, "max_stamina": 40, "produce_point": p, "star": 0,
            "params": {"Vo": 900, "Da": 2400, "Vi": 1200}, "growth_permil": {}, "rerolls_left": 0, "excludes_left": 0,
            "deck": deck}  # fmt: skip


def test_finals_consult_does_not_repeat_failed_delete(monkeypatch):
    from hiro.brain.deciders import SLEEP_ID, ProduceDeciders, action_key
    from hiro.brain.state import profile_for

    pd = ProduceDeciders(profile_for(KCNA), None)
    monkeypatch.setattr(ProduceDeciders, "_hif_other", lambda self, state, ps=None: False)
    deck = [{"card_id": SLEEP_ID, "upgrade": 0}, {"card_id": TSUMI, "upgrade": 1}]
    pf = {"shelf": [], "services": {"delete": {"price": 125, "available": True}}}
    d1 = pd.decide("CONSULT", GameState(produce=_finals(deck), page_fields=pf))
    assert action_key(d1.action) == "buy:delete:0"
    # 删卡框里没删成（取消）：P 没少、价格没涨，同一次相談再决定时不能又选删卡
    d2 = pd.decide("CONSULT", GameState(produce=_finals(deck), page_fields=pf))
    assert not action_key(d2.action).startswith("buy:delete"), d2.reason


def _pd(monkeypatch):
    from hiro.brain.deciders import ProduceDeciders
    from hiro.brain.state import profile_for

    monkeypatch.setattr(ProduceDeciders, "_hif_other", lambda self, state, ps=None: False)
    return ProduceDeciders(profile_for(KCNA), None)


def _consult_after_deck_review(monkeypatch, customized):
    s = GameState(produce=_finals([]))
    review = {"deck": [{"card_id": TSUMI, "upgrade": 1, "customized": customized}]}
    _apply_deck(s, Event(seq=1, kind="DECK_REVIEW", origin="observed", args=review))
    pf = {"shelf": [], "services": {"delete": {"price": 125, "available": True}}}
    return _pd(monkeypatch).decide("CONSULT", GameState(produce=s.produce, page_fields=pf))


def test_customized_card_from_deck_review_is_not_deleted(monkeypatch):
    """一览页读到的定制经 DECK_REVIEW 记进账后，相談不再选这张删（同删卡框的判断）。不依赖主数据库。"""
    from hiro.brain.deciders import action_key

    d = _consult_after_deck_review(monkeypatch, True)
    assert not action_key(d.action).startswith("buy:delete"), d.reason


@pytest.mark.master
def test_plain_card_from_deck_review_is_still_deleted(monkeypatch):
    """对照：没定制的同一张卡照常选删（要查主数据库里的卡信息，没有主数据库的 CI 跳过）。"""
    from hiro.brain.deciders import action_key

    d = _consult_after_deck_review(monkeypatch, False)
    assert action_key(d.action).startswith("buy:delete"), d.reason


def test_finals_consult_keeps_deleting_after_success(monkeypatch):
    """删成功（P 减少、价格上涨）后，同一次相談还能接着删下一张：只有没做成才不再开删卡框。"""
    from hiro.brain.deciders import SLEEP_ID, action_key

    pd = _pd(monkeypatch)
    deck = [{"card_id": SLEEP_ID, "upgrade": 0}, {"card_id": SLEEP_ID, "upgrade": 0}]
    d1 = pd.decide(
        "CONSULT",
        GameState(
            produce=_finals(deck, p=300),
            page_fields={"shelf": [], "services": {"delete": {"price": 125, "available": True}}},
        ),
    )
    assert action_key(d1.action).startswith("buy:delete")
    d2 = pd.decide(
        "CONSULT",
        GameState(
            produce=_finals(deck[1:], p=175),
            page_fields={"shelf": [], "services": {"delete": {"price": 150, "available": True}}},
        ),
    )
    assert action_key(d2.action).startswith("buy:delete"), d2.reason


def _frame(deck, p, price, seq, p_seq):
    """p_seq < seq：本帧没读到 P，reduce 沿用旧值（produce 里还是旧 P，来源帧号停在 p_seq）。"""
    from hiro.contracts.game_state import Source

    return GameState(
        produce=_finals(deck, p=p),
        page_fields={"shelf": [], "services": {"delete": {"price": price, "available": True}}},
        seq=seq,
        sources={"produce.produce_point": Source("screen", p_seq)},
    )


def test_finals_consult_keeps_deleting_when_p_not_read_after_success(monkeypatch):
    """300P、两张眠気、删除价 125P：删掉一张后实际 175P、下次价 150P；下一帧漏读 P（沿用旧 300P、来源帧号没变）
    也不能把删成功判成失败而禁用删卡（CodeRabbit #394：P 没更新不是「没删成」的证据，牌组少了一张 / 价格涨了才是）。"""
    from hiro.brain.deciders import SLEEP_ID, action_key

    pd = _pd(monkeypatch)
    deck = [{"card_id": SLEEP_ID, "upgrade": 0}, {"card_id": SLEEP_ID, "upgrade": 0}]
    d1 = pd.decide("CONSULT", _frame(deck, 300, 125, seq=1, p_seq=1))
    assert action_key(d1.action).startswith("buy:delete")
    d2 = pd.decide("CONSULT", _frame(deck[1:], 300, 150, seq=2, p_seq=1))
    assert action_key(d2.action).startswith("buy:delete"), d2.reason
    assert "delete" not in pd._consult_state["no_target"]


def test_finals_consult_p_not_read_without_evidence_is_not_a_failure_yet(monkeypatch):
    """P 没更新、牌组和价格也没变（没有成交证据）：先不判失败；等下一帧读到新 P 再判。P 真的没少（取消了）就不再开删卡框。"""
    from hiro.brain.deciders import SLEEP_ID, action_key

    pd = _pd(monkeypatch)
    deck = [{"card_id": SLEEP_ID, "upgrade": 0}, {"card_id": SLEEP_ID, "upgrade": 0}]
    assert action_key(pd.decide("CONSULT", _frame(deck, 300, 125, seq=1, p_seq=1)).action).startswith("buy:delete")
    pd.decide("CONSULT", _frame(deck, 300, 125, seq=2, p_seq=1))  # P 没读到、没证据：不记 no_target
    assert "delete" not in pd._consult_state["no_target"]
    d3 = pd.decide("CONSULT", _frame(deck, 300, 125, seq=3, p_seq=3))  # 读到了：P 没少，确认没删成
    assert not action_key(d3.action).startswith("buy:delete"), d3.reason


def test_finals_consult_single_card_failure_keeps_delete_service(monkeypatch):
    """选了某张却做不成（hif 记进 op_failed 并标 card_failed）：只记那一张，删卡服务保留，下一张接着删。"""
    from hiro.brain.deciders import SLEEP_ID, action_key

    pd = _pd(monkeypatch)
    deck = [{"card_id": SLEEP_ID, "upgrade": 0}, {"card_id": SLEEP_ID, "upgrade": 0}]
    assert action_key(pd.decide("CONSULT", _frame(deck, 300, 125, seq=1, p_seq=1)).action).startswith("buy:delete")
    pd._consult_state["last"]["card_failed"] = True
    d2 = pd.decide("CONSULT", _frame(deck, 300, 125, seq=2, p_seq=2))
    assert "delete" not in pd._consult_state["no_target"]
    assert action_key(d2.action).startswith("buy:delete"), d2.reason


def test_finals_consult_cancelled_second_delete_not_judged_by_stale_p_seen(monkeypatch):
    """300P、3 张眠気：第一次删后 P 漏读（价 125→150，按价格判成交、已记账 125P）；第二次删被取消，下一帧读到 P=175、牌组和价格不变。
    判成交的基准要是已记账后的 P（175），不是漏读期间没更新的 300：否则 175 < 300 把取消的删卡当成交，又多开一次框，日志还记成 125P / 275P。"""
    from hiro.brain.deciders import SLEEP_ID, action_key

    pd = _pd(monkeypatch)
    deck = [{"card_id": SLEEP_ID, "upgrade": 0} for _ in range(3)]
    assert action_key(pd.decide("CONSULT", _frame(deck, 300, 125, seq=1, p_seq=1)).action).startswith("buy:delete")
    d2 = pd.decide("CONSULT", _frame(deck[1:], 300, 150, seq=2, p_seq=1))  # P 漏读，价格涨了 = 第一次删成了
    assert action_key(d2.action).startswith("buy:delete"), d2.reason
    d3 = pd.decide("CONSULT", _frame(deck[1:], 175, 150, seq=3, p_seq=3))  # 第二次被取消：P 没再少
    assert not action_key(d3.action).startswith("buy:delete"), d3.reason
    assert "delete" in pd._consult_state["no_target"]
    assert len(pd._consult_state["log"]) == 1, pd._consult_state["log"]
    assert "125P" in pd._consult_state["log"][0]


def test_finals_consult_exec_failed_is_confirmed_failure_without_evidence(monkeypatch):
    """P 漏读、没成交证据，但 hif 已确认这一步没执行成（取消选卡页 / 打不开 / 已用过，exec_failed）：直接不再开该服务，
    不走「连续两次判不了」的 unconfirmed（那会再多发一次 buy:delete）。card_failed（只这一张做不成）优先，服务保留。"""
    from hiro.brain.deciders import SLEEP_ID, action_key

    deck = [{"card_id": SLEEP_ID, "upgrade": 0}, {"card_id": SLEEP_ID, "upgrade": 0}]
    pd = _pd(monkeypatch)
    assert action_key(pd.decide("CONSULT", _frame(deck, 300, 125, seq=1, p_seq=1)).action).startswith("buy:delete")
    pd._consult_state["last"]["exec_failed"] = True
    d2 = pd.decide("CONSULT", _frame(deck, 300, 125, seq=2, p_seq=1))  # P 没读到、没证据
    assert not action_key(d2.action).startswith("buy:delete"), d2.reason
    assert "delete" in pd._consult_state["no_target"]

    pd = _pd(monkeypatch)
    assert action_key(pd.decide("CONSULT", _frame(deck, 300, 125, seq=1, p_seq=1)).action).startswith("buy:delete")
    pd._consult_state["last"].update(exec_failed=True, card_failed=True)
    d2 = pd.decide("CONSULT", _frame(deck, 300, 125, seq=2, p_seq=1))
    assert "delete" not in pd._consult_state["no_target"]
    assert action_key(d2.action).startswith("buy:delete"), d2.reason
