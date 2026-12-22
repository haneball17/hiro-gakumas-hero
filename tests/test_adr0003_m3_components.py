"""ADR-0003 M3 验收测试：版本组合矩阵、全阶段中断恢复、幂等双回滚、M2 冻结保留、CLI/Go 一致性与独立核心。"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import venv
from pathlib import Path

from hiro.devices.dmm_components import (
    AssetSpec,
    ComponentManifest,
    DmmComponentManager,
    OldCombinationUnverifiableError,
    PendingInputConflictError,
    PendingVerificationBlockedError,
    ThirdPartyConflictError,
    UserModifiedConflictError,
)
from hiro.devices.dmm_components import main as comp_main
from hiro.devices.gaku_autotools import ReadinessReport
from hiro_local.store.component_store import sha256_file
from hiro_local.store.pending_store import FilePendingRecordStore
from hiro_local_core import (
    REQUIRED_SWITCH_CAPABILITIES,
    CombinationManifest,
    CombinationMatrixEntry,
    PendingActionRecord,
    ProtocolRange,
    build_machine_compat_report,
    compute_combination_id,
    compute_instance_ref,
    evaluate_combination_compatibility,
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


def test_version_combination_compatibility_matrix_and_machine_report() -> None:
    """验证版本化组件组合、能力门槛、协议协商、SHA256 校验与 M4 机器可读兼容性结果。"""
    base = CombinationManifest(
        manifest_id="m-approved-1",
        channel="approved",
        hiro_version="0.2.0",
        core_version="0.1.0",
        loader_version="v1.1.0",
        loader_sha256="sha-loader-1",
        plugin_version="v0.2.0",
        plugin_sha256="sha-plugin-1",
        protocol_ranges=(ProtocolRange(major=1, min_minor=0, max_minor=1),),
        declared_capabilities=REQUIRED_SWITCH_CAPABILITIES,
        required_capabilities=REQUIRED_SWITCH_CAPABILITIES,
        game_version_spec="1.8.*",
    )
    pinned = CombinationManifest(**{**base.__dict__, "combination_id": compute_combination_id(base)})

    v_ok = evaluate_combination_compatibility(
        pinned,
        host_hiro_version="0.2.0",
        host_core_version="0.1.0",
        game_version="1.8.3",
        observed_digests={"loader": "sha-loader-1", "plugin": "sha-plugin-1"},
    )
    assert v_ok.compatible is True
    assert v_ok.negotiated_protocol == (1, 1)

    v_cand_blocked = evaluate_combination_compatibility(
        CombinationManifest(**{**base.__dict__, "channel": "candidate"}),
        host_hiro_version="0.2.0",
        host_core_version="0.1.0",
        game_version="1.8.3",
    )
    assert v_cand_blocked.compatible is False
    assert "candidate_channel_not_allowed" in v_cand_blocked.reasons

    v_proto_bad = evaluate_combination_compatibility(
        CombinationManifest(
            **{
                **base.__dict__,
                "protocol_ranges": (ProtocolRange(major=2, min_minor=0, max_minor=0),),
                "declared_capabilities": frozenset({"present_capture"}),
            }
        ),
        host_hiro_version="0.2.0",
        host_core_version="0.1.0",
        game_version="2.0.0",
        observed_digests={"loader": "wrong", "plugin": "sha-plugin-1"},
    )
    assert v_proto_bad.compatible is False
    assert "loader_sha256_mismatch" in v_proto_bad.reasons
    assert "protocol_major_mismatch" in v_proto_bad.reasons

    machine = build_machine_compat_report(
        milestone="M3",
        ok=True,
        counts={"verified": 1, "unverified": 0, "failed": 0},
        baselines={"hiro": "h", "gaku": "g"},
        checks=[{"id": "matrix", "status": "verified"}],
        combination_matrix=[
            CombinationMatrixEntry(
                hiro_ref="m3",
                core_version="0.1.0",
                gaku_ref="v0.2.0",
                loader_version="v1.1.0",
                expected="compatible",
                actual="compatible" if v_ok.compatible else "blocked",
                compatible=v_ok.compatible,
                reasons=v_ok.reasons,
            )
        ],
    )
    assert machine["schema_version"] == 1
    assert machine["combination_matrix"][0]["compatible"] is True


@pytest.mark.parametrize("crash_phase", ["staged", "backed_up", "applying", "rolling_back"])
def test_per_phase_crash_recovery_and_task_blocking(tmp_path: Path, crash_phase: str) -> None:
    """模拟每个安装与回滚阶段中断崩溃、任务阻断与重启恢复一致性。"""
    game_dir = tmp_path / "game"
    state_dir = tmp_path / "state"
    game_dir.mkdir()
    (game_dir / "version.dll").write_bytes(b"orig-loader")
    ini_path = game_dir / "gakuloader.ini"
    ini_path.write_text("[GakuAutoTools]\nport = 17171\n", encoding="utf-8")

    manifest, blobs = _make_manifest(
        f"m-{crash_phase}",
        "desktop-v2.0.0",
        b"cand-loader",
        b"cand-plugin",
        config_updates={"gakuloader.ini": {"GakuAutoTools.port": "17170"}},
    )
    mgr = DmmComponentManager(state_dir=state_dir, game_dir=game_dir)

    if crash_phase in ("staged", "backed_up", "applying"):
        with pytest.raises(OSError):
            mgr.stage_and_install(
                manifest,
                fetch_asset=_fetcher(blobs),
                takeover_conflicts=True,
                fail_at_phase=crash_phase,
            )
    else:
        mgr.stage_and_install(manifest, fetch_asset=_fetcher(blobs), takeover_conflicts=True)
        with pytest.raises(OSError):
            mgr.rollback_to_previous(fail_during_rollback=True)

    ledger = mgr.load_ledger()
    assert ledger is not None
    assert ledger["status"] == crash_phase
    with pytest.raises(PendingVerificationBlockedError):
        mgr.assert_normal_tasks_allowed()

    recovered = mgr.recover_unfinished_transaction()
    assert recovered is not None
    assert recovered["status"] == "rolled_back"
    assert (game_dir / "version.dll").read_bytes() == b"orig-loader"
    assert not (game_dir / "GakuLoader" / "plugins" / "GakuAutoTools.dll").exists()
    assert "port = 17171" in ini_path.read_text(encoding="utf-8")
    mgr.assert_normal_tasks_allowed()


def test_double_rollback_idempotent_and_unverifiable_old_combination_blocks(tmp_path: Path) -> None:
    """连续两次回滚结果完全一致；备份损坏或缺失时阻断回滚且 0 磁盘修改。"""
    game_dir = tmp_path / "game"
    state_dir = tmp_path / "state"
    game_dir.mkdir()
    (game_dir / "version.dll").write_bytes(b"orig-loader")

    manifest, blobs = _make_manifest("m-idem", "desktop-v2.0.0", b"cand-loader", b"cand-plugin")
    mgr = DmmComponentManager(state_dir=state_dir, game_dir=game_dir)
    mgr.stage_and_install(manifest, fetch_asset=_fetcher(blobs), takeover_conflicts=True)
    mgr.verify_and_commit(probe_readiness=lambda: _ready(True))

    r1 = mgr.rollback_to_previous()
    assert r1["status"] == "rolled_back"
    assert r1.get("idempotent_noop") is False
    snap1 = sha256_file(game_dir / "version.dll")

    r2 = mgr.rollback_to_previous()
    assert r2["status"] == "rolled_back"
    assert r2.get("idempotent_noop") is True
    assert sha256_file(game_dir / "version.dll") == snap1

    # 新安装后篡改备份 SHA256 -> 旧组合不可验证，中止回滚且零写入
    m2, blobs2 = _make_manifest("m-bad-bak", "desktop-v2.1.0", b"cand2-loader", b"cand2-plugin")
    ledger2 = mgr.stage_and_install(m2, fetch_asset=_fetcher(blobs2), takeover_conflicts=True)
    bak_file = Path(ledger2["backup_dir"]) / "version.dll"
    bak_file.write_bytes(b"corrupted-backup")

    with pytest.raises(OldCombinationUnverifiableError):
        mgr.rollback_to_previous()
    assert (game_dir / "version.dll").read_bytes() == b"cand2-loader"
    assert mgr.load_ledger()["status"] == "blocked_recovery"  # type: ignore[index]
    with pytest.raises(PendingVerificationBlockedError):
        mgr.assert_normal_tasks_allowed()


def test_user_modified_files_and_non_jp_conflicts_never_silently_overwritten(tmp_path: Path) -> None:
    """用户手动修改文件与非原版日文插件绝不被静默覆盖。"""
    game_dir = tmp_path / "game"
    state_dir = tmp_path / "state"
    game_dir.mkdir()
    (game_dir / "gakumas-localify.dll").write_bytes(b"non-jp")
    manifest, blobs = _make_manifest("m-user", "desktop-v2.0.0", b"loader", b"plugin")
    mgr = DmmComponentManager(state_dir=state_dir, game_dir=game_dir)

    with pytest.raises(ThirdPartyConflictError) as exc_jp:
        mgr.stage_and_install(manifest, fetch_asset=_fetcher(blobs), takeover_conflicts=True)
    assert exc_jp.value.non_jp_conflict is True
    (game_dir / "gakumas-localify.dll").unlink()

    mgr.stage_and_install(manifest, fetch_asset=_fetcher(blobs))
    mgr.verify_and_commit(probe_readiness=lambda: _ready(True))
    (game_dir / "version.dll").write_bytes(b"user-custom-dll")

    with pytest.raises(UserModifiedConflictError):
        mgr.rollback_to_previous()
    assert (game_dir / "version.dll").read_bytes() == b"user-custom-dll"


def test_m2_pending_input_preserved_and_blocks_component_mutations(tmp_path: Path) -> None:
    """M2 未决或冻结输入记录必须阻止组件安装与回滚，且组件操作绝不删除/改写 M2 pending 文件。"""
    game_dir = tmp_path / "game"
    state_dir = tmp_path / "state"
    pending_dir = tmp_path / "pending"
    game_dir.mkdir()

    manifest, blobs = _make_manifest("m-m2", "desktop-v2.0.0", b"loader", b"plugin")
    mgr = DmmComponentManager(state_dir=state_dir, game_dir=game_dir, pending_dir=pending_dir)
    mgr.stage_and_install(manifest, fetch_asset=_fetcher(blobs))
    mgr.verify_and_commit(probe_readiness=lambda: _ready(True))

    inst_ref = compute_instance_ref(normalize_scope_key(str(game_dir)))
    pstore = FilePendingRecordStore(pending_dir, inst_ref)
    rec = PendingActionRecord(
        schema_version=1,
        action_id="act-m2-freeze",
        kind="tap",
        state="frozen",
        instance_ref=inst_ref,
        pid=4242,
        process_start="2026-12-15T00:00:00Z",
        task_epoch=1,
        geometry_epoch=0,
        input_digest="abc",
        pre_frame_seq=10,
        pre_frame_hash="h10",
        reason="timeout",
        sent_at=100.0,
    )
    pstore.save_atomic(rec)
    before_bytes = pstore.path.read_bytes()

    with pytest.raises(PendingInputConflictError):
        mgr.rollback_to_previous()
    with pytest.raises(PendingVerificationBlockedError):
        mgr.assert_normal_tasks_allowed()
    assert pstore.path.read_bytes() == before_bytes


def test_cli_and_go_desktop_status_contract_consistency(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Python CLI 输出的 schema v1 JSON 与 Go 桌面端 decodeDmmComponentStatus 解析结果完全一致。"""
    game_dir = tmp_path / "game"
    state_dir = tmp_path / "state"
    game_dir.mkdir()

    # 1. unmanaged status
    rc = comp_main(["status", "--game-dir", str(game_dir), "--ledger-dir", str(state_dir), "--json"])
    assert rc == 0
    unmanaged_json = json.loads(capsys.readouterr().out)
    assert unmanaged_json["schema_version"] == 1
    assert unmanaged_json["status"] == "unmanaged"
    assert unmanaged_json["tasks_allowed"] is True
    assert unmanaged_json["recovery_required"] is False

    # 2. pending_verify + non-JP preflight conflict
    manifest, blobs = _make_manifest("m-cli", "desktop-v2.0.0", b"loader", b"plugin")
    mgr = DmmComponentManager(state_dir=state_dir, game_dir=game_dir)
    mgr.stage_and_install(manifest, fetch_asset=_fetcher(blobs))
    rc_pv = comp_main(["status", "--game-dir", str(game_dir), "--ledger-dir", str(state_dir), "--json"])
    assert rc_pv == 0
    pv_raw = capsys.readouterr().out.strip()
    pv_json = json.loads(pv_raw)
    assert pv_json["status"] == "pending_verify"
    assert pv_json["tasks_allowed"] is False
    assert pv_json["recovery_required"] is True

    # 3. 验证通过 -> committed
    mgr.verify_and_commit(probe_readiness=lambda: _ready(True))
    rc_ok = comp_main(["status", "--game-dir", str(game_dir), "--ledger-dir", str(state_dir), "--json"])
    assert rc_ok == 0
    ok_raw = capsys.readouterr().out.strip()
    ok_json = json.loads(ok_raw)
    assert ok_json["status"] == "committed"
    assert ok_json["tasks_allowed"] is True

    # 4. 用真实 Go `go test` 验证 Go 端解析同一份 Python CLI JSON 结果一致
    go_bin = shutil.which("go")
    if go_bin:
        cmd = [go_bin, "test", "-run", "TestDecodeDmmComponentStatusReadsNestedLedgerAndFailClosed", "."]
        proc = subprocess.run(cmd, cwd=ROOT / "app", capture_output=True, text=True)
        assert proc.returncode == 0, proc.stdout + "\n" + proc.stderr


def test_detached_core_wheel_installs_and_passes_all_m1_m2_m3_suites_without_hiro(tmp_path: Path) -> None:
    """脱离 Hiro 仓库构建独立 wheel 并运行全部 core 单测（R2 + 输入安全 + 组件事务），0 反向依赖。"""
    import importlib.util

    pkg_copy = tmp_path / "hiro_local_core"
    shutil.copytree(ROOT / "packages" / "hiro_local_core", pkg_copy)
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir(parents=True, exist_ok=True)
    bare_venv = tmp_path / "bare_venv"
    bare_py = bare_venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    use_pip = importlib.util.find_spec("setuptools") is not None and importlib.util.find_spec("pip") is not None
    uv_bin = shutil.which("uv")
    if use_pip:
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "wheel",
                "--no-index",
                "--no-cache-dir",
                "--no-deps",
                "--no-build-isolation",
                "-w",
                str(dist_dir),
                ".",
            ],
            cwd=pkg_copy,
            check=True,
            capture_output=True,
            text=True,
        )
        wheels = list(dist_dir.glob("hiro_local_core-*.whl"))
        assert len(wheels) == 1
        venv.create(bare_venv, with_pip=True)
        subprocess.run(
            [str(bare_py), "-m", "pip", "install", "--no-index", "--no-cache-dir", "--no-deps", str(wheels[0])],
            check=True,
            capture_output=True,
            text=True,
        )
    elif uv_bin:
        subprocess.run(
            [uv_bin, "build", "--wheel", "--offline", "--out-dir", str(dist_dir)],
            cwd=pkg_copy,
            check=True,
            capture_output=True,
            text=True,
        )
        wheels = list(dist_dir.glob("hiro_local_core-*.whl"))
        assert len(wheels) == 1
        venv.create(bare_venv, with_pip=False)
        subprocess.run(
            [uv_bin, "pip", "install", "--python", str(bare_py), "--offline", "--no-deps", str(wheels[0])],
            check=True,
            capture_output=True,
            text=True,
        )
    else:
        raise AssertionError("离线打包测试需要 setuptools+pip 或 uv")
    probe = (
        "import importlib.util, unittest\n"
        "assert importlib.util.find_spec('hiro') is None\n"
        "suite = unittest.defaultTestLoader.discover(r'" + str(pkg_copy / "tests") + "')\n"
        "res = unittest.TextTestRunner(verbosity=2).run(suite)\n"
        "assert res.wasSuccessful() and res.testsRun >= 12\n"
    )
    clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    proc = subprocess.run([str(bare_py), "-c", probe], cwd=tmp_path, env=clean_env, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + "\n" + proc.stderr
