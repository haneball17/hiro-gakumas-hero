"""局后：成绩摘要和复盘页。直接读 trace 的 steps.jsonl 原始 JSON（不建契约对象：不同版本的 trace 字段会多出来，
建对象会报未知字段），考试分数和复盘页用 tools/viewer/build_exam_view.py。"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path

from hiro.cli.home import ensure_home
from hiro.cli.registry import CliError

_JOB = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")


def check_job(jid: str) -> str:
    if not _JOB.match(jid or ""):
        raise CliError("bad_args", f"任务编号不对：{jid}", "用 hiro run status 看任务编号", exit_code=2)
    return jid


def trace_base(jid: str) -> str:
    """任务对应那一局的 trace 基名：续打任务接在上一段后面（jobs.resume_chain 写进参数的 trace = <基名>-rN），
    成绩摘要 / 复盘 / 汇总按整局读；没有接段的任务就是任务编号本身。"""
    import json
    import re

    try:
        p = json.loads((ensure_home() / "jobs" / jid / "job.json").read_text(encoding="utf-8")).get("params") or {}
    except (OSError, ValueError):
        return jid
    return re.sub(r"-r\d+$", "", p.get("trace") or "") or jid


def traces_dir() -> Path:
    return ensure_home() / "work" / "traces"


def segments(traces: Path, base: str) -> list[Path]:
    """一个任务的 trace：<编号> 和续跑段 <编号>-rN（按 N 排）。"""
    segs = [traces / base] + sorted(
        traces.glob(base + "-r*"),
        key=lambda p: int(p.name.rsplit("-r", 1)[1]) if p.name.rsplit("-r", 1)[1].isdigit() else 0,
    )
    return [s for s in segs if (s / "steps.jsonl").is_file()]


def uses_hidden(traces: Path, base: str) -> bool:
    """这个任务的任何一段用过数据来源插件给的隐藏信息（plugins.json 的 uses_hidden）。"""
    import json

    for seg in segments(traces, base):
        try:
            if json.loads((seg / "plugins.json").read_text(encoding="utf-8")).get("uses_hidden"):
                return True
        except (OSError, ValueError, AttributeError):
            continue
    return False


def hidden_note(traces: Path, base: str) -> str:
    """成绩旁的标注：这局没用过隐藏信息为空；用过种子还原（gakumas-engine 锁到种子，plugins.json 的 hidden_fields 里有 seed）
    明确写「用了种子还原」；别的隐藏信息写通用说法。战绩汇总要把这些局单列、不和正常战绩混算。"""
    import json

    note = ""
    for seg in segments(traces, base):
        try:
            plug = json.loads((seg / "plugins.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(plug, dict) or not plug.get("uses_hidden"):
            continue
        fields = plug.get("hidden_fields")
        names = {n for v in fields.values() for n in v} if isinstance(fields, dict) else set()
        if "seed" in names:
            return SEED_NOTE
        note = HIDDEN_NOTE
    return note


HIDDEN_NOTE = "用了隐藏信息，战绩单独统计"
SEED_NOTE = "用了种子还原，战绩单独统计"


def _viewer():
    from hiro.cli.paths import REPO

    p = str(REPO / "tools" / "viewer")
    if p not in sys.path:
        sys.path.insert(0, p)
    import build_exam_view

    return build_exam_view


def is_lesson(label: str | None) -> bool:
    """初 / N.I.A 的课程（hajime-lesson-vo-sp、nia-lesson-da…）：复盘页按考试切分时也算一段，但不是考试。"""
    return "-lesson" in (label or "").lower()


def exam_scores(base: str, traces: Path) -> list[dict]:
    """每场考试的最终分（复盘页的考试切分，有结算名次页就用结算分）。课程不算考试（N80：「6 场考试：2 / 0 / 837 / 0 / 4 / 13,928」
    把课程分也列进来，运行状态的成绩格同样）；课程照旧在复盘页里。读不了就空。"""
    try:
        data = _viewer().build(base, traces)
    except Exception:  # noqa: BLE001 复盘工具对老 trace 读不了不影响摘要
        return []
    return [
        {"label": e.get("label"), "score": e.get("final_score"), **({"permil": e["permil"]} if e.get("permil") else {})}
        for e in data.get("exams") or []
        if not is_lesson(e.get("label"))
    ]


def tops_results(base: str, traces: Path) -> list[dict]:
    results = []
    for seg in segments(traces, base):
        for path in sorted(seg.glob("tops-result-*.json")):
            try:
                row = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(row, dict) or not isinstance(row.get("section"), int):
                continue
            if any(row.get(k) is not None and not isinstance(row[k], int) for k in ("grade", "score")):
                continue
            results.append(row)
    return results


def tops_line(results: list[dict]) -> str:
    if not results:
        return ""
    last = results[-1]
    grade = f"{last['grade']} 级" if last.get("grade") else "等级未识别"
    score = f" · {last['score']:,} 分" if last.get("score") is not None else ""
    return f"TOPS 完成 {len(results)} 局 · 末局第 {last['section']} 关 · {grade}{score}"


def build_review_html(base: str, traces: Path) -> str:
    v = _viewer()
    data = v.build(base, traces)
    if not data["exams"]:
        raise CliError("no_exam", "这一局没有考试步骤，没有复盘页", "复盘页只给有考试的对局")
    from deck_view import attach_decks

    attach_decks(data, v._segments(traces, base))
    return v.TEMPLATE.read_text(encoding="utf-8").replace("/*__DATA__*/null", json.dumps(data, ensure_ascii=False))


def summarize(base: str) -> dict:
    traces = traces_dir()
    segs = segments(traces, base)
    if not segs:
        raise CliError("no_trace", f"任务 {base} 没有对局记录", "只有对局（hif / hajime / nia / tower / tops）才有记录")
    steps = decisions = llm = recov = 0
    by_source: Counter = Counter()
    final_page = None
    for seg in segs:
        for line in (seg / "steps.jsonl").open(encoding="utf-8"):
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            steps += 1
            page = ((rec.get("observation") or {}).get("page") or {}).get("name")
            final_page = page or final_page
            dec = rec.get("decision")
            if dec:
                decisions += 1
                by_source[dec.get("source") or "?"] += 1
                llm += len(dec.get("llm") or [])
            recov += sum(1 for n in rec.get("notes") or [] if str(n).startswith("recover:"))
    hidden = uses_hidden(traces, base)
    return {
        "job": base,
        "segments": [s.name for s in segs],
        "steps": steps,
        "decisions": decisions,
        "by_source": dict(by_source),
        "llm_calls": llm,
        "recoveries": recov,
        "final_page": final_page,
        "exams": exam_scores(base, traces),
        **({"tops_results": rows} if (rows := tops_results(base, traces)) else {}),
        "uses_hidden": hidden,  # 用过种子还原 / 隐藏信息：战绩单独统计，agent 读到分数时要带上这个标记
        "hidden_note": hidden_note(traces, base) if hidden else "",
    }


def farm_line(traces: Path, base: str) -> str:
    """刷回忆：这局刷出了什么回忆（hiro.brain.farm.write_result 写的 farm_result.json，取最后一段的）。没有就空。"""
    text = ""
    for seg in segments(traces, base):
        try:
            text = json.loads((seg / "farm_result.json").read_text(encoding="utf-8")).get("text") or text
        except (OSError, ValueError, AttributeError):
            continue
    return text


def score_line(exams: list[dict]) -> str:
    scores = [e for e in exams if e.get("score") is not None]
    if not scores:
        return ""
    return f"{len(scores)} 场考试：" + " / ".join(f"{e['score']:,}" for e in scores)
