"""任务结果通道（hiro.outcome，12-09 日志重构）。

起因：任务结束原因一直由任务管理从子进程输出的文字里猜（「停下：」前缀、ERROR 日志、traceback 尾行、最后 20 行），
各入口各写各的收尾，兜底降级只写 warning。换个报错 / 阶段 / 模式就报不对（N295 N297 #130 #346 …，12-09 偶像之路整场
uinet 出牌、结果里看不出）。现在子进程把「为什么停 / 哪里降级 / 做成了什么」写进结构化的结果文件，统一入口 main 兜住所有退出路径。"""

import json
import logging

from hiro import outcome
from hiro.devices.base import DeviceUnavailable
from hiro.loop.errors import ResumeBlocked

import pytest


@pytest.fixture
def out(tmp_path, monkeypatch):
    p = tmp_path / "outcome.jsonl"
    monkeypatch.setenv(outcome.ENV, str(p))
    outcome._reset_for_tests()
    yield p
    outcome._reset_for_tests()


def _recs(p):
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.is_file() else []


def test_blocked_is_recorded_with_its_message(out, capsys):
    def run():
        raise ResumeBlocked("本战第 1 步选中的不是 篠澤広")

    assert outcome.main(run) == 3
    o = outcome.read(out)
    assert o.stop is not None and o.stop["kind"] == "blocked" and o.stop["message"] == "本战第 1 步选中的不是 篠澤広"
    assert "停下：本战第 1 步选中的不是 篠澤広" in capsys.readouterr().out  # 日志里照样看得到


def test_crash_names_exception_and_where_without_traceback(out, capsys):
    def run():
        {}["produce_exam_battle_config_id"]

    assert outcome.main(run) == 1
    msg = outcome.read(out).stop["message"]
    assert "KeyError" in msg and "produce_exam_battle_config_id" in msg and "test_outcome.py" in msg
    assert "Traceback" not in msg
    assert "Traceback" in capsys.readouterr().out  # 完整 traceback 进任务日志


def test_device_error_is_its_own_kind(out):
    def run():
        raise DeviceUnavailable("找不到游戏窗口")

    assert outcome.main(run) == 3
    stop = outcome.read(out).stop
    assert stop["kind"] == "device" and "找不到游戏窗口" in stop["message"]


def test_nonzero_exit_without_reason_uses_last_error_log(out):
    def run():
        logging.getLogger("hiro.x").error("连续 3 次没读出编成号")
        logging.getLogger("hiro.x").warning("这条不是原因")
        return 3

    assert outcome.main(run) == 3
    stop = outcome.read(out).stop
    assert stop["kind"] == "exit" and "连续 3 次没读出编成号" in stop["message"] and "3" in stop["message"]


def test_nonzero_exit_without_any_log_still_says_something(out):
    assert outcome.main(lambda: 2) == 2
    stop = outcome.read(out).stop
    assert stop["kind"] == "exit" and stop["message"]


def test_argparse_error_is_reported(out):
    import argparse

    def run():
        ap = argparse.ArgumentParser()
        ap.add_argument("--idol", required=True)
        ap.parse_args([])

    assert outcome.main(run) == 2
    stop = outcome.read(out).stop
    assert stop["kind"] == "usage" and "--idol" in stop["message"]


def test_explicit_stop_is_not_overwritten_by_exit(out):
    def run():
        outcome.stop("游戏不在首页，也没能自己回到首页；回到首页后再扫一次")
        return 1

    assert outcome.main(run) == 1
    o = outcome.read(out)
    assert [s["kind"] for s in o.stops] == ["blocked"]
    assert o.stop["message"].startswith("游戏不在首页")


def test_wrapper_does_not_add_a_second_reason(out):
    """包装进程（account_guard 等）拿到里面任务的退出码原样返回：里面已写过原因，外面不再补一条「没写明原因」。"""

    def inner():
        raise ResumeBlocked("里面的原因")

    def wrapper():
        return outcome.main(inner)

    assert outcome.main(wrapper) == 3
    o = outcome.read(out)
    assert len(o.stops) == 1 and o.stop["message"] == "里面的原因"


def test_success_has_no_stop(out):
    assert outcome.main(lambda: 0) == 0
    assert outcome.main(lambda: None) == 0
    assert outcome.read(out).stop is None


def test_degraded_is_aggregated_and_printed_once(out, capsys):
    for label in ("tower-6", "tower-7", "tower-7"):
        outcome.degraded("出牌搜索", "不知道这一层考什么", fallback="uinet", where=label)
    outcome.degraded("出牌搜索", "画面和引擎局面核不上", fallback="uinet", where="tower-8")
    printed = [x for x in capsys.readouterr().out.splitlines() if "出牌搜索" in x]
    assert len(printed) == 1 and "uinet" in printed[0]  # 同一件事只在日志里提示一次，不刷屏
    [d] = outcome.read(out).degraded
    assert d["what"] == "出牌搜索" and d["fallback"] == "uinet" and d["count"] == 4
    assert d["why"] == {"不知道这一层考什么": 3, "画面和引擎局面核不上": 1}
    assert d["where"] == ["tower-6", "tower-7", "tower-8"]


def test_summary_line_is_readable(out):
    for i in range(9):
        outcome.degraded("出牌搜索", "不知道这一层考什么", fallback="uinet", where=f"tower-{i + 3}")
    outcome.degraded("画面识别", "GIFT 页", fallback="LLM 兜底")
    line = outcome.read(out).degraded_text()
    assert "出牌搜索没用上 9 次，改用 uinet：不知道这一层考什么" in line
    assert "tower-3" in line and "画面识别没用上 1 次，改用 LLM 兜底" in line


def test_result_is_recorded(out, capsys):
    outcome.result("扫了 146 张支援卡")
    assert outcome.read(out).result == "扫了 146 张支援卡"
    assert "结果：扫了 146 张支援卡" in capsys.readouterr().out


def test_without_env_only_prints(tmp_path, monkeypatch, capsys):
    """不是任务管理开的进程（命令行直接跑）：没有结果文件，照样打印、不出错。"""
    monkeypatch.delenv(outcome.ENV, raising=False)
    outcome._reset_for_tests()
    outcome.stop("x")
    outcome.degraded("出牌搜索", "y", fallback="uinet")
    assert outcome.main(lambda: 3) == 3
    assert "停下：x" in capsys.readouterr().out
    assert not list(tmp_path.iterdir())


def test_unwritable_file_does_not_break_the_task(tmp_path, monkeypatch):
    monkeypatch.setenv(outcome.ENV, str(tmp_path))  # 是个目录：写不进去
    outcome._reset_for_tests()
    outcome.degraded("出牌搜索", "y", fallback="uinet")
    assert outcome.main(lambda: 0) == 0


def test_read_tolerates_half_written_and_garbage_lines(tmp_path):
    p = tmp_path / "o.jsonl"
    p.write_text('{"type": "stop", "kind": "blocked", "message": "a"}\nnot json\n{"type": "res', encoding="utf-8")
    assert outcome.read(p).stop["message"] == "a"
    assert outcome.read(tmp_path / "missing.jsonl").stop is None


def test_handled_child_stop_is_not_the_reason(out):
    """包装进程容忍了子步骤的停下、接着往下跑（补扫回忆没做完照样开局）：之后真正的结束原因不能是那条旧的。"""

    def child():
        raise ResumeBlocked("补扫回忆时选择页关了")

    def wrapper():
        assert outcome.main(child) == 3
        outcome.handled()
        return 1  # 后面开局的任务被直接杀掉了，没留原因

    assert outcome.main(wrapper) == 1
    o = outcome.read(out)
    assert o.stop is not None and o.stop["kind"] == "exit"  # 不是「补扫回忆时选择页关了」


def test_handled_then_success_has_no_stop(out):
    def child():
        raise ResumeBlocked("x")

    def wrapper():
        outcome.main(child)
        outcome.handled()
        return 0

    assert outcome.main(wrapper) == 0
    assert outcome.read(out).stop is None


def test_stop_since_reads_the_child_step_reason(out):
    def step():
        raise ResumeBlocked("支援卡列表翻页对不上")

    off = outcome.mark()
    outcome.main(step)
    assert outcome.stop_since(off) == "支援卡列表翻页对不上"
    outcome.handled()
    assert outcome.stop_since(outcome.mark()) is None


def test_degraded_logs_every_time_with_details(out, caplog):
    """审查 #2：显眼的「⚠」只打第一次，但每一次都进日志（带出处和完整原因），排查时查得到第几层 / 哪一场、异常说明。"""
    with caplog.at_level(logging.INFO, logger="hiro.outcome"):
        outcome.degraded("出牌搜索", "KeyError: 'x'", fallback="uinet", where="tower-6")
        outcome.degraded("出牌搜索", "HTTP 401", fallback="uinet", where="tower-7")
    assert "tower-6" in caplog.text and "tower-7" in caplog.text and "HTTP 401" in caplog.text


def test_summary_printed_at_end_without_result_file(monkeypatch, capsys):
    """审查 #4：命令行 / play.ps1 直接跑没有结果文件时，结束时也把没用上的功能汇总打一行（N196 原来的「任务结束再列一遍」）。"""
    monkeypatch.delenv(outcome.ENV, raising=False)
    outcome._reset_for_tests()

    def run():
        for layer in (6, 7):
            outcome.degraded("出牌搜索", "开局失败", fallback="uinet", where=f"tower-{layer}")

    assert outcome.main(run) == 0
    tail = capsys.readouterr().out.strip().splitlines()[-1]
    assert tail.startswith("没用上的：") and "tower-6" in tail and "tower-7" in tail


def test_sys_exit_text_is_the_reason(out):
    """审查 #5：sys.exit("说明") 的说明就是原因，不是「没写明原因」。"""

    def run():
        raise SystemExit("没有方案文件 conf/x.json")

    assert outcome.main(run) == 1
    assert outcome.read(out).stop["message"] == "没有方案文件 conf/x.json"


def test_text_matches_ui_and_counts_all_places(out):
    """审查 #7：日志里的汇总和界面一样写「X没用上 N 次，改用 Y：原因（出处）」；出处只存前 WHERE_MAX 个，但记下一共几处。"""
    for i in range(outcome.WHERE_MAX + 5):
        outcome.degraded("出牌搜索", "开局失败", fallback="uinet", where=f"tower-{i}")
    o = outcome.read(out)
    [d] = o.degraded
    assert len(d["where"]) == outcome.WHERE_MAX and d["where_n"] == outcome.WHERE_MAX + 5
    assert o.degraded_text().startswith("出牌搜索没用上 25 次，改用 uinet：开局失败（tower-0、")
    assert "等 25 处" in o.degraded_text()


def test_degraded_why_is_one_short_line_and_kinds_are_capped(out, capsys):
    """复审：why 里带换行（异常文字）会被拆成几条日志；每步都不一样的 why（手牌对不上：引擎 […] / 画面 […]）让结果和界面
    无限变长、只看到一堆「（1 次）」。why 压成一行并截短；种类太多时只留次数最多的几种，其余并成「其他 N 种原因」。"""
    outcome.degraded("出牌搜索", "第一行\n第二行", fallback="uinet")
    outcome.degraded("出牌搜索", "长" * 500, fallback="uinet")
    assert "第一行 第二行" in capsys.readouterr().out
    for i in range(30):
        outcome.degraded("出牌搜索", f"手牌对不上 #{i}", fallback="uinet")
    outcome.degraded("出牌搜索", "手牌对不上 #0", fallback="uinet")
    whys = [r["why"] for r in _recs(out)]
    assert whys[0] == "第一行 第二行" and len(whys[1]) <= outcome.WHY_MAX
    (d,) = outcome.read(out).degraded
    assert d["count"] == 33 and sum(d["why"].values()) == 33
    assert len(d["why"]) <= outcome.WHY_KINDS and d["why"]["手牌对不上 #0"] == 2
    assert any(k.startswith("其他") and k.endswith("种原因") for k in d["why"])
    # 「其他 N 种原因」次数最多也排最后，不挤掉真正的原因（复审 2 #2）
    assert outcome.read(out).degraded_text().startswith("出牌搜索没用上 33 次，改用 uinet：手牌对不上 #0（2 次）")


def test_print_failure_falls_back_to_log(tmp_path, monkeypatch, caplog):
    """复审 #8：命令行直接跑（没有结果文件）、控制台编码不了中文（cp1252）时 print 会失败；原因不能哪里都没有，改写进日志。"""
    import builtins

    monkeypatch.delenv(outcome.ENV, raising=False)
    outcome._reset_for_tests()

    def bad_print(*a, **k):
        raise UnicodeEncodeError("charmap", "停", 0, 1, "character maps to <undefined>")

    monkeypatch.setattr(builtins, "print", bad_print)
    caplog.set_level(logging.WARNING, logger="hiro.outcome")
    outcome.stop("本战第 1 步选中的不是 篠澤広")
    assert any("本战第 1 步选中的不是 篠澤広" in r.getMessage() for r in caplog.records)
