"""H.I.F 本战 R2 首批考试数值直接读数、整组回退与双路对照离线测试（任务 5）。"""

from __future__ import annotations

from typing import ClassVar

from hiro.devices.exam_direct import (
    DirectExamSnapshot,
    HifR2DirectObserver,
    dual_compare_enabled,
    is_hif_r2,
)

import pytest

pytestmark = [pytest.mark.synthetic, pytest.mark.play_free]


def _snap(**overrides) -> DirectExamSnapshot:
    base = {
        "session_key": "pid=4242|dir=e:\\game\\gakumas",
        "exam_id": "hif-finals-r2-001",
        "decision_point": 1,
        "snapshot_seq": 10,
        "state_seq": 10,
        "exam_instance_id": "exam-inst-1",
        "source_kind": "runtime_model",
        "remaining_turns": 12,
        "hp": 28,
        "score": 54320,
        "stable": True,
        "occluded": False,
        "modal_open": False,
        "action_reflected": True,
        "available": True,
        "http_received_at": 100.0,
    }
    base.update(overrides)
    return DirectExamSnapshot(**base)


def test_formal_config_adopts_full_atomic_r2_snapshot_and_defaults_dual_compare_off() -> None:
    assert dual_compare_enabled({}) is False
    assert is_hif_r2("r2") is True
    assert is_hif_r2("r2#2") is True
    assert is_hif_r2("r1") is False

    obs = HifR2DirectObserver(
        session_key="pid=4242|dir=e:\\game\\gakumas",
        exam_id="hif-finals-r2-001",
        exam_label="r2",
    )
    assert obs.dual_compare is False

    vision = {"remaining_turns": 11, "hp": 25, "score": 50000, "genki": 10}
    merged, res = obs.apply_to_exam_fields(vision, decision_point=1, direct_snapshot=_snap())
    assert res.source == "direct"
    assert res.fallback_reason is None
    assert merged["remaining_turns"] == 12
    assert merged["hp"] == 28
    assert merged["score"] == 54320
    assert merged["genki"] == 10  # 非首批字段保持原样


def test_missing_field_popup_unstable_or_stale_triggers_all_or_nothing_fallback() -> None:
    obs = HifR2DirectObserver(
        session_key="pid=4242|dir=e:\\game\\gakumas",
        exam_id="hif-finals-r2-001",
        exam_label="r2",
        dual_compare=False,
    )
    vision = {"remaining_turns": 10, "hp": 20, "score": 30000}

    # 1. 缺单个字段（score=None）-> 整组回退，绝不混拼 remaining_turns/hp 直接读数与 score 视觉读数
    merged, res = obs.apply_to_exam_fields(vision, decision_point=1, direct_snapshot=_snap(score=None))
    assert res.source == "vision"
    assert res.fallback_reason == "missing_or_invalid_field:score"
    assert (merged["remaining_turns"], merged["hp"], merged["score"]) == (10, 20, 30000)

    # 2. 弹窗遮挡 -> 整组回退
    merged, res = obs.apply_to_exam_fields(vision, decision_point=1, direct_snapshot=_snap(modal_open=True))
    assert res.source == "vision"
    assert res.fallback_reason == "popup_occluded"
    assert merged["score"] == 30000

    # 3. 分数滚动不稳定 -> 整组回退
    merged, res = obs.apply_to_exam_fields(vision, decision_point=1, direct_snapshot=_snap(stable=False))
    assert res.source == "vision"
    assert res.fallback_reason == "snapshot_unstable"

    # 4. 正常采用第 1 步后出牌 -> 第 2 步即使 HTTP 返回时间和 snapshot_seq 更新但 state_seq 未递增 -> 整组回退
    _, ok_res = obs.apply_to_exam_fields(vision, decision_point=1, direct_snapshot=_snap(snapshot_seq=10, state_seq=10))
    assert ok_res.source == "direct"
    obs.mark_action_sent()

    stale_snap = _snap(decision_point=2, snapshot_seq=11, state_seq=10, http_received_at=200.0, score=99999)
    merged, stale_res = obs.apply_to_exam_fields(vision, decision_point=2, direct_snapshot=stale_snap)
    assert stale_res.source == "vision"
    assert stale_res.fallback_reason == "stale_snapshot_after_action"
    assert merged["score"] == 30000

    # 5. state_seq 严格递增后恢复直接读数
    fresh_snap = _snap(decision_point=2, snapshot_seq=12, state_seq=11, remaining_turns=11, hp=24, score=61000)
    merged, fresh_res = obs.apply_to_exam_fields(vision, decision_point=2, direct_snapshot=fresh_snap)
    assert fresh_res.source == "direct"
    assert (merged["remaining_turns"], merged["hp"], merged["score"]) == (11, 24, 61000)

    # 6. 会话或考试实例不匹配 -> 强制停止，禁止视觉回退（D-08）
    _, wrong_sess = obs.apply_to_exam_fields(
        vision,
        decision_point=3,
        direct_snapshot=_snap(decision_point=3, snapshot_seq=13, state_seq=12, session_key="pid=9999"),
    )
    assert wrong_sess.source == "stop"
    assert wrong_sess.fallback_reason == "session_mismatch"


def test_dual_compare_mode_keeps_vision_in_control_and_logs_diffs() -> None:
    obs = HifR2DirectObserver(
        session_key="pid=4242|dir=e:\\game\\gakumas",
        exam_id="hif-finals-r2-001",
        exam_label="r2",
        dual_compare=True,
    )
    vision = {"remaining_turns": 12, "hp": 28, "score": 54000}
    merged, res = obs.apply_to_exam_fields(vision, decision_point=1, direct_snapshot=_snap(score=54320))
    # 双路对照期间仍由视觉读数决定出牌
    assert res.source == "vision"
    assert merged["score"] == 54000
    assert res.compare_record is not None
    assert res.compare_record.effective_source == "vision"
    assert res.compare_record.diffs == {"score": (54320, 54000)}
    assert len(obs.compare_log) == 1


def test_extract_r2_snapshot_from_ui_and_extended_field_inventory() -> None:
    from hiro.devices.exam_direct import extract_r2_snapshot_from_ui, inventory_extended_fields

    raw_ui = {
        "snapshotSeq": 42,
        "modalOpen": False,
        "nodes": [
            {"path": "Canvas/Exam/ExamAuditionTurnView/txt/TurnValue", "text": "11", "active": True},
            {"path": "Canvas/Exam/ExamAuditionTurnView/ExtraTurnBadge", "text": "+1", "active": True},
            {"path": "Canvas/Exam/GaugeRoot/Text/StaminaValue", "text": "38", "active": True},
            {"path": "Canvas/Exam/TopStrip/MyScoreValue", "text": "18,450", "active": True},
            {"path": "Canvas/Exam/GaugeRoot/GenkiGauge/IconRoot/Icon/GenkiValue", "text": "26", "active": True},
            {"path": "Canvas/Exam/HandCard/Slot0", "text": "届いて！+", "active": True, "interactable": True},
            {"path": "Canvas/Exam/HandCard/Slot1", "text": "アピール", "active": True, "interactable": False},
            {"path": "Canvas/Exam/DrinkSlot/0", "text": "初星ブーストエキス", "active": True, "interactable": True},
            {"path": "Canvas/Exam/PItemCharge/0", "text": "2", "active": True},
            {"path": "Canvas/Exam/TopStrip/TurnType", "text": "ボーカル", "active": True},
            {"path": "Canvas/Exam/TopStrip/Multiplier", "text": "180%", "active": True},
            {"path": "Canvas/Exam/TopStrip/MyRank", "text": "1", "active": True},
        ],
    }

    snap = extract_r2_snapshot_from_ui(
        raw_ui,
        session_key="s1",
        exam_id="r2:1",
        decision_point=1,
        allow_legacy_ui_texts=True,
    )
    assert snap is not None
    assert snap.snapshot_seq == 42
    assert snap.source_kind == "legacy_ui_texts"
    assert snap.remaining_turns == 12  # 11 + 1 额外回合
    assert snap.hp == 38
    assert snap.score == 18450
    assert snap.stable is True
    assert snap.occluded is False

    # 分数滚动动画文本（非纯数字）-> 标记 unstable
    anim_ui = {
        "snapshotSeq": 43,
        "nodes": [
            {"path": "Canvas/Exam/ExamAuditionTurnView/txt/TurnValue", "text": "11", "active": True},
            {"path": "Canvas/Exam/GaugeRoot/Text/StaminaValue", "text": "35", "active": True},
            {"path": "Canvas/Exam/TopStrip/MyScoreValue", "text": "18,450+320", "active": True},
        ],
    }
    anim_snap = extract_r2_snapshot_from_ui(
        anim_ui,
        session_key="s1",
        exam_id="r2:1",
        decision_point=2,
        allow_legacy_ui_texts=True,
    )
    assert anim_snap is not None
    assert anim_snap.stable is False

    # 扩展字段盘点：唯一卡名填 card_id，同名卡歧义保留 None
    inv = inventory_extended_fields(
        raw_ui,
        card_name_index={
            "届いて！": ["card_todoite"],
            "アピール": ["card_appeal_a", "card_appeal_b"],
        },
    )
    assert inv["hand"]["covered"] is True
    assert inv["hand"]["count"] == 2
    assert inv["hand"]["items"][0]["card_id"] == "card_todoite"
    assert inv["hand"]["items"][0]["upgrade"] == 1
    assert inv["hand"]["items"][0]["playable"] is True
    assert inv["hand"]["items"][1]["card_id"] is None
    assert inv["hand"]["items"][1]["playable"] is False
    assert inv["hand"]["items"][1]["ambiguity"] is not None
    assert inv["drinks"]["count"] == 1
    assert inv["statuses"]["genki"] == 26
    assert inv["statuses"]["pitem_charges"] == 2
    assert inv["turn_context"]["multiplier_pct"] == 180
    assert inv["turn_context"]["rank"] == 1


def test_screen_exam_state_source_r2_direct_fallback_and_recovery(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from hiro.brain.state import ExamMemory
    from hiro.defaults import exam_state
    from hiro.defaults.exam_state import ScreenExamStateSource

    seen_skips: list[frozenset[str]] = []
    notes: list[str] = []

    def fake_read_screen(_img, *, skip_fields: frozenset[str] = frozenset()) -> dict:
        seen_skips.append(skip_fields)
        return {
            "remaining_turns": None if "remaining_turns" in skip_fields else 11,
            "hp": None if "hp" in skip_fields else 30,
            "my_score": None if "score" in skip_fields else 16800,
            "score": None if "score" in skip_fields else 16800,
            "genki": 20,
            "hand": [],
            "drinks": [],
        }

    monkeypatch.setattr(exam_state, "read_screen", fake_read_screen)

    snapshots = iter(
        [
            # 决策 1：结构化 runtime_model 正常 -> 跳过三项视觉回退，记账与 BattleState 共用直接读数
            {
                "snapshotSeq": 10,
                "modalOpen": False,
                "examState": {
                    "available": True,
                    "sourceKind": "runtime_model",
                    "examInstanceId": "inst-1",
                    "stateSeq": 10,
                    "remainingTurns": 12,
                    "hp": 44,
                    "score": 15200,
                    "stable": True,
                    "occluded": False,
                    "actionReflected": True,
                },
            },
            # 决策 2（出牌后）：snapshotSeq 递增但逻辑 stateSeq 未推进 -> 整组回退视觉（不混拼）
            {
                "snapshotSeq": 11,
                "modalOpen": False,
                "examState": {
                    "available": True,
                    "sourceKind": "runtime_model",
                    "examInstanceId": "inst-1",
                    "stateSeq": 10,
                    "remainingTurns": 12,
                    "hp": 44,
                    "score": 15200,
                    "stable": True,
                    "occluded": False,
                    "actionReflected": True,
                },
            },
            # 决策 3：主来源恢复并给出新 stateSeq 稳定快照 -> 自动切回直接读数
            {
                "snapshotSeq": 12,
                "modalOpen": False,
                "examState": {
                    "available": True,
                    "sourceKind": "runtime_model",
                    "examInstanceId": "inst-1",
                    "stateSeq": 11,
                    "remainingTurns": 10,
                    "hp": 40,
                    "score": 21000,
                    "stable": True,
                    "occluded": False,
                    "actionReflected": True,
                },
            },
        ]
    )

    class _FakeSession:
        def __init__(self) -> None:
            from hiro.contracts import GameState

            self.state = GameState()
            self._seq = 0

        def observe(self, *, scene, area, img, fields):
            from hiro.loop.reduce import reduce
            from hiro.vision.observe import observation

            self._seq += 1
            obs = observation(self._seq, 0.0, scene, fields, area=area)
            self.state = reduce(self.state, obs)
            return obs

        def note(self, text: str) -> None:
            notes.append(text)

    fake_frame = SimpleNamespace(img=None, cards=[], drinks=[], remaining=11, hp=30, genki=20, raw=None)
    session = _FakeSession()
    memory = ExamMemory(exam="r2")
    src = ScreenExamStateSource()
    src.begin(
        {
            "exam": "r2",
            "session": session,
            "direct_provider": lambda _dp: next(snapshots),
            "session_key": "pid=100|dir=e:/game/gakumas",
            "dual_compare": False,
        }
    )

    # 决策 1：直接读数生效，且三项视觉回退被跳过
    st1, _ = src.read(fake_frame, memory)
    assert st1 is not None
    assert (st1.remaining_turns, st1.hp, st1.score) == (12, 44, 15200)
    assert seen_skips[-1] == frozenset({"remaining_turns", "hp", "score"})
    assert src.last_r2_resolution.source == "direct"
    assert memory.last_remaining == 12

    # 出牌动作发出
    src.executed("play_card", None)

    # 决策 2：序号未推进 -> 整组回退到视觉读数，视觉三项照常运行
    st2, _ = src.read(fake_frame, memory)
    assert st2 is not None
    assert (st2.remaining_turns, st2.hp, st2.score) == (11, 30, 16800)
    assert seen_skips[-1] == frozenset()
    assert src.last_r2_resolution.source == "vision"
    assert src.last_r2_resolution.fallback_reason == "stale_snapshot_after_action"

    # 决策 3：主来源恢复 -> 自动切回直接读数
    st3, _ = src.read(fake_frame, memory)
    assert st3 is not None
    assert (st3.remaining_turns, st3.hp, st3.score) == (10, 40, 21000)
    assert seen_skips[-1] == frozenset({"remaining_turns", "hp", "score"})
    assert src.last_r2_resolution.source == "direct"

    src.end(None)
    assert src.r2_stats.direct == 2
    assert src.r2_stats.vision == 1
    assert src.r2_stats.fallback_reasons == {"stale_snapshot_after_action": 1}
    assert any("直接读取 2 次" in n and "视觉回退 1 次" in n for n in notes)


def test_prepare_frame_runs_before_progress_and_sim_executed_notifies_r2(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from hiro.brain.state import ExamMemory
    from hiro.defaults import exam_state
    from hiro.sim.screen_source import SimScreenExamStateSource

    calls = [0]

    def fake_read_screen(_img, *, skip_fields: frozenset[str] = frozenset()) -> dict:
        return {
            "remaining_turns": None if "remaining_turns" in skip_fields else 18,
            "hp": None if "hp" in skip_fields else 1,
            "my_score": None if "score" in skip_fields else 100,
            "score": None if "score" in skip_fields else 100,
            "genki": 10,
            "hand": [],
            "drinks": [],
        }

    monkeypatch.setattr(exam_state, "read_screen", fake_read_screen)

    snapshots = [
        {
            "snapshotSeq": 20,
            "modalOpen": False,
            "examState": {
                "available": True,
                "sourceKind": "runtime_model",
                "examInstanceId": "inst-sim-1",
                "stateSeq": 20,
                "remainingTurns": 8,
                "hp": 35,
                "score": 18000,
                "stable": True,
                "occluded": False,
                "actionReflected": True,
            },
        },
        # 喝饮料后回合数仍为 8，snapshotSeq 变大但 stateSeq 停在 20（未推进）-> 必须被拒绝并回退视觉
        {
            "snapshotSeq": 21,
            "modalOpen": False,
            "examState": {
                "available": True,
                "sourceKind": "runtime_model",
                "examInstanceId": "inst-sim-1",
                "stateSeq": 20,
                "remainingTurns": 8,
                "hp": 35,
                "score": 18000,
                "stable": True,
                "occluded": False,
                "actionReflected": True,
            },
        },
    ]

    def fetch(dp: int):
        calls[0] += 1
        return snapshots[dp - 1]

    src = SimScreenExamStateSource()
    src.begin(
        {
            "exam": "r2",
            "direct_provider": fetch,
            "session_key": "pid=200|dir=e:/game/gakumas",
            "dual_compare": False,
        }
    )

    # 视觉 remaining 缺失 (None) 时，prepare_frame 先选出直读 8 ，不提前改写画面
    frame1 = SimpleNamespace(img=None, cards=[], drinks=[], remaining=None, hp=None, genki=10, raw=None)
    candidate = src.prepare_frame(frame1)
    assert (frame1.remaining, frame1.hp) == (None, None)
    assert candidate["remaining_turns"] == 8

    memory = ExamMemory(exam="r2")
    st1, _ = src.read(frame1, memory)
    assert st1 is not None
    assert (st1.remaining_turns, st1.hp, st1.score) == (8, 35, 18000)
    assert calls[0] == 1  # prepare_frame 与 read 共用同一次拉取，不重复查询

    # 默认模拟器路径喝饮料动作提交（tracker=None 仍必须通知 _r2_observer.mark_action_sent）
    src.executed("drink:0", None)

    frame2 = SimpleNamespace(img=None, cards=[], drinks=[], remaining=99, hp=1, genki=10, raw=None)
    src.prepare_frame(frame2)
    assert frame2.remaining == 99  # 直读未更新，不覆盖视觉值
    st2, _ = src.read(frame2, memory)
    assert st2 is not None
    assert src.last_r2_resolution.source == "vision"
    assert src.last_r2_resolution.fallback_reason == "stale_snapshot_after_action"


def test_exec_exam_usable_allows_missing_vision_hud_when_direct_active() -> None:
    from types import SimpleNamespace

    from hiro.exec import exam as exec_exam

    old = exec_exam._DIRECT_R2_STATE["active"]
    try:
        f = SimpleNamespace(img=None, cards=[object()], remaining=None)
        exec_exam._DIRECT_R2_STATE["active"] = False
        assert exec_exam._usable_fast(f) is False
        exec_exam._DIRECT_R2_STATE["active"] = True
        assert exec_exam._usable_fast(f) is True
    finally:
        exec_exam._DIRECT_R2_STATE["active"] = old


def test_active_current_resolves_gaku_device_for_sim_screen_source() -> None:
    from types import SimpleNamespace

    from hiro.devices import active
    from hiro.devices.gaku_autotools import GakuAutoToolsDevice
    from hiro.sim.screen_source import SimScreenExamStateSource

    dev = GakuAutoToolsDevice()
    fake_rt = SimpleNamespace(raw_device=dev)
    active.use(fake_rt)
    try:
        assert active.current() is fake_rt
        src = SimScreenExamStateSource()
        src.begin({"exam": "r2"})
        assert src._r2_observer is not None
        assert src._r2_provider is dev
    finally:
        active.use(None)


def test_r2_fault_injection_triggers_once_and_recovers(monkeypatch) -> None:
    from types import SimpleNamespace

    from hiro.brain.state import ExamMemory
    from hiro.defaults import exam_state
    from hiro.sim.screen_source import SimScreenExamStateSource

    def fake_read_screen(img, *, skip_fields=frozenset()):
        return {
            "remaining_turns": None if "remaining_turns" in skip_fields else 18,
            "hp": None if "hp" in skip_fields else 77,
            "my_score": None if "score" in skip_fields else 1555,
            "score": None if "score" in skip_fields else 1555,
            "genki": 10,
            "hand": [],
            "drinks": [],
        }

    monkeypatch.setattr(exam_state, "read_screen", fake_read_screen)
    monkeypatch.setenv("HIRO_DMM_R2_FAULT_INJECT_DP", "2:score")

    def fetch(dp: int):
        return {
            "snapshotSeq": 10 + dp,
            "modalOpen": False,
            "examState": {
                "available": True,
                "sourceKind": "runtime_model",
                "examInstanceId": "inst-fault-1",
                "stateSeq": 10 + dp,
                "remainingTurns": 10 - dp,
                "hp": 30,
                "score": 1000 * dp,
                "stable": True,
                "occluded": False,
                "actionReflected": True,
            },
        }

    src = SimScreenExamStateSource()
    src.begin({"exam": "r2", "direct_provider": fetch, "session_key": "pid=1|dir=e:/game", "dual_compare": False})
    mem = ExamMemory(exam="r2")

    f1 = SimpleNamespace(img=None, cards=[], drinks=[], remaining=None, hp=None, genki=10, raw=None)
    src.prepare_frame(f1)
    st1, _ = src.read(f1, mem)
    assert src.last_r2_resolution.source == "direct"
    assert (st1.remaining_turns, st1.hp, st1.score) == (9, 30, 1000)

    # 决策点 2 仅单次移除 score -> 整组回退到视觉（18, 77, 1555）
    f2 = SimpleNamespace(img=None, cards=[], drinks=[], remaining=99, hp=77, genki=10, raw=None)
    src.prepare_frame(f2)
    assert f2.remaining == 99
    st2, _ = src.read(f2, mem)
    assert src.last_r2_resolution.source == "vision"
    assert src.last_r2_resolution.fallback_reason == "missing_or_invalid_field:score"
    assert (st2.remaining_turns, st2.hp, st2.score) == (18, 77, 1555)

    # 决策点 3 自动切回直读，不再重复注入
    f3 = SimpleNamespace(img=None, cards=[], drinks=[], remaining=None, hp=None, genki=10, raw=None)
    src.prepare_frame(f3)
    st3, _ = src.read(f3, mem)
    assert src.last_r2_resolution.source == "direct"
    assert (st3.remaining_turns, st3.hp, st3.score) == (7, 30, 3000)
    assert src.r2_stats.to_dict() == {
        "direct": 2,
        "vision": 1,
        "fallback_reasons": {"missing_or_invalid_field:score": 1},
    }


def test_p0_regression_legacy_placeholder_5_560_4256_rejected_and_dual_compare_records_diff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P0 回归 1：同屏 HUD 为 9/17/0 时，旧 UI 文本来源上报 5/560/4256 绝不可进入正式决策，双路对照下视觉主导并记差异。"""
    from types import SimpleNamespace

    from hiro.brain.state import ExamMemory
    from hiro.defaults import exam_state
    from hiro.sim.screen_source import SimScreenExamStateSource

    def fake_read_screen(_img, *, skip_fields: frozenset[str] = frozenset()) -> dict:
        return {
            "remaining_turns": None if "remaining_turns" in skip_fields else 9,
            "hp": None if "hp" in skip_fields else 17,
            "my_score": None if "score" in skip_fields else 0,
            "score": None if "score" in skip_fields else 0,
            "genki": 0,
            "hand": [],
            "drinks": [],
        }

    monkeypatch.setattr(exam_state, "read_screen", fake_read_screen)

    legacy_ui = {
        "snapshotSeq": 30,
        "modalOpen": False,
        "nodes": [
            {"path": "Canvas/Exam/TurnViewRoot/ExamAuditionTurnView/txt/TurnValue", "text": "5", "active": True},
            {"path": "Canvas/Exam/GaugeRoot/Text/StaminaValue", "text": "560", "active": True},
            {
                "path": "Canvas/Exam/ExamAuditionScoreRankingView/Left/ScoreRoot/Score",
                "text": "1000",
                "active": True,
                "rect": [10, 10, 80, 30],
            },
            {
                "path": "Canvas/Exam/ExamAuditionScoreRankingView/Right/ScoreRoot/Score",
                "text": "4256",
                "active": True,
                "rect": [500, 10, 80, 30],
            },
        ],
    }

    # 1. 正式模式（dual_compare=False）：旧 UI 文本来源被拒，整组回退视觉 9/17/0
    src = SimScreenExamStateSource()
    src.begin({"exam": "r2", "direct_provider": lambda _dp: legacy_ui, "session_key": "s-p0", "dual_compare": False})
    f1 = SimpleNamespace(img=None, cards=[], drinks=[], remaining=9, hp=17, genki=0, raw=None)
    src.prepare_frame(f1)
    st1, _ = src.read(f1, ExamMemory(exam="r2"))
    assert st1 is not None
    assert (st1.remaining_turns, st1.hp, st1.score) == (9, 17, 0)
    assert src.last_r2_resolution.source == "vision"
    assert src.last_r2_resolution.fallback_reason == "untrusted_source:legacy_ui_texts"

    # 2. 双路对照模式（HIRO_DMM_R2_DUAL_COMPARE=1）：视觉主导 9/17/0，并记录旧来源 5/560/4256 的差异
    monkeypatch.setenv("HIRO_DMM_R2_DUAL_COMPARE", "1")
    src_dc = SimScreenExamStateSource()
    src_dc.begin({"exam": "r2", "direct_provider": lambda _dp: legacy_ui, "session_key": "s-p0"})
    f2 = SimpleNamespace(img=None, cards=[], drinks=[], remaining=9, hp=17, genki=0, raw=None)
    src_dc.prepare_frame(f2)
    st2, _ = src_dc.read(f2, ExamMemory(exam="r2"))
    assert st2 is not None
    assert (st2.remaining_turns, st2.hp, st2.score) == (9, 17, 0)
    assert src_dc.last_r2_resolution.source == "vision"
    rec = src_dc.last_r2_resolution.compare_record
    assert rec is not None
    assert rec.direct_values == {"remaining_turns": 5, "hp": 560, "score": 4256}
    assert rec.vision_values == {"remaining_turns": 9, "hp": 17, "score": 0}
    assert rec.diffs == {"remaining_turns": (5, 9), "hp": (560, 17), "score": (4256, 0)}


def test_p0_regression_action_with_same_content_and_advancing_snapshot_seq_rejected() -> None:
    """P0 回归 2：动作后收到数值完全相同的旧内容，即使采集序号 snapshotSeq 变大，也绝不采用两次。"""
    obs = HifR2DirectObserver(
        session_key="pid=4242|dir=e:\\game\\gakumas",
        exam_id="hif-finals-r2-001",
        exam_label="r2",
        dual_compare=False,
    )
    vision = {"remaining_turns": 8, "hp": 22, "score": 12000}

    # 第 1 次采用：state_seq=100, snapshot_seq=10
    _, res1 = obs.apply_to_exam_fields(
        vision,
        decision_point=1,
        direct_snapshot=_snap(decision_point=1, snapshot_seq=10, state_seq=100, remaining_turns=9, hp=25, score=10000),
    )
    assert res1.source == "direct"
    obs.mark_action_sent()

    # 动作后：snapshot_seq 涨到 11，但 state_seq 仍为 100 且内容相同 -> 必须拒绝
    merged2, res2 = obs.apply_to_exam_fields(
        vision,
        decision_point=2,
        direct_snapshot=_snap(decision_point=2, snapshot_seq=11, state_seq=100, remaining_turns=9, hp=25, score=10000),
    )
    assert res2.source == "vision"
    assert res2.fallback_reason == "stale_snapshot_after_action"
    assert (merged2["remaining_turns"], merged2["hp"], merged2["score"]) == (8, 22, 12000)

    # 即使 snapshot_seq 再涨到 12，只要 state_seq 仍未推进，仍旧拒绝
    merged3, res3 = obs.apply_to_exam_fields(
        vision,
        decision_point=3,
        direct_snapshot=_snap(decision_point=3, snapshot_seq=12, state_seq=100, remaining_turns=9, hp=25, score=10000),
    )
    assert res3.source == "vision"
    assert res3.fallback_reason == "stale_snapshot_after_action"
    assert (merged3["remaining_turns"], merged3["hp"], merged3["score"]) == (8, 22, 12000)


def test_p0_legitimate_turn_5_and_score_0_accepted_from_trusted_runtime_model() -> None:
    """覆盖真正的 5 回合、真正的 0 分等合法值（来自可信 runtime_model）。"""
    obs = HifR2DirectObserver(
        session_key="pid=4242|dir=e:\\game\\gakumas",
        exam_id="hif-finals-r2-001",
        exam_label="r2",
        dual_compare=False,
    )
    vision = {"remaining_turns": 6, "hp": 20, "score": 100}
    merged, res = obs.apply_to_exam_fields(
        vision,
        decision_point=1,
        direct_snapshot=_snap(decision_point=1, snapshot_seq=5, state_seq=1, remaining_turns=5, hp=17, score=0),
    )
    assert res.source == "direct"
    assert res.fallback_reason is None
    assert (merged["remaining_turns"], merged["hp"], merged["score"]) == (5, 17, 0)


def test_p0_legacy_capability_without_r2_exam_direct_falls_back_to_vision(monkeypatch: pytest.MonkeyPatch) -> None:
    """只声明旧能力（缺少 r2_exam_direct）的设备在正式路径走现有视觉流程。"""
    from types import SimpleNamespace

    from hiro.brain.state import ExamMemory
    from hiro.defaults import exam_state
    from hiro.sim.screen_source import SimScreenExamStateSource

    def fake_read_screen(_img, *, skip_fields: frozenset[str] = frozenset()) -> dict:
        return {
            "remaining_turns": None if "remaining_turns" in skip_fields else 11,
            "hp": None if "hp" in skip_fields else 26,
            "my_score": None if "score" in skip_fields else 500,
            "score": None if "score" in skip_fields else 500,
            "genki": 5,
            "hand": [],
            "drinks": [],
        }

    monkeypatch.setattr(exam_state, "read_screen", fake_read_screen)

    class _LegacyCapDevice:
        session_key = "pid=777|dir=e:/game/gakumas"
        _capabilities: ClassVar[set[str]] = {"present_capture", "unity_ui_snapshot", "ui_snapshot_seq"}

        def ui_snapshot(self, include_buttons: bool = False, timeout_ms: int = 2000) -> dict:
            return {
                "snapshotSeq": 99,
                "examState": {
                    "available": True,
                    "sourceKind": "runtime_model",
                    "stateSeq": 1,
                    "remainingTurns": 5,
                    "hp": 560,
                    "score": 4256,
                },
            }

    src = SimScreenExamStateSource()
    src.begin(
        {
            "exam": "r2",
            "direct_provider": _LegacyCapDevice(),
            "session_key": _LegacyCapDevice.session_key,
            "dual_compare": False,
        }
    )
    f = SimpleNamespace(img=None, cards=[], drinks=[], remaining=11, hp=26, genki=5, raw=None)
    src.prepare_frame(f)
    st, _ = src.read(f, ExamMemory(exam="r2"))
    assert st is not None
    assert (st.remaining_turns, st.hp, st.score) == (11, 26, 500)
    assert src.last_r2_resolution.source == "vision"
    assert src.last_r2_resolution.fallback_reason == "untrusted_source:missing_r2_capability"


def test_unstable_initial_snapshot_does_not_lock_out_future_direct_after_action() -> None:
    """首次快照因 unstable 被拒后，视觉出牌调用 mark_action_sent() 不得锁死后续健康的直读恢复。"""
    obs = HifR2DirectObserver(
        session_key="pid=4242|dir=e:\\game\\gakumas",
        exam_id="hif-finals-r2-001",
        exam_label="r2",
        dual_compare=False,
    )
    vision = {"remaining_turns": 9, "hp": 25, "score": 1000}

    # 1. 首帧不稳定 -> 回退视觉，未提交过任何 state_seq
    _, r1 = obs.apply_to_exam_fields(
        vision,
        decision_point=1,
        direct_snapshot=_snap(decision_point=1, state_seq=1, stable=False),
    )
    assert r1.source == "vision"
    assert r1.fallback_reason == "snapshot_unstable"

    # 2. 视觉出牌后调用 mark_action_sent()
    obs.mark_action_sent()

    # 3. 下一帧恢复稳定 -> 应立即切回 direct，而不是被误判为 stale_snapshot_after_action
    merged2, r2 = obs.apply_to_exam_fields(
        vision,
        decision_point=2,
        direct_snapshot=_snap(decision_point=2, state_seq=2, remaining_turns=8, hp=22, score=3500, stable=True),
    )
    assert r2.source == "direct"
    assert (merged2["remaining_turns"], merged2["hp"], merged2["score"]) == (8, 22, 3500)


def test_t1_explicit_exam_state_conditions_and_sim_conservative_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """T1：显式校验考试实例、稳定性、动作反映、遮挡、有效 stateSeq、缺字段，且视觉也不足时 SimScreenExamStateSource 不推进记账/模拟。"""
    from types import SimpleNamespace

    from hiro.brain.state import ExamMemory
    from hiro.defaults import exam_state
    from hiro.devices.exam_direct import extract_r2_snapshot_from_ui
    from hiro.sim.screen_source import SimScreenExamStateSource

    def _base_es(**over):
        d = {
            "available": True,
            "sourceKind": "runtime_model",
            "examInstanceId": "exam-0x1000",
            "stateSeq": 1,
            "remainingTurns": 9,
            "hp": 28,
            "score": 1000,
            "stable": True,
            "occluded": False,
            "actionReflected": True,
        }
        d.update(over)
        return d

    # 1. 缺显式字段或无效值均拒收
    cases = [
        ("missing_exam_instance_id", {"examInstanceId": ""}),
        ("missing_or_invalid_stable", {"stable": None}),
        ("missing_or_invalid_occluded", {"occluded": None}),
        ("popup_occluded", {"occluded": True}),
        ("missing_or_invalid_action_reflected", {"actionReflected": None}),
        ("action_not_reflected", {"actionReflected": False}),
        ("invalid_state_seq", {"stateSeq": 0}),
        ("missing_state_seq", {"stateSeq": None}),
        ("missing_or_invalid_field:remaining_turns", {"remainingTurns": None}),
        ("missing_or_invalid_field:hp", {"hp": None}),
        ("missing_or_invalid_field:score", {"score": None}),
    ]
    for expected_reason, over in cases:
        obs = HifR2DirectObserver(session_key="s-t1", exam_id="r2:t1", exam_label="r2", dual_compare=False)
        raw_ui = {"snapshotSeq": 5, "examState": _base_es(**over)}
        snap = extract_r2_snapshot_from_ui(raw_ui, session_key="s-t1", exam_id="r2:t1", decision_point=1)
        merged, res = obs.apply_to_exam_fields(
            {"remaining_turns": 7, "hp": 20, "score": 500},
            decision_point=1,
            direct_snapshot=snap,
        )
        assert res.source == "vision", over
        assert res.fallback_reason == expected_reason, (over, res.fallback_reason)
        assert (merged["remaining_turns"], merged["hp"], merged["score"]) == (7, 20, 500)

    # 2. 错场次（examInstanceId 切换）拒收
    obs_inst = HifR2DirectObserver(session_key="s-t1", exam_id="r2:t1", exam_label="r2", dual_compare=False)
    s1 = extract_r2_snapshot_from_ui(
        {"snapshotSeq": 1, "examState": _base_es(examInstanceId="exam-A", stateSeq=1)},
        session_key="s-t1",
        exam_id="r2:t1",
        decision_point=1,
    )
    s2 = extract_r2_snapshot_from_ui(
        {"snapshotSeq": 2, "examState": _base_es(examInstanceId="exam-B", stateSeq=2)},
        session_key="s-t1",
        exam_id="r2:t1",
        decision_point=2,
    )
    assert (
        obs_inst.apply_to_exam_fields(
            {"remaining_turns": 9, "hp": 28, "score": 1000}, decision_point=1, direct_snapshot=s1
        )[1].source
        == "direct"
    )
    res_wrong = obs_inst.apply_to_exam_fields(
        {"remaining_turns": 9, "hp": 28, "score": 1000}, decision_point=2, direct_snapshot=s2
    )[1]
    assert res_wrong.source == "stop" and res_wrong.fallback_reason == "exam_instance_mismatch"

    # 3. 沿真实 SimScreenExamStateSource：直读被拒且视觉也缺字段时返回 None，不推进 ExamMemory 与模拟器
    monkeypatch.setattr(
        exam_state,
        "read_screen",
        lambda _img, *, skip_fields=frozenset(): {
            "remaining_turns": None,
            "hp": None,
            "my_score": None,
            "score": None,
            "genki": 0,
            "hand": [],
            "drinks": [],
        },
    )
    src = SimScreenExamStateSource()
    src.begin(
        {
            "exam": "r2",
            "direct_provider": lambda _dp: {"snapshotSeq": 10, "examState": _base_es(score=None)},
            "session_key": "s-t1",
            "dual_compare": False,
        }
    )
    mem = ExamMemory(exam="r2")
    mem.last_remaining = 9
    f = SimpleNamespace(img=None, cards=[], drinks=[], remaining=None, hp=None, genki=0, raw=None)
    src.prepare_frame(f)
    st, why = src.read(f, mem)
    assert st is None
    assert why.startswith("r2_vision_incomplete:")
    assert mem.last_remaining == 9
    assert src.tracker is None and src.game is None
    assert src.stats == {"tracked": 0, "rebuilt": 0, "lost": 0}


def test_t1_dmm_r2_wrapper_rejects_incomplete_vision_before_memory_or_sim_advance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T1：备用 DmmR2ExamStateSource 在视觉缺 score 时必须在调用 inner.read 之前拒收，不推进记忆与模拟，且健康读数只记账一次。"""
    from types import SimpleNamespace

    from hiro.brain.state import ExamMemory
    from hiro.defaults import exam_state
    from hiro.devices.exam_direct import DmmR2ExamStateSource, HifR2DirectObserver

    inner_reads = [0]
    observe_turns: list[int | None] = []

    class _InnerSimSource:
        def begin(self, _ctx):
            pass

        def confidence(self):
            return "screen"

        def executed(self, _a, _r):
            pass

        def previews(self, _s):
            return None

        def end(self, _r):
            pass

        def read(self, frame, memory):
            inner_reads[0] += 1
            raw = getattr(frame, "raw", None) or {}
            rem = raw.get("remaining_turns", getattr(frame, "remaining", None))
            hp = raw.get("hp", getattr(frame, "hp", None))
            score = raw.get("score", raw.get("my_score", getattr(frame, "score", None)))
            memory.observe_turn(rem)
            observe_turns.append(rem)
            return SimpleNamespace(remaining_turns=rem, hp=hp, score=score), "screen"

    obs = HifR2DirectObserver(session_key="s-wrap", exam_id="r2:wrap", exam_label="r2", dual_compare=False)
    snapshots = [
        # dp=1: 直读被拒（score=None）且视觉缺 score -> 不得调用 inner.read，不得推进记忆
        _snap(session_key="s-wrap", exam_id="r2:wrap", decision_point=1, snapshot_seq=1, state_seq=1, score=None),
        # dp=2: 下一帧视觉齐全 -> 正常回退视觉且只记账一次
        _snap(session_key="s-wrap", exam_id="r2:wrap", decision_point=2, snapshot_seq=2, state_seq=2, score=None),
        # dp=3: 直读恢复 -> 正常切回 direct 且只记账一次
        _snap(
            session_key="s-wrap",
            exam_id="r2:wrap",
            decision_point=3,
            snapshot_seq=3,
            state_seq=3,
            remaining_turns=7,
            hp=24,
            score=4200,
        ),
    ]
    src = DmmR2ExamStateSource(
        _InnerSimSource(),
        observer=obs,
        fetch_snapshot=lambda dp: snapshots[dp - 1],
    )
    src.begin({"exam": "r2"})
    mem = ExamMemory(exam="r2")
    mem.last_remaining = 9

    # 1. 直读缺 score + 视觉缺 score -> 拒收，memory.last_remaining 仍为 9，inner.read 次数为 0
    f1 = SimpleNamespace(
        img=None,
        cards=[],
        drinks=[],
        remaining=8,
        hp=26,
        score=None,
        raw={"remaining_turns": 8, "hp": 26, "score": None, "my_score": None},
    )
    src.prepare_frame(f1)
    st1, why1 = src.read(f1, mem)
    assert st1 is None
    assert why1 == "r2_vision_incomplete:score"
    assert inner_reads[0] == 0
    assert mem.last_remaining == 9
    assert observe_turns == []

    # 2. 下一帧视觉齐全 -> 正常恢复并仅调用 inner.read 一次
    f2 = SimpleNamespace(
        img=None,
        cards=[],
        drinks=[],
        remaining=8,
        hp=26,
        score=1200,
        raw={"remaining_turns": 8, "hp": 26, "score": 1200, "my_score": 1200},
    )
    src.prepare_frame(f2)
    st2, why2 = src.read(f2, mem)
    assert st2 is not None
    assert why2 == "screen"
    assert (st2.remaining_turns, st2.hp, st2.score) == (8, 26, 1200)
    assert inner_reads[0] == 1
    assert mem.last_remaining == 8
    assert observe_turns == [8]

    # 3. 直读恢复 -> 仅调用 inner.read 一次
    f3 = SimpleNamespace(img=None, cards=[], drinks=[], remaining=None, hp=None, score=None, raw=None)
    src.prepare_frame(f3)
    st3, why3 = src.read(f3, mem)
    assert st3 is not None
    assert why3 == "dmm_r2_direct"
    assert (st3.remaining_turns, st3.hp, st3.score) == (7, 24, 4200)
    assert inner_reads[0] == 2
    assert mem.last_remaining == 7
    assert observe_turns == [8, 7]

    # 避免未使用警告
    assert exam_state is not None


def test_t1_unstable_snapshot_does_not_consume_fault_injection(monkeypatch: pytest.MonkeyPatch) -> None:
    """T1：HIRO_DMM_R2_FAULT_INJECT_DP=2:score 下，不稳定快照不得抢先消耗注入，稳定决策点仅缺 score 并在下一帧切回。"""
    from types import SimpleNamespace

    from hiro.brain.state import ExamMemory
    from hiro.defaults import exam_state
    from hiro.devices.exam_direct import DmmR2ExamStateSource, HifR2DirectObserver
    from hiro.sim.screen_source import SimScreenExamStateSource

    def fake_read_screen(_img, *, skip_fields: frozenset[str] = frozenset()) -> dict:
        return {
            "remaining_turns": None if "remaining_turns" in skip_fields else 8,
            "hp": None if "hp" in skip_fields else 25,
            "my_score": None if "score" in skip_fields else 1500,
            "score": None if "score" in skip_fields else 1500,
            "genki": 5,
            "hand": [],
            "drinks": [],
        }

    monkeypatch.setattr(exam_state, "read_screen", fake_read_screen)
    monkeypatch.setenv("HIRO_DMM_R2_FAULT_INJECT_DP", "2:score")

    def make_ui(dp: int, *, stable: bool = True) -> dict:
        return {
            "snapshotSeq": 10 + dp,
            "modalOpen": False,
            "examState": {
                "available": True,
                "sourceKind": "runtime_model",
                "examInstanceId": "inst-inj",
                "stateSeq": 10 + dp,
                "remainingTurns": 10 - dp,
                "hp": 30,
                "score": 1000 * dp,
                "stable": stable,
                "occluded": False,
                "actionReflected": True,
            },
        }

    # 1. 默认 SimScreenExamStateSource：dp=2 首帧 unstable，重查/下一帧稳定时才消耗注入
    seq_sim = iter(
        [make_ui(1, stable=True), make_ui(2, stable=False), make_ui(2, stable=True), make_ui(3, stable=True)]
    )
    src = SimScreenExamStateSource()
    src.begin(
        {"exam": "r2", "direct_provider": lambda _dp: next(seq_sim), "session_key": "s-inj", "dual_compare": False}
    )
    mem = ExamMemory(exam="r2")

    f1 = SimpleNamespace(img=None, cards=[], drinks=[], remaining=None, hp=None, genki=5, raw=None)
    src.prepare_frame(f1)
    st1, _ = src.read(f1, mem)
    assert src.last_r2_resolution.source == "direct"
    assert (st1.remaining_turns, st1.hp, st1.score) == (9, 30, 1000)

    monkeypatch.setattr("time.sleep", lambda _s: None)
    f2 = SimpleNamespace(img=None, cards=[], drinks=[], remaining=8, hp=25, genki=5, raw=None)
    src.prepare_frame(f2)
    st2, _ = src.read(f2, mem)
    assert src.last_r2_resolution.source == "vision"
    assert src.last_r2_resolution.fallback_reason == "missing_or_invalid_field:score"
    assert (st2.remaining_turns, st2.hp, st2.score) == (8, 25, 1500)

    f3 = SimpleNamespace(img=None, cards=[], drinks=[], remaining=None, hp=None, genki=5, raw=None)
    src.prepare_frame(f3)
    st3, _ = src.read(f3, mem)
    assert src.last_r2_resolution.source == "direct"
    assert (st3.remaining_turns, st3.hp, st3.score) == (7, 30, 3000)

    # 2. 备用 DmmR2ExamStateSource：dp=2 为 unstable（不消耗注入），dp=3 稳定时才消耗注入，dp=4 自动恢复
    snaps_wrap = [
        _snap(
            session_key="s-inj",
            exam_id="r2:inj",
            decision_point=1,
            snapshot_seq=1,
            state_seq=1,
            remaining_turns=9,
            hp=30,
            score=1000,
            stable=True,
        ),
        _snap(
            session_key="s-inj",
            exam_id="r2:inj",
            decision_point=2,
            snapshot_seq=2,
            state_seq=2,
            remaining_turns=8,
            hp=30,
            score=2000,
            stable=False,
        ),
        _snap(
            session_key="s-inj",
            exam_id="r2:inj",
            decision_point=3,
            snapshot_seq=3,
            state_seq=3,
            remaining_turns=7,
            hp=30,
            score=3000,
            stable=True,
        ),
        _snap(
            session_key="s-inj",
            exam_id="r2:inj",
            decision_point=4,
            snapshot_seq=4,
            state_seq=4,
            remaining_turns=6,
            hp=30,
            score=4000,
            stable=True,
        ),
    ]
    obs = HifR2DirectObserver(session_key="s-inj", exam_id="r2:inj", exam_label="r2", dual_compare=False)
    wrap = DmmR2ExamStateSource(
        SimpleNamespace(
            begin=lambda _c: None,
            confidence=lambda: "screen",
            executed=lambda _a, _r: None,
            previews=lambda _s: None,
            end=lambda _r: None,
            read=lambda f, _m: (
                SimpleNamespace(remaining_turns=f.remaining, hp=f.hp, score=getattr(f, "score", 1500)),
                "screen",
            ),
        ),
        observer=obs,
        fetch_snapshot=lambda dp: snaps_wrap[dp - 1],
    )
    wrap.begin({"exam": "r2"})
    mem2 = ExamMemory(exam="r2")

    wf1 = SimpleNamespace(img=None, cards=[], drinks=[], remaining=None, hp=None, score=None, raw=None)
    wrap.prepare_frame(wf1)
    assert wrap.read(wf1, mem2)[1] == "dmm_r2_direct"

    wf2 = SimpleNamespace(
        img=None,
        cards=[],
        drinks=[],
        remaining=8,
        hp=25,
        score=1500,
        raw={"remaining_turns": 8, "hp": 25, "score": 1500},
    )
    wrap.prepare_frame(wf2)
    wrap.read(wf2, mem2)
    assert wrap.last_resolution.source == "vision"
    assert wrap.last_resolution.fallback_reason == "snapshot_unstable"
    assert wrap._fault_injected is False  # 不稳定快照不得消耗注入

    wf3 = SimpleNamespace(
        img=None,
        cards=[],
        drinks=[],
        remaining=7,
        hp=25,
        score=1500,
        raw={"remaining_turns": 7, "hp": 25, "score": 1500},
    )
    wrap.prepare_frame(wf3)
    wrap.read(wf3, mem2)
    assert wrap.last_resolution.source == "vision"
    assert wrap.last_resolution.fallback_reason == "missing_or_invalid_field:score"
    assert wrap._fault_injected is True

    wf4 = SimpleNamespace(img=None, cards=[], drinks=[], remaining=None, hp=None, score=None, raw=None)
    wrap.prepare_frame(wf4)
    st4, why4 = wrap.read(wf4, mem2)
    assert why4 == "dmm_r2_direct"
    assert (st4.remaining_turns, st4.hp, st4.score) == (6, 30, 4000)


def test_t6_report_summarizes_r2_direct_and_fallback_reasons() -> None:
    """T6：运行报告从 steps.notes 汇总 R2 直读/视觉回退次数与原因分布，无 R2 记录时保持向后兼容。"""
    from types import SimpleNamespace

    from hiro.loop.report import markdown, r2_direct_summary, summarize

    def _step(notes: list[str], *, page: str = "HIF_EXAM"):
        return SimpleNamespace(
            notes=notes,
            decision=None,
            timings_ms={},
            execution=None,
            observation=None,
            state=SimpleNamespace(
                page=SimpleNamespace(name=page),
                exam_session=SimpleNamespace(label="r2", turn=1),
                exam=None,
            ),
        )

    assert r2_direct_summary([_step(["other"])]) is None

    steps = [
        _step(["H.I.F R2 数值来源=direct（seq=5，turns=12、hp=35、score=0）"]),
        _step(
            [
                "H.I.F R2 数值来源=vision（回退原因=missing_or_invalid_field:score，turns=12、hp=35、score=0）",
                "H.I.F R2 数值来源=direct（seq=9，turns=12、hp=35、score=0）",
            ]
        ),
        _step(["H.I.F R2 数值来源=vision（回退原因=snapshot_unstable，turns=11、hp=35、score=0）"]),
    ]
    out = summarize(steps, {})
    assert out["r2_direct"] == {
        "direct": 2,
        "vision": 2,
        "fallback_reasons": {"missing_or_invalid_field:score": 1, "snapshot_unstable": 1},
    }
    md = markdown(out)
    assert "R2 直读：direct 2 次，vision 回退 2 次" in md
    assert "missing_or_invalid_field:score" in md


def test_r2_fault_inject_once_per_run_across_retry_and_resume(monkeypatch, tmp_path) -> None:
    """T3：受控缺分注入在同局再挑战与进程续跑时只触发一次，换新 run_id 独立触发，关闭注入不写状态文件。"""
    from types import SimpleNamespace

    from hiro.devices.exam_direct import (
        DmmR2ExamStateSource,
        HifR2DirectObserver,
        is_r2_fault_consumed,
        maybe_inject_r2_fault,
    )

    state_file = tmp_path / "r2-fault-state.json"
    monkeypatch.setenv("HIRO_DMM_R2_FAULT_STATE_FILE", str(state_file))

    # 1. 默认关闭注入：不写状态文件
    monkeypatch.delenv("HIRO_DMM_R2_FAULT_INJECT_DP", raising=False)
    monkeypatch.setenv("HIRO_DMM_R2_FAULT_RUN_ID", "run-off")
    s0, inj0 = maybe_inject_r2_fault(_snap(decision_point=3), decision_point=3, already_injected=False)
    assert inj0 is False and s0.score == 54320
    assert not state_file.exists()

    # 2. 开启注入 2:score，固定 run_id="run-1"
    monkeypatch.setenv("HIRO_DMM_R2_FAULT_INJECT_DP", "2:score")
    monkeypatch.setenv("HIRO_DMM_R2_FAULT_RUN_ID", "run-1")

    class _Inner:
        def begin(self, _ctx):
            pass

        def read(self, frame, _mem):
            raw = getattr(frame, "raw", None) or {}
            return SimpleNamespace(
                remaining_turns=raw.get("remaining_turns"),
                hp=raw.get("hp"),
                score=raw.get("score"),
            ), "inner"

        def confidence(self):
            return "sim"

        def executed(self, _a, _r):
            pass

        def previews(self, _s):
            return None

        def end(self, _r):
            pass

    notes: list[str] = []
    sess = SimpleNamespace(note=notes.append)
    snaps = iter(
        [
            _snap(exam_id="r2:1", decision_point=1, snapshot_seq=1, state_seq=1, remaining_turns=12, hp=30, score=100),
            _snap(
                exam_id="r2:1",
                decision_point=2,
                snapshot_seq=2,
                state_seq=2,
                remaining_turns=11,
                hp=28,
                score=200,
                stable=False,
            ),
            _snap(exam_id="r2:1", decision_point=3, snapshot_seq=3, state_seq=3, remaining_turns=10, hp=28, score=300),
            _snap(exam_id="r2:1", decision_point=4, snapshot_seq=4, state_seq=4, remaining_turns=9, hp=27, score=400),
        ]
    )

    def _fetch(_dp):
        return next(snaps)

    def _vision(frame):
        return dict(frame.raw)

    obs1 = HifR2DirectObserver(
        session_key="pid=4242|dir=e:\\game\\gakumas", exam_id="r2:1", exam_label="r2", dual_compare=False
    )
    wrap1 = DmmR2ExamStateSource(_Inner(), observer=obs1, fetch_snapshot=_fetch, vision_triple_reader=_vision)
    wrap1.begin({"session": sess, "rec": None})
    mem = SimpleNamespace(last_remaining=None)

    # dp=1: 未到序号，正常直读
    f1 = SimpleNamespace(raw={"remaining_turns": 12, "hp": 30, "score": 100})
    wrap1.prepare_frame(f1)
    st1, why1 = wrap1.read(f1, mem)
    assert why1 == "dmm_r2_direct" and st1.score == 100

    # dp=2: 不稳定快照不消耗注入
    f2 = SimpleNamespace(raw={"remaining_turns": 11, "hp": 28, "score": 200})
    wrap1.prepare_frame(f2)
    wrap1.read(f2, mem)
    assert wrap1.last_resolution.fallback_reason == "snapshot_unstable"
    assert not is_r2_fault_consumed(run_id="run-1")

    # dp=3: 健康帧，触发唯一一次注入，仅移除 score -> 整组回退 vision
    f3 = SimpleNamespace(raw={"remaining_turns": 10, "hp": 28, "score": 300})
    wrap1.prepare_frame(f3)
    wrap1.read(f3, mem)
    assert wrap1.last_resolution.source == "vision"
    assert wrap1.last_resolution.fallback_reason == "missing_or_invalid_field:score"
    assert is_r2_fault_consumed(run_id="run-1")

    # dp=4: 下一健康帧切回直读
    f4 = SimpleNamespace(raw={"remaining_turns": 9, "hp": 27, "score": 400})
    wrap1.prepare_frame(f4)
    st4, why4 = wrap1.read(f4, mem)
    assert why4 == "dmm_r2_direct" and st4.score == 400

    # 3. 同局再挑战（同 session 重建来源）-> 不得重复注入
    snaps_retry = iter(
        [_snap(exam_id="r2:1b", decision_point=1, snapshot_seq=10, state_seq=10, remaining_turns=12, hp=30, score=500)]
    )
    obs_retry = HifR2DirectObserver(
        session_key="pid=4242|dir=e:\\game\\gakumas", exam_id="r2:1b", exam_label="r2", dual_compare=False
    )
    wrap_retry = DmmR2ExamStateSource(
        _Inner(), observer=obs_retry, fetch_snapshot=lambda _dp: next(snaps_retry), vision_triple_reader=_vision
    )
    wrap_retry.begin({"session": sess, "rec": None})
    fr = SimpleNamespace(raw={"remaining_turns": 12, "hp": 30, "score": 500})
    wrap_retry.prepare_frame(fr)
    str_, whyr = wrap_retry.read(fr, mem)
    assert whyr == "dmm_r2_direct" and str_.score == 500

    # 4. 模拟进程续跑（新 session、新来源实例、相同 run_id="run-1"）-> 不得重复注入
    snaps_resume = iter(
        [_snap(exam_id="r2:2", decision_point=1, snapshot_seq=20, state_seq=20, remaining_turns=8, hp=25, score=600)]
    )
    obs2 = HifR2DirectObserver(
        session_key="pid=4242|dir=e:\\game\\gakumas", exam_id="r2:2", exam_label="r2", dual_compare=False
    )
    wrap2 = DmmR2ExamStateSource(
        _Inner(), observer=obs2, fetch_snapshot=lambda _dp: next(snaps_resume), vision_triple_reader=_vision
    )
    wrap2.begin({"session": SimpleNamespace(note=notes.append), "rec": None})
    fres = SimpleNamespace(raw={"remaining_turns": 8, "hp": 25, "score": 600})
    wrap2.prepare_frame(fres)
    stres, whyres = wrap2.read(fres, mem)
    assert whyres == "dmm_r2_direct" and stres.score == 600

    # 5. 独立新局（run_id="run-2"）-> 正常独立触发一次
    monkeypatch.setenv("HIRO_DMM_R2_FAULT_RUN_ID", "run-2")
    snaps_new = iter(
        [
            _snap(
                exam_id="r2:3", decision_point=1, snapshot_seq=30, state_seq=30, remaining_turns=12, hp=30, score=700
            ),
            _snap(
                exam_id="r2:3", decision_point=2, snapshot_seq=31, state_seq=31, remaining_turns=11, hp=29, score=800
            ),
        ]
    )
    obs3 = HifR2DirectObserver(
        session_key="pid=4242|dir=e:\\game\\gakumas", exam_id="r2:3", exam_label="r2", dual_compare=False
    )
    wrap3 = DmmR2ExamStateSource(
        _Inner(), observer=obs3, fetch_snapshot=lambda _dp: next(snaps_new), vision_triple_reader=_vision
    )
    wrap3.begin({"session": SimpleNamespace(note=notes.append), "rec": None})
    fn1 = SimpleNamespace(raw={"remaining_turns": 12, "hp": 30, "score": 700})
    wrap3.prepare_frame(fn1)
    assert wrap3.read(fn1, mem)[1] == "dmm_r2_direct"
    fn2 = SimpleNamespace(raw={"remaining_turns": 11, "hp": 29, "score": 800})
    wrap3.prepare_frame(fn2)
    wrap3.read(fn2, mem)
    assert wrap3.last_resolution.source == "vision"
    assert wrap3.last_resolution.fallback_reason == "missing_or_invalid_field:score"
    assert is_r2_fault_consumed(run_id="run-2")


def test_run_hif_persists_and_resumes_r2_fault_run_id_without_manual_env(monkeypatch, tmp_path) -> None:
    """T4：正常 new/resume 入口持久化并续用同一局 R2 注入身份，独立进程续跑（不设 HIRO_DMM_R2_FAULT_RUN_ID）不重复注入。"""
    import json

    from hiro.devices.exam_direct import maybe_inject_r2_fault
    from hiro.run_hif import find_prev_run_meta, resolve_r2_fault_run_id, resume_trace_name

    state_file = tmp_path / "r2-fault-state.json"
    traces_root = tmp_path / "traces"
    monkeypatch.setenv("HIRO_DMM_R2_FAULT_STATE_FILE", str(state_file))

    # 1. 未开启注入时返回 None，不生成身份
    monkeypatch.delenv("HIRO_DMM_R2_FAULT_INJECT_DP", raising=False)
    monkeypatch.delenv("HIRO_DMM_R2_FAULT_RUN_ID", raising=False)
    assert resolve_r2_fault_run_id("new", "main", "maindmm-1") is None

    # 2. 正常 new 入口未手动指定 HIRO_DMM_R2_FAULT_RUN_ID 时，自动生成并写入 run.json
    monkeypatch.setenv("HIRO_DMM_R2_FAULT_INJECT_DP", "2:score")
    rid_new = resolve_r2_fault_run_id("new", "main", "maindmm-1")
    assert rid_new is not None and rid_new.startswith("trace-maindmm-1-")
    (traces_root / "maindmm-1").mkdir(parents=True)
    (traces_root / "maindmm-1" / "run.json").write_text(
        json.dumps({"mode": "main", "idol": "i_card-1", "started": 100.0, "r2_fault_run_id": rid_new}),
        encoding="utf-8",
    )

    # 模拟第一局在第 2 决策点健康帧触发 1 次注入
    monkeypatch.setenv("HIRO_DMM_R2_FAULT_RUN_ID", rid_new)
    s_dp2, inj = maybe_inject_r2_fault(
        _snap(decision_point=2, snapshot_seq=101), decision_point=2, already_injected=False
    )
    assert inj is True and s_dp2 is not None and s_dp2.score is None

    # 3. 模拟独立进程正常 resume（清空 HIRO_DMM_R2_FAULT_RUN_ID），分别验证不带 --trace 与带 --trace <base>-r1
    monkeypatch.delenv("HIRO_DMM_R2_FAULT_RUN_ID", raising=False)
    prev_auto = find_prev_run_meta("main", None, root=traces_root)
    next_trace = resume_trace_name(prev_auto["trace"], root=traces_root)
    assert next_trace == "maindmm-1-r1"
    rid_resume_auto = resolve_r2_fault_run_id("resume", "main", next_trace, prev_meta=prev_auto)
    assert rid_resume_auto == rid_new

    prev_explicit = find_prev_run_meta("main", "maindmm-1-r1", root=traces_root)
    rid_resume_explicit = resolve_r2_fault_run_id("resume", "main", "maindmm-1-r1", prev_meta=prev_explicit)
    assert rid_resume_explicit == rid_new

    # 在续跑进程第一个达到目标序号（dp=2）的健康决策点，不得重复注入
    monkeypatch.setenv("HIRO_DMM_R2_FAULT_RUN_ID", rid_resume_auto)
    s_res, inj_res = maybe_inject_r2_fault(
        _snap(decision_point=2, snapshot_seq=202), decision_point=2, already_injected=False
    )
    assert inj_res is True and s_res is not None and s_res.score == 54320

    # 4. 验证通过 play_game.py 生成的 play-... 身份写入 run.json 后，独立 resume 也能接回
    monkeypatch.delenv("HIRO_DMM_R2_FAULT_RUN_ID", raising=False)
    (traces_root / "maindmm-play").mkdir(parents=True)
    (traces_root / "maindmm-play" / "run.json").write_text(
        json.dumps({"mode": "main", "idol": "i_card-1", "started": 200.0, "r2_fault_run_id": "play-live-999"}),
        encoding="utf-8",
    )
    prev_play = find_prev_run_meta("main", "maindmm-play-r1", root=traces_root)
    assert resolve_r2_fault_run_id("resume", "main", "maindmm-play-r1", prev_meta=prev_play) == "play-live-999"

    # 5. 新开一局（含同名 trace）获得独立身份，不与上一局互相污染
    rid_other = resolve_r2_fault_run_id("new", "main", "maindmm-2")
    assert rid_other is not None and rid_other.startswith("trace-maindmm-2-") and rid_other != rid_new
    rid_same = resolve_r2_fault_run_id("new", "main", "maindmm-1")
    assert rid_same is not None and rid_same.startswith("trace-maindmm-1-") and rid_same != rid_new
    monkeypatch.setenv("HIRO_DMM_R2_FAULT_RUN_ID", rid_other)
    s_other, inj_other = maybe_inject_r2_fault(
        _snap(decision_point=2, snapshot_seq=301), decision_point=2, already_injected=False
    )
    assert inj_other is True and s_other is not None and s_other.score is None


def test_run_hif_main_same_trace_new_gets_fresh_r2_fault_run_id_and_resumes(monkeypatch, tmp_path) -> None:
    """T1 端到端：经 run_hif.main() 跑 new -> resume -> 同名 new -> 续跑新局，同名新开局分配独立 R2 身份并解析 segments。"""
    import json
    import sys
    from types import SimpleNamespace

    from hiro import formation_env, run_hif
    from hiro.brain import guides
    from hiro.brain.state import ExamMemory
    from hiro.contracts import trace as trace_mod
    from hiro.defaults import exam_state
    from hiro.devices.exam_direct import is_r2_fault_consumed
    from hiro.loop import manifest as manifest_mod
    from hiro.loop import pause_flag
    from hiro.runtime import play as play_mod
    from hiro.sim.screen_source import SimScreenExamStateSource

    import numpy as np

    traces_root = tmp_path / "traces"
    state_file = tmp_path / "r2-fault-state.json"
    monkeypatch.setenv("HIRO_DEVICE", "dmm")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(trace_mod, "TRACES", traces_root)
    monkeypatch.setattr(guides, "refresh_if_stale", lambda: None)
    monkeypatch.setattr(formation_env, "apply_formation_plan", lambda _idol: None)
    monkeypatch.setattr(manifest_mod, "collect", lambda: SimpleNamespace(problems=[], to_dict=dict))
    monkeypatch.setattr(pause_flag, "wait_until_recording", lambda: None)
    monkeypatch.setattr(run_hif, "_write_report", lambda _trace, _name: None)
    monkeypatch.setenv("HIRO_DMM_R2_FAULT_STATE_FILE", str(state_file))
    monkeypatch.setenv("HIRO_OFFLINE", "1")

    def fake_read_screen(_img, *, skip_fields: frozenset[str] = frozenset()) -> dict:
        return {
            "remaining_turns": None if "remaining_turns" in skip_fields else 18,
            "hp": None if "hp" in skip_fields else 77,
            "my_score": None if "score" in skip_fields else 1555,
            "score": None if "score" in skip_fields else 1555,
            "genki": 10,
            "hand": [],
            "drinks": [],
        }

    monkeypatch.setattr(exam_state, "read_screen", fake_read_screen)

    run_records: list[dict] = []

    def _run_sim(args, session):
        # 模拟一局内 R2 决策序列（dp=1 不稳定不消耗；dp=2 健康命中注入；dp=3 健康恢复直读）及同局再挑战
        seq_base = len(run_records) * 100
        snapshots = [
            {
                "snapshotSeq": seq_base + 1,
                "modalOpen": False,
                "examState": {
                    "available": True,
                    "sourceKind": "runtime_model",
                    "examInstanceId": f"inst-{len(run_records)}",
                    "stateSeq": seq_base + 1,
                    "remainingTurns": 12,
                    "hp": 35,
                    "score": 1000,
                    "stable": False,
                    "occluded": False,
                    "actionReflected": True,
                },
            },
            {
                "snapshotSeq": seq_base + 2,
                "modalOpen": False,
                "examState": {
                    "available": True,
                    "sourceKind": "runtime_model",
                    "examInstanceId": f"inst-{len(run_records)}",
                    "stateSeq": seq_base + 2,
                    "remainingTurns": 11,
                    "hp": 32,
                    "score": 2000,
                    "stable": True,
                    "occluded": False,
                    "actionReflected": True,
                },
            },
            {
                "snapshotSeq": seq_base + 3,
                "modalOpen": False,
                "examState": {
                    "available": True,
                    "sourceKind": "runtime_model",
                    "examInstanceId": f"inst-{len(run_records)}",
                    "stateSeq": seq_base + 3,
                    "remainingTurns": 10,
                    "hp": 30,
                    "score": 3000,
                    "stable": True,
                    "occluded": False,
                    "actionReflected": True,
                },
            },
        ]
        src = SimScreenExamStateSource()
        src.begin(
            {
                "exam": "r2",
                "session": session,
                "direct_provider": lambda dp: snapshots[dp - 1],
                "session_key": "pid=1|dir=e:/game/gakumas",
                "dual_compare": False,
            }
        )
        mem = ExamMemory(exam="r2")
        steps = []
        dummy_img = np.zeros((16, 16, 3), dtype=np.uint8)
        for idx in range(3):
            f = SimpleNamespace(img=dummy_img, cards=[], drinks=[], remaining=99, hp=77, genki=10, raw=None)
            src.prepare_frame(f)
            st, _ = src.read(f, mem)
            steps.append(
                (
                    src.last_r2_resolution.source,
                    src.last_r2_resolution.fallback_reason,
                    (st.remaining_turns, st.hp, st.score),
                )
            )
            if idx < 2:
                src.executed("play_card", None)
        src.end(None)
        run_records.append(
            {
                "command": args.command,
                "trace": args.trace,
                "env_rid": run_hif.os.environ.get("HIRO_DMM_R2_FAULT_RUN_ID"),
                "steps": steps,
                "stats": src.r2_stats.to_dict(),
            }
        )
        return 0

    monkeypatch.setattr(play_mod, "run", _run_sim)

    def _call_main(argv: list[str]) -> int:
        monkeypatch.setattr(sys, "argv", ["hiro.run_hif", *argv])
        return run_hif.main()

    # 1. 开启注入：第一次 new（--trace same-demo）
    monkeypatch.setenv("HIRO_DMM_R2_FAULT_INJECT_DP", "2:score")
    monkeypatch.delenv("HIRO_DMM_R2_FAULT_RUN_ID", raising=False)
    assert _call_main(["new", "--mode", "main", "--idol", "i_card-1", "--trace", "same-demo"]) == 0
    rid1 = run_records[-1]["env_rid"]
    assert rid1 is not None and rid1.startswith("trace-same-demo-")
    assert run_records[-1]["steps"] == [
        ("vision", "snapshot_unstable", (18, 77, 1555)),  # dp=1 不稳定整组回退，不消耗注入
        ("vision", "missing_or_invalid_field:score", (18, 77, 1555)),  # dp=2 健康命中唯一注入，整组回退
        ("direct", None, (10, 30, 3000)),  # dp=3 自动切回直读
    ]
    assert is_r2_fault_consumed(run_id=rid1)
    assert "HIRO_DMM_R2_FAULT_RUN_ID" not in run_hif.os.environ

    # 2. 正常续跑第一局（--trace same-demo）：写进 segments，复用 rid1，不重复注入
    assert _call_main(["resume", "--mode", "main", "--idol", "i_card-1", "--trace", "same-demo"]) == 0
    assert run_records[-1]["env_rid"] == rid1
    assert run_records[-1]["steps"] == [
        ("vision", "snapshot_unstable", (18, 77, 1555)),
        ("direct", None, (11, 32, 2000)),
        ("direct", None, (10, 30, 3000)),
    ]

    # 3. 复用同名 --trace same-demo 真正新开第二局：拿到独立 rid2 != rid1，并独立注入 1 次
    assert _call_main(["new", "--mode", "main", "--idol", "i_card-1", "--trace", "same-demo"]) == 0
    rid2 = run_records[-1]["env_rid"]
    assert rid2 is not None and rid2.startswith("trace-same-demo-") and rid2 != rid1
    assert run_records[-1]["steps"] == [
        ("vision", "snapshot_unstable", (18, 77, 1555)),
        ("vision", "missing_or_invalid_field:score", (18, 77, 1555)),
        ("direct", None, (10, 30, 3000)),
    ]
    assert is_r2_fault_consumed(run_id=rid2)

    # 4. 插入一个不相关模式 qualify 的更新 trace，确认不会污染 main 的续跑定位
    assert _call_main(["new", "--mode", "qualify", "--idol", "i_card-2", "--trace", "qual-other"]) == 0
    rid_qual = run_records[-1]["env_rid"]
    assert rid_qual is None  # 选拔不产生本战 R2 元数据

    # 5. 不带 --trace 续跑第二局（解析 same-demo/run.json 的 segments）：必须接回 rid2 而非 rid1，且不重复注入
    assert _call_main(["resume", "--mode", "main", "--idol", "i_card-1"]) == 0
    assert run_records[-1]["trace"] == "same-demo-r1"
    assert run_records[-1]["env_rid"] == rid2
    assert run_records[-1]["steps"][1] == ("direct", None, (11, 32, 2000))

    # 6. 再用同名 --trace same-demo 续跑：依然找回 rid2（穿过前面第一局的 rid1 与中间的 resume）
    assert _call_main(["resume", "--mode", "main", "--idol", "i_card-1", "--trace", "same-demo"]) == 0
    assert run_records[-1]["env_rid"] == rid2
    assert run_records[-1]["steps"][1] == ("direct", None, (11, 32, 2000))

    # 核对 same-demo/run.json 元数据：顶层保留 rid1，segments 依次记录 resume(rid1)、new(rid2)、resume(rid2)
    run_meta = json.loads((traces_root / "same-demo" / "run.json").read_text(encoding="utf-8"))
    assert run_meta["r2_fault_run_id"] == rid1
    assert [seg["command"] for seg in run_meta["segments"]] == ["resume", "new", "resume"]
    assert [seg["r2_fault_run_id"] for seg in run_meta["segments"]] == [rid1, rid2, rid2]

    # 7. 保留既有边界：旧版无 r2_fault_run_id 的 trace 续跑退回 trace-<base>；显式 HIRO_DMM_R2_FAULT_RUN_ID（含 play-...）原样保留
    (traces_root / "legacy-run").mkdir(parents=True)
    (traces_root / "legacy-run" / "run.json").write_text(
        json.dumps({"mode": "main", "idol": "i_card-1", "started": 1.0}),
        encoding="utf-8",
    )
    assert _call_main(["resume", "--mode", "main", "--idol", "i_card-1", "--trace", "legacy-run-r1"]) == 0
    assert run_records[-1]["env_rid"] == "trace-legacy-run"

    monkeypatch.setenv("HIRO_DMM_R2_FAULT_RUN_ID", "play-explicit-777")
    assert _call_main(["new", "--mode", "main", "--idol", "i_card-1", "--trace", "play-trace"]) == 0
    assert run_records[-1]["env_rid"] == "play-explicit-777"

    # 8. 关闭演练时不写 r2_fault_run_id
    monkeypatch.delenv("HIRO_DMM_R2_FAULT_INJECT_DP", raising=False)
    monkeypatch.delenv("HIRO_DMM_R2_FAULT_RUN_ID", raising=False)
    assert _call_main(["new", "--mode", "main", "--idol", "i_card-1", "--trace", "fault-off"]) == 0
    assert run_records[-1]["env_rid"] is None
    off_meta = json.loads((traces_root / "fault-off" / "run.json").read_text(encoding="utf-8"))
    assert "r2_fault_run_id" not in off_meta


def test_r2_atomic_triple_bypasses_n352_turn_hold_and_clears_sample_cache(monkeypatch, tmp_path) -> None:
    """R2 原子三项在 direct <-> vision 切换且回合数跳变时，Session.state.exam 与 BattleState 都不混源；换场清 sample_id 缓存。"""
    from types import SimpleNamespace

    from hiro.brain.state import ExamMemory
    from hiro.contracts import TraceWriter
    from hiro.defaults import exam_state
    from hiro.loop.session import Session

    import numpy as np

    def fake_read_screen(_img, *, skip_fields: frozenset[str] = frozenset()) -> dict:
        return {
            "remaining_turns": None if "remaining_turns" in skip_fields else 18,
            "hp": None if "hp" in skip_fields else 77,
            "my_score": None if "score" in skip_fields else 1555,
            "score": None if "score" in skip_fields else 1555,
            "genki": 5,
            "hand": [],
            "drinks": [],
        }

    monkeypatch.setattr(exam_state, "read_screen", fake_read_screen)

    snaps = [
        {
            "snapshotSeq": 1,
            "modalOpen": False,
            "examState": {
                "available": True,
                "sourceKind": "runtime_model",
                "examInstanceId": "inst-atom",
                "stateSeq": 1,
                "remainingTurns": 9,
                "hp": 30,
                "score": 1000,
                "stable": True,
                "occluded": False,
                "actionReflected": True,
            },
        },
        {
            "snapshotSeq": 2,
            "modalOpen": False,
            "examState": {
                "available": True,
                "sourceKind": "runtime_model",
                "examInstanceId": "inst-atom",
                "stateSeq": 2,
                "remainingTurns": 18,
                "hp": 77,
                "score": 1555,
                "stable": False,  # 回退视觉（9 -> 18 跳变）
                "occluded": False,
                "actionReflected": True,
            },
        },
        {
            "snapshotSeq": 3,
            "modalOpen": False,
            "examState": {
                "available": True,
                "sourceKind": "runtime_model",
                "examInstanceId": "inst-atom",
                "stateSeq": 3,
                "remainingTurns": 6,  # 切回直读（18 -> 6 大跳）
                "hp": 28,
                "score": 3000,
                "stable": True,
                "occluded": False,
                "actionReflected": True,
            },
        },
    ]

    session = Session(TraceWriter(root=tmp_path, name="r2atom"), shoot=lambda: np.zeros((16, 16, 3), np.uint8))
    seen: list[tuple] = []
    session.listeners.append(
        lambda st: seen.append((st.exam.get("remaining_turns"), st.exam.get("hp"), st.exam.get("score")))
    )

    src = exam_state.ScreenExamStateSource()
    src.begin(
        {
            "exam": "r2",
            "session": session,
            "direct_provider": lambda dp: snaps[dp - 1],
            "session_key": "pid=1|dir=e:/game",
            "dual_compare": False,
        }
    )
    mem = ExamMemory(exam="r2")
    img = np.zeros((16, 16, 3), dtype=np.uint8)

    f1 = SimpleNamespace(img=img, cards=[], drinks=[], remaining=None, hp=None, genki=5, raw=None)
    st1, _ = src.read(f1, mem)
    assert (st1.remaining_turns, st1.hp, st1.score) == (9, 30, 1000)
    assert session.last.field_meta["remaining_turns"].method == "r2_direct"

    src.executed("play_card", None)
    f2 = SimpleNamespace(img=img, cards=[], drinks=[], remaining=18, hp=77, genki=5, raw=None)
    st2, _ = src.read(f2, mem)
    assert (st2.remaining_turns, st2.hp, st2.score) == (18, 77, 1555)
    assert session.last.field_meta["remaining_turns"].method == "r2_vision"

    src.executed("play_card", None)
    f3 = SimpleNamespace(img=img, cards=[], drinks=[], remaining=None, hp=None, genki=5, raw=None)
    st3, _ = src.read(f3, mem)
    assert (st3.remaining_turns, st3.hp, st3.score) == (6, 28, 3000)
    assert session.last.field_meta["remaining_turns"].method == "r2_direct"

    assert seen == [(9, 30, 1000), (18, 77, 1555), (6, 28, 3000)]

    # end() / begin() 必须清理 Session sample_id 缓存
    session._last_sample_key = ("HIF_EXAM", "stale-sample")
    session._last_sample_obs = session.last
    src.end(None)
    assert session._last_sample_key is None and session._last_sample_obs is None
    session.trace.close()
