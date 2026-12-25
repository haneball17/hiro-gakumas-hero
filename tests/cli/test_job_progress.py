"""任务实时阶段进度与续跑不重放旧步骤的测试。"""

import json
import sys
import time

from hiro.cli import jobs


def test_progress_arrives_before_new_step_on_reused_trace(tmp_path, monkeypatch):
    monkeypatch.setenv("HIRO_KEEP_AWAKE", "0")
    monkeypatch.setattr(jobs, "dmm_window_rect", lambda: None)
    worker = """
import json
import sys
import time
from pathlib import Path
from hiro.progress import report

trace = Path(sys.argv[1])
report('读取审查日程', page='HIF_EXAM')
until = time.monotonic() + 10
while not trace.with_name('continue').exists():
    if time.monotonic() > until:
        raise TimeoutError('test did not consume progress')
    time.sleep(0.03)
with trace.open('a', encoding='utf-8') as f:
    f.write(json.dumps({'seq': 2, 't': time.time(), 'observation': {'page': {'name': 'HIF_EXAM'}}}) + '\\n')
"""
    trace = tmp_path / "work" / "traces" / "resume" / "steps.jsonl"
    trace.parent.mkdir(parents=True)
    previous = {"seq": 1, "t": time.time() - 120, "observation": {"page": {"name": "SELECT_CARD"}}}
    trace.write_text(json.dumps(previous) + "\n", encoding="utf-8")
    kind = jobs.Kind(
        "selftest", "test", lambda _p, _d: [sys.executable, "-c", worker, str(trace)], lambda _p: "progress test"
    )
    job = jobs.Job(tmp_path, kind, {"trace": "resume"}, llm_env={"HIRO_LLM": "off"})
    job.start()

    try:
        deadline = time.monotonic() + 7
        while job.state == "running" and time.monotonic() < deadline:
            events = job.events()
            if any(e["type"] == "progress" for e in events) and job._tail_pos:
                break
            time.sleep(0.04)
        live = job.events()
        progress = next(e for e in live if e["type"] == "progress")
        assert job.state == "running" and job._tail_pos > 0
        assert progress["text"] == "读取审查日程" and progress["page"] == "HIF_EXAM"
        assert job.started_at <= progress["at"] <= progress["t"]
        assert not any(e["type"] == "step" for e in live)
    finally:
        trace.with_name("continue").touch()

    deadline = time.monotonic() + 7
    while job.state == "running" and time.monotonic() < deadline:
        time.sleep(0.04)
    assert job.state == "done"
    steps = [e for e in job.events(progress["seq"] + 1) if e["type"] == "step"]
    assert [e["step"] for e in steps] == [2]
    assert progress["at"] <= steps[0]["at"] <= steps[0]["t"]
    assert json.loads(trace.read_text(encoding="utf-8").splitlines()[0]) == previous
