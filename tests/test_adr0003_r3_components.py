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
    OldCombinationUnverifiableError,
    PendingInputConflictError,
)
from hiro.devices.dmm_lifecycle import DmmOperationLease, OperationLeaseBusyError
from hiro.devices.gaku_autotools import ReadinessReport
from hiro_local.store.component_store import copy_file_atomic
from hiro_local.store.pending_store import FilePendingRecordStore
from hiro_local_core import (
    REQUIRED_SWITCH_CAPABILITIES,
    PendingActionRecord,
    compute_instance_ref,
    normalize_scope_key,
)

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


def _write_frozen_m2_record(pending_dir: Path, game_dir: Path) -> Path:
    inst_ref = compute_instance_ref(normalize_scope_key(str(game_dir)))
    pstore = FilePendingRecordStore(pending_dir, inst_ref)
    rec = PendingActionRecord(
        schema_version=1,
        action_id="act-m2-freeze",
        kind="tap",
        state="frozen",
        instance_ref=inst_ref,
        pid=4242,
        process_start="2026-12-18T00:00:00Z",
        task_epoch=1,
        geometry_epoch=0,
        input_digest="dig",
        pre_frame_seq=10,
        pre_frame_hash="h10",
        reason="timeout",
        sent_at=100.0,
    )
    pstore.save_atomic(rec)
    return pstore.path


def test_d15_verify_and_recover_blocked_by_m2_frozen_input(tmp_path: Path) -> None:
    """D-15：M2 冻结输入存在时，verify_and_commit 与各阶段 recover_unfinished_transaction 均阻断且 0 写入。"""
    game_dir = tmp_path / "game"
    state_dir = tmp_path / "state"
    pending_dir = tmp_path / "pending"
    game_dir.mkdir()

    m1, blobs1 = _make_manifest("m-v1", "v1", b"l1", b"p1")
    m2, blobs2 = _make_manifest("m-v2", "v2", b"l2", b"p2")
    mgr = DmmComponentManager(state_dir=state_dir, game_dir=game_dir, pending_dir=pending_dir)
    mgr.stage_and_install(m1, fetch_asset=_fetcher(blobs1))
    mgr.verify_and_commit(probe_readiness=lambda: _ready(True))

    mgr.stage_and_install(m2, fetch_asset=_fetcher(blobs2), takeover_conflicts=True)
    pending_file = _write_frozen_m2_record(pending_dir, game_dir)
    before_pending = pending_file.read_bytes()
    before_loader = (game_dir / "version.dll").read_bytes()

    for call in (
        lambda: mgr.verify_and_commit(probe_readiness=lambda: _ready(True), is_game_running=lambda: False),
        lambda: mgr.verify_and_commit(probe_readiness=lambda: _ready(False), is_game_running=lambda: False),
        lambda: mgr.verify_and_commit(
            probe_readiness=lambda: _ready(True), defer_reason="uac_cancelled", is_game_running=lambda: False
        ),
    ):
        with pytest.raises(PendingInputConflictError):
            call()
    assert pending_file.read_bytes() == before_pending
    assert (game_dir / "version.dll").read_bytes() == before_loader
    assert mgr.load_ledger()["status"] == "pending_verify"  # type: ignore[index]

    # staged / applying 崩溃恢复同样受 M2 冻结门控阻断
    for crash_phase in ("staged", "backed_up", "applying"):
        g = tmp_path / f"g-{crash_phase}"
        s = tmp_path / f"s-{crash_phase}"
        p = tmp_path / f"p-{crash_phase}"
        g.mkdir()
        (g / "version.dll").write_bytes(b"orig")
        cm = DmmComponentManager(state_dir=s, game_dir=g, pending_dir=p)
        with pytest.raises(OSError):
            cm.stage_and_install(
                m1, fetch_asset=_fetcher(blobs1), takeover_conflicts=True, fail_at_phase=crash_phase
            )
        pfile = _write_frozen_m2_record(p, g)
        pbytes = pfile.read_bytes()
        with pytest.raises(PendingInputConflictError):
            cm.recover_unfinished_transaction(is_game_or_task_running=lambda: False)
        assert pfile.read_bytes() == pbytes
        assert cm.load_ledger()["status"] == crash_phase  # type: ignore[index]


@pytest.mark.parametrize("crash_phase", ["staged", "backed_up", "applying"])
def test_d15_upgrade_crash_recovery_and_verify_fail_preserve_previous_committed_combination(
    tmp_path: Path, crash_phase: str
) -> None:
    """D-15：已提交 m-v1 升级 m-v2 无论在各阶段崩溃恢复或验证失败回滚，均完整还原 m-v1 组合与托管文件表。"""
    game_dir = tmp_path / "game"
    state_dir = tmp_path / "state"
    game_dir.mkdir()

    m1, blobs1 = _make_manifest("m-v1", "desktop-v1.0", b"l1", b"p1")
    m2, blobs2 = _make_manifest("m-v2", "desktop-v2.0", b"l2", b"p2")
    mgr = DmmComponentManager(state_dir=state_dir, game_dir=game_dir)
    mgr.stage_and_install(m1, fetch_asset=_fetcher(blobs1))
    committed = mgr.verify_and_commit(probe_readiness=lambda: _ready(True))
    assert committed["active_combination_id"] == "m-v1"

    with pytest.raises(OSError):
        mgr.stage_and_install(m2, fetch_asset=_fetcher(blobs2), takeover_conflicts=True, fail_at_phase=crash_phase)

    rec = mgr.recover_unfinished_transaction(is_game_or_task_running=lambda: False)
    assert rec is not None
    assert rec["status"] == "rolled_back"
    assert rec["active_combination_id"] == "m-v1"
    assert rec["manifest_id"] == "m-v1"
    assert (game_dir / "version.dll").read_bytes() == b"l1"
    assert (game_dir / "GakuLoader" / "plugins" / "GakuAutoTools.dll").read_bytes() == b"p1"

    pre = mgr.preflight_check(m2)
    assert pre.conflicts == []
    assert sorted(pre.existing_managed) == ["GakuLoader/plugins/GakuAutoTools.dll", "version.dll"]

    # 再次升级 m-v2 并在 verify_and_commit 失败回滚，仍保留 m-v1；连续第二次升级 m-v3 失败亦保留 m-v1
    mgr.stage_and_install(m2, fetch_asset=_fetcher(blobs2), takeover_conflicts=True)
    res_fail = mgr.verify_and_commit(probe_readiness=lambda: _ready(False), is_game_running=lambda: False)
    assert res_fail["status"] == "rolled_back"
    assert res_fail["active_combination_id"] == "m-v1"
    assert res_fail["manifest_id"] == "m-v1"
    assert mgr.preflight_check(m2).conflicts == []

    # 幂等二次回滚依然保留 m-v1
    idem = mgr.rollback_to_previous(is_game_or_task_running=lambda: False)
    assert idem["idempotent_noop"] is True
    assert idem["active_combination_id"] == "m-v1"

    m3, blobs3 = _make_manifest("m-v3", "desktop-v3.0", b"l3", b"p3")
    mgr.stage_and_install(m3, fetch_asset=_fetcher(blobs3), takeover_conflicts=True)
    res_fail3 = mgr.verify_and_commit(probe_readiness=lambda: _ready(False), is_game_running=lambda: False)
    assert res_fail3["active_combination_id"] == "m-v1"
    assert res_fail3["manifest_id"] == "m-v1"
    assert (game_dir / "version.dll").read_bytes() == b"l1"


def test_d15_rollback_uses_atomic_fsync_and_os_replace_without_partial_write_on_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-15：回滚写盘必须经过同目录临时文件 + os.fsync + os.replace；校验失败时不触碰目标文件。"""
    src = tmp_path / "bak.dll"
    dst = tmp_path / "game" / "version.dll"
    dst.parent.mkdir()
    src.write_bytes(b"backup-good")
    dst.write_bytes(b"current-candidate")

    fsync_calls: list[int] = []
    replace_calls: list[tuple[str, str]] = []
    orig_fsync = os.fsync
    orig_replace = os.replace

    def spy_fsync(fd: int) -> None:
        fsync_calls.append(fd)
        orig_fsync(fd)

    def spy_replace(s: str | os.PathLike[str], d: str | os.PathLike[str]) -> None:
        replace_calls.append((str(s), str(d)))
        orig_replace(s, d)

    monkeypatch.setattr(os, "fsync", spy_fsync)
    monkeypatch.setattr(os, "replace", spy_replace)

    with pytest.raises(ValueError):
        copy_file_atomic(src, dst, expected_sha256="0" * 64)
    assert dst.read_bytes() == b"current-candidate"
    assert replace_calls == []
    assert list(dst.parent.glob("*.hiro.part")) == []

    copy_file_atomic(src, dst, expected_sha256=_sha(b"backup-good"))
    assert dst.read_bytes() == b"backup-good"
    assert len(fsync_calls) == 2
    assert len(replace_calls) == 1
