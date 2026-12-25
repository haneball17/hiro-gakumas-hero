"""写编成（tools/write_formation.py）写完、回读核对通过后，在方案上记 written[模式]：开局检查据此放行（2026-11-26）。
只看差异（--dry-run）时两样都不用改 = 游戏里已经是这套编成，也记上。设备和菜单操作用替身。"""

import importlib.util
import json
import sys
from pathlib import Path

from hiro.tool_device import open_tool_device

import pytest

pytestmark = [pytest.mark.synthetic, pytest.mark.play_free]
ROOT = Path(__file__).resolve().parents[1]


def _tool():
    spec = importlib.util.spec_from_file_location("write_formation_tool", ROOT / "tools/write_formation.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def setup(tmp_path, monkeypatch):
    import hiro.produce.formation_menu as fm
    import hiro.tool_device as td

    plan = {"version": 2, "family": "hajime", "idol": {"idol_card_id": "i_card-fktn-3-000"},
            "support": {"set": 16}, "memory": {"set": 9}}  # fmt: skip
    cur = tmp_path / "formation-plan.json"
    cur.write_text(json.dumps(plan), encoding="utf-8")
    per = tmp_path / "plans" / "hajime" / "i_card-fktn-3-000.json"
    per.parent.mkdir(parents=True)
    per.write_text(json.dumps(plan), encoding="utf-8")
    monkeypatch.setenv("HIRO_FORMATION_PLAN", str(cur))
    monkeypatch.setattr(
        td, "open_tool_device", lambda **_kw: type("D", (), {"screenshot": None, "tap": None, "swipe": None})()
    )
    result = {}
    monkeypatch.setattr(fm, "run", lambda *a, **k: result["out"])
    return cur, per, result


def _run(argv, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["write_formation.py", *argv])
    return _tool().main()


def test_write_marks_plan_written(setup, monkeypatch):
    cur, per, result = setup
    result["out"] = {"support": ["第 1 格"], "memory": []}
    assert _run(["--mode", "hajime"], monkeypatch) == 0
    for p in (cur, per):
        w = json.loads(p.read_text(encoding="utf-8"))["written"]["hajime"]
        assert sorted(w["what"]) == ["memory", "support"] and w["support_set"] == 16


def test_dry_run_marks_only_when_nothing_to_change(setup, monkeypatch):
    cur, _per, result = setup
    result["out"] = {"support": ["第 1 格"], "memory": []}
    assert _run(["--mode", "hajime", "--dry-run"], monkeypatch) == 0
    assert "written" not in json.loads(cur.read_text(encoding="utf-8"))
    result["out"] = {"support": [], "memory": []}
    assert _run(["--mode", "hajime", "--dry-run"], monkeypatch) == 0
    assert "hajime" in json.loads(cur.read_text(encoding="utf-8"))["written"]


def test_slot_recorded_before_write_even_if_write_fails(setup, monkeypatch):
    """N63（G1 第 5 轮 11-27）：写到一半停下（回读不对、识别失败等）也已经记下这个号是初星助手写的，重试时能接着覆盖。"""
    import hiro.produce.formation_menu as fm
    from hiro.brain import formation_plan as fp
    from hiro.produce.formation_writer import FormationWriteError

    cur, _per, _result = setup

    def run(*a, on_write=None, **k):
        on_write("memory", 9)
        raise FormationWriteError("认不出排序方向")

    monkeypatch.setattr(fm, "run", run)
    assert _run(["--mode", "hajime", "--what", "memory"], monkeypatch) == 3
    assert fp.recorded_slots(cur.parent, "hajime", "memory") == [9]
    assert "written" not in json.loads(cur.read_text(encoding="utf-8"))  # 没写完不算 written


def test_on_write_undo_only_removes_new_records(setup, monkeypatch):
    """#191 review：撤销只撤这次新记的号；本来就记着的号（以前写过）不撤。"""
    import hiro.produce.formation_menu as fm
    from hiro.brain import formation_plan as fp

    cur, _per, _result = setup
    fp.record_slots(cur.parent, "hajime", {"support": 16})
    undos = {}

    def run(*a, on_write=None, **k):
        undos["support"] = on_write("support", 16)
        undos["memory"] = on_write("memory", 9)
        return {"support": [], "memory": []}

    monkeypatch.setattr(fm, "run", run)
    assert _run(["--mode", "hajime"], monkeypatch) == 0
    assert undos["support"] is None and callable(undos["memory"])
    undos["memory"]()
    assert fp.recorded_slots(cur.parent, "hajime", "memory") == []
    assert fp.recorded_slots(cur.parent, "hajime", "support") == [16]


def test_write_formation_does_not_mark_if_plan_changed_mid_run(setup, monkeypatch, capsys):
    import hiro.produce.formation_menu as fm

    cur, _per, _result = setup

    def run(*a, **k):
        new_plan = json.loads(cur.read_text(encoding="utf-8"))
        new_plan["created"] = "2026-11-30 12:00:00"
        cur.write_text(json.dumps(new_plan), encoding="utf-8")
        return {"support": ["第 1 格"], "memory": []}

    monkeypatch.setattr(fm, "run", run)
    assert _run(["--mode", "hajime"], monkeypatch) == 0
    assert "written" not in json.loads(cur.read_text(encoding="utf-8"))
    assert "写编成期间方案已更新" in capsys.readouterr().out


@pytest.mark.parametrize("takeover", [False, True])
def test_startup_writer_waits_before_its_next_device_input(setup, monkeypatch, takeover):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    import hiro.produce.formation_menu as fm
    import hiro.tool_device as td
    from hiro.cli.jobs import KINDS, Job
    from hiro.cli.service import Manager
    from hiro.loop import pause_flag
    from hiro.runtime import guard
    from hiro.runtime.frame import Frame

    import numpy as np

    mgr = Manager(setup[0].parent)
    job = mgr.current = Job(mgr.home, KINDS["hajime"], {})
    mgr.jobs[job.id] = job
    flag = job.flag
    ready = flag.with_suffix(".flag.ready")
    for key, value in (("FLAG", flag), ("ENABLED", True), ("POLL", 0.01), ("_state", {"since": None, "total": 0.0})):
        monkeypatch.setattr(pause_flag, key, value)
    first_tap, finish_first_tap, checkpoint = (threading.Event() for _ in range(3))
    touch = type(flag).touch
    calls = []

    def signal_ready(path, *a, **kw):
        touch(path, *a, **kw)
        if path == ready:
            checkpoint.set()

    class DMM:
        name = "dmm"

        def connect(self):
            pass

        def screenshot(self):
            return np.zeros((4, 4, 3), dtype=np.uint8)

        def tap(self, x, y):
            calls.append(("tap", x, y))
            first_tap.set()
            assert finish_first_tap.wait(3)

        def type_text(self, text):
            calls.append(("type_text", text))

        def swipe(self, *args, **kw):
            calls.append(("swipe",))

    def run(dev, *_a, **_kw):
        dev.click(2, 2)
        dev.type_text("Hiro")
        dev.swipe(1, 1, 2, 2)
        return {"support": []}

    monkeypatch.setattr(type(flag), "touch", signal_ready)
    monkeypatch.setattr(td, "open_tool_device", open_tool_device)
    monkeypatch.setattr(td, "open_device", lambda _: DMM())
    monkeypatch.setattr(Frame, "has_dialog", False)
    monkeypatch.setattr(guard, "word_at", lambda *_: None)
    monkeypatch.setattr(fm, "run", run)
    action = "takeover" if takeover else "pause"
    with ThreadPoolExecutor(1) as worker:
        result = worker.submit(_run, ["--mode", "hajime", "--what", "support"], monkeypatch)
        try:
            assert first_tap.wait(3)
            requested = mgr.control(action, job.id)["data"]["job"]
            assert not requested["pause_ready"]
            assert not mgr.status()["current"]["pause_ready"]
            assert calls == [("tap", 2, 2)]
            finish_first_tap.set()
            assert checkpoint.wait(3)
            assert mgr.events(job.id, 0)["data"]["pause_ready"]
            assert calls == [("tap", 2, 2)]
        finally:
            finish_first_tap.set()
            mgr.control("resume", job.id)
        assert result.result(timeout=3) == (3 if takeover else 0)
    assert not ready.exists() and not job.pause_ready()
    assert calls == ([("tap", 2, 2)] if takeover else [("tap", 2, 2), ("type_text", "Hiro"), ("swipe",)])


def test_stop_saves_a_frame_before_pointing_to_the_calib_dir(setup, monkeypatch, tmp_path, capsys):
    """N292（12-09 Windows 第 61 张）：停下时日志写「截图在 …\\calib\\…-编成菜单」，但那条报错路径没存过帧，目录根本不存在。
    现在停下先把当前画面存一帧再报路径；存不了（截图都失败）就不写路径。"""
    import hiro.produce.formation_menu as fm
    import hiro.tool_device as td
    from hiro.produce.formation_writer import FormationWriteError

    import numpy as np

    monkeypatch.setenv("HIRO_CALIB_DIR", str(tmp_path / "calib"))
    frame = np.full((1280, 720, 3), 90, np.uint8)
    monkeypatch.setattr(
        td,
        "open_tool_device",
        lambda **_kw: type("D", (), {"screenshot": staticmethod(lambda: frame), "tap": None, "swipe": None})(),
    )

    def run(*a, **k):
        raise FormationWriteError("支援卡选择列表中途消失")

    monkeypatch.setattr(fm, "run", run)
    assert _run(["--mode", "hajime"], monkeypatch) == 3
    err = capsys.readouterr().out
    folders = list((tmp_path / "calib").glob("*-编成菜单"))
    assert folders and list(folders[0].glob("*.jpg"))  # 存了停下那一帧
    assert str(folders[0]) in err


def test_stop_without_any_frame_does_not_claim_a_path(setup, monkeypatch, tmp_path, capsys):
    import hiro.produce.formation_menu as fm
    import hiro.tool_device as td
    from hiro.produce.formation_writer import FormationWriteError

    monkeypatch.setenv("HIRO_CALIB_DIR", str(tmp_path / "calib"))

    def boom():
        raise RuntimeError("截图失败")

    monkeypatch.setattr(
        td,
        "open_tool_device",
        lambda **_kw: type("D", (), {"screenshot": staticmethod(boom), "tap": None, "swipe": None})(),
    )

    def run(*a, **k):
        raise FormationWriteError("支援卡选择列表中途消失")

    monkeypatch.setattr(fm, "run", run)
    assert _run(["--mode", "hajime"], monkeypatch) == 3
    err = capsys.readouterr().out
    assert "截图在" not in err and "支援卡选择列表中途消失" in err
