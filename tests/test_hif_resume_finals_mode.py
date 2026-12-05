"""只开 H.I.F 本战续跑按选拔出牌（Bjan 12-03 群反馈）：界面续跑时一律带 --mode qualify（不知道停在哪一段），
本战考试被标成 qualify-N，走选拔的出牌 / 判据。现在：选拔模式下考试画面读到本战 3 人名次条，就切到本战。"""

from types import SimpleNamespace as NS

import pytest


def _core(monkeypatch, exam):
    pytest.importorskip("kaa")
    import hiro.produce.hif as hif
    from hiro.contracts import GameState

    s = hif.HifCore.__new__(hif.HifCore)
    s.scenario, s.exam_count, s.lesson_count = "qualify", 0, 0
    s.s = NS(state=GameState(), trace=NS(dir="/nonexistent"))
    monkeypatch.setattr(hif, "device", NS(screenshot=lambda: None))
    monkeypatch.setattr(hif.HifCore, "_r1_done_in_trace", lambda self: False)
    monkeypatch.setattr("hiro.vision.hif.read_hif_exam", lambda img: exam)
    monkeypatch.setattr("hiro.vision.hif.is_finals_strip", lambda img: bool(exam and exam.get("finals")))
    monkeypatch.setattr("hiro.vision.scene.classify_current", lambda: NS(scene="HIF_EXAM"))
    return s


def test_qualify_mode_switches_to_main_on_finals_strip(monkeypatch):
    s = _core(monkeypatch, {"finals": True, "participants": None, "finals_round": 1, "remaining_turns": 9})
    assert s._battle_label(NS()) == "r1"
    assert s.scenario == "main"


def test_qualify_mode_stays_qualify_on_breakthrough_strip(monkeypatch):
    s = _core(monkeypatch, {"finals": False, "participants": 64})
    assert s._battle_label(NS()) == "qualify-2"
    assert s.scenario == "qualify"


@pytest.mark.parametrize(("rel", "label", "scenario"), [
    ("core/dmm-maindmm1m-20261110-205150-r3-00074.jpg", "r", "main"),  # 本战帧（亮色舞台）：切到本战
    ("core/dmm-qualifydmm2-20261111-002000-00314.jpg", "qualify-", "qualify"),  # 选拔帧：不切
])  # fmt: skip
def test_real_frames_through_battle_label(monkeypatch, rel, label, scenario):
    """实机帧走真的 is_finals_strip（OCR 测试集；数据集里 23 张选拔考试帧 / 25 张本战帧的名次条判断全对）。"""
    from pathlib import Path

    import cv2

    p = Path.home() / "github" / "hiro-ocr-dataset" / rel
    if not p.exists():
        pytest.skip(f"需要 OCR 测试集 {rel}")
    img = cv2.imread(str(p))
    from hiro.vision.hif import is_finals_strip as real_strip

    s = _core(monkeypatch, {"participants": None})  # 场次读数另有测试；这里只验名次条判断走真帧
    import hiro.produce.hif as hif

    monkeypatch.setattr(hif, "device", NS(screenshot=lambda: img))
    monkeypatch.setattr("hiro.vision.hif.is_finals_strip", real_strip)
    assert s._battle_label(NS()).startswith(label)
    assert s.scenario == scenario
