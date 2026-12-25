"""Atomic JSON ledger store, SHA256 file helpers, and read-only M2 pending check (zero hiro imports)."""

from __future__ import annotations

import configparser
import hashlib
import json
import os
import re
import stat
import struct
import tempfile
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hiro_local_core import compute_instance_ref, normalize_scope_key

from .pending_store import FilePendingRecordStore, default_pending_dir

LEDGER_FILENAME = "dmm-install-ledger.json"
PE_MACHINE_AMD64 = 0x8664
_WIN_REPARSE_ATTR = 0x0400
_INI_SECTION_RE = re.compile(r"^\s*\[([^\[\]]+)\]\s*$")
_INI_KEY_RE = re.compile(r"^(\s*)([^=:#;\r\n]+?)(\s*[=:]\s*)(.*)$")


class ComponentStorePathError(ValueError):
    """Raised when a component target path or zip entry escapes its root directory."""


class IniFormatError(ValueError):
    """Raised when an INI file is malformed or contains case-insensitive duplicate sections/keys."""


def is_pe_x64(path: Path) -> bool:
    """Return True iff path points to a valid Windows PE32/PE32+ file targeting AMD64 (0x8664)."""
    try:
        with path.open("rb") as fh:
            dos = fh.read(64)
            if len(dos) < 64 or dos[:2] != b"MZ":
                return False
            pe_offset = struct.unpack_from("<I", dos, 0x3C)[0]
            if pe_offset < 64:
                return False
            fh.seek(pe_offset)
            pe_header = fh.read(6)
            if len(pe_header) < 6 or pe_header[:4] != b"PE\x00\x00":
                return False
            machine = struct.unpack_from("<H", pe_header, 4)[0]
            return machine == PE_MACHINE_AMD64
    except OSError:
        return False


def has_reparse_point_or_symlink(path: Path, *, stop_at: Path | None = None) -> bool:
    """Detect symlinks or Windows reparse points (junctions) along path up to stop_at."""
    stop_resolved = os.path.normcase(os.path.abspath(str(stop_at))) if stop_at is not None else None
    cur = Path(os.path.abspath(str(path)))
    while True:
        try:
            st = os.lstat(cur)
        except OSError:
            pass
        else:
            if stat.S_ISLNK(st.st_mode):
                return True
            if int(getattr(st, "st_file_attributes", 0)) & _WIN_REPARSE_ATTR:
                return True
        if stop_resolved is not None and os.path.normcase(str(cur)) == stop_resolved:
            break
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    return False


@dataclass
class _IniLine:
    kind: str  # "blank" | "comment" | "section" | "entry"
    raw: str
    section: str = ""
    key: str = ""
    value: str = ""
    prefix: str = ""
    sep: str = ""


@dataclass
class IniDocument:
    """Line-preserving INI representation that keeps BOM, comments, line endings, and unknown sections."""

    has_bom: bool
    newline: str
    lines: list[_IniLine]
    _sections: dict[str, str]
    _entries: dict[tuple[str, str], _IniLine]

    def has_option(self, section: str, option: str) -> bool:
        return (section.lower(), option.lower()) in self._entries

    def get(self, section: str, option: str) -> str | None:
        line = self._entries.get((section.lower(), option.lower()))
        return line.value if line is not None else None

    def values_map(self, keys: Sequence[tuple[str, str]] | None = None) -> dict[tuple[str, str], str]:
        if keys is None:
            return {(line.section, line.key): line.value for line in self._entries.values()}
        out: dict[tuple[str, str], str] = {}
        for sec, opt in keys:
            val = self.get(sec, opt)
            if val is not None:
                out[(sec, opt)] = val
        return out

    def set(self, section: str, option: str, value: str) -> bool:
        sec_k = section.lower()
        opt_k = option.lower()
        val_str = str(value)
        if "\n" in val_str or "\r" in val_str:
            raise IniFormatError(f"INI 值不允许包含换行：{section}.{option}")
        existing = self._entries.get((sec_k, opt_k))
        if existing is not None:
            if existing.value == val_str:
                return False
            existing.value = val_str
            existing.raw = f"{existing.prefix}{existing.key}{existing.sep}{val_str}"
            return True

        new_line = _IniLine(
            kind="entry",
            raw=f"{option} = {val_str}",
            section=self._sections.get(sec_k, section),
            key=option,
            value=val_str,
            prefix="",
            sep=" = ",
        )
        if sec_k in self._sections:
            insert_at = len(self.lines)
            for idx, ln in enumerate(self.lines):
                if ln.kind == "section" and ln.section.lower() == sec_k:
                    insert_at = idx + 1
                    while insert_at < len(self.lines) and self.lines[insert_at].kind != "section":
                        insert_at += 1
                    # Place before trailing blank lines of this section
                    while insert_at > idx + 1 and self.lines[insert_at - 1].kind == "blank":
                        insert_at -= 1
                    break
            self.lines.insert(insert_at, new_line)
        else:
            if self.lines and self.lines[-1].kind != "blank":
                self.lines.append(_IniLine(kind="blank", raw=""))
            self._sections[sec_k] = section
            self.lines.append(_IniLine(kind="section", raw=f"[{section}]", section=section))
            self.lines.append(new_line)
        self._entries[(sec_k, opt_k)] = new_line
        return True

    def remove(self, section: str, option: str) -> bool:
        sec_k = section.lower()
        opt_k = option.lower()
        existing = self._entries.pop((sec_k, opt_k), None)
        if existing is None:
            return False
        self.lines.remove(existing)
        # Drop section header only if no entries and no comments remain inside it
        sec_idx: int | None = None
        for idx, ln in enumerate(self.lines):
            if ln.kind == "section" and ln.section.lower() == sec_k:
                sec_idx = idx
                break
        if sec_idx is not None:
            end_idx = sec_idx + 1
            has_content = False
            while end_idx < len(self.lines) and self.lines[end_idx].kind != "section":
                if self.lines[end_idx].kind in ("entry", "comment"):
                    has_content = True
                end_idx += 1
            if not has_content:
                del self.lines[sec_idx:end_idx]
                self._sections.pop(sec_k, None)
        return True

    def to_bytes(self) -> bytes:
        body = self.newline.join(ln.raw for ln in self.lines)
        if self.lines:
            body += self.newline
        prefix = "\ufeff" if self.has_bom else ""
        return (prefix + body).encode("utf-8")


def parse_ini_bytes(data: bytes) -> IniDocument:
    """Parse INI raw bytes preserving BOM/comments/line endings; reject malformed lines & case-insensitive duplicates."""
    has_bom = data.startswith(b"\xef\xbb\xbf")
    raw_text = (data[3:] if has_bom else data).decode("utf-8")
    newline = "\r\n" if "\r\n" in raw_text else "\n"
    physical = raw_text.splitlines()
    lines: list[_IniLine] = []
    sections: dict[str, str] = {}
    entries: dict[tuple[str, str], _IniLine] = {}
    cur_section = ""

    for line_no, raw in enumerate(physical, start=1):
        stripped = raw.strip()
        if not stripped:
            lines.append(_IniLine(kind="blank", raw=raw))
            continue
        if stripped.startswith((";", "#")):
            lines.append(_IniLine(kind="comment", raw=raw, section=cur_section))
            continue
        msec = _INI_SECTION_RE.match(raw)
        if msec is not None:
            sec_name = msec.group(1).strip()
            if not sec_name:
                raise IniFormatError(f"INI 第 {line_no} 行节名为空")
            sec_k = sec_name.lower()
            if sec_k in sections:
                raise IniFormatError(f"INI 存在大小写重复节：[{sec_name}]（第 {line_no} 行）")
            sections[sec_k] = sec_name
            cur_section = sec_name
            lines.append(_IniLine(kind="section", raw=raw, section=sec_name))
            continue
        if not cur_section:
            raise IniFormatError(f"INI 第 {line_no} 行存在节外内容：{raw!r}")
        mk = _INI_KEY_RE.match(raw)
        if mk is None:
            raise IniFormatError(f"INI 第 {line_no} 行格式非法：{raw!r}")
        prefix, key, sep, val = mk.group(1), mk.group(2), mk.group(3), mk.group(4)
        key_clean = key.strip()
        ck = (cur_section.lower(), key_clean.lower())
        if ck in entries:
            raise IniFormatError(f"INI 存在大小写重复键：[{cur_section}] {key_clean}（第 {line_no} 行）")
        entry = _IniLine(
            kind="entry",
            raw=raw,
            section=cur_section,
            key=key_clean,
            value=val,
            prefix=prefix,
            sep=sep,
        )
        entries[ck] = entry
        lines.append(entry)

    return IniDocument(has_bom=has_bom, newline=newline, lines=lines, _sections=sections, _entries=entries)


def read_ini_document(path: Path) -> IniDocument:
    """Read an INI file into an IniDocument (empty UTF-8 document if missing)."""
    if not path.is_file():
        return IniDocument(has_bom=False, newline="\n", lines=[], _sections={}, _entries={})
    return parse_ini_bytes(path.read_bytes())


def _write_bytes_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".hiro.part")
    try:
        with part.open("wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(part, path)
    except Exception:
        if part.exists():
            part.unlink(missing_ok=True)
        raise


def update_ini_keys_atomic(path: Path, updates: Mapping[tuple[str, str], str]) -> bool:
    """Update INI keys preserving BOM, comments, unknown sections, and user hotkeys; return True if bytes changed."""
    orig_bytes = path.read_bytes() if path.is_file() else None
    doc = parse_ini_bytes(orig_bytes) if orig_bytes is not None else read_ini_document(path)
    changed = False
    for (sec, opt), val in updates.items():
        if doc.set(sec, opt, str(val)):
            changed = True
    if orig_bytes is not None and not changed:
        return False
    new_bytes = doc.to_bytes()
    if orig_bytes is not None and new_bytes == orig_bytes:
        return False
    _write_bytes_atomic(path, new_bytes)
    return True


def restore_ini_keys_atomic(path: Path, key_records: Sequence[Mapping[str, Any]]) -> bool:
    """Restore only managed INI keys recorded in the ledger without clobbering external edits or comments."""
    if not path.is_file():
        return False
    orig_bytes = path.read_bytes()
    doc = parse_ini_bytes(orig_bytes)
    changed = False
    for krec in key_records:
        sec, opt = str(krec["section"]), str(krec["option"])
        if krec.get("existed_before"):
            if doc.set(sec, opt, str(krec["before_value"])):
                changed = True
        elif doc.remove(sec, opt):
            changed = True
    if not changed:
        return False
    new_bytes = doc.to_bytes()
    if new_bytes == orig_bytes:
        return False
    _write_bytes_atomic(path, new_bytes)
    return True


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
        try:
            doc = read_ini_document(cfg_dst)
        except IniFormatError as exc:
            raise IniFormatError(f"{rel_cfg}: {exc}") from exc
        for krec in cfg_entry.get("keys") or ():
            sec, opt = str(krec["section"]), str(krec["option"])
            disk_config_values[(rel_cfg, sec, opt)] = doc.get(sec, opt)

    return disk_hashes, backup_hashes, disk_config_values
