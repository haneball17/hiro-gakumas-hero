"""hiro usage …：模型调用的 token 用量与花费（设计稿 docs/ryugi/specs/2026-11-25-token-usage-design.md §4，逻辑参考 ccusage）。

都是只读命令：读 HIRO_HOME/usage/*.jsonl（流水账）和各任务的 jobs/<id>/usage.json；桌面「用量」插件和对话助手都调这些。
"""

from __future__ import annotations

import json
import re

from hiro.cli.home import hiro_home
from hiro.cli.registry import Arg, CliError, Risk, command
from hiro.usage import ledger
from hiro.usage import report as usage_report

_RANGE = (
    Arg("--since", "从这一天起（YYYY-MM-DD，含；写 YYYY-MM 是这个月 1 号起）"),
    Arg("--until", "到这一天为止（YYYY-MM-DD，含；写 YYYY-MM 是到这个月底）"),
    Arg("--breakdown", "每组再按模型拆", type="bool"),
)


def _day(v: str, *, end: bool) -> str:
    """YYYY-MM-DD 原样；YYYY-MM 补成月初 / 月底；别的写法报错（按字符串比较，写错会悄悄筛成空表）。"""
    v = str(v).strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
        return v
    if re.fullmatch(r"\d{4}-\d{2}", v):
        return v + ("-31" if end else "-01")
    raise CliError("bad_args", f"日期看不懂：{v}", "写成 YYYY-MM-DD（例如 2026-11-25）或 YYYY-MM")


def _rows(a: dict | None = None) -> list[dict]:
    a = a or {}
    since = _day(a["since"], end=False) if a.get("since") else None
    until = _day(a["until"], end=True) if a.get("until") else None
    rows = ledger.read_rows(hiro_home() / "usage")
    if since:
        rows = [r for r in rows if (r.get("ts") or "")[:10] >= since]
    if until:
        rows = [r for r in rows if (r.get("ts") or "")[:10] <= until]
    return rows


def _table(rows: list[dict], key: str | None, breakdown: bool = False) -> dict:
    prices = usage_report.load_prices()
    (totals,) = usage_report.summarize(rows, prices=prices) or [{"key": "all", "calls": 0}]
    totals.pop("key", None)
    return {"rows": usage_report.summarize(rows, key=key, breakdown=breakdown, prices=prices), "totals": totals,
            "prices_checked": prices.get("checked")}  # fmt: skip


@command(
    "usage daily",
    Risk.READ,
    "模型用量按天汇总：调用次数、token（输入 / 输出 / 缓存读 / 缓存写）、花费（按币种）。",
    args=_RANGE,
)
def _daily(a: dict) -> dict:
    return _table(_rows(a), "day", bool(a.get("breakdown")))


@command("usage monthly", Risk.READ, "模型用量按月汇总（同 usage daily）。", args=_RANGE)
def _monthly(a: dict) -> dict:
    return _table(_rows(a), "month", bool(a.get("breakdown")))


@command("usage job", Risk.READ, "一个任务的模型用量：合计、按来源（决策 / 兜底）和模型拆、每次调用一行。"
         "这一局停了再续打、分了几段时另给 game：各段任务编号（segments）、这是第几段（segment）和整局合计。",
         args=(Arg("job", "任务编号（hiro run status 里的 id）", required=True),))  # fmt: skip
def _job(a: dict) -> dict:
    jid = str(a["job"])
    saved = hiro_home() / "jobs" / jid / "usage.json"
    rows = None
    if saved.is_file():  # 局结束时定下来的那份
        out = json.loads(saved.read_text(encoding="utf-8"))
    else:
        out = usage_report.job_usage(jid, rows := _rows())
    if game := _game_usage(jid, rows):
        out["game"] = game
    return out


def _game_usage(jid: str, rows: list[dict] | None) -> dict | None:
    """N126：这个任务所在的那一局分了几段（停了再续打）时，整局的合计：segments、segment（第几段）和各项用量加总；只有一段为 None。"""
    from hiro.cli.jobs import game_members, read_game_key

    jobs = hiro_home() / "jobs"
    if (key := read_game_key(jobs / jid)) is None:
        return None
    segs = game_members(jobs, {jid: key})[key[0]]
    if len(segs) < 2:
        return None
    mine = [r for r in (_rows() if rows is None else rows) if r.get("job") in segs]
    (total,) = usage_report.summarize(mine) or [{"key": "all", **usage_report.empty()}]
    total.pop("key", None)
    return {"segments": segs, "segment": segs.index(jid) + 1, **total}


@command("usage chat", Risk.READ, "对话助手的模型用量，按对话分组。", args=(Arg("--thread", "只看这个对话"),))
def _chat(a: dict) -> dict:
    rows = [r for r in _rows() if r.get("source") == "chat" and (not a.get("thread") or r.get("thread") == a["thread"])]
    return _table(rows, "thread")


@command("usage recent", Risk.READ, "最近几局的模型用量（每局一行：模式、偶像、调用次数、token、花费；分了几段的局并成一行，segments 列出各段）。",
         args=(Arg("--limit", "最多几局（缺省 20）", type="int"),))  # fmt: skip
def _recent(a: dict) -> dict:
    """一局一行（N126）：停了再续打的几段并成一行，用最后一段的编号，segments 列出各段，用量加总；「平均每局」按局算。
    到了条数也接着往前读，把已列出的局更早的段加完（任务编号按开局时刻，早于这几局第一段就停）。"""
    from hiro.cli.jobs import JOB_STAMP, game_of

    out: list[dict] = []
    games: dict[str, tuple[dict, list[tuple[int, str]]]] = {}
    limit = a.get("limit") or 20
    jobs = hiro_home() / "jobs"
    for d in sorted(jobs.glob("*/usage.json"), reverse=True) if jobs.is_dir() else []:
        jid = d.parent.name
        if len(out) >= limit and jid < min((g if JOB_STAMP.fullmatch(g) else "" for g in games), default=jid + "~"):
            break
        try:
            u = json.loads(d.read_text(encoding="utf-8"))
            meta_p = d.parent / "job.json"
            meta = json.loads(meta_p.read_text(encoding="utf-8")) if meta_p.is_file() else {}
        except ValueError:
            continue
        key = game_of(meta) if isinstance(meta, dict) and meta.get("id") == jid else None
        if key and key[0] in games:  # 已列出那一局更早的一段：加进去
            row, segs = games[key[0]]
            _add_usage(row, u)
            segs.append((key[1], jid))
            row["started_at"] = meta.get("started_at") or row["started_at"]
            continue
        if len(out) >= limit:
            continue
        row = {"job": jid, "kind": meta.get("kind"), "summary": meta.get("summary"),
               "params": meta.get("params") or {}, "started_at": meta.get("started_at"),
               **{k: u.get(k) for k in USAGE_KEYS}}  # fmt: skip
        out.append(row)
        if key:
            games[key[0]] = (row, [(key[1], jid)])
    for row, segs in games.values():
        if len(segs) > 1:
            row["segments"] = [jid for _, jid in sorted(segs)]
    return {"jobs": out, "prices_checked": usage_report.load_prices().get("checked")}


USAGE_KEYS = ("calls", "total", "cost", "subscription_usd", "unpriced", "no_usage")


def _add_usage(row: dict, u: dict) -> None:
    """把另一段的用量（usage.json）加进这一行：次数、token、各币种花费分别相加。"""
    for k in ("calls", "total", "unpriced", "no_usage", "subscription_usd"):
        if u.get(k) is not None:
            row[k] = (row.get(k) or 0) + u[k]
    cost = dict(row.get("cost") or {})
    for cur, v in (u.get("cost") or {}).items():
        cost[cur] = cost.get(cur, 0.0) + v
    row["cost"] = cost
