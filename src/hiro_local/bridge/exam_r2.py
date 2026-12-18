"""Thin host bridge connecting Hiro exam frames/providers to hiro_local_core.R2Selector."""

from __future__ import annotations

import contextlib
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from hiro_local.gaku_client.r2 import decode_r2_ui_snapshot
from hiro_local_core.contracts import DecisionPoint, R2Choice, R2Sample
from hiro_local_core.r2 import R2Selector

_RETRYABLE_R2_REASONS = ("snapshot_unstable", "stale_snapshot_after_action")


@dataclass(frozen=True)
class HostFrameAdapter:
    """Isolates upstream host Frame attribute renames from hiro_local_core."""

    remaining_attr: str = "remaining"
    hp_attr: str = "hp"
    score_attr: str = "score"

    def read_vision_fallback(self, frame: Any, fields: Mapping[str, Any]) -> dict[str, Any]:
        out = dict(fields)
        if out.get("remaining_turns") is None:
            out["remaining_turns"] = getattr(frame, self.remaining_attr, None)
        if out.get("hp") is None:
            out["hp"] = getattr(frame, self.hp_attr, None)
        if out.get("score") is None:
            out["score"] = getattr(frame, self.score_attr, None)
        return out

    def project_direct(self, frame: Any, choice: R2Choice) -> None:
        if choice.values is None:
            return
        with contextlib.suppress(Exception):
            setattr(frame, self.remaining_attr, choice.values.remaining_turns)
            setattr(frame, self.hp_attr, choice.values.hp)
            setattr(frame, self.score_attr, choice.values.score)


class R2ExamBridge:
    """Single-exam R2 bridge ensuring one snapshot fetch and one atomic choice per frame."""

    def __init__(
        self,
        *,
        selector: R2Selector,
        frame_adapter: HostFrameAdapter | None = None,
    ) -> None:
        self.selector = selector
        self.frame_adapter = frame_adapter or HostFrameAdapter()
        self._decision_point = 0
        self._frame_cache: dict[int, dict[str, Any]] = {}

    def _sample_id(self, frame: Any, decision_id: int) -> str:
        explicit = getattr(frame, "sample_id", None) or getattr(frame, "frame_id", None)
        if explicit:
            return str(explicit)
        return f"frame:{id(frame)}:dp:{decision_id}"

    def _decode_or_reuse(
        self,
        raw_or_sample: Any,
        *,
        point: DecisionPoint,
        declared_capabilities: frozenset[str] | None,
    ) -> R2Sample | None:
        if isinstance(raw_or_sample, R2Sample):
            return raw_or_sample
        if isinstance(raw_or_sample, dict):
            return decode_r2_ui_snapshot(
                raw_or_sample,
                point=point,
                declared_capabilities=declared_capabilities,
                allow_legacy_ui_texts=bool(self.selector.dual_compare),
            )
        return None

    def prepare_frame(
        self,
        frame: Any,
        *,
        fetch_raw: Callable[[int], Any],
        declared_capabilities: frozenset[str] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        fault_hook: Callable[[R2Sample | None, int, bool], R2Sample | None] | None = None,
        allow_retry: bool = True,
    ) -> dict[str, Any]:
        """Fetch, validate, and cache one R2 candidate for frame before host progress/memory checks."""
        cached = self._frame_cache.get(id(frame))
        if cached is not None and cached.get("frame_ref") is frame:
            return cached

        dp = self._decision_point + 1
        point = DecisionPoint(
            binding_key=self.selector.binding_key,
            exam_id=self.selector.exam_id,
            decision_id=dp,
            sample_id=self._sample_id(frame, dp),
        )

        def _once() -> tuple[R2Sample | None, bool, str | None]:
            raw = fetch_raw(dp)
            sample = self._decode_or_reuse(raw, point=point, declared_capabilities=declared_capabilities)
            _, raw_reason = self.selector.can_use_direct(point, sample)
            if fault_hook is not None:
                sample = fault_hook(sample, dp, raw_reason is None)
            use_direct, pre_reason = self.selector.can_use_direct(point, sample)
            return sample, use_direct, pre_reason

        sample, use_direct_only, pre_reason = _once()
        if allow_retry and not self.selector.dual_compare and pre_reason in _RETRYABLE_R2_REASONS:
            for _ in range(2):
                sleep_fn(0.2)
                retry_sample, retry_ok, retry_reason = _once()
                sample = retry_sample
                use_direct_only = retry_ok
                pre_reason = retry_reason
                if retry_ok or retry_reason not in _RETRYABLE_R2_REASONS:
                    break

        prepared = {
            "frame_ref": frame,
            "observer": self.selector,
            "point": point,
            "decision_point": dp,
            "sample": sample,
            "use_direct_only": use_direct_only,
            "pre_reason": pre_reason,
        }
        if use_direct_only and sample is not None and sample.remaining_turns is not None and sample.hp is not None:
            with contextlib.suppress(Exception):
                setattr(frame, self.frame_adapter.remaining_attr, sample.remaining_turns)
                setattr(frame, self.frame_adapter.hp_attr, sample.hp)
        self._frame_cache[id(frame)] = prepared
        return prepared

    def resolve_frame(
        self,
        frame: Any,
        *,
        fetch_raw: Callable[[int], Any],
        declared_capabilities: frozenset[str] | None,
        read_vision_fields: Callable[[bool], Mapping[str, Any]],
        fault_hook: Callable[[R2Sample | None, int, bool], R2Sample | None] | None = None,
    ) -> tuple[R2Choice, R2Sample | None]:
        """Resolve atomic R2 source for frame, reusing prepare_frame's sample with zero duplicate fetch."""
        prepared = self.prepare_frame(
            frame,
            fetch_raw=fetch_raw,
            declared_capabilities=declared_capabilities,
            fault_hook=fault_hook,
        )
        point: DecisionPoint = prepared["point"]
        sample: R2Sample | None = prepared["sample"]
        use_direct_only = bool(prepared["use_direct_only"])
        self._decision_point = max(self._decision_point, point.decision_id)

        choice = self.selector.select(
            point,
            sample,
            lambda: self.frame_adapter.read_vision_fallback(frame, read_vision_fields(use_direct_only)),
        )
        if choice.kind == "direct":
            self.frame_adapter.project_direct(frame, choice)
        return choice, sample

    def mark_action_sent(self) -> None:
        self._frame_cache.clear()
        self.selector.mark_action_sent()
