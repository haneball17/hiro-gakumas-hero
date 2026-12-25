"""`hiro doctor`：新手向导和出问题时的自检（设计稿 §11）。每项给 ok / 白话说明 / 下一步。

ok：True 没问题；False 要处理；None 程序判断不了，要用户自己确认（例如游戏内声音）。
默认不连游戏；加 --probe 才真的连一次设备、截一张图（只读）。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

from hiro.cli.home import ensure_home
from hiro.cli.registry import Arg, Risk, command
from hiro.cli.store import open_store

PROVIDERS = {"deepseek": "DeepSeek", "codex": "Codex", "claude": "Claude"}
SCAN_NAMES = {"account": "首页数值", "idols": "偶像卡", "supports": "支援卡", "memories": "回忆", "affection": "好感度"}


def _item(id_: str, title: str, ok: bool | None, detail: str, next_: str = "", optional: bool = False) -> dict:
    return {"id": id_, "title": title, "ok": ok, "detail": detail, "next": next_, "optional": optional}


def _python() -> dict:
    v = sys.version_info
    if v < (3, 10):
        return _item(
            "python",
            "Python 环境",
            False,
            f"Python 版本 {v.major}.{v.minor} 过低（需 3.10 及以上）",
            "请前往「设置 → 运行环境」重装运行环境",
        )
    missing = []
    for mod in ("numpy", "cv2"):
        try:
            __import__(mod)
        except ImportError:
            missing.append(mod)
    if missing:
        return _item(
            "python",
            "Python 环境",
            False,
            f"缺少依赖：{'、'.join(missing)}",
            "请前往「设置 → 运行环境」重装运行环境",
        )
    return _item("python", "Python 环境", True, f"Python {v.major}.{v.minor}.{v.micro}，依赖齐全")


def _scrcpy_probe() -> tuple[int, int, bool]:
    from hiro.devices.base import DeviceUnavailable
    from hiro.devices.scrcpy import ScrcpyDevice, _import_av, resolve_server_path
    from hiro.devices.scrcpy_session import ScrcpySessionClient, find_active_session

    import cv2
    import numpy as np

    device = ScrcpyDevice()
    device.validate_stream_config()
    resolve_server_path()
    _import_av()
    if found := find_active_session(
        display_mode=device.display_mode, new_display=device.new_display, codec=device.codec, package=device.package
    ):
        # 诊断连接不计入会话生命周期，断开时不会触发最后一个客户端的清理。
        client = ScrcpySessionClient(*found, attach=False)
        try:
            h, w, _ = client.shot()
            return h, w, True
        finally:
            client.close()

    device._select_device()
    device.check_emulator()  # N294：模拟器上虚拟屏白屏，诊断时就说清楚，别等开任务才失败
    png = device._adb("exec-out", "screencap", "-p")
    img = cv2.imdecode(np.frombuffer(png, dtype=np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise DeviceUnavailable("无法解码 ADB 截图")
    return img.shape[0], img.shape[1], False


def _platform(probe: bool) -> dict:
    dev = (os.environ.get("HIRO_DEVICE") or "auto").lower()
    if dev == "scrcpy":
        label, testing = "Android · scrcpy", True
    elif dev in ("mumu", "adb", "leidian"):
        label, testing = {"mumu": "MuMu 模拟器", "adb": "安卓设备（adb）", "leidian": "雷电模拟器"}[dev], True
    elif dev in ("dmm", "dmm-gaku", "dmm-win32") or (dev == "auto" and sys.platform == "win32"):
        label, testing = "Windows · DMM 版", False
    elif sys.platform == "darwin":
        label, testing = "Mac · PlayCover", False
    else:
        return _item(
            "platform", "游戏平台", False, "这个系统还不支持", "目前支持 Mac（PlayCover）和 Windows（DMM 版 / MuMu）"
        )
    suffix = "（测试中）" if testing else ""
    if sys.platform == "darwin" and dev in ("auto", "maatools") and not Path("/Applications/PlayCover.app").exists():
        return _item(
            "platform",
            "游戏平台",
            False,
            "没找到 PlayCover",
            "安装 hguandl 分支的 PlayCover，并在游戏设置里打开 maaTools",
        )
    if not probe:
        return _item(
            "platform", "游戏平台", None, f"{label}{suffix}：未检测连接", "请打开游戏并停在首页，点击「检测连接」"
        )
    try:
        if dev == "scrcpy":
            h, w, streaming = _scrcpy_probe()
            detail = "已连接实时预览" if streaming else "手机已连接，尚未验证游戏实时画面"
            return _item("platform", "游戏平台", True, f"{label}{suffix}：{detail}（{w}×{h}）")
        else:
            from hiro.devices import open_device

            d = open_device("dmm" if dev == "auto" and sys.platform == "win32" else None)
            diagnose_readiness = getattr(d, "diagnose_readiness", None)
            if callable(diagnose_readiness):
                report: Any = diagnose_readiness()
                live_wait = getattr(d, "_live_black_wait_s", None)
                non_live_wait = getattr(d, "_non_live_black_wait_s", None)
                d.close()
                ledger_summary = _read_dmm_ledger_summary()
                ledger_blocked = bool(ledger_summary and ledger_summary.get("status") in ("applying", "pending_verify"))
                detail = (
                    f"{label}{suffix}：UI树={'就绪' if report.ui_readable else '未就绪'}、"
                    f"抓帧={'就绪' if report.first_frame_valid else '未就绪'}"
                    + (f"({report.frame_source})" if report.frame_source else "")
                    + f"、虚拟输入={'就绪' if report.virtual_input_ready else '未就绪'}"
                    + f"、改名输入={'就绪' if report.text_input_ready else '未就绪'}"
                )
                if ledger_blocked and ledger_summary is not None:
                    ok_val = False
                    detail_msg = f"{detail}；组件账本处于 {ledger_summary['status']}，需先完成就绪验证或回滚"
                    next_msg = "请先完成候选组件就绪验证或回滚上一套可用组合"
                else:
                    ok_val = report.ready
                    detail_msg = (
                        detail if report.ready else f"{detail}（{'; '.join(report.errors) or '组件未完全就绪'}）"
                    )
                    next_msg = "" if report.ready else "请检查 GakuLoader / GakuAutoTools 版本、游戏窗口及本地令牌配置"
                it = _item(
                    "platform",
                    "游戏平台",
                    ok_val,
                    detail_msg,
                    next_msg,
                )
                readiness_info = {
                    "plugin_healthy": report.plugin_healthy,
                    "window_found": report.window_found,
                    "ui_readable": report.ui_readable,
                    "first_frame_valid": report.first_frame_valid,
                    "virtual_input_ready": report.virtual_input_ready,
                    "text_input_ready": report.text_input_ready,
                    "session_bound": report.session_bound,
                    "version": report.version,
                    "frame_source": report.frame_source,
                }
                if live_wait is not None:
                    readiness_info["live_black_wait_s"] = live_wait
                if non_live_wait is not None:
                    readiness_info["non_live_black_wait_s"] = non_live_wait
                it["readiness"] = readiness_info
                if ledger_summary is not None:
                    it["dmm_ledger"] = ledger_summary
                return it
            d.connect()
            img = d.screenshot()
            h, w = img.shape[:2]
            d.close()
    except Exception as e:  # noqa: BLE001 连不上的原因都转成白话
        if dev == "scrcpy":
            from hiro.devices.scrcpy import EmulatorUnsupported

            if isinstance(e, EmulatorUnsupported):  # N294
                return _item(
                    "platform",
                    "游戏平台",
                    False,
                    f"{label}{suffix}：连的是安卓模拟器，scrcpy 虚拟屏在模拟器上是白屏，不能用",
                    "MuMu 请把 HIRO_DEVICE 改成 mumu（雷电改成 leidian，其它模拟器改成 adb），然后完全退出初星助手再打开",
                )
            return _item(
                "platform",
                "游戏平台",
                False,
                f"{label}{suffix}：无法连接游戏（{e}）",
                "请安装 av、运行 python tools/assets/scrcpy_server.py，并确认 ADB 已授权",
            )
        if sys.platform == "win32" and _access_denied(e) and not _is_admin():
            # G3（11-26 Windows 小白验收）：DMM 版游戏以管理员身份运行，安装包装的初星助手是普通权限，PrintWindow 报 WinError 5。
            # 原来只显示技术原文，小白要自己关掉再右键「以管理员身份运行」；现在说清楚，界面据 need_admin 给「以管理员身份重新打开」按钮
            it = _item("platform", "游戏平台", False,
                       f"{label}{suffix}：游戏以管理员权限运行，当前助手权限不足，无法截取画面",
                       "请点击「以管理员身份重新打开」，并在系统提示中允许")  # fmt: skip
            it["need_admin"] = True
            return it
        if dev == "mumu":
            # N287：原来 MuMu 连不上也提示「请确认 DMM 版游戏已启动…」
            hint = "请确认 MuMu 模拟器和学マス已打开；多开时用 HIRO_EMULATOR_INSTANCE 指定实例号（MuMu 多开器里的编号）"
        elif dev in ("adb", "leidian"):
            hint = "请确认模拟器 / 设备已打开学マス，并用 HIRO_ADB 指定 adb 地址"
        else:
            hint = {
                "darwin": "请确认游戏已启动、使用 hguandl 分支 PlayCover 且已开启 maaTools",
                "win32": "请确认 DMM 版游戏已启动、窗口未最小化，并以管理员权限运行助手",
            }.get(sys.platform, "请确认游戏已启动")
        return _item("platform", "游戏平台", False, f"{label}{suffix}：无法连接游戏（{e}）", hint)
    if sys.platform == "darwin" and dev in (
        "auto",
        "maatools",
    ):  # 只有 PlayCover 要切全屏（LandscapeGuard 只管 maatools）
        from hiro.devices import mac_access

        if mac_access.trusted() is False:
            # N101（11-29 Mac G1r8）：横屏 LIVE 黑屏时要让游戏窗口进全屏（hiro.loop.landscape），需要「辅助功能」权限；
            # 原来向导不提，第一次 LIVE 黑屏 3 分钟后停机，原因只写 LOADING。连接这一步就要求开好，界面据 need_accessibility 给按钮
            it = _item("platform", "游戏平台", False,
                       f"{label}{suffix}：已连接，但初星助手还没有「辅助功能」权限（横屏 LIVE 要用它让游戏窗口进全屏）",
                       f"点「打开系统设置」，在{mac_access.HINT.split('，', 1)[0]}里打开「初星助手」；开好后会自动继续。"
                       f"{mac_access.STALE}，再点一次「打开系统设置」把它加回来并打开")  # fmt: skip
            it["need_accessibility"] = True
            return it
    return _item("platform", "游戏平台", True, f"{label}{suffix}：已连接，画面 {w}×{h}")


def _read_dmm_ledger_summary() -> dict | None:
    """只读读取 Windows DMM 组件安装账本摘要，用于 doctor 门禁诊断。"""
    try:
        ledger_path = _dmm_ledger_path()
        if not ledger_path.is_file():
            return None
        data = json.loads(ledger_path.read_text(encoding="utf-8"))
        return {
            "status": data.get("status"),
            "phase": data.get("phase") or data.get("status"),
            "tx_id": data.get("tx_id"),
            "manifest_id": data.get("manifest_id"),
            "active_combination_id": data.get("active_combination_id"),
            "previous_runtime_version": data.get("previous_runtime_version"),
            "runtime_version": data.get("runtime_version"),
            "verified_version": data.get("verified_version"),
            "verified_frame_source": data.get("verified_frame_source"),
            "recovery_required": bool(data.get("recovery_required", False)),
            "recovery_action": data.get("recovery_action") or "none",
            "pending_input_blocked": bool(data.get("pending_input_blocked", False)),
        }
    except Exception:  # noqa: BLE001
        return None


def _dmm_ledger_path() -> Path:
    from hiro.devices.dmm_components import LEDGER_FILENAME

    raw_dir = os.environ.get("HIRO_DMM_LEDGER_DIR", "").strip()
    if raw_dir:
        return Path(raw_dir) / LEDGER_FILENAME
    raw_home = os.environ.get("HIRO_HOME", "").strip()
    if raw_home:
        return Path(raw_home) / "dmm-ledger" / LEDGER_FILENAME
    home_path = ensure_home() / "dmm-ledger" / LEDGER_FILENAME
    if home_path.is_file():
        return home_path
    return Path.home() / ".hiro" / "dmm-ledger" / LEDGER_FILENAME


def _resolve_doctor_locale() -> tuple[str, str, str]:
    """Return (locale, source, error) without raising."""
    from hiro.cli import play_prefs

    try:
        loc, src = play_prefs.resolve_locale_from_settings(ensure_home())
        return loc, src, ""
    except ValueError as exc:
        return "invalid", "invalid", str(exc)


def _recovery_steps_for_stage(stage: str, *, locale: str, block_reason: str = "") -> list[str]:
    if stage == "not_installed":
        return [
            "运行只读预检：python -m hiro.devices.dmm_components preflight --locale zh-CN --json",
            "确认游戏已退出并备份待变更文件后再安装已核定的 Hosted 组合",
        ]
    if stage == "plugin_not_active":
        return [
            "通过 DMM Game Player 正常启动游戏，确认插件面板中 GakuAutoTools 与 GakuLocalify 同时激活",
            "关闭插件面板后重新运行 hiro doctor --probe 核对运行中会话证据",
        ]
    if stage == "resources_not_ready":
        return [
            "等待首次资源准备或翻译资源更新完成，不要删除或清空玩家数据目录",
            "如遇到未完成更新，先按 LocalifyDataTool status 提示恢复，再运行 hiro doctor --probe",
        ]
    if stage == "screen_unverified":
        return [
            "保持游戏画面清晰停留在首页，运行 hiro doctor --probe 或组件 verify 检查当前画面",
            "核对通过前普通自动任务保持阻断",
        ]
    if stage == "manual_required":
        if block_reason == "invalid_locale":
            return ["将 HIRO_DMM_LOCALE 或 settings.json 中的 dmm_locale 改为 'ja' 或 'zh-CN'"]
        if locale == "ja":
            return [
                "检查是否存在未收口事务、冲突文件或未知版本状态",
                "若要保持汉化游玩，请切换为 zh-CN；若要日文自动化，请先备份并停用汉化插件",
            ]
        return [
            "检查组件账本与冲突清单，不要强行覆盖玩家改动过的文件",
            "退出游戏与任务后执行 recover / rollback 或按 docs/dmm-zh-coexistence.md 人工接管",
        ]
    return []


def _inspect_zh_resources_ready(
    *,
    game_dir: Path | None = None,
    local_root: Path | None = None,
) -> bool | None:
    """只读核查真实 Localify 资源目录；未找到可核查目录时返回 None（绝不凭插件健康或账本状态伪造 True）。"""
    from hiro.devices.dmm_components import discover_dmm_game_dir
    from hiro.devices.localify_migration import inspect_resource_readiness

    cand_roots: list[Path] = []
    if local_root is not None:
        cand_roots.append(Path(local_root))
    else:
        gdir = Path(game_dir) if game_dir is not None else discover_dmm_game_dir()
        if gdir is not None and gdir.is_dir():
            cand_roots.extend((gdir / "GakuLoader", gdir / "gakumas-local"))
    checked = next((r for r in cand_roots if (r / "PluginData" / "gakumas.localify").is_dir()), None)
    if checked is None:
        return None
    return bool(inspect_resource_readiness(checked).ready)


def build_dmm_diagnosis(
    *,
    probe: bool = False,
    platform_item: dict | None = None,
    ledger_summary: dict | None = None,
    locale: str | None = None,
    locale_source: str = "",
    locale_error: str = "",
    game_dir: Path | None = None,
    local_root: Path | None = None,
) -> dict:
    """构建脱敏后的安装级 / 会话级 / 任务级 DMM 诊断报告。"""
    from hiro.devices.dmm_components import (
        DMM_STAGE_LABELS,
        classify_dmm_stage,
        redact_diagnostic_payload,
    )

    if locale is None:
        eff_locale, eff_source, eff_err = _resolve_doctor_locale()
    else:
        eff_locale, eff_source, eff_err = locale, locale_source or "explicit", locale_error

    ledger_error = False
    if ledger_summary is None:
        lp = _dmm_ledger_path()
        if lp.is_file():
            ledger = _read_dmm_ledger_summary()
            if ledger is None:
                ledger_error = True
        else:
            ledger = None
    else:
        ledger = ledger_summary
    ledger_phase = (
        "blocked_recovery"
        if ledger_error
        else str((ledger or {}).get("phase") or (ledger or {}).get("status") or "unmanaged")
    )
    recovery_req = True if ledger_error else bool((ledger or {}).get("recovery_required", False))
    pending_input = bool((ledger or {}).get("pending_input_blocked", False))
    readiness = (platform_item or {}).get("readiness") if isinstance(platform_item, dict) else None

    version_changes: list[str] = []
    if ledger:
        prev_v = str(ledger.get("previous_runtime_version") or "").strip()
        cur_v = str(ledger.get("verified_version") or ledger.get("runtime_version") or "").strip()
        if prev_v or cur_v:
            if prev_v and cur_v and prev_v != cur_v:
                version_changes.append(f"{prev_v}->{cur_v}")
            elif cur_v:
                version_changes.append(cur_v)

    if eff_err or eff_locale not in ("ja", "zh-CN"):
        stage = "manual_required"
        label = DMM_STAGE_LABELS[stage]
        steps = _recovery_steps_for_stage(stage, locale=eff_locale, block_reason="invalid_locale")
        return redact_diagnostic_payload(
            {
                "schema_version": 1,
                "redacted": True,
                "locale": eff_locale,
                "locale_source": eff_source,
                "stage": stage,
                "stage_label": label,
                "install": {
                    "phase": ledger_phase,
                    "stage": stage,
                    "stage_label": label,
                    "manifest_id": (ledger or {}).get("manifest_id"),
                    "active_combination_id": (ledger or {}).get("active_combination_id"),
                    "version_changes": version_changes,
                    "block_reason": "invalid_locale",
                    "recovery_steps": steps,
                },
                "session": {
                    "checked": bool(probe and readiness is not None),
                    "stage": stage,
                    "stage_label": label,
                    "plugin_healthy": None,
                    "resource_ready": None,
                    "screen_verified": None,
                    "block_reason": "invalid_locale",
                    "recovery_steps": steps,
                },
                "task": {
                    "allowed": False,
                    "stage": stage,
                    "stage_label": label,
                    "failure_stage": "config",
                    "block_reason": "invalid_locale",
                    "recovery_steps": steps,
                },
                "counts": {
                    "conflicts": 0,
                    "non_jp_conflicts": 0,
                    "modified_paths": 0,
                    "missing_capabilities": 0,
                },
            }
        )

    plugin_active: bool | None = None
    resources_ready: bool | None = (
        _inspect_zh_resources_ready(game_dir=game_dir, local_root=local_root) if eff_locale == "zh-CN" else None
    )
    screen_verified: bool | None = None
    if isinstance(readiness, dict):
        plugin_active = bool(readiness.get("plugin_healthy"))
        screen_verified = bool(readiness.get("first_frame_valid") and readiness.get("session_bound"))

    install_tasks_ok = (
        ledger_phase in ("unmanaged", "committed", "rolled_back") and not recovery_req and not pending_input
    )
    install_stage, install_label = classify_dmm_stage(
        phase=ledger_phase,
        locale=eff_locale,
        tasks_allowed=install_tasks_ok,
        recovery_required=recovery_req,
        pending_input_blocked=pending_input,
        plugin_active=True if ledger_phase == "committed" else None,
        resources_ready=resources_ready,
        screen_verified=True if ledger_phase == "committed" else None,
    )
    install_block = ""
    if ledger_error:
        install_block = "corrupt_ledger"
    elif ledger_phase not in ("unmanaged", "committed", "rolled_back"):
        install_block = f"ledger_phase:{ledger_phase}"
    elif recovery_req:
        install_block = "recovery_required"
    elif pending_input:
        install_block = "pending_input_active"
    elif install_stage == "not_installed":
        install_block = "not_installed"
    elif install_stage == "resources_not_ready":
        install_block = "resources_not_ready"

    if not probe or not isinstance(readiness, dict):
        if not install_tasks_ok:
            session_stage = install_stage
            session_block = install_block
        elif probe and isinstance(platform_item, dict) and platform_item.get("ok") is False:
            session_stage = "screen_unverified"
            session_block = "probe_failed"
        elif eff_locale == "zh-CN":
            if resources_ready is False:
                session_stage = "resources_not_ready"
                session_block = "resources_not_ready"
            elif install_stage == "not_installed" and resources_ready is None:
                session_stage = "not_installed"
                session_block = "not_installed"
            else:
                session_stage = "screen_unverified"
                session_block = "not_probed"
        else:
            session_stage = install_stage
            session_block = "not_probed"
        session_label = DMM_STAGE_LABELS[session_stage]
    elif not plugin_active:
        session_stage, session_label = "plugin_not_active", DMM_STAGE_LABELS["plugin_not_active"]
        session_block = "plugin_not_active"
    elif resources_ready is False or install_stage == "resources_not_ready":
        session_stage, session_label = "resources_not_ready", DMM_STAGE_LABELS["resources_not_ready"]
        session_block = "resources_not_ready"
    elif not screen_verified:
        session_stage, session_label = "screen_unverified", DMM_STAGE_LABELS["screen_unverified"]
        session_block = "screen_unverified"
    else:
        session_stage, session_label = classify_dmm_stage(
            phase=ledger_phase,
            locale=eff_locale,
            tasks_allowed=install_tasks_ok,
            recovery_required=recovery_req,
            pending_input_blocked=pending_input,
            plugin_active=plugin_active,
            resources_ready=resources_ready,
            screen_verified=screen_verified,
        )
        session_block = "" if session_stage == "ready" else install_block or session_stage

    if not install_tasks_ok or install_stage == "manual_required":
        task_stage, task_label = install_stage, install_label
        failure_stage = "install"
        task_block = install_block or install_stage
    elif session_stage != "ready":
        task_stage, task_label = session_stage, session_label
        failure_stage = "install" if (install_stage != "ready" and install_stage == task_stage) else "session"
        task_block = session_block or session_stage
    else:
        task_stage, task_label = "ready", DMM_STAGE_LABELS["ready"]
        failure_stage = ""
        task_block = ""

    task_allowed = bool(
        install_tasks_ok
        and task_stage == "ready"
        and (
            (platform_item is None and not probe)
            or (isinstance(platform_item, dict) and platform_item.get("ok") is not False)
        )
    )

    install_steps = _recovery_steps_for_stage(install_stage, locale=eff_locale, block_reason=install_block)
    session_steps = _recovery_steps_for_stage(session_stage, locale=eff_locale, block_reason=session_block)
    task_steps = _recovery_steps_for_stage(task_stage, locale=eff_locale, block_reason=task_block)

    payload = {
        "schema_version": 1,
        "redacted": True,
        "locale": eff_locale,
        "locale_source": eff_source,
        "stage": task_stage,
        "stage_label": task_label,
        "install": {
            "phase": ledger_phase,
            "stage": install_stage,
            "stage_label": install_label,
            "manifest_id": (ledger or {}).get("manifest_id"),
            "active_combination_id": (ledger or {}).get("active_combination_id"),
            "version_changes": version_changes,
            "block_reason": install_block,
            "recovery_steps": install_steps,
        },
        "session": {
            "checked": bool(probe and isinstance(readiness, dict)),
            "stage": session_stage,
            "stage_label": session_label,
            "plugin_healthy": plugin_active,
            "resource_ready": resources_ready,
            "screen_verified": screen_verified,
            "block_reason": session_block,
            "recovery_steps": session_steps,
        },
        "task": {
            "allowed": task_allowed,
            "stage": task_stage,
            "stage_label": task_label,
            "failure_stage": failure_stage,
            "block_reason": task_block,
            "recovery_steps": task_steps,
        },
        "counts": {
            "conflicts": 0,
            "non_jp_conflicts": 0,
            "modified_paths": 0,
            "missing_capabilities": 0,
        },
    }
    return redact_diagnostic_payload(payload)


def _dmm_locale_item(diagnosis: dict) -> dict | None:
    """仅在显式配置了 HIRO_DMM_LOCALE / dmm_locale 或存在 DMM 组件账本时输出，保持默认全新安装精简。"""
    has_env = bool((os.environ.get("HIRO_DMM_LOCALE") or "").strip())
    st = _settings()
    has_setting = bool(str(st.get("dmm_locale") or "").strip())
    has_ledger = _dmm_ledger_path().is_file()
    if not (has_env or has_setting or has_ledger):
        return None
    loc = diagnosis.get("locale")
    label = diagnosis.get("stage_label") or "需要人工接管"
    if loc not in ("ja", "zh-CN"):
        return _item(
            "dmm_locale",
            "DMM 界面语言",
            False,
            f"配置值无效（状态：{label}）",
            "将 HIRO_DMM_LOCALE 或 settings.json 的 dmm_locale 设为 'ja' 或 'zh-CN'",
            optional=False,
        )
    loc_name = "简体中文（GakuLocalify）" if loc == "zh-CN" else "日文原版"
    src_name = {"env": "环境变量", "settings": "桌面设置", "default": "默认"}.get(
        str(diagnosis.get("locale_source") or ""), "默认"
    )
    ok_val: bool | None = (
        True if diagnosis.get("stage") == "ready" else (False if diagnosis.get("stage") == "manual_required" else None)
    )
    steps = (diagnosis.get("task") or {}).get("recovery_steps") or []
    return _item(
        "dmm_locale",
        "DMM 界面语言",
        ok_val,
        f"{loc_name}（来源：{src_name}，状态：{label}）",
        steps[0] if steps else "",
        optional=(loc == "ja" and ok_val is not False),
    )


def _access_denied(e: BaseException) -> bool:
    """截图 / 发输入被系统拒绝（WinError 5：拒绝访问，DMM 游戏比初星助手权限高时就是这个）。"""
    text = str(e)
    return isinstance(e, PermissionError) or "WinError 5]" in text or "错误码 5）" in text or "拒绝访问" in text


def _is_admin() -> bool:
    """当前进程是不是管理员（Windows；判断不了时当作不是）。"""
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())  # pyright: ignore[reportAttributeAccessIssue]
    except Exception:  # noqa: BLE001
        return False


def _settings() -> dict:
    try:
        return json.loads((ensure_home() / "settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _model() -> dict:
    st = _settings()
    p = st.get("provider") or "deepseek"  # 缺省 DeepSeek
    if p == "none":
        return _item(
            "model",
            "AI 模型",
            False,
            "未启用模型（仅使用页面功能与规则算法）",
            "可前往「设置 → AI 模型」配置（可选）",
            optional=True,
        )
    if p == "deepseek" and not st.get("has_key"):
        return _item(
            "model",
            "AI 模型",
            False,
            "未填写 API Key（仅使用页面功能与规则算法）",
            "可前往「设置 → AI 模型」填写 DeepSeek API Key（可选）",
            optional=True,
        )
    return _item("model", "AI 模型", True, f"已选 {PROVIDERS.get(p, p)}", optional=True)


def _secrets() -> dict:
    try:
        names = json.loads((ensure_home() / "secrets.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        names = []
    if {"game-account", "game-password"} <= set(names):
        return _item("secrets", "游戏账号密码", True, "已保存（仅用于掉线自动重登）", optional=True)
    return _item(
        "secrets",
        "游戏账号密码",
        False,
        "未保存（掉线时需手动登录）",
        "可前往「设置 → 游戏与账号」填写（可选）",
        optional=True,
    )


def _game_settings() -> dict:
    meta, rows = open_store().latest("game_settings")
    if meta is None:
        return _item(
            "game_settings",
            "游戏快进设置",
            None,
            "尚未检查快进与跳过演出开关",
            "游戏停在首页时前往「资料库 → 扫描」执行检查",
        )
    # want：要的状态（check_settings.goals；旧记录没有时按要 ON；None = 不管）
    off = [r["item"] for r in rows if r["state"] is not None and r.get("want", "ON") not in (None, r["state"])]
    unknown = [r["item"] for r in rows if r["state"] is None]
    if off:
        return _item(
            "game_settings",
            "游戏快进设置",
            False,
            f"需调整项：{'、'.join(off)}（{meta['scanned_at'][5:16]} 检查）",
            "游戏停在首页时前往「资料库 → 游戏设置」点击「一键修正」",
        )
    if unknown:
        return _item("game_settings", "游戏快进设置", None, f"未读取项：{'、'.join(unknown)}", "游戏停在首页时重新检查")
    return _item("game_settings", "游戏快进设置", True, f"5 项均符合要求（{meta['scanned_at'][5:16]} 检查）")


def _catalog() -> dict:
    p = ensure_home() / "catalog" / "catalog.ja.json"
    if not p.is_file():
        return _item("catalog", "游戏资料库", False, "尚未下载", "请前往「设置 → 运行环境」点击「更新资料库」")
    try:
        n = len(json.loads(p.read_text(encoding="utf-8")).get("cards") or {})
    except (OSError, ValueError):
        return _item("catalog", "游戏资料库", False, "文件损坏", "请前往「设置 → 运行环境」重新更新资料库")
    return _item("catalog", "游戏资料库", True, f"已下载（{n} 张技能卡）")


def _scan() -> dict:
    st = open_store()
    done = [SCAN_NAMES[k] for k in SCAN_NAMES if st.latest(k)[0] is not None]
    if not done:
        return _item("scan", "账号信息", False, "尚未扫描账号资料", "请前往「资料库 → 扫描」执行首次扫描")
    return _item("scan", "账号信息", True, f"已扫描：{'、'.join(done)}")


def _plugins() -> dict | None:
    """2026-11-25 插件架构：配了 strategy.json 时核对里面的插件都装了、能用（契约版本对得上）。没配时不出这一项。"""
    from hiro import plugins
    from hiro.cli.cmd_plugins import config_path
    from hiro.strategy import load

    path = config_path()
    if not path.is_file():
        return None
    cfg = load(path)
    want = cfg.referenced_plugins()
    bad = []
    from hiro.plugins_external import use_home

    with use_home(path.parent):  # 外部插件（advisors.json）按这个数据目录找
        for kind, pid in want:
            if plugins.get_by_id(kind, pid) is None:
                why = next((x.error for x in plugins.available(kind) if x.id == pid), None) or "没装"
                bad.append(f"{pid}（{why}）")
    problems = bad + list(cfg.warnings)
    if problems:
        return _item(
            "plugins",
            "插件",
            False,
            "strategy.json 里有用不了的插件：" + "；".join(problems) + "，相关决策点会用内置逻辑",
            "运行 hiro plugins list 查已装插件，装好或从 strategy.json 里去掉",
            optional=True,
        )
    return _item("plugins", "插件", True, f"strategy.json 里配的 {len(want)} 个插件都能用", optional=True)


def _schedule_templates() -> dict | None:
    """使用者日程模板（HIRO_HOME/schedule-templates.json 或 HIRO_SCHEDULE_TEMPLATES）：有才出这一项，写错的地方列出来。"""
    from hiro.state import schedule_templates as stt

    paths = stt.user_paths()
    if not paths:
        return None
    files = [stt.read_file(p) for p in paths]
    problems = [f"{Path(f.path).name}：{x}" for f in files for x in [*f.errors, *f.warnings]]
    if problems:
        return _item(
            "schedule_templates",
            "日程模板",
            False,
            f"有 {len(problems)} 处写得不对："
            + "；".join(problems[:3])
            + ("…" if len(problems) > 3 else "")
            + "，这几处按内置规则",
            "运行 hiro schedule check 看全部问题，照 docs/schedule-templates.md 改",
            optional=True,
        )
    names = "、".join(f.name or Path(f.path).name for f in files)
    return _item("schedule_templates", "日程模板", True, f"用你的日程模板：{names}", optional=True)


def _vision_installed() -> bool:
    try:
        import Vision  # noqa: F401  # pyright: ignore[reportMissingImports]  # 只有 macOS 有（pyobjc）
    except ImportError:
        return False
    return True


def _ocr() -> dict:
    """现在用哪个文字识别后端。不真的启动 SIMD 辅助进程（doctor 要快）：只看文件和 .NET 在不在，和 hiro.vision.ocr.engine() 的 auto 规则对应。"""
    from hiro.vision import simd_deps

    want = (os.environ.get("HIRO_OCR") or "auto").strip().lower()
    if want != "auto":
        return _item("ocr", "文字识别", True, f"按 HIRO_OCR={want} 固定用 {want}", optional=True)
    if sys.platform == "darwin":
        # 和 engine() 的 auto 规则一致：Mac 也先 SIMD（#182），没装好用 Apple Vision，再不行 RapidOCR
        if (why := simd_deps.unusable_reason(simd_deps.deps_dir())) is None:
            return _item("ocr", "文字识别", True, "SIMD OCR（PP-OCRv6 · Metal 加速）", optional=True)
        if not _vision_installed():
            return _item(
                "ocr", "文字识别", True, f"RapidOCR（SIMD 未就绪：{why}；未检测到 Apple Vision）", optional=True
            )
        return _item("ocr", "文字识别", True, f"Apple Vision（系统自带；SIMD 未就绪：{why}）", optional=True)
    if sys.platform != "win32":
        return _item("ocr", "文字识别", True, "RapidOCR", optional=True)
    if (why := simd_deps.unusable_reason(simd_deps.deps_dir())) is None:
        return _item("ocr", "文字识别", True, "SIMD OCR（PP-OCRv6 · Vulkan 加速）", optional=True)
    return _item(
        "ocr",
        "文字识别",
        False,
        f"RapidOCR（备用模式，SIMD 未就绪：{why}）",
        "可在「设置 → 运行环境」重装运行环境以尝试安装 SIMD，不装亦可正常使用",
        optional=True,
    )


# 识别用的游戏原图（tools/assets/game_images.py 下载，Release game-images-b9577da）：每类至少多少张才算装全。
# 正常是 技能卡 1916 / 偶像卡 504 / 饮料 29；下载中断时常见某一类是空的或缺一大截（12-03 群友：选饮料、选卡全部认不出）
GAME_IMAGE_MIN = {"skill_cards": 1000, "idol_cards": 300, "drinks": 20}
GAME_IMAGE_NAMES = {"skill_cards": "技能卡", "idol_cards": "偶像卡", "drinks": "饮料"}
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp")


def _game_data_root() -> Path:
    """和任务里识别读的是同一个目录：环境变量优先，没设时同任务启动时补的缺省（hiro.cli.paths.runtime_env，CodeRabbit #373）。"""
    from hiro.cli.paths import REPO

    raw = os.environ.get("HIRO_KAA_GAME_DATA")
    return Path(raw) if raw else REPO / "resources" / "game_data"


def _game_images() -> dict:
    root = _game_data_root()
    counts = {}
    for cat in GAME_IMAGE_MIN:
        d = root / cat
        counts[cat] = sum(1 for p in d.iterdir() if p.suffix.lower() in IMAGE_EXT) if d.is_dir() else 0
    short = [GAME_IMAGE_NAMES[c] for c, n in counts.items() if n < GAME_IMAGE_MIN[c]]
    summary = "、".join(f"{GAME_IMAGE_NAMES[c]} {n} 张" for c, n in counts.items())
    if short:
        item = _item(
            "game_images",
            "识别用的游戏原图",
            False,
            f"{'、'.join(short)}的原图没装全（{summary}）：选卡、选饮料等画面会认不出",
            "请前往「设置 → 运行环境」点「重装运行环境」重新下载（约 125 MB，网络不好时开着代理）",
        )
    else:
        item = _item("game_images", "识别用的游戏原图", True, summary)
    item["counts"] = counts
    item["path"] = str(root)
    return item


@command(
    "doctor",
    Risk.READ,
    "自检：Python 环境、游戏平台、游戏声音、模型、账号密码、资料库、账号扫描、文字识别后端，每项给原因和下一步。--probe 真的连一次游戏（只读截图）。",
    args=(
        Arg("--probe", "真的连一次游戏，截一张图", type="bool"),
        Arg(
            "--ask-accessibility",
            "macOS：申请「辅助功能」权限（系统弹窗并把初星助手加进列表），再打开系统设置的辅助功能页",
            type="bool",
        ),
    ),
)
def _doctor(a: dict) -> dict:
    if a.get("ask_accessibility"):
        from hiro.devices import mac_access

        return {"accessibility": mac_access.ask()}
    platform_item = _platform(a["probe"])
    diagnosis = build_dmm_diagnosis(
        probe=a["probe"],
        platform_item=platform_item,
        ledger_summary=platform_item.get("dmm_ledger") if isinstance(platform_item, dict) else None,
    )
    items = [
        _python(),
        platform_item,
        _item(
            "sound",
            "游戏声音",
            None,
            "程序看不到游戏里的声音设置",
            "在游戏里打开设置 → 声音，把 BGM、语音、效果音都关掉（不用动电脑的音量）",
        ),
        _game_settings(),
        _model(),
        _secrets(),
        _catalog(),
        _scan(),
        _ocr(),
        _game_images(),
    ]
    if (loc_item := _dmm_locale_item(diagnosis)) is not None:
        items.append(loc_item)
    if (pl := _plugins()) is not None:
        items.append(pl)
    if (sc := _schedule_templates()) is not None:
        items.append(sc)
    ready = all(i["ok"] is not False for i in items if not i["optional"] and i["id"] not in ("scan",))
    return {"items": items, "ready": ready, "dmm_diagnosis": diagnosis}
