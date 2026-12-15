"""Pure-Python machine-readable compatibility report contract for M3/M4 automation."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

COMPAT_REPORT_SCHEMA_VERSION = 1
VALID_CHECK_STATUSES: frozenset[str] = frozenset({"verified", "unverified", "failed"})


@dataclass(frozen=True)
class CombinationMatrixEntry:
    """One cell in the H x G compatibility matrix."""

    hiro_ref: str
    core_version: str
    gaku_ref: str
    loader_version: str
    expected: str
    actual: str
    compatible: bool
    reasons: tuple[str, ...] = ()
    cell_id: str = ""
    hiro_label: str = ""
    gaku_label: str = ""
    baseline_kind: str = "test_baseline"
    status: str = "verified"
    artifact_digests: Mapping[str, str] = field(default_factory=dict)
    write_requests_on_reject: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "cell_id": self.cell_id or f"{self.hiro_ref}__x__{self.gaku_ref}",
            "hiro_ref": self.hiro_ref,
            "hiro_label": self.hiro_label or self.hiro_ref,
            "core_version": self.core_version,
            "gaku_ref": self.gaku_ref,
            "gaku_label": self.gaku_label or self.gaku_ref,
            "loader_version": self.loader_version,
            "baseline_kind": self.baseline_kind,
            "expected": self.expected,
            "actual": self.actual,
            "compatible": self.compatible,
            "status": self.status,
            "write_requests_on_reject": self.write_requests_on_reject,
            "artifact_digests": dict(self.artifact_digests),
            "reasons": list(self.reasons),
        }


def evaluate_gate_verdict(
    checks: Sequence[Mapping[str, Any]],
    required_check_ids: Sequence[str],
    *,
    safety_blocked: bool = False,
    matrix_entries: Sequence[CombinationMatrixEntry] = (),
) -> tuple[bool, str, tuple[str, ...]]:
    """Enforce fail-closed gate verdict: required checks must be verified, never unverified/failed."""
    by_id: dict[str, Mapping[str, Any]] = {}
    reasons: list[str] = []
    has_failed = False

    for chk in checks:
        cid = str(chk.get("id") or "")
        st = str(chk.get("status") or "")
        if cid:
            if cid in by_id:
                has_failed = True
                reasons.append(f"duplicate_check_id:{cid}")
            else:
                by_id[cid] = chk
        if st not in VALID_CHECK_STATUSES:
            has_failed = True
            reasons.append(f"invalid_check_status:{cid}:{st}")
        elif st == "failed":
            has_failed = True
            reasons.append(f"check_failed:{cid}")

    if safety_blocked:
        reasons.append("safety_conflict_blocked")

    missing_or_unverified_required: list[str] = []
    if not required_check_ids:
        missing_or_unverified_required.append("empty_required_check_ids")
    for req_id in required_check_ids:
        chk = by_id.get(req_id)
        if chk is None:
            missing_or_unverified_required.append(f"missing_required:{req_id}")
        elif str(chk.get("status") or "") != "verified":
            missing_or_unverified_required.append(f"unverified_required:{req_id}:{chk.get('status')}")
        else:
            details = chk.get("details")
            if isinstance(details, Mapping):
                junit = details.get("junit")
                if isinstance(junit, Mapping) and (
                    int(junit.get("skipped") or 0) > 0 or int(junit.get("total") or 0) <= 0
                ):
                    has_failed = True
                    reasons.append(f"invalid_verified_with_skipped:{req_id}")

    matrix_failures: list[str] = []
    for entry in matrix_entries:
        if entry.baseline_kind == "approved":
            matrix_failures.append(f"unbacked_approved_claim:{entry.cell_id or entry.hiro_ref}")
        if entry.status != "verified":
            matrix_failures.append(f"matrix_status_{entry.status}:{entry.cell_id or entry.hiro_ref}")
        if entry.actual != entry.expected:
            matrix_failures.append(
                f"matrix_mismatch:{entry.cell_id or entry.hiro_ref}:{entry.actual}!={entry.expected}"
            )
        if entry.write_requests_on_reject > 0:
            matrix_failures.append(
                f"matrix_write_on_reject:{entry.cell_id or entry.hiro_ref}:{entry.write_requests_on_reject}"
            )

    reasons.extend(missing_or_unverified_required)
    reasons.extend(matrix_failures)

    if safety_blocked:
        return False, "blocked_safety_conflict", tuple(dict.fromkeys(reasons))
    if has_failed:
        return False, "blocked_failed", tuple(dict.fromkeys(reasons))
    if missing_or_unverified_required:
        return False, "blocked_unverified_required", tuple(dict.fromkeys(reasons))
    if matrix_failures:
        return False, "blocked_matrix_failure", tuple(dict.fromkeys(reasons))
    return True, "ready_for_review", ()


def build_machine_compat_report(
    *,
    milestone: str,
    ok: bool,
    counts: Mapping[str, int],
    baselines: Mapping[str, Any],
    checks: Sequence[Mapping[str, Any]],
    combination_matrix: Sequence[CombinationMatrixEntry] = (),
    gate_verdict: str = "ready",
    upstream_detection: Mapping[str, Any] | None = None,
    impact_analysis: Mapping[str, Any] | None = None,
    regression_drills: Mapping[str, Any] | None = None,
    required_check_ids: Sequence[str] = (),
    block_reasons: Sequence[str] = (),
    approved_live_combination: bool = False,
) -> dict[str, Any]:
    """Build a schema-versioned machine-readable compatibility report for M3/M4."""
    report: dict[str, Any] = {
        "schema_version": COMPAT_REPORT_SCHEMA_VERSION,
        "milestone": milestone,
        "ok": bool(ok),
        "approved_live_combination": bool(approved_live_combination),
        "counts": dict(counts),
        "baselines": dict(baselines),
        "required_check_ids": list(required_check_ids),
        "block_reasons": list(block_reasons),
        "combination_matrix": [entry.to_dict() for entry in combination_matrix],
        "checks": [dict(item) for item in checks],
        "gate_verdict": gate_verdict,
    }
    if upstream_detection is not None:
        report["upstream_detection"] = dict(upstream_detection)
    if impact_analysis is not None:
        report["impact_analysis"] = dict(impact_analysis)
    if regression_drills is not None:
        report["regression_drills"] = dict(regression_drills)
    return report
