"""Pure-Python deterministic reentrant lease registry."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from .contracts import OsLockPort


@dataclass
class _LeaseSlot:
    owner_token: str
    depth: int
    holder_lock: OsLockPort
    task_epoch: int


class LeaseRegistry:
    """Manages per-scope reentrant ownership, task epochs, and underlying OS lock lifecycles."""

    def __init__(self) -> None:
        self._slots: dict[str, _LeaseSlot] = {}
        self._epochs: dict[str, int] = {}

    def try_acquire(
        self,
        scope_key: str,
        owner_token: str,
        lock_factory: Callable[[], OsLockPort],
    ) -> tuple[bool, int]:
        """Attempt non-blocking lease acquisition; returns (acquired, task_epoch)."""
        slot = self._slots.get(scope_key)
        if slot is not None:
            if slot.owner_token == owner_token:
                slot.depth += 1
                return True, slot.task_epoch
            return False, 0

        os_lock = lock_factory()
        if not os_lock.try_acquire():
            return False, 0

        next_epoch = self._epochs.get(scope_key, 0) + 1
        self._epochs[scope_key] = next_epoch
        self._slots[scope_key] = _LeaseSlot(
            owner_token=owner_token,
            depth=1,
            holder_lock=os_lock,
            task_epoch=next_epoch,
        )
        return True, next_epoch

    def release(self, scope_key: str, owner_token: str) -> OsLockPort | None:
        """Release one depth for owner_token; returns holder_lock to release when depth drops to 0."""
        slot = self._slots.get(scope_key)
        if slot is None or slot.owner_token != owner_token:
            return None
        if slot.depth > 1:
            slot.depth -= 1
            return None
        self._slots.pop(scope_key, None)
        return slot.holder_lock

    def active_owner(self, scope_key: str) -> str | None:
        slot = self._slots.get(scope_key)
        return slot.owner_token if slot is not None else None

    def active_epoch(self, scope_key: str) -> int:
        slot = self._slots.get(scope_key)
        if slot is not None:
            return slot.task_epoch
        return self._epochs.get(scope_key, 0)

    def is_held_by(self, scope_key: str, owner_token: str) -> bool:
        slot = self._slots.get(scope_key)
        return slot is not None and slot.owner_token == owner_token

    def clear(self) -> None:
        self._slots.clear()
        self._epochs.clear()
