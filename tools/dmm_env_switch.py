#!/usr/bin/env python3
"""Safe, repeatable DMM game environment switcher (localify <-> GakuAutoTools).

Guards:
- Refuses to modify DLLs while gakumas.exe is running.
- Refuses to overwrite unknown version.dll / GakuAutoTools.dll hashes.
- Preserves gakumas-local configuration and translation cache untouched.
- Verifies SHA256 before and after swap; rolls back automatically on error.
- Records active_mode and previous_mode for one-step rollback.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def is_gakumas_running() -> tuple[bool, list[int]]:
    if os.name != "nt":
        return False, []
    try:
        out = subprocess.check_output(
            ["tasklist", "/FI", "IMAGENAME eq gakumas.exe", "/FO", "CSV", "/NH"],
            text=True,
            encoding="utf-8",
            errors="replace",
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        # Fail closed if we cannot inspect process table.
        return True, []
    pids: list[int] = []
    for line in out.splitlines():
        line = line.strip()
        if not line or line.startswith("INFO:"):
            continue
        parts = [p.strip('"') for p in line.split('","')]
        if parts and parts[0].lower() == "gakumas.exe":
            try:
                pids.append(int(parts[1]))
            except (IndexError, ValueError):
                pids.append(-1)
    return bool(pids), pids


def is_port_listening(port: int = 17170, host: str = "127.0.0.1", timeout: float = 0.3) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _atomic_copy_verify(src: Path, dst: Path, expected_sha256: str) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dst.name}.", suffix=".tmp", dir=str(dst.parent))
    tmp_path = Path(tmp_name)
    try:
        os.close(fd)
        shutil.copy2(src, tmp_path)
        got = sha256_file(tmp_path)
        if got != expected_sha256.lower():
            raise RuntimeError(f"Staging hash mismatch for {dst.name}: got {got}, want {expected_sha256}")
        os.replace(tmp_path, dst)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
    final_sha = sha256_file(dst)
    if final_sha != expected_sha256.lower():
        raise RuntimeError(f"Post-swap hash mismatch for {dst.name}: got {final_sha}, want {expected_sha256}")


def load_config(config_path: Path) -> dict[str, Any]:
    return json.loads(config_path.read_text(encoding="utf-8"))


def save_config(config_path: Path, data: dict[str, Any]) -> None:
    tmp = config_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, config_path)


def inspect_status(
    cfg: dict[str, Any],
    *,
    running_check: Callable[[], tuple[bool, list[int]]] = is_gakumas_running,
    port_check: Callable[[int], bool] = is_port_listening,
) -> dict[str, Any]:
    game_dir = Path(cfg["game_dir"])
    ver_dll = game_dir / "version.dll"
    plugin_dll = game_dir / "GakuLoader" / "plugins" / "GakuAutoTools.dll"

    localify_sha = cfg["localify"]["version_dll_sha256"].lower()
    gaku_loader_sha = cfg["gaku"]["version_dll_sha256"].lower()
    gaku_plugin_sha = cfg["gaku"]["plugin_dll_sha256"].lower()
    known_plugins = {s.lower() for s in cfg["gaku"].get("known_plugin_sha256s", [])}
    known_plugins.add(gaku_plugin_sha)

    ver_sha = sha256_file(ver_dll) if ver_dll.is_file() else None
    plugin_sha = sha256_file(plugin_dll) if plugin_dll.is_file() else None

    if ver_sha is None:
        mode = "missing"
    elif ver_sha == localify_sha:
        mode = "localify"
    elif ver_sha == gaku_loader_sha:
        mode = "gaku"
    else:
        mode = "unknown"

    running, pids = running_check()
    port = int(cfg.get("port", 17170))
    return {
        "game_dir": str(game_dir),
        "mode": mode,
        "recorded_active_mode": cfg.get("active_mode"),
        "recorded_previous_mode": cfg.get("previous_mode"),
        "version_dll_sha256": ver_sha,
        "plugin_dll_sha256": plugin_sha,
        "plugin_matches_target": plugin_sha == gaku_plugin_sha,
        "plugin_known": plugin_sha in known_plugins if plugin_sha else False,
        "gakumas_running": running,
        "gakumas_pids": pids,
        "port_17170_listening": port_check(port),
    }


def switch_mode(
    cfg: dict[str, Any],
    config_path: Path,
    target_mode: str,
    *,
    running_check: Callable[[], tuple[bool, list[int]]] = is_gakumas_running,
    port_check: Callable[[int], bool] = is_port_listening,
) -> dict[str, Any]:
    if target_mode not in ("localify", "gaku"):
        raise ValueError(f"Unsupported mode: {target_mode}")

    st = inspect_status(cfg, running_check=running_check, port_check=port_check)
    if st["gakumas_running"]:
        raise RuntimeError(f"Refusing to switch while gakumas.exe is running (pids={st['gakumas_pids']})")
    if st["mode"] == "unknown":
        raise RuntimeError(f"Refusing to overwrite unknown version.dll sha256={st['version_dll_sha256']}")
    if st["plugin_dll_sha256"] and not st["plugin_known"]:
        raise RuntimeError(
            f"Refusing to overwrite unknown GakuAutoTools.dll sha256={st['plugin_dll_sha256']}"
        )

    game_dir = Path(cfg["game_dir"])
    ver_dll = game_dir / "version.dll"
    plugin_dll = game_dir / "GakuLoader" / "plugins" / "GakuAutoTools.dll"

    localify_src = Path(cfg["localify"]["version_dll_path"])
    localify_sha = cfg["localify"]["version_dll_sha256"].lower()
    gaku_loader_src = Path(cfg["gaku"]["version_dll_path"])
    gaku_loader_sha = cfg["gaku"]["version_dll_sha256"].lower()
    gaku_plugin_src = Path(cfg["gaku"]["plugin_dll_path"])
    gaku_plugin_sha = cfg["gaku"]["plugin_dll_sha256"].lower()

    # Validate source files before mutating anything.
    if target_mode == "localify":
        if not localify_src.is_file() or sha256_file(localify_src) != localify_sha:
            raise RuntimeError("localify backup DLL missing or hash mismatch")
    else:
        if not gaku_loader_src.is_file() or sha256_file(gaku_loader_src) != gaku_loader_sha:
            raise RuntimeError("GakuLoader backup DLL missing or hash mismatch")
        if not gaku_plugin_src.is_file() or sha256_file(gaku_plugin_src) != gaku_plugin_sha:
            raise RuntimeError("GakuAutoTools plugin DLL missing or hash mismatch")

    prev_mode = st["mode"]
    with tempfile.TemporaryDirectory(prefix="dmm-switch-rb-") as rb_dir:
        rb = Path(rb_dir)
        rb_ver = rb / "version.dll"
        rb_plugin = rb / "GakuAutoTools.dll"
        had_ver = ver_dll.is_file()
        had_plugin = plugin_dll.is_file()
        if had_ver:
            shutil.copy2(ver_dll, rb_ver)
        if had_plugin:
            shutil.copy2(plugin_dll, rb_plugin)

        try:
            if target_mode == "localify":
                _atomic_copy_verify(localify_src, ver_dll, localify_sha)
            else:
                _atomic_copy_verify(gaku_plugin_src, plugin_dll, gaku_plugin_sha)
                _atomic_copy_verify(gaku_loader_src, ver_dll, gaku_loader_sha)
        except Exception as exc:
            # Automatic rollback
            if had_ver and rb_ver.is_file():
                os.replace(rb_ver, ver_dll)
            if had_plugin and rb_plugin.is_file():
                os.replace(rb_plugin, plugin_dll)
            raise RuntimeError(f"Switch failed and rolled back cleanly: {exc}") from exc

    cfg["previous_mode"] = prev_mode
    cfg["active_mode"] = target_mode
    save_config(config_path, cfg)
    return inspect_status(cfg, running_check=running_check, port_check=port_check)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Safe DMM game environment switcher")
    parser.add_argument(
        "--config",
        type=Path,
        default=Path(r"D:\code\adr3-v2\dmm-env-config.json"),
        help="Path to switcher JSON config",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="Inspect current mode and safety state (read-only)")
    sw = sub.add_parser("switch", help="Switch to localify or gaku mode")
    sw.add_argument("mode", choices=["localify", "gaku"])
    sub.add_parser("rollback", help="Restore previous valid mode")
    args = parser.parse_args(argv)

    cfg = load_config(args.config)
    if args.cmd == "status":
        print(json.dumps(inspect_status(cfg), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "switch":
        res = switch_mode(cfg, args.config, args.mode)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "rollback":
        prev = cfg.get("previous_mode")
        if prev not in ("localify", "gaku"):
            print(f"No valid previous_mode recorded (got {prev!r})", file=sys.stderr)
            return 2
        res = switch_mode(cfg, args.config, prev)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
