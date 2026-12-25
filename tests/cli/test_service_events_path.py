"""CodeQL py/path-injection（service.py events）：服务重启前的任务直接读 jobs/<jid>/events.jsonl，jid 来自请求。
原来只用 Path(jid).name 去目录，但「..」的 name 还是「..」，会读到 jobs 目录外（HIRO_HOME/events.jsonl）。"""

import json

from hiro.cli.jobs import jobs_dir
from hiro.cli.service import Manager, _job_file

import pytest


def _write_job(home, jid, events):
    d = jobs_dir(home) / jid
    d.mkdir(parents=True)
    (d / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
    (d / "job.json").write_text(json.dumps({"state": "done"}), encoding="utf-8")


def test_old_job_events_still_readable(hiro_home):
    _write_job(hiro_home, "20261210-153448-5268", [{"seq": 1, "type": "log", "text": "hi"}])
    res = Manager(hiro_home).events("20261210-153448-5268", 0)
    assert res["ok"] and res["data"]["state"] == "done" and res["data"]["events"][0]["text"] == "hi"


@pytest.mark.parametrize("jid", ["..", ".", "../jobs", "a/b", "..\\x", "/etc", "", " x"])
def test_bad_job_ids_never_read_outside_jobs(hiro_home, jid):
    # HIRO_HOME 下面放一份 events.jsonl：原来 jid=".." 会读到它
    hiro_home.mkdir(parents=True, exist_ok=True)
    (hiro_home / "events.jsonl").write_text(
        json.dumps({"seq": 0, "type": "log", "text": "outside"}) + "\n", encoding="utf-8"
    )
    jobs_dir(hiro_home).mkdir(parents=True, exist_ok=True)
    assert _job_file(hiro_home, jid, "events.jsonl") is None
    if jid:
        res = Manager(hiro_home).events(jid, 0)
        assert not res["ok"] and "outside" not in json.dumps(res, ensure_ascii=False)
