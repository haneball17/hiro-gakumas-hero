"""饮料满不要新饮料（drink_swap.skip_incoming，替代 KAA _check_pdrink_max）和轮间结束兜底（interval_exit.end_interval，替代
KAA HifRoundIntervalContext.end）。模板和设备打桩：每帧是「能看到的模板名 → 中心点」。勾选框判据和 KAA 彩色匹配的对照：
tests/fixtures 16 帧饮料满页 0 差异。"""

from types import SimpleNamespace as NS

from hiro.produce import drink_swap, interval_exit
from hiro.vision import ui_templates as ut
from hiro.vision.ocr import Box


def _rig(monkeypatch, module, frames, on_tap):
    taps, cur = [], {"f": frames[0]}

    def m(name, f):
        return NS(rect=Box(*(p := f[name]), p[0] + 1, p[1] + 1)) if name in f else None

    def tpl(name):
        return NS(find=lambda img, **k: m(name, img), exists=lambda img, **k: m(name, img) is not None,
                  find_all=lambda img, **k: [x for x in [m(name, img)] if x])  # fmt: skip

    def click(x, y):
        taps.append((x, y))
        if (nxt := on_tap(len(taps))) is not None:  # 空帧 {} 也算换页
            cur["f"] = nxt

    monkeypatch.setattr(module, "device", NS(screenshot=lambda: cur["f"], click=click))
    monkeypatch.setattr("hiro.produce.ops.ocr_boxes", lambda img: [])  # 打桩帧不是图：OCR 读不到「手持ち」，按模板认页
    monkeypatch.setattr(ut, "tpl", tpl)
    if hasattr(module, "tpl"):
        monkeypatch.setattr(module, "tpl", tpl)
    return taps


def test_skip_incoming_checks_box_then_leaves(monkeypatch):
    dim = {"InProduce.TextPDrinkMax": (360, 300), "Common.CheckboxUnchecked": (250, 1000)}
    lit = {"InProduce.TextPDrinkMax": (360, 300), "lit": (500, 1160)}
    taps = _rig(monkeypatch, drink_swap, [dim], lambda n: lit if n == 1 else {})
    monkeypatch.setattr(ut, "checkbox_checked", lambda img, m: False)
    monkeypatch.setattr(
        ut, "find_enabled", lambda name, img: NS(rect=Box(500, 1160, 501, 1161)) if "lit" in img else None
    )
    assert drink_swap.skip_incoming(sleep_s=lambda s: None) is True
    assert taps == [(250, 1000), (500, 1160)]  # 先勾没勾的框，再点亮了的「離れる」


def test_skip_incoming_not_on_page(monkeypatch):
    taps = _rig(monkeypatch, drink_swap, [{}], lambda n: None)
    assert drink_swap.skip_incoming(sleep_s=lambda s: None) is False and taps == []


def test_end_interval_confirms_then_leaves(monkeypatch):
    seq = [{"InProduce.HifInterval.Title": (100, 100), "InProduce.HifInterval.ButtonEnd": (600, 1180)},
           {"InProduce.HifIntervalConfirm.Title": (360, 500), "InProduce.HifIntervalConfirm.ButtonConfirm": (500, 1100)}, {}]  # fmt: skip
    taps = _rig(monkeypatch, interval_exit, seq, lambda n: seq[n])
    monkeypatch.setattr(interval_exit, "sleep", lambda s: None)
    assert interval_exit.end_interval() is True and taps == [(600, 1180), (500, 1100)]


def test_end_interval_times_out(monkeypatch):
    t = {"now": 0.0}
    taps = _rig(monkeypatch, interval_exit, [{"InProduce.HifInterval.Title": (100, 100)}], lambda n: None)
    monkeypatch.setattr(interval_exit, "sleep", lambda s: t.__setitem__("now", t["now"] + s))
    assert interval_exit.end_interval(timeout=3, clock=lambda: t["now"]) is False
    assert set(taps) == {interval_exit.BLANK_TAP}


def _real(name):
    import os
    from pathlib import Path

    import cv2
    import pytest

    path = Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures")) / "pages" / name
    if not path.exists():
        pytest.skip(f"需要实机截图 pages/{name}")
    return cv2.resize(cv2.imread(str(path)), (720, 1280))


def test_skip_incoming_taps_keep_when_held_all_checked(monkeypatch):
    """Mac h8 #1724：没有「離れる」，持有两瓶都勾着、「残す」亮着、「あと0個選択」：点「残す」= 留持有、不收新饮料。"""
    img = _real("pdrink-max-keep-lit-h8.jpg")
    taps = []
    monkeypatch.setattr(drink_swap, "device", NS(screenshot=lambda: img, click=lambda x, y: taps.append((x, y))))
    assert drink_swap.skip_incoming(sleep_s=lambda s: None) is True
    assert len(taps) == 1 and abs(taps[0][1] - 1160) < 15 and 250 < taps[0][0] < 420


def test_skip_incoming_when_reward_skip_already_open(monkeypatch):
    """Mac h8 #1726 / h9：点完「残す」后「報酬スキップ」已经弹出，处理器又被叫了一遍：当作已点过返回 True，不再点（原来 3 次找不到「離れる」停机）。"""
    img = _real("reward-skip-confirm-h9.png")
    taps = []
    monkeypatch.setattr(drink_swap, "device", NS(screenshot=lambda: img, click=lambda x, y: taps.append((x, y))))
    assert drink_swap.skip_incoming(sleep_s=lambda s: None) is True and taps == []


def test_end_interval_hands_back_on_forced_title_dialog(monkeypatch):
    """N343：轮间结束兜底遇到日期切换 / 数据更新框（「タイトルへ」）：原来认不出，点空白 30 s 后返回 False，调用方停机。
    现在立刻交回主循环（中断层点タイトルへ 回首页续跑），一下都不点；同 N342 考试循环。"""
    from hiro.loop.errors import HandBack

    import pytest

    frame = {"InProduce.HifInterval.Title": (100, 100), "InProduce.HifInterval.ButtonEnd": (600, 1180), "forced": True}
    taps = _rig(monkeypatch, interval_exit, [frame], lambda n: None)
    monkeypatch.setattr(interval_exit, "sleep", lambda s: None)
    monkeypatch.setattr(interval_exit, "_forced_title", lambda img: "forced" in img)
    with pytest.raises(HandBack) as e:
        interval_exit.end_interval()
    assert e.value.kind == "forced_title"
    assert taps == []


def test_forced_title_needs_dialog_header(monkeypatch):
    """没有弹窗标题条不读字（每拍都判，像素先挡掉）；标题含「データ更新」「日付変更」才算；不是截图（测试替身）不判。"""
    from hiro.vision import pages

    import numpy as np

    img = np.zeros((1280, 720, 3), np.uint8)
    monkeypatch.setattr(pages, "dialog_header", lambda img: None)
    monkeypatch.setattr(pages, "read_dialog", lambda img: (_ for _ in ()).throw(AssertionError("没有标题条时不该读字")))
    assert not interval_exit._forced_title(img)
    monkeypatch.setattr(pages, "dialog_header", lambda img: (942, 1005))
    for title, want in (("データ更新", True), ("日付変更", True), ("インターバル終了確認", False)):
        monkeypatch.setattr(pages, "read_dialog", lambda img, t=title: {"kind": "other", "title": t})
        assert interval_exit._forced_title(img) is want
    assert not interval_exit._forced_title({"InProduce.HifInterval.Title": (1, 1)})
