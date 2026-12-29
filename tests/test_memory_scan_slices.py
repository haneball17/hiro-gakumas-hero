"""多片回忆扫描（设计 5.4 / D6 / D12）：选择页里逐片设筛选 → 扫 → 最后恢复筛选、退出；结果按片入库。"""

import json

from hiro import memory_scan
from hiro.cli.store import Store

import pytest


class P:
    def __init__(self):
        self.t, self.cancels, self.log = 0.0, 0, []

    def clock(self):
        return self.t

    def cancel(self):
        self.cancels += 1
        self.log.append("cancel")
        return True


@pytest.fixture
def fakes(monkeypatch):
    from hiro.produce import memory_filter, memory_picker

    p = P()
    monkeypatch.setattr(memory_filter, "read_state", lambda pk: (pk.log.append("read"), {"sort": "アイドル"})[1])
    monkeypatch.setattr(memory_filter, "apply_slice", lambda pk, k: pk.log.append(f"apply {k}"))
    monkeypatch.setattr(
        memory_filter, "restore", lambda pk, st, **kw: (pk.log.append(f"restore {st['sort']}"), True)[1]
    )

    def fake_scan(pk, out, *, known=None, deadline=None, close=True, **kw):
        assert close is False
        key = pk.log[-1].split()[-1]
        pk.log.append(f"scan {key} known={known is not None}")
        pk.t += 50
        stopped = "budget" if deadline is not None and pk.t >= deadline else None
        return {"entries": [{"card": {"card_id": key}}] * 2, "complete": stopped is None, "new": 1, "stopped": stopped}

    monkeypatch.setattr(memory_picker, "scan", fake_scan)
    monkeypatch.setattr(memory_scan, "_sort_confirmed", lambda pk: (True, ""))  # 每片设完筛选后排序核对通过（#454）
    return p


def test_scans_each_slice_then_restores_and_cancels(fakes, tmp_path):
    out = memory_scan.scan_slices(fakes, ["sense:hif", "common:hif"], tmp_path, known_for=lambda k: None)
    assert fakes.log == ["read", "apply sense:hif", "scan sense:hif known=False", "apply common:hif",
                         "scan common:hif known=False", "restore アイドル", "cancel"]  # fmt: skip
    assert [s["key"] for s in out["slices"]] == ["sense:hif", "common:hif"] and out["complete"] and out["restored"]
    assert out["slices"][0]["mode"] == "full"


def test_incremental_and_budget_leave_rest_pending(fakes, tmp_path):
    out = memory_scan.scan_slices(fakes, ["sense:hif", "common:hif", "sense:nia"], tmp_path,
                                  known_for=lambda k: object(), budget_s=60)  # fmt: skip
    assert [s["key"] for s in out["slices"]] == ["sense:hif", "common:hif"]
    assert out["slices"][0]["mode"] == "incremental" and out["slices"][1]["complete"] is False
    # 预算到了没读完的 common:hif 也留在待补里（终审 I3）
    assert out["pending"] == ["common:hif", "sense:nia"] and not out["complete"]
    assert fakes.log[-2:] == ["restore アイドル", "cancel"]


def test_import_saves_each_slice(tmp_path, monkeypatch):
    from hiro.cli import cmd_info

    st = Store(tmp_path / "hiro.db")
    monkeypatch.setattr(cmd_info, "open_store", lambda: st)
    inv = {"slices": [{"key": "sense:hif", "mode": "full", "complete": True, "entries": [{"card": {"card_id": "a"}}]},
                      {"key": "common:hif", "mode": "incremental", "complete": True, "entries": []}],
           "context": {"empty": True}, "scanned_at": "2026-11-26 05:00:00"}  # fmt: skip
    r = cmd_info.import_inventory("memories", inv, source="scan:x")
    assert r["count"] == 1 and r["slices"] == 2
    cov = st.slice_coverage()
    assert set(cov) == {"sense:hif", "common:hif"} and cov["sense:hif"]["context"] == {"empty": True}


def test_incremental_scan_that_reads_to_the_end_counts_as_full(tmp_path, monkeypatch):
    """第一次扫一片时资料库是空的，增量补扫不会因为「连续已知」停下、一路读到底：算全读（D16 才认这一片）。"""
    from hiro.cli import cmd_info

    st = Store(tmp_path / "hiro.db")
    monkeypatch.setattr(cmd_info, "open_store", lambda: st)
    inv = {"slices": [{"key": "sense:hif", "mode": "incremental", "complete": True, "stopped": None, "entries": [{"card": {"card_id": "a"}}]},
                      {"key": "common:hif", "mode": "incremental", "complete": True, "stopped": "known", "entries": []}]}  # fmt: skip
    cmd_info.import_inventory("memories", inv, source="scan:x")
    cov = st.slice_coverage()
    assert cov["sense:hif"]["full_at"] and cov["sense:hif"]["mode"] == "full"
    assert cov["common:hif"]["full_at"] is None and cov["common:hif"]["mode"] == "incremental"


def test_slice_rejected_when_card_plans_do_not_match(fakes, tmp_path):
    """终审 C2：筛选点错了（比如重置后其实是全不勾）读到的就不是这一片：按技能卡的流派核对，对不上的超过 1 格且超过一成就
    不入库、停下（照样恢复筛选、退出）。"""
    plans = {"sense:hif": "ProducePlanType_Plan2", "common:hif": "ProducePlanType_Common"}  # sense 片里全是 ロジック 卡
    out = memory_scan.scan_slices(fakes, ["sense:hif", "common:hif"], tmp_path, known_for=lambda k: None,
                                  plan_of=lambda cid: plans.get(cid))  # fmt: skip
    s = out["slices"][0]
    assert s["key"] == "sense:hif" and s["rejected"] and not out["complete"]
    assert out["pending"] == ["sense:hif", "common:hif"] and fakes.log[-2:] == ["restore アイドル", "cancel"]


def test_import_skips_rejected_slice(tmp_path, monkeypatch):
    from hiro.cli import cmd_info

    st = Store(tmp_path / "hiro.db")
    monkeypatch.setattr(cmd_info, "open_store", lambda: st)
    inv = {
        "slices": [
            {
                "key": "sense:hif",
                "mode": "full",
                "complete": True,
                "rejected": "流派对不上",
                "entries": [{"card": {"card_id": "a"}}],
            }
        ]
    }
    r = cmd_info.import_inventory("memories", inv, source="scan:x")
    assert r["slices"] == 0 and st.slice_coverage() == {}


def test_known_for_full_reads_unfinished_or_offset_slices(tmp_path):
    """终审 I3 / I4：这一片还没完整读过（之前被预算打断），或者上次是带偏移读的（没从空编成进），增量补扫读不全 / 签名对不上：
    这两种都全读；完整读过、属性是本身的才增量。"""
    st = Store(tmp_path / "hiro.db")
    st.save_slice("sense:hif", [{"card": {"card_id": "a"}}], mode="full", complete=True, context={"empty": True})
    st.save_slice(
        "logic:hif", [{"card": {"card_id": "b"}}], mode="incremental", complete=False, context={"empty": True}
    )
    st.save_slice("common:hif", [{"card": {"card_id": "c"}}], mode="full", complete=True, context={"empty": False})
    assert memory_scan.known_for_slice(st, "sense:hif") is not None
    assert memory_scan.known_for_slice(st, "logic:hif") is None
    assert memory_scan.known_for_slice(st, "common:hif") is None
    assert memory_scan.known_for_slice(st, "anomaly:hif") is None


def test_known_for_full_reads_slices_not_fully_read_for_too_long(tmp_path):
    """N344（12-15 用户定）：一键全收集的回忆缺省改增量，每片距上次完整全读超过 7 天自动全读。
    看的是 full_at（只有完整全读才更新），中间的增量补扫不算；不给 full_after 时照旧（开局前补扫等不受影响）。"""
    from datetime import datetime, timedelta

    st = Store(tmp_path / "hiro.db")
    ctx = {"empty": True}
    rows = [{"card": {"card_id": "a"}}]
    st.save_slice("sense:hif", rows, mode="full", complete=True, context=ctx, scanned_at="2026-12-01 10:00:00")
    st.save_slice("sense:hif", rows, mode="incremental", complete=True, context=ctx, scanned_at="2026-12-07 10:00:00")
    week = timedelta(days=7)
    assert memory_scan.known_for_slice(st, "sense:hif", full_after=week, now=datetime(2026, 12, 8, 10, 0, 1)) is None
    assert memory_scan.known_for_slice(st, "sense:hif", full_after=week, now=datetime(2026, 12, 8, 9, 59)) is not None
    assert memory_scan.known_for_slice(st, "sense:hif", now=datetime(2026, 12, 30)) is not None


def test_full_after_also_full_reads_when_whole_table_is_newer(tmp_path):
    """N344 审查：整表扫描（按片筛选出错后的退路）比这片的完整基线新时，出方案 / 资料库用整表，增量补扫进片里的新回忆看不到；
    缺省增量以后要等 7 天才自愈。按时间全读（一键全收集）时这种片也全读。"""
    from datetime import datetime, timedelta

    st = Store(tmp_path / "hiro.db")
    ctx = {"empty": True}
    st.save_slice("sense:hif", [{"card": {"card_id": "a"}}], mode="full", complete=True, context=ctx,
                  scanned_at="2026-12-08 10:00:00")  # fmt: skip
    st.save_snapshot("memories", [{"card": "whole"}], "whole", scanned_at="2026-12-10 20:00:00")
    now = datetime(2026, 12, 12, 10, 0)
    assert memory_scan.known_for_slice(st, "sense:hif", full_after=timedelta(days=7), now=now) is None
    assert memory_scan.known_for_slice(st, "sense:hif", now=now) is not None  # 开局前补扫等照旧


def test_main_wires_full_after_and_fresh_skip(monkeypatch):
    """N344 审查：--full-after-days 要真的传到每片的判断里；12 小时内读完跳过只在 --skip-fresh（一键全收集 --full 续跑）时。"""
    from datetime import timedelta

    seen = []
    monkeypatch.setattr(
        memory_scan, "_known_for", lambda key, empty, full_after=None: seen.append((key, empty, full_after))
    )
    monkeypatch.setattr(memory_scan, "_fresh_for", lambda keys, empty: dict.fromkeys(keys, "1 小时前"))
    p = memory_scan.build_parser()
    known_for, fresh = memory_scan.slice_deciders(
        p.parse_args(["scan", "--slices", "all", "--incremental", "--full-after-days", "7"]), ["sense:hif"], True, True
    )
    known_for("sense:hif")
    assert seen == [("sense:hif", True, timedelta(days=7))] and fresh == {}
    known_for, fresh = memory_scan.slice_deciders(p.parse_args(["scan", "--slices", "all"]), ["sense:hif"], True, True)
    assert known_for("sense:hif") is None and fresh == {}  # 手动「全读回忆」：12 片全部重读
    _k, fresh = memory_scan.slice_deciders(
        p.parse_args(["scan", "--slices", "all", "--skip-fresh"]), ["sense:hif"], True, True
    )
    assert fresh == {"sense:hif": "1 小时前"}
    _k, fresh = memory_scan.slice_deciders(
        p.parse_args(["scan", "--slices", "all", "--skip-fresh"]), ["sense:hif"], True, False
    )
    assert fresh == {}  # 续扫开关关着：不跳过


def test_scan_cli_takes_full_after_days():
    a = memory_scan.build_parser().parse_args(["scan", "--slices", "all", "--incremental", "--full-after-days", "7"])
    assert a.full_after_days == 7
    assert memory_scan.build_parser().parse_args(["scan"]).full_after_days is None


def test_finished_slices_handed_out_before_a_later_slice_fails(fakes, tmp_path, monkeypatch):
    """终审 I2：第 2 片出错时，第 1 片已经交出去（main 每片落盘，任务失败也能入库），筛选照样恢复。"""
    from hiro.produce import memory_filter

    def apply(pk, k):
        pk.log.append(f"apply {k}")
        if k == "common:hif":
            raise memory_filter.MemoryFilterError("弹窗没出来")

    monkeypatch.setattr(memory_filter, "apply_slice", apply)
    got = []
    # N43 / #173 review：设筛选出错不再抛出，正常收尾（恢复筛选），结果里写明原因和筛选有没有重置，不算完整
    out = memory_scan.scan_slices(fakes, ["sense:hif", "common:hif"], tmp_path, known_for=lambda k: None,
                                  plan_of=lambda cid: None, on_slice=got.append)  # fmt: skip
    assert [r["key"] for r in got] == ["sense:hif"] and fakes.log[-2:] == ["restore アイドル", "cancel"]
    assert out["filter_error"] == "弹窗没出来" and out["complete"] is False and "common:hif" in out["pending"]


def test_progress_writer_saves_after_each_slice(tmp_path):
    out = tmp_path / "out.json"
    w = memory_scan.slices_progress_writer(out, {"empty": True})
    w({"key": "sense:hif", "entries": [], "complete": True})
    first = json.loads(out.read_text(encoding="utf-8"))
    w({"key": "common:hif", "entries": [], "complete": True})
    second = json.loads(out.read_text(encoding="utf-8"))
    assert [s["key"] for s in first["slices"]] == ["sense:hif"] and len(second["slices"]) == 2
    assert second["context"] == {"empty": True} and second["partial"] is True


def test_restore_failure_closes_popup_before_leaving(fakes, tmp_path, monkeypatch):
    from hiro.produce import memory_filter

    def bad_restore(pk, st, **kw):
        pk.log.append("restore")
        raise memory_filter.MemoryFilterError("找不到入手")

    monkeypatch.setattr(memory_filter, "restore", bad_restore)
    monkeypatch.setattr(memory_filter, "close_popup", lambda pk: (pk.log.append("close_popup"), True)[1])
    out = memory_scan.scan_slices(fakes, ["sense:hif"], tmp_path, known_for=lambda k: None, plan_of=lambda c: None)
    assert fakes.log[-3:] == ["restore", "close_popup", "cancel"] and out["restored"] is False


def test_empty_slice_recorded_as_full_zero_and_scan_continues(fakes, tmp_path, monkeypatch):
    from hiro.produce import memory_filter

    def apply(pk, k):
        pk.log.append(f"apply {k}")
        if k == "common:hif":
            raise memory_filter.EmptySlice("条件に当てはまるメモリーがありません")

    monkeypatch.setattr(memory_filter, "apply_slice", apply)
    out = memory_scan.scan_slices(
        fakes, ["common:hif", "sense:hif"], tmp_path, known_for=lambda k: None, plan_of=lambda c: None
    )
    first, second = out["slices"]
    assert first == {
        "key": "common:hif",
        "mode": "full",
        "complete": True,
        "entries": [],
        "new": 0,
        "stopped": None,
        "empty": True,
    }
    assert second["key"] == "sense:hif" and out["pending"] == [] and out["complete"]


def test_picker_closed_mid_slice_stops_and_touches_nothing(fakes, tmp_path, monkeypatch):
    """#116 审查严重 1：某一片扫描中选择页关了（scan 打上 formation_may_have_changed）：立即停，不设下一片、不恢复、不关弹窗、
    不点キャンセル（保留现场给人核对），标记交给调用方。"""
    from hiro.produce import memory_filter, memory_picker

    monkeypatch.setattr(memory_filter, "close_popup", lambda pk: (pk.log.append("close_popup"), True)[1])

    def closing_scan(pk, out, **kw):
        pk.log.append("scan")
        pk.formation_may_have_changed = True
        return {"entries": [{"card": {"card_id": "x"}}], "complete": False, "new": 1, "stopped": None,
                "formation_may_have_changed": True}  # fmt: skip

    monkeypatch.setattr(memory_picker, "scan", closing_scan)
    out = memory_scan.scan_slices(
        fakes, ["sense:hif", "common:hif"], tmp_path, known_for=lambda k: None, plan_of=lambda c: None
    )
    assert fakes.log == ["read", "apply sense:hif", "scan"]
    assert out["formation_may_have_changed"] is True and not out["complete"] and out["restored"] is False


def test_incremental_after_unfinished_scan_reads_full(tmp_path):
    """#116 第二轮审查重要 2：完整读过，但最近一次增量被预算打断（complete=False）：下一次要全读，不然顶部 3 格已知就停、
    中断处以下的新回忆永远补不进来。当前编成上下文和库里的不同（一个空编成、一个不是）也要全读。"""
    st = Store(tmp_path / "hiro.db")
    st.save_slice("sense:hif", [{"card": {"card_id": "a"}}], mode="full", complete=True, context={"empty": True})
    assert memory_scan.known_for_slice(st, "sense:hif") is not None
    st.save_slice(
        "sense:hif", [{"card": {"card_id": "b"}}], mode="incremental", complete=False, context={"empty": True}
    )
    assert memory_scan.known_for_slice(st, "sense:hif") is None
    st.save_slice("logic:hif", [{"card": {"card_id": "c"}}], mode="full", complete=True, context={"empty": True})
    assert memory_scan.known_for_slice(st, "logic:hif", empty=False) is None


def test_filter_reset_reported_only_when_it_happened(fakes, tmp_path, monkeypatch):
    """#116 第二轮审查（第一轮 4 的另一半）：restore 出错、没点到重置时，不能说「筛选已重置」。"""
    from hiro.produce import memory_filter

    def bad_restore(pk, st, **kw):
        raise memory_filter.MemoryFilterError("找不到入手")

    monkeypatch.setattr(memory_filter, "restore", bad_restore)
    monkeypatch.setattr(memory_filter, "close_popup", lambda pk: True)
    out = memory_scan.scan_slices(fakes, ["sense:hif"], tmp_path, known_for=lambda k: None, plan_of=lambda c: None)
    assert out["filter_reset"] is False and out["restored"] is False

    def good_restore(pk, st, report=None):
        if report is not None:
            report["filter_reset"] = True
        return True

    monkeypatch.setattr(memory_filter, "restore", good_restore)
    out = memory_scan.scan_slices(fakes, ["sense:hif"], tmp_path, known_for=lambda k: None, plan_of=lambda c: None)
    assert out["filter_reset"] is True and out["restored"] is True


def test_left_picker_mid_slice_keeps_partial_and_touches_nothing(fakes, tmp_path, monkeypatch):
    """#255 审查：某一片扫描中进了回忆详情页、退不回（LeftPicker）：这一片已读的照样交出去（标没读完），然后停；
    不恢复排序 / 筛选、不点キャンセル（都会在详情页上盲点），结果里写 left_picker 交给 main（以 LEFT_PICKER_EXIT 停下）。"""
    from hiro.produce import memory_filter, memory_picker

    monkeypatch.setattr(memory_filter, "close_popup", lambda pk: (pk.log.append("close_popup"), True)[1])

    def leaving_scan(pk, out, **kw):
        pk.log.append("scan")
        out.write_text(json.dumps({"entries": [{"card": {"card_id": "x"}}]}), encoding="utf-8")  # 出事前已读一格
        raise memory_picker._left_picker(pk, "进了回忆详情页")

    monkeypatch.setattr(memory_picker, "scan", leaving_scan)
    got = []
    out = memory_scan.scan_slices(
        fakes,
        ["sense:hif", "common:hif"],
        tmp_path,
        known_for=lambda k: None,
        plan_of=lambda c: None,
        on_slice=got.append,
    )
    assert fakes.log == ["read", "apply sense:hif", "scan"] and fakes.cancels == 0
    assert out["left_picker"] == "进了回忆详情页" and not out["complete"] and out["restored"] is False
    assert [x["key"] for x in out["slices"]] == ["sense:hif"] and out["slices"][0]["complete"] is False
    assert len(got) == 1 and got[0]["entries"] == [{"card": {"card_id": "x"}}]  # 已读的那一格交出去了
    assert out["pending"] == ["sense:hif", "common:hif"]


def test_left_picker_before_writing_ignores_stale_slice_file(fakes, tmp_path, monkeypatch):
    """CodeRabbit #255：这一片还没写文件就进了详情页（滑回顶部时）：同名旧文件里的条目不能当成这次读到的。"""
    from hiro.produce import memory_picker

    (tmp_path / "slice-sense-hif.json").write_text(
        json.dumps({"entries": [{"card": {"card_id": "old"}}]}), encoding="utf-8"
    )

    def leaving_scan(pk, out, **kw):
        raise memory_picker._left_picker(pk, "进了回忆详情页")

    monkeypatch.setattr(memory_picker, "scan", leaving_scan)
    out = memory_scan.scan_slices(fakes, ["sense:hif"], tmp_path, known_for=lambda k: None, plan_of=lambda c: None)
    assert out["slices"][0]["entries"] == [] and out["left_picker"]


# ---- 低等级账号（设计 2026-12-03 low-level-account-fallback 5.1）


def test_split_locked_skips_slices_of_locked_modes():
    from hiro import memory_scan

    arch = {"modes": {"hif": {"state": "locked", "hint": "親愛度Lv27で解放"}}}
    keys = ["sense:hajime", "sense:hif", "logic:nia", "logic:hif"]
    scan, skipped = memory_scan.split_locked(keys, arch)
    assert scan == ["sense:hajime", "logic:nia"]
    assert skipped == [{"key": "sense:hif", "reason": "locked", "hint": "親愛度Lv27で解放"},
                       {"key": "logic:hif", "reason": "locked", "hint": "親愛度Lv27で解放"}]  # fmt: skip


def test_pick_empty_set_ignores_locked_modes():
    from hiro import memory_scan

    rows = [
        {"mode": "hif", "kind": "memory", "set": 19, "filled": 0},
        {"mode": "nia", "kind": "memory", "set": 3, "filled": 2},
    ]
    arch = {"modes": {"hif": {"state": "locked", "hint": "x"}}}
    assert memory_scan.pick_empty_set(rows, "hajime") == ("hif", 19)  # 不看档案：H.I.F 19 号是空的
    assert memory_scan.pick_empty_set(rows, "hajime", arch) is None  # H.I.F 锁着：不挑它，从当前编成进


def test_import_records_locked_slices_as_complete_empty(tmp_path, monkeypatch):
    """终审 Important 2：没解锁模式的片在下游（覆盖率、出方案、开局补扫）不能当成「没扫过」：记成全读、0 份。"""
    monkeypatch.setenv("HIRO_HOME", str(tmp_path / "home"))
    from hiro.cli.cmd_info import import_inventory
    from hiro.cli.store import open_store

    open_store().save_unlocks({"modes": {"hif": {"state": "locked", "hint": "x"}}})  # 扫描时按档案跳过：档案里是锁着的
    inv = {"slices": [], "pending": [], "skipped": [{"key": "sense:hif", "reason": "locked", "hint": "x"}]}
    got = import_inventory("memories", inv, source="t")
    assert got["skipped"] == ["sense:hif"]
    cov = open_store().slice_coverage()
    assert cov["sense:hif"]["complete"] and cov["sense:hif"]["mode"] == "full"
    assert cov["sense:hif"]["context"].get("locked_skip") is True  # 模式解锁时据此清掉


def test_locked_skip_import_rechecks_archive_and_keeps_entries(tmp_path, monkeypatch):
    """#371 CodeRabbit：锁住跳过的片入库前复查——档案里那个模式已开放就不写空片；已有条目的片不被空片覆盖。"""
    monkeypatch.setenv("HIRO_HOME", str(tmp_path / "home"))
    from hiro.cli.cmd_info import import_inventory
    from hiro.cli.store import open_store

    st = open_store()
    st.save_unlocks({"modes": {"hif": {"state": "open", "hint": None}, "nia": {"state": "locked", "hint": "x"}}})
    entry = {"card": {"card_id": "c-1", "upgrade": 0}, "stats": {}}
    st.save_slice("common:nia", [entry], mode="full", complete=True, context={}, scanned_at="2026-12-01 00:00:00")
    inv = {"slices": [], "pending": [], "skipped": [{"key": "sense:hif", "reason": "locked", "hint": "x"},
                                                    {"key": "common:nia", "reason": "locked", "hint": "x"}]}  # fmt: skip
    import_inventory("memories", inv, source="t")
    cov = open_store().slice_coverage()
    assert "sense:hif" not in cov  # 档案里 H.I.F 已开放：不写空片
    assert cov["common:nia"]["count"] == 1  # 已有条目：不覆盖


# ---- N218（12-04 rc.1）：扫描中途选择页被关（编成没被改）


def _abort_first(monkeypatch, fakes):
    from hiro.produce import memory_picker

    def fake_scan(pk, out, *, known=None, deadline=None, close=True, **kw):
        key = pk.log[-1].split()[-1]
        pk.log.append(f"scan {key}")
        if key == "logic:hajime":
            return {"entries": [{"card": {"card_id": f"{key}-{i}"}} for i in range(3)], "complete": False, "new": 1,
                    "stopped": None, "aborted": "第 3 页后列表滑不动，而且画面不是回忆选择页了", "picker_closed": True}  # fmt: skip
        return {"entries": [{"card": {"card_id": key}}], "complete": True, "new": 1, "stopped": None}

    monkeypatch.setattr(memory_picker, "scan", fake_scan)


def test_picker_closed_mid_scan_reopens_and_continues(fakes, tmp_path, monkeypatch):
    _abort_first(monkeypatch, fakes)
    reopened = []
    out = memory_scan.scan_slices(fakes, ["logic:hajime", "logic:nia"], tmp_path, known_for=lambda k: None,
                                  reopen=lambda: reopened.append(1) or True)  # fmt: skip
    assert reopened == [1]
    assert "scan logic:nia" in fakes.log  # 下一片照扫
    assert out["pending"] == ["logic:hajime"] and out["filter_error"] is None  # 被关的那片留待补扫


def test_picker_closed_and_cannot_reopen_stops_without_touching_filter(fakes, tmp_path, monkeypatch):
    _abort_first(monkeypatch, fakes)
    out = memory_scan.scan_slices(fakes, ["logic:hajime", "logic:nia"], tmp_path, known_for=lambda k: None,
                                  reopen=lambda: False)  # fmt: skip
    assert "apply logic:nia" not in fakes.log  # 不在选择页了：不去点排序按钮（原来报「ソート・フィルタ弹窗没出来」）
    assert "restore アイドル" not in fakes.log and "cancel" not in fakes.log  # 也不在别的页面上盲点恢复 / キャンセル
    # 没能确认编成没被改：按「编成可能被改」交给人核对（退出码 5），不说成「进了详情页、编成没变」（#380 CodeRabbit）
    assert out["formation_may_have_changed"] and out["left_picker"] is None
    assert out["pending"] == ["logic:hajime", "logic:nia"]


class _Dev:
    def __init__(self):
        self.clicks = []

    def shoot(self):
        return "img"

    def click(self, x, y):
        self.clicks.append((x, y))

    def sleep(self, s):
        pass

    def ocr(self, img):
        return []


def _menu(monkeypatch, number=18, mode="hajime", empty=True):
    from hiro.produce import formation_menu as fm

    monkeypatch.setattr(fm, "read_menu", lambda img, texts: {"mode": mode, "tab": "memory", "number": number})
    monkeypatch.setattr(fm, "read_memory_icons", lambda img: [{"empty": empty}] * 4)


def test_reopen_rechecks_formation_before_second_tap(monkeypatch):
    """#380 CodeRabbit：第一下没打开、要补点前重新核对编成页；画面变了（编成号不对）就不补点。"""
    from hiro.produce import formation_menu as fm

    where = {"mode": "hajime", "set": 3, "used": 18, "used_mode": "hajime", "empty": True}
    numbers = iter([18, 17, 17, 17, 17])
    monkeypatch.setattr(
        fm, "read_menu", lambda img, texts: {"mode": "hajime", "tab": "memory", "number": next(numbers)}
    )
    monkeypatch.setattr(fm, "read_memory_icons", lambda img: [{"empty": True}] * 4)
    dev = _Dev()
    assert memory_scan.make_reopen(dev, where, ready=lambda img: False)() is False
    assert dev.clicks == [fm.MEMORY_TILES[0]]  # 只点了第一下


def test_reopen_picker_only_when_same_empty_set(monkeypatch):
    from hiro.produce import formation_menu as fm

    where = {"mode": "hajime", "set": 3, "used": 18, "used_mode": "hajime", "empty": True}
    _menu(monkeypatch)
    dev = _Dev()
    assert memory_scan.make_reopen(dev, where, ready=lambda img: True)() is True
    assert dev.clicks == [fm.MEMORY_TILES[0]]


@pytest.mark.parametrize(
    "kw, where_empty", [({"number": 17}, True), ({"empty": False}, True), ({"mode": "nia"}, True), ({}, False)]
)
def test_reopen_picker_refuses_when_unsure(monkeypatch, kw, where_empty):
    """不是同一个编成号 / 编成里有东西了（可能被改）/ 模式不对 / 不是从空编成进来的：都不重开，一下都不点。"""
    where = {"mode": "hajime", "set": 3, "used": 18, "used_mode": "hajime", "empty": where_empty}
    _menu(monkeypatch, **kw)
    dev = _Dev()
    assert memory_scan.make_reopen(dev, where, ready=lambda img: True)() is False and dev.clicks == []


def test_misaligned_abort_with_picker_open_just_moves_on(fakes, tmp_path, monkeypatch):
    """#380 CodeRabbit：「回滑后仍对不上」的 aborted 选择页还开着：照原来接着扫下一片，不去重开、不停。"""
    from hiro.produce import memory_picker

    def fake_scan(pk, out, *, known=None, deadline=None, close=True, **kw):
        key = pk.log[-1].split()[-1]
        pk.log.append(f"scan {key}")
        if key == "logic:hajime":
            return {"entries": [], "complete": False, "new": 0, "stopped": None, "aborted": "第 2 页和上一页对不上"}
        return {"entries": [], "complete": True, "new": 0, "stopped": None}

    monkeypatch.setattr(memory_picker, "scan", fake_scan)
    reopened = []
    out = memory_scan.scan_slices(fakes, ["logic:hajime", "logic:nia"], tmp_path, known_for=lambda k: None,
                                  reopen=lambda: reopened.append(1) or True)  # fmt: skip
    assert reopened == [] and "scan logic:nia" in fakes.log and out["left_picker"] is None


def test_closed_slice_still_gets_plan_check(fakes, tmp_path, monkeypatch):
    """#380 CodeRabbit：被关的那片也要过流派核对，读错片的行标 rejected、不入库。"""
    _abort_first(monkeypatch, fakes)
    out = memory_scan.scan_slices(fakes, ["logic:hajime", "logic:nia"], tmp_path, known_for=lambda k: None,
                                  reopen=lambda: True, plan_of=lambda e: "sense")  # fmt: skip
    assert out["slices"][0].get("rejected")


def test_reopen_raising_keeps_scene(fakes, tmp_path, monkeypatch):
    """#380 CodeRabbit：重开时出异常，收尾不能再去点恢复 / キャンセル（先把「停在原地」设好）。"""
    _abort_first(monkeypatch, fakes)

    def boom():
        raise RuntimeError("截图失败")

    out = memory_scan.scan_slices(fakes, ["logic:hajime", "logic:nia"], tmp_path, known_for=lambda k: None, reopen=boom)
    assert "restore アイドル" not in fakes.log and "cancel" not in fakes.log
    assert out["formation_may_have_changed"]  # 重开出异常也按「编成可能被改」停下，补扫外层不会接着开局


def test_progress_write_raising_marks_formation_unverified(fakes, tmp_path, monkeypatch):
    """#380 CodeRabbit：写进度出异常时，picker 上已经打了「编成可能被改」，外层据此保留现场（退出码 5）。"""
    _abort_first(monkeypatch, fakes)

    def bad_progress(rec):
        raise OSError("磁盘满")

    with pytest.raises(OSError):
        memory_scan.scan_slices(fakes, ["logic:hajime"], tmp_path, known_for=lambda k: None, reopen=lambda: True,
                                on_slice=bad_progress)  # fmt: skip
    assert fakes.formation_may_have_changed is True and "cancel" not in fakes.log


def test_reopen_refuses_unknown_mode(monkeypatch):
    """#380 CodeRabbit：进来时 / 现在都没认出模式（None）不能算同一个编成——编成号各模式重复，认不出就不重开。"""
    where = {"mode": None, "set": 18, "used": None, "used_mode": None, "empty": True}
    _menu(monkeypatch, mode=None)
    dev = _Dev()
    assert memory_scan.make_reopen(dev, where, ready=lambda img: True)() is False and dev.clicks == []


def test_picker_gone_while_setting_filter_stops_and_touches_nothing(fakes, tmp_path, monkeypatch):
    """12-04：设筛选时发现画面已经回到编成页（PickerGone）：按「编成可能被改」停，不恢复排序、不关弹窗、不点キャンセル。"""
    from hiro.produce import memory_filter

    monkeypatch.setattr(memory_filter, "close_popup", lambda pk: (pk.log.append("close_popup"), True)[1])

    def apply(pk, k):
        pk.log.append(f"apply {k}")
        if k == "common:hif":
            raise memory_filter.PickerGone(memory_filter.PICKER_GONE)

    monkeypatch.setattr(memory_filter, "apply_slice", apply)
    got = []
    out = memory_scan.scan_slices(fakes, ["sense:hif", "common:hif", "logic:hif"], tmp_path, known_for=lambda k: None,
                                  plan_of=lambda cid: None, on_slice=got.append)  # fmt: skip
    assert fakes.log[-1] == "apply common:hif" and "restore" not in " ".join(fakes.log) and "cancel" not in fakes.log
    assert [r["key"] for r in got] == ["sense:hif"]
    assert (
        out["formation_may_have_changed"] is True
        and out["complete"] is False
        and "选择页已经关了" in out["filter_error"]
    )


def test_progress_says_which_slice_of_how_many(fakes, tmp_path, monkeypatch, capsys):
    """#454：大库存每片一百多张、片与片之间会重设筛选，看着像「扫了一百多张退出又重来」。进度写清第几片 / 共几片、片名、读了多少。"""
    from hiro.produce import memory_filter

    def apply(pk, k):
        pk.log.append(f"apply {k}")
        if k == "anomaly:hif":
            raise memory_filter.EmptySlice("没有")

    monkeypatch.setattr(memory_filter, "apply_slice", apply)
    memory_scan.scan_slices(fakes, ["sense:hif", "anomaly:hif", "logic:hajime"], tmp_path, known_for=lambda k: None,
                            plan_of=lambda cid: None)  # fmt: skip
    out = capsys.readouterr().out
    assert "回忆扫描 第 1 / 3 片（センス · H.I.F）：开始从头读" in out
    assert "回忆扫描 第 2 / 3 片（アノマリー · H.I.F）：这一片没有回忆" in out
    assert "回忆扫描 第 3 / 3 片（ロジック · 初）：读了" in out


# ---- #454：每页进度带片名、从断点接着扫 ----


def _rows(r0, r1, tag="m"):
    return [
        {"cell": [r, c], "slot": r * 3 + c, "card": {"card_id": f"{tag}{r}-{c}"}}
        for r in range(r0, r1)
        for c in range(3)
    ]


def _capture(monkeypatch, result):
    from hiro.produce import memory_picker

    calls = []

    def fake_scan(pk, out, *, known=None, deadline=None, close=True, label=None, resume=None, on_page=None, **kw):
        key = pk.log[-1].split()[-1]
        pk.log.append(f"scan {key}")
        calls.append({"key": key, "label": label, "resume": resume})
        return result(key, resume, on_page)

    monkeypatch.setattr(memory_picker, "scan", fake_scan)
    return calls


def _done(entries):
    return {"entries": entries, "complete": True, "new": len(entries), "stopped": None}


def test_each_slice_page_progress_gets_the_slice_label(fakes, tmp_path, monkeypatch):
    """#454：片内每页的进度行（驾驶舱显示最新一行）由 memory_picker.scan 打，要把「第几片 / 共几片（片名）」交给它。"""
    calls = _capture(monkeypatch, lambda k, r, p: _done([]))
    memory_scan.scan_slices(fakes, ["sense:hif", "logic:hajime"], tmp_path, known_for=lambda k: None,
                            plan_of=lambda c: None)  # fmt: skip
    assert [c["label"] for c in calls] == ["第 1 / 2 片（センス · H.I.F）", "第 2 / 2 片（ロジック · 初）"]


def test_resume_reads_on_from_last_row_and_merges(fakes, tmp_path, monkeypatch, capsys):
    """#454：上次全读到第 5 行（行号 4）停了：这次带 resume 读，结果 = 上次读的 1..4 行 + 这次读的第 0 行和第 4 行起，按格子排好、算全读。"""
    prior = _rows(0, 5)
    calls = _capture(monkeypatch, lambda k, r, p: {**_done(_rows(0, 1) + _rows(4, 8)), "resumed_from": 4})
    out = memory_scan.scan_slices(fakes, ["sense:hif"], tmp_path, known_for=lambda k: None, plan_of=lambda c: None,
                                  resume_for=lambda k: {"row": 4, "entries": prior})  # fmt: skip
    rec = out["slices"][0]
    assert calls[0]["resume"] == {"row": 4, "entries": prior}
    assert rec["mode"] == "full" and rec["complete"] and rec["resumed_from"] == 4
    assert [tuple(e["cell"]) for e in rec["entries"]] == [(r, c) for r in range(8) for c in range(3)]
    assert "回忆扫描 第 1 / 1 片（センス · H.I.F）：接着上次读到的第 5 行往下读" in capsys.readouterr().out


def test_resume_mismatch_falls_back_to_full_read(fakes, tmp_path, monkeypatch):
    """第 1 行或重叠行对不上（回忆有增减）：这一片不接着读，改从头全读一遍。"""

    def result(k, resume, p):
        if resume:
            return {"entries": _rows(0, 1), "complete": False, "new": 3, "stopped": "resume_mismatch"}
        return _done(_rows(0, 6, tag="n"))

    calls = _capture(monkeypatch, result)
    out = memory_scan.scan_slices(fakes, ["sense:hif"], tmp_path, known_for=lambda k: None, plan_of=lambda c: None,
                                  resume_for=lambda k: {"row": 4, "entries": _rows(0, 5)})  # fmt: skip
    assert [c["resume"] is not None for c in calls] == [True, False]
    rec = out["slices"][0]
    assert rec["complete"] and len(rec["entries"]) == 18 and "resumed_from" not in rec and out["complete"]


def test_incremental_slices_never_resume(fakes, tmp_path, monkeypatch):
    """增量补扫（资料库有完整基线）不用续读：连续已知就停，本来就快。"""
    calls = _capture(monkeypatch, lambda k, r, p: _done([]))
    asked = []
    memory_scan.scan_slices(fakes, ["sense:hif"], tmp_path, known_for=lambda k: object(), plan_of=lambda c: None,
                            resume_for=lambda k: asked.append(k) or {"row": 4, "entries": _rows(0, 5)})  # fmt: skip
    assert calls[0]["resume"] is None and asked == []


def test_fresh_slices_are_skipped_not_pending(fakes, tmp_path, monkeypatch, capsys):
    """#454：一键全收集（全读）中途停了再点：刚完整读过的片跳过，不从第 1 片重来；跳过的不算没扫完。"""
    calls = _capture(monkeypatch, lambda k, r, p: _done([]))
    out = memory_scan.scan_slices(fakes, ["sense:hif", "common:hif"], tmp_path, known_for=lambda k: None,
                                  plan_of=lambda c: None, fresh={"sense:hif": "2 小时前"})  # fmt: skip
    assert [c["key"] for c in calls] == ["common:hif"] and "apply sense:hif" not in fakes.log
    assert out["fresh"] == ["sense:hif"] and out["pending"] == [] and out["complete"]
    assert [s["key"] for s in out["slices"]] == ["common:hif"]
    assert "回忆扫描 第 1 / 2 片（センス · H.I.F）：2 小时前刚完整读过，这次跳过" in capsys.readouterr().out


def test_in_progress_slice_reported_each_page(fakes, tmp_path, monkeypatch):
    """#454：任务被停（进程被杀）时正在读的那一片也要能入库：每页把这一片目前读到的交给 on_progress（标没读完）。"""

    def result(k, resume, on_page):
        on_page({"entries": _rows(0, 1)})
        on_page({"entries": _rows(0, 1) + _rows(4, 6)})
        return _done(_rows(0, 1) + _rows(4, 8))

    _capture(monkeypatch, result)
    got = []
    memory_scan.scan_slices(fakes, ["sense:hif"], tmp_path, known_for=lambda k: None, plan_of=lambda c: None,
                            resume_for=lambda k: {"row": 4, "entries": _rows(0, 5)}, on_progress=got.append)  # fmt: skip
    assert [r["key"] for r in got] == ["sense:hif", "sense:hif"]
    assert all(r["complete"] is False and r["mode"] == "full" and r["stopped"] == "interrupted" for r in got)
    # 续读时合并好再交：上次的 1..3 行 + 这次的第 0 行（12 张）；再加这次的第 4、5 行（18 张）
    assert [len(r["entries"]) for r in got] == [12, 18]


def test_progress_writer_keeps_one_in_progress_slice(tmp_path):
    out = tmp_path / "out.json"
    w = memory_scan.slices_progress_writer(out, {"empty": True})
    w({"key": "sense:hif", "entries": [], "complete": True})
    w({"key": "common:hif", "entries": [1], "complete": False}, final=False)
    w({"key": "common:hif", "entries": [1, 2], "complete": False}, final=False)
    data = json.loads(out.read_text(encoding="utf-8"))
    assert [(s["key"], len(s["entries"])) for s in data["slices"]] == [("sense:hif", 0), ("common:hif", 2)]
    w({"key": "common:hif", "entries": [1, 2, 3], "complete": True})
    data = json.loads(out.read_text(encoding="utf-8"))
    assert [(s["key"], s["complete"]) for s in data["slices"]] == [("sense:hif", True), ("common:hif", True)]


def test_store_keeps_resume_point_of_unfinished_full_read(tmp_path):
    st = Store(tmp_path / "hiro.db")
    st.save_slice("sense:hif", _rows(0, 5), mode="full", complete=False, context={"empty": True})
    r = st.slice_resume("sense:hif")
    assert r["row"] == 4 and len(r["entries"]) == 15
    assert Store(tmp_path / "hiro.db").slice_resume("sense:hif")["row"] == 4  # 存在库里，换进程照样在
    st.save_slice("sense:hif", _rows(0, 8), mode="full", complete=True, context={"empty": True})
    assert st.slice_resume("sense:hif") is None  # 读完整了：清掉


def test_store_adds_resume_column_to_old_db(tmp_path):
    import sqlite3

    db = sqlite3.connect(tmp_path / "hiro.db")
    db.execute("CREATE TABLE slice_coverage (account TEXT NOT NULL, slice TEXT NOT NULL, scanned_at TEXT NOT NULL,"
               " full_at TEXT, mode TEXT NOT NULL, complete INTEGER, context TEXT, read INTEGER NOT NULL,"
               " added INTEGER NOT NULL, PRIMARY KEY (account, slice))")  # fmt: skip
    db.execute(
        "INSERT INTO slice_coverage VALUES ('', 'sense:hif', '2026-12-01 00:00:00', NULL, 'full', 0, '{}', 3, 3)"
    )
    db.commit()
    db.close()
    st = Store(tmp_path / "hiro.db")
    assert st.slice_resume("sense:hif") is None and st.slice_coverage()["sense:hif"]["complete"] is False


def test_resume_for_slice_needs_switch_and_empty_context(tmp_path, monkeypatch):
    """续读开关（12-08 matto 定缺省开）：环境变量 HIRO_MEMORY_SCAN_RESUME=0、设置 memory_scan_resume=false 或设置页取消勾选
    （memory_scan_resume_off=true）都能关。只在两次都从空编成读时续（签名才对得上）。"""
    monkeypatch.setenv("HIRO_HOME", str(tmp_path))
    monkeypatch.delenv("HIRO_MEMORY_SCAN_RESUME", raising=False)
    st = Store(tmp_path / "hiro.db")
    st.save_slice("sense:hif", _rows(0, 5), mode="full", complete=False, context={"empty": True})
    st.save_slice("logic:hif", _rows(0, 5), mode="full", complete=False, context={"empty": False})
    assert memory_scan.resume_for_slice(st, "sense:hif", empty=True)["row"] == 4  # 缺省开（没有设置文件）
    for off in ('{"memory_scan_resume": false}', '{"memory_scan_resume_off": true}'):
        (tmp_path / "settings.json").write_text(off, encoding="utf-8")
        assert memory_scan.resume_for_slice(st, "sense:hif", empty=True) is None, off
    (tmp_path / "settings.json").write_text('{"memory_scan_resume_off": false}', encoding="utf-8")
    assert memory_scan.resume_for_slice(st, "sense:hif", empty=True)["row"] == 4
    monkeypatch.setenv("HIRO_MEMORY_SCAN_RESUME", "0")
    assert memory_scan.resume_for_slice(st, "sense:hif", empty=True) is None
    monkeypatch.setenv("HIRO_MEMORY_SCAN_RESUME", "1")
    assert memory_scan.resume_for_slice(st, "sense:hif", empty=False) is None
    assert memory_scan.resume_for_slice(st, "logic:hif", empty=True) is None
    assert memory_scan.resume_for_slice(st, "anomaly:hif", empty=True) is None


def test_fresh_slices_only_recent_complete_full_reads(tmp_path, monkeypatch):
    from datetime import datetime

    monkeypatch.setenv("HIRO_MEMORY_SCAN_RESUME", "1")
    st = Store(tmp_path / "hiro.db")
    ctx = {"empty": True}
    st.save_slice("sense:hif", [], mode="full", complete=True, context=ctx, scanned_at="2026-12-08 10:00:00")
    st.save_slice("logic:hif", [], mode="full", complete=True, context=ctx, scanned_at="2026-12-07 10:00:00")
    st.save_slice("common:hif", _rows(0, 2), mode="full", complete=False, context=ctx, scanned_at="2026-12-08 11:00:00")
    st.save_slice(
        "anomaly:hif", [], mode="full", complete=True, context={"empty": False}, scanned_at="2026-12-08 11:00:00"
    )
    keys = ["sense:hif", "logic:hif", "common:hif", "anomaly:hif", "sense:nia"]
    got = memory_scan.fresh_slices(st, keys, empty=True, now=datetime(2026, 12, 8, 12, 30))
    assert got == {"sense:hif": "2 小时前"}
    monkeypatch.setenv("HIRO_MEMORY_SCAN_RESUME", "0")
    assert memory_scan.fresh_slices(st, keys, empty=True, now=datetime(2026, 12, 8, 12, 30)) == {}


@pytest.mark.parametrize("resume_on", [False, True])
def test_big_slice_under_budget_finishes_only_with_resume(fakes, tmp_path, monkeypatch, resume_on):
    """#454 复现：开局前补扫每次只有 3 分钟（约 60 张），一片 150 张。原来没读完的片下次从这片顶上全读，
    每次都在第 60 张左右停，这片永远补不完；续读时每次从上次停的行接着读，三次读完。"""
    from hiro.cli import cmd_info

    monkeypatch.setenv("HIRO_MEMORY_SCAN_RESUME", "1" if resume_on else "0")
    st = Store(tmp_path / "hiro.db")
    monkeypatch.setattr(cmd_info, "open_store", lambda: st)
    total_rows, per_run = 50, 60

    def result(k, resume, p):
        rows = [0, *range(resume["row"], total_rows)] if resume else list(range(total_rows))
        read = []
        for r in rows:
            read += _rows(r, r + 1)
            if len(read) >= per_run:
                return {"entries": read, "complete": False, "new": len(read), "stopped": "budget",
                        **({"resumed_from": resume["row"]} if resume else {})}  # fmt: skip
        return {**_done(read), **({"resumed_from": resume["row"]} if resume else {})}

    _capture(monkeypatch, result)
    for _ in range(3):  # 续读：60 + 57 + 42 张，三次读完
        out = memory_scan.scan_slices(
            fakes, ["sense:hif"], tmp_path, known_for=lambda k: memory_scan.known_for_slice(st, k),
            plan_of=lambda c: None, resume_for=lambda k: memory_scan.resume_for_slice(st, k, empty=True))  # fmt: skip
        cmd_info.import_inventory("memories", {**out, "context": {"empty": True}}, source="scan:t")
    cov = st.slice_coverage()["sense:hif"]
    assert cov["complete"] is resume_on and bool(cov["full_at"]) is resume_on
    if resume_on:
        assert cov["count"] == total_rows * 3


def test_finish_line_says_how_many_slices_and_what_is_left():
    """#454：扫描结束时最后一行（驾驶舱「当前进度」和结束后的卡片都显示它）写清读完几片、还剩哪几片、为什么停、再扫会接着补。"""
    inv = {"slices": [{"key": "sense:hif", "complete": True, "entries": [1] * 120, "new": 3},
                      {"key": "logic:hif", "complete": False, "entries": [1] * 60, "new": None, "stopped": "budget"}],
           "pending": ["logic:hif", "common:hif"], "fresh": ["anomaly:hif"], "complete": False}  # fmt: skip
    line = memory_scan.finish_line(inv, total=4)
    assert line.startswith("回忆扫描结束：4 片里读完 2 片（1 片刚读过、跳过），这次读了 180 张")
    assert "还有 2 片没扫完（ロジック · H.I.F、共通 · H.I.F）" in line and "到了时间预算" in line
    assert "再扫一次会接着补" in line
    done = {
        "slices": [{"key": "sense:hif", "complete": True, "entries": [], "new": 0}],
        "pending": [],
        "complete": True,
    }
    assert memory_scan.finish_line(done, total=1) == "回忆扫描结束：1 片全部读完，这次读了 0 张"


def test_resume_mismatch_progress_is_not_merged_with_old_rows(fakes, tmp_path, monkeypatch):
    """对不上改从头读之后，每页交出去的就是这次从头读的，不再拼上次的行（拼了会把挪过位置的旧行当成这次的）。"""

    def result(k, resume, on_page):
        if resume:
            return {"entries": _rows(0, 1), "complete": False, "new": 3, "stopped": "resume_mismatch"}
        on_page({"entries": _rows(0, 2, tag="n")})
        return _done(_rows(0, 6, tag="n"))

    _capture(monkeypatch, result)
    got = []
    memory_scan.scan_slices(fakes, ["sense:hif"], tmp_path, known_for=lambda k: None, plan_of=lambda c: None,
                            resume_for=lambda k: {"row": 4, "entries": _rows(0, 5)}, on_progress=got.append)  # fmt: skip
    assert [len(r["entries"]) for r in got] == [6]


def test_left_picker_during_resume_keeps_old_rows(fakes, tmp_path, monkeypatch):
    """续读中进了回忆详情页退不回（LeftPicker）：交出去的这一片要拼上上次读的行，不然下次续读会缺中间那几行。"""
    from hiro.produce import memory_picker

    def fake_scan(pk, out, *, resume=None, **kw):
        pk.left_picker = True
        out.write_text(json.dumps({"entries": _rows(0, 1) + _rows(4, 6)}), encoding="utf-8")
        raise memory_picker.LeftPicker("进了详情页")

    monkeypatch.setattr(memory_picker, "scan", fake_scan)
    got = []
    out = memory_scan.scan_slices(fakes, ["sense:hif"], tmp_path, known_for=lambda k: None, plan_of=lambda c: None,
                                  resume_for=lambda k: {"row": 4, "entries": _rows(0, 5)}, on_slice=got.append)  # fmt: skip
    assert out["left_picker"] and [tuple(e["cell"]) for e in got[0]["entries"]] == [
        (r, c) for r in range(6) for c in range(3)
    ]


# ---- #454（12-08 matto）：续读靠「入手」排序（新的在前），排序核对不了就不续读 ----


def test_unconfirmed_sort_reads_slice_from_top(fakes, tmp_path, monkeypatch, capsys):
    """设完筛选后排序按钮没确认是「入手」、新的在前：断点（第几行）和增量补扫（读到已知就停）都靠这个顺序，
    这一片不续读、不增量，从头全读，写明原因。"""
    calls = _capture(monkeypatch, lambda k, r, p: _done(_rows(0, 3)))
    monkeypatch.setattr(memory_scan, "_sort_confirmed", lambda pk: (False, "排序按钮读到「アイドル」"))
    asked = []
    out = memory_scan.scan_slices(fakes, ["sense:hif"], tmp_path, known_for=lambda k: asked.append(k) or object(),
                                  plan_of=lambda c: None,
                                  resume_for=lambda k: {"row": 4, "entries": _rows(0, 5)})  # fmt: skip
    assert calls[0]["resume"] is None and asked == [] and out["slices"][0]["mode"] == "full"
    assert "排序没确认是入手时间（排序按钮读到「アイドル」），这片从头读" in capsys.readouterr().out


@pytest.mark.parametrize(
    "state, ok",
    [({"sort": "入手", "dir": "desc"}, True), ({"sort": "入手", "dir": "asc"}, False),
     ({"sort": "入手", "dir": None}, False), ({"sort": "アイドル", "dir": "desc"}, False),
     ({"sort": None, "dir": "desc"}, False)],
)  # fmt: skip
def test_sort_confirmed_only_for_newest_first(monkeypatch, state, ok):
    from hiro.produce import memory_filter

    monkeypatch.setattr(memory_filter, "read_state", lambda pk: state)
    got, why = memory_scan._sort_confirmed(object())
    assert got is ok and (why == "") is ok


def test_sort_check_error_counts_as_unconfirmed(monkeypatch):
    from hiro.produce import memory_filter

    def boom(pk):
        raise RuntimeError("截图失败")

    monkeypatch.setattr(memory_filter, "read_state", boom)
    got, why = memory_scan._sort_confirmed(object())
    assert got is False and "截图失败" in why


# ---- 12-08 实机（job 20261208-164836-4f2a）：任务被停时读完的片、停下那片的断点都要已经在信息库里 ----


def _killed_after(pages: int):
    """读到第 pages 页时进程被结束（hiro run stop / 关掉初星助手）：on_page 交过的就是全部，后面的代码不再跑。"""

    def result(key, resume, on_page):
        if key == "sense:hajime":
            return _done(_rows(0, 46))
        start = resume["row"] if resume else 0
        rows = [0, *range(start, start + pages * 2)] if resume else list(range(pages * 2))
        read = []
        for r in rows:
            read += _rows(r, r + 1)
            if len(read) % 6 == 0:
                on_page({"entries": list(read)})
        raise KeyboardInterrupt  # 进程被结束

    return result


def test_stop_mid_scan_then_rescan_skips_done_and_resumes(fakes, tmp_path, monkeypatch):
    """被停之前读完的片（センス · 初 138 份）、停下那片（センス · N.I.A 读到第 2 页）的断点，扫描进程自己已经写进信息库：
    再扫时读完的片按 12 小时跳过，停下的片从断点接着读。原来只有任务正常结束（或单独扫描的收尾）才导入 out.json，
    一键全收集 / 开局前补扫被停、关掉初星助手时信息库一行都不动，再扫又从第 1 片从头读。"""
    from hiro.cli import cmd_info

    monkeypatch.setenv("HIRO_MEMORY_SCAN_RESUME", "1")
    st = Store(tmp_path / "hiro.db")
    monkeypatch.setattr(cmd_info, "open_store", lambda: st)
    keys, ctx = ["sense:hajime", "sense:nia"], {"empty": True}
    _capture(monkeypatch, _killed_after(2))
    on_slice, on_progress = memory_scan.slice_hooks(tmp_path / "out.json", ctx, resume_on=True)
    with pytest.raises(KeyboardInterrupt):
        memory_scan.scan_slices(fakes, keys, tmp_path, known_for=lambda k: None, plan_of=lambda c: None,
                                on_slice=on_slice, on_progress=on_progress,
                                resume_for=lambda k: memory_scan.resume_for_slice(st, k, empty=True))  # fmt: skip
    cov = st.slice_coverage()
    assert cov["sense:hajime"]["complete"] and cov["sense:hajime"]["full_at"] and cov["sense:hajime"]["count"] == 138
    assert cov["sense:nia"]["complete"] is False and st.slice_resume("sense:nia")["row"] == 3

    calls = _capture(monkeypatch, lambda k, r, p: _done(_rows(0, 1) + _rows(r["row"], 20)) | {"resumed_from": r["row"]})
    out = memory_scan.scan_slices(fakes, keys, tmp_path, known_for=lambda k: None, plan_of=lambda c: None,
                                  fresh=memory_scan.fresh_slices(st, keys, empty=True),
                                  resume_for=lambda k: memory_scan.resume_for_slice(st, k, empty=True))  # fmt: skip
    assert [(c["key"], (c["resume"] or {}).get("row")) for c in calls] == [("sense:nia", 3)]
    assert out["fresh"] == ["sense:hajime"] and out["complete"]


def test_incremental_pages_are_not_written_to_store(fakes, tmp_path, monkeypatch):
    """增量补扫读到一半不写信息库：写了会把这一片标成「没读完」，下次就得全读；增量补扫被停，下次照样增量就行。"""
    from hiro.cli import cmd_info

    st = Store(tmp_path / "hiro.db")
    st.save_slice("sense:hajime", _rows(0, 5), mode="full", complete=True, context={"empty": True})
    monkeypatch.setattr(cmd_info, "open_store", lambda: st)
    _, on_progress = memory_scan.slice_hooks(tmp_path / "out.json", {"empty": True}, resume_on=True)
    assert on_progress is not None
    on_progress({"key": "sense:hajime", "mode": "incremental", "complete": False, "entries": _rows(0, 1),
                 "new": None, "stopped": "interrupted"})  # fmt: skip
    assert st.slice_coverage()["sense:hajime"]["complete"] is True
    data = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))
    assert data["slices"][0]["key"] == "sense:hajime"  # out.json 照样记


def test_store_error_does_not_stop_scan(fakes, tmp_path, monkeypatch):
    """写信息库出错（库被占用之类）：扫描照常，out.json 照写；这一片没标已入库，结束后的导入照常补上。"""
    from hiro.cli import cmd_info

    def boom():
        raise OSError("database is locked")

    monkeypatch.setattr(cmd_info, "open_store", boom)
    on_slice, _ = memory_scan.slice_hooks(tmp_path / "out.json", {"empty": True}, resume_on=True)
    rec = {"key": "sense:hajime", "mode": "full", "complete": True, "entries": _rows(0, 2), "new": 6, "stopped": None}
    on_slice(rec)
    data = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))
    assert data["slices"][0]["key"] == "sense:hajime" and "stored" not in data["slices"][0]


def test_import_skips_slices_already_stored_by_scan(tmp_path, monkeypatch):
    """扫描进程已经写进信息库的片（out.json 里带 stored）：结束后的导入（单独扫描收尾 / 一键全收集 / 开局前补扫）不再写一遍，
    读了多少、新的多少照扫描时写的报。"""
    from hiro.cli import cmd_info

    st = Store(tmp_path / "hiro.db")
    monkeypatch.setattr(cmd_info, "open_store", lambda: st)
    inv = {"slices": [{"key": "sense:hajime", "mode": "full", "complete": True, "entries": _rows(0, 2),
                       "stored": {"read": 6, "added": 6}},
                      {"key": "sense:nia", "mode": "full", "complete": True, "entries": _rows(0, 1)}],
           "context": {"empty": True}}  # fmt: skip
    r = cmd_info.import_inventory("memories", inv, source="scan:x")
    assert r["count"] == 9 and r["added"] == 9
    assert set(st.slice_coverage()) == {"sense:nia"}  # sense:hajime 没再写（测试里它不在库：证明没重写）


# ---- 12-08 #489 实机：「35 格（新的 20）」的「新的」是这次读到的格数（全读时每格都算新），库里实际新增 0 ----


def test_new_count_is_what_store_added():
    """新的几份按扫描时写进信息库的新增数报（stored.added）；有片没写成（结束后再导入），新增数还不知道，不报数。"""
    done = [{"key": "sense:hajime", "complete": True, "entries": _rows(0, 4), "new": 12, "stored": {"read": 12, "added": 0}},
            {"key": "sense:nia", "complete": True, "entries": _rows(0, 1), "new": 3, "stored": {"read": 3, "added": 2}}]  # fmt: skip
    assert memory_scan.new_in_store(done) == 2
    assert memory_scan.new_in_store([*done, {"key": "logic:hajime", "complete": True, "entries": [], "new": 0}]) is None
    rejected = {"key": "logic:hajime", "complete": True, "entries": _rows(0, 1), "rejected": "流派对不上"}
    assert memory_scan.new_in_store([*done, rejected]) == 2  # 没入库的错片不算


def test_finish_line_reports_new_in_store():
    inv = {"slices": [{"key": "sense:hajime", "complete": True, "entries": _rows(0, 4), "new": 12,
                       "stored": {"read": 12, "added": 2}}], "pending": [], "complete": True}  # fmt: skip
    assert memory_scan.finish_line(inv, total=1) == "回忆扫描结束：1 片全部读完，这次读了 12 张、新入库 2 份"


def test_stored_added_accumulates_over_pages(tmp_path, monkeypatch):
    """CodeRabbit #493：全读的片每页先写进信息库，读完再写一遍时这一次的新增是 0；stored.added 要是这一片这次扫描
    各次写库新增数的累计（3 + 3 = 6），不能被最后一次的 0 盖掉。"""
    from hiro.cli import cmd_info

    st = Store(tmp_path / "hiro.db")
    monkeypatch.setattr(cmd_info, "open_store", lambda: st)
    on_slice, on_progress = memory_scan.slice_hooks(tmp_path / "out.json", {"empty": True}, resume_on=True)
    assert on_progress is not None
    part = {"key": "sense:hajime", "mode": "full", "complete": False, "new": None, "stopped": "interrupted"}
    on_progress({**part, "entries": _rows(0, 1)})
    on_progress({**part, "entries": _rows(0, 2)})
    rec = {"key": "sense:hajime", "mode": "full", "complete": True, "entries": _rows(0, 2), "new": 6, "stopped": None}
    on_slice(rec)
    assert rec["stored"] == {"read": 6, "added": 6}
    assert memory_scan.finish_line({"slices": [rec], "pending": [], "complete": True}, total=1).endswith("新入库 6 份")


# ---- 12-08 #489 Windows 实机（b27f1e3）：停下时读到一半的片「合并」进库，同一份回忆 OCR 读法不同被存成两条 ----


def _ocr_variant(entries):
    """同一批回忆换一种 OCR 读法：能力文字截断位置不同，少读了两个数字（实机 #474 那类），签名对不上，合并时会被当成新的。"""
    return [dict(e, abilities=[{"text": "パラメータボーナス+15…もっとみる"}]) for e in entries]


def test_unfinished_full_read_does_not_merge_into_existing_slice(tmp_path):
    """已有完整数据的片，这次全读读到一半停了：库里原来的回忆不动（不追加），只记断点和「没读完」；读完整片再一次替换。
    原来追加「库里认不出的」，同一份回忆 OCR 读得不一样就多出一条（Windows sense:nia 停后 133 → 153 行，十几对重复）。"""
    st = Store(tmp_path / "hiro.db")
    old = [dict(e, abilities=[{"text": "パラメータボーナス+15％ 3ターン 2回"}]) for e in _rows(0, 10)]
    st.save_slice(
        "sense:nia", old, mode="full", complete=True, context={"empty": True}, scanned_at="2026-12-07 10:00:00"
    )
    part = _ocr_variant(_rows(0, 3))
    r = st.save_slice("sense:nia", part, mode="full", complete=False, context={"empty": True})
    assert r["added"] == 0
    assert len(st.slice_entries("sense:nia")) == 30  # 原来的 30 份，没多出来
    cov = st.slice_coverage()["sense:nia"]
    assert cov["complete"] is False and cov["full_at"] == "2026-12-07 10:00:00"
    assert st.slice_resume("sense:nia")["row"] == 2  # 断点照记
    st.save_slice("sense:nia", _ocr_variant(_rows(0, 10)), mode="full", complete=True, context={"empty": True})
    assert len(st.slice_entries("sense:nia")) == 30 and st.slice_resume("sense:nia") is None


def test_unfinished_first_read_still_keeps_what_was_read(tmp_path):
    """库里还没有这一片（第一次读）：读到一半照旧先存下读到的，不然这片在读完之前一份都没有。"""
    st = Store(tmp_path / "hiro.db")
    st.save_slice("sense:nia", _rows(0, 3), mode="full", complete=False, context={"empty": True})
    assert len(st.slice_entries("sense:nia")) == 9 and st.slice_resume("sense:nia")["row"] == 2
