"""ADR-0003 R4-D formal verification alignment, stale-digest detection, and fault tests."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

from hiro.devices.dmm_components import (
    AssetSpec,
    ComponentManifest,
    DmmComponentManager,
    PendingVerificationBlockedError,
    assert_dmm_tasks_allowed,
)
from hiro.devices.dmm_lifecycle import DmmOperationLease, OperationLeaseBusyError
from hiro.devices.gaku_autotools import ReadinessReport
from hiro_local.store.pending_store import FilePendingRecordStore
from hiro_local_core import (
    REQUIRED_SWITCH_CAPABILITIES,
    Binding,
    InputDispatchOutcome,
    InputIntent,
    InputSafetyController,
    ManualRecoveryConfirmation,
    compute_instance_ref,
)

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "formal"))
import run_tlc  # noqa: E402

pytestmark = [pytest.mark.synthetic, pytest.mark.play_free]


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_manifest(
    manifest_id: str,
    runtime_version: str,
    loader_bytes: bytes,
    plugin_bytes: bytes,
) -> tuple[ComponentManifest, dict[str, bytes]]:
    blobs = {"version.dll": loader_bytes, "GakuAutoTools.dll": plugin_bytes}
    manifest = ComponentManifest(
        manifest_id=manifest_id,
        runtime_version=runtime_version,
        assets=(
            AssetSpec(
                name="GakuLoader",
                version="v1.1.0",
                asset_filename="version.dll",
                sha256=_sha(loader_bytes),
                download_url="https://example.invalid/version.dll",
                target_files={"": "version.dll"},
            ),
            AssetSpec(
                name="GakuAutoTools",
                version=runtime_version,
                asset_filename="GakuAutoTools.dll",
                sha256=_sha(plugin_bytes),
                download_url="https://example.invalid/GakuAutoTools.dll",
                target_files={"": "GakuLoader/plugins/GakuAutoTools.dll"},
            ),
        ),
        capabilities=REQUIRED_SWITCH_CAPABILITIES,
    )
    return manifest, blobs


def _fetcher(blobs: dict[str, bytes]):
    def fetch(asset: AssetSpec, work_dir: Path) -> Path:
        p = work_dir / asset.asset_filename
        p.write_bytes(blobs[asset.asset_filename])
        return p

    return fetch


def _ready(ok: bool = True, version: str = "v0.2.0") -> ReadinessReport:
    return ReadinessReport(
        plugin_healthy=ok,
        window_found=ok,
        ui_readable=ok,
        first_frame_valid=ok,
        virtual_input_ready=ok,
        session_bound=ok,
        version=version,
        frame_source="present",
        errors=[] if ok else ["probe_failed"],
    )


def test_coverage_manifest_is_fresh_and_complete() -> None:
    manifest_path = ROOT / "formal" / "coverage.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    models = manifest["models"]
    assert {m["id"] for m in models} == {"dmm_input_freeze", "dmm_lifecycle", "dmm_components"}
    total_props = sum(len(m["properties"]) for m in models)
    total_pos = len(models)
    total_neg = sum(len(p["negative_configs"]) for m in models for p in m["properties"])
    assert total_props == 20
    assert total_pos == 3
    assert total_neg == 12

    for model in models:
        assert (ROOT / model["spec"]).is_file(), model["spec"]
        assert (ROOT / model["positive_config"]).is_file(), model["positive_config"]
        assert (ROOT / model["skill"]).is_file(), model["skill"]
        for prop in model["properties"]:
            assert prop["production_functions"], prop["invariant"]
            assert prop["model_actions"], prop["invariant"]
            assert prop["implementation_tests"], prop["invariant"]
            for fn_ref in prop["production_functions"]:
                rel_file = fn_ref.split(":", 1)[0]
                assert (ROOT / rel_file).is_file(), fn_ref
            for test_ref in prop["implementation_tests"]:
                rel_test, test_name = test_ref.split("::", 1)
                test_file = ROOT / rel_test
                assert test_file.is_file(), test_ref
                assert f"def {test_name}(" in test_file.read_text(encoding="utf-8"), test_ref
            for neg in prop["negative_configs"]:
                assert (ROOT / neg["config"]).is_file(), neg["config"]

    freshness = run_tlc.check_coverage_freshness(manifest_path, ROOT)
    assert freshness["fresh"] is True, freshness
    assert freshness["stale_files"] == {}
    assert freshness["missing_files"] == []
    assert freshness["stale_models"] == []


def test_stale_digest_detection_reports_stale_model(tmp_path: Path) -> None:
    watched_rel = "packages/hiro_local_core/src/hiro_local_core/lease.py"
    fake_file = tmp_path / watched_rel
    fake_file.parent.mkdir(parents=True)
    fake_file.write_bytes(b"# original content\r\n")
    orig_sha = _sha(b"# original content\n")

    manifest = {
        "schema_version": 1,
        "source_commit": "0" * 40,
        "watched_files": {watched_rel: orig_sha},
        "models": [
            {
                "id": "dmm_lifecycle",
                "spec": "formal/dmm_lifecycle/DmmLifecycle.tla",
                "positive_config": "formal/dmm_lifecycle/DmmLifecycle.cfg",
                "watched_files": [watched_rel],
                "properties": [],
            }
        ],
    }
    manifest_path = tmp_path / "coverage.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    assert run_tlc.check_coverage_freshness(manifest_path, tmp_path)["fresh"] is True
    fake_file.write_bytes(b"# original content\n")
    assert run_tlc.check_coverage_freshness(manifest_path, tmp_path)["fresh"] is True

    # Modify watched file -> must report stale model and CLI must exit non-zero.
    fake_file.write_text("# modified content\n", encoding="utf-8")
    report = run_tlc.check_coverage_freshness(manifest_path, tmp_path)
    assert report["fresh"] is False
    assert watched_rel in report["stale_files"]
    assert report["stale_models"] == ["dmm_lifecycle"]

    rc = run_tlc.main(["--check-freshness", "--manifest", str(manifest_path), "--repo-root", str(tmp_path)])
    assert rc == 1


def test_parse_tlc_output_rejects_parse_error_timeout_and_wrong_invariant() -> None:
    # Positive pass requires rc=0, completion banner, no parse error, no invariant violation.
    pos_ok = run_tlc.parse_tlc_output(
        "Model checking completed. No error has been found.\n"
        "57 states generated, 20 distinct states found, 0 states left on queue.\n"
        "The depth of the complete state graph search is 6.\n",
        "",
        0,
    )
    assert pos_ok["ok"] is True
    assert pos_ok["states_generated"] == 57
    assert pos_ok["distinct_states"] == 20
    assert pos_ok["depth"] == 6

    # Missing completion banner must fail even with rc=0.
    pos_no_banner = run_tlc.parse_tlc_output("Running...", "", 0)
    assert pos_no_banner["ok"] is False
    assert pos_no_banner["failure_reason"] == "missing_completion_banner"

    # Negative config with parse error must fail.
    neg_parse = run_tlc.parse_tlc_output(
        "Parsing or semantic analysis failed.\nError: Invariant ExpectedInv is violated.",
        "",
        12,
        expected_invariant="ExpectedInv",
    )
    assert neg_parse["ok"] is False
    assert neg_parse["failure_reason"] == "parse_error"

    # Negative config with timeout must fail.
    neg_timeout = run_tlc.parse_tlc_output(
        "",
        "",
        -1,
        expected_invariant="ExpectedInv",
        timed_out=True,
    )
    assert neg_timeout["ok"] is False
    assert neg_timeout["failure_reason"] == "timeout"

    # Negative config violating the wrong invariant must fail.
    neg_wrong = run_tlc.parse_tlc_output(
        "Error: Invariant WrongInv is violated.\n12 states generated, 10 distinct states found, 0 states left on queue.",
        "",
        12,
        expected_invariant="ExpectedInv",
    )
    assert neg_wrong["ok"] is False
    assert neg_wrong["failure_reason"].startswith("wrong_invariant:")

    # Negative config hitting the exact expected invariant with rc=12 must pass.
    neg_ok = run_tlc.parse_tlc_output(
        "Error: Invariant ExpectedInv is violated.\n"
        "State 1: <Initial predicate>\nState 2: <Action>\nState 3: <Violation>\n"
        "12 states generated, 10 distinct states found, 0 states left on queue.",
        "",
        12,
        expected_invariant="ExpectedInv",
    )
    assert neg_ok["ok"] is True
    assert neg_ok["violated_invariant"] == "ExpectedInv"
    assert neg_ok["depth"] == 3


def test_two_process_lease_lock_contention(tmp_path: Path) -> None:
    game_dir = tmp_path / "game"
    lock_root = tmp_path / "locks"
    game_dir.mkdir()
    lock_root.mkdir()

    child_code = textwrap.dedent(
        f"""
        import sys
        from pathlib import Path
        from hiro.devices.dmm_lifecycle import DmmOperationLease

        lease = DmmOperationLease(Path({str(game_dir)!r}), owner_token="child-owner", lock_root=Path({str(lock_root)!r}))
        assert lease.acquire(blocking=False)
        print("LOCKED", flush=True)
        sys.stdin.readline()
        lease.release()
        print("RELEASED", flush=True)
        """
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(ROOT / "src"), str(ROOT / "packages" / "hiro_local_core" / "src"), str(ROOT)]
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", child_code],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    try:
        assert proc.stdout is not None and proc.stdin is not None
        assert proc.stdout.readline().strip() == "LOCKED"

        parent_lease = DmmOperationLease(game_dir, owner_token="parent-owner", lock_root=lock_root)
        assert parent_lease.acquire(blocking=False) is False
        with pytest.raises(OperationLeaseBusyError), parent_lease:
            pass

        proc.stdin.write("release\n")
        proc.stdin.flush()
        assert proc.stdout.readline().strip() == "RELEASED"
        assert proc.wait(timeout=10) == 0

        assert parent_lease.acquire(blocking=False) is True
        parent_lease.release()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_crash_restart_pending_recovery_rejects_writes_and_persists_freeze(tmp_path: Path) -> None:
    pending_dir = tmp_path / "pending"
    game_dir = str(tmp_path / "game")
    inst_ref = compute_instance_ref(game_dir)
    binding = Binding(
        installation=game_dir,
        pid=4242,
        process_start="2026-12-19T00:00:00Z",
        task_epoch=1,
        session_key=f"pid=4242|start=2026-12-19T00:00:00Z|dir={game_dir}",
    )

    # Process 1: persists write-ahead pending record then simulates unknown outcome / crash.
    class _UnknownTransport:
        def __init__(self) -> None:
            self.calls = 0

        def send(self, permit: Any, payload: Any) -> InputDispatchOutcome:
            del payload
            self.calls += 1
            return InputDispatchOutcome(kind="unknown", reason="timeout", action_id=permit.action_id)

    store1 = FilePendingRecordStore(pending_dir, inst_ref)
    ctrl1 = InputSafetyController(store1)
    ctrl1.bind(binding)
    ctrl1.record_observation("frame-1", frame_seq=1, frame_hash="h1")
    t1 = _UnknownTransport()
    intent = InputIntent(kind="tap", guard_approved=True)
    permit1 = ctrl1.issue_permit(intent, {"x": 100, "y": 200}, action_id="act-crash-1")
    out1 = ctrl1.dispatch(permit1, {"x": 100, "y": 200}, t1)
    assert out1.kind == "unknown"
    assert t1.calls == 1
    assert ctrl1.is_frozen is True

    # Process 2 (fresh subprocess reading the same isolated pending dir): must remain frozen with zero sends.
    child_code = textwrap.dedent(
        f"""
        import json
        from pathlib import Path
        from hiro_local.store.pending_store import FilePendingRecordStore
        from hiro_local_core import Binding, InputIntent, InputSafetyController, ManualRecoveryConfirmation

        store = FilePendingRecordStore(Path({str(pending_dir)!r}), {inst_ref!r})
        ctrl = InputSafetyController(store)
        binding = Binding(
            installation={game_dir!r},
            pid=4242,
            process_start="2026-12-19T00:00:00Z",
            task_epoch=2,
            session_key={binding.session_key!r},
        )
        frozen = ctrl.bind(binding)
        ctrl.record_observation("frame-2", frame_seq=2, frame_hash="h2")
        sends = []

        class _NoSend:
            def send(self, permit, payload):
                sends.append(permit.action_id)
                raise AssertionError("must not send while frozen")

        p = ctrl.issue_permit(InputIntent(kind="tap", guard_approved=True), {{"x": 1, "y": 2}}, action_id="act-2")
        out = ctrl.dispatch(p, {{"x": 1, "y": 2}}, _NoSend())
        wrong_id = ctrl.confirm_recovery(
            binding,
            ManualRecoveryConfirmation(confirmed=True, confirmed_by="op", action_id="wrong"),
        )
        other_binding = Binding(
            installation="C:/other/game",
            pid=9999,
            process_start="other",
            task_epoch=2,
            session_key="pid=9999|start=other|dir=c:/other/game",
        )
        wrong_inst = ctrl.confirm_recovery(
            other_binding,
            ManualRecoveryConfirmation(confirmed=True, confirmed_by="op", action_id="act-crash-1"),
        )
        print(json.dumps({{
            "frozen_action_id": frozen.action_id if frozen else None,
            "dispatch_kind": out.kind,
            "dispatch_reason": out.reason,
            "sends": len(sends),
            "wrong_id_cleared": wrong_id.cleared,
            "wrong_inst_cleared": wrong_inst.cleared,
            "still_frozen": ctrl.is_frozen,
        }}))
        """
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(ROOT / "src"), str(ROOT / "packages" / "hiro_local_core" / "src"), str(ROOT)]
    )
    proc = subprocess.run(
        [sys.executable, "-c", child_code],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    data = json.loads(proc.stdout.strip())
    assert data == {
        "frozen_action_id": "act-crash-1",
        "dispatch_kind": "not_sent",
        "dispatch_reason": "input_frozen",
        "sends": 0,
        "wrong_id_cleared": False,
        "wrong_inst_cleared": False,
        "still_frozen": True,
    }

    # Matching manual recovery clears freeze and requires a fresh observation.
    store2 = FilePendingRecordStore(pending_dir, inst_ref)
    ctrl2 = InputSafetyController(store2)
    ctrl2.bind(binding)
    rec = ctrl2.confirm_recovery(
        binding,
        ManualRecoveryConfirmation(confirmed=True, confirmed_by="operator", action_id="act-crash-1"),
    )
    assert rec.cleared is True
    assert rec.require_fresh_observation is True
    assert ctrl2.is_frozen is False


def test_component_pending_recovery_blocks_tasks_and_preserves_previous_committed(tmp_path: Path) -> None:
    home = tmp_path / "home"
    state_dir = home / "dmm-ledger"
    pending_dir = home / "dmm" / "pending"
    lock_root = home / "locks"
    game_dir = tmp_path / "game"
    game_dir.mkdir(parents=True)
    state_dir.mkdir(parents=True)
    pending_dir.mkdir(parents=True)
    lock_root.mkdir(parents=True)

    mgr = DmmComponentManager(state_dir, game_dir, pending_dir=pending_dir, lock_root=lock_root)
    m1, b1 = _make_manifest("comb-v1", "v0.2.0", b"loader-v1", b"plugin-v1")
    m2, b2 = _make_manifest("comb-v2", "v0.3.0", b"loader-v2", b"plugin-v2")

    # Install and commit v1.
    staged1 = mgr.stage_and_install(
        m1,
        fetch_asset=_fetcher(b1),
        is_game_or_task_running=lambda: False,
    )
    assert staged1["phase"] == "pending_verify"
    with pytest.raises(PendingVerificationBlockedError):
        assert_dmm_tasks_allowed(home=home, game_dir=game_dir)

    committed1 = mgr.verify_and_commit(
        probe_readiness=lambda: _ready(True, "v0.2.0"),
    )
    assert committed1["phase"] == "committed"
    v1_comb = committed1["active_combination_id"]
    assert v1_comb

    # Upgrade to v2, then fail verification -> must roll back and preserve v1 active_combination_id.
    mgr.stage_and_install(
        m2,
        fetch_asset=_fetcher(b2),
        is_game_or_task_running=lambda: False,
    )
    with pytest.raises(PendingVerificationBlockedError):
        assert_dmm_tasks_allowed(home=home, game_dir=game_dir)

    rolled = mgr.verify_and_commit(
        probe_readiness=lambda: _ready(False, "v0.3.0"),
        is_game_running=lambda: False,
    )
    assert rolled["phase"] == "rolled_back"
    assert rolled["active_combination_id"] == v1_comb
    assert (game_dir / "version.dll").read_bytes() == b"loader-v1"
    assert (game_dir / "GakuLoader" / "plugins" / "GakuAutoTools.dll").read_bytes() == b"plugin-v1"

    # Double rollback must be an idempotent noop preserving v1.
    rolled_again = mgr.rollback_to_previous(is_game_or_task_running=lambda: False)
    assert rolled_again["idempotent_noop"] is True
    assert rolled_again["active_combination_id"] == v1_comb
