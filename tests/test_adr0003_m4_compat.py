"""ADR-0003 M4 验收测试：跨版本 2x2 矩阵、真实后继与模拟破坏性回归、离线重放与门禁阻断。"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hiro_local_core import (  # noqa: E402
    CombinationMatrixEntry,
    build_machine_compat_report,
    evaluate_gate_verdict,
)
from tools.compat_matrix import run_cross_version_matrix, run_regression_drills  # noqa: E402
from tools.compat_verify import (  # noqa: E402
    check_upstream_and_impact,
    compute_replay_envelope,
    load_toml,
    verify_offline_replay,
)

pytestmark = [pytest.mark.synthetic, pytest.mark.play_free]


def test_cross_version_2x2_matrix_and_isolation_never_forge_approved() -> None:
    matrix_cfg = load_toml(ROOT / "compat" / "matrix.toml")
    vectors_path = ROOT / "compat" / "fixtures" / "gaku_protocol_vectors.json"

    res = run_cross_version_matrix(ROOT, matrix_cfg, vectors_path, gaku_repo=None)
    assert res["ok"] is True
    assert res["approved_live_combination"] is False
    assert res["baseline_kind"] == "test_baseline"
    assert res["isolation_check"]["ok"] is True
    assert res["isolation_check"]["preflight_blocked"] is True
    assert res["isolation_check"]["rollback_status"] == "rolled_back"

    entries = res["entries"]
    assert len(entries) == 6
    by_id = {e.cell_id: e for e in entries}
    assert by_id["current_h_x_current_g"].actual == "vision_only_r2_rejected"
    assert by_id["current_h_x_candidate_g"].actual == "blocked"
    assert by_id["candidate_h_x_current_g"].actual == "vision_only_r2_rejected"
    assert by_id["candidate_h_x_candidate_g"].actual == "compatible_full"
    assert by_id["current_h_x_legacy_g_v0_1_0"].actual == "blocked"
    assert by_id["current_h_x_incompatible_proto_v2"].actual == "blocked"
    for entry in entries:
        assert entry.baseline_kind == "test_baseline"
        assert entry.write_requests_on_reject == 0
        assert entry.status == "verified"
        assert entry.artifact_digests["transport_boundary"] == "GakuAutoToolsDevice._http.request"
        assert entry.artifact_digests["write_observer_mode"] == "intercepting_in_memory"
        assert entry.artifact_digests["hiro_sha"]
        assert entry.artifact_digests["core_tree_sha256"]
        assert entry.artifact_digests["loader_sha256"]
        assert entry.artifact_digests["plugin_sha256"]
        assert entry.artifact_digests["gaku_sha"]
    assert by_id["current_h_x_candidate_g"].artifact_digests["allowed_write_requests"] == "0"
    assert by_id["candidate_h_x_candidate_g"].artifact_digests["allowed_write_requests"] == "1"


def _build_synth_upstream_repo(tmp_path: Path) -> tuple[Path, dict[str, object], dict[str, object]]:
    repo = tmp_path / "synth_up_repo"
    repo.mkdir(parents=True, exist_ok=True)

    def _g(*args: str) -> str:
        return subprocess.run(
            ["git", *args],
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        ).stdout.strip()

    def _commit(rel: str, content: str, msg: str) -> str:
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        _g("add", rel)
        _g("commit", "-m", msg)
        return _g("rev-parse", "HEAD")

    _g("init", "-b", "main")
    _g("config", "user.email", "m4-test@example.invalid")
    _g("config", "user.name", "M4 Test")
    adopted = _commit("src/hiro/devices/__init__.py", "def open_device(name: str):\n    return name\n", "base")

    _g("checkout", "-b", "old_rewritten", adopted)
    rewritten_from = _commit("src/hiro/vision/legacy.py", "def old():\n    return 1\n", "old rewritten")

    _g("checkout", "-b", "upstream_cand", adopted)
    last_checked = _commit("src/hiro/vision/ocr_fix.py", "def scan():\n    return 1\n", "fix(vision): ocr")
    cand = _commit(
        "src/hiro/devices/__init__.py",
        "def open_device(name: str, *, mode: str = 'auto'):\n    return (name, mode)\n",
        "feat(dmm): add mode arg",
    )

    _g("checkout", "main")
    fork = _commit("docs/fork.md", "fork\n", "docs: fork")

    baseline_cfg = {
        "historical_experiments": [
            {"pr": 573, "sha": "a7913814", "title": "login", "expected_files": 6, "expected_h_main_fails": 3}
        ]
    }
    up_state_cfg = {
        "fork": {"sha": fork},
        "upstream": {
            "last_adopted_sha": adopted,
            "last_checked_sha": last_checked,
            "candidate_sha": cand,
            "previous_merge_base_sha": adopted,
            "rewritten_from_sha": rewritten_from,
        },
    }
    return repo, baseline_cfg, up_state_cfg


def test_regression_drills_real_successor_rewrite_and_six_simulated_changes(tmp_path: Path) -> None:
    repo, baseline_cfg, up_state_cfg = _build_synth_upstream_repo(tmp_path)
    patches_path = ROOT / "compat" / "patches.toml"

    drills = run_regression_drills(repo, baseline_cfg, up_state_cfg, patches_path)
    assert drills["ok"] is True
    assert drills["real_successor"]["ok"] is True
    assert drills["real_successor"]["core_prod_files_modified"] == 0
    assert drills["real_successor"]["gaku_prod_files_modified"] == 0
    assert drills["real_history_rewrite"]["ok"] is True
    assert drills["real_history_rewrite"]["history_rewritten"] is True
    assert drills["real_history_rewrite"]["incremental_stats_paused"] is True

    sim = {d["id"]: d for d in drills["simulated_drills"]}
    assert len(sim) == 6
    for d in sim.values():
        assert d["ok"] is True
        assert d["core_prod_files_modified"] == 0
        assert d["gaku_prod_files_modified"] == 0
    assert sim["sim_function_rename"]["impact_category"] == "adapter_only"
    assert sim["sim_signature_change"]["impact_category"] == "adapter_only"
    assert sim["sim_data_structure_change"]["impact_category"] == "adapter_only"
    assert sim["sim_plugin_interface_removed"]["upgrade_blocked"] is True
    assert sim["sim_execution_order_drift"]["fetches"] == 1
    assert sim["sim_safety_rule_conflict"]["impact_category"] == "safety_conflict"
    assert sim["sim_safety_rule_conflict"]["upgrade_blocked"] is True


def test_gate_blocks_unverified_required_and_replay_is_deterministic(tmp_path: Path) -> None:
    ok, verdict, reasons = evaluate_gate_verdict(
        checks=[
            {"id": "upstream_detection", "status": "verified"},
            {"id": "cross_version_matrix", "status": "unverified"},
        ],
        required_check_ids=("upstream_detection", "cross_version_matrix"),
    )
    assert ok is False
    assert verdict == "blocked_unverified_required"
    assert "unverified_required:cross_version_matrix:unverified" in reasons

    # 伪造 approved 声称必须阻断
    forged = CombinationMatrixEntry(
        cell_id="forged",
        hiro_ref="h",
        core_version="0.1.0",
        gaku_ref="g",
        loader_version="v1.1.0",
        expected="compatible_full",
        actual="compatible_full",
        compatible=True,
        baseline_kind="approved",
        status="verified",
    )
    ok_forged, verdict_forged, _ = evaluate_gate_verdict(
        checks=[{"id": "upstream_detection", "status": "verified"}],
        required_check_ids=("upstream_detection",),
        matrix_entries=(forged,),
    )
    assert ok_forged is False
    assert verdict_forged == "blocked_matrix_failure"

    # 组合构建机器可读报告并验证离线重放确定性（不递归触发外部 pytest）
    repo, _, up_state = _build_synth_upstream_repo(tmp_path / "replay_repo")
    mat_cfg = load_toml(ROOT / "compat" / "matrix.toml")
    up_checks, triage_rep = check_upstream_and_impact(repo, up_state, ROOT / "compat" / "patches.toml")
    mat_res = run_cross_version_matrix(
        ROOT, mat_cfg, ROOT / "compat" / "fixtures" / "gaku_protocol_vectors.json", gaku_repo=None
    )
    check_dicts = [
        {"id": c.id, "title": c.title, "status": c.status, "summary": c.summary, "details": c.details}
        for c in up_checks
    ]
    check_dicts.append(
        {"id": "cross_version_matrix", "title": "matrix", "status": "verified", "summary": "ok", "details": {}}
    )
    req_ids = ("upstream_detection", "impact_analysis", "cross_version_matrix")
    ok_rep, verdict_rep, reasons_rep = evaluate_gate_verdict(
        check_dicts, req_ids, safety_blocked=False, matrix_entries=mat_res["entries"]
    )
    rep = build_machine_compat_report(
        milestone="M4",
        ok=ok_rep,
        counts={"verified": len(check_dicts), "unverified": 0, "failed": 0},
        baselines={"hiro": "h"},
        checks=check_dicts,
        combination_matrix=mat_res["entries"],
        gate_verdict=verdict_rep,
        impact_analysis=triage_rep["impact_analysis"],
        required_check_ids=req_ids,
        block_reasons=reasons_rep,
        approved_live_combination=False,
    )
    assert rep["milestone"] == "M4"
    assert rep["approved_live_combination"] is False
    assert rep["ok"] is True

    replay_path = tmp_path / "compat_replay.json"
    envelope = compute_replay_envelope(rep)
    replay_path.write_text(json.dumps(envelope, ensure_ascii=False, indent=2), encoding="utf-8")
    replayed = verify_offline_replay(replay_path)
    assert replayed["gate_verdict"] == rep["gate_verdict"]

    tampered = json.loads(replay_path.read_text(encoding="utf-8"))
    tampered["gate_verdict"] = "tampered"
    replay_path.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="完整性校验失败"):
        verify_offline_replay(replay_path)


def test_compat_watch_workflow_is_readonly_and_scheduled() -> None:
    wf = (ROOT / ".github" / "workflows" / "adr0003-compat-watch.yml").read_text(encoding="utf-8")
    assert "contents: read" in wf
    assert "contents: write" not in wf
    assert "pull-requests: write" not in wf
    assert "persist-credentials: false" in wf
    assert "workflow_dispatch:" in wf
    assert "\n  schedule:" in wf
    assert "'scheduled'" in wf
    assert "git push" not in wf
    assert "git merge" not in wf
    assert "gh pr merge" not in wf
