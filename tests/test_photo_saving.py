"""N163（12-03 Windows リーリヤ WNWW 续跑 job 732f）：选回忆照片页点完「次へ」后游戏转圈「保存中」，画面还是选照片页，
结算收尾每 0.5 秒点一次「次へ」（约 30 次），直到通信エラー盖上来。现在：看到「保存中」就等，转完再接着点。"""

import os
from pathlib import Path
from typing import cast

from hiro.runtime import finish, nav, photo_pick
from hiro.vision.ocr import Box, Text

import pytest
from test_opening import HOME, FakeDevice, frame, rig  # 同目录（pytest 把测试目录放进 sys.path）


def T(text, x, y):
    return Text(text, Box(x - 20, y - 10, x + 20, y + 10))


PAGE = [T("メモリーにするフォトを選んでください", 360, 445), T("次へ", 360, 1157)]
SAVING = PAGE + [T("保存中", 360, 733)]


def test_is_saving():
    assert photo_pick.is_saving(["メモリーにするフォトを選んでください", "保存中"])
    assert photo_pick.is_saving(["保存中…"])
    assert not photo_pick.is_saving(["メモリーにするフォトを選んでください", "次へ"])
    assert not photo_pick.is_saving(["このフォトをアルバムに保存"])  # 照片上方的按钮不是转圈


def _saving_then_page(monkeypatch, n_saving):
    """前 n 帧在转圈，之后是能点的选照片页；只有在能点的页上点「次へ」才回首页（转圈时点了不换页，和实机一样）。"""
    saving, page = frame({}, SAVING), frame({}, PAGE)
    box = {}
    rt, _ = rig(monkeypatch, [saving] * n_saving + [page],
                on_tap=lambda taps: [frame(HOME)] if box["rt"].screen.frame is page else None)  # fmt: skip
    box["rt"] = rt
    return rt


def test_finish_waits_while_saving(monkeypatch):
    """保存中的帧一下都不点；转圈结束（回到能点的选照片页）再点「次へ」。"""
    rt = _saving_then_page(monkeypatch, 4)
    assert finish.finish_produce_end(rt) is True
    assert cast(FakeDevice, rt.raw_device).taps == [(360, 1157)]


def test_goto_home_waits_while_saving(monkeypatch):
    rt = _saving_then_page(monkeypatch, 3)
    nav.goto_home(rt)
    assert cast(FakeDevice, rt.raw_device).taps == [(360, 1157)]


def test_saving_on_real_frame():
    """实机帧：Windows 12-03 01:53:28 选照片页上的「保存中」转圈（同时右下角 CONNECTING）。"""
    from hiro.runtime.frame import Frame

    import cv2

    path = (
        Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures"))
        / "pages"
        / "photo-saving-win-20261203.jpg"
    )
    if not path.exists():
        pytest.skip("需要实机截图 pages/photo-saving-win-20261203.jpg")
    f = Frame(cv2.imread(str(path)), 0.0)
    texts = [t.text.replace(" ", "") for t in f.texts]
    assert photo_pick.is_photo_page(texts) and photo_pick.is_saving(texts)
