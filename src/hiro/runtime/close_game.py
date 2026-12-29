"""跑完就关游戏 / 模拟器（用户 2026-11-20：做完不管是什么都自动关；默认连模拟器一起关）。

开关 HIRO_CLOSE_GAME（缺省关，见 AGENTS.md「改变实机行为的改动默认关」）：
- off / 0 / 不设：不关；
- on / 1 / emulator：关模拟器（MuMu：MuMuManager control shutdown；雷电：ldconsole quit；DMM：关游戏 + DMM Game Player）；
- game：只关游戏（安卓后端 am force-stop / MuMuManager app close；DMM taskkill gakumas.exe）。
培育进度在服务器上，关掉游戏不会丢；下次 `run_hif resume` 接着跑。

谁来关：只由「整局的发起方」关一次（review #13）：
- tools/play_game.py 跑完整局（选拔 + 本战）后关一次；
- 单段的 python -m hiro.run_hif 不关（初星助手等把选拔、本战拆成两个任务跑，DMM 关了以后程序拉不起来，本战就开不了局）；
  别的发起方（任务收尾、自己的脚本）要关就调 close_at_exit；
- 未读剧情等人超时（hiro.runtime.unread_story）不看开关，直接按 HIRO_CLOSE_GAME 的目标关（没开时关模拟器）。
只跑外部命令，不依赖游戏会话的上下文（进程收尾时它可能已经没了）。
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from collections.abc import Callable, Mapping
from typing import Any

from hiro.devices.mumu import BASE_PORT as MUMU_BASE_PORT  # MuMu 12 实例 N 的 adb 端口 = 16384 + 32·N
from hiro.devices.mumu import PORT_STEP as MUMU_PORT_STEP

logger = logging.getLogger(__name__)

PACKAGE = "com.bandainamcoent.idolmaster_gakuen"
DMM_GAME_EXE = "gakumas.exe"
DMM_PLAYER_EXE = "DMMGamePlayer.exe"


Runner = Callable[[list[str]], int]


def target(env: Mapping[str, str] | None = None) -> str:
    """HIRO_CLOSE_GAME → off / game / emulator。写错了按 off（记 WARNING），不猜。"""
    v = ((env if env is not None else os.environ).get("HIRO_CLOSE_GAME") or "off").strip().lower()
    if v in ("", "0", "off", "no", "false"):
        return "off"
    if v in ("1", "on", "yes", "true", "emulator"):
        return "emulator"
    if v == "game":
        return "game"
    logger.warning("HIRO_CLOSE_GAME=%r 不认识（off / on / emulator / game），不关", v)
    return "off"


def deferred_to_parent(env: Mapping[str, str] | None = None) -> bool:
    """由父进程（play_game）负责关：run_hif 子进程退出时不关。"""
    return (env if env is not None else os.environ).get("HIRO_CLOSE_GAME_BY_PARENT") == "1"


def device_kind(env: Mapping[str, str] | None = None) -> str:
    from hiro.devices import device_name

    return device_name(env=env if env is not None else os.environ) or "adb"  # Windows 的 auto 是 DMM 版（G3）


def _instance(env: Mapping[str, str]) -> int:
    try:
        return int(env.get("HIRO_EMULATOR_INSTANCE") or 0)
    except ValueError:
        return 0


def mumu_manager(env: Mapping[str, str] | None = None, exists: Callable[[str], bool] = os.path.exists) -> str | None:
    """MuMuManager.exe：HIRO_MUMU_MANAGER → HIRO_MUMU_DIR / HIRO_ADB_PATH 同目录 → 注册表 → 常见安装位置（hiro.devices.mumu）。"""
    from hiro.devices import mumu

    return mumu.manager(env if env is not None else os.environ, exists=exists)


def _use_gaku_graceful_exit(kind: str, env: Mapping[str, str]) -> bool:
    if kind == "dmm-gaku":
        return True
    if kind == "dmm":
        from hiro.devices import dmm_backend_name

        return dmm_backend_name(env) == "gaku-autotools"
    return False


def commands(
    kind: str, what: str, env: Mapping[str, str] | None = None, exists: Callable[[str], bool] = os.path.exists
) -> list[list[str]]:
    """要跑的命令（按顺序，前一条失败照样跑后一条）。what：game / emulator。"""
    env = env if env is not None else os.environ
    inst = _instance(env)
    if kind == "mumu":
        from hiro.devices import mumu

        adb = mumu.adb_path(
            env, which=lambda _: None, exists=exists
        )  # MuMu 自带的 adb（N287）；都没有照旧写 adb，执行时按 PATH 找
    else:
        adb = env.get("HIRO_ADB_PATH") or "adb"
    if _use_gaku_graceful_exit(kind, env):
        # GakuAutoTools 模式下禁用 taskkill /f 与注册表清理，由 close_gaku_bound_game 对已绑定实例正常退出
        return []
    if kind == "dmm":
        from hiro.devices import enhanced_distribution

        if enhanced_distribution():
            return []
        cmds = [["taskkill", "/f", "/im", DMM_GAME_EXE]]
        return cmds + ([["taskkill", "/f", "/im", DMM_PLAYER_EXE]] if what == "emulator" else [])
    if kind == "mumu":
        mgr = mumu_manager(env, exists)
        if mgr and what == "emulator":
            return [[mgr, "control", "-v", str(inst), "shutdown"]]
        if mgr:
            return [[mgr, "control", "-v", str(inst), "app", "close", "-pkg", PACKAGE]]
        serial = env.get("HIRO_ADB") or f"127.0.0.1:{MUMU_BASE_PORT + MUMU_PORT_STEP * inst}"
        logger.warning("找不到 MuMuManager.exe（可设 HIRO_MUMU_MANAGER）：只用 adb 关游戏，模拟器不关")
        return [[adb, "-s", serial, "shell", "am", "force-stop", PACKAGE]]
    if kind == "scrcpy":
        from hiro.devices.scrcpy import parse_online_devices
        from hiro.devices.scrcpy_session import find_active_session

        serial = (env.get("HIRO_ADB") or "").strip()
        if not serial and (found := find_active_session(env=env, include_dead=True)):
            serial = found[1].get("serial") or ""
        if not serial:
            try:
                proc = subprocess.run([adb, "devices"], capture_output=True, text=True, timeout=5, check=False)
                online = parse_online_devices(proc.stdout or "") if proc.returncode == 0 else []
                if len(online) == 1:
                    serial = online[0]
            except (OSError, subprocess.TimeoutExpired):
                serial = ""
        # 先关闭应用，再关闭 scrcpy 虚拟屏（没有运行中的会话时第二条会安全跳过）
        cmds = []
        if serial:
            cmds.append([adb, "-s", serial, "shell", "am", "force-stop", PACKAGE])
        else:
            logger.warning("无法确定唯一的 scrcpy 设备：跳过关闭游戏，可通过 HIRO_ADB 指定设备序列号")
        cmds.append([sys.executable, "-m", "hiro.devices.scrcpy", "--close-session", "--no-close-app"])
        return cmds
    if kind in ("adb", "leidian"):
        serial = env.get("HIRO_ADB") or "127.0.0.1:5555"
        cmds = [[adb, "-s", serial, "shell", "am", "force-stop", PACKAGE]]
        ld = env.get("HIRO_LDCONSOLE")
        if what == "emulator" and kind == "leidian" and ld:
            cmds.append([ld, "quit", "--index", str(inst)])
        elif what == "emulator":
            logger.warning("%s 后端不知道怎么关模拟器（雷电可设 HIRO_LDCONSOLE=ldconsole.exe 路径）：只关游戏", kind)
        return cmds
    logger.warning("%s 后端不支持自动关游戏（PlayCover 请手动关）", kind)
    return []


def _run(cmd: list[str]) -> int:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60, encoding="utf-8", errors="replace")
    except (OSError, subprocess.TimeoutExpired) as e:
        logger.warning("关游戏命令失败：%s（%r）", " ".join(cmd), e)
        return -1
    out = " ".join((r.stdout + " " + r.stderr).split())[:200]
    if cmd and cmd[0] == "taskkill" and r.returncode == 128:
        # 128 = 没有这个进程：游戏本来就不在，算关好了（#123 review：原来当成失败、提示要管理员）
        logger.info("关游戏：%s → 进程本来就不在", " ".join(cmd))
        return 0
    (logger.info if r.returncode == 0 else logger.warning)("关游戏：%s → %d %s", " ".join(cmd), r.returncode, out)
    return r.returncode


def close_gaku_bound_game(
    *,
    env: Mapping[str, str] | None = None,
    lifecycle_factory: Callable[..., Any] | None = None,
    bound_identity: Any | None = None,
    verify_process: Callable[..., bool] | None = None,
    send_graceful_close: Callable[..., None] | None = None,
    is_process_alive: Callable[[int], bool] | None = None,
) -> bool:
    """GakuAutoTools DMM 绑定实例正常退出（game 与 emulator 均只关游戏，DMM Game Player 保持运行，禁用强杀）。"""
    env = env if env is not None else os.environ
    install_dir = env.get("HIRO_DMM_GAME_DIR") or ""
    if bound_identity is None or verify_process is None or send_graceful_close is None or is_process_alive is None:
        logger.warning("GakuAutoTools 正常退出缺少已绑定会话或进程核验句柄，不执行强制终止")
        return False
    from hiro.devices.dmm_lifecycle import DmmLifecycleManager

    mgr = (
        lifecycle_factory(install_dir)
        if lifecycle_factory is not None
        else DmmLifecycleManager(install_dir or getattr(bound_identity, "install_dir", ""))
    )
    res = mgr.graceful_exit(
        bound_identity,
        owner_token=f"close_game:{os.getpid()}",
        verify_process=verify_process,
        send_graceful_close=send_graceful_close,
        is_process_alive=is_process_alive,
    )
    return bool(res.exited)


def _close_dmm_bound_instance(env: Mapping[str, str], *, why: str = "") -> bool:
    """GakuAutoTools 模式下 DMM 绑定实例正常退出（game 与 emulator 均只关游戏、保持 DMM Game Player 运行、禁强杀）。"""
    from hiro.devices.dmm_lifecycle import (
        DmmLifecycleManager,
        is_windows_process_alive,
        send_windows_graceful_close,
        verify_windows_process,
    )
    from hiro.devices.gaku_autotools import (
        DEFAULT_PORT,
        GakuAutoToolsDevice,
        resolve_local_port_identity,
    )

    port = int(env.get("HIRO_GAKU_PORT") or DEFAULT_PORT)
    install_dir = env.get("HIRO_DMM_GAME_DIR") or ""
    bound = resolve_local_port_identity(port)
    if bound is None or not bound.is_bound():
        try:
            dev = GakuAutoToolsDevice(
                port=port,
                token=env.get("HIRO_GAKU_TOKEN") or "",
                install_dir=install_dir,
                identity_resolver=resolve_local_port_identity,
            )
            dev.fetch_status()
            bound = dev.session_identity
        except Exception as exc:  # noqa: BLE001
            logger.warning("无法解析已绑定的 DMM 游戏实例，跳过关闭：%s", exc)
            return False
    if bound is None or not bound.is_bound():
        logger.warning("未找到已绑定的 DMM 游戏实例，拒绝按进程名强杀")
        return False

    mgr = DmmLifecycleManager(install_dir or bound.install_dir)
    logger.warning(
        "正常退出已绑定 DMM 游戏实例 PID=%s（保持 DMM Game Player 运行）%s", bound.pid, f"：{why}" if why else ""
    )
    res = mgr.graceful_exit(
        bound,
        owner_token=f"close-game-{os.getpid()}",
        verify_process=verify_windows_process,
        send_graceful_close=send_windows_graceful_close,
        is_process_alive=is_windows_process_alive,
    )
    return res.exited


def close(what: str | None = None, *, why: str = "", env: Mapping[str, str] | None = None, run: Runner = _run,
          exists: Callable[[str], bool] = os.path.exists) -> bool:  # fmt: skip
    """按 what 关游戏 / 模拟器。返回有没有关闭命令成功；scrcpy 只释放会话不算关了游戏。"""
    env = env if env is not None else os.environ
    what = target(env) if what is None else what
    if what == "off":
        return False
    kind = device_kind(env)
    if _use_gaku_graceful_exit(kind, env):
        return _close_dmm_bound_instance(env, why=why)
    cmds = commands(kind, what, env, exists)
    if not cmds:
        return False
    logger.warning("关%s（%s 后端）%s", "模拟器" if what == "emulator" else "游戏", kind, f"：{why}" if why else "")
    closed = False
    for cmd in cmds:
        if run(cmd) == 0 and (kind != "scrcpy" or cmd[3:6] == ["shell", "am", "force-stop"]):
            closed = True
    return closed


def close_at_exit(*, why: str = "跑完了", env: Mapping[str, str] | None = None, run: Runner = _run) -> bool:
    """进程收尾时调：开关开着、且不是交给父进程关的子进程，才关。"""
    env = env if env is not None else os.environ
    if deferred_to_parent(env):
        return False
    return close(why=why, env=env, run=run)
