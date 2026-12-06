"""N201（12-03 Windows 第 23 张，褪色 篠澤広 初 PRO）：中间考试第 1 后的「試験クリア · 1位」演出 / 支援效果弹出被判成选行动页。
实机帧在私有 fixtures（tests/fixtures/action_select/n201-*）：画面上一个行动按钮都认不出、关键读数有缺，
满足 hif.on_action_select「回主循环重判」的条件；真的选行动页（class-no-cost-win6-011）有按钮，不满足。"""

from pathlib import Path

import hiro  # noqa: F401
from hiro.produce.hif import _missing_key_fields

import cv2
import pytest

pytestmark = pytest.mark.fixtures

FIX = Path(__file__).with_name("fixtures") / "action_select"


def _read(name: str):
    from hiro.vision.action_buttons import available_actions
    from hiro.vision.extract import extract
    from hiro.vision.observe import observation

    img = cv2.imread(str(FIX / name))
    assert img is not None, name
    raw, _ = extract("ACTION_SELECT", img)
    return available_actions(img), observation(1, 0.0, "ACTION_SELECT", raw, screenshot=name)


@pytest.mark.parametrize("name", ["n201-exam-clear-effects-win-c23.jpg", "n201-exam-clear-rank1-win-c23.jpg"])
def test_exam_clear_frames_have_no_buttons_and_miss_key_fields(name):
    buttons, obs = _read(name)
    assert buttons == []
    assert _missing_key_fields(obs)


def test_real_action_select_has_buttons():
    buttons, _obs = _read("class-no-cost-win6-011.jpg")
    assert buttons  # 有按钮：不走「回主循环重判」，决策 Wait 照旧停


@pytest.mark.parametrize("name", ["n201-exam-clear-effects-win-c23.jpg", "n201-exam-clear-rank1-win-c23.jpg"])
def test_exam_clear_frames_page_options_empty(name):
    """页面读数里也没有任何选项（审查本机实测：体力 / P 点读得到，options 为空）→ _with_page_buttons 补不出按钮。"""
    _buttons, obs = _read(name)
    assert not obs.fields.get("options")


def test_exam_clear_frame_on_action_select_goes_back_to_loop(monkeypatch):
    """用真帧走 on_action_select：画面识别（按钮、页面读数）真跑，决策替身成 Wait → 记 page_misjudged、回主循环（STAY），不停机。"""
    from types import SimpleNamespace as NS

    import hiro.produce.hif as hif
    from hiro.contracts import Action, ActionKind, Decision, GameState
    from hiro.produce.hif import HifCore
    from hiro.runtime.loop import STAY

    name = "n201-exam-clear-effects-win-c23.jpg"
    img = cv2.imread(str(FIX / name))
    assert img is not None, name
    _buttons, obs = _read(name)
    state = GameState()
    state.page_fields = obs.fields
    recovers = []
    monkeypatch.setattr(hif, "sleep", lambda s: None)
    monkeypatch.setattr(hif, "device", NS(screenshot=lambda: img))
    monkeypatch.setattr("hiro.vision.ocr.ocr_health", lambda: None)
    st = HifCore.__new__(HifCore)
    st.s = NS(state=state, observe_complete=lambda *a, **k: obs, recover=lambda *a: recovers.append(a), record=lambda *a, **k: None,
              note=lambda *a: None)  # fmt: skip
    st.deciders = NS(
        decide=lambda page, state, **kw: Decision(Action.ui(ActionKind.WAIT, why="没有选项"), "空", "fallback", 0.1)
    )
    st._maybe_review_deck = lambda: None
    st._maybe_probe_schedule = lambda: None
    assert st._with_page_buttons(__import__("hiro.vision.action_buttons", fromlist=["x"]).available_actions(img)) == []
    assert st.on_action_select(None) is STAY
    assert recovers and recovers[-1][0] == "page_misjudged"
