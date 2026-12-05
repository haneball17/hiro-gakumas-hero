"""N150（12-02 Mac 探索第 16 张）：任务出错停机后说「继续当前培育」，助手调 `hiro run resume`（只管暂停 / 接手中的任务），
拿到「现在没有在跑的任务」，就回「要接着打得重新开局」——游戏里培育还在，重新开局会碰「破棄」。
上一局没打完时，`run resume` 的报错提示改成开续打任务（hiro run start <种类> --command resume）。"""

import json

from hiro.cli.service import Manager

import pytest


def _rec(home, jid, kind, state, params=None):
    d = home / "jobs" / jid
    d.mkdir(parents=True)
    summary = "「初」 REGULAR · 【每天、都有新发现！】仓本千奈\n开局前：写入支援卡编成 18 号"
    (d / "job.json").write_text(
        json.dumps({"id": jid, "kind": kind, "state": state, "summary": summary, "params": params or {}}),
        encoding="utf-8",
    )


@pytest.mark.parametrize("state", ["failed", "stopped", "lost"])
def test_resume_without_live_job_points_to_resume_task(hiro_home, state):
    _rec(hiro_home, "20261202-033441-b679", "hajime", state)
    err = Manager(hiro_home).control("resume", None)["error"]
    assert err["code"] == "no_job"
    assert "hiro run start hajime --command resume" in err["hint"]
    assert "破棄" in err["hint"] and "仓本千奈" in err["hint"] and "开局前" not in err["hint"]


def test_finished_or_other_kind_keeps_plain_hint(hiro_home):
    _rec(hiro_home, "20261202-010000-aaaa", "hajime", "done")
    assert "--command resume" not in Manager(hiro_home).control("resume", None)["error"]["hint"]
    _rec(hiro_home, "20261202-020000-bbbb", "daily", "failed")  # 更新的一个是日常：不提续打
    assert "--command resume" not in Manager(hiro_home).control("resume", None)["error"]["hint"]


def test_pause_without_live_job_unchanged(hiro_home):
    _rec(hiro_home, "20261202-033441-b679", "hajime", "failed")
    assert "--command resume" not in Manager(hiro_home).control("pause", None)["error"]["hint"]


def test_hif_main_hint_keeps_mode(hiro_home):
    """H.I.F 本战停了：提示的命令要带上 --mode main，不然续打按选拔跑（CodeRabbit #303）。"""
    _rec(hiro_home, "20261202-040000-cccc", "hif", "failed", {"command": "new", "mode": "main"})
    assert (
        "hiro run start hif --command resume --mode main" in Manager(hiro_home).control("resume", None)["error"]["hint"]
    )
