"""Atomic write-ahead PendingActionRecord persistence (zero hiro imports)."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from hiro_local_core import (
    CORRUPT_PENDING_ACTION_ID,
    PENDING_RECORD_SCHEMA_VERSION,
    PendingActionRecord,
    PendingLoadResult,
    SessionIdentity,
    parse_session_key_identity,
)


def default_pending_dir(explicit: str | Path | None = None) -> Path:
    """Resolve the default durable pending-action directory (explicit -> HIRO_DMM_PENDING_DIR -> HIRO_HOME/dmm/pending)."""
    if explicit is not None and str(explicit).strip():
        return Path(explicit)
    env_dir = (os.environ.get("HIRO_DMM_PENDING_DIR") or "").strip()
    if env_dir:
        return Path(env_dir)
    hiro_home = (os.environ.get("HIRO_HOME") or "").strip()
    root = Path(hiro_home) if hiro_home else (Path.home() / ".hiro")
    return root / "dmm" / "pending"


def _fsync_dir(directory: Path) -> None:
    if os.name == "nt":
        return
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class FilePendingRecordStore:
    """Atomic file-backed PendingStorePort keyed by anonymous instance_ref."""

    def __init__(self, state_dir: Path, instance_ref: str) -> None:
        self.state_dir = Path(state_dir)
        self.instance_ref = instance_ref
        digest = hashlib.sha256(instance_ref.encode("utf-8")).hexdigest()[:16]
        self.path = self.state_dir / f"pending-{digest}.json"

    def load(self) -> PendingLoadResult:
        if not self.path.exists():
            return PendingLoadResult(status="empty")
        try:
            raw = self.path.read_text(encoding="utf-8")
            data = json.loads(raw)
        except Exception as exc:  # noqa: BLE001
            return PendingLoadResult(status="corrupt", error=f"json_decode:{exc}")

        if not isinstance(data, dict):
            return PendingLoadResult(status="corrupt", error="not_an_object")
        if data.get("schema_version") != PENDING_RECORD_SCHEMA_VERSION:
            return PendingLoadResult(status="corrupt", error=f"unsupported_schema:{data.get('schema_version')!r}")

        required = ("action_id", "kind", "state", "instance_ref", "task_epoch", "geometry_epoch", "input_digest")
        for key in required:
            if key not in data:
                return PendingLoadResult(status="corrupt", error=f"missing_field:{key}")

        state = data.get("state")
        if state not in ("pending", "frozen"):
            return PendingLoadResult(status="corrupt", error=f"invalid_state:{state!r}")

        action_id = str(data["action_id"]).strip()
        kind = str(data["kind"]).strip()
        if not action_id or not kind:
            return PendingLoadResult(status="corrupt", error="empty_action_or_kind")

        try:
            pid_raw = data.get("pid")
            pid = int(pid_raw) if pid_raw is not None else None
            proc_start_raw = data.get("process_start")
            proc_start = str(proc_start_raw) if proc_start_raw is not None else None
            pre_seq_raw = data.get("pre_frame_seq")
            pre_seq = int(pre_seq_raw) if pre_seq_raw is not None else None
            pre_hash_raw = data.get("pre_frame_hash")
            pre_hash = str(pre_hash_raw) if pre_hash_raw is not None else None
            rec = PendingActionRecord(
                schema_version=PENDING_RECORD_SCHEMA_VERSION,
                action_id=action_id,
                kind=kind,
                state=state,
                instance_ref=str(data["instance_ref"]),
                pid=pid,
                process_start=proc_start,
                task_epoch=int(data["task_epoch"]),
                geometry_epoch=int(data["geometry_epoch"]),
                input_digest=str(data["input_digest"]),
                pre_frame_seq=pre_seq,
                pre_frame_hash=pre_hash,
                reason=str(data.get("reason") or ""),
                sent_at=float(data.get("sent_at") or 0.0),
            )
        except (TypeError, ValueError) as exc:
            return PendingLoadResult(status="corrupt", error=f"field_type:{exc}")
        return PendingLoadResult(status="record", record=rec)

    def save_atomic(self, record: PendingActionRecord) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        payload: dict[str, Any] = {
            "schema_version": record.schema_version,
            "action_id": record.action_id,
            "kind": record.kind,
            "state": record.state,
            "instance_ref": record.instance_ref,
            "pid": record.pid,
            "process_start": record.process_start,
            "task_epoch": record.task_epoch,
            "geometry_epoch": record.geometry_epoch,
            "input_digest": record.input_digest,
            "pre_frame_seq": record.pre_frame_seq,
            "pre_frame_hash": record.pre_frame_hash,
            "reason": record.reason,
            "sent_at": record.sent_at,
        }
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")
        fd, tmp_name = tempfile.mkstemp(prefix=".pending-", suffix=".tmp", dir=str(self.state_dir))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(encoded)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, self.path)
            _fsync_dir(self.state_dir)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise

    def clear_atomic(self, action_id: str) -> None:
        loaded = self.load()
        if loaded.status == "empty":
            return
        if loaded.status == "corrupt" and action_id != CORRUPT_PENDING_ACTION_ID:
            return
        if loaded.status == "record" and loaded.record is not None and loaded.record.action_id != action_id:
            return
        if self.path.exists():
            self.path.unlink()
            _fsync_dir(self.state_dir)

    def rebind_scope(self, new_instance_ref: str) -> None:
        """当占位 scope 发现真实游戏安装目录时，将未决或损坏记录原子归并到真实 instance_ref 文件。"""
        if not new_instance_ref or new_instance_ref == self.instance_ref:
            return
        digest = hashlib.sha256(new_instance_ref.encode("utf-8")).hexdigest()[:16]
        new_path = self.state_dir / f"pending-{digest}.json"
        old_path = self.path

        if new_path != old_path and old_path.exists():
            if new_path.exists():
                old_path.unlink(missing_ok=True)
                _fsync_dir(self.state_dir)
            else:
                self.state_dir.mkdir(parents=True, exist_ok=True)
                raw_bytes = old_path.read_bytes()
                out_bytes = raw_bytes
                try:
                    loaded = self.load()
                    if loaded.status == "record" and loaded.record is not None:
                        data = json.loads(raw_bytes.decode("utf-8"))
                        if isinstance(data, dict):
                            data["instance_ref"] = new_instance_ref
                            out_bytes = json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")
                except Exception:  # noqa: BLE001
                    out_bytes = raw_bytes
                fd, tmp_name = tempfile.mkstemp(prefix=".pending-", suffix=".tmp", dir=str(self.state_dir))
                tmp_path = Path(tmp_name)
                try:
                    with os.fdopen(fd, "wb") as fh:
                        fh.write(out_bytes)
                        fh.flush()
                        os.fsync(fh.fileno())
                    os.replace(tmp_path, new_path)
                    _fsync_dir(self.state_dir)
                except Exception:
                    if tmp_path.exists():
                        tmp_path.unlink(missing_ok=True)
                    raise
                old_path.unlink(missing_ok=True)
                _fsync_dir(self.state_dir)

        self.instance_ref = new_instance_ref
        self.path = new_path


class InMemoryPendingRecordStore:
    """In-process PendingStorePort keyed by session_key with identity-refinement migration."""

    def __init__(
        self,
        backing: dict[str, PendingActionRecord],
        get_identity: Any,
        get_session_key: Any,
    ) -> None:
        self._backing = backing
        self._get_identity = get_identity
        self._get_session_key = get_session_key

    def matching_keys(self) -> list[str]:
        keys: list[str] = []
        current_key = self._get_session_key()
        if current_key in self._backing:
            keys.append(current_key)
        ident: SessionIdentity | None = self._get_identity()
        if ident is not None:
            for key in self._backing:
                if key in keys:
                    continue
                entry_id = parse_session_key_identity(key)
                if entry_id is not None and ident.matches(entry_id):
                    keys.append(key)
        return keys

    def migrate_identity(self, old_key: str, new_identity: SessionIdentity) -> None:
        new_key = new_identity.session_key
        if old_key != new_key:
            rec = self._backing.pop(old_key, None)
            if rec is not None and new_key not in self._backing:
                self._backing[new_key] = rec
        for key in list(self._backing):
            if key == new_key:
                continue
            entry_id = parse_session_key_identity(key)
            if entry_id is not None and new_identity.refines(entry_id):
                rec = self._backing.pop(key)
                if new_key not in self._backing:
                    self._backing[new_key] = rec

    def load(self) -> PendingLoadResult:
        keys = self.matching_keys()
        if not keys:
            return PendingLoadResult(status="empty")
        return PendingLoadResult(status="record", record=self._backing[keys[0]])

    def save_atomic(self, record: PendingActionRecord) -> None:
        self._backing[self._get_session_key()] = record

    def clear_atomic(self, action_id: str) -> None:
        del action_id
        for key in self.matching_keys():
            self._backing.pop(key, None)
        self._backing.pop(self._get_session_key(), None)
