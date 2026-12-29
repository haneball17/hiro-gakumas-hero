"""OCR 文字 → 数值：统一的严格解析。

原则：格式对不上就返回 None（读不出），不在乱码里抠数字。读不出可以沿用上一次 / 重读；读错（「20.0.0%入」抠出「0.0」当 0%，
12-10 千奈选拔 Vo 成长率 6 次 4 次读成 0%）会直接带进决策。
各函数先过同一张纠正表（只在数字上下文里用：O→0、l/I/|→1、全角符号→半角），再整体匹配期望的格式。
数字前后允许不含数字的残渣（图标被读成「≈」「入」等），但数字本身必须是一整段、格式完整。
"""

from __future__ import annotations

import re

# 数字上下文里常见的误读（RapidOCR / Vision）。只用于本模块的数值解析，不改整帧文字
_DIGIT_FIX = str.maketrans(
    {"O": "0", "o": "0", "l": "1", "I": "1", "|": "1", "，": ".", ",": ".", "．": ".", ":": ".", "％": "%", "／": "/"}
)


def normalize(text: str) -> str:
    """去空白、套纠正表。"""
    return re.sub(r"\s+", "", text or "").translate(_DIGIT_FIX)


def _core(text: str, pattern: str) -> re.Match | None:
    """数字部分整体匹配 pattern；前后只允许不含数字、小数点、百分号、斜杠的残渣。"""
    return re.fullmatch(r"[^\d.%/]*" + pattern + r"[^\d.%/]*", normalize(text))


def pct(text: str, *, decimals: int = 1) -> float | None:
    """「20.0%」→ 20.0。小数位数必须正好是 decimals（0 = 整数百分比）；缺小数点、多出小数点、% 不在末尾都算读不出。"""
    frac = rf"\.(\d{{{decimals}}})" if decimals else ""
    if m := _core(text, rf"(\d{{1,3}}){frac}%"):
        return float(f"{m.group(1)}.{m.group(2)}") if decimals else float(m.group(1))
    return None


def integer(text: str, *, digits: tuple[int, int] = (1, 6)) -> int | None:
    """一段整数（位数在 digits 范围内）。前后可以有非数字残渣（「P 400」），中间不能夹别的字符（「12a3」）。"""
    lo, hi = digits
    if m := _core(text, rf"(\d{{{lo},{hi}}})"):
        return int(m.group(1))
    return None


def cap(text: str, *, digits: int = 4) -> int | None:
    """属性上限「/3000」。斜杠常被读成 1 / I（「13000」）；没读到斜杠也行。位数固定 digits 位。"""
    t = normalize(text)
    if m := re.fullmatch(rf"[^\d/]*(?:/|1)?(\d{{{digits}}})[^\d]*", t):
        return int(m.group(1))
    return None
