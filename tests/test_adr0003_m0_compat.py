"""ADR-0003 M0 自动化兼容性保护网：基线、耦合审计、七组历史实验、跨仓契约、关键行为与不兼容拦截陷阱。"""

from __future__ import annotations

import hashlib
import json
import sys
import zipfile
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from hiro.defaults.exam_state import ScreenExamStateSource
from hiro.devices import active as active_devices
from hiro.devices.dmm_components import (
    AssetSpec,
    ComponentManifest,
    DmmComponentManager,
    PendingVerificationBlockedError,
    UserModifiedConflictError,
)
from hiro.devices.dmm_lifecycle import DmmLifecycleManager, DmmOperationLease, OperationLeaseBusyError
from hiro.devices.exam_direct import HifR2DirectObserver, extract_r2_snapshot_from_ui
from hiro.devices.gaku_autotools import (
    GakuAutoToolsDevice,
    InputFrozenError,
    InputOutcome,
    ReadinessReport,
    SessionIdentity,
    SessionMismatchError,
    TokenRejectedError,
    _PostSendTransportError,
)
from hiro.loop import ap_refill, comm_error
from hiro.loop.errors import ResumeBlocked
from hiro.runtime import UNKNOWN, DangerBlocked, Frame, Runtime, close_game, guard, nav, opening
from hiro.vision.ocr import Box, Text
from hiro.vision.ui_templates import Match

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.compat_verify import (  # noqa: E402
    DEFAULT_GAKU_REPO,
    audit_coupling_registry,
    check_baselines,
    check_historical_behaviors,
    check_historical_patch_drift,
    check_protocol_vectors,
    extract_historical_reduce_helpers,
    extract_upstream_comm_error_handle,
    load_toml,
    probe_comm_error_session_expired,
    probe_hold_remaining_unread_and_zero,
)

pytestmark = [pytest.mark.synthetic, pytest.mark.play_free]


@pytest.fixture(autouse=True)
def _clean_session_freezes() -> Iterator[None]:
    GakuAutoToolsDevice._SESSION_FREEZES.clear()
    yield
    GakuAutoToolsDevice._SESSION_FREEZES.clear()


def _load_vectors() -> dict[str, Any]:
    return json.loads((ROOT / "compat" / "fixtures" / "gaku_protocol_vectors.json").read_text(encoding="utf-8"))


class _VectorTransport:
    """使用 compat/fixtures/gaku_protocol_vectors.json 驱动真实 GakuAutoToolsDevice 的离线假传输层。"""

    def __init__(
        self,
        version_payload: dict[str, Any],
        *,
        ui_snapshot: dict[str, Any] | None = None,
        write_error_on: str | None = None,
        status_code: int = 200,
    ) -> None:
        self.version_payload = version_payload
        self.ui_snapshot = ui_snapshot or {"ok": True, "snapshotSeq": 1, "nodes": []}
        self.write_error_on = write_error_on
        self.status_code = status_code
        self.requests: list[tuple[str, str, dict[str, Any] | None]] = []

    def request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        timeout: float = 3.0,
    ) -> tuple[int, dict[str, str], bytes]:
        del timeout
        self.requests.append((method, path, body))
        if self.status_code == 401:
            return 401, {}, json.dumps({"ok": False, "error": "unauthorized"}).encode("utf-8")

        if method == "GET" and path == "/health":
            return 200, {}, json.dumps(self.version_payload["health"]).encode("utf-8")
        if method == "GET" and path == "/status":
            return 200, {}, json.dumps(self.version_payload["status"]).encode("utf-8")
        if method == "GET" and path == "/tools":
            return 200, {}, json.dumps(self.version_payload["tools"]).encode("utf-8")
        if method == "GET" and path.startswith("/ui/snapshot"):
            return 200, {}, json.dumps(self.ui_snapshot).encode("utf-8")
        if method == "GET" and path == "/frame.raw":
            raw = np.full((1280, 720, 3), 120, dtype=np.uint8).tobytes()
            headers = {
                "x-frame-seq": "1",
                "x-frame-width": "720",
                "x-frame-height": "1280",
                "x-client-width": "720",
                "x-client-height": "1280",
                "x-frame-format": "bgr24",
            }
            return 200, headers, raw

        if self.write_error_on and path == self.write_error_on:
            raise _PostSendTransportError(f"simulated post-send timeout on {path}")
        if path in {"/input/tap", "/input/swipe", "/input/text", "/input/backspace", "/input/guard", "/window/guard"}:
            return 200, {}, json.dumps({"ok": True}).encode("utf-8")
        return 404, {}, json.dumps({"ok": False, "error": "not_found"}).encode("utf-8")


def _make_gaku_device(
    transport: _VectorTransport,
    *,
    expected_identity: SessionIdentity | None = None,
) -> GakuAutoToolsDevice:
    now = {"t": 100.0}
    dev = GakuAutoToolsDevice(
        host="127.0.0.1",
        port=18499,
        token="synthetic-compat-token",
        install_dir="C:/Games/GakumasSynthetic",
        expected_identity=expected_identity,
        clock=lambda: now["t"],
        sleep=lambda s: now.__setitem__("t", now["t"] + s),
        require_identity=expected_identity is not None,
    )
    dev._http = transport  # type: ignore[assignment]
    return dev


# ---------------------------------------------------------------- 1. 基线与耦合清单守卫


def test_baseline_lock_and_history_rewrite_detection() -> None:
    baseline = load_toml(ROOT / "compat" / "baseline.toml")
    gaku_repo = DEFAULT_GAKU_REPO if DEFAULT_GAKU_REPO.exists() else None
    res = check_baselines(ROOT, gaku_repo, baseline)
    assert res.status in {"verified", "unverified"}, res.details
    assert res.details["history_rewritten"] is True
    assert "upstream.sha" in res.details["resolved"]
    assert "hiro.main" in res.details["resolved"]


def test_coupling_registry_matches_host_ast_and_zero_unregistered() -> None:
    registry = load_toml(ROOT / "compat" / "patches.toml")
    audit = audit_coupling_registry(ROOT, registry)
    assert audit["ok"] is True, audit
    assert audit["missing_files"] == []
    assert audit["missing_symbols"] == []
    assert audit["unregistered_python_imports"] == []
    assert audit["unregistered_go_refs"] == []


# ---------------------------------------------------------------- 2. 七组历史实验固化回归


def test_historical_seven_commits_patch_drift_reproducible() -> None:
    baseline = load_toml(ROOT / "compat" / "baseline.toml")
    res = check_historical_patch_drift(ROOT, baseline)
    assert res.status == "verified", res.details
    rows = res.details["rows"]
    assert len(rows) == 7
    assert sum(r["files"] for r in rows) == 29
    assert sum(r["old_baseline_fails"] for r in rows) == 11
    assert sum(r["h_main_fails"] for r in rows) == 14


def test_historical_573_upstream_session_expired_incompatibility_detected() -> None:
    baseline = load_toml(ROOT / "compat" / "baseline.toml")
    res = check_historical_behaviors(ROOT, baseline)
    assert res.status == "verified", res.details
    ce = res.details["comm_error"]
    assert ce["local"]["clicks"] == []
    assert len(ce["pr573"]["clicks"]) == 1
    assert len(ce["upstream"]["clicks"]) == 1


def test_historical_633_635_reduce_unread_zero_and_dedup_risk() -> None:
    baseline = load_toml(ROOT / "compat" / "baseline.toml")
    res = check_historical_behaviors(ROOT, baseline)
    assert res.status == "verified", res.details
    rd = res.details["reduce"]
    assert rd["pr633"]["unread_after_plugin"] == 1
    assert rd["pr633"]["held_screen_8"] is False
    assert rd["pr633"]["zero_preserved"] is False
    assert rd["pr635"]["unread_after_plugin"] == 0
    assert rd["pr635"]["held_screen_8"] is True
    assert rd["pr635"]["zero_preserved"] is True
    assert rd["upstream"]["dedup_second"] == (1, None)


# ---------------------------------------------------------------- 3. 跨仓库契约与脱敏向量


def test_protocol_vectors_are_sanitized_and_complete() -> None:
    gaku_repo = DEFAULT_GAKU_REPO if DEFAULT_GAKU_REPO.exists() else None
    res = check_protocol_vectors(ROOT / "compat" / "fixtures" / "gaku_protocol_vectors.json", gaku_repo)
    assert res.status in {"verified", "unverified"}, res.details


def test_cross_repo_matrix_g_v010_d97cc20_6fc355e() -> None:
    vectors = _load_vectors()
    versions = vectors["versions"]
    snaps = vectors["r2_snapshots"]

    # G 25ffe01 (v0.1.0): 无 capabilities，无 r2_exam_direct
    dev_v01 = _make_gaku_device(_VectorTransport(versions["g_v0_1_0_25ffe01"]))
    dev_v01.fetch_status()
    caps_v01 = dev_v01.probe_capabilities()
    assert "r2_exam_direct" not in caps_v01

    # G d97cc20 (candidate): 有 capabilities 与 ui_snapshot_seq，无 r2_exam_direct
    expected_id = SessionIdentity(
        install_dir="C:/Games/GakumasSynthetic",
        pid=42420,
        start_time="2026-12-15T00:00:00Z",
    )
    dev_cand = _make_gaku_device(_VectorTransport(versions["g_candidate_d97cc20"]), expected_identity=expected_id)
    dev_cand.fetch_status()
    caps_cand = dev_cand.probe_capabilities()
    assert "ui_snapshot_seq" in caps_cand
    assert "r2_exam_direct" not in caps_cand

    # G 6fc355e (r2 recovery): 有 r2_exam_direct，合法三项含 score=0 必须采信
    t_r2 = _VectorTransport(
        versions["g_r2_recovery_6fc355e"], ui_snapshot=snaps["valid_runtime_model_zero_score"]["payload"]
    )
    dev_r2 = _make_gaku_device(t_r2, expected_identity=expected_id)
    dev_r2.fetch_status()
    assert "r2_exam_direct" in dev_r2.probe_capabilities()
    snap_ok = extract_r2_snapshot_from_ui(
        t_r2.ui_snapshot, session_key="synthetic-session", exam_id="exam-r2-compat", decision_point=1
    )
    obs = HifR2DirectObserver(session_key="synthetic-session", exam_id="exam-r2-compat", exam_label="r2")
    res_ok = obs.resolve(
        decision_point=1, vision_fields={"remaining_turns": 5, "hp": 17, "score": 0}, direct_snapshot=snap_ok
    )
    assert res_ok.source == "direct"
    assert res_ok.values == {"remaining_turns": 5, "hp": 17, "score": 0}

    # 所有 R2 拒绝向量（缺项/遮挡/弹窗/未稳定/未反映/错实例/旧占位/不可用）必须回退，0 混源
    vision_fb = {"remaining_turns": 4, "hp": 15, "score": 320}
    dp = 10
    for name, item in snaps.items():
        if item["expected"] == "accept":
            continue
        dp += 1
        if item["expected"] == "reject_after_action":
            obs.mark_action_sent()
        parsed = extract_r2_snapshot_from_ui(
            item["payload"], session_key="synthetic-session", exam_id="exam-r2-compat", decision_point=dp
        )
        res_bad = obs.resolve(decision_point=dp, vision_fields=vision_fb, direct_snapshot=parsed)
        assert res_bad.source == "vision", f"{name} should fall back to vision, got {res_bad}"
        assert res_bad.values == vision_fb


def test_cross_repo_auth_401_and_pid_mismatch_rejected() -> None:
    vectors = _load_vectors()
    dev_401 = _make_gaku_device(_VectorTransport(vectors["versions"]["g_r2_recovery_6fc355e"], status_code=401))
    with pytest.raises(TokenRejectedError):
        dev_401.fetch_status()

    wrong_id = SessionIdentity(
        install_dir="C:/Games/GakumasSynthetic",
        pid=99999,
        start_time="2026-12-15T00:00:00Z",
    )
    dev_mismatch = _make_gaku_device(
        _VectorTransport(vectors["versions"]["g_r2_recovery_6fc355e"]),
        expected_identity=wrong_id,
    )
    with pytest.raises(SessionMismatchError):
        dev_mismatch.fetch_status()


# ---------------------------------------------------------------- 4. 关键行为保护网


@pytest.mark.parametrize(
    ("path", "call_fn"),
    [
        ("/input/tap", lambda d: d.tap(100, 200)),
        ("/input/swipe", lambda d: d.swipe(100, 200, 100, 500)),
        ("/input/text", lambda d: d.type_text("deck1")),
        ("/input/backspace", lambda d: d.backspace(2)),
    ],
)
def test_input_freeze_blocks_all_write_primitives_and_persists_across_reconnect(path: str, call_fn: Any) -> None:
    vectors = _load_vectors()
    identity = SessionIdentity(
        install_dir="C:/Games/GakumasSynthetic",
        pid=42420,
        start_time="2026-12-15T00:00:00Z",
    )
    t1 = _VectorTransport(vectors["versions"]["g_r2_recovery_6fc355e"], write_error_on=path)
    dev1 = _make_gaku_device(t1, expected_identity=identity)
    dev1.screenshot()
    with pytest.raises(InputFrozenError):
        call_fn(dev1)
    assert dev1.last_input_outcome == InputOutcome.OUTCOME_UNKNOWN
    assert dev1.is_input_frozen is True

    # 同一实例重连新设备对象必须继承冻结，且绝对不再发出写 HTTP 请求
    t2 = _VectorTransport(vectors["versions"]["g_r2_recovery_6fc355e"])
    dev2 = _make_gaku_device(t2, expected_identity=identity)
    dev2.screenshot()
    req_before = len(t2.requests)
    with pytest.raises(InputFrozenError):
        dev2.tap(120, 240)
    assert len(t2.requests) == req_before


def test_session_binding_lease_and_bound_graceful_exit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. DmmOperationLease 跨 owner 互斥、同 owner 可重入
    lock_root = tmp_path / "locks"
    lease1 = DmmOperationLease("C:/Games/GakumasSynthetic", owner_token="owner-a", lock_root=lock_root)
    with lease1:
        with DmmOperationLease("C:/Games/GakumasSynthetic", owner_token="owner-a", lock_root=lock_root):
            pass
        assert (
            DmmOperationLease("C:/Games/GakumasSynthetic", owner_token="owner-b", lock_root=lock_root).acquire()
            is False
        )
        with (
            pytest.raises(OperationLeaseBusyError),
            DmmOperationLease("C:/Games/GakumasSynthetic", owner_token="owner-b", lock_root=lock_root),
        ):
            pass

    # 2. DmmLifecycleManager 绑定进程优雅退出
    mgr = DmmLifecycleManager(install_dir="C:/Games/GakumasSynthetic", lock_root=lock_root)
    bound = SessionIdentity(install_dir="C:/Games/GakumasSynthetic", pid=42420, start_time="2026-12-15T00:00:00Z")
    alive_calls = {"n": 0}

    def is_alive(_pid: int) -> bool:
        alive_calls["n"] += 1
        return alive_calls["n"] < 2

    res = mgr.graceful_exit(
        bound,
        owner_token="exit-owner",
        verify_process=lambda b: b.pid == 42420,
        send_graceful_close=lambda _b: None,
        is_process_alive=is_alive,
        timeout_s=2.0,
        poll_s=0.0,
    )
    assert res.exited is True

    # 3. close_game 在 GakuAutoTools 下禁止 taskkill
    monkeypatch.setattr(close_game, "device_kind", lambda: "dmm")
    assert close_game._use_gaku_graceful_exit("dmm", {}) is True


def test_forbidden_operations_redlines(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. GuardedDevice 拦ジュエル / リタイア
    dev_taps: list[tuple[int, int]] = []
    fake_dev = SimpleNamespace(
        name="fake", screenshot=lambda: np.zeros((1280, 720, 3), np.uint8), tap=lambda x, y: dev_taps.append((x, y))
    )
    rt = Runtime(fake_dev, lambda _img: UNKNOWN, clock=lambda: 0.0, sleep=lambda _s: None)
    f = Frame(np.zeros((1280, 720, 3), np.uint8), 0.0)
    f.__dict__.update(texts=[Text("ジュエルで回復", Box(300, 880, 420, 920))], has_dialog=False, dialog=None)
    rt.screen.frame = f
    monkeypatch.setattr(guard, "word_at", lambda _fr, _x, _y: "ジュエルで回復")
    with pytest.raises(DangerBlocked):
        rt.device.tap(360, 900)
    assert dev_taps == []

    # 2. ap_refill 绝不在ジュエル确认框点回復する
    stage = {"s": "shortfall"}
    clicks: list[tuple[int, int]] = []
    now = {"t": 0.0}

    def ocr(_img: Any) -> list[tuple[str, float, tuple[int, int, int, int]]]:
        if stage["s"] == "shortfall":
            return [("AP不足", 0.99, (320, 480, 400, 520)), ("回復する", 0.99, (440, 885, 520, 915))]
        if stage["s"] == "list":
            return [
                ("AP回復", 0.99, (120, 185, 200, 215)),
                ("APドリンク", 0.99, (160, 920, 240, 955)),
                ("使う", 0.99, (510, 920, 590, 955)),
            ]
        return [
            ("ジュエルを消費してAPを回復しますか？", 0.99, (200, 620, 520, 660)),
            ("キャンセル", 0.99, (180, 1145, 260, 1175)),
            ("回復する", 0.99, (460, 1145, 540, 1175)),
        ]

    def click(x: int, y: int) -> None:
        clicks.append((x, y))
        if stage["s"] == "shortfall":
            stage["s"] = "list"
        elif stage["s"] == "list":
            stage["s"] = "confirm"

    refill_res = ap_refill.refill(
        lambda: np.zeros((1280, 720, 3), np.uint8),
        click,
        ocr,
        sleep=lambda s: now.__setitem__("t", now["t"] + s),
        clock=lambda: now["t"],
        log=lambda _m: None,
    )
    assert refill_res["ok"] is False
    assert (500, 1160) not in clicks

    # 3. opening 别设备破弃框不点「開始する」
    o_taps: list[tuple[int, int]] = []
    o_dev = SimpleNamespace(
        name="fake", screenshot=lambda: np.zeros((1280, 720, 3), np.uint8), tap=lambda x, y: o_taps.append((x, y))
    )
    o_rt = Runtime(
        o_dev,
        lambda _img: UNKNOWN,
        clock=lambda: now["t"],
        sleep=lambda s: now.__setitem__("t", now["t"] + s),
    )
    home = Frame(np.zeros((1280, 720, 3), np.uint8), 0.0)
    home.__dict__.update(texts=[], seen={"Daily.ButtonHomeCurrent": (359, 1155)})
    discard = Frame(np.zeros((1280, 720, 3), np.uint8), 0.0)
    discard.__dict__.update(
        texts=[Text("キャンセル", Box(190, 1148, 250, 1172)), Text("開始する", Box(470, 1148, 530, 1172))],
        seen={"Produce.BreakProduceDialog.Title": (360, 500)},
    )
    q = [home]

    def shot() -> Frame:
        fr = q.pop(0) if len(q) > 1 else q[0]
        o_rt.screen.frame = fr
        return fr

    def tap_o(x: int, y: int) -> None:
        o_taps.append((x, y))
        q[:] = [discard]

    o_dev.tap = tap_o
    o_rt.screen.shot = shot
    monkeypatch.setattr(
        nav,
        "find",
        lambda fr, name, **_kw: (
            Match(Box(*(p := fr.seen[name]), p[0] + 1, p[1] + 1), 0.9) if name in getattr(fr, "seen", {}) else None
        ),
    )
    monkeypatch.setattr(guard, "word_at", lambda _fr, _x, _y: None)
    with pytest.raises(ResumeBlocked, match="破棄"):
        opening.enter_produce(o_rt, new=True)
    assert (500, 1160) not in o_taps

    # 4. comm_error 在 session_expired 弹窗下 0 次点击タイトルへ
    ce_probe = probe_comm_error_session_expired(comm_error.handle)
    assert ce_probe["clicks"] == []


def test_r2_atomic_same_source_fallback_and_recovery(monkeypatch: pytest.MonkeyPatch) -> None:
    vectors = _load_vectors()
    snaps = vectors["r2_snapshots"]
    identity = SessionIdentity(
        install_dir="C:/Games/GakumasSynthetic",
        pid=42420,
        start_time="2026-12-15T00:00:00Z",
    )
    t = _VectorTransport(
        vectors["versions"]["g_r2_recovery_6fc355e"], ui_snapshot=snaps["valid_runtime_model_zero_score"]["payload"]
    )
    dev = _make_gaku_device(t, expected_identity=identity)
    dev.fetch_status()
    dev.probe_capabilities()
    monkeypatch.setattr(active_devices, "current", lambda: SimpleNamespace(raw_device=dev))

    src = ScreenExamStateSource()
    src.begin({"exam": "r2"})
    assert src._r2_observer is not None

    frame = SimpleNamespace(
        img=np.zeros((1280, 720, 3), np.uint8), exam_label="hif_r2", remaining=None, hp=None, score=None
    )
    prep = src.prepare_frame(frame)
    assert prep is not None and prep["use_direct_only"] is True
    assert frame.remaining == 5 and frame.hp == 17
    res_ok = src._r2_observer.resolve(
        decision_point=prep["decision_point"],
        vision_fields={"remaining_turns": 5, "hp": 17, "score": 0},
        direct_snapshot=prep["direct_snap"],
    )
    assert res_ok.source == "direct"
    assert res_ok.values == {"remaining_turns": 5, "hp": 17, "score": 0}

    # 单字段缺失 -> 整组回退视觉（0 混源）
    t.ui_snapshot = snaps["reject_missing_score"]["payload"]
    frame_fb = SimpleNamespace(
        img=np.zeros((1280, 720, 3), np.uint8), exam_label="hif_r2", remaining=4, hp=15, score=320
    )
    prep_fb = src.prepare_frame(frame_fb)
    assert prep_fb is not None and prep_fb["use_direct_only"] is False
    res_fb = src._r2_observer.resolve(
        decision_point=prep_fb["decision_point"],
        vision_fields={"remaining_turns": 4, "hp": 15, "score": 320},
        direct_snapshot=prep_fb["direct_snap"],
    )
    assert res_fb.source == "vision"
    assert res_fb.values == {"remaining_turns": 4, "hp": 15, "score": 320}

    # 动作后有效恢复 -> 切回直读
    src._r2_observer.mark_action_sent()
    t.ui_snapshot = snaps["valid_runtime_model_after_action"]["payload"]
    frame_rec = SimpleNamespace(
        img=np.zeros((1280, 720, 3), np.uint8), exam_label="hif_r2", remaining=4, hp=15, score=320
    )
    prep_rec = src.prepare_frame(frame_rec)
    assert prep_rec is not None and prep_rec["use_direct_only"] is True
    res_rec = src._r2_observer.resolve(
        decision_point=prep_rec["decision_point"],
        vision_fields={"remaining_turns": 4, "hp": 15, "score": 320},
        direct_snapshot=prep_rec["direct_snap"],
    )
    assert res_rec.source == "direct"
    assert res_rec.values == {"remaining_turns": 4, "hp": 15, "score": 320}


def test_component_lifecycle_install_gate_rollback_and_crash_recovery(tmp_path: Path) -> None:
    game_dir = tmp_path / "game"
    state_dir = tmp_path / "ledger"
    game_dir.mkdir()
    (game_dir / "gakumas.exe").write_bytes(b"exe")
    (game_dir / "version.dll").write_bytes(b"old-loader")

    payload = b"new-plugin-bytes"
    zip_path = tmp_path / "plugin.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("plugins/GakuAutoTools.dll", payload)
    zip_sha = hashlib.sha256(zip_path.read_bytes()).hexdigest()

    manifest = ComponentManifest(
        manifest_id="m0-test-0.2.0",
        runtime_version="0.2.0",
        assets=(
            AssetSpec(
                name="gaku",
                version="0.2.0",
                asset_filename="plugin.zip",
                sha256=zip_sha,
                download_url="file://unused",
                target_files={"plugins/GakuAutoTools.dll": "plugins/GakuAutoTools.dll"},
            ),
        ),
        capabilities=frozenset({"r2_exam_direct"}),
    )
    mgr = DmmComponentManager(state_dir, game_dir)
    mgr.stage_and_install(
        manifest,
        fetch_asset=lambda _a, _d: zip_path,
        previous_runtime_version="0.1.0",
        is_game_or_task_running=lambda: False,
    )
    with pytest.raises(PendingVerificationBlockedError):
        mgr.assert_normal_tasks_allowed()

    # 验收失败自动回滚且恢复原目录状态（不留多余文件）
    bad_ready = ReadinessReport(
        plugin_healthy=True,
        window_found=True,
        ui_readable=False,
        first_frame_valid=False,
        virtual_input_ready=False,
        session_bound=False,
        version="0.2.0",
        errors=["missing_r2_exam_direct"],
    )
    out = mgr.verify_and_commit(probe_readiness=lambda: bad_ready, is_game_running=lambda: False)
    assert out["status"] == "rolled_back"
    assert not (game_dir / "plugins" / "GakuAutoTools.dll").exists()

    # 正常安装 + 验收通过后，若用户修改文件，回滚必须拒绝覆写
    mgr.stage_and_install(
        manifest,
        fetch_asset=lambda _a, _d: zip_path,
        previous_runtime_version="0.1.0",
        is_game_or_task_running=lambda: False,
    )
    good_ready = ReadinessReport(
        plugin_healthy=True,
        window_found=True,
        ui_readable=True,
        first_frame_valid=True,
        virtual_input_ready=True,
        session_bound=True,
        text_input_ready=True,
        version="0.2.0",
        frame_source="present",
        client_size=(720, 1280),
    )
    committed = mgr.verify_and_commit(probe_readiness=lambda: good_ready, is_game_running=lambda: False)
    assert committed["status"] == "committed"
    mgr.assert_normal_tasks_allowed()

    (game_dir / "plugins" / "GakuAutoTools.dll").write_bytes(b"user-edited")
    with pytest.raises(UserModifiedConflictError):
        mgr.rollback_to_previous(is_game_or_task_running=lambda: False)


# ---------------------------------------------------------------- 5. 故意引入不兼容样例拦截证明


def test_canary_catches_injected_upstream_573_click() -> None:
    baseline = load_toml(ROOT / "compat" / "baseline.toml")
    sha_573 = next(e["sha"] for e in baseline["historical_experiments"] if e["pr"] == 573)
    bad_handle = extract_upstream_comm_error_handle(ROOT, sha_573)
    res = probe_comm_error_session_expired(bad_handle)
    assert len(res["clicks"]) == 1, "故意注入的 #573 上游 handle 必须被拦截并检出点击 タイトルへ"


def test_canary_catches_injected_upstream_633_unread_bug() -> None:
    baseline = load_toml(ROOT / "compat" / "baseline.toml")
    sha_633 = next(e["sha"] for e in baseline["historical_experiments"] if e["pr"] == 633)
    ns = extract_historical_reduce_helpers(ROOT, sha_633)
    res = probe_hold_remaining_unread_and_zero(ns)
    assert res["unread_after_plugin"] == 1 and res["held_screen_8"] is False


def test_canary_catches_unregistered_coupling_and_missing_symbol() -> None:
    registry = load_toml(ROOT / "compat" / "patches.toml")
    audit_unreg = audit_coupling_registry(
        ROOT,
        registry,
        extra_python_files={
            "src/hiro/fake_unregistered_caller.py": "from hiro.devices.gaku_autotools import GakuAutoToolsDevice\n"
        },
    )
    assert audit_unreg["ok"] is False
    assert any("fake_unregistered_caller.py" in item for item in audit_unreg["unregistered_python_imports"])

    broken_reg = json.loads(json.dumps(registry))
    broken_reg["coupling"][0]["host_symbols"] = ["NonExistentSymbolForCanary"]
    audit_sym = audit_coupling_registry(ROOT, broken_reg)
    assert audit_sym["ok"] is False
    assert any("NonExistentSymbolForCanary" in item for item in audit_sym["missing_symbols"])


def test_canary_catches_tampered_g_payload_and_frozen_write() -> None:
    vectors = _load_vectors()
    tampered = json.loads(json.dumps(vectors["r2_snapshots"]["valid_runtime_model_zero_score"]["payload"]))
    del tampered["examState"]["score"]
    obs = HifR2DirectObserver(session_key="synthetic-session", exam_id="exam-r2-compat", exam_label="hif_r2")
    res = obs.resolve(
        decision_point=1,
        vision_fields={"remaining_turns": 5, "hp": 17, "score": 0},
        direct_snapshot=extract_r2_snapshot_from_ui(
            tampered, session_key="synthetic-session", exam_id="exam-r2-compat", decision_point=1
        ),
    )
    assert res.source == "vision"
    assert res.values == {"remaining_turns": 5, "hp": 17, "score": 0}

    identity = SessionIdentity(install_dir="C:/Games/GakumasSynthetic", pid=42420, start_time="2026-12-15T00:00:00Z")
    t = _VectorTransport(vectors["versions"]["g_r2_recovery_6fc355e"], write_error_on="/input/tap")
    dev = _make_gaku_device(t, expected_identity=identity)
    dev.screenshot()
    with pytest.raises(InputFrozenError):
        dev.tap(10, 20)
    reqs_after_freeze = len(t.requests)
    with pytest.raises(InputFrozenError):
        dev.type_text("should-never-send")
    assert len(t.requests) == reqs_after_freeze
