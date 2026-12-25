"""编成位现状（hiro.produce.formation_survey）：切模式、翻 1–20 号，记每个编成几格有东西；只翻页不点格子。"""

import json

from hiro.produce import formation_menu as fm
from hiro.produce import formation_survey as m

import pytest


def test_survey_reads_every_set(monkeypatch):
    monkeypatch.setenv(
        "HIRO_SCAN_PIPELINE", "0"
    )  # 假 _settled_step2 不带编成号；流水线那条路见 tests/test_scan_pipeline.py::test_formation_recalls_unread_and_empty_sets
    seen = []
    monkeypatch.setattr(fm.Menu, "__init__", lambda self, dev: None)
    monkeypatch.setattr(fm.Menu, "open", lambda self: seen.append("open"))
    monkeypatch.setattr(fm.Menu, "ensure_mode", lambda self, mode: seen.append(mode))
    monkeypatch.setattr(fm.Menu, "ensure_tab", lambda self, tab: seen.append(tab))
    cur = {"n": 0}
    monkeypatch.setattr(fm.Menu, "ensure_set", lambda self, n: cur.__setitem__("n", n))
    full = [{"support_card_id": "s_card-3-0001", "level": 60}] * 5
    empty = [{"support_card_id": None, "level": None}] * 5
    monkeypatch.setattr(
        "hiro.produce.formation_writer._settled_step2",
        lambda dev, read, view: {"slots": full if cur["n"] in (4, 20) else empty},
    )
    icons = lambda img: [{"empty": cur["n"] != 5, "known": True, "card": "men-1"}] * 4  # noqa: E731

    class Dev:
        def shoot(self):
            return None

    out = m.survey(Dev(), "hif", read_icons=icons)
    assert seen == ["open", "hif", "support", "memory"]
    sup = {r["set"]: r["filled"] for r in out["sets"] if r["kind"] == "support"}
    mem = {r["set"]: r["filled"] for r in out["sets"] if r["kind"] == "memory"}
    assert len(sup) == 20 and sup[4] == 5 and sup[20] == 5 and sup[1] == 0
    assert mem[5] == 4 and mem[1] == 0 and out["complete"] is True and out["mode"] == "hif"


def test_survey_recovers_menu_after_a_failed_set(monkeypatch):
    """#479：同步读（HIRO_SCAN_PIPELINE=0）也一样，一格等不到编成页后先 Menu.open() 回来、切回模式和页签，后面的格照读。"""
    from hiro.produce.formation_writer import FormationWriteError

    monkeypatch.setenv("HIRO_SCAN_PIPELINE", "0")
    seen, state = [], {"overlay": False}
    monkeypatch.setattr(fm.Menu, "__init__", lambda self, dev: None)

    def open_menu(self):
        seen.append("open")
        state["overlay"] = False

    def set_(self, n):
        if state["overlay"] or (n == 3 and "covered" not in seen):
            seen.append("covered")
            state["overlay"] = True
            raise FormationWriteError("等不到プロデュース編成页")

    monkeypatch.setattr(fm.Menu, "open", open_menu)
    monkeypatch.setattr(fm.Menu, "ensure_mode", lambda self, mode: seen.append(mode))
    monkeypatch.setattr(fm.Menu, "ensure_tab", lambda self, tab: seen.append(tab))
    monkeypatch.setattr(fm.Menu, "ensure_set", set_)
    icons = lambda img: [{"empty": True}] * 4  # noqa: E731

    class Dev:
        def shoot(self):
            return None

    out = m.survey(Dev(), "nia", kinds=("memory",), sets=(1, 2, 3, 4, 5), read_icons=icons)
    assert [r["filled"] for r in out["sets"]] == [0, 0, None, 0, 0]
    assert seen == ["open", "nia", "memory", "covered", "open", "nia", "memory"]


def test_survey_stop_at_blank_reads_until_first_empty(monkeypatch):
    """N33（G1 第 3 轮 11-26）：开局前只要一个空位，读到第一个空的就停；全满的那样照旧读完。"""
    seen = []
    monkeypatch.setattr(fm.Menu, "__init__", lambda self, dev: None)
    monkeypatch.setattr(fm.Menu, "open", lambda self: None)
    monkeypatch.setattr(fm.Menu, "ensure_mode", lambda self, mode: None)
    monkeypatch.setattr(fm.Menu, "ensure_tab", lambda self, tab: None)
    cur = {"n": 0}
    monkeypatch.setattr(fm.Menu, "ensure_set", lambda self, n: (cur.__setitem__("n", n), seen.append(n)))
    full = [{"support_card_id": "s_card-3-0001", "level": 60}] * 5
    monkeypatch.setattr("hiro.produce.formation_writer._settled_step2", lambda dev, read, view: {"slots": full})
    icons = lambda img: [{"empty": cur["n"] >= 3, "known": True, "card": "men-1"}] * 4  # noqa: E731

    class Dev:
        def shoot(self):
            return None

    out = m.survey(Dev(), "hajime", read_icons=icons, stop_at_blank=True)
    sup = [r for r in out["sets"] if r["kind"] == "support"]
    mem = [r for r in out["sets"] if r["kind"] == "memory"]
    assert len(sup) == 20 and all(r["filled"] == 5 for r in sup)  # 支援卡全满：读完 20 组
    assert [r["set"] for r in mem] == [1, 2, 3] and mem[-1]["filled"] == 0  # 回忆读到 3 号空的就停
    assert out["complete"] is False and out["stopped_at_blank"] is True
    assert len(seen) == 23


# ---- 低等级账号（设计 2026-12-03 low-level-account-fallback 5.1）：读所有开放的模式，锁住 / 切不过去的跳过


def _rows(mode):
    return {
        "mode": mode,
        "complete": True,
        "sets": [{"kind": "support", "set": 1, "filled": 0, "name": None, "cards": []}],
    }


def test_survey_modes_skips_locked_in_archive_without_touching(monkeypatch):
    import time

    called = []
    arch = {
        "modes": {
            "hif": {"state": "locked", "hint": "いずれかのアイドルの親愛度Lv27で解放", "checked_at": time.time() - 3600}
        }
    }
    out = m.survey_modes(
        None, ("hajime", "nia", "hif"), arch, survey_fn=lambda dev, mode, **kw: called.append(mode) or _rows(mode)
    )
    assert called == ["hajime", "nia"]  # 档案里锁着的不去切
    assert out["modes"] == ["hajime", "nia"] and out["complete"] is True
    assert {r["mode"] for r in out["sets"]} == {"hajime", "nia"}
    assert out["skipped"] == [{"mode": "hif", "reason": "locked", "hint": "いずれかのアイドルの親愛度Lv27で解放"}]


@pytest.mark.parametrize("checked_at", [None, "stale", "future"])
def test_survey_modes_rechecks_stale_locked_mode(monkeypatch, checked_at):
    """#535 CodeRabbit：档案里的锁过期（超过 idol_locks.TTL_DAYS 天）或没有记录时刻：照常去切一次，
    玩家已经解锁了就读到、回写 open；还锁着由 ModeLocked 接住跳过（另见 test_survey_modes_mode_locked_at_runtime_is_recorded）。"""
    import time

    from hiro.state import idol_locks, unlocks

    rec = []
    monkeypatch.setattr(unlocks, "record", lambda f, s, h=None: rec.append((f, s, h)))
    node: dict[str, object] = {"state": "locked", "hint": "親愛度Lv27で解放"}
    if checked_at == "stale":
        node["checked_at"] = time.time() - (idol_locks.TTL_DAYS + 1) * 86400
    elif checked_at == "future":  # 本机时钟往回调过：超前 FUTURE_SLACK_S 以上按没有记录
        node["checked_at"] = time.time() + idol_locks.FUTURE_SLACK_S + 3600
    called = []
    out = m.survey_modes(
        None,
        ("hajime", "hif"),
        {"modes": {"hif": node}},
        survey_fn=lambda dev, mode, **kw: called.append(mode) or _rows(mode),
    )
    assert called == ["hajime", "hif"] and out["modes"] == ["hajime", "hif"] and out["skipped"] == []
    assert ("modes.hif", "open", None) in rec


def test_survey_modes_mode_locked_at_runtime_is_recorded(monkeypatch):
    from hiro.state import unlocks

    rec = []
    monkeypatch.setattr(unlocks, "record", lambda f, s, h=None: rec.append((f, s, h)))

    def fn(dev, mode, **kw):
        if mode == "hif":
            raise fm.ModeLocked("modes.hif", "親愛度Lv27で解放")
        return _rows(mode)

    out = m.survey_modes(None, ("hajime", "hif"), {}, survey_fn=fn)
    assert out["modes"] == ["hajime"] and out["skipped"][0]["reason"] == "locked" and out["complete"] is True
    assert [r for r in rec if r[1] == "locked"] == [("modes.hif", "locked", "親愛度Lv27で解放")]


def test_survey_modes_success_records_open(monkeypatch):
    """读成功的模式回写 open（档案里 unknown 的变 open）；档案已是 open 的不重复写；锁住 / 读失败的不写 open。"""
    from hiro.produce.formation_writer import FormationWriteError
    from hiro.state import unlocks

    rec = []
    monkeypatch.setattr(unlocks, "record", lambda f, s, h=None: rec.append((f, s, h)))

    def fn(dev, mode, **kw):
        if mode == "nia":
            raise FormationWriteError("等不到模式切到N.I.A")
        if mode == "hif":
            raise fm.ModeLocked("modes.hif", "x")
        return _rows(mode)

    m.survey_modes(None, ("hajime", "nia", "hif"), {}, survey_fn=fn)
    assert [r for r in rec if r[1] == "open"] == [("modes.hajime", "open", None)]
    rec.clear()
    m.survey_modes(None, ("hajime",), {"modes": {"hajime": {"state": "open", "hint": None}}}, survey_fn=fn)
    assert rec == []


def test_survey_modes_switch_failure_skips_that_mode_only():
    from hiro.produce.formation_writer import FormationWriteError

    def fn(dev, mode, **kw):
        if mode == "nia":
            raise FormationWriteError("等不到模式切到N.I.A")
        return _rows(mode)

    out = m.survey_modes(None, ("hajime", "nia", "hif"), {}, survey_fn=fn)
    assert out["modes"] == ["hajime", "hif"]
    assert out["skipped"] == [{"mode": "nia", "reason": "failed", "hint": "等不到模式切到N.I.A"}]
    assert out["complete"] is False  # 开放的模式没读成：不算读全


def test_normalize_formations_uses_row_mode():
    from hiro.cli.cmd_info import normalize_formations

    inv = {"mode": "open", "sets": [{"mode": "nia", "kind": "memory", "set": 2, "filled": 0, "cards": []}]}
    assert normalize_formations(inv)[0]["mode"] == "nia"


def test_scan_formations_job_accepts_open(tmp_path):
    from hiro.cli.jobs import KINDS

    k = KINDS["scan-formations"]
    argv = k.argv({"scenario": "open"}, tmp_path)
    assert argv[argv.index("--mode") + 1] == "open" and k.summary({"scenario": "open"}) == "读取所有已开放模式的编成位"


def test_survey_modes_menu_unreachable_collapses_to_one_skip():
    """终审 Important 5 / 设计 8.1-6：编成菜单整个进不去（每个模式都失败）：记一条「编成菜单进不去」，一个模式都没读。"""
    from hiro.produce.formation_writer import FormationWriteError

    def fn(dev, mode, **kw):
        raise FormationWriteError("游戏不在首页，也没能自己退回首页：请先回到首页再试")

    out = m.survey_modes(None, ("hajime", "nia", "hif"), {}, survey_fn=fn)
    assert out["modes"] == [] and out["sets"] == []
    assert out["skipped"] == [
        {"mode": "all", "reason": "menu", "hint": "游戏不在首页，也没能自己退回首页：请先回到首页再试"}
    ]


def test_main_open_reads_every_mode_and_skips_locked(tmp_path, monkeypatch, capsys):
    """N246：不传模式（scan-formations 缺省 open）时初 / N.I.A / H.I.F 都去读；档案里锁着的跳过、不报错，结果里写明。"""
    import sys
    import time

    from hiro.state import unlocks

    monkeypatch.setattr(sys, "argv", ["x", "--mode", "open", "--out", str(tmp_path / "o.json")])
    monkeypatch.setattr("hiro.tool_device.open_tool_device", lambda: object())
    monkeypatch.setattr(fm, "tool_device", lambda d: d)
    monkeypatch.setenv("HIRO_FORMATION_PLAN", "off")
    monkeypatch.setattr(
        unlocks,
        "load",
        lambda: {"modes": {"hif": {"state": unlocks.LOCKED, "hint": "PLv 不够", "checked_at": time.time()}}},
    )
    monkeypatch.setattr(unlocks, "record", lambda *a, **kw: None)
    called = []

    def fake_survey(dev, mode, **kw):
        called.append(mode)
        return {"complete": True, "sets": [{"kind": "support", "set": 1, "filled": 0, "name": None, "cards": []}]}

    monkeypatch.setattr(m, "survey", fake_survey)
    assert m.main() == 0
    assert called == ["hajime", "nia"]  # H.I.F 锁着：不去切
    out = json.loads((tmp_path / "o.json").read_text(encoding="utf-8"))
    assert out["modes"] == ["hajime", "nia"] and {r["mode"] for r in out["sets"]} == {"hajime", "nia"}
    assert out["skipped"] == [{"mode": "hif", "reason": "locked", "hint": "PLv 不够"}]
    assert "跳过 H.I.F 编成：未解锁" in capsys.readouterr().out


def test_main_danger_blocked_exits_keep_scene(tmp_path, monkeypatch):
    """#371 CodeRabbit：读编成位时危险点击拦截（DangerBlocked）要按「保留现场」退出（5），一键全收集据此整体停下。"""
    import sys

    from hiro.runtime.guard import DangerBlocked

    monkeypatch.setattr(sys, "argv", ["x", "--mode", "open", "--out", str(tmp_path / "o.json")])
    monkeypatch.setattr("hiro.tool_device.open_tool_device", lambda: object())
    monkeypatch.setattr(fm, "tool_device", lambda d: d)

    def boom(*a, **kw):
        raise DangerBlocked("点在「決定」上")

    monkeypatch.setattr(m, "survey_modes", boom)
    assert m.main() == 5


def test_main_prints_menu_unreachable_skip(tmp_path, monkeypatch, capsys):
    """#371 CodeRabbit：编成菜单进不去（mode=all）时 main 打印跳过，不因查模式名抛 KeyError。"""
    import sys

    monkeypatch.setattr(sys, "argv", ["x", "--mode", "open", "--out", str(tmp_path / "o.json")])
    monkeypatch.setattr("hiro.tool_device.open_tool_device", lambda: object())
    monkeypatch.setattr(fm, "tool_device", lambda d: d)
    monkeypatch.setenv("HIRO_FORMATION_PLAN", "off")
    out = {
        "mode": "open",
        "modes": [],
        "sets": [],
        "complete": False,
        "skipped": [{"mode": "all", "reason": "menu", "hint": "游戏不在首页"}],
    }
    monkeypatch.setattr(m, "survey_modes", lambda *a, **kw: out)
    assert m.main() == 0
    assert "编成菜单进不去" in capsys.readouterr().out


def test_sync_survey_confirms_empty_by_pixels(monkeypatch):
    """同步读（开局前找空编成 stop_at_blank、或 HIRO_SCAN_PIPELINE=0）：翻到号后两帧 5 格都是「＋」就当空，不做稳定读。"""
    import os
    from pathlib import Path
    from types import SimpleNamespace

    import cv2
    import pytest

    p = (
        Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures"))
        / "formation_menu"
        / "hajime-support13.jpg"
    )
    if not p.exists():
        pytest.skip("需要实机截图 formation_menu/hajime-support13.jpg")
    empty = cv2.resize(cv2.imread(str(p)), (720, 1280))
    monkeypatch.setenv("HIRO_SCAN_PIPELINE", "0")
    monkeypatch.setattr(fm.Menu, "__init__", lambda self, dev: setattr(self, "last_texts", []))
    monkeypatch.setattr(fm.Menu, "open", lambda self: None)
    monkeypatch.setattr(fm.Menu, "ensure_mode", lambda self, mode: None)
    monkeypatch.setattr(fm.Menu, "ensure_tab", lambda self, tab: None)
    monkeypatch.setattr(fm.Menu, "ensure_set", lambda self, n: None)
    settled = []
    monkeypatch.setattr("hiro.produce.formation_writer._settled_step2", lambda *a, **k: settled.append(1))
    dev = SimpleNamespace(shoot=lambda: empty, sleep=lambda _: None)
    out = m.survey(dev, "nia", kinds=("support",), sets=(1, 2, 3), stop_at_blank=True)
    assert settled == [] and out["stopped_at_blank"] and [r["filled"] for r in out["sets"]] == [0]


def test_stop_at_blank_keeps_reading_from_set_1(monkeypatch):
    """开局前找空编成（stop_at_blank）要从小号找起：不按当前停的号倒着读（不然会挑最大的空号）。"""
    from types import SimpleNamespace

    import numpy as np

    monkeypatch.setenv("HIRO_SCAN_PIPELINE", "0")
    moves = []
    monkeypatch.setattr(fm.Menu, "__init__", lambda self, dev: setattr(self, "last_texts", []))
    monkeypatch.setattr(fm.Menu, "open", lambda self: None)
    monkeypatch.setattr(fm.Menu, "ensure_mode", lambda self, mode: None)
    monkeypatch.setattr(fm.Menu, "ensure_tab", lambda self, tab: None)
    monkeypatch.setattr(fm.Menu, "ensure_set", lambda self, n: moves.append(n))
    monkeypatch.setattr(fm, "_dot_number", lambda img: 20)
    monkeypatch.setattr(
        "hiro.produce.formation_writer._settled_step2",
        lambda *a, **k: {"slots": [{"support_card_id": None, "level": None}] * 5},
    )
    dev = SimpleNamespace(shoot=lambda: np.zeros((1280, 720, 3), np.uint8), sleep=lambda _: None)
    m.survey(dev, "nia", kinds=("support",), sets=range(1, 21), stop_at_blank=True)
    assert moves == [1]


# ---- N345（12-15 用户定）：一键全收集读编成位分级刷新：18–20 号每次读，1–17 号按上次读到的时间超过 7 天才读


def _prev(mode, kind, sets, filled=0, read_at="2026-12-13 10:00:00"):
    return [{"mode": mode, "kind": kind, "set": n, "filled": filled, "cards": [], "read_at": read_at} for n in sets]


def test_refresh_plan_reads_reserved_and_stale_sets_only():
    from datetime import datetime

    now = datetime(2026, 12, 15, 10, 0)
    prev = (
        _prev("hajime", "support", range(1, 21))
        + _prev("hajime", "memory", range(1, 21))
        + [{"mode": "hajime", "kind": "memory", "set": 5, "filled": 2, "cards": [], "read_at": "2026-12-07 09:00:00"}]
    )
    prev = [r for r in prev if not (r["kind"] == "memory" and r["set"] == 5 and r["read_at"] != "2026-12-07 09:00:00")]
    prev += [
        {"mode": "hajime", "kind": "support", "set": 3, "filled": None, "cards": [], "read_at": "2026-12-14 10:00:00"}
    ]
    prev = [r for r in prev if not (r["kind"] == "support" and r["set"] == 3 and r["filled"] == 0)]
    plan = m.refresh_plan(
        {"scanned_at": "2026-12-14 10:00:00"}, prev, days=7, now=now, wrote_since=lambda at, mode: False
    )
    got = plan("hajime")
    assert got["support"] == [3, 18, 19, 20]  # 3 号上次没读出来（filled None）：再读
    assert got["memory"] == [5, 18, 19, 20]  # 5 号距上次读已超过 7 天
    assert plan("nia") == {"support": list(range(1, 21)), "memory": list(range(1, 21))}  # 没读过的模式全读


def test_refresh_plan_rows_without_read_at_use_snapshot_time_and_writes_force_full():
    from datetime import datetime

    prev = [{k: v for k, v in r.items() if k != "read_at"} for r in _prev("nia", "support", range(1, 21))]
    meta = {"scanned_at": "2026-12-01 10:00:00"}
    plan = m.refresh_plan(meta, prev, days=7, now=datetime(2026, 12, 3), wrote_since=lambda at, mode: False)
    assert plan("nia")["support"] == [18, 19, 20]
    plan = m.refresh_plan(meta, prev, days=7, now=datetime(2026, 12, 9), wrote_since=lambda at, mode: False)
    assert plan("nia")["support"] == list(range(1, 21))
    # 读完之后写过这个模式的编成：旧读数不准，全读
    plan = m.refresh_plan(meta, prev, days=7, now=datetime(2026, 12, 3), wrote_since=lambda at, mode: mode == "nia")
    assert plan("nia")["support"] == list(range(1, 21))


def test_survey_takes_sets_per_tab(monkeypatch):
    monkeypatch.setenv("HIRO_SCAN_PIPELINE", "0")
    visited = []
    tab = {"t": None}
    monkeypatch.setattr(fm.Menu, "__init__", lambda self, dev: None)
    monkeypatch.setattr(fm.Menu, "open", lambda self: None)
    monkeypatch.setattr(fm.Menu, "ensure_mode", lambda self, mode: None)
    monkeypatch.setattr(fm.Menu, "ensure_tab", lambda self, t: tab.__setitem__("t", t))
    monkeypatch.setattr(fm.Menu, "ensure_set", lambda self, n: visited.append((tab["t"], n)))
    icons = lambda img: [{"empty": True}] * 4  # noqa: E731

    class Dev:
        def shoot(self):
            return None

    out = m.survey(Dev(), "nia", kinds=("memory",), sets={"memory": [7, 18]}, read_icons=icons)
    assert sorted(n for _, n in visited) == [7, 18]
    assert [r["set"] for r in out["sets"]] == [7, 18]


def test_survey_modes_reports_sets_not_refreshed():
    seen = {}

    def fake(dev, mode, sets=None, **kw):
        seen[mode] = sets
        return {
            "complete": True,
            "sets": [{"kind": k, "set": n, "filled": 0, "cards": []} for k in sets for n in sets[k]],
        }

    plan = lambda mode: {"support": [18, 19, 20], "memory": [2, 18, 19, 20]}  # noqa: E731
    prev_at = {("hajime", "support"): "2026-12-10 10:00:00", ("hajime", "memory"): "2026-12-11 10:00:00"}
    lefts = []
    out = m.survey_modes(
        None,
        ("hajime",),
        {},
        survey_fn=fake,
        sets_for=plan,
        read_at=lambda mode, kind, left: lefts.append(left) or prev_at[(mode, kind)],
    )
    assert seen["hajime"] == {"support": [18, 19, 20], "memory": [2, 18, 19, 20]}
    assert out["not_refreshed"] == [
        {"mode": "hajime", "kind": "support", "sets": list(range(1, 18)), "read_at": "2026-12-10 10:00:00"},
        {"mode": "hajime", "kind": "memory", "sets": [1, *range(3, 18)], "read_at": "2026-12-11 10:00:00"},
    ]
    assert lefts == [list(range(1, 18)), [1, *range(3, 18)]]  # 上次读的时间只看这次真没读的号
    # 不分级（编成方案页「读取编成位」等）：照旧全读，没有 not_refreshed
    assert "not_refreshed" not in m.survey_modes(
        None, ("hajime",), {}, survey_fn=lambda dev, mode, **kw: {"complete": True, "sets": []}
    )


def test_main_refresh_days_reads_only_due_sets(tmp_path, monkeypatch, capsys):
    import sys

    from hiro.cli.store import Store
    from hiro.state import unlocks

    st = Store(tmp_path / "hiro.db")
    refresh = m._refresh_kw
    monkeypatch.setattr(m, "_refresh_kw", lambda days: refresh(days, now=m.datetime(2026, 12, 14, 10, 0)))
    st.save_snapshot("formations", _prev("hajime", "support", range(1, 21)), "t", scanned_at="2026-12-13 10:00:00")
    monkeypatch.setattr("hiro.cli.store.open_store", lambda: st)
    monkeypatch.setattr("hiro.cli.cmd_run._wrote_formation_since", lambda at, mode: False)
    monkeypatch.setattr(sys, "argv", ["x", "--mode", "open", "--refresh-days", "7", "--out", str(tmp_path / "o.json")])
    monkeypatch.setattr("hiro.tool_device.open_tool_device", lambda: object())
    monkeypatch.setattr(fm, "tool_device", lambda d: d)
    monkeypatch.setattr(fm, "MODES", ("hajime",))
    monkeypatch.setenv("HIRO_FORMATION_PLAN", "off")
    monkeypatch.setattr(unlocks, "load", dict)
    monkeypatch.setattr(unlocks, "record", lambda *a, **kw: None)
    from datetime import datetime

    class _Day(
        datetime
    ):  # 「现在」钉在读过的第二天：原来用真实时间，12-20 起 12-13 读的已满 7 天、全部到期，这条测试跟着日期挂了
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 14, 10, 0, 0)

    monkeypatch.setattr(m, "datetime", _Day)
    got = {}

    def fake_survey(dev, mode, sets=None, **kw):
        got[mode] = sets
        return {
            "complete": True,
            "sets": [{"kind": k, "set": n, "filled": 0, "cards": []} for k in sets for n in sets[k]],
        }

    monkeypatch.setattr(m, "survey", fake_survey)
    assert m.main() == 0
    assert got["hajime"]["support"] == [18, 19, 20] and got["hajime"]["memory"] == list(range(1, 21))
    out = json.loads((tmp_path / "o.json").read_text(encoding="utf-8"))
    assert out["not_refreshed"] == [
        {"mode": "hajime", "kind": "support", "sets": list(range(1, 18)), "read_at": "2026-12-13 10:00:00"}
    ]
    assert "这次没刷新：初 支援卡 1–17 号（7 天内读过，上次 12-13）" in capsys.readouterr().out


def test_refresh_kw_last_read_is_from_sets_left_unread(tmp_path, monkeypatch):
    """N345 审查：3 号 12-09 补读过、其余 12-05；12-13 读到期的 1、2、4–17，没刷新的只有 3 号，写「上次 12-09」不是 12-05。"""
    from datetime import datetime

    from hiro.cli.store import Store

    st = Store(tmp_path / "hiro.db")
    rows = _prev("hajime", "support", [n for n in range(1, 21) if n != 3], read_at="2026-12-05 10:00:00")
    rows += _prev("hajime", "support", [3], read_at="2026-12-09 10:00:00")
    st.save_snapshot("formations", rows, "t", scanned_at="2026-12-09 10:00:00")
    monkeypatch.setattr("hiro.cli.cmd_run._wrote_formation_since", lambda at, mode: False)
    kw = m._refresh_kw(7, now=datetime(2026, 12, 13, 10, 0), store=st)
    assert kw["sets_for"]("hajime")["support"] == [n for n in range(1, 21) if n != 3]
    assert kw["read_at"]("hajime", "support", [3]) == "2026-12-09 10:00:00"


def test_not_refreshed_text_keeps_one_clause():
    """N345 审查：运行现状页按顶层「；」把结果拆行，这句里不能有顶层「；」。"""
    items = [{"mode": "hajime", "kind": k, "sets": list(range(1, 18)), "read_at": "2026-12-10 10:00:00"}
             for k in ("support", "memory")]  # fmt: skip
    text = m.not_refreshed_text(items, 7)
    assert "；" not in text and "初 支援卡 1–17 号" in text and "初 回忆 1–17 号" in text
