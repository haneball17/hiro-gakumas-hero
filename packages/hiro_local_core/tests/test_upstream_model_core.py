"""Standalone unit tests for hiro_local_core M4 upstream impact model and fail-closed gate verdict."""

from __future__ import annotations

import unittest

from hiro_local_core import (
    CombinationMatrixEntry,
    SafetyRegressionSignal,
    SymbolChange,
    UpstreamTrackingState,
    build_machine_compat_report,
    classify_impact,
    evaluate_gate_verdict,
    parse_coupling_points,
)

SAMPLE_COUPLINGS = parse_coupling_points(
    [
        {
            "id": "host_devices_init",
            "area": "device_factory",
            "language": "python",
            "host_file": "src/hiro/devices/__init__.py",
            "host_symbols": ["open_device"],
            "tests": ["tests/test_gaku_autotools_device.py"],
            "migration_phase": "M2",
        },
        {
            "id": "policy_loop_comm_error",
            "area": "safety_policy",
            "language": "python",
            "host_file": "src/hiro/loop/comm_error.py",
            "host_symbols": ["handle"],
            "tests": ["tests/test_comm_error.py"],
            "migration_phase": "M2",
        },
    ]
)


class UpstreamModelCoreTests(unittest.TestCase):
    def test_five_impact_categories_and_precedence(self) -> None:
        # 1. no_adaptation
        s_none = classify_impact(
            changed_files=("docs/readme.md",),
            symbol_changes=(),
            safety_signals=(),
            couplings=SAMPLE_COUPLINGS,
            benefit_level="低收益",
        )
        self.assertEqual(s_none.overall_category, "no_adaptation")
        self.assertFalse(s_none.upgrade_blocked)

        # 2. adapter_only
        s_adapter = classify_impact(
            changed_files=("src/hiro/devices/__init__.py",),
            symbol_changes=(
                SymbolChange(
                    file_path="src/hiro/devices/__init__.py",
                    symbol="open_device",
                    change_kind="signature_changed",
                    old_signature="(name: str)",
                    new_signature="(name: str, *, mode: str = 'auto')",
                ),
            ),
            safety_signals=(),
            couplings=SAMPLE_COUPLINGS,
            benefit_level="中收益",
        )
        self.assertEqual(s_adapter.overall_category, "adapter_only")
        self.assertFalse(s_adapter.upgrade_blocked)
        self.assertIn("src/hiro_local/bridge/device_bridge.py", s_adapter.items[0].affected_adapters)

        # 3. core_contract_change
        s_contract = classify_impact(
            changed_files=("src/hiro/plugins.py",),
            symbol_changes=(
                SymbolChange(
                    file_path="src/hiro/plugins.py",
                    symbol="ExamStateSource.read",
                    change_kind="removed",
                ),
            ),
            safety_signals=(),
            couplings=SAMPLE_COUPLINGS,
        )
        self.assertEqual(s_contract.overall_category, "core_contract_change")
        self.assertTrue(s_contract.upgrade_blocked)

        # 4. indeterminate on unresolved history rewrite
        tracking = UpstreamTrackingState(
            last_checked_sha="aaaa1111",
            last_adopted_sha="00001111",
            candidate_sha="bbbb2222",
            fork_sha="ffff3333",
            previous_merge_base_sha="00001111",
            current_merge_base_sha="00002222",
            history_rewritten=True,
            merge_base_changed=True,
            already_adopted=False,
            incremental_stats_paused=True,
            rewrite_basis="tree_diff_and_patch_id",
        )
        s_indet = classify_impact(
            changed_files=("src/hiro/runtime/loop.py",),
            symbol_changes=(),
            safety_signals=(),
            couplings=SAMPLE_COUPLINGS,
            tracking_state=tracking,
            unresolved_rewrite_paths=("src/hiro/runtime/loop.py",),
        )
        self.assertEqual(s_indet.overall_category, "indeterminate")
        self.assertTrue(s_indet.upgrade_blocked)

        # 5. safety_conflict overrides everything else
        s_safety = classify_impact(
            changed_files=("src/hiro/devices/__init__.py", "src/hiro/loop/comm_error.py"),
            symbol_changes=(SymbolChange("src/hiro/devices/__init__.py", "open_device", "signature_changed"),),
            safety_signals=(
                SafetyRegressionSignal(
                    rule_id="REDLINE_COMM_ERROR_TITLE",
                    file_path="src/hiro/loop/comm_error.py",
                    symbol="handle",
                    severity="block",
                    reason="session_expired tapped タイトルへ",
                ),
            ),
            couplings=SAMPLE_COUPLINGS,
        )
        self.assertEqual(s_safety.overall_category, "safety_conflict")
        self.assertTrue(s_safety.upgrade_blocked)
        self.assertIn("REDLINE_COMM_ERROR_TITLE", s_safety.items[0].affected_safety_rules)

        # 6. analysis_failed / unknown change_kind must fail closed as indeterminate
        s_fail = classify_impact(
            changed_files=("src/hiro/devices/base.py",),
            symbol_changes=(SymbolChange("src/hiro/devices/base.py", "*", "analysis_failed", details="SyntaxError"),),
            safety_signals=(),
            couplings=SAMPLE_COUPLINGS,
        )
        self.assertEqual(s_fail.overall_category, "indeterminate")
        self.assertTrue(s_fail.upgrade_blocked)

        s_unknown = classify_impact(
            changed_files=("src/hiro/devices/base.py",),
            symbol_changes=(SymbolChange("src/hiro/devices/base.py", "*", "unexpected_kind"),),  # type: ignore[arg-type]
            safety_signals=(),
            couplings=SAMPLE_COUPLINGS,
        )
        self.assertEqual(s_unknown.overall_category, "indeterminate")
        self.assertTrue(s_unknown.upgrade_blocked)

    def test_gate_verdict_blocks_unverified_required_and_safety_and_bad_matrix(self) -> None:
        ok, verdict, reasons = evaluate_gate_verdict(
            checks=[
                {"id": "baselines", "status": "verified"},
                {"id": "regression_drills", "status": "unverified"},
            ],
            required_check_ids=("baselines", "regression_drills"),
        )
        self.assertFalse(ok)
        self.assertEqual(verdict, "blocked_unverified_required")
        self.assertIn("unverified_required:regression_drills:unverified", reasons)

        ok_safe, verdict_safe, reasons_safe = evaluate_gate_verdict(
            checks=[{"id": "baselines", "status": "verified"}],
            required_check_ids=("baselines",),
            safety_blocked=True,
        )
        self.assertFalse(ok_safe)
        self.assertEqual(verdict_safe, "blocked_safety_conflict")
        self.assertIn("safety_conflict_blocked", reasons_safe)

        bad_entry = CombinationMatrixEntry(
            cell_id="reject_cell",
            hiro_ref="h1",
            core_version="0.1.0",
            gaku_ref="g0",
            loader_version="v1.1.0",
            expected="blocked",
            actual="blocked",
            compatible=False,
            baseline_kind="test_baseline",
            status="verified",
            write_requests_on_reject=1,
        )
        ok_mat, verdict_mat, _ = evaluate_gate_verdict(
            checks=[{"id": "baselines", "status": "verified"}],
            required_check_ids=("baselines",),
            matrix_entries=(bad_entry,),
        )
        self.assertFalse(ok_mat)
        self.assertEqual(verdict_mat, "blocked_matrix_failure")

        rep = build_machine_compat_report(
            milestone="M4",
            ok=True,
            counts={"verified": 1, "unverified": 0, "failed": 0},
            baselines={"hiro": "h"},
            checks=[{"id": "baselines", "status": "verified"}],
            combination_matrix=(
                CombinationMatrixEntry(
                    cell_id="ok_cell",
                    hiro_ref="h1",
                    core_version="0.1.0",
                    gaku_ref="g1",
                    loader_version="v1.1.0",
                    expected="compatible_full",
                    actual="compatible_full",
                    compatible=True,
                    baseline_kind="test_baseline",
                    status="verified",
                ),
            ),
            required_check_ids=("baselines",),
            approved_live_combination=False,
        )
        self.assertEqual(rep["milestone"], "M4")
        self.assertFalse(rep["approved_live_combination"])
        self.assertEqual(rep["combination_matrix"][0]["baseline_kind"], "test_baseline")

        # 空必验清单、重复 ID、跳过必验项均禁止放行
        ok_empty, verdict_empty, reasons_empty = evaluate_gate_verdict(
            checks=[{"id": "baselines", "status": "verified"}],
            required_check_ids=(),
        )
        self.assertFalse(ok_empty)
        self.assertEqual(verdict_empty, "blocked_unverified_required")
        self.assertIn("empty_required_check_ids", reasons_empty)

        ok_dup, verdict_dup, reasons_dup = evaluate_gate_verdict(
            checks=[
                {"id": "baselines", "status": "failed"},
                {"id": "baselines", "status": "verified"},
            ],
            required_check_ids=("baselines",),
        )
        self.assertFalse(ok_dup)
        self.assertEqual(verdict_dup, "blocked_failed")
        self.assertIn("duplicate_check_id:baselines", reasons_dup)

        ok_skip, verdict_skip, reasons_skip = evaluate_gate_verdict(
            checks=[
                {"id": "pytest_r2_direct", "status": "verified", "details": {"junit": {"total": 20, "skipped": 20}}}
            ],
            required_check_ids=("pytest_r2_direct",),
        )
        self.assertFalse(ok_skip)
        self.assertEqual(verdict_skip, "blocked_failed")
        self.assertIn("invalid_verified_with_skipped:pytest_r2_direct", reasons_skip)


if __name__ == "__main__":
    unittest.main()
