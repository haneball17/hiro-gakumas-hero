"""一键全收集（设计 5.7 / D7 / D12）：首页数值 → 偶像卡 → 支援卡 → 回忆（12 片全读）→ 编成，每步跑完就入库，出错停下写明第几步。"""

import json

from hiro import collect_all
from hiro.cli.cmd_run import run_access
from hiro.cli.jobs import KINDS


class R:
    def __init__(self, code):
        self.returncode = code


def _fake(fail_at=None):
    calls, imported = [], []

    def runner(argv, env=None):
        calls.append(argv)
        out = argv[argv.index("--out") + 1] if "--out" in argv else None
        if len(calls) == fail_at:
            return R(2)
        if out:
            with open(out, "w", encoding="utf-8") as f:
                json.dump({"step": len(calls)}, f)
        return R(0)

    def importer(kind, inv, source):
        imported.append(kind)
        return {"count": 1}

    return calls, imported, runner, importer


def test_runs_five_steps_in_order_and_imports_each(tmp_path, monkeypatch):
    monkeypatch.setenv("HIRO_MEMORY_SLICES", "1")  # 开了「回忆按片扫描」
    calls, imported, runner, importer = _fake()
    assert collect_all.run(tmp_path, None, runner=runner, importer=importer) == 0
    # 编成在回忆前面（终审 I4）：第一次全收集时回忆扫描要靠编成快照挑空编成，才读得到回忆本身的属性
    assert imported == ["account", "idols", "supports", "formations", "memories"]
    mem = calls[4]
    # N344：回忆缺省增量补扫，超过 7 天没完整全读的片全读
    assert "--slices" in mem and "all" in mem and "--incremental" in mem
    assert mem[mem.index("--full-after-days") + 1] == "7"


def test_full_memories_reads_all_slices(tmp_path, monkeypatch):
    """N344：手动「全读回忆」（collect-all --full）照旧 12 片全读。"""
    monkeypatch.setenv("HIRO_MEMORY_SLICES", "1")
    calls, _imported, runner, importer = _fake()
    assert collect_all.run(tmp_path, None, full_memories=True, runner=runner, importer=importer) == 0
    mem = calls[4]
    assert "--incremental" not in mem and "--full-after-days" not in mem
    assert "--skip-fresh" in mem  # 中途停了再点：12 小时内刚读完的片不重读
    # 扫描页「全读回忆」（scan-memories --full）：12 片全部重读，不跳过刚读完的
    assert "--skip-fresh" not in KINDS["scan-memories"].argv({"full": True}, tmp_path)


def test_collect_all_full_flag_reaches_the_step(tmp_path, monkeypatch):
    monkeypatch.setenv("HIRO_MEMORY_SLICES", "1")
    k = KINDS["collect-all"]
    assert "--full-memories" in k.argv({"full": True}, tmp_path)
    assert "--full-memories" not in k.argv({}, tmp_path)
    assert "回忆（12 片全读）" in k.summary({"full": True})
    assert "回忆（增量补扫" in k.summary({})


def test_run_start_collect_all_full(run_cli, hiro_home, monkeypatch):
    monkeypatch.setenv("HIRO_MEMORY_SLICES", "1")
    code, env = run_cli("run", "start", "collect-all", "--full")
    pend = env["data"]["pending"]
    assert code == 3 and pend["args"]["full"] is True
    assert "回忆（12 片全读）" in pend["summary"]


def test_failed_step_does_not_block_later_steps(tmp_path, capsys):
    """低等级账号设计（按步隔离）：一步失败不挡后面，全部跑完再汇总；有失败时任务以非 0 结束。"""
    calls, imported, runner, importer = _fake(fail_at=3)
    assert collect_all.run(tmp_path, None, runner=runner, importer=importer) != 0
    assert imported == ["account", "idols", "formations", "memories"] and len(calls) == 5
    out = capsys.readouterr().out
    assert "第 3 步（支援卡）" in out and "完成 4 步" in out and "失败 1 步（支援卡）" in out


def test_keep_scene_exit_stops_everything(tmp_path):
    """退出码 5（选择页中途关了、编成可能被改）要保留现场：后面的步骤一步都不做。"""
    calls, _imported, _runner, importer = _fake()

    def runner(argv, env=None):
        calls.append(argv)
        return R(5) if len(calls) == 2 else R(0)

    assert collect_all.run(tmp_path, None, runner=runner, importer=importer) == 5
    assert len(calls) == 2


def test_skipped_items_are_summarised_and_job_succeeds(tmp_path, capsys):
    """编成这步跳过了没解锁的 H.I.F、回忆跳过 hif 三片：任务算成功，汇总写明跳过了什么。"""
    imported = []

    def runner(argv, env=None):
        out = argv[argv.index("--out") + 1]
        inv = {}
        if "hiro.produce.formation_survey" in argv:
            inv = {"sets": [], "skipped": [{"mode": "hif", "reason": "locked", "hint": "親愛度Lv27で解放"}]}
        elif "hiro.memory_scan" in argv:
            inv = {
                "slices": [],
                "skipped": [
                    {"key": k, "reason": "locked", "hint": "x"} for k in ("sense:hif", "logic:hif", "anomaly:hif")
                ],
            }
        with open(out, "w", encoding="utf-8") as f:
            json.dump(inv, f)
        return R(0)

    assert collect_all.run(tmp_path, ["formations", "memories"], runner=runner,
                           importer=lambda kind, inv, source: imported.append(kind) or {"count": 1}) == 0  # fmt: skip
    out = capsys.readouterr().out
    assert "完成 2 步" in out and "跳过 2 项" in out
    assert "H.I.F 编成：未解锁（親愛度Lv27で解放）" in out and "回忆 H.I.F 3 片：未解锁" in out


def test_only_runs_listed_steps(tmp_path):
    _calls, imported, runner, importer = _fake()
    collect_all.run(tmp_path, ["memories", "idols"], runner=runner, importer=importer)
    assert imported == ["idols", "memories"]


def test_collect_all_kind_is_read_only_job(tmp_path):
    k = KINDS["collect-all"]
    assert run_access({"kind": "collect-all"}) == "read"
    argv = k.argv({"only": "idols,memories"}, tmp_path)
    assert argv[-2:] == ["--only", "idols,memories"] and "一键全收集" in k.summary({})


def test_run_start_collect_all_passes_only(run_cli, hiro_home):
    code, env = run_cli("run", "start", "collect-all", "--only", "idols,memories")
    pend = env["data"]["pending"]
    assert code == 3 and pend["args"]["only"] == "idols,memories"
    assert (
        pend["summary"] == "一键全收集：偶像卡 → 回忆（增量补扫，7 天没全读的片全读）（只读，不改编成）"
    )  # N39：标题只列中文步骤


def test_memory_step_is_whole_list_scan_when_slices_off(tmp_path, monkeypatch):
    """开关关着：回忆这一步照旧整表滚动扫（#116 审查重要 5；D10 起缺省开，这里显式关）。"""
    monkeypatch.setenv("HIRO_MEMORY_SLICES", "0")
    calls, _imported, runner, importer = _fake()
    collect_all.run(tmp_path, ["memories"], runner=runner, importer=importer)
    assert "--slices" not in calls[0] and "hiro.memory_scan" in calls[0]


def test_failed_step_still_imports_partial_output(tmp_path):
    """#116 第二轮审查次要：回忆这一步中途出错（退出码非 0），已经逐片写好的结果也要入库（设计 I2），再停下。"""
    imported = []

    def runner(argv, env=None):
        out = argv[argv.index("--out") + 1]
        with open(out, "w", encoding="utf-8") as f:
            json.dump({"slices": [{"key": "sense:hif"}]}, f)
        return R(3)

    def importer(kind, inv, source):
        imported.append((kind, inv))
        return {"count": 1}

    assert collect_all.run(tmp_path, ["memories"], runner=runner, importer=importer) == 3
    assert imported == [("memories", {"slices": [{"key": "sense:hif"}]})]


def test_import_failure_fails_the_job(tmp_path, capsys):
    """#116 第三轮：导入抛错不能吞掉、最后还报完成：任务以非 0 结束，写明哪一步没入库。"""
    _calls, _imported, runner, _ = _fake()

    def bad_importer(kind, inv, source):
        raise ValueError("坏数据")

    assert collect_all.run(tmp_path, ["idols"], runner=runner, importer=bad_importer) != 0
    out = capsys.readouterr().out
    assert "没能入库" in out and "失败 1 步（偶像卡）" in out and "一键全收集：完成\n" not in out


def test_partial_whole_list_scan_not_imported(tmp_path):
    """#116 第三轮：按片关着（缺省）时回忆是整表扫描，出错时的半截结果不能存成最新快照；只有带 slices 的（按片逐片落盘）才导入。"""
    imported = []

    def runner(argv, env=None):
        out = argv[argv.index("--out") + 1]
        with open(out, "w", encoding="utf-8") as f:
            json.dump({"entries": [{"x": 1}], "complete": False}, f)
        return R(3)

    collect_all.run(
        tmp_path, ["memories"], runner=runner, importer=lambda kind, inv, source: imported.append(inv) or {"count": 1}
    )
    assert imported == []


def test_summary_lists_steps_in_chinese_not_only_param():
    """N39（G2 11-26）：标题不露出 --only 的英文参数，只列要做的几步。"""
    from hiro.cli.jobs import KINDS

    full = KINDS["collect-all"].summary({})
    assert (
        full == "一键全收集：首页数值 → 偶像卡 → 支援卡 → 编成 → 回忆（增量补扫，7 天没全读的片全读）（只读，不改编成）"
    )
    assert KINDS["collect-all"].summary({"only": "account,idols,supports,formations,memories"}) == full
    part = KINDS["collect-all"].summary({"only": "memories,idols"})
    assert (
        part == "一键全收集：偶像卡 → 回忆（增量补扫，7 天没全读的片全读）（只读，不改编成）" and "memories" not in part
    )


def _fake_slices(first_rc, reset=True, whole_complete=True, whole_rc=0):
    """回忆按片扫描（第 1 次调用）退出码 first_rc、写 out.json（filter_reset）；整表扫描（第 2 次）写 complete。"""
    calls, imported = [], []

    def runner(argv, env=None):
        calls.append(argv)
        out = argv[argv.index("--out") + 1]
        with open(out, "w", encoding="utf-8") as f:
            if len(calls) == 1:
                json.dump({"slices": [], "filter_reset": reset, "filter_error": "找不到「ソート」"}, f)
                return R(first_rc)
            json.dump({"entries": [], "complete": whole_complete}, f)
        return R(whole_rc)

    def importer(kind, inv, source):
        imported.append((kind, source))
        return {"count": 1}

    return calls, imported, runner, importer


def test_slice_scan_failure_falls_back_to_whole_list(tmp_path, monkeypatch, capsys):
    """N43（G2 11-26 Mac rc.7）：按片扫描设筛选出错（退出码 6）且筛选确认重置了，改用整表扫描再做一遍，扫完就入库、任务算完成。"""
    monkeypatch.setenv("HIRO_MEMORY_SLICES", "1")
    calls, imported, runner, importer = _fake_slices(6)
    assert collect_all.run(tmp_path, ["memories"], runner=runner, importer=importer) == 0
    assert "--slices" in calls[0] and "--slices" not in calls[1] and "hiro.memory_scan" in calls[1]
    assert [k for k, _ in imported] == ["memories", "memories"] and imported[-1][1].endswith(":whole")
    out = capsys.readouterr().out
    assert "切换为整表扫描" in out and "（整表扫描）" in out
    import os

    assert os.environ.get("HIRO_MEMORY_SLICES") == "1"  # 临时关掉的开关要还原


def test_slice_fallback_success_clears_child_stop_and_records_degraded(tmp_path, monkeypatch):
    """复审：按片扫描的子进程写下的停下原因，整表扫描做成后要 handled 掉（不然外层被杀时它会被当成结束原因），
    并记一条「回忆按片扫描没用上，改用整表扫描」。"""
    from hiro import outcome

    monkeypatch.setenv("HIRO_MEMORY_SLICES", "1")
    monkeypatch.setenv(outcome.ENV, str(tmp_path / "outcome.jsonl"))
    calls, _imported, runner0, importer = _fake_slices(6)

    def runner(argv, env=None):
        if not calls:
            outcome.stop("按片扫描回忆时设筛选出错：找不到「ソート」")  # 按片扫描的子进程写的（同一个结果文件）
        return runner0(argv, env)

    assert collect_all.run(tmp_path, ["memories"], runner=runner, importer=importer) == 0
    o = outcome.read(tmp_path / "outcome.jsonl")
    assert o.stop is None
    assert [(d["what"], d["fallback"]) for d in o.degraded] == [("回忆按片扫描", "整表扫描")]


def test_no_fallback_when_formation_may_have_changed(tmp_path, monkeypatch):
    """#173 review：退出码 5（编成可能被改、要保留现场）不能再起一次扫描。"""
    monkeypatch.setenv("HIRO_MEMORY_SLICES", "1")
    calls, _imported, runner, importer = _fake_slices(5)
    assert collect_all.run(tmp_path, ["memories"], runner=runner, importer=importer) == 5
    assert len(calls) == 1


def test_no_fallback_when_filter_not_reset(tmp_path, monkeypatch, capsys):
    """#173 review：筛选没确认重置时不改用整表（否则「整表」只读到那一片），提示玩家去重置。"""
    monkeypatch.setenv("HIRO_MEMORY_SLICES", "1")
    calls, _imported, runner, importer = _fake_slices(6, reset=False)
    assert collect_all.run(tmp_path, ["memories"], runner=runner, importer=importer) == 6
    assert len(calls) == 1 and "フィルタをリセット" in capsys.readouterr().out


def test_whole_list_incomplete_is_not_imported(tmp_path, monkeypatch, capsys):
    """#173 review：整表扫描退出码 0 但 complete=False（翻页对不上），不当最新库存。"""
    monkeypatch.setenv("HIRO_MEMORY_SLICES", "1")
    _calls, imported, runner, importer = _fake_slices(6, whole_complete=False)
    assert collect_all.run(tmp_path, ["memories"], runner=runner, importer=importer) == 1
    assert [s for _, s in imported if s.endswith(":whole")] == [] and "没扫完" in capsys.readouterr().out


def test_whole_list_fallback_failure_still_stops(tmp_path, monkeypatch):
    monkeypatch.setenv("HIRO_MEMORY_SLICES", "1")
    calls, imported, runner, importer = _fake_slices(6, whole_rc=3)
    assert collect_all.run(tmp_path, ["memories"], runner=runner, importer=importer) == 3
    assert len(calls) == 2 and [s for _, s in imported if s.endswith(":whole")] == []


def test_formation_step_reads_all_open_modes(tmp_path):
    """低等级账号设计：一键全收集的「编成」这步读所有已开放模式（没开放的跳过），不再只读缺省的那一个。"""
    calls, _imported, runner, importer = _fake()
    collect_all.run(tmp_path, ["formations"], runner=runner, importer=importer)
    assert calls[0][calls[0].index("--mode") + 1] == "open"


def test_formation_step_with_nothing_read_does_not_overwrite_snapshot(tmp_path, capsys):
    """终审 Important 5：编成一个模式都没读成时不入库（不拿空快照盖掉原来读好的编成位），汇总写明跳过。"""
    imported = []

    def runner(argv, env=None):
        out = argv[argv.index("--out") + 1]
        with open(out, "w", encoding="utf-8") as f:
            json.dump(
                {"modes": [], "sets": [], "skipped": [{"mode": "all", "reason": "menu", "hint": "游戏不在首页"}]}, f
            )
        return R(0)

    assert collect_all.run(tmp_path, ["formations"], runner=runner,
                           importer=lambda kind, inv, source: imported.append(kind) or {"count": 0}) == 0  # fmt: skip
    assert imported == []
    assert "编成：跳过（编成菜单进不去）" in capsys.readouterr().out


def test_account_step_failure_skips_later_steps(tmp_path, capsys):
    """#371 CodeRabbit：首页数值（认账号）失败，后面的库存不能写进上一个账号：后面各步跳过、不入库。"""
    calls, imported, runner, importer = _fake(fail_at=1)
    assert collect_all.run(tmp_path, None, runner=runner, importer=importer) != 0
    assert len(calls) == 1 and imported == []
    assert "没认出账号" in capsys.readouterr().out


def test_danger_flag_stops_batch_like_keep_scene(tmp_path, capsys):
    """#371 CodeRabbit：子任务被危险拦截（留了 HIRO_DANGER_FLAG 记号），不管退出码是几，都整体停下、保留现场。"""
    from pathlib import Path

    calls = []

    def runner(argv, env=None):
        calls.append(argv)
        if len(calls) == 2:
            Path(env["HIRO_DANGER_FLAG"]).write_text("拦下「購入」", encoding="utf-8")
            return R(1)
        out = argv[argv.index("--out") + 1]
        with open(out, "w", encoding="utf-8") as f:
            json.dump({}, f)
        return R(0)

    assert collect_all.run(tmp_path, None, runner=runner, importer=lambda k, inv, source: {"count": 1}) == 5
    assert len(calls) == 2 and "保留现场" in capsys.readouterr().out


def test_menu_unreachable_skips_memories_too(tmp_path, capsys):
    """设计 8.1-6 / #371 CodeRabbit：编成菜单进不去，编成和回忆都跳过，任务仍算成功。"""
    calls = []

    def runner(argv, env=None):
        calls.append(argv)
        out = argv[argv.index("--out") + 1]
        with open(out, "w", encoding="utf-8") as f:
            json.dump({"modes": [], "sets": [], "skipped": [{"mode": "all", "reason": "menu", "hint": "x"}]}, f)
        return R(0)

    assert (
        collect_all.run(
            tmp_path, ["formations", "memories"], runner=runner, importer=lambda k, inv, source: {"count": 0}
        )
        == 0
    )
    assert len(calls) == 1  # 回忆没跑
    out = capsys.readouterr().out
    assert "编成：跳过（编成菜单进不去）" in out and "回忆：跳过（编成菜单进不去）" in out


def test_keep_scene_preserved_even_after_earlier_step_failure(tmp_path, monkeypatch):
    """前面步骤先返回普通错误码 1，后续步骤触发保留现场(5)时，scrcpy_session 仍必须收到 preserve_if() == True。"""
    from contextlib import contextmanager

    from hiro.devices import scrcpy_session as ss

    preserved = []

    @contextmanager
    def fake_session(*_args, preserve_if=None, **_kwargs):
        try:
            yield None
        finally:
            preserved.append(bool(preserve_if and preserve_if()))

    monkeypatch.setattr(ss, "scrcpy_session", fake_session)

    calls = []

    def runner(argv, env=None):
        calls.append(argv)
        if len(calls) == 1:
            return R(1)
        return R(5)

    rc = collect_all.run(tmp_path, ["supports", "memories"], runner=runner, importer=lambda *_a, **_kw: {"count": 0})
    assert rc == 1
    assert preserved == [True]


def test_memory_step_with_pending_slices_is_not_complete(tmp_path, capsys):
    """#380 CodeRabbit：回忆这步退出码 0 但还有片没扫完（选择页中途被关、重开后接着扫）：不算完成，写明哪几片，重试会补。"""

    def runner(argv, env=None):
        out = argv[argv.index("--out") + 1]
        with open(out, "w", encoding="utf-8") as f:
            json.dump({"slices": [{"key": "logic:hajime"}], "pending": ["logic:hajime"]}, f)
        return R(0)

    rc = collect_all.run(tmp_path, ["memories"], runner=runner, importer=lambda k, inv, source: {"count": 1})
    out = capsys.readouterr().out
    assert rc != 0 and "logic:hajime" in out and "运行出错" in out and "失败 1 步（回忆）" in out


def test_memory_step_interrupted_after_partial_read_is_not_called_failed(tmp_path, capsys):
    """N289（12-08 MuMu e6ea）：回忆读到一半设备掉线（adb 超时重试后仍超时）退出码非 0，但读到的 293 份已按片入库、
    下次接着读：汇总写「中断（已读 N 份…接着读）」，不算进「失败」。任务照旧以非 0 结束（没做完）。"""

    def runner(argv, env=None):
        out = argv[argv.index("--out") + 1]
        with open(out, "w", encoding="utf-8") as f:
            json.dump({"slices": [{"key": "sense:hajime", "complete": True, "entries": [{}, {}]},
                                  {"key": "sense:nia", "complete": False, "entries": [{}]}]}, f)  # fmt: skip
        return R(1)

    rc = collect_all.run(tmp_path, ["memories"], runner=runner, importer=lambda k, inv, source: {"count": 3})
    out = capsys.readouterr().out
    assert rc != 0
    assert "中断 1 步（回忆：已读 3 份，1 片读完，下次接着读）" in out
    assert "失败 1 步" not in out


def test_memory_step_failing_before_reading_anything_is_still_failed(tmp_path, capsys):
    """一份都没读到就出错：照旧算失败。"""

    def runner(argv, env=None):
        out = argv[argv.index("--out") + 1]
        with open(out, "w", encoding="utf-8") as f:
            json.dump({"slices": []}, f)
        return R(1)

    collect_all.run(tmp_path, ["memories"], runner=runner, importer=lambda k, inv, source: {"count": 0})
    assert "失败 1 步（回忆）" in capsys.readouterr().out


def test_filter_exit_with_partial_is_not_called_interrupted(tmp_path, capsys):
    """#506 review：筛选没能重置（退出码 6）要人处理，即使读到了一些也不说「下次接着读」。"""

    def runner(argv, env=None):
        out = argv[argv.index("--out") + 1]
        with open(out, "w", encoding="utf-8") as f:
            json.dump(
                {"slices": [{"key": "sense:hajime", "complete": True, "entries": [{}]}], "filter_reset": False}, f
            )
        return R(collect_all.SLICE_FILTER_EXIT)

    collect_all.run(tmp_path, ["memories"], runner=runner, importer=lambda k, inv, source: {"count": 1})
    out = capsys.readouterr().out
    assert "中断" not in out


def test_rejected_slices_not_counted_as_read():
    import json as _json
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "out.json"
        p.write_text(_json.dumps({"slices": [{"key": "a", "complete": True, "entries": [{}, {}]},
                                             {"key": "b", "complete": True, "rejected": "x", "entries": [{}] * 5}]}))  # fmt: skip
        assert collect_all._partial_memories(p) == "已读 2 份，1 片读完，下次接着读"


def test_job_reason_lists_why_each_step_failed(tmp_path, monkeypatch):
    """12-09 日志重构：子步骤写进结果文件的停下原因收成最后的任务原因「一键全收集没做完：支援卡：…」；
    前一步的原因不会被当成整个任务的原因（每步之后 handled），没写原因的步写退出码。"""
    from hiro import outcome

    monkeypatch.setenv(outcome.ENV, str(tmp_path / "outcome.jsonl"))
    calls, _imported, _runner, importer = _fake()

    def runner(argv, env=None):
        calls.append(argv)
        out = argv[argv.index("--out") + 1] if "--out" in argv else None
        if len(calls) == 2:
            outcome.stop("没进到偶像详情页（找不到「一覧」）")  # 子任务写的原因（同一个结果文件）
            return R(3)
        if len(calls) == 3:
            return R(2)  # 子任务没写原因
        if out:
            with open(out, "w", encoding="utf-8") as f:
                json.dump({"step": len(calls)}, f)
        return R(0)

    assert collect_all.run(tmp_path, None, runner=runner, importer=importer) == 3
    o = outcome.read(tmp_path / "outcome.jsonl")
    assert len(o.stops) == 1  # 第 2 步的原因已处理，只剩最后的汇总
    msg = o.stop["message"]
    assert msg.startswith("一键全收集没做完：") and "偶像卡：没进到偶像详情页" in msg and "支援卡：退出码 2" in msg
    assert o.result and "失败 2 步" in o.result


def test_formation_step_refreshes_by_tier(tmp_path):
    """N345（12-15 用户定）：一键全收集读编成位时 18–20 号每次读，1–17 号 7 天读一次。"""
    calls, _imported, runner, importer = _fake()
    assert collect_all.run(tmp_path, ["formations"], runner=runner, importer=importer) == 0
    fm = calls[0]
    assert "hiro.produce.formation_survey" in fm and fm[fm.index("--mode") + 1] == "open"
    assert fm[fm.index("--refresh-days") + 1] == "7"
    # 单独读编成位（编成方案页「读取编成位」）照旧全读
    assert "--refresh-days" not in KINDS["scan-formations"].argv({"scenario": "open"}, tmp_path)


def test_summary_names_formation_sets_not_refreshed(tmp_path, capsys):
    def runner(argv, env=None):
        out = argv[argv.index("--out") + 1]
        inv = {"sets": [], "skipped": [], "not_refreshed": [
            {"mode": "hajime", "kind": "support", "sets": list(range(1, 18)), "read_at": "2026-12-10 10:00:00"}]}  # fmt: skip
        with open(out, "w", encoding="utf-8") as f:
            json.dump(inv, f)
        return R(0)

    assert collect_all.run(tmp_path, ["formations"], runner=runner,
                           importer=lambda kind, inv, source: {"count": 1}) == 0  # fmt: skip
    out = capsys.readouterr().out
    assert "完成 1 步" in out and "跳过" not in out
    assert "编成这次没刷新：初 支援卡 1–17 号（7 天内读过，上次 12-10）" in out
