"""tools/verify_change.py 单元测试：7 类路由、重命名双匹配、兜底、DMM 待实机提示与报告生成。"""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

from tools.verify_change import (
    ROUTE_APP_GO,
    ROUTE_BRAIN_SIM,
    ROUTE_FULL_FALLBACK,
    ROUTE_RUNTIME_DEVICE,
    ROUTE_STATE_CORE,
    ROUTE_TESTS_EXAMPLES,
    ROUTE_TOOLS_DOCS,
    ChangedPath,
    build_plan,
    classify_path,
    collect_changes,
    format_markdown,
)

import pytest

pytestmark = [pytest.mark.synthetic, pytest.mark.play_free]


def test_classify_path_covers_all_seven_routes() -> None:
    assert classify_path("src/hiro/state/invariants.py") == {ROUTE_STATE_CORE}
    assert classify_path("src/hiro/loop/reduce.py") == {ROUTE_STATE_CORE}
    assert classify_path("src/hiro/contracts/action.py") == {ROUTE_STATE_CORE}
    assert classify_path("src/hiro/brain/deciders.py") == {ROUTE_BRAIN_SIM}
    assert classify_path("src/hiro/defaults/exam_state.py") == {ROUTE_BRAIN_SIM}
    assert classify_path("src/hiro/devices/gaku_autotools.py") == {ROUTE_RUNTIME_DEVICE}
    assert classify_path("src/hiro/runtime/loop.py") == {ROUTE_RUNTIME_DEVICE}
    assert classify_path("app/main.go") == {ROUTE_APP_GO}
    assert classify_path("tests/test_reduce.py") == {ROUTE_TESTS_EXAMPLES}
    assert classify_path("examples/make_demo_trace.py") == {ROUTE_TESTS_EXAMPLES}
    assert classify_path("data/brain_cases/produce/drinks.json") == {ROUTE_TESTS_EXAMPLES}
    assert classify_path("tools/pstack_gate.py") == {ROUTE_TOOLS_DOCS}
    assert classify_path("skills/pstack-mode/SKILL.md") == {ROUTE_TOOLS_DOCS}
    assert classify_path("pyproject.toml") == {ROUTE_FULL_FALLBACK}
    assert classify_path("unclassified/custom.py") == {ROUTE_FULL_FALLBACK}


def test_rename_matches_both_old_and_new_paths_and_merges_routes() -> None:
    """重命名应同时匹配新旧路径并合并多个路由验证项（去重并集）。"""
    ch = ChangedPath(status="R100", old_path="src/hiro/state/old_helper.py", path="src/hiro/devices/new_helper.py")
    plan = build_plan([ch], python_exe=Path(sys.executable))
    assert set(plan["routes"]) == {ROUTE_STATE_CORE, ROUTE_RUNTIME_DEVICE}
    ids = [s.id for s in plan["steps"]]
    assert ids.count("pstack_gate") == 1
    assert "synthetic_trace_loop" in ids
    assert "pytest_runtime_device" in ids


def test_dmm_paths_emit_pending_live_acceptance_without_running_device() -> None:
    ch = ChangedPath(status="M", path="src/hiro/devices/exam_direct.py")
    plan = build_plan([ch], python_exe=Path(sys.executable))
    assert plan["dmm_pending_acceptance"]
    assert any("R2" in item for item in plan["dmm_pending_acceptance"])


def test_shared_config_triggers_full_offline_fallback() -> None:
    ch = ChangedPath(status="M", path="pyproject.toml")
    plan = build_plan([ch], python_exe=Path(sys.executable))
    assert plan["run_all_fallback"] is True
    ids = {s.id for s in plan["steps"]}
    assert {"pstack_gate", "synthetic_trace_loop", "golden_cases_replay", "pytest_runtime_device"} <= ids
    assert "app_go_vet" not in ids and "app_go_test" not in ids


def test_collect_changes_local_worktree_and_markdown_format() -> None:
    info = collect_changes(files=["src/hiro/state/invariants.py"])
    assert info["mode"] == "explicit_files"
    md = format_markdown(
        {
            "ok": True,
            "input": {"mode": "git_merge-base", "base_sha": "abc", "head_sha": "def", "merge_base_sha": "123"},
            "routes": [ROUTE_STATE_CORE],
            "run_all_fallback": False,
            "results": [
                {
                    "id": "pstack_gate",
                    "title": "门禁",
                    "returncode": 0,
                    "ok": True,
                    "seconds": 1.2,
                    "cases": 16,
                    "skipped": 0,
                }
            ],
            "artifacts": {"synthetic_replay": {"steps": 12}},
            "dmm_pending_acceptance": [],
        }
    )
    assert "PASS" in md
    assert "abc" in md and "16 / 0" in md
    assert json.loads(json.dumps({"ok": True}))["ok"] is True


def test_all_validation_subprocesses_decode_utf8() -> None:
    source = Path(__file__).resolve().parents[1].joinpath("tools/verify_change.py")
    tree = ast.parse(source.read_text(encoding="utf-8"))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "run"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "subprocess"
    ]
    assert len(calls) >= 5
    for call in calls:
        keywords = {keyword.arg: keyword.value for keyword in call.keywords}
        assert ast.literal_eval(keywords["encoding"]) == "utf-8"
        assert ast.literal_eval(keywords["errors"]) == "replace"
