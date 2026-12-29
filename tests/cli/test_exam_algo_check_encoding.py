"""开局前检查考试出牌算法（cmd_run.exam_algo_problem）：Windows 中文系统上子进程输出按本地码页（GBK）解 UTF-8 会失败。
rc.3 实机（2026-12-08，Windows DMM）：text=True 不指定编码，读输出的线程解码出错、r.stdout 变成 None，
`r.stdout + r.stderr` 抛 TypeError，hiro run start 直接异常、连待确认都不出。"""

from __future__ import annotations

import subprocess

from hiro.bench_bridge import preflight
from hiro.cli import cmd_run, play_prefs


def _use_cold_subprocess(monkeypatch):
    monkeypatch.setattr(play_prefs, "uinet_settings", lambda _: (True, False))
    monkeypatch.setattr(preflight, "is_ready", lambda _: False)


def test_decodes_child_output_as_utf8(monkeypatch):
    _use_cold_subprocess(monkeypatch)
    seen = {}

    def fake_run(argv, **kw):
        seen.update(kw)
        return subprocess.CompletedProcess(argv, 1, stdout="缺主数据：game.db 不在\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    why = cmd_run.exam_algo_problem()
    assert seen.get("encoding") == "utf-8" and seen.get("errors") == "replace"
    assert why and "game.db" in why


def test_missing_output_does_not_crash(monkeypatch):
    """读输出失败（stdout / stderr 为 None）时照样返回一句原因，不抛 TypeError。"""
    _use_cold_subprocess(monkeypatch)
    monkeypatch.setattr(
        subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 1, stdout=None, stderr=None)
    )
    why = cmd_run.exam_algo_problem()
    assert isinstance(why, str) and why
