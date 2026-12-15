"""Pure-Python machine-readable compatibility report contract for M4 automation."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

COMPAT_REPORT_SCHEMA_VERSION = 1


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

    def to_dict(self) -> dict[str, Any]:
        return {
            "hiro_ref": self.hiro_ref,
            "core_version": self.core_version,
            "gaku_ref": self.gaku_ref,
            "loader_version": self.loader_version,
            "expected": self.expected,
            "actual": self.actual,
            "compatible": self.compatible,
            "reasons": list(self.reasons),
        }


def build_machine_compat_report(
    *,
    milestone: str,
    ok: bool,
    counts: Mapping[str, int],
    baselines: Mapping[str, Any],
    checks: Sequence[Mapping[str, Any]],
    combination_matrix: Sequence[CombinationMatrixEntry] = (),
    gate_verdict: str = "ready",
) -> dict[str, Any]:
    """Build a schema-versioned machine-readable compatibility report for M3/M4."""
    return {
        "schema_version": COMPAT_REPORT_SCHEMA_VERSION,
        "milestone": milestone,
        "ok": bool(ok),
        "counts": dict(counts),
        "baselines": dict(baselines),
        "combination_matrix": [entry.to_dict() for entry in combination_matrix],
        "checks": [dict(item) for item in checks],
        "gate_verdict": gate_verdict,
    }
