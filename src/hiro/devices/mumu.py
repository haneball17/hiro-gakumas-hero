"""MuMu 12 的 adb 和端口自动查找（HIRO_DEVICE=mumu 用；N287，12-08 Windows MuMu 新用户实机）。

从 Release 装的 MuMu 用户一般 PATH 里没有 adb，也不知道实例的 adb 端口。原来新设备层把 mumu 当普通 adb：
只找 HIRO_ADB_PATH / PATH 里的 adb，地址缺省 127.0.0.1:5555，HIRO_EMULATOR_INSTANCE 没人用——设了 HIRO_DEVICE=mumu 也连不上。

    HIRO_ADB                 adb 地址（设了就用，不再查）
    HIRO_ADB_PATH            adb 可执行文件（设了就用）
    HIRO_EMULATOR_INSTANCE   MuMu 实例号（多开器里的编号，缺省 0）
    HIRO_MUMU_DIR            MuMu 程序目录（放 adb.exe / MuMuManager.exe 的那层，比如 …\\MuMu\\nx_main）
    HIRO_MUMU_MANAGER        MuMuManager.exe 路径

查找顺序：
- 安装目录：HIRO_MUMU_DIR → HIRO_MUMU_MANAGER / HIRO_ADB_PATH 所在目录 → 注册表卸载项里 MuMu 的 InstallLocation（\\nx_main、\\shell）
  → 常见位置（新版 Netease\\MuMu\\nx_main、MuMu 12 的 Netease\\MuMuPlayer\\nx_main、更早的 MuMuPlayer-12.0\\shell）。
- adb：HIRO_ADB_PATH → MuMu 自带的 adb.exe（和模拟器同版本，不会互相顶掉 adb server）→ PATH 里的 adb → "adb"。
- 地址：HIRO_ADB → MuMuManager info -v <实例> 的 adb_host_ip:adb_port → 按 MuMu 12 规则 127.0.0.1:(16384 + 32·实例号)。
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterable, Mapping
from pathlib import PurePath, PurePosixPath, PureWindowsPath

logger = logging.getLogger(__name__)

COMMON_DIRS = (
    r"C:\Program Files\Netease\MuMu\nx_main",  # 新版 MuMu（12-08 实机这台）
    r"C:\Program Files\Netease\MuMuPlayer\nx_main",  # MuMu 12（4.x 起）
    r"C:\Program Files\Netease\MuMuPlayer-12.0\shell",  # MuMu 12 旧版目录
)
SUBDIRS = ("nx_main", "shell")
BASE_PORT, PORT_STEP = 16384, 32  # MuMu 12 实例 N 的 adb 端口 = 16384 + 32·N


def instance(env: Mapping[str, str] | None = None) -> int:
    env = env if env is not None else os.environ
    try:
        return int(env.get("HIRO_EMULATOR_INSTANCE") or 0)
    except ValueError:
        return 0


def registry_locations() -> list[str]:
    """注册表卸载项里 DisplayName 含 MuMu 的 InstallLocation（读不到 / 不是 Windows 返回 []）。"""
    if sys.platform != "win32":
        return []
    try:
        import winreg
    except ImportError:
        return []
    out: list[str] = []
    roots = (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    )
    for root, path in roots:
        try:
            with winreg.OpenKey(root, path) as key:
                for i in range(winreg.QueryInfoKey(key)[0]):
                    try:
                        with winreg.OpenKey(key, winreg.EnumKey(key, i)) as sub:
                            name = str(winreg.QueryValueEx(sub, "DisplayName")[0])
                            if "mumu" not in name.lower():
                                continue
                            # InstallLocation（12-08 实机这台有：C:\Program Files\Netease\MuMu）；有的版本没有，
                            # 再从 UninstallString / DisplayIcon（…\MuMu\uninstall.exe、…\nx_main\MuMuNxMain.ico）推目录（#503 review）
                            for field in ("InstallLocation", "UninstallString", "DisplayIcon"):
                                try:
                                    v = _exe_path(str(winreg.QueryValueEx(sub, field)[0]))
                                except OSError:
                                    continue
                                if v:
                                    out.append(v if field == "InstallLocation" else str(PureWindowsPath(v).parent))
                    except OSError:
                        continue
        except OSError:
            continue
    return out


def _exe_path(v: str) -> str:
    """注册表值里的路径：「"C:\\…\\uninstall.exe" /S」「C:\\…\\x.ico,0」→ 去掉引号、参数、图标序号。"""
    v = v.strip()
    if v.startswith('"'):
        return v[1:].split('"', 1)[0]
    return v.split(",", 1)[0].strip()


def _P(p: str) -> PurePath:
    """Windows 写法（盘符 / 反斜杠）按 Windows 路径拼，否则按 POSIX（Mac 上设 HIRO_ADB_PATH=/opt/… 时不拼成 \\opt\\…，#503 review）。"""
    return PureWindowsPath(p) if ("\\" in p or re.match(r"^[A-Za-z]:", p)) else PurePosixPath(p)


def install_dirs(env: Mapping[str, str] | None = None, *, registry: Callable[[], Iterable[str]] = registry_locations) -> list[str]:  # fmt: skip
    """可能放着 adb.exe / MuMuManager.exe 的目录，按优先级。"""
    env = env if env is not None else os.environ
    dirs: list[str] = []
    if env.get("HIRO_MUMU_DIR"):
        dirs.append(env["HIRO_MUMU_DIR"])
    for k in ("HIRO_MUMU_MANAGER", "HIRO_ADB_PATH"):
        if env.get(k):
            dirs.append(str(_P(env[k]).parent))
    for loc in registry():
        dirs += [str(_P(loc) / s) for s in SUBDIRS] + [loc]
    dirs += list(COMMON_DIRS)
    seen, out = set(), []
    for d in dirs:
        if d.lower() not in seen:
            seen.add(d.lower())
            out.append(d)
    return out


def _find(name: str, env, exists, registry) -> str | None:
    return next(
        (p for d in install_dirs(env, registry=registry) if exists(p := str(_P(d) / name))),
        None,
    )


def manager(env: Mapping[str, str] | None = None, *, exists: Callable[[str], bool] = os.path.exists,
            registry: Callable[[], Iterable[str]] = registry_locations) -> str | None:  # fmt: skip
    """MuMuManager.exe：HIRO_MUMU_MANAGER（存在就用）→ 各安装目录。"""
    env = env if env is not None else os.environ
    if (m := env.get("HIRO_MUMU_MANAGER")) and exists(m):
        return m
    return _find("MuMuManager.exe", env, exists, registry)


def bundled_adb(env: Mapping[str, str] | None = None, *, exists: Callable[[str], bool] = os.path.exists,
                registry: Callable[[], Iterable[str]] = registry_locations) -> str | None:  # fmt: skip
    """MuMu 安装目录自带的 adb.exe（找不到返回 None）。"""
    env = env if env is not None else os.environ
    return _find("adb.exe", env, exists, registry)


def adb_path(env: Mapping[str, str] | None = None, *, which: Callable[[str], str | None] = shutil.which,
             exists: Callable[[str], bool] = os.path.exists,
             registry: Callable[[], Iterable[str]] = registry_locations) -> str:  # fmt: skip
    """adb：HIRO_ADB_PATH → MuMu 自带的 adb.exe → PATH 里的 adb → "adb"（交给 AdbDevice 报「找不到 adb」）。"""
    env = env if env is not None else os.environ
    if env.get("HIRO_ADB_PATH"):
        return env["HIRO_ADB_PATH"]
    return bundled_adb(env, exists=exists, registry=registry) or which("adb") or "adb"


def instance_from_serial(serial: str) -> int | None:
    """按 MuMu 12 端口规则 127.0.0.1:(16384 + 32·N) 换算实例号；不符合返回 None。"""
    m = re.fullmatch(r"(?:127\.0\.0\.1|localhost):(\d+)", (serial or "").strip())
    if not m:
        return None
    port = int(m.group(1))
    if port < BASE_PORT or (port - BASE_PORT) % PORT_STEP != 0:
        return None
    idx = (port - BASE_PORT) // PORT_STEP
    return idx if idx <= 999 else None


def _run_manager(argv: list[str]) -> str:
    try:
        p = subprocess.run(argv, capture_output=True, timeout=10, check=False,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))  # fmt: skip
    except (OSError, subprocess.SubprocessError) as e:
        logger.info("MuMuManager 读实例信息失败：%s", e)
        return ""
    return (p.stdout or b"").decode("utf-8", "replace")


def instances(env: Mapping[str, str] | None = None, *, run: Callable[[list[str]], str] | None = _run_manager,
              exists: Callable[[str], bool] = os.path.exists,
              registry: Callable[[], Iterable[str]] = registry_locations) -> dict[str, dict]:  # fmt: skip
    """问 MuMuManager info -v all，返回 {adb_host_ip:adb_port: {"index": int, "name": str}}。问不到返回 {}。"""
    env = env if env is not None else os.environ
    mgr = manager(env, exists=exists, registry=registry) if run is not None else None
    if not mgr or run is None:
        return {}
    try:
        raw = json.loads(run([mgr, "info", "-v", "all"]) or "{}")
    except ValueError:
        return {}
    if not isinstance(raw, dict):
        return {}
    entries: list[tuple[str | None, dict]]
    if "adb_port" in raw or "index" in raw:
        entries = [(None, raw)]
    else:
        entries = [(str(k), v) for k, v in raw.items() if isinstance(v, dict)]
    out: dict[str, dict] = {}
    for key, item in entries:
        host, port = item.get("adb_host_ip"), item.get("adb_port")
        if not host or not port:
            continue
        raw_idx = item.get("index", key)
        try:
            idx = int(str(raw_idx).strip())
        except (TypeError, ValueError):
            idx = instance_from_serial(f"{host}:{port}")
        if idx is None:
            continue
        name = str(item.get("name") or "").strip()
        out[f"{host}:{port}"] = {"index": idx, "name": name}
    return out


def serial(env: Mapping[str, str] | None = None, *, run: Callable[[list[str]], str] | None = _run_manager,
           exists: Callable[[str], bool] = os.path.exists,
           registry: Callable[[], Iterable[str]] = registry_locations) -> str:  # fmt: skip
    """adb 地址：HIRO_ADB → MuMuManager info -v <实例> 的 adb_host_ip:adb_port → 127.0.0.1:(16384 + 32·实例号)。"""
    env = env if env is not None else os.environ
    if env.get("HIRO_ADB"):
        return env["HIRO_ADB"]
    inst = instance(env)
    fallback = f"127.0.0.1:{BASE_PORT + PORT_STEP * inst}"
    mgr = manager(env, exists=exists, registry=registry) if run is not None else None
    if mgr and run is not None:
        try:
            info = json.loads(run([mgr, "info", "-v", str(inst)]) or "{}")
        except ValueError:
            info = {}
        if not isinstance(info, dict):  # 合法 JSON 但不是对象（#503 review）：当没问到
            info = {}
        host, port = info.get("adb_host_ip"), info.get("adb_port")
        if host and port:
            return f"{host}:{port}"
        logger.info("MuMuManager 没给出实例 %d 的 adb 端口（模拟器没开？），按规则用 %s", inst, fallback)
    return fallback
