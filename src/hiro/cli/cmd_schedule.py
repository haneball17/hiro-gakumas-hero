"""`hiro schedule …`：日程模板（hiro.state.schedule_templates，写法见 docs/schedule-templates.md）。
只读文件、不碰游戏：看某个模式 × 偶像每一步实际用哪一层的哪条模板、核对模板文件写得对不对、在 HIRO_HOME 建一份空模板。"""

from __future__ import annotations

import json
from pathlib import Path

from hiro.cli.registry import Arg, CliError, Risk, command

MODE_HELP = "模式：hif.qualify / hif.main / hajime.regular|pro|master|legend / nia.pro|master，也可以写 produce id（produce-007）"
STEP_FALLBACK = {"hif.qualify": 20, "hif.main": 6}  # H.I.F 选行动的步数（选拔 20 天、本战 6 天）；初 / N.I.A 查主数据


def _produce_id(mode: str) -> str:
    from hiro.state import modes
    from hiro.state.schedule_templates import scope_of

    m = (mode or "").strip().lower()
    if m in modes.MODES:
        return m
    for pid in modes.MODES:
        sc = scope_of(pid)
        if sc and f"{sc[0]}.{sc[1]}" == m:
            return pid
    raise CliError("bad_mode", f"认不出模式 {mode!r}", MODE_HELP, exit_code=2)


def _steps(pid: str) -> int:
    from hiro.state import modes
    from hiro.state.schedule_templates import scope_of

    sc = scope_of(pid)
    key = f"{sc[0]}.{sc[1]}" if sc else ""
    if key in STEP_FALLBACK:
        return STEP_FALLBACK[key]
    try:
        return modes.steps(pid)
    except Exception:  # noqa: BLE001  没有主数据
        return 30


def _file_info(f) -> dict:
    return {
        "path": f.path,
        "builtin": f.builtin,
        "name": f.name,
        "errors": list(f.errors),
        "warnings": list(f.warnings),
    }


@command(
    "schedule show",
    Risk.READ,
    "看日程模板生效的样子：某个模式（和某位偶像）每一天 / 每一周用哪个文件哪一层的哪条模板，是规则直接执行还是交给 LLM 参考。"
    "带条件的条目按给的体力 / P 点算（不给就不算条件，显示「条件判断不了」）。只读文件，不碰游戏。",
    args=(
        Arg("--mode", MODE_HELP, required=True),
        Arg("--idol", "偶像卡编号（i_card-… / i_card-skin-…）或角色短码（shro）；不给只看不分偶像的层"),
        Arg(
            "--plan", "培育方针 sense / logic / anomaly（不给按偶像卡查主数据）", choices=("sense", "logic", "anomaly")
        ),
        Arg("--stamina", "体力（算条件分支用）", type="int"),
        Arg("--max-stamina", "体力上限（算体力百分比条件用）", type="int"),
        Arg("--p", "P 点（算条件分支用）", type="int"),
    ),
)
def _show(a: dict) -> dict:
    from hiro.state import schedule_templates as stt

    pid = _produce_id(a["mode"])
    t = stt.load()
    rows = []
    for step in range(1, _steps(pid) + 1):
        res = stt.resolve(pid, step, idol=a.get("idol"), plan=a.get("plan"), stamina=a.get("stamina"),
                          max_stamina=a.get("max_stamina"), produce_point=a.get("p"), templates=t)  # fmt: skip
        if res is None:
            rows.append({"step": step, "template": None, "text": "没有模板，照内置规则"})
            continue
        rows.append(
            {
                "step": step,
                "template": [s.text for s in res.specs] or None,
                "exec": res.exec if res.specs else None,
                "source": res.source,
                "layer": res.layer,
                "step_key": res.step_key,
                "text": res.describe(),
            }
        )
    sc = stt.scope_of(pid)
    return {
        "mode": f"{sc[0]}.{sc[1]}" if sc else pid,
        "produce_id": pid,
        "idol": a.get("idol"),
        "files": [_file_info(f) for f in t.files],
        "user_files": [str(p) for p in stt.user_paths()],
        "steps": rows,
    }


@command(
    "schedule check",
    Risk.READ,
    "核对日程模板文件写得对不对（动作名、属性、条件、步数、模式和偶像的键）。不给 --file 时核对当前生效的使用者模板"
    "（HIRO_SCHEDULE_TEMPLATES 或 HIRO_HOME/schedule-templates.json）。有问题时列出每一条，命令返回失败。",
    args=(Arg("--file", "要核对的模板文件路径"),),
)
def _check(a: dict) -> dict:
    from hiro.state import schedule_templates as stt

    paths = [Path(a["file"]).expanduser()] if a.get("file") else stt.user_paths()
    if not paths:
        return {"files": [], "valid": True, "note": "没有使用者模板，只用内置的（H.I.F もりし模板）"}
    files = [stt.read_file(p) for p in paths]
    problems = [f"{Path(f.path).name}：{x}" for f in files for x in [*f.errors, *f.warnings]]
    problems += stt.param_problems([stt.read_file(stt.BUILTIN_PATH, builtin=True), *files])
    if problems:
        raise CliError(
            "invalid_template",
            "日程模板有 " + str(len(problems)) + " 处问题：" + "；".join(problems),
            "照 docs/schedule-templates.md 改好再核对；运行时写错的部分会被跳过、那几步按内置规则",
        )
    blocks = sum(len(f.blocks) for f in files)
    return {"files": [_file_info(f) for f in files], "valid": True, "blocks": blocks}


SKELETON = {
    "version": 1,
    "name": "我的日程模板",
    "author": "",
    "description": "没写到的步照内置规则。写法见 docs/schedule-templates.md，例子见 examples/schedule-templates/example.json。",
    "modes": {},
    "idols": {},
}


@command(
    "schedule init",
    Risk.READ,
    "在 HIRO_HOME 建一份空的日程模板 schedule-templates.json（什么都不改，等你往里写）。已经有了就不动，除非给 --force。",
    args=(Arg("--force", "已有文件时覆盖（原文件先备份成 .bak）", type="bool", agent=False),),
)
def _init(a: dict) -> dict:
    from hiro.cli import home
    from hiro.state import schedule_templates as stt

    try:
        path = home.ensure_home() / stt.USER_FILE
    except OSError as e:
        raise CliError(
            "init_failed", f"建不了 HIRO_HOME 目录 {home.hiro_home()}：{e}", "检查目录权限 / 磁盘空间后重试"
        ) from e
    backup = None
    if path.exists():
        if not a.get("force"):
            raise CliError("exists", f"已经有 {path}，没有覆盖", "要重建加 --force（原文件会备份成 .bak）")
        backup = path.with_suffix(path.suffix + ".bak")
        try:
            backup.write_bytes(path.read_bytes())
        except OSError as e:  # 备份不成就停，不动原文件
            raise CliError(
                "init_failed", f"备份 {path} 到 {backup} 失败：{e}，原文件没有动", "检查目录权限 / 磁盘空间后重试"
            ) from e
    try:
        path.write_text(json.dumps(SKELETON, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError as e:
        raise CliError("init_failed", f"写不了 {path}：{e}", "检查目录权限 / 磁盘空间后重试") from e
    stt.reset()
    return {"path": str(path), "backup": str(backup) if backup else None}
