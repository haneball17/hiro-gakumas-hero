"""`hiro data status|check|update`：游戏数据（模拟器主数据）的版本、检查更新、按表更新（P2，设计稿第 5 节）。

update 逐行输出进度（每行一个 JSON：{"event": "progress", "stage", "text", ...}），最后一行是信封，界面逐行显示。
"""

from __future__ import annotations

import json
import sys

from hiro.cli.registry import Arg, CliError, Risk, command


def _err(e) -> CliError:
    return CliError(e.code, e.message, e.hint)


@command(
    "data status", Risk.READ, "游戏数据（模拟器主数据）的当前版本：提交、日期、数据目录、主数据库 game.db 是否就绪。"
)
def _status(a: dict) -> dict:
    from hiro.state import master_update

    return master_update.status()


@command(
    "data check",
    Risk.READ,
    "检查有没有新的游戏数据：新版本、要变几张表、要下载多少字节、能不能更新（打局中 / 要新版程序时不能）。不下载表数据。"
    "latest 是项目发布的数据包；upstream 是上游 gakumasu-diff 的最新提交和数据包落后几个提交（behind），"
    "update_available=false 只表示已是发布的最新包，upstream.behind>0 时要说明上游还有更新、要等发布。",
    args=(Arg("--cached", "一天内查过就用上次的结果（初星助手启动时用）", type="bool"),),
)
def _check(a: dict) -> dict:
    from hiro.state import master_update

    try:
        return master_update.check(cached=bool(a.get("cached")))
    except master_update.UpdateError as e:
        raise _err(e) from None


def _progress(ev: dict) -> None:
    sys.stdout.write(json.dumps({"event": "progress", **ev}, ensure_ascii=False) + "\n")
    sys.stdout.flush()


@command(
    "data update",
    Risk.READ,
    "更新游戏数据到最新（或 --commit 指定的版本）：只下载变了的表，校验后切换；失败时当前数据照常可用。"
    "打局中、或新数据要新版程序时拒绝。逐行输出进度。",
    args=(
        Arg("--commit", "要更新到的上游提交（40 位；缺省取最新）"),
        Arg("--full", "下载整库，不按表", type="bool"),
    ),
    agent=False,
)
def _update(a: dict) -> dict:
    from hiro.state import master_update

    try:
        return master_update.update(commit=a.get("commit") or None, full=bool(a.get("full")), say=_progress)
    except master_update.UpdateError as e:
        raise _err(e) from None
