"""开局前准备（hiro.runtime.prepare_start，G0 / D4）：同一个开局任务里先挑空白编成位、写编成，再 exec 开局。"""

import json

from hiro.runtime import prepare_start as ps

import pytest

KOTONE = "i_card-fktn-3-000"


@pytest.fixture(autouse=True)
def _old_rule(monkeypatch):
    """这里测的是原来的挑号做法（挑空位 / 助手写过的号，都满了停下问）；固定编成位 18–20 见 test_formation_reserved.py。"""
    monkeypatch.setenv("HIRO_FORMATION_RESERVED", "0")


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HIRO_HOME", str(h))
    monkeypatch.setenv("HIRO_FORMATION_PLAN", str(h / "formation-plan.json"))
    return h


def _plan(home, sets=(None, None), written=False):
    from hiro.brain import formation_plan as fp

    plan = {"version": fp.PLAN_VERSION, "created": "2026-11-26 10:00:00", "idol": {"idol_card_id": KOTONE, "name": "琴音"},
            "support": {"set": sets[0]}, "memory": {"set": sets[1]}}  # fmt: skip
    if written:
        plan["written"] = {"hajime": {"what": ["memory", "support"]}}
    fp.save_plan(home, plan, "hajime")


@pytest.fixture
def calls(monkeypatch):
    log = []

    def survey(mode, kinds=("support", "memory")):
        log.append(("survey", mode))
        sets = [{"kind": "support", "set": n, "filled": 5 if n < 3 else 0, "cards": []} for n in range(1, 21)]
        sets += [{"kind": "memory", "set": n, "filled": 4 if n < 7 else 0, "cards": []} for n in range(1, 21)]
        return {"scanned_at": "2026-11-26 03:10:00", "mode": mode, "complete": True, "sets": sets}

    def write(mode, what=("support", "memory"), blank_only=()):
        log.append(("write", mode))
        log.append(("write_what", ",".join(what)))
        log.append(("blank_only", ",".join(blank_only)))
        from hiro.brain import formation_plan as fp

        fp.mark_written(ps.plan_path(), mode, tuple(what))
        return 0

    monkeypatch.setattr(ps, "_survey", survey)
    monkeypatch.setattr(ps, "_write", write)
    monkeypatch.setattr(ps, "_exec", lambda argv: log.append(("exec", argv)) or 0)
    monkeypatch.setattr(ps, "_check_memory_freshness", lambda plan_path, home: None)
    monkeypatch.setattr(ps, "_go_home", lambda: log.append(("home", "")))
    return log


def test_no_sets_surveys_picks_blank_writes_then_starts(home, calls, tmp_path):
    _plan(home)
    out = tmp_path / "prepare.json"
    rc = ps.main(["--mode", "hajime", "--out", str(out), "--", "python", "-m", "hiro.runtime.hajime", "new"])
    assert rc == 0
    assert [c[0] for c in calls if c[0] not in ("write_what", "blank_only")] == ["survey", "write", "exec"]
    plan = json.loads((home / "formation-plan.json").read_text(encoding="utf-8"))
    assert plan["support"]["set"] == 3 and plan["memory"]["set"] == 7
    from hiro.cli.store import open_store

    meta, rows = open_store().latest("formations")
    assert meta is not None and any(r["mode"] == "hajime" and r["set"] == 3 and r["filled"] == 0 for r in rows)
    rec = json.loads(out.read_text(encoding="utf-8"))
    assert rec["picked"] == {"support": 3, "memory": 7} and rec["wrote"] is True


def test_sets_known_not_written_only_writes(home, calls):
    _plan(home, sets=(4, 5))
    assert ps.main(["--mode", "hajime", "--", "x"]) == 0
    assert [c[0] for c in calls if c[0] not in ("write_what", "blank_only")] == ["write", "exec"]
    # #134 review：4 / 5 号不是初星助手写过的，写之前要求全空（玩家扫描后自己填了就不覆盖）
    assert ("blank_only", "support,memory") in calls


def test_slot_written_by_us_needs_no_blank_guard(home, calls):
    """初星助手以前写过的编成位（别的方案 written 记着同一个号）可以直接覆盖，不加全空的闸。"""
    import hiro.cli.cmd_run as cr

    _plan(home, sets=(4, 5))
    cr_slot = cr.slot_written_by_us
    try:
        cr.slot_written_by_us = lambda h, kind, what, n: what == "support" and n == 4
        assert ps.main(["--mode", "hajime", "--", "x"]) == 0
    finally:
        cr.slot_written_by_us = cr_slot
    assert ("blank_only", "memory") in calls


def test_go_home_failure_only_warns(monkeypatch, caplog):
    """退回首页失败（连不上游戏等）只记警告，不抛、不盖掉停下的原因。"""
    import hiro.devices as devices

    monkeypatch.setattr(devices, "open_device", lambda: (_ for _ in ()).throw(RuntimeError("连不上")))
    ps._go_home()
    assert "退回首页没成功：连不上" in caplog.text


def test_nothing_to_do_just_starts(home, calls):
    _plan(home, sets=(4, 5), written=True)
    assert ps.main(["--mode", "hajime", "--", "x"]) == 0
    assert [c[0] for c in calls] == ["exec"]


def test_all_full_stops_without_writing(home, calls, monkeypatch, capsys):
    _plan(home)
    monkeypatch.setattr(ps, "_survey", lambda mode, kinds=(): {"scanned_at": "x", "mode": mode, "complete": True,
                        "sets": [{"kind": k, "set": n, "filled": 3, "cards": []} for k in ("support", "memory") for n in range(1, 21)]})  # fmt: skip
    rc = ps.main(["--mode", "hajime", "--", "x"])
    assert rc != 0 and not any(c[0] in ("write", "exec") for c in calls)
    assert ("home", "") in calls  # N48：停下前退回首页，不把游戏留在编成页
    err = capsys.readouterr().err
    # N34（G1 第 3 轮）：说清有哪几号、在对话里怎么说
    assert (
        "停下：「初」的支援卡编成 1–20 号都有卡" in err
        and "「支援卡编成用 N 号覆盖」" in err
        and "也没有初星助手以前写过的号" in err
    )


def _all_full(mode, kinds=()):
    return {"scanned_at": "x", "mode": mode, "complete": True,
            "sets": [{"kind": k, "set": n, "filled": 3, "cards": []} for k in ("support", "memory") for n in range(1, 21)]}  # fmt: skip


def test_all_full_overwrites_sets_we_wrote(home, calls, monkeypatch, tmp_path):
    """D26（11-26 用户本人定）：都满了时，初星助手以前写过的号（别的方案 written 记着）直接覆盖、不再停下问。"""
    from hiro.brain import formation_plan as fp

    _plan(home)
    other = home / "plans" / "hajime" / "other.json"
    other.parent.mkdir(parents=True, exist_ok=True)
    other.write_text(
        json.dumps(
            {
                "version": fp.PLAN_VERSION,
                "written": {"hajime": {"what": ["memory", "support"], "support_set": 18, "memory_set": 9}},
            }
        )
    )
    monkeypatch.setattr(ps, "_survey", _all_full)
    out = tmp_path / "prepare.json"
    assert ps.main(["--mode", "hajime", "--out", str(out), "--", "x"]) == 0
    assert [c[0] for c in calls if c[0] not in ("write_what", "blank_only")] == ["write", "exec"]
    assert ("blank_only", "") in calls  # 覆盖的是自己写过的号，不加「写之前要全空」的闸
    rec = json.loads(out.read_text(encoding="utf-8"))
    assert rec["picked"] == {"support": 18, "memory": 9} and rec["reused"] == {"support": 18, "memory": 9}


def test_all_full_one_kind_ours_other_still_stops(home, calls, monkeypatch, capsys):
    """只有支援卡有自己写过的号、回忆没有：回忆照旧停下问，玩家的编成不动。"""
    from hiro.brain import formation_plan as fp

    _plan(home)
    fp.record_slots(home, "hajime", {"support": 18})
    monkeypatch.setattr(ps, "_survey", _all_full)
    assert ps.main(["--mode", "hajime", "--", "x"]) == 4
    assert not any(c[0] in ("write", "exec") for c in calls)
    assert "回忆编成 1–20 号都有卡" in capsys.readouterr().err


def test_recorded_slots_survive_plan_replaced(home, calls, monkeypatch):
    """写过的号记在 formation-slots.json：同一位偶像出了新方案（written 跟着没了）也还认得。"""
    from hiro.brain import formation_plan as fp

    _plan(home, sets=(18, 9))
    fp.mark_written(ps.plan_path(), "hajime", ("support", "memory"))
    assert fp.recorded_slots(home, "hajime", "support") == [18] and fp.recorded_slots(home, "hajime", "memory") == [9]
    assert fp.recorded_slots(home, "nia", "support") == []
    _plan(home)  # 新方案盖掉旧的，没有 written
    monkeypatch.setattr(ps, "_survey", _all_full)
    assert ps.main(["--mode", "hajime", "--", "x"]) == 0
    plan = json.loads((home / "formation-plan.json").read_text(encoding="utf-8"))
    assert plan["support"]["set"] == 18 and plan["memory"]["set"] == 9


def test_write_failure_does_not_start(home, calls, monkeypatch):
    _plan(home, sets=(4, 5))
    monkeypatch.setattr(ps, "_write", lambda mode, what=(), blank_only=(): 3)
    assert ps.main(["--mode", "hajime", "--", "x"]) == 3
    assert not any(c[0] == "exec" for c in calls)


def test_only_what_is_prepared(home, calls):
    """CodeRabbit #95：--what memory 只挑 / 只写回忆；支援卡没定号也不管（开局命令里指定了）。"""
    _plan(home)
    assert ps.main(["--mode", "hajime", "--what", "memory", "--", "x"]) == 0
    plan = json.loads((home / "formation-plan.json").read_text(encoding="utf-8"))
    assert plan["support"]["set"] is None and plan["memory"]["set"] == 7
    assert ("write_what", "memory") in calls


def test_stale_memory_inventory_stops_before_writing(home, calls, monkeypatch, capsys):
    from hiro.cli.registry import CliError

    def stale(plan_path, home_):
        raise CliError("inventory_stale", "回忆库存扫描之后又打过培育，位置变了", "重扫回忆")

    monkeypatch.setattr(ps, "_check_memory_freshness", stale)
    _plan(home, sets=(4, 5))
    assert ps.main(["--mode", "hajime", "--", "x"]) != 0
    assert not any(c[0] in ("write", "exec") for c in calls)
    assert "回忆库存扫描之后又打过培育" in capsys.readouterr().err


def test_write_failure_reason_is_the_specific_one(home, calls, monkeypatch, capsys):
    """G3（11-26）：写编成失败时对话卡只显示「写编成没成功，没有开局（原因见上面的日志）」，界面里看不到日志。
    外层不再打「停下：」，任务失败原因就是写编成那一步给的具体原因。"""
    from hiro.cli.jobs import failure_reason

    _plan(home, sets=(4, 5))

    def write(mode, what=(), blank_only=()):
        import sys

        print(
            "停下：回忆选择列表往下翻到第 6 行时行号对不上，没翻到要写的第 110 行，没写成（截图在 C:\\x）",
            file=sys.stderr,
        )
        return 3

    monkeypatch.setattr(ps, "_write", write)
    assert ps.main(["--mode", "hajime", "--", "x"]) == 3
    err = capsys.readouterr().err
    why = failure_reason(err.splitlines())
    assert why is not None and why.startswith("回忆选择列表往下翻到第 6 行") and "原因见上面的日志" not in err


def test_exec_on_windows_waits_for_child_and_returns_its_code(monkeypatch):
    """N51（G3 第 3 轮 11-26 Windows）：os.execvp 在 Windows 上另起新进程、本进程立刻以 0 退出，任务层报「完成」。
    Windows 上改成起子进程等它结束，原样返回退出码；POSIX 照旧 exec。"""
    import subprocess

    called = []
    monkeypatch.setattr(subprocess, "call", lambda argv: called.append(argv) or 3)
    monkeypatch.setattr(ps.os, "execvp", lambda *a: called.append(("execvp", *a)))
    assert ps._exec(["python", "-m", "hiro.runtime.hajime", "new"], platform="win32") == 3
    assert called == [["python", "-m", "hiro.runtime.hajime", "new"]]
    called.clear()
    ps._exec(["python", "-m", "x"], platform="darwin")
    assert called and called[0][0] == "execvp"


def test_overwrite_consent_drops_blank_guard(home, calls):
    """N65（G1 第 5 轮 11-27）：玩家说了「回忆 13 号可以覆盖」（--overwrite memory=13），回忆不加「只写空位」的闸；支援卡照旧。"""
    _plan(home, sets=(4, 13))
    assert ps.main(["--mode", "hajime", "--overwrite", "memory=13", "--", "x"]) == 0
    assert ("blank_only", "support") in calls


def test_overwrite_consent_rewrites_plan_at_run_time(home, calls):
    """#192 review：开局检查不改方案文件；玩家点了确认、任务开始时 prepare_start 才把方案改用同意的号（12 → 13）、
    去掉回忆的已写入标记，再按 13 号写（回忆不加闸，支援卡照旧）。"""
    from hiro.brain import formation_plan as fp

    _plan(home, sets=(4, 12), written=True)
    assert ps.main(["--mode", "hajime", "--overwrite", "memory=13", "--", "x"]) == 0
    plan = fp.load(home / "formation-plan.json")
    assert plan["memory"]["set"] == 13
    assert ("write_what", "memory") in calls and ("blank_only", "") in calls


def test_no_consent_keeps_blank_guard(home, calls):
    _plan(home, sets=(4, 13))
    assert ps.main(["--mode", "hajime", "--", "x"]) == 0
    assert ("blank_only", "support,memory") in calls


# 固定编成位 18–20（11-29 用户本人定，缺省开）：不读编成位，直接写 18–20 号，不加「只写空位」的闸
def test_reserved_no_sets_skips_survey_writes_18(home, calls, tmp_path, monkeypatch):
    monkeypatch.setenv("HIRO_FORMATION_RESERVED", "1")
    _plan(home)
    out = tmp_path / "prepare.json"
    rc = ps.main(["--mode", "hajime", "--out", str(out), "--", "python", "-m", "hiro.runtime.hajime", "new"])
    assert rc == 0
    assert [c[0] for c in calls if c[0] not in ("write_what", "blank_only")] == ["write", "exec"]
    assert ("blank_only", "") in calls
    rec = json.loads(out.read_text(encoding="utf-8"))
    assert rec["picked"] == {"support": 18, "memory": 18} and rec["wrote"] is True


def test_reserved_set_with_player_cards_is_not_guarded(home, calls, monkeypatch):
    """方案里是 19 号（确认卡上已经写明会换掉原来的卡）：初星助手没写过也照写，不要求是空位。"""
    monkeypatch.setenv("HIRO_FORMATION_RESERVED", "1")
    _plan(home, sets=(19, 19))
    assert ps.main(["--mode", "hajime", "--", "python", "-m", "hiro.runtime.hajime", "new"]) == 0
    assert ("blank_only", "") in calls


def test_reserved_still_guards_slot_outside_18_20(home, calls, monkeypatch):
    monkeypatch.setenv("HIRO_FORMATION_RESERVED", "1")
    _plan(home, sets=(4, 19))
    assert ps.main(["--mode", "hajime", "--", "python", "-m", "hiro.runtime.hajime", "new"]) == 0
    assert ("blank_only", "support") in calls
