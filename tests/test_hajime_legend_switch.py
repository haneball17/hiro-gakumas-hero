"""初的剧本页有普通「初」和「初 LEGEND」两种，左下「初 ⇄」切换（11-22 DMM：上次停在 LEGEND，找不到「レギュラー」40 秒超时）。"""

from types import SimpleNamespace as NS

from hiro.loop.errors import ResumeBlocked
from hiro.runtime import hajime
from hiro.runtime import nia_sample as ns

import pytest
from test_opening import _texts, frame, rig  # 同目录（pytest 把测试目录放进 sys.path）


def _t(text, y):
    return NS(text=text, rect=NS(center=NS(y=y)))


REGULAR = [_t("初", 200), _t("レギュラー", 876), _t("プロ", 876), _t("マスター", 876)]
LEGEND = [_t("初", 200), _t("レジェンド", 876)]


def test_wants_regular_but_page_is_legend():
    words = ns.DIFFICULTY_WORDS["pro"]
    assert ns._other_hajime_page(LEGEND, words)
    assert not ns._other_hajime_page(REGULAR, words)


def test_wants_legend_but_page_is_regular():
    assert ns._other_hajime_page(REGULAR, ("レジェンド",))
    assert not ns._other_hajime_page(LEGEND, ("レジェンド",))


def test_not_hajime_page():
    """N.I.A 的剧本页（没有「初」）不切。"""
    assert not ns._other_hajime_page([_t("レジェンド", 876)], ns.DIFFICULTY_WORDS["pro"])


def test_real_ocr_misread_legend():
    """实机 OCR：「レジェンド」读成「レジエンド」，下面还有一行「LEGEND」。"""
    legend = [_t("定期公演『初」", 631), _t("レジエンド", 880), _t("LEGEND", 909)]
    assert ns._other_hajime_page(legend, ("レギュラー", "REGULAR"))
    assert not ns._other_hajime_page(legend, ("レジェンド", "LEGEND"))


# ---------------------------------------------------------------- choose_difficulty 端到端（假设备，11-28 适配初 LEGEND）
LEGEND_WORDS = hajime.DIFFICULTY_WORDS["legend"]
STEP1 = {"Produce.TextStepIndicator1": (93, 49)}


def _regular_page(*, regular="レギュラー"):
    return frame(
        {}, _texts(("定期公演『初」", 360, 631), (regular, 228, 881), ("プロ", 494, 881), ("マスター", 600, 881))
    )


def _legend_page():
    return frame({}, _texts(("定期公演『初」", 360, 631), ("レジエンド", 360, 880), ("LEGEND", 360, 909)))


def test_legend_mode_table():
    assert hajime.MODES["legend"] == "produce-006"
    assert "LEGEND" in LEGEND_WORDS and "レジエンド" in LEGEND_WORDS  # 实机 OCR 读法


def test_choose_legend_on_legend_page_taps_button(monkeypatch):
    rt, _ = rig(monkeypatch, [_legend_page()], on_tap=lambda taps: [frame(STEP1)])
    ns.choose_difficulty(rt, "legend", words=LEGEND_WORDS)
    assert rt.raw_device.taps == [(360, 880)]


def test_choose_legend_on_regular_page_switches_then_taps(monkeypatch):
    """画面是普通初：先点左下「初 ⇄」，切到 LEGEND 页再点「レジェンド」。"""

    def on_tap(taps):
        return [_legend_page()] if taps[-1] == ns.HAJIME_SWITCH else [frame(STEP1)]

    rt, _ = rig(monkeypatch, [_regular_page()], on_tap=on_tap)
    ns.choose_difficulty(rt, "legend", words=LEGEND_WORDS)
    assert rt.raw_device.taps == [ns.HAJIME_SWITCH, (360, 880)]


def test_choose_legend_switches_even_if_regular_misread(monkeypatch):
    """普通初页 OCR 把「レギュラー」读成「レギユラー」：其他几个难度照样认得出，照切。"""

    def on_tap(taps):
        return [_legend_page()] if taps[-1] == ns.HAJIME_SWITCH else [frame(STEP1)]

    rt, _ = rig(monkeypatch, [_regular_page(regular="レギユラー")], on_tap=on_tap)
    ns.choose_difficulty(rt, "legend", words=LEGEND_WORDS)
    assert rt.raw_device.taps == [ns.HAJIME_SWITCH, (360, 880)]


def test_choose_legend_switch_never_lands_stops(monkeypatch):
    """点「初 ⇄」一直没切过去（坐标点偏 / 没解放）：点满 SWITCH_MAX 次停下交人，不再每 3 秒点到超时。"""
    rt, _ = rig(monkeypatch, [_regular_page()])
    with pytest.raises(ResumeBlocked, match="初 ⇄"):
        ns.choose_difficulty(rt, "legend", words=LEGEND_WORDS)
    assert rt.raw_device.taps == [ns.HAJIME_SWITCH] * ns.SWITCH_MAX


def test_choose_regular_on_legend_page_switches_back(monkeypatch):
    """要普通难度、画面停在 LEGEND（#196 的原场景）：切回再点「プロ」。"""

    def on_tap(taps):
        return [_regular_page()] if taps[-1] == ns.HAJIME_SWITCH else [frame(STEP1)]

    rt, _ = rig(monkeypatch, [_legend_page()], on_tap=on_tap)
    ns.choose_difficulty(rt, "pro", words=hajime.DIFFICULTY_WORDS["pro"])
    assert rt.raw_device.taps == [ns.HAJIME_SWITCH, (494, 881)]


def test_event_switch_after_hajime_flip_before_difficulty(monkeypatch):
    """活动模式开关在点「初 ⇄」换到对的那一种初之后、点难度之前切：换页前读到的是上一页的开关。"""
    from hiro.runtime import opening

    order = []

    def on_tap(taps):
        order.append(("tap", taps[-1]))
        return [_legend_page()] if taps[-1] == ns.HAJIME_SWITCH else [frame(STEP1)]

    monkeypatch.setattr(opening, "set_event_mode", lambda rt, want, scenario: order.append(("event", want, scenario)))
    rt, _ = rig(monkeypatch, [_regular_page()], on_tap=on_tap)
    ns.choose_difficulty(rt, "legend", words=LEGEND_WORDS, mode="hajime", event=True, set_event=True)
    assert order == [("tap", ns.HAJIME_SWITCH), ("event", True, "hajime"), ("tap", (360, 880))]


def test_no_event_switch_unless_asked(monkeypatch):
    """没要 set_event（旧调用方）：不碰活动模式开关。"""
    from hiro.runtime import opening

    monkeypatch.setattr(opening, "set_event_mode", lambda *a, **k: pytest.fail("不该切开关"))
    rt, _ = rig(monkeypatch, [_legend_page()], on_tap=lambda taps: [frame(STEP1)])
    ns.choose_difficulty(rt, "legend", words=LEGEND_WORDS)
    assert rt.raw_device.taps == [(360, 880)]


@pytest.mark.parametrize("event_on,mentioned", [(True, True), (False, False)])
def test_timeout_after_event_switch_mentions_event_mode(monkeypatch, event_on, mentioned):
    """切完开关后第二轮找难度按钮超时：活动模式开着时停机原因里写明（活动模式下按钮可能换了位置 / 少了一档）。"""
    from hiro.runtime import opening

    def fake_event(rt, want, scenario):
        blank = frame({})
        rt.screen.shot = lambda: blank  # 切完以后画面上找不到难度按钮
        return event_on

    monkeypatch.setattr(opening, "set_event_mode", fake_event)
    rt, _ = rig(monkeypatch, [_legend_page()])
    with pytest.raises(ResumeBlocked) as e:
        ns.choose_difficulty(rt, "legend", 5.0, words=LEGEND_WORDS, mode="hajime", event=event_on, set_event=True)
    assert ("活动模式开着" in str(e.value)) is mentioned


def test_event_switch_rechecked_before_difficulty_after_takeover(monkeypatch):
    """#652 CodeRabbit：开关核对完、还没点难度时手动接管，玩家改了开关又把剧本页交回来，原来接着直接点难度。
    现在点难度前这一帧读得清开关、又和要的对不上：回去再切一次开关，切好再点；读不清时沿用刚才核对的结果。"""
    from hiro.runtime import opening

    order, reads = (
        [],
        iter([(False, (454, 763))] * 2 + [(True, (454, 763))]),
    )  # 接管回来连着 2 帧读到关着（被改了），再切完是开着
    monkeypatch.setattr(opening, "set_event_mode", lambda rt, want, scenario: order.append(("event", want)) or want)
    monkeypatch.setattr(opening, "read_event_switch", lambda f, scenario="hif": next(reads, (True, (454, 763))))
    rt, _ = rig(monkeypatch, [_legend_page()], on_tap=lambda taps: order.append(("tap", taps[-1])) or [frame(STEP1)])
    ns.choose_difficulty(rt, "legend", words=LEGEND_WORDS, mode="hajime", event=True, set_event=True)
    assert order == [("event", True), ("event", True), ("tap", (360, 880))]


def test_event_switch_keeps_flipping_stops(monkeypatch):
    """切好又被改回来，反复几次：停下说明，不点难度、不开局。"""
    from hiro.runtime import opening

    monkeypatch.setattr(opening, "set_event_mode", lambda rt, want, scenario: want)
    monkeypatch.setattr(opening, "read_event_switch", lambda f, scenario="hif": (False, (454, 763)))
    rt, _ = rig(monkeypatch, [_legend_page()], on_tap=lambda taps: [frame(STEP1)])
    with pytest.raises(ResumeBlocked, match="没开局"):
        ns.choose_difficulty(rt, "legend", words=LEGEND_WORDS, mode="hajime", event=True, set_event=True)
    assert rt.raw_device.taps == []


def test_event_recheck_single_odd_frame_or_after_tap_is_ignored(monkeypatch):
    """复核要连着 2 帧对不上：单独一帧读成关着（过渡帧压暗开关那块）不回去切；点过难度之后不再复核。"""
    from hiro.runtime import opening

    order, reads = [], iter([(False, (454, 763)), (True, (454, 763))])
    monkeypatch.setattr(opening, "set_event_mode", lambda rt, want, scenario: order.append(("event", want)) or want)
    monkeypatch.setattr(opening, "read_event_switch", lambda f, scenario="hif": next(reads, (False, (454, 763))))
    page = _legend_page()
    # 第一次点完还停在剧本页（之后读开关一直是关着）：不复核、不回去切，照常再点一次难度
    rt, _ = rig(monkeypatch, [page], on_tap=lambda taps: order.append(("tap", taps[-1])) or ([page, frame(STEP1)] if len(taps) == 1 else [frame(STEP1)]))  # fmt: skip
    ns.choose_difficulty(rt, "legend", words=LEGEND_WORDS, mode="hajime", event=True, set_event=True)
    assert order == [("event", True), ("tap", (360, 880)), ("tap", (360, 880))]


def test_event_recheck_mismatch_not_counted_across_frames_without_button(monkeypatch):
    """#652 CodeRabbit：「连着 2 帧对不上」要真的连着：中间夹一帧没认出难度按钮（过渡帧），计数清零，不回去再切开关。"""
    from hiro.runtime import opening

    order, reads = [], iter([(False, (454, 763)), (False, (454, 763))])
    monkeypatch.setattr(opening, "set_event_mode", lambda rt, want, scenario: order.append(("event", want)) or want)
    monkeypatch.setattr(opening, "read_event_switch", lambda f, scenario="hif": next(reads, (True, (454, 763))))
    page = _legend_page()
    # 第一帧：认出难度、出去切开关；回来：对不上 → 没按钮的帧 → 又对不上 → 读得对 → 点
    rt, _ = rig(monkeypatch, [page, _legend_page(), frame({}), _legend_page(), _legend_page()],
                on_tap=lambda taps: order.append(("tap", taps[-1])) or [frame(STEP1)])  # fmt: skip
    ns.choose_difficulty(rt, "legend", words=LEGEND_WORDS, mode="hajime", event=True, set_event=True)
    assert order == [("event", True), ("tap", (360, 880))]
