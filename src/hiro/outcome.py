"""任务结果通道：子进程把「为什么停 / 哪里降级了 / 做成了什么」写进结构化的结果文件，任务管理（hiro.cli.jobs）照它报告。

为什么要有（12-09 日志重构）：原来任务结束原因由任务管理从子进程输出的文字里猜——最后一条「停下：」、没有就最后一条
ERROR 日志、再没有就 traceback 尾行、句尾「…停下」，「结果：」另接；约 20 个任务入口各写各的 try / except / print / 退出码，
兜底降级只写一行 warning。换个报错、换个阶段、换个模式就猜错或猜不到（N295 N297 #130 #263 #346 #468 #521 #522 …），
12-09 偶像之路整场出牌都退回 uinet，任务结果里一个字都没有。

怎么用：
- 任务入口一律 ``raise SystemExit(outcome.main(main))``：main 兜住所有退出路径——ResumeBlocked（要人接手）、设备异常、
  没接住的异常、argparse 参数错、返回非 0 却没说原因——每条都写出一条 stop。包装进程（account_guard 等）套着里面的任务时，
  里面写过原因外面就不再补。
- ``stop(message)``：要停下、且原因要给人看时（等价于原来的 print("停下：…")，但写进结果文件）。
- ``degraded(what, why, fallback=…, where=…)``：某个功能没用上、换成了别的做法（出牌搜索 → uinet、LLM → 规则、
  SIMD → RapidOCR…）。同一件事按 (what, fallback) 合并计数，日志里只提示第一次。由兜底机制自己调，不靠调用方记得。
- ``result(text)``：做成了什么（等价于原来的 print("结果：…")）。

结果文件路径由任务管理通过环境变量 HIRO_OUTCOME 传进来（包装进程和里面的任务、一键全收集的各步共用一份）；
没有这个变量（命令行直接跑）时只打印不写文件。写文件失败不影响任务。
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sys
import threading
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ENV = "HIRO_OUTCOME"
STOP_PREFIX = "停下："
RESULT_PREFIX = "结果："
WHERE_MAX = 20  # 一件降级记下的出处（第几层 / 哪一场）最多这么多个
WHY_MAX = 120  # 降级原因压成一行、最多这么多字（完整的进日志）
OTHER_PREFIX, OTHER_SUFFIX = "其他 ", " 种原因"
WHY_KINDS = 8  # 同一项降级最多留这么多种原因（次数多的优先），其余并成「其他 N 种原因」
TEXT_ITEMS = 4  # degraded_text 最多列几件
TEXT_WHY = 2  # 每件最多列几种原因
TEXT_WHERE = 4  # 每件最多列几个出处

_lock = threading.Lock()
_announced: set[tuple[str, str]] = set()  # 这个进程里日志已提示过的降级 (what, fallback)
_last_error: list[logging.LogRecord] = []  # 这个进程里最近一条 ERROR 以上的日志（返回非 0 又没写原因时用）
_usage: list[str] = []  # 这次 main 里 argparse 报的错（「the following arguments are required: --idol」）
_local: list[dict[str, Any]] = []  # 这个进程记的降级（没有结果文件时，最外层 main 结束打一行汇总）
_depth = [0]  # main 套了几层（包装和里面的任务在同一进程时，只在最外层汇总）
logger = logging.getLogger("hiro.outcome")


def _reset_for_tests() -> None:
    _announced.clear()
    _last_error.clear()
    _usage.clear()
    _local.clear()
    _depth[0] = 0


def path() -> Path | None:
    p = os.environ.get(ENV, "").strip()
    return Path(p) if p else None


def mark() -> int:
    """当前写到哪了（stop_since 用）：调度子步骤的任务在每步开始前记一下。"""
    p = path()
    try:
        return p.stat().st_size if p is not None and p.is_file() else 0
    except OSError:
        return 0


def _write(rec: dict[str, Any]) -> None:
    p = path()
    if p is None:
        return
    rec = {"t": round(time.time(), 3), "pid": os.getpid(), **rec}
    line = json.dumps(rec, ensure_ascii=False) + "\n"
    try:
        with _lock, p.open("a", encoding="utf-8") as f:
            f.write(line)
    except OSError as e:  # 写不进去（磁盘满、路径不对）：任务照跑，日志里留一句
        _say(f"（结果文件写不进去：{e}）")


def _say(text: str) -> None:
    try:
        print(text, flush=True)
    except (OSError, ValueError):  # 输出管道断了、控制台编码不了中文（cp1252）：不能打断任务，改写日志（复审 #8）
        with contextlib.suppress(Exception):
            logger.warning("%s", text)


# ---------------------------------------------------------------- 三种记录


def stop(message: str, *, kind: str = "blocked", detail: str | None = None) -> None:
    """要停下、原因要给人看。kind：blocked（要人处理）/ device（设备）/ crash（程序出错）/ usage（参数）/ exit（没写明原因）。"""
    message = " ".join(str(message).split()) or "（没有说明）"
    # 「没写明原因」不带「停下：」前缀：任务管理遇到它会回日志里找里面进程的 traceback / 错误日志，这行不能被当成原因（审查 #1）
    _say(f"（{message}）" if kind == "exit" else STOP_PREFIX + message)
    _write({"type": "stop", "kind": kind, "message": message, **({"detail": detail} if detail else {})})


def degraded(what: str, why: str, *, fallback: str | None = None, where: str | None = None) -> None:
    """what 没用上（原因 why），改用 fallback；where 是出处（第几层、哪一场）。日志里同一件事只提示第一次。"""
    key = (what, fallback or "")
    full = " ".join(str(why).split())  # 异常文字带换行时日志会被拆成几条
    why = full if len(full) <= WHY_MAX else full[: WHY_MAX - 1] + "…"
    rec = {"type": "degraded", "what": what, "why": why, "fallback": fallback, "where": where}
    with _lock:
        first = key not in _announced
        _announced.add(key)
        _local.append(rec)
    # 每次都进日志（带出处和完整原因，排查用）；显眼的「⚠」只打第一次
    logger.info("没用上：%s%s：%s%s", what, f" → {fallback}" if fallback else "", full, f"（{where}）" if where else "")
    if first:
        tail = f"（{where}）" if where else ""
        _say(
            f"⚠ {what}没用上"
            + (f"，改用 {fallback}" if fallback else "")
            + f"：{why}{tail}（之后同样的不再逐条提示，任务结束时汇总）"
        )
    _write(rec)


def stop_for(e: BaseException) -> int:
    """接住的停机异常（ResumeBlocked / 设备异常）→ 写原因，返回退出码 3。入口里自己接住、还要做收尾时用；
    统一入口 main 也是这样处理的。"""
    from hiro.devices.base import DeviceError

    if isinstance(e, DeviceError):
        stop(f"{type(e).__name__}: {e}", kind="device")
    else:
        stop(str(e), kind="blocked")
    return 3


def stop_since(offset: int) -> str | None:
    """mark 之后（子步骤里）写下、还没被 handled 掉的最后一条停下原因；没有结果文件 / 没写返回 None。"""
    p = path()
    stops = _open_stops(_records(p, offset)) if p is not None else []
    return stops[-1]["message"] if stops else None


def handled() -> None:
    """前面子步骤的停下已经处理了、任务接着往下跑（补扫回忆没做完照样开局、一键全收集某步失败接着下一步）：
    之前的 stop 不再算结束原因。要让人知道那一步没做成，另外记 degraded。"""
    _write({"type": "handled"})


def result(text: str) -> None:
    """做成了什么（任务结束时显示）。"""
    _say(RESULT_PREFIX + text)
    _write({"type": "result", "text": text})


# ---------------------------------------------------------------- 统一入口


def _tap_errors() -> Callable[[], None]:
    """记下最近一条 ERROR 以上的日志：挂在 record factory 上（不加处理器，不影响各入口自己的 logging.basicConfig）。"""
    old = logging.getLogRecordFactory()

    def factory(*args, **kwargs):
        rec = old(*args, **kwargs)
        if rec.levelno >= logging.ERROR:
            _last_error[:] = [rec]
        return rec

    logging.setLogRecordFactory(factory)
    return lambda: logging.setLogRecordFactory(old)


def _where(tb) -> str:
    """出错位置：traceback 里最后一个本项目的帧（跳过本模块、标准库、site-packages），写成「文件:行 函数」。"""
    stdlib = os.path.dirname(os.__file__).replace("\\", "/")
    me = __file__.replace("\\", "/")

    def ours(f: traceback.FrameSummary) -> bool:
        name = f.filename.replace("\\", "/")
        return name != me and not name.startswith(stdlib) and "site-packages" not in name

    frames = traceback.extract_tb(tb)
    own = [f for f in frames if ours(f)]
    if not (own or frames):
        return ""
    f = (own or frames)[-1]
    name = f.filename.replace("\\", "/")
    if "/src/" in name:  # …/src/hiro/x.py → hiro/x.py
        name = name.rsplit("/src/", 1)[1]
    else:
        for root in ("tools", "tests"):
            if f"/{root}/" in name:
                name = root + "/" + name.rsplit(f"/{root}/", 1)[1]
                break
    return f"{name}:{f.lineno} {f.name}"


def crash_what(e: BaseException) -> str:
    """异常名 + 说明（「OSError: [Errno 28] …」）：任务管理拿它过白话规则（磁盘满、设备断开…）。"""
    return f"{type(e).__name__}: {e}" if str(e) else type(e).__name__


def crash_message(e: BaseException) -> str:
    """没接住的异常 → 一句话：异常名 + 说明 + 出错位置（完整 traceback 另外进日志）。"""
    what = crash_what(e)
    where = _where(e.__traceback__)
    return f"程序出错停下了（{what}）" + (f"，位置 {where}" if where else "")


def _open_stops(recs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """最后一次 handled 之后的 stop（之前的已被包装进程处理掉）。"""
    out: list[dict[str, Any]] = []
    for r in recs:
        if r.get("type") == "handled":
            out.clear()
        elif r.get("type") == "stop" and r.get("message"):
            out.append(r)
    return out


def _code(c: Any) -> int:
    """入口返回值 / SystemExit.code → 退出码（同 Python 的约定：None 是 0，整数原样，别的打出来按 1）。"""
    if c is None:
        return 0
    if isinstance(c, int):
        return int(c)
    _say(str(c))  # sys.exit("说明")
    return 1


def main(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> int:
    """任务入口：``raise SystemExit(outcome.main(main))``。返回退出码；任何结束方式都留下原因（成功除外）。"""
    from hiro.devices.base import DeviceError
    from hiro.loop.errors import ResumeBlocked

    start = mark()
    untap = _tap_errors()
    unpatch = _tap_usage()
    _last_error.clear()
    if _depth[0] == 0:
        _local.clear()
    _depth[0] += 1
    try:
        try:
            code = _code(fn(*args, **kwargs))
        except (ResumeBlocked, DeviceError) as e:
            code = stop_for(e)
        except SystemExit as e:
            if isinstance(e.code, str) and e.code.strip():  # sys.exit("说明")：说明就是原因
                stop(e.code)
            code = 1 if isinstance(e.code, str) else _code(e.code)
            if code == 2 and stop_since(start) is None:  # argparse：用法错误，说明已打在上面
                stop(f"命令参数不对：{_usage[-1] if _usage else '看日志里的 usage'}", kind="usage")
        except KeyboardInterrupt:
            raise  # 用户 / 任务管理叫停：由任务管理记「已停止」
        except Exception as e:  # noqa: BLE001  入口兜底：没接住的异常也要留下原因
            traceback.print_exc(file=sys.stdout)
            stop(crash_message(e), kind="crash", detail=crash_what(e))
            code = 1
        if code != 0 and stop_since(start) is None:
            last = _last_error[0].getMessage() if _last_error else None
            stop(
                f"任务退出（代码 {code}），没写明原因"
                + (f"；最后一条错误日志：{last}" if last else "，看日志最后几行"),
                kind="exit",
            )
        if _depth[0] == 1 and path() is None and _local:  # 命令行直接跑（没有结果文件）：结束时汇总一行（N196）
            _say("没用上的：" + _merge(_local).degraded_text())
        return code
    finally:
        _depth[0] -= 1
        unpatch()
        untap()


def _tap_usage() -> Callable[[], None]:
    """main 执行期间记下 argparse 的报错（参数错时写进原因）；结束时还原。"""
    import argparse

    orig = argparse.ArgumentParser.error

    def error(self, message):  # type: ignore[no-untyped-def]
        _usage.append(message)
        return orig(self, message)

    _usage.clear()
    argparse.ArgumentParser.error = error  # type: ignore[method-assign]

    def restore() -> None:
        argparse.ArgumentParser.error = orig  # type: ignore[method-assign]

    return restore


# ---------------------------------------------------------------- 读（任务管理用）


def _records(p: Path, offset: int = 0) -> list[dict[str, Any]]:
    try:
        with p.open("rb") as f:
            f.seek(offset)
            raw = f.read()
    except OSError:
        return []
    out = []
    for line in raw.split(b"\n"):
        try:
            rec = json.loads(line)
        except ValueError:
            continue  # 半行 / 坏行
        if isinstance(rec, dict):
            out.append(rec)
    return out


@dataclass
class Outcome:
    stops: list[dict[str, Any]] = field(default_factory=list)
    # 按 (what, fallback) 合并：count / why{原因: 次数} / where[]（前 WHERE_MAX 个）/ where_n（一共几处）
    degraded: list[dict[str, Any]] = field(default_factory=list)
    results: list[str] = field(default_factory=list)

    @property
    def stop(self) -> dict[str, Any] | None:
        """结束原因：最后一条 stop（一键全收集等容忍了前面子步骤的停下、最后自己停的，以最后的为准）。"""
        return self.stops[-1] if self.stops else None

    @property
    def result(self) -> str | None:
        return self.results[-1] if self.results else None

    def degraded_text(self) -> str:
        """一句话汇总降级，写法同界面（app/plugin/job.go DegradedLines）：
        「出牌搜索没用上 9 次，改用 uinet：原因（6 次）；原因（2 次）等（tower-3、tower-4 等 5 处）」。"""
        parts = []
        for d in self.degraded[:TEXT_ITEMS]:
            line = f"{d['what']}没用上 {d['count']} 次" + (f"，改用 {d['fallback']}" if d.get("fallback") else "")
            whys = sorted((w for w in d["why"] if w.strip()), key=lambda w: (_is_other(w), -d["why"][w], w))
            if whys:
                shown = [w if len(whys) == 1 else f"{w}（{d['why'][w]} 次）" for w in whys[:TEXT_WHY]]
                line += "：" + "；".join(shown) + ("等" if len(whys) > TEXT_WHY else "")
            if d["where"]:
                n = max(d.get("where_n", 0), len(d["where"]))
                line += "（" + "、".join(d["where"][:TEXT_WHERE]) + (f" 等 {n} 处" if n > TEXT_WHERE else "") + "）"
            parts.append(line)
        if len(self.degraded) > TEXT_ITEMS:
            parts.append(f"另有 {len(self.degraded) - TEXT_ITEMS} 项")
        return "；".join(parts)


def _other(n: int) -> str:
    return f"{OTHER_PREFIX}{n}{OTHER_SUFFIX}"


def _is_other(why: str) -> bool:
    """_merge 并出来的「其他 N 种原因」：排序时放最后，不挤掉真正的原因（界面 app/plugin/job.go 同样处理）。"""
    return why.startswith(OTHER_PREFIX) and why.endswith(OTHER_SUFFIX)


def _merge(recs: list[dict[str, Any]]) -> Outcome:
    o = Outcome(stops=_open_stops(recs))
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    places: dict[tuple[str, str], set[str]] = {}
    for rec in recs:
        t = rec.get("type")
        if t == "result" and rec.get("text"):
            o.results.append(str(rec["text"]))
        elif t == "degraded" and rec.get("what"):
            key = (str(rec["what"]), str(rec.get("fallback") or ""))
            d = merged.setdefault(
                key, {"what": key[0], "fallback": rec.get("fallback"), "count": 0, "why": {}, "where": [], "where_n": 0}
            )
            d["count"] += 1
            why = str(rec.get("why") or "")
            d["why"][why] = d["why"].get(why, 0) + 1
            where = rec.get("where")
            seen = places.setdefault(key, set())
            if where and str(where) not in seen:
                seen.add(str(where))
                d["where_n"] = len(seen)
                if len(d["where"]) < WHERE_MAX:
                    d["where"].append(str(where))
    # 每步都不一样的原因：只留次数多的几种（界面 / 通知看得出规律，job.json 不无限变大）
    for d in merged.values():
        if len(d["why"]) > WHY_KINDS:
            ranked = sorted(d["why"].items(), key=lambda kv: (-kv[1], kv[0]))
            keep, rest = ranked[: WHY_KINDS - 1], ranked[WHY_KINDS - 1 :]
            d["why"] = {**dict(keep), _other(len(rest)): sum(n for _, n in rest)}
    o.degraded = list(merged.values())
    return o


def read(p: Path | None) -> Outcome:
    return _merge(_records(p)) if p is not None else Outcome()
