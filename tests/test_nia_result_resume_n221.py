"""N221（12-04 04:00 Mac 账号 3，0.1.3-rc.1，N.I.A PRO 花海咲季）：nia-mid2#audition-2 第 2 名 9,492 不合格，点了免费再挑戦、
確認框点了「決定」，紧接着弹「日付変更」框盖住了结果页底部，_retry_took_effect 只看「再挑戦」按钮消失两帧就算生效，记了
「使用再挑戦（free）」；日切换回首页续跑后落回同一张「不合格」结果页（新的一天「本日あと1回無料」，確認框「残り再挑戦回数 3/3」=
上次没生效），N.I.A 采样主循环把这页判成 TOWER_RANKING → unknown，16 s 停机。

修法：①采样主循环认出 N.I.A 试镜名次页（NIA_EXAM_RESULT），不合格按规则再挑戦、合格点「次へ」；②再挑戦后被日切换框 / 弹窗盖住
不算生效，「用了免费 / 券」的记账等生效后再写；③被打断的那次不进 _retries_so_far。实机帧真跑 OCR，缺帧 skip。"""

import json
from pathlib import Path
from types import SimpleNamespace as NS

import hiro.produce.hif as hifmod
from hiro.runtime import nia_sample
from hiro.runtime.loop import DONE, STAY

import cv2
import pytest

FIX = Path(__file__).parent / "fixtures" / "nia"
RESULT = "n221-result-free-retry-mac-20261204.jpg"  # 续跑落回的「不合格」页（stop-040110-unknown）
DATE_OVER = "n221-date-change-over-result-mac-20261204.jpg"  # 点了「決定」后「日付変更」框盖住结果页
DIALOG = "n221-retry-dialog-mac-20261204.jpg"  # 再挑戦確認（所持 243→243、残り 3/3、本日あと1回無料）
RESTARTED = "n221-exam-restarted-mac-20261204.jpg"  # 人点了再挑戦后考试重开（第 1 回合）
LABEL = "nia-mid2#audition-2"


def _img(name):
    p = FIX / name
    if not p.exists():
        pytest.skip(f"需要实机截图 nia/{name}")
    return cv2.imread(str(p))


def _core(tmp_path, *, label=None):
    cls = nia_sample.nia_core("produce-004")
    core = cls.__new__(cls)
    obs, logs, notes = [], [], []
    trace = tmp_path / "nia-resume-20261204"
    trace.mkdir(parents=True, exist_ok=True)
    core.s = NS(observe=lambda **kw: obs.append(kw), note=notes.append, notes=notes, trace=NS(dir=str(trace)),
                state=NS(exam_session=NS(label=label)))  # fmt: skip
    core.rec = NS(log=lambda *a, **kw: logs.append((a, kw)))
    core.exam_count = 2
    core.nia_stage = core.nia_audition_number = None
    core.next_exam_file = None
    return core, obs, logs, notes


def _rt():
    taps = []
    return NS(device=NS(tap=lambda x, y: taps.append((x, y))), clock=lambda: 0.0), taps


# ---------------------------------------------------------------- ① 主循环认出结果页
def test_result_page_recognized_with_real_ocr(tmp_path):
    """stop-040110-unknown：采样判页（真跑 classify + OCR）认成 N.I.A 试镜名次页，不合格、第 2 名 9,492、有免费再挑戦。"""
    from hiro.vision.classify import classify

    img = _img(RESULT)
    hit = nia_sample.Sampler(classify, tmp_path / "frames")(img)
    assert hit.name == "NIA_EXAM_RESULT"
    f = hit.fields
    assert f["failed"] and f["rank"] == 2 and f["score"] == 9492
    assert f["retry"] == {"left": 1, "free": True}
    assert f["next"] and abs(f["next"][1] - 1134) < 20  # 「次へ」


def test_main_loop_retries_on_result_page(tmp_path, monkeypatch):
    """主循环落在不合格结果页：走再挑戦流程（不是 unknown 停），标签沿用上一场（含 #audition-N），重进考试时用它。"""
    from hiro.produce.nia import NiaPages

    img = _img(RESULT)
    monkeypatch.delenv("HIRO_NIA_RETRY", raising=False)
    monkeypatch.setattr(hifmod, "device", NS(screenshot=lambda: img))
    monkeypatch.setattr(hifmod, "sleep", lambda s: None)
    core, _obs, _logs, _notes = _core(tmp_path, label=LABEL)
    clicked = []
    core._click_retry = lambda label, btn, texts, **kw: clicked.append((label, kw)) or "free"
    core._retry_took_effect = lambda label, **kw: True
    hit = NS(name="NIA_EXAM_RESULT", fields={"rank": 2, "score": 9492, "retry": {"left": 1, "free": True}, "failed": True,
                                             "next": [382, 1134]})  # fmt: skip
    rt, taps = _rt()
    assert NiaPages(core).handlers()["NIA_EXAM_RESULT"](rt, NS(img=img), hit) is DONE
    assert clicked == [(LABEL, {"require_cost": True})] and taps == []  # 点的是再挑戦，没点「次へ」
    assert core.exam_restarted and core._battle_label(None) == LABEL


def test_label_recovered_from_trace_when_process_state_lost(tmp_path):
    """新进程（内存里没有上一场的标签）：从 trace 里最后一场考试的标签恢复。"""
    core, *_ = _core(tmp_path)
    steps = Path(core.s.trace.dir) / "steps.jsonl"
    steps.write_text(
        json.dumps({"state": {"exam_session": {"label": "nia-mid1#audition-1"}}}) + "\n"
        + json.dumps({"state": {"exam_session": {"label": LABEL}}}) + "\n"
        + json.dumps({"state": {"exam_session": {"label": None}}}) + "\n",
        encoding="utf-8",
    )  # fmt: skip
    label, basis = core._result_label()
    assert label == LABEL and "trace" in basis


def test_label_falls_back_to_page_count(tmp_path):
    core, *_ = _core(tmp_path)
    label, basis = core._result_label()
    assert label == "nia-mid2" and basis


def test_passed_result_taps_next(tmp_path, monkeypatch):
    """合格：点「次へ」，不碰再挑戦。"""
    from hiro.produce.nia import NiaPages

    monkeypatch.setattr(hifmod, "device", NS(screenshot=lambda: None))
    core, _obs, logs, _notes = _core(tmp_path, label=LABEL)
    core._retry_if_failed = lambda *a, **k: pytest.fail("合格页不该走再挑戦")
    hit = NS(
        name="NIA_EXAM_RESULT", fields={"rank": 1, "score": 12000, "retry": None, "failed": False, "next": [382, 1134]}
    )
    rt, taps = _rt()
    assert NiaPages(core).handlers()["NIA_EXAM_RESULT"](rt, NS(img=None), hit) is DONE
    assert taps == [(382, 1134)]
    assert [a[0] for a, _ in logs] == ["exam_result"]


def test_no_retry_left_taps_next(tmp_path, monkeypatch):
    """再挑戦不了（次数用完）：#351 规则放行 → 点「次へ」。"""
    from hiro.produce.nia import NiaPages

    monkeypatch.setattr(hifmod, "device", NS(screenshot=lambda: None))
    core, *_ = _core(tmp_path, label=LABEL)
    core._retry_if_failed = lambda label, **k: False
    core._end_produce_blocked = lambda label, img: None
    hit = NS(
        name="NIA_EXAM_RESULT",
        fields={"rank": 2, "score": 9492, "retry": {"left": 0}, "failed": True, "next": [382, 1134]},
    )
    rt, taps = _rt()
    assert NiaPages(core).handlers()["NIA_EXAM_RESULT"](rt, NS(img=None), hit) is DONE and taps == [(382, 1134)]


def test_retry_still_possible_never_taps_next(tmp_path, monkeypatch):
    """画面还能再挑戦但这次没点上：不点「次へ」（之后就是「プロデュース終了」），再试一次，还不行停下写明原因。"""
    from hiro.produce.nia import NiaPages
    from hiro.runtime.loop import Outcome

    monkeypatch.setattr(hifmod, "device", NS(screenshot=lambda: None))
    core, *_ = _core(tmp_path, label=LABEL)
    core._retry_if_failed = lambda label, **k: False
    core._end_produce_blocked = lambda label, img: f"{label} 不合格，画面还能再挑戦"
    hit = NS(
        name="NIA_EXAM_RESULT",
        fields={"rank": 2, "score": 9492, "retry": {"left": 1}, "failed": True, "next": [382, 1134]},
    )
    pages = NiaPages(core)
    rt, taps = _rt()
    outs = [pages.on_exam_result(rt, NS(img=None), hit) for _ in range(core.RESULT_RETRY_TRIES)]  # 第 N 次没点上就停
    assert taps == []
    assert all(o is STAY for o in outs[:-1])
    assert isinstance(outs[-1], Outcome) and outs[-1].kind == "stop" and "再挑戦" in outs[-1].reason


def test_exam_result_recorded_once(tmp_path, monkeypatch):
    """收尾循环已经记过这张结果页，主循环再落到它时不重复记 exam_result（报告按它取分）。"""
    img = _img(RESULT)
    monkeypatch.setenv("HIRO_NIA_RETRY", "0")
    monkeypatch.setattr(hifmod, "device", NS(screenshot=lambda: img))
    monkeypatch.setattr(hifmod, "sleep", lambda s: None)
    core, _obs, logs, _notes = _core(tmp_path, label=LABEL)
    assert core._retry_if_failed(LABEL, timeout=1) is False
    assert core._retry_if_failed(LABEL, timeout=1) is False
    assert [a[0] for a, _ in logs] == ["exam_result"]


# ---------------------------------------------------------------- ② 日切换打断不算生效
def _effect_env(monkeypatch, frames):
    """_retry_took_effect 的替身环境：截图依次给 frames；时钟是假的，sleep 推进它（真跑 OCR 一帧要几秒，按真时钟 wait=3–5 s 会抖）。"""
    seq = list(frames)
    clock = [0.0]
    monkeypatch.setattr(hifmod, "device", NS(screenshot=lambda: seq.pop(0) if len(seq) > 1 else seq[0]))
    monkeypatch.setattr(hifmod, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    monkeypatch.setattr(hifmod, "time", NS(monotonic=lambda: clock[0], time=lambda: 1.8e9 + clock[0]))


def test_date_change_over_result_is_not_effect(monkeypatch, tmp_path):
    """「日付変更」框盖住了结果页底部（「再挑戦」按钮看不见）：不算生效，记「日切换打断，再挑戦没生效」。"""
    over = _img(DATE_OVER)
    _effect_env(monkeypatch, [over])
    core, _obs, _logs, notes = _core(tmp_path)
    assert core._retry_took_effect(LABEL, wait=5) is False
    assert core._retry_interrupted
    assert any("日切换打断，再挑戦没生效" in n for n in notes)


def test_dialog_cover_is_not_effect(monkeypatch, tmp_path):
    """别的弹窗（这里是再挑戦確認框本身还没关）盖住：按钮看不见也不算生效。"""
    _effect_env(monkeypatch, [_img(DIALOG)])
    core, _obs, _logs, notes = _core(tmp_path)
    core._retry_pending = (LABEL, "free", "免费，再挑戦チケット 243 → 243 张")
    assert core._retry_took_effect(LABEL, wait=3) is False
    assert not any("用了" in n for n in notes)  # 確認框还开着 =「決定」没点上：这次不记「用了」


def test_unknown_dialog_cover_hands_back_and_counts(monkeypatch, tmp_path):
    """别的弹窗一直盖着、看不出考试有没有重开：交回主循环（不当成决定不再挑戦去点「次へ」），保守按用了记（CodeRabbit #382）。"""
    import numpy as np

    monkeypatch.setattr(hifmod, "_dialog_on", lambda img: True)
    _effect_env(monkeypatch, [np.zeros((1280, 720, 3), np.uint8)])
    core, _obs, _logs, notes = _core(tmp_path)
    core._retry_pending = (LABEL, "free", "免费")
    assert core._retry_took_effect(LABEL, wait=3) is False
    assert core._retry_interrupted and any("用了免费" in n for n in notes)
    assert sum("使用再挑戦" in n and LABEL in n for n in notes) == 1  # 计入本场上限（_retries_so_far 数这句），只记一次


def test_exam_restarted_frame_is_effect(monkeypatch, tmp_path):
    """真重开了（考试第 1 回合，没有弹窗）：照常算生效，记账写「用了」。"""
    _effect_env(monkeypatch, [_img(RESTARTED)])
    core, _obs, _logs, notes = _core(tmp_path)
    core._retry_pending = (LABEL, "free", "免费，再挑戦チケット 243 → 243 张")
    assert core._retry_took_effect(LABEL, wait=5) is True
    assert any("用了免费" in n for n in notes)


# ---------------------------------------------------------------- ③ 被打断的那次不记账、不计次
def test_interrupted_retry_not_counted(monkeypatch, tmp_path):
    """整条流程用实机帧：结果页 → 点再挑戦 → 確認框（所持 243→243）→ 点「決定」→ 日付変更框。
    不记「用了」、不记「使用再挑戦」，_retries_so_far 不算这次；这一场的标签留着，回来再判断时用。"""
    result, dialog, over = _img(RESULT), _img(DIALOG), _img(DATE_OVER)
    state = {"clicks": []}

    def shot():
        n = len(state["clicks"])
        return result if n == 0 else dialog if n == 1 else over

    monkeypatch.delenv("HIRO_NIA_RETRY", raising=False)
    monkeypatch.setattr(hifmod, "device", NS(screenshot=shot, click=lambda x, y: state["clicks"].append((x, y))))
    monkeypatch.setattr(hifmod, "sleep", lambda s: None)
    core, _obs, logs, notes = _core(tmp_path)
    core.retry_cap = lambda: 3
    assert core._retry_if_failed(LABEL, timeout=1) is False
    assert len(state["clicks"]) == 2  # 再挑戦 + 決定
    assert not any("使用再挑戦" in n or "用了" in n for n in notes), notes
    assert any("日切换打断" in n for n in notes)
    assert core._retries_so_far(LABEL) == 0
    assert "exam_retry" not in [a[0] for a, _ in logs]
    assert core._result_label()[0] == LABEL  # 回到结果页时这一场的标签沿用


def test_exam_entered_skips_end_loop_after_interruption(monkeypatch):
    """再挑戦被日切换打断：on_exam_entered 直接返回交主循环（中断层处理日切换），不进结算收尾循环在弹窗下乱点。"""
    import numpy as np

    core = hifmod.HifCore.__new__(hifmod.HifCore)
    core.s = NS(state=NS(exam_session=NS(label=None)), note=lambda *a: None)
    core.rec = NS(log=lambda *a, **k: None)
    core.brain = core.advisor = None
    core._battle_label = lambda ctx: "qualify-2"
    monkeypatch.setattr(hifmod, "device", NS(screenshot=lambda: np.zeros((1280, 720, 3), np.uint8)))
    monkeypatch.setattr(hifmod, "run_exam", lambda *a, **k: None)

    def retry(label, **kw):
        core._retry_interrupted = True
        return False

    core._retry_if_failed = retry
    monkeypatch.setattr(hifmod, "Loop", lambda *a, **k: pytest.fail("不该进结算收尾循环"))
    core.on_exam_entered(None)


def test_hif_finals_interrupted_retry_not_declined(monkeypatch):
    """H.I.F 本战最终页共用同一段：被日切换打断的那次不算「决定不再挑戦」，回来后同一张页还会再判断（不直接点「次へ」）。"""
    import hiro.vision.pages as pages
    from hiro.vision.ocr import Box, Text

    st = hifmod.HifCore.__new__(hifmod.HifCore)
    st.s = NS(note=lambda *a: None)
    st.rec = NS(log=lambda *a, **k: None)
    page = {"kind": "final", "rank": 2, "outcome": "敗退", "score": 756342, "round_score": 658038}
    monkeypatch.setattr(pages, "classify_page", lambda img: ("HIF_FINALS_RANKING", page))
    monkeypatch.setattr(hifmod, "screen_texts", lambda *a, **k: [Text("再挑戦", Box(290, 1090, 310, 1110))])
    calls = []
    st._click_retry = lambda label, b, texts: calls.append(label) or "free"

    def interrupted(label, **kw):
        st._retry_interrupted = True
        return False

    st._retry_took_effect = interrupted
    assert st._finals_retry(None, "r2") is False and st._retry_interrupted
    assert st._finals_retry(None, "r2") is False and len(calls) == 2
