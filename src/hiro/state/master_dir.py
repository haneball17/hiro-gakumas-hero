"""模拟器主数据（catalog.sqlite）和主数据库（game.db）放在哪（P2 游戏数据更新，设计稿第 4 节）。

规则：
1. 设了环境变量 GAKUMAS_MASTER_DIR（使用者自己设的）就用它；
2. 安装模式（代码目录就是 HIRO_HOME/src，桌面版装出来的那份）：用 HIRO_HOME/master；
   那里还没有数据（旧安装，第一次 hiro data update 之前）时照旧读源码目录里的数据；
3. 其余情况（开发者的仓库和各个 worktree）用仓库自己的 vendor/gakumas-player/data/master，和以前完全一样。
   默认 HIRO_HOME 下有 master/ 也不读，各 worktree 钉的版本互不干扰。

引擎（gakumas_exam）不认识 HIRO_HOME，只认 GAKUMAS_MASTER_DIR：hiro.sim 导入时调 apply_env() 把算出来的目录写进去，
同时在 HIRO_MASTER_DIR_AUTO 记一份，子进程能分清「使用者设的」和「上级进程算好传下来的」（后者重新算）。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
ENV = "GAKUMAS_MASTER_DIR"
AUTO = "HIRO_MASTER_DIR_AUTO"


@dataclass(frozen=True)
class Location:
    dir: Path  # 现在从哪读
    mode: str  # env（使用者设的目录）/ install（安装版）/ repo（开发环境，仓库里的数据）
    writable: Path | None  # hiro data update 写到哪；开发环境为 None（用 fetch_master.py）


def source_root() -> Path:
    return REPO


def engine_root() -> Path:
    env = os.environ.get("GAKUMAS_PLAYER")
    return Path(env).expanduser() if env else REPO / "vendor" / "gakumas-player"


def repo_master_dir() -> Path:
    return engine_root() / "data" / "master"


def _same(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return False


def install_mode() -> bool:
    """代码目录就是 HIRO_HOME/src（桌面版装出来的）。"""
    from hiro.cli.home import hiro_home

    return _same(REPO, hiro_home() / "src")


def home_master_dir() -> Path:
    from hiro.cli.home import hiro_home

    return hiro_home() / "master"


def _user_env() -> Path | None:
    v = os.environ.get(ENV)
    if v and os.environ.get(AUTO) != v:
        return Path(v)
    return None


def locate() -> Location:
    if (env := _user_env()) is not None:
        return Location(env, "env", env)
    if install_mode():
        home = home_master_dir()
        return Location(home if (home / "current.json").is_file() else repo_master_dir(), "install", home)
    return Location(repo_master_dir(), "repo", None)


STALE_POINTER = "current.json.stale"


def home_pointer() -> Path | None:
    """安装版的 HIRO_HOME/master/current.json；不是安装版、使用者自己设了 GAKUMAS_MASTER_DIR、或者还没有指针时返回 None。"""
    if _user_env() is not None or not install_mode():
        return None
    cur = home_master_dir() / "current.json"
    return cur if cur.is_file() else None


def retire_home_pointer() -> Path | None:
    """安装版把 HIRO_HOME/master/current.json 挪成 current.json.stale（版本目录一个不删），之后 locate() 改读源码目录里的数据。

    安装脚本第 4 步用：hiro data update 没成、退回 fetch_master.py 把代码钉的版本下到源码目录之后调。不挪的话安装版照旧读
    HIRO_HOME/master 里的旧版本，刚下载的那份白下（#230 评审）。代码钉的版本和这份代码的日程一定对得上；下次在设置页更新游戏数据
    时会重新写 HIRO_HOME/master/current.json（那一版的目录还在就直接用，不再下载）。
    这里只管挪，不判断该不该挪：安装脚本走 master_update.use_source_data()，它拿着更新锁、先确认 HIRO_HOME/master 那份
    不是能用的更新的数据（不降级），才调这里。
    返回挪到的路径；不是安装版、使用者自己设了 GAKUMAS_MASTER_DIR、或者没有指针时什么都不做，返回 None。"""
    cur = home_pointer()
    if cur is None:
        return None
    dst = cur.with_name(STALE_POINTER)
    os.replace(cur, dst)
    return dst


def apply_env() -> Path:
    """把算出来的主数据目录写进 GAKUMAS_MASTER_DIR（引擎只认它）。返回目录。"""
    loc = locate()
    if loc.mode != "env":
        os.environ[ENV] = os.environ[AUTO] = str(loc.dir)
    return loc.dir


def read_pointer(directory: Path) -> dict | None:
    try:
        cur = json.loads((directory / "current.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return cur if isinstance(cur, dict) and cur.get("commit") else None


def catalog_path(directory: Path | None = None) -> Path | None:
    """当前主数据的 catalog.sqlite；没有返回 None。"""
    d = directory or locate().dir
    cur = read_pointer(d)
    if cur is None:
        return None
    p = d / str(cur.get("database") or f"{cur['commit']}/catalog.sqlite")
    return p if p.is_file() else None


def game_db_path() -> Path | None:
    """指针里记着的这一版的 game.db（HIRO_HOME/master/<提交>/game.db）；指针没写（仓库里的数据）返回 None。"""
    loc = locate()
    if loc.mode == "repo":
        return None
    cur = read_pointer(loc.dir)
    if cur is None or not cur.get("game_db"):
        return None
    return loc.dir / str(cur["game_db"])
