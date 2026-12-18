"""Standalone unit tests for hiro_local_core M3 component compatibility, ledger inspection, and rollback safety."""

from __future__ import annotations

import unittest

from hiro_local_core import (
    COMPONENT_RESULT_SCHEMA_VERSION,
    KNOWN_COMPONENT_PHASES,
    LEDGER_SCHEMA_VERSION,
    RECOVERY_POLICY,
    REQUIRED_SWITCH_CAPABILITIES,
    CombinationManifest,
    CombinationMatrixEntry,
    ComponentCommandResult,
    ProtocolRange,
    build_machine_compat_report,
    compute_combination_id,
    evaluate_combination_compatibility,
    evaluate_mutation_preconditions,
    inspect_ledger_summary,
    verify_rollback_preconditions,
)


def _sample_manifest(*, channel: str = "approved", caps: frozenset[str] | None = None) -> CombinationManifest:
    return CombinationManifest(
        manifest_id="m-cand-v1",
        channel=channel,  # type: ignore[arg-type]
        hiro_version="0.2.0",
        core_version="0.1.0",
        loader_version="v1.1.0",
        loader_sha256="sha-loader",
        plugin_version="v0.2.0",
        plugin_sha256="sha-plugin",
        protocol_ranges=(ProtocolRange(major=1, min_minor=0, max_minor=1),),
        declared_capabilities=caps if caps is not None else REQUIRED_SWITCH_CAPABILITIES,
        required_capabilities=REQUIRED_SWITCH_CAPABILITIES,
        game_version_spec="1.8.*",
    )


class ComponentsCoreTests(unittest.TestCase):
    def test_combination_compatibility_matrix_and_digests(self) -> None:
        manifest = _sample_manifest()
        cid = compute_combination_id(manifest)
        self.assertEqual(len(cid), 64)

        ok = evaluate_combination_compatibility(
            manifest,
            host_hiro_version="0.2.0",
            host_core_version="0.1.0",
            game_version="1.8.2",
            observed_digests={"loader": "sha-loader", "plugin": "sha-plugin"},
        )
        self.assertTrue(ok.compatible)
        self.assertEqual(ok.negotiated_protocol, (1, 1))

        # Candidate channel rejected unless explicitly permitted
        cand = _sample_manifest(channel="candidate")
        cand_blocked = evaluate_combination_compatibility(
            cand,
            host_hiro_version="0.2.0",
            host_core_version="0.1.0",
            game_version="1.8.2",
        )
        self.assertFalse(cand_blocked.compatible)
        self.assertIn("candidate_channel_not_allowed", cand_blocked.reasons)

        cand_allowed = evaluate_combination_compatibility(
            cand,
            host_hiro_version="0.2.0",
            host_core_version="0.1.0",
            game_version="1.8.2",
            allow_candidate=True,
        )
        self.assertTrue(cand_allowed.compatible)

        # Protocol major mismatch, missing capability, game version mismatch, SHA256 mismatch
        proto_bad = CombinationManifest(
            manifest_id="m-bad-proto",
            channel="approved",
            hiro_version="0.2.0",
            core_version="0.1.0",
            loader_version="v1.1.0",
            loader_sha256="sha-loader",
            plugin_version="v0.3.0",
            plugin_sha256="sha-plugin",
            protocol_ranges=(ProtocolRange(major=2, min_minor=0, max_minor=0),),
            declared_capabilities=frozenset({"present_capture"}),
            required_capabilities=REQUIRED_SWITCH_CAPABILITIES,
            game_version_spec="2.0.*",
        )
        bad_verdict = evaluate_combination_compatibility(
            proto_bad,
            host_hiro_version="0.2.0",
            host_core_version="0.1.0",
            game_version="1.8.2",
            observed_digests={"loader": "wrong", "plugin": "sha-plugin"},
        )
        self.assertFalse(bad_verdict.compatible)
        self.assertIn("loader_sha256_mismatch", bad_verdict.reasons)
        self.assertIn("game_version_mismatch:1.8.2!=2.0.*", bad_verdict.reasons)
        self.assertIn("protocol_major_mismatch", bad_verdict.reasons)

    def test_all_phases_recovery_policy_and_ledger_inspection(self) -> None:
        self.assertEqual(set(RECOVERY_POLICY), KNOWN_COMPONENT_PHASES)

        for phase in ("staged", "backed_up", "applying", "pending_verify", "rolling_back", "blocked_recovery"):
            insp = inspect_ledger_summary({"schema_version": LEDGER_SCHEMA_VERSION, "status": phase})
            self.assertFalse(insp.tasks_allowed, msg=phase)
            self.assertTrue(insp.recovery_required, msg=phase)
            self.assertEqual(insp.recovery_action, RECOVERY_POLICY[phase])

        for safe_phase in ("unmanaged", "committed", "rolled_back"):
            insp_ok = inspect_ledger_summary({"schema_version": LEDGER_SCHEMA_VERSION, "status": safe_phase})
            self.assertTrue(insp_ok.tasks_allowed, msg=safe_phase)
            self.assertFalse(insp_ok.recovery_required, msg=safe_phase)

            # Active M2 pending input always blocks tasks
            insp_pending = inspect_ledger_summary(
                {"schema_version": LEDGER_SCHEMA_VERSION, "status": safe_phase},
                has_pending_input=True,
            )
            self.assertFalse(insp_pending.tasks_allowed)
            self.assertTrue(insp_pending.recovery_required)

        # Unknown phase / corrupt ledger / future schema fail closed
        for bad in (
            {"schema_version": 99, "status": "committed"},
            {"schema_version": 2, "status": "mystery_phase"},
        ):
            insp_bad = inspect_ledger_summary(bad)
            self.assertFalse(insp_bad.tasks_allowed)
            self.assertTrue(insp_bad.recovery_required)
        self.assertFalse(inspect_ledger_summary(None, corrupt=True).tasks_allowed)

    def test_mutation_preconditions_and_rollback_checks(self) -> None:
        g_pending = evaluate_mutation_preconditions(
            "committed", action="rollback", game_running=False, lease_held=True, has_pending_input=True
        )
        self.assertFalse(g_pending.allowed)
        self.assertEqual(g_pending.error_code, "PendingInputConflictError")

        g_lease = evaluate_mutation_preconditions(
            "committed", action="install", game_running=False, lease_held=False, has_pending_input=False
        )
        self.assertFalse(g_lease.allowed)
        self.assertEqual(g_lease.error_code, "OperationLeaseBusyError")

        # D-15: recover is blocked by game_running, pending_input, or unknown phase
        g_rec_run = evaluate_mutation_preconditions(
            "staged", action="recover", game_running=True, lease_held=True, has_pending_input=False
        )
        self.assertFalse(g_rec_run.allowed)
        self.assertEqual(g_rec_run.error_code, "GameRunningConflictError")

        g_rec_pending = evaluate_mutation_preconditions(
            "staged", action="recover", game_running=False, lease_held=True, has_pending_input=True
        )
        self.assertFalse(g_rec_pending.allowed)
        self.assertEqual(g_rec_pending.error_code, "PendingInputConflictError")

        for act in ("install", "verify", "rollback", "recover"):
            g_unknown = evaluate_mutation_preconditions(
                "alien_phase",
                action=act,  # type: ignore[arg-type]
                game_running=False,
                lease_held=True,
                has_pending_input=False,
            )
            self.assertFalse(g_unknown.allowed, msg=act)
            self.assertEqual(g_unknown.error_code, "PendingVerificationBlockedError", msg=act)

        ledger = {
            "status": "committed",
            "files": [
                {
                    "rel_path": "version.dll",
                    "existed_before": True,
                    "before_sha256": "orig-sha",
                    "installed_sha256": "new-sha",
                }
            ],
            "configs": [],
        }
        # Missing backup aborts before disk mutation
        ok_miss, reason_miss, _ = verify_rollback_preconditions(
            ledger,
            disk_hashes={"version.dll": "new-sha"},
            backup_hashes={},
            disk_config_values={},
        )
        self.assertFalse(ok_miss)
        self.assertEqual(reason_miss, "old_combination_unverifiable")

        # User modified disk file aborts rollback
        ok_mod, reason_mod, mods = verify_rollback_preconditions(
            ledger,
            disk_hashes={"version.dll": "user-sha"},
            backup_hashes={"version.dll": "orig-sha"},
            disk_config_values={},
        )
        self.assertFalse(ok_mod)
        self.assertEqual(reason_mod, "user_modified")
        self.assertEqual(mods, ["version.dll"])

        # Double rollback on already rolled_back ledger is idempotent noop
        rolled_ledger = {**ledger, "status": "rolled_back"}
        ok_noop, reason_noop, _ = verify_rollback_preconditions(
            rolled_ledger,
            disk_hashes={"version.dll": "orig-sha"},
            backup_hashes={"version.dll": "orig-sha"},
            disk_config_values={},
        )
        self.assertTrue(ok_noop)
        self.assertEqual(reason_noop, "idempotent_noop")

    def test_command_result_and_machine_compat_report(self) -> None:
        res = ComponentCommandResult(
            ok=True,
            action="status",
            status="committed",
            phase="committed",
            manifest_id="m-1",
            combination_id="comb-1",
            active_combination_id="comb-1",
        ).to_dict()
        self.assertEqual(res["schema_version"], COMPONENT_RESULT_SCHEMA_VERSION)
        self.assertTrue(res["tasks_allowed"])
        self.assertFalse(res["recovery_required"])

        report = build_machine_compat_report(
            milestone="M3",
            ok=True,
            counts={"verified": 1, "unverified": 0, "failed": 0},
            baselines={"h": "abc"},
            checks=[{"id": "c1", "status": "verified"}],
            combination_matrix=[
                CombinationMatrixEntry(
                    hiro_ref="h1",
                    core_version="0.1.0",
                    gaku_ref="g1",
                    loader_version="v1.1.0",
                    expected="compatible",
                    actual="compatible",
                    compatible=True,
                )
            ],
        )
        self.assertEqual(report["schema_version"], 1)
        self.assertEqual(report["milestone"], "M3")
        self.assertEqual(len(report["combination_matrix"]), 1)


if __name__ == "__main__":
    unittest.main()
