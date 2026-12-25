"""本战「開始確認」：SIMD 把星数和右边红色星形徽章里的「7」读成一串（701 → 7017、759 → 7597、708 → 7087），
把相邻几项属性值连成一个框（「18281011」、整行「21451698731」）。按徽章截框重读、按属性图标切开再读。"""

import os
from pathlib import Path

from hiro.vision import pages

import cv2
import numpy as np
import pytest

ROOT = Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures"))


@pytest.mark.parametrize(
    ("rel", "star", "params"),
    [
        ("dmm/start-confirm-dmm1.png", 701, {"Vo": 1459, "Da": 2336, "Vi": 865}),
        ("finals/start-confirm-540.png", 759, {"Vo": 1697, "Da": 1936, "Vi": 815}),
        ("start-confirm-q16.png", 777, {"Vo": 1670, "Da": 1828, "Vi": 1011}),
        ("pages/finals-start-confirm-boost-dmm-20261208.jpg", 708, {"Vo": 2145, "Da": 1698, "Vi": 731}),
    ],
)
def test_finals_start_star_and_params_real_frames(rel, star, params):
    """四张实机帧：SIMD / Vision / RapidOCR 都应读出同样的星数和三属性。"""
    p = ROOT / rel
    if not p.exists():
        pytest.skip(f"需要实机截图 {rel}")
    img = cv2.resize(cv2.imread(str(p)), (720, 1280))
    m = pages.read_finals_start(pages._texts(img), img)["selected_memory"]
    assert (m["star"], m["params"]) == (star, params)


def _strip(*blocks):
    """灰底；blocks = (x1, x2, BGR) 的竖条，高 34（y 0–34）。"""
    img = np.full((40, 720, 3), 90, np.uint8)
    for x1, x2, bgr in blocks:
        img[0:34, x1:x2] = bgr
    return img


def test_star_cut_badge_stops_before_red_badge():
    """框 (481, 0, 595, 34) 右半边 x 557 起是红色徽章：截到 555，左缘不早于星数起点 484。"""
    img = _strip((557, 590, (40, 40, 230)))
    assert pages._star_cut_badge(img, (449, 0, 595, 34)) == (pages.START_STAR_X0, 0, 555, 34)


def test_star_cut_badge_left_half_icon_ignored():
    """左半边的橙色圆形图标不算徽章（只看框的右半边）；没有徽章原样返回。"""
    img = _strip((450, 480, (40, 140, 250)))
    assert pages._star_cut_badge(img, (449, 0, 595, 34)) == (449, 0, 595, 34)


def test_icon_runs_finds_each_attr_icon():
    img = _strip((465, 495, (180, 80, 230)), (590, 620, (40, 160, 250)), (530, 533, (40, 160, 250)))
    assert pages.icon_runs(img, (456, 0, 700, 34)) == [(465, 494), (590, 619)]  # 3 列宽的零星彩色不算图标


def test_split_param_row_reads_each_segment(monkeypatch):
    """合框按图标切成两段、各读一次：段的位置决定先后。"""
    from hiro.vision import ocr as ocr_mod

    img = _strip((465, 495, (180, 80, 230)), (590, 620, (40, 160, 250)))
    reads = {(495, 590): "1828", (620, 700): "1011"}

    def fake(crop, *a, **k):
        w = crop.shape[1]
        return [(t, None) for (a_, b_), t in reads.items() if b_ - a_ == w]

    monkeypatch.setattr(ocr_mod, "ocr", fake)
    assert [v for _, v in pages._split_param_row(img, (456, 0, 700, 34))] == [1828, 1011]
