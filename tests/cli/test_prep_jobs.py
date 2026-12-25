"""开局前准备的任务：写编成、检查游戏设置、调 DMM 窗口。"""

import sys  # noqa: F401

from hiro.cli.jobs import KINDS


def test_write_formation_argv_and_flags(hiro_home, tmp_path):
    k = KINDS["write-formation"]
    argv = k.argv({"scenario": "hajime", "dry_run": True, "what": "memory"}, tmp_path)
    assert argv[1].replace("\\", "/").endswith("tools/write_formation.py")
    assert argv[2:] == ["--mode", "hajime", "--what", "memory", "--dry-run"]
    assert k.argv({}, tmp_path)[2:] == [
        "--mode",
        "hajime",
    ]  # 不给模式按「初」：所有账号都开放（12-03 低等级账号 H.I.F 没解锁）
    assert k.pausable is False
    assert "对比" in k.summary({"dry_run": True}) and "写入" in k.summary({})


def test_scan_formations_defaults_to_all_open_modes(tmp_path):
    """N246（12-10）：同一句「扫描一下游戏里的编成」，AI 有时只传初、有时初 + N.I.A（第 29 / 43 / 69 张只读了初）。
    不传模式就一次读完所有已开放的模式（formation_survey --mode open：没解锁的按档案跳过、切的时候撞到锁也只跳过那一个，
    不像原来写死 H.I.F 那样整个任务停下，12-03 低等级账号）；点名某个模式才只读那个。"""
    k = KINDS["scan-formations"]
    argv = k.argv({}, tmp_path)
    assert argv[argv.index("--mode") + 1] == "open"
    assert k.summary({}) == "读取所有已开放模式的编成位"
    argv = k.argv({"scenario": "hif"}, tmp_path)
    assert argv[argv.index("--mode") + 1] == "hif" and k.summary({"scenario": "hif"}) == "读取 H.I.F 编成位"


def test_run_start_scan_formations_without_scenario_reads_all_modes(run_cli):
    """命令行 / 初星助手不传 --scenario：待确认卡写「所有已开放模式」，job.json 里记 scenario=open。"""
    code, env = run_cli("run", "start", "scan-formations")
    assert code == 3 and env["data"]["pending"]["summary"] == "读取所有已开放模式的编成位"
    code, env = run_cli("run", "start", "scan-formations", "--scenario", "open")
    assert code == 3 and env["data"]["pending"]["summary"] == "读取所有已开放模式的编成位"
    code, env = run_cli("run", "start", "scan-formations", "--scenario", "nia")
    assert code == 3 and env["data"]["pending"]["summary"] == "读取 N.I.A 编成位"


def test_write_formation_refuses_open(run_cli, hiro_home):
    """open 只用于读编成位：写编成必须点名一个模式。"""
    hiro_home.mkdir(parents=True, exist_ok=True)
    (hiro_home / "formation-plan.json").write_text("{}", encoding="utf-8")
    code, env = run_cli("run", "start", "write-formation", "--scenario", "open")
    assert env["ok"] is False and env["error"]["code"] == "bad_args" and code == 2


def test_write_formation_summary_defaults_to_hajime():
    assert "初" in KINDS["write-formation"].summary({}) and "H.I.F" not in KINDS["write-formation"].summary({})


def test_run_start_write_formation_is_pending(run_cli, hiro_home):
    hiro_home.mkdir(parents=True, exist_ok=True)
    (hiro_home / "formation-plan.json").write_text("{}", encoding="utf-8")
    code, env = run_cli("run", "start", "write-formation", "--scenario", "nia", "--dry-run")
    assert code == 3 and "对比" in env["data"]["pending"]["summary"]


def test_write_formation_without_plan_is_refused_before_confirm(run_cli):
    _code, env = run_cli("run", "start", "write-formation")
    assert env["ok"] is False and env["error"]["code"] == "no_plan"


def test_check_settings_writes_json_for_ingest(tmp_path):
    k = KINDS["check-settings"]
    argv = k.argv({}, tmp_path)
    assert argv[1].replace("\\", "/").endswith("tools/check_settings.py") and argv[2:] == [
        "--json",
        str(tmp_path / "out.json"),
    ]
    assert k.output == "game_settings" and k.pausable is False
    assert "检查游戏设置" in k.summary({})
    fix = k.argv({"fix": True}, tmp_path)
    assert fix[2:] == ["--json", str(tmp_path / "out.json"), "--fix"] and "修正" in k.summary({"fix": True})


def test_fit_window_only_on_windows(run_cli, monkeypatch):
    import hiro.cli.jobs as jobs

    k = KINDS["fit-window"]
    assert k.argv({}, None)[1:] == ["-m", "hiro.devices.win_window", "fit"]
    monkeypatch.setattr(jobs.sys, "platform", "darwin")
    _code, env = run_cli("run", "start", "fit-window")
    assert env["ok"] is False and env["error"]["code"] == "windows_only"


def test_scan_account_job_and_ingest(run_cli, tmp_path):
    import json

    k = KINDS["scan-account"]
    from hiro.cli.jobs import ACCOUNT_SCAN

    assert ACCOUNT_SCAN == "hiro.daily.account_scan"  # 首页数值 + プロフィール的プロデューサーID（11-25 起）
    assert k.argv({}, tmp_path)[1:] == ["-m", ACCOUNT_SCAN, "--out", str(tmp_path / "out.json")]
    assert k.output == "account" and k.pausable is False
    p = tmp_path / "a.json"
    p.write_text(
        json.dumps({"scanned_at": "2026-11-17 18:00:00", "plv": 65, "ap": 85, "ap_max": 100, "jewel": 15220}),
        encoding="utf-8",
    )
    run_cli("info", "import", "--kind", "account", str(p))
    _, env = run_cli("info", "summary")
    assert env["data"]["account"] == {
        "plv": 65,
        "ap": 85,
        "ap_max": 100,
        "jewel": 15220,
        "producer_id": None,
        "name": None,
    }
    assert env["data"]["kinds"]["account"]["scanned_at"] == "2026-11-17 18:00:00"


def _job(home, name, kind, params, started_at):
    import json

    from hiro.cli.jobs import jobs_dir

    d = jobs_dir(home) / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "job.json").write_text(
        json.dumps({"kind": kind, "params": params, "started_at": started_at}), encoding="utf-8"
    )


def test_wrote_formation_since_legacy_record_counts_for_every_mode(hiro_home):
    """#360 CodeRabbit：缺省改「初」前的写编成任务 job.json 里没有 scenario，实际写的是 H.I.F；
    认不出写的是哪个模式，就保守地让每个模式的空位快照都失效，不按新缺省值当成「初」。"""
    import time

    from hiro.cli import cmd_run

    _job(hiro_home, "old", "write-formation", {}, time.time())
    assert cmd_run._wrote_formation_since("2020-01-01 00:00:00", "hif")
    assert cmd_run._wrote_formation_since("2020-01-01 00:00:00", "hajime")


def test_wrote_formation_since_explicit_mode_only_its_own(hiro_home):
    import time

    from hiro.cli import cmd_run

    _job(hiro_home, "new", "write-formation", {"scenario": "hif"}, time.time())
    assert cmd_run._wrote_formation_since("2020-01-01 00:00:00", "hif")
    assert not cmd_run._wrote_formation_since("2020-01-01 00:00:00", "hajime")


def test_params_record_actual_scenario_for_formation_jobs():
    """新任务把实际用的模式写进 job.json（缺省时写 hajime），以后判断写过哪个模式不靠猜。"""
    from hiro.cli import cmd_run

    assert cmd_run._params({"kind": "write-formation"})["scenario"] == "hajime"
    assert cmd_run._params({"kind": "scan-formations"})["scenario"] == "open"  # N246：读编成位缺省读所有已开放模式
    assert cmd_run._params({"kind": "write-formation", "scenario": "nia"})["scenario"] == "nia"
    assert "scenario" not in cmd_run._params({"kind": "daily"})
