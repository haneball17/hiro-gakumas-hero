"""N349（N348 的 LLM 兜底分布第 3 类）：初 / N.I.A 考前说明页（審査基準 / 合格条件 / 三属性 >> 倍率 /「タップして次へ」），
底部提示字压在衣装上读不到，只能走 N236 的两帧路径（read_briefing_loose：三项倍率都读到、连着两帧一样）。
可倍率后面的「%」被读成「“」（「1070“」「766“」），倍率列的正则只认「%」或行尾，那一项给 None，
两条路径都不认，判 unknown，主循环空等后交 LLM（12-06 DMM 20:04、12-07 Mac 03:15 各一次，LLM 都回 tap_blank）。"""

import os
from pathlib import Path

from hiro.vision import pages
from hiro.vision.classify import classify
from hiro.vision.nia import read_briefing_loose
from hiro.vision.ocr import screen_texts

import cv2
import numpy as np
import pytest

FIX = Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures")) / "pages"


def _brief(pct_text, monkeypatch):
    # ddddocr 复核（_brief_pct）要真截图；这里只看倍率框有没有交给复核：复核原样返回 OCR 的数字
    monkeypatch.setattr(pages, "_brief_pct", lambda img, digits, b: int(digits))
    boxes = [("審査基準", (120, 705, 240, 735)), ("合格条件", (390, 705, 500, 735))]
    boxes += [("602", (115, 925, 190, 965)), (pct_text, (300, 920, 420, 970))]
    return pages.read_exam_briefing(np.zeros((1280, 720, 3), np.uint8), boxes)


@pytest.mark.synthetic
@pytest.mark.parametrize("text", ["1070“", "766”", '733"'])
def test_percent_read_as_quote_still_read(text, monkeypatch):
    assert _brief(text, monkeypatch)["multiplier_pct"]["Vo"] == int(text[:-1])


@pytest.mark.synthetic
def test_percent_and_bare_digits_unchanged(monkeypatch):
    assert _brief("1413%", monkeypatch)["multiplier_pct"]["Vo"] == 1413
    assert _brief("1413", monkeypatch)["multiplier_pct"]["Vo"] == 1413


@pytest.mark.synthetic
def test_other_trailing_char_not_taken(monkeypatch):
    """「%」以外的字照旧不认（「1070少」这种粘了别的字的，不当倍率）。"""
    assert _brief("1070少", monkeypatch)["multiplier_pct"]["Vo"] is None


@pytest.mark.parametrize(
    ("name", "want"),
    [
        ("briefing-pct-quote-dmm-20261206.jpg", {"Vo": 766, "Da": 1112, "Vi": 1188}),
        ("briefing-pct-quote-mba-20261207.jpg", {"Vo": 733, "Da": 859, "Vi": 1070}),
    ],
)
def test_real_frame_briefing_recognized(name, want):
    """实机帧（兜底留档）真跑 OCR：倍率三项读全，read_briefing_loose 认成考前说明页。"""
    path = FIX / name
    if not path.exists():
        pytest.skip(f"需要实机截图 pages/{name}")
    img = cv2.imread(str(path))
    assert classify(img).name == "unknown"  # 全局判页认不出，靠采样器的说明页兜底
    brief = read_briefing_loose(screen_texts(img), img)
    assert brief is not None and brief["multiplier_pct"] == want
