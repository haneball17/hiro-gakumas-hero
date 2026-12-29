"""N345（12-15 用户定）：一键全收集读编成位分级刷新后，入库合并和「空位」判断。

这次没读的号（not_refreshed）沿用上次的读数，行上记 read_at 和 carried；沿用的旧「空」不能当成现在空着：
写编成任务不能凭它免确认，开局挑空位也不挑它。
"""

import json

from hiro.cli import cmd_info
from hiro.cli.cmd_run import run_access
from hiro.cli.store import open_store


def _rows(mode, kind, sets, filled=0):
    return [{"mode": mode, "kind": kind, "set": n, "filled": filled, "name": None, "cards": []} for n in sets]


def _first_read(at="2026-12-10 10:00:00"):
    inv = {"scanned_at": at, "mode": "open", "modes": ["hajime"], "complete": True,
           "sets": _rows("hajime", "support", range(1, 21)) + _rows("hajime", "memory", range(1, 21))}  # fmt: skip
    cmd_info.import_inventory("formations", inv, source="t")


def _refresh_read(at="2026-12-15 10:00:00", filled=0):
    inv = {"scanned_at": at, "mode": "open", "modes": ["hajime"], "complete": True,
           "sets": _rows("hajime", "support", (18, 19, 20), filled) + _rows("hajime", "memory", (18, 19, 20), filled),
           "not_refreshed": [{"mode": "hajime", "kind": k, "sets": list(range(1, 18)), "read_at": "2026-12-10 10:00:00"}
                             for k in ("support", "memory")]}  # fmt: skip
    return cmd_info.import_inventory("formations", inv, source="t")


def test_refresh_read_keeps_previous_rows_for_sets_not_read(hiro_home):
    _first_read()
    r = _refresh_read(filled=3)
    meta, rows = open_store().latest("formations")
    assert r["count"] == 40 and meta["scanned_at"] == "2026-12-15 10:00:00"
    by = {(x["kind"], x["set"]): x for x in rows}
    assert by[("support", 18)]["filled"] == 3 and by[("support", 18)]["read_at"] == "2026-12-15 10:00:00"
    assert not by[("support", 18)].get("carried")
    assert by[("memory", 4)]["filled"] == 0 and by[("memory", 4)]["read_at"] == "2026-12-10 10:00:00"
    assert by[("memory", 4)]["carried"] is True


def test_full_read_still_replaces_whole_snapshot(hiro_home):
    _first_read()
    inv = {"scanned_at": "2026-12-15 10:00:00", "mode": "hajime", "complete": True,
           "sets": _rows("hajime", "support", (1, 2))}  # fmt: skip
    cmd_info.import_inventory("formations", inv, source="t")
    _meta, rows = open_store().latest("formations")
    assert len(rows) == 2 and all(x["read_at"] == "2026-12-15 10:00:00" and not x.get("carried") for x in rows)


def _plan(home, support, memory):
    home.mkdir(parents=True, exist_ok=True)
    (home / "formation-plan.json").write_text(
        json.dumps({"support": {"set": support}, "memory": {"set": memory}}), encoding="utf-8"
    )


def test_carried_blank_slot_is_not_trusted_for_write_without_confirmation(hiro_home):
    """7 天内玩家可能自己在 4 号配了卡：沿用的旧「空」不能让写编成免确认（原来只看快照里 filled==0）。"""
    _first_read()
    _refresh_read()
    _plan(hiro_home, 4, 4)
    assert run_access({"kind": "write-formation", "scenario": "hajime"}) == "overwrite"
    _plan(hiro_home, 18, 19)  # 这次真读到的空位照旧免确认
    assert run_access({"kind": "write-formation", "scenario": "hajime"}) == "blank"


def test_carried_blank_slot_is_not_ours_or_blank(hiro_home):
    from hiro.cli.cmd_run import _slot_ours_or_blank

    _first_read()
    _refresh_read()
    assert _slot_ours_or_blank(hiro_home, "hajime", "support", 4) is False
    assert _slot_ours_or_blank(hiro_home, "hajime", "support", 18) is True


def test_info_formations_lists_not_refreshed_sets_apart(hiro_home):
    _first_read()
    _refresh_read()
    out = cmd_info._formations({})
    assert out["empty"]["support"]["sets"] == [18, 19, 20]  # 只有这次读到的空位
    assert out["not_refreshed"]["support"] == {
        "sets": list(range(1, 18)),
        "text": "1–17",
        "read_at": "2026-12-10 10:00:00",
    }
