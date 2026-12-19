"""DMM 组件固定清单、暂存校验安装、待验证重启、自动回滚与降级用户改动保护测试（任务 4）。"""

from __future__ import annotations

import hashlib
from pathlib import Path

from hiro.devices.dmm_components import (
    BASELINE_MANIFEST_V0_1_0,
    AssetChecksumError,
    AssetSpec,
    ComponentManifest,
    DmmComponentManager,
    GameRunningConflictError,
    PendingVerificationBlockedError,
    ThirdPartyConflictError,
    UserModifiedConflictError,
)
from hiro.devices.gaku_autotools import ReadinessReport

import pytest


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_manifest(
    manifest_id: str,
    runtime_version: str,
    loader_bytes: bytes,
    plugin_bytes: bytes,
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
        capabilities=frozenset(
            {
                "present_capture",
                "unity_ui_snapshot",
                "virtual_input",
                "virtual_input_ready_signal",
                "bound_graceful_exit",
                "input_text",
                "input_backspace",
                "r2_exam_direct",
            }
        ),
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


def test_baseline_manifest_reports_missing_switch_capabilities() -> None:
    missing = BASELINE_MANIFEST_V0_1_0.missing_switch_capabilities()
    assert BASELINE_MANIFEST_V0_1_0.eligible_for_switch() is False
    assert "input_text" in missing
    assert "input_backspace" in missing
    assert "r2_exam_direct" in missing
    assert "bound_graceful_exit" in missing


def test_first_install_pending_verify_restart_commit_and_downgrade(tmp_path: Path) -> None:
    game_dir = tmp_path / "game"
    state_dir = tmp_path / "state"
    game_dir.mkdir()
    (game_dir / "gakumas.exe").write_bytes(b"exe")

    m1, blobs1 = _make_manifest("m1", "desktop-v2.0.0", b"loader-v1", b"plugin-v1")
    mgr = DmmComponentManager(state_dir=state_dir, game_dir=game_dir)

    # 1. 首次安装 -> pending_verify，阻止普通任务启动
    ledger = mgr.stage_and_install(m1, fetch_asset=_fetcher(blobs1), previous_runtime_version="desktop-v1.9.0")
    assert ledger["status"] == "pending_verify"
    assert (game_dir / "version.dll").read_bytes() == b"loader-v1"
    with pytest.raises(PendingVerificationBlockedError):
        mgr.assert_normal_tasks_allowed()

    # 2. 登录中断 / UAC 取消 -> 保留 pending_verify，重启助手仍保持待验证
    deferred = mgr.verify_and_commit(probe_readiness=lambda: _ready(True), defer_reason="uac_cancelled")
    assert deferred["status"] == "pending_verify"
    after_restart = mgr.recover_unfinished_transaction()
    assert after_restart is not None and after_restart["status"] == "pending_verify"

    # 3. 下次启动就绪验证通过 -> 原子提交 committed，允许正常任务
    committed = mgr.verify_and_commit(probe_readiness=lambda: _ready(True))
    assert committed["status"] == "committed"
    mgr.assert_normal_tasks_allowed()

    # 4. 首次引入 GakuAutoTools 后降级退回旧版 -> 原本不存在的文件全部清理，恢复上一套运行环境
    rolled = mgr.rollback_to_previous()
    assert rolled["status"] == "rolled_back"
    assert rolled["active_runtime_version"] == "desktop-v1.9.0"
    assert not (game_dir / "version.dll").exists()
    assert not (game_dir / "GakuLoader" / "plugins" / "GakuAutoTools.dll").exists()
    assert (game_dir / "gakumas.exe").read_bytes() == b"exe"


def test_existing_upgrade_verify_failure_auto_rollbacks_and_user_mod_protected(tmp_path: Path) -> None:
    game_dir = tmp_path / "game"
    state_dir = tmp_path / "state"
    game_dir.mkdir()

    m1, blobs1 = _make_manifest("m1", "desktop-v2.0.0", b"loader-v1", b"plugin-v1")
    m2, blobs2 = _make_manifest("m2", "desktop-v2.1.0", b"loader-v2", b"plugin-v2")
    mgr = DmmComponentManager(state_dir=state_dir, game_dir=game_dir)

    mgr.stage_and_install(m1, fetch_asset=_fetcher(blobs1), previous_runtime_version="desktop-v1.9.0")
    mgr.verify_and_commit(probe_readiness=lambda: _ready(True))

    # 升级到 m2 但就绪验证明确失败 -> 自动恢复 m1 文件与版本
    mgr.stage_and_install(m2, fetch_asset=_fetcher(blobs2))
    restored = mgr.verify_and_commit(probe_readiness=lambda: _ready(False), verify_restored=lambda: True)
    assert restored["status"] == "rolled_back"
    assert (game_dir / "version.dll").read_bytes() == b"loader-v1"
    assert (game_dir / "GakuLoader" / "plugins" / "GakuAutoTools.dll").read_bytes() == b"plugin-v1"

    # 重新升级并提交 m2 后，用户自行修改了 GakuAutoTools.dll -> 降级时原样保留并报告冲突
    mgr.stage_and_install(m2, fetch_asset=_fetcher(blobs2), takeover_conflicts=True)
    mgr.verify_and_commit(probe_readiness=lambda: _ready(True))
    (game_dir / "GakuLoader" / "plugins" / "GakuAutoTools.dll").write_bytes(b"user-custom-build")

    with pytest.raises(UserModifiedConflictError) as mod_exc:
        mgr.rollback_to_previous()
    assert "GakuLoader/plugins/GakuAutoTools.dll" in mod_exc.value.modified_paths
    assert (game_dir / "GakuLoader" / "plugins" / "GakuAutoTools.dll").read_bytes() == b"user-custom-build"


def test_third_party_conflict_checksum_error_and_mid_swap_crash_recovery(tmp_path: Path) -> None:
    game_dir = tmp_path / "game"
    state_dir = tmp_path / "state"
    game_dir.mkdir()
    (game_dir / "version.dll").write_bytes(b"third-party-loader")

    m1, blobs1 = _make_manifest("m1", "desktop-v2.0.0", b"loader-v1", b"plugin-v1")
    mgr = DmmComponentManager(state_dir=state_dir, game_dir=game_dir)

    # 游戏运行中拒绝安装
    with pytest.raises(GameRunningConflictError):
        mgr.stage_and_install(m1, fetch_asset=_fetcher(blobs1), is_game_or_task_running=lambda: True)

    # 第三方 version.dll 冲突：未授权接管时阻止并列出文件
    with pytest.raises(ThirdPartyConflictError) as conf_exc:
        mgr.stage_and_install(m1, fetch_asset=_fetcher(blobs1), takeover_conflicts=False)
    assert "version.dll" in conf_exc.value.conflicts

    # 非原版日文插件（localify）强制阻塞
    (game_dir / "gakumas-localify.dll").write_bytes(b"cn-patch")
    with pytest.raises(ThirdPartyConflictError) as jp_exc:
        mgr.stage_and_install(m1, fetch_asset=_fetcher(blobs1), takeover_conflicts=True)
    assert jp_exc.value.non_jp_conflict is True
    (game_dir / "gakumas-localify.dll").unlink()

    # SHA256 校验失败拒绝写入
    bad_blobs = {"version.dll": b"corrupted", "GakuAutoTools.dll": b"plugin-v1"}
    with pytest.raises(AssetChecksumError):
        mgr.stage_and_install(m1, fetch_asset=_fetcher(bad_blobs), takeover_conflicts=True)
    assert (game_dir / "version.dll").read_bytes() == b"third-party-loader"

    # 模拟替换中途崩溃（applying）-> 助手重启自动恢复原第三方文件
    with pytest.raises(OSError):
        mgr.stage_and_install(
            m1,
            fetch_asset=_fetcher(blobs1),
            takeover_conflicts=True,
            fail_after_first_write=True,
        )
    assert mgr.load_ledger()["status"] == "applying"
    recovered = mgr.recover_unfinished_transaction()
    assert recovered is not None and recovered["status"] == "rolled_back"
    assert (game_dir / "version.dll").read_bytes() == b"third-party-loader"
    assert not (game_dir / "GakuLoader" / "plugins" / "GakuAutoTools.dll").exists()


def test_config_updates_utf8_bom_rollback_and_user_mod_guard(tmp_path: Path) -> None:
    game_dir = tmp_path / "game"
    state_dir = tmp_path / "state"
    game_dir.mkdir()
    ini_path = game_dir / "gakuloader.ini"
    # 带 UTF-8 BOM 的已有配置，含用户自定义项
    ini_path.write_text("\ufeff[General]\ncustom_flag = keep_me\n\n[GakuAutoTools]\nport = 17171\n", encoding="utf-8")

    base_manifest, blobs = _make_manifest("m-cfg", "desktop-v2.0.0", b"loader-v1", b"plugin-v1")
    manifest = ComponentManifest(
        manifest_id=base_manifest.manifest_id,
        runtime_version=base_manifest.runtime_version,
        assets=base_manifest.assets,
        capabilities=base_manifest.capabilities,
        config_updates={"gakuloader.ini": {"GakuAutoTools.port": "17170", "GakuAutoTools.token": "tok-123"}},
    )
    mgr = DmmComponentManager(state_dir=state_dir, game_dir=game_dir)
    mgr.stage_and_install(manifest, fetch_asset=_fetcher(blobs), previous_runtime_version="desktop-v1.9.0")
    mgr.verify_and_commit(
        probe_readiness=lambda: ReadinessReport(
            plugin_healthy=True,
            window_found=True,
            ui_readable=True,
            first_frame_valid=True,
            virtual_input_ready=True,
            session_bound=True,
        )
    )
    installed_text = ini_path.read_text(encoding="utf-8")
    assert "custom_flag = keep_me" in installed_text
    assert "port = 17170" in installed_text
    assert "token = tok-123" in installed_text

    # 用户事后修改了受管配置键 -> 回滚拒绝并原样保留
    ini_path.write_text(installed_text.replace("port = 17170", "port = 19999"), encoding="utf-8")
    with pytest.raises(UserModifiedConflictError) as mod_exc:
        mgr.rollback_to_previous()
    assert any("gakuloader.ini[GakuAutoTools.port]" in p for p in mod_exc.value.modified_paths)
    assert "port = 19999" in ini_path.read_text(encoding="utf-8")

    # 恢复原安装值后回滚 -> 精确还原旧 port、移除新增 token、保留 custom_flag
    ini_path.write_text(installed_text, encoding="utf-8")
    mgr.rollback_to_previous()
    restored_text = ini_path.read_text(encoding="utf-8")
    assert "custom_flag = keep_me" in restored_text
    assert "port = 17171" in restored_text
    assert "token" not in restored_text


def test_file_lock_running_conflict_and_auto_discover_game_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import json
    import shutil

    from hiro.devices.dmm_components import GameRunningConflictError, discover_dmm_game_dir
    from hiro.devices.dmm_components import main as comp_main

    game_dir = tmp_path / "game"
    state_dir = tmp_path / "state"
    game_dir.mkdir()
    manifest, blobs = _make_manifest("m-lock", "desktop-v2.0.0", b"loader", b"plugin")
    mgr = DmmComponentManager(state_dir=state_dir, game_dir=game_dir)

    # 1. 游戏仍在运行 -> 拒绝修改游戏目录
    with pytest.raises(GameRunningConflictError):
        mgr.preflight_check(manifest, is_game_or_task_running=lambda: True)

    # 2. 文件锁（写目标文件时遇 PermissionError）-> 中断后可通过 recover_unfinished_transaction 清理恢复
    orig_copy2 = shutil.copy2
    calls = [0]

    def locked_copy2(src, dst, *a, **kw):
        calls[0] += 1
        if calls[0] == 2:
            raise PermissionError("file locked by antivirus or process")
        return orig_copy2(src, dst, *a, **kw)

    monkeypatch.setattr(shutil, "copy2", locked_copy2)
    with pytest.raises(PermissionError):
        mgr.stage_and_install(manifest, fetch_asset=_fetcher(blobs))
    monkeypatch.undo()
    assert mgr.load_ledger()["status"] == "applying"
    assert (game_dir / "version.dll").exists()
    recovered = mgr.recover_unfinished_transaction()
    assert recovered["status"] == "rolled_back"
    assert not (game_dir / "version.dll").exists()

    # 3. 从 dmmgame.cnf 自动解析游戏目录并走 CLI status
    appdata = tmp_path / "appdata"
    cnf = appdata / "dmmgameplayer5" / "dmmgame.cnf"
    cnf.parent.mkdir(parents=True)
    cnf.write_text(
        json.dumps({"contents": [{"productId": "gakumas", "detail": {"path": str(game_dir)}}]}),
        encoding="utf-8",
    )
    assert discover_dmm_game_dir({"APPDATA": str(appdata)}) == game_dir
    monkeypatch.setenv("APPDATA", str(appdata))
    monkeypatch.delenv("HIRO_DMM_GAME_DIR", raising=False)
    assert comp_main(["status", "--ledger-dir", str(state_dir), "--json"]) == 0


def test_task_admission_gate_install_lease_and_rollback_game_running_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import argparse
    import sys

    from hiro.cli import cmd_run
    from hiro.cli.registry import CliError
    from hiro.cli.service import Manager
    from hiro.devices.dmm_components import assert_dmm_tasks_allowed
    from hiro.devices.dmm_lifecycle import DmmOperationLease, OperationLeaseBusyError
    from hiro.runtime import play

    home = tmp_path / "home"
    game_dir = tmp_path / "game"
    state_dir = home / "dmm-ledger"
    game_dir.mkdir(parents=True)
    home.mkdir(parents=True)
    monkeypatch.setenv("HIRO_HOME", str(home))
    monkeypatch.setenv("HIRO_DEVICE", "dmm-gaku")
    monkeypatch.setattr(sys, "platform", "win32")

    manifest, blobs = _make_manifest("m-gate", "desktop-v2.0.0", b"loader", b"plugin")
    mgr = DmmComponentManager(state_dir=state_dir, game_dir=game_dir)

    # 1. 组件安装与回滚共用同一安装目录的操作权租约（默认 HIRO_HOME/locks）
    with (
        DmmOperationLease(game_dir, owner_token="other-op"),
        pytest.raises(OperationLeaseBusyError),
    ):
        mgr.stage_and_install(manifest, fetch_asset=_fetcher(blobs), is_game_or_task_running=lambda: False)

    # 2. 进入 pending_verify 后阻止常规任务（assert / service / cli / runtime.play）
    mgr.stage_and_install(manifest, fetch_asset=_fetcher(blobs), is_game_or_task_running=lambda: False)
    with pytest.raises(PendingVerificationBlockedError):
        assert_dmm_tasks_allowed(home)

    svc = Manager(home)
    res = svc.start("hajime", {"command": "new"})
    assert res["ok"] is False and res["error"]["code"] == "dmm_pending_verify"

    with pytest.raises(CliError) as cli_exc:
        cmd_run._precheck({"kind": "hajime", "command": "new", "idol": "i_card-skin-shro-3-007"})
    assert cli_exc.value.code == "dmm_pending_verify"

    from hiro import formation_env

    monkeypatch.setattr(formation_env, "SUPPORT_SET", 1)
    monkeypatch.setattr(formation_env, "MEMORY_SET", 1)
    rc = play.run(argparse.Namespace(command="new", mode="main", idol="i_card-skin-shro-3-007"), session=object())
    assert rc == 3

    # 3. 回滚前同样要求确认游戏已退出且持有操作权租约
    mgr.verify_and_commit(probe_readiness=lambda: _ready(True))
    assert_dmm_tasks_allowed(home)
    with pytest.raises(GameRunningConflictError):
        mgr.rollback_to_previous(is_game_or_task_running=lambda: True)
    with (
        DmmOperationLease(game_dir, owner_token="other-op"),
        pytest.raises(OperationLeaseBusyError),
    ):
        mgr.rollback_to_previous(is_game_or_task_running=lambda: False)
    rolled = mgr.rollback_to_previous(is_game_or_task_running=lambda: False)
    assert rolled["status"] == "rolled_back"


def test_stage_install_blocks_when_unfinished_transaction_exists(tmp_path: Path) -> None:
    game_dir = tmp_path / "game"
    state_dir = tmp_path / "state"
    game_dir.mkdir()
    m1, blobs1 = _make_manifest("m1", "desktop-v2.0.0", b"loader-v1", b"plugin-v1")
    m2, blobs2 = _make_manifest("m2", "desktop-v2.1.0", b"loader-v2", b"plugin-v2")
    mgr = DmmComponentManager(state_dir=state_dir, game_dir=game_dir)

    mgr.stage_and_install(m1, fetch_asset=_fetcher(blobs1))
    with pytest.raises(PendingVerificationBlockedError):
        mgr.stage_and_install(m2, fetch_asset=_fetcher(blobs2), takeover_conflicts=True)
    assert (game_dir / "version.dll").read_bytes() == b"loader-v1"

    # 连续两次回滚：第二次幂等无副作用且磁盘状态完全一致
    first_roll = mgr.rollback_to_previous()
    assert first_roll["status"] == "rolled_back"
    second_roll = mgr.rollback_to_previous()
    assert second_roll["status"] == "rolled_back"
    assert second_roll.get("idempotent_noop") is True
    assert not (game_dir / "version.dll").exists()


def test_rollback_aborts_before_disk_mutation_when_backup_missing(tmp_path: Path) -> None:
    from hiro.devices.dmm_components import OldCombinationUnverifiableError

    game_dir = tmp_path / "game"
    state_dir = tmp_path / "state"
    game_dir.mkdir()
    (game_dir / "version.dll").write_bytes(b"orig-loader")
    ini_path = game_dir / "gakuloader.ini"
    ini_path.write_text("[GakuAutoTools]\nport = 17171\n", encoding="utf-8")

    base_manifest, blobs = _make_manifest("m-cfg", "desktop-v2.0.0", b"loader-v1", b"plugin-v1")
    manifest = ComponentManifest(
        manifest_id=base_manifest.manifest_id,
        runtime_version=base_manifest.runtime_version,
        assets=base_manifest.assets,
        capabilities=base_manifest.capabilities,
        config_updates={"gakuloader.ini": {"GakuAutoTools.port": "17170"}},
    )
    mgr = DmmComponentManager(state_dir=state_dir, game_dir=game_dir)
    ledger = mgr.stage_and_install(manifest, fetch_asset=_fetcher(blobs), takeover_conflicts=True)

    # 删除原版备份文件 -> 回滚必须在修改配置键或任何文件前中止并阻断后续任务
    backup_file = Path(ledger["backup_dir"]) / "version.dll"
    backup_file.unlink()

    with pytest.raises(OldCombinationUnverifiableError):
        mgr.rollback_to_previous()
    assert "port = 17170" in ini_path.read_text(encoding="utf-8")
    assert (game_dir / "version.dll").read_bytes() == b"loader-v1"
    with pytest.raises(PendingVerificationBlockedError):
        mgr.assert_normal_tasks_allowed()


def test_direct_rollback_from_applying_does_not_misreport_unwritten_files(tmp_path: Path) -> None:
    game_dir = tmp_path / "game"
    state_dir = tmp_path / "state"
    game_dir.mkdir()
    (game_dir / "version.dll").write_bytes(b"orig")

    m1, blobs1 = _make_manifest("m1", "desktop-v2.0.0", b"loader-v1", b"plugin-v1")
    mgr = DmmComponentManager(state_dir=state_dir, game_dir=game_dir)

    with pytest.raises(OSError):
        mgr.stage_and_install(m1, fetch_asset=_fetcher(blobs1), takeover_conflicts=True, fail_after_first_write=True)
    assert mgr.load_ledger()["status"] == "applying"

    rolled = mgr.rollback_to_previous()
    assert rolled["status"] == "rolled_back"
    assert (game_dir / "version.dll").read_bytes() == b"orig"
    assert not (game_dir / "GakuLoader" / "plugins" / "GakuAutoTools.dll").exists()
