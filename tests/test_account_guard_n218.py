"""N218（用户 12-04 00:5x：「我们不是要做账号隔离机制吗，每个账号扫描到的信息自动储存」）：信息库本来按プロデューサーID 分账号，
但「当前账号」只在扫首页数值时更新；游戏里换了账号没重扫，任务 / 续打 / 锁卡 / 方案都按旧账号算。
每个对局任务开局前先读一次游戏里的プロデューサーID：和信息库一样就照常开；还没记过就记上再开；换了就切到新账号的库存、停下说明。"""

from hiro import account_guard as ag
from hiro.cli.store import Store


def _run(monkeypatch, tmp_path, current, seen):
    monkeypatch.setenv("HIRO_HOME", str(tmp_path))
    st = Store(tmp_path / "hiro.db")
    if current:
        st.switch_account(current)
    calls = []
    monkeypatch.setattr(ag, "_read_account", lambda: {"producer_id": seen, "name": "P", "plv": 38, "ap": 100})
    monkeypatch.setattr(ag, "_exec", lambda argv: calls.append(argv) or 0)
    rc = ag.main(["--", "python", "-m", "hiro.runtime.nia_sample", "new"])
    return rc, calls, Store(tmp_path / "hiro.db").current_account()


def test_same_account_starts(monkeypatch, tmp_path):
    rc, calls, acc = _run(monkeypatch, tmp_path, "ZXCV9012", "ZXCV9012")
    assert rc == 0 and calls and acc == "ZXCV9012"


def test_first_seen_account_recorded_and_starts(monkeypatch, tmp_path):
    rc, calls, acc = _run(monkeypatch, tmp_path, None, "ZXCV9012")
    assert rc == 0 and calls and acc == "ZXCV9012"


def test_switched_account_switches_store_and_stops(monkeypatch, tmp_path, capsys):
    rc, calls, acc = _run(monkeypatch, tmp_path, "QWER5678", "ZXCV9012")
    assert rc == ag.EXIT_SWITCHED and not calls and acc == "ZXCV9012"
    err = capsys.readouterr().out
    assert "ZXCV9012" in err and "QWER5678" in err and "重新开局" in err


def test_unreadable_id_starts_with_warning(monkeypatch, tmp_path, capsys):
    """读不出 ID（弹窗挡住等）不拦：照常开，留一句警告。"""
    rc, calls, acc = _run(monkeypatch, tmp_path, "ZXCV9012", None)
    assert rc == 0 and calls and acc == "ZXCV9012"


def test_jobs_wrap_game_kinds(monkeypatch, tmp_path):
    from hiro.cli import jobs

    monkeypatch.delenv("HIRO_ACCOUNT_CHECK", raising=False)
    argv = jobs.KINDS["nia"].argv({"command": "new", "idol": "i_card-amao-3-023", "difficulty": "pro"}, tmp_path)
    assert argv[1:3] == ["-m", "hiro.account_guard"] and "--" in argv
    monkeypatch.setenv("HIRO_ACCOUNT_CHECK", "0")
    argv = jobs.KINDS["nia"].argv({"command": "new", "idol": "i_card-amao-3-023", "difficulty": "pro"}, tmp_path)
    assert "hiro.account_guard" not in argv


def test_scan_continues_after_switch(monkeypatch, tmp_path):
    """扫描任务：换了账号就切过去接着扫（结果记在新账号名下），不停。"""
    monkeypatch.setenv("HIRO_HOME", str(tmp_path))
    Store(tmp_path / "hiro.db").switch_account("QWER5678")
    calls = []
    monkeypatch.setattr(ag, "_read_account", lambda: {"producer_id": "ZXCV9012"})
    monkeypatch.setattr(ag, "_exec", lambda argv: calls.append(argv) or 0)
    assert ag.main(["--continue", "--", "python", "-m", "hiro.produce.idol_scan"]) == 0
    assert calls and Store(tmp_path / "hiro.db").current_account() == "ZXCV9012"


def test_jobs_wrap_scans_with_continue(monkeypatch, tmp_path):
    from hiro.cli import jobs

    monkeypatch.delenv("HIRO_ACCOUNT_CHECK", raising=False)
    argv = jobs.KINDS["scan-idols"].argv({}, tmp_path)
    assert argv[1:4] == ["-m", "hiro.account_guard", "--continue"]


def test_jobs_resume_command_not_wrapped(monkeypatch, tmp_path):
    """续跑（command=resume）不包守卫：游戏可能停在培育里，不能为了读账号去首页、打断进行中的局（同 _with_prepare / _refresh_before_start）。"""
    from hiro.cli import jobs

    monkeypatch.delenv("HIRO_ACCOUNT_CHECK", raising=False)
    for kind in ("hif", "hajime", "nia"):
        argv = jobs.KINDS[kind].argv({"command": "resume"}, tmp_path)
        assert "hiro.account_guard" not in argv, kind
    argv = jobs.KINDS["nia"].argv({"command": "new", "idol": "i_card-amao-3-023", "difficulty": "pro"}, tmp_path)
    assert "hiro.account_guard" in argv  # 开新局照旧包


def test_resume_blocked_stops_not_passes(monkeypatch, tmp_path, capsys):
    """读账号时撞上 ResumeBlocked（要人接手的停机）：不放行，停下写明、退出码非 0。"""
    from hiro.loop.errors import ResumeBlocked

    monkeypatch.setenv("HIRO_HOME", str(tmp_path))
    calls = []

    def boom():
        raise ResumeBlocked("培育在其他端末进行中")

    monkeypatch.setattr(ag, "_read_account", boom)
    monkeypatch.setattr(ag, "_exec", lambda argv: calls.append(argv) or 0)
    rc = ag.main(["--", "python", "-m", "hiro.runtime.nia_sample", "new"])
    assert rc != 0 and not calls
    err = capsys.readouterr().out
    assert "停下：" in err and "培育在其他端末进行中" in err


def test_other_exception_still_passes(monkeypatch, tmp_path):
    monkeypatch.setenv("HIRO_HOME", str(tmp_path))
    calls = []

    def boom():
        raise RuntimeError("OCR 挂了")

    monkeypatch.setattr(ag, "_read_account", boom)
    monkeypatch.setattr(ag, "_exec", lambda argv: calls.append(argv) or 0)
    assert ag.main(["--", "python", "x"]) == 0 and calls


def _run_reads(monkeypatch, tmp_path, current, reads):
    """按顺序给每次读账号一个结果（读不够就一直给最后一个）。"""
    monkeypatch.setenv("HIRO_HOME", str(tmp_path))
    st = Store(tmp_path / "hiro.db")
    if current:
        st.switch_account(current)
    seq, calls = list(reads), []

    def read():
        return {"producer_id": seq.pop(0) if len(seq) > 1 else seq[0]}

    monkeypatch.setattr(ag, "_read_account", read)
    monkeypatch.setattr(ag, "_exec", lambda argv: calls.append(argv) or 0)
    rc = ag.main(["--", "python", "x"])
    return rc, calls, Store(tmp_path / "hiro.db").current_account()


def test_one_char_misread_is_same_account(monkeypatch, tmp_path):
    """OCR 误读一个字：当同一账号，不切库不停。"""
    rc, calls, acc = _run_reads(monkeypatch, tmp_path, "ZXCV9012", ["ZXCV9013"])
    assert rc == 0 and calls and acc == "ZXCV9012"


def test_confusable_pairs_are_same_account(monkeypatch, tmp_path):
    """差异只在 0/O、1/I、5/S、8/B 这类混淆对上（可以不止一个字符）：同一账号。"""
    rc, calls, acc = _run_reads(monkeypatch, tmp_path, "L0L85S1Z", ["LOLB5SIZ"])
    assert rc == 0 and calls and acc == "L0L85S1Z"


def test_new_id_read_twice_same_switches(monkeypatch, tmp_path):
    rc, calls, acc = _run_reads(monkeypatch, tmp_path, "QWER5678", ["ZXCV9012", "ZXCV9012"])
    assert rc == ag.EXIT_SWITCHED and not calls and acc == "ZXCV9012"


def test_new_id_read_twice_different_does_not_switch(monkeypatch, tmp_path, caplog):
    """两次读到的新 ID 不一致：不切库、放行，留警告。"""
    rc, calls, acc = _run_reads(monkeypatch, tmp_path, "QWER5678", ["ZXCV9012", "KQXM93TD"])
    assert rc == 0 and calls and acc == "QWER5678"
    assert any("不一致" in r.getMessage() for r in caplog.records)


def test_collect_all_steps_run_with_account_check_off(monkeypatch, tmp_path):
    """一键全收集外层已核过账号：每步子任务不再包守卫（argv 在调用时读开关，要在算 argv 之前关），环境带 HIRO_ACCOUNT_CHECK=0，调用完恢复。"""
    import os

    from hiro import collect_all

    monkeypatch.delenv("HIRO_ACCOUNT_CHECK", raising=False)
    seen = []

    class R:
        returncode = 0

    def runner(argv, env=None):
        seen.append((argv, env))
        return R()

    collect_all.run(tmp_path, ["idols", "supports"], runner=runner, importer=lambda *a, **k: {"count": 0})
    assert len(seen) == 2
    for argv, env in seen:
        assert "hiro.account_guard" not in argv and env["HIRO_ACCOUNT_CHECK"] == "0"
    assert "HIRO_ACCOUNT_CHECK" not in os.environ


def test_resume_chain_skips_account_switch_stop_and_continues_with_original(tmp_path):
    """A 的局打到一半，换成 B 开局被守卫停下（退出码 EXIT_SWITCHED，没打过），再切回 A 续打：仍接 A 原来的那局 trace，不被那个换号停下的任务挡住。"""
    import json
    import time

    from hiro.cli import jobs

    jdir = jobs.jobs_dir(tmp_path)
    traces = tmp_path / "work" / "traces"
    now = time.time()
    a_old = {"id": "20261204-100000-aaaa", "kind": "nia", "account": "ZXCV9012", "state": "stopped",
             "params": {"idol": "i_card-amao-3-023"}, "ended_at": now - 100}  # fmt: skip
    # 换号停下的那个任务：没记账号（守卫在开局前就停了），退出码 8，更新
    b_stop = {"id": "20261204-110000-bbbb", "kind": "nia", "state": "failed", "exit_code": ag.EXIT_SWITCHED,
              "params": {"idol": "i_card-other"}, "ended_at": now - 10}  # fmt: skip
    for j in (a_old, b_stop):
        (jdir / j["id"]).mkdir(parents=True)
        (jdir / j["id"] / "job.json").write_text(json.dumps(j), encoding="utf-8")
    (traces / a_old["id"]).mkdir(parents=True)
    out = jobs.resume_chain(jdir, traces, "nia", {"command": "resume"}, account="ZXCV9012")
    assert out["trace"] == f"{a_old['id']}-r1" and out["idol"] == "i_card-amao-3-023"


HIF_MAIN = ["python", "-m", "hiro.run_hif", "new", "--mode", "main", "--trace", "j", "--idol", "i_card-kllj-3-006"]


def _guard_finals(monkeypatch, tmp_path, inner, on_page):
    monkeypatch.setenv("HIRO_HOME", str(tmp_path))
    Store(tmp_path / "hiro.db").switch_account("ZXCV9012")
    calls, reads = [], []
    monkeypatch.setattr(ag, "_read_account", lambda: reads.append(1) or {"producer_id": "ZXCV9012"})
    monkeypatch.setattr(ag, "_exec", lambda argv: calls.append(argv) or 0)
    monkeypatch.setattr(ag, "_finals_page_open", lambda: on_page, raising=False)
    return ag.main(["--", *inner]), calls, reads


def test_hif_main_on_finals_page_skips_account_read(monkeypatch, tmp_path):
    """12-17 实机：用户在游戏里停在本战第 1 步（选好了回忆）再开本战，开局前读账号先回首页读プロフィール，
    run_hif 起来时第 1 步早没了，又从首页走一遍。选拔后接着开的本战（--chained）同理。停在本战开局页时不读账号、直接开。"""
    rc, calls, reads = _guard_finals(monkeypatch, tmp_path, HIF_MAIN, True)
    assert rc == 0 and calls == [HIF_MAIN] and reads == []


def test_hif_main_from_home_still_checks_account(monkeypatch, tmp_path):
    rc, calls, reads = _guard_finals(monkeypatch, tmp_path, HIF_MAIN, False)
    assert rc == 0 and calls and reads == [1]


def test_only_hif_main_looks_for_finals_page(monkeypatch, tmp_path):
    """选拔 / 别的培育不看本战开局页（照常读账号）。"""
    qual = [*HIF_MAIN[:5], "qualify", *HIF_MAIN[6:]]
    for inner in (qual, ["python", "-m", "hiro.runtime.nia_sample", "new"]):
        rc, calls, reads = _guard_finals(monkeypatch, tmp_path, inner, True)
        assert rc == 0 and calls and reads == [1], inner


def test_chained_main_is_not_wrapped_and_main_skips_memory_refresh(monkeypatch, tmp_path):
    """选拔后接着开的本战（chained）不核对账号（选拔任务刚核过、同一局）；本战不包开局前补扫回忆（不走编成，还会把停着的页带走）。"""
    from hiro.cli import jobs

    monkeypatch.delenv("HIRO_ACCOUNT_CHECK", raising=False)
    monkeypatch.setenv("HIRO_SCAN_BEFORE_START", "1")
    main = {"command": "new", "mode": "main", "idol": "i_card-kllj-3-006"}
    argv = jobs.KINDS["hif"].argv({**main, "chained": True}, tmp_path)
    assert "hiro.account_guard" not in argv and "hiro.memory_refresh" not in argv
    argv = jobs.KINDS["hif"].argv(main, tmp_path)
    assert "hiro.account_guard" in argv and "hiro.memory_refresh" not in argv
    argv = jobs.KINDS["hif"].argv({**main, "mode": "qualify"}, tmp_path)
    assert "hiro.memory_refresh" in argv


class _Dev:
    def __init__(self, pages, fail=False):
        self.pages, self.fail, self.closed, self.shots = list(pages), fail, False, 0

    def connect(self):
        if self.fail:
            raise OSError("没连上")

    def close(self):
        self.closed = True


def _look(monkeypatch, dev):
    from types import SimpleNamespace as NS

    import hiro.daily
    import hiro.devices
    from hiro.runtime import opening

    def shot():
        dev.shots += 1
        return NS(on=dev.pages.pop(0) if len(dev.pages) > 1 else dev.pages[0])

    monkeypatch.setattr(hiro.devices, "open_device", lambda: dev)
    monkeypatch.setattr(hiro.daily, "make_runtime", lambda d, popup=None: NS(screen=NS(shot=shot)))
    monkeypatch.setattr(opening, "on_finals_page", lambda f: f.on)
    monkeypatch.setattr("time.sleep", lambda s: None)
    return ag._finals_page_open()


def test_finals_page_open_looks_a_few_frames_and_closes_device(monkeypatch):
    dev = _Dev([False, True])
    assert _look(monkeypatch, dev) is True and dev.shots == 2 and dev.closed
    dev = _Dev([False])
    assert _look(monkeypatch, dev) is False and dev.shots == ag.FINALS_LOOKS and dev.closed
    dev = _Dev([True], fail=True)  # 设备没连上：当不是（照常读账号），不抛
    assert _look(monkeypatch, dev) is False and dev.closed
