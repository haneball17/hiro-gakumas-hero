"""ADR-0003 独立审计整改第一批（R1）回归测试。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hiro_local_core import build_machine_compat_report, evaluate_gate_verdict  # noqa: E402
from tools.compat_verify import (  # noqa: E402
    REQUIRED_CHECK_IDS,
    _parse_junit,
    analyze_reduce_and_state_static,
    build_markdown_report,
    check_core_standalone_tests,
    check_packaging_wheel_install,
    compute_replay_envelope,
    evaluate_h01_check,
    verify_offline_replay,
)

pytestmark = [pytest.mark.synthetic, pytest.mark.play_free]


def test_d01_no_sys_path_or_go_pythonpath_hacks() -> None:
    init_text = (ROOT / "src" / "hiro_local" / "__init__.py").read_text(encoding="utf-8")
    assert "sys.path" not in init_text
    assert "packages" not in init_text

    for rel in ("app/bootstrap.go", "app/upgrade.go", "app/wire.go"):
        go_text = (ROOT / rel).read_text(encoding="utf-8")
        assert "packages/hiro_local_core/src" not in go_text, rel
        assert "PYTHONPATH=" not in go_text, rel


def test_d01_wheel_install_imports_without_source_tree_or_pythonpath() -> None:
    res = check_packaging_wheel_install(ROOT, Path(sys.executable))
    assert res.status == "verified", res.details
    assert res.details["leaked"] == {}


def test_d01_core_standalone_wheel_without_hiro(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(ROOT)
    res = check_core_standalone_tests(Path("."), Path(sys.executable))
    assert res.status == "verified", res.details
    assert res.details["hiro_absent"] is True


def test_d04_no_hardcoded_dev_paths_or_local_branch_names() -> None:
    compat_verify_src = (ROOT / "tools" / "compat_verify.py").read_text(encoding="utf-8")
    assert "D:/code/" not in compat_verify_src
    assert "D:\\code\\" not in compat_verify_src

    for p in sorted((ROOT / "tests").glob("test_adr0003_m*.py")):
        txt = p.read_text(encoding="utf-8")
        assert "feat/adr0003-m0-compat" not in txt, p.name
        assert "feat/adr0003-m1-r2-core" not in txt, p.name

    r2_test_src = (ROOT / "tests" / "test_dmm_r2_direct.py").read_text(encoding="utf-8")
    assert "pytest.mark.play_free" in r2_test_src
    assert "pytest.mark.synthetic" in r2_test_src


def test_d06_h01_skipped_or_missing_never_reports_verified(tmp_path: Path) -> None:
    skipped_xml = tmp_path / "h01_skipped.xml"
    skipped_xml.write_text(
        '<testsuite tests="1" skipped="1" failures="0" errors="0">'
        '<testcase classname="tests.test_dmm_r2_direct" name="test_h01"><skipped message="no play"/></testcase>'
        "</testsuite>",
        encoding="utf-8",
    )
    j_skip = _parse_junit(skipped_xml)
    st_skip, msg_skip = evaluate_h01_check(0, j_skip)
    assert st_skip == "unverified"
    assert "跳过" in msg_skip

    empty_xml = tmp_path / "h01_empty.xml"
    empty_xml.write_text('<testsuite tests="0" skipped="0" failures="0" errors="0"/>', encoding="utf-8")
    st_empty, _ = evaluate_h01_check(0, _parse_junit(empty_xml))
    assert st_empty == "unverified"

    failed_xml = tmp_path / "h01_failed.xml"
    failed_xml.write_text(
        '<testsuite tests="1" skipped="0" failures="1" errors="0">'
        '<testcase classname="tests.test_dmm_r2_direct" name="test_h01"><failure message="boom"/></testcase>'
        "</testsuite>",
        encoding="utf-8",
    )
    st_fail, _ = evaluate_h01_check(1, _parse_junit(failed_xml))
    assert st_fail == "unverified"

    passed_xml = tmp_path / "h01_passed.xml"
    passed_xml.write_text(
        '<testsuite tests="1" skipped="0" failures="0" errors="0">'
        '<testcase classname="tests.test_dmm_r2_direct" name="test_h01"/>'
        "</testsuite>",
        encoding="utf-8",
    )
    st_ok, _ = evaluate_h01_check(0, _parse_junit(passed_xml))
    assert st_ok == "verified"


def test_d06_required_checks_cannot_shrink_and_verdicts_match_across_outputs(tmp_path: Path) -> None:
    for must_id in (
        "baselines",
        "protocol_vectors",
        "go_desktop_contract",
        "pstack_basedpyright_ci_dev",
        "formal_main_branch",
        "packaging_wheel_install",
    ):
        assert must_id in REQUIRED_CHECK_IDS

    checks = [
        {"id": cid, "title": cid, "status": "verified", "summary": "ok", "details": {}} for cid in REQUIRED_CHECK_IDS
    ]
    # 模拟 --skip-tlc 把 formal_main_branch 标为 unverified
    checks = [
        {**c, "status": "unverified", "summary": "skipped"} if c["id"] == "formal_main_branch" else c for c in checks
    ]
    ok, verdict, reasons = evaluate_gate_verdict(checks, REQUIRED_CHECK_IDS)
    assert ok is False
    assert verdict == "blocked_unverified_required"
    assert "unverified_required:formal_main_branch:unverified" in reasons

    rep = build_machine_compat_report(
        milestone="M4",
        ok=ok,
        counts={"verified": len(checks) - 1, "unverified": 1, "failed": 0},
        baselines={"hiro_main": "h"},
        checks=checks,
        gate_verdict=verdict,
        required_check_ids=REQUIRED_CHECK_IDS,
        block_reasons=reasons,
        approved_live_combination=False,
    )
    md = build_markdown_report(rep)
    assert "（FAIL）" in md
    assert "blocked_unverified_required" in md
    assert "`formal_main_branch`" in md

    replay_path = tmp_path / "d06_replay.json"
    replay_path.write_text(json.dumps(compute_replay_envelope(rep), ensure_ascii=False, indent=2), encoding="utf-8")
    replayed = verify_offline_replay(replay_path, enforce_canonical_required=True)
    assert replayed["ok"] is False
    assert replayed["gate_verdict"] == "blocked_unverified_required"

    # 即使重签 SHA-256，缩水 required_check_ids 也必须被 enforce_canonical_required 拒绝
    shrunk_rep = {**rep, "required_check_ids": [cid for cid in REQUIRED_CHECK_IDS if cid != "formal_main_branch"]}
    ok_s, verdict_s, reasons_s = evaluate_gate_verdict(checks, shrunk_rep["required_check_ids"])
    shrunk_rep["ok"] = ok_s
    shrunk_rep["gate_verdict"] = verdict_s
    shrunk_rep["block_reasons"] = list(reasons_s)
    shrunk_path = tmp_path / "d06_shrunk_replay.json"
    shrunk_path.write_text(
        json.dumps(compute_replay_envelope(shrunk_rep), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="必验项集合被缩减"):
        verify_offline_replay(shrunk_path, enforce_canonical_required=True)


def test_d19_no_exec_or_eval_calls_in_compat_and_triage_tools() -> None:
    import ast

    targets = [
        ROOT / "tools" / "upstream_triage.py",
        ROOT / "tools" / "compat_verify.py",
        *sorted((ROOT / "tests").glob("test_adr0003_*.py")),
    ]
    hits: list[str] = []
    for path in targets:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"exec", "eval"}:
                hits.append(f"{path.name}:{node.lineno}:{node.func.id}")
    assert hits == [], f"Unexpected exec/eval calls found: {hits}"


def test_d19_static_reduce_and_state_analysis_distinguishes_633_and_635() -> None:
    state_633 = (
        "class ExamMemory:\n"
        "    def to_dict(self):\n"
        "        for k in ('pending_remaining', 'unread_remaining'):\n"
        "            if not data[k]:\n"
        "                del data[k]\n"
        "def plausible_remaining(last, new, pending):\n"
        "    return (new, None, '')\n"
    )
    reduce_633 = (
        "def _hold_remaining(s, obs, origin):\n    if new is None or new > 99:\n        es.unread_remaining += 1\n"
    )
    r633 = analyze_reduce_and_state_static(state_633, reduce_633)
    assert r633["status"] == "ok"
    assert r633["plugin_unread_guarded"] is False
    assert r633["zero_preserved"] is False

    state_635 = (
        "class ExamMemory:\n"
        "    def to_dict(self):\n"
        '        if data["pending_remaining"] is None:\n'
        '            del data["pending_remaining"]\n'
        "def plausible_remaining(last, new, pending):\n"
        "    return (new, None, '')\n"
    )
    reduce_635 = (
        "def _hold_remaining(s, obs, origin):\n"
        "    if (new is None or new > 99) and obs.source != 'plugin':\n"
        "        es.unread_remaining += 1\n"
    )
    r635 = analyze_reduce_and_state_static(state_635, reduce_635)
    assert r635["status"] == "ok"
    assert r635["plugin_unread_guarded"] is True
    assert r635["zero_preserved"] is True
    assert r635["has_sample_id_dedup"] is False
