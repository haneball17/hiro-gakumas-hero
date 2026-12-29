"""ADR-0003 R4-C 回归测试：真实出站边界拒写观测、防冒充/缺证阻断与偶然误写门禁失败。"""

from __future__ import annotations

import copy
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hiro.devices.gaku_autotools import GakuAutoToolsDevice, InputFrozenError  # noqa: E402
from hiro_local_core import SessionIdentity, evaluate_gate_verdict  # noqa: E402
from tools.compat_matrix import (  # noqa: E402
    TRANSPORT_BOUNDARY_NAME,
    InterceptingHttpTransport,
    _MatrixLease,
    run_cross_version_matrix,
)
from tools.compat_verify import load_toml  # noqa: E402

pytestmark = [pytest.mark.synthetic, pytest.mark.play_free]

VECTORS_PATH = ROOT / "compat" / "fixtures" / "gaku_protocol_vectors.json"


def _base_matrix() -> dict[str, Any]:
    return copy.deepcopy(load_toml(ROOT / "compat" / "matrix.toml"))


def test_r4c_matrix_observes_allowed_and_rejected_writes_with_explicit_digests() -> None:
    res = run_cross_version_matrix(ROOT, _base_matrix(), VECTORS_PATH, gaku_repo=None)
    assert res["ok"] is True
    assert res["approved_live_combination"] is False
    assert res["baseline_kind"] == "test_baseline"
    assert res["missing_artifact_errors"] == []
    assert res["impersonation_errors"] == []
    assert res["evidence_errors"] == []
    assert res["isolation_check"]["ok"] is True
    assert res["isolation_check"]["preflight_blocked"] is True
    assert res["isolation_check"]["checksum_blocked"] is True
    assert res["isolation_check"]["rollback_status"] == "rolled_back"
    assert res["elapsed_ms"] >= 0.0

    by_id = {e.cell_id: e for e in res["entries"]}
    assert set(by_id) == {
        "current_h_x_current_g",
        "current_h_x_candidate_g",
        "candidate_h_x_current_g",
        "candidate_h_x_candidate_g",
        "current_h_x_legacy_g_v0_1_0",
        "current_h_x_incompatible_proto_v2",
    }

    # Allowed path genuinely reaches the intercepting transport boundary.
    entry = by_id["candidate_h_x_candidate_g"]
    assert entry.actual == "compatible_full"
    assert entry.write_requests_on_reject == 0
    assert entry.artifact_digests["allowed_write_requests"] == "1"
    assert entry.artifact_digests["reject_write_requests"] == "0"
    assert entry.artifact_digests["transport_boundary"] == TRANSPORT_BOUNDARY_NAME

    # Legacy H (bd94080a) still requires unexported formation_rename_text and is blocked with 0 writes.
    cur_entry = by_id["current_h_x_candidate_g"]
    assert cur_entry.actual == "blocked"
    assert cur_entry.write_requests_on_reject == 0
    assert cur_entry.artifact_digests["allowed_write_requests"] == "0"
    assert cur_entry.artifact_digests["reject_write_requests"] == "0"

    # R2-only fallback vs full block are distinguished and both emit 0 writes.
    for cid in ("current_h_x_current_g", "candidate_h_x_current_g"):
        entry = by_id[cid]
        assert entry.actual == "vision_only_r2_rejected"
        assert entry.write_requests_on_reject == 0
        assert entry.artifact_digests["allowed_write_requests"] == "0"

    for cid in ("current_h_x_legacy_g_v0_1_0", "current_h_x_incompatible_proto_v2"):
        entry = by_id[cid]
        assert entry.actual == "blocked"
        assert entry.write_requests_on_reject == 0
        assert entry.artifact_digests["allowed_write_requests"] == "0"

    # Candidate G binds R4-G artifact digests explicitly.
    cand_digests = by_id["candidate_h_x_candidate_g"].artifact_digests
    assert cand_digests["r4g_dll_sha256"] == "f8a2d12ab190d89a"
    assert cand_digests["r4g_canonical_bundle_sha256"] == "3a57038515e85352"
    assert by_id["current_h_x_current_g"].artifact_digests["hiro_sha"] != cand_digests["hiro_sha"]
    assert by_id["current_h_x_current_g"].artifact_digests["gaku_sha"] != cand_digests["gaku_sha"]


@pytest.mark.parametrize(
    "target_cell",
    [
        "current_h_x_current_g",
        "current_h_x_legacy_g_v0_1_0",
        "current_h_x_incompatible_proto_v2",
    ],
)
def test_r4c_injected_accidental_write_records_one_and_fails_gate(target_cell: str) -> None:
    res = run_cross_version_matrix(
        ROOT,
        _base_matrix(),
        VECTORS_PATH,
        gaku_repo=None,
        inject_accidental_write_cell=target_cell,
        run_isolation=False,
    )
    assert res["ok"] is False
    by_id = {e.cell_id: e for e in res["entries"]}
    bad = by_id[target_cell]
    assert bad.write_requests_on_reject == 1
    assert bad.status == "failed"
    assert bad.artifact_digests["reject_write_requests"] == "1"

    ok_gate, verdict_gate, reasons = evaluate_gate_verdict(
        checks=[{"id": "cross_version_matrix", "status": "verified"}],
        required_check_ids=("cross_version_matrix",),
        matrix_entries=res["entries"],
    )
    assert ok_gate is False
    assert verdict_gate == "blocked_matrix_failure"
    assert f"matrix_write_on_reject:{target_cell}:1" in reasons


def test_r4c_missing_artifact_fails_closed() -> None:
    cfg = _base_matrix()
    cfg["gaku"]["legacy_g_v0_1_0"]["vector_key"] = "nonexistent_vector"
    res = run_cross_version_matrix(ROOT, cfg, VECTORS_PATH, gaku_repo=None, run_isolation=False)
    assert res["ok"] is False
    assert any("nonexistent_vector" in err for err in res["missing_artifact_errors"])

    cfg2 = _base_matrix()
    cfg2["gaku"]["current_g"]["sha"] = ""
    res2 = run_cross_version_matrix(ROOT, cfg2, VECTORS_PATH, gaku_repo=None, run_isolation=False)
    assert res2["ok"] is False
    assert "missing_artifact:gaku.current_g.sha" in res2["missing_artifact_errors"]


def test_r4c_same_build_impersonating_two_versions_fails_closed() -> None:
    cfg_h = _base_matrix()
    cfg_h["hiro"]["candidate_h"]["sha"] = cfg_h["hiro"]["current_h"]["sha"]
    res_h = run_cross_version_matrix(ROOT, cfg_h, VECTORS_PATH, gaku_repo=None, run_isolation=False)
    assert res_h["ok"] is False
    assert any(err.startswith("duplicate_hiro_build_sha:") for err in res_h["impersonation_errors"])

    cfg_g = _base_matrix()
    cfg_g["gaku"]["candidate_g"]["sha"] = cfg_g["gaku"]["current_g"]["sha"]
    res_g = run_cross_version_matrix(ROOT, cfg_g, VECTORS_PATH, gaku_repo=None, run_isolation=False)
    assert res_g["ok"] is False
    assert any(err.startswith("duplicate_gaku_build_sha:") for err in res_g["impersonation_errors"])


def test_r4c_missing_write_counter_evidence_fails_closed() -> None:
    class _BlindTransport(InterceptingHttpTransport):
        def __init__(self, **kwargs: Any) -> None:
            super().__init__(**kwargs)
            self.observer_attached = False

    res = run_cross_version_matrix(
        ROOT,
        _base_matrix(),
        VECTORS_PATH,
        gaku_repo=None,
        transport_factory=_BlindTransport,
        run_isolation=False,
    )
    assert res["ok"] is False
    assert len(res["evidence_errors"]) == 6
    assert all(e.status == "failed" for e in res["entries"])


def test_r4c_frozen_device_emits_zero_writes_at_transport_boundary(tmp_path: Path) -> None:
    import json

    vectors = json.loads(VECTORS_PATH.read_text(encoding="utf-8"))
    vec = vectors["versions"]["g_r2_recovery_6fc355e"]
    snap = vectors["r2_snapshots"]["valid_runtime_model_zero_score"]["payload"]
    synth_id = vectors["synthetic_identity"]
    install_dir = synth_id["install_dir"]

    transport = InterceptingHttpTransport(
        health_payload=dict(vec["health"]),
        status_payload=dict(vec["status"]),
        tools_payload=dict(vec["tools"]),
        ui_snapshot_payload=dict(snap),
    )
    ident = SessionIdentity(
        pid=int(synth_id["pid"]),
        start_time=str(synth_id["process_start_time"]),
        install_dir=install_dir,
    )
    GakuAutoToolsDevice.clear_all_freezes()
    dev = GakuAutoToolsDevice(
        host="127.0.0.1",
        port=int(synth_id["port"]),
        token=str(synth_id["token"]),
        install_dir=install_dir,
        expected_identity=ident,
        identity_resolver=lambda _port, identity=ident: identity,
        require_identity=True,
        pending_dir=tmp_path / "pending",
        require_lease=True,
        require_guard_approval=True,
        keep_bottom=None,
        read_retries=0,
    )
    dev._http = transport  # type: ignore[assignment]
    dev.connect()
    dev.screenshot()
    dev.attach_lease(_MatrixLease(install_dir=install_dir, is_held=True))

    # Freeze session explicitly, then verify tap emits 0 outbound writes.
    dev._freeze_session("tap", {"x": 1, "y": 1}, "simulated_unknown_outcome")
    transport.reset_counts()
    with pytest.raises(InputFrozenError), dev.begin_guarded_intent("tap"):
        dev.tap(360, 640)
    assert len(transport.write_attempts) == 0
    GakuAutoToolsDevice.clear_all_freezes()
