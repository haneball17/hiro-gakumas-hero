"""H5 tests: G1 DLL manifest binding, HIRO_DMM_LOCALE precedence & isolation, doctor redaction, fault injection, play.ps1."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from hiro.cli import cmd_doctor, cmd_run, play_prefs
from hiro.cli.jobs import KINDS, Job, jobs_dir, resume_chain
from hiro.cli.registry import CliError
from hiro.devices.dmm_components import (
    BASELINE_MANIFEST_V0_1_0,
    DMM_STAGE_LABELS,
    GAKU_AUTOTOOLS_ZH_CANDIDATE_ASSET,
    GAKU_AUTOTOOLS_ZH_DLL_SHA256,
    GAKU_AUTOTOOLS_ZH_DLL_SIZE,
    GAKU_AUTOTOOLS_ZH_VERSION,
    HOSTED_ZH_CANDIDATE_MANIFEST,
    HOSTED_ZH_FULL_CANDIDATE_MANIFEST,
    AssetSpec,
    ComponentManifest,
    DmmComponentManager,
    PendingVerificationBlockedError,
    UserModifiedConflictError,
    assert_dmm_tasks_allowed,
    classify_dmm_stage,
    redact_diagnostic_payload,
)
from hiro.devices.dmm_components import main as comp_main
from hiro_local.store.component_store import sha256_file

import pytest

VERIFIED_G1_DLL = Path(r"D:\code\hiro-migration\GakuAutoTools\build\native\GakuAutoTools.dll")
EXPECTED_G1_SHA256 = "f8a2d12ab190d89a402fa2a83cd7d9ed117b749631abe1e9ef440d98c733e504"
EXPECTED_G1_SIZE = 799232


# ------------------------------------------------------------------ 1. Verified G1 manifest binding


def test_g1_autotools_asset_and_full_hosted_manifest() -> None:
    assert GAKU_AUTOTOOLS_ZH_VERSION == "3d888fa"
    assert GAKU_AUTOTOOLS_ZH_DLL_SIZE == EXPECTED_G1_SIZE
    assert GAKU_AUTOTOOLS_ZH_DLL_SHA256 == EXPECTED_G1_SHA256
    assert GAKU_AUTOTOOLS_ZH_CANDIDATE_ASSET.asset_filename == "GakuAutoTools.dll"
    assert GAKU_AUTOTOOLS_ZH_CANDIDATE_ASSET.sha256 == EXPECTED_G1_SHA256
    assert GAKU_AUTOTOOLS_ZH_CANDIDATE_ASSET.download_url == ""
    assert GAKU_AUTOTOOLS_ZH_CANDIDATE_ASSET.target_files == {"": "GakuLoader/plugins/GakuAutoTools.dll"}

    # Full manifest binds all 3 verified assets; baseline and 2-asset manifest remain untouched.
    assert [a.name for a in HOSTED_ZH_FULL_CANDIDATE_MANIFEST.assets] == [
        "GakuLoader",
        "GakuAutoTools",
        "GakuLocalify",
    ]
    assert [a.name for a in HOSTED_ZH_CANDIDATE_MANIFEST.assets] == ["GakuLoader", "GakuLocalify"]
    assert BASELINE_MANIFEST_V0_1_0.manifest_id == "dmm-baseline-gl1.1.0-gat0.1.0"
    assert BASELINE_MANIFEST_V0_1_0.config_updates == {}

    if VERIFIED_G1_DLL.is_file():
        assert VERIFIED_G1_DLL.stat().st_size == EXPECTED_G1_SIZE
        assert sha256_file(VERIFIED_G1_DLL) == EXPECTED_G1_SHA256


# ------------------------------------------------------------------ 2. dmm_components CLI & stage labels


def test_dmm_components_cli_locale_stage_labels_and_fail_closed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    game_dir = tmp_path / "game"
    ledger_dir = tmp_path / "ledger"
    game_dir.mkdir()
    ledger_dir.mkdir()

    # zh-CN on empty game dir -> 未安装
    rc = comp_main(
        ["preflight", "--game-dir", str(game_dir), "--ledger-dir", str(ledger_dir), "--locale", "zh-CN", "--json"]
    )
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["locale"] == "zh-CN"
    assert data["stage"] == "not_installed"
    assert data["stage_label"] == "未安装"
    assert data["diagnosis"]["stage_label"] == "未安装"

    # Invalid locale rejected with exit code 2 & fail-closed JSON
    rc_bad = comp_main(
        ["status", "--game-dir", str(game_dir), "--ledger-dir", str(ledger_dir), "--locale", "zh-TW", "--json"]
    )
    assert rc_bad == 2
    bad_data = json.loads(capsys.readouterr().out)
    assert bad_data["ok"] is False
    assert bad_data["tasks_allowed"] is False
    assert bad_data["stage"] == "manual_required"
    assert bad_data["stage_label"] == "需要人工接管"
    assert bad_data["error_type"] == "InvalidLocaleError"

    # Unknown phase ALWAYS fails closed to 需要人工接管
    stage, label = classify_dmm_stage(phase="alien_future_phase", locale="zh-CN", tasks_allowed=True)
    assert stage == "manual_required"
    assert label == "需要人工接管"

    # Verify all 6 canonical labels exist
    assert set(DMM_STAGE_LABELS.values()) == {
        "未安装",
        "插件未激活",
        "翻译资源未就绪",
        "画面未核对",
        "可以运行",
        "需要人工接管",
    }


# ------------------------------------------------------------------ 3. play_prefs precedence & validation


def test_play_prefs_locale_precedence_and_validation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HIRO_DMM_LOCALE", raising=False)
    # Default when settings.json missing
    assert play_prefs.resolve_locale_from_settings(tmp_path) == ("ja", "default")
    assert play_prefs.env_from_settings(tmp_path)["HIRO_DMM_LOCALE"] == "ja"

    # Settings zh-CN when env unset
    (tmp_path / "settings.json").write_text(json.dumps({"dmm_locale": "zh-CN"}), encoding="utf-8")
    assert play_prefs.resolve_locale_from_settings(tmp_path) == ("zh-CN", "settings")
    assert play_prefs.env_from_settings(tmp_path)["HIRO_DMM_LOCALE"] == "zh-CN"

    # Explicit env overrides settings.json
    monkeypatch.setenv("HIRO_DMM_LOCALE", "ja")
    assert play_prefs.resolve_locale_from_settings(tmp_path) == ("ja", "env")
    assert play_prefs.env_from_settings(tmp_path)["HIRO_DMM_LOCALE"] == "ja"

    # Invalid env raises ValueError
    monkeypatch.setenv("HIRO_DMM_LOCALE", "en-US")
    with pytest.raises(ValueError, match="HIRO_DMM_LOCALE"):
        play_prefs.env_from_settings(tmp_path)

    # Invalid settings raises ValueError when env unset
    monkeypatch.delenv("HIRO_DMM_LOCALE", raising=False)
    (tmp_path / "settings.json").write_text(json.dumps({"dmm_locale": "zh-TW"}), encoding="utf-8")
    with pytest.raises(ValueError, match="HIRO_DMM_LOCALE"):
        play_prefs.env_from_settings(tmp_path)

    # Corrupt JSON fails closed with ValueError instead of silently defaulting to ja
    (tmp_path / "settings.json").write_text("{broken", encoding="utf-8")
    with pytest.raises(ValueError, match=r"settings\.json"):
        play_prefs.resolve_locale_from_settings(tmp_path)


# ------------------------------------------------------------------ 4. Per-job isolation & resume inheritance


def test_job_pins_locale_and_resume_inherits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HIRO_DEVICE", "dmm")
    monkeypatch.delenv("HIRO_DMM_LOCALE", raising=False)
    home = tmp_path / "home"
    home.mkdir()
    (home / "settings.json").write_text(json.dumps({"dmm_locale": "zh-CN"}), encoding="utf-8")

    # Create job 1 while settings = zh-CN
    job1 = Job(home, KINDS["hajime"], {"idol": "i_card-skin-shro-3-007"})
    assert job1.dmm_locale == "zh-CN"
    assert job1.params["dmm_locale"] == "zh-CN"
    job1.state = "failed"
    job1._save()

    # Change settings.json to ja (or even invalid!) -> job1 stays pinned to zh-CN
    (home / "settings.json").write_text(json.dumps({"dmm_locale": "ja"}), encoding="utf-8")
    assert job1.child_env()["HIRO_DMM_LOCALE"] == "zh-CN"

    # Resume job 2 with no explicit env/param -> inherits zh-CN from job1
    chained = resume_chain(jobs_dir(home), home / "work" / "traces", "hajime", {"command": "resume"})
    assert chained["dmm_locale"] == "zh-CN"
    job2 = Job(home, KINDS["hajime"], {"command": "resume"})
    assert job2.dmm_locale == "zh-CN"
    assert job2.child_env()["HIRO_DMM_LOCALE"] == "zh-CN"

    # External environment changes must not switch languages in the middle of a run.
    monkeypatch.setenv("HIRO_DMM_LOCALE", "ja")
    job3 = Job(home, KINDS["hajime"], {"command": "resume"})
    assert job3.dmm_locale == "zh-CN"
    assert job3.child_env()["HIRO_DMM_LOCALE"] == "zh-CN"
    with pytest.raises(ValueError, match="dmm_locale"):
        Job(home, KINDS["hajime"], {"command": "resume", "dmm_locale": "ja"})

    # Invalid inherited locale fails loudly
    import time

    monkeypatch.delenv("HIRO_DMM_LOCALE", raising=False)
    bad_dir = jobs_dir(home) / "99999999-999999-bad1"
    bad_dir.mkdir(parents=True)
    (bad_dir / "job.json").write_text(
        json.dumps(
            {
                "id": "99999999-999999-bad1",
                "kind": "hajime",
                "state": "failed",
                "ended_at": time.time(),
                "params": {"dmm_locale": "jp"},
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="HIRO_DMM_LOCALE"):
        Job(home, KINDS["hajime"], {"command": "resume"})


def test_cmd_run_precheck_validates_locale(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HIRO_HOME", str(tmp_path))
    monkeypatch.setenv("HIRO_DEVICE", "dmm")
    monkeypatch.setenv("HIRO_DMM_LOCALE", "bad-loc")
    from hiro.cli import jobs

    monkeypatch.setattr(jobs.sys, "platform", "win32")
    with pytest.raises(CliError) as exc_info:
        cmd_run._precheck({"kind": "selftest"})
    assert exc_info.value.code == "bad_locale"


# ------------------------------------------------------------------ 5. cmd_doctor levels & strict redaction


def test_doctor_three_level_diagnosis_and_redaction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HIRO_HOME", str(tmp_path))
    monkeypatch.setenv("HIRO_DMM_LEDGER_DIR", str(tmp_path / "dmm-ledger"))
    monkeypatch.setenv("HIRO_DMM_LOCALE", "zh-CN")
    # Isolate unit test from host DMM Game Player installation (dmmgame.cnf)
    monkeypatch.setenv("HIRO_DMM_GAME_DIR", str(tmp_path / "no-game"))

    # 1. Fresh / not installed (no game dir, no ledger) -> 未安装；task 禁止放行
    diag_fresh = cmd_doctor.build_dmm_diagnosis(probe=False)
    assert diag_fresh["redacted"] is True
    assert diag_fresh["install"]["stage_label"] == "未安装"
    assert diag_fresh["session"]["stage_label"] == "未安装"
    assert diag_fresh["session"]["resource_ready"] is None
    assert diag_fresh["task"]["allowed"] is False
    assert "task" in diag_fresh and "install" in diag_fresh and "session" in diag_fresh

    # 1b. Resources directory exists but missing layout/index -> 翻译资源未就绪
    incomplete_game = tmp_path / "incomplete-game"
    (incomplete_game / "GakuLoader" / "PluginData" / "gakumas.localify").mkdir(parents=True)
    diag_missing_res = cmd_doctor.build_dmm_diagnosis(probe=False, game_dir=incomplete_game)
    assert diag_missing_res["session"]["resource_ready"] is False
    assert diag_missing_res["session"]["stage_label"] == "翻译资源未就绪"
    assert diag_missing_res["task"]["allowed"] is False

    # 1c. Resources ready & committed, but screen not yet probed -> 画面未核对
    ready_game = tmp_path / "ready-game"
    pd = ready_game / "GakuLoader" / "PluginData" / "gakumas.localify"
    pd.mkdir(parents=True)
    (pd / "layout.json").write_text(json.dumps({"layoutVersion": 2}), encoding="utf-8")
    (pd / "resource-index.json").write_text(
        json.dumps({"schemaVersion": 1, "activeTranslation": {"id": "p1", "source": "pack"}}),
        encoding="utf-8",
    )
    diag_unverified = cmd_doctor.build_dmm_diagnosis(
        probe=False,
        ledger_summary={"status": "committed", "phase": "committed"},
        game_dir=ready_game,
    )
    assert diag_unverified["install"]["stage_label"] == "可以运行"
    assert diag_unverified["session"]["resource_ready"] is True
    assert diag_unverified["session"]["stage_label"] == "画面未核对"
    assert diag_unverified["task"]["allowed"] is False

    # 2. Plugin not active when probed
    diag_no_plugin = cmd_doctor.build_dmm_diagnosis(
        probe=True,
        platform_item={
            "ok": False,
            "readiness": {"plugin_healthy": False, "first_frame_valid": False, "session_bound": False},
        },
        ledger_summary={
            "status": "committed",
            "phase": "committed",
            "previous_runtime_version": "v1",
            "verified_version": "v2",
        },
        game_dir=ready_game,
    )
    assert diag_no_plugin["session"]["stage_label"] == "插件未激活"
    assert diag_no_plugin["task"]["failure_stage"] == "session"
    assert diag_no_plugin["install"]["version_changes"] == ["v1->v2"]

    # 2b. Fully verified (committed + resources ready + plugin active + screen verified) -> 可以运行
    diag_verified = cmd_doctor.build_dmm_diagnosis(
        probe=True,
        platform_item={
            "ok": True,
            "readiness": {"plugin_healthy": True, "first_frame_valid": True, "session_bound": True},
        },
        ledger_summary={"status": "committed", "phase": "committed"},
        game_dir=ready_game,
    )
    assert diag_verified["install"]["stage_label"] == "可以运行"
    assert diag_verified["session"]["stage_label"] == "可以运行"
    assert diag_verified["task"]["stage_label"] == "可以运行"
    assert diag_verified["task"]["allowed"] is True

    # 2c. P2-4: probe failed without readiness must NOT report task.stage=ready while allowed=False
    diag_probe_fail = cmd_doctor.build_dmm_diagnosis(
        probe=True,
        platform_item={"ok": False},
        ledger_summary={"status": "unmanaged", "phase": "unmanaged"},
        locale="ja",
    )
    assert diag_probe_fail["task"]["allowed"] is False
    assert diag_probe_fail["task"]["stage"] != "ready"
    assert diag_probe_fail["session"]["block_reason"] == "probe_failed"

    # 2d. P2-5: failure_stage attributes install when install_stage already holds the failure
    diag_inst_res = cmd_doctor.build_dmm_diagnosis(
        probe=False,
        ledger_summary={"status": "committed", "phase": "committed"},
        game_dir=incomplete_game,
    )
    assert diag_inst_res["install"]["stage"] == "resources_not_ready"
    assert diag_inst_res["task"]["stage"] == "resources_not_ready"
    assert diag_inst_res["task"]["failure_stage"] == "install"

    # 3. Corrupt ledger fails closed to 需要人工接管
    ledger_dir = tmp_path / "dmm-ledger"
    ledger_dir.mkdir(parents=True, exist_ok=True)
    (ledger_dir / "dmm-install-ledger.json").write_text("{corrupt", encoding="utf-8")
    diag_corrupt = cmd_doctor.build_dmm_diagnosis(probe=False)
    assert diag_corrupt["install"]["stage_label"] == "需要人工接管"
    assert diag_corrupt["install"]["block_reason"] == "corrupt_ledger"
    assert diag_corrupt["task"]["allowed"] is False

    # 4. Strict redaction strips secrets, account IDs, snapshots, screenshots, master DB, and full user paths
    dirty: dict[str, Any] = {
        "api_key": "sk-secret-12345",
        "token": "tok-abc",
        "password": "pw",
        "account_id": "player-99999",
        "screenshot": b"PNGDATA",
        "raw_snapshot": {"tree": "secret"},
        "translation_pack": "zh-pack-raw",
        "master_db": r"C:\Users\alice\master\game.db",
        "game_dir": r"C:\Users\alice\Games\gakumas",
        "backup_path": r"C:\Users\alice\.hiro\dmm-ledger\dmm-backups\tx-1",
        "note": r"failed reading C:\Users\alice\AppData\Local\hiro\secret.json",
        "stage": "manual_required",
    }
    clean = redact_diagnostic_payload(dirty)
    serialized = json.dumps(clean, ensure_ascii=False)
    for forbidden in (
        "sk-secret-12345",
        "tok-abc",
        "player-99999",
        "zh-pack-raw",
        "game.db",
        r"C:\Users\alice",
        "raw_snapshot",
        "screenshot",
    ):
        assert forbidden not in serialized
    assert clean["stage"] == "manual_required"
    assert "<PATH>/" in clean["game_dir"]


# ------------------------------------------------------------------ 6. Simulated fault injections


def test_fault_injection_download_write_first_start_and_user_edit(tmp_path: Path) -> None:
    game_dir = tmp_path / "game"
    state_dir = tmp_path / "dmm-ledger"
    dl_dir = tmp_path / "dl"
    game_dir.mkdir()
    dl_dir.mkdir()
    (game_dir / "version.dll").write_bytes(b"original-loader")
    (game_dir / "GakuLoader" / "plugins").mkdir(parents=True)
    (game_dir / "GakuLoader" / "plugins" / "GakuAutoTools.dll").write_bytes(b"original-gat")

    new_loader = b"new-loader-v2"
    new_gat = b"new-gat-v2"
    import hashlib

    manifest = ComponentManifest(
        manifest_id="fault-test-v2",
        runtime_version="v2",
        assets=(
            AssetSpec(
                "GakuLoader", "v2", "version.dll", hashlib.sha256(new_loader).hexdigest(), "", {"": "version.dll"}
            ),
            AssetSpec(
                "GakuAutoTools",
                "v2",
                "GakuAutoTools.dll",
                hashlib.sha256(new_gat).hexdigest(),
                "",
                {"": "GakuLoader/plugins/GakuAutoTools.dll"},
            ),
        ),
        capabilities=frozenset({"present_capture", "unity_ui_snapshot", "virtual_input"}),
    )

    mgr = DmmComponentManager(state_dir=state_dir, game_dir=game_dir)

    # (a) Download failure leaves original files untouched
    def _fail_fetch(_asset: AssetSpec, _work: Path) -> Path:
        raise OSError("network timeout")

    with pytest.raises(OSError, match="network timeout"):
        mgr.stage_and_install(
            manifest,
            fetch_asset=_fail_fetch,
            takeover_conflicts=True,
            is_game_or_task_running=lambda: False,
        )
    assert (game_dir / "version.dll").read_bytes() == b"original-loader"
    assert (game_dir / "GakuLoader" / "plugins" / "GakuAutoTools.dll").read_bytes() == b"original-gat"

    def _ok_fetch(asset: AssetSpec, work: Path) -> Path:
        p = work / asset.asset_filename
        p.write_bytes(new_loader if asset.name == "GakuLoader" else new_gat)
        return p

    # (b) Write interruption mid-transaction -> recover rolls back cleanly
    with pytest.raises(OSError, match="模拟替换中途崩溃"):
        mgr.stage_and_install(
            manifest,
            fetch_asset=_ok_fetch,
            takeover_conflicts=True,
            is_game_or_task_running=lambda: False,
            fail_after_first_write=True,
        )
    mgr.recover_unfinished_transaction(is_game_or_task_running=lambda: False)
    assert (game_dir / "version.dll").read_bytes() == b"original-loader"
    assert (game_dir / "GakuLoader" / "plugins" / "GakuAutoTools.dll").read_bytes() == b"original-gat"

    # (c) Upgrade succeeds into pending_verify; deferred first-start stays pending_verify & blocks normal tasks
    mgr.stage_and_install(
        manifest,
        fetch_asset=_ok_fetch,
        takeover_conflicts=True,
        is_game_or_task_running=lambda: False,
    )
    from hiro.devices.gaku_autotools import ReadinessReport

    deferred_res = mgr.verify_and_commit(
        probe_readiness=lambda: ReadinessReport(
            plugin_healthy=False,
            window_found=False,
            ui_readable=False,
            first_frame_valid=False,
            virtual_input_ready=False,
            errors=["login interrupted"],
        ),
        defer_reason="login_interrupted",
    )
    assert deferred_res["status"] == "pending_verify"
    with pytest.raises(PendingVerificationBlockedError):
        assert_dmm_tasks_allowed(home=tmp_path, game_dir=game_dir)

    # (d) Rollback encountering player edit refuses silent overwrite & preserves player's file
    (game_dir / "GakuLoader" / "plugins" / "GakuAutoTools.dll").write_bytes(b"player-custom-edit")
    with pytest.raises(UserModifiedConflictError) as mod_exc:
        mgr.rollback_to_previous(is_game_or_task_running=lambda: False)
    assert any("GakuAutoTools.dll" in p for p in mod_exc.value.modified_paths)
    assert (game_dir / "GakuLoader" / "plugins" / "GakuAutoTools.dll").read_bytes() == b"player-custom-edit"

    # (e) Non-deferred failed first-start probe rolls back cleanly to original binaries
    (game_dir / "GakuLoader" / "plugins" / "GakuAutoTools.dll").write_bytes(new_gat)
    verify_res = mgr.verify_and_commit(
        probe_readiness=lambda: ReadinessReport(
            plugin_healthy=False,
            window_found=True,
            ui_readable=False,
            first_frame_valid=False,
            virtual_input_ready=False,
            errors=["plugin did not start"],
        ),
        is_game_running=lambda: False,
    )
    assert verify_res["status"] == "rolled_back"
    assert (game_dir / "version.dll").read_bytes() == b"original-loader"
    assert (game_dir / "GakuLoader" / "plugins" / "GakuAutoTools.dll").read_bytes() == b"original-gat"


# ------------------------------------------------------------------ 7. scripts/play.ps1 syntax check


def test_play_ps1_parses_cleanly_with_dmm_locale_param() -> None:
    script = Path(__file__).resolve().parents[1] / "scripts" / "play.ps1"
    ps_cmd = (
        f"$errors = $null; "
        f"$tokens = $null; "
        f"$ast = [System.Management.Automation.Language.Parser]::ParseFile('{script}', [ref]$tokens, [ref]$errors); "
        f"if ($errors.Count -gt 0) {{ $errors | ForEach-Object {{ $_.Message }}; exit 1 }}; "
        f"$hasParam = $ast.ParamBlock.Parameters.Name.VariablePath.UserPath -contains 'DmmLocale'; "
        f"if (-not $hasParam) {{ throw 'missing DmmLocale param' }}"
    )
    res = subprocess.run(["pwsh", "-NoProfile", "-NonInteractive", "-Command", ps_cmd], capture_output=True, text=True)
    assert res.returncode == 0, res.stdout + res.stderr
