"""N131（12-01 Mac 探索，花海咲季）：开局第 3 步后弹「通信エラー」，点「閉じる」后游戏留在开局第 2 步（サポート選択），
程序按日切换走 recover_to_home，只会点上方空白，4 分钟后「日切换后没回到首页」停机。不在标题页时点回首页按钮。"""

from pathlib import Path

from hiro.loop import date_change

import pytest

STEP2 = ["2.サポート選択", "花海 咲季", "サポートカード編成 18", "レンタルのみ", "次へ", "育成情報", "編成詳細"]


def _boxes(texts):
    return [(t, 0.9, (100, 200 + 60 * i, 600, 240 + 60 * i)) for i, t in enumerate(texts)]


def test_taps_home_button_on_opening_page():
    clicks, home = [], iter([False, True])
    ok = date_change.recover_to_home(lambda: object(), lambda x, y: clicks.append((x, y)), lambda img: _boxes(STEP2),
                                     lambda img: next(home), clock=lambda: 0.0, sleep=lambda s: None,
                                     home_button=lambda img: (72, 1213))  # fmt: skip
    assert ok and clicks == [(72, 1213)]


def test_without_home_button_falls_back_as_before(monkeypatch):
    monkeypatch.setattr(date_change, "_safe_step", lambda *a: False)
    clicks, home = [], iter([False, True])
    date_change.recover_to_home(lambda: object(), lambda x, y: clicks.append((x, y)), lambda img: _boxes(STEP2),
                                lambda img: next(home), clock=lambda: 0.0, sleep=lambda s: None,
                                home_button=lambda img: None)  # fmt: skip
    assert clicks == [date_change.BLANK_TAP]


def test_real_step2_frame_has_home_button():
    """实机帧（Mac 12-01，通信错误后留在开局第 2 步）：认得出左下 ⌂。"""
    from hiro.runtime import nav
    from hiro.runtime.frame import Frame

    import cv2

    p = Path(__file__).with_name("fixtures") / "opening" / "step2-after-comm-error-mac-20261201.jpg"
    if not p.exists():
        pytest.skip(f"没有 {p.name}")
    m = nav.home_button(Frame(cv2.imread(str(p)), 0.0))
    assert m is not None and m.center[0] < 200 and m.center[1] > 1100
