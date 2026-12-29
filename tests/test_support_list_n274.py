"""N274（12-07 Windows capture_scan）：最上一行卡片顶在分页栏下缘往下 10 px 内（y=558）也被白色底带盖住一截，
插画顶有人物头部的 3-0033 只有 0.56，记成 unknown；它在上一屏（中间那行）已经认出——每次扫描都多一条假 unknown。
帧：tests/fixtures/support/list-win-n274-f01{0,1}.png（Windows DMM 720x1280，私有 fixtures）。"""

import importlib.util
from pathlib import Path

import pytest

FIX = Path(__file__).with_name("fixtures") / "support"


def _read(name):
    cv2 = pytest.importorskip("cv2")
    p = FIX / f"list-win-n274-{name}.png"
    if not p.is_file():
        pytest.skip(f"需要实机截图 {p}")
    from hiro.vision.support_screens import read_support_list

    r = read_support_list(cv2.imread(str(p)))
    assert r is not None
    return r


def test_row_just_under_pager_is_partial():
    top = [c for c in _read("f011")["cards"] if c["row_y"] < 565]
    assert top and all(c["partial"] and c["support_card_id"] is None for c in top)


def test_two_screens_no_duplicate_unknown():
    p = Path(__file__).resolve().parents[1] / "tools" / "support_inventory.py"
    spec = importlib.util.spec_from_file_location("support_inventory_n274", p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    inv = m.aggregate_list([_read("f010"), _read("f011")])
    assert "s_card-3-0033" in inv["cards"] and inv["unknown"] == []
