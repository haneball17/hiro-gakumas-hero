"""支援卡列表按钮读空时重读；详情页码 1/2 不应触发库存列表翻页。"""

import importlib.util
import json
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import numpy as np
import pytest


def _load():
    p = Path(__file__).resolve().parents[1] / "tools" / "support_inventory.py"
    spec = importlib.util.spec_from_file_location("support_inventory_t", p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class Dev:
    def __init__(self):
        self.taps = []
        self.swipes = 0
        self.closes = 0

    def screenshot(self):
        return None

    def tap(self, x, y):
        self.taps.append((x, y))

    def swipe(self, *a, **k):
        self.swipes += 1

    def close(self):
        self.closes += 1


def _rig(monkeypatch, reads):
    m = _load()
    dev = Dev()
    it = iter(reads)
    monkeypatch.setitem(sys.modules, "hiro.tool_device", type(sys)("td"))
    sys.modules["hiro.tool_device"].LIST_HOLD_S = 0
    sys.modules["hiro.tool_device"].open_tool_device = lambda: dev
    import hiro.vision.support_screens as ss

    monkeypatch.setattr(ss, "read_support_list", lambda img: next(it))
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    return m, dev


def _run(monkeypatch, reads):
    m, dev = _rig(monkeypatch, reads)
    return m.list_scan(), dev


CTRL = {"next": (600, 1100), "cancel": (200, 1200)}


def page(cards, controls=CTRL, pages=2):
    return {"pages": pages, "cards": [{"support_card_id": c, "name": c, "level": 1, "breaks": 0, "partial": False} for c in cards],
            "controls": controls}  # fmt: skip


def test_missing_controls_are_reread(monkeypatch):
    # page() 默认 pages=2 是选中卡详情栏的页码（1/2），不是库存分页，不应触发翻页
    reads = [page(["a"]), page(["a"]), page([]), page([], None), page([])]
    _screens, dev = _run(monkeypatch, reads)
    assert dev.taps == [(200, 1200)]


def test_controls_never_read_stops_cleanly(monkeypatch, capsys):
    reads = [page(["a"]), page(["a"]), page([], None)] + [page([], None)] * 10
    screens, dev = _run(monkeypatch, reads)
    assert dev.taps == [] and screens
    assert "读不到キャンセル" in capsys.readouterr().out


def test_none_frame_is_reread_too(monkeypatch):
    """#170 review：那一帧整屏认不出（None）也重读，不直接当成「不在列表」结束这一页。"""
    reads = [page(["a"]), page(["a"]), None, page([]), page([])]
    _screens, dev = _run(monkeypatch, reads)
    assert dev.taps == [(200, 1200)]


def _list_fixture(monkeypatch, views, *, pages=1, max_screens=40):
    from hiro.vision import support_screens as ss

    m = _load()
    monkeypatch.setattr(m, "LIST_MAX_SCREENS", max_screens)
    monkeypatch.setattr(m.time, "sleep", lambda _: None)
    dev = Dev()
    # 全帧像素值识别视口，也让 roi_diff 跑真实差值；同一卡可用不同帧模拟 SSR 闪光。
    frames = [np.full((1280, 720), i * 12, dtype=np.uint8) for i in range(len(views))]
    monkeypatch.setattr(dev, "screenshot", lambda: frames[min(dev.swipes, len(frames) - 1)])

    def meta(img, texts=None):
        if views[int(img[0, 0]) // 12] is None:
            return None
        return {"page": 1, "pages": pages, "controls": CTRL}

    def cards(img, texts=None):
        ids = views[int(img[0, 0]) // 12]
        return [{**tile, "col": i, "row_y": 710} for i, tile in enumerate(page(ids)["cards"])]

    def read(img):
        info = meta(img)
        return {**info, "cards": cards(img)} if info else None

    monkeypatch.setattr(ss, "support_list_texts", lambda img: [])  # 替身不读文字：别跑真实 OCR（CodeRabbit #440）
    monkeypatch.setattr(ss, "support_list_meta", meta)
    monkeypatch.setattr(ss, "support_list_cards", cards)
    monkeypatch.setattr(ss, "read_support_list", read)
    monkeypatch.setattr("hiro.tool_device.open_tool_device", lambda: dev)
    return m, dev


def test_list_scan_ab_stops_after_two_still_screens(monkeypatch, tmp_path, record_property):
    monkeypatch.setenv("HIRO_DEVICE", "adb")
    inventories = []
    for enabled in (0, 1):
        monkeypatch.setenv("HIRO_SCAN_PIPELINE", str(enabled))
        m, dev = _list_fixture(monkeypatch, [["a"], ["a", "b"]])
        out = tmp_path / f"support-{enabled}.json"
        monkeypatch.setattr(sys, "argv", ["support_inventory.py", "--list", "--out", str(out)])
        start = time.perf_counter()
        m.main()
        record_property(f"pipeline_{enabled}_seconds", time.perf_counter() - start)
        inventories.append(json.loads(out.read_text(encoding="utf-8"))["cards"])
        assert dev.swipes == 3 and dev.taps == [CTRL["cancel"]]
    assert inventories[0] == inventories[1]
    assert set(inventories[0]) == {"a", "b"}


def test_list_batched_rejects_non_list_first_frame(monkeypatch):
    m, dev = _list_fixture(monkeypatch, [None])
    assert m._list_batched(dev) == []
    assert dev.swipes == 0 and dev.taps == []


def test_list_batched_respects_screen_limit(monkeypatch):
    m, dev = _list_fixture(monkeypatch, [["a"], ["b"], ["c"], ["d"]], max_screens=3)
    assert set(m.aggregate_list(m._list_batched(dev))["cards"]) == {"a", "b", "c"}
    assert dev.swipes == 2 and dev.taps == [CTRL["cancel"]]


@pytest.mark.parametrize("leaves_list", [False, True])
def test_list_batched_handles_ssr_flash_without_tapping_detail_next(monkeypatch, leaves_list):
    last = None if leaves_list else ["a", "b"]
    m, dev = _list_fixture(monkeypatch, [["a"], ["a", "b"], ["a", "b"], ["a", "b"], last, ["c"]], pages=2)
    assert set(m.aggregate_list(m._list_batched(dev))["cards"]) == {"a", "b"}
    assert dev.swipes == 4
    assert dev.taps == ([] if leaves_list else [CTRL["cancel"]])


@pytest.mark.parametrize("leaves_list", [False, True])
def test_list_batched_only_returns_home_on_completion(monkeypatch, tmp_path, leaves_list):
    from hiro.devices import scrcpy_session
    from hiro.produce import formation_menu
    from hiro.runtime import nav

    views = [["a"], ["a", "b"]]
    if leaves_list:
        views.append(None)
    m, dev = _list_fixture(monkeypatch, views)
    kept, home = [], []

    @contextmanager
    def scope(*, preserve_if):
        yield
        kept.append(preserve_if())

    monkeypatch.setenv("HIRO_DEVICE", "scrcpy")
    monkeypatch.setenv("HIRO_SCAN_PIPELINE", "1")
    monkeypatch.setattr(scrcpy_session, "scrcpy_session", scope)
    monkeypatch.setattr(formation_menu, "open_picker", lambda *_a, **_kw: None)
    monkeypatch.setattr(nav, "back_home", lambda _d: home.append(True))
    out = tmp_path / "out.json"
    monkeypatch.setattr(sys, "argv", ["support_inventory", "--list", "--from-home", "--out", str(out)])

    m.main()

    assert set(json.loads(out.read_text(encoding="utf-8"))["cards"]) == {"a", "b"}
    assert kept == [leaves_list]
    assert home == ([] if leaves_list else [True])
    assert dev.taps == ([] if leaves_list else [CTRL["cancel"]])
    assert dev.closes == (2 if leaves_list else 3)


@pytest.mark.parametrize(
    "reads,complete",
    [
        ([None] * 4, False),  # 起点就认不出列表
        ([page(["a"]), page(["a"])] + [None] * 4, False),  # 滚动后认不出列表
        ([page(["a"])] + [page([], None)] * 8, False),  # 读不到キャンセル
        ([page(["a"]), page(["a"]), page([]), page([])], True),
    ],
)
@pytest.mark.parametrize("device", ["scrcpy", "adb"])
def test_list_scan_only_releases_session_on_completion(monkeypatch, tmp_path, reads, complete, device):
    """扫描中止时 scrcpy 保留现场（不回首页）；其他设备照旧回首页（与 main 一致，#395 review）。"""
    from hiro.devices import scrcpy_session
    from hiro.produce import formation_menu
    from hiro.runtime import nav

    monkeypatch.setenv("HIRO_DEVICE", device)
    monkeypatch.setenv(
        "HIRO_SCAN_PIPELINE", "0"
    )  # 这个夹具只替了同步读列表；流水线那条路见 test_list_batched_only_returns_home_on_completion
    m, dev = _rig(monkeypatch, reads)
    kept, home = [], []

    @contextmanager
    def scope(*, preserve_if):
        yield
        kept.append(preserve_if())

    monkeypatch.setattr(scrcpy_session, "scrcpy_session", scope)
    monkeypatch.setattr(formation_menu, "open_picker", lambda *_a, **_kw: None)
    monkeypatch.setattr(nav, "back_home", lambda _d: home.append(True))
    monkeypatch.setattr(
        sys, "argv", ["support_inventory", "--list", "--from-home", "--out", str(tmp_path / "out.json")]
    )
    m.main()

    assert kept == [not complete]
    assert home == ([True] if complete or device != "scrcpy" else [])
    assert dev.taps == ([CTRL["cancel"]] if complete else [])


def test_aggregate_list_has_no_inventory_pages_field():
    """read_support_list 的 page 是选中卡详情栏的页码，不是库存分页，不记进每张卡的 pages。"""
    m = _load()
    out = m.aggregate_list([page(["a"]), page(["a", "b"])])
    assert set(out["cards"]) == {"a", "b"}
    assert all("pages" not in c for c in out["cards"].values())
