"""`hiro schedule show / check / init` 与自检里的「日程模板」一项。"""

from __future__ import annotations

import json
from pathlib import Path

from hiro.state import schedule_templates as stt

import pytest


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.delenv(stt.ENV, raising=False)
    stt.reset()
    yield
    stt.reset()


def _user(hiro_home, data):
    hiro_home.mkdir(parents=True, exist_ok=True)
    (hiro_home / stt.USER_FILE).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    stt.reset()


def test_show_builtin_hif(run_cli):
    code, env = run_cli("schedule", "show", "--mode", "hif.qualify", "--stamina", "18")
    assert code == 0 and env["ok"]
    d = env["data"]
    assert d["produce_id"] == "produce-007" and d["user_files"] == []
    steps = {r["step"]: r for r in d["steps"]}
    assert len(steps) == 20
    assert steps[1]["template"] == ["gift"] and steps[1]["exec"] == "rule" and steps[1]["source"] == "内置"
    assert steps[2]["exec"] == "hint"
    assert steps[8]["template"] == ["outing"]  # 体力 18 < 21
    assert steps[7]["template"] is None


def test_show_without_condition_values(run_cli):
    code, env = run_cli("schedule", "show", "--mode", "produce-007")
    assert code == 0
    s8 = next(r for r in env["data"]["steps"] if r["step"] == 8)
    assert s8["template"] is None and "条件判断不了" in s8["text"]


def test_show_user_layers_by_idol(run_cli, hiro_home):
    _user(hiro_home, {"idols": {"shro": {"modes": {"hif.main": {"steps": {"1": "training:main:sp"}}}}}})
    code, env = run_cli("schedule", "show", "--mode", "hif.main", "--idol", "i_card-skin-shro-3-007")
    assert code == 0
    s1 = env["data"]["steps"][0]
    assert s1["template"] == ["training:main:sp"] and s1["layer"] == "idols.shro · hif.main"
    code, env = run_cli("schedule", "show", "--mode", "hif.main")
    assert env["data"]["steps"][0]["template"] == ["class"]


def test_show_bad_mode(run_cli):
    code, env = run_cli("schedule", "show", "--mode", "hif.final")
    assert code == 2 and env["error"]["code"] == "bad_mode"


def test_check_no_user_file(run_cli):
    code, env = run_cli("schedule", "check")
    assert code == 0 and env["data"]["valid"] and env["data"]["files"] == []


def test_check_reports_problems(run_cli, hiro_home):
    _user(hiro_home, {"modes": {"hif.qualify": {"steps": {"1": "dance"}}}})
    code, env = run_cli("schedule", "check")
    assert code == 1 and env["error"]["code"] == "invalid_template" and "dance" in env["error"]["message"]


def test_check_lists_every_problem(run_cli, hiro_home):
    _user(hiro_home, {"modes": {"hif.qualify": {"steps": {str(i): f"dance{i}" for i in range(1, 11)}}}})
    code, env = run_cli("schedule", "check")
    msg = env["error"]["message"]
    assert code == 1 and "10 处问题" in msg and all(f"dance{i}" in msg for i in range(1, 11)) and "…" not in msg


def test_check_reports_undefined_param(run_cli, hiro_home):
    _user(hiro_home, {"modes": {"hif.qualify": {"steps": {"1": {"if": {"stamina_lt": "$nope"}, "then": "outing"}}}}})
    code, env = run_cli("schedule", "check")
    assert code == 1 and "$nope" in env["error"]["message"]


def test_check_explicit_file_and_example(run_cli, tmp_path):
    from pathlib import Path

    ex = Path(__file__).resolve().parents[2] / "examples" / "schedule-templates" / "example.json"
    code, env = run_cli("schedule", "check", "--file", str(ex))
    assert code == 0 and env["data"]["valid"] and env["data"]["blocks"] >= 5
    bad = tmp_path / "x.json"
    bad.write_text("{", encoding="utf-8")
    code, env = run_cli("schedule", "check", "--file", str(bad))
    assert code == 1 and "JSON" in env["error"]["message"]


def test_init_creates_noop_skeleton(run_cli, hiro_home):
    code, env = run_cli("schedule", "init")
    assert code == 0
    path = hiro_home / stt.USER_FILE
    assert path.is_file() and env["data"]["path"] == str(path)
    assert stt.read_file(path).warnings == [] and stt.read_file(path).errors == []
    # 空模板什么都不改
    assert stt.resolve("produce-007", 1, stamina=30).builtin
    code, env = run_cli("schedule", "init")
    assert code == 1 and env["error"]["code"] == "exists"
    path.write_text('{"version": 1, "name": "old"}', encoding="utf-8")
    code, env = run_cli("schedule", "init", "--force")
    assert code == 0 and json.loads((hiro_home / (stt.USER_FILE + ".bak")).read_text(encoding="utf-8"))["name"] == "old"


def test_init_force_backup_failure_keeps_original(run_cli, hiro_home, monkeypatch):
    """--force 备份失败（磁盘满 / 没权限）：停下报错、带上失败的路径，原文件一个字不动。"""
    run_cli("schedule", "init")
    path = hiro_home / stt.USER_FILE
    path.write_text('{"version": 1, "name": "mine"}', encoding="utf-8")
    real = Path.write_bytes

    def boom(self, data):
        if self.name.endswith(".bak"):
            raise OSError("disk full")
        return real(self, data)

    monkeypatch.setattr(Path, "write_bytes", boom)
    code, env = run_cli("schedule", "init", "--force")
    assert code == 1 and env["error"]["code"] != "exists"
    assert str(path) + ".bak" in env["error"]["message"] or "schedule-templates.json.bak" in env["error"]["message"]
    assert json.loads(path.read_text(encoding="utf-8"))["name"] == "mine"


def test_init_write_failure_is_cli_error(run_cli, hiro_home, monkeypatch):
    def boom(self, *a, **k):
        raise OSError("read-only file system")

    monkeypatch.setattr(Path, "write_text", boom)
    code, env = run_cli("schedule", "init")
    assert code == 1 and env["ok"] is False and stt.USER_FILE in env["error"]["message"]


def test_init_home_creation_failure_is_cli_error(run_cli, hiro_home, monkeypatch):
    import hiro.cli.home as home

    def boom():
        raise PermissionError("denied")

    monkeypatch.setattr(home, "ensure_home", boom)
    code, env = run_cli("schedule", "init")
    assert (
        code == 1
        and env["ok"] is False
        and "denied" in env["error"]["message"]
        and str(hiro_home) in env["error"]["message"]
    )


def test_doctor_item(hiro_home):
    from hiro.cli.cmd_doctor import _schedule_templates

    assert _schedule_templates() is None
    _user(hiro_home, {"name": "广专用", "modes": {"hif": {"steps": {"1": "gift"}}}})
    item = _schedule_templates()
    assert item["ok"] is True and "广专用" in item["detail"] and item["optional"]
    _user(hiro_home, {"modes": {"hif": {"steps": {"1": "dance"}}}})
    item = _schedule_templates()
    assert item["ok"] is False and "hiro schedule check" in item["next"]


def test_commands_registered_read_only():
    import hiro.cli.main  # noqa: F401
    from hiro.cli import registry

    for name in ("schedule show", "schedule check", "schedule init"):
        assert registry.COMMANDS[name].risk is registry.Risk.READ


def test_agent_readonly_denies_schedule_init():
    from hiro.cli.main import AGENT_READONLY_DENY

    assert "schedule init" in AGENT_READONLY_DENY
