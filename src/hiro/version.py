"""系统版本和版本要求（版本体系 P1 做之前的最小版，P1 做的时候换成它的实现）。

- system_version()：本机初星助手的版本。先读环境变量 HIRO_APP_VERSION（初星助手调 hiro 命令时传），
  再读安装版源码目录（HIRO_HOME/src）里 .hiro-source.json 的 desktop-v<版本> 标签；开发环境返回 None；
  安装版但读不出版本（文件缺了、装的是分支或提交）返回 UNKNOWN，按不满足处理。
- satisfies(version, spec)：spec 只支持 ">=x.y.z[-pre]"；version 为 None 时视为满足（开发环境不拦）。
  按语义化版本比较：预发布小于正式版，预发布各段数字按数值比（rc.10 大于 rc.9）。
- 发版前核对：python -m hiro.version --check-app app/mygo.json，初星助手的版本不满足 MASTER_REQUIRES_HIRO 时退出码 1
  （desktop.yml 推 desktop-v* 标签时跑），免得带这个功能的安装包拒绝自己的数据更新。
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

# 游戏数据包要求的最低系统版本：只在「旧程序读新数据会出问题」时手动改成新的下限；打包时写进 manifest 的 requires.hiro
MASTER_REQUIRES_HIRO = ">=0.1.1-rc.15"  # 能读按表数据包的第一个版本

UNKNOWN = "未知"  # 安装版但读不出版本：不是合法版本号，satisfies 一律不满足

_SEMVER = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$")


def parse(version: str) -> tuple[tuple[int, int, int], tuple[str, ...]] | None:
    m = _SEMVER.match(version.strip())
    if m is None:
        return None
    pre = tuple(m.group(4).split(".")) if m.group(4) else ()
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))), pre


def _pre_key(pre: tuple[str, ...]) -> tuple:
    # 没有预发布 > 有预发布；各段：数字 < 字母，数字按数值、字母按字典序；前缀相同时段少的小
    if not pre:
        return (1,)
    return (0, *((0, int(p), "") if p.isdigit() else (1, 0, p) for p in pre))


def compare(a: str, b: str) -> int:
    """a < b 返回 -1，相等 0，大于 1。认不出的版本号抛 ValueError。"""
    pa, pb = parse(a), parse(b)
    if pa is None or pb is None:
        raise ValueError(f"认不出的版本号：{a if pa is None else b}")
    ka = (pa[0], _pre_key(pa[1]))
    kb = (pb[0], _pre_key(pb[1]))
    return (ka > kb) - (ka < kb)


def satisfies(version: str | None, spec: str | None) -> bool:
    """version 满不满足 spec（">=x.y.z[-pre]"）。version=None（开发环境）或 spec 为空视为满足；
    spec 写法认不出时不满足（宁可拒绝更新也不读可能不兼容的数据）；version 认不出时同样不满足。"""
    if not spec or version is None:
        return True
    spec = spec.strip()
    if not spec.startswith(">="):
        return False
    try:
        return compare(version, spec[2:].strip()) >= 0
    except ValueError:
        return False


def _source_info_version(src: Path) -> str | None:
    try:
        info = json.loads((src / ".hiro-source.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    ref = str(info.get("ref") or "")
    if info.get("source") != "tag" or not ref.startswith("desktop-v"):
        return None
    return ref.removeprefix("desktop-v") or None


def system_version() -> str | None:
    """本机初星助手的版本；开发环境（没传 HIRO_APP_VERSION、也不是装出来的源码）返回 None；
    装出来的源码却读不出版本时返回 UNKNOWN（宁可拒绝更新，也不让版本要求失效）。"""
    env = os.environ.get("HIRO_APP_VERSION", "").strip()
    if env:
        return env.removeprefix("v")
    from hiro.state.master_dir import install_mode, source_root

    if install_mode():
        return _source_info_version(source_root()) or UNKNOWN
    return None


def check_app(mygo_json: Path) -> str | None:
    """初星助手（app/mygo.json）的版本满不满足 MASTER_REQUIRES_HIRO；不满足返回说明，满足返回 None。"""
    try:
        ver = str(json.loads(mygo_json.read_text(encoding="utf-8"))["version"])
    except (OSError, ValueError, KeyError, TypeError) as e:
        return f"读不到 {mygo_json} 里的版本：{e}"
    if not satisfies(ver, MASTER_REQUIRES_HIRO):
        return (
            f"初星助手版本 {ver} 不满足游戏数据的版本要求 {MASTER_REQUIRES_HIRO}："
            "这样发出去的安装包会拒绝自己的数据更新。先把 app/mygo.json 的版本改到满足要求，"
            "或者确认旧版本也能读新数据后把 hiro.version.MASTER_REQUIRES_HIRO 调低"
        )
    return None


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) == 2 and argv[0] == "--check-app":
        err = check_app(Path(argv[1]))
        print(err or f"初星助手版本满足 {MASTER_REQUIRES_HIRO}", file=sys.stderr if err else sys.stdout)
        return 1 if err else 0
    print("用法：python -m hiro.version --check-app app/mygo.json", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
