"""外部策略插件的三种代理（考试出牌 / 育成 / 数据来源），把 hiro.plugins 的接口翻成 JSON-RPC（设计稿 8.2）。

代理创建时只记配置，第一次调用才起进程（hiro.plugins_external.ExternalProcess）。
- 考试：exam.decide 回 {pick, reason?, hidden?}，pick 是 legal 的下标（JSON 往返后动作参数类型会变，所以不回动作本身）；
  越界抛错（GuardedAdvisor 按不合法交回原来的出招）；回 null = 这一步不管。这一步真的执行了才发 exam.executed 通知、
  才记隐藏信息：声明了 uses_hidden 的插件定过一步就打标记；回复带 hidden 的把字段名记进 plugins.json；没声明却回了 hidden
  照样打标记，并在警告里写明。
- 育成：produce.decide 回 Decision 字典（可带 hidden）或 null。
- 数据来源：source.read 回 {t, fields, meta, hidden} 或 null。
- 单步超时：strategy.json 的 timeouts 写了就用它，否则考试 30 秒、育成 60 秒、数据来源 1 秒；超时杀进程，这一步交回内置。
"""

from __future__ import annotations

import dataclasses
import enum
import math
import os
from pathlib import Path
from typing import Any

from hiro.plugins_external import ExternalProcess

EXAM_TIMEOUT_S = 30.0
PRODUCE_TIMEOUT_S = 60.0
SOURCE_TIMEOUT_S = 1.0
DECLARED = "(声明了 uses_hidden)"  # plugins.json hidden_fields 里声明了 uses_hidden、没逐字段申报时记的名字
_DROP = object()


def jsonable(x: Any) -> Any:
    """转成 JSON 能表示的样子：契约 / 有 to_dict 的用它，dataclass 展开，dict / list 递归。转不了的：字典里那一项不传，
    列表里放 None 占位（不改下标）；NaN / inf 写成 None。"""
    if isinstance(x, float) and not math.isfinite(x):
        return None  # NaN / inf：严格的 JSON 解析器（Go / JS）读不了
    if x is None or isinstance(x, (bool, int, float, str)):
        return x
    if hasattr(x, "to_dict") and callable(x.to_dict):
        try:
            return jsonable(x.to_dict())
        except Exception:  # noqa: BLE001  to_dict 出错：当转不了
            return _DROP
    if dataclasses.is_dataclass(x) and not isinstance(x, type):
        return jsonable(dataclasses.asdict(x))
    if isinstance(x, dict):
        out = {}
        for k, v in x.items():
            j = jsonable(v)
            if j is not _DROP:
                out[str(k)] = j
        return out
    if isinstance(x, (list, tuple, set, frozenset)):
        return [
            None if j is _DROP else j for j in (jsonable(v) for v in x)
        ]  # 占位不丢：下标（exam.decide 的 pick）不能错位
    if isinstance(x, enum.Enum):
        return jsonable(x.value)
    return _DROP


def _clean(x: Any) -> Any:
    j = jsonable(x)
    return None if j is _DROP else j


def _major() -> str:
    from hiro.contracts import VERSION

    return VERSION.split(".")[0]


class _ExternalProxy:
    """三种代理共用：id、版本、来源、声明；进程懒启动。"""

    origin = "external"
    enforces_timeout = (
        True  # 按 strategy.json timeouts 自己限时、超时杀进程（考试 / 育成 / 数据来源的调用方不再另起线程计时）
    )

    def __init__(self, entry: dict[str, Any], decl: dict[str, Any]) -> None:
        self.id: str = entry["id"]
        self.version: str = str(entry.get("version") or "?")
        self.contracts: str = _major()
        self.source_kind: str = str(entry.get("source") or "local")
        self.uses_hidden: bool = bool(entry.get("uses_hidden"))
        self.decl = decl
        pages = decl.get("pages")
        self.pages: frozenset[str] | None = frozenset(pages) if pages else None
        self.modes: frozenset[str] | None = frozenset(decl["modes"]) if decl.get("modes") else None
        self._mode: str | None = None  # 这一段的模式 / 偶像（调用方 bind 告诉代理；用来按偶像取超时、跳过没声明的模式）
        self._idol: str | None = None
        home = Path(entry.get("_home") or os.environ.get("HIRO_HOME") or entry.get("dir") or ".")
        self.process = ExternalProcess(
            self.id,
            dir=entry.get("dir") or ".",
            command=list(entry["command"]),
            home=home,
            role="advisor",
            log=home / "plugins" / "logs" / f"plugin-{self.id}.log",
        )

    @property
    def label(self) -> str:
        return f"{self.id}@{self.version}"

    def bind(self, *, mode: str | None, idol: str | None) -> None:
        """调用方（GuardedAdvisor / plugin_gate / 数据来源）在开局回调前告诉代理这一段的模式和偶像。"""
        self._mode, self._idol = mode, idol

    def _skip_mode(self) -> bool:
        """插件声明了 modes、这一段的模式不在里面：不问插件，交回内置（手改 strategy.json 用全局键时也不越界）。"""
        return self.modes is not None and self._mode is not None and self._mode not in self.modes

    def _timeout(self, default: float) -> float:
        from hiro import strategy

        t = strategy.current().explicit_timeout(self.id, idol=self._idol)
        return default if t is None else t

    def _call(self, method: str, params: Any, default_timeout: float) -> Any:
        from hiro.plugin_record import RECORD

        if not self.process.alive() and RECORD.trace_dir is not None:  # stderr 写到这段对局的 trace 目录
            self.process.log = Path(RECORD.trace_dir) / f"plugin-{self.id}.log"
        return self.process.call(method, params, timeout=self._timeout(default_timeout))

    def _hidden(self, names: set[str]) -> None:
        """记隐藏信息：回复带的字段名；声明了 uses_hidden 的插件没逐字段申报时记 DECLARED。没声明却回了 hidden 加一条警告。"""
        from hiro.plugin_record import RECORD

        if names and not self.uses_hidden:
            RECORD.warn(
                f"插件 {self.label} 没声明 uses_hidden，却给了画面上看不到的信息（{'、'.join(sorted(names))}），这局照样单独标记"
            )
        if self.uses_hidden and not names:
            names = {DECLARED}
        RECORD.hidden(names, self.label)

    def close(self) -> None:
        self.process.close()


def _hidden_names(res: dict[str, Any]) -> set[str]:
    h = res.get("hidden")
    if isinstance(h, dict):
        return {str(k) for k in h}
    if isinstance(h, (list, tuple)):
        return {str(k) for k in h}
    return {"hidden"} if h else set()


class ExamProxy(_ExternalProxy):
    """考试出牌。"""

    def __init__(self, entry: dict[str, Any], decl: dict[str, Any]) -> None:
        super().__init__(entry, decl)
        self._last: tuple[list[Any], int, set[str]] | None = None  # (legal, pick, hidden 字段名)：等 executed

    def on_round_start(self, round_no: int, context: dict[str, Any]) -> None:
        self.process.reset_budget()  # 每场考试重新给两次启动机会
        self._call("exam.round_start", {"round_no": round_no, "context": _clean(context)}, EXAM_TIMEOUT_S)

    def decide(self, state: Any, memory: Any, previews: Any, legal: list[Any]) -> Any:
        from hiro.contracts.decision import Decision

        self._last = None
        if self._skip_mode():
            return None
        params = {
            "state": _clean(state),
            "memory": _clean(memory),
            "previews": _clean(previews),
            "legal": _clean(legal),
        }
        res = self._call("exam.decide", params, EXAM_TIMEOUT_S)
        if res is None:
            return None
        if not isinstance(res, dict) or not isinstance(res.get("pick"), int) or isinstance(res.get("pick"), bool):
            raise ValueError(f"exam.decide 要回 {{pick: 下标}} 或 null，收到 {res!r}")
        pick = res["pick"]
        if not 0 <= pick < len(legal):
            raise ValueError(f"pick={pick} 越界（合法动作 {len(legal)} 个）")
        self._last = (list(legal), pick, _hidden_names(res))
        return Decision(action=legal[pick], reason=str(res.get("reason") or ""), source="plugin")

    def executed(self, action: Any) -> None:
        last, self._last = self._last, None
        if last is None:
            return
        _legal, pick, names = last
        if self.uses_hidden or names:
            self._hidden(names)
        self.process.notify("exam.executed", {"pick": pick})

    def not_executed(self, action: Any, why: str) -> None:
        last, self._last = self._last, None
        if last is not None:
            self.process.notify("exam.not_executed", {"pick": last[1], "reason": why})

    def on_round_end(self, result: dict[str, Any] | None) -> None:
        self._call("exam.round_end", {"result": _clean(result)}, EXAM_TIMEOUT_S)


class ProduceProxy(_ExternalProxy):
    """育成决策点。"""

    def __init__(self, entry: dict[str, Any], decl: dict[str, Any]) -> None:
        super().__init__(entry, decl)
        if self.pages is None:  # 不写 pages = 这个模式的全部育成页面（和初星助手的整模式开关一致）
            from hiro.strategy import PRODUCE_PAGES, TOPS_PAGES

            self.pages = frozenset(TOPS_PAGES if self.modes == {"tops"} else PRODUCE_PAGES)

    def begin(self, context: dict[str, Any]) -> None:
        self.process.reset_budget()
        self._call("produce.begin", {"context": _clean(context)}, PRODUCE_TIMEOUT_S)

    def decide(self, page: str, state: Any, *, n_options: int | None, kw: dict[str, Any]) -> Any:
        from hiro.contracts.decision import Decision

        if self._skip_mode():
            return None
        params = {"page": page, "state": _clean(state), "n_options": n_options, "kw": _clean(kw)}
        res = self._call("produce.decide", params, PRODUCE_TIMEOUT_S)
        if res is None:
            return None
        if not isinstance(res, dict):
            raise ValueError(f"produce.decide 要回 Decision 字典或 null，收到 {res!r}")
        res = dict(res)
        names = _hidden_names(res)
        res.pop("hidden", None)
        d = Decision.from_dict(res)
        if self.uses_hidden or names:
            self._hidden(names)
        return d

    def end(self, result: dict[str, Any] | None) -> None:
        self._call("produce.end", {"result": _clean(result)}, PRODUCE_TIMEOUT_S)


class SourceProxy(_ExternalProxy):
    """数据来源（隐藏字段由 hiro.loop.sources 按 SourceRead.hidden 记）。"""

    def __init__(self, entry: dict[str, Any], decl: dict[str, Any]) -> None:
        super().__init__(entry, decl)
        self.trust: str = str(decl.get("trust") or "screen")

    def start(self, context: dict[str, Any]) -> None:
        self.process.reset_budget()
        self._call("source.start", {"context": _clean(context)}, PRODUCE_TIMEOUT_S)

    def read(self, page: str, frame_t: float, state: Any) -> Any:
        from hiro.plugins import SourceRead

        res = self._call("source.read", {"page": page, "frame_t": frame_t, "state": _clean(state)}, SOURCE_TIMEOUT_S)
        if res is None:
            return None
        if not isinstance(res, dict) or "t" not in res:
            raise ValueError(f"source.read 要回 {{t, fields, meta, hidden}} 或 null，收到 {res!r}")
        return SourceRead(
            t=float(res["t"]),
            fields=dict(res.get("fields") or {}),
            meta=dict(res.get("meta") or {}),
            hidden=dict(res.get("hidden") or {}),
        )

    def stop(self) -> None:
        self._call("source.stop", None, SOURCE_TIMEOUT_S)
