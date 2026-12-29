"""回忆扫描入口挑空编成（设计 5.3）：资料库最新的编成快照里，当前模式下全空的回忆编成，取号最大的。"""

from hiro import memory_scan

ROWS = [
    {"mode": "hif", "kind": "memory", "set": 7, "filled": 4},
    {"mode": "hif", "kind": "memory", "set": 8, "filled": 0},
    {"mode": "hif", "kind": "memory", "set": 19, "filled": 0},
    {"mode": "hif", "kind": "memory", "set": 20, "filled": 4},
    {"mode": "hif", "kind": "support", "set": 18, "filled": 0},
    {"mode": "hajime", "kind": "memory", "set": 3, "filled": 0},
]


def test_pick_empty_set_prefers_current_mode():
    assert memory_scan.pick_empty_set(ROWS, "hif") == ("hif", 19)
    assert memory_scan.pick_empty_set(ROWS, "hajime") == ("hajime", 3)


def test_pick_empty_set_falls_back_to_another_mode():
    """11-26 实机：游戏停在「初」，「初」没有全空的回忆编成；回忆列表各模式一样，切到有空编成的模式去扫（扫完切回）。"""
    rows = [r for r in ROWS if r["mode"] != "hajime"]
    assert memory_scan.pick_empty_set(rows, "hajime") == ("hif", 19)
    assert memory_scan.pick_empty_set(rows, None) == ("hif", 19)


def test_pick_empty_set_none_when_all_full():
    assert memory_scan.pick_empty_set([r for r in ROWS if r["filled"]], "hif") is None


def test_main_exits_formation_changed_even_if_scan_raises(monkeypatch, tmp_path):
    """#116 第二轮审查次要：选择页关了的标记打上后又抛异常（比如存盘出错），退出码也要是 FORMATION_CHANGED_EXIT，
    不然开局前补扫当成普通失败、照样开局。"""
    import sys

    from hiro.produce import memory_picker

    class Dev:
        def screenshot(self):
            return None

        def tap(self, x, y):
            pass

        def swipe(self, *a, **k):
            pass

    monkeypatch.setattr(memory_scan, "open_tool_device", lambda: Dev())

    def boom(picker, out, **kw):
        picker.formation_may_have_changed = True
        raise OSError("存盘失败")

    monkeypatch.setattr(memory_scan, "scan", boom)
    monkeypatch.setattr(sys, "argv", ["memory_scan", "scan", "--no-calib", "--out", str(tmp_path / "o.json")])
    assert memory_scan.main() == memory_scan.FORMATION_CHANGED_EXIT
    del memory_picker


def test_scan_context_records_formation_cards_when_not_empty():
    """带偏移读时（没从空编成进），上下文要记模式、编成号和那套编成里的卡，入库时才比得出偏移是不是同一个（#116 第三轮）。"""
    rows = [{"mode": "hajime", "kind": "memory", "set": 10, "filled": 4, "cards": ["a", "b", "c", "d"]}]
    where = {"mode": "hajime", "set": 10, "used": None, "used_mode": None, "empty": False}
    assert memory_scan.scan_context(where, rows) == {
        "mode": "hajime",
        "formation_set": 10,
        "empty": False,
        "cards": ["a", "b", "c", "d"],
    }
    where = {"mode": "hajime", "set": 10, "used": 19, "used_mode": "hif", "empty": True}
    assert memory_scan.scan_context(where, rows) == {"mode": "hif", "formation_set": 19, "empty": True}


# ---------------------------------------------------------------- #478：快照里不知道空不空（filled=None）的编成位
UNKNOWN = [
    {"mode": "hajime", "kind": "memory", "set": 8, "filled": 4},
    *({"mode": "hajime", "kind": "memory", "set": n, "filled": None} for n in range(9, 18)),
    {"mode": "hajime", "kind": "memory", "set": 20, "filled": 4},
    *({"mode": "nia", "kind": "memory", "set": n, "filled": None} for n in range(9, 18)),
    {"mode": "nia", "kind": "memory", "set": 20, "filled": 4},
]


def test_pick_empty_set_takes_unknown_sets_when_no_confirmed_empty():
    """12-08 rc.3 Mac：编成补读失败，初 / N.I.A 的回忆 9–17 号全是 filled=None。没有确认空的，就挑不知道空不空的去现场核对。"""
    assert memory_scan.pick_empty_set(UNKNOWN, "nia") == ("nia", 17)
    assert memory_scan.pick_empty_set(UNKNOWN, "nia", unknown=False) is None


def test_pick_empty_set_prefers_confirmed_empty_over_unknown_even_in_other_mode():
    rows = [*UNKNOWN, {"mode": "hif", "kind": "memory", "set": 3, "filled": 0}]
    assert memory_scan.pick_empty_set(rows, "nia") == ("hif", 3)


def test_unknown_set_checked_on_site_and_used_when_empty(monkeypatch):
    """快照里全是 None：现场点开 nia 17 号核对 4 格（open_picker 读图标），确认是空的就用，续扫 / 跳过照常生效。"""
    from types import SimpleNamespace as NS

    from hiro.produce import formation_menu

    targets = []
    monkeypatch.setattr(formation_menu, "tool_device", lambda d: d)

    def open_picker(d, kind, *, use_set, **kw):
        target = use_set("nia")
        targets.append(target)
        return {"mode": "nia", "set": 20, "used_mode": target[0], "used": target[1], "empty": True}

    monkeypatch.setattr(formation_menu, "open_picker", open_picker)
    where = memory_scan.open_scan_picker(None, NS(cancel=lambda: True), UNKNOWN, {}, sliced=True)
    assert targets == [("nia", 17)]
    assert where["empty"] is True and where["used"] == 17 and "not_empty_why" not in where
    assert memory_scan.not_empty_note(where) is None


def test_unknown_sets_with_cards_give_up_after_a_few_and_say_why(monkeypatch):
    """不知道空不空的编成位现场核对有回忆：换下一个，最多核对 UNKNOWN_TRIES 个；都不行从当前编成带偏移读，原因写进 where。"""
    from types import SimpleNamespace as NS

    from hiro.produce import formation_menu

    targets, cancels = [], []
    monkeypatch.setattr(formation_menu, "tool_device", lambda d: d)

    def open_picker(d, kind, *, use_set, **kw):
        target = use_set("nia")
        targets.append(target)
        if target is None:
            return {"mode": "nia", "set": 20, "used_mode": None, "used": None, "empty": False}
        return {"mode": "nia", "set": 20, "used_mode": target[0], "used": target[1], "empty": False}

    monkeypatch.setattr(formation_menu, "open_picker", open_picker)
    picker = NS(cancel=lambda: cancels.append(1) or True)
    where = memory_scan.open_scan_picker(None, picker, UNKNOWN, {}, sliced=True)
    assert targets == [("nia", 17), ("nia", 16), ("nia", 15), None]
    assert len(cancels) == memory_scan.UNKNOWN_TRIES == 3
    assert where["empty"] is False and (where["mode"], where["set"]) == ("nia", 20)
    why = where["not_empty_why"]
    assert "N.I.A 17、16、15 号" in why and "有回忆" in why and "没核对" in why
    note = memory_scan.not_empty_note(where)
    assert "N.I.A 20 号" in note and why in note and "从头读" in note


def test_no_candidate_at_all_says_snapshot_has_no_empty_set(monkeypatch):
    from types import SimpleNamespace as NS

    from hiro.produce import formation_menu

    monkeypatch.setattr(formation_menu, "tool_device", lambda d: d)

    def open_picker(d, kind, *, use_set, **kw):
        assert use_set("hajime") is None
        return {"mode": "hajime", "set": 8, "used_mode": None, "used": None, "empty": False}

    monkeypatch.setattr(formation_menu, "open_picker", open_picker)
    rows = [r for r in UNKNOWN if r["filled"]]
    where = memory_scan.open_scan_picker(None, NS(), rows, {}, sliced=True)
    assert where["not_empty_why"] == "编成快照里没有空的回忆编成"
    assert memory_scan.open_scan_picker(None, NS(), [], {}, sliced=True)["not_empty_why"] == "读不到编成快照"


def test_switch_failure_is_named_in_reason(monkeypatch):
    """挑的编成切不过去（open_picker 退回当前编成）：原因写「切不到」，不说成「有回忆」。"""
    from types import SimpleNamespace as NS

    from hiro.produce import formation_menu

    monkeypatch.setattr(formation_menu, "tool_device", lambda d: d)
    calls = []

    def open_picker(d, kind, *, use_set, **kw):
        calls.append(use_set("hajime"))
        return {"mode": "hajime", "set": 8, "used_mode": None, "used": None, "empty": False}

    monkeypatch.setattr(formation_menu, "open_picker", open_picker)
    rows = [{"mode": "nia", "kind": "memory", "set": 12, "filled": 0}]
    where = memory_scan.open_scan_picker(None, NS(cancel=lambda: True), rows, {}, sliced=True)
    assert calls == [("nia", 12), None]
    assert "切不到 N.I.A 12 号" in where["not_empty_why"]


def test_not_empty_note_without_from_home():
    assert "不知道是哪套编成" in memory_scan.not_empty_note(None)
