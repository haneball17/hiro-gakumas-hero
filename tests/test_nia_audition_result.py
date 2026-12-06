"""N176 / N175（12-03 Mac 探索第 36 张 N.I.A PRO 倉本千奈）：最终试镜不合格页（「不合格」+ 1st 篠澤広 61,324 / 2nd 倉本千奈 43,424
+「本日あと1回無料 再挑戦」/「次へ」）。N.I.A 用 HifCore 的 _retry_if_failed，只认 H.I.F 版式的结算页（is_hif_result），这页认不出、
等 10 s 直接走：结算分没进 trace（报告写成考试最后一步的 19,058），再挑戦那一步也没走到。
认不出 H.I.F 版式时按初的名次页（hajime.exam_rank）读：记 HIF_EXAM_RESULT（my_score / rank / passed）。
免费再挑戦：用户 12-03 定为有就用（HIRO_NIA_RETRY=0 关）。实机帧真跑 OCR。"""

from pathlib import Path
from types import SimpleNamespace as NS

import hiro.produce.hif as hifmod
from hiro.runtime import nia_sample

import cv2
import pytest

FIX = Path(__file__).parent / "fixtures" / "nia" / "audition-fail-mac-20261203.jpg"


def _core(monkeypatch):
    if not FIX.exists():
        pytest.skip(f"需要实机截图 {FIX.name}")
    img = cv2.imread(str(FIX))
    monkeypatch.setattr(hifmod, "device", NS(screenshot=lambda: img))
    monkeypatch.setattr(hifmod, "sleep", lambda s: None)
    cls = nia_sample.nia_core("produce-004")
    core = cls.__new__(cls)
    obs, logs, notes = [], [], []
    core.s = NS(observe=lambda **kw: obs.append(kw), note=lambda t: notes.append(t))
    core.rec = NS(log=lambda *a, **kw: logs.append((a, kw)))
    core.exam_count = 3
    return core, obs, logs, notes


def test_records_settled_score_and_no_retry_when_switched_off(monkeypatch):
    monkeypatch.setenv("HIRO_NIA_RETRY", "0")
    core, obs, logs, notes = _core(monkeypatch)
    clicked = []
    core._click_retry = lambda *a, **k: clicked.append(a) or "free"
    assert core._retry_if_failed("nia-final#audition-4", timeout=1) is False
    assert obs and obs[0]["scene"] == "HIF_EXAM_RESULT"
    f = obs[0]["fields"]
    assert (f["my_score"], f["rank"], f["passed"]) == (43424, 2, False)
    assert logs and logs[0][0][0] == "exam_result" and clicked == []
    assert any("再挑戦" in n and "HIRO_NIA_RETRY=0" in n for n in notes)  # 记一句还能再挑戦但关了没用


def test_retry_by_default(monkeypatch):
    """用户 12-03：N.I.A 不合格有免费再挑戦就用（缺省开）。"""
    monkeypatch.delenv("HIRO_NIA_RETRY", raising=False)
    core, _obs, _logs, _notes = _core(monkeypatch)
    core._click_retry = lambda label, btn, texts, **kw: "free"
    core._retry_took_effect = lambda label: True
    assert core._retry_if_failed("nia-final#audition-4", timeout=1) is True
    assert core.exam_restarted and core.exam_count == 2


def test_retry_keeps_audition_label_for_the_rerun(monkeypatch):
    """再挑戦同一场：重进考试时标签照旧带 #audition-N（下游按档位取试镜基准），不能变成不带档位的 nia-final（CodeRabbit #327）。"""
    monkeypatch.delenv("HIRO_NIA_RETRY", raising=False)
    core, _obs, _logs, _notes = _core(monkeypatch)
    core._click_retry = lambda label, btn, texts, **kw: "free"
    core._retry_took_effect = lambda label: True
    core.nia_stage, core.nia_audition_number, core.next_exam_file = None, None, None
    assert core._retry_if_failed("nia-final#audition-4", timeout=1) is True
    assert core._battle_label(None) == "nia-final#audition-4"
    assert core.exam_count == 3  # 再挑戦同一场：场次不加
    core.nia_stage, core.nia_audition_number = "final", 5  # 下一场新读到的场次和档位照常用
    assert core._battle_label(None) == "nia-final#audition-5"


def test_retry_handoff_respected(monkeypatch):
    """HIRO_RETRY_HANDOFF=1：再挑戦交给人，程序不自己点（同 H.I.F，CodeRabbit #327）。"""
    monkeypatch.delenv("HIRO_NIA_RETRY", raising=False)
    core, _obs, _logs, _notes = _core(monkeypatch)
    clicked = []
    core._click_retry = lambda *a, **k: clicked.append(a) or "free"
    core._handoff_retry = lambda label: True
    core._handoff_in_exam = False
    assert core._retry_if_failed("nia-final#audition-4", timeout=1) is False and clicked == []


def test_retry_handoff_back_in_exam_keeps_label_and_count(monkeypatch):
    """交给人、交回时人已点了再挑戦（还在考试里）：同一场，标签沿用、场次只减一次（_handoff_retry 已经减了）。"""
    monkeypatch.delenv("HIRO_NIA_RETRY", raising=False)
    core, _obs, _logs, _notes = _core(monkeypatch)
    core.nia_stage, core.nia_audition_number, core.next_exam_file = None, None, None

    def handoff(label):
        core._handoff_in_exam = True
        core.exam_restarted = True
        core.exam_count -= 1
        return True

    core._handoff_retry = handoff
    assert core._retry_if_failed("nia-final#audition-4", timeout=1) is True
    assert core.exam_count == 2 and core._battle_label(None) == "nia-final#audition-4" and core.exam_count == 3


def test_after_handoff_timeout_rechecks_current_screen(monkeypatch):
    """交给人、超时交回程序：按交回时的画面重新确认还是「免费再挑戦」再点，不用等之前的旧按钮 / 旧判断（CodeRabbit #327）。"""
    import numpy as np

    monkeypatch.delenv("HIRO_NIA_RETRY", raising=False)
    core, _obs, _logs, _notes = _core(monkeypatch)
    real = hifmod.device.screenshot()
    shots = iter([real, np.zeros_like(real)])  # 交回时画面已经变了（不是结算页）
    monkeypatch.setattr(hifmod, "device", NS(screenshot=lambda: next(shots, np.zeros_like(real))))
    clicked = []
    core._click_retry = lambda *a, **k: clicked.append(a) or "free"
    core._handoff_retry = lambda label: False  # 开了交给人、超时交回程序
    monkeypatch.setattr("hiro.runtime.retry_handoff.enabled", lambda: True)
    assert core._retry_if_failed("nia-final#audition-4", timeout=1) is False and clicked == []
