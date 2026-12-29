"""DMM 统一生命周期、会话归属绑定、跨进程操作权锁与绑定实例正常退出测试（任务 4）。"""

from __future__ import annotations

from pathlib import Path

from hiro.devices.dmm_lifecycle import (
    DmmLifecycleManager,
    DmmOperationLease,
    GracefulExitTimeoutError,
    LaunchStepResult,
    ManualInterventionRequired,
    OperationLeaseBusyError,
)
from hiro.devices.gaku_autotools import ReadinessReport, SessionIdentity, SessionMismatchError

import pytest


def _ready_report() -> ReadinessReport:
    return ReadinessReport(
        plugin_healthy=True,
        window_found=True,
        ui_readable=True,
        first_frame_valid=True,
        virtual_input_ready=True,
        session_bound=True,
        version="0.2.0-candidate",
        frame_source="present",
    )


def test_operation_lease_mutual_exclusion_and_same_owner_reentry(tmp_path: Path) -> None:
    game_dir = r"E:\game\gakumas"
    with (
        DmmOperationLease(game_dir, owner_token="job-1", lock_root=tmp_path),
        DmmOperationLease(game_dir, owner_token="job-1", lock_root=tmp_path),
        pytest.raises(OperationLeaseBusyError),
        DmmOperationLease(game_dir, owner_token="cli-2", lock_root=tmp_path),
    ):
        pass

    # 释放后另一任务可正常获取
    with DmmOperationLease(game_dir, owner_token="cli-2", lock_root=tmp_path):
        pass


def test_routine_launch_runs_fully_automatically_and_reuses_matching_session(tmp_path: Path) -> None:
    now = [0.0]
    mgr = DmmLifecycleManager(
        r"E:\game\gakumas",
        lock_root=tmp_path,
        clock=lambda: now[0],
        sleep=lambda dt: now.__setitem__(0, now[0] + dt),
    )

    launched = []
    handled = []
    stages = [
        LaunchStepResult(stage="confirm_dialog"),
        LaunchStepResult(stage="updating"),
        LaunchStepResult(stage="title_screen"),
        LaunchStepResult(stage="safety_popup"),
        LaunchStepResult(stage="ready"),
    ]
    bound = SessionIdentity(pid=5001, start_time="2026-12-01T12:00:00Z", install_dir=r"E:\game\gakumas")
    ready_now = [False]

    def probe():
        return (bound, _ready_report()) if ready_now[0] else (None, None)

    def poll():
        step = stages.pop(0)
        if step.stage == "ready":
            ready_now[0] = True
        return step

    got_id, got_rep = mgr.ensure_ready(
        owner_token="task-a",
        probe_existing=probe,
        launch_official=lambda: launched.append(True),
        poll_launch_step=poll,
        handle_routine_step=lambda s: handled.append(s.stage),
        timeout_s=30.0,
        poll_s=0.5,
    )
    assert launched == [True]
    assert handled == ["confirm_dialog", "title_screen", "safety_popup"]
    assert got_id == bound
    assert got_rep.ready is True

    # 已有匹配就绪会话直接复用，不再重复启动
    launched.clear()
    reused_id, _ = mgr.ensure_ready(
        owner_token="task-b",
        probe_existing=probe,
        launch_official=lambda: launched.append(True),
        poll_launch_step=lambda: LaunchStepResult(stage="ready"),
    )
    assert launched == []
    assert reused_id == bound


def test_manual_intervention_for_uac_mfa_and_auto_resume(tmp_path: Path) -> None:
    mgr = DmmLifecycleManager(r"E:\game\gakumas", lock_root=tmp_path)
    bound = SessionIdentity(pid=6001, start_time="2026-12-01T12:05:00Z", install_dir=r"E:\game\gakumas")

    # 遇到安全桌面 UAC -> 抛出 ManualInterventionRequired
    with pytest.raises(ManualInterventionRequired) as uac_exc:
        mgr.ensure_ready(
            owner_token="task-uac",
            probe_existing=lambda: (None, None),
            launch_official=lambda: None,
            poll_launch_step=lambda: LaunchStepResult(stage="uac"),
        )
    assert uac_exc.value.resumable is True
    assert "UAC" in uac_exc.value.step

    # 玩家完成 UAC 后再次调用自动重查会话并续跑
    got_id, rep = mgr.ensure_ready(
        owner_token="task-uac",
        probe_existing=lambda: (bound, _ready_report()),
        launch_official=lambda: (_ for _ in ()).throw(AssertionError("不应重新启动")),
        poll_launch_step=lambda: LaunchStepResult(stage="ready"),
    )
    assert got_id == bound
    assert rep.ready is True


def test_port_ownership_mismatch_rejected(tmp_path: Path) -> None:
    mgr = DmmLifecycleManager(r"E:\game\gakumas", lock_root=tmp_path)
    wrong_dir_session = SessionIdentity(pid=7001, start_time="t1", install_dir=r"D:\other\gakumas")
    with pytest.raises(SessionMismatchError):
        mgr.ensure_ready(
            owner_token="task-mismatch",
            probe_existing=lambda: (wrong_dir_session, _ready_report()),
            launch_official=lambda: None,
            poll_launch_step=lambda: LaunchStepResult(stage="ready"),
        )


def test_graceful_exit_waits_for_bound_pid_after_plugin_offline_and_keeps_player(tmp_path: Path) -> None:
    now = [0.0]
    mgr = DmmLifecycleManager(
        r"E:\game\gakumas",
        lock_root=tmp_path,
        clock=lambda: now[0],
        sleep=lambda dt: now.__setitem__(0, now[0] + dt),
    )
    bound = SessionIdentity(pid=8001, start_time="2026-12-01T12:10:00Z", install_dir=r"E:\game\gakumas")

    # 进程在发送关闭后，插件先断连，PID 又存活 2 轮才真正退出
    alive_checks = [True, True, True, False]

    def send_close(_id: SessionIdentity) -> None:
        raise ConnectionResetError("plugin offline immediately")

    res = mgr.graceful_exit(
        bound,
        owner_token="task-exit",
        verify_process=lambda _id: True,
        send_graceful_close=send_close,
        is_process_alive=lambda _pid: alive_checks.pop(0) if alive_checks else False,
        timeout_s=5.0,
        poll_s=0.2,
    )
    assert res.exited is True
    assert res.pid == 8001
    assert res.dmm_player_kept_running is True
    assert res.forced_kill_used is False
    assert res.registry_cleaned is False

    # 进程归属校验不通过 -> 拒绝关闭
    with pytest.raises(SessionMismatchError):
        mgr.graceful_exit(
            bound,
            owner_token="task-exit",
            verify_process=lambda _id: False,
            send_graceful_close=lambda _id: None,
            is_process_alive=lambda _pid: True,
        )

    # 退出超时 -> 报 GracefulExitTimeoutError 交由玩家处理
    with pytest.raises(GracefulExitTimeoutError):
        mgr.graceful_exit(
            bound,
            owner_token="task-exit",
            verify_process=lambda _id: True,
            send_graceful_close=lambda _id: None,
            is_process_alive=lambda _pid: True,
            timeout_s=0.4,
            poll_s=0.2,
        )


def test_close_game_disables_taskkill_under_gaku_autotools(tmp_path: Path) -> None:
    from hiro.runtime import close_game

    env = {"HIRO_DEVICE": "dmm", "HIRO_DMM_BACKEND": "gaku_autotools", "HIRO_CLOSE_GAME": "emulator"}
    # GakuAutoTools 模式下不生成任何 taskkill /f 命令，也不关 DMM Game Player
    assert close_game.commands("dmm", "emulator", env=env) == []
    assert close_game.commands("dmm", "game", env=env) == []

    # 显式传入已绑定会话时走 graceful_exit，成功退出且 DMM Game Player 保持运行
    bound = SessionIdentity(pid=5678, start_time="2026-12-01T15:00:00Z", install_dir=str(tmp_path))
    alive_ticks = [True, False]
    ok = close_game.close_gaku_bound_game(
        env={**env, "HIRO_DMM_GAME_DIR": str(tmp_path)},
        lifecycle_factory=lambda d: DmmLifecycleManager(d, lock_root=tmp_path / "locks", sleep=lambda _s: None),
        bound_identity=bound,
        verify_process=lambda _id: True,
        send_graceful_close=lambda _id: None,
        is_process_alive=lambda _pid: alive_ticks.pop(0) if alive_ticks else False,
    )
    assert ok is True


def test_send_windows_graceful_close_prefers_lifecycle_exit_and_rejects_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hiro.devices.dmm_lifecycle import prepare_gaku_task_device, send_windows_graceful_close
    from hiro.devices.gaku_autotools import GameNotRunningError

    bound = SessionIdentity(pid=5678, start_time="123456789", install_dir=str(tmp_path))
    calls: list[tuple[str, dict]] = []

    def ok_post(path: str, payload: dict) -> tuple[int, bytes]:
        calls.append((path, payload))
        return 200, b'{"ok":true}'

    send_windows_graceful_close(bound, http_post=ok_post, allow_wm_close=False)
    assert calls == [("/lifecycle/exit", {"pid": 5678, "startTime": "123456789", "installDir": str(tmp_path)})]

    def mismatch_post(path: str, payload: dict) -> tuple[int, bytes]:
        return 409, b'{"ok":false,"error":"session_mismatch"}'

    with pytest.raises(SessionMismatchError):
        send_windows_graceful_close(bound, http_post=mismatch_post, allow_wm_close=False)

    # prepare_gaku_task_device 在未开游戏且 allow_launch=True 时通过官方启动并在退出后释放租约
    monkeypatch.setenv("HIRO_HOME", str(tmp_path))
    monkeypatch.setattr("hiro.devices.is_gaku_autotools_device", lambda dev: True)
    connect_calls = [0]
    launched = [0]

    class _FakeDev:
        install_dir = str(tmp_path)

        def connect(self):
            connect_calls[0] += 1
            if connect_calls[0] == 1:
                raise GameNotRunningError("not running")

        @property
        def session_identity(self):
            return SessionIdentity(pid=1, start_time="1", install_dir=str(tmp_path))

        def diagnose_readiness(self):
            return _ready_report()

    monkeypatch.setattr("hiro.devices.dmm_lifecycle.launch_official_dmm", lambda *a, **kw: launched.__setitem__(0, 1))
    lease = prepare_gaku_task_device(_FakeDev(), owner_prefix="test", allow_launch=True)
    assert lease is not None
    assert launched == [1] and connect_calls[0] == 2
    lease.release()


def test_launch_official_dmm_uses_lnk_shortcut(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from hiro.devices.dmm_lifecycle import _default_dmm_launch_target, launch_official_dmm

    lnk = tmp_path / "gakumas.lnk"
    lnk.write_bytes(b"lnk")
    monkeypatch.setenv("HIRO_DMM_LAUNCH_LNK", str(lnk))
    assert _default_dmm_launch_target() == str(lnk)
    seen: list[str] = []
    assert launch_official_dmm(opener=seen.append) == str(lnk)
    assert seen == [str(lnk)]


def test_operation_lease_out_of_order_reentry_release_does_not_leak_lock(tmp_path: Path) -> None:
    game_dir = r"E:\game\gakumas"
    l1 = DmmOperationLease(game_dir, owner_token="job-1", lock_root=tmp_path)
    l2 = DmmOperationLease(game_dir, owner_token="job-1", lock_root=tmp_path)
    assert l1.acquire() is True
    assert l2.acquire() is True

    # 乱序先释放外层再释放内层，引用归零时必须释放底层文件锁
    l1.release()
    l2.release()

    l3 = DmmOperationLease(game_dir, owner_token="job-2", lock_root=tmp_path)
    assert l3.acquire(blocking=False) is True
    l3.release()


def test_operation_lease_blocking_respects_in_process_owner_exclusivity(tmp_path: Path) -> None:
    game_dir = r"E:\game\gakumas"
    l1 = DmmOperationLease(game_dir, owner_token="job-1", lock_root=tmp_path)
    l2 = DmmOperationLease(game_dir, owner_token="job-2", lock_root=tmp_path)
    assert l1.acquire() is True
    assert l2.acquire(blocking=True, timeout=0.05) is False
    l1.release()
    assert l2.acquire(blocking=False) is True
    l2.release()


def test_operation_lease_same_instance_reentry_and_cross_dir_nonblocking(tmp_path: Path) -> None:
    import threading
    import time

    from hiro.cli.lock import FileLock
    from hiro.devices.dmm_lifecycle import lease_lock_path

    # 1) 同一实例多次 acquire() 后配对 release() 不得泄漏锁
    g1 = r"E:\game\gakumas1"
    g2 = r"E:\game\gakumas2"
    l1 = DmmOperationLease(g1, owner_token="job-1", lock_root=tmp_path)
    assert l1.acquire() is True
    assert l1.acquire() is True
    l1.release()
    l1.release()

    l_other = DmmOperationLease(g1, owner_token="job-2", lock_root=tmp_path)
    assert l_other.acquire(blocking=False) is True
    l_other.release()

    # 2) 目录 g1 跨进程阻塞等待期间，无关目录 g2 的 acquire/release 不被阻塞
    ext = FileLock(lease_lock_path(g1, lock_root=tmp_path))
    assert ext.acquire(blocking=False) is True
    t = threading.Thread(
        target=lambda: DmmOperationLease(g1, owner_token="job-1", lock_root=tmp_path).acquire(
            blocking=True, timeout=0.5
        )
    )
    t.start()
    time.sleep(0.05)

    t0 = time.monotonic()
    l2 = DmmOperationLease(g2, owner_token="job-2", lock_root=tmp_path)
    assert l2.acquire(blocking=False) is True
    elapsed = time.monotonic() - t0
    l2.release()
    t.join()
    ext.release()
    assert elapsed < 0.2
