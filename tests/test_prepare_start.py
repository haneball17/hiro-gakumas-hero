"""开局前准备（hiro.runtime.prepare_start，G0 / D4）：同一个开局任务里先挑空白编成位、写编成，再 exec 开局。"""

import json

from hiro.runtime import prepare_start as ps

import pytest

_REAL_ENSURE_HOME = ps._ensure_home  # calls 夹具会把它换成记录用的替身；要测真函数时放回来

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
    monkeypatch.setattr(ps, "_ensure_home", lambda: log.append(("ensure_home", "")))
    return log


def test_no_sets_surveys_picks_blank_writes_then_starts(home, calls, tmp_path):
    _plan(home)
    out = tmp_path / "prepare.json"
    rc = ps.main(["--mode", "hajime", "--out", str(out), "--", "python", "-m", "hiro.runtime.hajime", "new"])
    assert rc == 0
    assert [c[0] for c in calls if c[0] not in ("write_what", "blank_only")] == [
        "ensure_home",
        "survey",
        "write",
        "exec",
    ]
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
    assert [c[0] for c in calls if c[0] not in ("write_what", "blank_only")] == ["ensure_home", "write", "exec"]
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
    err = capsys.readouterr().out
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
    assert [c[0] for c in calls if c[0] not in ("write_what", "blank_only")] == ["ensure_home", "write", "exec"]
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
    assert "回忆编成 1–20 号都有卡" in capsys.readouterr().out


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
    assert "回忆库存扫描之后又打过培育" in capsys.readouterr().out


def test_write_failure_reason_is_the_specific_one(home, calls, monkeypatch, capsys):
    """G3（11-26）：写编成失败时对话卡只显示「写编成没成功，没有开局（原因见上面的日志）」，界面里看不到日志。
    外层不再写原因，任务失败原因就是写编成那一步（tools/write_formation，同一个结果文件）给的具体原因。"""
    from hiro import outcome

    monkeypatch.setenv(outcome.ENV, str(home / "outcome.jsonl"))
    _plan(home, sets=(4, 5))

    def write(mode, what=(), blank_only=()):
        outcome.stop("回忆选择列表往下翻到第 6 行时行号对不上，没翻到要写的第 110 行，没写成")
        return 3

    monkeypatch.setattr(ps, "_write", write)
    assert outcome.main(ps.main, ["--mode", "hajime", "--", "x"]) == 3
    o = outcome.read(home / "outcome.jsonl")
    assert len(o.stops) == 1 and o.stop["message"].startswith("回忆选择列表往下翻到第 6 行")
    assert "原因见上面的日志" not in capsys.readouterr().out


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
    assert [c[0] for c in calls if c[0] not in ("write_what", "blank_only")] == ["ensure_home", "write", "exec"]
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


def test_goes_home_once_before_touching_the_formation_menu(home, calls):
    """N153（12-02 Windows）：重启游戏后停在标题页，写编成直接报「游戏不在首页」。读编成位 / 写编成之前先回首页
    （nav.goto_home 认得标题页），一次准备里只回一次。"""
    _plan(home)
    rc = ps.main(["--mode", "hajime", "--", "echo", "start"])
    assert rc == 0
    order = [c[0] for c in calls if c[0] not in ("write_what", "blank_only")]
    assert order.count("ensure_home") == 1 and order.index("ensure_home") < order.index("survey")


def test_ensure_home_failure_only_warns(monkeypatch, caplog):
    import hiro.devices

    def boom(*a, **k):
        raise RuntimeError("没有设备")

    monkeypatch.setattr(hiro.devices, "open_device", boom)
    ps._ensure_home()  # 不抛
    assert "先回首页没成功" in caplog.text


@pytest.mark.parametrize("which", ["data_link", "danger"])
def test_ensure_home_stop_signal_stops_before_survey_and_write(home, calls, monkeypatch, capsys, which):
    """标题页点进去弹出データ連携框（DataLinkBlocked）/ 危险弹窗（DangerBlocked）：不是「回不去」，是该停下的信号。
    不能当普通失败吞掉往下写编成（会点掉「閉じる」，越权）：返回非 0，不进 survey / write / exec。"""
    import hiro.daily
    import hiro.devices
    import hiro.runtime.nav as nav
    from hiro.loop.date_change import DataLinkBlocked
    from hiro.runtime.guard import DangerBlocked

    exc = DataLinkBlocked("要データ連携") if which == "data_link" else DangerBlocked("危险弹窗")

    class _Dev:
        def connect(self):
            pass

    def goto_home(rt):
        raise exc

    monkeypatch.setattr(ps, "_ensure_home", _REAL_ENSURE_HOME)
    monkeypatch.setattr(hiro.devices, "open_device", lambda: _Dev())
    monkeypatch.setattr(hiro.daily, "make_runtime", lambda dev, popup=None: object())
    monkeypatch.setattr(nav, "goto_home", goto_home)
    for plan_sets in ((None, None), (4, 5)):  # 读编成位前、写编成前各一处
        calls.clear()
        _plan(home, sets=plan_sets)
        rc = ps.main(["--mode", "hajime", "--", "echo", "start"])
        assert rc != 0
        assert not any(c[0] in ("survey", "write", "exec") for c in calls)
        assert "停下：" in capsys.readouterr().out


def test_ensure_home_close_error_does_not_mask_danger_and_releases_lease(monkeypatch):
    """dev.close() 抛错时绝不能覆盖 DangerBlocked 停机信号，且租约仍须释放。"""
    import hiro.daily
    import hiro.devices
    import hiro.runtime.nav as nav
    from hiro.runtime.guard import DangerBlocked

    released = []

    class _Dev:
        def connect(self):
            pass

        def close(self):
            raise OSError("close boom")

    class _Lease:
        def release(self):
            released.append(1)

    monkeypatch.setattr(ps, "_ensure_home", _REAL_ENSURE_HOME)
    monkeypatch.setattr(hiro.devices, "open_device", lambda: _Dev())
    monkeypatch.setattr(hiro.devices, "prepare_task_device", lambda dev, owner_prefix="": _Lease())
    monkeypatch.setattr(hiro.daily, "make_runtime", lambda dev, popup=None: object())
    monkeypatch.setattr(nav, "goto_home", lambda rt: (_ for _ in ()).throw(DangerBlocked("危险弹窗")))

    reason = ps._ensure_home()
    assert reason is not None and "危险弹窗" in reason
    assert released == [1]


def test_goto_home_closes_paid_pack_popup_on_real_frame():
    """N153 第二种（12-02 Windows）：上一局结算完回首页，首页又弹付费礼包「【72時間限定】プロデュースアイドルピースパック（清夏）
    有償 2,000」，写编成认不出首页就停。开局前先 nav.goto_home：认不出首页、用 home_button 点底部 ✕；点击拦截器只拦落在
    「有償 / ジュエル」字上的点，✕ 不在上面。实机帧走真 OCR。"""
    import os
    from pathlib import Path

    from hiro.runtime import guard, nav
    from hiro.runtime.frame import Frame

    import cv2
    import pytest

    p = (
        Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures"))
        / "pages"
        / "pack-offer-popup-win-20261202.jpg"
    )
    if not p.exists():
        pytest.skip(f"没有 {p.name}")
    f = Frame(cv2.imread(str(p)), 0.0)
    assert not nav.at_home(f)
    m = nav.home_button(f)
    assert m is not None
    x, y = m.rect.center
    assert abs(x - 360) <= 30 and abs(y - 1187) <= 30  # 底部 ✕，不是「有償 2,000」按钮（y≈1053）
    word = guard.word_at(f, x, y) or ""
    assert not any(w in word for w in guard.HARD_WORDS)


def test_plan_memory_error_stops_before_writing(home, calls, capsys):
    """N216（12-04 Mac 第 49 张）：方案的回忆段带 error（回忆库存没扫全），原来照样花 6 分钟写支援卡，开局时才报
    「开局没有定用哪一套编成」（原因说错）。现在写编成之前就停，原因写回忆库存。"""
    from hiro.brain import formation_plan as fp

    plan = {"version": fp.PLAN_VERSION, "created": "2026-12-04 00:19:19", "idol": {"idol_card_id": KOTONE, "name": "琴音"},
            "support": {"set": 19}, "memory": {"set": 19, "error": "没有回忆库存（先跑 tools.memory_inventory --live）", "cards": []}}  # fmt: skip
    fp.save_plan(home, plan, "hajime")
    assert ps.main(["--mode", "hajime", "--", "x"]) != 0
    assert not [c for c in calls if c[0] in ("write", "exec", "survey")]
    err = capsys.readouterr().out
    assert "回忆" in err and "扫" in err


def test_plan_memory_error_ignored_when_memory_not_prepared(home, calls):
    """只准备支援卡（--what support）时，回忆段的 error 不拦。"""
    from hiro.brain import formation_plan as fp

    plan = {"version": fp.PLAN_VERSION, "created": "2026-12-04 00:19:19", "idol": {"idol_card_id": KOTONE, "name": "琴音"},
            "support": {"set": 4}, "memory": {"set": None, "error": "没有回忆库存", "cards": []}}  # fmt: skip
    fp.save_plan(home, plan, "hajime")
    assert ps.main(["--mode", "hajime", "--what", "support", "--", "x"]) == 0
