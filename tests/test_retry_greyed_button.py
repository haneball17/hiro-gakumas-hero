"""N308 补充：结算页「再挑戦」按钮变灰（这一局的再挑戦次数用完）时不点、不等 15s 确认框。"""

from pathlib import Path
from types import SimpleNamespace as NS

import hiro.produce.hif as hif
from hiro.produce.hif import HifCore, retry_button_greyed
from hiro.vision.ocr import Box, Text

import numpy as np
import pytest

FX = Path(__file__).parent / "fixtures"
BTN = Box(93, 1120, 167, 1148)  # 结算页「再挑戦」文字框（720x1280）


def _frame(bgr):
    img = np.zeros((1280, 720, 3), np.uint8)
    img[1100:1165, 25:210] = bgr
    img[1124:1144, 100:160] = (90, 90, 90)  # 文字
    return img


def test_synthetic_white_and_grey():
    assert not retry_button_greyed(_frame((250, 250, 250)), BTN)
    assert retry_button_greyed(_frame((175, 175, 175)), BTN)
    assert not retry_button_greyed(_frame((20, 20, 20)), BTN)  # 全暗（转场）：判不准，当不灰
    assert not retry_button_greyed(None, BTN)


NORMAL = [  # 实机帧（私有 fixtures）：按钮正常
    "pages/hajime-exam-result.jpg", "pages/hajime-exam-fail-6th-hidden.jpg", "finals/final-result.jpg",
    "finals/round1-result.jpg", "hif_hud/result-02416.jpg", "hif_hud/result-pass-retry3-142118-00038.jpg",
    "dmm/maindmm1m-20261110-205150-r3-00178.jpg", "tower/pages/60_failed_ranking.png",
]  # fmt: skip


@pytest.mark.parametrize("name", NORMAL)
def test_real_normal_buttons(name):
    import cv2

    f = FX / name
    if not f.exists():
        pytest.skip("私有实机帧不在")
    rect = Box(93, 1147, 167, 1175) if name.startswith("tower/") else BTN
    assert not retry_button_greyed(cv2.imread(str(f)), rect)


def test_real_greyed_button():
    import cv2

    f = FX / "pages" / "hajime-retry-greyed-d634.jpg"  # 12-10 第 75 张初 LEGEND：期末第 3 次，按钮灰
    if not f.exists():
        pytest.skip("私有实机帧不在")
    assert retry_button_greyed(cv2.imread(str(f)), BTN)


def test_click_retry_skips_greyed_button(monkeypatch):
    # 固定上限 3：环境里的 HIRO_RETRY_MAX 若更小，_retries_so_far=2 时会先按「次数到顶」返回，走不到灰按钮这一支（#546 CodeRabbit）
    monkeypatch.setenv("HIRO_RETRY_MAX", "3")
    clicks, notes = [], []
    monkeypatch.setattr(
        hif, "device", NS(click=lambda *r: clicks.append(r), screenshot=lambda: _frame((175, 175, 175)))
    )
    monkeypatch.setattr(hif, "sleep", lambda s: pytest.fail("灰按钮不该等确认框"))
    st = HifCore.__new__(HifCore)
    st._retries_so_far = lambda label: 2
    st.s = NS(note=notes.append)
    assert st._click_retry("hajime-final", Text("再挑戦", BTN), [Text("再挑戦", BTN)]) is None
    assert clicks == [] and any("灰" in n for n in notes)
