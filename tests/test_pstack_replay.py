"""从命令行验证合成 trace 的回放、复盘和失败判定。"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.synthetic


def command(*args):
    return subprocess.run(
        [sys.executable, *map(str, args)],
        cwd=ROOT,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
        encoding="utf-8",
        timeout=60,
    )


@pytest.fixture
def demo(tmp_path):
    run = tmp_path / "demo-run"
    generated = command("examples/make_demo_trace.py", "--out", run)
    assert generated.returncode == 0, generated.stderr
    return run


def test_demo_replays_and_builds_view(demo, tmp_path):
    report = tmp_path / "replay.json"
    replay = command("tools/invariants_replay.py", demo, "--fail-on-read-error", "--json", report)
    assert replay.returncode == 0, replay.stderr
    (result,) = json.loads(report.read_text(encoding="utf-8"))
    assert result["step_count"] == result["observation_count"] == 12
    assert len(result["decisions"]) == 11
    assert result["decisions"][-1]["score"] == 152_640
    assert not result["checks"]

    out = tmp_path / "view"
    view = command("tools/viewer/build_exam_view.py", demo.name, "--traces", demo.parent, "--out", out)
    assert view.returncode == 0, view.stderr
    assert "Finale" in (out / "demo-run.html").read_text(encoding="utf-8")
    print(replay.stdout, view.stdout, sep="\n")


def test_regressed_score_is_reported_and_filtered(demo, tmp_path):
    trace = demo / "steps.jsonl"
    steps = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
    step = steps[-2]  # 结算页之前的最后一个出牌决策。
    previous_score = steps[-3]["observation"]["fields"]["score"]
    assert previous_score > 0
    step["observation"]["fields"]["score"] = 0
    trace.write_text("".join(json.dumps(row) + "\n" for row in steps), encoding="utf-8")

    report = tmp_path / "replay.json"
    strict = command("tools/invariants_replay.py", demo, "--fail-on-read-error", "--json", report)
    assert strict.returncode == 1, strict.stderr
    (result,) = json.loads(report.read_text(encoding="utf-8"))
    assert any(
        (check["seq"], check["rule"], check["field"], check["verdict"])
        == (step["seq"], "score_monotonic", "exam.score", "read_error")
        for check in result["checks"]
    )
    assert result["decisions"][-1]["score"] == previous_score
    audit = command("tools/invariants_replay.py", demo)
    assert audit.returncode == 0, audit.stderr
    assert "score_monotonic" in audit.stdout
    print(strict.stdout)


@pytest.mark.parametrize("empty", [False, True], ids=["missing", "empty"])
def test_replay_rejects_missing_or_empty_run(tmp_path, empty):
    run = tmp_path / "demo-run"
    if empty:
        run.mkdir()
        (run / "steps.jsonl").touch()
    report = tmp_path / "replay.json"
    replay = command("tools/invariants_replay.py", run, "--json", report)
    assert replay.returncode == 1
    assert "回放失败" in replay.stderr
    assert not report.exists()


def test_golden_case_cli_rejects_no_matches():
    replay = command("-m", "hiro.brain.cases", "--only", "pstack-review-missing-case")
    assert replay.returncode == 1
    assert "0/0" in replay.stdout
    assert "没有匹配的黄金用例" in replay.stderr
