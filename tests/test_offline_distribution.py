"""Offline desktop distribution must never fall through to legacy DMM writes."""

import pytest


@pytest.mark.parametrize("backend", ["win32", "legacy", "dmm_win32", "dmm-win32"])
def test_offline_no_legacy_backend(monkeypatch, backend):
    from hiro.devices import open_device
    from hiro.runtime.close_game import commands

    monkeypatch.setenv("HIRO_OFFLINE_REVISION", "test")
    monkeypatch.setenv("HIRO_DMM_BACKEND", backend)
    for name in ("dmm", "dmm-win32"):
        with pytest.raises(ValueError, match="Win32"):
            open_device(name)
    with pytest.raises(ValueError, match="Win32"):
        commands("dmm", "emulator")
    assert open_device("adb").name == "adb"
