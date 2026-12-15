"""Immutable contracts and protocol negotiation for hiro_local_core."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal, Protocol, runtime_checkable

CORE_SCHEMA_VERSION = "1.0"


@dataclass(frozen=True)
class ProtocolRange:
    """Inclusive minor-version range for a single protocol major version."""

    major: int
    min_minor: int
    max_minor: int

    def __post_init__(self) -> None:
        if (
            isinstance(self.major, bool)
            or isinstance(self.min_minor, bool)
            or isinstance(self.max_minor, bool)
            or self.major < 0
            or self.min_minor < 0
            or self.max_minor < self.min_minor
        ):
            raise ValueError(f"Invalid ProtocolRange: {self!r}")


SUPPORTED_PROTOCOLS: tuple[ProtocolRange, ...] = (ProtocolRange(major=1, min_minor=0, max_minor=1),)


@dataclass(frozen=True)
class StatusV1:
    """Normalized plugin status snapshot used for protocol and capability negotiation."""

    protocol: tuple[ProtocolRange, ...]
    version: str
    capabilities: frozenset[str]
    readiness: bool
    instance_evidence: str | None = None
    legacy_decoder_id: str | None = None


@dataclass(frozen=True)
class ApprovedCombination:
    """Pinned combination allowlist for approved capabilities and legacy decoders."""

    combination_id: str
    allowed_capabilities: frozenset[str]
    allowed_legacy_decoders: frozenset[str] = frozenset()


@dataclass(frozen=True)
class NegotiationResult:
    """Outcome of protocol and capability negotiation."""

    ready: bool
    negotiated_protocol: tuple[int, int] | None
    capabilities: frozenset[str]
    reason: str | None = None
    is_legacy: bool = False


def negotiate(
    status: StatusV1,
    approved: ApprovedCombination,
    required: frozenset[str],
    *,
    supported: tuple[ProtocolRange, ...] = SUPPORTED_PROTOCOLS,
) -> NegotiationResult:
    """Negotiate protocol version and permitted capabilities between core and plugin status."""
    if not status.readiness:
        return NegotiationResult(
            ready=False,
            negotiated_protocol=None,
            capabilities=frozenset(),
            reason="not_ready",
        )

    is_legacy = False
    chosen_proto: tuple[int, int] | None = None
    if not status.protocol:
        if not status.legacy_decoder_id or status.legacy_decoder_id not in approved.allowed_legacy_decoders:
            return NegotiationResult(
                ready=False,
                negotiated_protocol=None,
                capabilities=frozenset(),
                reason="unapproved_legacy_protocol",
            )
        is_legacy = True
    else:
        candidates: list[tuple[int, int]] = []
        for s_rng in supported:
            for p_rng in status.protocol:
                if s_rng.major != p_rng.major:
                    continue
                hi = min(s_rng.max_minor, p_rng.max_minor)
                lo = max(s_rng.min_minor, p_rng.min_minor)
                if hi >= lo:
                    candidates.append((s_rng.major, hi))
        if not candidates:
            return NegotiationResult(
                ready=False,
                negotiated_protocol=None,
                capabilities=frozenset(),
                reason="protocol_major_mismatch",
            )
        chosen_proto = max(candidates)

    avail = status.capabilities & approved.allowed_capabilities
    missing = required - avail
    if missing:
        return NegotiationResult(
            ready=False,
            negotiated_protocol=chosen_proto,
            capabilities=avail,
            reason=f"missing_capabilities:{','.join(sorted(missing))}",
            is_legacy=is_legacy,
        )

    return NegotiationResult(
        ready=True,
        negotiated_protocol=chosen_proto,
        capabilities=avail,
        reason=None,
        is_legacy=is_legacy,
    )


@dataclass(frozen=True)
class Binding:
    """Verified local process/installation session binding."""

    installation: str
    pid: int | None = None
    process_start: str | None = None
    task_epoch: int = 0
    session_key: str = ""


@dataclass(frozen=True)
class DecisionPoint:
    """Correlation key linking one host frame/decision point with one snapshot sample."""

    binding_key: str
    exam_id: str
    decision_id: int
    sample_id: str | None = None


def _require_nonneg_int(val: int, name: str) -> int:
    if isinstance(val, bool) or not isinstance(val, int) or val < 0:
        raise ValueError(f"{name} must be a non-negative int, got {val!r}")
    return val


@dataclass(frozen=True)
class R2Values:
    """Validated atomic R2 triple (remaining_turns, hp, score)."""

    remaining_turns: int
    hp: int
    score: int

    def __post_init__(self) -> None:
        _require_nonneg_int(self.remaining_turns, "remaining_turns")
        _require_nonneg_int(self.hp, "hp")
        _require_nonneg_int(self.score, "score")

    def to_dict(self) -> dict[str, int]:
        return {
            "remaining_turns": self.remaining_turns,
            "hp": self.hp,
            "score": self.score,
        }


@dataclass(frozen=True)
class R2Sample:
    """Normalized R2 snapshot candidate decoded from external protocol payloads."""

    point: DecisionPoint
    source_kind: str
    available: bool
    exam_instance_id: str | None = None
    state_seq: int | None = None
    snapshot_seq: int | None = None
    stable: bool | None = True
    occluded: bool | None = False
    modal_open: bool = False
    action_reflected: bool | None = True
    remaining_turns: int | None = None
    hp: int | None = None
    score: int | None = None

    def raw_values(self) -> dict[str, int | None]:
        return {
            "remaining_turns": self.remaining_turns,
            "hp": self.hp,
            "score": self.score,
        }


ChoiceKind = Literal["direct", "vision", "hold", "stop"]


@dataclass(frozen=True)
class DualCompareDiff:
    """Diff record emitted when dual-compare mode logs direct vs vision values."""

    decision_id: int
    direct_values: dict[str, int | None] | None
    vision_values: dict[str, int | None]
    diffs: dict[str, tuple[int | None, int | None]]
    fallback_reason: str | None
    snapshot_seq: int | None
    effective_source: str


@dataclass(frozen=True)
class R2Choice:
    """Atomic source-selection decision for one R2 decision point."""

    kind: ChoiceKind
    values: R2Values | None
    raw_values: dict[str, int | None]
    reason: str | None = None
    point: DecisionPoint | None = None
    compare_diff: DualCompareDiff | None = None
    from_cache: bool = False


PENDING_RECORD_SCHEMA_VERSION = 1
CORRUPT_PENDING_ACTION_ID = "corrupt-pending-record"

InputKind = Literal["tap", "swipe", "type_text", "backspace"]
OutcomeKind = Literal["accepted", "not_sent", "rejected", "unknown"]
SafetyState = Literal["blocked", "ready", "pending", "observe", "frozen"]


def compute_input_digest(kind: str, payload: Mapping[str, Any]) -> str:
    """Compute a deterministic SHA-256 digest of an input kind and payload without storing raw text."""
    canonical = ";".join(f"{k}={payload[k]!r}" for k in sorted(payload))
    raw = f"{kind}|{canonical}".encode()
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True)
class InputIntent:
    """Semantic intent for an automated input action, evaluated before device dispatch."""

    kind: InputKind
    guard_approved: bool
    policy_revision: str = "v1"
    description: str = ""


@dataclass(frozen=True)
class InputPermit:
    """Single-use input permit bound to session, task epoch, input digest, frame, and geometry."""

    binding: Binding
    action_id: str
    intent: InputIntent
    input_digest: str
    frame_id: str | None
    geometry_epoch: int
    expiry: float | None
    policy_revision: str


@dataclass(frozen=True)
class InputDispatchOutcome:
    """Classified outcome of dispatching an input permit."""

    kind: OutcomeKind
    reason: str = ""
    action_id: str = ""
    http_status: int | None = None
    payload: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class PendingActionRecord:
    """Minimal, secret-free persisted record for write-ahead pending and frozen input actions."""

    schema_version: int
    action_id: str
    kind: str
    state: Literal["pending", "frozen"]
    instance_ref: str
    pid: int | None
    process_start: str | None
    task_epoch: int
    geometry_epoch: int
    input_digest: str
    pre_frame_seq: int | None
    pre_frame_hash: str | None
    reason: str
    sent_at: float


@dataclass(frozen=True)
class PendingLoadResult:
    """Result of loading persisted pending action state."""

    status: Literal["empty", "record", "corrupt"]
    record: PendingActionRecord | None = None
    error: str = ""


@dataclass(frozen=True)
class ManualRecoveryConfirmation:
    """Explicit human confirmation required to clear a frozen/pending action."""

    action_id: str
    confirmed_by: str
    confirmed: bool = True
    allow_instance_mismatch: bool = False


@dataclass(frozen=True)
class RecoveryOutcome:
    """Outcome of attempting manual recovery on a frozen session."""

    cleared: bool
    require_fresh_observation: bool
    reason: str = ""


@runtime_checkable
class PendingStorePort(Protocol):
    """Port for atomic persistence of PendingActionRecord."""

    def load(self) -> PendingLoadResult: ...

    def save_atomic(self, record: PendingActionRecord) -> None: ...

    def clear_atomic(self, action_id: str) -> None: ...


@runtime_checkable
class OsLockPort(Protocol):
    """Port for an underlying OS-level exclusive lock handle."""

    def try_acquire(self) -> bool: ...

    def release(self) -> None: ...


@runtime_checkable
class InputTransportPort(Protocol):
    """Port for sending a single permitted input request without retries."""

    def send(self, permit: InputPermit, payload: Mapping[str, Any]) -> InputDispatchOutcome: ...
