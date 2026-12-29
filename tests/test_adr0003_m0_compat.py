"""ADR-0003 M0 自动化兼容性保护网：基线、耦合审计、七组历史实验、跨仓契约、关键行为与不兼容拦截陷阱。"""

from __future__ import annotations

import hashlib
import json
import subprocess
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
    audit_coupling_registry,
    check_baselines,
    check_historical_patch_drift,
    check_protocol_vectors,
    load_toml,
    probe_comm_error_session_expired,
    probe_hold_remaining_unread_and_zero,
)

pytestmark = [pytest.mark.synthetic, pytest.mark.play_free]


@pytest.fixture(autouse=True)
def _clean_session_freezes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    monkeypatch.setenv("HIRO_HOME", str(tmp_path / "hiro_home"))
    monkeypatch.delenv("HIRO_DMM_PENDING_DIR", raising=False)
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
        identity_resolver=lambda _port: (
            SessionIdentity(install_dir="C:/Games/GakumasSynthetic", pid=42420, start_time="2026-12-15T00:00:00Z")
            if expected_identity is not None
            else None
        ),
        clock=lambda: now["t"],
        sleep=lambda s: now.__setitem__("t", now["t"] + s),
        require_identity=expected_identity is not None,
        require_lease=False,
        require_guard_approval=False,
    )
    dev._http = transport  # type: ignore[assignment]
    return dev


# ---------------------------------------------------------------- 1. 基线与耦合清单守卫


def _git_synth(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return res.stdout.strip()


def _commit_synth(repo: Path, rel: str, content: str, msg: str) -> str:
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    _git_synth(repo, "add", rel)
    _git_synth(repo, "commit", "-m", msg)
    return _git_synth(repo, "rev-parse", "HEAD")


def _init_synth_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git_synth(path, "init", "-b", "main")
    _git_synth(path, "config", "user.email", "compat-test@example.invalid")
    _git_synth(path, "config", "user.name", "Compat Test")
    _commit_synth(path, "README.md", "base\n", "chore: init")
    return path


def test_baseline_lock_and_history_rewrite_detection(tmp_path: Path) -> None:
    repo = _init_synth_repo(tmp_path / "hiro")
    mb_sha = _commit_synth(repo, "src/hiro/core.py", "v=1\n", "base")
    _git_synth(repo, "checkout", "-b", "old_up", mb_sha)
    prev_base = _commit_synth(repo, "src/hiro/old.py", "old\n", "old base")
    rewritten_from = _commit_synth(repo, "src/hiro/old2.py", "old2\n", "rewritten from")

    _git_synth(repo, "checkout", "-b", "new_up", mb_sha)
    rewritten_to = _commit_synth(repo, "src/hiro/new.py", "new\n", "rewritten to")
    up_sha = _commit_synth(repo, "src/hiro/new2.py", "new2\n", "upstream head")

    _git_synth(repo, "checkout", "main")
    h_main = _commit_synth(repo, "src/hiro/fork.py", "fork\n", "h main")

    g_repo = _init_synth_repo(tmp_path / "gaku")
    g_main = _commit_synth(g_repo, "src/GakuAutoToolsPlugin.cpp", "// main\n", "g main")
    g_cand = _commit_synth(g_repo, "src/GakuAutoToolsPlugin.cpp", "// cand\n", "g cand")
    g_r2 = _commit_synth(g_repo, "src/GakuAutoToolsPlugin.cpp", "// r2\n", "g r2")

    baseline = {
        "upstream": {
            "sha": up_sha,
            "previous_baseline_sha": prev_base,
            "rewritten_from_sha": rewritten_from,
            "rewritten_to_sha": rewritten_to,
            "merge_base_with_h_main": mb_sha,
            "expect_history_rewritten": True,
        },
        "hiro": {"main_sha": h_main, "branches": []},
        "gaku_autotools": {"main_sha": g_main, "candidate_sha": g_cand, "r2_recovery_sha": g_r2},
    }

    res_ok = check_baselines(repo, g_repo, baseline)
    assert res_ok.status == "verified", res_ok.details
    assert res_ok.details["history_rewritten"] is True
    assert "upstream.sha" in res_ok.details["resolved"]
    assert "gaku.r2_recovery_sha" in res_ok.details["resolved"]

    res_no_g = check_baselines(repo, None, baseline)
    assert res_no_g.status == "unverified", res_no_g.details


def test_coupling_registry_matches_host_ast_and_zero_unregistered() -> None:
    registry = load_toml(ROOT / "compat" / "patches.toml")
    audit = audit_coupling_registry(ROOT, registry)
    assert audit["ok"] is True, audit
    assert audit["missing_files"] == []
    assert audit["missing_symbols"] == []
    assert audit["unregistered_python_imports"] == []
    assert audit["unregistered_go_refs"] == []


# ---------------------------------------------------------------- 2. 七组历史实验固化回归


def test_historical_seven_commits_patch_drift_reproducible(tmp_path: Path) -> None:
    baseline_cfg = load_toml(ROOT / "compat" / "baseline.toml")
    exps = baseline_cfg["historical_experiments"]
    assert len(exps) == 7
    assert sum(int(e["expected_files"]) for e in exps) == 29
    assert sum(int(e["expected_old_baseline_fails"]) for e in exps) == 11
    assert sum(int(e["expected_h_main_fails"]) for e in exps) == 14

    # 在自包含合成仓库验证 check_historical_patch_drift 的冲突与无冲突判定逻辑
    repo = _init_synth_repo(tmp_path / "drift")
    _commit_synth(repo, "src/hiro/clean.py", "def a():\n    return 1\n", "clean base")
    _commit_synth(repo, "src/hiro/conflict.py", "def b():\n    return 1\n", "conflict base")
    old_base = _git_synth(repo, "rev-parse", "HEAD")

    _git_synth(repo, "checkout", "-b", "h_branch", old_base)
    h_main = _commit_synth(repo, "src/hiro/conflict.py", "def b_fork():\n    return 99\n", "fork diverged")

    _git_synth(repo, "checkout", "-b", "up_branch", old_base)
    exp_sha = _commit_synth(
        repo,
        "src/hiro/conflict.py",
        "def b():\n    return 2\n",
        "up change conflict",
    )
    exp_clean = _commit_synth(
        repo,
        "src/hiro/clean.py",
        "def a():\n    return 2\n",
        "up change clean",
    )

    synth_baseline = {
        "upstream": {"previous_baseline_sha": old_base},
        "hiro": {"main_sha": h_main},
        "historical_experiments": [
            {
                "pr": 1,
                "sha": exp_sha,
                "title": "conflict",
                "expected_files": 1,
                "expected_old_baseline_fails": 0,
                "expected_h_main_fail_paths": ["src/hiro/conflict.py"],
            },
            {
                "pr": 2,
                "sha": exp_clean,
                "title": "clean",
                "expected_files": 1,
                "expected_old_baseline_fails": 0,
                "expected_h_main_fail_paths": [],
            },
        ],
    }
    res = check_historical_patch_drift(repo, synth_baseline)
    assert res.status == "verified", res.details
    assert len(res.details["rows"]) == 2


def test_historical_573_upstream_session_expired_incompatibility_detected() -> None:
    local_res = probe_comm_error_session_expired(comm_error.handle)
    assert local_res["clicks"] == []

    def bad_upstream_handle(boxes, click, *, sleep=None, recheck=None):  # noqa: ARG001
        click(360, 1160)
        raise ResumeBlocked("expired")

    bad_res = probe_comm_error_session_expired(bad_upstream_handle)
    assert len(bad_res["clicks"]) == 1


def test_historical_633_635_reduce_unread_zero_and_dedup_risk() -> None:
    from dataclasses import dataclass

    @dataclass
    class _ExamMem:
        exam: str = "r2"
        pending_remaining: int | None = None
        unread_remaining: int = 0

        def to_dict_633(self) -> dict[str, Any]:
            d = {
                "exam": self.exam,
                "pending_remaining": self.pending_remaining,
                "unread_remaining": self.unread_remaining,
            }
            for k in ("pending_remaining", "unread_remaining"):
                if not d[k]:
                    del d[k]
            return d

        def to_dict(self) -> dict[str, Any]:
            d = {
                "exam": self.exam,
                "pending_remaining": self.pending_remaining,
                "unread_remaining": self.unread_remaining,
            }
            if d["pending_remaining"] is None:
                del d["pending_remaining"]
            if d["unread_remaining"] == 0:
                del d["unread_remaining"]
            return d

    def _plausible(last: int | None, new: int | None, pending: int | None) -> tuple[int | None, int | None, str]:
        if new is None:
            return None, None, ""
        if last is None or (0 <= last - new <= 1):
            return new, None, ""
        if pending is not None and new == pending:
            return new, None, "confirmed"
        return None, new, "held"

    def _hold_633(s: Any, obs: Any, _origin: str) -> bool:
        new = obs.fields.get("remaining_turns")
        got, s.exam_session.pending_remaining, _ = _plausible(
            s.exam_session.last_remaining, new, s.exam_session.pending_remaining
        )
        if new is None or new > 99:
            s.exam_session.unread_remaining += 1
        elif got is not None:
            s.exam_session.unread_remaining = 0
        return got is None and new is not None

    def _hold_635(s: Any, obs: Any, _origin: str) -> bool:
        new = obs.fields.get("remaining_turns")
        got, s.exam_session.pending_remaining, _ = _plausible(
            s.exam_session.last_remaining, new, s.exam_session.pending_remaining
        )
        if (new is None or new > 99) and obs.source != "plugin":
            s.exam_session.unread_remaining += 1
        elif got is not None:
            s.exam_session.unread_remaining = 0
        return got is None and new is not None

    class _Mem633(_ExamMem):
        def to_dict(self) -> dict[str, Any]:
            return self.to_dict_633()

    res_633 = probe_hold_remaining_unread_and_zero(
        {"_hold_remaining": _hold_633, "ExamMemory": _Mem633, "plausible_remaining": _plausible}
    )
    assert res_633["unread_after_plugin"] == 1
    assert res_633["zero_preserved"] is False

    res_635 = probe_hold_remaining_unread_and_zero(
        {"_hold_remaining": _hold_635, "ExamMemory": _ExamMem, "plausible_remaining": _plausible}
    )
    assert res_635["unread_after_plugin"] == 0
    assert res_635["held_screen_8"] is True
    assert res_635["zero_preserved"] is True
    assert res_635["dedup_second"] == (1, None)


# ---------------------------------------------------------------- 3. 跨仓库契约与脱敏向量


def test_protocol_vectors_are_sanitized_and_complete(tmp_path: Path) -> None:
    vectors_path = ROOT / "compat" / "fixtures" / "gaku_protocol_vectors.json"
    res = check_protocol_vectors(vectors_path, None)
    assert res.status == "unverified", res.details
    assert res.details["r2_snapshot_count"] >= 6

    g_repo = _init_synth_repo(tmp_path / "g_vectors")
    req = json.loads(vectors_path.read_text(encoding="utf-8"))["required_g_source_keys"]
    plugin_25f = "// v0.1.0 baseline\n"
    _commit_synth(g_repo, "src/GakuAutoToolsPlugin.cpp", plugin_25f, "25f")
    _git_synth(g_repo, "branch", "25ffe01")

    plugin_d97 = "\n".join(req["d97cc20"]["plugin_cpp_present"]) + "\n"
    _commit_synth(g_repo, "src/GakuAutoToolsPlugin.cpp", plugin_d97, "d97")
    _git_synth(g_repo, "branch", "d97cc20")

    plugin_6fc = "\n".join(req["6fc355e"]["plugin_cpp"]) + "\n"
    ui_6fc = "\n".join(req["6fc355e"]["ui_probe_hpp"]) + "\n"
    _commit_synth(g_repo, "src/GakuAutoToolsPlugin.cpp", plugin_6fc, "6fc plugin")
    _commit_synth(g_repo, "src/Il2CppUiProbe.hpp", ui_6fc, "6fc ui")
    _git_synth(g_repo, "branch", "6fc355e")

    res_g = check_protocol_vectors(vectors_path, g_repo)
    assert res_g.status == "verified", res_g.details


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
        if name == "reject_wrong_instance":
            assert res_bad.source == "stop", f"{name} must fail-closed stop, got {res_bad}"
            assert res_bad.fallback_reason == "exam_instance_mismatch"
        else:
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
    assert prep["values"]["remaining_turns"] == 5 and prep["values"]["hp"] == 17
    src._r2_decision_point = src._r2_bridge._decision_point = prep["decision_point"]
    choice_ok = src._r2_observer._selector.select(
        prep["point"], prep["sample"], lambda: {"remaining_turns": 5, "hp": 17, "score": 0}
    )
    src._r2_observer._sync_from_selector(choice_ok)
    res_ok = src._r2_observer._to_resolution(choice_ok)
    assert res_ok.source == "direct"
    assert res_ok.values == {"remaining_turns": 5, "hp": 17, "score": 0}

    # 单字段缺失 -> 整组回退视觉（0 混源）
    t.ui_snapshot = snaps["reject_missing_score"]["payload"]
    frame_fb = SimpleNamespace(
        img=np.zeros((1280, 720, 3), np.uint8), exam_label="hif_r2", remaining=4, hp=15, score=320
    )
    prep_fb = src.prepare_frame(frame_fb)
    assert prep_fb is not None and prep_fb["use_direct_only"] is False
    src._r2_decision_point = src._r2_bridge._decision_point = prep_fb["decision_point"]
    choice_fb = src._r2_observer._selector.select(
        prep_fb["point"], prep_fb["sample"], lambda: {"remaining_turns": 4, "hp": 15, "score": 320}
    )
    src._r2_observer._sync_from_selector(choice_fb)
    res_fb = src._r2_observer._to_resolution(choice_fb)
    assert res_fb.source == "vision"
    assert res_fb.values == {"remaining_turns": 4, "hp": 15, "score": 320}

    # 动作后有效恢复 -> 切回直读
    src.executed("skip", None)
    t.ui_snapshot = snaps["valid_runtime_model_after_action"]["payload"]
    frame_rec = SimpleNamespace(
        img=np.zeros((1280, 720, 3), np.uint8), exam_label="hif_r2", remaining=4, hp=15, score=320
    )
    prep_rec = src.prepare_frame(frame_rec)
    assert prep_rec is not None and prep_rec["use_direct_only"] is True
    src._r2_decision_point = src._r2_bridge._decision_point = prep_rec["decision_point"]
    choice_rec = src._r2_observer._selector.select(
        prep_rec["point"], prep_rec["sample"], lambda: {"remaining_turns": 4, "hp": 15, "score": 320}
    )
    src._r2_observer._sync_from_selector(choice_rec)
    res_rec = src._r2_observer._to_resolution(choice_rec)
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
    def bad_handle(boxes, click, *, sleep=None, recheck=None):  # noqa: ARG001
        click(360, 1160)
        raise ResumeBlocked("expired")

    res = probe_comm_error_session_expired(bad_handle)
    assert len(res["clicks"]) == 1, "故意注入的 #573 上游 handle 必须被拦截并检出点击 タイトルへ"


def test_canary_catches_injected_upstream_633_unread_bug() -> None:
    class _Mem:
        def __init__(self, exam: str = "r2") -> None:
            self.exam = exam
            self.pending_remaining: int | None = None

        def to_dict(self) -> dict[str, Any]:
            return {}

    def buggy_hold_remaining(s: Any, obs: Any, origin: str) -> bool:  # noqa: ARG001
        s.exam_session.unread_remaining += 1
        return False

    res = probe_hold_remaining_unread_and_zero(
        {
            "_hold_remaining": buggy_hold_remaining,
            "ExamMemory": _Mem,
            "plausible_remaining": lambda _l, new, _p: (None, new, "held"),
        }
    )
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
