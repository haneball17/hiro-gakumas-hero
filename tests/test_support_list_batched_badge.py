"""N272（12-07 Windows 一键全收集 c48）：#386 的批量列表扫描（HIRO_SCAN_PIPELINE=1，_list_batched）调
support_list_cards(img) 不传 OCR 文字，卡右上「編成中」标记看不到，带标记的 2-0007 又认不出（N258 修过的情况回来了），
同账号单独扫描 158 张、一键全收集 157 张。用 N258 的实机帧走一遍批量扫描，带标记的卡要认得出。"""

import importlib.util
from pathlib import Path

import pytest

FIX = Path(__file__).with_name("fixtures") / "support" / "list-mac-n258-f001.png"


def _inventory():
    p = Path(__file__).resolve().parents[1] / "tools" / "support_inventory.py"
    spec = importlib.util.spec_from_file_location("support_inventory_n272", p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class Dev:
    def __init__(self, img):
        self.img, self.taps, self.swipes = img, [], 0

    def screenshot(self):
        return self.img

    def tap(self, x, y):
        self.taps.append((x, y))

    def swipe(self, *a, **k):
        self.swipes += 1


def test_batched_scan_reads_badge_cards(monkeypatch):
    cv2 = pytest.importorskip("cv2")
    if not FIX.is_file():
        pytest.skip(f"需要实机截图 {FIX}")
    m = _inventory()
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    monkeypatch.setattr("hiro.tool_device.LIST_HOLD_S", 0, raising=False)
    dev = Dev(cv2.imread(str(FIX)))  # 每次截到同一屏：第 2 屏起画面不动，扫描自己停
    inv = m.aggregate_list(m._list_batched(dev))
    assert {"s_card-2-0007", "s_card-3-0017"} <= set(inv["cards"])  # 两张带「編成中」的卡
    assert not [u for u in inv["unknown"] if u["level"] == 50]


def test_badge_card_read_without_ocr_texts():
    """OCR 这一帧没读到「編成中」（texts 为空）时，带标记的卡也要认得出（首次没过线就抹掉右上角再比）。"""
    cv2 = pytest.importorskip("cv2")
    if not FIX.is_file():
        pytest.skip(f"需要实机截图 {FIX}")
    from hiro.vision.support_screens import support_list_cards

    ids = {c["support_card_id"] for c in support_list_cards(cv2.imread(str(FIX)), texts=[]) if not c["partial"]}
    assert {"s_card-2-0007", "s_card-3-0017"} <= ids
