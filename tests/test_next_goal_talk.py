"""N135 / N140（12-01 随机偶像探索）：初的「NEXT 目标」对话演出（NEXT / ダンス450以上 / 弱点克服 + 特定のPドリンクを選択して獲得 + 偶像台词）
判 unknown，「選択」「獲得」挡住连点，5 次都靠 LLM 兜底点空白。认出后点台词框推进。"""

import os
from pathlib import Path
from types import SimpleNamespace as NS

from hiro.runtime import scenes
from hiro.vision.ocr import Box, Text

import pytest

FIX = Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures")) / "pages"


def T(text, x, y):
    return Text(text, Box(x - 40, y - 12, x + 40, y + 12))


def _rt():
    taps, now = [], [0.0]
    return NS(device=NS(tap=lambda x, y: taps.append((x, y))), clock=lambda: now[0]), taps, now


def test_taps_talk_box():
    rt, taps, _ = _rt()
    f = NS(texts=[T("NEXT", 120, 518), T("ダンス450以上", 180, 563), T("弱点克服", 120, 605),
                  T("特定のPドリンクを選択して獲得", 300, 702), T("手毬", 90, 928), T("……はい。", 200, 995)])  # fmt: skip
    assert scenes.next_goal_talk(rt, f) and taps == [scenes.NEXT_GOAL_TALK_TAP]
    assert scenes.next_goal_talk(rt, f) and len(taps) == 1  # 刚点过：不连点


def test_other_pages_untouched():
    rt, taps, _ = _rt()
    assert not scenes.next_goal_talk(rt, NS(texts=[T("NEXT", 120, 518), T("ガシャ", 360, 900)]))
    assert not scenes.next_goal_talk(
        rt, NS(texts=[T("NEXT", 120, 518), T("ボーカル450以上", 180, 563), T("キャンセル", 200, 1160)])
    )
    assert taps == []


@pytest.mark.parametrize(
    "name",
    [
        "next-goal-commu-temari-mac-20261201.jpg",
        "next-goal-commu-saki-mac-20261201.jpg",
        "next-goal-commu-temari-20261206.png",
    ],
)
def test_real_frames(name):
    """实机两帧（Mac 12-01，手毬 / 咲季，LLM 兜底那一帧）：认得出、点台词框。"""
    from hiro.runtime.frame import Frame

    import cv2

    p = FIX / name
    if not p.exists():
        pytest.skip(f"没有 {name}")
    rt, taps, _ = _rt()
    assert scenes.next_goal_talk(rt, Frame(cv2.imread(str(p)), 0.0)) and taps == [scenes.NEXT_GOAL_TALK_TAP]


def test_advance_taps_next_goal_when_classified_as_commu(monkeypatch):
    """N230（12-06 Mac）：NEXT 目标对话判成 commu（KAA 模板）时也点台词框；原来只认 unknown，
    提示条「スキルカードを選択して強化」挡住连点，180 s 停机。"""
    from hiro.runtime import play

    import numpy as np

    rt, taps, _ = _rt()
    rt.screen = NS(shot=lambda: NS(img=np.zeros((1280, 720, 3), np.uint8)))
    texts = [T("NEXT", 120, 518), T("ボーカル1000以上", 180, 563), T("限界突破", 120, 605),
             T("スキルカードを選択して強化", 300, 702), T("手毬", 90, 928), T("もちろんです。", 200, 995)]  # fmt: skip
    f = NS(img=np.zeros((1280, 720, 3), np.uint8), texts=texts, t=0.0)
    assert play.advance(rt, f, NS(name="commu", fields={})) is True and taps == [scenes.NEXT_GOAL_TALK_TAP]
