"""H.I.F 选拔打完接着打本战（用户 12-16）：选拔任务带 then_main、正常打完后，服务接着开一个本战任务（--chained），
只从选拔结算停下的「H.I.F本戦へ」开始页开。本战是单独的任务：自己的 trace、续打链、成绩、「接着打」的模式。"""

from pathlib import Path
from types import SimpleNamespace as NS

from hiro.cli import jobs
from hiro.runtime import opening

import pytest

IDOL = "i_card-kllj-3-006"
QUAL = {"command": "new", "mode": "qualify", "idol": IDOL, "then_main": True, "event": "on", "boost": "on",
        "exam_search": "q3,r1,r2", "support_set": 3, "memory_set": 4, "trace": "x"}  # fmt: skip


def test_chain_main_params_only_after_finished_qualify():
    nxt = jobs.chain_main_params("hif", QUAL, 0, "running")
    # 双倍券（--boost）也带过去：12-18 实机两局（莉莉娅 / 美铃）选拔勾了券，接着开的本战没带上，本战开始页没勾（用户手动勾的）
    assert nxt == {
        "idol": IDOL,
        "exam_search": "q3,r1,r2",
        "boost": "on",
        "command": "new",
        "mode": "main",
        "chained": True,
    }
    assert jobs.chain_main_params("hif", QUAL, 3, "running") is None  # 选拔停机了：不接
    assert jobs.chain_main_params("hif", QUAL, 0, "stopping") is None  # 用户停的
    assert jobs.chain_main_params("hif", {**QUAL, "then_main": False}, 0, "running") is None
    assert jobs.chain_main_params("hif", {**QUAL, "mode": "main"}, 0, "running") is None
    assert jobs.chain_main_params("hajime", QUAL, 0, "running") is None


def test_job_argv_and_summary():
    main = jobs.chain_main_params("hif", QUAL, 0, "running")
    argv = jobs._hif_argv(main, Path("j"))
    assert "--chained" in argv and "--then-main" not in argv and "--event" not in argv
    assert "--chained" not in jobs._hif_argv({**main, "mode": "qualify"}, Path("j"))
    assert "--then-main" not in jobs._hif_argv(QUAL, Path("j"))  # then_main 是服务层的事，run_hif 不认
    assert jobs._hif_summary(QUAL).startswith("H.I.F 选拔 → 本战")
    assert jobs._hif_summary(main).startswith("H.I.F 本战（接选拔）")


class _Rt:
    def __init__(self, pages):
        self.pages, self.t, self.shots = list(pages), 0.0, 0

    def shot(self):
        self.shots += 1
        return NS(img=None, texts=[], on=self.pages.pop(0) if len(self.pages) > 1 else self.pages[0])

    def as_rt(self):
        return NS(screen=NS(shot=self.shot), clock=lambda: self.t, sleep=self._sleep, device=NS())

    def _sleep(self, s):
        self.t += s


def _patch(monkeypatch):
    monkeypatch.setattr(opening, "on_finals_page", lambda f: f.on)
    monkeypatch.setattr(opening, "on_finals_step1", lambda f: False)
    monkeypatch.setattr(opening, "enter_produce", lambda rt, new: pytest.fail("不该从首页另开本战"))
    called = []
    monkeypatch.setattr(opening, "prepare", lambda rt, mode, **kw: called.append(mode) or True)
    return called


def test_chained_main_not_on_finals_page_is_a_result(monkeypatch):
    """选拔没过（结算回了首页等）：不从首页另开本战，抛 NotOnFinalsPage（play.run 写成结果、退出码 0，不当停机）。"""
    _patch(monkeypatch)
    rig = _Rt([False])
    with pytest.raises(opening.NotOnFinalsPage, match="没有接着开本战"):
        opening.new_produce(rig.as_rt(), "main", idol="i", require_finals_page=True)
    assert rig.t >= opening.FINALS_PAGE_WAIT_S


def test_chained_main_waits_for_finals_page_then_uses_that_frame(monkeypatch):
    """开始页还在淡入（前两帧认不出）：等到之后用等到的那一帧接着开，不回首页（审查 12-17：原来拿第一帧再判一次）。"""
    called = _patch(monkeypatch)
    rig = _Rt([False, False, True])
    opening.new_produce(rig.as_rt(), "main", idol="i", require_finals_page=True)
    assert called == ["main"]


def test_chained_main_from_finals_page_goes_on(monkeypatch):
    called = _patch(monkeypatch)
    opening.new_produce(_Rt([True]).as_rt(), "main", idol="i", require_finals_page=True)
    assert called == ["main"]


def test_service_starts_main_after_qualify_job_has_ended(monkeypatch):
    """选拔任务收尾（_exited 在写结束状态之前调）：起线程等它不在跑了再 start 本战（start 有「已经有任务在跑」的检查）。"""
    from hiro.cli import service

    started, threads = [], []
    monkeypatch.setattr(
        service.threading,
        "Thread",
        lambda target, args=(), daemon=None: NS(start=lambda: threads.append((target, args))),
    )
    svc = object.__new__(service.Manager)
    svc._exited_report = lambda job: None
    svc.home = Path("nowhere")
    svc.start = lambda kind, params, llm_env=None, previous=None: (
        started.append((kind, params, llm_env, previous)) or {"ok": True}
    )
    job = NS(kind=NS(name="hif"), params=QUAL, exit_code=0, state="running", _llm_env={"HIRO_LLM": "off"}, id="j1",
             emit=lambda *a, **k: None)  # fmt: skip
    svc._exited(job)
    chain = [t for t in threads if t[0] == svc._chain_main]
    assert len(chain) == 1 and started == []
    t = {"now": 0}
    monkeypatch.setattr(
        service.time,
        "sleep",
        lambda s: (t.__setitem__("now", t["now"] + 1), setattr(job, "state", "done") if t["now"] >= 3 else None),
    )
    chain[0][0](*chain[0][1])
    assert t["now"] == 3  # 等到选拔任务不在跑了才开
    assert started == [("hif", jobs.chain_main_params("hif", QUAL, 0, "running"), {"HIRO_LLM": "off"}, job)]
    threads.clear()
    svc._exited(NS(**{**vars(job), "exit_code": 3, "state": "running"}))
    assert not [x for x in threads if x[0] == svc._chain_main]


def test_service_does_not_start_main_when_qualify_was_stopped_while_finishing(monkeypatch):
    """收尾那几秒里点了停止：_exited 时还是 running，等完变成 stopped，不开本战。"""
    from hiro.cli import service

    started, logs = [], []
    svc = object.__new__(service.Manager)
    svc.start = lambda *a, **k: started.append(a) or {"ok": True}
    job = NS(state="stopped", _llm_env={}, emit=lambda typ, text="", **k: logs.append(text))
    monkeypatch.setattr(service.time, "sleep", lambda s: None)
    svc._chain_main(job, {"mode": "main"})
    assert started == [] and "不接着开本战" in logs[-1]
    job.state = "done"
    svc.start = lambda *a, **k: {"ok": False, "error": {"message": "已经有任务在跑"}}
    svc._chain_main(job, {"mode": "main"})
    assert "没开成" in logs[-1] and "已经有任务在跑" in logs[-1]


def test_chain_main_params_inherits_locale_device_and_backend_without_permit():
    """风险 #3：选拔接本战必须继承语言、设备和后端，且不跨任务复制租约或输入许可。"""
    qual_zh = {
        **QUAL,
        "dmm_locale": "zh-CN",
        "device": "dmm",
        "dmm_backend": "gaku-autotools",
        "permit_id": "must-not-copy",
        "lease_token": "must-not-copy",
    }
    nxt = jobs.chain_main_params("hif", qual_zh, 0, "running")
    assert nxt == {
        "idol": IDOL,
        "exam_search": "q3,r1,r2",
        "boost": "on",
        "dmm_locale": "zh-CN",
        "device": "dmm",
        "dmm_backend": "gaku-autotools",
        "command": "new",
        "mode": "main",
        "chained": True,
    }
    assert "permit_id" not in nxt and "lease_token" not in nxt


def test_job_child_env_pins_chained_device_and_backend(tmp_path, monkeypatch):
    """HIGH-1：Job 创建时快照 dmm_locale / device / dmm_backend，后续外部环境变量变化不得劫持本战。"""
    monkeypatch.setenv("HIRO_DEVICE", "mumu")
    monkeypatch.setenv("HIRO_DMM_BACKEND", "legacy")
    j = jobs.Job(
        tmp_path,
        jobs.KINDS["hif"],
        {
            "command": "new",
            "mode": "main",
            "chained": True,
            "idol": IDOL,
            "dmm_locale": "zh-CN",
            "device": "dmm",
            "dmm_backend": "gaku-autotools",
        },
        llm_env={},
    )
    # 模拟排队/交接期间外部环境变量改变
    monkeypatch.setenv("HIRO_DEVICE", "adb")
    monkeypatch.setenv("HIRO_DMM_BACKEND", "dmm-win32")
    env = j.child_env()
    assert env["HIRO_DMM_LOCALE"] == "zh-CN"
    assert env["HIRO_DEVICE"] == "dmm"
    assert env["HIRO_DMM_BACKEND"] == "gaku-autotools"
