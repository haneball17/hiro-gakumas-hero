"""N126（a）：一局培育停了再续打，会拆成好几个任务（jobs.resume_chain 给后面的任务写 trace = <基名>-rN）。
run status 给每个培育任务标出它是哪一局（game = 那一局的 trace 基名）、这一局按顺序有哪几个任务（segments）、
自己是第几段（segment，从 1 数）；界面和对话助手据此把同一局的几段放在一起。"""

from __future__ import annotations

import json

import pytest

pytestmark = pytest.mark.synthetic


def _job(home, jid, kind="hajime", trace=None, state="stopped"):
    d = home / "jobs" / jid
    d.mkdir(parents=True)
    params = {"command": "resume", "trace": trace} if trace else {"command": "new"}
    (d / "job.json").write_text(
        json.dumps({"id": jid, "kind": kind, "params": params, "state": state}), encoding="utf-8"
    )


def _status(home):
    from hiro.cli.service import Manager

    st = Manager(home).status()
    return {r["id"]: r for r in st["recent"]}


def test_resumed_game_lists_its_segments(hiro_home):
    a, b, c = "20261210-100000-aaaa", "20261210-110000-bbbb", "20261210-120000-cccc"
    _job(hiro_home, a)
    _job(hiro_home, b, trace=f"{a}-r1")
    _job(hiro_home, c, trace=f"{a}-r2", state="done")
    _job(hiro_home, "20261211-090000-dddd", kind="hif", state="done")
    _job(hiro_home, "20261211-100000-eeee", kind="memory_scan", state="done")

    recs = _status(hiro_home)
    for i, jid in enumerate((a, b, c), 1):
        assert recs[jid]["game"] == a
        assert recs[jid]["segments"] == [a, b, c]
        assert recs[jid]["segment"] == i
    one = recs["20261211-090000-dddd"]  # 没续打过：自己一段
    assert (one["game"], one["segments"], one["segment"]) == ("20261211-090000-dddd", ["20261211-090000-dddd"], 1)
    assert "game" not in recs["20261211-100000-eeee"]  # 不是培育：不标


def test_first_segment_older_than_recent_window(hiro_home):
    """第一段已经掉出「最近 10 个」：后面那段照样列出整局的所有段。"""
    first = "20261201-080000-0000"
    _job(hiro_home, first)
    for i in range(12):
        _job(hiro_home, f"20261202-{i:02d}0000-f{i:03d}", kind="tower", state="done")
    last = "20261203-090000-ffff"
    _job(hiro_home, last, trace=f"{first}-r1")

    recs = _status(hiro_home)
    assert first not in recs
    assert recs[last]["segments"] == [first, last]
    assert recs[last]["segment"] == 2


def test_manual_trace_name_still_groups(hiro_home):
    """开局时手动给了 --trace（基名不是任务编号）：记录里的几段照样归到一局。"""
    a, b = "20261210-100000-aaaa", "20261210-110000-bbbb"
    _job(hiro_home, a, trace="my-run")
    _job(hiro_home, b, trace="my-run-r1")
    recs = _status(hiro_home)
    assert recs[a]["game"] == recs[b]["game"] == "my-run"
    assert recs[b]["segments"] == [a, b]
