"""常见失败的固定修复对照表（设计 2026-12-04「出错时自动分析」兜底）：hiro.agent_fixes + hiro job advise。
没配模型、模型调用失败时，出错卡下面给的就是这里查到的建议。用例是 12-03 ～ 12-04 群友和实机真碰到的出错原话。"""

import json

from hiro import agent_fixes


def ids(reason):
    return [m["id"] for m in agent_fixes.match(reason)]


def test_game_images_missing():
    assert (
        ids("SELECT_DRINK：不能跳过，但决策没选饮料（Wait{'why': '饮料候选都没认出'}，来源 fallback）")[0]
        == "game_images"
    )
    assert ids("SELECT_CARD：决策没给出可拿的候选（Wait{'why': '选卡候选未识别'}，来源 fallback）")[0] == "game_images"


def test_no_formation_or_memories():
    # CodeRabbit #375：没定编成号和回忆库存不够是两回事，修法不同
    m = agent_fixes.match("开局没有定用游戏里的哪一套编成：先给方案选好支援卡和回忆的编成号，或开局时指定编成号")
    assert m[0]["id"] == "no_slots" and "编成号" in m[0]["fix"] and "扫描" not in m[0]["fix"]
    assert ids("new 开局要编成号")[0] == "no_slots"
    assert (
        ids("开局编成方案没选出回忆（回忆库存里没有能用的回忆）：先在助手里重新扫一遍回忆（扫完整），再开局")[0]
        == "no_memories"
    )


def test_memory_filter_group():
    assert ids("按片扫描回忆时设筛选出错（滑了 10 次没找到「プラン」那一组）")[0] == "memory_filter"


def test_idol_locked_and_not_home():
    assert ids("第 1 步「次へ」是灰的：「【学园生活】花海咲季」在这个模式里锁着")[0] == "idol_locked"
    assert ids("游戏不在首页，也没能自己退回首页：请先回到首页再试")[0] == "not_home"


def test_collect_all_partial_retries_only_failed_steps():
    # N268（12-07 Windows 第 39 张）：回忆那步失败后 AI 整套一键全收集重跑；对照表要说只补失败的步骤
    m = agent_fixes.match("一键全收集：完成 4 步，失败 1 步（回忆）")
    assert m[0]["id"] == "collect_partial" and "--only memories" in m[0]["fix"] and "不要整套重跑" in m[0]["fix"]


def test_collect_all_account_failed_summary_still_matches():
    # 首页数值没认出账号：汇总行中间带「跳过 …」，原来的 pattern（完成 N 步，失败 N 步 紧挨着）匹配不上（CodeRabbit #431）
    m = agent_fixes.match(
        "一键全收集：完成 0 步，跳过 1 项（没认出账号，偶像卡、支援卡、编成、回忆没做（免得记到别的账号）），失败 1 步（首页数值）"
    )
    assert m and m[0]["id"] == "collect_partial" and "没认出账号" in m[0]["fix"] and "跳过" in m[0]["fix"]


def test_unknown_reason_has_no_match():
    assert agent_fixes.match("something completely new") == []
    assert agent_fixes.match("") == []


def test_every_entry_reads_like_advice():
    for e in agent_fixes.FIXES:
        assert e["id"] and e["why"] and e["fix"] and e["patterns"]


def _job(home, jid, reason, events=()):
    d = home / "jobs" / jid
    d.mkdir(parents=True)
    (d / "job.json").write_text(
        json.dumps({"id": jid, "kind": "nia", "state": "failed", "reason": reason}), encoding="utf-8"
    )
    with open(d / "events.jsonl", "w", encoding="utf-8") as f:
        for i, (typ, text, warn) in enumerate(events, 1):
            f.write(json.dumps({"seq": i, "type": typ, "text": text, "warnings": warn}, ensure_ascii=False) + "\n")


def test_job_advise_uses_reason_and_events(run_cli, hiro_home):
    # 出错原因只写了「需要补逻辑」，真正的线索在事件的 warnings 里
    _job(
        hiro_home,
        "J1",
        "SELECT_DRINK：决策没选饮料，需要补逻辑",
        [("step", "停下等重新识别", ["SELECT_DRINK 候选没有 drink_id"])],
    )
    code, env = run_cli("job", "advise", "J1")
    assert code == 0
    m = env["data"]["matches"]
    assert m and m[0]["id"] == "game_images" and "重装运行环境" in m[0]["fix"]


def test_job_advise_reason_beats_older_event_warnings(run_cli, hiro_home):
    # 出错原因命中 not_home；事件里有个旧 warning 命中表里排在前面的 game_images：不能抢走第一条
    _job(
        hiro_home,
        "J2",
        "游戏不在首页，也没能自己退回首页：请先回到首页再试",
        [("step", "停下等重新识别", ["SELECT_DRINK 候选没有 drink_id"])],
    )
    code, env = run_cli("job", "advise", "J2")
    assert code == 0
    assert [m["id"] for m in env["data"]["matches"]] == ["not_home"]


def test_job_advise_collect_all_partial(run_cli, hiro_home):
    # 任务自己的原因只有「任务出错退出（代码 1）」，哪几步失败写在倒数几条日志里（12-07 第 39 张原话）
    _job(
        hiro_home,
        "J3",
        "任务出错退出（代码 1），看上面的日志",
        [
            ("log", "一键全收集：回忆已入库 831 条（没做完的部分）", []),
            ("log", "一键全收集：第 5 步（回忆）运行出错（退出码 1），已入库的照样保留，接着做下一步", []),
            ("log", "一键全收集：完成 4 步，失败 1 步（回忆）", []),
        ],
    )
    code, env = run_cli("job", "advise", "J3")
    assert code == 0
    assert env["data"]["matches"][0]["id"] == "collect_partial"


def test_job_fixes_lists_table(run_cli):
    code, env = run_cli("job", "fixes")
    assert code == 0 and len(env["data"]["fixes"]) == len(agent_fixes.FIXES)
