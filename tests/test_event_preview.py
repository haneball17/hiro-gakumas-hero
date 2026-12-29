"""11-27 实机（刷回忆第一局）：二选一事件只看得到选中那项的效果，另一项没读到 → 规则选不了、没开 LLM 就停。
现在像玩家一样逐个单击选项（只选中不确认），读它上方的说明框；说明框在选中按钮正上方约 100 px（不在授業三选一的 EFFECT_Y）。"""

from types import SimpleNamespace as NS

from hiro.produce import hif
from hiro.vision import event

import pytest


def _box(t, cx, cy, w=200, h=24):
    return (t, 0.9, (cx - w // 2, cy - h // 2, cx + w // 2, cy + h // 2))


OPTS = ["梦想的进展怎么样了?", "有个新的课程建议"]


def test_effect_above_reads_tooltip_not_buttons():
    boxes = [_box("特定のPドリンクを選択して獲得", 440, 701, 420), _box(OPTS[0], 220, 801), _box(OPTS[1], 220, 904)]
    assert event.effect_above(boxes, 801, OPTS) == "特定のPドリンクを選択して獲得"
    # 选第二项：说明框盖在第一项按钮上，露出来的第一项按钮字不算
    boxes = [
        _box("スキルカードを選択して獲得", 440, 801, 420),
        _box("梦想的进展", 120, 801, 100),
        _box(OPTS[1], 220, 904),
    ]
    assert event.effect_above(boxes, 904, OPTS) == "スキルカードを選択して獲得"
    assert event.effect_above([_box(OPTS[0], 220, 801)], 904, OPTS) == ""


class _Screen:
    """假的事件页：单击没选中的项 = 选中它；单击已选中的项 = 确认（页面走了）。截图就是「当前选中项的 y」。"""

    def __init__(self, sel_y, *, ignore_taps=0, slow_leave=False):
        self.sel, self.taps, self.confirmed = sel_y, [], False
        self.ignore, self.slow_leave, self.shots = ignore_taps, slow_leave, 0

    def click(self, x, y):
        self.taps.append(y)
        if self.ignore:
            self.ignore -= 1
        elif y == self.sel:
            self.confirmed = True
        else:
            self.sel = y

    def screenshot(self):
        self.shots += 1
        return "left" if self.confirmed else self.sel


SHOWN = {801: "特定のPドリンクを選択して獲得", 904: "スキルカードを選択して獲得"}


def _fake(monkeypatch, screen, choices, notes=None):
    monkeypatch.setattr(hif, "device", screen)
    monkeypatch.setattr(hif, "sleep", lambda s: None)
    monkeypatch.setattr(
        hif.ops,
        "ocr_boxes",
        lambda img: (
            []
            if img == "left"
            else [_box(SHOWN[img], 440, img - 100, 420), _box(OPTS[0], 220, 801), _box(OPTS[1], 220, 904)]
        ),
    )
    import hiro.vision.classify as classify

    monkeypatch.setattr(classify, "option_regions", lambda img: [] if img == "left" else [1, 2])
    fake = NS(
        s=NS(state=NS(page_fields={"choices": choices}), note=(notes if notes is not None else []).append),
        PREVIEW_WAIT_S=0,
        PREVIEW_RECHECK_S=0,
        SELECTED_DY=hif.HifCore.SELECTED_DY,
        _selected_y=lambda img: None if img in ("left", None) else img,
        _same_event=hif.HifCore._same_event,
    )
    fake._is_selected = lambda img, y: hif.HifCore._is_selected(fake, img, y)
    return fake


def _choices(sel):
    return [
        {"index": 0, "text": OPTS[0], "center": [360, 801], "selected": sel == 0},
        {"index": 1, "text": OPTS[1], "center": [360, 904], "selected": sel == 1},
    ]


def test_preview_taps_each_unselected_option_once_and_reads_effects(monkeypatch):
    screen = _Screen(801)
    choices = _choices(0)
    sel = hif.HifCore._preview_event_effects(_fake(monkeypatch, screen, choices), choices)
    assert screen.taps == [904, 801] and sel == 0 and not screen.confirmed  # 选中项放最后，那时它已不是选中态
    assert choices[0]["effect"] == SHOWN[801] and choices[1]["effect"] == SHOWN[904]
    from hiro.brain import event_choice as ev

    assert all(ok for _, ok in (ev.parse(c) for c in choices))  # 规则能解析：不用 LLM


def test_preview_never_taps_selected_option(monkeypatch):
    """识别层记的选中项和画面不一致（实际选中的是第 2 项）：点之前重新核对，已选中的不点、直接读。"""
    screen = _Screen(904)
    choices = _choices(0)  # 识别层以为是第 1 项
    hif.HifCore._preview_event_effects(_fake(monkeypatch, screen, choices), choices)
    assert not screen.confirmed and screen.taps == [801]
    assert choices[1]["effect"] == SHOWN[904] and choices[0]["effect"] == SHOWN[801]


def test_preview_skipped_when_selected_unknown(monkeypatch):
    screen = _Screen(801)
    choices = _choices(None)
    notes = []
    assert hif.HifCore._preview_event_effects(_fake(monkeypatch, screen, choices, notes), choices) is None
    assert screen.taps == [] and "认不出" in notes[0]
    assert all(c.get("effect_unread") for c in choices if not c.get("effect"))  # 效果未知：标成未读（CodeRabbit #198）


def test_preview_stops_when_tap_did_not_select(monkeypatch):
    screen = _Screen(801, ignore_taps=1)
    choices = _choices(0)
    assert hif.HifCore._preview_event_effects(_fake(monkeypatch, screen, choices), choices) == "abort"
    assert screen.taps == [904] and not screen.confirmed
    # 点过以后对不上：返回 abort，调用方不再走原来的双击提交（CodeRabbit #196 / #198）


def test_preview_skips_dialogue_only():
    choices = [{"index": 0, "text": "a", "center": [1, 1]}, {"index": 1, "text": "b", "center": [1, 2]}]
    fake = NS(s=NS(state=NS(page_fields={"dialogue_only": True}), note=lambda t: None))
    assert hif.HifCore._preview_event_effects(fake, choices) is None


def test_tooltip_row_is_not_an_option():
    """11-27 实机第二次：第 1 项已选中，它的说明框落在第 0 行位置，被读成第 3 个选项；它的文字又把真正的说明当按钮字排除了。"""
    assert event._looks_like_effect("特定のPドリンクを選択して獲得")
    assert event._looks_like_effect("ボーカル+20")
    assert not event._looks_like_effect("梦想的进展怎么样了?")
    assert not event._looks_like_effect("夢の進捗はどう?")
    assert not event._looks_like_effect(None)


def test_unread_effect_is_unknown_not_empty(monkeypatch):
    """说明框没读到：记 None（未知），不记 ""（决策会当成确认没效果、直接选第一项）。"""
    screen = _Screen(801)
    choices = _choices(0)
    fake = _fake(monkeypatch, screen, choices)
    monkeypatch.setattr(
        hif.ops, "ocr_boxes", lambda img: [] if img == "left" else [_box(OPTS[0], 220, 801), _box(OPTS[1], 220, 904)]
    )
    hif.HifCore._preview_event_effects(fake, choices)
    assert choices[0]["effect"] is None and choices[1]["effect"] is None
    from hiro.brain import event_choice as ev

    assert not any(ok for _, ok in (ev.parse(c) for c in choices))  # 效果未知：不完整，不当成没效果去选第一项
    assert ev.parse({"text": "", "effect": ""})[1]  # 确认没有效果（纯台词）照旧算完整


def test_event_abort_strikes_count_per_event():
    """#196 review：「连着两次对不上就停」只算同一个事件；换了事件、页面走了、看成了都重新数。"""
    core = NS()
    strikes = lambda choices, preview: hif.HifCore._event_strikes(core, choices, preview)  # noqa: E731
    a = [{"text": "レッスンする"}, {"text": "休む"}]
    b = [{"text": "話を聞く"}, {"text": "断る"}]
    assert strikes(a, "abort") == 1
    assert strikes(b, "abort") == 1  # 换了事件：不和上一个事件的凑成两次
    assert strikes(b, "abort") == 2  # 同一个事件连着两次：停
    assert strikes(b, "left") == 0
    assert strikes(b, "abort") == 1
    assert strikes(b, 0) == 0  # 看成了
    # 上一拍 abort、这一拍认不出选中项（None）：也算一次，abort / None 交替照样到 2（CodeRabbit #196）
    assert strikes(a, "abort") == 1 and strikes(a, None) == 2
    assert strikes(b, None) == 0  # 没 abort 过的 None：照旧


OTHER = ["話を聞いてみる", "今日はやめておく"]  # 点完进了另一个事件：也有两项、同一行也是选中态


def test_preview_stops_when_tap_lands_in_another_event(monkeypatch):
    """CodeRabbit #198：点了某项后画面进了另一个也有选项、同一行也是选中态的事件：gone() / _is_selected() 拦不住。
    读效果前核对这页的选项字都还在，不在就返回 left，不把新事件的效果写进旧选项、不再按旧坐标点。"""
    screen = _Screen(801)
    choices = _choices(0)
    fake = _fake(monkeypatch, screen, choices)

    def boxes(img):
        if img == "left":
            return []
        if screen.taps:  # 点过一下以后：换成了别的事件（选项字不同），选中态仍在同一行
            return [_box("Vo+30", 440, img - 100, 420), _box(OTHER[0], 220, 801), _box(OTHER[1], 220, 904)]
        return [_box(SHOWN[img], 440, img - 100, 420), _box(OPTS[0], 220, 801), _box(OPTS[1], 220, 904)]

    monkeypatch.setattr(hif.ops, "ocr_boxes", boxes)
    assert hif.HifCore._preview_event_effects(fake, choices) == "left"
    assert screen.taps == [904] and not choices[1].get("effect")  # 只点了一下；新事件的「Vo+30」没写进旧选项


def test_preview_checks_event_before_first_tap(monkeypatch):
    """预览下一项之前也核对：一开始画面就不是这个事件（选项字对不上）：不点，返回 left。"""
    screen = _Screen(801)
    choices = _choices(0)
    fake = _fake(monkeypatch, screen, choices)
    monkeypatch.setattr(hif.ops, "ocr_boxes", lambda img: [_box(OTHER[0], 220, 801), _box(OTHER[1], 220, 904)])
    assert hif.HifCore._preview_event_effects(fake, choices) == "left"
    assert screen.taps == []


def _commit_core(monkeypatch, screen, choices, preview=0):
    from hiro.contracts import Action, Decision

    fake = _fake(monkeypatch, screen, choices)
    core = hif.HifCore.__new__(hif.HifCore)
    core.s = NS(observe=lambda **k: "obs", state=fake.s.state, note=lambda m: None, record=lambda *a, **k: None)
    core._selected_y = fake._selected_y
    core._preview_event_effects = lambda ch: preview
    core._note_fallback = lambda page, d: None
    done = []
    core._act = lambda fn, action, **k: done.append(fn())
    return core, done, lambda i: Decision(Action.event_select(i), "选", "rule", 0.9, decider="event_choice")


def test_commit_after_preview_target_already_selected(monkeypatch):
    """CodeRabbit #198：提交前截图核对是这一页、读当前选中项：要的那项已经是选中态就只点一下确认。"""
    screen = _Screen(904)
    choices = _choices(1)
    core, done, dec = _commit_core(monkeypatch, screen, choices, preview=1)
    core.deciders = NS(decide=lambda page, st, **k: dec(1))
    core._event_page("EVENT_CHOICE", lambda i: None, 2)
    assert done == [True] and screen.taps == [904] and screen.confirmed


def test_commit_after_preview_selects_then_confirms(monkeypatch):
    """要的那项没选中：先点一下选中，核对同一页 + 选中了，再点确认。决策时以为选中的是第 1 项（preview），
    画面上其实第 2 项已经选中（上一下慢半拍生效）：按画面判，不按旧记录直接点（那一下会确认掉第 2 项）。"""
    screen = _Screen(904)
    choices = _choices(1)
    core, done, dec = _commit_core(monkeypatch, screen, choices, preview=0)
    core.deciders = NS(decide=lambda page, st, **k: dec(0))
    core._event_page("EVENT_CHOICE", lambda i: None, 2)
    assert done == [True] and screen.taps == [801, 801] and screen.confirmed and screen.sel == 801


def test_commit_after_preview_refuses_other_event(monkeypatch):
    """提交前画面已经是别的事件（选项字对不上）：一下都不点，返回 False。"""
    screen = _Screen(801)
    choices = _choices(0)
    core, done, dec = _commit_core(monkeypatch, screen, choices, preview=0)
    core.deciders = NS(decide=lambda page, st, **k: dec(1))
    monkeypatch.setattr(hif.ops, "ocr_boxes", lambda img: [_box(OTHER[0], 220, 801), _box(OTHER[1], 220, 904)])
    core._event_page("EVENT_CHOICE", lambda i: None, 2)
    assert done == [False] and screen.taps == []


def test_commit_after_preview_select_did_not_take(monkeypatch):
    """先点一下选中没生效：不点确认，返回 False（交给重试 / 下一拍）。"""
    screen = _Screen(801, ignore_taps=1)
    choices = _choices(0)
    core, done, dec = _commit_core(monkeypatch, screen, choices, preview=0)
    core.deciders = NS(decide=lambda page, st, **k: dec(1))
    core._event_page("EVENT_CHOICE", lambda i: None, 2)
    assert done == [False] and screen.taps == [904] and not screen.confirmed


def test_same_event_tolerates_covered_option_but_not_new_event():
    """说明框盖住了另一个选项的字：还算同一个事件；换成选项字全不一样的事件：不算。"""
    choices = [{"text": "梦想的进展怎么样了?"}, {"text": "有个新的课程建议"}]
    box = lambda t: (t, 0.9, (0, 0, 10, 10))  # noqa: E731
    assert hif.HifCore._same_event([box("梦想的进展怎么样了?"), box("…を選択して獲得")], choices)
    assert not hif.HifCore._same_event([box("休む"), box("レッスンする")], choices)


def test_commit_after_preview_selection_unknown_does_not_tap(monkeypatch):
    """CodeRabbit #198：提交前认不出哪项是选中态（_selected_y 为 None）：一下都不点（点了可能确认掉不知道哪项），返回 False 等重读。"""
    screen = _Screen(801)
    choices = _choices(0)
    core, done, dec = _commit_core(monkeypatch, screen, choices, preview=0)
    core.deciders = NS(decide=lambda page, st, **k: dec(1))
    core._selected_y = lambda img: None
    core._event_page("EVENT_CHOICE", lambda i: None, 2)
    assert done == [False] and screen.taps == [] and not screen.confirmed


def test_preview_when_none_selected_taps_in_order(monkeypatch):
    """N222（12-04 Mac「初」开局二选一，没填 Key）：一项都没选中时原来当成「认不出选中项」不看 → 两项效果未知 → 交 LLM → 没 Key 停。
    识别层确认都没选中（none_selected）时，单击只是选中：按顺序点开看。"""
    screen = _Screen(None)
    shown = dict(SHOWN)
    monkeypatch.setattr(hif, "device", screen)
    monkeypatch.setattr(hif, "sleep", lambda s: None)
    monkeypatch.setattr(hif.ops, "ocr_boxes", lambda img: (
        [] if img == "left" else ([_box(shown[img], 440, img - 100, 420)] if img in shown else [])
        + [_box(OPTS[0], 220, 801), _box(OPTS[1], 220, 904)]))  # fmt: skip
    import hiro.vision.classify as classify

    monkeypatch.setattr(classify, "option_regions", lambda img: [] if img == "left" else [1, 2])
    import hiro.vision.event as event

    monkeypatch.setattr(
        event, "read_event_choice_page", lambda img: {"none_selected": img is None}
    )  # 第一次点之前重核：还是都没选中
    choices = _choices(None)
    fake = NS(s=NS(state=NS(page_fields={"choices": choices, "none_selected": True}), note=[].append),
              PREVIEW_WAIT_S=0, PREVIEW_RECHECK_S=0, SELECTED_DY=hif.HifCore.SELECTED_DY,
              _selected_y=lambda img: None if img in ("left", None) else img, _same_event=hif.HifCore._same_event)  # fmt: skip
    fake._is_selected = lambda img, y: hif.HifCore._is_selected(fake, img, y)
    sel = hif.HifCore._preview_event_effects(fake, choices)
    assert screen.taps == [801, 904] and not screen.confirmed and sel == 1
    assert choices[0]["effect"] == SHOWN[801] and choices[1]["effect"] == SHOWN[904]


def test_preview_none_selected_unconfirmed_still_skips(monkeypatch):
    """识别层没确认「都没选中」（none_selected 不是 True）：照旧不点。"""
    screen = _Screen(801)
    choices = _choices(None)
    notes = []
    assert hif.HifCore._preview_event_effects(_fake(monkeypatch, screen, choices, notes), choices) is None
    assert screen.taps == []


def test_read_event_choice_page_none_selected_real_frame():
    from pathlib import Path

    from hiro.vision.event import read_event_choice_page

    import cv2
    import pytest

    p = Path(__file__).parent / "fixtures" / "events" / "initial-choice-none-selected-20261204.jpg"
    if not p.exists():
        pytest.skip("需要实机截图")
    r = read_event_choice_page(cv2.imread(str(p)))
    assert r["selected"] is None and r["none_selected"] is True and len(r["choices"]) == 2


def test_read_event_choice_page_not_none_selected_when_a_button_is_missing(monkeypatch):
    """选中态的按钮 option_regions 常认不出：少一个按钮时不能当成「都没选中」。"""
    from pathlib import Path

    import hiro.vision.classify as classify
    from hiro.vision.event import read_event_choice_page

    import cv2
    import pytest

    p = Path(__file__).parent / "fixtures" / "events" / "initial-choice-none-selected-20261204.jpg"
    if not p.exists():
        pytest.skip("需要实机截图")
    img = cv2.imread(str(p))
    real = classify.option_regions(img)
    monkeypatch.setattr(classify, "option_regions", lambda im: real[:1])
    assert read_event_choice_page(img)["none_selected"] is False


def test_preview_none_selected_rechecks_before_first_tap(monkeypatch):
    """d23553b #389：第一次点之前用当前帧重核「都没选中」，已经有选中项了就不点。"""
    screen = _Screen(None)
    monkeypatch.setattr(hif, "device", screen)
    monkeypatch.setattr(hif, "sleep", lambda s: None)
    monkeypatch.setattr(hif.ops, "ocr_boxes", lambda img: [_box(OPTS[0], 220, 801), _box(OPTS[1], 220, 904)])
    import hiro.vision.event as event

    monkeypatch.setattr(event, "read_event_choice_page", lambda img: {"none_selected": False})
    choices = _choices(None)
    fake = NS(s=NS(state=NS(page_fields={"choices": choices, "none_selected": True}), note=[].append),
              PREVIEW_WAIT_S=0, PREVIEW_RECHECK_S=0, SELECTED_DY=hif.HifCore.SELECTED_DY,
              _selected_y=lambda img: None, _same_event=hif.HifCore._same_event)  # fmt: skip
    fake._is_selected = lambda img, y: False
    assert hif.HifCore._preview_event_effects(fake, choices) is None and screen.taps == []
    assert all(c.get("effect_unread") for c in choices)


def _n222_frames():
    from pathlib import Path

    import cv2

    d = Path(__file__).parent / "fixtures" / "events"
    names = ("n222-jsna-0-initial.png", "n222-jsna-1-after-tap-opt1.png", "n222-jsna-2-after-tap-opt2.png")
    if not all((d / n).exists() for n in names):
        pytest.skip("需要实机截图 events/n222-jsna-*")
    return [cv2.imread(str(d / n)) for n in names]


def test_preview_n222_real_frames_reads_both_effects(monkeypatch):
    """N222 实机三帧（12-06 Mac 十王星南 Star-mine 初 PRO 开局二选一：都没选中 / 点第 1 项 / 点第 2 项）：按顺序各点一下、
    不确认，两项的说明都读到（第 2 项的说明框盖在第 1 项上方约 201 px；第 1 项按钮字不能被当成说明）。"""
    from hiro.vision.event import read_event_choice_page

    frames = _n222_frames()
    page = read_event_choice_page(frames[0])
    assert page["none_selected"] is True
    ys = [c["center"][1] for c in page["choices"]]
    cur, taps = [0], []

    def click(x, y):
        taps.append(y)
        cur[0] = 1 + min(range(len(ys)), key=lambda k: abs(ys[k] - y))

    monkeypatch.setattr(hif, "device", NS(screenshot=lambda: frames[cur[0]], click=click))
    monkeypatch.setattr(hif, "sleep", lambda s: None)
    choices = [dict(c) for c in page["choices"]]
    fake = NS(s=NS(state=NS(page_fields={**page, "choices": choices}), note=[].append), PREVIEW_WAIT_S=0,
              PREVIEW_RECHECK_S=0, SELECTED_DY=hif.HifCore.SELECTED_DY, _selected_y=hif.HifCore._selected_y,
              _same_event=hif.HifCore._same_event)  # fmt: skip
    fake._is_selected = lambda img, y: hif.HifCore._is_selected(fake, img, y)
    assert hif.HifCore._preview_event_effects(fake, choices) == 1 and len(taps) == 2
    assert "Pドリンク" in (choices[0]["effect"] or "") or "pドリンク" in (choices[0]["effect"] or "")
    assert "スキルカード" in (choices[1]["effect"] or "")


def test_none_selected_false_when_selected_button_is_orange(monkeypatch):
    """CodeRabbit #389：选中态按钮被认成按钮、选中标记又没读到时，按颜色核对，不算「都没选中」。"""
    import hiro.vision.event as event

    frames = _n222_frames()
    real = event.read_event_choices

    def no_marker(img):
        r = real(img)
        return {**r, "choices": [{**c, "selected": False} for c in r["choices"]]}

    monkeypatch.setattr(event, "read_event_choices", no_marker)
    r = event.read_event_choice_page(frames[1])
    assert r["selected"] is None and r["none_selected"] is False


def test_event_choice_adapter_passes_none_selected_through():
    """审查 #389：none_selected 经观测适配器被丢掉，点开看效果的主路径在真实运行里是死代码。EVENT_CHOICE 要把它透传到 fields。"""
    from hiro.vision.observe import observation

    raw = {"choices": [], "selected": None, "effect": None, "complete": True, "none_selected": True}
    obs = observation(1, 0.0, "EVENT_CHOICE", raw)
    assert obs.fields["none_selected"] is True
    assert obs.field_meta["none_selected"].method == "derived"
    assert "none_selected" in __import__("hiro.contracts", fromlist=["FIELD_CATALOG"]).FIELD_CATALOG["EVENT_CHOICE"]


def test_event_choice_real_frame_none_selected_reaches_fields_and_previews(monkeypatch):
    """真实帧 read_event_choice_page → observation：none_selected 到达 fields；决策层看到它就会点开看效果。"""
    from pathlib import Path

    from hiro.vision.event import read_event_choice_page
    from hiro.vision.observe import observation

    import cv2

    p = Path(__file__).parent / "fixtures" / "events" / "initial-choice-none-selected-20261204.jpg"
    if not p.exists():
        pytest.skip("需要实机截图")
    img = cv2.imread(str(p))
    obs = observation(1, 0.0, "EVENT_CHOICE", read_event_choice_page(img))
    assert obs.fields["none_selected"] is True

    # 把观测 fields 当 page_fields 交给 _preview_event_effects：不再因为没有 none_selected 而直接 return None
    taps = []
    monkeypatch.setattr(hif, "device", NS(screenshot=lambda: img, click=lambda x, y: taps.append(y)))
    monkeypatch.setattr(hif, "sleep", lambda s: None)
    choices = [dict(c) for c in obs.fields["choices"]]
    notes = []
    fake = NS(s=NS(state=NS(page_fields=dict(obs.fields)), note=notes.append), PREVIEW_WAIT_S=0, PREVIEW_RECHECK_S=0,
              SELECTED_DY=hif.HifCore.SELECTED_DY, _selected_y=hif.HifCore._selected_y, _same_event=hif.HifCore._same_event)  # fmt: skip
    fake._is_selected = lambda img, y: hif.HifCore._is_selected(fake, img, y)
    hif.HifCore._preview_event_effects(fake, choices)
    assert not any("认不出哪项是选中态" in n for n in notes)
    assert taps  # 走到了逐项点开的分支：真的点了第一项
