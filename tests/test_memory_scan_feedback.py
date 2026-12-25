import json
import logging
from pathlib import Path
from types import SimpleNamespace as NS

from hiro import memory_scan
from hiro.cli.store import Store
from hiro.produce import formation_menu


def test_stale_empty_candidate_tries_next_without_modifying_formation(monkeypatch):
    case = json.loads(
        (Path(__file__).parents[1] / "examples/cases/incremental-stale-empty-formation.json").read_text(
            encoding="utf-8"
        )
    )
    rows = [{"mode": "hif", "kind": "memory", "set": n, "filled": 0} for n in case["saved_empty_sets"]]
    targets, cancels = [], []
    picker = NS(ocr=lambda img: [], cancel=lambda: cancels.append(True) or True)
    monkeypatch.setattr(formation_menu, "tool_device", lambda d: d)

    def open_picker(d, kind, *, use_set, **kw):
        target = use_set("hif")
        targets.append(target)
        return {
            "mode": "hif",
            "set": 20 if len(targets) == 1 else 19,
            "used_mode": target[0],
            "used": target[1],
            "empty": target[1] not in case["occupied"],
        }

    monkeypatch.setattr(formation_menu, "open_picker", open_picker)
    where = memory_scan.open_scan_picker(None, picker, rows, {}, sliced=True)
    assert targets == [("hif", 19), ("hif", 18)] and len(cancels) == 1
    assert where == {"mode": "hif", "set": 20, "used_mode": "hif", "used": case["expected_empty_set"], "empty": True}
    assert all(r["filled"] == 0 for r in rows)


def test_all_stale_candidates_fall_back_to_offset_full_scan(monkeypatch, tmp_path):
    rows = [{"mode": "hif", "kind": "memory", "set": 19, "filled": 0}]
    cancels, targets = [], []
    picker = NS(ocr=lambda img: [], cancel=lambda: cancels.append(True) or True)
    monkeypatch.setattr(formation_menu, "tool_device", lambda d: d)

    def open_picker(d, kind, *, use_set, **kw):
        target = use_set("hif")
        targets.append(target)
        return {
            "mode": "hif",
            "set": 20 if len(targets) == 1 else 19,
            "used_mode": target[0] if target else None,
            "used": target[1] if target else None,
            "empty": False,
        }

    monkeypatch.setattr(formation_menu, "open_picker", open_picker)
    from hiro import outcome

    monkeypatch.setenv(outcome.ENV, str(tmp_path / "outcome.jsonl"))
    outcome._reset_for_tests()
    where = memory_scan.open_scan_picker(None, picker, rows, {}, sliced=True)
    assert targets == [("hif", 19), None] and len(cancels) == 1
    assert where == {"mode": "hif", "set": 20, "used_mode": "hif", "used": 19, "empty": False,
                     "not_empty_why": "快照里的 H.I.F 19 号现场核对有回忆"}  # fmt: skip
    [d] = outcome.read(tmp_path / "outcome.jsonl").degraded  # 改用带偏移全量读取：记成降级，任务结果里看得到
    assert d["fallback"] == "当前编成带偏移全量读取"


def test_existing_full_scan_without_empty_snapshot_keeps_original_entry(monkeypatch):
    monkeypatch.setattr(formation_menu, "tool_device", lambda d: d)
    monkeypatch.setattr(
        formation_menu, "open_picker", lambda *a, **kw: {"mode": "hif", "set": 20, "used": None, "empty": False}
    )
    assert memory_scan.open_scan_picker(None, NS(), [], {}, sliced=True)["set"] == 20
    monkeypatch.setattr(formation_menu, "open_picker", lambda *a, **kw: None)
    assert memory_scan.open_scan_picker(None, NS(), [], {}, sliced=False) is None


def test_offset_baseline_explains_why_incremental_cannot_reuse_it(tmp_path, caplog):
    st = Store(tmp_path / "data.db")
    st.save_slice("sense:hif", [{"card": {"card_id": "x"}}], mode="full", complete=True, context={"empty": False})
    with caplog.at_level(logging.INFO):
        assert memory_scan.known_for_slice(st, "sense:hif", empty=True) is None
    assert "旧基线从非空编成读取，含属性偏移" in caplog.text and "本次全量读取" in caplog.text
