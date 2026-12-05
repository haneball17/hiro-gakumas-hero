"""工作派遣选时长：模板认不出时按字点「12時間」（11-27 DMM 实跑：缺省选中带橙色角框，模板 30 秒没认出，整项失败）。"""

from types import SimpleNamespace as NS

from hiro.daily import assignment
from hiro.runtime.frame import Frame
from hiro.vision.ocr import Box, Text
from hiro.vision.ui_templates import Match

import numpy as np
import pytest


@pytest.fixture(autouse=True)
def fake_clock(monkeypatch):
    """好調确认框的补点按秒等：假时钟每读一次走 1 秒（= 一拍）。"""
    t = {"now": 0.0}

    def now():
        t["now"] += 1.0
        return t["now"]

    monkeypatch.setattr(assignment, "_now", now)


RETAP = int(assignment.RETAP_SECONDS)  # 假时钟下补点前要等的拍数


def _frame(*texts, img=None):
    f = Frame(np.zeros((1280, 720, 3), np.uint8) if img is None else img, 0.0)
    f.__dict__["texts"] = [Text(t, Box(x - 60, y - 20, x + 60, y + 20)) for t, x, y in texts]
    return f


def test_tap_hours_falls_back_to_text(monkeypatch):
    taps = []
    monkeypatch.setattr(assignment.nav, "find", lambda f, name: None)
    f = _frame(("ミニライブ Lv12", 140, 130), ("4時間", 137, 930), ("8時間", 360, 930), ("12時間", 584, 930))
    rt = NS(device=NS(tap=lambda x, y: taps.append((x, y))), drive=lambda step, timeout, what, every=0.5: step(f))
    assignment._tap_hours(rt, 12)
    assert taps == [(584, 930)]


def test_pick_idol_swipes_when_first_screen_has_no_kouchou(monkeypatch):
    """第 1 屏没有好調图标时，等 1 拍重读后必须翻页并在第 2 屏点选好調偶像。"""
    taps, swipes = [], []
    state = {"page": 0, "selected": False}
    kouchou = Match(Box(200, 760, 234, 799), 0.9)

    def frame_fn(rt):
        img = np.zeros((1280, 720, 3), np.uint8)
        if state["selected"]:
            img[180:220, 350:550] = 200  # 名字框内有文字对比度变化
        return Frame(img, 0.0)

    def find_all(f, name):
        assert name == assignment.KOUCHOU
        return [kouchou] if state["page"] == 1 else []

    def swipe(*a, **kw):
        swipes.append((a, kw))
        state["page"] += 1

    def tap(x, y):
        taps.append((x, y))
        state["selected"] = True

    monkeypatch.setattr(assignment.common, "frame", frame_fn)
    monkeypatch.setattr(assignment.common, "find_all", find_all)
    rt = NS(device=NS(swipe=swipe, tap=tap), sleep=lambda s: None)

    assert assignment._pick_idol(rt) is True
    assert swipes == [((432, 896, 144, 896), {"duration": 0.3})]
    assert taps == [tuple(kouchou.rect.center)]


def test_pick_idol_returns_false_after_paging_when_none_found(monkeypatch):
    """所有屏都没有好調图标时，会翻页查找并在达到上限后干净返回 False。"""
    swipes = []
    monkeypatch.setattr(assignment.common, "frame", lambda rt: _frame())
    monkeypatch.setattr(assignment.common, "find_all", lambda f, name: [])
    rt = NS(
        device=NS(swipe=lambda *a, **kw: swipes.append((a, kw)), tap=lambda *a: None),
        sleep=lambda s: None,
    )

    assert assignment._pick_idol(rt) is False
    assert len(swipes) == assignment.ATTEMPTS - 1
    assert all(a == (432, 896, 144, 896) for a, _ in swipes)


def test_pick_idol_stops_early_when_avatar_grid_stops_changing(monkeypatch):
    """真实画面滑到底（头像网格区域不再变化）时提前停止翻页并返回 False。"""
    swipes = []
    img1 = np.zeros((1280, 720, 3), np.uint8)
    img1[700:800, 100:200] = 120
    img2 = np.zeros((1280, 720, 3), np.uint8)
    img2[700:800, 300:400] = 220
    pages = [img1, img2, img2]
    state = {"page": 0}

    def swipe(*a, **kw):
        swipes.append(a)
        state["page"] = min(state["page"] + 1, len(pages) - 1)

    monkeypatch.setattr(assignment.common, "frame", lambda rt: Frame(pages[state["page"]], 0.0))
    monkeypatch.setattr(assignment.common, "find_all", lambda f, name: [])
    rt = NS(device=NS(swipe=swipe, tap=lambda *a: None), sleep=lambda s: None)

    assert assignment._pick_idol(rt) is False
    assert len(swipes) == 2


def test_tap_hours_confirms_kouchou_dialog_with_template_then_picks_hours(monkeypatch):
    """点「選択」后弹出好調提示确认框（模板命中「決定」），点完后继续成功选 12 時間。"""
    taps = []
    confirm_match = Match(Box(460, 1130, 560, 1180), 0.9)
    hours_match = Match(Box(520, 890, 640, 960), 0.9)
    dialog_frame = _frame(
        ("確認", 360, 420),
        ("他に選択可能な好調状態のアイドルがいます。", 360, 600),
        ("このまま次へ進んでよろしいですか?", 360, 660),
        ("キャンセル", 210, 1155),
        ("決定", 510, 1155),
    )
    hours_frame = _frame(("4時間", 137, 930), ("8時間", 360, 930), ("12時間", 584, 930))
    frames = [dialog_frame, *[hours_frame] * (assignment.CLEAR_FRAMES + 1)]  # 框关了要连续几拍读不到问句才点时长

    def find_fn(f, name):
        if f is dialog_frame and name == assignment.CONFIRM:
            return confirm_match
        if f is hours_frame and name == assignment.HOURS[12]:
            return hours_match
        return None

    def drive(step, timeout, what, every=0.5):
        for fr in frames:
            if (res := step(fr)) is not None:
                return res
        raise AssertionError("step did not finish")

    monkeypatch.setattr(assignment.nav, "find", find_fn)
    rt = NS(device=NS(tap=lambda x, y: taps.append((x, y))), drive=drive, sleep=lambda s: None)
    assignment._tap_hours(rt, 12)
    assert taps == [tuple(confirm_match.rect.center), tuple(hours_match.rect.center)]


def test_tap_hours_confirms_kouchou_dialog_with_ocr_fallback_and_ignores_unrelated(monkeypatch):
    """CONFIRM 模板未命中时兜底点 OCR「決定」(y>950)，且绝不误点普通「決定する」或无关框。"""
    taps = []
    monkeypatch.setattr(assignment.nav, "find", lambda f, name: None)

    unrelated = _frame(("お知らせ", 360, 420), ("決定する", 510, 1155), ("決定", 510, 1155))
    kouchou_dialog = _frame(
        ("確認", 360, 420),
        ("他に選択可能な好調状態の", 360, 580),
        ("アイドルがいます。", 360, 630),
        ("決定する", 510, 800),
        ("✓決定", 510, 1155),
    )
    hours_frame = _frame(("12時間", 584, 930))
    frames = [unrelated, kouchou_dialog, *[hours_frame] * (assignment.CLEAR_FRAMES + 1)]

    def drive(step, timeout, what, every=0.5):
        for fr in frames:
            if (res := step(fr)) is not None:
                return res
        raise AssertionError("step did not finish")

    rt = NS(device=NS(tap=lambda x, y: taps.append((x, y))), drive=drive, sleep=lambda s: None)
    assignment._tap_hours(rt, 12)
    assert taps == [(510, 1155), (584, 930)]


def test_tap_hours_never_confirms_kouchou_dialog_when_jewel_present(monkeypatch):
    """安全边界：确认框含「ジュエル」时绝不点「決定」（即使文本同时含好調提示）。"""
    taps = []
    confirm_match = Match(Box(460, 1130, 560, 1180), 0.9)
    monkeypatch.setattr(assignment.nav, "find", lambda f, name: confirm_match if name == assignment.CONFIRM else None)

    jewel_dialog = _frame(
        ("確認", 360, 420),
        ("他に選択可能な好調状態のアイドルがいます。", 360, 580),
        ("ジュエルを50個消費しますか？", 360, 640),
        ("キャンセル", 210, 1155),
        ("決定", 510, 1155),
    )
    rt = NS(device=NS(tap=lambda x, y: taps.append((x, y))), sleep=lambda s: None)

    assert assignment._maybe_confirm_kouchou_dialog(rt, jewel_dialog) is False
    assert taps == []


def test_kouchou_dialog_needs_its_own_question_not_a_loose_phrase(monkeypatch):
    """只有「好調状態のアイドル」这几个字（别的画面 / 卡面文字）不算这个确认框：不点「決定」。"""
    taps = []
    confirm_match = Match(Box(460, 1130, 560, 1180), 0.9)
    monkeypatch.setattr(assignment.nav, "find", lambda f, name: confirm_match if name == assignment.CONFIRM else None)
    f = _frame(("好調状態のアイドルを派遣すると報酬アップ", 360, 600), ("決定", 510, 1155))
    rt = NS(device=NS(tap=lambda x, y: taps.append((x, y))), sleep=lambda s: None)
    assert assignment._maybe_confirm_kouchou_dialog(rt, f) is False
    assert taps == []


def test_kouchou_dialog_ignores_button_above_the_question(monkeypatch):
    """模板认到的「決定」在问句上方（不是这个框自己的按钮）：不点。"""
    taps = []
    above = Match(Box(460, 380, 560, 430), 0.9)
    monkeypatch.setattr(assignment.nav, "find", lambda f, name: above if name == assignment.CONFIRM else None)
    f = _frame(("他に選択可能な好調状態のアイドルがいます。", 360, 600))
    rt = NS(device=NS(tap=lambda x, y: taps.append((x, y))), sleep=lambda s: None)
    assert assignment._maybe_confirm_kouchou_dialog(rt, f) is False
    assert taps == []


def test_tap_hours_handles_dialog_first_even_with_spaced_ocr_and_hours_visible(monkeypatch):
    """问句被 OCR 拆行还夹空格、框后面的 12 時間 模板也认得到：先点框的「決定」，不点时长。"""
    taps = []
    confirm_match = Match(Box(460, 1130, 560, 1180), 0.9)
    hours_match = Match(Box(520, 890, 640, 960), 0.9)
    dialog = _frame(("他に 選択可能な好調状態の", 360, 580), ("アイドルが います。", 360, 630), ("決定", 510, 1155))
    monkeypatch.setattr(
        assignment.nav,
        "find",
        lambda f, name: {assignment.CONFIRM: confirm_match, assignment.HOURS[12]: hours_match}.get(name),
    )
    rt = NS(device=NS(tap=lambda x, y: taps.append((x, y))), sleep=lambda s: None,
            drive=lambda step, timeout, what, every=0.5: step(dialog))  # fmt: skip
    assignment._tap_hours(rt, 12)
    assert taps == [tuple(confirm_match.rect.center)]


def test_tap_hours_does_not_retap_dialog_while_it_is_closing(monkeypatch):
    """点了「決定」后框还在几拍（关框动画）：不连点；框一直不关才补点一次。"""
    taps = []
    confirm_match = Match(Box(460, 1130, 560, 1180), 0.9)
    hours_match = Match(Box(520, 890, 640, 960), 0.9)
    dialog = _frame(("他に選択可能な好調状態のアイドルがいます。", 360, 600), ("決定", 510, 1155))
    hours_frame = _frame(("12時間", 584, 930))

    def find_fn(f, name):
        if f is not hours_frame and name == assignment.CONFIRM:
            return confirm_match
        if f is hours_frame and name == assignment.HOURS[12]:
            return hours_match
        return None

    def drive(frames):
        def run(step, timeout, what, every=0.5):
            for fr in frames:
                if (res := step(fr)) is not None:
                    return res
            raise AssertionError("step did not finish")

        return run

    monkeypatch.setattr(assignment.nav, "find", find_fn)
    rt = NS(
        device=NS(tap=lambda x, y: taps.append((x, y))),
        drive=drive([dialog] * 3 + [hours_frame] * (assignment.CLEAR_FRAMES + 1)),
        sleep=lambda s: None,
    )
    assignment._tap_hours(rt, 12)
    assert taps == [tuple(confirm_match.rect.center), tuple(hours_match.rect.center)]

    taps.clear()
    monkeypatch.setattr(assignment.common, "frame", lambda rt: dialog)  # 补点前重截的帧：框还在
    stuck = [dialog] * (RETAP + 2) + [hours_frame] * (assignment.CLEAR_FRAMES + 1)
    rt = NS(device=NS(tap=lambda x, y: taps.append((x, y))), drive=drive(stuck), sleep=lambda s: None)
    assignment._tap_hours(rt, 12)
    assert taps == [tuple(confirm_match.rect.center)] * 2 + [tuple(hours_match.rect.center)]


def test_kouchou_message_ignores_matching_text_far_below_the_question(monkeypatch):
    """框后面透出来、在按钮下面的「好調状態…」字不算问句：问句位置不被拉到按钮下面，照样点框的「決定」。"""
    taps = []
    confirm_match = Match(Box(460, 1130, 560, 1180), 0.9)
    monkeypatch.setattr(assignment.nav, "find", lambda f, name: confirm_match if name == assignment.CONFIRM else None)
    f = _frame(
        ("他に選択可能な好調状態のアイドルがいます。", 360, 600),
        ("決定", 510, 1155),
        ("好調状態のアイドルは報酬UP", 360, 1230),
    )
    rt = NS(device=NS(tap=lambda x, y: taps.append((x, y))), sleep=lambda s: None)
    assert assignment._maybe_confirm_kouchou_dialog(rt, f) is True
    assert taps == [tuple(confirm_match.rect.center)]


def test_kouchou_confirm_needs_button_in_button_row(monkeypatch):
    """模板认到的「決定」在按钮行位置、但同行 OCR 没有「決定」也没有「キャンセル」（页面底部的「決定する」之类）：不点；
    同坐标同行有「キャンセル」才是框自己的按钮，点。"""
    taps = []
    row = Match(Box(460, 1130, 560, 1180), 0.9)  # 中心 y 约 1155：在问句下方、按钮行里
    monkeypatch.setattr(assignment.nav, "find", lambda f, name: row if name == assignment.CONFIRM else None)
    rt = NS(device=NS(tap=lambda x, y: taps.append((x, y))), sleep=lambda s: None)
    f = _frame(("他に選択可能な好調状態のアイドルがいます。", 360, 600))
    assert assignment._maybe_confirm_kouchou_dialog(rt, f) is False
    assert taps == []

    f = _frame(("他に選択可能な好調状態のアイドルがいます。", 360, 600), ("キャンセル", 210, 1155))
    assert assignment._maybe_confirm_kouchou_dialog(rt, f) is True
    assert taps == [tuple(row.rect.center)]


def test_tap_hours_one_missed_ocr_frame_does_not_tap_behind_dialog(monkeypatch):
    """框还开着、只有一帧 OCR 没读到问句：不去点框后面的时长按钮。"""
    taps = []
    confirm_match = Match(Box(460, 1130, 560, 1180), 0.9)
    hours_match = Match(Box(520, 890, 640, 960), 0.9)
    dialog = _frame(("他に選択可能な好調状態のアイドルがいます。", 360, 600), ("決定", 510, 1155))
    missed = _frame(("決定", 510, 1155))  # 同一个框，这帧问句没读出来
    monkeypatch.setattr(
        assignment.nav,
        "find",
        lambda f, name: {assignment.CONFIRM: confirm_match, assignment.HOURS[12]: hours_match}.get(name),
    )
    seq = iter([dialog, missed, *[dialog] * (RETAP - 2)])  # 都在补点等待之内

    def drive(step, timeout, what, every=0.5):
        for fr in seq:
            if (res := step(fr)) is not None:
                return res
        return None

    rt = NS(device=NS(tap=lambda x, y: taps.append((x, y))), drive=drive, sleep=lambda s: None)
    assignment._tap_hours(rt, 12)
    assert tuple(hours_match.rect.center) not in taps
    assert taps.count(tuple(confirm_match.rect.center)) == 1  # 漏读一帧不清零等待、不马上补点


def test_finish_handles_kouchou_dialog_instead_of_tapping_confirm_repeatedly(monkeypatch):
    """好調确认框要是在点「決定する」之后才弹：finish 也按框处理（点一次、等几拍），不每拍连点。"""
    taps = []
    confirm_match = Match(Box(460, 1130, 560, 1180), 0.9)
    dialog = _frame(("他に選択可能な好調状態のアイドルがいます。", 360, 600), ("決定", 510, 1155))
    title = object()
    frames = [dialog] * 3

    def find_fn(f, name):
        if f is title and name == assignment.TITLE:
            return Match(Box(0, 0, 10, 10), 0.9)
        if f is title and name == assignment.ICONS["mini"]:
            return Match(Box(100, 100, 120, 120), 0.9)
        if f is dialog and name == assignment.CONFIRM:
            return confirm_match
        return None

    calls = {"n": 0}

    def drive(step, timeout, what, every=0.5):
        calls["n"] += 1
        if calls["n"] == 1:
            return step(title)
        if what.startswith("派出"):
            for fr in frames:
                step(fr)
            return True
        return True

    monkeypatch.setattr(assignment.nav, "find", find_fn)
    monkeypatch.setattr(assignment.nav, "tap_match", lambda rt, m: taps.append(tuple(m.rect.center)))
    monkeypatch.setattr(assignment, "_pick_idol", lambda rt: True)
    monkeypatch.setattr(assignment, "_tap_when", lambda *a, **k: None)
    monkeypatch.setattr(assignment, "_tap_hours", lambda *a, **k: None)
    monkeypatch.setattr(assignment, "at_assignment", lambda f: False)
    rt = NS(device=NS(tap=lambda x, y: taps.append((x, y))), drive=drive, sleep=lambda s: None)
    assert assignment.assign(rt, "mini") is True
    assert taps.count(tuple(confirm_match.rect.center)) == 1


def test_kouchou_template_hit_on_page_button_is_not_the_dialog_button(monkeypatch):
    """CONFIRM 模板也认「決定する」：按钮行里那个是「決定する」（同一行没有「決定」/「キャンセル」）时不点。"""
    taps = []
    m = Match(Box(460, 1130, 560, 1180), 0.9)
    monkeypatch.setattr(assignment.nav, "find", lambda f, name: m if name == assignment.CONFIRM else None)
    f = _frame(("他に選択可能な好調状態のアイドルがいます。", 360, 600), ("決定する", 510, 1155))
    rt = NS(device=NS(tap=lambda x, y: taps.append((x, y))), sleep=lambda s: None)
    assert assignment._maybe_confirm_kouchou_dialog(rt, f) is False
    assert taps == []


def test_finish_never_taps_confirm_when_jewel_on_screen(monkeypatch):
    """红线：派出确认那一步画面上有「ジュエル」时，finish 不点「決定する」/「開始する」。"""
    taps = []
    confirm_match = Match(Box(460, 1130, 560, 1180), 0.9)
    jewel = _frame(
        ("ジュエルを50個消費して時短しますか？", 360, 600), ("キャンセル", 210, 1155), ("決定する", 510, 1155)
    )
    title = object()

    def find_fn(f, name):
        if f is title and name in (assignment.TITLE, assignment.ICONS["mini"]):
            return Match(Box(100, 100, 120, 120), 0.9)
        if f is jewel and name == assignment.CONFIRM:
            return confirm_match
        return None

    calls = {"n": 0}

    def drive(step, timeout, what, every=0.5):
        calls["n"] += 1
        if calls["n"] == 1:
            return step(title)
        if what.startswith("派出"):
            for _ in range(3):
                step(jewel)
        return True

    monkeypatch.setattr(assignment.nav, "find", find_fn)
    monkeypatch.setattr(assignment.nav, "tap_match", lambda rt, m: taps.append(tuple(m.rect.center)))
    for name in ("_pick_idol", "_tap_when", "_tap_hours"):
        monkeypatch.setattr(assignment, name, lambda *a, **k: None)
    monkeypatch.setattr(assignment, "at_assignment", lambda f: False)
    rt = NS(device=NS(tap=lambda x, y: taps.append((x, y))), drive=drive, sleep=lambda s: None)
    assignment.assign(rt, "mini")
    assert tuple(confirm_match.rect.center) not in taps


def test_gate_logs_blocked_reason_once(monkeypatch, caplog):
    """框里有ジュエル、一直挡着：同一句只记一次（30 秒超时前不刷 60 行）。"""
    monkeypatch.setattr(assignment.nav, "find", lambda f, name: None)
    f = _frame(("他に選択可能な好調状態のアイドルがいます。", 360, 600), ("ジュエル", 360, 700), ("決定", 510, 1155))
    gate = assignment._KouchouGate(NS(device=NS(tap=lambda x, y: None), sleep=lambda s: None))
    with caplog.at_level("WARNING"):
        for _ in range(5):
            assert gate.blocking(f) is True
    assert sum("ジュエル" in r.getMessage() for r in caplog.records) == 1


def test_kouchou_dialog_still_recognized_when_ocr_garbles_the_lines(monkeypatch):
    """问句整体认得出、逐行读歪（错字 / 拆成三段）：仍当这个框处理（挡住时长、点按钮行的「決定」），不当没有框。"""
    taps = []
    confirm_match = Match(Box(460, 1130, 560, 1180), 0.9)
    hours_match = Match(Box(520, 890, 640, 960), 0.9)
    monkeypatch.setattr(
        assignment.nav,
        "find",
        lambda f, name: {assignment.CONFIRM: confirm_match, assignment.HOURS[12]: hours_match}.get(name),
    )
    for lines in ([("他に選訳可能な好調状態のアイドルがいまず。", 360, 600)],
                  [("他に選", 300, 580), ("択可能な好調状態の", 420, 580), ("アイドルがいまず", 360, 630)]):  # fmt: skip
        f = _frame(
            ("確認", 90, 520), *lines, ("キャンセル", 210, 1155), ("決定", 510, 1155)
        )  # 真实的框都有标题条「確認」
        assert assignment._is_kouchou_confirm(f.texts)
        taps.clear()
        rt = NS(device=NS(tap=lambda x, y: taps.append((x, y))), sleep=lambda s: None,
                drive=lambda step, timeout, what, every=0.5, f=f: step(f))  # fmt: skip
        assignment._tap_hours(rt, 12)
        assert taps == [tuple(confirm_match.rect.center)]


def test_finish_still_dispatches_when_jewel_is_only_page_text(monkeypatch):
    """派出画面只是有「ジュエル」字样（没有キャンセル，不是确认框）：照常点「決定する」。"""
    taps = []
    confirm_match = Match(Box(460, 1130, 560, 1180), 0.9)
    page = _frame(("時短にはジュエルが必要です", 360, 400), ("決定する", 510, 1155))
    title = object()

    def find_fn(f, name):
        if f is title and name in (assignment.TITLE, assignment.ICONS["mini"]):
            return Match(Box(100, 100, 120, 120), 0.9)
        if f is page and name == assignment.CONFIRM:
            return confirm_match
        return None

    calls = {"n": 0}

    def drive(step, timeout, what, every=0.5):
        calls["n"] += 1
        if calls["n"] == 1:
            return step(title)
        if what.startswith("派出"):
            step(page)
        return True

    monkeypatch.setattr(assignment.nav, "find", find_fn)
    monkeypatch.setattr(assignment.nav, "tap_match", lambda rt, m: taps.append(tuple(m.rect.center)))
    for name in ("_pick_idol", "_tap_when", "_tap_hours"):
        monkeypatch.setattr(assignment, name, lambda *a, **k: None)
    monkeypatch.setattr(assignment, "at_assignment", lambda f: False)
    rt = NS(device=NS(tap=lambda x, y: taps.append((x, y))), drive=drive, sleep=lambda s: None)
    assignment.assign(rt, "mini")
    assert tuple(confirm_match.rect.center) in taps


def test_kouchou_dialog_real_layout(monkeypatch):
    """按真实停机帧（11-30 停机时存的 reports/live/daily/20261130-174711 里 assignment-after 那张）的坐标：框在底部，问句 y≈1017 比 BUTTON_TOP 还低，
    「決定」按钮 y≈1158（模板命中 (522,1160)，OCR 读成「✓決定」）：认出问句在 1017，点一次 (522,1160)。"""
    taps = []
    m = Match(Box(494, 1145, 551, 1175), 0.93)
    monkeypatch.setattr(assignment.nav, "find", lambda f, name: m if name == assignment.CONFIRM else None)
    f = _frame(("確認", 90, 936), ("他に選択可能な好調状態のアイドルがいます。", 298, 1017),
               ("このまま次へ進んでよろしいですか?", 254, 1053), ("キャンセル", 239, 1158), ("✓決定", 522, 1158),
               ("好調：大成功確定", 170, 660))  # fmt: skip
    assert assignment._kouchou_message_y(f.texts) == 1017
    rt = NS(device=NS(tap=lambda x, y: taps.append((x, y))), sleep=lambda s: None)
    monkeypatch.setattr(assignment.nav, "tap_match", lambda rt, mm: taps.append(tuple(mm.rect.center)))
    assert assignment._maybe_confirm_kouchou_dialog(rt, f) is True
    assert taps == [(522, 1160)]


def test_loose_match_without_dialog_anchor_is_not_the_dialog():
    """近似匹配上问句（「…アイドルがいません」）、但没有框自己的标题「確認」/ 第二句：不当这个框（不挡时长、不点）。"""
    f = _frame(("好調状態のアイドルがいません", 360, 700))
    assert assignment._is_kouchou_confirm(f.texts) is False


def test_retap_rechecks_button_on_fresh_frame(monkeypatch):
    """补点前重截一帧核对「決定」还在原处：截图到点下去之间框关了（重截的帧没有按钮）就不补点。"""
    taps = []
    confirm_match = Match(Box(460, 1130, 560, 1180), 0.9)
    dialog = _frame(("他に選択可能な好調状態のアイドルがいます。", 360, 600), ("決定", 510, 1155))
    closed = _frame(("12時間", 584, 930))
    monkeypatch.setattr(
        assignment.nav, "find", lambda f, name: confirm_match if f is dialog and name == assignment.CONFIRM else None
    )
    monkeypatch.setattr(assignment.common, "frame", lambda rt: closed)
    gate = assignment._KouchouGate(NS(device=NS(tap=lambda x, y: taps.append((x, y))), sleep=lambda s: None))
    monkeypatch.setattr(assignment.nav, "tap_match", lambda rt, m: taps.append(tuple(m.rect.center)))
    for _ in range(RETAP + 2):
        gate.blocking(dialog)
    assert taps == [tuple(confirm_match.rect.center)]  # 只有第一次；补点时重截的帧里按钮没了


def test_pass_stops_after_first_empty_screen_once_claimed(monkeypatch):
    """通行证：领到过以后碰到一整屏没有可领的就停，不再拖到底（11-27 用户）。"""
    from hiro.daily import mission_reward as mr

    screens = [[], [1, 1], [], [1], []]  # 第 2 屏能领 2 个，第 3 屏没有：停在这里，第 4 屏那个不该碰（实际不会出现）
    state = {"i": 0, "left": list(screens[0]), "scrolls": 0}

    def claim(rt):
        if state["left"]:
            state["left"].pop()
            return True
        return False

    def scroll(rt, rect, bar, step):
        state["i"] += 1
        state["scrolls"] += 1
        state["left"] = list(screens[state["i"]])

    monkeypatch.setattr(mr, "_enter", lambda *a: None)
    monkeypatch.setattr(mr, "_claim_one_pass", claim)
    monkeypatch.setattr(mr.common, "frame", lambda rt: NS(img=None))
    monkeypatch.setattr(mr.common, "scrollbar", lambda img, rect: NS(position=state["i"] / 10))
    monkeypatch.setattr(mr.common, "scroll_by", scroll)
    rt = NS(sleep=lambda s: None)
    assert mr.claim_pass(rt) == 2 and state["scrolls"] == 2


def _retap_rt(taps):
    return NS(device=NS(tap=lambda x, y: taps.append((x, y))), sleep=lambda s: None)


def test_kouchou_ocr_retap_rechecks_fresh_frame_with_ocr(monkeypatch):
    """模板认不出、靠 OCR 点「決定」的框：补点前新截一帧，用 OCR 核对框还在、按钮在原处才补点（旧实现只认模板，永远补点不上）。"""
    taps = []
    question = ("他に選択可能な好調状態のアイドルがいます。", 360, 600)
    monkeypatch.setattr(assignment.nav, "find", lambda f, name: None)
    f = _frame(question, ("決定", 510, 1155))
    rt = _retap_rt(taps)

    monkeypatch.setattr(assignment.common, "frame", lambda rt: _frame(question, ("決定", 510, 1160)))
    assert assignment._maybe_confirm_kouchou_dialog(rt, f, retap=True) is True
    assert taps == [(510, 1155)]

    # 新截图里框已消失：不点
    taps.clear()
    monkeypatch.setattr(assignment.common, "frame", lambda rt: _frame(("12時間", 584, 930)))
    assert assignment._maybe_confirm_kouchou_dialog(rt, f, retap=True) is False
    # 新截图里问句还在、但原位置没有「決定」：不点
    monkeypatch.setattr(assignment.common, "frame", lambda rt: _frame(question, ("決定", 510, 700)))
    assert assignment._maybe_confirm_kouchou_dialog(rt, f, retap=True) is False
    # 新截图里出现ジュエル：不点
    monkeypatch.setattr(
        assignment.common,
        "frame",
        lambda rt: _frame(question, ("ジュエルを50個消費しますか？", 360, 640), ("決定", 510, 1155)),
    )
    assert assignment._maybe_confirm_kouchou_dialog(rt, f, retap=True) is False
    assert taps == []


def test_kouchou_template_retap_does_not_tap_when_dialog_gone(monkeypatch):
    """模板命中的补点路径：新截图里框已消失（模板认不到）不点；还在原处才点。"""
    taps = []
    row = Match(Box(460, 1130, 560, 1180), 0.9)
    f = _frame(("他に選択可能な好調状態のアイドルがいます。", 360, 600), ("決定", 510, 1155))
    gone, here = _frame(("12時間", 584, 930)), _frame(("決定", 510, 1155))
    monkeypatch.setattr(
        assignment.nav, "find", lambda fr, name: row if fr is not gone and name == assignment.CONFIRM else None
    )
    rt = _retap_rt(taps)
    monkeypatch.setattr(assignment.common, "frame", lambda rt: gone)
    assert assignment._maybe_confirm_kouchou_dialog(rt, f, retap=True) is False
    assert taps == []
    monkeypatch.setattr(assignment.common, "frame", lambda rt: here)
    assert assignment._maybe_confirm_kouchou_dialog(rt, f, retap=True) is True
    assert taps == [tuple(row.rect.center)]
