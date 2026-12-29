"""开局导航（hiro.runtime.opening / nav）：假设备 + 假帧（每帧标出能看到哪些模板、在哪），不跑真识别。"""

import os
import re
import subprocess
import sys

from hiro.loop.errors import ResumeBlocked
from hiro.runtime import UNKNOWN, Frame, Runtime, nav, opening
from hiro.vision.ocr import Box, Text
from hiro.vision.ui_templates import Match

import numpy as np
import pytest


class FakeDevice:
    name = "fake"

    def __init__(self):
        self.taps = []

    def screenshot(self):
        return np.zeros((1280, 720, 3), np.uint8)

    def tap(self, x, y):
        self.taps.append((x, y))


def frame(seen: dict, texts=()):
    """seen：模板名 → 中心点。"""
    f = Frame(np.zeros((1280, 720, 3), np.uint8), 0.0)
    f.__dict__.update(texts=list(texts), has_dialog=False, dialog=None)
    f.seen = seen
    return f


def rig(monkeypatch, frames, on_tap=None):
    """Runtime：截图依次给 frames（用完重复最后一帧）；on_tap(taps) 返回下一批帧时替换队列（模拟点完换页）。"""
    t = {"now": 0.0}
    rt = Runtime(
        FakeDevice(), lambda img: UNKNOWN, clock=lambda: t["now"], sleep=lambda s: t.__setitem__("now", t["now"] + s)
    )
    queue = list(frames)

    def shot():
        f = queue.pop(0) if len(queue) > 1 else queue[0]
        f.t = t["now"]
        rt.screen.frame = f
        return f

    rt.screen.shot = shot
    raw_tap = rt.raw_device.tap

    def tap(x, y):
        raw_tap(x, y)
        if on_tap is not None and (nxt := on_tap(rt.raw_device.taps)) is not None:
            queue[:] = nxt

    rt.raw_device.tap = tap
    monkeypatch.setattr(nav, "find", lambda f, name, **kw: Match(Box(*(p := f.seen[name]), p[0] + 1, p[1] + 1), 0.9)
                        if name in getattr(f, "seen", {}) else None)  # fmt: skip
    monkeypatch.setattr("hiro.runtime.guard.word_at", lambda f, x, y: None)
    return rt, t


HOME = {"Daily.ButtonHomeCurrent": (359, 1155)}


def test_goto_home_taps_home_buttons_until_home(monkeypatch):
    rt, _ = rig(monkeypatch, [frame({"Common.ButtonIconClose": (650, 100)})], on_tap=lambda taps: [frame(HOME)])
    f = nav.goto_home(rt)
    assert f.seen == HOME and rt.raw_device.taps == [(650, 100)]


def test_goto_home_times_out(monkeypatch):
    rt, _ = rig(monkeypatch, [frame({})])
    with pytest.raises(ResumeBlocked, match="回首页"):
        nav.goto_home(rt, timeout=3)


def test_enter_produce_new_and_resume_guard(monkeypatch):
    ongoing = opening.box("Produce.BoxProduceOngoing").center
    rt, _ = rig(monkeypatch, [frame(HOME)], on_tap=lambda taps: [frame({"Produce.LogoHif": (360, 400)})])
    assert opening.enter_produce(rt, new=True) == "new" and rt.raw_device.taps == [tuple(ongoing)]
    rt, _ = rig(monkeypatch, [frame(HOME)], on_tap=lambda taps: [frame({"Produce.ButtonResume": (500, 1000)})])
    with pytest.raises(ResumeBlocked, match="resume"):
        opening.enter_produce(rt, new=True)
    rt, _ = rig(monkeypatch, [frame(HOME)], on_tap=lambda taps: [frame({"Produce.ButtonResume": (500, 1000)})])
    assert opening.enter_produce(rt, new=False) == "resume"


def test_enter_produce_discard_dialog_only_cancels(monkeypatch):
    dlg = frame(
        {"Produce.BreakProduceDialog.Title": (360, 500)},
        [Text("キャンセル", Box(180, 1150, 260, 1170)), Text("開始する", Box(460, 1150, 560, 1170))],
    )
    rt, _ = rig(monkeypatch, [frame(HOME)], on_tap=lambda taps: [dlg] if len(taps) == 1 else None)
    with pytest.raises(ResumeBlocked, match="破棄"):
        opening.enter_produce(rt, new=True)
    assert rt.raw_device.taps[-1] == (220, 1160)  # 只点了キャンセル


def test_select_hif_goes_back_then_forward(monkeypatch):
    """认出当前剧本按顺序点：N.I.A → H.I.F 只点一次「下一页」。"""
    nxt = tuple(opening.point("Produce.PointNext"))
    pages = [frame({"Produce.LogoNia": (1, 1)}), frame({"Produce.LogoHif": (1, 1)})]
    rt, _ = rig(monkeypatch, [pages[0]], on_tap=lambda taps: [pages[len(taps)]])
    opening.select_hif(rt)
    assert rt.raw_device.taps == [nxt]


def test_select_scenario_waits_for_flip_animation(monkeypatch):
    """N.I.A 采样第一次实机 11-17：翻页动画中认不出 logo 还每拍都点，来回翻、30 秒停在 H.I.F。
    现在点一下后等画面换到别的剧本：动画帧（认不出）不点；H.I.F → N.I.A 只点一次「上一页」。"""
    prev = tuple(opening.point("Produce.PointPrev"))
    anim = frame({})
    rt, _ = rig(monkeypatch, [frame({"Produce.LogoHif": (1, 1)})],
                on_tap=lambda taps: [anim, anim, anim, frame({"Produce.LogoNia": (1, 1)})])  # fmt: skip
    opening.select_scenario(rt, "Produce.LogoNia")
    assert rt.raw_device.taps == [prev]


def test_select_scenario_retaps_when_page_did_not_change(monkeypatch):
    """点了画面一直没换（点击没生效）：FLIP_WAIT_S 后再点一次。"""
    nxt = tuple(opening.point("Produce.PointNext"))
    hajime = frame({"Produce.LogoHajime": (1, 1)})
    rt, _ = rig(
        monkeypatch, [hajime], on_tap=lambda taps: [hajime] if len(taps) == 1 else [frame({"Produce.LogoNia": (1, 1)})]
    )
    opening.select_scenario(rt, "Produce.LogoNia")
    assert rt.raw_device.taps == [nxt, nxt]


@pytest.mark.parametrize(
    ("open_screen", "diagnostic", "progress"),
    [
        (
            lambda rt: opening.select_scenario(rt, "Produce.LogoHajime", timeout=0),
            "翻到 Produce.LogoHajime",
            "翻到初剧本",
        ),
        (lambda rt: opening.choose_mode(rt, "qualify", timeout=0), "进 H.I.F qualify", "进入 H.I.F 选拔"),
        (lambda rt: opening.choose_mode(rt, "main", timeout=0), "进 H.I.F main", "进入 H.I.F 本战"),
    ],
)
def test_opening_progress_keeps_diagnostics_separate(monkeypatch, capsys, open_screen, diagnostic, progress):
    from hiro.progress import parse

    monkeypatch.setenv("HIRO_JOB_ID", "opening-test")
    rt, _ = rig(monkeypatch, [frame({})])
    with pytest.raises(ResumeBlocked) as err:
        open_screen(rt)
    assert str(err.value) == f"{diagnostic}：0s 没完成"
    events = [e for line in capsys.readouterr().out.splitlines() if (e := parse(line))]
    assert [(text, page) for text, page, _ in events] == [(progress, "")]


def test_choose_mode_refills_ap_once(monkeypatch):
    calls = []

    def refill(shoot, click, ocr, **kw):
        calls.append(kw["extra_ap"])
        click(500, 800)  # 真的 refill 会点「回復する」「使用する」…，点完回到选模式页
        return {"ok": True, "drinks": 1, "shortfall": 5, "error": None}

    monkeypatch.setattr("hiro.loop.ap_refill.refill", refill)
    btn = {"Produce.ButtonHifQualify": (360, 900)}
    seq = [
        frame({"Produce.TextAPInsufficient": (360, 600)}),
        frame(btn),
        frame({"Produce.TextStepIndicator1": (100, 100)}),
    ]
    rt, _ = rig(monkeypatch, [frame(btn)], on_tap=lambda taps: [seq[len(taps) - 1]] if len(taps) <= len(seq) else None)
    opening.choose_mode(rt, "qualify")
    assert calls == [20]  # 只打选拔：本战还要 20 AP 一起补
    rt, _ = rig(monkeypatch, [frame({"Produce.TextAPInsufficient": (360, 600)})])
    monkeypatch.setattr("hiro.loop.ap_refill.refill", lambda *a, **k: {"ok": False, "error": "确认框有ジュエル"})
    with pytest.raises(ResumeBlocked, match="ジュエル"):
        opening.choose_mode(rt, "main")
    # 补药返回 ok=True 后仍提示 AP 不足：开局守卫安全停机，不二次喝药
    monkeypatch.setattr(
        "hiro.loop.ap_refill.refill", lambda *a, **k: {"ok": True, "drinks": 1, "shortfall": 5, "error": None}
    )
    rt2, _ = rig(
        monkeypatch,
        [frame({"Produce.TextAPInsufficient": (360, 600)})],
        on_tap=lambda taps: [frame({"Produce.TextAPInsufficient": (360, 600)})],
    )
    with pytest.raises(ResumeBlocked, match="仍然 AP 不足"):
        opening.choose_mode(rt2, "main")


def test_start_presses_start_then_skip_commu(monkeypatch):
    seq = [
        frame({"Produce.RadioTextSkipCommu": (200, 700)}),
        frame({"Common.ButtonConfirmNoIcon": (500, 1100)}),
        frame({}),
    ]
    rt, _ = rig(monkeypatch, [frame({"Produce.Step4.ButtonProduceStart": (500, 1150)})],
                on_tap=lambda taps: [seq[min(len(taps) - 1, 2)]])  # fmt: skip
    opening.start(rt)
    assert rt.raw_device.taps[:3] == [(500, 1150), (200, 700), (500, 1100)]


def test_opening_imports_no_kaa():
    code = (
        "import sys, hiro.runtime.opening; print([m for m in sys.modules if m.split('.')[0] in ('kaa', 'kotonebot')])"
    )
    env = {k: v for k, v in os.environ.items() if k != "HIRO_KAA_GAME_DATA"}
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True, env=env
    ).stdout.strip()
    assert out == "[]"


# ---------------------------------------------------------------- 第 1 步选偶像
def _step1(monkeypatch, selected_frames):
    """idol_selected 按帧上的 selected 标记；idol_select.locate 直接给卡位。"""
    monkeypatch.setattr(opening, "idol_selected", lambda f, skin: getattr(f, "selected", False))
    monkeypatch.setattr("hiro.produce.idol_select.locate", lambda skin, **kw: Box(200, 600, 349, 797))


def test_step1_already_selected_just_next(monkeypatch):
    _step1(monkeypatch, None)
    s1 = frame({"Produce.TextStepIndicator1": (1, 1), "Produce.Step1.ButtonNext": (500, 1160)})
    s1.selected = True
    rt, _ = rig(monkeypatch, [s1], on_tap=lambda taps: [frame({"Produce.TextStepIndicator2": (1, 1)})])
    opening.step1(rt, "i_card-skin-hski-3-007")
    assert rt.raw_device.taps == [(500, 1160)]


def test_step1_selects_from_overview_then_next(monkeypatch):
    _step1(monkeypatch, None)
    s1 = frame({"Produce.TextStepIndicator1": (1, 1), "Produce.ButtonPIdolOverview": (600, 400)})
    another = frame(
        {
            "Common.ButtonConfirmNoIcon": (500, 1160),
            "Produce.TextAnotherIdolAvailableDialog": (360, 500),
            "Common.ButtonIconClose": (650, 300),
        }
    )
    overview = frame({"Produce.IdolOverview.ButtonConfirm": (500, 1160), "Common.ButtonConfirmNoIcon": (500, 1160)})
    back = frame({"Produce.TextStepIndicator1": (1, 1), "Produce.Step1.ButtonNext": (500, 1160)})
    back.selected = True
    s2 = frame({"Produce.TextStepIndicator2": (1, 1)})
    script = {1: [another], 2: [overview], 3: [overview], 4: [back], 5: [s2]}  # 第几次点击之后的画面
    rt, _ = rig(monkeypatch, [s1], on_tap=lambda taps: script.get(len(taps)))
    opening.step1(rt, "i_card-skin-hski-3-007")
    assert rt.raw_device.taps == [
        (600, 400),
        (650, 300),
        (274, 698),
        (500, 1160),
        (500, 1160),
    ]  # 一览、关提示、点卡、确认、次へ


def test_step1_idol_missing_stops(monkeypatch):
    monkeypatch.setattr(opening, "idol_selected", lambda f, skin: False)
    monkeypatch.setattr("hiro.produce.idol_select.locate", lambda skin, **kw: None)
    s1 = frame({"Produce.TextStepIndicator1": (1, 1), "Produce.IdolOverview.ButtonConfirm": (500, 1160)})
    rt, _ = rig(monkeypatch, [s1])
    with pytest.raises(ResumeBlocked, match="找不到"):
        opening.step1(rt, "i_card-skin-none")


def test_step1_retries_by_name_after_first_pick(monkeypatch):
    """N141（12-01 Windows）：按图选过一次还不对，第 2 次起点开读名字找（by_name），不再按图重复选错。"""
    monkeypatch.setattr(opening, "idol_selected", lambda f, skin: False)
    calls = []
    monkeypatch.setattr(opening, "select_idol", lambda rt, skin, *, by_name=False: calls.append(by_name))
    s1 = frame({"Produce.TextStepIndicator1": (1, 1)})
    rt, _ = rig(monkeypatch, [s1])
    with pytest.raises(ResumeBlocked, match="仍不是"):
        opening.step1(rt, "i_card-skin-ssmk-3-001")
    assert calls == [False] + [True] * (opening.IDOL_TRIES - 1)


def test_select_idol_forwards_by_name(monkeypatch):
    seen = []
    monkeypatch.setattr("hiro.produce.idol_select.locate", lambda skin, **kw: seen.append(kw.get("by_name")))
    s1 = frame({"Produce.TextStepIndicator1": (1, 1), "Produce.IdolOverview.ButtonConfirm": (500, 1160)})
    rt, _ = rig(monkeypatch, [s1])
    with pytest.raises(ResumeBlocked, match="找不到"):
        opening.select_idol(rt, "i_card-skin-ssmk-3-001", by_name=True)
    assert seen == [True]


# ---------------------------------------------------------------- 第 2 步支援卡 + 租借
def _step2(monkeypatch, *, enabled_after_pick=True, picked=True, mismatch=False):
    calls = {"set": [], "pick": []}
    from hiro.produce import formation_steps, prep_steps

    monkeypatch.setattr(prep_steps, "select_set", lambda n, **kw: calls["set"].append(n) or True)
    monkeypatch.setattr(formation_steps, "autofix_support", lambda dev, plan: None)

    def check(img, plan, set_no, **kw):  # shoot / sleep：等翻页动画停（11-16）
        if mismatch:
            raise opening.ResumeBlocked("支援卡编成和方案对不上")  # FormationMismatch 也是停机类

    monkeypatch.setattr(formation_steps, "check_support", check)
    state = {"enabled": False}

    def pick(plan, attr, main):
        calls["pick"].append(attr)
        state["enabled"] = enabled_after_pick
        return picked

    monkeypatch.setattr(formation_steps, "rental_pick", pick)
    monkeypatch.setattr(
        opening,
        "_next_enabled",
        lambda f, name: Match(Box(500, 1150, 501, 1151), 0.9) if state["enabled"] or getattr(f, "lit", False) else None,
    )
    return calls, state


def test_step2_full_formation_goes_next(monkeypatch):
    calls, _state = _step2(monkeypatch)
    s2 = frame({"Produce.TextStepIndicator2": (1, 1)})
    s2.lit = True
    rt, _ = rig(monkeypatch, [s2], on_tap=lambda taps: [frame({"Produce.TextStepIndicator3": (1, 1)})])
    opening.step2(rt, set_no=4)
    assert calls["set"] == [4] and calls["pick"] == [] and rt.raw_device.taps == [(500, 1150)]


def test_step2_rents_when_slot_empty(monkeypatch):
    calls, _state = _step2(monkeypatch)
    rt, _ = rig(
        monkeypatch,
        [frame({"Produce.TextStepIndicator2": (1, 1)})],
        on_tap=lambda taps: [frame({"Produce.TextStepIndicator3": (1, 1)})],
    )
    opening.step2(rt, set_no=4, rental_attr="Vi")
    assert calls["pick"] == ["Vi"] and rt.raw_device.taps == [(500, 1150)]


def test_step2_stops_without_rental_or_set_or_on_mismatch(monkeypatch):
    s2 = [frame({"Produce.TextStepIndicator2": (1, 1)})]
    _step2(monkeypatch, picked=False, enabled_after_pick=False)
    rt, _ = rig(monkeypatch, s2)
    with pytest.raises(ResumeBlocked, match="租借"):
        opening.step2(rt, set_no=4)
    rt, _ = rig(monkeypatch, s2)
    with pytest.raises(ResumeBlocked, match="编成号"):
        opening.step2(rt, set_no=None)
    _step2(monkeypatch, mismatch=True)
    rt, _ = rig(monkeypatch, s2)
    with pytest.raises(ResumeBlocked, match="对不上"):
        opening.step2(rt, set_no=4)


def test_step2_rental_failure_goes_home_before_stopping(monkeypatch):
    """N103（G3r3）：租借没租上（还没消耗体力）停下时，原来游戏留在「2.サポート選択」。现在先回首页再停，停下原因照旧是租借那句；
    回首页没成也照样按租借原因停（不拿回首页的原因盖掉）。"""
    _step2(monkeypatch, picked=False, enabled_after_pick=False)
    went = []
    monkeypatch.setattr(nav, "goto_home", lambda rt, *a, **k: went.append("home"))
    rt, _ = rig(monkeypatch, [frame({"Produce.TextStepIndicator2": (1, 1)})])
    with pytest.raises(ResumeBlocked, match="租借") as e:
        opening.step2(rt, set_no=4)
    assert went == ["home"] and "回首页" not in str(e.value)

    def stuck(rt, *a, **k):
        raise ResumeBlocked("回首页没完成")

    monkeypatch.setattr(nav, "goto_home", stuck)
    rt, _ = rig(monkeypatch, [frame({"Produce.TextStepIndicator2": (1, 1)})])
    with pytest.raises(ResumeBlocked, match="租借"):
        opening.step2(rt, set_no=4)


def test_step2_other_stops_stay_in_place(monkeypatch):
    """编成对不上之类的停下照旧留在原地给人核对（只有租借没租上才回首页）。"""
    _step2(monkeypatch, mismatch=True)
    monkeypatch.setattr(nav, "goto_home", lambda rt, *a, **k: pytest.fail("不该回首页"))
    rt, _ = rig(monkeypatch, [frame({"Produce.TextStepIndicator2": (1, 1)})])
    with pytest.raises(ResumeBlocked, match="对不上"):
        opening.step2(rt, set_no=4)


# ---------------------------------------------------------------- 第 3 / 4 步、本战选拔回忆
def test_step3_confirms_rent_tip_then_next(monkeypatch):
    from hiro.produce import formation_steps, prep_steps

    monkeypatch.setattr(prep_steps, "select_set", lambda n, **kw: True)
    checked = []
    monkeypatch.setattr(formation_steps, "check_memory_set", lambda img, plan, n, **kw: checked.append(n))
    s3 = frame({"Produce.TextStepIndicator3": (1, 1), "Produce.Step3.ButtonNext": (500, 1160)})
    tip = frame({"Produce.TextRentAvailable": (360, 600), "Produce.RentAvailableConfirmButton": (360, 900)})
    s4 = frame({"Produce.TextStepIndicator4Or2": (1, 1)})
    rt, _ = rig(monkeypatch, [s3], on_tap=lambda taps: [tip] if len(taps) == 1 else [s4])
    opening.step3(rt, set_no=5)
    assert checked == [5] and rt.raw_device.taps == [(500, 1160), (360, 900)]


BOOST_PANEL = [
    ("衣装", 74, 906),
    ("獲得量上昇", 449, 903),
    ("アイテム", 437, 927),
    ("使う", 137, 800),
    ("使う", 137, 900),
]


def _boost_rig(monkeypatch, states, *, on_tap="flip", late=0, fade=(), seen=None, panel=BOOST_PANEL):
    """第 4 步画面上两个加成勾（右边各一个「使う」，上面是「衣装 / 獲得量上昇アイテム」栏）。点击后：flip = 勾翻过来
    （late = 前几次读数还是原样，晚一步才变），none = 没变（点击丢了），lose_first = 第一下丢了、第二下才翻，
    popup = 离开第 4 步（弹了框）。点完勾的模板一律找不到（12-04 实机：点击波纹把分数拉到 0.6 以下）。
    fade：先给的几帧（N331 实机：第 4 步指示器先出来，下方那栏约 1 秒后才淡入，淡入帧上 OCR 读不到字）。"""
    pending, lost = {}, set()

    def checked(img, m):
        if m.name in pending:
            if pending[m.name] == 0:
                del pending[m.name]
                states[m.name] = not states[m.name]
            else:
                pending[m.name] -= 1
        return states[m.name]

    monkeypatch.setattr("hiro.vision.ui_templates.checkbox_checked", checked)
    s4 = frame(
        seen
        or {
            "Produce.TextStepIndicator4Or2": (1, 1),
            "Produce.Step4.CheckboxNoteBoost": (100, 800),
            "Produce.Step4.CheckboxPtBoost": (100, 900),
        },
        _texts(*panel),
    )
    rt, _ = rig(monkeypatch, [*fade, s4])
    gone = set()
    real_find, real_tap = nav.find, nav.tap_match

    def find(f, name, **kw):
        if name in gone:
            return None
        return (m := real_find(f, name, **kw)) and type("M", (), {"rect": m.rect, "name": name})()

    def tap(rt, m):
        real_tap(rt, m)
        gone.add(m.name)
        if on_tap == "flip" or (on_tap == "lose_first" and m.name in lost):
            pending[m.name] = late
        elif on_tap == "lose_first":
            lost.add(m.name)
        elif on_tap == "popup":
            gone.add("Produce.TextStepIndicator4Or2")

    monkeypatch.setattr(nav, "find", find)
    monkeypatch.setattr(nav, "tap_match", tap)
    return rt


def test_step4_sets_boost_checkboxes(monkeypatch):
    rt = _boost_rig(monkeypatch, {"Produce.Step4.CheckboxNoteBoost": True, "Produce.Step4.CheckboxPtBoost": False})
    opening.step4(rt, note_boost=False, pt_boost=False)
    assert rt.raw_device.taps == [(100, 800)]  # 只把勾着的 NoteBoost 取消，PtBoost 本来就没勾


def test_step4_without_boost_flag_unchecks_both(monkeypatch):
    """12-06 用户：不给 --boost = 缺省不用券（等价 --boost off），把画面上事先勾着的两个「使う」取消。"""
    rt = _boost_rig(monkeypatch, {"Produce.Step4.CheckboxNoteBoost": True, "Produce.Step4.CheckboxPtBoost": True})
    opening.step4(rt, **opening.boost_kw(None))
    assert rt.raw_device.taps == [(100, 800), (100, 900)]


def test_step4_boost_on_checks_both(monkeypatch):
    rt = _boost_rig(monkeypatch, {"Produce.Step4.CheckboxNoteBoost": False, "Produce.Step4.CheckboxPtBoost": False})
    opening.step4(rt, **opening.boost_kw("on"))
    assert rt.raw_device.taps == [(100, 800), (100, 900)]


def test_step4_boost_on_only_taps_unchecked(monkeypatch):
    rt = _boost_rig(monkeypatch, {"Produce.Step4.CheckboxNoteBoost": False, "Produce.Step4.CheckboxPtBoost": True})
    opening.step4(rt, **opening.boost_kw("on"))
    assert rt.raw_device.taps == [(100, 800)]  # 只勾没勾的 NoteBoost


def test_prepare_finals_start_page_sets_boost(monkeypatch):
    """选拔后保留的本战（「H.I.F本戦へ」页）：给了 --boost 就按它勾两个加成，再点「H.I.F本戦へ」。
    12-18 实机两局（7acb / f68f）这页的加成栏和「2.開始確認」同一处 (544,1022) / (632,1022)，模板 0.95（没勾）/ 0.63–0.69（勾着），
    「使う」同一行、勾没勾读得对（原来这页没核对过，只记一行不点，用户得自己勾）。没给 --boost：照旧不动画面上的勾。"""
    called = []
    monkeypatch.setattr(opening, "check_main_memory", lambda rt, expect: called.append("memory"))
    monkeypatch.setattr(opening, "step4", lambda rt, **kw: called.append(("step4", kw)))
    monkeypatch.setattr(opening, "_press_finals_start", lambda rt: called.append("press") or True)
    monkeypatch.setattr(opening, "_finals_start", lambda f: True)
    rt, _ = rig(monkeypatch, [frame({})])
    assert opening.prepare(rt, "main", idol="x", **opening.boost_kw("on")) is True
    assert called == ["memory", ("step4", {"note_boost": True, "pt_boost": True}), "press"]
    called.clear()
    assert opening.prepare(rt, "main", idol="x") is True
    assert called == ["memory", "press"]


def test_step4_waits_for_late_toggle_without_retapping(monkeypatch):
    """12-04 实机帧：点完约 1.2 秒勾还没变、模板也被波纹盖住。等它变过来，不重点（重点会把它点回去），也不当成弹框停机。"""
    states = {"Produce.Step4.CheckboxNoteBoost": False, "Produce.Step4.CheckboxPtBoost": False}
    rt = _boost_rig(monkeypatch, states, late=4)
    opening.step4(rt, **opening.boost_kw("on"))
    assert rt.raw_device.taps == [(100, 800), (100, 900)]
    assert states == {"Produce.Step4.CheckboxNoteBoost": True, "Produce.Step4.CheckboxPtBoost": True}


def test_step4_stops_after_tap_did_not_take_twice(monkeypatch):
    """N331：点了勾等满也没变、还在第 4 步（点击丢了）：原位再点一次；还不变就停机，不点开始（加成道具是消耗品，
    原来带着勾往下开局，实机 12-09 / 12-13 各用掉一张ノート数、12-14 用掉一张支援強化Pt）。"""
    states = {"Produce.Step4.CheckboxNoteBoost": True, "Produce.Step4.CheckboxPtBoost": True}
    rt = _boost_rig(monkeypatch, states, on_tap="none")
    with pytest.raises(ResumeBlocked, match="没点开始"):
        opening.step4(rt, **opening.boost_kw(None))
    assert rt.raw_device.taps == [(100, 800), (100, 800)]


def test_step4_retaps_once_when_first_tap_lost(monkeypatch):
    """N331：第一下丢了、第二下生效：这项设好了，接着设另一项。"""
    states = {"Produce.Step4.CheckboxNoteBoost": True, "Produce.Step4.CheckboxPtBoost": True}
    rt = _boost_rig(monkeypatch, states, on_tap="lose_first")
    opening.step4(rt, **opening.boost_kw(None))
    assert rt.raw_device.taps == [(100, 800), (100, 800), (100, 900), (100, 900)]
    assert states == {"Produce.Step4.CheckboxNoteBoost": False, "Produce.Step4.CheckboxPtBoost": False}


def test_step4_waits_for_boost_panel_before_touching_checkboxes(monkeypatch):
    """N331 实机 12-14 49dc：第 4 步指示器先出来，下方加成栏还在淡入；淡入帧上 PtBoost 模板以 0.66 命中到别处、
    读成「勾着」就点了，点击没生效。等栏画完（OCR 读得到「衣装」「アイテム」）再读勾、再点，淡入帧上不点。"""
    states = {"Produce.Step4.CheckboxNoteBoost": False, "Produce.Step4.CheckboxPtBoost": True}
    fading = frame({"Produce.TextStepIndicator4Or2": (1, 1), "Produce.Step4.CheckboxPtBoost": (639, 993)})
    rt = _boost_rig(monkeypatch, states, fade=[fading, fading, fading])
    opening.step4(rt, **opening.boost_kw(None))
    assert rt.raw_device.taps == [(100, 900)]
    assert states["Produce.Step4.CheckboxPtBoost"] is False


def test_step4_stops_when_boost_panel_never_appears(monkeypatch):
    """加成栏一直没画出来（读不到「衣装」「アイテム」）：不知道勾着没有，停机，不点开始。"""
    states = {"Produce.Step4.CheckboxNoteBoost": False, "Produce.Step4.CheckboxPtBoost": True}
    fading = frame({"Produce.TextStepIndicator4Or2": (1, 1), "Produce.Step4.CheckboxPtBoost": (639, 993)})
    rt, _ = rig(monkeypatch, [fading])
    monkeypatch.setattr("hiro.vision.ui_templates.checkbox_checked", lambda img, m: states[m.name])
    with pytest.raises(ResumeBlocked, match="加成栏"):
        opening.step4(rt, **opening.boost_kw(None))
    assert rt.raw_device.taps == []


def test_step4_boost_panel_ready_without_costume_label(monkeypatch):
    """卡 100 实机 12-15 aaa0（Windows simd OCR）：加成栏早画完了，左下「衣装」半透明标签叠在偶像白裙子上读不出来，
    只读到「獲得量上昇」「アイテム」「使う」。原来要「衣装」「アイテム」都读到才算画完，等满 8 秒停机。
    三个标签读到两个就算画完，照常设勾。"""
    states = {"Produce.Step4.CheckboxNoteBoost": False, "Produce.Step4.CheckboxPtBoost": True}
    no_costume = [t for t in BOOST_PANEL if t[0] != "衣装"]
    rt = _boost_rig(monkeypatch, states, panel=no_costume)
    opening.step4(rt, **opening.boost_kw(None))
    assert rt.raw_device.taps == [(100, 900)]
    assert states["Produce.Step4.CheckboxPtBoost"] is False


def test_boost_panel_ready_needs_two_labels():
    """淡入中只读到一个标签不算画完（N331：淡入帧上勾的模板会命中到别处），读到两个才算。"""
    mk = lambda *ws: frame({}, _texts(*[(w, 400, 900) for w in ws]))  # noqa: E731
    assert not opening._boost_panel_ready(mk())
    assert not opening._boost_panel_ready(mk("アイテム"))
    assert not opening._boost_panel_ready(mk("使う", "アイテム"))
    assert opening._boost_panel_ready(mk("獲得量上昇", "アイテム"))
    assert opening._boost_panel_ready(mk("衣装", "アイテム"))
    assert opening._boost_panel_ready(mk("衣装", "獲得量上昇"))


def test_step4_boost_panel_needs_two_frames_in_a_row(monkeypatch):
    """90c9da8 审 N341：淡入到一半也可能读出两个标签。要连续两帧都读得到才算画完：
    读到一帧、下一帧又读不到（还在淡入）就重新数，在那一帧上不读勾。"""
    ind = {"Produce.TextStepIndicator4Or2": (1, 1)}
    labels = _texts(("獲得量上昇", 449, 903), ("アイテム", 437, 927))
    half, fading, done, done2 = frame(ind, labels), frame(ind), frame(ind, labels), frame(ind, labels)
    # 第一帧给「等第 4 步」；加成栏这段依次看到 half → fading（清零）→ done → done2
    rt, _ = rig(monkeypatch, [frame(ind), half, fading, done, done2])
    at = []
    monkeypatch.setattr(opening, "_set_checkbox", lambda rt, name, want: at.append(rt.screen.frame))
    opening.step4(rt, **opening.boost_kw(None))
    assert at and at[0] is done2  # 单帧判断在 half 上就开始读勾；fading 不清零会在 done 上放行


def test_step4_stops_when_use_label_unreadable(monkeypatch):
    """d23553b 审 #592：加成栏画完了，但整帧一个「使」字都没读到（OCR 漏读）= 判断不了勾在不在那行。
    不能当没库存放过（勾着、要不勾时会带着勾开局用掉道具），重截几帧还读不到就停机，不点开始。"""
    states = {"Produce.Step4.CheckboxNoteBoost": True, "Produce.Step4.CheckboxPtBoost": False}
    no_use = [t for t in BOOST_PANEL if t[0] != "使う"]
    rt = _boost_rig(monkeypatch, states, panel=no_use)
    with pytest.raises(ResumeBlocked, match="使う"):
        opening.step4(rt, **opening.boost_kw(None))
    assert rt.raw_device.taps == []


def test_step4_checkbox_match_off_use_row_is_not_a_checkbox(monkeypatch, caplog):
    """N331 实机 49dc：ノート数没库存，那格没有勾，模板以 0.76 命中到上方别处。勾右边没紧挨着「使う」= 不是勾，不点。"""
    states = {"Produce.Step4.CheckboxNoteBoost": True, "Produce.Step4.CheckboxPtBoost": False}
    seen = {
        "Produce.TextStepIndicator4Or2": (1, 1),
        "Produce.Step4.CheckboxNoteBoost": (104, 769),  # 比「使う」那行高 31 px
        "Produce.Step4.CheckboxPtBoost": (100, 900),
    }
    rt = _boost_rig(monkeypatch, states, seen=seen)
    opening.step4(rt, **opening.boost_kw(None))
    assert rt.raw_device.taps == []
    assert "CheckboxNoteBoost：画面上没找到这个勾" in caplog.text


def test_step4_stops_run_when_tap_opens_dialog(monkeypatch):
    """点了勾以后离开了第 4 步（弹了道具详情 / 道具不够的框）：停机，不往下点开始（框上可能有「確認」）。"""
    states = {"Produce.Step4.CheckboxNoteBoost": False, "Produce.Step4.CheckboxPtBoost": False}
    rt = _boost_rig(monkeypatch, states, on_tap="popup")
    with pytest.raises(ResumeBlocked, match="离开了开始确认页"):
        opening.step4(rt, **opening.boost_kw("on"))
    assert rt.raw_device.taps == [(100, 800)]


def test_step4_dialog_covering_checkbox_is_not_success(monkeypatch):
    """弹的框盖住勾、那块读成「不勾」= 正好是想要的：不能当成功去点第二个勾，要停机。"""
    states = {"Produce.Step4.CheckboxNoteBoost": True, "Produce.Step4.CheckboxPtBoost": True}
    rt = _boost_rig(monkeypatch, states, on_tap="popup")
    monkeypatch.setattr(
        "hiro.vision.ui_templates.checkbox_checked", lambda img, m: False if rt.raw_device.taps else states[m.name]
    )
    with pytest.raises(ResumeBlocked, match="离开了开始确认页"):
        opening.step4(rt, **opening.boost_kw("off"))
    assert rt.raw_device.taps == [(100, 800)]


def test_boost_kw():
    assert opening.boost_kw(None) == {}  # 不给 = 走 step4 / prepare 的缺省（不勾）
    assert opening.boost_kw("on") == {"note_boost": True, "pt_boost": True}
    assert opening.boost_kw("off") == {"note_boost": False, "pt_boost": False}


def test_check_main_memory(monkeypatch):
    from hiro.produce import memory_select

    rt, _ = rig(monkeypatch, [frame({})])
    seq = iter([[], ["2066"], []])
    picked = []
    monkeypatch.setattr(memory_select, "memory_missing_on_page", lambda expect, **kw: next(seq))
    monkeypatch.setattr(memory_select, "select_memory", lambda expect, **kw: picked.append(expect) or True)
    opening.check_main_memory(rt, ("1498", "2066", "944"))  # 页面上已经是这份
    opening.check_main_memory(rt, ("1498", "2066", "944"))  # 缺 2066 → 去列表选 → 再核通过
    assert picked == [("1498", "2066", "944")]
    monkeypatch.setattr(memory_select, "memory_missing_on_page", lambda expect, **kw: ["944"])
    with pytest.raises(memory_select.MemoryMismatch):
        opening.check_main_memory(rt, ("1498", "2066", "944"))
    opening.check_main_memory(rt, ())  # 没指定就不查


def test_prepare_main_skips_formation_steps(monkeypatch):
    called = []
    monkeypatch.setattr(opening, "check_main_memory", lambda rt, expect: called.append(("memory", expect)))
    monkeypatch.setattr(opening, "step4", lambda rt, **kw: called.append(("step4", kw)))
    monkeypatch.setattr(opening, "step1", lambda *a, **k: called.append("step1"))
    _step1(monkeypatch, None)
    s1 = frame({"Produce.TextStepIndicator1": (1, 1), "Produce.Step1.ButtonNext": (500, 1160)})
    s1.selected = True
    rt, _ = rig(monkeypatch, [s1], on_tap=lambda taps: [frame({"Produce.TextStepIndicator4Or2": (1, 1)})])
    opening.prepare(rt, "main", idol="i_card-skin-hski-3-007", expect_memory=("1", "2", "3"))
    assert called == [("memory", ("1", "2", "3")), ("step4", {"note_boost": False, "pt_boost": False})]


def _memory_unset_rig(monkeypatch, chosen):
    from hiro.produce import formation_steps, prep_steps
    from hiro.vision.ocr import Box as OBox
    from hiro.vision.ocr import Text

    monkeypatch.setattr(prep_steps, "select_set", lambda n, **kw: True)
    monkeypatch.setattr(formation_steps, "check_memory_set", lambda img, plan, n, **kw: None)
    s3 = frame({"Produce.TextStepIndicator3": (1, 1), "Produce.Step3.ButtonNext": (500, 1160)})
    dlg = frame({}, [Text("キャンセル", OBox(162, 1144, 311, 1180)), Text("く完了する", OBox(394, 1144, 577, 1176))])
    dlg.__dict__.update(
        has_dialog=True, dialog={"kind": "other", "title": "メモリー編成確認", "danger": False, "y": 937, "body": ""}
    )
    s4 = frame({"Produce.TextStepIndicator4Or2": (1, 1)})
    rt, _ = rig(monkeypatch, [s3], on_tap=lambda taps: [dlg] if len(taps) == 1 else [s4])
    plan = {"memory": {"chosen": [{"card_id": f"c{i}"} for i in range(chosen)]}}
    return rt, plan


def test_step3_memory_unset_confirm_when_plan_has_fewer(monkeypatch):
    """「メモリー編成確認」（有空的回忆格，11-16 原来没处理）：方案本来就不到 4 份 → 点「完了する」进第 4 步。"""
    rt, plan = _memory_unset_rig(monkeypatch, 1)
    opening.step3(rt, set_no=20, plan=plan)
    assert rt.raw_device.taps == [(500, 1160), (485, 1160)]


def test_step3_memory_unset_cancel_and_stop_when_plan_wants_four(monkeypatch):
    rt, plan = _memory_unset_rig(monkeypatch, 4)
    with pytest.raises(ResumeBlocked, match="キャンセル"):
        opening.step3(rt, set_no=20, plan=plan)
    assert rt.raw_device.taps[-1] == (236, 1162)  # 点的是キャンセル，不是完了する


def _texts(*items):
    from hiro.vision.ocr import Box as OBox
    from hiro.vision.ocr import Text

    return [Text(t, OBox(x - 40, y - 15, x + 40, y + 15)) for t, x, y in items]


def test_prepare_main_on_finals_start_checks_memory_then_presses_honsen(monkeypatch):
    """选拔后保留的本战：点「本戦」直接到「開始確認」（没有编成页）。核对选拔回忆 → 点「H.I.F本戦へ」→ 不再点 step4 / プロデュース開始
    （Mac 11-17：原来等「本战第 1 步」20 秒超时；Windows 11-14 同一处）。"""
    called = []
    monkeypatch.setattr(opening, "check_main_memory", lambda rt, expect: called.append(("memory", expect)))
    monkeypatch.setattr(opening, "step4", lambda rt, **kw: called.append("step4"))
    confirm = frame(
        {"Produce.TextStepIndicator4Or2": (65, 49)}, _texts(("開始確認", 120, 40), ("H.I.F本戦へ", 470, 1160))
    )
    after = frame({})
    rt, _ = rig(monkeypatch, [confirm], on_tap=lambda taps: [after])
    assert opening.prepare(rt, "main", idol="i", expect_memory=("1", "2", "3")) is True
    assert called == [("memory", ("1", "2", "3"))] and rt.raw_device.taps == [(470, 1160)]


def test_new_produce_main_already_in_produce_hands_over(monkeypatch):
    """点了「本戦」后画面已经是选行动页（本战已经开始了）：开局到此为止，交主循环，不等第 1 步、不点プロデュース開始。"""
    monkeypatch.setattr(opening, "enter_produce", lambda rt, new: "new")
    monkeypatch.setattr(opening, "select_hif", lambda rt: None)
    called = []
    monkeypatch.setattr(opening, "prepare", lambda *a, **k: called.append("prepare"))
    monkeypatch.setattr(opening, "start", lambda rt: called.append("start"))
    rt, _ = rig(monkeypatch, [frame({})])
    from hiro.vision.classify import PageHit

    rt.classify = lambda img: PageHit("ACTION_SELECT", "pixel")
    opening.new_produce(rt, "main")
    assert called == [] and rt.raw_device.taps == []


def test_prepare_main_does_not_tap_bottom_button_without_step1_indicator(monkeypatch):
    """Windows 9580c0c 11-17：開始確認页没认出，Step1.ButtonNext 模板命中了「H.I.F本戦へ」就点了，选拔回忆核对没跑。
    现在没有第 1 步指示器就不点底部大按钮：认不出的页一直等到超时停机。"""
    monkeypatch.setattr(opening, "check_main_memory", lambda rt, expect: pytest.fail("不该走到核对"))
    rt, _ = rig(monkeypatch, [frame({"Produce.Step1.ButtonNext": (360, 1078)})])
    with pytest.raises(ResumeBlocked, match="本战第 1 步"):
        opening.prepare(rt, "main", idol="i", expect_memory=("1",))
    assert rt.raw_device.taps == []
    _step1(monkeypatch, None)
    s1 = frame({"Produce.TextStepIndicator1": (60, 50), "Produce.Step1.ButtonNext": (360, 1150)})
    s1.selected = True
    rt, _ = rig(monkeypatch, [s1], on_tap=lambda taps: [frame({"Produce.TextStepIndicator4Or2": (65, 49)})])
    monkeypatch.setattr(opening, "check_main_memory", lambda rt, expect: None)
    monkeypatch.setattr(opening, "step4", lambda rt, **kw: None)
    assert opening.prepare(rt, "main", idol="i") is False and rt.raw_device.taps == [(360, 1150)]  # 认出第 1 步才点


def test_prepare_main_checks_idol_on_step1_before_next(monkeypatch):
    """12-08：界面选了広（Campus mode）开本战，游戏第 1 步默认选着上次的千奈，原来本战第 1 步直接点「次へ」，用千奈的选拔回忆开了局。
    本战第 1 步也是「1.アイドル選択」，选中的偶像决定用哪份选拔回忆（右上「選抜試験メモリー」）：选中的是目标才点次へ。"""
    _step1(monkeypatch, None)
    monkeypatch.setattr(opening, "check_main_memory", lambda rt, expect: None)
    monkeypatch.setattr(opening, "step4", lambda rt, **kw: None)
    s1 = frame({"Produce.TextStepIndicator1": (60, 50), "Produce.Step1.ButtonNext": (360, 1150)})
    s1.selected = True
    rt, _ = rig(monkeypatch, [s1], on_tap=lambda taps: [frame({"Produce.TextStepIndicator4Or2": (65, 49)})])
    assert opening.prepare(rt, "main", idol="i_card-shro-3-007") is False
    assert rt.raw_device.taps == [(360, 1150)]


def test_prepare_main_idol_check_waits_for_carousel(monkeypatch):
    """本战读错就停机：轮播入场时右上名字还没换过来（前几帧读成别人），多看一会儿，后面对上就照常点次へ。"""
    monkeypatch.setattr(opening, "check_main_memory", lambda rt, expect: None)
    monkeypatch.setattr(opening, "step4", lambda rt, **kw: None)
    seen = []
    monkeypatch.setattr(opening, "idol_selected", lambda f, skin: seen.append(1) or len(seen) > 6)
    s1 = frame({"Produce.TextStepIndicator1": (60, 50), "Produce.Step1.ButtonNext": (360, 1150)})
    rt, _ = rig(monkeypatch, [s1], on_tap=lambda taps: [frame({"Produce.TextStepIndicator4Or2": (65, 49)})])
    assert opening.prepare(rt, "main", idol="i_card-shro-3-007") is False
    assert rt.raw_device.taps == [(360, 1150)]


class _Carousel:
    """本战第 1 步底部轮播（只显示活动对象偶像）：选中的固定在左数第 2 格，点右边那张 / 左边那张就选中它，轮播跟着挪。"""

    def __init__(self, names, at):
        self.names, self.at = list(names), at

    def frame(self):
        name = self.names[self.at]
        f = frame({"Produce.TextStepIndicator1": (60, 50), "Produce.Step1.ButtonNext": (360, 1150)},
                  _texts(("1.アイドル選択", 90, 50), ("選抜試験メモリー", 560, 232), (f"[{name}]", 560, 140), (name, 600, 175)))  # fmt: skip
        f.who = name
        return f

    def on_tap(self, taps):
        x, y = taps[-1]
        if (x, y) == opening.FINALS_CAROUSEL_NEXT:
            self.at = min(self.at + 1, len(self.names) - 1)
        elif (x, y) == opening.FINALS_CAROUSEL_PREV:
            self.at = max(self.at - 1, 0)
        elif (x, y) == (360, 1150):  # 次へ
            return [frame({"Produce.TextStepIndicator4Or2": (65, 49)})]
        return [self.frame()]


def _carousel_rig(monkeypatch, names, at, target):
    monkeypatch.setattr(opening, "idol_selected", lambda f, skin: getattr(f, "who", None) == target)
    monkeypatch.setattr(opening, "select_idol", lambda *a, **k: pytest.fail("本战不去偶像一览"))
    monkeypatch.setattr(opening, "check_main_memory", lambda rt, expect: None)
    monkeypatch.setattr(opening, "step4", lambda rt, **kw: None)
    c = _Carousel(names, at)
    rt, _ = rig(monkeypatch, [c.frame()], on_tap=c.on_tap)
    return rt, c


def test_prepare_main_switches_idol_in_carousel(monkeypatch):
    """12-16：本战第 1 步默认选着上次的美鈴，原来直接停机请手动选。现在在底部轮播里点到目标（只换偶像，回忆用游戏默认的），再点次へ。"""
    rt, c = _carousel_rig(monkeypatch, ["秦谷美鈴", "葛城リーリヤ", "倉本千奈"], 0, "倉本千奈")
    assert opening.prepare(rt, "main", idol="i_card-kcna-3-019") is False
    nxt = opening.FINALS_CAROUSEL_NEXT
    assert rt.raw_device.taps == [nxt, nxt, (360, 1150)] and c.names[c.at] == "倉本千奈"


def test_prepare_main_carousel_walks_back_left(monkeypatch):
    """目标在选中那张左边：先往右走到头（右上名字不再变），再往左找。"""
    rt, c = _carousel_rig(monkeypatch, ["倉本千奈", "秦谷美鈴", "葛城リーリヤ"], 1, "倉本千奈")
    assert opening.prepare(rt, "main", idol="i_card-kcna-3-019") is False
    assert c.names[c.at] == "倉本千奈" and rt.raw_device.taps[-1] == (360, 1150)
    assert opening.FINALS_CAROUSEL_PREV in rt.raw_device.taps


def test_prepare_main_idol_not_in_carousel_stops_with_clear_reason(monkeypatch):
    """轮播里两头都找过了没有：不点次へ、不开局，停机说明写清选中的是谁、要手动选好哪张卡。"""
    rt, _ = _carousel_rig(monkeypatch, ["秦谷美鈴", "葛城リーリヤ"], 0, "倉本千奈")
    with pytest.raises(ResumeBlocked, match="i_card-kcna-3-019") as e:
        opening.prepare(rt, "main", idol="i_card-kcna-3-019")
    assert "手动选好" in str(e.value) and (360, 1150) not in rt.raw_device.taps
    assert len(rt.raw_device.taps) <= 2 * (opening.FINALS_CAROUSEL_END_SAME + 2)


def test_prepare_main_carousel_unreadable_names_are_not_end(monkeypatch):
    """review #4：右上名字读不出的帧不算「没变」（不提前判到头、换方向）。"""
    rt, c = _carousel_rig(
        monkeypatch, ["秦谷美鈴", "葛城リーリヤ", "花海咲季", "月村手毬", "篠澤広", "倉本千奈"], 0, "倉本千奈"
    )
    orig = c.frame

    def frame_maybe_blind():  # 点过以后右上名字一直读不出（目标那张除外）
        f = orig()
        if f.who != "倉本千奈":
            f.texts = [t for t in f.texts if t.rect.center[1] > 200 or t.rect.center[0] < 300]  # 右上名字读不出
        return f

    c.frame = frame_maybe_blind
    assert opening.prepare(rt, "main", idol="i_card-kcna-3-019") is False
    assert opening.FINALS_CAROUSEL_PREV not in rt.raw_device.taps and c.names[c.at] == "倉本千奈"


def test_prepare_main_carousel_mid_swipe_misread_is_rechecked(monkeypatch):
    """review #6：滑动中途一帧按图认成目标，隔一会儿再核不是：接着找，不点次へ开局。"""
    rt, c = _carousel_rig(monkeypatch, ["秦谷美鈴", "葛城リーリヤ", "倉本千奈"], 0, "倉本千奈")
    orig_tap, state = c.on_tap, {"taps": 0}

    def on_tap(taps):
        nxt = orig_tap(taps)
        state["taps"] += 1
        if state["taps"] == 1:  # 第一下点完：滑动中途一帧，后面几帧都是到位的美鈴旁边那张
            glitch = c.frame()
            glitch.glitch = True
            return [glitch, *nxt]
        return nxt

    c.on_tap = on_tap
    rt, _ = rig(monkeypatch, [c.frame()], on_tap=c.on_tap)
    monkeypatch.setattr(
        opening, "idol_selected", lambda f, skin: getattr(f, "glitch", False) or getattr(f, "who", None) == "倉本千奈"
    )
    assert opening.prepare(rt, "main", idol="i_card-kcna-3-019") is False
    assert c.names[c.at] == "倉本千奈" and rt.raw_device.taps.count(opening.FINALS_CAROUSEL_NEXT) == 2


def test_prepare_main_switched_idol_with_grey_next_stops(monkeypatch):
    """review #7：换到的偶像「次へ」一直灰（本战用不了）：直接说明原因停下，不在次へ上等 20 秒。"""
    rt, _ = _carousel_rig(monkeypatch, ["秦谷美鈴", "倉本千奈"], 0, "倉本千奈")
    monkeypatch.setattr(opening, "step1_next_disabled", lambda img: True)
    with pytest.raises(ResumeBlocked, match="灰"):
        opening.prepare(rt, "main", idol="i_card-kcna-3-019")
    assert (360, 1150) not in rt.raw_device.taps


def test_prepare_main_switched_idol_brief_grey_next_is_fine(monkeypatch):
    """review 2-#1：换卡后「次へ」短暂发灰（面板加载）不算卡锁着，亮了照常点次へ。"""
    rt, c = _carousel_rig(monkeypatch, ["秦谷美鈴", "倉本千奈"], 0, "倉本千奈")
    grey = {"n": 0}
    monkeypatch.setattr(
        opening, "step1_next_disabled", lambda img: (grey.__setitem__("n", grey["n"] + 1) or grey["n"]) <= 3
    )
    assert opening.prepare(rt, "main", idol="i_card-kcna-3-019") is False
    assert rt.raw_device.taps[-1] == (360, 1150) and c.names[c.at] == "倉本千奈"


def test_new_produce_main_on_finals_step1_does_not_go_home(monkeypatch):
    """开局时已经停在本战第 1 步（玩家在游戏里选好了回忆）：不回首页重走，直接在这页找偶像、开始。选拔的第 1 步不算。"""
    monkeypatch.setattr(opening, "enter_produce", lambda rt, new: pytest.fail("不该回首页"))
    called = []
    monkeypatch.setattr(opening, "prepare", lambda rt, mode, **kw: called.append(mode) or True)
    c = _Carousel(["倉本千奈"], 0)
    rt, _ = rig(monkeypatch, [c.frame()])
    assert opening.on_finals_page(c.frame())
    opening.new_produce(rt, "main", idol="i_card-kcna-3-019")
    assert called == ["main"]
    qualify_step1 = frame({"Produce.TextStepIndicator1": (60, 50)}, _texts(("1.アイドル選択", 90, 50)))
    assert not opening.on_finals_page(qualify_step1)


@pytest.mark.synthetic  # 不读 tests/fixtures，由 FINALS_STEP1_FRAME 决定跑不跑
def test_idol_selected_on_real_finals_step1():
    """实机帧（私有，不进仓库）：本战第 1 步，选中【Campus mode!!】篠澤 広（右上選抜試験メモリー）。"""
    from hiro.vision.ocr import screen_texts

    import cv2
    from PIL import Image

    p = os.environ.get("FINALS_STEP1_FRAME")
    if not p:
        pytest.skip("要 FINALS_STEP1_FRAME 指向本战第 1 步截图（选中 篠澤広 Campus mode）")
    img = cv2.resize(cv2.cvtColor(np.array(Image.open(p).convert("RGB")), cv2.COLOR_RGB2BGR), (720, 1280))
    f = Frame(img, 0.0)
    f.__dict__.update(texts=screen_texts(img))
    assert opening.idol_selected(f, "i_card-shro-3-007")
    assert not opening.idol_selected(f, "i_card-kcna-3-019")


def test_prepare_main_finals_start_by_button_template(monkeypatch):
    """OCR 一个字都没读到「本戦」（我们的 OCR 在三张实机帧上都读不出橙底白字）：按钮模板命中就认成開始確認页，核对后点模板中心。"""
    called = []
    monkeypatch.setattr(opening, "check_main_memory", lambda rt, expect: called.append("memory"))
    confirm = frame({"Produce.ButtonHifFinalsStart": (360, 1078), "Produce.Step1.ButtonNext": (360, 1078),
                     "Produce.TextStepIndicator4Or2": (65, 49)})  # fmt: skip
    rt, _ = rig(monkeypatch, [confirm], on_tap=lambda taps: [frame({})])
    assert opening.prepare(rt, "main", idol="i", expect_memory=("1",)) is True
    assert called == ["memory"] and rt.raw_device.taps == [(360, 1078)]


def test_finals_start_ocr_variants():
    """RapidOCR 的读法：「H.I.F本戦ヘ」（片假名ヘ）、空格。要同时有页头「開始確認」。"""
    f = frame({}, _texts(("開始確認", 65, 48), ("H.I.F 本戦ヘ", 360, 1078)))
    assert opening._finals_start(f)
    assert not opening._finals_start(frame({}, _texts(("H.I.F本戦へ", 360, 1078))))  # 只有按钮字不算
    assert not opening._finals_start(frame({}, _texts(("開始確認", 65, 48), ("本戦へ進む", 360, 400))))  # 正文里的不算


@pytest.mark.parametrize(
    "name, want",
    [
        ("dmm/start-confirm-dmm1.png", True),
        ("start-confirm-q16.png", True),
        ("finals/start-confirm-540.png", True),
        ("settings/start-confirm-m23.png", False),
    ],
)
def test_finals_start_on_real_frames(name, want):
    """实机开始确认页：本战（H.I.F本戦へ）认得出；选拔第 2 步的「プロデュース開始」不算。只用模板（不 OCR）。"""
    from hiro.vision.offline import load

    import cv2

    path = os.path.join(os.environ.get("HIRO_FIXTURES", os.path.join(os.path.dirname(__file__), "fixtures")), name)
    if not os.path.exists(path):
        pytest.skip(f"需要实机截图 {name}")
    f = Frame(load(cv2.imread(path)), 0.0)
    f.__dict__["texts"] = []
    assert opening._finals_start(f) is want


def test_new_produce_snaps_a_frame_per_tap(monkeypatch):
    """开局阶段每次点击都存一帧到 trace、记一条备注；开局结束后摘掉钩子。"""
    saved, notes = [], []
    rt, _ = rig(monkeypatch, [frame({})])
    rt.session = type("S", (), {})()
    rt.session.trace = type("T", (), {"next_seq": lambda self: len(saved) + 1,
                                      "save_frame": lambda self, seq, img: saved.append(seq) or f"frames/{seq:05d}.jpg"})()  # fmt: skip
    rt.session.note = notes.append
    monkeypatch.setattr(
        opening, "_new_produce", lambda rt, mode, **kw: (rt.screen.shot(), rt.device.tap(10, 20), rt.device.tap(30, 40))
    )
    opening.new_produce(rt, "main")
    assert saved == [1, 2] and notes == [
        "开局点击 (10, 20)（帧 frames/00001.jpg）",
        "开局点击 (30, 40)（帧 frames/00002.jpg）",
    ]
    rt.device.tap(50, 60)
    assert len(saved) == 2  # 开局之后不再存


def test_step1_next_is_not_tapped_twice_while_page_changes(monkeypatch):
    """Mac p15-main 11-17：第 1 步点了「次へ」，页面切换慢、下一拍还是第 1 步，又点一下，落到「2.開始確認」同一位置的
    「プロデュース開始」，本战直接开始、选拔回忆没核对。点过以后 STEP1_RETAP_S 秒内不再点。"""
    called = []
    monkeypatch.setattr(opening, "check_main_memory", lambda rt, expect: called.append("memory"))
    monkeypatch.setattr(opening, "step4", lambda rt, **kw: called.append("step4"))
    _step1(monkeypatch, None)
    s1 = frame({"Produce.TextStepIndicator1": (93, 49), "Produce.Step1.ButtonNext": (353, 1093)})
    s1.selected = True
    confirm = frame({"Produce.TextStepIndicator4Or2": (123, 49), "Produce.Step4.ButtonProduceStart": (361, 1078)},
                    _texts(("2.開始確認", 111, 49)))  # fmt: skip
    rt, _ = rig(monkeypatch, [s1, s1, s1, s1, confirm])
    assert opening.prepare(rt, "main", idol="i", expect_memory=("1",)) is False
    assert rt.raw_device.taps == [(353, 1093)] and called == ["memory", "step4"]


@pytest.mark.parametrize(
    "name, want",
    [
        ("finals-start-confirm-2-p15main.jpg", True),
        ("finals-step1-p15main.jpg", False),
        ("dmm/start-confirm-dmm1.png", True),
    ],
)
def test_on_start_confirm_real_frames(name, want):
    import cv2

    path = os.path.join(os.environ.get("HIRO_FIXTURES", os.path.join(os.path.dirname(__file__), "fixtures")),
                        name if "/" in name else os.path.join("pages", name))  # fmt: skip
    if not os.path.exists(path):
        pytest.skip(f"需要实机截图 {name}")
    assert opening.on_start_confirm(Frame(cv2.imread(path), 0.0)) is want


def test_on_start_confirm_not_qualify_step4(monkeypatch):
    _rt, _ = rig(monkeypatch, [frame({})])
    q = frame({"Produce.TextStepIndicator4Or2": (123, 49)}, _texts(("4.開始確認", 111, 49)))
    assert opening.on_start_confirm(q) is False


def test_new_produce_main_from_start_confirm_page_skips_entry(monkeypatch):
    """已经停在本战「2.開始確認」：不回首页、不重走剧本选择，直接核对选拔回忆 → 加成 → プロデュース開始。"""
    called = []
    monkeypatch.setattr(opening, "enter_produce", lambda rt, new: pytest.fail("不该回去进培育入口"))
    monkeypatch.setattr(opening, "check_main_memory", lambda rt, expect: called.append("memory"))
    monkeypatch.setattr(opening, "step4", lambda rt, **kw: called.append("step4"))
    monkeypatch.setattr(opening, "start", lambda rt: called.append("start"))
    confirm = frame({"Produce.TextStepIndicator4Or2": (123, 49)}, _texts(("2.開始確認", 111, 49)))
    rt, _ = rig(monkeypatch, [confirm])
    opening.new_produce(rt, "main", idol="i", expect_memory=("1",))
    assert called == ["memory", "step4", "start"] and rt.raw_device.taps == []


def test_step1_confirm_taps_card_only_once_while_list_fades(monkeypatch):
    """z6（11-19 10:37 DMM 3.6.0）：一览里点了 篠澤広、点「決定」，淡出几帧里「決定」还认得出，确认循环又点了一次卡位中心 (104,898)，
    那时已回到第 1 步，正好点在底部轮播的 月村手毬 上，选成了她。卡位只点一次；之后只在一览还在时补点「決定」。"""
    _step1(monkeypatch, None)
    s1 = frame({"Produce.TextStepIndicator1": (1, 1), "Produce.ButtonPIdolOverview": (600, 400)})
    overview = frame({"Produce.IdolOverview.ButtonConfirm": (500, 1160), "Common.ButtonConfirmNoIcon": (500, 1160)})
    fading = frame({"Common.ButtonConfirmNoIcon": (500, 1160)})  # 一览淡出：「決定」还认得出，一览本体已不在
    back = frame({"Produce.TextStepIndicator1": (1, 1), "Produce.Step1.ButtonNext": (500, 1160)})
    back.selected = True
    s2 = frame({"Produce.TextStepIndicator2": (1, 1)})
    script = {1: [overview], 3: [fading, fading, fading, back], 4: [s2]}
    rt, _ = rig(monkeypatch, [s1], on_tap=lambda taps: script.get(len(taps)))
    opening.step1(rt, "i_card-skin-shro-3-007")
    assert rt.raw_device.taps.count((274, 698)) == 1
    assert rt.raw_device.taps == [(600, 400), (274, 698), (500, 1160), (500, 1160)]  # 一览、点卡、确认、次へ


def test_idol_selected_rechecks_frames(monkeypatch):
    """第 1 步刚出现、轮播还在动时读不准（z4 / z5 / z6 都先判成「选中的不是」去开一览）：多看几帧，有一帧对上就算选好了。"""
    seq = iter([False, False, True])
    monkeypatch.setattr(opening, "idol_selected", lambda f, skin: next(seq, True))
    s1 = frame({"Produce.TextStepIndicator1": (1, 1), "Produce.Step1.ButtonNext": (500, 1160)})
    rt, _ = rig(monkeypatch, [s1], on_tap=lambda taps: [frame({"Produce.TextStepIndicator2": (1, 1)})])
    monkeypatch.setattr("hiro.produce.idol_select.locate", lambda skin, **kw: pytest.fail("不该去开偶像一览"))
    opening.step1(rt, "i_card-skin-shro-3-007")
    assert rt.raw_device.taps == [(500, 1160)]


def test_start_retaps_when_still_on_step4(monkeypatch):
    """z6（11-19 10:51 DMM）：第 3 步刚切到第 4 步就点了「プロデュース開始」，被动画吞了；原来点了就当成功，
    交给主循环，PRODUCE_START_CONFIRM 没处理器 180s 停机。点了还在第 4 步就隔一会儿再点，直到离开第 4 步。"""
    step4 = frame({"Produce.Step4.ButtonProduceStart": (500, 1150)})
    seq = {2: [frame({"Produce.RadioTextSkipCommu": (200, 700)})], 3: [frame({})]}  # 第 1 下没反应，第 2 下才弹出
    rt, _ = rig(monkeypatch, [step4], on_tap=lambda taps: seq.get(len(taps)))
    opening.start(rt)
    assert rt.raw_device.taps[:3] == [(500, 1150), (500, 1150), (200, 700)]


def test_start_skip_loop_does_not_tap_confirm_on_step4(monkeypatch):
    """开始按钮还在（第 4 步页）时，跳过交流那段不去点「Common.ButtonConfirmNoIcon」（第 4 步页上会误命中）。"""
    step4 = frame({"Produce.Step4.ButtonProduceStart": (500, 1150), "Common.ButtonConfirmNoIcon": (520, 1150)})
    rt, _ = rig(monkeypatch, [step4])
    with pytest.raises(ResumeBlocked):
        opening.start(rt)
    assert (520, 1150) not in rt.raw_device.taps and rt.raw_device.taps.count((500, 1150)) >= 2


def test_step1_idol_switch_dialog_keeps_chosen_card(monkeypatch):
    """Mac 11-24 18:27（藤田ことね）：第 1 步点了「次へ」，游戏弹「プロデュースアイドル変更：新しく切り替え可能な
    プロデュースアイドルを入手しています。切り替えますか？」，原来没处理，20 秒后停机。开局方案是按选中的这张卡出的，
    点「切り替えない」保留它，再到第 2 步。"""
    from hiro.vision.ocr import Box as OBox

    _step1(monkeypatch, None)
    s1 = frame({"Produce.TextStepIndicator1": (93, 49), "Produce.Step1.ButtonNext": (353, 1093)})
    s1.selected = True
    dlg = frame(
        {}, [Text("×切り替えない", OBox(130, 1140, 330, 1180)), Text("✓切り替える", OBox(400, 1140, 620, 1180))]
    )
    dlg.__dict__.update(
        has_dialog=True,
        dialog={"kind": "other", "title": "プロデュースアイドル変更", "danger": False, "y": 590, "body": ""},
    )
    s2 = frame({"Produce.TextStepIndicator2": (1, 1)})
    rt, _ = rig(monkeypatch, [s1], on_tap=lambda taps: [dlg] if len(taps) == 1 else [s2])
    opening.step1(rt, "i_card-fktn-3-000")
    assert rt.raw_device.taps == [(353, 1093), (230, 1160)]  # 次へ，然后是「切り替えない」，没点「切り替える」


def test_idol_switch_dialog_title_on_real_frame():
    """实机帧（Mac 11-24 18:28）：弹窗标题读得出「プロデュースアイドル変更」，按钮文字读得出「切り替えない」。"""
    from hiro.vision.offline import load

    import cv2

    path = os.path.join(os.environ.get("HIRO_FIXTURES", os.path.join(os.path.dirname(__file__), "fixtures")),
                        "opening/idol-switch-dialog-mac-20261124.jpg")  # fmt: skip
    if not os.path.exists(path):
        pytest.skip("需要实机截图 opening/idol-switch-dialog-mac-20261124.jpg")
    f = Frame(load(cv2.imread(path)), 0.0)
    assert f.has_dialog and opening.IDOL_SWITCH_TITLE in (f.dialog or {}).get("title", "")
    assert opening._idol_switch_keep(f) is not None


def test_step2_next_not_retapped_during_transition(monkeypatch):
    """11-28 DMM：第 2 步点了次へ，下一帧是到第 3 步的过渡（指示器没了、次へ还在），又点一下落在第 3 步的次へ上，
    回忆没编、没租借就弹「レンタル可能」。认出本步指示器才点，点过 STEP1_RETAP_S 秒内不再点。"""
    s2 = frame({"Produce.TextStepIndicator2": (110, 49), "Produce.Step2.ButtonNext": (353, 1093)})
    mid = frame({"Produce.Step2.ButtonNext": (353, 1093)})
    rt, t = rig(monkeypatch, [s2])
    m = nav.find(s2, "Produce.Step2.ButtonNext")
    assert opening._tap_next_once(rt, s2, "Produce.TextStepIndicator2", m, 2)
    assert not opening._tap_next_once(rt, mid, "Produce.TextStepIndicator2", m, 2)  # 过渡帧：不点
    assert not opening._tap_next_once(rt, s2, "Produce.TextStepIndicator2", m, 2)  # 刚点过：不点
    t["now"] += opening.STEP1_RETAP_S
    assert opening._tap_next_once(rt, s2, "Produce.TextStepIndicator2", m, 2)  # 真没换页：隔一会儿再点
    assert rt.raw_device.taps == [(353, 1093), (353, 1093)]


def test_press_finals_start_refills_ap_and_resumes(monkeypatch):
    """「開始確認」页点「H.I.F本戦へ」后弹「AP不足」：先喝 APドリンク 补足，再点一次「H.I.F本戦へ」进入本战。"""
    calls = []

    def refill(shoot, click, ocr, **kw):
        calls.append(kw["extra_ap"])
        click(500, 1150)  # 模拟喝完药点閉じる回到開始確認页
        return {"ok": True, "drinks": 1, "shortfall": 15, "error": None}

    monkeypatch.setattr("hiro.loop.ap_refill.refill", refill)
    start_page = frame({opening.FINALS_START_BUTTON: (360, 1078)})
    ap_dlg = frame({"Produce.TextAPInsufficient": (360, 972)})
    in_main = frame({})
    seq = [ap_dlg, start_page, in_main]
    rt, _ = rig(monkeypatch, [start_page], on_tap=lambda taps: [seq[min(len(taps) - 1, 2)]])
    assert opening._press_finals_start(rt) is True
    assert calls == [0]
    assert rt.raw_device.taps == [(360, 1078), (500, 1150), (360, 1078)]


def test_press_finals_start_stops_if_still_insufficient_after_refill(monkeypatch):
    monkeypatch.setattr(
        "hiro.loop.ap_refill.refill", lambda *a, **k: {"ok": True, "drinks": 1, "shortfall": 15, "error": None}
    )
    start_page = frame({opening.FINALS_START_BUTTON: (360, 1078)})
    ap_dlg = frame({"Produce.TextAPInsufficient": (360, 972)})
    rt, _ = rig(monkeypatch, [start_page], on_tap=lambda taps: [ap_dlg])
    with pytest.raises(ResumeBlocked, match="仍然 AP 不足"):
        opening._press_finals_start(rt)


def test_idol_switch_dialog_misread_title_on_dmm_frame():
    """N112（11-29 Windows DMM 540×960，SIMD）：画面稳了那一帧标题读成「プロテュースアイドル変更」（デ→テ），原来认不出、
    20 秒停机。按「アイドル変更」或正文「切り替えますか」认。"""
    from hiro.vision.offline import load

    import cv2

    path = os.path.join(os.environ.get("HIRO_FIXTURES", os.path.join(os.path.dirname(__file__), "fixtures")),
                        "opening/idol-switch-dialog-dmm-20261129.jpg")  # fmt: skip
    if not os.path.exists(path):
        pytest.skip("需要实机截图 opening/idol-switch-dialog-dmm-20261129.jpg")
    f = Frame(load(cv2.imread(path)), 0.0)
    assert opening._is_idol_switch(f) and opening._idol_switch_keep(f) is not None


def test_idol_switch_matches_by_body_when_title_misread():
    from types import SimpleNamespace as NS

    misread = NS(
        has_dialog=True, dialog={"title": "プロテュースアイドノレ変更", "body": "新しく切り替え可能な…切り替えますか?"}
    )
    assert opening._is_idol_switch(misread)
    other = NS(has_dialog=True, dialog={"title": "スキップ確認", "body": "コミュをスキップしますか?"})
    assert not opening._is_idol_switch(other)
    assert not opening._is_idol_switch(NS(has_dialog=False, dialog=None))


def _switch_dialog(texts=()):
    f = frame({}, texts)
    f.__dict__.update(
        has_dialog=True,
        dialog={"kind": "other", "title": "プロデュースアイドル変更", "danger": False, "y": 590, "body": ""},
    )
    return f


def test_step1_idol_switch_waits_for_buttons_while_sliding_in(monkeypatch):
    """N210（12-04 00:05 Windows 第 24 张【Fluorite】有村麻央 H.I.F 选拔）：点次へ 1.5 秒后认出「プロデュースアイドル変更」时框还在滑入、
    底部按钮还没出来，当场判「没找到切り替えない」停机（屏幕上按钮之后完整出现）。认出弹框后等一会儿按钮再判。"""
    from hiro.vision.ocr import Box as OBox

    _step1(monkeypatch, None)
    s1 = frame({"Produce.TextStepIndicator1": (93, 49), "Produce.Step1.ButtonNext": (353, 1093)})
    s1.selected = True
    sliding = _switch_dialog()  # 标题认出了，按钮还没有
    full = _switch_dialog(
        [Text("×切り替えない", OBox(130, 1140, 330, 1180)), Text("✓切り替える", OBox(400, 1140, 620, 1180))]
    )
    s2 = frame({"Produce.TextStepIndicator2": (1, 1)})
    rt, _ = rig(monkeypatch, [s1], on_tap=lambda taps: [sliding, sliding, full] if len(taps) == 1 else [s2])
    opening.step1(rt, "i_card-amao-3-000")
    assert rt.raw_device.taps == [(353, 1093), (230, 1160)]


def test_step1_idol_switch_without_buttons_still_stops(monkeypatch):
    """按钮一直不出来（不是滑入，是真认不出）：等过 IDOL_SWITCH_WAIT_S 照旧停，不乱点。"""
    _step1(monkeypatch, None)
    s1 = frame({"Produce.TextStepIndicator1": (93, 49), "Produce.Step1.ButtonNext": (353, 1093)})
    s1.selected = True
    rt, t = rig(monkeypatch, [s1], on_tap=lambda taps: [_switch_dialog()])
    with pytest.raises(ResumeBlocked, match="切り替えない"):
        opening.step1(rt, "i_card-amao-3-000")
    assert rt.raw_device.taps == [(353, 1093)] and t["now"] < opening.STEP_TIMEOUT


def test_step2_slow_transition_retap_lands_on_step3_rent_tip(monkeypatch):
    """N207（12-03 Windows 用户亲手开 H.I.F 选拔【荆棘之路】筱泽广）：第 2 步点次へ后页面 9 秒还没换（机器卡），
    过了 STEP1_RETAP_S 又点一下，落在已经出来的第 3 步次へ上，弹「レンタル可能（レンタルメモリーを編成せず次へ進みますか）」，
    第 2 步一直等第 3 步指示器，20 秒停机。这个框只有第 3 步点次へ才会出：说明已到第 3 步，点キャンセル关框、算第 2 步完成。"""
    _step2(monkeypatch)
    s2 = frame({"Produce.TextStepIndicator2": (1, 1), "Produce.Step2.ButtonNext": (500, 1150)})
    s2.lit = True
    tip = frame(
        {"Produce.TextRentAvailable": (360, 600), "Produce.RentAvailableConfirmButton": (500, 1160)},
        [Text("レンタルメモリーを編成せず次へ進みますか?", Box(100, 975, 620, 1000)),
         Text("キャンセル", Box(180, 1145, 300, 1175)), Text("次へ", Box(460, 1145, 540, 1175))],
    )  # fmt: skip
    s3 = frame({"Produce.TextStepIndicator3": (1, 1)})
    # 第 1 下没反应（页面还是第 2 步），第 2 下出现第 3 步的租借提示，点キャンセル后是第 3 步
    rt, _ = rig(monkeypatch, [s2], on_tap=lambda taps: None if len(taps) == 1 else ([tip] if len(taps) == 2 else [s3]))
    opening.step2(rt, set_no=4)
    assert rt.raw_device.taps == [(500, 1150), (500, 1150), (240, 1160)]  # 没点提示框里的「次へ」


def test_step2_support_rent_tip_is_not_taken_as_step3(monkeypatch):
    """第 2 步自己弹的支援卡租借提示（没有「メモリー」字样）：不当成已到第 3 步、不点キャンセル，照原来等（到时限停）。"""
    _step2(monkeypatch)
    tip = frame(
        {"Produce.TextRentAvailable": (360, 600), "Produce.RentAvailableConfirmButton": (500, 1160)},
        [Text("レンタルサポートカードを編成せず次へ進みますか?", Box(100, 975, 620, 1000)),
         Text("キャンセル", Box(180, 1145, 300, 1175)), Text("次へ", Box(460, 1145, 540, 1175))],
    )  # fmt: skip
    s2 = frame({"Produce.TextStepIndicator2": (1, 1), "Produce.Step2.ButtonNext": (500, 1150)})
    s2.lit = True
    rt, _ = rig(monkeypatch, [s2], on_tap=lambda taps: [tip])
    with pytest.raises(ResumeBlocked, match="第 2 步点次へ"):
        opening.step2(rt, set_no=4)
    assert (240, 1160) not in rt.raw_device.taps


def test_step2_rent_tip_real_frame_n207():
    """N207 实机帧（Windows DMM）：第 3 步「レンタル可能」框盖住步骤指示器（第 3 步指示器认不出，原来一直等到 20 秒），
    能认出提示、取到「キャンセル」；第 2 步点了次へ 9 秒后的帧还是第 2 步。"""
    from hiro.vision.offline import load

    import cv2

    root = os.path.join(os.environ.get("HIRO_FIXTURES", os.path.join(os.path.dirname(__file__), "fixtures")), "opening")
    tip_path = os.path.join(root, "n207-step3-rent-tip-after-step2-retap-win.jpg")
    s2_path = os.path.join(root, "n207-step2-still-after-next-9s-win.jpg")
    if not (os.path.exists(tip_path) and os.path.exists(s2_path)):
        pytest.skip("需要实机截图 opening/n207-*.jpg")
    tip = Frame(load(cv2.imread(tip_path)), 0.0)
    assert nav.find(tip, "Produce.TextRentAvailable") is not None
    assert nav.find(tip, "Produce.TextStepIndicator3") is None
    assert opening._rent_tip_is_memory(tip)  # 框里读得到「メモリー」：是第 3 步回忆的租借提示
    x, y = opening._dialog_cancel(tip)
    assert 150 < x < 330 and 1130 < y < 1190
    s2 = Frame(load(cv2.imread(s2_path)), 0.0)
    assert nav.find(s2, "Produce.TextStepIndicator2") is not None and nav.find(s2, "Produce.TextRentAvailable") is None


@pytest.mark.parametrize(
    ("name", "skin", "want"),
    [
        ("step1-wrong-idol-hski-want-kllj-20261206.jpg", "i_card-kllj-1-001", False),
        ("step1-right-idol-jsna-20261206.jpg", "i_card-jsna-3-011", True),
        ("step1-right-idol-ttmr-20261206.jpg", "i_card-ttmr-1-000", True),
    ],
)
def test_idol_selected_vetoed_by_readable_name(name, skin, want):
    """N233（12-06 Mac N.I.A PRO）：轮播入场时「已选偶像」框按图误认成【初心】葛城リーリヤ，右上读得到
    「[雨上がりのアイリス] 花海咲季」——名字明确是别的卡时不认；选对的两帧照旧认。"""
    import os
    from pathlib import Path

    from hiro.runtime import opening
    from hiro.runtime.frame import Frame

    import cv2

    p = Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures")) / "pages" / name
    if not p.exists():
        pytest.skip(f"需要实机截图 pages/{name}")
    assert opening.idol_selected(Frame(cv2.imread(str(p)), 0.0), skin) is want


def test_selected_name_contradicts_rules(monkeypatch):
    from hiro.produce import idol_select

    monkeypatch.setattr(idol_select, "card_names", lambda sid: ("初心", "葛城リーリヤ"))
    monkeypatch.setattr(idol_select, "sibling_titles", lambda sid: frozenset({"学園生活", "白線"}))
    monkeypatch.setattr(idol_select, "_all_charas", lambda: frozenset({"葛城リーリヤ", "花海咲季"}))

    def tx(*ts):
        return [(t, (400, 40 + 40 * i, 650, 70 + 40 * i)) for i, t in enumerate(ts)]

    assert idol_select.selected_name_contradicts(tx("[雨上がりのアイリス]", "花海咲季"), "x")  # 别的偶像
    assert idol_select.selected_name_contradicts(tx("[学園生活]", "葛城リーリヤ"), "x")  # 同一偶像、别的卡
    assert not idol_select.selected_name_contradicts(tx("[初心]", "葛城リーリヤ"), "x")
    assert not idol_select.selected_name_contradicts(
        tx("[初心者]", "葛城リーリヤ"), "x"
    )  # 读错、找不到对应的卡：不否决
    assert not idol_select.selected_name_contradicts(tx("1.アイドル選択"), "x")  # 读不到名字：不否决
    assert not idol_select.selected_name_contradicts(
        tx("[雨上がりのアイリス]"), "x"
    )  # 只读到卡名、没读到角色名：不否决


def test_selected_name_misread_title_not_vetoed(monkeypatch):
    """目标 shro-3-002「仮装狂騒曲」，OCR 把卡名读成「仮装狂騒局」：读到的不是同角色任何一张卡的卡名、和目标又很像，不能误拒；
    读到的卡名精确等于同角色另一张卡（且和目标不像）才否决。"""
    from hiro.produce import idol_select

    monkeypatch.setattr(idol_select, "card_names", lambda sid: ("仮装狂騒曲", "篠澤広"))
    monkeypatch.setattr(idol_select, "sibling_titles", lambda sid: frozenset({"初", "仮装狂騒曲改"}))
    monkeypatch.setattr(idol_select, "_all_charas", lambda: frozenset({"篠澤広", "花海咲季"}))

    def tx(*ts):
        return [(t, (400, 40 + 40 * i, 650, 70 + 40 * i)) for i, t in enumerate(ts)]

    assert not idol_select.selected_name_contradicts(tx("[仮装狂騒局]", "篠澤広"), "x")
    assert not idol_select.selected_name_contradicts(
        tx("[仮装狂騒曲改]", "篠澤広"), "x"
    )  # 兄弟卡但和目标模糊相似：不否决
    assert idol_select.selected_name_contradicts(tx("[初]", "篠澤広"), "x")  # 精确等于另一张卡、和目标不像：否决
    assert idol_select.selected_name_contradicts(tx("[仮装狂騒局]", "花海咲季"), "x")  # 角色不符照旧否决


def test_sibling_titles_from_catalog():
    """真主数据：shro-3-002 的兄弟卡卡名（同角色、id 不同），不含目标自己；卡名读错一个字不否决。"""
    from hiro.produce import idol_select

    sib = idol_select.sibling_titles("i_card-shro-3-002")
    if not sib:
        pytest.skip("需要主数据")
    assert idol_select.card_names("i_card-shro-3-002")[0] not in sib
    assert not idol_select.selected_name_contradicts(
        [("[仮装狂騒局]", (400, 40, 650, 70)), ("篠澤広", (400, 80, 650, 110))], "i_card-shro-3-002"
    )


# ---------------------------------------------------------------- H.I.F 页「イベントモード」开关
# 位置按用户 12-09 截图（608x1080 放大到 720x1280，RapidOCR）：「イベントモード」(272,752,409,774)，
# ON 时右边橙底「ON」(433,751,475,776)，OFF 时深底「OFF」(447,752,498,776)。
EV_LABEL = ("イベントモード", 340, 763)
ORANGE_BGR = (40, 140, 245)  # 开关 ON 的橙底
EVENT_NOTE_TEXT = "※プロデュースでのみ使用可能なメモリーが獲得できます"  # 开关开着时下面多出的说明行


def ev_frame(state, *, seen=None, label=True, orange=None, dialog=False):
    """H.I.F 页一帧：state = "ON" / "OFF" / None（读不出字）；orange 不给时按 state 涂开关底色。"""
    img = np.zeros((1280, 720, 3), np.uint8)
    if orange if orange is not None else state == "ON":
        img[748:780, 415:520] = ORANGE_BGR
    texts = []
    if label:
        texts.append(EV_LABEL)
        if state == "ON":
            texts.append(("ON", 454, 763))
        elif state == "OFF":
            texts.append(("OFF", 472, 764))
    f = Frame(img, 0.0)
    f.__dict__.update(
        texts=_texts(*texts),
        has_dialog=dialog,
        dialog={"kind": "confirm", "title": "確認", "body": "", "danger": False, "y": 600} if dialog else None,
    )
    f.seen = {"Produce.ButtonHifQualify": (212, 890)} if seen is None else seen
    return f


def test_read_event_switch_text_and_colour():
    assert opening.read_event_switch(ev_frame("ON")) == (True, (454, 763))
    assert opening.read_event_switch(ev_frame("OFF")) == (False, (472, 764))
    assert opening.read_event_switch(ev_frame("ON", orange=False)) == (None, (454, 763))  # 字和底色对不上：不算读出
    assert opening.read_event_switch(ev_frame("OFF", orange=True)) == (None, (472, 764))
    assert opening.read_event_switch(ev_frame(None, orange=True))[0] is True  # 字没读出：橙底够明确就按颜色
    assert opening.read_event_switch(ev_frame(None, label=False)) is None  # 没有开关（不在活动期间）


def test_read_event_switch_merged_text():
    """OCR 把标签和状态读成一段「イベントモードOFF」：照样认，点标签右边的开关。"""
    f = ev_frame(None)
    f.__dict__["texts"] = [Text("イベントモードOFF", Box(272, 752, 498, 776))]  # 标签左边到 OFF 右边
    assert opening.read_event_switch(f) == (False, opening.EVENT_TAP_FIXED)


def test_set_event_mode_taps_switch_until_on(monkeypatch):
    rt, _ = rig(monkeypatch, [ev_frame("OFF")], on_tap=lambda taps: [ev_frame("ON"), ev_frame("ON")])
    assert opening.set_event_mode(rt, True) is True
    assert rt.raw_device.taps == [(472, 764)]


def test_set_event_mode_turns_off(monkeypatch):
    rt, _ = rig(monkeypatch, [ev_frame("ON")], on_tap=lambda taps: [ev_frame("OFF"), ev_frame("OFF")])
    assert opening.set_event_mode(rt, False) is False
    assert rt.raw_device.taps == [(454, 763)]


def test_set_event_mode_already_right_does_not_tap(monkeypatch):
    for want, state in ((True, "ON"), (False, "OFF")):
        rt, _ = rig(monkeypatch, [ev_frame(state)])
        assert opening.set_event_mode(rt, want) is want
        assert rt.raw_device.taps == []


def test_set_event_mode_none_only_reads(monkeypatch):
    """没给 --event：保持游戏现状，只读一下记日志，不点。"""
    rt, _ = rig(monkeypatch, [ev_frame("ON")])
    assert opening.set_event_mode(rt, None) is True and rt.raw_device.taps == []
    rt, _ = rig(monkeypatch, [ev_frame(None, label=False)])
    assert opening.set_event_mode(rt, None) is None and rt.raw_device.taps == []


def test_set_event_mode_waits_for_hif_page(monkeypatch):
    """还没到 H.I.F 页（剧本选择页翻页动画）：不点，等开关出现。"""
    loading = ev_frame(None, label=False, seen={})
    rt, _ = rig(monkeypatch, [loading, loading, ev_frame("OFF")], on_tap=lambda taps: [ev_frame("ON"), ev_frame("ON")])
    assert opening.set_event_mode(rt, True) is True and rt.raw_device.taps == [(472, 764)]


def test_set_event_mode_no_switch(monkeypatch):
    """H.I.F 页上没有开关（不在活动期间）：要开活动模式就停下写原因；要普通模式就照常往下走。"""
    rt, _ = rig(monkeypatch, [ev_frame(None, label=False)])
    with pytest.raises(ResumeBlocked, match="没读到活动模式开关"):
        opening.set_event_mode(rt, True)
    assert rt.raw_device.taps == []
    rt, _ = rig(monkeypatch, [ev_frame(None, label=False)])
    assert opening.set_event_mode(rt, False) is None and rt.raw_device.taps == []


def test_set_event_mode_tap_did_not_take(monkeypatch):
    """点了开关一直不变：最多点 EVENT_TAPS 次，然后停下写原因（不开局）。"""
    rt, _ = rig(monkeypatch, [ev_frame("OFF")])
    with pytest.raises(ResumeBlocked, match="活动模式开关"):
        opening.set_event_mode(rt, True)
    assert len(rt.raw_device.taps) == opening.EVENT_TAPS


def test_set_event_mode_dialog_after_tap_stops(monkeypatch):
    """点了开关弹出框（没见过的确认框）：不点框里的任何按钮，停下。"""
    rt, _ = rig(monkeypatch, [ev_frame("OFF")], on_tap=lambda taps: [ev_frame("OFF", dialog=True)])
    with pytest.raises(ResumeBlocked, match="弹了框"):
        opening.set_event_mode(rt, True)
    assert rt.raw_device.taps == [(472, 764)]


def test_new_produce_sets_event_mode_before_choosing(monkeypatch):
    """开局顺序：翻到 H.I.F → 按 --event 切开关 → 点選抜試験 / 本戦。"""
    calls = []
    monkeypatch.setattr(opening, "enter_produce", lambda rt, new: "new")
    monkeypatch.setattr(opening, "select_hif", lambda rt: calls.append("hif"))
    monkeypatch.setattr(opening, "set_event_mode", lambda rt, want: calls.append(("event", want)) or want)
    monkeypatch.setattr(opening, "choose_mode", lambda rt, mode: calls.append(("mode", mode)))
    monkeypatch.setattr(opening, "prepare", lambda *a, **k: True)
    rt, _ = rig(monkeypatch, [frame({})])
    opening.new_produce(rt, "qualify", event=True)
    assert calls == ["hif", ("event", True), ("mode", "qualify")]
    calls.clear()
    opening.new_produce(rt, "qualify")
    assert calls == ["hif", ("event", None), ("mode", "qualify")]


def test_new_produce_event_finals_without_event_memory_explains(monkeypatch):
    """活动模式本战：「本戦」按钮是灰的（没有活动模式下打出的选拔回忆）点了不进，超时停下时原因里写明。"""
    monkeypatch.setattr(opening, "enter_produce", lambda rt, new: "new")
    monkeypatch.setattr(opening, "select_hif", lambda rt: None)
    monkeypatch.setattr(opening, "set_event_mode", lambda rt, want: want)

    def stuck(rt, mode):
        raise ResumeBlocked("进 H.I.F main：40s 没完成")

    monkeypatch.setattr(opening, "choose_mode", stuck)
    rt, _ = rig(monkeypatch, [frame({})])
    with pytest.raises(ResumeBlocked, match="活动模式下打出的选拔回忆"):
        opening.new_produce(rt, "main", event=True)
    with pytest.raises(ResumeBlocked) as e:
        opening.new_produce(rt, "main", event=False)
    assert "活动模式" not in str(e.value)


def test_read_event_switch_label_misread_and_missing(monkeypatch):
    """审查 1：标签读错一个字（「イヘントモード」）照样认；标签没读出但开关位置是橙底 = 开着（不能当「没有开关」，
    不然要普通模式时会照样开出活动模式）。"""
    rig(monkeypatch, [frame({})])  # 假模板查找：帧上 seen 的模板算命中
    f = ev_frame("OFF")
    f.__dict__["texts"] = _texts(("イヘントモード", 340, 763), ("0FF", 472, 764))
    assert opening.read_event_switch(f) == (False, (472, 764))
    assert opening.read_event_switch(ev_frame("ON", label=False)) == (True, opening.EVENT_TAP_FIXED)
    assert opening.read_event_switch(ev_frame("OFF", label=False)) is None
    # 复审 1：不是 H.I.F 页（读取画面整片橙黄）不按位置看底色
    assert opening.read_event_switch(ev_frame("ON", label=False, seen={})) is None


def test_set_event_mode_off_when_label_unread_but_on(monkeypatch):
    rt, _ = rig(monkeypatch, [ev_frame("ON", label=False)], on_tap=lambda taps: [ev_frame("OFF"), ev_frame("OFF")])
    assert opening.set_event_mode(rt, False) is False
    assert rt.raw_device.taps == [opening.EVENT_TAP_FIXED]


def test_read_event_switch_merged_on_samples_switch_not_background():
    """审查 3：「イベントモードON」读成一段时，按字数推算标签右边缘，在开关那里取样（原来取到开关右边的背景，ON 判不出）。"""
    img = np.zeros((1280, 720, 3), np.uint8)
    img[748:780, 420:519] = ORANGE_BGR  # 截图 ON：橙底 420–518，右端白色圆钮约 483–512
    img[748:780, 483:513] = 255
    f = Frame(img, 0.0)
    f.__dict__.update(texts=[Text("イベントモードON", Box(272, 752, 475, 776))], has_dialog=False, dialog=None)
    assert opening.read_event_switch(f) == (True, opening.EVENT_TAP_FIXED)


def test_set_event_mode_unreadable_frame_breaks_confirm(monkeypatch):
    """点完后 ON、读不出、ON：中间夹着读不出的帧，不算连着两帧 ON，要再读到一帧 ON 才算切好（CodeRabbit 12-10）。"""
    after = [ev_frame("ON"), ev_frame("ON", orange=False), ev_frame("ON"), ev_frame("ON")]
    rt, _ = rig(monkeypatch, [ev_frame("OFF")], on_tap=lambda taps: list(after))
    seen = []
    inner = rt.screen.shot

    def shot():
        f = inner()
        seen.append(f)
        return f

    rt.screen.shot = shot
    assert opening.set_event_mode(rt, True) is True
    assert any(f is after[3] for f in seen)


def test_set_event_mode_second_tap_after_wait(monkeypatch):
    """第一次点没生效：等 EVENT_TAP_WAIT_S 再点第二次，第二次生效就算切好。"""

    def after(taps):
        return [ev_frame("ON"), ev_frame("ON")] if len(taps) == 2 else [ev_frame("OFF")]

    rt, _ = rig(monkeypatch, [ev_frame("OFF")], on_tap=after)
    assert opening.set_event_mode(rt, True) is True
    assert len(rt.raw_device.taps) == 2


def test_set_event_mode_waits_while_dialog_before_tapping(monkeypatch):
    """审查 4：H.I.F 页上叠着框（公告等）时不点开关，框没了再点。"""
    covered = ev_frame("OFF", dialog=True)
    tapped_on = []

    def on_tap(taps):
        tapped_on.append(rt.screen.frame.has_dialog)  # 点的那一拍画面上有没有框
        return [ev_frame("ON"), ev_frame("ON")]

    rt, _ = rig(monkeypatch, [covered, covered, ev_frame("OFF")], on_tap=on_tap)
    rt.interrupts = []  # 认不得的框：中断层不处理，交到这一步
    assert opening.set_event_mode(rt, True) is True and rt.raw_device.taps == [(472, 764)]
    assert tapped_on == [False]


def test_new_produce_event_finals_keeps_other_stop_reasons(monkeypatch):
    """审查 2：活动模式本战只给超时补「可能没有活动回忆」；AP 没补上、危险点击等原因照原样，异常类型也不变。"""
    from hiro.runtime.guard import DangerBlocked

    monkeypatch.setattr(opening, "enter_produce", lambda rt, new: "new")
    monkeypatch.setattr(opening, "select_hif", lambda rt: None)
    monkeypatch.setattr(opening, "set_event_mode", lambda rt, want: want)
    rt, _ = rig(monkeypatch, [frame({})])
    for exc in (ResumeBlocked("AP 不足，APドリンク 没补上：确认框有ジュエル"), DangerBlocked("危险：ジュエル")):

        def stop(rt, mode, exc=exc):
            raise exc

        monkeypatch.setattr(opening, "choose_mode", stop)
        with pytest.raises(type(exc)) as e:
            opening.new_produce(rt, "main", event=True)
        assert type(e.value) is type(exc) and "活动模式" not in str(e.value)


# ---------------------------------------------------------------- 初 / N.I.A 剧本页「イベントモード」开关（12-14）
# 位置、样式和 H.I.F 页一样（12-14 实机三页都读到 ON、点 (453,762)）；剧本页 logo 模板命中算在这一页（没读到开关时数「没有开关」）。
def scen_frame(state, logo, **kw):
    """初 / N.I.A 剧本页一帧（开关画法同 ev_frame，模板换成剧本 logo）。"""
    return ev_frame(state, seen={logo: (360, 300)}, **kw)


@pytest.mark.parametrize("scenario,logo", [("hajime", "Produce.LogoHajime"), ("nia", "Produce.LogoNia")])
def test_read_event_switch_on_scenario_page(monkeypatch, scenario, logo):
    rig(monkeypatch, [frame({})])  # 假模板查找：帧上 seen 的模板算命中
    assert opening.read_event_switch(scen_frame("ON", logo), scenario) == (True, (454, 763))
    assert opening.read_event_switch(scen_frame("OFF", logo), scenario) == (False, (472, 764))
    # 标签没读出：剧本页上截图位置是橙底、而且读到开着时才有的说明行 = 开着；不在剧本页（logo 没命中）不按位置看
    f = scen_frame("ON", logo, label=False)
    f.__dict__["texts"] = [*f.texts, *_texts((EVENT_NOTE_TEXT, 360, 800))]
    assert opening.read_event_switch(f, scenario) == (True, opening.EVENT_TAP_FIXED)
    assert opening.read_event_switch(ev_frame("ON", label=False, seen={}), scenario) is None
    # 只有那块是橙色、没有标签也没有说明行：剧本页上没验证过活动期外那块是什么颜色（立绘 / 底色可能偏橙），
    # 不能当成开着（会在没有开关的地方点），也不能当成没有开关（开关真开着时，要普通模式会悄悄开出活动模式）：状态不明
    assert opening.read_event_switch(scen_frame("ON", logo, label=False), scenario) == (None, opening.EVENT_TAP_FIXED)
    # 标签和状态读成一段：同 H.I.F 按截图位置取样、点
    f = scen_frame(None, logo, orange=True)
    f.__dict__["texts"] = [Text("イベントモードON", Box(272, 752, 480, 776))]
    assert opening.read_event_switch(f, scenario) == (True, opening.EVENT_TAP_FIXED)


@pytest.mark.parametrize("scenario,logo", [("hajime", "Produce.LogoHajime"), ("nia", "Produce.LogoNia")])
def test_set_event_mode_on_scenario_page(monkeypatch, scenario, logo):
    rt, _ = rig(monkeypatch, [scen_frame("OFF", logo)], on_tap=lambda taps: [scen_frame("ON", logo)] * 2)
    assert opening.set_event_mode(rt, True, scenario=scenario) is True
    assert rt.raw_device.taps == [(472, 764)]
    # 剧本页上没有开关：要开就停下（原因写哪个模式），要关照常开局
    name = opening.EVENT_PAGES[scenario][0]
    rt, _ = rig(monkeypatch, [scen_frame(None, logo, label=False)])
    with pytest.raises(ResumeBlocked, match=f"{re.escape(name)} 页上没读到活动模式开关"):
        opening.set_event_mode(rt, True, scenario=scenario)
    rt, _ = rig(monkeypatch, [scen_frame(None, logo, label=False)])
    assert opening.set_event_mode(rt, False, scenario=scenario) is None and rt.raw_device.taps == []


def test_set_event_mode_scenario_page_ignores_hif_buttons(monkeypatch):
    """初的剧本页判据是 logo：只有 H.I.F 按钮模板（别的页）不算「在剧本页、没有开关」，接着等。"""
    rt, _ = rig(monkeypatch, [ev_frame(None, label=False)] * 4 + [scen_frame("ON", "Produce.LogoHajime")])
    assert opening.set_event_mode(rt, True, scenario="hajime") is True


@pytest.mark.parametrize("mod_name,scenario", [("hajime", "hajime"), ("nia_sample", "nia")])
def test_scenario_new_produce_passes_event_to_difficulty(monkeypatch, mod_name, scenario):
    """初 / N.I.A 开局：翻到剧本 → 选难度（里面认出难度按钮后、点之前切活动模式，见 test_hajime_legend_switch）→ 编成。"""
    import importlib

    mod = importlib.import_module(f"hiro.runtime.{mod_name}")
    from hiro.runtime import nia_sample

    calls = []
    monkeypatch.setattr(opening, "enter_produce", lambda rt, new: "new")
    monkeypatch.setattr(opening, "select_scenario", lambda rt, logo: calls.append("scenario"))
    monkeypatch.setattr(
        nia_sample,
        "choose_difficulty",
        lambda rt, d, **k: calls.append(("difficulty", d, k.get("mode", "nia"), k.get("event"), k.get("set_event"))),
    )
    monkeypatch.setattr(opening, "prepare", lambda *a, **k: calls.append("prepare"))
    monkeypatch.setattr(opening, "start", lambda rt: calls.append("start"))
    rt, _ = rig(monkeypatch, [frame({})])
    mod.new_produce(rt, "pro", event=True, idol="i")
    assert calls == ["scenario", ("difficulty", "pro", scenario, True, True), "prepare", "start"]
    calls.clear()
    mod.new_produce(rt, "pro", idol="i")
    assert calls[1] == ("difficulty", "pro", scenario, None, True)  # 没给：只读不点（保持游戏现状）


def test_start_kw_from_cli_args():
    """初 / N.I.A run() 新开时给 new_produce 的参数：--event / --boost 都从 args 来。"""
    from types import SimpleNamespace

    assert opening.start_kw(SimpleNamespace(event="on", boost="on")) == {
        "event": True,
        "note_boost": True,
        "pt_boost": True,
    }
    assert opening.start_kw(SimpleNamespace(event=None, boost=None))["event"] is None
    assert opening.start_kw(SimpleNamespace())["event"] is None


@pytest.mark.parametrize("mod_name", ["hajime", "nia_sample"])
def test_scenario_cli_accepts_event(monkeypatch, mod_name):
    """runtime 入口认 --event on / off，新开时传给 new_produce。"""
    import importlib

    mod = importlib.import_module(f"hiro.runtime.{mod_name}")
    seen = {}

    def fake_run(args):
        seen["event"] = args.event
        return 0

    monkeypatch.setattr(mod, "run", fake_run)
    assert mod.main(["new", "--idol", "i_card-skin-shro-3-007", "--event", "on"]) == 0
    assert seen["event"] == "on"
    assert opening.event_kw("on") is True and opening.event_kw("off") is False and opening.event_kw(None) is None


@pytest.mark.parametrize("scenario,logo", [("hajime", "Produce.LogoHajime"), ("nia", "Produce.LogoNia")])
@pytest.mark.parametrize("want", [True, False])
def test_set_event_mode_scenario_orange_only_stops_without_tap(monkeypatch, scenario, logo, want):
    """剧本页一直只有橙底、读不到开关字样：不点、不当「没有开关」按普通模式开局，超时停下并说明。"""
    rt, _ = rig(monkeypatch, [scen_frame("ON", logo, label=False)])
    with pytest.raises(ResumeBlocked) as e:
        opening.set_event_mode(rt, want, scenario=scenario, timeout=5.0)
    assert rt.raw_device.taps == []
    assert "没读到开关字样" in str(e.value)


def test_set_event_mode_hif_text_colour_mismatch_timeout_reason(monkeypatch):
    """H.I.F 页标签读到、字和底色一直对不上：超时停下，原因里不写「没读到开关字样」（那句只给剧本页只有橙底的情况）。"""
    rt, _ = rig(monkeypatch, [ev_frame("ON", orange=False)])
    with pytest.raises(ResumeBlocked) as e:
        opening.set_event_mode(rt, False, timeout=5.0)
    assert rt.raw_device.taps == [] and "没读到开关字样" not in str(e.value)


@pytest.mark.parametrize("scenario,logo", [("hajime", "Produce.LogoHajime"), ("nia", "Produce.LogoNia")])
def test_set_event_mode_unclear_after_tap_does_not_say_not_tapped(monkeypatch, scenario, logo):
    """#652 审查：先读到 OFF 点了开关，之后一直只读到橙底（状态不明）超时。原来说明里写「没点」，和已经点过一次对不上；
    现在写明点过开关、之后读不清，开关可能已经切了。照样停下、不开局。"""
    unclear = [scen_frame("ON", logo, label=False)]
    rt, _ = rig(monkeypatch, [scen_frame("OFF", logo)], on_tap=lambda taps: unclear)
    with pytest.raises(ResumeBlocked) as e:
        opening.set_event_mode(rt, True, scenario=scenario, timeout=10.0)
    assert len(rt.raw_device.taps) == 1
    msg = str(e.value)
    assert "没点" not in msg and "点过开关" in msg and "可能" in msg and "没开局" in msg


def test_set_event_mode_timeout_after_tap_says_switch_may_have_changed(monkeypatch):
    """点过开关、之后一直读不到开关（不是橙底读不清）超时：说明里补一句开关可能已经切了（停机不会撤回）。"""
    rt, _ = rig(monkeypatch, [ev_frame("OFF")], on_tap=lambda taps: [frame({})])
    with pytest.raises(ResumeBlocked) as e:
        opening.set_event_mode(rt, True, timeout=3.0)
    msg = str(e.value)
    assert len(rt.raw_device.taps) == 1 and "可能已经切了" in msg and "没点" not in msg and "没开局" in msg


ASSIST_TEXTS = (("確認", 89, 844), ("アシストモードでプロデュース開始します", 292, 926), ("よろしいですか?", 157, 961),
                ("キャンセル", 239, 1158), ("決定", 522, 1158))  # fmt: skip


def test_finals_start_taps_ok_on_assist_mode_dialog(monkeypatch):
    """12-18 实机（f68f / 7acb）：アシストモード时点「H.I.F本戦へ」后弹「アシストモードでプロデュース開始します よろしいですか?」，
    原来没人点、交给 LLM 兜底说停，一直挂着。认出这个框（按框里的字）就点「決定」，框没了交主循环。"""
    confirm = frame(
        {"Produce.TextStepIndicator4Or2": (65, 49)}, _texts(("開始確認", 120, 40), ("H.I.F本戦へ", 470, 1160))
    )
    dialog = frame({"Common.ButtonConfirm": (472, 1160)}, _texts(*ASSIST_TEXTS))
    rt, _ = rig(monkeypatch, [confirm], on_tap=lambda taps: [frame({}), dialog] if len(taps) == 1 else [frame({})])
    assert opening._press_finals_start(rt) is True
    assert rt.raw_device.taps == [(470, 1160), (472, 1160)]


def test_finals_start_leaves_other_confirm_dialogs(monkeypatch):
    """别的确认框（字对不上）不点「決定」：只认アシストモード开局这一个。"""
    confirm = frame(
        {"Produce.TextStepIndicator4Or2": (65, 49)}, _texts(("開始確認", 120, 40), ("H.I.F本戦へ", 470, 1160))
    )
    other = frame(
        {"Common.ButtonConfirm": (472, 1160)},
        _texts(("確認", 89, 844), ("アイテムを使用しますか?", 292, 926), ("決定", 522, 1158)),
    )
    rt, _ = rig(monkeypatch, [confirm], on_tap=lambda taps: [other])
    opening._press_finals_start(rt)
    assert rt.raw_device.taps == [(470, 1160)]
