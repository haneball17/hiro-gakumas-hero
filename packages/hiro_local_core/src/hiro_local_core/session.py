"""Pure-Python session identity binding, monotone refinement, and instance reference hashing."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from .contracts import Binding

_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")


def normalize_scope_key(raw: str) -> str:
    """Normalize an installation directory or scope key using pure string operations."""
    cleaned = raw.strip().strip('"').strip("'")
    if not cleaned:
        return ""
    cleaned = cleaned.replace("\\", "/")
    while "//" in cleaned and not cleaned.startswith("//"):
        cleaned = cleaned.replace("//", "/")
    if len(cleaned) > 1 and cleaned.endswith("/") and not (len(cleaned) == 3 and cleaned[1] == ":"):
        cleaned = cleaned.rstrip("/")
    if _WIN_DRIVE_RE.match(cleaned) or cleaned.startswith("//"):
        cleaned = cleaned.lower()
    return cleaned


def compute_instance_ref(scope_key: str) -> str:
    """Compute an anonymous local instance reference from a normalized scope key."""
    norm = normalize_scope_key(scope_key)
    digest = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]
    return f"inst={digest}"


@dataclass(frozen=True)
class SessionIdentity:
    """Process and installation ownership identity bound to a local game session."""

    pid: int | None = None
    start_time: str | None = None
    install_dir: str = ""

    @property
    def session_key(self) -> str:
        norm = normalize_scope_key(self.install_dir)
        return f"pid={self.pid or 0}|start={self.start_time or ''}|dir={norm}"

    def is_bound(self) -> bool:
        return self.pid is not None and self.pid > 0

    def matches(self, other: SessionIdentity) -> bool:
        """Return True iff other belongs to the same bound game instance (partial fields may be missing)."""
        if self.pid is not None and other.pid is not None and self.pid != other.pid:
            return False
        if self.start_time and other.start_time and self.start_time != other.start_time:
            return False
        self_dir = normalize_scope_key(self.install_dir)
        other_dir = normalize_scope_key(other.install_dir)
        return not (self_dir and other_dir and self_dir != other_dir)

    def refines(self, other: SessionIdentity) -> bool:
        """Return True iff self preserves all fields of other and strictly adds at least one missing field."""
        if self.session_key == other.session_key or not self.matches(other):
            return False
        if other.pid is not None and self.pid is None:
            return False
        if other.start_time and not self.start_time:
            return False
        return not (normalize_scope_key(other.install_dir) and not normalize_scope_key(self.install_dir))

    def merge(self, other: SessionIdentity) -> SessionIdentity:
        """Monotonically fill missing identity fields from a matching observed identity."""
        return SessionIdentity(
            pid=self.pid if self.pid is not None else other.pid,
            start_time=self.start_time or other.start_time,
            install_dir=normalize_scope_key(self.install_dir) or normalize_scope_key(other.install_dir),
        )


def parse_session_key_identity(key: str) -> SessionIdentity | None:
    """Parse a serialized `pid=...|start=...|dir=...` session key back into SessionIdentity."""
    if not key.startswith("pid="):
        return None
    parts = key.split("|", 2)
    if len(parts) != 3 or not parts[1].startswith("start=") or not parts[2].startswith("dir="):
        return None
    raw_pid = parts[0][4:].strip()
    pid: int | None = None
    if raw_pid:
        try:
            parsed = int(raw_pid)
            if parsed > 0:
                pid = parsed
        except ValueError:
            return None
    start_time = parts[1][6:] or None
    install_dir = parts[2][4:]
    return SessionIdentity(pid=pid, start_time=start_time, install_dir=install_dir)


class SessionBindingError(Exception):
    """Raised when session ownership cannot be verified or switches unexpectedly."""

    def __init__(self, message: str, *, expected: str = "", observed: str = "") -> None:
        super().__init__(message)
        self.expected = expected
        self.observed = observed


class SessionBinder:
    """Manages monotone session identity binding and task epoch tracking."""

    def __init__(
        self,
        *,
        expected_identity: SessionIdentity | None = None,
        require_identity: bool = False,
        initial_epoch: int = 1,
    ) -> None:
        self.bound: SessionIdentity | None = expected_identity
        self.require_identity = require_identity
        self.task_epoch = max(1, int(initial_epoch))

    def verify_and_bind(self, observed: SessionIdentity) -> tuple[SessionIdentity, str, bool]:
        """Verify observed identity against bound identity; return (merged, old_key, changed)."""
        if self.require_identity and not observed.is_bound():
            raise SessionBindingError(
                "Session identity is missing required pid",
                expected=self.bound.session_key if self.bound else "",
                observed=observed.session_key,
            )
        if self.bound is None:
            self.bound = observed
            return observed, observed.session_key, True
        old_key = self.bound.session_key
        if self.bound.is_bound() and not observed.is_bound():
            raise SessionBindingError(
                f"Bound session lost required pid: expected {old_key}, observed {observed.session_key}",
                expected=old_key,
                observed=observed.session_key,
            )
        if not self.bound.matches(observed):
            raise SessionBindingError(
                f"Session mismatch: expected {old_key}, observed {observed.session_key}",
                expected=old_key,
                observed=observed.session_key,
            )
        merged = self.bound.merge(observed)
        changed = merged.session_key != old_key
        self.bound = merged
        return merged, old_key, changed

    def bump_epoch(self) -> int:
        self.task_epoch += 1
        return self.task_epoch

    def to_binding(self, fallback_scope: str = "") -> Binding:
        ident = self.bound or SessionIdentity(install_dir=fallback_scope)
        scope = ident.install_dir or fallback_scope
        return Binding(
            installation=normalize_scope_key(scope),
            pid=ident.pid,
            process_start=ident.start_time,
            task_epoch=self.task_epoch,
            session_key=ident.session_key if self.bound is not None else normalize_scope_key(fallback_scope),
        )
