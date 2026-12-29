"""桌面选择的育成设备；未选择时保留原有环境变量入口。"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from hiro.cli.home import hiro_home

logger = logging.getLogger(__name__)
_STARTUP_KEYS = ("HIRO_DEVICE", "HIRO_ADB", "HIRO_SCRCPY_DISPLAY", "HIRO_SCRCPY_START_APP")
_startup: dict[str, str] | None = None

ANDROID = ("scrcpy", "adb", "mumu", "leidian")
LABELS = {
    "auto": "自动（沿用启动设置）",
    "scrcpy": "Android · scrcpy 虚拟屏（推荐）",
    "adb": "Android · ADB 主屏（不推荐）",
    "mumu": "MuMu 模拟器",
    "leidian": "雷电模拟器",
    "dmm": "Windows · DMM",
    "maatools": "Mac · PlayCover MaaTools",
}


def validate(value: dict) -> dict:
    backend, serial = value.get("backend"), value.get("serial") or ""
    if backend not in LABELS or not isinstance(serial, str):
        raise ValueError("请选择支持的设备类型")
    if serial and (not re.fullmatch(r"[A-Za-z0-9_.:\[\]%-]+", serial) or serial.startswith("-")):
        raise ValueError("ADB 序列号或地址格式不正确")
    if backend in ("scrcpy", "adb") and not serial:
        raise ValueError("请明确选择一台 Android 设备")
    if backend not in ANDROID:
        serial = ""
    return {"backend": backend, "serial": serial}


def load(home: Path | None = None) -> dict | None:
    p = (home or hiro_home()) / "device.json"
    if not p.is_file():
        return None
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("设备配置必须是对象")
        target = validate(raw)
    except ValueError as exc:
        logger.warning("育成设备配置无效，沿用启动设置：%s", exc)
        return None
    return None if target["backend"] == "auto" else target


def current(env=None, home: Path | None = None) -> dict:
    env = os.environ if env is None else env
    target = load(home)
    return {
        **(target or {"backend": env.get("HIRO_DEVICE") or "auto", "serial": env.get("HIRO_ADB") or ""}),
        "automatic": target is None,
    }


def _startup_settings() -> dict[str, str]:
    global _startup
    if _startup is None:
        _startup = {key: os.environ[key] for key in _STARTUP_KEYS if key in os.environ}
    return _startup


def _set_device_settings(env, settings: dict[str, str]) -> None:
    for key in _STARTUP_KEYS:
        if key in settings:
            env[key] = settings[key]
        else:
            env.pop(key, None)


def service_env() -> dict[str, str]:
    """还原启动时的设备环境变量，供后台服务恢复自动模式使用。"""
    env = os.environ.copy()
    _set_device_settings(env, _startup_settings())
    return env


def _apply_settings(env, settings: dict[str, str]) -> None:
    defaults = {"HIRO_SCRCPY_DISPLAY": "virtual", "HIRO_SCRCPY_START_APP": "1"}
    if any((env.get(key) or defaults.get(key)) != (settings.get(key) or defaults.get(key)) for key in _STARTUP_KEYS):
        env.pop("HIRO_SCRCPY_SESSION", None)
        env.pop("HIRO_SCRCPY_SESSION_OWNER", None)
    _set_device_settings(env, settings)


def apply_selected(home: Path | None = None, env=None) -> None:
    if env is None and os.environ.get("HIRO_JOB_ID"):
        return  # Job 已固定设备，不能让运行中变化的 device.json 覆盖它
    if env is None:
        env, settings = os.environ, _startup_settings().copy()
    else:
        settings = {key: env[key] for key in _STARTUP_KEYS if key in env}
    target = load(home)
    if target is None:
        return
    settings["HIRO_DEVICE"] = target["backend"]
    if target["serial"]:
        settings["HIRO_ADB"] = target["serial"]
    if target["backend"] == "scrcpy":
        settings.update(HIRO_SCRCPY_DISPLAY="virtual", HIRO_SCRCPY_START_APP="1")
    _apply_settings(env, settings)


def save(home: Path, target: dict) -> None:
    home.mkdir(parents=True, exist_ok=True)
    p = home / "device.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(target, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)
    apply_selected(home)


def parse_adb_devices(text: str) -> list[dict]:
    rows = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 2 or parts[1] not in ("device", "offline", "unauthorized", "no"):
            continue
        fields = dict(p.split(":", 1) for p in parts[2:] if ":" in p)
        rows.append({"serial": parts[0], "state": parts[1], "name": fields.get("model", parts[0]).replace("_", " ")})
    return rows


def _find_adb(env=None) -> str | None:
    from .adb import find_adb

    return find_adb(env)  # 和 ScrcpyDevice / AdbDevice 同一条规则（#414）


def _annotate_mumu_devices(rows: list[dict], env=None) -> list[dict]:
    from . import mumu

    if not rows:
        return rows
    has_loopback = any(row["serial"].startswith(("127.0.0.1:", "localhost:")) for row in rows)
    info_by_serial = mumu.instances(env) if has_loopback else {}
    out = []
    for row in rows:
        item = dict(row)
        serial = item["serial"]
        info = info_by_serial.get(serial)
        if info is None and serial.startswith("localhost:"):
            info = info_by_serial.get("127.0.0.1:" + serial.removeprefix("localhost:"))
        if info is not None:
            idx, inst_name = info["index"], info.get("name") or ""
            item["name"] = f"MuMu 实例 {idx}（{inst_name}）" if inst_name else f"MuMu 实例 {idx}"
            item["backend"] = "mumu"
        elif (idx := mumu.instance_from_serial(serial)) is not None:
            raw_name = item["name"]
            item["name"] = f"MuMu 实例 {idx}（{raw_name}）" if raw_name and raw_name != serial else f"MuMu 实例 {idx}"
            item["backend"] = "mumu"
        out.append(item)
    return out


def discover(env=None) -> dict:
    env = os.environ if env is None else env
    adb = _find_adb(env)
    rows, error = [], ""
    if adb:
        try:
            result = subprocess.run(
                [adb, "devices", "-l"],
                capture_output=True,
                timeout=10,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if result.returncode:
                error = (result.stderr or result.stdout).decode("utf-8", "replace").strip()
            else:
                rows = _annotate_mumu_devices(parse_adb_devices(result.stdout.decode("utf-8", "replace")), env)
        except (OSError, subprocess.TimeoutExpired) as exc:
            error = f"ADB 设备搜索失败：{exc}"
    else:
        error = "未找到 adb；请安装 platform-tools 并加入 PATH，或指定 HIRO_ADB_PATH。"
    backends = [
        {
            "id": key,
            "name": label,
            "available": key == "auto"
            or key in ANDROID
            or (key == "dmm" and sys.platform == "win32")
            or (key == "maatools" and sys.platform == "darwin"),
        }
        for key, label in LABELS.items()
    ]
    return {"current": current(env), "backends": backends, "devices": rows, "search_error": error}


def select(manager, body: dict) -> dict:
    from hiro.cli.jobs import LIVE

    from .scrcpy_session import find_active_session, is_scrcpy_device

    target = validate(body)
    if manager.current is not None and manager.current.state in (*LIVE, "stopping"):
        raise ValueError("有任务正在使用设备，请先结束或停止任务再切换")
    if is_scrcpy_device():
        # 视频断开（alive=False）的会话也要拿到：只按有没有画面 / 操作连接拒绝，视频故障本身不挡切换（#414 CodeRabbit）
        found = find_active_session(include_dead=True)
        if found is not None and found[1].get("clients"):
            raise ValueError("当前设备仍有画面或操作连接，请先停止串流或结束设备操作再切换")
    if target["backend"] == "auto":
        (manager.home / "device.json").unlink(missing_ok=True)
        _apply_settings(os.environ, _startup_settings())
        return {"current": current(home=manager.home)}
    found = discover()
    backend = next(b for b in found["backends"] if b["id"] == target["backend"])
    if not backend["available"]:
        raise ValueError("当前操作系统不支持这个设备后端")
    if target["backend"] in ANDROID and target["serial"]:
        row = next((row for row in found["devices"] if row["serial"] == target["serial"]), None)
        if row is not None and row["state"] != "device":
            raise ValueError("设备离线或尚未授权 USB 调试，请连接并授权后重搜")
        if row is None and ":" not in target["serial"]:
            raise ValueError("搜索结果中没有这台设备，请重新搜索")
    save(manager.home, target)
    return {"current": {**target, "automatic": False}}


RESTART_MESSAGE = "检测到已有游戏，建议在虚拟屏重建游戏。"


def prepare(*, confirm_restart: bool = False) -> dict:
    from .base import DeviceUnavailable
    from .scrcpy import ScrcpyDevice
    from .scrcpy_session import _rpc_once, acquire_session, close_session, find_active_session, is_scrcpy_device

    if not is_scrcpy_device():
        return {"prepared": False}
    device = ScrcpyDevice()
    device._select_device()
    # 模拟器不开虚拟屏（N294）：在 force-stop / 关会话之前就拒绝，什么都不动（#414 CodeRabbit：原来先关了游戏才发现连不上）
    device.check_emulator()
    found = find_active_session(serial=device.serial, include_dead=True)
    tasks = device._game_tasks()
    on_target = (
        found is not None
        and found[1].get("alive") is not False
        and all(display == found[1].get("display_id") for _, display in tasks)
    )
    if tasks and not on_target:
        if not confirm_restart:
            return {
                "prepared": False,
                "confirmation_required": True,
                "message": RESTART_MESSAGE,
                "serial": device.serial,
            }
        if found is not None:
            if found[1].get("clients"):
                raise DeviceUnavailable("当前设备仍有画面或操作连接，请先结束连接再重建游戏")
            close_session(found[0], close_app=True)
        else:
            device._adb("shell", "am", "force-stop", device.package)
        # force-stop 返回时，系统可能还未从任务列表移除旧 Activity。
        deadline = time.monotonic() + 3.0
        while device._game_tasks():
            if time.monotonic() >= deadline:
                raise DeviceUnavailable("等待旧游戏退出超时")
            time.sleep(0.1)
    elif found is not None and found[1].get("alive") is False:
        close_session(found[0], close_app=False)
    _path, info, created = acquire_session(pin=True, persistent=True)
    if not created:
        response = _rpc_once(info, {"op": "prepare_app"}, timeout=20)
        if not response.get("ok"):
            raise DeviceUnavailable(response.get("error") or "虚拟屏游戏启动失败")
    return {"prepared": True, "created": created, "serial": info["serial"]}
