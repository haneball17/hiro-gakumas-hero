"""hiro report bundle：把出错任务的材料打包成 zip，写好固定格式的 issue 正文和群消息（设计 2026-12-04「整理错误信息」）。

程序不上传任何东西：zip 写在 HIRO_HOME/reports/，玩家自己去 GitHub 提交（预填标题和正文的新建 issue 链接，zip 拖进去）或发群里。
zip 里：job.json、events.jsonl、最后几张画面、doctor 结果（doctor.json）、版本 / 平台 / 打码后的设置摘要（about.json）。
密钥一律打码（hiro.cli.redact：本机存的 Key 按值替换 + 安全正则，日志行仍是合法 JSON），JSON 里键名像密钥的值也打码。settings.json 原文不放。
截图里有玩家昵称和 ID，不自动打码，结果里的 privacy_note 提醒玩家。
"""

from __future__ import annotations

import io
import json
import platform
import time
import urllib.parse
import zipfile

from hiro.cli.home import hiro_home
from hiro.cli.registry import Arg, Risk, command

ISSUE_NEW = "https://github.com/matto49/hiro-gakumas-hero/issues/new"
FRAMES_MAX = 10
EVENTS_MAX = 400
PRIVACY_NOTE = "截图里可能有你的游戏昵称和 ID，介意的话提交前自己打码；密钥和账号密码已经去掉。"


def _version() -> str:
    try:
        from hiro.version import system_version

        return str(system_version() or "开发版")
    except Exception:  # noqa: BLE001
        return "未知"


def _doctor() -> dict:
    try:
        from hiro.cli.cmd_doctor import _doctor as run

        return run({"probe": False, "ask_accessibility": False})
    except Exception as e:  # noqa: BLE001  自检本身出错也照样打包，写明原因
        return {"error": f"{type(e).__name__}: {e}"}


def _bad_items(doc: dict) -> list[str]:
    return [
        f"{i.get('title')}：{i.get('detail')}"
        for i in doc.get("items") or []
        if i.get("ok") is False and not i.get("optional")
    ]


def _issue(job: dict, doc: dict, version: str, plat: str, frames: int) -> tuple[str, str]:
    name = (job.get("summary") or job.get("kind") or job.get("id") or "").strip()
    reason = (job.get("reason") or "（没有写原因）").strip()
    title = f"[出错] {name}：{reason[:40]}"
    bad = _bad_items(doc)
    body = "\n".join(
        [
            f"【现象】{name} 出错停下：{reason}",
            "【复现】（请补充：第几次出现、之前做了什么、换过什么设置）",
            f"【环境】初星助手 {version} · {plat} · 自检不正常的项：{'；'.join(bad) if bad else '无'}",
            f"【附件】任务 {job.get('id')} 的材料包（job.json、事件日志、最后 {frames} 张画面、自检结果），请把 zip 拖到这里",
        ]
    )
    return title, body


@command(
    "report bundle",
    Risk.READ,
    "整理一个出错任务的材料给开发者：打包 zip（任务信息、事件日志、最后几张画面、自检结果，密钥已打码），"
    "返回 zip 路径、固定格式的 issue 标题 / 正文、群消息文本、预填好的 GitHub 新建 issue 链接。不上传任何东西，由玩家自己提交。",
    args=(Arg("id", "任务编号"),),
)
def _bundle(a: dict) -> dict:
    from hiro.cli import redact
    from hiro.cli.cmd_agent import _mask, _read_json
    from hiro.cli.cmd_job import _images, _job_dir, _read_job

    d = _job_dir(a["id"])
    job = _read_job(d)
    home = hiro_home()
    doc = _doctor()
    version = _version()
    plat = f"{platform.system()} {platform.release()} {platform.machine()}"
    secrets = redact.known_secrets(home)

    def _redact(t: str) -> str:
        return redact.text(t, secrets)

    settings = _read_json(home / "settings.json")
    about = {
        "app_version": version,
        "platform": plat,
        "python": platform.python_version(),
        "settings": _mask(settings) if isinstance(settings, dict) else {},
        "bundled_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    frames = (_images(d / "frames") or _images(d / "live"))[-FRAMES_MAX:]
    events = []
    p = d / "events.jsonl"
    if p.is_file():
        events = p.read_text(encoding="utf-8", errors="replace").splitlines()[-EVENTS_MAX:]

    out_dir = home / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"issue-{d.name}.zip"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("job.json", _redact(json.dumps(_mask(job), ensure_ascii=False, indent=1)))
        z.writestr("events.jsonl", "\n".join(_redact(x) for x in events) + "\n")
        z.writestr("doctor.json", _redact(json.dumps(doc, ensure_ascii=False, indent=1)))
        z.writestr("about.json", _redact(json.dumps(about, ensure_ascii=False, indent=1)))
        for f in frames:
            z.write(f, f"frames/{f.name}")
    tmp = out.with_name(out.name + ".tmp")  # 先写临时文件再换上：中途断了不留半截 zip（CodeRabbit #378）
    tmp.write_bytes(buf.getvalue())
    tmp.replace(out)

    # 标题 / 正文 / 群消息也打码：出错原因可能带着日志里的密钥，预填链接一打开就发给 GitHub（CodeRabbit #378）
    # 先对整段原因 / 摘要打码再截标题：先截会把本机 Key 截成半截、按值认不出来（CodeRabbit #378）
    shown = {**job, **{k: _redact(str(job[k])) for k in ("reason", "summary", "kind") if job.get(k)}}
    title, body = (_redact(x) for x in _issue(shown, doc, version, plat, len(frames)))
    url = ISSUE_NEW + "?" + urllib.parse.urlencode({"title": title, "body": body})
    group = f"【初星助手报错】{title}\n{body}\n（材料包：任务 {d.name}）"
    return {
        "zip": str(out),
        "size": out.stat().st_size,
        "frames": len(frames),
        "issue_title": title,
        "issue_body": body,
        "issue_url": url,
        "group_message": group,
        "privacy_note": PRIVACY_NOTE,
    }
