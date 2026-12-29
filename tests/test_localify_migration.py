"""H1 tests: locale contract, Hosted manifest admission, 5-state migration, LocalifyDataTool wrapper, BOM-preserving INI, and runtime admission."""

from __future__ import annotations

import hashlib
import json
import shutil
import struct
from pathlib import Path

from hiro.devices.dmm_components import (
    APPROVED_HOSTED_LOCALIFY_SHA256S,
    BASELINE_MANIFEST_V0_1_0,
    GAKU_AUTOTOOLS_ZH_DLL_SHA256,
    HOSTED_GAKULOADER_INI_REL,
    HOSTED_GAKULOADER_V1_2_2_FILES,
    HOSTED_GAKULOCALIFY_REL_PATH,
    HOSTED_GAKULOCALIFY_V3_6_2_GAKU2_DLL_SHA256,
    HOSTED_LOCALIFY_DATA_TOOL_SHA256,
    HOSTED_ZH_CANDIDATE_MANIFEST,
    HOSTED_ZH_FULL_CANDIDATE_MANIFEST,
    AssetSpec,
    ComponentManifest,
    DmmComponentManager,
    PendingVerificationBlockedError,
    ThirdPartyConflictError,
    UserModifiedConflictError,
    assert_dmm_tasks_allowed,
    build_hosted_zh_manifest,
    resolve_dmm_locale,
)
from hiro.devices.dmm_components import (
    main as comp_main,
)
from hiro.devices.dmm_lifecycle import (
    DmmAdmissionError,
    DmmOperationLease,
    OperationLeaseBusyError,
    parse_activated_plugins_from_log,
    prepare_gaku_task_device,
    verify_dmm_runtime_admission,
)
from hiro.devices.gaku_autotools import ReadinessReport
from hiro.devices.localify_migration import (
    LOCALIFY_DATA_TOOL_SHA256,
    LocalifyDataToolError,
    LocalifyDataToolRunner,
    LocalifyMigrationError,
    build_migration_preview,
    classify_localify_installation,
    execute_localify_migration,
    inspect_resource_readiness,
    verify_plan_report,
)
from hiro_local.store.component_store import (
    IniFormatError,
    is_pe_x64,
    read_ini_document,
    restore_ini_keys_atomic,
    sha256_file,
    update_ini_keys_atomic,
)
from hiro_local_core import resolve_dmm_locale as core_resolve_dmm_locale

import pytest

DOWNLOADS = Path(r"D:\code\zh-coexist\downloads")
REAL_DATA_TOOL = DOWNLOADS / "LocalifyDataTool.exe"
REAL_LOADER_DLL = DOWNLOADS / "GakuLoader-v1.2.2" / "version.dll"
REAL_LOCALIFY_DLL = DOWNLOADS / "GakuLocalify-v3.6.2+gaku.2" / "GakuLoader" / "plugins" / "GakuLocalify.dll"


def _make_synthetic_pe(machine: int) -> bytes:
    dos = bytearray(64)
    dos[0:2] = b"MZ"
    struct.pack_into("<I", dos, 0x3C, 64)
    pe = b"PE\x00\x00" + struct.pack("<H", machine) + (b"\x00" * 32)
    return bytes(dos) + pe


def _write_ready_resources(local_root: Path, *, with_override: bool = True, with_font: bool = True) -> None:
    pd = local_root / "PluginData" / "gakumas.localify"
    pd.mkdir(parents=True, exist_ok=True)
    (pd / "layout.json").write_text(
        json.dumps({"layoutVersion": 2, "migrationId": "mig-1", "owner": "gakumas.localify", "schemaVersion": 1}),
        encoding="utf-8",
    )
    (pd / "resource-index.json").write_text(
        json.dumps(
            {
                "owner": "gakumas.localify",
                "revision": 1,
                "schemaVersion": 1,
                "activeTranslation": {"id": "mig-1", "source": "legacy"},
                "activeTexture": {"id": "mig-1", "source": "legacy"},
            }
        ),
        encoding="utf-8",
    )
    ud = local_root / "UserData" / "gakumas.localify"
    ov = ud / "overrides"
    ov.mkdir(parents=True, exist_ok=True)
    if with_override:
        (ov / "custom.json").write_text('{"k":"v"}', encoding="utf-8")
    if with_font:
        (ov / "myfont.otf").write_bytes(b"OTTO" + b"\x00" * 16)


def _setup_approved_hosted_game_dir(game_dir: Path, *, with_log: bool = True, with_resources: bool = True) -> None:
    if not (REAL_LOADER_DLL.is_file() and REAL_LOCALIFY_DLL.is_file()):
        pytest.skip("verified Hosted release binaries not present in downloads dir")
    (game_dir / "GakuLoader" / "plugins").mkdir(parents=True, exist_ok=True)
    (game_dir / "GakuLoader" / "Configs").mkdir(parents=True, exist_ok=True)
    (game_dir / "GakuLoader" / "Logs").mkdir(parents=True, exist_ok=True)
    shutil.copy2(REAL_LOADER_DLL, game_dir / "version.dll")
    shutil.copy2(REAL_LOCALIFY_DLL, game_dir / HOSTED_GAKULOCALIFY_REL_PATH)
    (game_dir / HOSTED_GAKULOADER_INI_REL).write_text(
        "\ufeff[plugins]\nGakuAutoTools.dll = true\nGakuLocalify.dll = true\n",
        encoding="utf-8",
    )
    if with_log:
        (game_dir / "GakuLoader" / "Logs" / "gakuloader.log").write_text(
            "INFO [GakuLoader] Session started\n"
            "INFO [GakuLoader] [ActivateSummary] discovered=2 auxiliary_skipped=0 disabled=0 "
            "resident=2 activated=2 order=[gaku.autotools, gakumas.localify]\n",
            encoding="utf-8",
        )
    if with_resources:
        _write_ready_resources(game_dir / "GakuLoader")


# ------------------------------------------------------------------ 1. Locale contract & PE check


def test_resolve_dmm_locale_contract() -> None:
    assert resolve_dmm_locale(env={}) == "ja"
    assert resolve_dmm_locale(env={"HIRO_DMM_LOCALE": ""}) == "ja"
    assert resolve_dmm_locale(env={"HIRO_DMM_LOCALE": "ja"}) == "ja"
    assert resolve_dmm_locale(env={"HIRO_DMM_LOCALE": "zh-CN"}) == "zh-CN"
    assert core_resolve_dmm_locale("zh-CN") == "zh-CN"
    with pytest.raises(ValueError, match="HIRO_DMM_LOCALE"):
        resolve_dmm_locale("en-US")
    with pytest.raises(ValueError, match="HIRO_DMM_LOCALE"):
        resolve_dmm_locale(env={"HIRO_DMM_LOCALE": "zh-TW"})


def test_is_pe_x64_accepts_amd64_and_rejects_x86_or_garbage(tmp_path: Path) -> None:
    x64 = tmp_path / "x64.dll"
    x86 = tmp_path / "x86.dll"
    junk = tmp_path / "junk.dll"
    x64.write_bytes(_make_synthetic_pe(0x8664))
    x86.write_bytes(_make_synthetic_pe(0x014C))
    junk.write_bytes(b"not-a-pe-file")
    assert is_pe_x64(x64) is True
    assert is_pe_x64(x86) is False
    assert is_pe_x64(junk) is False
    if REAL_DATA_TOOL.is_file():
        assert is_pe_x64(REAL_DATA_TOOL) is True
        assert sha256_file(REAL_DATA_TOOL) == LOCALIFY_DATA_TOOL_SHA256 == HOSTED_LOCALIFY_DATA_TOOL_SHA256


# ------------------------------------------------------------------ 2. Verified Hosted manifest & preflight separation


def test_hosted_manifest_pins_exact_digests_and_leaves_baseline_untouched() -> None:
    assert BASELINE_MANIFEST_V0_1_0.manifest_id == "dmm-baseline-gl1.1.0-gat0.1.0"
    assert BASELINE_MANIFEST_V0_1_0.config_updates == {}
    assert HOSTED_ZH_CANDIDATE_MANIFEST.config_updates == {
        HOSTED_GAKULOADER_INI_REL: {
            "plugins.GakuAutoTools.dll": "true",
            "plugins.GakuLocalify.dll": "true",
        }
    }
    assert HOSTED_GAKULOADER_V1_2_2_FILES["version.dll"] == (
        "e8cc49ee6b5566b6df8518929dda5fd955a0d5ae9bc56b1e54fc4467b06ab3e1"
    )
    assert HOSTED_GAKULOCALIFY_V3_6_2_GAKU2_DLL_SHA256 in APPROVED_HOSTED_LOCALIFY_SHA256S
    dummy_gat = AssetSpec(
        name="GakuAutoTools",
        version="v0.2.0",
        asset_filename="GakuAutoTools.dll",
        sha256="a" * 64,
        download_url="https://example.invalid/GakuAutoTools.dll",
        target_files={"": "GakuLoader/plugins/GakuAutoTools.dll"},
    )
    built = build_hosted_zh_manifest(gaku_autotools_asset=dummy_gat)
    assert [a.name for a in built.assets] == ["GakuLoader", "GakuAutoTools", "GakuLocalify"]


def test_preflight_separates_approved_hosted_from_conflicts_and_blocks_takeover(tmp_path: Path) -> None:
    game_dir = tmp_path / "game"
    state_dir = tmp_path / "state"
    _setup_approved_hosted_game_dir(game_dir)

    mgr = DmmComponentManager(state_dir=state_dir, game_dir=game_dir)

    # 1. Exact approved Hosted GakuLocalify.dll in zh-CN mode -> allowed (no non_jp_conflicts!)
    pre_zh = mgr.preflight_check(
        HOSTED_ZH_CANDIDATE_MANIFEST,
        is_game_or_task_running=lambda: False,
        locale="zh-CN",
    )
    assert pre_zh.non_jp_conflicts == []
    assert pre_zh.approved_hosted_plugins == [HOSTED_GAKULOCALIFY_REL_PATH]
    approved_detail = next(d for d in pre_zh.conflict_details if d.classification == "approved_hosted_plugin")
    assert approved_detail.blocking is False
    assert approved_detail.needs_manual is False

    # 2. Same exact DLL in ja mode -> BLOCKED!
    pre_ja = mgr.preflight_check(
        BASELINE_MANIFEST_V0_1_0,
        is_game_or_task_running=lambda: False,
        locale="ja",
    )
    assert HOSTED_GAKULOCALIFY_REL_PATH in pre_ja.non_jp_conflicts
    assert any(d.classification == "non_jp_plugin" and d.blocking for d in pre_ja.conflict_details)

    # takeover_conflicts=True MUST NEVER bypass non-JP check
    with pytest.raises(ThirdPartyConflictError) as exc_ja:
        mgr.stage_and_install(
            BASELINE_MANIFEST_V0_1_0,
            fetch_asset=lambda a, w: w / a.asset_filename,
            takeover_conflicts=True,
            is_game_or_task_running=lambda: False,
            locale="ja",
        )
    assert exc_ja.value.non_jp_conflict is True

    # 3. Same-name DLL with wrong SHA256 -> BLOCKED even in zh-CN mode
    bad_dir = tmp_path / "bad_sha_game"
    _setup_approved_hosted_game_dir(bad_dir)
    (bad_dir / HOSTED_GAKULOCALIFY_REL_PATH).write_bytes(_make_synthetic_pe(0x8664))
    bad_mgr = DmmComponentManager(state_dir=state_dir, game_dir=bad_dir)
    pre_bad = bad_mgr.preflight_check(
        HOSTED_ZH_CANDIDATE_MANIFEST,
        is_game_or_task_running=lambda: False,
        locale="zh-CN",
    )
    assert HOSTED_GAKULOCALIFY_REL_PATH in pre_bad.non_jp_conflicts
    assert any(d.classification == "unrecognized_proxy" and d.needs_manual for d in pre_bad.conflict_details)
    with pytest.raises(ThirdPartyConflictError) as exc_bad:
        bad_mgr.stage_and_install(
            HOSTED_ZH_CANDIDATE_MANIFEST,
            fetch_asset=lambda a, w: w / a.asset_filename,
            takeover_conflicts=True,
            is_game_or_task_running=lambda: False,
            locale="zh-CN",
        )
    assert exc_bad.value.non_jp_conflict is True

    # 4. Wrong-arch x86 PE DLL -> BLOCKED
    x86_dir = tmp_path / "x86_game"
    _setup_approved_hosted_game_dir(x86_dir)
    (x86_dir / HOSTED_GAKULOCALIFY_REL_PATH).write_bytes(_make_synthetic_pe(0x014C))
    pre_x86 = DmmComponentManager(state_dir=state_dir, game_dir=x86_dir).preflight_check(
        HOSTED_ZH_CANDIDATE_MANIFEST,
        is_game_or_task_running=lambda: False,
        locale="zh-CN",
    )
    assert any(d.classification == "wrong_arch" and d.blocking for d in pre_x86.conflict_details)

    # 5. Root version.dll standalone proxy -> BLOCKED in zh-CN mode (even with takeover_conflicts=True)
    proxy_dir = tmp_path / "proxy_game"
    _setup_approved_hosted_game_dir(proxy_dir)
    (proxy_dir / "version.dll").write_bytes(_make_synthetic_pe(0x8664))
    pre_proxy = DmmComponentManager(state_dir=state_dir, game_dir=proxy_dir).preflight_check(
        HOSTED_ZH_CANDIDATE_MANIFEST,
        is_game_or_task_running=lambda: False,
        locale="zh-CN",
    )
    assert "version.dll" in pre_proxy.non_jp_conflicts
    assert any(d.classification == "legacy_proxy" and d.blocking for d in pre_proxy.conflict_details)
    assert any(d.classification == "incompatible_combination" and d.blocking for d in pre_proxy.conflict_details)

    # 6. Duplicate localify DLL -> BLOCKED
    dup_dir = tmp_path / "dup_game"
    _setup_approved_hosted_game_dir(dup_dir)
    (dup_dir / "GakuLoader" / "plugins" / "gakumas-localify.dll").write_bytes(_make_synthetic_pe(0x8664))
    pre_dup = DmmComponentManager(state_dir=state_dir, game_dir=dup_dir).preflight_check(
        HOSTED_ZH_CANDIDATE_MANIFEST,
        is_game_or_task_running=lambda: False,
        locale="zh-CN",
    )
    assert any(d.classification == "duplicate_plugin" and d.blocking for d in pre_dup.conflict_details)

    # CLI preflight emits structured conflict_details and locale
    assert (
        comp_main(
            ["preflight", "--game-dir", str(game_dir), "--ledger-dir", str(state_dir), "--locale", "zh-CN", "--json"]
        )
        == 0
    )


# ------------------------------------------------------------------ 3. 5-state migration classification & preview


def test_five_migration_states_and_case_insensitive_detection(tmp_path: Path) -> None:
    # fresh_install
    d_fresh = tmp_path / "fresh"
    d_fresh.mkdir()
    assert classify_localify_installation(d_fresh)[0] == "fresh_install"

    # legacy_standalone (case-insensitive folder name)
    d_legacy = tmp_path / "legacy"
    (d_legacy / "Gakumas-Local").mkdir(parents=True)
    (d_legacy / "Gakumas-Local" / "config.json").write_text("{}", encoding="utf-8")
    (d_legacy / "VERSION.DLL").write_bytes(b"standalone-proxy")
    state, reasons = classify_localify_installation(d_legacy)
    assert state == "legacy_standalone"
    assert any("legacy_data_root" in r for r in reasons)

    # hosted_ready
    d_hosted = tmp_path / "hosted"
    _setup_approved_hosted_game_dir(d_hosted)
    assert classify_localify_installation(d_hosted)[0] == "hosted_ready"

    # coexisting_both
    d_both = tmp_path / "both"
    _setup_approved_hosted_game_dir(d_both)
    (d_both / "gakumas-local").mkdir()
    (d_both / "gakumas-local" / "config.json").write_text("{}", encoding="utf-8")
    assert classify_localify_installation(d_both)[0] == "coexisting_both"

    # interrupted_migration (fresh-initializing.json)
    d_int1 = tmp_path / "int1"
    _setup_approved_hosted_game_dir(d_int1)
    (d_int1 / "GakuLoader" / "PluginData" / "gakumas.localify" / "fresh-initializing.json").write_text(
        "{}", encoding="utf-8"
    )
    assert classify_localify_installation(d_int1)[0] == "interrupted_migration"

    # interrupted_migration (non-empty updates/)
    d_int2 = tmp_path / "int2"
    _setup_approved_hosted_game_dir(d_int2)
    upd = d_int2 / "GakuLoader" / "PluginData" / "gakumas.localify" / "updates"
    upd.mkdir()
    (upd / "staging.zip").write_bytes(b"partial")
    assert classify_localify_installation(d_int2)[0] == "interrupted_migration"

    # interrupted_migration (incomplete journal.json)
    d_int3 = tmp_path / "int3"
    _setup_approved_hosted_game_dir(d_int3)
    jdir = d_int3 / "GakuLoader" / "PluginData" / "gakumas.localify" / "migrations" / "mig-x"
    jdir.mkdir(parents=True)
    (jdir / "journal.json").write_text(json.dumps({"phase": "copying"}), encoding="utf-8")
    assert classify_localify_installation(d_int3)[0] == "interrupted_migration"

    # Completed journal.json ("phase": "verified") stays hosted_ready
    (jdir / "journal.json").write_text(json.dumps({"phase": "verified"}), encoding="utf-8")
    assert classify_localify_installation(d_int3)[0] == "hosted_ready"

    # leftover .hiro.part triggers interrupted_migration
    d_int4 = tmp_path / "int4"
    d_int4.mkdir()
    (d_int4 / "version.dll.hiro.part").write_bytes(b"half")
    assert classify_localify_installation(d_int4)[0] == "interrupted_migration"


def test_migration_preview_read_only_and_target_hash_mismatch(tmp_path: Path) -> None:
    game_dir = tmp_path / "game"
    local_root = game_dir / "gakumas-local"
    (local_root / "local-files").mkdir(parents=True)
    (local_root / "config.json").write_text('{"enabled":true}', encoding="utf-8")
    (local_root / "local-files" / "localization.json").write_text('{"a":"b"}', encoding="utf-8")
    (game_dir / "version.dll").write_bytes(b"old-proxy")

    # Pre-existing target file with DIFFERENT content -> conflict
    dst = (
        local_root / "UserData" / "gakumas.localify" / "legacy-import" / "mig-99" / "local-files" / "localization.json"
    )
    dst.parent.mkdir(parents=True)
    dst.write_text('{"a":"USER_MODIFIED"}', encoding="utf-8")

    before_snapshot = {
        p.relative_to(game_dir).as_posix(): sha256_file(p) for p in sorted(game_dir.rglob("*")) if p.is_file()
    }
    preview = build_migration_preview(game_dir, migration_id="mig-99", recovery_point="backup/2026-12-22")
    after_snapshot = {
        p.relative_to(game_dir).as_posix(): sha256_file(p) for p in sorted(game_dir.rglob("*")) if p.is_file()
    }
    assert before_snapshot == after_snapshot
    assert preview.state == "legacy_standalone"
    assert preview.recovery_point == "backup/2026-12-22"
    assert "keep_legacy_proxy_out_of_plugins_backup_only" in preview.actions
    assert any("target_hash_mismatch" in c for c in preview.conflicts)
    assert preview.needs_manual is True
    assert preview.free_bytes >= 0


def test_resource_readiness_checks_all_required_markers(tmp_path: Path) -> None:
    root = tmp_path / "local"
    _write_ready_resources(root, with_override=True, with_font=True)
    ok_res = inspect_resource_readiness(root)
    assert ok_res.ready is True
    assert ok_res.active_translation == "mig-1"
    assert ok_res.active_texture == "mig-1"
    assert ok_res.overrides_present is True
    assert ok_res.override_files == 2
    assert any(f.endswith("myfont.otf") for f in ok_res.fonts)

    # Corrupt resource-index.json blocks readiness
    (root / "PluginData" / "gakumas.localify" / "resource-index.json").write_text("{bad", encoding="utf-8")
    bad_res = inspect_resource_readiness(root)
    assert bad_res.ready is False
    assert "corrupt_resource_index" in bad_res.blockers

    # fresh-initializing.json blocks readiness
    _write_ready_resources(root)
    (root / "PluginData" / "gakumas.localify" / "fresh-initializing.json").write_text("{}", encoding="utf-8")
    init_res = inspect_resource_readiness(root)
    assert init_res.ready is False
    assert init_res.fresh_initializing is True


# ------------------------------------------------------------------ 4. Real LocalifyDataTool.exe & path traversal


@pytest.mark.synthetic
def test_real_localify_data_tool_plan_apply_status_preserves_legacy_bytes(tmp_path: Path) -> None:
    if not REAL_DATA_TOOL.is_file():
        pytest.skip("LocalifyDataTool.exe not present in downloads dir")

    local_root = tmp_path / "local-root"
    plan_path = tmp_path / "plans" / "mig-001.json"
    (local_root / "local-files" / "genericTrans").mkdir(parents=True)
    (local_root / "local-files" / "masterTrans").mkdir(parents=True)
    (local_root / "texture2d" / "image").mkdir(parents=True)
    (local_root / "config.json").write_text('{"enabled":true}', encoding="utf-8")
    (local_root / "localizationConfig.json").write_text('{"enable":true}', encoding="utf-8")
    (local_root / "version.txt").write_text("v2.3.78", encoding="utf-8")
    (local_root / "local-files" / "localization.json").write_text('{"hello":"你好"}', encoding="utf-8")
    (local_root / "local-files" / "genericTrans" / "ui.json").write_text('{"a":"b"}', encoding="utf-8")
    (local_root / "local-files" / "masterTrans" / "card.json").write_text('{"id":"1"}', encoding="utf-8")
    (local_root / "local-files" / "gkamsZHFontMIX.otf").write_bytes(b"OTTO-FONT")
    (local_root / "texture2d" / "image" / "t.png").write_bytes(b"\x89PNGtest")

    legacy_before = {
        p.relative_to(local_root).as_posix(): p.read_bytes() for p in sorted(local_root.rglob("*")) if p.is_file()
    }

    runner = LocalifyDataToolRunner(REAL_DATA_TOOL)

    # Plan inside local_root MUST be rejected
    with pytest.raises(LocalifyMigrationError, match="根目录之外"):
        runner.plan(local_root, "mig-bad", local_root / "plan.json")

    result = execute_localify_migration(
        runner,
        local_root=local_root,
        migration_id="mig-001",
        plan_path=plan_path,
    )
    assert result["before_state"] == "legacy"
    assert result["after_state"] == "active"
    assert result["source_policy"] == "retained"
    assert result["applied_files_verified"] >= 8

    # Original legacy files MUST remain byte-for-byte untouched!
    for rel, raw_bytes in legacy_before.items():
        assert (local_root / rel).read_bytes() == raw_bytes

    # Resource readiness should now pass (layout + index + activeTranslation + font)
    readiness = inspect_resource_readiness(local_root)
    assert readiness.ready is True
    assert readiness.active_translation == "mig-001"
    assert any("gkamsZHFontMIX.otf" in f for f in readiness.fonts)

    # Wrong binary SHA256 rejected before execution
    bad_runner = LocalifyDataToolRunner(REAL_DATA_TOOL, expected_sha256="0" * 64)
    with pytest.raises(LocalifyDataToolError, match="SHA256"):
        bad_runner.status(local_root)


def test_verify_plan_report_rejects_traversal_and_target_mismatch(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    src = root / "config.json"
    src.write_text("{}", encoding="utf-8")
    src_sha = sha256_file(src)

    # Path traversal rejected
    trav_plan = tmp_path / "trav.json"
    trav_plan.write_text(
        json.dumps(
            {
                "state": "planned",
                "blockers": [],
                "conflicts": [],
                "files": [{"source": "../escape.txt", "target": "Configs/a.json", "sha256": src_sha}],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(LocalifyMigrationError, match="越界"):
        verify_plan_report(trav_plan, local_root=root)

    # Target hash mismatch rejected
    dst = root / "Configs" / "gakumas.localify" / "program.json"
    dst.parent.mkdir(parents=True)
    dst.write_text('{"user":true}', encoding="utf-8")
    mismatch_plan = tmp_path / "mismatch.json"
    mismatch_plan.write_text(
        json.dumps(
            {
                "state": "planned",
                "blockers": [],
                "conflicts": [],
                "files": [
                    {
                        "source": "config.json",
                        "target": "Configs/gakumas.localify/program.json",
                        "sha256": src_sha,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(LocalifyMigrationError, match="摘要不一致"):
        verify_plan_report(mismatch_plan, local_root=root)


# ------------------------------------------------------------------ 5. BOM/comment-preserving INI writer


def test_ini_writer_preserves_bom_comments_unknown_sections_hotkeys_and_rejects_dups(tmp_path: Path) -> None:
    ini = tmp_path / "gakuloader.ini"
    original = (
        "\ufeff"
        "; top comment\r\n"
        "[hotkeys]\r\n"
        "toggle_ui = F1\r\n"
        "# user note\r\n"
        "[plugins]\r\n"
        "GakuAutoTools.dll=false\r\n"
        "CustomUserPlugin.dll = true\r\n"
        "[unknown_section]\r\n"
        "foo = bar\r\n"
    ).encode("utf-8")
    ini.write_bytes(original)

    changed = update_ini_keys_atomic(
        ini,
        {
            ("plugins", "GakuAutoTools.dll"): "true",
            ("plugins", "GakuLocalify.dll"): "true",
        },
    )
    assert changed is True
    raw_after = ini.read_bytes()
    assert raw_after.startswith(b"\xef\xbb\xbf")
    text_after = raw_after.decode("utf-8")
    assert "\r\n" in text_after
    assert "; top comment\r\n" in text_after
    assert "# user note\r\n" in text_after
    assert "toggle_ui = F1\r\n" in text_after
    assert "CustomUserPlugin.dll = true\r\n" in text_after
    assert "[unknown_section]\r\nfoo = bar\r\n" in text_after
    assert "GakuAutoTools.dll=true\r\n" in text_after
    assert "GakuLocalify.dll = true\r\n" in text_after

    # Repeat call is byte-identical no-op
    assert (
        update_ini_keys_atomic(
            ini,
            {
                ("plugins", "GakuAutoTools.dll"): "true",
                ("plugins", "GakuLocalify.dll"): "true",
            },
        )
        is False
    )
    assert ini.read_bytes() == raw_after

    # Rollback restores only managed keys and preserves everything else
    restore_ini_keys_atomic(
        ini,
        [
            {"section": "plugins", "option": "GakuAutoTools.dll", "existed_before": True, "before_value": "false"},
            {"section": "plugins", "option": "GakuLocalify.dll", "existed_before": False, "before_value": None},
        ],
    )
    assert ini.read_bytes() == original

    # Case-insensitive duplicate keys MUST be rejected before writing
    dup_ini = tmp_path / "dup.ini"
    dup_bytes = b"[plugins]\nGakuLocalify.dll = true\ngakulocalify.dll = false\n"
    dup_ini.write_bytes(dup_bytes)
    with pytest.raises(IniFormatError, match="重复键"):
        read_ini_document(dup_ini)
    with pytest.raises(IniFormatError, match="重复键"):
        update_ini_keys_atomic(dup_ini, {("plugins", "GakuAutoTools.dll"): "true"})
    assert dup_ini.read_bytes() == dup_bytes


def test_component_manager_records_locale_migration_id_and_preserves_ini_on_rollback(tmp_path: Path) -> None:
    game_dir = tmp_path / "game"
    state_dir = tmp_path / "state"
    legacy_dir = game_dir / "gakumas-local-unrelated-keep"
    legacy_dir.mkdir(parents=True)
    legacy_file = legacy_dir / "orig.json"
    legacy_file.write_text('{"keep":"exact"}', encoding="utf-8")
    legacy_bytes = legacy_file.read_bytes()

    ini_path = game_dir / HOSTED_GAKULOADER_INI_REL
    ini_path.parent.mkdir(parents=True)
    orig_ini = "\ufeff; keep comment\n[hotkeys]\nopen=F1\n\n[plugins]\nGakuAutoTools.dll = false\n".encode("utf-8")
    ini_path.write_bytes(orig_ini)

    loader_bytes = b"loader-v1"
    gat_bytes = b"gat-v1"
    m = ComponentManifest(
        manifest_id="m-ini-meta",
        runtime_version="desktop-v2.0.0",
        assets=(
            AssetSpec(
                name="GakuLoader",
                version="v1.1.0",
                asset_filename="version.dll",
                sha256=hashlib.sha256(loader_bytes).hexdigest(),
                download_url="https://example.invalid/version.dll",
                target_files={"": "version.dll"},
            ),
            AssetSpec(
                name="GakuAutoTools",
                version="v0.2.0",
                asset_filename="GakuAutoTools.dll",
                sha256=hashlib.sha256(gat_bytes).hexdigest(),
                download_url="https://example.invalid/GakuAutoTools.dll",
                target_files={"": "GakuLoader/plugins/GakuAutoTools.dll"},
            ),
        ),
        capabilities=frozenset({"present_capture", "unity_ui_snapshot", "virtual_input"}),
        config_updates={HOSTED_GAKULOADER_INI_REL: {"plugins.GakuAutoTools.dll": "true", "plugins.Extra": "1"}},
    )
    blobs = {"version.dll": loader_bytes, "GakuAutoTools.dll": gat_bytes}

    def fetch(asset: AssetSpec, work_dir: Path) -> Path:
        p = work_dir / asset.asset_filename
        p.write_bytes(blobs[asset.asset_filename])
        return p

    mgr = DmmComponentManager(state_dir=state_dir, game_dir=game_dir)
    ledger = mgr.stage_and_install(
        m,
        fetch_asset=fetch,
        locale="ja",
        migration_id="mig-h1-01",
    )
    assert ledger["locale_mode"] == "ja"
    assert ledger["migration_id"] == "mig-h1-01"
    assert ledger["configs"][0]["before_sha256"] == hashlib.sha256(orig_ini).hexdigest()

    home2 = tmp_path / "home2"
    mgr2 = DmmComponentManager(state_dir=home2 / "dmm-ledger", game_dir=game_dir)
    # Rollback preserves BOM/comments/hotkeys and leaves legacy dir untouched
    rolled = mgr.rollback_to_previous()
    assert rolled["status"] == "rolled_back"
    assert ini_path.read_bytes() == orig_ini
    assert legacy_file.read_bytes() == legacy_bytes
    assert mgr.rollback_to_previous()["idempotent_noop"] is True

    # allow_verify=True check on pending_verify vs blocked_recovery
    mgr2.stage_and_install(m, fetch_asset=fetch, locale="ja")
    with pytest.raises(PendingVerificationBlockedError):
        assert_dmm_tasks_allowed(home=home2, game_dir=game_dir)
    assert_dmm_tasks_allowed(home=home2, game_dir=game_dir, allow_verify=True)
    # Corrupt ledger stays blocked even when allow_verify=True
    (home2 / "dmm-ledger" / "dmm-install-ledger.json").write_text("{corrupt", encoding="utf-8")
    with pytest.raises(PendingVerificationBlockedError):
        assert_dmm_tasks_allowed(home=home2, game_dir=game_dir, allow_verify=True)


# ------------------------------------------------------------------ 6. Runtime admission & lease contention


def test_runtime_admission_enforces_locale_evidence_config_and_updates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    game_dir = tmp_path / "game"
    _setup_approved_hosted_game_dir(game_dir, with_log=True, with_resources=True)

    from test_zh_h5_config import VERIFIED_G1_DLL

    shutil.copyfile(VERIFIED_G1_DLL, game_dir / "GakuLoader/plugins/GakuAutoTools.dll")
    # Log parser extracts latest session's activated plugin order (comma AND GakuLoader v1.2.2 '->' format)
    parsed = parse_activated_plugins_from_log(game_dir / "GakuLoader" / "Logs" / "gakuloader.log")
    assert parsed == {"gaku.autotools", "gakumas.localify"}
    arrow_log = tmp_path / "arrow-gakuloader.log"
    arrow_log.write_text(
        "INFO [GakuLoader] Session started\n"
        "INFO [GakuLoader] [ActivateSummary] discovered=2 auxiliary_skipped=0 disabled=0 "
        "resident=2 activated=2 order=[gaku.autotools -> gakumas.localify]\n",
        encoding="utf-8",
    )
    assert parse_activated_plugins_from_log(arrow_log) == {"gaku.autotools", "gakumas.localify"}

    # zh-CN passes with real Hosted DLLs + ready resources + activation log
    assert verify_dmm_runtime_admission(game_dir, locale="zh-CN") == "zh-CN"

    # ja mode REFUSES when Chinese plugin is on disk
    with pytest.raises(DmmAdmissionError) as exc_ja_disk:
        verify_dmm_runtime_admission(game_dir, locale="ja")
    assert exc_ja_disk.value.admission_code == "ja_mode_zh_plugin_active"

    # ja mode REFUSES when screen shows Chinese even without disk path
    with pytest.raises(DmmAdmissionError) as exc_ja_scr:
        verify_dmm_runtime_admission(None, locale="ja", screen_shows_zh=True)
    assert exc_ja_scr.value.admission_code == "ja_mode_screen_shows_zh"

    # zh-CN REFUSES when gakuloader.log lacks activation evidence (INI =true is NOT enough!)
    (game_dir / "GakuLoader" / "Logs" / "gakuloader.log").write_text(
        "INFO [GakuLoader] Session started\n"
        "INFO [GakuLoader] [ActivateSummary] discovered=1 activated=1 order=[gaku.autotools]\n",
        encoding="utf-8",
    )
    with pytest.raises(DmmAdmissionError) as exc_no_ev:
        verify_dmm_runtime_admission(game_dir, locale="zh-CN")
    assert exc_no_ev.value.admission_code == "zh_mode_missing_activation_evidence"

    # zh-CN REFUSES when gakuloader.ini is corrupt/has duplicate keys
    _setup_approved_hosted_game_dir(game_dir, with_log=True, with_resources=True)
    (game_dir / HOSTED_GAKULOADER_INI_REL).write_text(
        "[plugins]\nGakuLocalify.dll = true\ngakulocalify.dll = false\n", encoding="utf-8"
    )
    with pytest.raises(DmmAdmissionError) as exc_ini:
        verify_dmm_runtime_admission(game_dir, locale="zh-CN")
    assert exc_ini.value.admission_code == "corrupt_gakuloader_ini"

    # zh-CN REFUSES when resource update is in progress
    _setup_approved_hosted_game_dir(game_dir, with_log=True, with_resources=True)
    (game_dir / "GakuLoader" / "PluginData" / "gakumas.localify" / "fresh-initializing.json").write_text(
        "{}", encoding="utf-8"
    )
    with pytest.raises(DmmAdmissionError) as exc_upd:
        verify_dmm_runtime_admission(game_dir, locale="zh-CN")
    assert exc_upd.value.admission_code == "resource_update_in_progress"

    # prepare_gaku_task_device blocks ja when screen_shows_zh=True
    monkeypatch.setenv("HIRO_HOME", str(tmp_path / "home"))
    monkeypatch.setattr("hiro.devices.is_gaku_autotools_device", lambda dev: True)

    class _FakeDev:
        install_dir = str(tmp_path / "clean_jp")

        def connect(self) -> None:
            pass

    (tmp_path / "clean_jp").mkdir()
    with pytest.raises(DmmAdmissionError) as exc_prep:
        prepare_gaku_task_device(_FakeDev(), owner_prefix="test", locale="ja", screen_shows_zh=True)
    assert exc_prep.value.admission_code == "ja_mode_screen_shows_zh"

    # Clean JP dir passes with a bound ready session
    from test_dmm_lifecycle import SessionIdentity, _ready_report

    dev = _FakeDev()
    dev.session_identity = SessionIdentity(pid=1, start_time="1", install_dir=dev.install_dir)
    dev.diagnose_readiness = _ready_report
    lease = prepare_gaku_task_device(dev, owner_prefix="test", locale="ja")
    assert lease is not None
    lease.release()


def test_dual_process_lease_contention_and_user_mod_protection(tmp_path: Path) -> None:
    game_dir = tmp_path / "game"
    game_dir.mkdir()
    (game_dir / "version.dll").write_bytes(b"orig")
    m_bytes = b"new-loader"
    p_bytes = b"new-plugin"
    m = ComponentManifest(
        manifest_id="m-dual",
        runtime_version="v2",
        assets=(
            AssetSpec(
                name="GakuLoader",
                version="v1",
                asset_filename="version.dll",
                sha256=hashlib.sha256(m_bytes).hexdigest(),
                download_url="https://example.invalid/version.dll",
                target_files={"": "version.dll"},
            ),
            AssetSpec(
                name="GakuAutoTools",
                version="v1",
                asset_filename="GakuAutoTools.dll",
                sha256=hashlib.sha256(p_bytes).hexdigest(),
                download_url="https://example.invalid/GakuAutoTools.dll",
                target_files={"": "GakuLoader/plugins/GakuAutoTools.dll"},
            ),
        ),
        capabilities=frozenset({"present_capture"}),
    )
    blobs = {"version.dll": m_bytes, "GakuAutoTools.dll": p_bytes}

    def fetch(asset: AssetSpec, work_dir: Path) -> Path:
        p = work_dir / asset.asset_filename
        p.write_bytes(blobs[asset.asset_filename])
        return p

    mgr = DmmComponentManager(state_dir=tmp_path / "state", game_dir=game_dir, lock_root=tmp_path / "locks")
    with (
        DmmOperationLease(game_dir, owner_token="other-process", lock_root=tmp_path / "locks"),
        pytest.raises(OperationLeaseBusyError),
    ):
        mgr.stage_and_install(m, fetch_asset=fetch, takeover_conflicts=True)

    mgr.stage_and_install(m, fetch_asset=fetch, takeover_conflicts=True)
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
    # Post-install user modification blocks rollback
    (game_dir / "version.dll").write_bytes(b"user-edited")
    with pytest.raises(UserModifiedConflictError):
        mgr.rollback_to_previous()
    assert (game_dir / "version.dll").read_bytes() == b"user-edited"


# ------------------------------------------------------------------ 7. RC1 preflight & retained legacy regressions


def _setup_hosted_loader_bundle(game_dir: Path) -> None:
    """Copy verified GakuLoader v1.2.2 3-file bundle + GakuLocalify.dll into game_dir."""
    if not (REAL_LOADER_DLL.is_file() and REAL_LOCALIFY_DLL.is_file()):
        pytest.skip("verified Hosted release binaries not present in downloads dir")
    wv2 = DOWNLOADS / "GakuLoader-v1.2.2" / "WebView2Loader.dll"
    upd = DOWNLOADS / "GakuLoader-v1.2.2" / "GakuLoader" / "tools" / "GakuUpdater.exe"
    if not (wv2.is_file() and upd.is_file()):
        pytest.skip("verified GakuLoader v1.2.2 auxiliary files not present in downloads dir")
    _setup_approved_hosted_game_dir(game_dir)
    (game_dir / "GakuLoader" / "tools").mkdir(parents=True, exist_ok=True)
    shutil.copy2(wv2, game_dir / "WebView2Loader.dll")
    shutil.copy2(upd, game_dir / "GakuLoader" / "tools" / "GakuUpdater.exe")
    for rel, want_sha in HOSTED_GAKULOADER_V1_2_2_FILES.items():
        assert sha256_file(game_dir / rel) == want_sha


def test_preflight_case1_clean_dir_with_old_gaku_autotools(tmp_path: Path) -> None:
    """CASE1: clean dir with matching GakuLoader/Localify + old GakuAutoTools.dll reports only old DLL as conflict."""
    game_dir = tmp_path / "game"
    state_dir = tmp_path / "state"
    _setup_hosted_loader_bundle(game_dir)
    old_gat = game_dir / "GakuLoader" / "plugins" / "GakuAutoTools.dll"
    old_gat.write_bytes(_make_synthetic_pe(0x8664))
    assert sha256_file(old_gat) != GAKU_AUTOTOOLS_ZH_DLL_SHA256

    mgr = DmmComponentManager(state_dir=state_dir, game_dir=game_dir)
    pre = mgr.preflight_check(
        HOSTED_ZH_FULL_CANDIDATE_MANIFEST,
        is_game_or_task_running=lambda: False,
        locale="zh-CN",
    )
    assert pre.conflicts == ["GakuLoader/plugins/GakuAutoTools.dll"]
    assert pre.non_jp_conflicts == []
    assert pre.has_conflicts is True
    assert set(pre.unmanaged_matching) == set(HOSTED_GAKULOADER_V1_2_2_FILES.keys())
    assert pre.migration_state == "hosted_ready"


def test_preflight_case2_clean_dir_all_five_files_match_and_install_requires_takeover(tmp_path: Path) -> None:
    """CASE2: clean dir with all 5 approved SHA256 files has no preflight conflicts, yet install demands takeover."""
    rc1_gat = Path(
        r"D:\code\hiro-migration\artifacts\rc1\final-fb7733a2\packages"
        r"\stage-fb7733a2819a2a3e993c05a2fe8d616143d45235\components\GakuAutoTools.dll"
    )
    if not rc1_gat.is_file():
        pytest.skip("RC1 GakuAutoTools.dll artifact not present")
    game_dir = tmp_path / "game"
    state_dir = tmp_path / "state"
    _setup_hosted_loader_bundle(game_dir)
    gat_dst = game_dir / "GakuLoader" / "plugins" / "GakuAutoTools.dll"
    shutil.copy2(rc1_gat, gat_dst)
    assert sha256_file(gat_dst) == GAKU_AUTOTOOLS_ZH_DLL_SHA256

    mgr = DmmComponentManager(state_dir=state_dir, game_dir=game_dir)
    pre = mgr.preflight_check(
        HOSTED_ZH_FULL_CANDIDATE_MANIFEST,
        is_game_or_task_running=lambda: False,
        locale="zh-CN",
    )
    assert pre.conflicts == []
    assert pre.non_jp_conflicts == []
    assert pre.has_conflicts is False
    expected_unmanaged = {
        *HOSTED_GAKULOADER_V1_2_2_FILES.keys(),
        "GakuLoader/plugins/GakuAutoTools.dll",
    }
    assert set(pre.unmanaged_matching) == expected_unmanaged
    assert pre.existing_managed == [HOSTED_GAKULOCALIFY_REL_PATH]
    assert pre.migration_state == "hosted_ready"

    # Write-mode install MUST still require explicit takeover confirmation for unmanaged files
    with pytest.raises(ThirdPartyConflictError) as exc:
        mgr.stage_and_install(
            HOSTED_ZH_FULL_CANDIDATE_MANIFEST,
            fetch_asset=lambda a, w: w / a.asset_filename,
            takeover_conflicts=False,
            is_game_or_task_running=lambda: False,
            locale="zh-CN",
        )
    assert exc.value.non_jp_conflict is False
    assert set(exc.value.conflicts) == expected_unmanaged


def test_classify_case3_verified_journal_with_retained_legacy_root(tmp_path: Path) -> None:
    """CASE3: verified migration journal + no root legacy proxy treats retained gakumas-local/ as hosted_ready."""
    game_dir = tmp_path / "game"
    _setup_hosted_loader_bundle(game_dir)
    # Retained gakumas-local/ from sourcePolicy: "retained"
    legacy = game_dir / "gakumas-local"
    (legacy / "local-files").mkdir(parents=True)
    (legacy / "config.json").write_text("{}", encoding="utf-8")
    (legacy / "localizationConfig.json").write_text("{}", encoding="utf-8")
    # Completed migration journal under GakuLoader/PluginData/gakumas.localify/migrations/<id>/journal.json
    mig_dir = game_dir / "GakuLoader" / "PluginData" / "gakumas.localify" / "migrations" / "hiro-zh-v1"
    mig_dir.mkdir(parents=True)
    (mig_dir / "journal.json").write_text(json.dumps({"phase": "verified"}), encoding="utf-8")

    state, reasons = classify_localify_installation(game_dir)
    assert state == "hosted_ready"
    assert any("retained_legacy_data_root" in r for r in reasons)

    # Root standalone proxy still forces coexisting_both
    (game_dir / "gakumas-localify.dll").write_bytes(_make_synthetic_pe(0x8664))
    assert classify_localify_installation(game_dir)[0] == "coexisting_both"


def test_classify_non_empty_updates_dir_always_blocks_as_interrupted(tmp_path: Path) -> None:
    """Non-empty updates/ (pending_update_sandbox) blocks as interrupted_migration even with verified journal."""
    game_dir = tmp_path / "game"
    _setup_hosted_loader_bundle(game_dir)
    legacy = game_dir / "gakumas-local"
    legacy.mkdir(parents=True)
    (legacy / "config.json").write_text("{}", encoding="utf-8")
    pd = game_dir / "GakuLoader" / "PluginData" / "gakumas.localify"
    mig_dir = pd / "migrations" / "hiro-zh-v1"
    mig_dir.mkdir(parents=True)
    (mig_dir / "journal.json").write_text(json.dumps({"phase": "verified"}), encoding="utf-8")
    upd_sub = pd / "updates" / "18056-236507171-0"
    upd_sub.mkdir(parents=True)
    (upd_sub / "download.zip").write_bytes(b"partial-zip")

    state, reasons = classify_localify_installation(game_dir)
    assert state == "interrupted_migration"
    assert "pending_update_sandbox" in reasons
