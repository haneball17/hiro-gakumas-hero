"""mainz4（11-18 14:04）：本战轮间买完、强化完还剩 10P，点「終了」后弹「インターバル終了確認」（使用できるPポイントが残っています
インターバルを終了して本戦へ進みますか？），执行器在等轮间主画面、主循环判成 DIALOG 没有处理器，247 秒后停机。
这个框只在我们自己点了「終了」后出现（决策已定结束轮间），中断层点「本戦へ」。"""

from hiro.runtime import interrupts
from hiro.runtime.frame import Frame

import pytest
from test_runtime import frame as fake_frame
from test_runtime import runtime


def _real(name):
    import cv2

    p = __import__("pathlib").Path(__file__).with_name("fixtures") / "pages" / name
    if not p.exists():
        pytest.skip(f"需要实机截图 pages/{name}")
    return cv2.imread(str(p))


def test_interval_end_confirm_dialog_kind():
    from hiro.vision.pages import read_dialog

    d = read_dialog(_real("mainz4-interval-end-confirm.jpg"))
    assert d is not None and d.get("kind") == "interval_end"


def test_interval_end_confirm_taps_honsen():
    rt, _ = runtime([fake_frame()])
    assert "インターバル終了" in interrupts.check(Frame(_real("mainz4-interval-end-confirm.jpg"), 0.0), rt)
    ((x, y),) = rt.raw_device.taps
    assert x > 400 and abs(y - 1160) < 20  # 右下「本戦へ」，不是左下キャンセル


def test_interval_end_confirm_waits_after_tap():
    rt, _ = runtime([fake_frame()])
    f = fake_frame(texts=[], dialog={"kind": "interval_end"})
    assert "本戦へ" in interrupts.interval_end_confirm(f, rt)
    assert "等框关" in interrupts.interval_end_confirm(f, rt)  # 刚点过：不连点
    assert len(rt.raw_device.taps) == 1


def _fake_dialog(monkeypatch, band, short, tall):
    """标题条 band 被切成半截：贴边裁（高 h+8）读出 short，往上多裁一截（高 h+44）读出 tall；正文读空。
    不靠截图和 OCR 引擎，CI 上也跑。"""
    from hiro.vision import ocr as ocr_mod
    from hiro.vision import pages

    import numpy as np

    y1, y2 = band
    reads = {y2 - y1 + 8: short, y2 - y1 + 4 + pages.TITLE_RETRY_UP: tall}
    monkeypatch.setattr(pages, "_header_bands", lambda img: [band])
    monkeypatch.setattr(pages, "_title_white", lambda img, a, b: True)
    monkeypatch.setattr(ocr_mod, "ocr", lambda crop, *a, **k: [(t, None) for t in [reads.get(crop.shape[0], "")] if t])
    return pages.read_dialog(np.zeros((1280, 720, 3), np.uint8))


@pytest.mark.parametrize(
    "short,tall,kind",
    [
        ("1ノターパル終了確認", "インターバル終了確認", "interval_end"),  # SIMD 读半截字给的乱码（45d4946d 实测）
        ("Xキ力一个書描送唯読", "スキルカード再抽選確認", "reroll_confirm"),
        ("", "インターバル終了確認", "interval_end"),  # Vision / RapidOCR：半截字读空
    ],
)
def test_half_title_garbage_retries_taller_crop(monkeypatch, short, tall, kind):
    """「インターバル終了確認」「スキルカード再抽選確認」的标题条被大号白字切成两段、只认出下半截：
    原来只在读空时往上多裁重读，SIMD 读出乱码就不重读，kind=other、标题对不上，实机卡在框上。"""
    d = _fake_dialog(monkeypatch, (787, 816), short, tall)
    assert d["kind"] == kind and d["title"] == tall


def test_half_title_retry_keeps_first_read_when_retry_unknown(monkeypatch):
    """重读也认不出关键字：保留贴边那次的原文（不拿多裁进来的上层内容覆盖）。"""
    d = _fake_dialog(monkeypatch, (787, 816), "なにかの確認", "上の行なにかの確認")
    assert d["kind"] == "other" and d["title"] == "なにかの確認"


def test_full_height_title_not_retried(monkeypatch):
    """标题条够高（不是半截）就不重读：认不出照旧 other。"""
    d = _fake_dialog(monkeypatch, (635, 695), "なにかの確認", "インターバル終了確認")
    assert d["kind"] == "other" and d["title"] == "なにかの確認"
