"""Pure R2 exam state validation and atomic source selection."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any

from .contracts import DecisionPoint, DualCompareDiff, R2Choice, R2Sample, R2Values

R2_FIELDS = ("remaining_turns", "hp", "score")
TRUSTED_R2_SOURCE_KINDS = frozenset({"runtime_model", "committed_state"})
IDENTITY_STOP_REASONS = frozenset(
    {"session_mismatch", "exam_instance_mismatch", "exam_mismatch", "process_identity_mismatch"}
)


def is_hif_r2(exam_label: str | None) -> bool:
    """Return True when exam_label refers to H.I.F finals R2 (e.g. 'r2' or 'r2#2')."""
    if not exam_label:
        return False
    return str(exam_label).split("#", 1)[0].strip().lower() == "r2"


def valid_r2_field(name: str, value: Any) -> bool:
    # Mirrors hiro.brain.state.REMAINING_MAX. Runtime integer fields use signed Int32.
    limit = 28 if name == "remaining_turns" else 2**31 - 1
    return type(value) is int and 0 <= value <= limit


def validate_r2_sample(
    sample: R2Sample | None,
    *,
    binding_key: str,
    exam_id: str,
    exam_label: str,
    expected_decision_id: int,
    bound_exam_instance_id: str | None = None,
    requires_seq_advance: bool = False,
    last_committed_state_seq: int | None = None,
) -> str | None:
    """Validate an R2Sample for atomic direct adoption; return None if valid, else fallback reason."""
    if not is_hif_r2(exam_label):
        return f"non_r2_exam:{exam_label}"
    if sample is None:
        return "snapshot_unavailable"
    if sample.point.binding_key != binding_key:
        return "session_mismatch"
    if sample.point.exam_id != exam_id:
        return "exam_mismatch"
    if sample.point.decision_id != expected_decision_id:
        return "decision_point_mismatch"
    if sample.source_kind not in TRUSTED_R2_SOURCE_KINDS:
        return f"untrusted_source:{sample.source_kind}"
    if not sample.available:
        return "exam_state_unavailable"
    if not sample.exam_instance_id:
        return "missing_exam_instance_id"
    if bound_exam_instance_id and sample.exam_instance_id != bound_exam_instance_id:
        return "exam_instance_mismatch"
    if sample.occluded is None or not isinstance(sample.occluded, bool):
        return "missing_or_invalid_occluded"
    if sample.occluded or sample.modal_open:
        return "popup_occluded"
    if sample.stable is None or not isinstance(sample.stable, bool):
        return "missing_or_invalid_stable"
    if not sample.stable:
        return "snapshot_unstable"
    if sample.action_reflected is None or not isinstance(sample.action_reflected, bool):
        return "missing_or_invalid_action_reflected"
    if not sample.action_reflected:
        return "action_not_reflected"
    if sample.state_seq is None:
        return "missing_state_seq"
    if isinstance(sample.state_seq, bool) or not isinstance(sample.state_seq, int) or sample.state_seq <= 0:
        return "invalid_state_seq"
    if last_committed_state_seq is not None:
        if requires_seq_advance and sample.state_seq <= last_committed_state_seq:
            return "stale_snapshot_after_action"
        if sample.state_seq < last_committed_state_seq:
            return "stale_state_seq"

    vals = sample.raw_values()
    for field_name in R2_FIELDS:
        if not valid_r2_field(field_name, vals[field_name]):
            return f"missing_or_invalid_field:{field_name}"
    return None


def _extract_vision_triple(raw: Mapping[str, Any]) -> tuple[dict[str, int | None], R2Values | None, list[str]]:
    triple: dict[str, int | None] = {}
    parsed: dict[str, int] = {}
    missing: list[str] = []
    for k in R2_FIELDS:
        v = raw.get(k)
        if valid_r2_field(k, v):
            triple[k] = v
            parsed[k] = v
        else:
            triple[k] = None
            missing.append(k)
    if missing:
        return triple, None, missing
    return (
        triple,
        R2Values(
            remaining_turns=parsed["remaining_turns"],
            hp=parsed["hp"],
            score=parsed["score"],
        ),
        [],
    )


class R2Selector:
    """Stateful single-exam R2 source selector with atomic fallback and per-sample idempotency."""

    def __init__(
        self,
        *,
        binding_key: str,
        exam_id: str,
        exam_label: str = "r2",
        dual_compare: bool = False,
        strict_identity_stop: bool = True,
    ) -> None:
        self.binding_key = binding_key
        self.exam_id = exam_id
        self.exam_label = exam_label
        self.dual_compare = bool(dual_compare)
        self.strict_identity_stop = bool(strict_identity_stop)
        self.last_committed_seq: int | None = None
        self.last_committed_state_seq: int | None = None
        self.bound_exam_instance_id: str | None = None
        self.requires_seq_advance = False
        self.compare_log: list[DualCompareDiff] = []
        self.source_counts: dict[str, int] = {"direct": 0, "vision": 0}
        self.fallback_counts: dict[str, int] = {}
        self.last_choice: R2Choice | None = None
        self._decided: dict[tuple[int, str], R2Choice] = {}
        self._decided_samples: dict[str, R2Choice] = {}

    def _cache_key(self, point: DecisionPoint) -> tuple[int, str] | None:
        if point.sample_id is None:
            return None
        return (point.decision_id, point.sample_id)

    def _get_cached(self, point: DecisionPoint) -> R2Choice | None:
        key = self._cache_key(point)
        if key is not None and key in self._decided:
            return replace(self._decided[key], from_cache=True)
        if point.sample_id is not None and point.sample_id in self._decided_samples:
            return replace(self._decided_samples[point.sample_id], from_cache=True)
        return None

    def _record_choice(
        self,
        choice: R2Choice,
        *,
        cache_key: tuple[int, str] | None,
        sample_id: str | None = None,
    ) -> R2Choice:
        if choice.kind == "direct":
            self.source_counts["direct"] = self.source_counts.get("direct", 0) + 1
        elif choice.kind in ("vision", "hold"):
            self.source_counts["vision"] = self.source_counts.get("vision", 0) + 1
            if choice.reason:
                self.fallback_counts[choice.reason] = self.fallback_counts.get(choice.reason, 0) + 1
        elif choice.kind == "stop" and choice.reason:
            self.fallback_counts[choice.reason] = self.fallback_counts.get(choice.reason, 0) + 1
        self.last_choice = choice
        if cache_key is not None:
            self._decided[cache_key] = choice
        if sample_id is not None:
            self._decided_samples[sample_id] = choice
        return choice

    def _commit_snapshot(self, sample: R2Sample) -> None:
        self.last_committed_seq = sample.snapshot_seq
        self.last_committed_state_seq = sample.state_seq
        if sample.exam_instance_id:
            self.bound_exam_instance_id = sample.exam_instance_id
        self.requires_seq_advance = False

    def mark_action_sent(self) -> None:
        """Require state_seq to advance on the next direct snapshot after an action."""
        self._decided.clear()
        self._decided_samples.clear()
        if self.last_committed_state_seq is not None:
            self.requires_seq_advance = True

    def validate(self, point: DecisionPoint, sample: R2Sample | None) -> str | None:
        return validate_r2_sample(
            sample,
            binding_key=self.binding_key,
            exam_id=self.exam_id,
            exam_label=self.exam_label,
            expected_decision_id=point.decision_id,
            bound_exam_instance_id=self.bound_exam_instance_id,
            requires_seq_advance=self.requires_seq_advance,
            last_committed_state_seq=self.last_committed_state_seq,
        )

    def can_use_direct(self, point: DecisionPoint, sample: R2Sample | None) -> tuple[bool, str | None]:
        """Read-only check whether direct values can be adopted without vision fallback."""
        reason = self.validate(point, sample)
        if self.dual_compare:
            return False, reason
        return reason is None, reason

    def try_direct_only(self, point: DecisionPoint, sample: R2Sample | None) -> tuple[R2Choice | None, str | None]:
        """Attempt direct-only resolution; caches and skips vision when valid."""
        cached = self._get_cached(point)
        if cached is not None:
            if cached.kind == "direct":
                return cached, None
            return None, cached.reason

        if self.dual_compare:
            return None, None
        reason = self.validate(point, sample)
        if reason is None and sample is not None:
            self._commit_snapshot(sample)
            vals = R2Values(
                remaining_turns=int(sample.remaining_turns),  # type: ignore[arg-type]
                hp=int(sample.hp),  # type: ignore[arg-type]
                score=int(sample.score),  # type: ignore[arg-type]
            )
            choice = R2Choice(
                kind="direct",
                values=vals,
                raw_values=sample.raw_values(),
                reason=None,
                point=point,
            )
            key = self._cache_key(point)
            return self._record_choice(choice, cache_key=key, sample_id=point.sample_id), None
        return None, reason

    def select(
        self,
        point: DecisionPoint,
        sample: R2Sample | None,
        read_vision_once: Callable[[], Mapping[str, Any]],
    ) -> R2Choice:
        """Select one complete R2 source for (decision_id, sample_id), invoking read_vision_once at most once."""
        cached = self._get_cached(point)
        if cached is not None:
            return cached
        key = self._cache_key(point)

        fallback_reason = self.validate(point, sample)
        if self.strict_identity_stop and fallback_reason in IDENTITY_STOP_REASONS:
            stop_choice = R2Choice(
                kind="stop",
                values=None,
                raw_values=dict.fromkeys(R2_FIELDS),
                reason=fallback_reason,
                point=point,
            )
            return self._record_choice(stop_choice, cache_key=key, sample_id=point.sample_id)

        if fallback_reason is None and sample is not None:
            self._commit_snapshot(sample)
            direct_raw = sample.raw_values()
            direct_vals = R2Values(
                remaining_turns=int(sample.remaining_turns),  # type: ignore[arg-type]
                hp=int(sample.hp),  # type: ignore[arg-type]
                score=int(sample.score),  # type: ignore[arg-type]
            )
            if not self.dual_compare:
                choice = R2Choice(
                    kind="direct",
                    values=direct_vals,
                    raw_values=direct_raw,
                    reason=None,
                    point=point,
                )
                return self._record_choice(choice, cache_key=key, sample_id=point.sample_id)
        else:
            direct_raw = sample.raw_values() if sample is not None else None

        vision_map = read_vision_once()
        vision_raw, vision_vals, missing = _extract_vision_triple(vision_map)

        if self.dual_compare:
            diffs: dict[str, tuple[int | None, int | None]] = {}
            if direct_raw is not None:
                for k in R2_FIELDS:
                    if direct_raw[k] != vision_raw[k]:
                        diffs[k] = (direct_raw[k], vision_raw[k])
            diff_rec = DualCompareDiff(
                decision_id=point.decision_id,
                direct_values=direct_raw,
                vision_values=vision_raw,
                diffs=diffs,
                fallback_reason=fallback_reason,
                snapshot_seq=sample.snapshot_seq if sample else None,
                effective_source="vision",
            )
            self.compare_log.append(diff_rec)
            choice = R2Choice(
                kind="vision" if vision_vals is not None else "hold",
                values=vision_vals,
                raw_values=vision_raw,
                reason=fallback_reason
                if vision_vals is not None
                else (fallback_reason or f"r2_vision_incomplete:{','.join(missing)}"),
                point=point,
                compare_diff=diff_rec,
            )
            return self._record_choice(choice, cache_key=key, sample_id=point.sample_id)

        if vision_vals is None:
            hold_choice = R2Choice(
                kind="hold",
                values=None,
                raw_values=vision_raw,
                reason=fallback_reason or f"r2_vision_incomplete:{','.join(missing)}",
                point=point,
            )
            return self._record_choice(hold_choice, cache_key=key, sample_id=point.sample_id)

        vision_choice = R2Choice(
            kind="vision",
            values=vision_vals,
            raw_values=vision_raw,
            reason=fallback_reason,
            point=point,
        )
        return self._record_choice(vision_choice, cache_key=key, sample_id=point.sample_id)

    def summary(self) -> dict[str, Any]:
        return {
            "exam_id": self.exam_id,
            "exam_label": self.exam_label,
            "dual_compare": self.dual_compare,
            "direct_count": self.source_counts.get("direct", 0),
            "vision_count": self.source_counts.get("vision", 0),
            "fallback_reasons": dict(self.fallback_counts),
            "dual_compare_records": len(self.compare_log),
        }
