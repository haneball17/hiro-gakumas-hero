"""RC1 任务回放。只在子进程、设备、OCR 和线程调度边界替换外部输入。"""

from __future__ import annotations

import json
import subprocess
import threading
from types import SimpleNamespace

from hiro.brain.state import ExamMemory
from hiro.cli import jobs, report, service
from hiro.contracts import Action, TraceWriter
from hiro.defaults import exam_state
from hiro.defaults.advisor import RuleLLMAdvisor
from hiro.loop import replay
from hiro.loop.session import Session
from hiro.runtime import play
from hiro.runtime.guard import DangerBlocked
from hiro.vision import localify_dict, ocr, pages

import numpy as np
import pytest

pytestmark = [pytest.mark.synthetic, pytest.mark.play_free]


def _r2(session, image, monkeypatch):
    def read_screen(img, *, skip_fields):
        return {
            "remaining_turns": None if "remaining_turns" in skip_fields else 11,
            "hp": None if "hp" in skip_fields else 30,
            "my_score": None if "score" in skip_fields else 16800,
            "hand": [],
            "drinks": [],
            "genki": 20,
        }

    def snapshot(point):
        return {
            "snapshotSeq": point,
            "modalOpen": False,
            "examState": {
                "available": True,
                "sourceKind": "runtime_model",
                "examInstanceId": "rc1",
                "stateSeq": 10,
                "remainingTurns": 12,
                "hp": 44,
                "score": 15200,
                "stable": True,
                "occluded": False,
                "actionReflected": True,
            },
        }

    monkeypatch.setattr(exam_state, "read_screen", read_screen)
    session.observe(scene="HIF_EXAM", img=image, fields={"exam_label": "r2"}, ready=True)
    src = exam_state.ScreenExamStateSource()
    src.begin(
        {
            "exam": "r2",
            "session": session,
            "direct_provider": snapshot,
            "session_key": "pid=4242|start=1|dir=c:/offline",
            "dual_compare": False,
        }
    )
    memory = ExamMemory(exam="r2")
    advisor = RuleLLMAdvisor()
    for origin, expected in [("direct", (12, 44, 15200)), ("vision", (11, 30, 16800))]:
        frame = SimpleNamespace(img=image, cards=[], drinks=[], remaining=11, hp=30, genki=20, raw=None)
        state, why = src.read(frame, memory)
        assert state is not None, why
        assert (state.remaining_turns, state.hp, state.score) == expected
        assert src.last_r2_resolution.source == origin
        if origin == "vision":
            assert src.last_r2_resolution.fallback_reason == "stale_snapshot_after_action"
        step = session.record(decision=advisor.decide(state, memory, None, [Action.skip()]))
        for field in ("remaining_turns", "hp", "score"):
            assert step.observation.field_meta[field].method == f"r2_{origin}"
        src.executed("skip", None)


def test_chinese_service_to_r2_and_resume(tmp_path, monkeypatch):
    root = tmp_path / "hosted"
    data = root / "GakuLoader/PluginData/gakumas.localify"
    dictionary = data / "base/genericTrans/default.json"
    dictionary.parent.mkdir(parents=True)
    dictionary.write_text(json.dumps({"現在順位": "离线榜单"}), encoding="utf-8")
    (data / "resource-index.json").write_text(
        json.dumps({"schemaVersion": 1, "textPacks": [{"path": "base", "version": "1"}]})
    )
    config = {
        "HIRO_DEVICE": "dmm",
        "HIRO_DMM_BACKEND": "gaku-autotools",
        "HIRO_DMM_LOCALE": "zh-CN",
        "HIRO_LOCALIFY_ROOT": str(root),
    }
    for key, value in config.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("HIRO_HOME", str(tmp_path))
    monkeypatch.setenv("HIRO_DMM_PENDING_DIR", str(tmp_path / "pending"))
    monkeypatch.setenv("HIRO_KEEP_AWAKE", "0")
    monkeypatch.delenv("HIRO_DMM_GAME_DIR", raising=False)
    monkeypatch.delenv("HIRO_LLM", raising=False)
    monkeypatch.setattr("hiro.cli.catalog._ensure_synced", lambda path: None)
    monkeypatch.setattr(jobs, "dmm_window_rect", lambda: None)
    monkeypatch.setattr(jobs, "_center_dmm_once", lambda start: None)
    monkeypatch.setattr(service, "_kill_orphan", lambda pid: pytest.fail("unexpected orphan"))
    pending = []

    def schedule(target, args=(), **kwargs):
        return SimpleNamespace(start=lambda: pending.append((target, args)))

    for module in (jobs, service):
        monkeypatch.setattr(module, "threading", SimpleNamespace(Thread=schedule, Lock=threading.Lock))
    launched = []

    def launch(argv, *, env, **kwargs):
        proc = SimpleNamespace(
            argv=argv, env=env, pid=None, stdout=["offline"], poll=lambda: None, wait=lambda: proc.code
        )
        launched.append(proc)
        return proc

    monkeypatch.setattr(
        jobs,
        "subprocess",
        SimpleNamespace(Popen=launch, PIPE=subprocess.PIPE, DEVNULL=subprocess.DEVNULL, STDOUT=subprocess.STDOUT),
    )
    monkeypatch.setattr(
        ocr,
        "ocr_boxes",
        lambda *a, **kw: [("离线榜单", 0.87, (110, 150, 290, 210)), ("16,800Pt", 0.94, (360, 380, 520, 420))],
    )
    writes = []
    image = np.zeros((1280, 720, 3), np.uint8)

    def run(job, mode, code):
        proc = job.proc
        assert proc.argv[proc.argv.index("--mode") + 1] == mode
        assert proc.argv[proc.argv.index("--trace") + 1] == job.trace.name
        assert {k: proc.env[k] for k in config} == config
        assert "HIRO_DMM_OWNER_TOKEN" not in proc.env
        assert proc.env["HIRO_JOB_ID"] == job.id
        device = SimpleNamespace(name="offline", screenshot=lambda: image, tap=lambda x, y: writes.append((x, y)))
        trace = TraceWriter(job.trace.parent, job.trace.name, meta={"offline": True})
        session = Session(trace, shoot=device.screenshot)
        with monkeypatch.context() as patch:
            for key in (*config, "HIRO_JOB_ID"):
                patch.setenv(key, proc.env[key])
            args = SimpleNamespace(
                no_llm=True, llm=None, main_attr="Vo", exams_done=0, mode=mode, idol=job.params["idol"]
            )
            _, rt = play.build(args, session, device)
            shot = rt.screen.shot()
            assert shot.localized_texts[0].jp_label == "現在順位"
            page, fields = pages.classify_page(shot.img, locale=rt.locale)
            assert page == "HIF_FINALS_RANKING"
            assert fields["entries"][0]["score"] == 16800
            if mode == "qualify":
                session.observe(scene=page, img=shot.img, fields=fields)
            elif proc.argv[3] == "new":
                assert "--chained" in proc.argv
                _r2(session, image, patch)
            else:
                assert proc.argv[3] == "resume"
                session.observe(scene=page, img=shot.img, fields=fields)
                dictionary.write_bytes(b"\xff")
                with pytest.raises(DangerBlocked):
                    rt.device.tap(300, 600)
                assert job.request_stop()
            session.flush()
            trace.close()
        proc.code = code
        pump, args = pending.pop(0)
        assert pump == job._pump
        pump(*args)

    manager = service.Manager(tmp_path)
    assert manager.start(
        "hif", {"mode": "qualify", "then_main": True, "idol": "i_card-skin-shro-3-007", "main_attr": "Vo"}
    )["ok"]
    qualify = manager.current
    monkeypatch.setenv("HIRO_DEVICE", "mumu")
    monkeypatch.setenv("HIRO_DMM_BACKEND", "legacy")
    monkeypatch.setenv("HIRO_DMM_LOCALE", "ja")
    monkeypatch.setenv("HIRO_LOCALIFY_ROOT", str(tmp_path / "other"))
    run(qualify, "qualify", 0)
    assert qualify.state == "done"
    callbacks = pending.copy()
    pending.clear()
    for target, args in callbacks:
        if target == manager._chain_main:
            target(*args)
    main = manager.current
    run(main, "main", 3)
    assert main.state == "failed"
    pending.clear()
    restarted = service.Manager(tmp_path)
    assert restarted.start("hif", {"command": "resume", "mode": "main"})["ok"]
    resumed = restarted.current
    run(resumed, "main", 3)
    assert resumed.state == "stopped"
    assert not writes
    assert len({p.env["HIRO_JOB_ID"] for p in launched}) == len(launched) == 3
    base = report.trace_base(resumed.id)
    assert base == main.id
    summary = report.summarize(base)
    assert summary["segments"] == [base, base + "-r1"]
    assert summary["decisions"] == 2
    assert summary["exams"] == [{"label": "r2", "score": 16800}]
    assert not summary["uses_hidden"]
    assert any(e.get("exams") == summary["exams"] for e in resumed.events())
    html = report.build_review_html(base, report.traces_dir())
    assert "16800" in html
    (tmp_path / "review.html").write_text(html, encoding="utf-8")
    (tmp_path / "summary.json").write_text(json.dumps(summary, ensure_ascii=False), encoding="utf-8")
    for job in (qualify, main, resumed):
        check = replay.report(job.trace / "steps.jsonl")
        (job.trace / "replay.json").write_text(json.dumps(check, ensure_ascii=False), encoding="utf-8")
        assert check["deterministic"] and not check["state_mismatch_vs_trace"], check
    localify_dict.set_active_dictionary(None)
