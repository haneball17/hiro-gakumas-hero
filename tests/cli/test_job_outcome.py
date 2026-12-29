"""任务管理按结果文件（hiro.outcome）报告结束原因和降级（12-09 日志重构）。

原来 failed 原因从子进程输出的文字里猜（最后一条「停下：」/ ERROR / traceback 尾行），完成时只写「完成」：
12-09 偶像之路整场出牌退回 uinet，任务结果一个字都没有；N297 这类没按约定打字的退出只剩「无详细原因」。"""

import json
import sys
import time

from hiro.cli import jobs


def _run(tmp_path, script):
    kind = jobs.Kind("t", "测试", lambda p, d: [sys.executable, "-c", script], lambda p: "测试任务")
    home = tmp_path / "home"
    home.mkdir()
    j = jobs.Job(home, kind, {})
    j.start()
    deadline = time.time() + 30
    while j.state in ("starting", "running") and time.time() < deadline:
        time.sleep(0.05)
    return j


def _texts(j, kind):
    return [e.get("text") or "" for e in j.events() if e.get("type") == kind]


HEAD = "from hiro import outcome\n"


def test_degraded_is_listed_apart_from_the_result(tmp_path):
    """降级单独列（任务的 degraded、一条日志），不拼进结果：界面上结果按「；」一项一个勾，拼进去会给降级也打勾。"""
    j = _run(
        tmp_path,
        HEAD
        + """
def run():
    for i in range(3):
        outcome.degraded("出牌搜索", "不知道这一层考什么", fallback="uinet", where=f"tower-{i + 6}")
    return 0
raise SystemExit(outcome.main(run))
""",
    )
    assert j.state == "done"
    assert _texts(j, "done") == ["完成"]
    assert any("出牌搜索没用上 3 次，改用 uinet" in t and "不知道这一层考什么" in t for t in _texts(j, "log"))
    saved = json.loads((j.dir / "job.json").read_text(encoding="utf-8"))
    [d] = saved["degraded"]
    assert d["what"] == "出牌搜索" and d["fallback"] == "uinet" and d["count"] == 3
    assert d["why"] == {"不知道这一层考什么": 3} and d["where"] == ["tower-6", "tower-7", "tower-8"]


def test_failed_reason_comes_from_outcome(tmp_path):
    j = _run(
        tmp_path,
        HEAD
        + """
import logging
logging.basicConfig(level=logging.INFO)
from hiro.loop.errors import ResumeBlocked
def run():
    outcome.degraded("出牌搜索", "不知道这一层考什么", fallback="uinet", where="tower-11")
    outcome.result("爬到第 10 层")
    raise ResumeBlocked("偶像之路第 11 层 3 次都没过关")
code = outcome.main(run)
logging.getLogger("hiro.after").error("收尾时别的错误日志")  # 原来会被当成原因
raise SystemExit(code)
""",
    )
    assert j.state == "failed"
    assert j.reason.startswith("偶像之路第 11 层 3 次都没过关")
    assert "爬到第 10 层" in j.reason and "没用上" not in j.reason
    assert "收尾时别的错误日志" not in j.reason
    assert [d["what"] for d in j.describe()["degraded"]] == ["出牌搜索"]


def test_crash_reason_is_one_line_with_location(tmp_path):
    j = _run(
        tmp_path,
        HEAD
        + """
def run():
    {}["produce_exam_battle_config_id"]
raise SystemExit(outcome.main(run))
""",
    )
    assert j.state == "failed"
    assert "KeyError" in j.reason and "produce_exam_battle_config_id" in j.reason and "run" in j.reason


def test_crash_reason_goes_through_plain_text_rules(tmp_path):
    """入口没接住的异常也要过白话规则（复审：磁盘满 N147 原来认得出、写成「磁盘满了…」，改走结果文件后成了英文异常 + 代码位置）。"""
    j = _run(
        tmp_path,
        HEAD
        + """
def run():
    raise OSError(28, "No space left on device")
raise SystemExit(outcome.main(run))
""",
    )
    assert j.state == "failed"
    assert j.reason.startswith("磁盘满了") and "位置" not in j.reason


def test_unknown_crash_keeps_crash_wording(tmp_path):
    """复审 2 #1：白话规则认不出的异常（没说明的 StopIteration、名字不以 Error 结尾的 CatalogUnavailable…）不能把原样的
    英文当白话用，照旧写「程序出错停下了（异常名）」和位置。"""
    j = _run(
        tmp_path,
        HEAD
        + """
def run():
    raise StopIteration()
raise SystemExit(outcome.main(run))
""",
    )
    assert j.state == "failed"
    assert j.reason.startswith("程序出错停下了") and "StopIteration" in j.reason


def test_exit_without_reason_names_code_and_last_error(tmp_path):
    """入口返回非 0 又没写原因：原因写最后一条错误日志和退出码（复审 #3：用项目的日志格式，日志里认得出 ERROR 时也带退出码）。"""
    j = _run(
        tmp_path,
        HEAD
        + """
import logging
logging.basicConfig(level=logging.INFO, format="[%(asctime)s] [%(levelname)s] [%(name)s] %(message)s")
def run():
    logging.getLogger("hiro.x").error("读不到体力")
    logging.getLogger("hiro.x").info("收尾")
    return 3
raise SystemExit(outcome.main(run))
""",
    )
    assert j.state == "failed" and "代码 3" in j.reason and "读不到体力" in j.reason


def test_no_outcome_file_falls_back_to_log(tmp_path):
    j = _run(tmp_path, "import sys\nprint('停下：只有日志', flush=True)\nsys.exit(3)\n")
    assert j.state == "failed" and j.reason.startswith("只有日志")


def test_killed_without_any_reason(tmp_path):
    j = _run(tmp_path, "import os\nos._exit(5)\n")
    assert j.state == "failed"
    assert any("代码 5" in t for t in _texts(j, "failed"))


def test_wrapper_does_not_hide_child_crash_without_record(tmp_path):
    """审查 #1（Windows：account_guard / prepare_start 用 subprocess.call 起里面的任务）：里面的进程没走到 outcome.main 就死了
    （导入失败、原生扩展崩溃、被杀），包装进程只能写「没写明原因」——不能盖掉日志里里面进程的 traceback。"""
    j = _run(
        tmp_path,
        HEAD
        + """
import subprocess, sys
def run():
    return subprocess.call([sys.executable, "-c", "import no_such_module_xyz"])
raise SystemExit(outcome.main(run))
""",
    )
    assert j.state == "failed" and "no_such_module_xyz" in (j.reason or ""), j.reason


def test_wrapper_child_crash_beats_older_recovered_error(tmp_path):
    """复审 #2：结果文件只有「没写明原因」时，日志里早先一条旧 ERROR（已退回兜底、任务接着跑）不能压过最后崩掉的 traceback。"""
    j = _run(
        tmp_path,
        HEAD
        + """
import logging, subprocess, sys
logging.basicConfig(level=logging.INFO, format="[%(asctime)s] [%(levelname)s] [%(name)s] %(message)s")
def run():
    logging.getLogger("hiro.brain.llm").error("Claude 用量上限：已等待 60 分钟仍未恢复，本步退回规则兜底")
    return subprocess.call([sys.executable, "-c", "import no_such_module_xyz"])
raise SystemExit(outcome.main(run))
""",
    )
    assert j.state == "failed" and "no_such_module_xyz" in (j.reason or ""), j.reason
