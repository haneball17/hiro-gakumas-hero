"""真实 Job、Manager 和任务目录。只替换进程启动，绝不连接游戏。"""

import json

from hiro.cli import jobs, service
from hiro.devices import device_name

import pytest

QUAL = {"idol": "i_card-skin-shro-3-007", "mode": "qualify", "then_main": True}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HIRO_HOME", str(tmp_path))
    monkeypatch.setenv("HIRO_DEVICE", "dmm")
    monkeypatch.setenv("HIRO_DMM_BACKEND", "gaku-autotools")
    monkeypatch.setenv("HIRO_DMM_LOCALE", "zh-CN")
    monkeypatch.setenv("HIRO_LOCALIFY_ROOT", str(tmp_path / "hosted"))
    monkeypatch.setenv("HIRO_DMM_PENDING_DIR", str(tmp_path / "pending"))
    monkeypatch.setattr("hiro.cli.catalog._ensure_synced", lambda path: None)
    return tmp_path


def test_env_only_chain(home, monkeypatch):
    job = jobs.Job(home, jobs.KINDS["hif"], QUAL)
    nxt = jobs.chain_main_params("hif", job.params, 0, "running")
    monkeypatch.setenv("HIRO_DEVICE", "mumu")
    monkeypatch.setenv("HIRO_DMM_BACKEND", "legacy")
    main = jobs.Job(home, jobs.KINDS["hif"], nxt)
    assert main.pinned_device == "dmm", nxt
    assert main.pinned_dmm_backend == "gaku-autotools"


def test_queued_defaults_and_child_selection(home, monkeypatch):
    monkeypatch.setattr(jobs.sys, "platform", "win32")
    for key in ("HIRO_DEVICE", "HIRO_DMM_BACKEND", "HIRO_DMM_LOCALE", "HIRO_LOCALIFY_ROOT"):
        monkeypatch.delenv(key)
    job = jobs.Job(home, jobs.KINDS["hif"], QUAL)
    monkeypatch.setenv("HIRO_DEVICE", "mumu")
    monkeypatch.setenv("HIRO_DMM_BACKEND", "legacy")
    monkeypatch.setenv("HIRO_LOCALIFY_ROOT", "changed")
    (home / "device.json").write_text(json.dumps({"backend": "mumu"}))
    env = job.child_env()
    assert env["HIRO_DEVICE"] == "dmm"
    assert env["HIRO_DMM_BACKEND"] == "gaku-autotools"
    assert "HIRO_LOCALIFY_ROOT" not in env
    for key in ("HIRO_JOB_ID", "HIRO_DEVICE"):
        monkeypatch.setenv(key, env[key])
    assert device_name() == "dmm"


def test_manager_resume_after_restart(home, monkeypatch):
    manager = service.Manager(home)
    started = []
    monkeypatch.setattr(jobs.Job, "start", lambda job: (started.append(job.child_env()), job._save()))
    assert manager.start("hif", {"mode": "main", "idol": QUAL["idol"]})["ok"]
    monkeypatch.setenv("HIRO_DEVICE", "mumu")
    monkeypatch.setenv("HIRO_DMM_BACKEND", "legacy")
    monkeypatch.setenv("HIRO_DMM_LOCALE", "ja")
    monkeypatch.setenv("HIRO_LOCALIFY_ROOT", str(home / "new"))
    checks = []
    monkeypatch.setattr(
        "hiro.devices.dmm_components.assert_dmm_tasks_allowed", lambda home, **kw: checks.append(kw["locale"])
    )
    manager = service.Manager(home)
    assert manager.start("hif", {"command": "resume"})["ok"]
    assert checks == ["zh-CN"]
    assert manager.current.params["mode"] == "main"
    assert started[1]["HIRO_JOB_ID"] != started[0]["HIRO_JOB_ID"]
    for key in ("HIRO_DEVICE", "HIRO_DMM_BACKEND", "HIRO_DMM_LOCALE", "HIRO_LOCALIFY_ROOT"):
        assert started[1][key] == started[0][key]


def test_cli_confirmation_keeps_precheck_device(home, monkeypatch):
    from hiro.cli import client, main

    manager = service.Manager(home)
    starts = []
    monkeypatch.setattr(jobs.Job, "start", lambda job: starts.append(job.child_env()))
    monkeypatch.setattr(client, "data", lambda method, body: manager.start(**body)["data"])
    code, info = main.run(["run", "start", "selftest"])
    assert code == 3, info
    pending = info["data"]["pending"]
    assert not set(jobs.DEVICE_FIELDS).intersection(pending["args"])
    assert "_task_device" not in pending["args"]
    monkeypatch.setenv("HIRO_DEVICE", "mumu")
    monkeypatch.setenv("HIRO_DMM_BACKEND", "legacy")
    monkeypatch.setenv("HIRO_DMM_LOCALE", "ja")
    monkeypatch.setenv("HIRO_LOCALIFY_ROOT", str(home / "other"))
    code, result = main.run(["confirm", pending["id"]])
    assert code == 0, result
    assert len(starts) == 1
    assert not set(jobs.DEVICE_FIELDS).intersection(result["data"]["job"]["params"])
    assert starts[0]["HIRO_DEVICE"] == "dmm"
    assert starts[0]["HIRO_DMM_BACKEND"] == "gaku-autotools"
    assert starts[0]["HIRO_DMM_LOCALE"] == "zh-CN"
    assert starts[0]["HIRO_LOCALIFY_ROOT"] == str(home / "hosted")


@pytest.mark.parametrize("change", ["none", "account", "pending", "endpoint", "components", "stop", "failure"])
def test_service_chain_admission(home, monkeypatch, change):
    monkeypatch.delenv("HIRO_DMM_GAME_DIR", raising=False)
    monkeypatch.setenv("HIRO_DMM_OWNER_TOKEN", "not-a-real-lease")
    monkeypatch.setattr(jobs, "_account_info", lambda home: ("first", None))
    manager = service.Manager(home)
    starts = []
    monkeypatch.setattr(jobs.Job, "start", lambda job: starts.append(job.child_env()))
    assert manager.start("hif", QUAL)["ok"]
    job = manager.current
    job.exit_code = 3 if change == "failure" else 0
    threads = []
    monkeypatch.setattr(service.threading.Thread, "start", lambda thread: threads.append(thread))
    monkeypatch.setattr(manager, "_exited_report", lambda job: None)
    manager._exited(job)
    job.state = "stopped" if change == "stop" else "done"
    monkeypatch.setenv("HIRO_DEVICE", "mumu")
    monkeypatch.setenv("HIRO_DMM_BACKEND", "legacy")
    if change == "account":
        monkeypatch.setattr(jobs, "_account_info", lambda home: ("second", None))
    elif change == "pending":
        (home / "pending").mkdir()
        (home / "pending" / "pending-sample.json").write_text("{")
    elif change == "endpoint":
        monkeypatch.setenv("HIRO_GAKU_PORT", "8888")
    elif change == "components":
        (home / "dmm-ledger").mkdir()
        (home / "dmm-ledger" / "dmm-install-ledger.json").write_text("{}")
    for thread in threads:
        thread.run()
    if change != "none":
        assert len(starts) == 1
        return
    assert len(starts) == 2
    assert starts[1]["HIRO_JOB_ID"] != starts[0]["HIRO_JOB_ID"]
    assert starts[1]["HIRO_DEVICE"] == "dmm"
    assert starts[1]["HIRO_DMM_BACKEND"] == "gaku-autotools"
    assert "HIRO_DMM_OWNER_TOKEN" not in starts[1]
    # 本战已结束，重复回调仍不可再次提交。
    manager.current.state = "done"
    manager._chain_main(job, jobs.chain_main_params("hif", job.params, 0, "done"))
    assert len(starts) == 2


@pytest.mark.parametrize("change", ["device", "dmm_backend", "dmm_locale", "localify_root"])
def test_resume_rejects_conflicting_config(home, monkeypatch, change):
    job = jobs.Job(home, jobs.KINDS["hif"], QUAL)
    job.state = "stopped"
    job._save()
    starts = []
    monkeypatch.setattr(jobs.Job, "start", lambda job: starts.append(job.child_env()))
    res = service.Manager(home).start("hif", {"command": "resume", change: "different"})
    assert not res["ok"]
    assert not starts


def test_android_address_change_stops_before_start(home, monkeypatch):
    monkeypatch.setenv("HIRO_ADB", "test-a")
    job = jobs.Job(home, jobs.KINDS["hif"], {**QUAL, "device": "adb"})
    assert job.child_env()["HIRO_DEVICE"] == "adb"
    assert "test-a" not in json.dumps(job.describe())
    monkeypatch.setenv("HIRO_ADB", "test-b")
    with pytest.raises(ValueError, match="设备"):
        job.child_env()


def test_resume_uses_start_time_not_random_suffix(home):
    import time

    now = time.time()
    for suffix, mode, state, started in (("ffff", "qualify", "done", now - 0.5), ("0000", "main", "failed", now)):
        path = jobs.jobs_dir(home) / ("20261226-010101-" + suffix)
        path.mkdir()
        (path / "job.json").write_text(
            json.dumps(
                {"kind": "hif", "id": path.name, "state": state, "started_at": started, "params": {"mode": mode}}
            )
        )
    job = jobs.Job(home, jobs.KINDS["hif"], {"command": "resume"})
    assert job.params["mode"] == "main"
    assert job.params["trace"] == "20261226-010101-0000-r1"


def test_desktop_dmm_directory_pinned_until_launch(home, monkeypatch):
    monkeypatch.delenv("HIRO_DMM_GAME_DIR", raising=False)
    monkeypatch.delenv("HIRO_LOCALIFY_ROOT")
    monkeypatch.delenv("HIRO_DMM_LOCALE")
    game = home / "Game"
    game.mkdir()
    settings = home / "settings.json"
    settings.write_text(json.dumps({"dmm_game_dir": str(game), "dmm_locale": "zh-CN"}))
    job = jobs.Job(home, jobs.KINDS["hif"], QUAL)
    env = job.child_env()
    assert env["HIRO_DMM_GAME_DIR"] == str(game)
    assert env["HIRO_DMM_LOCALE"] == "zh-CN"
    settings.write_text(json.dumps({"dmm_game_dir": str(home / "other")}))
    with pytest.raises(ValueError, match="设备"):
        job.child_env()
    with pytest.raises(ValueError, match="设备"):
        jobs.Job(home, jobs.KINDS["hif"], jobs.chain_main_params("hif", job.params, 0, "done"))


@pytest.mark.parametrize("device", ["mumu", "adb", "leidian", "scrcpy", "maatools"])
def test_non_dmm_isolated_from_hosted(home, device):
    job = jobs.Job(home, jobs.KINDS["hif"], {**QUAL, "device": device})
    env = job.child_env()
    assert env["HIRO_DMM_LOCALE"] == "ja"
    assert "HIRO_LOCALIFY_ROOT" not in env


@pytest.mark.parametrize("source", ["settings", "params", "environment", "dequeue"])
def test_dmm_job_rejects_conflicting_backend(home, monkeypatch, source):
    settings = home / "settings.json"
    params = dict(QUAL)
    if source == "settings":
        settings.write_text(json.dumps({"dmm_backend": "windows_native"}))
    if source == "params":
        params["dmm_backend"] = "legacy"
    if source == "environment":
        params["dmm_backend"] = "gaku-autotools"
        monkeypatch.setenv("HIRO_DMM_BACKEND", "unknown")
    if source == "dequeue":
        queued = jobs.Job(home, jobs.KINDS["hif"], params)
        settings.write_text(json.dumps({"dmm_backend": "legacy"}))
    with pytest.raises(ValueError, match="迁移"):
        if source == "dequeue":
            queued.child_env()
        else:
            jobs.Job(home, jobs.KINDS["hif"], params)


def test_queued_job_rejects_reused_pid_before_child_start(home, monkeypatch):
    from hiro.devices import gaku_autotools as gaku

    started = "123"
    monkeypatch.setattr(
        gaku,
        "resolve_local_port_identity",
        lambda port: gaku.SessionIdentity(pid=42, start_time=started, install_dir=str(home)),
    )
    job = jobs.Job(home, jobs.KINDS["hif"], QUAL)
    started = "124"
    with pytest.raises(ValueError, match="实例"):
        job.child_env()


def test_direct_dmm_refuses_legacy_settings(home):
    from hiro.devices import open_device

    (home / "settings.json").write_text(json.dumps({"dmm_backend": "legacy"}))
    with pytest.raises(ValueError, match="迁移"):
        open_device("dmm")
