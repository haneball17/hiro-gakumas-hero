"""Atomic JSON ledger store, SHA256 file helpers, and read-only M2 pending check (zero hiro imports)."""

from __future__ import annotations

import configparser
import hashlib
import json
import os
import tempfile
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from hiro_local_core import compute_instance_ref, normalize_scope_key

from .pending_store import FilePendingRecordStore, default_pending_dir

LEDGER_FILENAME = "dmm-install-ledger.json"


class ComponentStorePathError(ValueError):
    """Raised when a component target path or zip entry escapes its root directory."""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def copy_file_atomic(
    src: Path,
    dst: Path,
    *,
    expected_sha256: str | None = None,
) -> str:
    """Copy src to dst via same-directory temp file, fsync, optional SHA256 check, and os.replace."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dst.name}.", suffix=".hiro.part", dir=str(dst.parent))
    tmp_path = Path(tmp_name)
    h = hashlib.sha256()
    try:
        with os.fdopen(fd, "wb") as out_fh, src.open("rb") as in_fh:
            for chunk in iter(lambda: in_fh.read(1 << 20), b""):
                out_fh.write(chunk)
                h.update(chunk)
            out_fh.flush()
            os.fsync(out_fh.fileno())
        digest = h.hexdigest()
        if expected_sha256 and digest != expected_sha256:
            raise ValueError(f"sha256 mismatch for {dst.name}: got {digest}, want {expected_sha256}")
        os.replace(tmp_path, dst)
        return digest
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def safe_target_path(game_dir: Path, rel_path: str) -> Path:
    root = game_dir.resolve()
    target = (game_dir / rel_path).resolve()
    if root != target and root not in target.parents:
        raise ComponentStorePathError(f"目标路径越界：{rel_path!r}")
    return target


def safe_extract_zip(zip_path: Path, out_dir: Path) -> None:
    root = out_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            dest = (out_dir / info.filename).resolve()
            if root != dest and root not in dest.parents:
                raise ComponentStorePathError(f"压缩包内存在越界路径：{info.filename!r}")
        zf.extractall(out_dir)


def load_ini(path: Path) -> configparser.ConfigParser:
    cp = configparser.ConfigParser(interpolation=None)
    cp.optionxform = str  # type: ignore[assignment]
    if path.is_file():
        cp.read_string(path.read_text(encoding="utf-8-sig"))
    return cp


def write_ini_atomic(path: Path, cp: configparser.ConfigParser) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".hiro.part")
    with part.open("w", encoding="utf-8", newline="\n") as fh:
        cp.write(fh)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(part, path)


def split_cfg_key(full_key: str) -> tuple[str, str]:
    if "." in full_key:
        sec, opt = full_key.split(".", 1)
        return sec.strip(), opt.strip()
    return "GakuAutoTools", full_key.strip()


def resolve_pending_dir(explicit: Path | None = None) -> Path:
    return default_pending_dir(explicit)


def has_active_pending_input(pending_dir: Path | None, game_dir: str | Path) -> tuple[bool, str | None]:
    """Read-only check for active M2 pending/frozen/corrupt input records without modifying them."""
    resolved = resolve_pending_dir(pending_dir)
    if resolved is None:
        return False, None
    norm = normalize_scope_key(str(game_dir))
    store = FilePendingRecordStore(resolved, compute_instance_ref(norm))
    loaded = store.load()
    if loaded.status == "empty":
        return False, None
    if loaded.status == "corrupt":
        return True, f"corrupt:{loaded.error}"
    if loaded.record is not None:
        return True, f"{loaded.record.state}:{loaded.record.action_id}"
    return True, "unknown"


class JsonLedgerStore:
    """Atomic filesystem store for dmm-install-ledger.json."""

    def __init__(self, state_dir: Path, filename: str = LEDGER_FILENAME) -> None:
        self.state_dir = Path(state_dir)
        self.ledger_path = self.state_dir / filename

    def load_checked(self) -> tuple[dict[str, Any] | None, bool, str]:
        if not self.ledger_path.is_file():
            return None, False, ""
        try:
            data = json.loads(self.ledger_path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            return None, True, f"json_decode:{exc}"
        if not isinstance(data, dict):
            return None, True, "ledger_not_object"
        return data, False, ""

    def load(self) -> dict[str, Any] | None:
        if not self.ledger_path.is_file():
            return None
        return json.loads(self.ledger_path.read_text(encoding="utf-8"))

    def save_atomic(self, data: Mapping[str, Any]) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        encoded = json.dumps(dict(data), ensure_ascii=False, indent=2).encode("utf-8")
        fd, tmp_name = tempfile.mkstemp(prefix=".ledger-", suffix=".tmp", dir=str(self.state_dir))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(encoded)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, self.ledger_path)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise


def compute_disk_and_backup_state(
    game_dir: Path,
    ledger: Mapping[str, Any],
) -> tuple[dict[str, str | None], dict[str, str | None], dict[tuple[str, str, str], str | None]]:
    """Collect current disk hashes, backup hashes, and INI values for core rollback verification."""
    backup_dir = Path(str(ledger.get("backup_dir") or ""))
    disk_hashes: dict[str, str | None] = {}
    backup_hashes: dict[str, str | None] = {}
    disk_config_values: dict[tuple[str, str, str], str | None] = {}

    for entry in ledger.get("files") or ():
        rel = str(entry["rel_path"])
        dst = safe_target_path(game_dir, rel)
        disk_hashes[rel] = sha256_file(dst) if dst.is_file() else None
        if entry.get("existed_before"):
            bak_rel = str(entry.get("backup_rel") or "")
            bpath = backup_dir / bak_rel if bak_rel else None
            backup_hashes[rel] = sha256_file(bpath) if (bpath is not None and bpath.is_file()) else None

    for cfg_entry in ledger.get("configs") or ():
        rel_cfg = str(cfg_entry["rel_path"])
        cfg_dst = safe_target_path(game_dir, rel_cfg)
        if not cfg_dst.is_file():
            disk_hashes[rel_cfg] = None
            continue
        disk_hashes[rel_cfg] = sha256_file(cfg_dst)
        cp = load_ini(cfg_dst)
        for krec in cfg_entry.get("keys") or ():
            sec, opt = str(krec["section"]), str(krec["option"])
            disk_config_values[(rel_cfg, sec, opt)] = cp.get(sec, opt) if cp.has_option(sec, opt) else None

    return disk_hashes, backup_hashes, disk_config_values
