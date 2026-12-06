"""N212（#362 后续，d23553b 审查建议）：偶像一览的判据改成像素（底部「決定」橙色大按钮 + 上半屏白色信息面板），零 OCR，每次点击前核。
「決定」字样太通用：确认框 / 支援卡或回忆选择页 / 偶像之路「メイン決定」都有；退到详情页时卡头照样读得出，原来的「读不到卡头才核」走不到。
阈值按 12-04 全量 1221 帧（私有 fixtures + hiro-ocr-dataset）标定：一览帧橙色 0.936–0.937、白色 0.82–0.85；
白色也过线的非一览帧（221 张）橙色最高 0.729，橙色阈值取中间 0.83。"""

from pathlib import Path

from hiro.produce import idol_scan as m
from tests.test_idol_scan import head

import pytest

FIX = Path(__file__).parent / "fixtures"


def _img(rel):
    import cv2

    p = FIX / rel
    if not p.exists():
        pytest.skip(f"需要实机截图 tests/fixtures/{rel}")
    return cv2.imread(str(p))


@pytest.mark.parametrize("rel", [
    "pages/idol-overview-jsna-3-006-row2.jpg",
    "idol_scan/list-top-acct3-20261204.jpg", "idol_scan/list-tap1-acct3-20261204.jpg",
    "idol_scan/list-tap2-acct3-20261204.jpg", "idol_scan/list-tap3-acct3-20261204.jpg",
    "idol_scan/list-scrolled1-acct3-20261204.jpg", "idol_scan/list-scrolled7-acct3-20261204.jpg",
    "idol_scan/list-scrolled7-tap-acct3-20261204.jpg",
])  # fmt: skip
def test_on_idol_list_true(rel):
    assert m.on_idol_list(_img(rel))


@pytest.mark.parametrize("rel", [
    "home/home-now.png", "idol_scan/neg-home-acct3-20261204.jpg", "idol_scan/neg-idol-page-acct3-20261204.jpg",
    "idol_scan/neg-idol-detail-acct3-20261204.jpg", "idol_scan/neg-after-back-acct3-20261204.jpg",
    "pages/dialog-consult_end.jpg", "support/list-01.png", "memory/picker-p2.jpg", "tower/pages/07_memory_select.png",
    "tower/pages/29_formation_cleared.png", "special_guidance/q10-card-selected.jpg", "pages/select-card-osusume-g1.png",
])  # fmt: skip
def test_on_idol_list_false(rel):
    assert not m.on_idol_list(_img(rel))


def test_on_idol_list_none_is_false():
    assert not m.on_idol_list(None)


def test_scan_checks_before_every_tap():
    """离开一览后第一下就不点：每次点击前核（原来要点出去、读不到卡头才核）。"""
    taps = []
    states = iter([True, False])
    with pytest.raises(m.ListLost) as e:
        m.scan(lambda: None, lambda x, y: taps.append((x, y)), lambda *a: None, lambda img: [], sleep=lambda s: None,
               on_list=lambda img: next(states))  # fmt: skip
    assert len(taps) == 1 and "停下" not in str(e.value)


def test_scan_checks_before_swipe():
    """N214：滑动前也核——离开一览时不滑（_moved 判不动会当「到底」再盲点 BACK）。"""
    swipes, taps = [], []
    n = {"checks": 0}

    def on_list(img):
        n["checks"] += 1
        return n["checks"] <= len(m.ROW_Y) * len(m.COL_X)  # 第一屏的点击前都在一览，之后离开

    ocr = lambda img: head("A卡", "有村麻央")  # noqa: E731
    with pytest.raises(m.ListLost):
        m.scan(lambda: None, lambda x, y: taps.append((x, y)), lambda *a: swipes.append(a), ocr, sleep=lambda s: None,
               on_list=on_list)  # fmt: skip
    assert swipes == [] and m.BACK not in taps


def test_scan_checks_before_retry_swipe():
    """N214：滑完列表「没动」要再滑之前也核；第一次滑完就离开一览时，不再往别的页面上滑。"""
    import numpy as np

    swipes, taps = [], []
    with pytest.raises(m.ListLost):
        m.scan(lambda: np.zeros((1280, 720, 3), np.uint8), lambda x, y: taps.append((x, y)),
               lambda *a: swipes.append(a), lambda img: head("A卡", "有村麻央"), sleep=lambda s: None,
               on_list=lambda img: not swipes)  # fmt: skip
    assert len(swipes) == 1 and m.BACK not in taps
