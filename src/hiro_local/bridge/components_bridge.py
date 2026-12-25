"""Host bridge connecting hiro_local_core component decisions with local store and host CLI."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hiro_local.store.component_store import JsonLedgerStore, has_active_pending_input
from hiro_local_core import (
    ComponentCommandResult,
    ConflictFinding,
    LedgerInspection,
    inspect_ledger_summary,
    normalize_scope_key,
)


def inspect_component_directory(
    state_dir: Path,
    game_dir: Path,
    *,
    pending_dir: Path | None = None,
) -> tuple[LedgerInspection, dict[str, Any] | None]:
    """Read-only inspection of component ledger and M2 pending input state."""
    store = JsonLedgerStore(state_dir)
    raw_ledger, corrupt, error = store.load_checked()
    has_pending, _detail = has_active_pending_input(pending_dir, game_dir)
    inspection = inspect_ledger_summary(raw_ledger, corrupt=corrupt, has_pending_input=has_pending)
    if corrupt and error:
        inspection = LedgerInspection(
            schema_version=inspection.schema_version,
            phase=inspection.phase,
            manifest_id=inspection.manifest_id,
            combination_id=inspection.combination_id,
            active_combination_id=inspection.active_combination_id,
            tasks_allowed=False,
            recovery_required=True,
            recovery_action="manual_recovery_required",
            reason=error,
        )
    return inspection, raw_ledger


def build_status_result(
    *,
    action: str,
    game_dir: Path,
    inspection: LedgerInspection,
    ledger: dict[str, Any] | None = None,
    ok: bool = True,
    conflicts: tuple[str, ...] = (),
    non_jp_conflicts: tuple[str, ...] = (),
    conflict_details: tuple[ConflictFinding, ...] = (),
    locale: str = "",
    modified_paths: tuple[str, ...] = (),
    missing_capabilities: tuple[str, ...] = (),
    existing_managed: tuple[str, ...] = (),
    pending_input_blocked: bool = False,
    idempotent_noop: bool = False,
    error: str = "",
    error_type: str = "",
) -> ComponentCommandResult:
    """Construct canonical schema v1 ComponentCommandResult for CLI and Go desktop."""
    return ComponentCommandResult(
        ok=ok,
        action=action,
        game_dir=normalize_scope_key(str(game_dir)),
        status=inspection.phase,
        phase=inspection.phase,
        manifest_id=inspection.manifest_id,
        combination_id=inspection.combination_id,
        active_combination_id=inspection.active_combination_id,
        tasks_allowed=inspection.tasks_allowed,
        recovery_required=inspection.recovery_required,
        recovery_action=inspection.recovery_action,
        conflicts=conflicts,
        non_jp_conflicts=non_jp_conflicts,
        conflict_details=conflict_details,
        locale=locale,
        modified_paths=modified_paths,
        missing_capabilities=missing_capabilities,
        existing_managed=existing_managed,
        pending_input_blocked=pending_input_blocked or (inspection.reason == "pending_input_active"),
        idempotent_noop=idempotent_noop,
        error=error,
        error_type=error_type,
        ledger=ledger,
    )
