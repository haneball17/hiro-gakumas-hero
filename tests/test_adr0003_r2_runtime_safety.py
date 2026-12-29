"""ADR-0003 独立审计整改第二批（R2）D-07 ~ D-13 复现与回归测试。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from hiro import plugins, strategy
from hiro.brain.state import CAMPUS_HIRO, ExamMemory
from hiro.contracts import TraceWriter
from hiro.defaults import exam_state
from hiro.defaults.exam_state import ScreenExamStateSource
from hiro.devices.exam_direct import (
    DirectExamSnapshot,
    DmmR2ExamStateSource,
    HifR2DirectObserver,
)
from hiro.loop.session import Session
from hiro.plugins import SourceRead
from hiro.sim.screen_source import SimScreenExamStateSource

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

pytestmark = [pytest.mark.synthetic, pytest.mark.play_free]


def _make_session(tmp_path: Path, name: str = "sess") -> Session:
    trace_dir = tmp_path / name
    trace_dir.mkdir(parents=True, exist_ok=True)
    trace = TraceWriter(trace_dir)
    return Session(trace, shoot=lambda: np.zeros((10, 10, 3), dtype=np.uint8), sleep=lambda _s: None)


def _r2_payload(
    *,
    turns: int = 8,
    hp: int = 22,
    score: int = 12345,
    state_seq: int = 10,
    snapshot_seq: int = 10,
    exam_instance_id: str = "exam-inst-r2",
    stable: bool = True,
    occluded: bool = False,
    modal_open: bool = False,
    action_reflected: bool = True,
    source_kind: str = "runtime_model",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "snapshotSeq": snapshot_seq,
        "modalOpen": modal_open,
        "occluded": occluded,
        "stable": stable,
        "examState": {
            "available": True,
            "sourceKind": source_kind,
            "examInstanceId": exam_instance_id,
            "stateSeq": state_seq,
            "stable": stable,
            "occluded": occluded,
            "modalOpen": modal_open,
            "actionReflected": action_reflected,
            "remainingTurns": turns,
            "hp": hp,
            "score": score,
        },
    }
    if extra:
        data.update(extra)
    return data


def _make_frame(*, rem: int | None = 99, hp: int | None = 99, score: int | None = 999, raw: dict | None = None):
    img = np.zeros((10, 10, 3), dtype=np.uint8)
    f = SimpleNamespace(
        img=img,
        wall_t=100.0,
        remaining=rem,
        hp=hp,
        genki=5,
        score=score,
        cards=[],
        drinks=[],
        hand_views=list,
    )
    if raw is not None:
        f.raw = raw
    return f


# ==============================================================================
# D-07 数据一致性：R2 直读接入 Session.observe 与 reduce、零值、旧快照、遮挡、恢复、重复帧
# ==============================================================================


def test_d07_direct_read_updates_session_state_and_blocks_plugin_mixing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    session = _make_session(tmp_path, "d07_session_sync")
    # 预先制造一个高分/高回合视觉状态（模拟上一帧），验证直读能正确写入 session.state.exam
    monkeypatch.setattr(
        exam_state,
        "read_screen",
        lambda img, skip_fields=frozenset(): {
            "remaining_turns": None if "remaining_turns" in skip_fields else 11,
            "hp": None if "hp" in skip_fields else 30,
            "my_score": None if "score" in skip_fields else 100,
            "genki": None,
            "hand": [],
            "drinks": [],
        },
    )

    class _PartialPlugin:
        id = "partial_r2_test"
        version = "1.0"
        contracts = "1"
        pages = ("HIF_EXAM",)
        trust = "save"

        def start(self, ctx):
            return None

        def read(self, page, frame_t, state):
            # 试图仅覆盖 hp=1、score=999999，制造混源
            return SourceRead(t=frame_t, fields={"hp": 1, "score": 999999, "genki": 42})

        def stop(self):
            return None

    plugins.register("observation_source", _PartialPlugin, id="partial_r2_test")
    monkeypatch.setattr(
        strategy,
        "current",
        lambda: strategy.Strategy(sources=["partial_r2_test"]),
    )

    provider = SimpleNamespace(
        session_key="pid=4242|dir=e:/game/gakumas",
        _capabilities={"r2_exam_direct"},
        ui_snapshot=lambda **_: _r2_payload(turns=0, hp=0, score=0, state_seq=10, snapshot_seq=10),
    )
    src = ScreenExamStateSource()
    src.begin({"profile": CAMPUS_HIRO, "exam": "r2", "session": session, "direct_provider": provider})
    memory = ExamMemory("r2", max_hp=33)
    frame = _make_frame(rem=9, hp=25, score=5000)

    state, _why = src.read(frame, memory)
    assert state is not None
    # 1. BattleState、ExamMemory 与 Session.state.exam 必须完全使用同一份直读零值 (0, 0, 0)
    assert (state.remaining_turns, state.hp, state.score) == (0, 0, 0)
    assert memory.last_remaining == 0
    assert memory.last_score == 0
    assert session.state.exam["remaining_turns"] == 0
    assert session.state.exam["hp"] == 0
    assert session.state.exam["score"] == 0
    assert session.state.exam_session.last_remaining == 0
    # 2. 同档插件允许补充非 R2 字段 genki=42，但绝不能覆盖 R2 三项造成混源
    assert session.state.exam["genki"] == 42


def test_d07_incomplete_vision_fallback_does_not_pollute_session_observe_or_reduce(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    session = _make_session(tmp_path, "d07_hold_no_pollute")
    # 预先写入一个合法状态
    session.observe(
        scene="HIF_EXAM",
        area="produce",
        img=np.zeros((10, 10, 3), dtype=np.uint8),
        fields={"remaining_turns": 8, "hp": 20, "my_score": 1000, "hand": [], "drinks": []},
    )
    prev_seq = session.last.seq
    prev_turn = session.state.exam_session.turn

    monkeypatch.setattr(
        exam_state,
        "read_screen",
        lambda img, skip_fields=frozenset(): {
            "remaining_turns": 7,
            "hp": None,  # 视觉缺失 hp -> 整组应 hold
            "my_score": None,
            "hand": [],
            "drinks": [],
        },
    )
    provider = SimpleNamespace(
        session_key="pid=4242|dir=e:/game/gakumas",
        _capabilities={"r2_exam_direct"},
        ui_snapshot=lambda **_: _r2_payload(turns=7, hp=18, score=1500, occluded=True),
    )
    src = ScreenExamStateSource()
    src.begin({"profile": CAMPUS_HIRO, "exam": "r2", "session": session, "direct_provider": provider})
    memory = ExamMemory("r2", max_hp=33)
    frame = _make_frame(rem=None, hp=None, score=None)

    state, why = src.read(frame, memory)
    assert state is None
    assert "r2_vision_incomplete" in why
    # 视觉三项不完整时，绝不能提前调 session.observe / reduce 污染状态
    assert session.last.seq == prev_seq
    assert session.state.exam_session.turn == prev_turn
    assert session.state.exam["remaining_turns"] == 8
    assert memory.turn == 0


def test_d07_stale_state_seq_regression_occluded_recovery_and_duplicate_frame(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    session = _make_session(tmp_path, "d07_seq_dup")
    monkeypatch.setattr(
        exam_state,
        "read_screen",
        lambda img, skip_fields=frozenset(): {
            "remaining_turns": None if "remaining_turns" in skip_fields else 6,
            "hp": None if "hp" in skip_fields else 19,
            "my_score": None if "score" in skip_fields else 3222,
            "hand": [],
            "drinks": [],
        },
    )

    fetches = {"n": 0}
    payloads = [
        _r2_payload(turns=8, hp=25, score=3000, state_seq=10, snapshot_seq=10),
        # 无 mark_action_sent 情况下的旧 state_seq 倒退 (9 < 10) -> 必须拒绝回退视觉
        _r2_payload(turns=9, hp=28, score=1000, state_seq=9, snapshot_seq=11),
        # 遮挡 -> 回退视觉
        _r2_payload(turns=7, hp=24, score=3500, state_seq=11, snapshot_seq=12, occluded=True),
        # 遮挡恢复 -> 重新切回直读
        _r2_payload(turns=6, hp=21, score=4100, state_seq=12, snapshot_seq=13, occluded=False),
    ]

    def _fetch(**_kw):
        idx = min(fetches["n"], len(payloads) - 1)
        fetches["n"] += 1
        return payloads[idx]

    provider = SimpleNamespace(
        session_key="pid=4242|dir=e:/game/gakumas",
        _capabilities={"r2_exam_direct"},
        ui_snapshot=_fetch,
    )
    src = ScreenExamStateSource()
    src.begin({"profile": CAMPUS_HIRO, "exam": "r2", "session": session, "direct_provider": provider})
    memory = ExamMemory("r2", max_hp=33)

    # 1. 第 1 帧正常直读 + 同帧（经生产 prepare_frame 或带 frame_id）重复调用 read 不得重复 fetch / 重复 observe / 重复计数
    f1 = _make_frame()
    src.prepare_frame(f1)
    s1, _ = src.read(f1, memory)
    seq_after_1 = session.last.seq
    s1_dup, _ = src.read(f1, memory)
    assert s1 is not None and s1_dup is not None
    assert (s1.remaining_turns, s1.hp, s1.score) == (8, 25, 3000)
    assert fetches["n"] == 1
    assert session.last.seq == seq_after_1
    assert src.r2_stats.direct == 1

    # 2. 第 2 帧 state_seq=9 < 10（旧快照倒退）-> 拒绝并整组回退视觉
    f2 = _make_frame()
    s2, _ = src.read(f2, memory)
    assert s2 is not None
    assert src.last_r2_resolution.source == "vision"
    assert src.last_r2_resolution.fallback_reason == "stale_state_seq"
    assert (s2.remaining_turns, s2.hp, s2.score) == (6, 19, 3222)
    assert (session.state.exam["remaining_turns"], session.state.exam["hp"], session.state.exam["score"]) == (
        6,
        19,
        3222,
    )

    # 3. 第 3 帧遮挡 -> 整组回退视觉
    f3 = _make_frame()
    s3, _ = src.read(f3, memory)
    assert s3 is not None
    assert src.last_r2_resolution.source == "vision"
    assert src.last_r2_resolution.fallback_reason == "popup_occluded"

    # 4. 第 4 帧遮挡恢复 -> 切回直读
    f4 = _make_frame()
    s4, _ = src.read(f4, memory)
    assert s4 is not None
    assert src.last_r2_resolution.source == "direct"
    assert (s4.remaining_turns, s4.hp, s4.score) == (6, 21, 4100)
    assert session.state.exam["score"] == 4100


def test_d07_dmm_r2_wrapper_and_sim_share_zero_hp_without_rereading_vision(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    session = _make_session(tmp_path, "d07_wrapper_sim")
    vision_calls = {"n": 0}

    def _read_screen(img, skip_fields=frozenset()):
        if not {"remaining_turns", "hp", "score"}.issubset(skip_fields):
            vision_calls["n"] += 1
        return {
            "remaining_turns": None if "remaining_turns" in skip_fields else 9,
            "hp": None if "hp" in skip_fields else 29,
            "my_score": None if "score" in skip_fields else 999,
            "hand": [],
            "drinks": [],
        }

    monkeypatch.setattr(exam_state, "read_screen", _read_screen)

    inner = ScreenExamStateSource()
    obs = HifR2DirectObserver(session_key="pid=4242|dir=e:/game/gakumas", exam_id="r2:1", exam_label="r2")
    snap = DirectExamSnapshot(
        session_key="pid=4242|dir=e:/game/gakumas",
        exam_id="r2:1",
        decision_point=1,
        snapshot_seq=20,
        state_seq=20,
        exam_instance_id="exam-inst-wrap",
        remaining_turns=0,
        hp=0,
        score=0,
    )
    wrapper = DmmR2ExamStateSource(inner, observer=obs, fetch_snapshot=lambda _dp: snap)
    wrapper.begin({"profile": CAMPUS_HIRO, "exam": "r2", "session": session})
    memory = ExamMemory("r2", max_hp=33)
    frame = _make_frame(rem=9, hp=29, score=999)

    state, why = wrapper.read(frame, memory)
    assert why == "dmm_r2_direct"
    assert state is not None
    assert (state.remaining_turns, state.hp, state.score) == (0, 0, 0)
    assert vision_calls["n"] == 0
    assert (session.state.exam["remaining_turns"], session.state.exam["hp"], session.state.exam["score"]) == (0, 0, 0)

    # 验证 SimScreenExamStateSource._build 保留 state.hp == 0 而非替换成 max_hp
    captured_hp: list[int] = []
    sim_src = SimScreenExamStateSource()
    sim_src.begin({"profile": CAMPUS_HIRO, "exam": "r2", "session": session})
    monkeypatch.setattr(sim_src, "_deck", lambda: [("p_card-02-men-1_031", 0)])
    monkeypatch.setattr(sim_src, "_run_loadout", lambda: ({"items": ()}, []))
    monkeypatch.setattr(sim_src, "_new_game", lambda setup, mem: SimpleNamespace(env=None, memory=mem))
    import hiro.sim.resource as rv

    def _fake_setup_for(label, **kw):
        captured_hp.append(kw["hp"])
        return (
            SimpleNamespace(
                fill=False,
                deck=kw["deck"],
                drinks=kw.get("drinks", ()),
                hp=kw["hp"],
                max_hp=kw["max_hp"],
                permil=kw.get("permil", {}),
                star=None,
                template=label,
                items=(),
                supports=(),
                skills=(),
                ouenbou_pool=(),
            ),
            [],
        )

    monkeypatch.setattr(rv, "setup_for", _fake_setup_for)
    assert sim_src._build(state, memory) is True
    assert captured_hp == [0]


# ==============================================================================
# D-08 身份绑定：会话/进程/考试实例不匹配强制停止，禁止视觉回退绕过
# ==============================================================================


def test_d08_identity_mismatch_stops_hard_without_vision_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from hiro.devices.gaku_autotools import SessionMismatchError
    from hiro_local_core import DecisionPoint, R2Selector
    from hiro_local_core.contracts import R2Sample

    vision_called = {"n": 0}

    def _vision_once():
        vision_called["n"] += 1
        return {"remaining_turns": 8, "hp": 22, "score": 1000}

    # 1. R2Selector 默认 strict_identity_stop=True，即使 dual_compare=True 也不回退视觉
    for dual in (False, True):
        sel = R2Selector(binding_key="pid=100|dir=e:/game/gakumas", exam_id="r2:1", dual_compare=dual)
        assert sel.strict_identity_stop is True
        pt = DecisionPoint(binding_key="pid=999|dir=e:/game/gakumas", exam_id="r2:1", decision_id=1, sample_id="s1")
        sample = R2Sample(
            point=pt,
            source_kind="runtime_model",
            available=True,
            exam_instance_id="inst-1",
            state_seq=1,
            snapshot_seq=1,
            remaining_turns=8,
            hp=22,
            score=1000,
        )
        choice = sel.select(pt, sample, _vision_once)
        assert choice.kind == "stop"
        assert choice.reason == "session_mismatch"
    assert vision_called["n"] == 0

    # 2. ScreenExamStateSource 在 exam_instance_id 切换时必须直接抛 SessionMismatchError，绝不回退视觉
    monkeypatch.setattr(
        exam_state,
        "read_screen",
        lambda *_a, **_kw: {"hand": [], "drinks": []},
    )
    session = _make_session(tmp_path, "d08_exam_inst")
    snaps = iter(
        [
            _r2_payload(exam_instance_id="exam-A", state_seq=1, snapshot_seq=1),
            _r2_payload(exam_instance_id="exam-B", state_seq=2, snapshot_seq=2),
        ]
    )
    provider = SimpleNamespace(
        session_key="pid=4242|dir=e:/game/gakumas",
        _capabilities={"r2_exam_direct"},
        ui_snapshot=lambda **_: next(snaps),
    )
    src = ScreenExamStateSource()
    src.begin({"profile": CAMPUS_HIRO, "exam": "r2", "session": session, "direct_provider": provider})
    memory = ExamMemory("r2", max_hp=33)
    st1, _ = src.read(_make_frame(), memory)
    assert st1 is not None
    monkeypatch.setattr(
        exam_state,
        "read_screen",
        lambda *_a, **_kw: pytest.fail("身份异常禁止回退视觉 read_screen"),
    )
    with pytest.raises(SessionMismatchError, match="exam_instance_mismatch"):
        src.read(_make_frame(), memory)

    # 3. DmmR2ExamStateSource 遇到 session_mismatch 同样必须抛 SessionMismatchError
    inner = ScreenExamStateSource()
    obs = HifR2DirectObserver(session_key="pid=4242|dir=e:/game/gakumas", exam_id="r2:1", exam_label="r2")
    bad_snap = DirectExamSnapshot(
        session_key="pid=9999|dir=e:/game/gakumas",
        exam_id="r2:1",
        decision_point=1,
        snapshot_seq=1,
        state_seq=1,
        exam_instance_id="exam-A",
        remaining_turns=8,
        hp=22,
        score=1000,
    )
    wrapper = DmmR2ExamStateSource(inner, observer=obs, fetch_snapshot=lambda _dp: bad_snap)
    wrapper.begin({"profile": CAMPUS_HIRO, "exam": "r2", "session": session})
    with pytest.raises(SessionMismatchError, match="session_mismatch"):
        wrapper.read(_make_frame(), memory)


def test_d08_pid_reuse_identity_loss_refinement_and_instance_switch_via_device(tmp_path: Path) -> None:
    from hiro.devices.gaku_autotools import (
        GakuAutoToolsDevice,
        SessionIdentity,
        SessionMismatchError,
        _PreSendTransportError,
    )

    class _IdentityTransport:
        def __init__(self) -> None:
            self.pid: int | None = 5000
            self.start_time: str | None = None
            self.install_dir: str = "E:/game/gakumas"
            self.ui_extra: dict[str, Any] = {}
            self.frame_extra_headers: dict[str, str] = {}
            self.post_calls: list[str] = []

        def request(self, method: str, path: str, *, body=None, timeout=3.0):
            del body, timeout
            if method == "GET" and path == "/health":
                return 200, {}, b'{"ok": true}'
            if method == "GET" and path == "/health":
                return 200, {}, b'{"ok": true, "ready": true}'
            if method == "GET" and path == "/status":
                payload: dict[str, Any] = {"runtimeReady": True, "windowFound": True, "gameRoot": self.install_dir}
                if self.pid is not None:
                    payload["pid"] = self.pid
                if self.start_time is not None:
                    payload["processStartTime"] = self.start_time
                payload.update({"clientWidth": 720, "clientHeight": 1280, "textInputReady": True})
                return 200, {}, json.dumps(payload).encode("utf-8")
            if method == "GET" and path == "/tools":
                return 200, {}, b'{"tools": [{"name": "input.text"}, {"name": "input.backspace"}]}'
            if method == "GET" and path.startswith("/ui/snapshot"):
                return 200, {}, json.dumps({"activeScene": "Home", "nodes": [], **self.ui_extra}).encode("utf-8")
            if method == "GET" and path == "/frame.raw":
                raw = np.full((1280, 720, 3), 80, dtype=np.uint8).tobytes()
                hdrs = {
                    "x-frame-format": "bgr24",
                    "x-frame-width": "720",
                    "x-frame-height": "1280",
                    "x-client-width": "720",
                    "x-client-height": "1280",
                    "x-frame-source": "present",
                    "x-unity-frame": "1",
                    **self.frame_extra_headers,
                }
                return 200, hdrs, raw
            if method == "POST":
                self.post_calls.append(path)
                return 200, {}, b'{"ok": true}'
            raise _PreSendTransportError("unexpected")

    t = _IdentityTransport()
    resolver_identity = [SessionIdentity(pid=5000, start_time=None, install_dir="e:/game/gakumas")]
    dev = GakuAutoToolsDevice(
        install_dir="E:/game/gakumas",
        pending_dir=tmp_path / "pending",
        require_guard_approval=False,
        identity_resolver=lambda _port: resolver_identity[0],
        sleep=lambda _s: None,
    )
    dev._http = t  # type: ignore[assignment]
    dev.connect()

    # 1. 合法单调身份补全（partial -> full）：补齐 processStartTime 应放行
    t.start_time = "2026-12-18T10:00:00Z"
    resolver_identity[0] = SessionIdentity(pid=5000, start_time="2026-12-18T10:00:00Z", install_dir="e:/game/gakumas")
    dev.fetch_status()
    assert dev.session_identity is not None
    assert dev.session_identity.start_time == "2026-12-18T10:00:00Z"

    # 2. /status 缺字段需由 resolver 补齐且二者冲突时禁止混拼，必须抛 SessionMismatchError
    t.start_time = None
    resolver_identity[0] = SessionIdentity(pid=9999, start_time="2026-12-18T10:00:00Z", install_dir="e:/game/gakumas")
    with pytest.raises(SessionMismatchError):
        dev.fetch_status()
    t.start_time = "2026-12-18T10:00:00Z"
    resolver_identity[0] = SessionIdentity(pid=5000, start_time="2026-12-18T10:00:00Z", install_dir="e:/game/gakumas")

    # 3. 已绑定 PID 后 /status 与 resolver 都丢失 PID -> 必须抛 SessionMismatchError
    t.pid = None
    resolver_identity[0] = SessionIdentity(pid=None, start_time=None, install_dir="e:/game/gakumas")
    with pytest.raises(SessionMismatchError):
        dev.fetch_status()
    t.pid = 5000
    resolver_identity[0] = SessionIdentity(pid=5000, start_time="2026-12-18T10:00:00Z", install_dir="e:/game/gakumas")

    # 4. ui_snapshot 携带冲突 pid / processStartTime -> 必须抛 SessionMismatchError
    t.ui_extra = {"pid": 5000, "processStartTime": "2026-12-18T99:99:99Z"}
    with pytest.raises(SessionMismatchError):
        dev.ui_snapshot()
    t.ui_extra = {}

    # 5. _grab_raw_bgr 响应头携带冲突 x-process-start-time -> 必须抛 SessionMismatchError
    t.frame_extra_headers = {"x-game-pid": "5000", "x-process-start-time": "2026-12-18T99:99:99Z"}
    with pytest.raises(SessionMismatchError):
        dev.screenshot()
    t.frame_extra_headers = {}

    # 6. type_text 发送前 PID 复用（同 PID 5000 但 start_time 变化）-> 0 POST 并抛 SessionMismatchError
    t.start_time = "2026-12-18T11:00:00Z"
    resolver_identity[0] = SessionIdentity(pid=5000, start_time="2026-12-18T11:00:00Z", install_dir="e:/game/gakumas")
    with pytest.raises(SessionMismatchError):
        dev.type_text("DeckA")
    assert t.post_calls == []

    # 7. 重连遇到 PID 复用（expected_identity 绑定旧 start_time，但新进程 start_time 不同）-> 抛 SessionMismatchError
    reconnected = GakuAutoToolsDevice(
        install_dir="E:/game/gakumas",
        expected_identity=SessionIdentity(pid=5000, start_time="2026-12-18T10:00:00Z", install_dir="e:/game/gakumas"),
        pending_dir=tmp_path / "pending",
        require_guard_approval=False,
        sleep=lambda _s: None,
    )
    reconnected._http = t  # type: ignore[assignment]
    with pytest.raises(SessionMismatchError):
        reconnected.connect()


# ==============================================================================
# D-09 操作后重新观测：accepted 后废弃旧许可与旧画面，禁止同画面重复授权
# ==============================================================================


def test_d09_accepted_invalidates_frame_and_blocks_same_frame_reauthorization() -> None:
    from hiro_local_core import (
        Binding,
        InputDispatchOutcome,
        InputIntent,
        InputSafetyController,
        PendingLoadResult,
    )

    class _MemPending:
        def __init__(self) -> None:
            self.rec = None

        def load(self) -> PendingLoadResult:
            if self.rec is None:
                return PendingLoadResult(status="empty")
            return PendingLoadResult(status="record", record=self.rec)

        def save_atomic(self, record) -> None:
            self.rec = record

        def clear_atomic(self, action_id: str) -> None:
            if self.rec is not None and self.rec.action_id == action_id:
                self.rec = None

    class _OkTransport:
        def __init__(self) -> None:
            self.calls = 0

        def send(self, permit, payload):
            del payload
            self.calls += 1
            return InputDispatchOutcome(kind="accepted", reason="ok", action_id=permit.action_id)

    ctrl = InputSafetyController(_MemPending())
    ctrl.bind(Binding(installation="e:/game/gakumas", pid=4242, process_start="t0", task_epoch=1, session_key="s1"))
    ctrl.record_observation("frame-1", frame_seq=1, frame_hash="h1")

    p1 = ctrl.issue_permit(InputIntent(kind="tap", guard_approved=True), {"x": 100, "y": 200})
    p2_same_frame = ctrl.issue_permit(InputIntent(kind="tap", guard_approved=True), {"x": 120, "y": 220})

    out1 = ctrl.dispatch(p1, {"x": 100, "y": 200}, _OkTransport())
    assert out1.kind == "accepted"
    assert ctrl.require_fresh_observation is True
    assert ctrl.current_frame_id is None
    assert ctrl.state == "observe"
    assert ctrl.refresh_pending() is None
    assert ctrl.state == "observe"

    # 1. 同画面预先签发的第二个 permit 必须失效且不得发送
    tr2 = _OkTransport()
    out2 = ctrl.dispatch(p2_same_frame, {"x": 120, "y": 220}, tr2)
    assert out2.kind == "not_sent"
    assert tr2.calls == 0

    # 2. 禁止以同一旧 frame_id 重复授权
    with pytest.raises(ValueError, match="stale_or_reused_frame_id"):
        ctrl.record_observation("frame-1", frame_seq=1, frame_hash="h1")

    # 3. 只有新观测 frame-2 后才可恢复 ready 并签发执行
    ctrl.record_observation("frame-2", frame_seq=2, frame_hash="h2")
    assert ctrl.state == "ready"
    p3 = ctrl.issue_permit(InputIntent(kind="type_text", guard_approved=True), {"text": "A"})
    out3 = ctrl.dispatch(p3, {"text": "A"}, tr2)
    assert out3.kind == "accepted"
    assert tr2.calls == 1


def test_d09_device_and_guarded_device_require_fresh_screenshot_after_accepted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from hiro.devices.dmm_lifecycle import DmmOperationLease
    from hiro.devices.gaku_autotools import GakuAutoToolsDevice, GeometryChangedError
    from hiro.runtime.frame import Screen
    from hiro.runtime.guard import GuardedDevice

    class _CountingTransport:
        def __init__(self) -> None:
            self.unity_frame = 10
            self.posts: list[str] = []

        def request(self, method: str, path: str, *, body=None, timeout=3.0):
            del body, timeout
            if method == "GET" and path == "/health":
                return 200, {}, b'{"ok": true}'
            if method == "GET" and path == "/health":
                return 200, {}, b'{"ok": true, "ready": true}'
            if method == "GET" and path == "/status":
                return (
                    200,
                    {},
                    json.dumps(
                        {
                            "runtimeReady": True,
                            "windowFound": True,
                            "pid": 4242,
                            "processStartTime": "t0",
                            "gameRoot": "e:/game/gakumas",
                            "clientWidth": 720,
                            "clientHeight": 1280,
                            "virtualInputReady": True,
                            "textInputReady": True,
                        }
                    ).encode("utf-8"),
                )
            if method == "GET" and path == "/tools":
                return (
                    200,
                    {},
                    b'{"tools": [{"name": "base.tap"}, {"name": "input.text"}, {"name": "input.backspace"}]}',
                )
            if method == "GET" and path == "/frame.raw":
                self.unity_frame += 1
                raw = np.full((1280, 720, 3), 90 + (self.unity_frame % 50), dtype=np.uint8).tobytes()
                hdrs = {
                    "x-frame-format": "bgr24",
                    "x-frame-width": "720",
                    "x-frame-height": "1280",
                    "x-client-width": "720",
                    "x-client-height": "1280",
                    "x-frame-source": "present",
                    "x-unity-frame": str(self.unity_frame),
                    "x-game-pid": "4242",
                }
                return 200, hdrs, raw
            if method == "POST":
                self.posts.append(path)
                return 200, {}, b'{"ok": true}'
            raise AssertionError((method, path))

    now = [10.0]

    def _clock() -> float:
        return now[0]

    monkeypatch.setattr("hiro.runtime.guard.word_at", lambda *_a, **_kw: None)
    t = _CountingTransport()
    lease = DmmOperationLease("e:/game/gakumas", owner_token="d09-test", lock_root=tmp_path / "locks")
    assert lease.acquire(blocking=False) is True
    dev = GakuAutoToolsDevice(
        install_dir="e:/game/gakumas",
        pending_dir=tmp_path / "pending",
        require_guard_approval=True,
        clock=_clock,
        sleep=lambda _s: None,
    )
    dev.attach_lease(lease)
    dev._http = t  # type: ignore[assignment]
    dev.connect()
    screen = Screen(dev, _clock)
    guarded = GuardedDevice(dev, screen)

    try:
        # 先观测一帧，允许 tap
        screen.shot()
        guarded.tap(360, 640)
        assert t.posts == ["/input/tap"]
        assert dev.requires_fresh_observation is True

        # 即使超过 FRESH_S (0.5s)，GuardedDevice 也不允许静默复用旧决策直接继续第二次输入
        now[0] += 5.0
        with pytest.raises(GeometryChangedError):
            guarded.tap(360, 640)
        with pytest.raises(GeometryChangedError):
            guarded.swipe(360, 800, 360, 400)
        with pytest.raises(GeometryChangedError):
            guarded.type_text("A")
        with pytest.raises(GeometryChangedError):
            guarded.backspace(1)
        assert t.posts == ["/input/tap"]

        # 重新观测一帧后，下一次输入方可正常执行
        screen.shot()
        guarded.tap(360, 640)
        assert t.posts == ["/input/tap", "/input/tap"]
    finally:
        lease.release()


# ==============================================================================
# D-10 & D-11 生产默认写前持久化、跨进程租约互斥、全输入真实守卫审批
# ==============================================================================


class _ProdLoopbackTransport:
    """捕获真实生产路径下所有 HTTP 请求的模拟传输层。"""

    def __init__(
        self,
        *,
        pid: int = 4242,
        start_time: str = "t-start-1",
        install_dir: str = "E:/Game/Gakumas",
    ) -> None:
        self.pid = pid
        self.start_time = start_time
        self.install_dir = install_dir
        self.unity_frame = 100
        self.drop_next_post = False
        self.posts: list[tuple[str, dict[str, Any]]] = []

    def request(self, method: str, path: str, *, body=None, timeout=3.0):
        del timeout
        if method == "GET" and path == "/health":
            return 200, {}, b'{"ok": true}'
        if method == "GET" and path == "/status":
            return (
                200,
                {},
                json.dumps(
                    {
                        "runtimeReady": True,
                        "windowFound": True,
                        "pid": self.pid,
                        "processStartTime": self.start_time,
                        "gameRoot": self.install_dir,
                        "clientWidth": 720,
                        "clientHeight": 1280,
                        "virtualInputReady": True,
                        "textInputReady": True,
                        "version": "0.2.0-candidate",
                        "capabilities": [
                            "present_capture",
                            "unity_ui_snapshot",
                            "virtual_input",
                            "virtual_input_ready_signal",
                        ],
                    }
                ).encode("utf-8"),
            )
        if method == "GET" and path == "/tools":
            return (
                200,
                {},
                b'{"tools": [{"name": "base.tap"}, {"name": "base.swipe"}, {"name": "input.text"}, {"name": "input.backspace"}]}',
            )
        if method == "GET" and path.startswith("/ui/snapshot"):
            return 200, {}, b'{"activeScene": "Home", "nodes": []}'
        if method == "GET" and path == "/frame.raw":
            self.unity_frame += 1
            raw = np.full((1280, 720, 3), 80 + (self.unity_frame % 40), dtype=np.uint8).tobytes()
            hdrs = {
                "x-frame-format": "bgr24",
                "x-frame-width": "720",
                "x-frame-height": "1280",
                "x-client-width": "720",
                "x-client-height": "1280",
                "x-frame-source": "present",
                "x-unity-frame": str(self.unity_frame),
                "x-game-pid": str(self.pid),
            }
            return 200, hdrs, raw
        if method == "POST":
            from hiro.devices.gaku_autotools import _PostSendTransportError

            self.posts.append((path, dict(body or {})))
            if self.drop_next_post:
                self.drop_next_post = False
                raise _PostSendTransportError("simulated connection drop after send")
            return 200, {}, b'{"ok": true}'
        raise AssertionError((method, path))


@pytest.mark.parametrize(
    ("action", "args"),
    [("tap", (360, 640)), ("swipe", (360, 900, 360, 300)), ("type_text", ("A",)), ("backspace", (1,))],
)
def test_d10_default_open_device_enables_write_ahead_persistence_across_restart(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, action: str, args: tuple
) -> None:
    from hiro.devices import open_device
    from hiro.devices.dmm_lifecycle import prepare_gaku_task_device
    from hiro.devices.gaku_autotools import GakuAutoToolsDevice, InputFrozenError
    from hiro.runtime import UNKNOWN, Runtime
    from hiro.runtime import guard as runtime_guard
    from hiro_local.store.component_store import has_active_pending_input
    from hiro_local.store.pending_store import FilePendingRecordStore

    game_dir = str(tmp_path / "game")
    monkeypatch.setenv("HIRO_HOME", str(tmp_path))
    monkeypatch.delenv("HIRO_DMM_PENDING_DIR", raising=False)
    monkeypatch.setenv("HIRO_DEVICE", "dmm")
    monkeypatch.setenv("HIRO_DMM_GAME_DIR", game_dir)
    monkeypatch.delenv("HIRO_DMM_BACKEND", raising=False)
    monkeypatch.setattr(runtime_guard, "word_at", lambda *_a, **_kw: None)

    t1 = _ProdLoopbackTransport(install_dir=game_dir)
    dev1 = open_device()
    assert isinstance(dev1, GakuAutoToolsDevice)
    assert isinstance(dev1._pending_store, FilePendingRecordStore)
    dev1._http = t1  # type: ignore[assignment]

    lease = prepare_gaku_task_device(dev1, owner_prefix="d10-test")
    assert lease is not None
    try:
        rt = Runtime(dev1, lambda _img: UNKNOWN, sleep=lambda _s: None)
        rt.screen.shot()
        t1.drop_next_post = True
        with pytest.raises(InputFrozenError):
            getattr(rt.device, action)(*args)
        saved = dev1._pending_store.load().record
        assert saved is not None and saved.action_id
        assert dev1.pending_action_record == saved
        with pytest.raises(InputFrozenError):
            getattr(rt.device, action)(*args)
        assert len(t1.posts) == 1
        assert dev1._pending_store.path.is_file()
    finally:
        dev1.close()
        lease.release()

    # 模拟进程崩溃重启：清空进程内内存冻结表，仅凭默认 open_device() 必须恢复冻结状态
    GakuAutoToolsDevice.clear_all_freezes()
    active_pending, detail = has_active_pending_input(None, game_dir)
    assert active_pending is True
    assert detail is not None

    from hiro.devices.dmm_components import PendingVerificationBlockedError

    t2 = _ProdLoopbackTransport(pid=9999, start_time="t-start-2", install_dir=game_dir)
    dev2 = open_device()
    assert isinstance(dev2, GakuAutoToolsDevice)
    dev2._http = t2  # type: ignore[assignment]
    # 1. 任务准入闸门直接阻断未决输入残留
    with pytest.raises(PendingVerificationBlockedError, match="pending_input_active"):
        prepare_gaku_task_device(dev2, owner_prefix="d10-restart")
    assert t2.posts == []

    # 2. 即使直接连接设备，设备级也必须保持冻结且拒绝输入（0 POST）
    dev2.connect()
    assert dev2.is_input_frozen is True
    assert dev2.pending_action_record is not None
    assert dev2.pending_action_record.action_id == saved.action_id
    rt2 = Runtime(dev2, lambda _img: UNKNOWN, sleep=lambda _s: None)
    rt2.screen.shot()
    with pytest.raises(InputFrozenError):
        getattr(rt2.device, action)(*args)
    assert t2.posts == []
    dev2.close()


def test_d11_default_cross_process_lease_and_all_inputs_guard_approval(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import subprocess
    import time

    from hiro.devices import open_device
    from hiro.devices.dmm_lifecycle import OperationLeaseBusyError, prepare_gaku_task_device
    from hiro.devices.gaku_autotools import GakuAutoToolsDevice, PluginNotReadyError
    from hiro.runtime import UNKNOWN, DangerBlocked, Frame, Runtime
    from hiro.runtime import guard as runtime_guard
    from hiro.vision.ocr import Box, Text

    game_dir = str(tmp_path / "game")
    monkeypatch.setenv("HIRO_HOME", str(tmp_path))
    monkeypatch.delenv("HIRO_DMM_PENDING_DIR", raising=False)
    monkeypatch.setenv("HIRO_DEVICE", "dmm")
    monkeypatch.setenv("HIRO_DMM_GAME_DIR", game_dir)
    monkeypatch.delenv("HIRO_DMM_BACKEND", raising=False)

    # 1. 真实子进程持有同目录锁 -> 主进程通过默认生产入口必须被 OperationLeaseBusyError 拒绝
    ready = tmp_path / "lock_ready.txt"
    done = tmp_path / "lock_done.txt"
    child_code = (
        "import os, sys, time\n"
        "from pathlib import Path\n"
        "os.environ['HIRO_HOME'] = sys.argv[1]\n"
        "from hiro.devices.dmm_lifecycle import DmmOperationLease\n"
        "lease = DmmOperationLease(sys.argv[2], owner_token='child-worker')\n"
        "assert lease.acquire(blocking=False) is True\n"
        "Path(sys.argv[3]).write_text('1', encoding='utf-8')\n"
        "while not Path(sys.argv[4]).exists():\n"
        "    time.sleep(0.02)\n"
        "lease.release()\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", child_code, str(tmp_path), game_dir + "\\", str(ready), str(done)],
        cwd=str(ROOT),
    )
    try:
        for _ in range(100):
            if ready.exists():
                break
            time.sleep(0.02)
        assert ready.exists()

        t_busy = _ProdLoopbackTransport(install_dir=game_dir)
        dev_busy = open_device()
        dev_busy._http = t_busy  # type: ignore[assignment]
        with pytest.raises(OperationLeaseBusyError):
            prepare_gaku_task_device(dev_busy, owner_prefix="parent-busy")
        assert t_busy.posts == []
    finally:
        done.write_text("1", encoding="utf-8")
        proc.wait(timeout=10)

    # 2. 未持有租约时，默认构造的设备必须以 lease_not_held 拒发所有写操作
    t = _ProdLoopbackTransport(install_dir=game_dir)
    dev = open_device()
    assert isinstance(dev, GakuAutoToolsDevice)
    dev._http = t  # type: ignore[assignment]
    dev.connect()
    dev.screenshot()
    with pytest.raises(PluginNotReadyError, match="lease_not_held"):
        dev.tap(360, 640)
    assert t.posts == []

    # 3. 持有租约后，绕过 GuardedDevice 直接调 tap/swipe/type_text/backspace 必须全部被 guard_not_approved 拒绝
    lease = prepare_gaku_task_device(dev, owner_prefix="d11-guard")
    assert lease is not None
    try:
        dev.screenshot()
        for fn in (
            lambda: dev.tap(360, 640),
            lambda: dev.swipe(360, 900, 360, 300),
            lambda: dev.type_text("A"),
            lambda: dev.backspace(1),
        ):
            with pytest.raises(PluginNotReadyError, match="guard_not_approved"):
                fn()
        assert t.posts == []

        # 4. 经 GuardedDevice 在危险弹窗下对 swipe / type_text / backspace 同样拦截
        rt = Runtime(dev, lambda _img: UNKNOWN, sleep=lambda _s: None)
        danger_frame = Frame(np.full((1280, 720, 3), 90, dtype=np.uint8), 0.0)
        danger_frame.__dict__.update(
            texts=[Text("リタイア", Box(200, 200, 400, 240))],
            has_dialog=True,
            dialog={"title": "リタイア確認", "body": "リタイアしますか？", "danger": True},
        )
        rt.screen.shot = lambda: setattr(rt.screen, "frame", danger_frame) or danger_frame  # type: ignore[method-assign]
        monkeypatch.setattr(runtime_guard, "word_at", lambda *_a, **_kw: "決定")
        for fn in (
            lambda: rt.device.tap(360, 900),
            lambda: rt.device.swipe(360, 900, 360, 300),
            lambda: rt.device.type_text("A"),
            lambda: rt.device.backspace(1),
        ):
            with pytest.raises(DangerBlocked):
                fn()
        assert t.posts == []

        # 5. 合法画面下经 GuardedDevice 放行一次，且释放租约后立即拒发
        safe_frame = Frame(np.full((1280, 720, 3), 90, dtype=np.uint8), 0.0)
        safe_frame.__dict__.update(texts=[], has_dialog=False, dialog=None)
        rt.screen.shot = lambda: setattr(rt.screen, "frame", safe_frame) or safe_frame  # type: ignore[method-assign]
        dev.screenshot()
        rt.device.type_text("Deck1")
        assert [p for p, _ in t.posts] == ["/input/text"]

        dev.screenshot()
        lease.release()
        with pytest.raises(PluginNotReadyError, match="lease_not_held"):
            rt.device.type_text("Deck2")
        assert [p for p, _ in t.posts] == ["/input/text"]
    finally:
        dev.close()
        lease.release()


def test_d12_instance_ref_coalesce_and_freeze_inheritance(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import json

    from hiro.devices import open_device
    from hiro.devices.dmm_components import PendingVerificationBlockedError
    from hiro.devices.gaku_autotools import GakuAutoToolsDevice, InputFrozenError

    hiro_home = tmp_path / "hiro_home"
    real_dir = tmp_path / "Games" / "GakuMas"
    real_dir.mkdir(parents=True)
    monkeypatch.setenv("HIRO_HOME", str(hiro_home))
    monkeypatch.setenv("HIRO_DEVICE", "dmm-gaku")
    monkeypatch.delenv("HIRO_DMM_GAME_DIR", raising=False)
    monkeypatch.setenv("HIRO_GAKU_HOST", "localhost")
    monkeypatch.setenv("HIRO_GAKU_PORT", "18422")

    class _Transport:
        def __init__(self, install_dir_in_status: str | None) -> None:
            self.install_dir_in_status = install_dir_in_status
            self.posts: list[tuple[str, dict[str, Any] | None]] = []
            self.fail_tap_with_timeout = True

        def request(
            self,
            method: str,
            path: str,
            *,
            body: dict[str, Any] | None = None,
            timeout: float = 10.0,
        ) -> tuple[int, dict[str, str], bytes]:
            del timeout
            if method == "GET" and path == "/health":
                return 200, {}, b'{"ok": true, "ready": true}'
            if method == "GET" and path == "/status":
                payload: dict[str, Any] = {
                    "protocol": {"major": 1, "minMinor": 0, "maxMinor": 1},
                    "runtimeReady": True,
                    "windowFound": True,
                    "virtualInputReady": True,
                    "clientWidth": 720,
                    "clientHeight": 1280,
                    "version": "0.2.0-candidate",
                    "ready": True,
                    "pid": 6101,
                    "processStartTime": "2026-12-18T02:00:00Z",
                    "capabilities": [
                        "present_capture",
                        "unity_ui_snapshot",
                        "virtual_input",
                        "virtual_input_ready_signal",
                    ],
                }
                if self.install_dir_in_status is not None:
                    payload["installDir"] = self.install_dir_in_status
                return 200, {}, json.dumps(payload).encode("utf-8")
            if method == "GET" and path.startswith("/ui/snapshot"):
                return 200, {}, b'{"activeScene": "Home", "nodes": []}'
            if method == "GET" and path == "/tools":
                return (
                    200,
                    {},
                    b'{"tools": [{"name": "base.tap"}, {"name": "base.swipe"}, {"name": "input.text"}, {"name": "input.backspace"}]}',
                )
            if method == "GET" and path == "/frame.raw":
                raw = b"\x20" * (720 * 1280 * 3)
                return (
                    200,
                    {
                        "x-frame-format": "bgr24",
                        "x-frame-width": "720",
                        "x-frame-height": "1280",
                        "x-frame-stride": str(720 * 3),
                        "x-client-width": "720",
                        "x-client-height": "1280",
                    },
                    raw,
                )
            if method == "POST":
                self.posts.append((path, body))
                if self.fail_tap_with_timeout and path == "/input/tap":
                    return 504, {}, b""
                return 200, {}, b'{"ok": true}'
            return 404, {}, b"{}"

    # 1. 无 HIRO_DMM_GAME_DIR 时用 localhost 连接，触发 unknown 冻结
    from hiro.devices.dmm_lifecycle import prepare_gaku_task_device

    t1 = _Transport(install_dir_in_status=None)
    from hiro.devices.gaku_autotools import SessionMismatchError

    strict = open_device()
    assert isinstance(strict, GakuAutoToolsDevice)
    strict._http = t1
    monkeypatch.setattr(strict, "_identity_resolver", lambda _: None)
    with pytest.raises(SessionMismatchError):
        prepare_gaku_task_device(strict, owner_prefix="d12-strict")
    assert not t1.posts

    # Model the older release which allowed a write with no resolved directory.
    dev1 = GakuAutoToolsDevice(require_lease=False)
    dev1._http = t1
    dev1.connect()
    dev1.screenshot()
    with dev1.begin_guarded_intent("tap"), pytest.raises(InputFrozenError):
        dev1.tap(360, 640)
    assert len(t1.posts) == 1
    dev1.close()

    # 2. 再次打开（先仍无 HIRO_DMM_GAME_DIR，连上后 /status 返回真实 install_dir）
    # 应归并 scope 并继承冻结，禁止任何新 POST
    t2 = _Transport(install_dir_in_status=str(real_dir).replace("\\", "/") + "/")
    t2.fail_tap_with_timeout = False
    dev2 = open_device()
    assert isinstance(dev2, GakuAutoToolsDevice)
    dev2._http = t2
    with pytest.raises(PendingVerificationBlockedError, match="pending_input_active"):
        prepare_gaku_task_device(dev2, owner_prefix="d12-2")
    with pytest.raises(InputFrozenError):
        dev2.tap(360, 640)
    assert t2.posts == []
    dev2.close()

    # 3. 设上规范化差异的 HIRO_DMM_GAME_DIR 重启，准入与设备连接均应直接冻结
    # （Windows 路径大小写不敏感；POSIX 路径大小写敏感，只验证斜杠/末尾分隔符规范化，另行验证 Windows 盘符大小写归并）
    import os as _os

    from hiro_local_core import compute_instance_ref

    variant_dir = str(real_dir).upper() + "\\" if _os.name == "nt" else str(real_dir) + "//"
    monkeypatch.setenv("HIRO_DMM_GAME_DIR", variant_dir)
    t3 = _Transport(install_dir_in_status=str(real_dir))
    t3.fail_tap_with_timeout = False
    dev3 = open_device()
    assert isinstance(dev3, GakuAutoToolsDevice)
    dev3._http = t3
    with pytest.raises(PendingVerificationBlockedError, match="pending_input_active"):
        prepare_gaku_task_device(dev3, owner_prefix="d12-3")
    dev3.connect()
    with pytest.raises(InputFrozenError):
        dev3.tap(360, 640)
    assert t3.posts == []
    dev3.close()

    # 3b. 跨平台验证 Windows 盘符大小写与分隔符归并一致（含生产 normalize_install_dir 与 core compute_instance_ref）
    from hiro.devices.gaku_autotools import normalize_install_dir

    assert normalize_install_dir(r"C:\Games\GakuMas\\") == normalize_install_dir("c:/games/gakumas")
    assert compute_instance_ref(r"C:\Games\GakuMas\\") == compute_instance_ref("c:/games/gakumas")

    # 4. 反向继承：真实 install_dir 下直接存在损坏/未决记录，未设 HIRO_DMM_GAME_DIR 连上后同样继承冻结
    monkeypatch.delenv("HIRO_DMM_GAME_DIR", raising=False)
    t4 = _Transport(install_dir_in_status=str(real_dir))
    t4.fail_tap_with_timeout = False
    dev4 = open_device()
    assert isinstance(dev4, GakuAutoToolsDevice)
    dev4._http = t4
    with pytest.raises(PendingVerificationBlockedError, match="pending_input_active"):
        prepare_gaku_task_device(dev4, owner_prefix="d12-4")
    with pytest.raises(InputFrozenError):
        dev4.tap(360, 640)
    assert t4.posts == []
    dev4.close()


def test_d12_strict_manual_recovery_and_corrupt_store_protection(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import inspect
    import json

    from hiro.devices import open_device
    from hiro.devices.gaku_autotools import GakuAutoToolsDevice, InputFrozenError
    from hiro_local.store.pending_store import FilePendingRecordStore, default_pending_dir
    from hiro_local_core import CORRUPT_PENDING_ACTION_ID, compute_instance_ref

    hiro_home = tmp_path / "hiro_home"
    game_dir = tmp_path / "GakuMas"
    game_dir.mkdir(parents=True)
    monkeypatch.setenv("HIRO_HOME", str(hiro_home))
    monkeypatch.setenv("HIRO_DEVICE", "dmm-gaku")
    monkeypatch.setenv("HIRO_DMM_GAME_DIR", str(game_dir))

    # 签名层面：confirm_manual_recovery 不允许 action_id 缺省为 None 自动填充
    sig = inspect.signature(GakuAutoToolsDevice.confirm_manual_recovery)
    assert sig.parameters["action_id"].default is inspect.Parameter.empty

    class _Transport:
        def __init__(self, pid: int = 7101, start: str = "2026-12-18T03:00:00Z") -> None:
            self.pid = pid
            self.start = start
            self.posts: list[str] = []
            self.fail_tap = True

        def request(
            self, method: str, path: str, *, body: dict[str, Any] | None = None, timeout: float = 10.0
        ) -> tuple[int, dict[str, str], bytes]:
            del body, timeout
            if method == "GET" and path == "/health":
                return 200, {}, b'{"ok": true, "ready": true}'
            if method == "GET" and path == "/status":
                return (
                    200,
                    {},
                    json.dumps(
                        {
                            "protocol": {"major": 1, "minMinor": 0, "maxMinor": 1},
                            "runtimeReady": True,
                            "windowFound": True,
                            "virtualInputReady": True,
                            "clientWidth": 720,
                            "clientHeight": 1280,
                            "version": "0.2.0-candidate",
                            "ready": True,
                            "pid": self.pid,
                            "processStartTime": self.start,
                            "installDir": str(game_dir),
                            "capabilities": [
                                "present_capture",
                                "unity_ui_snapshot",
                                "virtual_input",
                                "virtual_input_ready_signal",
                            ],
                        }
                    ).encode("utf-8"),
                )
            if method == "GET" and path.startswith("/ui/snapshot"):
                return 200, {}, b'{"activeScene": "Home", "nodes": []}'
            if method == "GET" and path == "/tools":
                return 200, {}, b'{"tools": [{"name": "base.tap"}, {"name": "base.swipe"}]}'
            if method == "GET" and path == "/frame.raw":
                raw = b"\x20" * (720 * 1280 * 3)
                return (
                    200,
                    {
                        "x-frame-format": "bgr24",
                        "x-frame-width": "720",
                        "x-frame-height": "1280",
                        "x-frame-stride": str(720 * 3),
                        "x-client-width": "720",
                        "x-client-height": "1280",
                    },
                    raw,
                )
            if method == "POST":
                self.posts.append(path)
                if self.fail_tap:
                    return 504, {}, b""
                return 200, {}, b'{"ok": true}'
            return 404, {}, b"{}"

    # 1. 损坏文件保护：clear_atomic 对非 CORRUPT_PENDING_ACTION_ID 不得删文件
    corrupt_store = FilePendingRecordStore(default_pending_dir(hiro_home), compute_instance_ref(str(game_dir)))
    corrupt_store.path.parent.mkdir(parents=True, exist_ok=True)
    corrupt_store.path.write_text("{corrupt", encoding="utf-8")
    corrupt_store.clear_atomic("wrong-id")
    assert corrupt_store.path.exists()
    corrupt_store.clear_atomic(CORRUPT_PENDING_ACTION_ID)
    assert not corrupt_store.path.exists()

    # 触发冻结后检查严格人工解冻
    from hiro.devices.dmm_lifecycle import prepare_gaku_task_device

    t1 = _Transport(pid=7101, start="2026-12-18T03:00:00Z")
    dev1 = open_device()
    assert isinstance(dev1, GakuAutoToolsDevice)
    dev1._http = t1
    lease1 = prepare_gaku_task_device(dev1, owner_prefix="d12-rec-1")
    dev1.screenshot()
    with dev1.begin_guarded_intent("tap"), pytest.raises(InputFrozenError):
        dev1.tap(360, 640)
    frozen_rec = dev1.pending_action_record
    assert frozen_rec is not None
    dev1.close()
    lease1.release()

    # 实例 PID 改变时，未经 allow_instance_mismatch 不得解冻（走底层设备连接以验证严格解冻逻辑）
    t2 = _Transport(pid=7999, start="2026-12-18T03:05:00Z")
    t2.fail_tap = False
    dev2 = open_device()
    assert isinstance(dev2, GakuAutoToolsDevice)
    dev2._http = t2
    dev2.connect()
    with pytest.raises(InputFrozenError, match="instance_identity_changed"):
        dev2.confirm_manual_recovery(frozen_rec.action_id, confirmed_by="operator")
    dev2.close()

    # 回到匹配实例，错 action_id / 空 confirmed_by 均拒绝，正确匹配方解冻且强制重新观测
    t3 = _Transport(pid=7101, start="2026-12-18T03:00:00Z")
    t3.fail_tap = False
    dev3 = open_device()
    assert isinstance(dev3, GakuAutoToolsDevice)
    dev3._http = t3
    dev3.connect()
    with pytest.raises(InputFrozenError, match="action_id_mismatch"):
        dev3.confirm_manual_recovery("wrong-action-id", confirmed_by="operator")
    with pytest.raises(InputFrozenError, match="missing_confirmer"):
        dev3.confirm_manual_recovery(frozen_rec.action_id, confirmed_by="   ")
    ok = dev3.confirm_manual_recovery(frozen_rec.action_id, confirmed_by="operator")
    assert ok.cleared
    assert ok.require_fresh_observation
    assert dev3.requires_fresh_observation
    dev3.close()

    # 解冻后通过生产入口 prepare_gaku_task_device 恢复，需重抓帧方可继续输入
    dev4 = open_device()
    assert isinstance(dev4, GakuAutoToolsDevice)
    dev4._http = t3
    lease4 = prepare_gaku_task_device(dev4, owner_prefix="d12-rec-4")
    dev4.screenshot()
    with dev4.begin_guarded_intent("tap"):
        dev4.tap(360, 640)
    assert t3.posts == ["/input/tap"]
    dev4.close()
    lease4.release()


def test_d13_zero_post_while_frozen_and_forbid_backend_switch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import json

    from hiro.devices import open_device
    from hiro.devices.gaku_autotools import GakuAutoToolsDevice, InputFrozenError

    hiro_home = tmp_path / "hiro_home"
    game_dir = tmp_path / "GakuMas"
    game_dir.mkdir(parents=True)
    monkeypatch.setenv("HIRO_HOME", str(hiro_home))
    monkeypatch.setenv("HIRO_DEVICE", "dmm-gaku")
    monkeypatch.setenv("HIRO_DMM_GAME_DIR", str(game_dir))

    class _Transport:
        def __init__(self) -> None:
            self.posts: list[str] = []
            self.fail_tap = True

        def request(
            self, method: str, path: str, *, body: dict[str, Any] | None = None, timeout: float = 10.0
        ) -> tuple[int, dict[str, str], bytes]:
            del body, timeout
            if method == "GET" and path == "/health":
                return 200, {}, b'{"ok": true, "ready": true}'
            if method == "GET" and path == "/status":
                return (
                    200,
                    {},
                    json.dumps(
                        {
                            "protocol": {"major": 1, "minMinor": 0, "maxMinor": 1},
                            "runtimeReady": True,
                            "windowFound": True,
                            "virtualInputReady": True,
                            "clientWidth": 720,
                            "clientHeight": 1280,
                            "version": "0.2.0-candidate",
                            "ready": True,
                            "pid": 8101,
                            "processStartTime": "2026-12-18T04:00:00Z",
                            "installDir": str(game_dir),
                            "capabilities": [
                                "present_capture",
                                "unity_ui_snapshot",
                                "virtual_input",
                                "virtual_input_ready_signal",
                            ],
                        }
                    ).encode("utf-8"),
                )
            if method == "GET" and path.startswith("/ui/snapshot"):
                return 200, {}, b'{"activeScene": "Home", "nodes": []}'
            if method == "GET" and path == "/tools":
                return (
                    200,
                    {},
                    b'{"tools": [{"name": "base.tap"}, {"name": "base.swipe"}, {"name": "input.text"}, {"name": "input.backspace"}]}',
                )
            if method == "GET" and path == "/frame.raw":
                raw = b"\x20" * (720 * 1280 * 3)
                return (
                    200,
                    {
                        "x-frame-format": "bgr24",
                        "x-frame-width": "720",
                        "x-frame-height": "1280",
                        "x-frame-stride": str(720 * 3),
                        "x-client-width": "720",
                        "x-client-height": "1280",
                    },
                    raw,
                )
            if method == "POST":
                self.posts.append(path)
                if self.fail_tap:
                    return 504, {}, b""
                return 200, {}, b'{"ok": true}'
            return 404, {}, b"{}"

    from hiro.devices.dmm_lifecycle import prepare_gaku_task_device

    t = _Transport()
    dev = open_device()
    assert isinstance(dev, GakuAutoToolsDevice)
    dev._http = t
    lease = prepare_gaku_task_device(dev, owner_prefix="d13-zero")
    dev.screenshot()
    with dev.begin_guarded_intent("tap"), pytest.raises(InputFrozenError):
        dev.tap(360, 640)
    assert t.posts == ["/input/tap"]
    t.fail_tap = False
    t.posts.clear()

    # 冻结期间所有 POST（含辅助配置接口）均必须抛 InputFrozenError 且零 POST
    for fn in (
        lambda: dev.tap(360, 640),
        lambda: dev.swipe(360, 900, 360, 300),
        lambda: dev.type_text("A"),
        lambda: dev.backspace(1),
        lambda: dev.set_keep_bottom(True),
        lambda: dev.set_input_guard(True),
        lambda: dev.fit_window(),
    ):
        with pytest.raises(InputFrozenError):
            fn()
    assert t.posts == []
    dev.close()
    lease.release()

    for name in ("dmm-win32", None):
        monkeypatch.setenv("HIRO_DEVICE", "dmm-win32")
        with pytest.raises(ValueError, match="迁移"):
            open_device(name)


@pytest.mark.parametrize(
    "counterexample",
    [
        "LegacyProvider",
        "LegacyPresent",
        "LegacyMemoryOnly",
        "LegacyNoPostAcceptObserve",
        "LegacyFrozenPostBypass",
        "LegacyBlindUnfreeze",
    ],
)
def test_formal_counterexample_regressions(
    counterexample: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """将 GakuInputFreeze.tla 全部 6 个形式化反例转化为真实生产路径回归测试。"""
    import json

    from hiro.devices import open_device
    from hiro.devices.dmm_components import PendingVerificationBlockedError
    from hiro.devices.dmm_lifecycle import prepare_gaku_task_device
    from hiro.devices.gaku_autotools import GakuAutoToolsDevice, GeometryChangedError, InputFrozenError

    hiro_home = tmp_path / f"home_{counterexample}"
    game_dir = tmp_path / f"game_{counterexample}"
    game_dir.mkdir(parents=True)
    monkeypatch.setenv("HIRO_HOME", str(hiro_home))
    monkeypatch.setenv("HIRO_DEVICE", "dmm-gaku")
    monkeypatch.setenv("HIRO_DMM_GAME_DIR", str(game_dir))

    class _Transport:
        def __init__(self) -> None:
            self.posts: list[str] = []
            self.unity_frame = 1
            self.fail_next = False

        def request(
            self, method: str, path: str, *, body: dict[str, Any] | None = None, timeout: float = 10.0
        ) -> tuple[int, dict[str, str], bytes]:
            del body, timeout
            if method == "GET" and path == "/health":
                return 200, {}, b'{"ok": true, "ready": true}'
            if method == "GET" and path == "/status":
                return (
                    200,
                    {},
                    json.dumps(
                        {
                            "protocol": {"major": 1, "minMinor": 0, "maxMinor": 1},
                            "runtimeReady": True,
                            "windowFound": True,
                            "virtualInputReady": True,
                            "clientWidth": 720,
                            "clientHeight": 1280,
                            "version": "0.2.0-candidate",
                            "ready": True,
                            "pid": 9101,
                            "processStartTime": "2026-12-18T06:00:00Z",
                            "installDir": str(game_dir),
                            "capabilities": [
                                "present_capture",
                                "unity_ui_snapshot",
                                "virtual_input",
                                "virtual_input_ready_signal",
                            ],
                        }
                    ).encode("utf-8"),
                )
            if method == "GET" and path.startswith("/ui/snapshot"):
                return 200, {}, b'{"activeScene": "Home", "nodes": []}'
            if method == "GET" and path == "/tools":
                return 200, {}, b'{"tools": [{"name": "base.tap"}, {"name": "base.swipe"}, {"name": "input.text"}]}'
            if method == "GET" and path == "/frame.raw":
                raw = b"\x20" * (720 * 1280 * 3)
                return (
                    200,
                    {
                        "x-frame-format": "bgr24",
                        "x-frame-width": "720",
                        "x-frame-height": "1280",
                        "x-frame-stride": str(720 * 3),
                        "x-client-width": "720",
                        "x-client-height": "1280",
                        "x-unity-frame": str(self.unity_frame),
                    },
                    raw,
                )
            if method == "POST":
                self.posts.append(path)
                if self.fail_next:
                    return 504, {}, b""
                return 200, {}, b'{"ok": true}'
            return 404, {}, b"{}"

    t = _Transport()
    dev = open_device()
    assert isinstance(dev, GakuAutoToolsDevice)
    dev._http = t
    lease = prepare_gaku_task_device(dev, owner_prefix=f"formal-{counterexample}")
    try:
        dev.screenshot()
        if counterexample == "LegacyNoPostAcceptObserve":
            with dev.begin_guarded_intent("tap"):
                dev.tap(360, 640)
            assert t.posts == ["/input/tap"]
            # 未重新观测前，即使走完整守卫也不得复用旧画面再次发送
            with dev.begin_guarded_intent("tap"), pytest.raises((GeometryChangedError, InputFrozenError)):
                dev.tap(360, 640)
            assert t.posts == ["/input/tap"]
            return

        # 其余 5 个反例均先触发 unknown 冻结
        t.fail_next = True
        with dev.begin_guarded_intent("tap"), pytest.raises(InputFrozenError):
            dev.tap(360, 640)
        t.fail_next = False
        t.posts.clear()

        if counterexample in ("LegacyProvider", "LegacyPresent"):
            t.unity_frame = 999
            with pytest.raises(InputFrozenError):
                dev.verify_frozen_outcome(lambda *_: True, timeout_s=0.1, poll_s=0.02)
            assert dev.is_input_frozen
            assert t.posts == []
        elif counterexample == "LegacyMemoryOnly":
            dev.close()
            lease.release()
            GakuAutoToolsDevice.clear_all_freezes()
            dev2 = open_device()
            assert isinstance(dev2, GakuAutoToolsDevice)
            dev2._http = t
            with pytest.raises(PendingVerificationBlockedError, match="pending_input_active"):
                prepare_gaku_task_device(dev2, owner_prefix="formal-restart")
            assert dev2.is_input_frozen
            dev2.close()
        elif counterexample == "LegacyFrozenPostBypass":
            for fn in (
                lambda: dev.set_keep_bottom(True),
                lambda: dev.set_input_guard(True),
                lambda: dev.fit_window(),
            ):
                with pytest.raises(InputFrozenError):
                    fn()
            assert t.posts == []
        elif counterexample == "LegacyBlindUnfreeze":
            with pytest.raises(InputFrozenError, match="action_id_mismatch"):
                dev.confirm_manual_recovery("wrong-action-id", confirmed_by="operator")
            assert dev.is_input_frozen
    finally:
        dev.close()
        lease.release()


@pytest.mark.parametrize("source_cls", [ScreenExamStateSource, SimScreenExamStateSource])
def test_spec34_r2_atomic_trace_and_replay(tmp_path, source_cls):
    from hiro.contracts.trace import read_steps
    from hiro.loop import replay

    session = _make_session(tmp_path)
    snapshots = [
        _r2_payload(turns=10, hp=30, score=100, state_seq=1),
        _r2_payload(turns=8, hp=27, score=300, state_seq=2),
    ]
    src = source_cls()
    src.begin({"exam": "r2", "session": session, "direct_provider": lambda dp: snapshots[dp - 1]})
    memory = ExamMemory("r2")
    for dp, expected in enumerate([(10, 30, 100), (8, 27, 300)], 1):
        frame = _make_frame(raw={"genki": 7})
        frame.sample_id = f"shot-{dp}"
        state, _ = src.read(frame, memory)
        step = session.record()
        assert (state.remaining_turns, state.hp, state.score) == expected
        assert memory.last_remaining == expected[0]
        assert (
            step.r2
            == step.observation.r2
            == {
                "source": "r2_direct",
                "decision_point": dp,
                "sample_id": frame.sample_id,
                "state_seq": dp,
                "atomic_locked": True,
                "fallback_reason": None,
            }
        )
        src.executed("play_card", None)
    session.trace.close()
    for _ in range(2):
        steps = list(read_steps(session.trace.dir))
        states = replay.run([s.observation for s in steps])
        assert [s.exam for s in states] == [s.state.exam for s in steps]
        assert states[-1].exam_session.last_remaining == 8
        assert steps[-1].r2 == steps[-1].observation.r2


def test_spec34_plain_exam_does_not_treat_result_score_as_my_score():
    src = ScreenExamStateSource()
    for exam in ("r2", "r1", "qualify-1"):
        src.begin({"exam": exam})
        state, _ = src.read(_make_frame(raw={"score": 42}), ExamMemory(exam))
        assert state.score is None
        assert src.last_r2_resolution is None


@pytest.mark.parametrize("invalid", [{"turns": 29}, {"hp": True}, {"score": "42"}, {"score": 2**40}])
def test_spec34_malformed_direct_cannot_replace_visible_zero(invalid):
    src = ScreenExamStateSource()
    src.begin({"exam": "r2", "direct_provider": lambda dp: _r2_payload(**invalid)})
    state, _ = src.read(_make_frame(raw={"remaining_turns": 7, "hp": 26, "my_score": 0}), ExamMemory("r2"))
    assert (state.remaining_turns, state.hp, state.score) == (7, 26, 0)
    assert src.last_r2_resolution.source == "vision"


def test_spec34_save_override_selected_once_before_progress(monkeypatch, tmp_path):
    from hiro.defaults.exam_bridge import ObservationExamStateSource

    calls = []

    class Save:
        id = "spec34_save"
        version = "1.0"
        contracts = "1"
        trust = "save"
        pages = frozenset({"HIF_EXAM"})

        def start(self, context):
            pass

        def stop(self):
            pass

        def read(self, page, frame_t, state):
            calls.append(page)
            return SourceRead(t=frame_t, fields={"remaining_turns": 6, "hp": 25, "score": 500})

    plugins.register("observation_source", Save, id="spec34_save")
    monkeypatch.setattr(strategy, "current", lambda: strategy.Strategy(sources=["spec34_save"]))
    session = _make_session(tmp_path)
    src = ObservationExamStateSource(ScreenExamStateSource())
    src.begin({"exam": "r2", "session": session, "direct_provider": lambda dp: _r2_payload()})
    memory = ExamMemory("r2")
    frame = _make_frame(raw={"genki": 7})
    candidate = src.prepare_frame(frame)
    state, _ = src.read(frame, memory)
    assert candidate["remaining_turns"] == memory.last_remaining == state.remaining_turns == 6
    assert (state.hp, state.score) == (25, 500)
    assert calls == ["HIF_EXAM"]
    step = session.record()
    assert step.r2["source"] == "save"
    assert step.r2["by"]
    assert step.state.sources["exam.score"].origin == "save"
    assert step.observation.fields["score"] == step.state.exam["score"] == 500
    session.trace.close()


def test_spec34_bad_vision_never_commits_and_same_frame_refetched_after_action(tmp_path):
    session = _make_session(tmp_path)
    src = ScreenExamStateSource()
    samples = iter([None, _r2_payload(state_seq=1), _r2_payload(turns=7, state_seq=2)])
    src.begin({"exam": "r2", "session": session, "direct_provider": lambda dp: next(samples)})
    frame = _make_frame(raw={"remaining_turns": 99, "hp": 24, "my_score": None, "score": 42})
    memory = ExamMemory("r2")
    assert src.read(frame, memory)[0] is None
    assert session.last is None
    assert src.r2_stats.vision == 0
    frame = _make_frame(raw={"genki": 7})
    src.prepare_frame(frame)
    assert src.read(frame, memory)[0].remaining_turns == 8
    assert session.last.r2["decision_point"] == 1
    src.executed("play_card", None)
    assert src.read(frame, memory)[0].remaining_turns == 7
    assert session.last.r2["state_seq"] == 2
    session.trace.close()


def test_spec34_verified_score_digit_jump_remains_atomic(tmp_path):
    session = _make_session(tmp_path)
    src = ScreenExamStateSource()
    src.begin(
        {
            "exam": "r2",
            "session": session,
            "direct_provider": lambda dp: _r2_payload(score=100 if dp == 1 else 1000, state_seq=dp),
        }
    )
    memory = ExamMemory("r2")
    for score in (100, 1000):
        state, _ = src.read(_make_frame(raw={"genki": 7}), memory)
        assert state.score == session.state.exam["score"] == score
        src.executed("play_card", None)
    session.trace.close()
