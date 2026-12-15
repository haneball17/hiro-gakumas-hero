"""Cross-process OS file lock and two-level reentrant DMM operation lease (zero hiro imports)."""

from __future__ import annotations

import hashlib
import os
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import ClassVar

from hiro_local_core import LeaseRegistry, OsLockPort, normalize_scope_key


class OsFileLock:
    """Non-blocking OS-level file lock interoperable with hiro.cli.lock.FileLock on byte 0."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.fd: int | None = None

    def try_acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            if sys.platform == "win32":
                import msvcrt

                os.lseek(fd, 0, 0)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.fd = fd
            return True
        except OSError:
            os.close(fd)
            return False

    def release(self) -> None:
        if self.fd is None:
            return
        try:
            if sys.platform == "win32":
                import msvcrt

                os.lseek(self.fd, 0, 0)
                msvcrt.locking(self.fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.fd, fcntl.LOCK_UN)
        finally:
            os.close(self.fd)
            self.fd = None


def lease_lock_path(install_dir: str | Path, lock_root: Path | None = None) -> Path:
    """Compute normalized cross-process lock file path for an installation directory."""
    norm = normalize_scope_key(str(install_dir))
    digest = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]
    root = lock_root or (Path(os.environ.get("HIRO_HOME") or (Path.home() / ".hiro")) / "locks")
    return root / f"dmm-op-{digest}.lock"


class FileOperationLease:
    """Two-level thread-safe, reentrant, cross-process DMM operation lease."""

    _LOCK: ClassVar[threading.Lock] = threading.Lock()
    _KEY_LOCKS: ClassVar[dict[str, threading.Lock]] = {}
    _REGISTRY: ClassVar[LeaseRegistry] = LeaseRegistry()

    @classmethod
    def _key_lock(cls, key: str) -> threading.Lock:
        with cls._LOCK:
            lock = cls._KEY_LOCKS.get(key)
            if lock is None:
                lock = threading.Lock()
                cls._KEY_LOCKS[key] = lock
            return lock

    def __init__(
        self,
        install_dir: str | Path,
        *,
        owner_token: str,
        lock_root: Path | None = None,
        lock_factory: Callable[[Path], OsLockPort] | None = None,
    ) -> None:
        self.install_dir = normalize_scope_key(str(install_dir))
        self.owner_token = owner_token
        self.lock_path = lease_lock_path(self.install_dir, lock_root=lock_root)
        self._lock_factory = lock_factory or (lambda p: OsFileLock(p))
        self._depth = 0
        self.task_epoch = 0

    @property
    def _acquired(self) -> bool:
        return self._depth > 0

    @property
    def is_held(self) -> bool:
        key = str(self.lock_path)
        with self._key_lock(key):
            return self._depth > 0 and self._REGISTRY.is_held_by(key, self.owner_token)

    def acquire(self, *, blocking: bool = False, timeout: float = 0.0) -> bool:
        key = str(self.lock_path)
        key_lock = self._key_lock(key)
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            with key_lock:
                ok, epoch = self._REGISTRY.try_acquire(
                    key,
                    self.owner_token,
                    lambda: self._lock_factory(self.lock_path),
                )
                if ok:
                    self._depth += 1
                    self.task_epoch = epoch
                    return True
                if not blocking or time.monotonic() >= deadline:
                    return False
            time.sleep(0.02)

    def release(self) -> None:
        if self._depth <= 0:
            return
        key = str(self.lock_path)
        key_lock = self._key_lock(key)
        holder_to_release: OsLockPort | None = None
        with key_lock:
            self._depth -= 1
            holder_to_release = self._REGISTRY.release(key, self.owner_token)
        if holder_to_release is not None:
            holder_to_release.release()
