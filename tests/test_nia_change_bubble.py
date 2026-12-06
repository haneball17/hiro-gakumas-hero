"""N220（12-04 Mac 账号 3 N.I.A PRO，0.1.3-rc.1）：自主レッスン后 P 道具 / 支援卡把技能卡换掉，弹出「目線の基本をテレビ出演にチェンジしました」
气泡页（中间是新卡和「戻す」按钮）。N.I.A 采样的底部气泡词表里没有「チェンジしまし」，空白处连点又因为画面上有「チェンジ」（禁点词）不点，
16 秒后停下交人。实测点一下就进到「スキルカードチェンジ時」的加成展示页。"""

from pathlib import Path
from types import SimpleNamespace as NS

import pytest

FIX = Path(__file__).parent / "fixtures" / "nia"


def test_change_bubble_tapped_by_nia_bubble():
    from hiro.runtime import nia_sample as ns
    from hiro.runtime.frame import Frame

    import cv2

    p = FIX / "change-bubble-terebi-mac-20261204.jpg"
    if not p.exists():
        pytest.skip("需要实机截图 tests/fixtures/nia/change-bubble-terebi-mac-20261204.jpg")
    taps = []
    rt = NS(device=NS(tap=lambda x, y: taps.append((x, y))))
    assert ns._nia_bubble(rt, Frame(cv2.imread(str(p)), 0.0))
    assert taps == [ns.CHANGE_BUBBLE_TAP]
