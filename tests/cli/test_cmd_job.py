"""hiro job list / show / frame：通用助手查任务状态的只读工具（设计 2026-12-04「查询工具」）。直接读 HIRO_HOME/jobs，服务没开也能用。"""

import json

import cv2
import numpy as np
import pytest

pytestmark = pytest.mark.synthetic  # 截图都是测试里现画的，不读 tests/fixtures


def _job(home, jid, *, kind="nia", state="failed", reason="", started=1.0, events=(), frames=(), live=()):
    d = home / "jobs" / jid
    (d / "frames").mkdir(parents=True)
    (d / "job.json").write_text(
        json.dumps(
            {
                "id": jid,
                "kind": kind,
                "state": state,
                "reason": reason,
                "summary": f"{kind} 任务",
                "started_at": started,
                "ended_at": started + 60,
                "params": {"idol": "i_card-x"},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    with open(d / "events.jsonl", "w", encoding="utf-8") as f:
        for i, (typ, text) in enumerate(events, 1):
            f.write(json.dumps({"seq": i, "t": started + i, "type": typ, "text": text}, ensure_ascii=False) + "\n")
    for name, w, h in frames:
        cv2.imwrite(str(d / "frames" / name), np.full((h, w, 3), 128, np.uint8))
    if live:
        (d / "live").mkdir()
        for name, w, h in live:
            cv2.imwrite(str(d / "live" / name), np.full((h, w, 3), 64, np.uint8))
    return d


def test_job_list_newest_first(run_cli, hiro_home):
    _job(hiro_home, "20261203-215700-70a8", started=100, reason="SELECT_DRINK：饮料候选都没认出")
    _job(hiro_home, "20261203-220023-1bfa", started=200, state="done")
    code, env = run_cli("job", "list")
    assert code == 0
    jobs = env["data"]["jobs"]
    assert [j["id"] for j in jobs] == ["20261203-220023-1bfa", "20261203-215700-70a8"]
    assert jobs[1]["state"] == "failed" and "饮料" in jobs[1]["reason"]


def test_job_show_has_reason_and_tail(run_cli, hiro_home):
    ev = [("log", f"第 {i} 行") for i in range(100)] + [("failed", "出错停下：饮料候选都没认出")]
    _job(
        hiro_home,
        "J1",
        reason="饮料候选都没认出",
        events=ev,
        frames=[("00001-a.jpg", 720, 1280), ("00002-SELECT_DRINK.jpg", 720, 1280)],
    )
    code, env = run_cli("job", "show", "J1", "--events", "10")
    assert code == 0
    d = env["data"]
    assert d["reason"] == "饮料候选都没认出" and d["kind"] == "nia"
    assert len(d["events"]) == 10 and d["events"][-1]["type"] == "failed"
    assert d["frames"]["count"] == 2 and d["frames"]["last"] == "00002-SELECT_DRINK.jpg"


def test_job_show_unknown(run_cli):
    code, env = run_cli("job", "show", "nope")
    assert code != 0 and env["ok"] is False


def test_job_frame_last_is_small_jpeg(run_cli, hiro_home):
    _job(hiro_home, "J2", frames=[("00001-a.jpg", 720, 1280), ("00002-b.png", 1440, 2560)])
    code, env = run_cli("job", "frame", "J2")
    assert code == 0
    d = env["data"]
    img = cv2.imread(d["path"])
    assert img is not None and img.shape[1] <= 720 and d["source"].endswith("00002-b.png")
    from pathlib import Path

    assert Path(d["path"]).stat().st_size <= 150_000


def test_job_frame_falls_back_to_live(run_cli, hiro_home):
    _job(hiro_home, "J3", live=[("live-1.jpg", 720, 1280)])
    code, env = run_cli("job", "frame", "J3")
    assert code == 0 and env["data"]["source"].endswith("live-1.jpg")


def test_job_frame_none(run_cli, hiro_home):
    _job(hiro_home, "J4")
    code, env = run_cli("job", "frame", "J4")
    assert code != 0 and "没有" in env["error"]["message"]


def test_job_id_whitelist(run_cli, hiro_home):
    # 终审 M8：Windows 上 "C:x" 这种盘符相对路径会跳出 jobs 目录；任务编号只认字母数字和 - _
    _job(hiro_home, "J5")
    for bad in ("C:x", "..", "J5/..", "a b"):
        code, env = run_cli("job", "show", bad)
        assert code != 0 and env["ok"] is False


def test_job_frame_keeps_only_recent_copies(run_cli, hiro_home):
    # CodeRabbit #373 第三轮：work/agent-frames 只是交给模型的中转，不无限堆积
    import os

    from hiro.cli import cmd_job

    af = hiro_home / "work" / "agent-frames"
    af.mkdir(parents=True)
    for i in range(cmd_job.AGENT_FRAMES_KEEP + 5):
        p = af / f"OLD-{i:03d}.jpg"
        p.write_bytes(b"x")
        os.utime(p, (1000 + i, 1000 + i))
    _job(hiro_home, "J5", frames=[("00001-a.jpg", 720, 1280)])
    code, _ = run_cli("job", "frame", "J5")
    assert code == 0
    left = sorted(p.name for p in af.iterdir())
    assert len(left) == cmd_job.AGENT_FRAMES_KEEP and "J5-00001-a.jpg" in left and "OLD-000.jpg" not in left


def test_job_frame_refused_when_error_shots_off(run_cli, hiro_home):
    # CodeRabbit #375：关了「出错分析附截图」时 job frame 直接拒绝——Claude / Codex 命令行模型也拿不到画面，不只靠提示词
    _job(hiro_home, "J6", frames=[("00001-a.jpg", 720, 1280)])
    (hiro_home / "settings.json").write_text(json.dumps({"error_shots_to_model_off": True}), encoding="utf-8")
    code, env = run_cli("job", "frame", "J6")
    assert code != 0 and env["error"]["code"] == "frames_off"
    assert not (hiro_home / "work" / "agent-frames").exists()
