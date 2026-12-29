"""开局前检查（hiro run start 的 precheck / 确认摘要）：问题在待确认之前就说清楚，不开一个注定失败的任务。

Mac 11-24：H.I.F（01:31）和「初」藤田ことね（16:08）的编成方案是给月村手毬的，任务进了游戏流程才报
「开局要编成号」退出；18:27 那局考试出牌算法没加载上，整局退回规则打，只有日志里一行 WARNING。"""

import json

import pytest

KOTONE = "i_card-skin-fktn-3-000"


def _plan(home, idol="i_card-ttmr-3-000", name="Luna say maybe"):
    home.mkdir(parents=True, exist_ok=True)
    plan = {"idol": {"idol_card_id": idol, "name": name}, "support": {"set": 16}, "memory": {"set": 9}}
    (home / "formation-plan.json").write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")


@pytest.fixture(autouse=True)
def _algo_ok(monkeypatch):
    from hiro.cli import cmd_run

    original = cmd_run.exam_algo_problem
    monkeypatch.setattr(cmd_run, "exam_algo_problem", lambda: None)
    return original


# 方案是给别的偶像的、有库存时：自动给这张卡出方案（tests/cli/test_plan_per_idol.py）。这里是没有库存、出不了方案的情况
@pytest.mark.parametrize("kind", ["hajime", "nia"])
def test_plan_for_another_idol_without_inventory_is_refused_before_confirm(run_cli, hiro_home, kind):
    _plan(hiro_home)
    _code, env = run_cli("run", "start", kind, "--idol", KOTONE, "--difficulty", "master")
    assert env["ok"] is False and env["error"]["code"] == "no_plan"
    assert "扫描" in env["error"]["hint"] and "自动生成方案" in env["error"]["hint"]


def test_no_plan_is_refused_before_confirm(run_cli, hiro_home):
    _code, env = run_cli("run", "start", "hajime", "--idol", KOTONE)
    assert env["ok"] is False and env["error"]["code"] == "no_plan"


def test_explicit_plan_file_for_another_idol_is_still_refused(run_cli, hiro_home, tmp_path, monkeypatch):
    other = tmp_path / "my-plan.json"
    other.write_text(
        json.dumps({"idol": {"idol_card_id": "i_card-ttmr-3-000", "name": "Luna say maybe"}}), encoding="utf-8"
    )
    monkeypatch.setenv("HIRO_FORMATION_PLAN", str(other))
    _code, env = run_cli("run", "start", "hajime", "--idol", KOTONE)
    assert env["error"]["code"] == "plan_other_idol" and "Luna say maybe" in env["error"]["message"]
    assert "plan formation --idol i_card-fktn-3-000 --mode hajime" in env["error"]["hint"]


def test_hif_qualify_checks_plan_but_main_and_resume_do_not(run_cli, hiro_home):
    _plan(hiro_home)
    _code, env = run_cli("run", "start", "hif", "--idol", KOTONE, "--mode", "qualify")
    assert env["error"]["code"] == "no_plan"
    for extra in (("--mode", "main"), ("--command", "resume")):
        code, env = run_cli("run", "start", "hif", "--idol", KOTONE, *extra)
        assert code == 3 and env["data"]["pending"], extra  # 本战不走编成步骤、续跑不重新编成


def test_matching_plan_or_explicit_sets_pass(run_cli, hiro_home):
    _plan(hiro_home, idol="i_card-fktn-3-000", name="世界一可愛い私")
    code, env = run_cli("run", "start", "hajime", "--idol", KOTONE)
    assert code == 3 and env["data"]["pending"]
    (hiro_home / "formation-plan.json").unlink()
    code, env = run_cli("run", "start", "hajime", "--idol", KOTONE, "--support-set", "3", "--memory-set", "7")
    assert code == 3 and env["data"]["pending"]


def test_confirm_summary_warns_when_exam_algo_is_missing(run_cli, hiro_home, monkeypatch):
    from hiro.cli import cmd_run

    _plan(hiro_home, idol="i_card-fktn-3-000")
    monkeypatch.setattr(cmd_run, "exam_algo_problem", lambda: "缺 Python 模块 gkbench")
    code, env = run_cli("run", "start", "hajime", "--idol", KOTONE)
    summary = env["data"]["pending"]["summary"]
    assert code == 3 and "考试出牌只能用规则" in summary and "gkbench" in summary


def test_desktop_start_emits_pending_before_loading_exam_algo(hiro_home, monkeypatch):
    from hiro.cli import cmd_run, main

    _plan(hiro_home, idol="i_card-fktn-3-000", name="世界一可愛い私")
    frames = []

    def probe(*, on_check):
        on_check()
        assert len(frames) == 1 and frames[0]["data"]["exam_check_pending"] is True
        assert frames[0]["data"]["pending"]["plan"]["support"]["set"] == 16
        return "缺 Python 模块 gkbench"

    monkeypatch.setattr(cmd_run, "exam_algo_problem", probe)
    monkeypatch.setattr(main, "emit", frames.append)
    monkeypatch.setenv("HIRO_DESKTOP_START_PREVIEW", "1")
    assert main.main(["run", "start", "hajime", "--idol", KOTONE]) == 3
    assert len(frames) == 2
    first, final = (frame["data"] for frame in frames)
    assert first["pending"] == final["pending"]
    assert "gkbench" in final["exam_warning"] and "exam_check_pending" not in final


def test_disabled_uinet_creates_confirmation_without_a_probe(hiro_home, monkeypatch, _algo_ok):
    from hiro.cli import cmd_run, main, play_prefs

    _plan(hiro_home, idol="i_card-fktn-3-000")
    (hiro_home / "settings.json").write_text('{"exam_uinet_off": true, "exam_uinet_resident": true}', encoding="utf-8")
    monkeypatch.setenv("HIRO_BENCH_ADVISOR", "1")
    monkeypatch.setenv("HIRO_DESKTOP_START_PREVIEW", "1")
    frames = []
    monkeypatch.setattr(cmd_run, "exam_algo_problem", _algo_ok)
    monkeypatch.setattr(main, "emit", frames.append)
    assert main.main(["run", "start", "hajime", "--idol", KOTONE]) == 3
    assert len(frames) == 1 and frames[0]["data"]["exam_warning"] == ""
    job_env = play_prefs.env_from_settings(hiro_home)
    assert job_env["HIRO_UINET"] == "0" and job_env["HIRO_UINET_RESIDENT"] == ""
    assert "HIRO_BENCH_ADVISOR" not in job_env


def test_desktop_reuses_success_but_rechecks_changed_inputs_and_failures(hiro_home, monkeypatch, _algo_ok):
    import subprocess
    from types import SimpleNamespace

    from hiro.bench_bridge import UINET_COMMIT, UINET_TABLES
    from hiro.cli import cmd_run, main

    _plan(hiro_home, idol="i_card-fktn-3-000")
    master = hiro_home / "master"
    bench = hiro_home / "bench"
    for path in (master, bench):
        path.mkdir()

    def write_master(commit: str) -> None:
        (master / "current.json").write_text(json.dumps({"commit": commit}), encoding="utf-8")
        exported = bench / f"uinet-master-{commit[:12]}"
        exported.mkdir(exist_ok=True)
        for table in UINET_TABLES:
            (exported / f"{table}.jsonl").write_bytes(b"")

    write_master("test-snapshot-1")
    model = bench / f"gkms_uinet-{UINET_COMMIT[:12]}-opset18.onnx"
    model.write_bytes(b"model")

    monkeypatch.setenv("HIRO_DESKTOP_START_PREVIEW", "1")
    monkeypatch.setenv("HIRO_BENCH_ADVISOR", "1")
    monkeypatch.setenv("HIRO_BENCH_ALGO", "uinet")
    monkeypatch.setenv("HIRO_BENCH_CACHE", str(bench))
    monkeypatch.setenv("GAKUMAS_MASTER_DIR", str(master))
    for name in ("GAKUMAS_MASTER_COMMIT", "GKBENCH_UINET_MASTER", "GKMS_UINET_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(cmd_run, "exam_algo_problem", _algo_ok)

    frames = []
    calls = []
    outcomes = iter([0, 0, 0, 0, 1, 0])

    def check(argv, **kw):
        assert argv[-2:] == ["hiro.bench_bridge", "check"]
        assert frames[-1]["data"]["exam_check_pending"] is True
        code = next(outcomes)
        calls.append(code)
        return SimpleNamespace(returncode=code, stdout="缺 Python 模块 gkbench", stderr="")

    monkeypatch.setattr(subprocess, "run", check)
    monkeypatch.setattr(main, "emit", frames.append)

    def start(expected_frames, warning=""):
        frames.clear()
        assert main.main(["run", "start", "hajime", "--idol", KOTONE]) == 3
        assert len(frames) == expected_frames
        result = frames[-1]["data"]["exam_warning"]
        if warning:
            assert warning in result
        else:
            assert result == ""

    start(2)
    start(1)
    model.write_bytes(b"updated model")
    start(2)
    start(1)
    write_master("test-snapshot-2")
    start(2)
    start(1)
    monkeypatch.setenv("HIRO_BENCH_ALGO", "uinet:threads=2")
    start(2)
    start(1)
    model.write_bytes(b"broken model")
    start(2, "gkbench")
    start(2)
    start(1)
    assert calls == [0, 0, 0, 0, 1, 0]


# ---------------------------------------------------------------- 写编成：库存 / 方案过期
def _write_setup(home, *, mem_scanned, plan_created, produce_ended=None):
    from datetime import datetime

    from hiro.cli.store import Store

    home.mkdir(parents=True, exist_ok=True)
    plan = {
        "created": plan_created,
        "idol": {"idol_card_id": "i_card-fktn-3-000"},
        "support": {"set": 16},
        "memory": {"set": 9, "chosen": [{"cell": [128, 2]}]},
    }
    (home / "formation-plan.json").write_text(json.dumps(plan), encoding="utf-8")
    Store(home / "hiro.db").save_snapshot(
        "memories", [{"id": "m1"}], source="scan:x", scanned_at=mem_scanned, complete=True
    )
    if produce_ended:
        d = home / "jobs" / "20261123-203335-07cd"
        d.mkdir(parents=True)
        ended = datetime.strptime(produce_ended, "%Y-%m-%d %H:%M:%S").timestamp()
        (d / "job.json").write_text(
            json.dumps({"kind": "hajime", "state": "done", "ended_at": ended}), encoding="utf-8"
        )


def test_write_refused_when_a_produce_finished_after_memory_scan(run_cli, hiro_home, monkeypatch):
    """Mac 11-24 16:44：回忆库存 11-23 11:22 扫的，11-23 20:33 那局「初」打完又多了一份回忆、列表位置变了，
    写编成翻了 28 格没找到方案里的回忆才停。打的局多到可能挪出搜索范围时，写之前就说清楚：先重扫回忆、重出方案。
    （11-28 起估计新回忆在 STALE_NEW_OK 份以内不拦：这里把上限调成 0 测拦的那条路）"""
    from hiro.cli import cmd_run

    monkeypatch.setattr(cmd_run, "STALE_NEW_OK", 0)
    _write_setup(hiro_home, mem_scanned="2026-11-23 11:22:48", plan_created="2026-11-24 16:40:00",
                 produce_ended="2026-11-23 21:23:10")  # fmt: skip
    _code, env = run_cli("run", "start", "write-formation", "--scenario", "hajime")
    assert env["ok"] is False and env["error"]["code"] == "inventory_stale"
    assert "重扫回忆" in env["error"]["hint"] and "编成方案" in env["error"]["hint"]


def test_write_refused_when_plan_is_older_than_memory_scan(run_cli, hiro_home):
    _write_setup(hiro_home, mem_scanned="2026-11-24 18:09:09", plan_created="2026-11-24 16:40:00")
    _code, env = run_cli("run", "start", "write-formation", "--scenario", "hajime")
    assert env["ok"] is False and env["error"]["code"] == "plan_stale"
    assert "编成方案" in env["error"]["hint"]


def test_write_allowed_when_scan_and_plan_are_fresh(run_cli, hiro_home):
    """Mac 11-24 18:09 重扫回忆、18:09:37 出方案、18:10 写编成成功：这种顺序放行。"""
    _write_setup(hiro_home, mem_scanned="2026-11-24 18:09:09", plan_created="2026-11-24 18:09:37",
                 produce_ended="2026-11-23 21:23:10")  # fmt: skip
    code, env = run_cli("run", "start", "write-formation", "--scenario", "hajime")
    assert code == 3 and env["data"]["pending"]


def test_write_support_only_or_dry_run_skip_memory_freshness(run_cli, hiro_home):
    _write_setup(hiro_home, mem_scanned="2026-11-23 11:22:48", plan_created="2026-11-24 16:40:00",
                 produce_ended="2026-11-23 21:23:10")  # fmt: skip
    for extra in (("--what", "support"), ("--dry-run",)):
        code, env = run_cli("run", "start", "write-formation", "--scenario", "hajime", *extra)
        assert code == 3 and env["data"]["pending"], extra


# ---------------------------------------------------------------- 方案没定编成号（11-26 Mac：方案没带编成号，确认后才报「new 开局要编成号」）


def _plan_no_set(home, idol="i_card-fktn-3-000"):
    home.mkdir(parents=True, exist_ok=True)
    plan = {"idol": {"idol_card_id": idol, "name": "世界一可愛い私"}, "support": {"set": None}, "memory": {"set": None}}
    (home / "formation-plan.json").write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")


def test_plan_without_set_is_refused_before_confirm(run_cli, hiro_home, auto_formation_off):
    _plan_no_set(hiro_home)
    _code, env = run_cli("run", "start", "hajime", "--idol", KOTONE)
    assert env["ok"] is False and env["error"]["code"] == "plan_no_set"
    assert "编成位" in env["error"]["message"] and "--support-set" not in env["error"]["message"]
    assert "--support-set" in env["error"]["hint"] and "info formations" in env["error"]["hint"]
    # 开局时直接给了编成号就照常
    code, env = run_cli("run", "start", "hajime", "--idol", KOTONE, "--support-set", "3", "--memory-set", "7")
    assert code == 3 and env["data"]["pending"]


def test_write_formation_without_set_is_refused(run_cli, hiro_home):
    _plan_no_set(hiro_home)
    _code, env = run_cli("run", "start", "write-formation", "--scenario", "hajime", "--what", "support")
    assert env["ok"] is False and env["error"]["code"] == "plan_no_set"


def test_only_one_set_given_checks_the_other_in_plan(run_cli, hiro_home, auto_formation_off):
    """CodeRabbit #88：只给了支援卡编成号，回忆编成号还要看方案；方案里也没有就在确认前说。"""
    _plan_no_set(hiro_home)
    _code, env = run_cli("run", "start", "hajime", "--idol", KOTONE, "--support-set", "3")
    assert env["ok"] is False and env["error"]["code"] == "plan_no_set" and "回忆" in env["error"]["message"]
    assert "支援卡" not in env["error"]["message"]


def test_write_freshness_uses_slice_scan_time_for_slice_plans(run_cli, hiro_home):
    """设计 5.6 / D14：方案来自分片库存时，新鲜度看方案用到的那几片的扫描时间，不看旧的整表快照。
    整表 11-23 扫的、之后打过一局；但方案用的片 11-24 18:00 刚补扫过 → 放行。"""
    from hiro.cli.store import Store

    _write_setup(hiro_home, mem_scanned="2026-11-23 11:22:48", plan_created="2026-11-24 18:05:00",
                 produce_ended="2026-11-23 21:23:10")  # fmt: skip
    plan = json.loads((hiro_home / "formation-plan.json").read_text(encoding="utf-8"))
    plan["memory"]["chosen"] = [{"cell": [3, 0], "slice": "sense:hif"}]
    (hiro_home / "formation-plan.json").write_text(json.dumps(plan), encoding="utf-8")
    Store(hiro_home / "hiro.db").save_slice(
        "sense:hif", [], mode="incremental", complete=True, scanned_at="2026-11-24 18:00:00"
    )
    code, env = run_cli("run", "start", "write-formation", "--scenario", "hajime")
    assert code == 3 and env["data"]["pending"], env


def test_sliced_inventory_tolerates_a_few_runs(hiro_home, monkeypatch):
    """用户 11-28：分片库存（入手排序、新的在前）扫完又打了两局，写回忆不要求重扫（新回忆只把旧的往后推几格，写的时候上下找、逐格核对）。
    估计多出来的回忆超过 STALE_NEW_OK 份才要求重扫（H.I.F 一局按 2 份）。"""
    from datetime import datetime

    from hiro.cli import cmd_run
    from hiro.cli.store import Store

    import pytest

    hiro_home.mkdir(parents=True, exist_ok=True)
    plan = {"created": "2026-11-28 10:00:00", "idol": {"idol_card_id": "i_card-fktn-3-000"}, "support": {"set": 16},
            "memory": {"set": 9, "chosen": [{"cell": [3, 1], "slice": "logic:hajime"}]}}  # fmt: skip
    path = hiro_home / "formation-plan.json"
    path.write_text(json.dumps(plan), encoding="utf-8")
    Store(hiro_home / "hiro.db")  # 建库
    monkeypatch.setattr(Store, "slice_coverage", lambda self: {"logic:hajime": {"scanned_at": "2026-11-28 09:00:00"}})
    ended = datetime.strptime("2026-11-28 11:00:00", "%Y-%m-%d %H:%M:%S").timestamp()

    def runs(n):
        for i in range(n):
            d = hiro_home / "jobs" / f"20261128-1{i:05d}-aaaa"
            d.mkdir(parents=True, exist_ok=True)
            (d / "job.json").write_text(
                json.dumps({"kind": "hajime", "state": "done", "ended_at": ended}), encoding="utf-8"
            )

    runs(2)
    cmd_run._check_memory_freshness(path, hiro_home)  # 两局：不拦
    runs(cmd_run.STALE_NEW_OK + 1)
    with pytest.raises(cmd_run.CliError, match="已完成"):
        cmd_run._check_memory_freshness(path, hiro_home)


def test_whole_table_inventory_tolerates_a_few_runs(hiro_home):
    """用户 11-28：整表库存（11-20 扫的，方案里没有分片）之后打了两局，同样不拦。"""
    from hiro.cli import cmd_run

    _write_setup(hiro_home, mem_scanned="2026-11-20 11:35:08", plan_created="2026-11-28 01:00:00",
                 produce_ended="2026-11-27 23:00:00")  # fmt: skip
    cmd_run._check_memory_freshness(hiro_home / "formation-plan.json", hiro_home)


def test_few_runs_still_check_plan_older_than_scan(hiro_home):
    """11-28 review：打了几局放行时也要看方案是不是比回忆扫描还早（原来提前 return，跳过了这条）。"""
    from hiro.cli import cmd_run

    import pytest

    _write_setup(hiro_home, mem_scanned="2026-11-28 09:00:00", plan_created="2026-11-28 08:00:00",
                 produce_ended="2026-11-28 10:00:00")  # fmt: skip
    with pytest.raises(cmd_run.CliError) as e:
        cmd_run._check_memory_freshness(hiro_home / "formation-plan.json", hiro_home)
    assert e.value.code == "plan_stale"


def test_hif_runs_count_two_memories(hiro_home, monkeypatch):
    from hiro.cli import cmd_run

    monkeypatch.setattr(cmd_run, "STALE_NEW_OK", 1)
    _write_setup(hiro_home, mem_scanned="2026-11-20 11:35:08", plan_created="2026-11-28 01:00:00",
                 produce_ended="2026-11-27 23:00:00")  # fmt: skip
    cmd_run._check_memory_freshness(hiro_home / "formation-plan.json", hiro_home)  # 一局「初」= 1 份：不拦
    for p in (hiro_home / "jobs").glob("*/job.json"):
        p.write_text(p.read_text(encoding="utf-8").replace('"hajime"', '"hif"'), encoding="utf-8")
    import pytest

    with pytest.raises(cmd_run.CliError, match="约新增 2 份"):
        cmd_run._check_memory_freshness(hiro_home / "formation-plan.json", hiro_home)


def test_unreadable_explicit_plan_file_is_not_no_plan(run_cli, hiro_home, tmp_path, monkeypatch):
    bad = tmp_path / "plan.json"
    bad.write_text("{坏的", encoding="utf-8")
    monkeypatch.setenv("HIRO_FORMATION_PLAN", str(bad))
    _code, env = run_cli("run", "start", "hajime", "--idol", KOTONE, "--difficulty", "master")
    assert env["ok"] is False and env["error"]["code"] == "plan_unreadable"
    assert str(bad) in env["error"]["hint"]


def test_write_formation_unreadable_plan_is_plan_unreadable(run_cli, hiro_home):
    """CodeRabbit #270：write-formation 正式写入时方案文件读不出来，报 plan_unreadable，不当成空方案。"""
    hiro_home.mkdir(parents=True, exist_ok=True)
    (hiro_home / "formation-plan.json").write_text("{坏的", encoding="utf-8")
    _code, env = run_cli("run", "start", "write-formation", "--scenario", "hajime")
    assert env["ok"] is False and env["error"]["code"] == "plan_unreadable"
    assert "formation-plan.json" in env["error"]["hint"]
