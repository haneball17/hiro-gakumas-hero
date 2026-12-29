"""`hiro` 命令行入口：解析 → 执行 → 打印 JSON 信封。

退出码：0 成功；1 命令失败（信封 ok=false）；2 用法错误 / 未知命令。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable

from hiro.cli import registry
from hiro.cli.registry import Arg, CliError, Risk, command

# 各命令模块：import 时注册
_MODULES: tuple[str, ...] = (
    "hiro.cli.cmd_info",
    "hiro.cli.cmd_device",
    "hiro.cli.catalog",
    "hiro.cli.cmd_run",
    "hiro.cli.secrets",
    "hiro.cli.cmd_doctor",
    "hiro.cli.cmd_job",
    "hiro.cli.cmd_agent",
    "hiro.cli.cmd_report",
    "hiro.cli.cmd_plan",
    "hiro.cli.cmd_usage",
    "hiro.cli.cmd_storage",
    "hiro.cli.cmd_plugins",
    "hiro.cli.cmd_data",
    "hiro.cli.cmd_schedule",
)


def _load_all() -> None:
    import importlib

    for m in _MODULES:
        importlib.import_module(m)


PENDING_EXIT = 3  # 待确认：信封 ok=true，data.pending 有编号
# 桌面程序以 Codex / Claude 命令行当对话后端时设 HIRO_AGENT_SANDBOX=1：这些命令一律拒绝（除了 ACT 命令）
# 删文件的存储命令虽然是 READ 级（不碰游戏），也不让对话模式自己跑：只能玩家在设置页点（CodeRabbit #215）；
# 更新游戏数据也只由玩家在设置页点（P2）
AGENT_READONLY_DENY = {"confirm", "cancel", "device select", "device prepare", "secret copy", "secret set", "secret delete", "storage delete",
                       "storage clear-cache", "storage prune", "data update", "schedule init"}  # fmt: skip


class _ArgError(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message):  # 不打印到 stderr、不 exit：转成信封
        raise _ArgError(message)


def _parse(cmd: registry.Command, rest: list[str]) -> dict:
    p = _Parser(prog=f"hiro {cmd.name}", add_help=False)
    for a in cmd.args:
        kw: dict = {"help": a.help}
        if a.type == "bool":
            kw["action"] = "store_true"
        else:
            if a.type == "int":
                kw["type"] = int
            if a.choices:
                kw["choices"] = list(a.choices)
            if not a.positional:
                kw["required"] = a.required
                kw["default"] = a.default
            elif not a.required and a.default is not None:
                kw["nargs"] = "?"
                kw["default"] = a.default
        if a.positional:
            p.add_argument(a.dest, **kw)
        else:
            p.add_argument(a.name, dest=a.dest, **kw)
    return vars(p.parse_args(rest))


def emit(envelope: dict) -> None:
    sys.stdout.write(json.dumps(envelope, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def fail(code: str, message: str, hint: str = "", data: dict | None = None) -> dict:
    err: dict = {"code": code, "message": message, "hint": hint}
    if data is not None:  # 只有带结构化数据的错误才有 data，其余信封和以前一样
        err["data"] = data
    return {"ok": False, "error": err}


# 育成设备配置（HIRO_HOME/device.json）读不了时照常放行的命令：停止 / 暂停 / 接手 / 继续正在跑的任务、改选设备
# （#414 CodeRabbit：原来所有命令都先报 device_config，连 run stop 都发不到服务）。其他命令照旧报错，不拿错的设备开局
DEVICE_CONFIG_EXEMPT = {"run stop", "run pause", "run takeover", "run resume", "device list", "device select"}


def run(argv: list[str], *, on_exam_pending: Callable[[dict], None] | None = None) -> tuple[int, dict]:
    from hiro.devices import selection

    device_err = None
    try:
        selection.apply_selected()
    except (OSError, ValueError) as exc:
        device_err = exc
    _load_all()
    cmd, rest = registry.resolve(argv)
    if cmd is None:
        what = " ".join(argv) or "（空）"
        return 2, fail("unknown_command", f"没有这条命令：{what}", "运行 hiro tools 查看全部命令")
    if device_err is not None and cmd.name not in DEVICE_CONFIG_EXEMPT:
        return 1, fail("device_config", f"育成设备配置读取失败：{device_err}", "检查 HIRO_HOME/device.json")
    try:
        args = _parse(cmd, rest)
    except _ArgError as e:
        return 2, fail("bad_args", f"{cmd.name} 的参数不对：{e}", f"运行 hiro tools 查看 {cmd.name} 的参数")
    if os.environ.get("HIRO_AGENT_SANDBOX") and (cmd.risk is Risk.ACT or cmd.name in AGENT_READONLY_DENY):
        return 1, fail(
            "agent_readonly",
            f"程序内置的对话模式只能查信息，不能运行 hiro {cmd.name}",
            "要开局或扫描时，在回答里单独写一行 HIRO_ACTION: run start <参数>，程序会给玩家出确认卡",
        )
    if cmd.risk is Risk.ACT and cmd.precheck:
        try:
            cmd.precheck(args)
        except CliError as e:
            return e.exit_code, fail(e.code, e.message, e.hint, e.data)
    if cmd.risk is Risk.ACT:
        from hiro.cli import pending

        exam_preview = False
        if on_exam_pending is not None and cmd.name == "run start":
            from hiro.cli import cmd_run

            exam_preview = args["kind"] in cmd_run.EXAM_KINDS
            summary = cmd_run._summary(args, check_exam=not exam_preview)
        else:
            summary = cmd.confirm_summary(args) if cmd.confirm_summary else f"执行 hiro {cmd.name}"
        access = cmd.access(args) if cmd.access else "all"
        snap = cmd.snapshot(args) if cmd.snapshot else None
        rec = pending.create(cmd.name, args, summary, access, snap)
        data = {
            "pending": pending.public(rec),
            "message": f"需要用户确认：{summary}。用户同意后运行 hiro confirm {rec['id']}；不要自己确认。",
        }
        if on_exam_pending is not None and exam_preview:
            from hiro.cli.cmd_run import start_exam_warning

            def show_checking() -> None:
                on_exam_pending({"ok": True, "data": {**data, "exam_check_pending": True}})

            data["exam_warning"] = start_exam_warning(args["kind"], on_check=show_checking)
        return PENDING_EXIT, {"ok": True, "data": data}
    return _execute(cmd, args)


def _execute(cmd: registry.Command, args: dict) -> tuple[int, dict]:
    try:
        data = cmd.handler(args)
    except CliError as e:
        return e.exit_code, fail(e.code, e.message, e.hint, e.data)
    return 0, {"ok": True, "data": data}


def main(argv: list[str] | None = None) -> int:
    # 桌面确认窗流式读取预检进度
    preview = emit if os.environ.get("HIRO_DESKTOP_START_PREVIEW") == "1" else None
    code, env = run(sys.argv[1:] if argv is None else argv, on_exam_pending=preview)
    emit(env)
    return code


@command("tools", Risk.READ, "列出全部命令：名字、风险等级（read 直接执行 / act 先返回待确认）、说明、参数。")
def _tools(args: dict) -> dict:
    return {"tools": [c.describe() for c in registry.COMMANDS.values()]}


def _check_snapshot(cmd: registry.Command, rec: dict) -> None:
    """卡上给用户看的快照和现在不一致就不执行：记录已经被拿走，用户要重新发起、重新看一遍卡。"""
    snap = rec.get("snapshot")
    if not snap:
        return
    now = cmd.snapshot(rec["args"]) if cmd.snapshot else None
    if (now or {}).get("digest") == snap.get("digest"):
        return
    label = snap.get("label") or "确认卡上的内容"
    raise CliError(
        "plan_changed",
        f"{label}在出确认卡之后变了（或没了），卡上看到的和现在的不一样，没有执行",
        "重新发起这条命令，让用户按最新的内容再确认一次",
    )


@command(
    "confirm",
    Risk.READ,
    "用户同意后执行一条待确认的命令（只能由用户发起，agent 不要调用）。",
    args=(Arg("id", "待确认编号"),),
    agent=False,
)
def _confirm(a: dict) -> dict:
    from hiro.cli import pending

    rec = pending.take(a["id"])
    cmd = registry.COMMANDS.get(rec["command"])
    if cmd is None:
        raise CliError("unknown_command", f"待确认里的命令已经不存在：{rec['command']}", "重新发起")
    _check_snapshot(cmd, rec)
    code, env = _execute(cmd, rec["args"])
    if not env["ok"]:
        e = env["error"]
        raise CliError(e["code"], e["message"], e["hint"], exit_code=code, data=e.get("data"))
    return env["data"]


@command("cancel", Risk.READ, "取消一条待确认（用户说「先不」时）。", args=(Arg("id", "待确认编号"),))
def _cancel(a: dict) -> dict:
    from hiro.cli import pending

    return {"cancelled": pending.cancel(a["id"])}


@command("pending list", Risk.READ, "列出还没确认、没过期的待确认。")
def _pending_list(a: dict) -> dict:
    from hiro.cli import pending

    return {"pending": pending.listing()}


if __name__ == "__main__":
    sys.exit(main())
