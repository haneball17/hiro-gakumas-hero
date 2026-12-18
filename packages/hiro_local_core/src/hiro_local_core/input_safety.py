"""Pure-Python input safety state machine: single-use permits, write-ahead pending records, and manual recovery."""

from __future__ import annotations

import contextlib
import time
from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any

from .contracts import (
    CORRUPT_PENDING_ACTION_ID,
    PENDING_RECORD_SCHEMA_VERSION,
    Binding,
    InputDispatchOutcome,
    InputIntent,
    InputPermit,
    InputTransportPort,
    ManualRecoveryConfirmation,
    PendingActionRecord,
    PendingStorePort,
    RecoveryOutcome,
    SafetyState,
    compute_input_digest,
)
from .session import compute_instance_ref


class InputSafetyController:
    """Enforces single-writer input permits, fail-closed write-ahead persistence, and manual-only unfreeze."""

    def __init__(
        self,
        pending_store: PendingStorePort,
        *,
        require_guard_approval: bool = False,
        lease_check: Callable[[], bool] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._store = pending_store
        self._require_guard_approval = require_guard_approval
        self._lease_check = lease_check
        self._clock = clock or time.monotonic

        self.binding: Binding | None = None
        self.geometry_epoch: int = 0
        self.current_frame_id: str | None = None
        self.current_frame_seq: int | None = None
        self.current_frame_hash: str | None = None
        self.require_fresh_observation: bool = False
        self._consumed_action_ids: set[str] = set()
        self._consumed_frame_ids: set[str] = set()
        self._action_seq: int = 0
        self._frozen_record: PendingActionRecord | None = None
        self.state: SafetyState = "blocked"

    def refresh_pending(self) -> PendingActionRecord | None:
        """Inspect persisted pending/frozen state and fail closed on pending or corrupt records."""
        loaded = self._store.load()
        if loaded.status == "corrupt":
            inst_ref = compute_instance_ref(self.binding.installation) if self.binding else ""
            corrupt_rec = PendingActionRecord(
                schema_version=PENDING_RECORD_SCHEMA_VERSION,
                action_id=CORRUPT_PENDING_ACTION_ID,
                kind="unknown",
                state="frozen",
                instance_ref=inst_ref,
                pid=self.binding.pid if self.binding else None,
                process_start=self.binding.process_start if self.binding else None,
                task_epoch=self.binding.task_epoch if self.binding else 0,
                geometry_epoch=self.geometry_epoch,
                input_digest="",
                pre_frame_seq=None,
                pre_frame_hash=None,
                reason=f"corrupt_pending_record:{loaded.error or 'invalid'}",
                sent_at=0.0,
            )
            self._frozen_record = corrupt_rec
            self.state = "frozen"
            return corrupt_rec

        if loaded.status == "record" and loaded.record is not None:
            self._frozen_record = loaded.record
            self.state = "frozen"
            return loaded.record

        self._frozen_record = None
        if self.binding is None:
            self.state = "blocked"
        elif self.require_fresh_observation:
            self.state = "observe"
        else:
            self.state = "ready"
        return None

    @property
    def frozen_record(self) -> PendingActionRecord | None:
        return self.refresh_pending()

    @property
    def is_frozen(self) -> bool:
        return self.refresh_pending() is not None

    def bind(self, binding: Binding) -> PendingActionRecord | None:
        """Bind session context without ever dropping an active or persisted freeze."""
        self.binding = binding
        return self.refresh_pending()

    def record_observation(
        self,
        frame_id: str,
        *,
        frame_seq: int | None = None,
        frame_hash: str | None = None,
        geometry_changed: bool = False,
    ) -> None:
        """Record a fresh valid observation and clear require_fresh_observation."""
        if not frame_id or frame_id in self._consumed_frame_ids:
            raise ValueError(f"stale_or_reused_frame_id:{frame_id}")
        if geometry_changed:
            self.geometry_epoch += 1
        self.current_frame_id = frame_id
        self.current_frame_seq = frame_seq
        self.current_frame_hash = frame_hash
        self.require_fresh_observation = False
        if self.refresh_pending() is None and self.binding is not None:
            self.state = "ready"

    def invalidate_observation(self) -> None:
        """Invalidate cached frame and advance geometry epoch so stale coordinates cannot be dispatched."""
        self.current_frame_id = None
        self.current_frame_seq = None
        self.current_frame_hash = None
        self.geometry_epoch += 1

    def issue_permit(
        self,
        intent: InputIntent,
        payload: Mapping[str, Any],
        *,
        ttl_s: float | None = 5.0,
        action_id: str | None = None,
    ) -> InputPermit:
        """Mint a single-use InputPermit bound to current session, frame, geometry, and payload digest."""
        if self.binding is None:
            raise RuntimeError("Cannot issue permit without an active binding")
        self._action_seq += 1
        aid = action_id or f"act-{self.binding.task_epoch}-{self._action_seq}"
        expiry = (self._clock() + max(0.0, float(ttl_s))) if ttl_s is not None else None
        return InputPermit(
            binding=self.binding,
            action_id=aid,
            intent=intent,
            input_digest=compute_input_digest(intent.kind, payload),
            frame_id=self.current_frame_id,
            geometry_epoch=self.geometry_epoch,
            expiry=expiry,
            policy_revision=intent.policy_revision,
        )

    def _reject_pre_send(self, reason: str, action_id: str) -> InputDispatchOutcome:
        return InputDispatchOutcome(kind="not_sent", reason=reason, action_id=action_id)

    def dispatch(
        self,
        permit: InputPermit,
        payload: Mapping[str, Any],
        transport: InputTransportPort,
    ) -> InputDispatchOutcome:
        """Validate permit, write-ahead persist pending record, send once, and settle or freeze."""
        if self.refresh_pending() is not None:
            return self._reject_pre_send("input_frozen", permit.action_id)
        if self._lease_check is not None and not self._lease_check():
            return self._reject_pre_send("lease_not_held", permit.action_id)
        if self._require_guard_approval and not permit.intent.guard_approved:
            return self._reject_pre_send("guard_not_approved", permit.action_id)
        if permit.action_id in self._consumed_action_ids:
            return self._reject_pre_send("permit_reused", permit.action_id)
        if (
            self.binding is None
            or permit.binding.session_key != self.binding.session_key
            or permit.binding.task_epoch != self.binding.task_epoch
        ):
            return self._reject_pre_send("binding_mismatch", permit.action_id)
        if permit.expiry is not None and self._clock() > permit.expiry:
            return self._reject_pre_send("permit_expired", permit.action_id)
        if permit.input_digest != compute_input_digest(permit.intent.kind, payload):
            return self._reject_pre_send("digest_mismatch", permit.action_id)
        if permit.geometry_epoch != self.geometry_epoch:
            return self._reject_pre_send("geometry_changed", permit.action_id)
        if self.require_fresh_observation:
            return self._reject_pre_send("fresh_observation_required", permit.action_id)
        if not permit.frame_id or permit.frame_id != self.current_frame_id:
            return self._reject_pre_send("stale_frame", permit.action_id)
        if permit.frame_id in self._consumed_frame_ids:
            return self._reject_pre_send("frame_already_authorized", permit.action_id)

        self._consumed_action_ids.add(permit.action_id)
        record = PendingActionRecord(
            schema_version=PENDING_RECORD_SCHEMA_VERSION,
            action_id=permit.action_id,
            kind=permit.intent.kind,
            state="pending",
            instance_ref=compute_instance_ref(self.binding.installation),
            pid=self.binding.pid,
            process_start=self.binding.process_start,
            task_epoch=self.binding.task_epoch,
            geometry_epoch=self.geometry_epoch,
            input_digest=permit.input_digest,
            pre_frame_seq=self.current_frame_seq,
            pre_frame_hash=self.current_frame_hash,
            reason="in_flight",
            sent_at=float(self._clock()),
        )
        try:
            self._store.save_atomic(record)
        except Exception as exc:  # noqa: BLE001
            return self._reject_pre_send(f"persist_failed:{exc}", permit.action_id)

        self.state = "pending"
        outcome = transport.send(permit, payload)

        if outcome.kind in ("not_sent", "rejected"):
            try:
                self._store.clear_atomic(permit.action_id)
                self._frozen_record = None
                self.state = "ready"
            except Exception as exc:  # noqa: BLE001
                frozen_rec = replace(record, state="frozen", reason=f"clear_failed:{exc}")
                self._frozen_record = frozen_rec
                self.state = "frozen"
            return outcome

        if outcome.kind == "accepted":
            try:
                self._store.clear_atomic(permit.action_id)
                self._frozen_record = None
                if permit.frame_id:
                    self._consumed_frame_ids.add(permit.frame_id)
                self.invalidate_observation()
                self.require_fresh_observation = True
                self.state = "observe"
            except Exception as exc:  # noqa: BLE001
                frozen_rec = replace(record, state="frozen", reason=f"clear_failed:{exc}")
                self._frozen_record = frozen_rec
                self.state = "frozen"
            return outcome

        frozen_rec = replace(record, state="frozen", reason=outcome.reason or "outcome_unknown")
        with contextlib.suppress(Exception):
            self._store.save_atomic(frozen_rec)
        self._frozen_record = frozen_rec
        self.state = "frozen"
        return outcome

    def confirm_recovery(
        self,
        binding: Binding,
        confirmation: ManualRecoveryConfirmation,
    ) -> RecoveryOutcome:
        """Clear a frozen/pending record only upon explicit human confirmation matching action and binding."""
        active = self.refresh_pending()
        if active is None:
            return RecoveryOutcome(cleared=False, require_fresh_observation=False, reason="not_frozen")
        if not confirmation.confirmed:
            return RecoveryOutcome(cleared=False, require_fresh_observation=False, reason="not_confirmed")
        if not confirmation.confirmed_by.strip():
            return RecoveryOutcome(cleared=False, require_fresh_observation=False, reason="missing_confirmer")
        if not confirmation.action_id or not confirmation.action_id.strip():
            return RecoveryOutcome(cleared=False, require_fresh_observation=False, reason="action_id_mismatch")
        if confirmation.action_id != active.action_id:
            return RecoveryOutcome(cleared=False, require_fresh_observation=False, reason="action_id_mismatch")

        current_ref = compute_instance_ref(binding.installation) if binding.installation else ""
        if active.instance_ref and (not current_ref or active.instance_ref != current_ref):
            return RecoveryOutcome(cleared=False, require_fresh_observation=False, reason="installation_mismatch")

        if active.action_id != CORRUPT_PENDING_ACTION_ID:
            pid_changed = active.pid is not None and (binding.pid is None or active.pid != binding.pid)
            start_changed = bool(
                active.process_start and (not binding.process_start or active.process_start != binding.process_start)
            )
            if (pid_changed or start_changed) and not confirmation.allow_instance_mismatch:
                return RecoveryOutcome(
                    cleared=False,
                    require_fresh_observation=False,
                    reason="instance_identity_changed",
                )

        self._store.clear_atomic(active.action_id)
        self._frozen_record = None
        self.invalidate_observation()
        self.require_fresh_observation = True
        self.state = "observe"
        return RecoveryOutcome(cleared=True, require_fresh_observation=True, reason="manual_recovery_confirmed")
