"""任务出错原因说白话（PR #79 CodeRabbit R6）：failed 事件的 reason 是从日志里挑的最后一条「停下：」/ ERROR，
里面有卡片编号（s_card-… / p_card-… / i_card-…）和程序原话（「new 开局要编成号」）。玩家在对话里看到的应该是卡名和能看懂的话。

在 CLI 产出 reason 的地方做（jobs.failure_reason）：这里能查本机资料库和支援卡资料，界面（Go）拿不到。
"""

from __future__ import annotations

import re
from collections.abc import Callable

_CARD_ID = re.compile(r"(?<![\w-])[spi]_card-[A-Za-z0-9_\-]*[A-Za-z0-9_](?![\w-])")
_CJK = r"[^\x00-\x7f「」]"

_NEW_NEEDS_SETS = "开局没有定用游戏里的哪一套编成：先给方案选好支援卡和回忆的编成号，或开局时指定编成号"

_STALL_NEXT = "看看游戏停在哪一页，处理好后可以接着打"


def _dur(m: re.Match[str], group: int = 1) -> str:
    """停机原话里的秒数（「180s」）→「3 分钟」/「95 秒」（N122：小白看「177s」不直观）。"""
    sec = int(m.group(group))
    return f"{round(sec / 60)} 分钟" if sec >= 120 else f"{sec} 秒"


# 程序原话 → 玩家看得懂的话（按顺序试，每条只改它匹配的那一段；匹配不上的原因原样保留）。卡号已经先换成「卡名」。
# 换成的可以是字符串（re.sub 的替换模板）或函数（要换算秒数的几条）
_PHRASES: tuple[tuple[re.Pattern[str], str | Callable[[re.Match[str]], str]], ...] = tuple(
    (re.compile(p), r)
    for p, r in (
        (r"new 开局要编成号.*", _NEW_NEEDS_SETS),
        (r"没打开支援卡选择列表", "没能打开支援卡选择列表，游戏可能不在编成页面"),
        (r"(点了「[^」]*」)\s*但列表里没显示为选中", r"\1但游戏列表里没显示为选中，可能没点准，回编成页看看"),
        (
            r"支援卡选择列表里没找到\s*([^（]+?)\s*（库存里没有，或认不出）",
            r"支援卡列表里没找到\1：账号里可能没有这张卡，或没认出来，可以重扫支援卡再试",
        ),
        (r"翻了 (\d+) 轮仍没到 (\d+) 号编成", r"翻了 \1 轮还是没翻到第 \2 号编成"),
        (r"编成号读不出来（[^）]*）", "没读出当前是第几号编成"),
        (r"(支援卡|回忆)编成和方案对不上，不开局", r"游戏里的\1编成和编成方案对不上，没有开局"),
        (r"设备出错，停机：.*", "和游戏设备的连接出了问题，任务已停下，看看游戏或模拟器还开着没有"),
        # 没接住的设备异常（traceback 最后一行，jobs.failure_reason）：游戏没开 / 窗口没了 / 中途断开
        (
            r"^DeviceUnavailable: MaaTools 端口 \d+ 连不上.*",
            "连不上游戏：游戏没开，或者 PlayCover 的游戏设置里没打开 maaTools。打开游戏停在首页后再试",
        ),
        (
            r"^Device(?:Unavailable|Gone): 找不到游戏窗口.*",
            "找不到游戏窗口：先从 DMM Game Player 启动学マス，停在首页后再试",
        ),
        (
            r"^DeviceUnavailable: 截图方式 \S+ 截出来全黑.*",
            "游戏画面截出来是全黑的：游戏窗口可能最小化了，把它还原后再试",
        ),
        # G3（11-26）：DMM 游戏是管理员运行、初星助手不是，PrintWindow / 发输入被拒（WinError 5）
        (
            r"^Device(?:Unavailable|Gone): .*(?:WinError 5\]|错误码 5）).*",
            "系统拒绝了初星助手操作游戏（可能是游戏以管理员权限运行）：请前往「设置 → 游戏与账号」点击「检测连接」，需要时选择「以管理员身份重新打开」",
        ),
        (
            r"^DeviceUnavailable: 游戏窗口 (\d+) 秒无响应.*",
            r"游戏窗口 \1 秒没有响应（Windows 显示「未响应」），任务已停下：点一下任务栏里的游戏把它切到前台，恢复后再继续",
        ),
        (
            r"^DeviceGone: MaaTools 断开.*",
            "和游戏的连接断了：游戏可能退出或卡住，重开游戏后点「开始培育」→「接着游戏里正在进行的培育」",
        ),
        (
            r"^DeviceGone: MaaTools 连续 \d+s 返回空帧.*",
            "游戏画面一直截不到（多为横屏 LIVE 未刷新）：点击游戏画面或重开游戏后点「开始培育」→「接着游戏里正在进行的培育」",
        ),
        (
            # N297（12-09 MuMu 里开飞行模式）：adb 命令超时（hiro.devices.adb.AdbTimeout；截图等只读命令会先重连重试一次）
            r"^AdbTimeout: .*",
            "和设备的 adb 连接断了（截图 / 操作一直超时）：模拟器或手机可能卡住、断网或开了飞行模式。"
            "确认模拟器 / 手机和游戏还开着、能正常操作后点「重试」",
        ),
        # 其它以 Timeout 结尾的异常（TaskTimeout 等，N297 起尾行也认 Timeout 后缀）：保持原来「程序出错停下了」的说法（#522 review）
        (r"^([A-Za-z]\w*Timeout): (.*)", r"程序出错停下了（\1）：\2"),
        (
            r"^Device(?:Unavailable|Gone): .*",
            "和游戏设备的连接出了问题，任务已停止：请检查游戏或模拟器状态后重试",
        ),
        (
            r"^\w*Error: \[Errno 28\].*",
            "磁盘满了，任务已停止：请清理磁盘空间后点「开始培育」→「接着游戏里正在进行的培育」",
        ),
        (r"^\w*(?:Error|Exception): (.*)", r"程序出错停下了：\1"),  # 直接 raise Exception 也算（#130 review）
        (r"^[A-Za-z]\w*(?:Page|Blocked): (.*)", r"\1"),  # UnhandledPage / ResumeBlocked 的说明本来就是白话
        # 夹在句中括号里的也去掉（日常「礼物出错（ResumeBlocked: 回首页：60s 没完成）」，11-30 首页出错卡露出原话）
        (r"（[A-Za-z]\w*(?:Page|Blocked): ", "（"),
        # N122：看门狗停机句尾的 LLM 兜底情况（runtime.loop._rescue_state）是排查用的，不给人看（看明细里的日志还有）。
        # 它在 ResumeBlocked 原话的行尾，里面常有自己的括号（「LLM 说停（…）」），所以吃到行尾最后一个「）」，不数括号
        (r"(?m)，停机（LLM 兜底.*）$", "，停机"),
        (r"LIVE 页面和画面 (\d+)s 没变化，停机", r"LIVE 画面 \1 秒没变化，任务已停下"),
        # N122：别的页（DIALOG / ACTION_SELECT …，内部页名）同一个看门狗、画面认不出看门狗（runtime.loop._watch_progress）
        (
            r"\b[A-Za-z_]+ 页面和画面 (\d+)s 没变化，停机",
            lambda m: f"游戏画面 {_dur(m)}没有变化，任务已停下：{_STALL_NEXT}",
        ),
        (
            r"画面连续 (\d+)s 认不出，停机",
            lambda m: f"游戏画面 {_dur(m)}都没认出是哪一页，任务已停下：{_STALL_NEXT}",
        ),
        # N122：N.I.A 采样停机（runtime.nia_sample）带内部页名和存帧的本机路径
        (
            r"N\.I\.A 采样：\S+ 页 (\d+)s 认不出 / 没有处理器，存帧 .*?，停下交人",
            lambda m: f"N.I.A 遇到程序还不会处理的画面，{_dur(m)}没认出，已存下画面并停下：处理好后可以接着打",
        ),
        (r"判页 / 处理器抛了异常（连续第 (\d+) 次，到 \d+ 次停机）", r"程序处理页面连续出错 \1 次，任务已停下"),
        (r"未接管的页面 / 钩子：.*?。已存帧，停止运行", "遇到程序还不会处理的页面，已存下画面并停下"),
        (r"编成格子不够放方案的卡：.*", "游戏编成里能换的格子不够放下方案里的卡"),
    )
)


def card_name(card_id: str) -> str | None:
    """卡号 → 卡名：支援卡读支援卡资料（先中文、中文为空用日文），其余读资料库（先中文再日文，偶像卡可带 skin）。查不到返回 None。"""
    from hiro.cli import catalog
    from hiro.cli.registry import CliError

    try:
        if card_id.startswith("s_card-"):
            name = ((catalog.load_supports().get("cards") or {}).get(card_id) or {}).get("name") or {}
            return name.get("zh") or name.get("ja") or None
        for lang in ("zh", "ja"):
            row = catalog.lookup([card_id], [], lang)["items"].get(card_id) or {}
            if row.get("name"):
                return row["name"]
    except (CliError, OSError, ValueError):
        return None
    return None


def plain(why: str) -> str:
    """把一条出错原因里的卡号换成卡名、常见程序原话换成白话。"""
    names: dict[str, str | None] = {}

    def sub(m: re.Match[str]) -> str:
        cid = m.group(0)
        if cid not in names:
            names[cid] = card_name(cid)
        return f"「{names[cid]}」" if names[cid] else cid

    out = _CARD_ID.sub(sub, why)
    out = re.sub(rf"({_CJK})\s+(「)", r"\1\2", out)  # 卡号两边原来的空格（「点了 s_card-… 但」）在换成「卡名」后不要了
    out = re.sub(rf"(」)\s+({_CJK})", r"\1\2", out)
    for pat, repl in _PHRASES:
        out = pat.sub(repl, out)
    return out
