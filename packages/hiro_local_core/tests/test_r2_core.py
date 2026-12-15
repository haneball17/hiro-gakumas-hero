"""Standalone unit tests for hiro_local_core (zero hiro/external dependencies)."""

from __future__ import annotations

import unittest

from hiro_local_core import (
    ApprovedCombination,
    DecisionPoint,
    ProtocolRange,
    R2Sample,
    R2Selector,
    StatusV1,
    negotiate,
)


def _sample(dp: int = 1, sample_id: str | None = "s1", **overrides: object) -> R2Sample:
    point = DecisionPoint(binding_key="pid=42420|dir=synth", exam_id="r2:1", decision_id=dp, sample_id=sample_id)
    base: dict[str, object] = {
        "point": point,
        "source_kind": "runtime_model",
        "available": True,
        "exam_instance_id": "exam-0x1234",
        "state_seq": 10,
        "snapshot_seq": 10,
        "stable": True,
        "occluded": False,
        "modal_open": False,
        "action_reflected": True,
        "remaining_turns": 5,
        "hp": 17,
        "score": 0,
    }
    base.update(overrides)
    return R2Sample(**base)  # type: ignore[arg-type]


class HiroLocalCoreTests(unittest.TestCase):
    def test_protocol_negotiation_and_legacy_allowlist(self) -> None:
        approved = ApprovedCombination(
            combination_id="combo-m1",
            allowed_capabilities=frozenset({"present_capture", "r2_exam_direct"}),
            allowed_legacy_decoders=frozenset({"gaku_6fc355e"}),
        )
        v11 = StatusV1(
            protocol=(ProtocolRange(1, 0, 2),),
            version="0.3.0",
            capabilities=frozenset({"present_capture", "r2_exam_direct", "extra_future"}),
            readiness=True,
        )
        res = negotiate(v11, approved, frozenset({"r2_exam_direct"}))
        self.assertTrue(res.ready)
        self.assertEqual(res.negotiated_protocol, (1, 1))
        self.assertEqual(res.capabilities, frozenset({"present_capture", "r2_exam_direct"}))

        v20 = StatusV1(
            protocol=(ProtocolRange(2, 0, 0),),
            version="2.0.0",
            capabilities=frozenset({"r2_exam_direct"}),
            readiness=True,
        )
        bad_major = negotiate(v20, approved, frozenset({"r2_exam_direct"}))
        self.assertFalse(bad_major.ready)
        self.assertEqual(bad_major.reason, "protocol_major_mismatch")

        legacy_ok = StatusV1(
            protocol=(),
            version="0.2.0-r2",
            capabilities=frozenset({"r2_exam_direct"}),
            readiness=True,
            legacy_decoder_id="gaku_6fc355e",
        )
        self.assertTrue(negotiate(legacy_ok, approved, frozenset({"r2_exam_direct"})).ready)

        legacy_unknown = StatusV1(
            protocol=(),
            version="0.0.1-unknown",
            capabilities=frozenset({"r2_exam_direct"}),
            readiness=True,
            legacy_decoder_id="unknown_legacy",
        )
        bad_legacy = negotiate(legacy_unknown, approved, frozenset({"r2_exam_direct"}))
        self.assertFalse(bad_legacy.ready)
        self.assertEqual(bad_legacy.reason, "unapproved_legacy_protocol")

    def test_r2_selector_direct_fallback_recovery_and_zero_score(self) -> None:
        sel = R2Selector(binding_key="pid=42420|dir=synth", exam_id="r2:1", exam_label="r2")
        vision_calls = 0

        def read_vision() -> dict[str, int]:
            nonlocal vision_calls
            vision_calls += 1
            return {"remaining_turns": 4, "hp": 15, "score": 320}

        c1 = sel.select(_sample(1, "f1").point, _sample(1, "f1"), read_vision)
        self.assertEqual(c1.kind, "direct")
        assert c1.values is not None
        self.assertEqual(c1.values.to_dict(), {"remaining_turns": 5, "hp": 17, "score": 0})
        self.assertEqual(vision_calls, 0)

        sel.mark_action_sent()
        stale = _sample(2, "f2", snapshot_seq=11, state_seq=10, remaining_turns=4, hp=15, score=999)
        c2 = sel.select(stale.point, stale, read_vision)
        self.assertEqual(c2.kind, "vision")
        self.assertEqual(c2.reason, "stale_snapshot_after_action")
        self.assertEqual(vision_calls, 1)

        recovered = _sample(3, "f3", snapshot_seq=12, state_seq=11, remaining_turns=3, hp=12, score=500)
        c3 = sel.select(recovered.point, recovered, read_vision)
        self.assertEqual(c3.kind, "direct")
        assert c3.values is not None
        self.assertEqual(c3.values.score, 500)
        self.assertEqual(vision_calls, 1)

    def test_same_sample_id_is_idempotent_with_zero_double_count(self) -> None:
        sel = R2Selector(binding_key="pid=42420|dir=synth", exam_id="r2:1", exam_label="r2")
        vision_calls = 0

        def read_vision() -> dict[str, int]:
            nonlocal vision_calls
            vision_calls += 1
            return {"remaining_turns": 4, "hp": 15, "score": 320}

        s_bad = _sample(1, "same-frame", score=None)
        first = sel.select(s_bad.point, s_bad, read_vision)
        second = sel.select(s_bad.point, s_bad, read_vision)
        self.assertEqual(first.kind, "vision")
        self.assertTrue(second.from_cache)
        self.assertEqual(vision_calls, 1)
        self.assertEqual(sel.summary()["vision_count"], 1)

    def test_strict_identity_stop_and_incomplete_vision_hold(self) -> None:
        sel = R2Selector(
            binding_key="pid=42420|dir=synth",
            exam_id="r2:1",
            exam_label="r2",
            strict_identity_stop=True,
        )
        wrong_sess = R2Sample(
            point=DecisionPoint(binding_key="pid=99999|dir=synth", exam_id="r2:1", decision_id=1, sample_id="s1"),
            source_kind="runtime_model",
            available=True,
            exam_instance_id="exam-0x1234",
            state_seq=10,
        )
        stopped = sel.select(wrong_sess.point, wrong_sess, lambda: {"remaining_turns": 4, "hp": 15, "score": 320})
        self.assertEqual(stopped.kind, "stop")
        self.assertEqual(stopped.reason, "session_mismatch")

        missing_score = _sample(2, "s2", score=None)
        held = sel.select(missing_score.point, missing_score, lambda: {"remaining_turns": 4, "hp": 15})
        self.assertEqual(held.kind, "hold")
        self.assertEqual(held.reason, "missing_or_invalid_field:score")


if __name__ == "__main__":
    unittest.main()
