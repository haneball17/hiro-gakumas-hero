"""任务种类与任务进程（hiro 服务里跑）。

每个任务是一个子进程（argv 是列表，不走 shell），stdout / stderr 的每一行变成一条事件，结束时补一条 done / failed。
事件写 HIRO_HOME/jobs/<编号>/events.jsonl，每行 {"seq", "t", "type", "text", ...}。
暂停 / 接手：往这个任务的 HIRO_PAUSE_FLAG 旗标文件写一行（主循环在检查点停下，不再点击）；继续：删掉旗标。
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import logging
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar

import hiro
from hiro import account_guard, outcome
from hiro.cli import reason_text
from hiro.cli.catalog import idol_name
from hiro.progress import parse as parse_progress
from hiro.state.modes import DEFAULT_FAMILY

# 读编成位缺省读所有已开放的模式（N246，12-10：同一句「扫描一下游戏里的编成」AI 有时只传初、有时初 + N.I.A，
# 第 29 / 43 / 69 张只读了初）。玩家点名某个模式时才传 scenario；写编成仍缺省初（DEFAULT_FAMILY）
SCAN_FORMATIONS_DEFAULT = "open"

logger = logging.getLogger(__name__)

REPO = Path(hiro.__file__).resolve().parents[2]  # 仓库根（tools/ 下的脚本从这里找）
LIVE = ("running", "paused", "takeover")
# 对局里用的 LLM（hiro.brain.llm.from_spec 读这些）：桌面程序按模型设置在确认开局时传过来；HIRO_LLM=off 表示只用规则和算法
LLM_VARS = ("HIRO_LLM", "OPENAI_BASE_URL", "OPENAI_API_KEY", "HIRO_CODEX_BIN")
STOP_GRACE = 10.0
TRACE_POLL = 0.5
FRAME_EVERY = 1.5  # 实时画面事件最多这么久一条（帧存得很密，不全进事件流）
REASON_MAX = 160

_LOG_PREFIX = re.compile(r"^\[\d{4}-\d\d-\d\d [\d:,.]+\]\s*\[([A-Z]+)\]\s*\[[^\]]*\]\s*")
_SHOT_SUFFIX = re.compile(r"（截图在 [^）]*）\s*$")


# 没接住的异常：traceback 最后一行「模块.异常名: 说明」（G1 §8 错误文案：游戏没开时任务直接抛 DeviceUnavailable，
# 日志里没有「停下：」也没有 ERROR，原因是空的）
_EXC_LINE = re.compile(
    r"^(?:[A-Za-z_][\w]*\.)*((?:[A-Za-z_]\w*)?(?:Error|Exception|Gone|Unavailable|Blocked|Page|Timeout)): (.+)$"
)

_TB_END = re.compile(r"^(?:[A-Za-z_]\w*\.)*([A-Za-z_]\w*)(?:: (.*))?$")
# Timeout：N297（12-09 MuMu 开飞行模式 adb 断开）AdbTimeout 截断后只剩最后一行，原来认不出、原因为空（界面「无详细原因」）
_EXC_SUFFIX = re.compile(r"(?:Error|Exception|Gone|Unavailable|Blocked|Page|Timeout)$")


# 已经自己恢复了的 ERROR（N40，G2 11-26：「Apple Vision 连续 3 次失败…这个进程改用 RapidOCR」之后程序因别的原因崩了，
# 对话里的原因却是这条），不当作任务失败的原因
_RECOVERED = re.compile(r"改用 RapidOCR|改到子进程里跑")


_CENTERING: threading.Thread | None = None  # 还没返回的挪窗口线程（窗口无响应时会一直卡着）


def _center_dmm_once(start: tuple[int, int, int, int] | None = None) -> None:
    """任务结束时在后台线程挪 DMM 窗口（restore_dmm_window）、最多等 CENTER_TIMEOUT_S 秒（CodeRabbit #337）。
    上一次的还卡着就不再开新的：免得卡住的线程越积越多，也免得它晚些时候突然把下一局摆好的窗口挪走。"""
    global _CENTERING
    if _CENTERING is not None and _CENTERING.is_alive():
        _say("上一次任务结束时挪游戏窗口还没返回（游戏窗口无响应？），这次不挪")
        return
    _CENTERING = threading.Thread(target=restore_dmm_window, args=(start,), name="restore-dmm", daemon=True)
    _CENTERING.start()
    _CENTERING.join(CENTER_TIMEOUT_S)


def _is_dmm() -> bool:
    """Windows + DMM 版（按 hiro.devices.device_name 判：HIRO_DEVICE 没设 = auto，Windows 上就是 DMM；11-28 用户：
    原来只认字面上的 HIRO_DEVICE=dmm，初星助手不设这个变量，任务结束从来没挪过窗口）。"""
    if sys.platform != "win32":
        return False
    from hiro.devices import device_name

    return device_name(env=os.environ) == "dmm"


def dmm_window_rect() -> tuple[int, int, int, int] | None:
    """开局前游戏窗口的外框位置（任务结束时挪回去用，N211）；不是 DMM / 没窗口 / 读不了返回 None。"""
    try:
        if not _is_dmm():
            return None
        from hiro.devices import win_window

        return win_window.rect()
    except Exception:  # noqa: BLE001  记不到就按「没记到」处理
        return None


def restore_dmm_window(start: tuple[int, int, int, int] | None) -> None:
    """任务结束后把 DMM 游戏窗口挪回开局前的位置（11-25 用户：后台点击会把窗口挪到最后一次点击的位置，标题栏有时跑到屏幕外）。
    N211（12-04 和明日方舟 MuMu 同屏）：原来一律挪到屏幕正中，压进了右半边 MuMu 的区域。现在挪回开局前的位置；
    没记到时只在窗口出屏 / 最小化时才居中（hiro.devices.win_window.restore_pos）。没有窗口 / 没权限就算了。"""
    try:
        if not _is_dmm():
            return
        from hiro.devices import win_window

        win_window.restore(start)
    except Exception:  # noqa: BLE001, S110  挪窗口失败不影响任务结果
        pass


def _plain_reason(why: str) -> str:
    """原因给人看：卡号换卡名、程序原话换白话，太长截断（先换再截：名字比编号短）。"""
    why = reason_text.plain(_SHOT_SUFFIX.sub("", why).strip())
    return why if len(why) <= REASON_MAX else why[: REASON_MAX - 1] + "…"


def _stop_reason(rec: dict) -> str:
    """结果文件里的停止记录 → 给人看的原因。没接住的异常（kind=crash）先拿「异常名: 说明」过白话规则：认得出的（磁盘满、
    设备断开…）用白话；认不出的照旧写异常名 + 出错位置（复审：磁盘满 N147 改走结果文件后成了英文异常 + 代码位置）。"""
    detail = rec.get("detail")
    if rec.get("kind") == "crash" and detail:
        plain = reason_text.plain(detail)
        # 只在规则真的改写了时用（复审 2 #1：认不出的异常原样是英文，不能当白话）
        if plain != detail and not plain.startswith("程序出错停下了"):
            return _plain_reason(detail)
    return _plain_reason(rec["message"])


def _unlink_flag(p: Path, *, tries: int = 40, wait: float = 0.05) -> None:
    """删暂停旗标。Windows 上子进程正读着它（pause_flag.reason 每 0.1s 读一次）的那一瞬删不掉（WinError 32），
    原来「继续」偶尔没生效、任务一直停着：隔一会儿再删，最多约 2 秒，还删不掉才报错。"""
    for i in range(tries):
        try:
            p.unlink(missing_ok=True)
            return
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(wait)


def failure_reason(lines: list[str], *, stop_lines: bool = True, latest: bool = False) -> str | None:
    """从日志里找一句原因：最后一条「停下：…」，没有就最后一条 ERROR 日志、traceback 尾行（去掉时间 / 级别 / 模块前缀和本机截图路径）。
    12-09 起只是后备：任务原因以结果文件（hiro.outcome）为准，这里只管进程没留下记录的情况（被杀掉、不是 Python 的命令）。
    latest=True：ERROR 和 traceback 取日志里靠后的那条（早先已退回兜底的旧 ERROR 不压过最后崩掉的 traceback，复审 #2）。"""
    stop = err = exc = None
    err_at = exc_at = -1
    in_tb = False
    for i, line in enumerate(lines):
        t = line.strip()
        if t == "Traceback (most recent call last):":
            in_tb = True
        elif in_tb and line[:1] not in (" ", "\t") and (m := _TB_END.match(t)):
            # traceback 后第一行不缩进的就是异常行：异常名不限后缀（StopIteration）、可以没有说明（AssertionError）（#130 review）
            in_tb = False
            name, msg = m.group(1), m.group(2)
            if msg and _EXC_SUFFIX.search(name):
                exc = f"{name}: {msg}"
            else:
                exc = f"程序出错停下了（{name}）" + (f"：{msg}" if msg else "")
            exc_at = i
        elif (m := _EXC_LINE.match(t)) and not _LOG_PREFIX.match(t):  # traceback 开头被截掉时（日志只留最后 20 行）
            exc, exc_at = f"{m.group(1)}: {m.group(2)}", i
        if t.startswith("停下："):
            if stop_lines:  # stop_lines=False：这些「停下：」已在结果文件里（已处理的子步骤等），不算原因
                stop = t[len("停下：") :]
        elif t.endswith("停下") and not _LOG_PREFIX.match(t) and len(t) > 2:
            # 没接 outcome 的旧工具 / 外部插件把「停下」写在句尾（G1-F2：「没进到偶像详情页（…），停下」）。
            # outcome 只写「停下：」开头的行，句尾这种不会在结果文件里，不受 stop_lines 限制（#537 复审）
            stop = t[: -len("停下")].rstrip("，, ")
        elif (m := _LOG_PREFIX.match(t)) and m.group(1) in ("ERROR", "CRITICAL") and not _RECOVERED.search(t):
            err, err_at = t[m.end() :], i
    if latest and exc_at > err_at:
        err = None
    why = stop or err or exc
    if not why:
        return None
    return _plain_reason(why)


def _turns(produce_id: object) -> int | None:
    """这种培育一共几步（主数据 Produce.steps）；没有主数据或认不出模式给 None。"""
    if not isinstance(produce_id, str) or not produce_id:
        return None
    return _turns_of(produce_id)


@functools.lru_cache(maxsize=32)
def _turns_of(produce_id: str) -> int | None:
    """按培育 id 记住（run events 每次轮询每一步都要问；没主数据时也别每步抛一次异常）。"""
    try:
        from hiro.state import modes

        n = modes.steps(produce_id)
    except Exception:  # noqa: BLE001  没有主数据、模式不认识：不写总数
        return None
    return n if isinstance(n, int) and n > 0 else None


def _say(msg: str) -> None:
    """诊断输出写服务的 stderr（缺省是同一块数据盘上的 service.log）：磁盘满时它也写不进，吞掉，别让调用的线程跟着退出（N147，CodeRabbit #301）。"""
    with contextlib.suppress(OSError, ValueError):
        print(msg, file=sys.stderr, flush=True)


def step_event(rec: dict, trace: Path) -> dict:
    """trace 的一步（steps.jsonl 一行）→ 事件字段：页面、动作、理由、谁定的（规则 / 算法 / LLM / 兜底）、截图，
    培育时再带日程走到第几步（turn）和一共几步（turns），界面画「第 9 / 13 步」和进度条（11-30 界面美化）。"""
    obs = rec.get("observation") or {}
    dec = rec.get("decision") or {}
    seq = rec.get("seq")
    frame = trace / "frames" / f"{int(seq):05d}.jpg" if isinstance(seq, int) or str(seq).isdigit() else None
    produce = (rec.get("state") or {}).get("produce") or {}
    turn = produce.get("step")
    turn = turn if isinstance(turn, int) and turn > 0 else None
    turns = _turns(produce.get("mode")) if turn is not None else None
    return {
        "at": rec.get("t"),
        "turn": turn,
        "turns": turns if turns is not None and turns >= (turn or 0) else None,
        "step": seq,
        "page": ((obs.get("page") or {}).get("name")),
        "action": ((dec.get("action") or {}).get("kind")),
        "args": ((dec.get("action") or {}).get("args")),
        "source": f"plugin:{dec['plugin']}" if dec.get("plugin") else dec.get("source"),
        "decider": dec.get("decider"),
        "warnings": dec.get("warnings") or [],
        "notes": rec.get("notes") or [],
        "frame": str(frame) if frame is not None and frame.is_file() else None,
        "frame_t": obs.get("t"),
        "text": dec.get("reason") or "",
    }


def read_new_frames(index: Path, pos: int) -> tuple[int, dict | None]:
    """帧索引 frames.jsonl 从 pos 往后读完整的行：返回 (新位置, 最后一条记录或 None)。半行留到下次。"""
    if not index.is_file():
        return pos, None
    last = None
    with index.open("rb") as f:
        f.seek(pos)
        for raw in f:
            if not raw.endswith(b"\n"):
                break
            pos += len(raw)
            try:
                last = json.loads(raw)
            except ValueError:
                continue
    return pos, last


@dataclass(frozen=True)
class Kind:
    name: str
    help: str
    argv: Callable[[dict, Path], list[str]]  # (参数, 任务目录) → 子进程命令
    summary: Callable[[dict], str]  # 确认卡上的一句话
    output: str | None = None  # 任务目录里的结果文件（扫描任务）；结束后由 scan_ingest 导入信息库
    env: dict = field(default_factory=dict)
    pausable: bool = True  # 主循环认 HIRO_PAUSE_FLAG（hif / tower / selftest）；日常和扫描脚本不认，只能停止


_PY = sys.executable
ACCOUNT_SCAN = "hiro.daily.account_scan"  # 首页顶栏读数 + プロフィール的プロデューサーID（scan-account）

_SELFTEST = r"""
import json, os, sys, time
from hiro.loop import pause_flag
print("llm=%s base=%s key=%s" % (os.environ.get("HIRO_LLM", ""), os.environ.get("OPENAI_BASE_URL", ""),
                                 "set" if os.environ.get("OPENAI_API_KEY") else "unset"), flush=True)
trace = os.path.join("traces", sys.argv[2])
os.makedirs(os.path.join(trace, "frames"), exist_ok=True)
import base64
open(os.path.join(trace, "frames", "00001.jpg"), "wb").write(base64.b64decode("/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAA0JCgsKCA0LCgsODg0PEyAVExISEyccHhcgLikxMC4pLSwzOko+MzZGNywtQFdBRkxOUlNSMj5aYVpQYEpRUk//2wBDAQ4ODhMREyYVFSZPNS01T09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT0//wAARCAAQAAkDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDkaKKKko//2Q=="))
step = {"seq": 1, "observation": {"page": {"name": "SELFTEST"}},
        "decision": {"action": {"kind": "Wait"}, "reason": "自检：不碰游戏", "source": "rule", "decider": "selftest"},
        "notes": []}
open(os.path.join(trace, "steps.jsonl"), "a", encoding="utf-8").write(json.dumps(step, ensure_ascii=False) + "\n")
n = max(1, int(float(sys.argv[1]) * 5))
i = 0
while i < n:
    pause_flag.wait_until_recording(sleep=lambda _: time.sleep(0.1))
    i += 1
    print(f"selftest {i}", flush=True)
    time.sleep(0.2)
live = os.environ.get("HIRO_LIVE_DIR")  # 设备层的实时画面（hiro.devices.base.live_tap）：自检不连游戏，退出前一刻写一张（测收尾补发最后一帧）
if live:
    os.makedirs(live, exist_ok=True)
    open(os.path.join(live, "live-0000000000001-0.jpg"), "wb").write(open(os.path.join(trace, "frames", "00001.jpg"), "rb").read())
    open(os.path.join(live, "live.jsonl"), "a").write(json.dumps({"t": time.time() + 1, "file": "live-0000000000001-0.jpg"}) + "\n")
"""


def _hif_argv(p: dict, d: Path) -> list[str]:
    argv = [
        _PY,
        "-m",
        "hiro.run_hif",
        p.get("command") or "new",
        "--mode",
        p.get("mode") or "qualify",
        "--trace",
        p.get("trace") or d.name,
    ]
    if p.get("idol"):
        argv += ["--idol", p["idol"]]
    if p.get("main_attr"):
        argv += ["--main-attr", p["main_attr"]]
    if p.get("boost"):
        argv += ["--boost", p["boost"]]
    if p.get("event") and (p.get("command") or "new") == "new":
        argv += ["--event", p["event"]]  # H.I.F 页「イベントモード」开关（初 / N.I.A 在剧本页，见 _produce_argv）
    if p.get("chained") and p.get("mode") == "main" and (p.get("command") or "new") == "new":
        argv.append("--chained")  # 选拔任务带 then_main 打完后服务接着开的本战（service.Service._chain_main）
    if p.get("no_llm"):
        argv.append("--no-llm")
    return argv


DAILY_ITEMS = (
    "activity_funds",
    "presents",
    "assignment",
    "contest",
    "shop",
    "coin_gacha",
    "mission_reward",
    "club_reward",
)
DAILY_LABEL = {
    "activity_funds": "活动费",
    "presents": "礼物",
    "assignment": "工作派遣",
    "contest": "竞赛",
    "shop": "商店",
    "coin_gacha": "硬币扭蛋",
    "mission_reward": "任务奖励",
    "club_reward": "社团",
}
HAJIME_LEVELS = ("regular", "pro", "master", "legend")
NIA_LEVELS = ("pro", "master")


def _daily_opts(p: dict) -> dict[str, str]:
    """日常的花钱选项，缺的按缺省（不买、不抽、综合力最低）补齐。「另外要买的」只在买推荐 / 全部时算（#122 review）。"""
    shop = str(p.get("shop") or "off").strip().lower()
    return {
        "contest_pick": str(p.get("contest_pick") or "lowest"),
        "shop": shop,
        "shop_items": str(p.get("shop_items") or "") if shop != "off" else "",
        "shop_ap": str(p.get("shop_ap") or ""),
        "shop_refresh": "on" if shop != "off" and str(p.get("shop_refresh") or "off").lower() == "on" else "off",
        "coin_gacha": str(p.get("coin_gacha") or "off"),
    }


def _daily_argv(p: dict, d: Path) -> list[str]:
    argv = [_PY, str(REPO / "tools" / "daily" / "run_daily.py")]
    items = [i for i in (p.get("items") or "").split(",") if i]
    if items:
        argv += ["--only", ",".join(items)]
    # 每项都显式传（空的也传）：不让任务继承环境里的 HIRO_SHOP 等，执行的和确认摘要写的一样（CodeRabbit #138）
    for key, val in _daily_opts(p).items():
        argv += ["--" + key.replace("_", "-"), val]
    return argv


_AP_NAMES = {"pt": "支援强化点数获取提升", "note": "笔记获取数提升", "retry": "再挑战券", "regen": "回忆再生成券"}
_GACHA_NAMES = {"friend": "友情", "sense": "感性", "logic": "理性", "anomaly": "非凡"}


def _daily_summary(p: dict) -> str:
    """确认摘要：做哪几项，加上会花什么（商店、体力商店、扭蛋；不买不抽也写明，CodeRabbit #122）。"""
    items = [i for i in (p.get("items") or "").split(",") if i]
    o = _daily_opts(p)
    run = lambda k: not items or k in items  # noqa: E731
    spend = []
    if run("shop"):
        shop = {
            # 没有推荐商品时会买一件最便宜的（让「ショップで買い物」完成）：确认时写清楚（CodeRabbit #138）
            "recommended": "金币商店：推荐（无推荐时买最便宜 1 件）",
            "all": "金币商店：全部",
        }.get(o["shop"], "金币商店：不买")
        if o["shop_items"]:
            shop += f" + {o['shop_items']}"
        if o["shop_refresh"] == "on":
            shop += "（含免费刷新）"
        spend.append(shop)
        # 体力商店：和执行端同一套解析（小写、只认 pt / note / retry / regen；CodeRabbit #138）
        keys = [k for k in (x.strip().lower() for x in o["shop_ap"].split(",")) if k in _AP_NAMES]
        if ap := [_AP_NAMES[k] for k in dict.fromkeys(keys)]:
            spend.append("体力商店：" + "、".join(ap))
    if run("coin_gacha"):
        from hiro.daily.coin_gacha import plan

        # 和真正抽的时候同一套解析（大小写 / 空格、写错的次数不抽、同一个池合起来不超上限）：确认时看到的就是实际要抽的（CodeRabbit #122 / #138）
        g = o["coin_gacha"]
        got = plan(g)
        if got == "auto":
            spend.append("硬币扭蛋：自动 1 次")
        elif got:
            spend.append("硬币扭蛋：" + "、".join(f"{_GACHA_NAMES.get(k, k)} {n} 次" for k, n in got))
        else:
            spend.append("硬币扭蛋：不抽" if g.strip().lower() in ("", "off") else "硬币扭蛋：不抽（次数格式无效）")
    if run("contest"):  # 竞赛选哪个对手，确认时也写出来（CodeRabbit #138）
        pick = o["contest_pick"].strip().lower()  # 和执行端一样：1 / 2 / 3 以外都按综合力最低（CodeRabbit #197）
        spend.append("竞赛：" + (f"第 {pick} 位对手" if pick in ("1", "2", "3") else "综合力最低"))
    head = "领日常奖励" + (f"（{'、'.join(DAILY_LABEL.get(i, i) for i in items)}）" if items else "")
    return head + (" · " + " / ".join(spend) if spend else "")


def _difficulty_argv(p: dict, default_level: str) -> list[str]:
    """--difficulty：给了就用；新开局缺省 default_level；续打不给就不传，由 runtime 接上一段 trace 的难度
    （原来续打也塞缺省值，初 LEGEND / MASTER、N.I.A MASTER 续跑后按 REGULAR / PRO 算，11-28）。"""
    if p.get("difficulty"):
        return ["--difficulty", p["difficulty"]]
    if (p.get("command") or "new") == "resume":
        return []
    return ["--difficulty", default_level]


def _produce_argv(module: str, default_level: str):
    """初（hiro.runtime.hajime）/ N.I.A（hiro.runtime.nia_sample）：新主循环，编成号走参数，存帧放任务目录。"""

    def build(p: dict, d: Path) -> list[str]:
        argv = [
            _PY,
            "-m",
            module,
            p.get("command") or "new",
            "--idol",
            p.get("idol") or "",
            *_difficulty_argv(p, default_level),
            "--trace",
            p.get("trace") or d.name,
            "--out",
            str(d / "frames"),
        ]
        for key, flag in (
            ("main_attr", "--main-attr"),
            ("support_set", "--support-set"),
            ("memory_set", "--memory-set"),
            ("boost", "--boost"),
        ):
            if p.get(key):
                argv += [flag, str(p[key])]
        if p.get("no_llm"):
            argv.append("--no-llm")
        if p.get("event") and (p.get("command") or "new") == "new":
            argv += ["--event", p["event"]]  # 剧本页「イベントモード」开关（新开才有；接着打跟着游戏里那一局）
        if p.get("final_rank") and module.endswith(".hajime"):
            argv += ["--final-rank", str(p["final_rank"])]  # 只有初支持：期末没到这个名次就用再挑戦
        return argv

    return build


def _with_prepare(mode: str, build):
    """开局前准备（cmd_run._prepare_in_job 填 prepare）：任务先由 hiro.runtime.prepare_start 挑空白编成位、写编成，再 exec 原来的命令。"""

    def argv(p: dict, d: Path) -> list[str]:
        inner = build(p, d)
        if not p.get("prepare") or (p.get("command") or "new") != "new":
            return inner
        what = ["--what", p["prepare_what"]] if p.get("prepare_what") else []
        if p.get("overwrite"):  # N65：玩家同意覆盖的那几样，写编成时不加「只写空位」的检查
            what += ["--overwrite", str(p["overwrite"])]
        if p.get("prepare_upgrade"):  # N278：玩家选了开局前先升级支援卡（卡:目标等级，逗号分隔）
            what += ["--upgrade", str(p["prepare_upgrade"])]
        return [
            _PY,
            "-m",
            "hiro.runtime.prepare_start",
            "--mode",
            mode,
            *what,
            "--out",
            str(d / "prepare.json"),
            "--",
            *inner,
        ]

    return argv


def _prepare_suffix(p: dict) -> str:
    return f"\n开局前：{p['prepare_note']}" if p.get("prepare") and p.get("prepare_note") else ""


_ROUND_NAMES = {"mid1": "中间", "mid2": "中间 2", "final": "最终", "lesson": "练习课",
                "q1": "选拔 1", "q2": "选拔 2", "q3": "选拔 3", "r1": "R1", "r2": "R2"}  # fmt: skip


def _search_suffix(p: dict) -> str:
    """开局时按场次选了出牌方式（--exam-search）：确认摘要写出哪几场用搜索。"""
    if p.get("exam_search") is None:
        return ""
    keys = [k.strip().lower() for k in str(p["exam_search"]).split(",") if k.strip().lower() in _ROUND_NAMES]
    return f"（搜索：{'、'.join(_ROUND_NAMES[k] for k in keys)}）" if keys else "（全部快速）"


def _produce_summary(name: str, default_level: str):
    def summary(p: dict) -> str:
        level = (p.get("difficulty") or default_level).upper()
        farm = "（刷回忆 · BAD）" if p.get("farm") == "bad" else ""
        if (p.get("command") or "new") == "resume":
            return f"继续 {name}" + (f" · {idol_name(p['idol'])}" if p.get("idol") else "") + farm + _search_suffix(p)
        return (
            f"{name} {level}"
            + (" · 活动模式" if p.get("event") == "on" else "")
            + (f" · {idol_name(p['idol'])}" if p.get("idol") else "")
            + farm
            + _search_suffix(p)
            + _prepare_suffix(p)
        )

    return summary


def _write_formation_argv(p: dict, d: Path) -> list[str]:
    argv = [_PY, str(REPO / "tools" / "write_formation.py"), "--mode", p.get("scenario") or DEFAULT_FAMILY]
    if p.get("what"):
        argv += ["--what", p["what"]]
    if p.get("dry_run"):
        argv.append("--dry-run")
    if p.get("name"):
        argv.append(f"--name={p['name']}")  # 一个参数：名字以 - 开头时 argparse 不会当成选项（CodeRabbit #213）
    return argv


def _write_formation_summary(p: dict) -> str:
    mode = {"hif": "H.I.F", "hajime": "初", "nia": "N.I.A"}.get(p.get("scenario") or DEFAULT_FAMILY, p.get("scenario"))
    if p.get("dry_run"):
        return f"对比 {mode} 编成差异"
    name = p.get("name") or ""
    tail = "，不改编成名" if name.lower() == "off" else f"，编成名改为「{name}」" if name else "，自动命名"
    return f"写入 {mode} 游戏编成{tail}"


def _hif_summary(p: dict) -> str:
    if (p.get("command") or "new") == "resume":
        return "继续 H.I.F 培育" + (f" · {idol_name(p['idol'])}" if p.get("idol") else "") + _search_suffix(p)
    event = " · 活动模式" if p.get("event") == "on" else ""
    if (p.get("mode") or "qualify") == "main":
        return "H.I.F 本战" + ("（接选拔）" if p.get("chained") else "") + event + _search_suffix(p)
    return (
        "H.I.F 选拔"
        + (" → 本战" if p.get("then_main") else "")
        + event
        + (f" · {idol_name(p['idol'])}" if p.get("idol") else "")
        + _search_suffix(p)
        + _prepare_suffix(p)
    )


def _slices_on() -> bool:
    from hiro.state.memory_slices import enabled

    return enabled()


def _memory_scan_argv(p: dict, d: Path) -> list[str]:
    """回忆扫描的命令：「回忆按片扫描」开关关着（缺省）照旧整表滚动扫；开了按片（#116 审查重要 5）。"""
    base = [_PY, "-m", "hiro.memory_scan", "scan", "--from-home"]
    if not _slices_on():
        return [*base, "--out", str(d / "out.json")]
    return [*base, "--slices", p.get("slices") or "all", *([] if p.get("full") else ["--incremental"]),
            *(["--full-after-days", str(p["full_after_days"])] if p.get("full_after_days") and not p.get("full") else []),
            *(["--skip-fresh"] if p.get("skip_fresh") and p.get("full") else []),
            *(["--budget-s", str(p["budget_s"])] if p.get("budget_s") else []), "--out", str(d / "out.json")]  # fmt: skip


KINDS: dict[str, Kind] = {
    "selftest": Kind(
        "selftest",
        "自检：只打印几行，不碰游戏",
        lambda p, d: [_PY, "-c", _SELFTEST, str(p.get("seconds") or 1), d.name],
        lambda p: "跑一次自检（不碰游戏）",
    ),
    "hif": Kind(
        "hif",
        "H.I.F 培育：选拔 / 本战 / 续跑",
        _with_prepare("hif", _hif_argv),
        _hif_summary,
        env={"HIRO_RUNTIME": "own"},
    ),
    "tops": Kind(
        "tops",
        "TOPS 等级考试（实验）",
        lambda p, d: [
            _PY,
            "-m",
            "hiro.runtime.tops_play",
            "--desktop",
            "--scratch-dir",
            str(d / "tops"),
            "--trace",
            d.name,
            "--max-runs",
            str(p.get("max_runs", 1)),
            *(["--tops-route", p["tops_route"]] if p.get("tops_route") else []),
            *(["--resume-job", p.get("tops_job") or "missing"] if p.get("command") == "resume" else []),
            *(["--tops-takeover"] if p.get("tops_takeover") else []),
            *(["--tops-retry"] if p.get("tops_retry") else []),
        ],
        lambda p: (
            f"TOPS 等级考试（实验） · 最多 {p.get('max_runs', 1)} 局，达到 1 级提前结束"
            + (f" · {p['tops_route']}" if p.get("tops_route") else "")
            + (
                " · 继续本账号上次中断的对局 · "
                if p.get("command") == "resume"
                else " · 接管当前局，核对游戏账号，按可见手牌出牌 · "
                if p.get("tops_takeover")
                else " · 沿用游戏中选好的偶像和回忆编成 · "
            )
            + ("允许免费重试和使用再挑战券" if p.get("tops_retry") else "不再挑战")
        ),
        env={"HIRO_RUNTIME": "own"},
    ),
    "tower": Kind(
        "tower",
        "偶像之路：按偶像路线往上爬",
        lambda p, d: (
            [
                _PY,
                "-m",
                "hiro.runtime.tower_play",
                "--idol-name",
                p.get("idol") or "",
                "--layers",
                str(p.get("layers") or 1),
                "--trace",
                d.name,
            ]
            + (["--no-llm"] if p.get("no_llm") else [])
        ),
        lambda p: f"爬偶像之路（{p.get('idol') or '?'}，{p.get('layers') or 1} 层）",
        env={"HIRO_RUNTIME": "own"},
    ),
    "hajime": Kind(
        "hajime",
        "「初」培育（レギュラー / プロ / マスター / レジェンド）",
        _with_prepare("hajime", _produce_argv("hiro.runtime.hajime", "regular")),
        _produce_summary("「初」", "regular"),
        env={"HIRO_RUNTIME": "own"},
    ),
    "nia": Kind(
        "nia",
        "N.I.A 培育（プロ / マスター；认不出的页会停下交给你）",
        _with_prepare("nia", _produce_argv("hiro.runtime.nia_sample", "pro")),
        _produce_summary(" N.I.A", "pro"),
        env={"HIRO_RUNTIME": "own"},
    ),
    "daily": Kind(
        "daily",
        "日常：活動費、礼物、工作、竞赛、任务奖励、社团（可只选几项）",
        _daily_argv,
        _daily_summary,
        pausable=False,
    ),
    "write-formation": Kind(
        "write-formation",
        "把开局编成方案写进游戏的编成位，写完回读核对（--dry-run 只报差在哪几格，不改）",
        _write_formation_argv,
        _write_formation_summary,
        pausable=False,
    ),
    "check-settings": Kind(
        "check-settings",
        "检查游戏设置里快进 / 跳过演出那几项开没开（只读：打开菜单看完回首页，不点开关；--fix 不对的顺手改好）",
        lambda p, d: (
            [_PY, str(REPO / "tools" / "check_settings.py"), "--json", str(d / "out.json")]
            + (["--fix"] if p.get("fix") else [])
        ),
        lambda p: "修正游戏设置" if p.get("fix") else "检查游戏设置",
        output="game_settings",
        pausable=False,
    ),
    "fit-window": Kind(
        "fit-window",
        "Windows DMM：把游戏窗口调成适合识别的大小（9:16，按显示器自适应）",
        lambda p, d: [_PY, "-m", "hiro.devices.win_window", "fit"],
        lambda p: "调整 DMM 游戏窗口大小",
        pausable=False,
    ),
    "main-task": Kind(
        "main-task",
        "初星课题：回主页关闭课题完成弹窗，进入课题页读取下一项进度",
        lambda p, d: [_PY, "-m", "hiro.daily.main_task", "--out", str(d / "out.json")],
        lambda p: "执行初星课题",
        pausable=False,
    ),
    "story": Kind(
        "story",
        "初星剧情：逐话播放并跳过未读章节，直到 --until 或未解锁章节",
        lambda p, d: (
            [_PY, "-m", "hiro.daily.story", "--out", str(d / "out.json"), "--chapter", str(p.get("chapter") or 1)]
            + (["--until", str(p["until"])] if p.get("until") else [])
        ),
        lambda p: f"初星剧情 · 第 {p.get('chapter') or 1} 章" + (f"（至第 {p['until']} 话）" if p.get("until") else ""),
        pausable=False,
    ),
    "contest-unit": Kind(
        "contest-unit",
        "竞赛编队：进入竞赛编队自动重排并读取总合力（--dry-run 只读不重排）",
        lambda p, d: (
            [_PY, "-m", "hiro.daily.contest_unit", "--out", str(d / "out.json")]
            + (["--read-only"] if p.get("dry_run") else [])
        ),
        lambda p: "查看竞赛编队总合力" if p.get("dry_run") else "自动竞赛编队",
        pausable=False,
    ),
    "scan-account": Kind(
        "scan-account",
        "读取首页顶栏的 PLv、AP、钻石与个人资料中的制作人 ID",
        lambda p, d: [_PY, "-m", ACCOUNT_SCAN, "--out", str(d / "out.json")],
        lambda p: "读取首页数值",
        output="account",
        pausable=False,
    ),
    "collect-all": Kind(
        "collect-all",
        "一键全收集（只读）：首页数值 → 偶像卡 → 支援卡 → 编成 → 回忆（增量补扫，距上次完整全读超过 7 天的组全读），"
        "每步跑完即入库；--only 只做其中几步；--full 回忆 12 组全读",
        lambda p, d: [
            _PY,
            "-m",
            "hiro.collect_all",
            "--dir",
            str(d),
            *(["--only", p["only"]] if p.get("only") else []),
            *(["--full-memories"] if p.get("full") else []),
        ],
        lambda p: _collect_all_summary(p.get("only"), full=bool(p.get("full"))),
        pausable=False,
    ),
    "scan-idols": Kind(
        "scan-idols",
        "扫描偶像卡（只读）",
        lambda p, d: [_PY, "-m", "hiro.produce.idol_scan", "--out", str(d / "out.json")],
        lambda p: "扫描偶像卡",
        output="idols",
        pausable=False,
    ),
    "scan-supports": Kind(
        "scan-supports",
        "扫描支援卡（只读）",
        lambda p, d: [
            _PY,
            str(REPO / "tools" / "support_inventory.py"),
            "--list",
            "--from-home",
            "--out",
            str(d / "out.json"),
        ],
        lambda p: "扫描支援卡",
        output="supports",
        pausable=False,
    ),
    "scan-memories": Kind(
        "scan-memories",
        "扫描回忆（只读）。开启分组增量扫描时仅补扫新增回忆，full=True 时全量扫描",
        lambda p, d: _memory_scan_argv(p, d),
        lambda p: ("全量扫描回忆" if p.get("full") else "增量补扫回忆") if _slices_on() else "扫描回忆",
        output="memories",
        pausable=False,
    ),
    "scan-formations": Kind(
        "scan-formations",
        "读取编成位现状（只读）",
        lambda p, d: [
            _PY,
            "-m",
            "hiro.produce.formation_survey",
            "--mode",
            p.get("scenario") or SCAN_FORMATIONS_DEFAULT,
            *(["--refresh-days", str(p["refresh_days"])] if p.get("refresh_days") else []),
            "--out",
            str(d / "out.json"),
        ],
        lambda p: (
            f"读取{({'hif': ' H.I.F ', 'hajime': ' 初 ', 'nia': ' N.I.A ', 'open': '所有已开放模式的'}).get(p.get('scenario') or SCAN_FORMATIONS_DEFAULT)}编成位"
        ),
        output="formations",
        pausable=False,
    ),
}


def _refresh_before_start(kind: Kind) -> Kind:
    """开局前自动补扫回忆（设计 5.6，开关 HIRO_SCAN_BEFORE_START，缺省关）：开新一局时命令外面包 hiro.memory_refresh，
    确认卡上写明。开关在调用时读（初星助手设置里改了不用重启服务）。续打（resume）不补扫。"""
    from dataclasses import replace

    def on(p: dict) -> bool:
        from hiro.memory_refresh import enabled

        if kind.name == "hif" and p.get("mode") == "main":
            return (
                False  # 本战不走编成（只核对选拔回忆）：补扫回忆没用，还会把停着的本战第 1 步 / 开始确认页带走（12-17）
            )
        return enabled() and (p.get("command") or "new") == "new" and bool(p.get("idol"))

    def argv(p: dict, d: Path) -> list[str]:
        orig = kind.argv(p, d)
        if not on(p):
            return orig
        return [_PY, "-m", "hiro.memory_refresh", "--idol", p["idol"], "--", *orig]

    def summary(p: dict) -> str:
        return kind.summary(p) + ("（开局前会先补扫回忆，最多 3 分钟）" if on(p) else "")

    return replace(kind, argv=argv, summary=summary)


for _k in ("hif", "hajime", "nia"):
    KINDS[_k] = _refresh_before_start(KINDS[_k])


def _account_guard(kind: Kind) -> Kind:
    """开局前核一次游戏账号（N218，用户 12-04 定账号隔离要自动）：对局命令最外面包 hiro.account_guard——读プロデューサーID，
    换了账号就把信息库切过去、本任务停下写明。开关 HIRO_ACCOUNT_CHECK（缺省开），在调用时读。"""
    from dataclasses import replace

    keep_going = kind.name.startswith("scan-")  # 扫描：换了账号就切过去接着扫，结果记在新账号名下

    def argv(p: dict, d: Path) -> list[str]:
        from hiro.account_guard import enabled

        orig = kind.argv(p, d)
        # 续跑：游戏可能停在培育里，不能为读账号去首页（换号由 resume_chain 账号过滤兜底）；
        # 选拔后接着开的本战（chained）：选拔任务几分钟前刚核过、同一局，读账号会把「H.I.F本戦へ」开始页带走（12-17）
        if (
            not enabled()
            or p.get("command") == "resume"
            or p.get("chained")
            or (kind.name == "tops" and p.get("tops_takeover"))
        ):
            return orig
        return [_PY, "-m", "hiro.account_guard", *(["--continue"] if keep_going else []), "--", *orig]

    return replace(kind, argv=argv)


for _k in ("hif", "hajime", "nia", "tower", "tops", "scan-idols", "scan-supports", "scan-memories", "scan-formations"):
    KINDS[_k] = _account_guard(KINDS[_k])


RESUME_CHAIN = ("hif", "hajime", "nia")  # 续打时接上同一局上一段 trace 的任务种类
RESUME_CHAIN_MAX_AGE_S = 2 * 86400  # 上一段停下超过两天就不接（中间多半在别处打完 / 放弃了）
# 调用方明确给了偶像卡、和上一段是同一张时放宽到这么久（N323，12-13 Windows：用户借走设备约 70 小时后续打，超过两天没接上，
# 牌组账本空、最大体力没读到，续打那节课 GNRPA 拼不出编成）。游戏里没打完的培育一直留着，偶像对得上多半就是那一局
RESUME_CHAIN_SAME_IDOL_MAX_AGE_S = 14 * 86400


def _account_info(home: Path) -> tuple[str | None, float | None]:
    """信息库里的当前账号（首页扫描读到的プロデューサーID）和最近一次切换账号的时刻；没有信息库 / 读不了时 (None, None)。"""
    db = home / "hiro.db"
    if not db.exists():
        return None, None
    try:
        from hiro.cli.store import Store

        st = Store(db)
        try:
            return st.current_account(), st.account_switched_at()
        finally:
            st.db.close()  # 同 idol_locks.current_account：Windows 上连接不关会占住库文件
    except Exception:  # noqa: BLE001  信息库坏了不该让开任务失败
        return None, None


def tops_device_key(home: Path) -> str:
    """区分本机选中的游戏设备，不把 ADB 地址写入对局记录。"""
    from hiro.devices import device_name
    from hiro.devices.selection import ANDROID, current

    selected = current(home=home)
    backend = device_name(selected["backend"], env=os.environ)
    if backend in ANDROID:
        serial = hashlib.sha256(selected["serial"].encode()).hexdigest()
        return f"{backend}/{serial}"
    return backend or "auto"


def tops_checkpoint(home: Path, *, skip: str = "") -> Path | None:
    """只接当前账号最近的 TOPS 任务。结算或没有账本时不可回退到更早的对局。"""
    from hiro.state.tops_routes import can_resume

    account, _ = _account_info(home)
    if not account:
        return None
    for d in sorted(jobs_dir(home).glob("*"), reverse=True):
        if d.name == skip or not (d / "job.json").is_file():
            continue
        try:
            rec = json.loads((d / "job.json").read_text(encoding="utf-8"))
            if rec.get("kind") != "tops":
                continue
            # 首次开局时 job.json 早于账号核对写入，run.json 才有刚识别出的账号。
            run = home / "work" / "traces" / d.name / "run.json"
            meta = json.loads(run.read_text(encoding="utf-8")) if run.is_file() else {}
            if (meta.get("account") or rec.get("account")) != account:
                continue
            if meta.get("tops_device") and meta["tops_device"] != tops_device_key(home):
                return None
            if rec.get("state") in (*LIVE, "stopping", "done") or rec.get("exit_code") == account_guard.EXIT_SWITCHED:
                return None
            path = d / "tops" / "tops_live_state.json"
            if not path.exists() and (path.parent / "takeover_rejected").is_file():
                # 接管校验失败时未操作游戏，仍可继续之前的任务。
                continue
            state = json.loads(path.read_text(encoding="utf-8"))
            if can_resume(state):
                return path
            return None
        except (OSError, ValueError, TypeError, AttributeError):
            return None
    return None


def resume_chain(
    jobs: Path, traces: Path, kind: str, params: dict, *, account: str | None = None, switched_at: float | None = None
) -> dict:
    """续打（command=resume）接上同一局：找同种类最近一个任务，它没打完（不是 done）就沿用它的 trace 基名和偶像卡。

    N10 / N11（11-26 G1）：桌面端「接着打」每次用新任务号当 trace 名、不带偶像卡编号，
    hif.Core._prior_trace_dirs 按基名找不到上一段——拿过的卡、考完的场数、局面打底都丢了；偶像退回空，
    提示词的「偶像」一节当成篠澤広写（藤田ことね的局 LLM 理由里出现「和篠澤広的打法契合」）。
    返回要并进参数的 {"trace": "<基名>-rN", "idol": ..., "difficulty": ...}；接不上返回 {}。调用方已给的 idol / difficulty 不覆盖。

    N205（12-03 Mac）：续打拿了上一个账号的 trace。account：现在的账号，跳过记了别的账号的任务；
    switched_at：最近一次切换账号的时刻，在那之前就停了的任务不接（老任务没记账号）。"""
    prev = None
    newest_second = ""
    for d in sorted(jobs.glob("*"), reverse=True):
        if prev is not None and d.name[:15] != newest_second:
            break
        try:
            j = json.loads((d / "job.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if j.get("kind") != kind:
            continue
        if j.get("exit_code") == account_guard.EXIT_SWITCHED:  # 换号停下的任务，不是要续的局
            continue
        if account and j.get("account") and j["account"] != account:
            logger.info("续打：任务 %s 是账号 %s 的（现在是 %s），不接", j.get("id"), j["account"], account)
            continue
        # 编号只精确到秒，后四位是随机数。同秒内选拔和本战按真实启动时间排序。
        if prev is None or float(j.get("started_at") or 0) > float(prev.get("started_at") or 0):
            prev = j
            newest_second = d.name[:15]
    if prev is not None and switched_at is not None and not prev.get("account"):
        # 切换时间只用来挡没记账号的老任务：记了账号的上面已按账号比过（A→B→A 切回来，A 自己那局照样接，#370 审查）
        ended = float(prev.get("ended_at") or prev.get("started_at") or 0)
        if ended < switched_at:
            logger.info("续打：任务 %s 在切换账号之前就停了，不接", prev.get("id"))
            return {}
    if prev is None or prev.get("state") in ("done", "running"):
        return {}  # 上一局打完了：这次续的是别处开的新局
    pp = {**(prev.get("params") or {}), **(prev.get("task_device") or {})}
    want, had = (str(x or "").replace("i_card-skin-", "i_card-") for x in (params.get("idol"), pp.get("idol")))
    if want and had and want != had:
        # 12-10 审查：游戏里手动开了别的偶像（上一段是广、这次选千奈），接到广那局的 trace 上，
        # hif.Core 会读回广那局考完的场数、本战上下文——偶像对了局面却是别人的
        logger.info(
            "续打：上一个任务 %s 打的是 %s，这次是 %s：不是同一局，不接", prev.get("id"), pp["idol"], params["idol"]
        )
        return {}
    age = time.time() - float(prev.get("ended_at") or prev.get("started_at") or 0)
    if age > (RESUME_CHAIN_SAME_IDOL_MAX_AGE_S if want and want == had else RESUME_CHAIN_MAX_AGE_S):
        logger.info("续打：上一个任务 %s 停下已 %.1f 天，不接", prev.get("id"), age / 86400)
        return {}
    base = re.sub(r"-r\d+$", "", pp.get("trace") or prev.get("id") or "")
    if not base:
        return {}
    used = [
        int(m.group(1)) for t in traces.glob(base + "-r*") if (m := re.fullmatch(re.escape(base) + r"-r(\d+)", t.name))
    ]
    out = {"trace": f"{base}-r{max(used, default=0) + 1}"}
    for key in ("idol", "difficulty"):
        if not params.get(key) and pp.get(key):
            out[key] = pp[key]
    if kind == "hif" and pp.get("mode"):
        if params.get("mode") and params["mode"] != pp["mode"]:
            raise ValueError("续跑的 H.I.F 阶段与上一段不一致")
        if pp["mode"] == "main":
            out["mode"] = "main"
    for key in DEVICE_FIELDS:
        if key in pp:
            if params.get(key) not in (None, "", pp[key]):
                raise ValueError(f"续跑的 {key} 与上一段不一致，请核对设备与语言")
            out[key] = pp[key]
    return out


DEVICE_FIELDS = (
    "device",
    "dmm_backend",
    "dmm_locale",
    "localify_root",
    "dmm_game_dir",
    "device_scope",
    "dmm_instance_ref",
)
DMM_DEVICES = ("dmm", "dmm-gaku", "dmm-win32")


def _instance_ref(env, directory: str) -> str:
    from hiro.devices.gaku_autotools import (
        DEFAULT_PORT,
        normalize_install_dir,
        resolve_local_port_identity,
        session_ref,
    )

    identity = resolve_local_port_identity(int(env.get("HIRO_GAKU_PORT") or DEFAULT_PORT))
    if identity is None:
        return ""
    if not identity.is_bound() or not identity.start_time or not identity.install_dir:
        raise ValueError("无法核对 DMM 实例归属")
    if directory and normalize_install_dir(directory) != normalize_install_dir(identity.install_dir):
        raise ValueError("DMM 实例目录与任务不符")
    return session_ref(identity)


def _game_directory(home: Path, env) -> str:
    from hiro.cli import play_prefs

    settings, err = play_prefs._read_settings_checked(home)
    if err:
        raise ValueError(err)
    from hiro.devices import device_name, dmm_backend_name

    dmm_backend_name({"HIRO_DMM_BACKEND": settings.get("dmm_backend"), "HIRO_DEVICE": settings.get("device")})
    if device_name(env=env) in DMM_DEVICES:
        dmm_backend_name(env)
    configured = settings.get("dmm_game_dir") or ""
    if not isinstance(configured, str):
        raise ValueError("dmm_game_dir 必须是路径")
    raw = configured.strip() or (env.get("HIRO_DMM_GAME_DIR") or "").strip()
    return str(Path(raw).resolve()) if raw else ""


def _device_scope(home: Path, params: dict, account: str | None, env) -> str:
    """只持久化设备地址与组件状态的摘要。发生变化时拒绝重用旧任务。"""
    device = params["device"]
    if device in DMM_DEVICES:
        keys = (
            "HIRO_DMM_PENDING_DIR",
            "HIRO_GAKU_HOST",
            "HIRO_GAKU_PORT",
            "HIRO_DMM_GAKU_HOST",
            "HIRO_DMM_GAKU_PORT",
            "HIRO_DMM_MANIFEST",
        )
    elif device == "maatools":
        keys = ()
    else:
        keys = ("HIRO_ADB", "HIRO_EMULATOR_INSTANCE", "HIRO_SCRCPY_DISPLAY")
    identity = [account, device, params["dmm_backend"], params["dmm_locale"], params["localify_root"]]
    if device in DMM_DEVICES:
        identity.append(params["dmm_game_dir"] or None)
    digest = hashlib.sha256(json.dumps([*identity, *(env.get(k) for k in keys)]).encode())
    if device in DMM_DEVICES:
        from hiro.devices.dmm_components import default_ledger_dir
        from hiro_local.store.component_store import LEDGER_FILENAME

        try:
            digest.update((default_ledger_dir(home) / LEDGER_FILENAME).read_bytes())
        except FileNotFoundError:
            digest.update(b"absent")
    return digest.hexdigest()


def check_task_device(home: Path, params: dict) -> None:
    if params["device"] not in DMM_DEVICES:
        return
    from hiro.devices.dmm_components import PendingVerificationBlockedError, assert_dmm_tasks_allowed

    directory = params["dmm_game_dir"]
    assert_dmm_tasks_allowed(home, game_dir=Path(directory) if directory else None, locale=params["dmm_locale"])
    # 游戏目录在连接时才能确定，不能把未知目录当成没有未决输入。
    if not directory:
        pending = Path(os.environ.get("HIRO_DMM_PENDING_DIR") or home / "dmm" / "pending")
        try:
            if any(p.name.startswith("pending-") and p.suffix == ".json" for p in pending.iterdir()):
                raise PendingVerificationBlockedError("仍有 DMM 未决输入，请核对设备身份")
        except FileNotFoundError:
            pass


def task_params(home: Path, kind: str, params: dict, account: str | None, switched_at: float | None) -> dict:
    """在确认、任务创建和续跑时解析同一份配置，白名单内不含许可、口令或租约。"""
    from hiro.cli import play_prefs
    from hiro.devices import NAMES, device_name, dmm_backend_name
    from hiro.devices.dmm_locale import resolve_dmm_locale

    if params.get("command") == "resume" and kind in RESUME_CHAIN:
        previous = resume_chain(
            jobs_dir(home), home / "work" / "traces", kind, params, account=account, switched_at=switched_at
        )
        params = {**params, **previous}
    device = device_name(params.get("device"), env=os.environ) or "auto"
    if device not in NAMES and device != "auto":
        raise ValueError(f"不支持的设备 {device}")
    backend = "gaku-autotools"
    locale = "ja"
    directory = ""
    if device in DMM_DEVICES:
        backend = dmm_backend_name({"HIRO_DEVICE": device, "HIRO_DMM_BACKEND": params.get("dmm_backend")})
        directory = _game_directory(home, os.environ)
        locale = (
            resolve_dmm_locale(str(params["dmm_locale"]))
            if params.get("dmm_locale")
            else play_prefs.resolve_locale_from_settings(home)[0]
        )
    root = params.get("localify_root", os.environ.get("HIRO_LOCALIFY_ROOT"))
    root = str(Path(root).resolve()) if root and locale == "zh-CN" else ""
    instance = _instance_ref(os.environ, directory) if device in DMM_DEVICES else ""
    if params.get("dmm_instance_ref") and params["dmm_instance_ref"] != instance:
        raise ValueError("排队期间 DMM 实例已改变，停止启动")
    pinned = {
        **params,
        "dmm_instance_ref": instance,
        "dmm_game_dir": directory,
        "device": device,
        "dmm_backend": backend,
        "dmm_locale": locale,
        "localify_root": root,
    }
    scope = _device_scope(home, pinned, account, os.environ)
    if params.get("device_scope", scope) != scope:
        raise ValueError("账号、设备或组件状态已改变，请重新核实后启动")
    pinned["device_scope"] = scope
    return pinned


CHAIN_MAIN_KEEP = (
    "idol",
    "no_llm",
    "main_attr",
    "exam_search",
    "plugins",
    "sources",
    "boost",  # 双倍券：12-18 实机选拔勾了、接着的本战没带上（本战开始页的勾要用户自己点）
    *DEVICE_FIELDS,
)  # 接着开的本战沿用选拔任务的这几项


def chain_main_params(kind: str, params: dict, exit_code: int | None, state: str) -> dict | None:
    """H.I.F 选拔任务带 then_main、正常打完（退出码 0、不是用户停的）时，接着开的本战任务的参数；不接时 None（12-16 用户）。
    本战是单独的任务：自己的编号、trace、续打链、成绩和「接着打」的模式都按本战算（不在选拔任务里换段，审查 12-17）。"""
    if kind != "hif" or not params.get("then_main") or (params.get("mode") or "qualify") != "qualify":
        return None
    if exit_code != 0 or state not in (*LIVE, "done"):
        return None
    out = {
        k: params[k]
        for k in CHAIN_MAIN_KEEP
        if params.get(k) not in (None, "") or (k == "localify_root" and k in params)
    }
    return {**out, "command": "new", "mode": "main", "chained": True}


def game_of(rec: dict) -> tuple[str, int] | None:
    """任务记录属于哪一局、是第几次续打：(trace 基名, N)，第一段 N = 0（N126）。续打任务的 trace 是 <基名>-rN（resume_chain），
    第一段的 trace 就是它自己的任务编号。不是能续打的培育（RESUME_CHAIN 以外）返回 None。"""
    if rec.get("kind") not in RESUME_CHAIN or not rec.get("id"):
        return None
    trace = str((rec.get("params") or {}).get("trace") or rec["id"])
    m = re.fullmatch(r"(.+)-r(\d+)", trace)
    return (m.group(1), int(m.group(2))) if m else (trace, 0)


JOB_STAMP = re.compile(r"\d{8}-\d{6}-[0-9a-f]{4}")  # Job.__init__ 起的任务编号（按开局时刻，字符串顺序就是时间顺序）


def read_game_key(d: Path) -> tuple[str, int] | None:
    """任务目录 d 的 game_of；job.json 读不了为 None。"""
    try:
        rec = json.loads((d / "job.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return game_of(rec) if isinstance(rec, dict) else None


def game_members(
    jobs: Path, keys: dict[str, tuple[str, int]], key_of: Callable[[Path], tuple[str, int] | None] = read_game_key
) -> dict[str, list[str]]:
    """keys（任务编号 → game_of）里这几局各自按续打顺序的全部任务编号（N126）。第一段可能很早，从最早那一局的第一段往后翻
    任务目录；任务编号按开局时刻起名，比它早的目录不用读。基名不是任务编号（开局时手动给了 --trace）的局，只从 keys 里
    最早那段往后找。keys 里的任务自己的 job.json 没读到也算上。"""
    games = {g for g, _ in keys.values()}
    found: dict[str, set[tuple[int, str]]] = {g: set() for g in games}
    for jid, (g, n) in keys.items():
        found[g].add((n, jid))
    if keys:
        lower = min(g if JOB_STAMP.fullmatch(g) else jid for jid, (g, _) in keys.items())
        for d in sorted(jobs.iterdir()) if jobs.is_dir() else ():
            if d.name < lower or not d.is_dir():
                continue
            if (k := key_of(d)) and k[0] in games:
                found[k[0]].add((k[1], d.name))
    return {g: [jid for _, jid in sorted(v)] for g, v in found.items()}


def jobs_dir(home: Path) -> Path:
    d = home / "jobs"
    d.mkdir(parents=True, exist_ok=True)
    return d


TASKKILL_TIMEOUT_S = 10.0  # Windows 上一次 taskkill 最多等这么久
CENTER_TIMEOUT_S = 5.0  # 任务结束时把 DMM 窗口挪回中间最多等这么久（窗口无响应时 SetWindowPos 会卡住）


def _signal_tree(proc: subprocess.Popen, *, kill: bool) -> None:
    """结束 proc 和它的子孙进程。POSIX：任务进程用 start_new_session 起，自成一组，向整组发信号；
    Windows：taskkill /T 结束进程树（/F 强制）。"""
    if sys.platform == "win32":
        tree = ["taskkill", "/PID", str(proc.pid), "/T"]

        def taskkill(argv) -> bool:  # taskkill 卡住不能把停止流程卡住：超时按失败算（CodeRabbit #313）
            try:
                return (
                    subprocess.run(argv, capture_output=True, check=False, timeout=TASKKILL_TIMEOUT_S).returncode == 0
                )
            except subprocess.TimeoutExpired:
                return False

        if not kill and taskkill(tree):
            return
        # N160（12-02 Windows）：任务进程没有窗口，不带 /F 的 taskkill 结束不了；原来退到 proc.terminate() 只结束最外层
        # （uv venv 的 python 是启动壳），真正的解释器和 SIMD OCR 成了孤儿接着点游戏、拿着 stdout，任务一直「停止中」。
        # 不带 /F 失败就强制结束整棵树；还失败才只结束直接子进程
        if not taskkill([*tree, "/F"]):
            proc.kill()
        return
    import signal

    try:
        os.killpg(proc.pid, signal.SIGKILL if kill else signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        proc.kill() if kill else proc.terminate()


class Job:
    def __init__(
        self,
        home: Path,
        kind: Kind,
        params: dict,
        on_exit: Callable[[Job], None] | None = None,
        llm_env: dict | None = None,
    ):
        self.id = time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2)
        llm = {k: str(v) for k, v in (llm_env or {}).items() if k in LLM_VARS and v}
        if not llm:  # 命令行 hiro confirm 开的（桌面程序会传）：按桌面设置推，和界面开局用同一个模型（设计稿 §5）
            from hiro.cli.llm_env import env_from_settings

            llm = env_from_settings(home)
        self._llm_off = llm.get("HIRO_LLM", "").lower() == "off"
        if self._llm_off:
            llm.pop("HIRO_LLM")
            params = {**params, "no_llm": True}
        self._llm_env = llm  # 只进子进程的环境，不写 job.json、不进事件（OPENAI_API_KEY）
        self.kind, self.params = kind, params
        self.dir = home / "jobs" / self.id
        self.dir.mkdir(parents=True)
        self.work = home / "work"
        if not self.work.is_dir():
            self.work.mkdir(parents=True, exist_ok=True)
        self.flag = self.dir / "pause.flag"
        self.outcome_path = self.dir / "outcome.jsonl"
        self.scrcpy_session_file: Path | None = None
        self.account, switched_at = _account_info(home)  # N205：开局时的账号，续打按它挑上一局
        self.params = params = task_params(home, kind.name, params, self.account, switched_at)
        self.dmm_locale = params["dmm_locale"]
        self.pinned_device = params["device"]
        self.pinned_dmm_backend = params["dmm_backend"]
        # hif / tower / selftest 用 --trace <任务编号>；续打接上一段时是 <上一段基名>-rN（resume_chain）
        self.trace = self.work / "traces" / (params.get("trace") or self.id)
        self.state = "running"
        self.started_at, self.ended_at, self.exit_code = time.time(), None, None
        self.reason: str | None = None  # 出错原因（failed 时）
        self.degraded: list[dict] = []  # 结束时从结果文件读到的降级（hiro.outcome，按功能合并计数）
        self._lock = threading.Lock()
        # 结束收尾（_pump 写最终状态）和停止 / 暂停 / 继续改状态互斥：任务已经结束后，状态不能再被改回 stopping / paused
        # （原来 control("stop") 先起线程再写 stopping，进程退得快时 _pump 已写 stopped，又被盖回 stopping，一直停在「停止中」）
        self._end_lock = threading.Lock()
        self._ended = False
        self._seq = 0
        self._events = self.dir / "events.jsonl"
        self._events_lost, self._events_lost_why = 0, ""  # 写不进 events.jsonl 丢掉的条数（emit）
        self._events_trunc: int | None = None  # 写坏了半行、还没截回去的位置（_append_event 下次先截）
        self._on_exit = on_exit
        self.proc: subprocess.Popen | None = None

    # ----------------------------------------------------------------- 事件
    def emit(self, type_: str, text: str = "", **extra) -> dict:
        with self._lock:
            now = time.time()
            if self._events_lost:  # 刚恢复：先补一条说明（自己的 seq，排在这条前面），客户端看得到中间缺了一段
                note = {"seq": self._seq, "t": now, "type": "log",
                        "text": f"有 {self._events_lost} 条日志没写进去（磁盘满了？）：{self._events_lost_why}"}  # fmt: skip
                try:
                    self._append_event(json.dumps(note, ensure_ascii=False) + "\n")
                    self._seq += 1
                    self._events_lost = 0
                except OSError:
                    pass  # 还没恢复：下面这条多半也写不进，按丢一条记
            ev = {"seq": self._seq, "t": now, "type": type_, "text": text, **extra}
            self._seq += 1
            try:
                self._append_event(json.dumps(ev, ensure_ascii=False) + "\n")
            except OSError as e:
                # N147（12-01 Mac）：数据盘写满，这里抛出去，读子进程输出的 _pump 线程跟着退出，再没人读管道：
                # 子进程日志写满管道后堵在 write，任务一直「运行中」。写不进就丢这一条，照常往下读
                self._events_lost += 1
                self._events_lost_why = str(e)
                if self._events_lost == 1:
                    _say(f"任务 {self.id} 写事件失败，先丢掉接着读：{e}")
        return ev

    def _append_event(self, line: str) -> None:
        """追加一行；写到一半失败（磁盘满）就截回写之前的长度，免得半行和下一行拼成坏 JSON（CodeRabbit #301）。
        截也失败就记下位置，下次追加前先截。"""
        if self._events_trunc is not None:
            os.truncate(self._events, self._events_trunc)
            self._events_trunc = None
        pos = self._events.stat().st_size if self._events.exists() else 0
        try:
            with self._events.open("a", encoding="utf-8") as f:
                f.write(line)
        except OSError:
            try:
                if self._events.exists() and self._events.stat().st_size != pos:
                    os.truncate(self._events, pos)
            except OSError:
                self._events_trunc = pos
            raise

    def events(self, since: int = 0) -> list[dict]:
        if not self._events.is_file():
            return []
        out = []
        for line in self._events.read_text(encoding="utf-8").splitlines():
            ev = json.loads(line)
            if ev["seq"] >= since:
                out.append(ev)
        return out

    def pause_ready(self) -> bool:
        return (
            self.state in ("paused", "takeover")
            and self.flag.exists()
            and self.flag.with_suffix(".flag.ready").exists()
        )

    def _note_external_takeover(self) -> None:
        # DMM / PlayCover 的手动输入不经过预览 RPC；实际交出控制权后，恢复必须弃用旧画面。
        if self.state == "takeover" and self.scrcpy_session_file is None and self.pause_ready():
            self.flag.with_suffix(".flag.manual").touch()

    def describe(self) -> dict:
        return {
            "id": self.id,
            "kind": self.kind.name,
            "params": {k: v for k, v in self.params.items() if k not in DEVICE_FIELDS},
            "state": self.state,
            "summary": self.kind.summary(self.params),
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "exit_code": self.exit_code,
            "reason": self.reason,
            "degraded": self.degraded,
            "pause_flag": str(self.flag),
            "pause_ready": self.pause_ready(),
            "dir": str(self.dir),
            "pid": self.proc.pid if self.proc else None,
            "pausable": self.kind.pausable,
            "account": self.account,
        }

    def _save(self) -> None:
        rec = self.describe()
        rec["task_device"] = {k: self.params[k] for k in DEVICE_FIELDS}
        (self.dir / "job.json").write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")

    # ----------------------------------------------------------------- 进程
    def _strategy_file(self) -> Path | None:
        """2026-11-25 插件架构：HIRO_HOME/strategy.json + 本局 --plugins / --sources 合成一份放进任务目录；都没有时返回 None。"""
        from hiro import strategy

        base = strategy.read_file(self.work.parent / "strategy.json")
        over = strategy.parse_overrides(self.params.get("plugins"), self.params.get("sources"))
        if not base and len(over) == 1 and not over["_warnings"]:
            return None
        path = self.dir / "strategy.json"
        path.write_text(json.dumps(strategy.merge(base, over), ensure_ascii=False, indent=1), encoding="utf-8")
        return path

    def strategy_warnings(self) -> None:
        """开局时把插件配置的问题写进任务事件和日志（spec 4.2 / 4.7）：写错的键 / 页面、开局参数写错、配了但用不了的插件。"""
        from hiro import plugins, strategy

        base = strategy.read_file(self.work.parent / "strategy.json")
        over = strategy.parse_overrides(self.params.get("plugins"), self.params.get("sources"))
        cfg = strategy.from_dict(strategy.merge(base, over))
        texts = list(cfg.warnings)
        want = cfg.referenced_plugins()
        from hiro.plugins_external import use_home

        with use_home(self.work.parent):  # 服务进程可能没设 HIRO_HOME：外部插件（advisors.json）按任务的数据目录找
            for kind, pid in want:
                if plugins.get_by_id(kind, pid) is None:
                    why = next((x.error for x in plugins.available(kind) if x.id == pid), None) or "没装"
                    texts.append(f"插件 {pid!r} 用不了（{why}），相关决策点用内置逻辑")
        for t in texts:
            self.emit("log", f"插件配置：{t}")

    def child_env(self) -> dict:
        env = os.environ.copy()
        from hiro.cli import paths

        paths.apply_defaults(env, self.work.parent)  # self.work = HIRO_HOME/work
        env.update(self.kind.env)
        if self.pinned_device in DMM_DEVICES and _game_directory(self.work.parent, env) != self.params["dmm_game_dir"]:
            raise ValueError("排队期间设备目录已改变，停止启动")
        env.update(
            HIRO_DEVICE=self.pinned_device, HIRO_DMM_BACKEND=self.pinned_dmm_backend, HIRO_DMM_LOCALE=self.dmm_locale
        )
        env.pop("HIRO_DMM_OWNER_TOKEN", None)
        env.pop("HIRO_DMM_INSTANCE_REF", None)
        if self.pinned_device in DMM_DEVICES:
            current = _instance_ref(env, self.params["dmm_game_dir"])
            if self.params["dmm_instance_ref"] and current != self.params["dmm_instance_ref"]:
                raise ValueError("排队期间 DMM 实例已改变，停止启动")
            if current:
                env["HIRO_DMM_INSTANCE_REF"] = current
        if root := self.params["localify_root"]:
            env["HIRO_LOCALIFY_ROOT"] = root
        else:
            env.pop("HIRO_LOCALIFY_ROOT", None)
        if directory := self.params["dmm_game_dir"]:
            env["HIRO_DMM_GAME_DIR"] = directory
        else:
            env.pop("HIRO_DMM_GAME_DIR", None)
        if _device_scope(self.work.parent, self.params, self.account, env) != self.params["device_scope"]:
            raise ValueError("排队期间设备地址或组件状态已改变，停止启动")
        if not env.get("HIRO_SETTLE_MIN_S"):
            # DMM 截图约 0.19 秒一张，考试里判「画面稳了」要一致读数持续 1.5 秒（同 scripts/play.ps1 -Device dmm；
            # 原来只有脚本开局才设，初星助手开的局没有，回合没切完就决策）
            from hiro.runtime.close_game import device_kind

            if device_kind(env) == "dmm":
                env["HIRO_SETTLE_MIN_S"] = "1.5"
        from hiro.cli import play_prefs

        # 设置页「培育」那一节（LIVE / 照片 / 未读剧情 / 没过线重打 / H.I.F 攻略包和审查日程）：盖过启动环境（11-27）
        for var, val in play_prefs.env_from_settings(self.work.parent, environ=env).items():
            if val:
                env[var] = val
            else:
                env.pop(var, None)
        from hiro.cli import storage

        env.update(storage.env_from_settings(self.work.parent))  # 设置「存储空间」：截图存不存（hiro.shots）
        # 刷回忆（HIRO_FARM，只有「初」）：只由这一局的参数决定，不继承外面的环境（不刷的局别带着刷）
        for var in ("HIRO_FARM", "HIRO_FARM_TARGET"):
            env.pop(var, None)
        if self.kind.name == "hajime" and self.params.get("farm") == "bad":
            env["HIRO_FARM"] = "bad"
            env["HIRO_FORMATION_PLAN"] = "off"  # 编成按你在游戏里选的（租借回忆），不按开局编成方案核对
            if self.params.get("farm_target"):
                env["HIRO_FARM_TARGET"] = str(self.params["farm_target"])
        self._pin_plan(env)
        env.update(exam_search_env(self.kind.name, self.params.get("exam_search"), env))
        if self.kind.name == "hif":  # run_hif 的编成号走环境变量
            for key, var in (("support_set", "HIRO_SUPPORT_SET"), ("memory_set", "HIRO_MEMORY_SET")):
                if self.params.get(key):
                    env[var] = str(self.params[key])
        env.update(self._llm_env)
        if self._llm_off:
            env.pop("HIRO_LLM", None)
            # 认不出画面时的看图兜底只看 HIRO_RESCUE_LLM，不看 --no-llm；HIRO_LLM 删了它会退回缺省 claude（终审 2 C1）
            env["HIRO_RESCUE_LLM"] = "0"
        env.update({"HIRO_PAUSE_FLAG": str(self.flag), "PYTHONUNBUFFERED": "1", "PYTHONUTF8": "1"})
        # 模型用量流水账（hiro.usage.ledger）：写到 HIRO_HOME/usage，每行带任务编号（设计稿 §1）
        env.update({"HIRO_JOB_ID": self.id, "HIRO_HOME": str(self.work.parent)})
        env.setdefault("HIRO_CALIB_DIR", str(self.dir / "calib"))  # 排查截图跟着任务走（hiro.imgio.calib_root）
        # 实时画面（hiro.devices.base.live_tap）：所有任务都有，不只初 / N.I.A
        env["HIRO_LIVE_DIR"] = str(self.dir / "live")
        env[outcome.ENV] = str(self.outcome_path)  # 结束原因 / 降级 / 结果（hiro.outcome），包装进程和里面的任务共用
        if (sf := self._strategy_file()) is not None:
            env["HIRO_STRATEGY_FILE"] = str(sf)
        src = str(REPO / "src")
        env["PYTHONPATH"] = src + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        return env

    def _pin_plan(self, env: dict) -> None:
        """开局任务读这位偶像 × 这个模式的方案（plans/<模式>/<偶像卡>.json），不读「当前方案」formation-plan.json。
        11-29：当前方案在助手里给别的偶像生成开局确认卡、出方案时就会被换掉；写编成要十几分钟，期间换掉会把别人的方案记成
        已写入，对局里的考试搜索也会拿别人的支援卡 / 回忆。外面指定了方案文件（HIRO_FORMATION_PLAN 不是缺省的当前方案）、
        刷回忆（off）、没有按偶像卡存的那份时照旧。"""
        from hiro.cli import paths

        home = self.work.parent
        fam = {"hif": "hif", "hajime": "hajime", "nia": "nia"}.get(self.kind.name)
        idol = self.params.get("idol")
        if fam is None or not idol:
            return
        cur_env = (env.get("HIRO_FORMATION_PLAN") or "").strip()
        if not cur_env or cur_env.lower() == "off":
            return
        if Path(cur_env).resolve() != paths.plan_path(home).resolve():
            return
        plans_dir = home / "plans" / fam
        if not plans_dir.is_dir():
            return
        want = f"{str(idol).replace('i_card-skin-', 'i_card-')}.json"
        for p in plans_dir.iterdir():
            if p.name == want and p.is_file():
                env["HIRO_FORMATION_PLAN"] = str(p)
                break

    def start(self) -> None:
        env = self.child_env()
        self._awake = None
        from hiro.devices.scrcpy_session import SESSION_ENV, acquire_session, is_scrcpy_device, set_session_manual

        self.flag.with_suffix(".flag.manual").unlink(missing_ok=True)
        if self.kind.name != "selftest" and is_scrcpy_device(env):
            # 育成现场独立持有；任务或后台服务异常退出均不得关闭游戏与画面，只由明确的关闭游戏操作释放。
            sf, info, _ = acquire_session(env=env, pin=True, persistent=True)
            set_session_manual(info, False)
            self.scrcpy_session_file = sf
            env[SESSION_ENV] = str(sf)
        pumping = False  # _pump 起来以后由它的 finally 释放防睡眠
        try:
            argv = self.kind.argv(self.params, self.dir)
            kw = {}
            if (
                sys.platform == "win32"
            ):  # 服务没有控制台；不加 CREATE_NO_WINDOW 会给每个任务弹一个黑窗口，用户一关这局就没了
                kw["creationflags"] = 0x00000200 | 0x08000000  # CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
            else:
                kw["start_new_session"] = True  # 自成一个进程组：停止时连下一层子进程一起结束（终审 I1）
            self.emit("start", self.kind.summary(self.params), kind=self.kind.name)
            self._dmm_start = dmm_window_rect()  # 开局前游戏窗口在哪：结束时挪回这里（N211）
            try:
                self.strategy_warnings()
            except Exception as e:  # noqa: BLE001  配置检查出错不影响开局
                self.emit("log", f"插件配置检查出错：{e}")
            self.proc = subprocess.Popen(
                argv,
                cwd=self.work,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                **kw,
            )
            from hiro.cli import keep_awake

            self._awake = keep_awake.shared()  # 跑着时不让系统自动睡眠；结束后再撑 2 分钟（跑完关游戏要几秒）
            if self._awake is not None:
                self._awake.acquire()
            self._save()
            self._tail_pos = 0
            self._frame_pos: dict[str, int] = {}  # frames/ 和 live/ 两个索引各读到哪
            self._frame_at, self._frame_pending = 0.0, None
            self._tail_lock = threading.Lock()
            threading.Thread(target=self._pump, daemon=True).start()
            pumping = True
            threading.Thread(target=self._tail_trace, daemon=True).start()
        except BaseException:
            # Popen / 存盘 / 起线程出错（磁盘满等）：_pump 没跑起来就没人收尾——子进程（连同下一层）先结束、等它退出，
            # 再释放防睡眠，不留自动点击的孤儿进程（#216 review / CodeRabbit）。scrcpy 归服务所有，保留现场。
            if not pumping:
                if self.proc is not None:
                    try:
                        _signal_tree(self.proc, kill=True)
                        self.proc.wait(STOP_GRACE)
                    except Exception:  # noqa: BLE001, S110  结束不了也要放开防睡眠
                        pass
                if (awake := getattr(self, "_awake", None)) is not None:
                    self._awake = None
                    awake.release()
            raise

    def _read_steps(self) -> None:
        with self._tail_lock:  # 跟读线程和收尾都会调
            self._read_steps_locked()

    def _read_steps_locked(self) -> None:
        p = self.trace / "steps.jsonl"
        if not p.is_file():
            return
        with p.open("rb") as f:
            f.seek(self._tail_pos)
            for raw in f:
                if not raw.endswith(b"\n"):
                    break  # 半行：下次再读
                self._tail_pos += len(raw)
                try:
                    rec = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(stamp := rec.get("t"), (int, float)) and stamp < self.started_at:
                    continue  # 续跑时跳过旧步骤
                ev = step_event(rec, self.trace)
                self.emit("step", ev.pop("text"), **ev)

    def _read_frames(self, *, force: bool = False) -> None:
        """任务目录里的画面，最新一张发成 frame 事件（游戏运行现状的实时画面），最多 FRAME_EVERY 秒一条：
        frames/frames.jsonl 是初 / N.I.A 自己存的（画面变了才存，带页面名）；live/live.jsonl 是设备层按时存的（所有任务都有）。"""
        for name in ("frames", "live"):
            index = self.dir / name / f"{name}.jsonl"
            self._frame_pos[name], rec = read_new_frames(index, self._frame_pos.get(name, 0))
            if rec is None or not rec.get("file"):
                continue
            rec = {**rec, "path": str(index.parent / rec["file"])}
            pend = self._frame_pending
            if pend is None or float(rec.get("t") or 0) >= float(pend.get("t") or 0):
                self._frame_pending = rec
        rec = self._frame_pending
        if rec is None or (not force and time.time() - self._frame_at < FRAME_EVERY):
            return
        path = Path(rec["path"])
        if path.is_file():
            self.emit("frame", "", frame=str(path), page=rec.get("page"), frame_t=rec.get("t"))
            self._frame_at = time.time()
        self._frame_pending = None

    def _tail_trace(self) -> None:
        while self.proc and self.proc.poll() is None:
            try:
                self._read_steps()
                with self._tail_lock:  # 收尾时 _pump 也会读画面
                    self._read_frames()
            except OSError as e:  # 读 trace / 画面出错（磁盘满等，N147）：这一轮跳过，线程别退出，下一轮接着读
                _say(f"任务 {self.id} 读步骤 / 画面出错，下一轮再读：{e}")
            time.sleep(TRACE_POLL)

    def _pump(self) -> None:
        assert self.proc and self.proc.stdout
        tail: list[str] = []  # 出错原因从这里找（「停下：」/ ERROR 都在日志里）
        # 最后几行原样留着：句尾写「…，停下」的工具（G1-F2）和没接住的异常（traceback 尾行，游戏没开）不带上面的标记（#130 review）
        recent: deque[str] = deque(maxlen=20)
        try:
            for line in self.proc.stdout:
                line = line.rstrip("\n")
                if line:
                    if (progress := parse_progress(line)) is not None:
                        text, page, at = progress
                        self.emit("progress", text, page=page, at=at)
                        continue
                    self.emit("log", line)
                    recent.append(line)
                    if line.startswith("停下：") or "[ERROR]" in line or "[CRITICAL]" in line:
                        tail = [*tail[-19:], line]
            code = self.proc.wait()
        finally:  # 读日志出错也要放开防睡眠（11-28 review：原来只在正常路径放，出错时机器一直不睡到服务退出）
            if (awake := getattr(self, "_awake", None)) is not None:
                self._awake = None
                awake.release()
        # 游戏窗口卡成「応答なし」时把窗口挪回中间（SetWindowPos）也会跟着卡：放线程里、最多等几秒，不让任务停在「运行中」（CodeRabbit #337）
        _center_dmm_once(getattr(self, "_dmm_start", None))
        try:
            self._read_steps()  # 最后几步
            with self._tail_lock:  # 最后一帧（出错现场）：不等节流，补读后直接发（#221 评审）
                self._read_frames(force=True)
        except OSError as e:  # 磁盘满等（N147）：收尾读不了也要往下走到结束，不然线程退出、任务一直「运行中」
            _say(f"任务 {self.id} 收尾读步骤 / 画面出错，跳过：{e}")
        try:  # 孙进程（一键全收集、开局前补扫等套的一层）可能还在读旗标：重试删；删不掉也不能让收尾中断、任务一直「运行中」
            _unlink_flag(self.flag)
        except OSError as e:
            _say(f"任务 {self.id} 收尾删暂停旗标失败，跳过：{e}")
        self.exit_code, self.ended_at = code, time.time()
        if self._on_exit:  # 扫描结果入库等收尾：在结束事件之前做完，跟事件流的客户端看到结束时信息库已经更新
            try:
                self._on_exit(self)
            except Exception as e:  # noqa: BLE001 收尾出错不影响任务状态
                self.emit("import_failed", f"收尾出错：{e}")
        # 先写结束事件、再改状态：客户端读到结束状态时，结束事件（含失败原因）一定已经在事件流里
        with self._end_lock:
            self._finish(code, tail, recent)
        try:
            self._save()
        except OSError as e:  # 磁盘满（N147）：内存里的状态已经是结束了，跟流的客户端照样看得到；记一句，线程正常收尾
            _say(f"任务 {self.id} 结束状态写盘失败：{e}")

    def _finish(self, code: int, tail: list[str], recent) -> None:
        """写结束事件和最终状态（拿着 _end_lock 调）。原因 / 降级 / 结果以结果文件（hiro.outcome）为准，没有才看日志。"""
        self._ended = True
        o = outcome.read(self.outcome_path)
        # 没用上的功能单独放（任务的 degraded 列表，界面另起一块、对话里另起一句），不拼进结果 / 原因：结果是按「；」一项一个勾显示的
        self.degraded = o.degraded
        if o.degraded:
            self.emit("log", f"没用上的：{o.degraded_text()}")
        n = len(outcome.RESULT_PREFIX)
        result = o.result or next(
            (t.strip()[n:] for t in reversed(recent) if t.strip().startswith(outcome.RESULT_PREFIX)), None
        )
        if self.state == "stopping":
            self.emit("log", f"进程已退出（退出码 {code}）", control="stop")  # N194
            self.emit("stopped", "已停止")
            self.state = "stopped"
        elif code == 0:
            # 日常等任务最后写一条「结果：…」（每项做了什么）：结束事件就写它，界面上看得到（11-25：原来只有「完成」）
            self.emit("done", result or "完成")
            self.state = "done"
        else:
            # 结束原因以结果文件为准（每个任务入口都走 outcome.main，非 0 退出一定留一条）。
            # 进程没留下记录（被杀掉、os._exit、不是 Python 的命令），或只有「没写明原因」（包装进程里面的进程没走到
            # outcome.main 就死了：导入失败、原生扩展崩溃，Windows 上包装用 subprocess.call，审查 #1）时，从日志里找
            # 错误日志 / traceback；日志里的「停下：」都已记在结果文件里（或已被处理掉），不再当原因
            lines = [*tail, *recent]
            if o.stop is not None and o.stop.get("kind") != "exit":
                self.reason = _stop_reason(o.stop)
            else:
                found = failure_reason(lines, stop_lines=o.stop is None, latest=o.stop is not None)
                if o.stop is None:
                    self.reason = found
                elif found:  # 日志里找到了：带上退出码（复审 #3），总长仍不超过 REASON_MAX
                    code_note = f"（退出代码 {code}）"
                    room = REASON_MAX - len(code_note)
                    self.reason = (found if len(found) <= room else found[: room - 1] + "…") + code_note
                else:
                    self.reason = _plain_reason(o.stop["message"])
            # 日常有一项出错时退出码是 1，但别的项（含已买 / 已抽的）做了什么照样要看得到：界面显示的是 reason，接在后面（#122 review）
            if result:  # 原因没认出来时也留着做了的（CodeRabbit #198）
                self.reason = f"{self.reason or f'任务出错退出（代码 {code}）'}。做了的：{result}"
            text = f"出错停下：{self.reason}" if self.reason else f"任务出错退出（代码 {code}），看上面的日志"
            self.emit("failed", text, exit_code=code, reason=self.reason)
            self.state = "failed"

    def pause(self, why: str, state: str) -> None:
        with self._end_lock:
            if self._ended:  # 已经结束了：不再改成暂停 / 接手
                return
            self._note_external_takeover()
            self.flag.write_text(f"{int(time.time())} {why}\n", encoding="utf-8")
            self.state = state
        self.emit(state, why)
        self._save()

    def resume(self) -> None:
        with self._end_lock:
            self._note_external_takeover()
            _unlink_flag(self.flag)
            if self._ended:
                return
            self.state = "running"
        self.emit("running", "继续自动打")
        self._save()

    _CONTROL_WORDS: ClassVar[dict[str, str]] = {"pause": "暂停", "takeover": "接手", "resume": "继续", "stop": "停止"}

    def note_control(self, action: str, *, rejected: str = "") -> None:
        """服务收到界面 / 命令行的控制请求时记一条事件（N194：「停止」点了没停下，事后分不清是没送到还是送到了没停）。"""
        word = self._CONTROL_WORDS.get(action, action)
        self.emit("log", f"收到{word}请求" + (f"，没执行：{rejected}" if rejected else ""), control=action)

    def request_stop(self) -> bool:
        """标成停止中（同步，给接口立刻回状态用）；任务已经结束返回 False。真正发信号、等退出在 stop() 里。"""
        with self._end_lock:
            if self._ended or not self.proc or self.proc.poll() is not None:
                return False
            self.state = "stopping"
            return True

    def stop(self) -> None:
        proc = self.proc
        if proc is None or not self.request_stop():
            return
        # 保持暂停直到进程退出；_pump 清旗标，避免杀进程前唤醒下一次操作。
        # 结束整个进程组 / 进程树：一键全收集、开局前补扫多套了一层进程，只结束直接子进程时下一层还会接着点游戏（终审 I1）
        # Windows 上 taskkill /T /F 可能同步结束子进程，先记「已发结束信号」避免晚于 reader 线程的「进程已退出」
        self.emit("log", f"已发结束信号（进程 {proc.pid}）", control="stop")
        _signal_tree(proc, kill=False)
        try:
            proc.wait(STOP_GRACE)
        except subprocess.TimeoutExpired:
            _signal_tree(proc, kill=True)
            # 只说发了信号：Windows 上 taskkill 失败时只结束直接子进程，结束没结束以「进程已退出」那条为准（CodeRabbit #345）
            self.emit("log", f"{STOP_GRACE:.0f} 秒没退出，已发强制结束信号", control="stop")
        # 「进程已退出」由 _finish 在写「已停止」之前记，跟事件流的客户端一定看得到（CodeRabbit #345）


def _collect_all_summary(only: str | None, *, full: bool = False) -> str:
    """一键全收集的标题：只列要做的几步（中文），不露出 --only 的英文参数（N39，G2 11-26：标题里写着
    「（只做 account,idols,supports,formations,memories）」）。回忆写明全读还是增量（N344）。"""
    from hiro.collect_all import FULL_AFTER_DAYS, STEPS

    mem = (
        "回忆（12 片全读）"
        if full
        else f"回忆（增量补扫，{FULL_AFTER_DAYS} 天没全读的片全读）"
        if _slices_on()
        else "回忆"
    )
    want = {w.strip() for w in (only or "").split(",") if w.strip()}
    names = [(mem if k == "memories" else label) for k, _, label in STEPS if not want or k in want]
    return "一键全收集：" + " → ".join(names or ["（没有要做的）"]) + "（只读，不改编成）"


# 开局页按场次选「快速 / 搜索」（11-27 用户）：--exam-search 的场次 → 各家族的搜索开关
EXAM_SEARCH_KEYS = {
    "hajime": ("mid1", "final", "lesson"),
    "nia": ("mid1", "mid2", "final"),
    "hif": ("q1", "q2", "q3", "r1", "r2"),
}
SIM_STATE_SOURCE = "hiro.sim.screen_source:SimScreenExamStateSource"


def exam_search_env(kind: str, value, base: dict | None = None) -> dict[str, str]:
    """--exam-search（mid1,final / none）→ 环境变量。没给这个参数时不动（各家族的缺省）。
    H.I.F 本战要搜索得有模拟器跟踪的局面来源：没设 HIRO_EXAM_STATE_SOURCE、也没 HIRO_SIM=0 时补上 play.ps1 的那套（模拟器 1 个进程、预演只在 R2）。"""
    if value is None or kind not in EXAM_SEARCH_KEYS:
        return {}
    keys = EXAM_SEARCH_KEYS[kind]
    picked = [k for k in (x.strip().lower() for x in str(value).split(",")) if k in keys]
    if kind == "hajime":
        return {"HIRO_EXAM_SEARCH_HAJIME": ",".join(picked) or "off"}
    if kind == "nia":
        return {"HIRO_EXAM_SEARCH_NIA": ",".join(picked) or "off"}
    qual = [k[1] for k in picked if k.startswith("q")]
    main = [k for k in picked if k.startswith("r")]
    env = {"HIRO_EXAM_SEARCH_HIF": ",".join(qual) or "off", "HIRO_EXAM_SEARCH_MAIN": ",".join(main) or "off"}
    if main and not (base or {}).get("HIRO_EXAM_STATE_SOURCE") and (base or {}).get("HIRO_SIM") != "0":
        env["HIRO_EXAM_STATE_SOURCE"] = SIM_STATE_SOURCE
        if not (base or {}).get("HIRO_SIM_WORKERS"):
            env["HIRO_SIM_WORKERS"] = "1"  # 模拟器每个 worker 约 600 MB
        if not (base or {}).get("HIRO_EXAM_SIM_ROUNDS"):
            env["HIRO_EXAM_SIM_ROUNDS"] = "r2"
    return env
