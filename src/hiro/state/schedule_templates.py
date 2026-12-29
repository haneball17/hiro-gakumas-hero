"""日程模板：选行动页「这一天 / 这一周做什么」的 JSON 模板，内置一份、使用者可以按模式和偶像分层覆盖。

原来硬编码在 hiro.state.knowledge 的 SCHEDULE_TEMPLATE / OUTING_HP_LINE（もりし的 H.I.F 选拔 / 本战模板）搬到
`hiro/defaults/schedule_templates.json`；使用者的文件放 `HIRO_HOME/schedule-templates.json`，或用环境变量
`HIRO_SCHEDULE_TEMPLATES` 指定（多个文件用系统路径分隔符连起来，后面的盖前面的；写 `off` 只用内置）。
写法和优先级见 docs/schedule-templates.md，最小例子：

    {
      "version": 1,
      "name": "广 H.I.F 选拔：第 3 天改上 Da 课",
      "modes": {"hif.qualify": {"steps": {"3": "training:Da:sp"}}},
      "idols": {"shro": {"modes": {"hajime": {"steps": {"*": ["training:main:sp", "class:main", "rest"]}}}}}
    }

层（由细到粗，找到这一步有条目的第一层就用它，不往下合并条目）：
  偶像卡 id × 模式+难度 > 偶像卡 id × 模式 > 角色短码 × 模式+难度 > 角色短码 × 模式 > 培育方针 plan × 模式+难度 > plan × 模式 >
  全局 模式+难度 > 全局 模式；使用者文件整体在内置文件之上（多个使用者文件时后面的在上）。
  同一层里：具体某一步 > 步数范围（"3-6"）> "*"（每一步）。params 按相反顺序（粗到细）逐层浅合并。
条目：
  "gift"                              单动作（option[:属性][:sp]，属性 Vo / Da / Vi / main = 主属性）
  ["training:main:sp", "rest"]        优先级列表：按顺序取第一个今天可选、合法的
  {"do": …, "exec": "rule", "note": "…"}
  {"if": {"stamina_lt": 21}, "then": "outing", "else": "gift"}   条件分支（可以嵌套；值可写 "$参数名"）
  null / "builtin"                    这一步不用模板，交回内置规则（用来挡住下层）
exec：rule = 规则直接执行（不调 LLM）；hint = 作为建议交给 LLM（初 / N.I.A 选行动不调 LLM，只写进理由）；
  auto（缺省）= H.I.F 里非课程 / 写明属性的课程直接执行、只写了 training / class 的交给 LLM（和原来的内置模板一样），
  初 / N.I.A 一律直接执行。不管哪种，选出来的都要在合法候选里（体力够、休息没被拦、P 点够相談…），否则交回内置规则 / LLM。

写错的键、认不出的条目只记进 warnings，不报错（开局照常，对应的步交回内置）；`hiro schedule check` 把它们列出来。
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

ENV = "HIRO_SCHEDULE_TEMPLATES"
USER_FILE = "schedule-templates.json"
BUILTIN_PATH = Path(__file__).resolve().parents[1] / "defaults" / "schedule_templates.json"
VERSION = 1

OPTIONS = ("training", "class", "outing", "gift", "shop", "special_guidance", "rest", "allowance", "sales")
OPTION_LABEL = {"training": "课程", "class": "授業", "outing": "外出", "gift": "差し入れ", "shop": "相談",
                "special_guidance": "特別指導", "rest": "休息", "allowance": "活動支給", "sales": "営業"}  # fmt: skip
ATTR_OPTIONS = ("training", "class")  # 可以写属性的动作
ATTRS = ("Vo", "Da", "Vi")
ATTR_ALIASES = {"vo": "Vo", "da": "Da", "vi": "Vi", "main": "main"}
EXECS = ("auto", "rule", "hint")
# 模式写法：家族 + 难度。H.I.F 的难度沿用 run_hif --mode 的 qualify / main
DIFFICULTIES = {
    "hif": ("qualify", "main"),
    "hajime": ("regular", "pro", "master", "legend"),
    "nia": ("pro", "master"),
}
PLANS = ("sense", "logic", "anomaly")
CONDITIONS = {  # 条件键 → (局面字段, 比较)
    "stamina_lt": ("stamina", "lt"),
    "stamina_gte": ("stamina", "gte"),
    "stamina_pct_lt": ("stamina_pct", "lt"),
    "stamina_pct_gte": ("stamina_pct", "gte"),
    "p_lt": ("produce_point", "lt"),
    "p_gte": ("produce_point", "gte"),
}
COND_LABEL = {"stamina": "体力", "stamina_pct": "体力百分比", "produce_point": "P 点"}
BUILTIN_WORD = "builtin"
_TOP_KEYS = {"version", "name", "author", "description", "params", "modes", "plans", "idols", "$schema"}
_BLOCK_KEYS = {"steps", "exec", "params", "note", "source"}
_RANGE = re.compile(r"^(\d+)\s*-\s*(\d+)$")


def scope_of(produce_id: str | None) -> tuple[str, str] | None:
    """produce id → (家族, 难度)：produce-007 → (hif, qualify)。认不出 None。"""
    from hiro.state import modes

    m = modes.MODES.get(produce_id or "")
    if m is None:
        return None
    diff = {"selection": "qualify", "finals": "main"}.get(m.difficulty, m.difficulty)
    return m.family, diff


# ---------------------------------------------------------------- 数据结构
@dataclass(frozen=True)
class Spec:
    """一个动作：option（OPTIONS 之一）+ 可选属性（Vo / Da / Vi / main）+ 可选 SP。"""

    option: str
    attr: str | None = None
    sp: bool | None = None

    @property
    def text(self) -> str:
        return ":".join([self.option] + ([self.attr] if self.attr else []) + (["sp"] if self.sp else []))

    @property
    def exact(self) -> bool:
        """不用再挑：不是课程 / 授業，或写明了属性。auto 在 H.I.F 里只直接执行这种。"""
        return self.option not in ATTR_OPTIONS or self.attr is not None

    def label(self, main: str | None = None) -> str:
        attr = (main or "主属性") if self.attr == "main" else self.attr
        return OPTION_LABEL[self.option] + (f" {attr}" if attr else "") + (" SP" if self.sp else "")

    def matches(self, row: dict, main: str | None) -> bool:
        """页面上的一个选项（{option, attr, sp, …}）是不是这个动作。写了 main 但主属性不知道时不匹配。"""
        if row.get("option") != self.option:
            return False
        if self.attr is not None:
            want = main if self.attr == "main" else self.attr
            if want is None or row.get("attr") != want:
                return False
        return not (self.sp and not row.get("sp"))


@dataclass(frozen=True)
class Leaf:
    specs: tuple[Spec, ...]  # 空 = 这一步交回内置
    exec: str | None = None  # 条目自己写的；None 跟块
    note: str | None = None


@dataclass(frozen=True)
class Branch:
    cond: tuple[tuple[str, Any], ...]  # ((条件键, 值或 "$参数"), …)，全部满足 = then
    then: Leaf | Branch
    other: Leaf | Branch
    note: str | None = None


Node = Leaf | Branch
_PASS = Leaf(())  # if 没写 else：不满足时交回内置


@dataclass
class Block:
    """一个模式块（某一层 × 某个模式）。"""

    exact: dict[int, Node] = field(default_factory=dict)
    ranges: list[tuple[int, int, Node]] = field(default_factory=list)
    star: Node | None = None
    exec: str = "auto"
    params: dict = field(default_factory=dict)
    note: str | None = None
    source: str | None = None

    def node(self, step: int | None) -> tuple[Node, str] | None:
        if step:
            if step in self.exact:
                return self.exact[step], str(step)
            for lo, hi, n in sorted(self.ranges, key=lambda r: r[1] - r[0]):  # 窄的范围优先
                if lo <= step <= hi:
                    return n, f"{lo}-{hi}"
        if self.star is not None:
            return self.star, "*"
        return None


@dataclass
class TemplateFile:
    path: str  # 内置文件写 "builtin"
    builtin: bool
    name: str | None = None
    params: dict = field(default_factory=dict)
    # (scope, key, 模式写法) → Block；scope = "" 全局 / "plans" / "idols"，key = plan 名 / 偶像 id / 角色短码
    blocks: dict[tuple[str, str, str], Block] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)  # 整个文件用不了（读不了 / 不是 JSON / 版本不对）


@dataclass(frozen=True)
class Resolved:
    """某一步解析出来的模板。specs 为空 = 这一步明确交回内置（null / 条件不满足且没写 else）。"""

    mode: str
    step: int | None
    specs: tuple[Spec, ...]
    exec: str  # rule / hint（auto 已按模式换算）
    auto: bool  # exec 是从 auto 换算来的
    builtin: bool  # 来自内置文件
    layer: str  # 例如「idols.shro · hif.qualify」
    file: str
    step_key: str  # 命中的是哪一步的条目："8" / "3-6" / "*"
    note: str | None = None
    branch: str | None = None  # 条件分支怎么走的
    params: dict = field(default_factory=dict)

    @property
    def primary(self) -> str | None:
        return self.specs[0].option if self.specs else None

    @property
    def source(self) -> str:
        return "内置" if self.builtin else f"{self.layer}（{Path(self.file).name}）"

    def describe(self, main: str | None = None) -> str:
        acts = " > ".join(s.label(main) for s in self.specs) or "交回内置规则"
        extra = "；".join(x for x in (self.branch, self.note) if x)
        return acts + (f"（{extra}）" if extra else "")


# ---------------------------------------------------------------- 解析
def parse_spec(raw: Any) -> Spec:
    """ "training:Da:sp" → Spec。写错抛 ValueError（白话）。"""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f'动作要写成字符串，如 "gift" / "training:Da:sp"，这里是 {raw!r}')
    parts = [p.strip() for p in raw.strip().split(":")]
    opt = parts[0].lower()
    if opt not in OPTIONS:
        raise ValueError(f"不认识的动作 {parts[0]!r}（可选：{' / '.join(OPTIONS)}）")
    attr, sp = None, None
    for p in parts[1:]:
        low = p.lower()
        if low == "sp":
            if opt != "training":
                raise ValueError(f"{raw!r}：只有 training 能写 sp")
            sp = True
        elif low in ATTR_ALIASES:
            if opt not in ATTR_OPTIONS:
                raise ValueError(f"{raw!r}：只有 training / class 能写属性")
            if attr is not None:
                raise ValueError(f"{raw!r}：属性写了两次")
            attr = ATTR_ALIASES[low]
        else:
            raise ValueError(f"{raw!r}：{p!r} 认不出（属性写 Vo / Da / Vi / main，SP 写 sp）")
    return Spec(opt, attr, sp)


def _parse_actions(raw: Any) -> tuple[Spec, ...]:
    if raw is None or (isinstance(raw, str) and raw.strip().lower() == BUILTIN_WORD):
        return ()
    items = raw if isinstance(raw, list) else [raw]
    if not items:
        raise ValueError("优先级列表是空的（要交回内置写 null）")
    return tuple(parse_spec(x) for x in items)


def _parse_cond(raw: Any, where: str) -> tuple[tuple[str, Any], ...]:
    if not isinstance(raw, dict) or not raw:
        raise ValueError(f'{where}：if 要写成对象，如 {{"stamina_lt": 21}}')
    out = []
    for k, v in raw.items():
        if k not in CONDITIONS:
            raise ValueError(f"{where}：不认识的条件 {k!r}（可选：{' / '.join(CONDITIONS)}）")
        ok_num = isinstance(v, (int, float)) and not isinstance(v, bool)
        if not ok_num and not (isinstance(v, str) and v.startswith("$") and len(v) > 1):
            raise ValueError(f'{where}：条件 {k} 的值要是数字或 "$参数名"，这里是 {v!r}')
        out.append((k, v))
    return tuple(out)


def parse_entry(raw: Any, where: str = "") -> Node:
    """一步的条目 → Leaf / Branch。写错抛 ValueError。"""
    if isinstance(raw, dict):
        unknown = set(raw) - {"do", "exec", "note", "if", "then", "else"}
        if unknown:
            raise ValueError(f"{where}：条目里有不认识的键 {sorted(unknown)}")
        note = raw.get("note")
        if note is not None and not isinstance(note, str):
            raise ValueError(f"{where}：note 要是字符串")
        if "if" in raw:
            if "do" in raw:
                raise ValueError(f"{where}：同一个条目里 if 和 do 只能写一个")
            if "then" not in raw:
                raise ValueError(f"{where}：写了 if 就要写 then")
            if "exec" in raw:
                raise ValueError(f"{where}：exec 写在 then / else 的条目里")
            then = parse_entry(raw["then"], f"{where}.then")
            other = parse_entry(raw["else"], f"{where}.else") if "else" in raw else _PASS
            return Branch(_parse_cond(raw["if"], where), then, other, note)
        if "then" in raw or "else" in raw:
            raise ValueError(f"{where}：then / else 要和 if 一起写")
        if "do" not in raw:
            raise ValueError(f"{where}：对象条目要有 do（动作或优先级列表）或 if")
        ex = raw.get("exec")
        if ex is not None and ex not in EXECS:
            raise ValueError(f"{where}：exec 只能是 {' / '.join(EXECS)}，这里是 {ex!r}")
        return Leaf(_parse_actions(raw["do"]), ex, note)
    return Leaf(_parse_actions(raw))


def _parse_step_key(k: str) -> tuple[str, Any]:
    s = str(k).strip()
    if s == "*":
        return "star", None
    if s.isdigit() and int(s) > 0:
        return "exact", int(s)
    m = _RANGE.match(s)
    if m and 0 < int(m.group(1)) <= int(m.group(2)):
        return "range", (int(m.group(1)), int(m.group(2)))
    raise ValueError(f'步数 {k!r} 认不出（写 "3"、"3-6" 或 "*"）')


def _parse_block(raw: Any, where: str, warnings: list[str]) -> Block | None:
    if not isinstance(raw, dict):
        warnings.append(f"{where}：模式块要是对象，跳过")
        return None
    for k in set(raw) - _BLOCK_KEYS:
        warnings.append(f"{where}：不认识的键 {k!r}，忽略（可写 {' / '.join(sorted(_BLOCK_KEYS))}）")
    b = Block()
    ex = raw.get("exec", "auto")
    if ex not in EXECS:
        warnings.append(f"{where}.exec：只能是 {' / '.join(EXECS)}，这里是 {ex!r}，按 auto")
        ex = "auto"
    b.exec = ex
    b.params = _parse_params(raw.get("params"), f"{where}.params", warnings)
    b.note = raw.get("note") if isinstance(raw.get("note"), str) else None
    b.source = raw.get("source") if isinstance(raw.get("source"), str) else None
    steps = raw.get("steps", {})
    if not isinstance(steps, dict):
        warnings.append(f"{where}.steps：要是对象（步数 → 条目），跳过")
        return b
    for k, v in steps.items():
        at = f"{where}.steps[{k}]"
        try:
            kind, key = _parse_step_key(k)
            node = parse_entry(v, at)
        except ValueError as e:
            msg = str(e)
            warnings.append(msg if msg.startswith(at) else f"{at}：{msg}")
            continue
        if kind == "exact":
            b.exact[key] = node
        elif kind == "range":
            b.ranges.append((key[0], key[1], node))
        else:
            b.star = node
    return b


def _parse_params(raw: Any, where: str, warnings: list[str]) -> dict:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        warnings.append(f"{where}：要是对象，忽略")
        return {}
    out = {}
    for k, v in raw.items():
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            out[str(k)] = v
        else:
            warnings.append(f"{where}.{k}：参数要是数字，忽略")
    return out


def _mode_key_ok(k: str) -> bool:
    fam, dot, diff = k.partition(".")
    return fam in DIFFICULTIES and (not dot or diff in DIFFICULTIES[fam])  # "hif." 这种带句点却没写难度的不算


def _parse_modes(raw: Any, scope: str, key: str, where: str, tf: TemplateFile) -> None:
    if not isinstance(raw, dict):
        tf.warnings.append(f"{where}：要是对象（模式 → 模式块），跳过")
        return
    for mk, block in raw.items():
        mk_norm = str(mk).strip().lower()
        if not _mode_key_ok(mk_norm):
            allowed = " / ".join(f"{f}" for f in DIFFICULTIES) + "，或加难度如 hif.qualify / hajime.pro / nia.master"
            tf.warnings.append(f"{where}[{mk}]：不认识的模式（写 {allowed}），跳过")
            continue
        b = _parse_block(block, f"{where}[{mk_norm}]", tf.warnings)
        if b is not None:
            tf.blocks[(scope, key, mk_norm)] = b


def parse(data: Any, path: str = "", *, builtin: bool = False) -> TemplateFile:
    """JSON 对象 → TemplateFile。结构错的部分只记 warnings；整份用不了（不是对象、版本不对、嵌套太深）记 errors。"""
    try:
        return _parse(data, path, builtin=builtin)
    except RecursionError:  # 超深嵌套的条目：这份文件整份不用（内置照常），不能把异常抛给决策
        tf = TemplateFile(path=path or ("builtin" if builtin else "?"), builtin=builtin)
        tf.errors.append("嵌套太深，读不了")
        return tf


def _parse(data: Any, path: str = "", *, builtin: bool = False) -> TemplateFile:
    tf = TemplateFile(path=path or ("builtin" if builtin else "?"), builtin=builtin)
    if not isinstance(data, dict):
        tf.errors.append("文件内容要是 JSON 对象")
        return tf
    ver = data.get("version", VERSION)
    if ver != VERSION:
        tf.errors.append(f"version 是 {ver!r}，这个版本的程序只认 {VERSION}")
        return tf
    for k in set(data) - _TOP_KEYS:
        tf.warnings.append(f"不认识的顶层键 {k!r}，忽略（可写 {' / '.join(sorted(_TOP_KEYS - {'$schema'}))}）")
    tf.name = data.get("name") if isinstance(data.get("name"), str) else None
    tf.params = _parse_params(data.get("params"), "params", tf.warnings)
    if "modes" in data:
        _parse_modes(data["modes"], "", "", "modes", tf)
    plans = data.get("plans", {})
    if isinstance(plans, dict):
        for pk, body in plans.items():
            if pk not in PLANS:
                tf.warnings.append(f"plans[{pk}]：培育方针只能是 {' / '.join(PLANS)}，跳过")
                continue
            if not isinstance(body, dict) or "modes" not in body:
                tf.warnings.append(f'plans[{pk}]：要写成 {{"modes": {{…}}}}，跳过')
                continue
            _parse_modes(body["modes"], "plans", pk, f"plans[{pk}].modes", tf)
    else:
        tf.warnings.append("plans：要是对象，跳过")
    idols = data.get("idols", {})
    if isinstance(idols, dict):
        from hiro.strategy import normalize_idol

        for ik, body in idols.items():
            key = normalize_idol(ik)
            if not key:
                tf.warnings.append(f"idols[{ik!r}]：偶像写偶像卡 id（i_card-shro-3-007）或角色短码（shro），跳过")
                continue
            if not isinstance(body, dict) or "modes" not in body:
                tf.warnings.append(f'idols[{ik}]：要写成 {{"modes": {{…}}}}，跳过')
                continue
            _parse_modes(body["modes"], "idols", key, f"idols[{ik}].modes", tf)
    else:
        tf.warnings.append("idols：要是对象，跳过")
    return tf


def read_file(path: Path | str, *, builtin: bool = False) -> TemplateFile:
    p = Path(path)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except OSError as e:
        tf = TemplateFile(path=str(p), builtin=builtin)
        tf.errors.append(f"读不了：{e}")
        return tf
    except ValueError as e:
        tf = TemplateFile(path=str(p), builtin=builtin)
        tf.errors.append(f"不是合法的 JSON：{e}")
        return tf
    except RecursionError:  # 超深嵌套的 JSON（[[[…]]]）
        tf = TemplateFile(path=str(p), builtin=builtin)
        tf.errors.append("JSON 嵌套太深，读不了")
        return tf
    return parse(data, str(p), builtin=builtin)


# ---------------------------------------------------------------- 找文件 / 缓存
def user_paths() -> list[Path]:
    """使用者模板文件（低 → 高）。HIRO_SCHEDULE_TEMPLATES 设了就只用它（off = 不用）；没设用 HIRO_HOME/schedule-templates.json（有才用）。"""
    env = (os.environ.get(ENV) or "").strip()
    if env:
        if env.lower() in ("off", "0", "none", BUILTIN_WORD):
            return []
        return [Path(p).expanduser() for p in env.split(os.pathsep) if p.strip()]
    from hiro.cli.home import hiro_home

    p = hiro_home() / USER_FILE
    return [p] if p.is_file() else []


@dataclass
class Templates:
    files: list[TemplateFile]  # 内置在前，使用者的在后（后面的优先）

    @property
    def warnings(self) -> list[str]:
        return [f"{Path(f.path).name}：{w}" for f in self.files for w in f.warnings]

    @property
    def errors(self) -> list[str]:
        return [f"{Path(f.path).name}：{e}" for f in self.files for e in f.errors]

    @property
    def user_files(self) -> list[TemplateFile]:
        return [f for f in self.files if not f.builtin]

    @property
    def needs_plan(self) -> bool:
        return any(scope == "plans" for f in self.files for scope, _, _ in f.blocks)

    def layers(
        self, mode: str | None, idol: str | None = None, plan: str | None = None
    ) -> list[tuple[str, TemplateFile, Block]]:
        """这个模式 × 偶像用得上的层，由细到粗：[(层名, 文件, 块)]。"""
        sc = scope_of(mode)
        if sc is None:
            return []
        fam, diff = sc
        mkeys = [f"{fam}.{diff}", fam]
        from hiro.strategy import idol_lookup_keys

        who: list[tuple[str, str]] = [("idols", k) for k in idol_lookup_keys(idol)]
        if plan:
            who.append(("plans", plan))
        who.append(("", ""))
        out = []
        for f in reversed(self.files):
            for scope, key in who:
                for mk in mkeys:
                    b = f.blocks.get((scope, key, mk))
                    if b is not None:
                        out.append(((f"{scope}.{key} · " if scope else "") + mk, f, b))
        return out


_CACHE: dict = {}


def load(paths: list[Path] | None = None) -> Templates:
    """内置 + 使用者文件（按修改时间缓存）。paths 不给按 user_paths()。"""
    paths = user_paths() if paths is None else paths
    sig = []
    for p in [BUILTIN_PATH, *paths]:
        try:
            sig.append((str(p), p.stat().st_mtime_ns))
        except OSError:
            sig.append((str(p), None))
    key = tuple(sig)
    if key in _CACHE:
        return _CACHE[key]
    files = [read_file(BUILTIN_PATH, builtin=True)] + [read_file(p) for p in paths]
    t = Templates(files)
    for f in t.files:
        for e in f.errors:
            logger.warning("日程模板 %s 用不了：%s（这个文件整份不用，其余照常）", f.path, e)
            from hiro import outcome

            outcome.degraded("日程模板", f"{f.path} 用不了：{e}", fallback="其余模板")
        for w in f.warnings:
            logger.warning("日程模板 %s：%s（这一项不用）", f.path, w)
    if len(_CACHE) >= 8:  # 文件改过会换键：留几份就够（内置单独一份 + 当前使用者组合）
        _CACHE.clear()
    _CACHE[key] = t
    return t


def reset() -> None:
    _CACHE.clear()
    _WARNED.clear()


# ---------------------------------------------------------------- 解析某一步
def _plan_of(idol: str | None) -> str | None:
    if not idol:
        return None
    try:
        from hiro.brain.guides import idol_traits

        return idol_traits(idol)[0]
    except Exception:  # noqa: BLE001  没有主数据 / 认不出
        return None


def _value(v: Any, params: dict) -> float | None:
    if isinstance(v, str):
        got = params.get(v[1:])
        return float(got) if got is not None else None
    return float(v)


def _eval(node: Node, ctx: dict, params: dict, trail: list[str]) -> Leaf | None:
    """条件分支走到叶子。条件要的局面字段 / 参数缺了返回 None（这一步不用模板）。"""
    while isinstance(node, Branch):
        # 先看这个 if 要的读数 / 参数是不是都在：缺任何一个都判断不了（不能因为前面的条件已经不成立、提前进 else）
        vals = []
        for k, raw in node.cond:
            fieldname, op = CONDITIONS[k]
            have, want = ctx.get(fieldname), _value(raw, params)
            if have is None or want is None:
                miss = COND_LABEL[fieldname] if have is None else f"参数 {raw}"
                trail.append(f"条件要的{miss}没有")
                return None
            vals.append((fieldname, op, have, want))
        ok = True
        for fieldname, op, have, want in vals:
            hit = have < want if op == "lt" else have >= want
            trail.append(
                f"{COND_LABEL[fieldname]} {have:g} {'<' if op == 'lt' else '≥'} {want:g} {'成立' if hit else '不成立'}"
            )
            if not hit:
                ok = False
                break
        node = node.then if ok else node.other
    return node


def _merged_params(t: Templates, layers: list[tuple[str, TemplateFile, Block]]) -> dict:
    """参数合并：文件从低到高（内置最低），每个文件先合文件级 params，再合它适用的块（粗 → 细）；后合的盖前面的。"""
    params: dict = {}
    for f in t.files:
        params.update(f.params)
        for _, ff, b in reversed(layers):
            if ff is f:
                params.update(b.params)
    return params


def _refs(node: Node) -> set[str]:
    """条目里条件引用的 $参数名（沿 then / else 递归）。"""
    out: set[str] = set()
    while isinstance(node, Branch):
        out.update(v[1:] for _, v in node.cond if isinstance(v, str))
        out |= _refs(node.then)
        node = node.other
    return out


def undefined_refs(node: Node, params: dict) -> list[str]:
    return sorted(n for n in _refs(node) if params.get(n) is None)


def _mode_set(mk: str) -> set[tuple[str, str]]:
    """模式写法 → 它管得到的 (家族, 难度)：hif → qualify + main，hif.main → 只有 main。"""
    fam, dot, diff = mk.partition(".")
    return {(fam, diff)} if dot else {(fam, d) for d in DIFFICULTIES.get(fam, ())}


def _layers_meet(a: tuple[str, str], b: tuple[str, str]) -> bool:
    """两个块的层（scope, key）会不会在同一局里一起生效：不分偶像的层和谁都能一起；同是偶像层要是同一张卡 / 同一个角色
    （卡级和角色级可以一起），同是 plan 层要是同一个 plan；偶像和 plan 的对应要查主数据，这里按可能一起算。"""
    (sa, ka), (sb, kb) = a, b
    if not sa or not sb:
        return True
    if sa == sb == "plans":
        return ka == kb
    if sa == sb == "idols":
        from hiro.strategy import idol_char

        return ka == kb or (
            idol_char(ka) == idol_char(kb) and not (ka.startswith("i_card-") and kb.startswith("i_card-"))
        )
    return True


def param_problems(files: list[TemplateFile]) -> list[str]:
    """条件里写了、但这个条目生效时拿不到的 $参数：文件顶层 params 跨模式都能用；块里的 params 只有模式和层都对得上才算
    （只在别的模式 / 别的偶像的块里定义的不算）。给 `hiro schedule check` 用。"""
    top: set[str] = set()
    blocks: list[tuple[tuple[str, str], set[tuple[str, str]], set[str]]] = []
    for f in files:
        top.update(f.params)
        for (scope, key, mk), b in f.blocks.items():
            blocks.append(((scope, key), _mode_set(mk), set(b.params)))
    out = []
    for f in files:
        for (scope, key, mk), b in f.blocks.items():
            where = (f"{scope}.{key} · " if scope else "") + mk
            nodes = [*b.exact.items(), *((f"{lo}-{hi}", n) for lo, hi, n in b.ranges)]
            if b.star is not None:
                nodes.append(("*", b.star))
            modes = sorted(_mode_set(mk))
            for step, node in nodes:
                bad: dict[str, list[str]] = {}
                for n in sorted(_refs(node)):
                    if n in top:
                        continue
                    for m in modes:
                        if not any(n in ps and m in ms and _layers_meet((scope, key), lk) for lk, ms, ps in blocks):
                            bad.setdefault(n, []).append(f"{m[0]}.{m[1]}")
                if bad:
                    names = "、".join(
                        "$" + n + (f"（在 {' / '.join(ms)} 下）" if len(modes) > 1 and len(ms) < len(modes) else "")
                        for n, ms in bad.items()
                    )
                    out.append(f"{Path(f.path).name}：{where} 第 {step} 步：条件里的 {names} 没有在 params 里定义")
    return out


_WARNED: set[str] = set()


def _warn_once(msg: str) -> None:
    if msg not in _WARNED:
        _WARNED.add(msg)
        logger.warning(msg)


def resolve(
    mode: str | None,
    step: int | None,
    *,
    idol: str | None = None,
    plan: str | None = None,
    stamina: float | None = None,
    max_stamina: float | None = None,
    produce_point: float | None = None,
    templates: Templates | None = None,
) -> Resolved | None:
    """某个模式、第几步（H.I.F 第几天 / 初、N.I.A 第几周）、哪位偶像的模板。没有任何一层写到这一步返回 None（照内置规则）。
    step 为 0 / None（没读到）时只有 "*" 条目能用。plan 不给时有 plans 层才按偶像卡查主数据。"""
    t = templates if templates is not None else load()
    if plan is None and t.needs_plan:
        plan = _plan_of(idol)
    layers = t.layers(mode, idol, plan)
    if not layers:
        return None
    params = _merged_params(t, layers)
    for label, f, b in layers:
        got = b.node(step)
        if got is None:
            continue
        node, step_key = got
        bad = undefined_refs(node, params)
        if bad:  # 写错的 $参数：这一层不用，往下找（不挡住下层 / 内置）
            _warn_once(
                f"日程模板 {f.path} {label} 第 {step} 步：条件里的 {'、'.join('$' + n for n in bad)} 没有定义，这一层跳过"
            )
            continue
        ctx = {"stamina": stamina, "produce_point": produce_point,
               "stamina_pct": (100.0 * stamina / max_stamina) if stamina is not None and max_stamina else None}  # fmt: skip
        trail: list[str] = []
        leaf = _eval(node, ctx, params, trail)
        if leaf is None:
            leaf = Leaf((), None, "条件判断不了，交回内置")
        ex = leaf.exec or b.exec
        auto = ex == "auto"
        if auto:
            fam = (scope_of(mode) or ("",))[0]
            ex = "rule" if fam != "hif" or (leaf.specs and all(s.exact for s in leaf.specs)) else "hint"
        note = leaf.note or (node.note if isinstance(node, Branch) else None) or (b.note if step_key == "*" else None)
        return Resolved(mode=mode or "", step=step, specs=leaf.specs, exec=ex, auto=auto, builtin=f.builtin, layer=label,
                        file=f.path, step_key=step_key, note=note, branch="，".join(trail) or None, params=params)  # fmt: skip
    return None


def param(name: str, default: float, *, mode: str | None = None, idol: str | None = None) -> float:
    """合并后的模板参数（如 outing_hp_line）。"""
    t = load()
    params = _merged_params(t, t.layers(mode, idol, _plan_of(idol) if t.needs_plan else None))
    v = params.get(name)
    return v if v is not None else default


def pick(res: Resolved, rows: list[dict], legal: list[int], main: str | None) -> tuple[Spec, list[int], list[str]]:
    """优先级列表里第一个今天可选、合法的动作 → (动作, 对得上的选项序号, 跳过了哪些)。都不行返回 (None, [], 跳过原因)。"""
    skipped = []
    for s in res.specs:
        on_page = [i for i, r in enumerate(rows) if s.matches(r, main)]
        hits = [i for i in on_page if i in legal]
        if hits:
            return s, hits, skipped
        skipped.append(f"{s.label(main)}{'不合法' if on_page else '今天没有'}")
    return None, [], skipped  # type: ignore[return-value]


# ---------------------------------------------------------------- 兼容旧接口（knowledge.SCHEDULE_TEMPLATE / template_option）
def builtin_table() -> tuple[dict[str, dict[int, str | None]], float]:
    """内置文件 → 旧的 SCHEDULE_TEMPLATE 形状（{produce id: {步: 动作 | None（条件分支）}}）和 outing_hp_line。"""
    tf = read_file(BUILTIN_PATH, builtin=True)
    out: dict[str, dict[int, str | None]] = {}
    for pid, mk in (("produce-007", "hif.qualify"), ("produce-008", "hif.main")):
        b = tf.blocks.get(("", "", mk))
        if b is None:
            continue
        out[pid] = {
            k: (n.specs[0].option if isinstance(n, Leaf) and n.specs else None) for k, n in sorted(b.exact.items())
        }
    return out, float(tf.params.get("outing_hp_line", 21))


def builtin() -> Templates:
    """只有内置文件（给 LLM 看「社区模板」用：使用者覆盖了也照样给出社区的原模板作对照）。"""
    return load([])
