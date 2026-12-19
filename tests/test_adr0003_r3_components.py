"""ADR-0003 审计整改 R3 回归测试：D-14 锁目录统一、D-15 M2 门控与回滚快照、D-16 损坏账本与 CLI/Go 契约。"""

from __future__ import annotations

import hashlib
import json
import locale
import os
import subprocess
import sys
import time
from collections.abc import Mapping
from pathlib import Path

from hiro.devices.dmm_components import (
    AssetSpec,
    ComponentManifest,
    DmmComponentManager,
    PendingInputConflictError,
    PendingVerificationBlockedError,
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


def _decode_subprocess_output(
    raw: bytes | None,
    env: Mapping[str, str] | None = None,
    *,
    is_windows: bool | None = None,
    preferred_encoding: str | None = None,
    windows_acp: int | None = None,
) -> str:
    if not raw:
        return ""
    env_map = env if env is not None else os.environ
    py_io = (env_map.get("PYTHONIOENCODING") or "").lower()
    if "utf" in py_io or env_map.get("PYTHONUTF8") == "1":
        return raw.decode("utf-8", errors="replace")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        fallback = (
            preferred_encoding if preferred_encoding is not None else (locale.getpreferredencoding(False) or "utf-8")
        )
        win = (os.name == "nt") if is_windows is None else is_windows
        if win and "utf" in fallback.lower():
            if windows_acp is not None:
                acp = int(windows_acp)
            elif os.name == "nt":
                import ctypes

                acp = int(ctypes.windll.kernel32.GetACP())
            else:
                acp = 0
            if acp > 0:
                fallback = f"cp{acp}"
        return raw.decode(fallback, errors="replace")


def _run_dmm_cli(argv: list[str], *, env: Mapping[str, str] | None = None) -> tuple[int, str, str]:
    proc = subprocess.run(
        [sys.executable, "-m", "hiro.devices.dmm_components", *argv],
        cwd=str(ROOT),
        env=dict(env) if env is not None else None,
        capture_output=True,
        text=False,
        check=False,
    )
    return (
        proc.returncode,
        _decode_subprocess_output(proc.stdout, env),
        _decode_subprocess_output(proc.stderr, env),
    )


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
        mgr.stage_and_install(
            m1, fetch_asset=_fetcher(blobs1), is_game_or_task_running=lambda: False, fail_at_phase="applying"
        )
    with DmmOperationLease(game_dir, owner_token="task-hold"), pytest.raises(OperationLeaseBusyError):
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
        text=False,
    )
    try:
        deadline = time.monotonic() + 10.0
        while not ready_flag.exists() and time.monotonic() < deadline:
            assert proc.poll() is None, _decode_subprocess_output(proc.stderr.read(), env)
            time.sleep(0.05)
        assert ready_flag.exists()

        cli_rc, cli_out, cli_err = _run_dmm_cli(
            [
                "rollback",
                "--game-dir",
                str(game_dir),
                "--ledger-dir",
                str(state_dir),
                "--json",
            ],
            env=env,
        )
        assert cli_rc != 0
        assert "OperationLeaseBusyError" in cli_out + cli_err
    finally:
        release_flag.write_text("go", encoding="utf-8")
        proc.wait(timeout=10)

    # 释放后同一命令可正常执行
    cli_ok_rc, cli_ok_out, cli_ok_err = _run_dmm_cli(
        [
            "rollback",
            "--game-dir",
            str(game_dir),
            "--ledger-dir",
            str(state_dir),
            "--json",
        ],
        env=env,
    )
    assert cli_ok_rc == 0, cli_ok_out + cli_ok_err
    payload = json.loads(cli_ok_out)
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
            cm.stage_and_install(m1, fetch_asset=_fetcher(blobs1), takeover_conflicts=True, fail_at_phase=crash_phase)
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


@pytest.mark.parametrize(
    "bad_ledger_text",
    [
        "{broken json",
        "[1, 2, 3]",
        json.dumps({"schema_version": 99, "status": "committed"}),
        json.dumps({"schema_version": 2, "status": "alien_phase"}),
    ],
)
def test_d16_corrupt_or_unknown_ledger_fails_closed_across_all_entrypoints(
    tmp_path: Path, bad_ledger_text: str
) -> None:
    """D-16：损坏 JSON、非对象 JSON、不支持 schema_version 与未知阶段在全部入口均 fail-closed 为 blocked_recovery。"""
    game_dir = tmp_path / "game"
    state_dir = tmp_path / "state"
    game_dir.mkdir()
    state_dir.mkdir()
    (state_dir / "dmm-install-ledger.json").write_text(bad_ledger_text, encoding="utf-8")

    m1, blobs1 = _make_manifest("m-d16", "v1", b"l1", b"p1")
    mgr = DmmComponentManager(state_dir=state_dir, game_dir=game_dir)

    with pytest.raises(PendingVerificationBlockedError):
        mgr.assert_normal_tasks_allowed()
    with pytest.raises(PendingVerificationBlockedError):
        mgr.preflight_check(m1, is_game_or_task_running=lambda: False)
    with pytest.raises(PendingVerificationBlockedError):
        mgr.stage_and_install(m1, fetch_asset=_fetcher(blobs1), is_game_or_task_running=lambda: False)
    with pytest.raises(PendingVerificationBlockedError):
        mgr.verify_and_commit(probe_readiness=lambda: _ready(True), is_game_running=lambda: False)
    with pytest.raises(PendingVerificationBlockedError):
        mgr.recover_unfinished_transaction(is_game_or_task_running=lambda: False)
    with pytest.raises(PendingVerificationBlockedError):
        mgr.rollback_to_previous(is_game_or_task_running=lambda: False)

    for action in ("preflight", "install", "verify", "recover", "rollback"):
        rc, out, err = _run_dmm_cli(
            [
                action,
                "--game-dir",
                str(game_dir),
                "--ledger-dir",
                str(state_dir),
                "--json",
            ]
        )
        assert rc == 1, f"{action}: {out} {err}"
        payload = json.loads(out)
        assert payload["ok"] is False
        assert payload["tasks_allowed"] is False
        assert payload["recovery_required"] is True
        assert payload["error_type"] == "PendingVerificationBlockedError"


def test_d16_cli_install_enforces_combination_compatibility_and_blocks_baseline(tmp_path: Path) -> None:
    """D-16：CLI install 必须经过 evaluate_combination_compatibility，拒绝缺能力基线与不兼容清单，仅放行兼容组合。"""
    game_dir = tmp_path / "game"
    state_dir = tmp_path / "state"
    assets_dir = tmp_path / "assets"
    game_dir.mkdir()
    assets_dir.mkdir()

    # 1. 不传 --manifest 时，BASELINE_MANIFEST_V0_1_0 因缺失 4 项必需能力被组合校验拦截（零下载、零写盘）
    rc_base, out_base, err_base = _run_dmm_cli(
        [
            "install",
            "--game-dir",
            str(game_dir),
            "--ledger-dir",
            str(state_dir),
            "--json",
        ]
    )
    assert rc_base == 1, out_base + err_base
    res_base = json.loads(out_base)
    assert res_base["ok"] is False
    assert res_base["error_type"] == "CombinationIncompatibleError"
    assert "r2_exam_direct" in res_base["missing_capabilities"]
    assert not (game_dir / "version.dll").exists()

    # 2. 传入 candidate 清单但未传 --allow-candidate -> 被拦截
    loader_path = assets_dir / "version.dll"
    plugin_path = assets_dir / "GakuAutoTools.dll"
    loader_path.write_bytes(b"cand-loader")
    plugin_path.write_bytes(b"cand-plugin")
    manifest_path = tmp_path / "manifest.json"
    manifest_doc = {
        "manifest_id": "m-cli-compat",
        "runtime_version": "0.2.0",
        "channel": "candidate",
        "protocol_ranges": [[1, 0, 1]],
        "declared_capabilities": sorted(REQUIRED_SWITCH_CAPABILITIES),
        "required_capabilities": sorted(REQUIRED_SWITCH_CAPABILITIES),
        "game_version_spec": "1.8.*",
        "assets": [
            {
                "name": "GakuLoader",
                "version": "v1.1.0",
                "asset_filename": "version.dll",
                "sha256": _sha(b"cand-loader"),
                "download_url": loader_path.as_uri(),
                "target_files": {"": "version.dll"},
            },
            {
                "name": "GakuAutoTools",
                "version": "v0.2.0",
                "asset_filename": "GakuAutoTools.dll",
                "sha256": _sha(b"cand-plugin"),
                "download_url": plugin_path.as_uri(),
                "target_files": {"": "GakuLoader/plugins/GakuAutoTools.dll"},
            },
        ],
    }
    manifest_path.write_text(json.dumps(manifest_doc), encoding="utf-8")

    rc_cand, out_cand, err_cand = _run_dmm_cli(
        [
            "install",
            "--game-dir",
            str(game_dir),
            "--ledger-dir",
            str(state_dir),
            "--manifest",
            str(manifest_path),
            "--game-version",
            "1.8.3",
            "--json",
        ]
    )
    assert rc_cand == 1, out_cand + err_cand
    assert json.loads(out_cand)["error_type"] == "CombinationIncompatibleError"
    assert not (game_dir / "version.dll").exists()

    # 3. 传 --allow-candidate 且版本匹配 -> 通过组合兼容性校验并落地 pending_verify
    rc_ok, out_ok, err_ok = _run_dmm_cli(
        [
            "install",
            "--game-dir",
            str(game_dir),
            "--ledger-dir",
            str(state_dir),
            "--manifest",
            str(manifest_path),
            "--game-version",
            "1.8.3",
            "--allow-candidate",
            "--json",
        ]
    )
    assert rc_ok == 0, out_ok + err_ok
    res_ok = json.loads(out_ok)
    assert res_ok["ok"] is True
    assert res_ok["status"] == "pending_verify"
    assert (game_dir / "version.dll").read_bytes() == b"cand-loader"


def test_r3_registered_in_compat_verify_core_suite() -> None:
    """R3 补充门禁：compat_verify.CORE_COMPAT_PYTEST_FILES 必须包含 tests/test_adr0003_r3_components.py。"""
    import importlib.util

    spec = importlib.util.spec_from_file_location("compat_verify", ROOT / "tools" / "compat_verify.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    prev = sys.modules.get("compat_verify")
    sys.modules["compat_verify"] = mod
    try:
        spec.loader.exec_module(mod)
        assert "tests/test_adr0003_r3_components.py" in mod.CORE_COMPAT_PYTEST_FILES
    finally:
        if prev is None:
            sys.modules.pop("compat_verify", None)
        else:
            sys.modules["compat_verify"] = prev


def test_r3_decode_subprocess_output_handles_gbk_bytes_under_utf8_parent() -> None:
    """R3 补充回归：跨平台注入验证 UTF-8 父进程下按 Windows ANSI 代码页解码；Windows 另验真实 GetACP()。"""
    sample = "中文错误"
    raw_cp936 = sample.encode("cp936")
    assert (
        _decode_subprocess_output(
            raw_cp936,
            env={},
            is_windows=True,
            preferred_encoding="UTF-8",
            windows_acp=936,
        )
        == sample
    )
    if os.name == "nt":
        import ctypes

        acp = int(ctypes.windll.kernel32.GetACP())
        raw_native = sample.encode(f"cp{acp}")
        assert _decode_subprocess_output(raw_native, env={}, preferred_encoding="UTF-8") == sample


@pytest.mark.parametrize(
    "env_mode",
    ["default_windows", "pythonioencoding_utf8", "pythonutf8_1"],
)
def test_r3_cli_subprocess_encoding_under_default_windows_and_utf8_env(tmp_path: Path, env_mode: str) -> None:
    """R3 补充回归：默认 Windows 编码、PYTHONIOENCODING=utf-8 与 PYTHONUTF8=1 下 CLI JSON 输出均无编码/解码错误。"""
    game_dir = tmp_path / "game"
    state_dir = tmp_path / "state"
    game_dir.mkdir()
    state_dir.mkdir()
    (state_dir / "dmm-install-ledger.json").write_text("{broken json", encoding="utf-8")

    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONIOENCODING", "PYTHONUTF8")}
    if env_mode == "pythonioencoding_utf8":
        env["PYTHONIOENCODING"] = "utf-8"
    elif env_mode == "pythonutf8_1":
        env["PYTHONUTF8"] = "1"

    rc_preflight, out_preflight, err_preflight = _run_dmm_cli(
        ["preflight", "--game-dir", str(game_dir), "--ledger-dir", str(state_dir), "--json"],
        env=env,
    )
    assert rc_preflight == 1, out_preflight + err_preflight
    payload_pre = json.loads(out_preflight)
    assert payload_pre["error_type"] == "PendingVerificationBlockedError"
    assert payload_pre["tasks_allowed"] is False

    clean_state = tmp_path / "clean_state"
    rc_install, out_install, err_install = _run_dmm_cli(
        ["install", "--game-dir", str(game_dir), "--ledger-dir", str(clean_state), "--json"],
        env=env,
    )
    assert rc_install == 1, out_install + err_install
    payload_inst = json.loads(out_install)
    assert payload_inst["error_type"] == "CombinationIncompatibleError"
    assert "r2_exam_direct" in payload_inst["missing_capabilities"]
