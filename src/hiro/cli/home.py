"""控制台的数据目录（信息库、资料库、任务、待确认、运行环境）。

找数据目录的顺序（设计稿 docs/ryugi/specs/2026-12-07-data-dir-setting-design.md 2.1，桌面程序 app/home_location.go 同一套）：
1. 环境变量 HIRO_HOME（验收环境、命令行、桌面程序启动子进程时都会设）；
2. 指向文件 `<系统目录>/location.json`（`{"home": "D:/Games/初星助手/data"}`，正斜杠）：目标目录在就用它——
   设置里改了数据目录、Windows 新装默认放安装目录、卸载时保留下来的数据，都靠它找回；
3. 系统目录本身：Mac ~/Library/Application Support/hiro-console，Windows %APPDATA%\\hiro-console，其他 ~/.local/share/hiro-console。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

APP_DIR = "hiro-console"
POINTER = "location.json"
# 判断一个目录里「有没有初星助手的数据」只看这几样：系统目录里可能只放着一个 location.json
DATA_MARKERS = ("settings.json", "hiro.db", "src")


def system_dir() -> Path:
    """原来固定的数据目录（老用户的数据在这里；指向文件也放这里）。"""
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_DIR
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / APP_DIR
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / APP_DIR


def pointer_path() -> Path:
    return system_dir() / POINTER


def read_pointer() -> Path | None:
    """指向文件里记的数据目录；没有文件、读不了或格式不对时 None（不管目标在不在）。"""
    try:
        data = pointer_path().read_bytes()
        # 卸载时保留数据（installer.nsh）写的是 UTF-16LE 带 BOM：NSIS 的 FileWrite 会转成本机 ANSI，中文路径会坏
        text = data.decode("utf-16") if data.startswith((b"\xff\xfe", b"\xfe\xff")) else data.decode("utf-8-sig")
        raw = json.loads(text)
    except (OSError, ValueError):
        return None
    home = raw.get("home") if isinstance(raw, dict) else None
    return Path(home) if isinstance(home, str) and home.strip() else None


def write_pointer(home: Path) -> None:
    """记下数据目录（路径写正斜杠、无 BOM，先写临时文件再替换）。"""
    p = pointer_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps({"home": Path(home).as_posix()}, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)


def clear_pointer() -> None:
    pointer_path().unlink(missing_ok=True)


def has_data(p: Path) -> bool:
    return any((p / m).exists() for m in DATA_MARKERS)


def hiro_home() -> Path:
    """HIRO_HOME → 指向文件（目标目录在）→ 系统目录。"""
    env = os.environ.get("HIRO_HOME")
    if env:
        return Path(env)
    target = read_pointer()
    if target is not None and target.is_dir():
        return target
    return system_dir()


def ensure_home() -> Path:
    h = hiro_home()
    h.mkdir(parents=True, exist_ok=True)
    return h
