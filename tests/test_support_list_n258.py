"""N258（12-07 Mac）：支援卡「選択」列表扫描每次结果不一样。

- 第 1 / 3 列最底一行的等级、突破压在底部白按钮（編成詳細 / 筛选 / 排序）上沿，白按钮被当成亮的突破标记（读成 4 凸）
  → 这种格 covered=True，等级 / 突破给 None，由别的屏补。
- 卡右上「編成中」标记盖住插画上半，素材库匹配掉到 0.5 左右认不出 → 带标记的格匹配时抹掉右上角再比。
帧：tests/fixtures/support/list-mac-n258-f*.png（Mac PlayCover 720x1280，私有 fixtures）。
"""

import importlib.util
from pathlib import Path

import pytest

FIX = Path(__file__).with_name("fixtures") / "support"


def _img(name):
    cv2 = pytest.importorskip("cv2")
    p = FIX / f"list-mac-n258-{name}.png"
    if not p.is_file():
        pytest.skip(f"需要实机截图 {p}")
    return cv2.imread(str(p))


def _read(name):
    from hiro.vision.support_screens import read_support_list

    r = read_support_list(_img(name))
    assert r is not None
    return [c for c in r["cards"] if not c["partial"]]


def _by_id(cards):
    return {c["support_card_id"]: c for c in cards if c["support_card_id"]}


def test_bottom_row_under_buttons_not_read_as_breaks():
    """f021：1-0008（第 1 列最底一行，压在編成詳細上）原来读成 4 凸；f022 它在第一行，真值 0 凸。"""
    low = _by_id(_read("f021"))["s_card-1-0008"]
    assert low["covered"] and low["breaks"] is None and low["level"] is None
    top = _by_id(_read("f022"))["s_card-1-0008"]
    assert not top["covered"] and top["breaks"] == 0 and top["level"] == 1


def test_bottom_row_middle_column_still_read():
    """第 2 列下面没有按钮：f021 最底一行中间的 1-0007 照常读。"""
    mid = _by_id(_read("f021"))["s_card-1-0007"]
    assert not mid["covered"] and (mid["level"], mid["breaks"]) == (1, 0)


def test_covered_bottom_row_first_column_f022():
    """f022：1-0004 在第 1 列最底一行，原来读成 等级 None / 4 凸。"""
    c = _by_id(_read("f022"))["s_card-1-0004"]
    assert c["covered"] and c["breaks"] is None


def test_badge_cards_recognized():
    """f001：右上「編成中」的两张原来认不出（0.51 / 0.53）；其余格结果不变。"""
    cards = _read("f001")
    got = [(c["support_card_id"], c["level"], c["breaks"]) for c in cards]
    assert got == [
        ("s_card-2-0007", 50, 4),
        ("s_card-3-0069", 45, 1),
        ("s_card-3-0099", 40, 0),
        ("s_card-3-0076", 40, 0),
        ("s_card-3-0039", 40, 0),
        ("s_card-3-0025", 40, 0),
        ("s_card-3-0030", 40, 0),
        ("s_card-3-0005", 40, 0),
        ("s_card-3-0017", 40, 0),
    ]
    badge = {c["support_card_id"] for c in cards if c["badge"]}
    assert badge == {"s_card-2-0007", "s_card-3-0069", "s_card-3-0099", "s_card-3-0005", "s_card-3-0017"}


def test_frames_without_badge_unchanged():
    """f023（列表末尾、没有編成中）：认卡结果同修改前。"""
    ids = [c["support_card_id"] for c in _read("f023")]
    assert ids == ["s_card-1-0008", "s_card-1-0007", "s_card-1-0005", "s_card-1-0011", "s_card-1-0010",
                   "s_card-1-0009", "s_card-1-0004", "s_card-1-0013"]  # fmt: skip


def _inventory():
    p = Path(__file__).resolve().parents[1] / "tools" / "support_inventory.py"
    spec = importlib.util.spec_from_file_location("support_inventory_n258", p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _card(cid, level, breaks, covered=False):
    return {"support_card_id": cid, "name": cid, "type": None, "attr": "Da", "rarity": None, "level": level,
            "breaks": breaks, "partial": False, "covered": covered, "new": False}  # fmt: skip


def test_aggregate_skips_covered_reading():
    """先在被按钮压住的位置读到（None），下一屏读到真值：汇总用真值。"""
    m = _inventory()
    inv = m.aggregate_list([
        {"page": 1, "cards": [_card("a", None, None, covered=True)]},
        {"page": 1, "cards": [_card("a", 1, 0)]},
    ])  # fmt: skip
    assert (inv["cards"]["a"]["level"], inv["cards"]["a"]["breaks"]) == (1, 0)
