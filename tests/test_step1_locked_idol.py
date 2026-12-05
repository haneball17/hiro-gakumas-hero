"""N188（12-03 Mac 第 41 张【学園生活】秦谷美鈴 H.I.F 选拔）：这张偶像卡在 H.I.F 里是锁着的（卡上有锁图标，「次へ」灰），
第 1 步一直点灰的「次へ」20 秒后报「第 1 步点次へ：20s 没完成」。改成「次へ」持续灰着就停下、写明是偶像卡锁着。"""

from pathlib import Path

from hiro.loop.errors import ResumeBlocked
from hiro.runtime import opening
from tests.test_opening import frame, rig

import pytest

FIX = Path(__file__).parent / "fixtures" / "opening"


def _img(name):
    import cv2

    p = FIX / name
    if not p.exists():
        pytest.skip(f"需要实机截图 tests/fixtures/opening/{name}")
    return cv2.imread(str(p))


def test_step1_next_disabled_on_real_frames():
    assert opening.step1_next_disabled(_img("step1-locked-hif-hmsz-mac-20261203.jpg")) is True
    assert opening.step1_next_disabled(_img("step1-skin-label-amao-mac-20261201.png")) is False


def test_step1_stops_when_next_stays_disabled(monkeypatch):
    monkeypatch.setattr(opening, "idol_selected", lambda f, skin: True)
    monkeypatch.setattr(opening, "step1_next_disabled", lambda img: True)
    s1 = frame({"Produce.TextStepIndicator1": (1, 1), "Produce.Step1.ButtonNext": (500, 1160)})
    rt, _ = rig(monkeypatch, [s1])
    with pytest.raises(ResumeBlocked, match="锁"):
        opening.step1(rt, "i_card-skin-hmsz-1-000")
    assert rt.raw_device.taps == []  # 灰的「次へ」不点


def test_step1_brief_dim_then_enabled_goes_on(monkeypatch):
    """过渡中「次へ」短暂发灰（不到 STEP1_LOCKED_S）不算锁着，亮了照常点。"""
    monkeypatch.setattr(opening, "idol_selected", lambda f, skin: True)
    state = {"n": 0}

    def disabled(img):
        state["n"] += 1
        return state["n"] <= 2

    monkeypatch.setattr(opening, "step1_next_disabled", disabled)
    s1 = frame({"Produce.TextStepIndicator1": (1, 1), "Produce.Step1.ButtonNext": (500, 1160)})
    rt, _ = rig(monkeypatch, [s1], on_tap=lambda taps: [frame({"Produce.TextStepIndicator2": (1, 1)})])
    opening.step1(rt, "i_card-skin-hski-3-007")
    assert rt.raw_device.taps == [(500, 1160)]


def _locked_run(monkeypatch, disabled):
    monkeypatch.setattr(opening, "idol_selected", lambda f, skin: True)
    s1 = frame({"Produce.TextStepIndicator1": (1, 1), "Produce.Step1.ButtonNext": (500, 1160)})
    rt, _ = rig(monkeypatch, [s1])
    monkeypatch.setattr(opening, "step1_next_disabled", lambda img: disabled(rt))
    with pytest.raises(ResumeBlocked, match="锁"):
        opening.step1(rt, "i_card-skin-hmsz-1-000")
    return rt


def test_step1_lock_timer_restarts_after_enabled_beat(monkeypatch):
    """灰几拍、亮一拍（点了次へ）、再灰：从再灰那拍重新计时，不接着前面的灰算。"""
    seen = {"n": 0, "regray": None}

    def disabled(rt):
        seen["n"] += 1
        if seen["n"] == 8:
            return False
        if seen["n"] == 9:
            seen["regray"] = rt.clock()
        return True

    rt = _locked_run(monkeypatch, disabled)
    assert rt.clock() - seen["regray"] >= opening.STEP1_LOCKED_S


def test_step1_lock_timer_restarts_after_gap(monkeypatch):
    """两次看到灰之间隔太久（中断层接走了那几拍）：从头计时，不把中断前后连成持续灰（CodeRabbit #334）。"""
    seen = {"n": 0, "after_gap": None}

    def disabled(rt):
        seen["n"] += 1
        if seen["n"] == 5:
            rt.sleep(opening.STEP1_LOCKED_GAP_S + 1.0)  # 模拟中间被中断层处理了几秒
            seen["after_gap"] = rt.clock()
        return True

    rt = _locked_run(monkeypatch, disabled)
    assert rt.clock() - seen["after_gap"] >= opening.STEP1_LOCKED_S


def test_step1_lock_timer_restarts_after_idol_switch_dialog(monkeypatch):
    """中间弹过「プロデュースアイドル変更」（点了切り替えない）：弹窗后重新计时（CodeRabbit #334）。"""
    from hiro.vision.ocr import Box
    from hiro.vision.ui_templates import Match

    seen = {"n": 0, "after": None}

    def is_switch(f):
        seen["n"] += 1
        return seen["n"] == 6

    monkeypatch.setattr(opening, "_is_idol_switch", is_switch)
    monkeypatch.setattr(opening, "_idol_switch_keep", lambda f: Match(Box(10, 10, 20, 20), 0.9))

    def disabled(rt):
        if seen["n"] >= 6 and seen["after"] is None:
            seen["after"] = rt.clock()
        return True

    rt = _locked_run(monkeypatch, disabled)
    assert rt.clock() - seen["after"] >= opening.STEP1_LOCKED_S
