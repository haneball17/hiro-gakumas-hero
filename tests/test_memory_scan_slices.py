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


# ---- N218（12-04 rc.1 账号 3）：扫描中途选择页被关（编成没被改）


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
