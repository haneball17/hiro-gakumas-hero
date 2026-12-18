"""ADR-0003 审计整改 R3 回归测试：D-14 锁目录统一、D-15 M2 门控与回滚快照、D-16 损坏账本与 CLI/Go 契约。"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from hiro.devices.dmm_components import (
    AssetSpec,
    ComponentManifest,
    DmmComponentManager,
)
from hiro.devices.dmm_lifecycle import DmmOperationLease, OperationLeaseBusyError
from hiro.devices.gaku_autotools import ReadinessReport
from hiro_local_core import REQUIRED_SWITCH_CAPABILITIES

import pytest

ROOT = Path(__file__).resolve().parents[1]

pytestmark = [pytest.mark.synthetic, pytest.mark.play_free]


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_manifest(
    manifest_id: str,
    runtime_version: str,
    loader_bytes: bytes,
    plugin_bytes: bytes,
    *,
    config_updates: dict[str, dict[str, str]] | None = None,
) -> tuple[ComponentManifest, dict[str, bytes]]:
    blobs = {"version.dll": loader_bytes, "GakuAutoTools.dll": plugin_bytes}
    manifest = ComponentManifest(
        manifest_id=manifest_id,
        runtime_version=runtime_version,
        assets=(
            AssetSpec(
                name="GakuLoader",
                version="v1.1.0",
                asset_filename="version.dll",
                sha256=_sha(loader_bytes),
                download_url="https://example.invalid/version.dll",
                target_files={"": "version.dll"},
            ),
            AssetSpec(
                name="GakuAutoTools",
                version="v0.2.0",
                asset_filename="GakuAutoTools.dll",
                sha256=_sha(plugin_bytes),
                download_url="https://example.invalid/GakuAutoTools.dll",
                target_files={"": "GakuLoader/plugins/GakuAutoTools.dll"},
            ),
        ),
        capabilities=REQUIRED_SWITCH_CAPABILITIES,
        config_updates=config_updates or {},
    )
    return manifest, blobs


def _fetcher(blobs: dict[str, bytes]):
    def fetch(asset: AssetSpec, work_dir: Path) -> Path:
        p = work_dir / asset.asset_filename
        p.write_bytes(blobs[asset.asset_filename])
        return p

    return fetch


def _ready(ok: bool = True) -> ReadinessReport:
    return ReadinessReport(
        plugin_healthy=ok,
        window_found=ok,
        ui_readable=ok,
        first_frame_valid=ok,
        virtual_input_ready=ok,
        session_bound=ok,
        version="0.2.0",
        frame_source="present",
        errors=[] if ok else ["virtual_input_not_ready"],
    )


def test_d14_component_manager_shares_default_hiro_home_lock_root_with_task_lease(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-14：DmmComponentManager 与 DmmOperationLease 默认共用 HIRO_HOME/locks 并严格互斥。"""
    hiro_home = tmp_path / "hiro_home"
    game_dir = tmp_path / "game"
    state_dir = hiro_home / "dmm-ledger"
    hiro_home.mkdir(parents=True)
    game_dir.mkdir(parents=True)
    monkeypatch.setenv("HIRO_HOME", str(hiro_home))

    mgr = DmmComponentManager(state_dir=state_dir, game_dir=game_dir)
    task_lease = DmmOperationLease(game_dir, owner_token="task-1")
    comp_lease = mgr._lease("comp-2")
    assert task_lease.lock_path == comp_lease.lock_path
    assert task_lease.lock_path.parent == hiro_home / "locks"

    assert task_lease.acquire() is True
    try:
        assert comp_lease.acquire() is False
        m1, blobs1 = _make_manifest("m-d14", "v1", b"l1", b"p1")
        with pytest.raises(OperationLeaseBusyError):
            mgr.stage_and_install(m1, fetch_asset=_fetcher(blobs1), is_game_or_task_running=lambda: False)
    finally:
        task_lease.release()

    # 安装完成后，任务持有租约时 verify / rollback 同样互斥
    m1, blobs1 = _make_manifest("m-d14", "v1", b"l1", b"p1")
    mgr.stage_and_install(m1, fetch_asset=_fetcher(blobs1), is_game_or_task_running=lambda: False)
    with DmmOperationLease(game_dir, owner_token="task-hold"):
        with pytest.raises(OperationLeaseBusyError):
            mgr.verify_and_commit(probe_readiness=lambda: _ready(True), is_game_running=lambda: False)
        with pytest.raises(OperationLeaseBusyError):
            mgr.rollback_to_previous(is_game_or_task_running=lambda: False)

    # applying 崩溃后恢复，任务持有租约时 recover 同样互斥
    mgr.rollback_to_previous(is_game_or_task_running=lambda: False)
    with pytest.raises(OSError):
        mgr.stage_and_install(m1, fetch_asset=_fetcher(blobs1), is_game_or_task_running=lambda: False, fail_at_phase="applying")
    with DmmOperationLease(game_dir, owner_token="task-hold"):
        with pytest.raises(OperationLeaseBusyError):
            mgr.recover_unfinished_transaction()


def test_d14_cross_process_task_lease_blocks_component_cli_mutation(tmp_path: Path) -> None:
    """D-14：子进程持有 DmmOperationLease 时，真实组件管理 CLI 与管理器均无法并发变更。"""
    hiro_home = tmp_path / "hiro_home"
    game_dir = tmp_path / "game"
    state_dir = hiro_home / "dmm-ledger"
    hiro_home.mkdir(parents=True)
    game_dir.mkdir(parents=True)

    m1, blobs1 = _make_manifest("m-d14-proc", "v1", b"l1", b"p1")
    mgr = DmmComponentManager(state_dir=state_dir, game_dir=game_dir)
    mgr.stage_and_install(m1, fetch_asset=_fetcher(blobs1), is_game_or_task_running=lambda: False)

    ready_flag = tmp_path / "lease_ready.txt"
    release_flag = tmp_path / "lease_release.txt"
    child_code = (
        "import sys, time\n"
        "from pathlib import Path\n"
        "from hiro.devices.dmm_lifecycle import DmmOperationLease\n"
        "with DmmOperationLease(sys.argv[1], owner_token='child-task'):\n"
        "    Path(sys.argv[2]).write_text('held', encoding='utf-8')\n"
        "    deadline = time.monotonic() + 15.0\n"
        "    while not Path(sys.argv[3]).exists() and time.monotonic() < deadline:\n"
        "        time.sleep(0.05)\n"
    )
    env = {**os.environ, "HIRO_HOME": str(hiro_home)}
    proc = subprocess.Popen(
        [sys.executable, "-c", child_code, str(game_dir), str(ready_flag), str(release_flag)],
        env=env,
        cwd=str(ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 10.0
        while not ready_flag.exists() and time.monotonic() < deadline:
            assert proc.poll() is None, proc.stderr.read()
            time.sleep(0.05)
        assert ready_flag.exists()

        cli_proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "hiro.devices.dmm_components",
                "rollback",
                "--game-dir",
                str(game_dir),
                "--ledger-dir",
                str(state_dir),
                "--json",
            ],
            env=env,
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        assert cli_proc.returncode != 0
        assert "OperationLeaseBusyError" in cli_proc.stdout + cli_proc.stderr
    finally:
        release_flag.write_text("go", encoding="utf-8")
        proc.wait(timeout=10)

    # 释放后同一命令可正常执行
    cli_ok = subprocess.run(
        [
            sys.executable,
            "-m",
            "hiro.devices.dmm_components",
            "rollback",
            "--game-dir",
            str(game_dir),
            "--ledger-dir",
            str(state_dir),
            "--json",
        ],
        env=env,
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert cli_ok.returncode == 0, cli_ok.stdout + cli_ok.stderr
    payload = json.loads(cli_ok.stdout)
    assert payload["ok"] is True
    assert payload["status"] == "rolled_back"
