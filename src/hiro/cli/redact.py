"""密钥打码（设计 2026-12-04；终审 I5）：给模型看、或打包交给开发者的文字，先过这里。

两层：
1. 按值替换：本机实际存的 Key（model-keys.json）和 settings.json 里键名像密钥的字符串，原样出现就换成 ***。没有 sk- 前缀的 Key（GLM 等）也能挡住。
2. 几条安全的正则：sk-…、Bearer …、大写环境变量形式的 XXX_KEY=… / XXX_TOKEN: …。只换值本身，不吞引号和逗号，JSON 行打码后仍然合法；
   「tokens: 1234」「hotkey: F5」这类正常文字不动。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

MASK = "***"
SECRET_NAME = re.compile(r"key|token|secret|password|passwd", re.I)
_PATTERNS = [
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{6,}"), "sk-" + MASK),
    (re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._\-~+/=]{6,}"), r"\g<1>" + MASK),
    (re.compile(r"\b([A-Z][A-Z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD))(\s*[=:]\s*)[^\s\"',;]+"), r"\1\2" + MASK),
]


def _read(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def known_secrets(home: Path) -> list[str]:
    """本机存的密钥原文（只在内存里用来替换，不输出）：model-keys.json 的值、settings.json 里键名像密钥的字符串。"""
    out: list[str] = []
    keys = _read(Path(home) / "model-keys.json")
    if isinstance(keys, dict):
        out += [v for v in keys.values() if isinstance(v, str)]

    def walk(v, sensitive=False):
        if isinstance(v, dict):
            for k, x in v.items():
                walk(x, sensitive or bool(SECRET_NAME.search(str(k))))
        elif isinstance(v, list):
            for x in v:
                walk(x, sensitive)
        elif sensitive and isinstance(v, str):
            out.append(v)

    walk(_read(Path(home) / "settings.json"))
    return sorted({s for s in out if len(s) >= 6}, key=len, reverse=True)  # 太短的值（如 "1"）替换会误伤


def text(s: str, secrets: list[str]) -> str:
    for v in secrets:
        s = s.replace(v, MASK)
    for pat, rep in _PATTERNS:
        s = pat.sub(rep, s)
    return s
