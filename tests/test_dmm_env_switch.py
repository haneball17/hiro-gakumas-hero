from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

SPEC_PATH = Path(__file__).resolve().parents[1] / "tools" / "dmm_env_switch.py"
SPEC = importlib.util.spec_from_file_location("dmm_env_switch", SPEC_PATH)
assert SPEC and SPEC.loader
sw = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sw)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _setup_fake_env(root: Path):
    game = root / "game"
    (game / "GakuLoader" / "plugins").mkdir(parents=True)
    (game / "gakumas-local").mkdir(parents=True)
    (game / "gakumas-local" / "config.json").write_text('{"keep":true}', encoding="utf-8")
    loc_b, loader_b, old_p, new_p = b"LOCALIFY", b"GAKULOADER", b"OLDPLUG", b"NEWPLUG"
    (game / "version.dll").write_bytes(loc_b)
    (game / "GakuLoader" / "plugins" / "GakuAutoTools.dll").write_bytes(old_p)
    bk = root / "bk"
    bk.mkdir()
    (bk / "loc.dll").write_bytes(loc_b)
    (bk / "ldr.dll").write_bytes(loader_b)
    (bk / "new.dll").write_bytes(new_p)
    cfg = {
        "game_dir": str(game),
        "port": 17170,
        "active_mode": "localify",
        "previous_mode": None,
        "localify": {"version_dll_path": str(bk / "loc.dll"), "version_dll_sha256": _sha(loc_b)},
        "gaku": {
            "version_dll_path": str(bk / "ldr.dll"),
            "version_dll_sha256": _sha(loader_b),
            "plugin_dll_path": str(bk / "new.dll"),
            "plugin_dll_sha256": _sha(new_p),
            "known_plugin_sha256s": [_sha(old_p), _sha(new_p)],
        },
    }
    cfg_path = root / "cfg.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    return game, cfg, cfg_path


def test_switch_refuses_running_and_unknown_hashes(tmp_path: Path) -> None:
    game, cfg, cfg_path = _setup_fake_env(tmp_path)
    with pytest.raises(RuntimeError, match="running"):
        sw.switch_mode(cfg, cfg_path, "gaku", running_check=lambda: (True, [999]), port_check=lambda p: False)
    (game / "version.dll").write_bytes(b"UNKNOWN")
    with pytest.raises(RuntimeError, match=r"unknown version\.dll"):
        sw.switch_mode(cfg, cfg_path, "gaku", running_check=lambda: (False, []), port_check=lambda p: False)


def test_switch_roundtrip_and_preserves_localify_config(tmp_path: Path) -> None:
    game, cfg, cfg_path = _setup_fake_env(tmp_path)
    st = sw.switch_mode(cfg, cfg_path, "gaku", running_check=lambda: (False, []), port_check=lambda p: False)
    assert st["mode"] == "gaku"
    assert st["plugin_matches_target"] is True
    assert st["recorded_previous_mode"] == "localify"
    st_back = sw.switch_mode(cfg, cfg_path, "localify", running_check=lambda: (False, []), port_check=lambda p: False)
    assert st_back["mode"] == "localify"
    assert st_back["recorded_previous_mode"] == "gaku"
    assert (game / "gakumas-local" / "config.json").read_text(encoding="utf-8") == '{"keep":true}'


def test_switch_auto_rolls_back_on_bad_plugin_after_staging(tmp_path: Path) -> None:
    game, cfg, cfg_path = _setup_fake_env(tmp_path)
    orig_loader_path = Path(cfg["gaku"]["version_dll_path"])
    orig_loader_path.write_bytes(b"CORRUPTED_AFTER_CHECK")
    orig_ver = (game / "version.dll").read_bytes()
    orig_plugin = (game / "GakuLoader" / "plugins" / "GakuAutoTools.dll").read_bytes()
    with pytest.raises(RuntimeError, match="hash mismatch"):
        sw.switch_mode(cfg, cfg_path, "gaku", running_check=lambda: (False, []), port_check=lambda p: False)
    assert (game / "version.dll").read_bytes() == orig_ver
    assert (game / "GakuLoader" / "plugins" / "GakuAutoTools.dll").read_bytes() == orig_plugin
