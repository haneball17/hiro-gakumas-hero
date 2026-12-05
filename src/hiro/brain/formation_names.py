"""编成名和编成登记（用户 11-28：记清楚每个模式的几号编成放的是谁的、什么卡）。

- 编成按「模式 × 支援卡 / 回忆 × 号码（N/20）」记，不靠认卡（认卡要一格格点进去，太慢）。
- 编成名：程序写编成时顺便改游戏里的编成名，只用英文、数字和空格（11-28 DMM 实测：中日文发不进游戏的输入框；adb 的 input text
  也只认 ASCII），最多 14 个字。缺省「偶像名 模式 主属性」，例如 Hiro HIF Da。
- 登记文件 HIRO_HOME/formation-registry.json（和编成方案同一个目录）：
    {模式: {"support" | "memory": {"18": {name, game_name, idol_card_id, idol, main_attr, cards, written_at, seen_at, filled}}}}
  written_*：程序写进去时记；game_name / filled / seen_at：读编成位（scan-formations）时记游戏里现在的名字和有几格。
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

REGISTRY = "formation-registry.json"
MAX_LEN = 14  # 游戏的编成名上限（改名框「8/14」）
NAME_RE = re.compile(r"^[A-Za-z0-9 ._-]+$")
MODE_LABEL = {"hajime": "Hajime", "nia": "NIA", "hif": "HIF"}
# 偶像卡编号里的偶像代码 → 名字（英文，给编成名用）。代码从资料库对过（【学園生活】那一张）
IDOL_NAMES = {
    "hski": "Saki", "ttmr": "Temari", "fktn": "Kotone", "amao": "Mao", "kllj": "Lilja", "kcna": "China",
    "ssmk": "Sumika", "shro": "Hiro", "hrnm": "Rinami", "hume": "Ume", "hmsz": "Misuzu", "jsna": "Sena",
    "atbm": "Tsubame", "hkne": "Kanae",
}  # fmt: skip


def idol_code(idol_card_id: str | None) -> str | None:
    m = re.match(r"i_card-(?:skin-)?([a-z]{4})-", idol_card_id or "")
    return m.group(1) if m else None


def check_name(name: str) -> str | None:
    """编成名能不能写进游戏：不能就返回原因（中文），能就 None。"""
    if not name or not name.strip():
        return "编成名是空的"
    if len(name) > MAX_LEN:
        return f"编成名最多 {MAX_LEN} 个字（现在 {len(name)} 个）"
    if not NAME_RE.match(name):
        return "编成名只能用英文字母、数字、空格和 . _ -（中文、日文程序打不进游戏）"
    return None


def auto_name(idol_card_id: str | None, fam: str, main_attr: str | None = None) -> str:
    """缺省编成名：偶像名 模式 主属性（Hiro HIF Da）；超过 14 个字时把偶像名截短。"""
    code = idol_code(idol_card_id)
    who = IDOL_NAMES.get(code or "", (code or "Idol").capitalize())
    tail = " ".join(x for x in (MODE_LABEL.get(fam, fam.upper()), main_attr or "") if x)
    room = MAX_LEN - len(tail) - 1
    return f"{who[: max(room, 1)]} {tail}".strip()[:MAX_LEN]


_DEFAULT_RE = re.compile(r"^(サポートカード|サポート|メモリー|プロデュース)?\s*編成\s*\d{1,2}$")


def _auto_compact(cur: str) -> bool:
    """去掉空格后像程序起的名字吗（OCR 常把「Hiro HIF Da」读成一个框「HiroHIFDa」，CodeRabbit #213）：偶像名（可截短）+ 模式 + 主属性。"""
    s = re.sub(r"\s+", "", cur).casefold()
    whos = [w.casefold() for w in (*IDOL_NAMES.values(), "Idol")]
    for mode in {v.casefold() for v in MODE_LABEL.values()}:
        for attr in ("", "vo", "da", "vi"):
            tail = mode + attr
            if s.endswith(tail) and (head := s[: -len(tail)]) and any(w.startswith(head) for w in whos):
                return True
    return False


def overwritable(current: str | None, ours: tuple[str, ...] | list[str] = ()) -> bool:
    """编成位现在的名字可以被程序覆盖吗：游戏的缺省名（「メモリー編成 18」）、程序起的名字（偶像名 模式 主属性），
    或者登记里记着是程序给这个号起的（ours）。别的名字当成玩家自己起的，不覆盖（11-28 review：原来每次写编成都改名，会冲掉玩家的名字）。
    没读到名字也不覆盖：纯数字的名字 header_name 会滤掉、读成 None，不能当成空的（CodeRabbit #213）。"""
    if not current or not current.strip():
        return False
    cur = re.sub(r"\s+", " ", current.strip())
    if _DEFAULT_RE.match(cur.replace(" ", "")) or _DEFAULT_RE.match(cur):
        return True
    if any(o and same_name(cur, o) for o in ours):
        return True
    # 只认「偶像名 + 模式 + 主属性」这一种程序名（有没有空格都行）；「My HIF」这类玩家名不算（CodeRabbit #213）
    return _auto_compact(cur)


def program_names(root: str | Path, fam: str, kind: str, number: int) -> tuple[str, ...]:
    """登记里程序给这个号起过的名字（写的名字 + 写完读回来的游戏名），给 overwritable 认自己起的名字。"""
    s = ((load_registry(root).get(fam) or {}).get(kind) or {}).get(str(int(number))) or {}
    name = s.get("name")
    if s.get("source") != "program" or not name:  # 程序没改成名（玩家的名字没覆盖）：读回来的是玩家的名字，不算程序起的
        return ()
    game = s.get("game_name")  # 读回来的名字只在和写的名字一样（OCR 容错）时才算（CodeRabbit #213）
    return (name, game) if game and same_name(game, name) else (name,)


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s).casefold().translate(str.maketrans("o1il", "0lll"))


def same_name(read: str | None, want: str) -> bool:
    """游戏里读到的编成名和想要的一样吗（OCR 容错：不分大小写、不看空格，O / 0、l / 1 / I 当一样）。"""
    if not read:
        return False
    return _norm(read) == _norm(want)


TYPED_TAIL_MAX = 3  # 改名框里读回来的字，名字后面最多多读出这么多个杂字（框右端铅笔图标读成「CI」）


def typed_matches(read: str | None, want: str) -> bool:
    """改名框里读回来的字是不是打进去的 want：一样，或者以 want 开头、后面只多 TYPED_TAIL_MAX 个以内的字
    （OCR 把名字和框右端的铅笔图标合成一个框：「MaoHIFVo CI」，11-29 DMM）。调用方另外核对「N/14」字数，多读的字不会是打进去的。"""
    if not read:
        return False
    r, w = _norm(read), _norm(want)
    return r == w or (r.startswith(w) and len(r) - len(w) <= TYPED_TAIL_MAX)


# ---------------------------------------------------------------- 登记


def load_registry(root: str | Path) -> dict:
    try:
        d = json.loads((Path(root) / REGISTRY).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def _save(root: str | Path, data: dict) -> None:
    p = Path(root) / REGISTRY
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def _slot(data: dict, fam: str, kind: str, number: int) -> dict:
    return data.setdefault(fam, {}).setdefault(kind, {}).setdefault(str(int(number)), {})


def record_written(root: str | Path, fam: str, kind: str, number: int, plan: dict, *, name: str | None,
                   game_name: str | None) -> None:  # fmt: skip
    """程序把方案写进 fam 的 kind 编成 number 之后记一笔：给谁、什么卡、起的名字。"""
    data = load_registry(root)
    idol = plan.get("idol") or {}
    if kind == "support":
        cards = [o.get("support_card_id") for o in (plan.get("support") or {}).get("own") or []]
        main = (plan.get("support") or {}).get("main_attr") or plan.get("main_attr")
    else:
        mem = plan.get("memory") or {}
        cards = list(mem.get("cards") or [c.get("card_id") for c in mem.get("chosen") or []])
        main = plan.get("main_attr")
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    _slot(data, fam, kind, number).update({
        "name": name, "idol_card_id": idol.get("idol_card_id"), "idol": idol.get("name"), "main_attr": main,
        "cards": cards, "written_at": now, "source": "program",
        **({"game_name": game_name, "seen_at": now, "filled": len([c for c in cards if c])} if game_name else {}),
    })  # fmt: skip
    _save(root, data)


def record_seen(root: str | Path, fam: str, rows: list[dict]) -> None:
    """读编成位（formation_survey）之后记游戏里每个号现在的名字和有几格（读不到的号不动）。"""
    data = load_registry(root)
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    for r in rows:
        if r.get("filled") is None:
            continue
        s = _slot(data, fam, r["kind"], r["set"])
        s.update({"filled": r["filled"], "seen_at": now})
        if r.get("name"):  # 名字这次没读到时留着上次读到的（11-28 review：原来清成 None，「被改过名」的线索就丢了）
            s["game_name"] = r["name"]
    _save(root, data)


def slot_state(s: dict) -> str:
    """一个编成位的状态：program = 程序写的、名字对得上（或没读过）；renamed = 程序写的但游戏里名字变了（可能被改过）；
    user = 有卡但不是程序写的；empty = 空的；unknown = 都没有记录。"""
    if s.get("source") == "program":
        if s.get("seen_at", "") > s.get("written_at", "") and s.get("name") and s.get("game_name") \
                and not same_name(s["game_name"], s["name"]):  # fmt: skip
            return "renamed"
        if s.get("seen_at", "") > s.get("written_at", "") and s.get("filled") == 0:
            return "empty"
        return "program"
    if s.get("filled") == 0:
        return "empty"
    if s.get("filled"):
        return "user"
    return "unknown"


def slots(root: str | Path, fam: str) -> dict:
    """给界面：这个模式支援卡 / 回忆每个登记过的号（按号排）。"""
    data = load_registry(root).get(fam) or {}
    out = {}
    for kind in ("support", "memory"):
        rows = []
        for n, s in sorted((data.get(kind) or {}).items(), key=lambda kv: int(kv[0])):
            rows.append({"set": int(n), "state": slot_state(s), **s})
        out[kind] = rows
    return out
