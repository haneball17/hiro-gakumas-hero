"""step 事件带培育日程进度：第几步（turn）、一共几步（turns），界面画「第 9 / 13 步」（11-30 界面美化）。"""

from pathlib import Path

from hiro.cli import jobs


def _rec(state: dict | None) -> dict:
    return {
        "seq": 3,
        "observation": {"page": {"name": "ACTION_SELECT"}},
        "decision": {"reason": "上课"},
        "state": state,
    }


def test_turn_and_total_from_produce_state(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(jobs, "_turns", lambda pid: 13 if pid == "produce-001" else None)
    ev = jobs.step_event(_rec({"produce": {"step": 9, "mode": "produce-001"}}), tmp_path)
    assert (ev["turn"], ev["turns"]) == (9, 13)
    assert ev["page"] == "ACTION_SELECT" and ev["text"] == "上课"


def test_no_produce_state_no_progress(tmp_path: Path):
    ev = jobs.step_event(_rec(None), tmp_path)
    assert ev["turn"] is None and ev["turns"] is None


def test_unknown_total_keeps_turn(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(jobs, "_turns", lambda pid: None)
    ev = jobs.step_event(_rec({"produce": {"step": 4, "mode": "produce-999"}}), tmp_path)
    assert (ev["turn"], ev["turns"]) == (4, None)


def test_total_smaller_than_turn_is_dropped(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(jobs, "_turns", lambda pid: 3)
    ev = jobs.step_event(_rec({"produce": {"step": 9, "mode": "produce-001"}}), tmp_path)
    assert ev["turn"] == 9 and ev["turns"] is None


def test_turns_without_master_data_is_none():
    assert jobs._turns("") is None and jobs._turns(None) is None
