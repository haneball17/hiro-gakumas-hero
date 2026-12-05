"""hiro job list / show / frame：通用助手查任务状态用的只读命令（设计 2026-12-04「查询工具」）。

直接读 HIRO_HOME/jobs/<任务编号>/（job.json、events.jsonl、frames/、live/），不经过服务：服务没开、任务早就结束了也能查。
job frame 把一张画面压成 ≤720 宽的 JPEG（≤150 KB）写到 HIRO_HOME/work/agent-frames/，返回路径：
接口类模型由桌面程序读这张图发过去，Claude / Codex 命令行直接按路径看。
"""

from __future__ import annotations

import contextlib
import json
import re
from pathlib import Path

from hiro.cli.home import hiro_home
from hiro.cli.registry import Arg, CliError, Risk, command

FRAME_MAX_W = 720
FRAME_MAX_BYTES = 150_000
AGENT_FRAMES_KEEP = 20  # work/agent-frames 最多留几张（交给模型的中转副本）
IMAGE_EXT = (".jpg", ".jpeg", ".png")
EVENT_TEXT_MAX = 400
JOB_ID = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$"
)  # 任务编号只认这些字符：Windows 上 "C:x" 会变成盘符路径跳出 jobs（终审 M8）  # 每条事件只留这么多字，长日志行截断


def _jobs_dir() -> Path:
    return hiro_home() / "jobs"


def _job_dir(jid: str) -> Path:
    d = _jobs_dir() / jid
    if not JOB_ID.match(jid or "") or not (d / "job.json").is_file():
        raise CliError("no_job", f"没有任务 {jid}", "用 job list 看最近的任务编号")
    return d


def _read_job(d: Path) -> dict:
    try:
        return json.loads((d / "job.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _brief(d: Path, j: dict) -> dict:
    return {
        "id": j.get("id") or d.name,
        "kind": j.get("kind"),
        "state": j.get("state"),
        "summary": (j.get("summary") or "").strip(),
        "reason": j.get("reason") or "",
        "started_at": j.get("started_at"),
        "ended_at": j.get("ended_at"),
    }


@command(
    "job list",
    Risk.READ,
    "最近的任务（新的在前）：编号、种类、状态（done / failed / stopped …）、出错原因、开始结束时间。查出错先用它找任务编号。",
    args=(Arg("--limit", "最多几条", type="int", default=10),),
)
def _list(a: dict) -> dict:
    root = _jobs_dir()
    rows = []
    if root.is_dir():
        for d in root.iterdir():
            if (d / "job.json").is_file():
                rows.append(_brief(d, _read_job(d)))
    rows.sort(key=lambda r: (r.get("started_at") or 0, r["id"]), reverse=True)
    return {"jobs": rows[: max(1, int(a["limit"] or 10))]}


def _tail_events(d: Path, n: int) -> list[dict]:
    """最后 n 条事件（不含实时画面事件），文字过一遍密钥打码（终审 I5：日志行里可能有 Key）。"""
    from hiro.cli import redact

    p = d / "events.jsonl"
    if not p.is_file():
        return []
    secrets = redact.known_secrets(hiro_home())
    out = []
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("type") == "frame":  # 实时画面事件只是「有新帧」，对排查没用
            continue
        keep = {
            k: e.get(k)
            for k in ("seq", "t", "type", "text", "page", "action", "source", "warnings")
            if e.get(k) not in (None, [], "")
        }
        if isinstance(keep.get("text"), str):
            keep["text"] = redact.text(keep["text"], secrets)
        if isinstance(keep.get("warnings"), list):  # 警告里可能回显带 Key 的原始参数（CodeRabbit #373 第二轮）
            keep["warnings"] = [redact.text(w, secrets) if isinstance(w, str) else w for w in keep["warnings"]]
        if isinstance(keep.get("text"), str) and len(keep["text"]) > EVENT_TEXT_MAX:
            keep["text"] = keep["text"][:EVENT_TEXT_MAX] + "…"
        out.append(keep)
    return out[-n:]


def _images(folder: Path) -> list[Path]:
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.iterdir() if p.suffix.lower() in IMAGE_EXT)


@command(
    "job show",
    Risk.READ,
    "一个任务的详情：种类、参数、状态、出错原因、最后几条事件（日志和每一步的决策）、存了几张画面。排查出错时用。",
    args=(Arg("id", "任务编号"), Arg("--events", "最后几条事件", type="int", default=40)),
)
def _show(a: dict) -> dict:
    d = _job_dir(a["id"])
    j = _read_job(d)
    frames = _images(d / "frames")
    live = _images(d / "live")
    return {
        **_brief(d, j),
        "params": j.get("params") or {},
        "exit_code": j.get("exit_code"),
        "events": _tail_events(d, max(1, int(a["events"] or 40))),
        "frames": {"count": len(frames), "last": frames[-1].name if frames else None, "live": len(live)},
    }


def _pick_frame(d: Path, which: str) -> Path | None:
    frames, live = _images(d / "frames"), _images(d / "live")
    if which and which != "last":
        for p in (*frames, *live):
            if p.name == which:
                return p
        return None
    return (frames or live or [None])[-1]


@command(
    "job frame",
    Risk.READ,
    "取一个任务的一张画面（缺省最后一帧，一般就是出错时的画面；frames/ 没有就用实时画面 live/），"
    "压成小图存到本机，返回 path（图片文件路径）、width、height、source（原图）。要看出错时游戏画面时用。",
    args=(Arg("id", "任务编号"), Arg("--which", "哪一张：last（缺省）或 job show 里列出的文件名", default="last")),
)
def _frame(a: dict) -> dict:
    from hiro.cli.cmd_agent import _read_json

    import cv2

    settings = _read_json(hiro_home() / "settings.json")
    if isinstance(settings, dict) and settings.get("error_shots_to_model_off"):
        # 设置里关了「出错分析附截图」：画面一律不交给模型，命令行模型（Claude / Codex）也拿不到（CodeRabbit #375）
        raise CliError(
            "frames_off", "设置里关了「出错分析附截图」，不能把游戏画面给模型看", "用 job show 看事件和判页结果"
        )
    d = _job_dir(a["id"])
    src = _pick_frame(d, a.get("which") or "last")
    if src is None:
        raise CliError("no_frame", "这个任务没有存下画面", "出错截图可能在设置里关掉了；用 job show 看日志")
    img = cv2.imdecode(_read_bytes(src), cv2.IMREAD_COLOR)
    if img is None:
        raise CliError("bad_frame", f"画面文件读不出来：{src.name}")
    h, w = img.shape[:2]
    if w > FRAME_MAX_W:
        img = cv2.resize(img, (FRAME_MAX_W, round(h * FRAME_MAX_W / w)), interpolation=cv2.INTER_AREA)
    data = b""
    for q in (80, 65, 50, 35):
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, q])
        data = buf.tobytes() if ok else b""
        if data and len(data) <= FRAME_MAX_BYTES:
            break
    out_dir = hiro_home() / "work" / "agent-frames"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{d.name}-{src.stem}.jpg"
    out.write_bytes(data)
    _trim(out_dir, keep=out)
    return {"path": str(out), "width": img.shape[1], "height": img.shape[0], "source": str(src)}


def _trim(out_dir: Path, keep: Path) -> None:
    """agent-frames 只是交给模型的中转：只留最新的 AGENT_FRAMES_KEEP 张（CodeRabbit #373 第三轮）。"""
    files = sorted((f for f in out_dir.glob("*.jpg") if f != keep), key=lambda f: f.stat().st_mtime, reverse=True)
    for f in files[AGENT_FRAMES_KEEP - 1 :]:
        with contextlib.suppress(OSError):
            f.unlink()


def _read_bytes(p: Path):
    import numpy as np

    return np.frombuffer(p.read_bytes(), np.uint8)  # 中文路径在 Windows 上 cv2.imread 读不了


@command(
    "job fixes",
    Risk.READ,
    "常见失败对照表全文：每条的白话原因、怎么修、可以先查的工具。",
)
def _fixes(a: dict) -> dict:
    from hiro import agent_fixes

    return {"fixes": [{k: v for k, v in e.items() if k != "patterns"} for e in agent_fixes.FIXES]}


@command(
    "job advise",
    Risk.READ,
    "按常见失败对照表给一个任务的修复建议：用它的出错原因和最后的事件去查（matches，命中的在前）。"
    "任务出错先调它，命中了就照着说；没命中再照 diagnose-job skill 自己查。",
    args=(Arg("id", "任务编号"),),
)
def _advise(a: dict) -> dict:
    from hiro import agent_fixes

    d = _job_dir(a["id"])
    j = _read_job(d)
    reason = j.get("reason") or ""
    # 先只看任务自己的出错原因：命中了就只给这些，免得旧 warning 命中表里排在前面的条目抢了第一条
    matches = agent_fixes.match(reason)
    if not matches:
        parts = [reason]
        for e in _tail_events(d, 30):
            parts.append(str(e.get("text") or ""))
            parts.extend(str(w) for w in e.get("warnings") or [])
        matches = agent_fixes.match("\n".join(parts))
    return {"job": d.name, "reason": reason, "matches": matches}
