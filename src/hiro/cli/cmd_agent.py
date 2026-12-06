"""hiro settings show / skill list / skill read：通用助手看设置、读 skill（设计 2026-12-04「查询工具」「上下文」）。

settings show：settings.json 原样给出，但键名像密钥的（key / token / secret / password）一律打码；
model-keys.json 只说每家有没有存 Key。
skill：初星助手把内置 agent 的 skills 同步到 HIRO_HOME/agent/skills/<名字>/SKILL.md（桌面程序启动时写），这里只读。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from hiro.cli.home import hiro_home
from hiro.cli.registry import Arg, CliError, Risk, command

SECRET_KEY = re.compile(r"key|token|secret|password|passwd", re.I)
MASK = "***"
SKILL_NAME = re.compile(r"^[a-z0-9][a-z0-9-]*$")


URL_USERINFO = re.compile(
    r"(?i)\b([a-z][a-z0-9+.-]*://)[^/?#\s]*@"
)  # 只在地址的 authority 里、到最后一个 @（密码里带 @ 也整段去掉）


def _mask(v, sensitive: bool = False):
    """键名像密钥的（及其下面整个列表 / 字典里的）非布尔值打码；字符串里地址带的账号密码（https://user:pw@host）去掉。
    布尔值保留：has_key 这类开关要看得到（CodeRabbit #373）。"""
    if isinstance(v, dict):
        return {k: _mask(x, sensitive or bool(SECRET_KEY.search(str(k)))) for k, x in v.items()}
    if isinstance(v, list):
        return [_mask(x, sensitive) for x in v]
    if sensitive and not isinstance(v, bool):
        return MASK
    if isinstance(v, str):
        return URL_USERINFO.sub(r"\1***@", v)
    return v


def _read_json(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


@command(
    "settings show",
    Risk.READ,
    "初星助手现在的设置（settings.json），密钥一律打码；model_keys 只说每家服务商有没有存 Key。排查「是不是设置问题」时用。",
)
def _settings_show(a: dict) -> dict:
    home = hiro_home()
    s = _read_json(home / "settings.json")
    keys = _read_json(home / "model-keys.json")
    return {
        "settings": _mask(s) if isinstance(s, dict) else {},
        "model_keys": {k: bool(v) for k, v in keys.items()} if isinstance(keys, dict) else {},
    }


def _skills_dir() -> Path:
    return hiro_home() / "agent" / "skills"


def _front(text: str) -> dict:
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    out = {}
    for line in (m.group(1) if m else "").splitlines():
        k, _, v = line.partition(":")
        if v:
            out[k.strip()] = v.strip()
    return out


@command("skill list", Risk.READ, "列出初星助手内置的 skill（名字和一句话说明）。不知道某类问题怎么查时先看有哪些。")
def _skill_list(a: dict) -> dict:
    root = _skills_dir()
    rows = []
    if root.is_dir():
        for d in sorted(root.iterdir()):
            f = d / "SKILL.md"
            if f.is_file():
                rows.append(
                    {"name": d.name, "description": _front(f.read_text(encoding="utf-8")).get("description", "")}
                )
    return {"skills": rows}


@command(
    "skill read",
    Risk.READ,
    "读一个 skill 的全文（怎么查某类问题、怎么修）。名字见 skill list。",
    args=(Arg("name", "skill 名字，如 diagnose-job"),),
)
def _skill_read(a: dict) -> dict:
    name = a["name"] or ""
    f = _skills_dir() / name / "SKILL.md"
    if not SKILL_NAME.match(name) or not f.is_file():
        raise CliError("no_skill", f"没有这个 skill：{name}", "用 skill list 看有哪些")
    return {"name": name, "text": f.read_text(encoding="utf-8")}
