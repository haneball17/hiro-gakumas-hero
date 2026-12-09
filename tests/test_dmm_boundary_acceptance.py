"""Phase 2 Batch 1：GakuAutoTools DMM 栈可观察边界行为验收。

只验收外部可观察边界：
1. 会话归属：租约重入/互斥与 graceful_exit 绑定实例退出（不强杀）；
2. 错误分类：DeviceGone vs DeviceUnavailable 及 unity_menu MissingTargetError；
3. 输入拦截：GuardedDevice 危险拦阻 + 输入结果不明冻结阻断；
4. R2 读数：任一缺失/陈旧整组回退同一会话视觉，主来源恢复后平滑切回直接读数。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from hiro.devices.base import DeviceGone, DeviceUnavailable
from hiro.devices.dmm_lifecycle import (
    DmmLifecycleManager,
    DmmOperationLease,
    OperationLeaseBusyError,
)
from hiro.devices.exam_direct import DirectExamSnapshot, HifR2DirectObserver
from hiro.devices.gaku_autotools import (
    ErrorCode,
    GakuAutoToolsDevice,
    GakuConnectionLost,
    GakuDeviceError,
    InputFrozenError,
    PluginNotReadyError,
    SessionIdentity,
)
from hiro.devices.unity_menu import MissingTargetError
from hiro.runtime import Frame, guard
from hiro.vision.ocr import Box, Text

import numpy as np
import pytest

pytestmark = [pytest.mark.synthetic, pytest.mark.play_free]


def test_session_ownership_lease_and_bound_graceful_exit(tmp_path: Path) -> None:
    """租约支持同 owner_token 重入并互斥其他任务；graceful_exit 仅关闭绑定会话实例。"""
    game_dir = r"E:\game\gakumas"
    with (
        DmmOperationLease(game_dir, owner_token="task-a", lock_root=tmp_path),
        DmmOperationLease(game_dir, owner_token="task-a", lock_root=tmp_path),
        pytest.raises(OperationLeaseBusyError),
        DmmOperationLease(game_dir, owner_token="task-b", lock_root=tmp_path),
    ):
        pass

    bound = SessionIdentity(pid=4242, start_time="2026-12-09T00:00:00Z", install_dir=game_dir)
    closed_pids: list[int | None] = []
    alive_polls = {"n": 0}
    mgr = DmmLifecycleManager(game_dir, lock_root=tmp_path, clock=lambda: 0.0, sleep=lambda _s: None)

    def _is_alive(pid: int) -> bool:
        alive_polls["n"] += 1
        return alive_polls["n"] == 1

    res = mgr.graceful_exit(
        bound,
        owner_token="task-a",
        verify_process=lambda ident: ident.pid == 4242,
        send_graceful_close=lambda ident: closed_pids.append(ident.pid),
        is_process_alive=_is_alive,
        timeout_s=5.0,
    )
    assert res.exited is True
    assert closed_pids == [4242]


def test_error_classification_contracts() -> None:
    """断连归类 DeviceGone，插件未就绪/输入冻结归类 DeviceUnavailable，菜单缺失为 MissingTargetError。"""
    gone = GakuConnectionLost(ErrorCode.CONNECTION_LOST, "lost")
    unavail = PluginNotReadyError("not ready")
    frozen = InputFrozenError("frozen")
    menu_miss = MissingTargetError("missing")

    assert isinstance(gone, DeviceGone)
    assert not isinstance(gone, DeviceUnavailable)
    assert isinstance(unavail, GakuDeviceError) and isinstance(unavail, DeviceUnavailable)
    assert isinstance(frozen, GakuDeviceError) and isinstance(frozen, DeviceUnavailable)
    assert isinstance(menu_miss, Exception)


def test_guarded_device_blocks_danger_and_frozen_device_blocks_repeat_tap(monkeypatch: pytest.MonkeyPatch) -> None:
    """GuardedDevice 拦危险词且零底层调用；输入结果不明冻结后阻断后续 tap 直至人工确认。"""
    GakuAutoToolsDevice._SESSION_FREEZES.clear()

    class _FakeGakuRaw:
        name = "dmm-gakuautotools"
        session_key = "pid=9001|dir=e:/game/gakumas"

        def __init__(self) -> None:
            self.taps: list[tuple[int, int]] = []
            self.frozen = False

        def screenshot(self) -> np.ndarray:
            return np.zeros((1280, 720, 3), np.uint8)

        def tap(self, x: int, y: int) -> None:
            if self.frozen:
                raise InputFrozenError("输入结果不明，已冻结自动点击")
            self.taps.append((x, y))

        def is_input_frozen(self) -> bool:
            return self.frozen

        def confirm_manual_recovery(self) -> None:
            self.frozen = False

    raw = _FakeGakuRaw()
    f = Frame(np.zeros((1280, 720, 3), np.uint8), 0.0)
    f.__dict__.update(texts=[Text("ジュエルで回復", Box(300, 880, 420, 920))], has_dialog=False, dialog=None)
    screen = SimpleNamespace(frame=f, clock=lambda: 0.0, shot=lambda: f)
    monkeypatch.setattr(
        guard,
        "word_at",
        lambda fr, x, y: next(
            (t.text for t in fr.texts if t.rect.x1 <= x <= t.rect.x2 and t.rect.y1 <= y <= t.rect.y2), None
        ),
    )

    guarded = guard.GuardedDevice(raw, screen)
    with pytest.raises(guard.DangerBlocked):
        guarded.tap(360, 900)
    assert raw.taps == []

    # 冻结状态通过 GuardedDevice 只读透传可观测，且点击被阻断直至人工确认恢复
    raw.frozen = True
    assert guarded.is_input_frozen() is True
    with pytest.raises(InputFrozenError):
        guarded.tap(100, 100)
    assert raw.taps == []

    guarded.confirm_manual_recovery()
    assert guarded.is_input_frozen() is False
    guarded.tap(100, 100)
    assert raw.taps == [(100, 100)]


def test_r2_direct_atomic_fallback_and_recovery_switch_back() -> None:
    """R2 三项直读任一缺失整组回退同一会话视觉；主来源推进且三项合法后平滑切回直读。"""
    obs = HifR2DirectObserver(session_key="pid=4242|dir=e:/game/gakumas", exam_id="r2-acc", dual_compare=False)
    vision = {"remaining_turns": 10, "hp": 25, "score": 31000}

    # 1. 第 1 步三项合法 -> 全组直读
    s1 = DirectExamSnapshot(
        session_key="pid=4242|dir=e:/game/gakumas",
        exam_id="r2-acc",
        decision_point=1,
        snapshot_seq=1,
        state_seq=1,
        exam_instance_id="inst-1",
        source_kind="runtime_model",
        remaining_turns=11,
        hp=26,
        score=29500,
        stable=True,
        available=True,
    )
    r1, fb1 = obs.try_direct_only(decision_point=1, direct_snapshot=s1)
    assert fb1 is None and r1 is not None
    assert r1.source == "direct"
    assert r1.values == {"remaining_turns": 11, "hp": 26, "score": 29500}

    obs.mark_action_sent()

    # 2. 第 2 步缺 score（或 score=None） -> 整组回退视觉（不混拼第 2 步的 remaining_turns/hp 与视觉 score）
    s2_bad = DirectExamSnapshot(
        session_key="pid=4242|dir=e:/game/gakumas",
        exam_id="r2-acc",
        decision_point=2,
        snapshot_seq=2,
        state_seq=2,
        exam_instance_id="inst-1",
        source_kind="runtime_model",
        remaining_turns=10,
        hp=24,
        score=None,
        stable=True,
        available=True,
    )
    r2_pre, fb2 = obs.try_direct_only(decision_point=2, direct_snapshot=s2_bad)
    assert r2_pre is None and fb2 == "missing_or_invalid_field:score"
    r2 = obs.resolve(decision_point=2, direct_snapshot=s2_bad, vision_fields=vision)
    assert r2.source == "vision"
    assert r2.values == vision
    assert r2.values["hp"] == 25  # 确认未混用 s2_bad.hp=24

    # 3. 第 3 步主来源恢复（state_seq 推进且三项合法） -> 切回直读
    s3_ok = DirectExamSnapshot(
        session_key="pid=4242|dir=e:/game/gakumas",
        exam_id="r2-acc",
        decision_point=3,
        snapshot_seq=3,
        state_seq=3,
        exam_instance_id="inst-1",
        source_kind="runtime_model",
        remaining_turns=9,
        hp=22,
        score=42000,
        stable=True,
        available=True,
    )
    r3, fb3 = obs.try_direct_only(decision_point=3, direct_snapshot=s3_ok)
    assert fb3 is None and r3 is not None
    assert r3.source == "direct"
    assert r3.values == {"remaining_turns": 9, "hp": 22, "score": 42000}
