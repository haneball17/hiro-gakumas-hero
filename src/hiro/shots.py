"""对局截图存不存（初星助手设置「存储空间」，用户 11-28：一局初存 400–500 MB，从来不删）。

任务启动时按 settings.json 设环境变量（hiro.cli.storage.env_from_settings）：

| 环境变量 | 值 |
|---|---|
| HIRO_SAVE_SHOTS | off = 不保存（初星助手缺省）/ 7d = 留 7 天（到期由 hiro storage prune 删）/ all = 都留（没设时，命令行照旧） |
| HIRO_SHOTS_KEEP_ERROR | 1（缺省）= off 时出错停下留最后 KEEP_ON_ERROR 张；0 = 只留驾驶舱实时画面要的几张，结束都删 |

off 时照样写盘（驾驶舱实时画面、复盘读的是文件），每个目录只留最近 N 张，旧的边写边删；任务正常结束后由服务删光
（hiro.cli.storage.after_job），出错停下的留着这 N 张查问题。对局记录（steps.jsonl、考试记忆）照存，续打和成绩靠它。
"""

from __future__ import annotations

import contextlib
import os
from collections import deque
from pathlib import Path

MODE_ENV = "HIRO_SAVE_SHOTS"
DAILY_ENV = "HIRO_SAVE_DAILY_SHOTS"  # 日常每项前后的截图，值同 HIRO_SAVE_SHOTS
KEEP_ENV = "HIRO_SHOTS_KEEP_ERROR"
MODES = ("off", "7d", "all")
KEEP_ON_ERROR = 30  # 出错时每个截图目录留最后这么多张
KEEP_LIVE = 3  # 不留出错画面时也留几张：驾驶舱的实时画面读最新一张
# 关键点击（hiro.exec.step.press）失败 / 补点过时的前后帧：存在排查截图目录（HIRO_CALIB_DIR）下名字带这个标记的目录里。
# 截图「不保存」、任务正常结束时也不删（matto 12-08，#460），按存储空间总量上限和别的截图一起清
PRESS_MARK = "-press-"


def mode(env=None) -> str:
    v = str((os.environ if env is None else env).get(MODE_ENV, "")).strip().lower()
    return v if v in MODES else "all"


def daily_mode(env=None) -> str:
    v = str((os.environ if env is None else env).get(DAILY_ENV, "")).strip().lower()
    return v if v in MODES else "all"


def drop_daily(summary: list[dict], env=None) -> int:
    """日常跑完：不保存截图时删掉每项前后的截图（出错的那几项按 HIRO_SHOTS_KEEP_ERROR 留着）。返回删了几张。"""
    if daily_mode(env) != "off":
        return 0
    keep_bad, n = keep_on_error(env), 0
    for r in summary:
        if r.get("ok") is False and keep_bad:
            continue
        # 前后两张之外还有超时那张、弹窗的几张（CodeRabbit #215）
        paths = [r.get("before"), r.get("after"), r.get("timeout_shot")]
        paths += [p.get("shot") for p in r.get("popups") or [] if isinstance(p, dict)]
        for p in paths:
            if p:
                try:
                    Path(p).unlink()
                    n += 1
                except OSError:
                    pass
    return n


def is_press_frames(p) -> bool:
    """p 是关键点击前后帧的目录（<时间>-press-<步骤名>）。"""
    return PRESS_MARK in Path(p).name and Path(p).is_dir()


def keep_on_error(env=None) -> bool:
    return str((os.environ if env is None else env).get(KEEP_ENV, "1")).strip() != "0"


def rolling_limit(env=None) -> int | None:
    """off 时每个目录最多留几张；不是 off（都留）返回 None。"""
    if mode(env) != "off":
        return None
    return KEEP_ON_ERROR if keep_on_error(env) else KEEP_LIVE


_dirs: dict[str, deque] = {}
SHOT_SUFFIXES = (".jpg", ".jpeg", ".png")


def _existing_frames(folder: Path, skip: set[Path]) -> deque:
    """目录里已经有的截图（续打时上一段留下的），按帧分组、从旧到新：也算进保留上限（CodeRabbit #215）。
    同一帧的几个文件（12.jpg、12.native.png）按第一个点前的名字归成一组，一起删。"""
    groups: dict[str, list[Path]] = {}
    try:
        files = [f for f in folder.iterdir() if f.is_file() and f.suffix.lower() in SHOT_SUFFIXES and f not in skip]
    except OSError:
        return deque()
    for f in files:
        groups.setdefault(f.name.split(".", 1)[0], []).append(f)

    def age(fs: list[Path]) -> float:
        try:
            return min(f.stat().st_mtime for f in fs)
        except OSError:
            return 0.0

    return deque(tuple(fs) for fs in sorted(groups.values(), key=age))


def written(folder, *paths) -> None:
    """刚写了一张截图（paths：同一帧的几个文件，例如 jpg 和原生 png）。off 时这个目录超过上限就删最旧的那一帧。"""
    limit = rolling_limit()
    if limit is None:
        return
    key = str(Path(folder))
    if key not in _dirs:
        _dirs[key] = _existing_frames(Path(folder), {Path(p) for p in paths})
    q = _dirs[key]
    q.append(tuple(Path(p) for p in paths))
    while len(q) > limit:
        for p in q.popleft():
            with contextlib.suppress(OSError):
                p.unlink(missing_ok=True)
