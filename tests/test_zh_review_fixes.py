"""Regression tests for all P1/P2 findings from the zh-coexist adversarial review."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from hiro.cli import cmd_doctor, play_prefs
from hiro.contracts.localization import DictionaryState, MatchStatus
from hiro.daily import shop
from hiro.devices import dmm_components, dmm_lifecycle
from hiro.devices.localify_migration import DataToolResult, execute_localify_migration
from hiro.loop import comm_error
from hiro.produce import hif
from hiro.runtime import guard
from hiro.runtime.frame import Frame, Screen
from hiro.runtime.loop import Runtime
from hiro.vision import pages
from hiro.vision.classify import PageHit
from hiro.vision.localify_dict import LocalifyDictionary
from hiro.vision.ocr import Box, Text
from hiro_local.store.component_store import IniFormatError

import numpy as np
import pytest

pytestmark = [pytest.mark.synthetic, pytest.mark.play_free]


def _box(text: str, x1: int, y1: int, x2: int, y2: int, conf: float = 0.99):
    return (text, conf, (x1, y1, x2, y2))


def _t(text: str, x1: int, y1: int, x2: int, y2: int, conf: float = 0.99) -> Text:
    return Text(text, Box(x1, y1, x2, y2), conf)


# ------------------------------------------------------------------ P1-1: comm_error ZH_YES whitelist


def test_p1_1_comm_error_rejects_bushi_and_accepts_shi() -> None:
    # "不是" MUST NOT match "是" (was: nt.endswith("是") and len(nt) <= 2)
    boxes_bushi = [
        _box("通信错误", 200, 300, 520, 340),
        _box("是否重试？", 160, 420, 560, 460),
        _box("不是", 420, 720, 520, 760),
    ]
    res = comm_error.comm_error(boxes_bushi, locale="zh-CN")
    assert res is not None
    assert res["kind"] == "unknown"
    assert res["retry"] is None

    # Exact "是" or icon-prefixed "✓是" still matches
    for ok_label in ("是", "✓是", "✔ 是"):
        boxes_shi = [
            _box("通信错误", 200, 300, 520, 340),
            _box("是否重试？", 160, 420, 560, 460),
            _box("否", 200, 720, 300, 760),
            _box(ok_label, 420, 720, 520, 760),
        ]
        ok = comm_error.comm_error(boxes_shi, locale="zh-CN")
        assert ok is not None and ok["kind"] == "retry" and ok["retry"] is not None


# ------------------------------------------------------------------ P1-2: read_dialog produce_resume scanning


@pytest.mark.parametrize(
    "body_text",
    [
        "将废弃当前培育数据",
        "将廢棄当前培育数据",
        "将廃弃当前培育数据",
        "其他设备正在进行培育，是否覆盖",
        "其他终端正在进行培育",
        "别的设备正在进行培育",
        "消耗宝石继续",
        "消耗寶石继续",
        "需要付费购买",
        "需要付費購買",
        "返回标题画面",
        "返回標題画面",
    ],
)
def test_p1_2_read_dialog_produce_resume_scans_danger_words(monkeypatch: pytest.MonkeyPatch, body_text: str) -> None:
    monkeypatch.setattr(pages, "_header_bands", lambda _img: [(500, 550)])
    monkeypatch.setattr(pages, "_title_white", lambda _img, _y1, _y2: True)
    calls = iter([("继续培育退场", 0.99), (body_text, 0.99)])
    monkeypatch.setattr("hiro.vision.ocr.ocr", lambda _crop, **_kw: [next(calls)])
    d = pages.read_dialog(np.zeros((1280, 720, 3), np.uint8), locale="zh-CN")
    assert d is not None
    assert d["kind"] == "produce_resume"
    assert d["danger"] is True


def test_p1_2_read_dialog_produce_resume_exempts_retire_button(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pages, "_header_bands", lambda _img: [(500, 550)])
    monkeypatch.setattr(pages, "_title_white", lambda _img, _y1, _y2: True)
    calls = iter([("继续培育退场", 0.99), ("是否继续当前培育进度？", 0.99)])
    monkeypatch.setattr("hiro.vision.ocr.ocr", lambda _crop, **_kw: [next(calls)])
    d = pages.read_dialog(np.zeros((1280, 720, 3), np.uint8), locale="zh-CN")
    assert d is not None
    assert d["kind"] == "produce_resume"
    assert d["danger"] is False


# ------------------------------------------------------------------ P1-3: read_refresh_confirm & shop "否"


def test_p1_3_refresh_confirm_rejects_body_sentence_and_shop_rejects_shifou(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Body sentence mentioning "更新" / "刷新" must NOT match the OK button
    monkeypatch.setattr(
        "hiro.vision.ocr.ocr_boxes",
        lambda _img, **_kw: [
            _box("是否消耗10P进行列表更新？", 100, 180, 600, 220),
            _box("将刷新商品列表", 100, 240, 500, 280),
            _box("100", 200, 320, 260, 360),
            _box("90", 420, 320, 480, 360),
        ],
    )
    info = pages.read_refresh_confirm(np.zeros((1280, 720, 3), np.uint8), header_y=658, locale="zh-CN")
    assert info["ok"] is None
    assert info["cancel"] is None

    # Actual short button in button region matches
    monkeypatch.setattr(
        "hiro.vision.ocr.ocr_boxes",
        lambda _img, **_kw: [
            _box("100", 200, 320, 260, 360),
            _box("90", 420, 320, 480, 360),
            _box("取消", 150, 460, 270, 500),
            _box("刷新", 440, 460, 560, 500),
        ],
    )
    info2 = pages.read_refresh_confirm(np.zeros((1280, 720, 3), np.uint8), header_y=658, locale="zh-CN")
    assert info2["cancel"] == [210, 1168]
    assert info2["ok"] == [500, 1168]

    # shop._close_refresh_dialog must NOT tap "是否刷新商品列表？" when matching "否"
    taps: list[tuple[int, int]] = []
    f_q = SimpleNamespace(
        locale="zh-CN",
        texts=[_t("是否刷新商品列表？", 120, 760, 520, 810)],
    )
    rt = SimpleNamespace(device=SimpleNamespace(tap=lambda x, y: taps.append((x, y))))
    assert shop.tap_word(rt, f_q, "否", y_min=600, exact=True) is False
    assert taps == []
    f_no = SimpleNamespace(locale="zh-CN", texts=[_t("否", 160, 1120, 240, 1170)])
    assert shop.tap_word(rt, f_no, "否", y_min=600, exact=True) is True
    assert taps == [(200, 1145)]


# ------------------------------------------------------------------ P1-4: guard words_at & Runtime locale forwarding


def test_p1_4_words_at_and_runtime_forward_locale(monkeypatch: pytest.MonkeyPatch) -> None:
    seen_locales: list[str | None] = []

    def fake_screen_texts(_img, _rect=None, *, locale: str | None = None, **_kw):
        seen_locales.append(locale)
        return [_t("取消", 180, 1140, 260, 1180)]

    monkeypatch.setattr(guard, "screen_texts", fake_screen_texts)
    img = np.zeros((1280, 720, 3), dtype=np.uint8)
    frame_zh = Frame(img, 1.0, locale="zh-CN")
    assert guard.words_at(frame_zh, 220, 1160) == ["取消"]
    assert seen_locales[-1] == "zh-CN"

    raw = SimpleNamespace(name="dmm", screenshot=lambda: img, tap=lambda _x, _y: None, swipe=lambda *_a, **_k: None)
    rt = Runtime(raw_device=raw, classify=lambda _img: PageHit("HOME", "test"), locale="zh-CN")
    assert rt.screen.locale == "zh-CN"
    assert rt.device._locale == "zh-CN"


# ------------------------------------------------------------------ P1-5: _click_retry ticket+free ambiguity & locale


def test_p1_5_click_retry_refuses_ambiguous_free_and_ticket(monkeypatch: pytest.MonkeyPatch) -> None:
    clicked: list[tuple[int, int]] = []
    notes: list[str] = []

    class FakeDev:
        def click(self, x: int, y: int) -> None:
            clicked.append((x, y))

        def screenshot(self) -> np.ndarray:
            return np.zeros((1280, 720, 3), dtype=np.uint8)

    seen_locales: list[str | None] = []

    def fake_screen_texts(_img, *, locale: str | None = None, **_kw):
        seen_locales.append(locale)
        return [
            _t("再挑战确认", 260, 580, 460, 620),
            _t("免费次数0，将消耗再挑战券", 120, 700, 600, 750),
            _t("取消", 160, 1140, 260, 1180),
            _t("确定", 460, 1140, 560, 1180),
        ]

    t_now = [0.0]

    def fake_sleep(dt: float) -> None:
        t_now[0] += dt

    monkeypatch.setattr(hif, "device", FakeDev())
    monkeypatch.setattr(hif, "sleep", fake_sleep)
    monkeypatch.setattr(hif, "screen_texts", fake_screen_texts)
    monkeypatch.setattr(hif.time, "monotonic", lambda: t_now[0])

    core = object.__new__(hif.HifCore)
    core.s = SimpleNamespace(note=lambda m: notes.append(m))  # type: ignore[assignment]
    core.RETRY_CONFIRM_WAIT = 2.0
    core.MAX_RETRIES_PER_EXAM = 3
    core.retry_cap = lambda: 3  # type: ignore[method-assign]
    core._retries_so_far = lambda _lbl: 0  # type: ignore[method-assign]

    btn = _t("再挑战", 200, 1100, 320, 1150)
    res_texts = [_t("剩余2次", 200, 1020, 320, 1060), btn]
    out = core._click_retry("r2", btn, res_texts, free_only=True, locale="zh-CN")
    assert out is None
    assert "zh-CN" in seen_locales
    # Clicked retry button (260, 1125) and cancel (210, 1160), NEVER confirm (510, 1160)!
    assert (510, 1160) not in clicked
    assert (210, 1160) in clicked


# ------------------------------------------------------------------ P1-6 & P2-5: cmd_doctor real resources & ledger path


def test_p1_6_and_p2_5_doctor_resources_and_ledger_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HIRO_HOME", str(tmp_path / "custom-home"))
    monkeypatch.delenv("HIRO_DMM_LEDGER_DIR", raising=False)
    monkeypatch.setenv("HIRO_DMM_LOCALE", "zh-CN")

    # P2-5: explicit HIRO_HOME must NOT fall back to ~/.hiro/dmm-ledger
    lp = cmd_doctor._dmm_ledger_path()
    assert lp == tmp_path / "custom-home" / "dmm-ledger" / "dmm-install-ledger.json"

    # P1-6: committed + plugin_healthy MUST NOT fake resources_ready=True when resources weren't inspected
    diag = cmd_doctor.build_dmm_diagnosis(
        probe=True,
        platform_item={
            "ok": True,
            "readiness": {"plugin_healthy": True, "first_frame_valid": True, "session_bound": True},
        },
        ledger_summary={"status": "committed", "phase": "committed"},
        game_dir=tmp_path / "empty-game",
    )
    assert diag["session"]["resource_ready"] is None
    assert diag["stage"] != "ready"
    assert diag["task"]["allowed"] is False

    # When actual resource dir exists and is incomplete -> resources_ready=False, stage=resources_not_ready
    bad_game = tmp_path / "bad-game"
    (bad_game / "GakuLoader" / "PluginData" / "gakumas.localify").mkdir(parents=True)
    diag_bad = cmd_doctor.build_dmm_diagnosis(
        probe=True,
        platform_item={
            "ok": True,
            "readiness": {"plugin_healthy": True, "first_frame_valid": True, "session_bound": True},
        },
        ledger_summary={"status": "committed", "phase": "committed"},
        game_dir=bad_game,
    )
    assert diag_bad["session"]["resource_ready"] is False
    assert diag_bad["stage"] == "resources_not_ready"
    assert diag_bad["task"]["allowed"] is False

    # When actual resource dir is genuinely ready -> resources_ready=True, stage=ready, allowed=True
    ok_game = tmp_path / "ok-game"
    pd = ok_game / "GakuLoader" / "PluginData" / "gakumas.localify"
    pd.mkdir(parents=True)
    (pd / "layout.json").write_text(json.dumps({"layoutVersion": 2}), encoding="utf-8")
    (pd / "resource-index.json").write_text(
        json.dumps({"schemaVersion": 1, "activeTranslation": {"id": "p1", "source": "pack"}}),
        encoding="utf-8",
    )
    diag_ok = cmd_doctor.build_dmm_diagnosis(
        probe=True,
        platform_item={
            "ok": True,
            "readiness": {"plugin_healthy": True, "first_frame_valid": True, "session_bound": True},
        },
        ledger_summary={"status": "committed", "phase": "committed"},
        game_dir=ok_game,
    )
    assert diag_ok["session"]["resource_ready"] is True
    assert diag_ok["stage"] == "ready"
    assert diag_ok["task"]["allowed"] is True


# ------------------------------------------------------------------ P2-1 & P2-2: LocalifyDictionary hints & empty/corrupt


def test_p2_1_and_p2_2_localify_dict_hints_and_fail_closed(tmp_path: Path) -> None:
    loader = tmp_path / "GakuLoader"
    pdata = loader / "PluginData" / "gakumas.localify"
    pack = pdata / "packs" / "zh"
    cfg_dir = loader / "Configs" / "gakumas.localify"
    pack.mkdir(parents=True)
    cfg_dir.mkdir(parents=True)

    # P2-2a: empty resource-index.json with no textPacks / activeTranslation MUST NOT be READY
    (pdata / "resource-index.json").write_text(json.dumps({"schemaVersion": 1}), encoding="utf-8")
    empty_dic = LocalifyDictionary.load_hosted(tmp_path)
    assert empty_dic.state is DictionaryState.UNAVAILABLE

    # P2-2b: corrupt Configs/gakumas.localify/localization.json MUST fail closed (CORRUPT)
    (pdata / "resource-index.json").write_text(
        json.dumps({"schemaVersion": 1, "textPacks": [{"path": "packs/zh"}]}), encoding="utf-8"
    )
    (pack / "masterTrans").mkdir(parents=True)
    (pack / "masterTrans" / "ProduceCard.json").write_text(
        json.dumps(
            {
                "rules": {"primaryKeys": ["id", "upgradeCount"]},
                "data": [{"id": "c1", "upgradeCount": 0, "name": "活力射击"}],
            }
        ),
        encoding="utf-8",
    )
    (cfg_dir / "localization.json").write_text("{corrupt", encoding="utf-8")
    corrupt_dic = LocalifyDictionary.load_hosted(tmp_path)
    assert corrupt_dic.state is DictionaryState.CORRUPT

    # Fix config -> READY, then verify P2-1 unmatched hints return UNKNOWN
    (cfg_dir / "localization.json").write_text(json.dumps({"replaceTexture": False}), encoding="utf-8")
    dic = LocalifyDictionary.load_hosted(tmp_path)
    assert dic.state is DictionaryState.READY
    assert dic.match("活力射击", master_id_hint="no-such-id").status is MatchStatus.UNKNOWN
    assert dic.match("活力射击", upgrade_hint=9).status is MatchStatus.UNKNOWN
    assert dic.match("活力射击", master_id_hint="c1", upgrade_hint=0).status is MatchStatus.UNIQUE


# ------------------------------------------------------------------ P2-3: localify_migration list payload


def test_p2_3_execute_localify_migration_handles_list_files_payload(tmp_path: Path) -> None:
    local_root = tmp_path / "local"
    local_root.mkdir()
    plan_path = tmp_path / "plan.json"
    src_file = local_root / "a.txt"
    src_file.write_text("ok", encoding="utf-8")
    plan_path.write_text(
        json.dumps({"state": "planned", "files": [{"source": "a.txt", "target": "b.txt", "sha256": ""}]}),
        encoding="utf-8",
    )

    class FakeRunner:
        def status(self, _root: Path) -> DataToolResult:
            return DataToolResult(True, "status", 0, "active", {})

        def plan(self, _root: Path, _mid: str, _pp: Path) -> DataToolResult:
            return DataToolResult(True, "plan", 0, "planned", {"files": [{"source": "a.txt"}, {"source": "c.txt"}]})

        def apply(self, _root: Path, _pp: Path) -> DataToolResult:
            return DataToolResult(True, "apply", 0, "active", {"filesVerified": 2})

    res = execute_localify_migration(
        FakeRunner(),  # type: ignore[arg-type]
        local_root=local_root,
        migration_id="m1",
        plan_path=plan_path,
        recover_pending=False,
    )
    assert res["planned_files"] == 2


# ------------------------------------------------------------------ P2-4: rollback catches IniFormatError


def test_p2_4_rollback_protects_corrupted_ini_as_user_modified(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    game_dir = tmp_path / "game"
    state_dir = tmp_path / "ledger"
    game_dir.mkdir()
    state_dir.mkdir()
    mgr = dmm_components.DmmComponentManager(state_dir=state_dir, game_dir=game_dir)
    mgr._save_ledger({"status": "committed", "phase": "committed", "backup_dir": str(tmp_path / "bak")})

    def boom(_gd: Path, _ledger: Any):
        raise IniFormatError("GakuLoader/gakuloader.ini: duplicate key")

    monkeypatch.setattr(dmm_components, "compute_disk_and_backup_state", boom)
    with pytest.raises(dmm_components.UserModifiedConflictError):
        mgr.rollback_to_previous(is_game_or_task_running=lambda: False)


# ------------------------------------------------------------------ P2-6: prepare_gaku_task_device forwards game_dir


def test_p2_6_prepare_gaku_task_device_passes_game_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def fake_assert(*, home=None, game_dir=None, allow_verify=False, locale=None):
        captured["game_dir"] = game_dir

    monkeypatch.setattr(dmm_components, "assert_dmm_tasks_allowed", fake_assert)
    monkeypatch.setattr(dmm_lifecycle, "verify_dmm_runtime_admission", lambda *_a, **_k: "ja")
    monkeypatch.setattr("hiro.devices.is_gaku_autotools_device", lambda _d: True)
    from test_dmm_lifecycle import SessionIdentity, _ready_report

    dev = SimpleNamespace(install_dir=str(tmp_path / "game"), connect=lambda: None,
                          diagnose_readiness=_ready_report,
                          session_identity=SessionIdentity(pid=1, start_time="1", install_dir=str(tmp_path / "game")))
    lease = dmm_lifecycle.prepare_gaku_task_device(dev, owner_prefix="test", locale="ja")
    if lease is not None:
        lease.release()
    assert captured["game_dir"] == tmp_path / "game"


# ------------------------------------------------------------------ P2-8: play_prefs corrupt settings.json


def test_p2_8_play_prefs_missing_ok_corrupt_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HIRO_DMM_LOCALE", raising=False)
    assert play_prefs.resolve_locale_from_settings(tmp_path) == ("ja", "default")
    (tmp_path / "settings.json").write_text("{corrupt", encoding="utf-8")
    with pytest.raises(ValueError, match=r"settings\.json"):
        play_prefs.resolve_locale_from_settings(tmp_path)


# ------------------------------------------------------------------ P2-9: check_text_input reads uncached texts


def test_p2_9_check_text_input_populates_uncached_texts_in_zh() -> None:
    from functools import cached_property

    img = np.zeros((1280, 720, 3), dtype=np.uint8)
    raw = SimpleNamespace(name="dmm", focused_input=True, screenshot=lambda: img)

    class LazyExamFrame(Frame):
        @cached_property
        def has_dialog(self) -> bool:
            return False

        @cached_property
        def texts(self) -> list[Text]:
            return [_t("剩余回合", 20, 40, 140, 80)]

    scr = Screen(raw, lambda: 1.0, locale="zh-CN")
    scr.frame = LazyExamFrame(img, 1.0, locale="zh-CN")
    # Ensure "texts" is NOT pre-populated in __dict__
    assert "texts" not in scr.frame.__dict__
    with pytest.raises(guard.DangerBlocked, match="考试"):
        guard.check_text_input(scr, locale="zh-CN", focused_input_context=True)


def test_live_title_menu_cache_and_data_deletion_blocked() -> None:
    """实机标题菜单捕获的毁灭性选项必须在 zh-CN 守卫硬拦截，关闭/取消不受误伤。"""
    for danger in ("清除全部缓存", "清除缓存", "删除本地数据", "刪除本地數拠", "重置账号", "注销"):
        assert guard.hits_danger_word(danger, locale="zh-CN") is not None, danger
    for safe in ("关闭", "取消", "菜单", "联系我们", "常见问题", "图像设置"):
        assert guard.hits_danger_word(safe, locale="zh-CN") is None, safe
