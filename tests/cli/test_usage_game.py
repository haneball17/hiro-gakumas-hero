"""N126（c）：一局培育停了再续打会拆成几个任务，模型花费原来按任务各算各的——「本局花费」只有最后那一段，
「最近每局」把一局拆成几行、「平均每局」按段数算。现在：usage job 另给整局合计（game），usage recent 一局一行。"""

import json

from hiro.usage import ledger

import pytest

pytestmark = pytest.mark.synthetic

G1, G2, G3 = "20261210-100000-aaaa", "20261210-110000-bbbb", "20261210-120000-cccc"
SOLO = "20261211-090000-dddd"


def _row(i, job):
    return {"v": 1, "id": f"r{i}", "ts": "2026-12-10T10:00:00.000+08:00", "source": "decision", "job": job,
            "thread": None, "provider": "deepseek", "model": "deepseek-flash", "input": 1000, "output": 100,
            "cache_read": 0, "cache_write": 0, "cost": None, "currency": None, "cost_source": None, "ok": True}  # fmt: skip


def _job(home, jid, trace=None, kind="hajime"):
    d = home / "jobs" / jid
    d.mkdir(parents=True)
    params = {"command": "resume", "trace": trace} if trace else {"command": "new"}
    (d / "job.json").write_text(json.dumps({"id": jid, "kind": kind, "params": params, "state": "stopped",
                                            "summary": "初 · 月村手毬"}), encoding="utf-8")  # fmt: skip


def _seed(home):
    n = 0
    for jid, trace, calls in ((G1, None, 2), (G2, f"{G1}-r1", 1), (G3, f"{G1}-r2", 3), (SOLO, None, 4)):
        _job(home, jid, trace)
        for _ in range(calls):
            ledger.record(_row(n, jid))
            n += 1


def _usage_json(home):
    """局结束时写的 usage.json（服务 _exited_report 调 write_job_usage）。"""
    from hiro.usage import report

    for jid in (G1, G2, G3, SOLO):
        report.write_job_usage(home, jid)


def test_usage_job_adds_whole_game(run_cli, hiro_home):
    _seed(hiro_home)
    _usage_json(hiro_home)
    each = {jid: run_cli("usage", "job", jid)[1]["data"] for jid in (G1, G2, G3)}
    data = each[G2]
    assert data["calls"] == 1  # 这一段自己的照旧
    game = data["game"]
    assert game["segments"] == [G1, G2, G3] and game["segment"] == 2
    assert game["calls"] == 6 and game["cost"]
    assert game["total"] == sum(each[j]["total"] for j in (G1, G2, G3))
    for cur, v in game["cost"].items():
        assert v == pytest.approx(sum(each[j]["cost"].get(cur, 0) for j in (G1, G2, G3)))
    assert "game" not in run_cli("usage", "job", SOLO)[1]["data"]  # 没续打过：不给


def test_usage_recent_one_row_per_game(run_cli, hiro_home):
    _seed(hiro_home)
    _usage_json(hiro_home)
    jobs = run_cli("usage", "recent")[1]["data"]["jobs"]
    assert [j["job"] for j in jobs] == [SOLO, G3]  # 一局一行，用最后一段的编号
    game = jobs[1]
    assert game["segments"] == [G1, G2, G3] and game["calls"] == 6
    assert "segments" not in jobs[0]


def test_usage_recent_limit_counts_games_and_keeps_all_segments(run_cli, hiro_home):
    _seed(hiro_home)
    _usage_json(hiro_home)
    jobs = run_cli("usage", "recent", "--limit", "2")[1]["data"]["jobs"]
    assert [j["job"] for j in jobs] == [SOLO, G3]
    assert jobs[1]["calls"] == 6  # 到了条数也把这一局更早的段加完
