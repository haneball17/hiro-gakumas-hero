"""Standalone unit tests for hiro_local_core M2 session, lease, and input safety state machines."""

from __future__ import annotations

import unittest
from collections.abc import Mapping
from typing import Any

from hiro_local_core import (
    CORRUPT_PENDING_ACTION_ID,
    Binding,
    InputDispatchOutcome,
    InputIntent,
    InputPermit,
    InputSafetyController,
    LeaseRegistry,
    ManualRecoveryConfirmation,
    PendingActionRecord,
    PendingLoadResult,
    SessionBinder,
    SessionBindingError,
    SessionIdentity,
    compute_instance_ref,
)


class _FakeOsLock:
    def __init__(self, shared_state: dict[str, bool]) -> None:
        self._state = shared_state
        self.released = False

    def try_acquire(self) -> bool:
        if self._state["held"]:
            return False
        self._state["held"] = True
        return True

    def release(self) -> None:
        self._state["held"] = False
        self.released = True


class _FakePendingStore:
    def __init__(self) -> None:
        self.record: PendingActionRecord | None = None
        self.corrupt_error: str | None = None
        self.fail_save: bool = False
        self.fail_clear: bool = False

    def load(self) -> PendingLoadResult:
        if self.corrupt_error is not None:
            return PendingLoadResult(status="corrupt", error=self.corrupt_error)
        if self.record is not None:
            return PendingLoadResult(status="record", record=self.record)
        return PendingLoadResult(status="empty")

    def save_atomic(self, record: PendingActionRecord) -> None:
        if self.fail_save:
            raise OSError("disk full")
        self.record = record

    def clear_atomic(self, action_id: str) -> None:
        if self.fail_clear:
            raise OSError("clear denied")
        if self.record is not None and self.record.action_id == action_id:
            self.record = None


class _FakeTransport:
    def __init__(self, outcome_kind: str = "accepted", reason: str = "") -> None:
        self.outcome_kind = outcome_kind
        self.reason = reason
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def send(self, permit: InputPermit, payload: Mapping[str, Any]) -> InputDispatchOutcome:
        self.calls.append((permit.action_id, dict(payload)))
        return InputDispatchOutcome(kind=self.outcome_kind, reason=self.reason, action_id=permit.action_id)  # type: ignore[arg-type]


class InputSafetyCoreTests(unittest.TestCase):
    def test_session_binder_refinement_and_mismatch(self) -> None:
        binder = SessionBinder(require_identity=False)
        partial = SessionIdentity(install_dir=r'"E:\Games\Gakumas\"')
        merged, _old_key, changed = binder.verify_and_bind(partial)
        self.assertTrue(changed)
        self.assertEqual(merged.session_key, "pid=0|start=|dir=e:/games/gakumas")

        full = SessionIdentity(pid=4242, start_time="2026-12-15T01:00:00Z", install_dir=r"E:\Games\Gakumas")
        self.assertTrue(full.refines(partial))
        merged2, old2, changed2 = binder.verify_and_bind(full)
        self.assertTrue(changed2)
        self.assertEqual(old2, partial.session_key)
        self.assertEqual(merged2.install_dir, "e:/games/gakumas")
        self.assertEqual(merged2.pid, 4242)

        wrong = SessionIdentity(pid=9999, start_time="2026-12-15T01:00:00Z", install_dir="e:/games/gakumas")
        with self.assertRaises(SessionBindingError):
            binder.verify_and_bind(wrong)

    def test_lease_registry_out_of_order_release_and_epochs(self) -> None:
        reg = LeaseRegistry()
        os_state = {"held": False}
        ok1, ep1 = reg.try_acquire("dir-a", "owner-1", lambda: _FakeOsLock(os_state))
        ok2, ep2 = reg.try_acquire("dir-a", "owner-1", lambda: _FakeOsLock(os_state))
        self.assertTrue(ok1 and ok2)
        self.assertEqual(ep1, ep2)
        self.assertTrue(os_state["held"])

        ok_other, _ = reg.try_acquire("dir-a", "owner-2", lambda: _FakeOsLock(os_state))
        self.assertFalse(ok_other)

        # Out-of-order release still keeps OS lock until depth drops to 0.
        self.assertIsNone(reg.release("dir-a", "owner-1"))
        self.assertTrue(os_state["held"])
        holder = reg.release("dir-a", "owner-1")
        self.assertIsNotNone(holder)
        holder.release()  # type: ignore[union-attr]
        self.assertFalse(os_state["held"])

        ok3, ep3 = reg.try_acquire("dir-a", "owner-2", lambda: _FakeOsLock(os_state))
        self.assertTrue(ok3)
        self.assertGreater(ep3, ep1)

    def test_single_use_permit_guard_and_stale_frame_checks(self) -> None:
        store = _FakePendingStore()
        now = [100.0]
        ctrl = InputSafetyController(store, require_guard_approval=True, clock=lambda: now[0])
        binding = Binding(installation="e:/games/gakumas", pid=100, process_start="s1", task_epoch=1, session_key="k1")
        ctrl.bind(binding)
        ctrl.record_observation("frame-1", frame_seq=10, frame_hash="h10")

        transport = _FakeTransport("accepted")

        unguarded = ctrl.issue_permit(InputIntent(kind="tap", guard_approved=False), {"x": 10, "y": 20})
        res_guard = ctrl.dispatch(unguarded, {"x": 10, "y": 20}, transport)
        self.assertEqual(res_guard.kind, "not_sent")
        self.assertEqual(res_guard.reason, "guard_not_approved")
        self.assertEqual(len(transport.calls), 0)

        p1 = ctrl.issue_permit(InputIntent(kind="tap", guard_approved=True), {"x": 10, "y": 20})
        res_tamper = ctrl.dispatch(p1, {"x": 99, "y": 20}, transport)
        self.assertEqual(res_tamper.kind, "not_sent")
        self.assertEqual(res_tamper.reason, "digest_mismatch")

        res_ok = ctrl.dispatch(p1, {"x": 10, "y": 20}, transport)
        self.assertEqual(res_ok.kind, "accepted")
        self.assertEqual(len(transport.calls), 1)
        self.assertIsNone(store.record)

        # Reusing the same permit is rejected with 0 transport calls.
        res_reuse = ctrl.dispatch(p1, {"x": 10, "y": 20}, transport)
        self.assertEqual(res_reuse.kind, "not_sent")
        self.assertEqual(res_reuse.reason, "permit_reused")
        self.assertEqual(len(transport.calls), 1)

        # Geometry invalidation blocks stale permits.
        p2 = ctrl.issue_permit(InputIntent(kind="tap", guard_approved=True), {"x": 10, "y": 20})
        ctrl.invalidate_observation()
        res_geom = ctrl.dispatch(p2, {"x": 10, "y": 20}, transport)
        self.assertEqual(res_geom.kind, "not_sent")
        self.assertEqual(res_geom.reason, "geometry_changed")

    def test_write_ahead_persist_failure_crash_corrupt_and_manual_recovery(self) -> None:
        store = _FakePendingStore()
        ctrl = InputSafetyController(store, clock=lambda: 10.0)
        b1 = Binding(installation="e:/games/gakumas", pid=100, process_start="s1", task_epoch=1, session_key="k1")
        ctrl.bind(b1)
        ctrl.record_observation("frame-1", frame_seq=1, frame_hash="h1")
        transport = _FakeTransport("unknown", reason="timeout")

        # 1. Persist failure rejects pre-send with 0 writes.
        store.fail_save = True
        p_fail = ctrl.issue_permit(InputIntent(kind="tap", guard_approved=True), {"x": 1, "y": 2})
        out_fail = ctrl.dispatch(p_fail, {"x": 1, "y": 2}, transport)
        self.assertEqual(out_fail.kind, "not_sent")
        self.assertTrue(out_fail.reason.startswith("persist_failed"))
        self.assertEqual(len(transport.calls), 0)

        # 2. Unknown outcome persists frozen record and blocks restart even on PID reuse.
        store.fail_save = False
        p_unk = ctrl.issue_permit(InputIntent(kind="type_text", guard_approved=True), {"text": "DeckA"})
        out_unk = ctrl.dispatch(p_unk, {"text": "DeckA"}, transport)
        self.assertEqual(out_unk.kind, "unknown")
        self.assertTrue(ctrl.is_frozen)
        self.assertIsNotNone(store.record)

        ctrl_restart = InputSafetyController(store, clock=lambda: 20.0)
        b_reused = Binding(installation="e:/games/gakumas", pid=100, process_start="s2", task_epoch=1, session_key="k2")
        ctrl_restart.bind(b_reused)
        ctrl_restart.record_observation("frame-2", frame_seq=2, frame_hash="h2")
        self.assertTrue(ctrl_restart.is_frozen)

        p_blocked = ctrl_restart.issue_permit(InputIntent(kind="tap", guard_approved=True), {"x": 5, "y": 5})
        out_blocked = ctrl_restart.dispatch(p_blocked, {"x": 5, "y": 5}, transport)
        self.assertEqual(out_blocked.kind, "not_sent")
        self.assertEqual(out_blocked.reason, "input_frozen")
        self.assertEqual(len(transport.calls), 1)

        # Wrong action_id or missing allow_instance_mismatch cannot clear freeze.
        bad_rec = ctrl_restart.confirm_recovery(
            b_reused, ManualRecoveryConfirmation(action_id="wrong", confirmed_by="player")
        )
        self.assertFalse(bad_rec.cleared)
        mismatch_rec = ctrl_restart.confirm_recovery(
            b_reused, ManualRecoveryConfirmation(action_id=p_unk.action_id, confirmed_by="player")
        )
        self.assertFalse(mismatch_rec.cleared)
        self.assertEqual(mismatch_rec.reason, "instance_identity_changed")

        ok_rec = ctrl_restart.confirm_recovery(
            b_reused,
            ManualRecoveryConfirmation(
                action_id=p_unk.action_id,
                confirmed_by="player",
                allow_instance_mismatch=True,
            ),
        )
        self.assertTrue(ok_rec.cleared)
        self.assertTrue(ok_rec.require_fresh_observation)
        self.assertEqual(ctrl_restart.state, "observe")

        # Dispatch blocked until fresh observation is recorded.
        p_need_obs = ctrl_restart.issue_permit(InputIntent(kind="tap", guard_approved=True), {"x": 5, "y": 5})
        out_need_obs = ctrl_restart.dispatch(p_need_obs, {"x": 5, "y": 5}, transport)
        self.assertEqual(out_need_obs.kind, "not_sent")
        self.assertEqual(out_need_obs.reason, "fresh_observation_required")

        # 3. Corrupt pending store fails closed and requires CORRUPT_PENDING_ACTION_ID.
        store.corrupt_error = "bad json"
        self.assertTrue(ctrl_restart.is_frozen)
        self.assertEqual(ctrl_restart.frozen_record.action_id, CORRUPT_PENDING_ACTION_ID)  # type: ignore[union-attr]
        store.corrupt_error = None
        self.assertEqual(
            compute_instance_ref("e:/games/gakumas"),
            b_reused.installation and store.load().status == "empty" and compute_instance_ref("e:/games/gakumas"),
        )


if __name__ == "__main__":
    unittest.main()
