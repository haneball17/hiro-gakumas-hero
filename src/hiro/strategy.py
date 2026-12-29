"""选用哪些插件：strategy.json（2026-11-25 插件架构 spec 4.2；扩展按模式、按偶像分流与插件参数透传）。

文件由 HIRO_STRATEGY_FILE 指定（初星助手开局时把 HIRO_HOME/strategy.json 和本局参数合成一份放进任务目录）；没设 = 全部用内置，
和引入插件前完全一样。和 HIRO_STRATEGY（KAA 培育流程类）无关。

    {
      "version": 1,
      "sources": ["gkms_hook"],                          数据来源，按顺序问，同档位前面的优先
      "exam": "gnrpa_pro",                               考试出牌；"exam.<模式>" 按模式覆盖（hif / hajime / nia / tower）
      "produce": {"ACTION_SELECT": "uinet"},             育成：页面名 → 插件 id；"produce.<模式>" 按模式覆盖；写 "builtin" 退回内置
      "options": {"gnrpa_pro": {"budget_ms": 1200}},     插件参数字典；"options.<模式>" 按模式覆盖，合并后透传给插件
      "idols": {                                         按偶像覆盖（支持偶像卡 id 如 i_card-shro-3-007，或角色短码如 shro）
        "shro": {
          "exam.hif": "gakumas_engine",
          "produce.hif": {"SELECT_CARD": "hiro_picker"},
          "options": {"gakumas_engine": {"budget_ms": 2000}}
        }
      },
      "timeouts": {"uinet": 60}                          单步超时（秒）
    }

查找优先级（由细到粗，任一层写 "builtin" 可覆盖外层并退回内置）：
  精确偶像卡 + 模式 > 精确偶像卡 > 角色短码 + 模式 > 角色短码 > 全局 + 模式 > 全局。
插件参数 options 按相反顺序（由粗到细）逐层浅合并，返回副本。
写错的键、不认识的页面只记进 warnings，不报错（开局照常，对应决策点用内置）。
"""

from __future__ import annotations

import copy
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from hiro.plugins import BUILTIN

ENV = "HIRO_STRATEGY_FILE"
DEFAULT_TIMEOUT_S = 60.0
SOURCE_TIMEOUT_S = 1.0  # 数据来源每帧同步问，超过这个就不等（数据本来也只认 0.5 秒内的）
EXAM_MODES = ("hif", "hajime", "nia", "tower")
MODES = (*EXAM_MODES, "tops")
TOPS_PAGES = (
    "TOPS_LESSON_SELECT",
    "TOPS_REWARD",
    "TOPS_SETUP",
    "TOPS_SETUP_ENHANCE",
    "TOPS_SETUP_CUSTOMIZE",
    "TOPS_BREAKTHROUGH",
)
# 育成决策点 = ProduceDeciders.decide 的分派表（tests/test_strategy.py 核对两边一致）
PRODUCE_PAGES = (
    "ACTION_SELECT",
    "SELECT_CARD",
    "SELECT_DRINK",
    "CONSULT",
    "STUDY",
    "OUTING",
    "HIF_ROUND_INTERVAL",
    "SELECT_PITEM",
    "EVENT_CHOICE",
    "EXAM_CARD_MOVE",
    "PDRINK_MAX",
    "SPECIAL_GUIDANCE",
    "FORMATION",
    "TOWER_FORMATION",
    "TOWER_RETRY",
    "QUALIFY_MEMORY",
    "SKILL_CARD_CHANGE_1",
    "SKILL_CARD_CHANGE_2",
    "SKILL_CARD_REMOVAL",
    "SKILL_CARD_ENHANCE",
    "PDRINK_MAX_CONFIRM",
    "NIA_SALES_PLACE",
    "NIA_SALES_EVENT",
    "NIA_AUDITION_SELECT",
    "EXAM_RETRY",
)
_SCOPE_KEYS = (
    {"exam", "produce", "options", "timeouts"}
    | {f"exam.{m}" for m in EXAM_MODES}
    | {f"produce.{m}" for m in MODES}
    | {f"options.{m}" for m in MODES}
)
_KEYS = {"version", "sources", "idols"} | _SCOPE_KEYS


def normalize_idol(idol: str | None) -> str | None:
    """偶像标识规范化：去空白、把皮肤 id（i_card-skin-…）转成偶像卡 id（i_card-…）。"""
    if not isinstance(idol, str):
        return None
    s = idol.strip()
    if not s:
        return None
    return s.replace("i_card-skin-", "i_card-")


def idol_char(idol: str | None) -> str | None:
    """从偶像卡 id（i_card-shro-3-007）提取角色短码（shro）；本身已是短码时原样返回。"""
    s = normalize_idol(idol)
    if not s:
        return None
    if s.startswith("i_card-"):
        parts = s.split("-")
        return parts[1] if len(parts) >= 2 and parts[1] else None
    return s


def idol_lookup_keys(idol: str | None) -> list[str]:
    """偶像查找键列表（由细到粗）：[精确偶像卡 id, 角色短码]，去重。"""
    norm = normalize_idol(idol)
    if not norm:
        return []
    out = [norm]
    ch = idol_char(norm)
    if ch and ch not in out:
        out.append(ch)
    return out


# 随包育成插件默认接管的页面（插件 id → 页面）。插件本机用不了（没装 GKMS、HIRO_GKMS=0）时不生效
DEFAULT_PRODUCE: dict[str, tuple[str, ...]] = {
    "gkms": ("ACTION_SELECT", "SELECT_CARD", "SKILL_CARD_CHANGE_1", "SKILL_CARD_CHANGE_2", "SKILL_CARD_REMOVAL",
             "SKILL_CARD_ENHANCE", "CONSULT", "HIF_ROUND_INTERVAL"),
}  # fmt: skip


def default_produce(page: str) -> str | None:
    """没在 strategy.json 里写的育成页面默认用哪个随包插件；没有 / 用不了为 None（2026-11-26 GKMS 插件 spec 4.4：
    装了 GKMS 就默认启用；12-07 用户定插件市场里它是「内置」卡、随初星助手发布）。"""
    from hiro import plugins

    for pid, pages in DEFAULT_PRODUCE.items():
        if pid == "gkms" and os.environ.get("HIRO_GKMS") == "0":
            continue
        if page in pages and plugins.get_by_id("produce_advisor", pid) is not None:
            return pid
    return None


def _id(v: Any) -> str | None:
    if not isinstance(v, str) or not v.strip() or v.strip() == BUILTIN:
        return None
    return v.strip()


def _id_or_builtin(v: Any) -> str | None:
    """插件 id，或显式的 builtin（用于局部覆盖外层配置退回内置）。"""
    if isinstance(v, str) and v.strip() == BUILTIN:
        return BUILTIN
    return _id(v)


def _norm_mode(mode: str | None) -> str | None:
    if not isinstance(mode, str):
        return None
    m = mode.strip().lower()
    return m if m in MODES else None


@dataclass
class IdolStrategy:
    """单个偶像（偶像卡 id 或角色短码）下的覆盖配置。"""

    exam: dict[str, str] = field(default_factory=dict)
    produce: dict[str, str] = field(default_factory=dict)  # page → pid / "builtin"
    produce_modes: dict[str, dict[str, str]] = field(default_factory=dict)  # mode → {page → pid / "builtin"}
    options: dict[str, dict[str, Any]] = field(default_factory=dict)  # pid → {k: v}
    options_modes: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)  # mode → {pid → {k: v}}
    timeouts: dict[str, float] = field(default_factory=dict)


@dataclass
class Strategy:
    sources: list[str] = field(default_factory=list)
    exam: dict[str, str] = field(default_factory=dict)  # "" = 所有模式；"hif" 等 = 按模式覆盖
    produce: dict[str, str] = field(default_factory=dict)  # 全局页面 → 插件 id（保持旧字段类型兼容）
    produce_modes: dict[str, dict[str, str]] = field(default_factory=dict)  # mode → {page → pid / "builtin"}
    options: dict[str, dict[str, Any]] = field(default_factory=dict)  # 全局 pid → {k: v}
    options_modes: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)  # mode → {pid → {k: v}}
    idols: dict[str, IdolStrategy] = field(default_factory=dict)  # 规范偶像键 → 覆盖配置
    timeouts: dict[str, float] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)  # 合成后的原样配置（写进 plugins.json / plugins list）

    def _scopes(self, idol: str | None) -> list[IdolStrategy | Strategy]:
        scopes: list[IdolStrategy | Strategy] = [self.idols[k] for k in idol_lookup_keys(idol) if k in self.idols]
        scopes.append(self)
        return scopes

    def produce_for(self, page: str, mode: str | None = None, idol: str | None = None) -> str | None:
        """这一页在指定模式 / 偶像下生效的育成插件 id；显式 builtin 返回 None。哪一层都没写时，随包插件把这一页列为默认页面、
        且本机能用时用它（default_produce）。"""
        m = _norm_mode(mode)
        for scope in self._scopes(idol):
            if m and page in scope.produce_modes.get(m, {}):
                pid = scope.produce_modes[m][page]
                return None if pid == BUILTIN else pid
            if page in scope.produce:
                pid = scope.produce[page]
                return None if pid == BUILTIN else pid
        return default_produce(page)

    def exam_for(self, mode: str | None, idol: str | None = None) -> str | None:
        """这个模式 / 偶像下生效的考试出招插件 id；没配或显式 builtin 返回 None。"""
        m = _norm_mode(mode)
        for scope in self._scopes(idol):
            if m and m in scope.exam:
                pid = scope.exam[m]
                return None if pid == BUILTIN else pid
            if "" in scope.exam:
                pid = scope.exam[""]
                return None if pid == BUILTIN else pid
        return None

    def options_for(self, plugin_id: str, mode: str | None = None, idol: str | None = None) -> dict[str, Any]:
        """某插件在指定模式 / 偶像下生效的参数字典（深拷贝，由粗到细逐层浅合并）。"""
        m = _norm_mode(mode)
        out: dict[str, Any] = {}
        # 由粗到细：全局 → 角色短码 → 精确偶像卡；每层内部先通用 options 再 options.<mode>
        for scope in reversed(self._scopes(idol)):
            if (layer := scope.options.get(plugin_id)) is not None:
                out.update(copy.deepcopy(layer))
            if m and (mlayer := scope.options_modes.get(m, {}).get(plugin_id)) is not None:
                out.update(copy.deepcopy(mlayer))
        return out

    def timeout_for(self, plugin_id: str, idol: str | None = None) -> float:
        t = self.explicit_timeout(plugin_id, idol)
        return DEFAULT_TIMEOUT_S if t is None else t

    def explicit_timeout(self, plugin_id: str, idol: str | None = None) -> float | None:
        """timeouts 里明确给这个插件写的单步超时（没写为 None；调用方用各自的缺省）。"""
        for scope in self._scopes(idol):
            if plugin_id in scope.timeouts:
                return float(scope.timeouts[plugin_id])
        return None

    def source_timeout_for(self, plugin_id: str, idol: str | None = None) -> float:
        for scope in self._scopes(idol):
            if plugin_id in scope.timeouts:
                return float(scope.timeouts[plugin_id])
        return SOURCE_TIMEOUT_S

    def referenced_plugins(self) -> list[tuple[str, str]]:
        """配置里引用到的全部插件（含按模式、按偶像覆盖），去重排序并跳过 builtin。"""
        seen: set[tuple[str, str]] = set()
        for sid in self.sources:
            seen.add(("observation_source", sid))
        for scope in [self, *self.idols.values()]:
            for v in scope.exam.values():
                if v != BUILTIN:
                    seen.add(("exam_advisor", v))
            for v in scope.produce.values():
                if v != BUILTIN:
                    seen.add(("produce_advisor", v))
            for mp in scope.produce_modes.values():
                for v in mp.values():
                    if v != BUILTIN:
                        seen.add(("produce_advisor", v))
        return sorted(seen)

    def mapping(self) -> dict[str, Any]:
        """生效对应表：决策点 → 插件 id / 参数（只列配了的）。"""
        out: dict[str, Any] = {"sources": list(self.sources)}
        _emit_scope_mapping(out, "", self)
        for ik, sub in self.idols.items():
            _emit_scope_mapping(out, f"idols.{ik}.", sub)
        defaults = []
        for page in PRODUCE_PAGES:
            if (
                page not in self.produce and (pid := default_produce(page)) is not None
            ):  # 写了 builtin 的也在 produce 里
                out[f"produce.{page}"] = pid
                defaults.append(f"produce.{page}")
        if defaults:
            out["defaults"] = (
                defaults  # 没在 strategy.json 全局层写、由随包插件默认接管的决策点（按模式 / 偶像写的照样优先）
            )
        return out


def _emit_scope_mapping(out: dict[str, Any], prefix: str, scope: Strategy | IdolStrategy) -> None:
    for k, v in scope.exam.items():
        out[prefix + "exam" + (f".{k}" if k else "")] = v
    for k, v in scope.produce.items():
        out[f"{prefix}produce.{k}"] = v
    for m, pages in scope.produce_modes.items():
        for k, v in pages.items():
            out[f"{prefix}produce.{m}.{k}"] = v
    for pid, opts in scope.options.items():
        if opts:
            out[f"{prefix}options.{pid}"] = copy.deepcopy(opts)
    for m, by_pid in scope.options_modes.items():
        for pid, opts in by_pid.items():
            if opts:
                out[f"{prefix}options.{m}.{pid}"] = copy.deepcopy(opts)


def _parse_produce_map(
    raw: Any,
    label: str,
    warnings: list[str],
    *,
    keep_builtin: bool,
    allowed: tuple[str, ...] = PRODUCE_PAGES,
) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        warnings.append(f"strategy.json 的 {label} 应该是「页面 → 插件 id」，收到 {raw!r}，忽略")
        return {}
    out: dict[str, str] = {}
    for page, pid in raw.items():
        if page not in allowed:
            warnings.append(f"strategy.json 里不认识的育成页面 {page!r}（{label}），忽略（可选：{', '.join(allowed)}）")
            continue
        if (p := _id(pid)) is not None:
            out[page] = p
        elif isinstance(pid, str) and pid.strip() == BUILTIN:
            if keep_builtin:
                out[page] = BUILTIN
        else:
            warnings.append(f"strategy.json 的 {label}.{page} 应该是插件 id，收到 {pid!r}，这一页用内置")
    return out


def _parse_options_map(raw: Any, label: str, warnings: list[str]) -> dict[str, dict[str, Any]]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        warnings.append(f"strategy.json 的 {label} 应该是「插件 id → 参数对象」，收到 {raw!r}，忽略")
        return {}
    out: dict[str, dict[str, Any]] = {}
    for pid, val in raw.items():
        p = _id(pid)
        if p is None:
            warnings.append(f"strategy.json 的 {label} 里插件 id {pid!r} 无效，忽略")
            continue
        if not isinstance(val, dict):
            warnings.append(f"strategy.json 的 {label}.{p} 应该是 JSON 对象，收到 {val!r}，忽略")
            continue
        out[p] = copy.deepcopy(val)
    return out


def _parse_timeouts(raw: Any, label: str, warnings: list[str]) -> dict[str, float]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        warnings.append(f"strategy.json 的 {label} 应该是「插件 id → 秒」，收到 {raw!r}，用默认超时")
        return {}
    out: dict[str, float] = {}
    for pid, sec in raw.items():
        try:
            out[str(pid)] = float(sec)
        except (TypeError, ValueError):
            warnings.append(f"strategy.json 里 {pid} 的超时 {sec!r} 不是数字，按默认 {DEFAULT_TIMEOUT_S:g} 秒")
    return out


def _parse_scope(
    d: dict[str, Any],
    scope: Strategy | IdolStrategy,
    warnings: list[str],
    *,
    prefix: str,
    keep_base_builtin: bool,
) -> None:
    for key, mode in [("exam", "")] + [(f"exam.{m}", m) for m in EXAM_MODES]:
        v = d.get(key)
        if v is None:
            continue
        if (e := _id_or_builtin(v)) is not None:
            scope.exam[mode] = e
        else:
            warnings.append(f"strategy.json 的 {prefix}{key} 应该是插件 id，收到 {v!r}，忽略")
    scope.produce = _parse_produce_map(d.get("produce"), f"{prefix}produce", warnings, keep_builtin=keep_base_builtin)
    for m in MODES:
        key = f"produce.{m}"
        if key in d and d.get(key) is not None:
            parsed = _parse_produce_map(
                d.get(key),
                f"{prefix}{key}",
                warnings,
                keep_builtin=True,
                allowed=TOPS_PAGES if m == "tops" else PRODUCE_PAGES,
            )
            if parsed:
                scope.produce_modes[m] = parsed
    scope.options = _parse_options_map(d.get("options"), f"{prefix}options", warnings)
    for m in MODES:
        key = f"options.{m}"
        if key in d and d.get(key) is not None:
            parsed = _parse_options_map(d.get(key), f"{prefix}{key}", warnings)
            if parsed:
                scope.options_modes[m] = parsed
    scope.timeouts = _parse_timeouts(d.get("timeouts"), f"{prefix}timeouts", warnings)


def from_dict(d: Any) -> Strategy:
    """配置 → Strategy。任何写错（键、类型）都只记进 warnings，不抛异常（开局照常，对应决策点用内置）。"""
    if d is not None and not isinstance(d, dict):
        return Strategy(warnings=[f"strategy.json 应该是 JSON 对象，收到 {type(d).__name__}，全部用内置"])
    s = Strategy(raw=dict(d or {}))
    if not d:
        return s
    for w in d.get("_warnings", []) if isinstance(d.get("_warnings"), list) else []:
        s.warnings.append(str(w))
    for k in d:
        if k not in _KEYS and k != "_warnings":
            s.warnings.append(f"strategy.json 里不认识的键 {k!r}，忽略")
    src = d.get("sources") if d.get("sources") is not None else []
    if isinstance(src, str):
        src = [x.strip() for x in src.split(",")]
    if not isinstance(src, list):
        s.warnings.append(f"strategy.json 的 sources 应该是 id 列表，收到 {src!r}，不用数据来源")
        src = []
    s.sources = [x for x in (_id(v) for v in src) if x]
    # 全局层也留着显式的 builtin：随包插件（GKMS）默认接管的页面，要靠它关掉（default_produce）
    _parse_scope(d, s, s.warnings, prefix="", keep_base_builtin=True)

    idols_raw = d.get("idols")
    if idols_raw is not None:
        if not isinstance(idols_raw, dict):
            s.warnings.append(f"strategy.json 的 idols 应该是「偶像标识 → 配置对象」，收到 {idols_raw!r}，忽略")
        else:
            for raw_k, sub_raw in idols_raw.items():
                ik = normalize_idol(raw_k if isinstance(raw_k, str) else None)
                if not ik:
                    s.warnings.append(f"strategy.json 的 idols 键 {raw_k!r} 无效，忽略")
                    continue
                if not isinstance(sub_raw, dict):
                    s.warnings.append(f"strategy.json 的 idols.{ik} 应该是 JSON 对象，收到 {sub_raw!r}，忽略")
                    continue
                for k in sub_raw:
                    if k not in _SCOPE_KEYS:
                        s.warnings.append(f"strategy.json 的 idols.{ik} 里不认识的键 {k!r}，忽略")
                sub = IdolStrategy()
                _parse_scope(sub_raw, sub, s.warnings, prefix=f"idols.{ik}.", keep_base_builtin=True)
                s.idols[ik] = sub
    return s


def read_file(path: Path | str | None) -> dict[str, Any]:
    """读配置文件；没有 / 读不了返回 {}（读不了的原因放进 _warnings）。"""
    if not path:
        return {}
    p = Path(path)
    if not p.is_file():
        return {}
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return {"_warnings": [f"读不了 {p}：{e}"]}
    return d if isinstance(d, dict) else {"_warnings": [f"{p} 不是 JSON 对象"]}


def load(path: Path | str | None) -> Strategy:
    return from_dict(read_file(path))


def _parse_opt_value(raw: str) -> Any:
    try:
        return json.loads(raw)
    except ValueError:
        return raw


def _apply_override_key(target: dict[str, Any], key: str, val: str, warnings: list[str], raw_part: str) -> None:
    if key.startswith("produce."):
        rest = key[len("produce.") :]
        head, dot, tail = rest.partition(".")
        if dot and head in MODES and tail:
            target.setdefault(f"produce.{head}", {})[tail] = val
        elif not dot and rest:
            target.setdefault("produce", {})[rest] = val
        else:
            warnings.append(f"开局参数 {raw_part!r} 的育成决策点不认识（produce.<页面> / produce.<模式>.<页面>）")
    elif key == "exam" or (key.startswith("exam.") and key[len("exam.") :] in EXAM_MODES):
        target[key] = val
    elif key.startswith("options."):
        parts = key[len("options.") :].split(".")
        if len(parts) == 2 and parts[0] and parts[1]:
            target.setdefault("options", {}).setdefault(parts[0], {})[parts[1]] = _parse_opt_value(val)
        elif len(parts) == 3 and parts[0] in MODES and parts[1] and parts[2]:
            target.setdefault(f"options.{parts[0]}", {}).setdefault(parts[1], {})[parts[2]] = _parse_opt_value(val)
        else:
            warnings.append(
                f"开局参数 {raw_part!r} 的选项格式应为 options.<插件id>.<键> 或 options.<模式>.<插件id>.<键>"
            )
    else:
        warnings.append(
            f"开局参数 {raw_part!r} 的决策点不认识（produce.<页面> / produce.<模式>.<页面> / exam / exam.<模式> / options.<插件>.<键> / idols.<偶像>.*）"
        )


def parse_overrides(plugins: str | None, sources: str | None) -> dict[str, Any]:
    """开局参数 → 覆盖用的配置片段：
    支持 produce.<页面> / produce.<模式>.<页面> / exam / exam.<模式> / options.<插件>.<键> / idols.<偶像>.*，
    逗号分隔；sources 写 "a,b"。"""
    out: dict[str, Any] = {"_warnings": []}
    for part in (plugins or "").split(","):
        part = part.strip()
        if not part:
            continue
        key, eq, val = part.partition("=")
        key, val = key.strip(), val.strip()
        if not eq or not key or not val:
            out["_warnings"].append(f"开局参数 {part!r} 应写成 决策点=插件 id")
            continue
        if key.startswith("idols."):
            rest = key[len("idols.") :]
            idol_raw, dot, sub_key = rest.partition(".")
            ik = normalize_idol(idol_raw)
            if not dot or not ik or not sub_key:
                out["_warnings"].append(f"开局参数 {part!r} 应写成 idols.<偶像>.<决策点>=<值>")
                continue
            target = out.setdefault("idols", {}).setdefault(ik, {})
            _apply_override_key(target, sub_key, val, out["_warnings"], part)
        else:
            _apply_override_key(out, key, val, out["_warnings"], part)
    if sources is not None and sources.strip():
        out["sources"] = [x.strip() for x in sources.split(",") if x.strip()]
    return out


def _merge_scope(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    out = dict(base) if isinstance(base, dict) else {}
    for k, v in (over or {}).items():
        if k == "produce" or k.startswith("produce."):
            base_p = out.get(k)
            out[k] = {**(base_p if isinstance(base_p, dict) else {}), **(v if isinstance(v, dict) else {})}
        elif k == "options" or k.startswith("options."):
            raw_o = out.get(k)
            base_o: dict[str, Any] = dict(raw_o) if isinstance(raw_o, dict) else {}
            if isinstance(v, dict):
                for pid, opts in v.items():
                    prev = base_o.get(pid)
                    if isinstance(opts, dict) and isinstance(prev, dict):
                        base_o[pid] = {**prev, **opts}
                    else:
                        base_o[pid] = opts
            out[k] = base_o
        elif k == "timeouts":
            base_t = out.get(k)
            out[k] = {**(base_t if isinstance(base_t, dict) else {}), **(v if isinstance(v, dict) else {})}
        elif k == "idols":
            raw_i = out.get("idols")
            base_i: dict[str, Any] = dict(raw_i) if isinstance(raw_i, dict) else {}
            if isinstance(v, dict):
                for ik, sub in v.items():
                    nk = normalize_idol(ik) or ik
                    # 若 base 里存了 skin id，也归并到规范 key 上
                    existing = base_i.pop(ik, None)
                    if nk in base_i and isinstance(base_i[nk], dict):
                        existing = base_i[nk]
                    if isinstance(sub, dict):
                        base_i[nk] = _merge_scope(existing if isinstance(existing, dict) else {}, sub)
                    else:
                        base_i[nk] = sub
            out["idols"] = base_i
        elif k == "_warnings":
            out["_warnings"] = list(out.get("_warnings") or []) + list(v)
        else:
            out[k] = v
    return out


def merge(base: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    """开局参数覆盖配置文件：produce / produce.<mode> 逐页覆盖、options 逐插件逐键覆盖、idols 逐偶像递归合并，其余键整体覆盖。"""
    out = _merge_scope(base if isinstance(base, dict) else {}, overrides or {})
    out.setdefault("version", 1)
    if not out.get("_warnings"):
        out.pop("_warnings", None)
    return out


_current: Strategy | None = None


def current() -> Strategy:
    """本进程生效的配置（按 HIRO_STRATEGY_FILE 读一次）。"""
    global _current
    if _current is None:
        _current = load(os.environ.get(ENV))
    return _current


def reset() -> None:
    """测试用：下次 current() 重新读。"""
    global _current
    _current = None
