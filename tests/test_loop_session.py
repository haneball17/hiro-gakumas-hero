"""Session（注入截图 / 分类 / 提取）：观测与 reduce、缺字段等待、执行校验、trace 往返、报告度量。"""

import json  # noqa: F401
from pathlib import Path  # noqa: F401

import hiro  # noqa: F401
from hiro.contracts import Action, Candidate, Decision, LLMTrace, TraceWriter, read_steps  # noqa: F401
from hiro.loop.report import markdown, report, summarize  # noqa: F401
from hiro.loop.session import Session

import numpy as np


class Fake:
    """脚本化的设备：每次 classify 按序给出页面；extract 给出预设字段。"""

    def __init__(self, pages: list[tuple[str, str]], fields: dict[str, list[dict]] | None = None):
        self.pages = list(pages)
        self.fields = {k: list(v) for k, v in (fields or {}).items()}
        self.shots = 0
        self.slept = 0.0
        self.now = 0.0

    def shoot(self):
        self.shots += 1
        self.now += 0.03
        return np.zeros((1280, 720, 3), np.uint8)

    def classify(self):
        self.now += 0.01
        return self.pages.pop(0) if len(self.pages) > 1 else self.pages[0]

    def extract(self, scene, img):
        q = self.fields.get(scene)
        return (q.pop(0) if len(q) > 1 else q[0]) if q else None, 1.0

    def sleep(self, s):
        self.slept += s
        self.now += s

    def clock(self):
        return self.now


def _session(tmp_path, fake):
    tw = TraceWriter(root=tmp_path, name="t", meta={"test": True})
    return Session(
        tw, shoot=fake.shoot, classify=fake.classify, extract=fake.extract, sleep=fake.sleep, clock=fake.clock
    ), tw


def test_verify_detects_transition_and_misjudge(tmp_path):
    fake = Fake([("ACTION_SELECT", "produce"), ("LOADING", "produce"), ("CONSULT", "produce")])
    s, _ = _session(tmp_path, fake)
    s.observe(scene="ACTION_SELECT", fields=False, save_frame=False)
    r = s.verify(Action.produce_next("shop"), page_before="ACTION_SELECT", taps=[[100, 1000]], timeout=5)
    assert (
        r.ok
        and r.page_after == "CONSULT"
        and r.expected_transition
        and r.error is None
        and s.state.page.name == "CONSULT"
    )
    # 到了不该到的页面：记 page_misjudged
    fake = Fake([("ACTION_SELECT", "produce"), ("HIF_EXAM_RESULT", "produce")])
    s, _ = _session(tmp_path / "b", fake)
    s.observe(scene="ACTION_SELECT", fields=False, save_frame=False)
    r = s.verify(Action.produce_next("shop"), page_before="ACTION_SELECT", timeout=5)
    assert r.ok and not r.expected_transition and s.recoveries["page_misjudged"] == 1
    # 超时没变：ok=False
    fake = Fake([("ACTION_SELECT", "produce")])
    s, _ = _session(tmp_path / "c", fake)
    s.observe(scene="ACTION_SELECT", fields=False, save_frame=False)
    r = s.verify(Action.produce_next("shop"), page_before="ACTION_SELECT", timeout=2, interval=0.5)
    assert not r.ok and r.page_after == "ACTION_SELECT" and "仍是" in r.error and r.waited_s >= 2


def test_observe_complete_with_registered_adapter(tmp_path):
    """开源版：用注册的字段转换代替游戏专用识别。缺字段时最多等若干帧，读全就返回；一直缺就带着缺失继续。"""
    from hiro.vision import observe as ob

    ob.register_adapter("DEMO_PAGE", lambda raw: {"hp": raw.get("hp"), "gold": raw.get("gold")})
    try:
        fake = Fake(
            [("DEMO_PAGE", "demo")],
            {"DEMO_PAGE": [{"hp": None, "gold": 5}, {"hp": None, "gold": 5}, {"hp": 30, "gold": 5}]},
        )
        s, _ = _session(tmp_path, fake)
        obs = s.observe_complete("DEMO_PAGE", ("hp", "gold"), tries=5, interval=0.5)
        assert obs.fields["hp"] == 30 and obs.fields["gold"] == 5 and fake.slept == 1.0
        fake2 = Fake([("DEMO_PAGE", "demo")], {"DEMO_PAGE": [{"hp": None, "gold": 5}]})
        s2, _ = _session(tmp_path / "b", fake2)
        obs2 = s2.observe_complete("DEMO_PAGE", ("hp",), tries=3, interval=0.5)
        assert obs2.fields.get("hp") is None
    finally:
        ob.FIELD_ADAPTERS.pop("DEMO_PAGE", None)


def test_flush_writes_observations_left_in_buffer(tmp_path):
    """N266（12-07 Mac / Windows，初 3 局）：最終試験的结算名次页是考试循环 observe 的，按惯例记进下一步的 observations_before；
    最終之后培育结束、没有下一步，这条观察留在缓冲里随会话丢掉，报告的最終分退回考试最后一步的画面分（24,619 Pt 报成 21,019）。
    会话结束前 flush：缓冲里还有观察就补写一步（不带决策）。"""
    s = Session(TraceWriter(root=tmp_path, name="t"), shoot=lambda: np.zeros((1280, 720, 3), np.uint8))
    s.observe(scene="HIF_EXAM_RESULT", fields={"my_score": 24619, "rank": 1, "passed": True}, save_frame=False)
    s.flush()
    s.trace.close()
    steps = list(read_steps(s.trace.dir))
    pages = [st.observation.page.name for st in steps] + [o.page.name for st in steps for o in st.observations_before]
    assert "HIF_EXAM_RESULT" in pages and all(st.decision is None for st in steps)
    s.flush()  # 缓冲已空：不再写
    assert len(list(read_steps(s.trace.dir))) == len(steps)


def test_observe_sample_dedup_listeners_and_cache_clear(tmp_path):
    """同一 (scene, sample_id) 去重只调一次 listener；换页（含 fields=False）与 flush 会清缓存；resume_broken 默认 False。"""
    s = Session(TraceWriter(root=tmp_path, name="dedup"), shoot=lambda: np.zeros((1280, 720, 3), np.uint8))
    assert s.resume_broken is False
    s.resume_broken = True
    seen: list[int | None] = []
    s.listeners.append(lambda st: seen.append((st.exam or {}).get("score")))

    o1 = s.observe(
        scene="HIF_EXAM",
        fields={"remaining_turns": 10, "hp": 30, "score": 100},
        ready=True,
        sample_id="frame:1:dp:1",
        save_frame=False,
    )
    o2 = s.observe(
        scene="HIF_EXAM",
        fields={"remaining_turns": 10, "hp": 30, "score": 999},
        ready=True,
        sample_id="frame:1:dp:1",
        save_frame=False,
    )
    assert o2 is o1 and len(seen) == 1 and seen == [100] and s.resume_broken is True

    # 切到可直返考试的结算页（fields=False）会清掉旧 HIF_EXAM 样本缓存，再回考试复用同 sample_id 必须重新观测
    s.observe(scene="TOWER_EXAM_RESULT", area="tower", fields=False, save_frame=False)
    o3 = s.observe(
        scene="HIF_EXAM",
        area="tower",
        fields={"remaining_turns": 12, "hp": 35, "score": 250},
        ready=True,
        sample_id="frame:1:dp:1",
        save_frame=False,
    )
    assert o3 is not o1 and o3.seq != o1.seq and len(seen) == 3 and seen[-1] == 250

    s.flush()
    assert s._last_sample_key is None and s._last_sample_obs is None


def test_observe_locked_r2_fields_reject_partial_save_and_screen_overwrite(tmp_path, monkeypatch):
    """Session.observe 传入 lock_fields 时，同档 screen 插件和半组 save 插件都不得混源覆盖 R2 三项。"""
    from hiro import plugins, strategy
    from hiro.loop import sources

    plugins.reset()
    sources.reset()

    class PartialSaveSource:
        id = "partial_save"
        version = "1.0"
        contracts = "1"
        trust = "save"
        pages = frozenset({"HIF_EXAM"})

        def start(self, context): ...
        def stop(self): ...
        def read(self, page, frame_t, state):
            return plugins.SourceRead(t=frame_t, fields={"score": 99999, "genki": 7})

    class ScreenOverwriteSource:
        id = "screen_over"
        version = "1.0"
        contracts = "1"
        trust = "screen"
        pages = frozenset({"HIF_EXAM"})

        def start(self, context): ...
        def stop(self): ...
        def read(self, page, frame_t, state):
            return plugins.SourceRead(
                t=frame_t, fields={"remaining_turns": 1, "hp": 1, "score": 88888, "motivation": 3}
            )

    plugins.register("observation_source", PartialSaveSource, id="partial_save")
    plugins.register("observation_source", ScreenOverwriteSource, id="screen_over")
    monkeypatch.setattr(
        strategy,
        "current",
        lambda: strategy.Strategy(sources=("partial_save", "screen_over")),
    )
    try:
        s = Session(TraceWriter(root=tmp_path, name="locked"), shoot=lambda: np.zeros((16, 16, 3), np.uint8))
        s.observe(
            scene="HIF_EXAM",
            img=np.zeros((16, 16, 3), np.uint8),
            fields={"remaining_turns": 9, "hp": 30, "score": 1000},
            ready=True,
            lock_fields=frozenset({"remaining_turns", "hp", "score"}),
            sample_id="r2:1",
            save_frame=False,
        )
        assert (s.state.exam["remaining_turns"], s.state.exam["hp"], s.state.exam["score"]) == (9, 30, 1000)
        assert s.state.exam["genki"] == 7
        assert s.state.exam["motivation"] == 3
        assert any("拒绝混源覆盖" in n for n in s.notes)
    finally:
        plugins.reset()
        sources.reset()


def test_replay_starts_from_seeded_items_and_still_detects_corruption(tmp_path):
    from hiro.contracts import Source
    from hiro.loop import replay

    s, writer = _session(tmp_path, Fake([("LOADING", "produce")]))
    s.state.produce = {"items": ["pitem_02-3-076-0"]}
    s.state.sources["produce.items"] = Source("infer", 0)
    s.observe(fields={})
    s.flush()
    writer.close()
    path = writer.dir / "steps.jsonl"
    assert replay.report(path)["state_mismatch_vs_trace"] == []
    step = json.loads(path.read_text(encoding="utf-8"))
    (step.get("state_after") or step["state"])["produce"]["items"] = []
    path.write_text(json.dumps(step), encoding="utf-8")
    assert replay.report(path)["state_mismatch_vs_trace"] == [1]
