"""Windows DMM doctor 诊断增强单测（v7 后继改动）。"""

from __future__ import annotations

import json
from pathlib import Path

from hiro.cli import cmd_doctor
from hiro.devices.gaku_autotools import ReadinessReport


class _FakeDmmDev:
    _live_black_wait_s = 8.0
    _non_live_black_wait_s = 1.5

    def diagnose_readiness(self) -> ReadinessReport:
        return ReadinessReport(
            plugin_healthy=True,
            window_found=True,
            ui_readable=True,
            first_frame_valid=True,
            virtual_input_ready=True,
            session_bound=True,
            text_input_ready=True,
            version="0.2.0-candidate",
            frame_source="present",
            client_size=(541, 961),
            errors=[],
        )

    def close(self) -> None:
        return None


def test_doctor_platform_reports_committed_ledger_and_black_wait(monkeypatch, tmp_path: Path) -> None:
    ledger = {
        "tx_id": "tx-1796213879857",
        "status": "committed",
        "verified_version": "0.2.0-candidate",
        "verified_frame_source": "present",
    }
    (tmp_path / "dmm-install-ledger.json").write_text(json.dumps(ledger), encoding="utf-8")
    monkeypatch.setenv("HIRO_DMM_LEDGER_DIR", str(tmp_path))
    monkeypatch.setenv("HIRO_DEVICE", "dmm")
    monkeypatch.setattr("hiro.devices.open_device", lambda *_a, **_kw: _FakeDmmDev())

    item = cmd_doctor._platform(probe=True)
    assert item["ok"] is True
    assert item["readiness"]["live_black_wait_s"] == 8.0
    assert item["readiness"]["non_live_black_wait_s"] == 1.5
    assert item["dmm_ledger"]["status"] == "committed"
    assert item["dmm_ledger"]["tx_id"] == "tx-1796213879857"


def test_doctor_platform_blocks_pending_verify_ledger(monkeypatch, tmp_path: Path) -> None:
    ledger = {
        "tx_id": "tx-pending-1",
        "status": "pending_verify",
        "verified_version": None,
        "verified_frame_source": None,
    }
    (tmp_path / "dmm-install-ledger.json").write_text(json.dumps(ledger), encoding="utf-8")
    monkeypatch.setenv("HIRO_DMM_LEDGER_DIR", str(tmp_path))
    monkeypatch.setenv("HIRO_DEVICE", "dmm")
    monkeypatch.setattr("hiro.devices.open_device", lambda *_a, **_kw: _FakeDmmDev())

    item = cmd_doctor._platform(probe=True)
    assert item["ok"] is False
    assert "pending_verify" in item["detail"]
    assert item["dmm_ledger"]["status"] == "pending_verify"
