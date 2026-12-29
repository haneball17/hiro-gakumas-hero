from hiro.cli.jobs import KINDS


def test_memory_full_flag_survives_command_parameter_filter(monkeypatch, tmp_path):
    from hiro.cli.cmd_run import _params

    monkeypatch.setenv("HIRO_MEMORY_SLICES", "1")
    p = _params({"kind": "scan-memories", "full": True})
    assert p == {"full": True}
    assert "--incremental" not in KINDS["scan-memories"].argv(p, tmp_path)
    assert "--incremental" in KINDS["scan-memories"].argv(_params({"kind": "scan-memories", "full": False}), tmp_path)


def test_memory_full_command_confirmation_matches_actual_mode(run_cli, monkeypatch):
    monkeypatch.setenv("HIRO_MEMORY_SLICES", "1")
    code, env = run_cli("run", "start", "scan-memories", "--full")
    assert code == 3
    pending = env["data"]["pending"]
    assert pending["args"]["full"] is True
    assert pending["summary"] == "全量扫描回忆"
