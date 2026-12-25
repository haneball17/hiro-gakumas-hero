"""常见失败的固定修复对照表（设计 2026-12-04「出错时自动分析」）。

只维护这一份：
- hiro job advise 按任务的出错原因和事件查表；没配模型、模型调用失败、关了通用助手时，桌面程序把查到的建议贴在出错卡下面；
- 应用内 agent 的 diagnose-job skill 让 agent 先调 job_advise，不在 skill 里另抄一张表。

每条：id、patterns（正则，任一命中就算）、why（白话原因）、fix（怎么修，写给玩家看）、tools（agent 可以先查的工具）。
按顺序匹配，排前面的更具体。用例见 tests/cli/test_job_advise.py。
"""

from __future__ import annotations

import re

FIXES: list[dict] = [
    {
        # N268（12-07 Windows 第 39 张）：回忆那步失败后，AI 给的修复是整套一键全收集重跑（约 70 分钟），前 4 步白做一遍
        "id": "collect_partial",
        # 汇总行有跳过项时中间夹着「跳过 N 项（…）」：「完成 N 步，跳过 …，失败 N 步（…）」
        "patterns": [r"一键全收集：完成 \d+ 步.*失败 \d+ 步"],
        "why": "一键全收集里有几步没做成；做成的那几步已经入库，不用重做",
        "fix": "只补没做成的那几步，不要整套重跑（整套约 1 小时）。看汇总行：普通出错时后面的步骤照做，只补「失败」列出的；"
        "首页数值没认出账号时后面各步都跳过了（「跳过」里写「没认出账号，…没做」），先让游戏停在首页、认得出账号，"
        "再补首页数值和跳过的那些步骤；某一步要保留现场时后面的步骤直接停了（汇总里不列），先处理现场，再补「失败」列出的步骤（含这一步）和它后面没做的步骤。"
        "补的时候开一键全收集、只做这些步骤（首页数值 account、偶像卡 idols、支援卡 supports、编成 formations、回忆 memories，"
        "例如回忆失败就用 --only memories）",
        "tools": ["job_show"],
    },
    {
        "id": "game_images",
        "patterns": [
            r"候选都没认出",
            r"没有 drink_id",
            r"选卡候选未识别",
            r"候选和推荐都没识别出来",
            r"第 \[[\d, ]+\] 张认不出",
        ],
        "why": "识别用的游戏原图（技能卡 / 偶像卡 / 饮料）没装全，选卡、选饮料时一整批都认不出",
        "fix": "去「设置 → 运行环境」点「重装运行环境」重新下载原图（约 125 MB，网络差时开着代理），装好后从开局页续跑这一局",
        "tools": ["doctor"],
    },
    {
        "id": "no_slots",
        "patterns": [r"没有定用游戏里的哪一套编成", r"new 开局要编成号"],
        "why": "开局时没定用游戏里第几号支援卡 / 回忆编成：编成方案里没写编成号，开局也没指定",
        "fix": "去「编成方案」页给方案选好支援卡和回忆存进游戏里的第几号编成（写进游戏），或开局时指定编成号，再开局",
        "tools": ["plan_show"],
    },
    {
        "id": "no_memories",
        "patterns": [
            r"方案没选出回忆",
            r"回忆库存里没有能用的回忆",
        ],
        "why": "编成方案里没选出能用的回忆或支援卡，多半是资料库里还没扫过（或没扫全）回忆 / 支援卡",
        "fix": "先去资料库扫描回忆和支援卡（或「一键全收集」），再到「编成方案」页重新出方案，然后开局",
        "tools": ["info_memories", "info_supports", "plan_show"],
    },
    {
        "id": "memory_filter",
        "patterns": [r"滑了 \d+ 次没找到「[^」]+」那一组", r"设筛选出错"],
        "why": "回忆分组扫描时，游戏里的筛选弹窗没滑到目标分组（DMM 版上扫描时鼠标被动过最常见）",
        "fix": "扫描期间别碰鼠标、游戏窗口别切到前台，再扫一次；还不行就在「设置 → 常规与培育」关掉「回忆分组增量扫描」，改用整表扫描（慢一些但稳）",
        "tools": ["job_frame"],
    },
    {
        "id": "idol_locked",
        "patterns": [r"「次へ」是灰的", r"在这个模式里锁着"],
        "why": "选的偶像卡在这个模式里还没解锁（偶像卡上有锁图标）",
        "fix": "换一张这个模式能用的偶像卡再开局",
        "tools": ["info_idols"],
    },
    {
        "id": "not_home",
        "patterns": [r"游戏不在首页"],
        "why": "开始任务时游戏停在别的页面，程序没能自己退回首页",
        "fix": "在游戏里手动退回首页，再重新开始",
        "tools": ["job_frame"],
    },
    {
        "id": "blank_screen",
        "patterns": [r"读不到游戏画面", r"黑屏", r"空帧", r"一个字都读不到"],
        "why": "截图拿到的是空画面：电脑锁屏、游戏窗口最小化或模拟器卡住",
        "fix": "解锁电脑、把游戏窗口恢复出来（不要最小化），再从开局页续跑",
        "tools": ["doctor"],
    },
    {
        "id": "tap_no_effect",
        "patterns": [r"\d+\s*s 没完成", r"点了没反应", r"点击没生效"],
        "why": "点击没生效：DMM 版运行时鼠标被动过、游戏窗口在前台，或者游戏卡住了",
        "fix": "运行期间别动鼠标，把初星助手放在前台、游戏放后台；游戏卡住就重开游戏，再从开局页续跑",
        "tools": ["job_frame"],
    },
]

_COMPILED = [(e, [re.compile(p) for p in e["patterns"]]) for e in FIXES]


def match(text: str) -> list[dict]:
    """出错原因 / 日志文字 → 命中的条目（按表里的顺序，不含 patterns）。"""
    if not text:
        return []
    out = []
    for e, pats in _COMPILED:
        if any(p.search(text) for p in pats):
            out.append({k: v for k, v in e.items() if k != "patterns"})
    return out
