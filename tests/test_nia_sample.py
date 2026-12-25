"""N.I.A 采样模式（hiro.runtime.nia_sample）：开局选难度、认不出的页不点且存帧停下、考试标签、存帧去重。假设备，不连游戏。"""

import json
from types import SimpleNamespace as NS

from hiro.loop.errors import ResumeBlocked
from hiro.runtime import nia_sample as ns
from hiro.vision.classify import UNKNOWN, PageHit

import numpy as np
import pytest
from test_opening import _texts, frame, rig  # 同目录（pytest 把测试目录放进 sys.path）


def test_choose_difficulty_taps_pro_then_waits_step1(monkeypatch):
    page = frame({}, _texts(("プロ", 180, 876), ("マスター", 540, 876)))
    step1 = frame({"Produce.TextStepIndicator1": (93, 49)})
    rt, _ = rig(monkeypatch, [page], on_tap=lambda taps: [step1])
    ns.choose_difficulty(rt, "pro")
    assert rt.raw_device.taps == [(180, 876)]


def test_choose_difficulty_master(monkeypatch):
    page = frame({}, _texts(("プロ", 180, 876), ("マスター", 540, 876)))
    rt, _ = rig(monkeypatch, [page], on_tap=lambda taps: [frame({"Produce.TextStepIndicator1": (93, 49)})])
    ns.choose_difficulty(rt, "master")
    assert rt.raw_device.taps == [(540, 876)]


def test_choose_difficulty_locked_stops_with_reason(monkeypatch):
    """11-25：初的「プロ」还锁着（按钮带锁；点了只闪一下「初星課題40達成で解放」提示），以前每 2 秒点一次直到 40 秒超时。
    点了 LOCKED_AFTER_TAPS 次还在剧本页：停下，说明多半没解放；见过提示就带上原文。"""
    page = frame({}, _texts(("レギュラー", 228, 881), ("プロ", 494, 881)))
    toast = frame({}, _texts(("初星課題40達成で解放", 360, 627), ("レギュラー", 228, 881), ("プロ", 494, 881)))
    rt, _ = rig(monkeypatch, [page], on_tap=lambda taps: [toast if len(taps) == 1 else page])
    with pytest.raises(ResumeBlocked, match=r"还没解放.*初星課題40達成で解放"):
        ns.choose_difficulty(rt, "pro")
    assert len(rt.raw_device.taps) == ns.LOCKED_AFTER_TAPS


def test_choose_difficulty_locked_without_toast(monkeypatch):
    """提示没截到（实机只停留一两秒）：照样按点击次数停下。"""
    page = frame({}, _texts(("レギュラー", 228, 881), ("プロ", 494, 881)))
    rt, _ = rig(monkeypatch, [page], on_tap=lambda taps: [page])
    with pytest.raises(ResumeBlocked, match="还没解放"):
        ns.choose_difficulty(rt, "pro")
    assert len(rt.raw_device.taps) == ns.LOCKED_AFTER_TAPS


def test_choose_difficulty_unlock_text_but_progress_is_fine(monkeypatch):
    """画面上有「解放」字样，但点了就进第 1 步（别的模式的说明行）：照常走，不误停。"""
    page = frame({}, _texts(("N.I.A 解放まであと3", 360, 627), ("プロ", 494, 881)))
    step1 = frame({"Produce.TextStepIndicator1": (93, 49)})
    rt, _ = rig(monkeypatch, [page], on_tap=lambda taps: [step1])
    ns.choose_difficulty(rt, "pro")
    assert rt.raw_device.taps == [(494, 881)]


def _rt(tmp_path, now):
    from hiro.runtime.frame import Frame

    taps = []
    rt = NS(clock=lambda: now[0], device=NS(tap=lambda x, y: taps.append((x, y))), session=None, sleep=lambda s: None,
            screen=NS(shot=lambda: Frame(np.zeros((1280, 720, 3), np.uint8), now[0])))  # fmt: skip
    return rt, taps


def test_unknown_page_with_buttons_not_tapped_then_stops_with_frame(tmp_path, monkeypatch):
    """认不出、画面上有按钮字样（キャンセル 等）：不点，不交给 play.advance 连点，stop_s 后存帧停下。"""
    from hiro.runtime import play
    from hiro.runtime.frame import Frame
    from hiro.vision.ocr import Box, Text

    monkeypatch.setattr(play, "advance", lambda *a: pytest.fail("认不出的画面不该交给 play.advance 连点"))
    now = [0.0]
    rt, taps = _rt(tmp_path, now)
    sampler = ns.Sampler(lambda img: UNKNOWN, tmp_path / "frames")
    adv = ns.make_advance(sampler, stop_s=15)
    f = Frame(np.full((1280, 720, 3), 90, np.uint8), 0.0)
    f.__dict__["texts"] = [Text("キャンセル", Box(150, 1140, 280, 1180))]
    assert adv(rt, f, UNKNOWN) is False
    now[0] = 10.0
    assert adv(rt, f, UNKNOWN) is False and taps == []
    now[0] = 16.0
    with pytest.raises(ResumeBlocked, match="认不出"):
        adv(rt, f, UNKNOWN)
    assert list((tmp_path / "frames").glob("stop-*-unknown.jpg"))


def test_quiet_unknown_tapped_up_to_cap_then_stops(tmp_path, monkeypatch):
    """认不出、没有任何字的过场：每 3 秒点一下 (12,12)，最多 QUIET_TAP_MAX 下；还认不出就照旧 stop_s 后停下。"""
    from hiro.runtime import play
    from hiro.runtime.frame import Frame

    monkeypatch.setattr(play, "advance", lambda *a: pytest.fail("认不出的画面不该交给 play.advance 连点"))
    now = [0.0]
    rt, taps = _rt(tmp_path, now)
    adv = ns.make_advance(ns.Sampler(lambda img: UNKNOWN, tmp_path / "frames"), stop_s=15)
    f = Frame(np.full((1280, 720, 3), 90, np.uint8), 0.0)
    f.__dict__["texts"] = []
    with pytest.raises(ResumeBlocked, match="认不出"):
        for _ in range(200):
            adv(rt, f, UNKNOWN)
            now[0] += 1.0
    assert taps == [ns.BUBBLE_TAP] * ns.QUIET_TAP_MAX


def test_known_advance_page_delegates(tmp_path, monkeypatch):
    from hiro.runtime import play
    from hiro.runtime.frame import Frame

    called = []
    monkeypatch.setattr(play, "advance", lambda rt, f, hit: called.append(hit.name) or True)
    now = [0.0]
    rt, _ = _rt(tmp_path, now)
    adv = ns.make_advance(ns.Sampler(lambda img: UNKNOWN, tmp_path / "frames"))
    f = Frame(np.zeros((1280, 720, 3), np.uint8), 0.0)
    assert adv(rt, f, PageHit("ACQUIRE", "quick")) is True and called == ["ACQUIRE"]


def test_sampler_saves_on_change_and_maps_tower_exam(tmp_path):
    hits = iter(
        [
            PageHit("ACTION_SELECT", "x"),
            PageHit("ACTION_SELECT", "x"),
            PageHit("TOWER_EXAM", "tower_ocr"),
            PageHit("TOWER_LIST", "ocr"),
        ]
    )
    s = ns.Sampler(lambda img: next(hits), tmp_path / "frames")
    a, b = np.full((1280, 720, 3), 10, np.uint8), np.full((1280, 720, 3), 200, np.uint8)
    assert s(a).name == "ACTION_SELECT"
    assert s(a).name == "ACTION_SELECT"  # 没变：不存
    assert s(b).name == "EXAM"  # N.I.A 试镜被偶像之路的考试判据认中：当考试
    assert s(b).name == "unknown"  # 其余 TOWER_* 当认不出
    rows = [
        json.loads(line) for line in (tmp_path / "frames" / "frames.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert [r["page"] for r in rows] == ["ACTION_SELECT", "EXAM", "unknown"]


def test_exam_labels_by_count():
    Core = ns.nia_core("produce-004")
    c = Core.__new__(Core)
    c.exam_count = 0
    assert [c._battle_label(None) for _ in range(4)] == ["nia-mid1", "nia-mid2", "nia-final", "nia-final"]


def test_set_mode():
    s = NS(state=NS(produce={"step": 3}))
    ns.set_mode(s, "produce-004")
    assert s.state.produce == {"step": 3, "mode": "produce-004"}


def test_sampler_save_tap_always_saves(tmp_path):
    """开局阶段（rt.drive 不调 classify）每次点击都存一帧，同一画面也存。"""
    from hiro.runtime.frame import Frame

    s = ns.Sampler(lambda img: UNKNOWN, tmp_path / "frames")
    f = Frame(np.full((1280, 720, 3), 50, np.uint8), 0.0)
    s.save_tap(f, 34, 596)
    s.save_tap(f, 34, 596)
    rows = [
        json.loads(line) for line in (tmp_path / "frames" / "frames.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert [r["page"] for r in rows] == ["tap-34-596", "tap-34-596"]


FIXP = __import__("pathlib").Path(__file__).with_name("fixtures") / "pages"


def _real(name):
    import cv2

    p = FIXP / name
    if not p.exists():
        pytest.skip(f"需要实机截图 pages/{name}")
    return cv2.imread(str(p))


def test_self_lesson_options_on_real_frame():
    """N.I.A 第 1 周「Vo. / Da. / Vi. 自主レッスン」（实机帧）：training + 属性 + SP（原来 attr=None，决策找不到按钮）。"""
    from hiro.vision.extract import extract
    from hiro.vision.observe import observation

    raw, _ = extract("ACTION_SELECT", _real("nia-action-week1.png"))
    opts = observation(1, 0.0, "ACTION_SELECT", raw).fields["options"]
    assert [(o["option"], o["attr"], o.get("sp"), o["hp_cost"]) for o in opts] == [
        ("training", a, True, 8) for a in ("Vo", "Da", "Vi")
    ]


def test_param_up_bubble_tapped_on_unknown(tmp_path, monkeypatch):
    """自主课结算「Da.が147上昇した!」（实机帧）判 unknown：底部气泡是结算类的话就点一下，不按认不出停。"""
    from hiro.runtime import play
    from hiro.runtime.frame import Frame

    monkeypatch.setattr(play, "advance", lambda *a: pytest.fail("认不出的画面不交给 play.advance"))
    now = [0.0]
    rt, taps = _rt(tmp_path, now)
    adv = ns.make_advance(ns.Sampler(lambda img: UNKNOWN, tmp_path / "frames"))
    assert adv(rt, Frame(_real("nia-param-up-bubble.jpg"), 0.0), UNKNOWN) is True and taps == [ns.BUBBLE_TAP]


def test_upgrade_result_is_a_show_page(tmp_path):
    """支援卡事件强化后的「〜を強化しました」（实机帧，page_ocr 判 UPGRADE_RESULT）：advance 点一下就过
    （原来交 burst，被禁点词「強化」拦住）。"""
    from hiro.runtime import play
    from hiro.runtime.frame import Frame

    now = [0.0]
    rt, taps = _rt(tmp_path, now)
    f = Frame(_real("nia-upgrade-result.jpg"), 0.0)
    assert play.advance(rt, f, PageHit("UPGRADE_RESULT", "page_ocr")) is True and taps


def test_consult_recognized_without_review_criteria():
    """N.I.A 右上没有「審査基準」：相談页（被支援能力横幅盖住页头的实机帧）也要认成 CONSULT。"""
    from hiro.vision.classify import classify

    assert classify(_real("nia-consult-banner.jpg")).name == "CONSULT"


def test_consult_end_confirm_interrupt():
    """「相談終了確認」单独留在画面上（实机帧）：中断层点「決定」。"""
    from hiro.runtime import interrupts
    from hiro.runtime.frame import Frame

    from test_runtime import frame as fake_frame
    from test_runtime import runtime

    rt, _ = runtime([fake_frame()])
    assert "相談終了" in interrupts.check(Frame(_real("nia-consult-end-confirm.jpg"), 0.0), rt)
    ((x, y),) = rt.raw_device.taps
    assert x > 400 and abs(y - 1160) < 20


def test_support_event_art_tapped_on_unknown(tmp_path, monkeypatch):
    """支援卡事件插画过场（实机帧：蓝绿几何底 + 横幅插画，没有字）判 unknown：点一下；纯蓝绿闪光不点。"""
    from hiro.runtime import play
    from hiro.runtime.frame import Frame

    monkeypatch.setattr(play, "advance", lambda *a: pytest.fail("认不出的画面不交给 play.advance"))
    now = [0.0]
    rt, taps = _rt(tmp_path, now)
    adv = ns.make_advance(ns.Sampler(lambda img: UNKNOWN, tmp_path / "frames"))
    assert adv(rt, Frame(_real("nia-support-event-art.jpg"), 0.0), UNKNOWN) is True and taps == [ns.BUBBLE_TAP]
    flash = np.zeros((1280, 720, 3), np.uint8)
    flash[:] = (215, 190, 0)  # BGR 纯蓝绿
    taps.clear()
    assert adv(rt, Frame(flash, 0.0), UNKNOWN) is False and taps == []


# ---------------------------------------------------------------- 没有界面的过场：认不出 3 秒后点空白（协调 11-18 N.I.A 第二局停 4 次）
def _quiet(img, rt_t=(0.0, 4.0)):
    from hiro.runtime import nia_sample as ns
    from hiro.runtime.frame import Frame

    taps, t = [], [rt_t[0]]
    rt = NS(clock=lambda: t[0], device=NS(tap=lambda x, y: taps.append((x, y))))
    st = {"since": None, "page": None, "quiet": 0, "unknown_since": None}
    f = Frame(img, 0.0)
    first = ns._quiet_tap(rt, f, st)
    t[0] = rt_t[1]
    return first, ns._quiet_tap(rt, f, st), taps, st


@pytest.mark.parametrize("name", ["nia-quiet-whiteboard.jpg", "nia-quiet-idol.jpg"])
def test_quiet_scene_tapped_after_wait(name):
    first, second, taps, st = _quiet(_real(name))
    assert first is False and second is True and taps == [(12, 12)] and st["quiet"] == 1


def test_quiet_not_before_wait():
    _, second, taps, _ = _quiet(_real("nia-quiet-whiteboard.jpg"), (0.0, 1.0))
    assert second is False and taps == []


def test_quiet_not_on_button_words(monkeypatch):
    from hiro.vision.ocr import Box, Text

    monkeypatch.setattr("hiro.runtime.frame.screen_texts", lambda img: [Text("キャンセル", Box(150, 1140, 280, 1180))])
    _, second, taps, _ = _quiet(np.full((1280, 720, 3), 90, np.uint8))
    assert second is False and taps == []


def test_quiet_capped():
    from hiro.runtime import nia_sample as ns
    from hiro.runtime.frame import Frame

    img = _real("nia-quiet-idol.jpg")
    taps, t = [], [0.0]
    rt = NS(clock=lambda: t[0], device=NS(tap=lambda x, y: taps.append((x, y))))
    st = {"since": None, "page": None, "quiet": 0, "unknown_since": None}
    for _ in range(30):
        ns._quiet_tap(rt, Frame(img, 0.0), st)
        t[0] += 4.0
    assert len(taps) == ns.QUIET_TAP_MAX


def test_unknown_timer_resets_when_a_handler_acted_within_idle_gap(tmp_path, monkeypatch):
    """N173（12-03 Windows 第 13 张 N.I.A MASTER）：03:54:11 进特別指導，特別指導 / 里面的 SELECT_CARD 处理器干活 24 秒（不调 advance，
    隔 26 秒没到 IDLE_GAP_S 30 秒），出来第一张 P 道具效果条就「unknown 26s」停机。Runtime 记的最后一次操作（_acted_at）晚于上次
    advance 调用，就说明中间有处理器干过活，重新计时。"""
    from hiro.runtime import play
    from hiro.runtime.frame import Frame

    monkeypatch.setattr(play, "advance", lambda *a: pytest.fail("认不出的画面不交给 play.advance"))
    monkeypatch.setattr(ns, "_quiet_tap", lambda rt, frame, state: False)
    now = [0.0]
    rt, _ = _rt(tmp_path, now)
    rt._acted_at = None
    adv = ns.make_advance(ns.Sampler(lambda img: UNKNOWN, tmp_path / "frames"), stop_s=15)
    f = Frame(np.full((1280, 720, 3), 90, np.uint8), 0.0)
    f.__dict__["texts"] = []
    assert adv(rt, f, UNKNOWN) is False  # 进特別指導前的一帧：开始计时
    rt._acted_at = 24.0  # 特別指導 / SELECT_CARD 处理器干完活的时刻
    now[0] = 26.0
    assert adv(rt, f, UNKNOWN) is False  # P 道具效果条：不停，重新计时
    now[0] = 35.0
    assert adv(rt, f, UNKNOWN) is False
    now[0] = 42.0  # 之后连续认不出超过 stop_s：照旧停
    with pytest.raises(ResumeBlocked, match="认不出"):
        adv(rt, f, UNKNOWN)


def test_unknown_timer_resets_after_other_handlers_ran(tmp_path, monkeypatch):
    """N121（11-30 Mac G2r2 rc.18）：考试前一张过场让计时开始，考试那 3 分钟由考试执行器处理（不调 advance），
    考试一完第一张过场就算「认不出 177s」停机。advance 两次调用隔了很久（中间别的处理器在干活）就重新计时。"""
    from hiro.runtime import play
    from hiro.runtime.frame import Frame

    monkeypatch.setattr(play, "advance", lambda *a: pytest.fail("认不出的画面不交给 play.advance"))
    monkeypatch.setattr(ns, "_quiet_tap", lambda rt, frame, state: False)
    now = [0.0]
    rt, _ = _rt(tmp_path, now)
    adv = ns.make_advance(ns.Sampler(lambda img: UNKNOWN, tmp_path / "frames"), stop_s=15)
    f = Frame(np.full((1280, 720, 3), 90, np.uint8), 0.0)
    f.__dict__["texts"] = []
    assert adv(rt, f, UNKNOWN) is False  # 考试前的过场：开始计时
    now[0] = 177.0  # 考试打了 3 分钟，期间 advance 没被调用
    assert adv(rt, f, UNKNOWN) is False  # 考试后的第一张过场：不停，重新计时
    now[0] = 185.0
    assert adv(rt, f, UNKNOWN) is False
    now[0] = 193.0  # 连续认不出（advance 一直在被调用）超过 stop_s：照旧停
    with pytest.raises(ResumeBlocked, match="认不出"):
        adv(rt, f, UNKNOWN)


def test_rank_result_remembers_tier(monkeypatch, tmp_path):
    """结果页记进 nia_tiers（模式 / 场次 / 档位 / 过没过 / 分数 / 名次）；标签里没档位不记。"""
    from hiro.state import nia_tiers

    got = []
    monkeypatch.setattr(nia_tiers, "record", lambda *a, **kw: got.append((a, kw)))
    Core = ns.nia_core("produce-004")
    c = Core.__new__(Core)
    res = {"score": 12345, "rank": 2}
    c._remember_tier_result("nia-mid1#audition-3", False, res)
    c._remember_tier_result("nia-mid1", False, res)
    assert got == [(("produce-004", "mid1", 3, False), {"score": 12345, "rank": 2, "attempt": None})]


def _hif_retry_env(monkeypatch, reads):
    """H.I.F 版式结果页走真实的父类 _retry_if_failed（read_hif_result 按 reads 依次给：先入场动画、再稳定读数）；不合格页没有再挑戦按钮就收尾。"""
    import hiro.produce.hif as hifmod
    import hiro.vision.hif as vhif
    from hiro.state import nia_tiers

    got = []
    monkeypatch.setattr(nia_tiers, "record", lambda *a, **kw: got.append((a, kw)))
    monkeypatch.setattr(hifmod, "device", NS(screenshot=lambda: object()))
    monkeypatch.setattr(hifmod, "sleep", lambda s: None)
    monkeypatch.setattr(hifmod, "screen_texts", lambda img: [])
    monkeypatch.setattr(vhif, "is_hif_result", lambda img: True)
    it = iter(reads)
    last = [reads[-1]]
    monkeypatch.setattr(vhif, "read_hif_result", lambda img: next(it, last[0]))
    Core = ns.nia_core("produce-004")
    c = Core.__new__(Core)
    c.rec = NS(log=lambda *a, **kw: None)
    c.s = NS(observe=lambda **kw: None, note=lambda *a, **kw: None)
    return c, got


def test_hif_layout_result_remembers_tier(monkeypatch):
    c, got = _hif_retry_env(monkeypatch, [{"passed": False, "score": 48603, "rank": 3}])
    assert c._retry_if_failed("nia-mid1#audition-3") is False
    assert got == [(("produce-004", "mid1", 3, False), {"score": 48603, "rank": 3, "attempt": None})]


def test_hif_layout_result_animation_then_stable_remembers_tier(monkeypatch):
    """名单入场动画期间 passed 是 None：父类等到稳定读数后才记，不在动画帧上漏记。"""
    anim = {"passed": None, "score": None, "rank": None}
    c, got = _hif_retry_env(monkeypatch, [anim, anim, {"passed": False, "score": 48603, "rank": 3}])
    assert c._retry_if_failed("nia-mid1#audition-3") is False
    assert got == [(("produce-004", "mid1", 3, False), {"score": 48603, "rank": 3, "attempt": None})]


def test_hif_layout_result_unreadable_not_remembered(monkeypatch):
    c, got = _hif_retry_env(monkeypatch, [{"passed": None, "score": None, "rank": None}])
    assert c._retry_if_failed("nia-mid1#audition-3") is False
    assert got == []


def test_exam_attempt_counts_exam_page_runs_across_segments(tmp_path):
    """第几次进入考试页：本局各 trace 段里连续 HIF_EXAM 的段数；停在考试中途续跑接着同一段，结果页之后再进考试才 +1。"""
    from hiro.runtime import segments

    def write(d, pages):
        d.mkdir(parents=True)
        (d / "steps.jsonl").write_text(
            "".join(json.dumps({"observation": {"page": {"name": p}}}) + "\n" for p in pages), encoding="utf-8"
        )

    base, r1, r2 = (
        tmp_path / "nia-20261206-100000",
        tmp_path / "nia-20261206-100000-r1",
        tmp_path / "nia-20261206-100000-r2",
    )
    write(base, ["home", "HIF_EXAM", "HIF_EXAM", "HIF_EXAM_RESULT", "HIF_EXAM"])  # 第 1 次考完、再挑戦进了第 2 次
    write(r1, ["HIF_EXAM", "HIF_EXAM_RESULT"])  # 续跑：接着第 2 次打完
    Core = ns.nia_core("produce-004")
    c = Core.__new__(Core)

    def attempt(cur):
        c.s = NS(trace=NS(dir=cur))
        return c._exam_attempt_from_trace()

    assert attempt(r1) == 2  # base 的两段（r1 的 HIF_EXAM 接着 base 末尾那段）
    write(r2, ["HIF_EXAM", "HIF_EXAM_RESULT"])  # 结果页之后又进考试：第 3 次
    assert attempt(r2) == 3
    assert segments.prior_trace_dirs(r2)  # 同一局的各段都在
    c.s = None
    assert c._exam_attempt_from_trace() is None  # 没有 trace：None


def test_resumed_process_same_result_page_recorded_once(monkeypatch, tmp_path):
    """新进程续跑落在同一结果页：attempt 从 trace 恢复，先读到名次、后读到分数合并成一条；再挑戦重进考试后同名次是第二条。"""
    from hiro.state import idol_locks, nia_tiers

    monkeypatch.setattr(idol_locks, "current_account", lambda home=None: "ACC")
    real = nia_tiers.record
    monkeypatch.setattr(nia_tiers, "record", lambda *a, **kw: real(*a, home=tmp_path / "home", **kw))
    trace = tmp_path / "nia-20261206-100000"
    trace.mkdir()

    def pages(*names):
        (trace / "steps.jsonl").write_text(
            "".join(json.dumps({"observation": {"page": {"name": n}}}) + "\n" for n in names), encoding="utf-8"
        )

    def rows():
        return json.loads(nia_tiers.path(tmp_path / "home").read_text(encoding="utf-8"))["ACC|produce-004|mid1"]

    Core = ns.nia_core("produce-004")
    c = Core.__new__(Core)
    c.s = NS(trace=NS(dir=trace))
    pages("HIF_EXAM", "HIF_EXAM_RESULT")
    c._remember_tier_result("nia-mid1#audition-3", False, {"score": None, "rank": 2})
    c2 = Core.__new__(Core)  # 新进程
    c2.s = NS(trace=NS(dir=trace))
    c2._remember_tier_result("nia-mid1#audition-3", False, {"score": 12345, "rank": 2})
    c2._remember_tier_result("nia-mid1#audition-3", False, {"score": 12345, "rank": 2})
    assert [(r["a"], r.get("s")) for r in rows()] == [(1, 12345)]
    pages("HIF_EXAM", "HIF_EXAM_RESULT", "HIF_EXAM", "HIF_EXAM_RESULT")  # 再挑戦又考了一次，同名次、这次没读到分数
    c2._remember_tier_result("nia-mid1#audition-3", False, {"score": None, "rank": 2})
    assert [r["a"] for r in rows()] == [1, 2]


def test_remember_tier_result_never_raises(monkeypatch, caplog):
    """记档位出任何错都只写 warning，不打断结果页处理。"""
    from hiro.state import nia_tiers

    def boom(*a, **kw):
        raise RuntimeError("坏数据")

    monkeypatch.setattr(nia_tiers, "record", boom)
    Core = ns.nia_core("produce-004")
    c = Core.__new__(Core)
    with caplog.at_level("WARNING"):
        c._remember_tier_result("nia-mid1#audition-3", False, {"score": 1, "rank": 2})
    assert any("nia_tiers" in r.getMessage() or "档位" in r.getMessage() for r in caplog.records)


def test_resume_inherits_next_exam_from_previous_segment(tmp_path):
    """N237（12-06 Mac）：桌面端「接着打」开新任务（新目录、trace 带 -r1），选档时写的 next-exam.json 在上一段的目录里，
    原来读不到 → 试镜档位 None。续跑时从同一局最近一段拷过来；别的局的不拿。"""
    import os

    jobs = tmp_path / "jobs"

    def job(jid, trace=None, nx=None, mtime=None):
        d = jobs / jid / "frames"
        d.mkdir(parents=True)
        (jobs / jid / "job.json").write_text(
            json.dumps({"params": {"trace": trace} if trace else {}}), encoding="utf-8"
        )
        if nx is not None:
            p = d / "next-exam.json"
            p.write_text(json.dumps(nx), encoding="utf-8")
            if mtime:
                os.utime(p, (mtime, mtime))
        return d

    job("20261206-072743-5b3a", nx={"stage": "mid1", "audition_number": 3}, mtime=1000)
    job("20261206-070000-aaaa", nx={"stage": "final", "audition_number": 1}, mtime=2000)  # 别的局
    out = job("20261206-074457-de3e", trace="20261206-072743-5b3a-r1")
    assert ns.inherit_next_exam(out, "20261206-072743-5b3a-r1") is not None
    assert json.loads((out / "next-exam.json").read_text(encoding="utf-8")) == {"stage": "mid1", "audition_number": 3}

    # 第二次续跑（-r2）：拿同一局最新的那段
    job("20261206-075500-bbbb", trace="20261206-072743-5b3a-r1", nx={"stage": "mid2", "audition_number": 2}, mtime=3000)
    out2 = job("20261206-080000-cccc", trace="20261206-072743-5b3a-r2")
    ns.inherit_next_exam(out2, "20261206-072743-5b3a-r2")
    assert json.loads((out2 / "next-exam.json").read_text(encoding="utf-8"))["stage"] == "mid2"
    # 别的局的记录保留（同局更旧的清理见 test_inherit_next_exam_drops_older_records_of_same_run_only）
    assert not (jobs / "20261206-075500-bbbb" / "frames" / "next-exam.json").exists()
    assert (jobs / "20261206-070000-aaaa" / "frames" / "next-exam.json").exists()

    # 已经有了 / 没 trace / 找不到同一局：不动
    assert ns.inherit_next_exam(out2, "20261206-072743-5b3a-r2") is None
    assert ns.inherit_next_exam(job("x1"), None) is None
    assert ns.inherit_next_exam(job("x2"), "20990101-000000-zzzz-r1") is None


def test_inherit_next_exam_moves_so_consumed_pick_is_not_brought_back(tmp_path):
    """继承用移动：A 留档、B 继承后 A 的副本没了；C 续跑时 A、B 都没有新档 → 返回 None（已消费的旧选档不再带回）。"""
    jobs = tmp_path / "jobs"

    def job(jid, trace=None, nx=None):
        d = jobs / jid / "frames"
        d.mkdir(parents=True)
        (jobs / jid / "job.json").write_text(
            json.dumps({"params": {"trace": trace} if trace else {}}), encoding="utf-8"
        )
        if nx is not None:
            (d / "next-exam.json").write_text(json.dumps(nx), encoding="utf-8")
        return d

    a = job("20261206-072743-5b3a", nx={"stage": "mid1", "audition_number": 3})
    b = job("20261206-074457-de3e", trace="20261206-072743-5b3a-r1")
    assert ns.inherit_next_exam(b, "20261206-072743-5b3a-r1") is not None
    assert (b / "next-exam.json").exists()
    assert not (a / "next-exam.json").exists()
    (b / "next-exam.json").unlink()  # B 里消费掉了，没有写新档
    c = job("20261206-080000-cccc", trace="20261206-072743-5b3a-r2")
    assert ns.inherit_next_exam(c, "20261206-072743-5b3a-r2") is None
    assert not (c / "next-exam.json").exists()


def test_inherit_next_exam_ignores_non_job_frames_dir(tmp_path):
    """存帧目录不是 <资料库>/jobs/<任务>/frames（如 jobs/current/custom）：不动、不写文件。"""
    jobs = tmp_path / "jobs"
    (jobs / "20261206-072743-5b3a" / "frames").mkdir(parents=True)
    (jobs / "20261206-072743-5b3a" / "frames" / "next-exam.json").write_text("{}", encoding="utf-8")
    out = jobs / "current" / "custom"
    out.mkdir(parents=True)
    assert ns.inherit_next_exam(out, "20261206-072743-5b3a-r1") is None
    assert not (out / "next-exam.json").exists()
    assert (jobs / "20261206-072743-5b3a" / "frames" / "next-exam.json").exists()


def _n236(name):
    import os
    from pathlib import Path

    import cv2

    p = Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures")) / "pages" / name
    if not p.exists():
        pytest.skip(f"需要实机截图 pages/{name}")
    return cv2.imread(str(p))


def test_briefing_loose_needs_all_three_multipliers(monkeypatch):
    """倍率少读一项（complete=True 但 Vo/Da/Vi 有 None）时宽松读法不认：缺项的页面连着两帧一样也可能是读漏了同一处。"""
    from hiro.vision import nia, pages

    texts = [("審査基準", (100, 300, 200, 330)), ("合格条件", (100, 400, 200, 430))]
    img = np.zeros((1280, 720, 3), np.uint8)
    full = {"Vo": 477, "Da": 582, "Vi": 665}
    monkeypatch.setattr(pages, "read_exam_briefing", lambda *_: {"complete": True, "multiplier_pct": full})
    assert nia.read_briefing_loose(texts, img) is not None
    for broken in ({**full, "Vo": None}, {**full, "Da": None}, {**full, "Vi": None}, {}):
        monkeypatch.setattr(pages, "read_exam_briefing", lambda *_, b=broken: {"complete": True, "multiplier_pct": b})
        assert nia.read_briefing_loose(texts, img) is None


def test_briefing_loose_missing_multiplier_on_real_frame(tmp_path, monkeypatch):
    """q17-427 的倍率 Vo 读不到：连喂两帧 Sampler 仍判 unknown。
    原来靠 OCR 自己读漏（RapidOCR 读不出这帧的倍率），SIMD / Apple Vision 能读全三项（2408 / 3029 / 1616），用例就跟着 OCR 变。
    现在实机帧照常整屏读，只把读出的 Vo 去掉，测的是「缺一项不放行」这条逻辑，和用哪个 OCR 无关。"""
    import os
    from pathlib import Path

    from hiro.vision import pages

    import cv2

    p = Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures")) / "quick" / "briefing-tap-q17-427.jpg"
    if not p.exists():
        pytest.skip("需要实机截图 quick/briefing-tap-q17-427.jpg")
    img = cv2.imread(str(p))
    real = pages.read_exam_briefing

    def without_vo(*a, **k):
        b = real(*a, **k)
        return {**b, "multiplier_pct": {**(b.get("multiplier_pct") or {}), "Vo": None}}

    monkeypatch.setattr(pages, "read_exam_briefing", without_vo)
    for nia in (True, False):
        s = ns.Sampler(lambda img: UNKNOWN, tmp_path / str(nia), nia=nia)
        assert s(img).name != "HIF_EXAM_BRIEFING"
        assert s(img).name != "HIF_EXAM_BRIEFING"


def test_briefing_hidden_tap_prev_cleared_by_other_frames(tmp_path, monkeypatch):
    """unknown(M) -> 已识别页 -> unknown(M)：中间隔了别的帧，第二个 unknown(M) 不放行（只有紧邻两帧一样才算）。"""
    from hiro.vision import nia, ocr

    monkeypatch.setattr(ocr, "screen_texts", lambda img: [])
    monkeypatch.setattr(nia, "read_briefing", lambda *a, **k: None)
    monkeypatch.setattr(nia, "read_nia_page", lambda *a, **k: None)
    brief = {
        "complete": True,
        "multiplier_pct": {"Vo": 477, "Da": 582, "Vi": 665},
        "_quick": {"page": "HIF_EXAM_BRIEFING"},
    }
    monkeypatch.setattr(nia, "read_briefing_loose", lambda *a, **k: dict(brief))
    img = np.zeros((1280, 720, 3), np.uint8)
    for nia_flag in (True, False):
        seq = iter([UNKNOWN, PageHit("TITLE", "t", "produce"), UNKNOWN])
        s = ns.Sampler(lambda img, q=seq: next(q), tmp_path / str(nia_flag), nia=nia_flag)
        assert s(img).name == "unknown"
        assert s(img).name == "TITLE"
        assert s(img).name == "unknown"  # 中间隔了别的帧：不放行
    seq = iter([UNKNOWN, UNKNOWN])  # 紧邻两帧一样照旧放行
    s = ns.Sampler(lambda img, q=seq: next(q), tmp_path / "adj", nia=True)
    assert s(img).name == "unknown"
    assert s(img).name == "HIF_EXAM_BRIEFING"


def test_briefing_with_unreadable_tap_hint_needs_two_stable_frames(tmp_path):
    """N236（12-06 Mac N.I.A PRO 花海咲季）：考前说明页「タップして次へ」压在深色衣装上读不到，原来判 unknown 15 s 停。
    倍率读全、连着两帧一样才按说明页处理（点固定位置）；倍率还在跳的那帧不算。"""
    from hiro.vision.nia import BRIEFING_TAP

    anim = _n236("nia-briefing-tap-hidden-animating-hski-20261206.jpg")
    a, b = _n236("nia-briefing-tap-hidden-hski-20261206-a.jpg"), _n236("nia-briefing-tap-hidden-hski-20261206-b.jpg")
    for nia in (True, False):  # N.I.A 和初共用这个判页包装
        s = ns.Sampler(lambda img: UNKNOWN, tmp_path / str(nia), nia=nia)
        assert s(anim).name == "unknown"
        assert s(a).name == "unknown"  # 第一帧稳定：还不认
        hit = s(b)
        assert hit.name == "HIF_EXAM_BRIEFING" and hit.fields["_quick"]["tap"] == BRIEFING_TAP
        assert hit.fields["multiplier_pct"] == {"Vo": 477, "Da": 582, "Vi": 665}


def test_choose_difficulty_records_lock_and_open(monkeypatch):
    """N235（12-06 Mac N.I.A MASTER）：撞到难度锁时记进账号开放档案（带原文），点进第 1 步时记开放。"""
    from hiro.state import unlocks

    rec = []
    monkeypatch.setattr(unlocks, "record", lambda f, s, h=None: rec.append((f, s, h)))
    page = frame({}, _texts(("プロ", 180, 876), ("マスター", 540, 876)))
    toast = frame({}, _texts(("N.I.A PROを1回クリアで解放", 360, 627), ("プロ", 180, 876), ("マスター", 540, 876)))
    rt, _ = rig(monkeypatch, [page], on_tap=lambda taps: [toast if len(taps) == 1 else page])
    with pytest.raises(ResumeBlocked, match="还没解放"):
        ns.choose_difficulty(rt, "master")
    assert rec == [("features.difficulty.nia.master", unlocks.LOCKED, "N.I.APROを1回クリアで解放")]  # 原文去空格

    rec.clear()
    rt, _ = rig(monkeypatch, [page], on_tap=lambda taps: [frame({"Produce.TextStepIndicator1": (93, 49)})])
    ns.choose_difficulty(rt, "pro")
    assert rec == [("features.difficulty.nia.pro", unlocks.OPEN, None)]


def test_choose_difficulty_without_hint_does_not_record_lock(monkeypatch):
    """没见到「解放」字样（多半只是点偏了）：只停，不往档案记 locked（否则没有出口永久拦）。"""
    from hiro.state import unlocks

    rec = []
    monkeypatch.setattr(unlocks, "record", lambda f, s, h=None: rec.append((f, s, h)))
    page = frame({}, _texts(("プロ", 180, 876), ("マスター", 540, 876)))
    rt, _ = rig(monkeypatch, [page], on_tap=lambda taps: [page])
    with pytest.raises(ResumeBlocked, match="还没解放"):
        ns.choose_difficulty(rt, "master")
    assert rec == []


def test_hajime_difficulty_records_under_hajime(monkeypatch):
    from hiro.state import unlocks

    rec = []
    monkeypatch.setattr(unlocks, "record", lambda f, s, h=None: rec.append((f, s, h)))
    page = frame({}, _texts(("レギュラー", 228, 881), ("プロ", 494, 881)))
    toast = frame({}, _texts(("初星課題40達成で解放", 360, 627), ("レギュラー", 228, 881), ("プロ", 494, 881)))
    rt, _ = rig(monkeypatch, [page], on_tap=lambda taps: [toast if len(taps) == 1 else page])
    with pytest.raises(ResumeBlocked):
        ns.choose_difficulty(rt, "pro", mode="hajime")
    assert rec and rec[0][:2] == ("features.difficulty.hajime.pro", unlocks.LOCKED)


def test_inherit_next_exam_drops_older_records_of_same_run_only(tmp_path):
    """同一局里除了最新的那份，更旧的 next-exam.json 也要删（否则之后的续跑还会拿到过期的选档）；别的局的不动；目标已存在时什么都不做。"""
    import os

    jobs = tmp_path / "jobs"

    def job(jid, trace=None, nx=None, mtime=None):
        d = jobs / jid / "frames"
        d.mkdir(parents=True)
        (jobs / jid / "job.json").write_text(
            json.dumps({"params": {"trace": trace} if trace else {}}), encoding="utf-8"
        )
        if nx is not None:
            p = d / "next-exam.json"
            p.write_text(json.dumps(nx), encoding="utf-8")
            os.utime(p, (mtime, mtime))
        return d

    old = job("20261206-072743-5b3a", nx={"stage": "mid1", "audition_number": 1}, mtime=1000)
    mid = job(
        "20261206-074000-aaaa", trace="20261206-072743-5b3a-r1", nx={"stage": "mid2", "audition_number": 2}, mtime=2000
    )
    other = job("20261206-070000-cccc", nx={"stage": "final", "audition_number": 5}, mtime=3000)  # 别的局
    out = job("20261206-080000-dddd", trace="20261206-072743-5b3a-r2")
    ns.inherit_next_exam(out, "20261206-072743-5b3a-r2")
    assert json.loads((out / "next-exam.json").read_text(encoding="utf-8"))["stage"] == "mid2"
    assert not (old / "next-exam.json").exists() and not (mid / "next-exam.json").exists()
    assert (other / "next-exam.json").exists()

    # 目标已存在：什么都不做（同局的旧记录也不删）
    keep = job("20261206-072743-b5b5", nx={"stage": "mid1", "audition_number": 1}, mtime=1000)
    out2 = job(
        "20261206-090000-eeee", trace="20261206-072743-b5b5-r1", nx={"stage": "mid2", "audition_number": 2}, mtime=1500
    )
    assert ns.inherit_next_exam(out2, "20261206-072743-b5b5-r1") is None
    assert (keep / "next-exam.json").exists()


def test_resume_mid_exam_after_two_handoffs_keeps_audition_label(tmp_path):
    """A 留档 → B 继承 → B 进考试（_battle_label 消费并删掉记录）→ B 在考试中停机 → C 续跑：A、B 都没有记录，
    C 进未结束的考试时标签仍要带 #audition-N（从 trace 恢复）；已结束的考试不被后面的场次复用。"""
    import json as _json
    from types import SimpleNamespace as NS

    jobs = tmp_path / "jobs"
    traces = tmp_path / "traces"

    def job(jid, trace=None, nx=None):
        d = jobs / jid / "frames"
        d.mkdir(parents=True)
        (jobs / jid / "job.json").write_text(
            json.dumps({"params": {"trace": trace} if trace else {}}), encoding="utf-8"
        )
        if nx is not None:
            (d / "next-exam.json").write_text(json.dumps(nx), encoding="utf-8")
        return d

    def core_for(out, trace_name):
        cls = ns.nia_core("produce-004")
        core = cls.__new__(cls)
        tdir = traces / trace_name
        tdir.mkdir(parents=True, exist_ok=True)
        core.s = NS(trace=NS(dir=str(tdir)), state=NS(exam_session=NS(label=None)))
        core.exam_count = 0
        core.nia_stage = core.nia_audition_number = None
        core.next_exam_file = out / "next-exam.json"
        return core, tdir

    job("20261206-072743-5b3a", nx={"stage": "mid1", "audition_number": 3})
    b = job("20261206-074457-de3e", trace="20261206-072743-5b3a-r1")
    assert ns.inherit_next_exam(b, "20261206-072743-5b3a-r1") is not None
    core_b, tdir_b = core_for(b, "20261206-072743-5b3a-r1")
    label = core_b._battle_label(None)  # B 进考试：正常消费移入的记录
    assert label == "nia-mid1#audition-3" and not (b / "next-exam.json").exists()
    # B 在考试里停机：trace 最后一步还在考试页，标签带档位
    (tdir_b / "steps.jsonl").write_text(
        _json.dumps({"observation": {"page": {"name": "HIF_EXAM"}}, "state": {"exam_session": {"label": label}}})
        + "\n",
        encoding="utf-8",
    )
    c = job("20261206-080000-cccc", trace="20261206-072743-5b3a-r2")
    ns.inherit_next_exam(c, "20261206-072743-5b3a-r2")
    core_c, _ = core_for(c, "20261206-072743-5b3a-r2")
    assert core_c._battle_label(None) == "nia-mid1#audition-3"

    # 上一场已经结束（trace 最后一步是结果页）：不复用，按已考场数推
    (tdir_b / "steps.jsonl").write_text(
        _json.dumps({"observation": {"page": {"name": "HIF_EXAM"}}, "state": {"exam_session": {"label": label}}}) + "\n"
        + _json.dumps({"observation": {"page": {"name": "HIF_EXAM_RESULT"}}, "state": {"exam_session": {"label": label}}}) + "\n",
        encoding="utf-8",
    )  # fmt: skip
    d = job("20261206-090000-dddd", trace="20261206-072743-5b3a-r3")
    core_d, _ = core_for(d, "20261206-072743-5b3a-r3")
    assert core_d._battle_label(None) == "nia-mid1"


def test_unfinished_exam_label_ignores_stale_label_of_previous_exam(tmp_path):
    """上一场考完后 exam_session.label 不清空，新一场考试头几帧 trace 里还是旧标签（on_exam_entered 之后才写新的）。
    停在这几帧：不能把上一场的档位套到这一场（返回 None，退回不带档位的标签）；新标签已写入后停下：返回新标签。"""
    import json as _json
    from types import SimpleNamespace as NS

    def step(page, label):
        return (
            _json.dumps({"observation": {"page": {"name": page}}, "state": {"exam_session": {"label": label}}}) + "\n"
        )

    def core_with(steps):
        tdir = tmp_path / "trace-prev"
        tdir.mkdir(exist_ok=True)
        (tdir / "steps.jsonl").write_text("".join(steps), encoding="utf-8")
        cls = ns.nia_core("produce-004")
        core = cls.__new__(cls)
        core.s = NS(trace=NS(dir=str(tmp_path / "trace-cur")), state=NS(exam_session=NS(label=None)))
        core._prior_trace_dirs = lambda: [tdir]
        return core

    old = "nia-mid1#audition-3"
    done = [step("HIF_EXAM", old), step("HIF_EXAM", old), step("HIF_EXAM_RESULT", old)]
    # ①新一场刚进考试、label 还是旧值：不复用
    assert core_with([*done, step("HIF_EXAM", old), step("HIF_EXAM", old)])._unfinished_exam_label_from_trace() is None
    # ②新标签已写入：返回新标签
    new = "nia-mid2#audition-2"
    got = core_with([*done, step("HIF_EXAM", old), step("HIF_EXAM", new), step("HIF_EXAM", new)])
    assert got._unfinished_exam_label_from_trace() == new
    # 第一场（前面没有别的标签）停在考试里：返回它
    assert core_with([step("HIF_EXAM", old)])._unfinished_exam_label_from_trace() == old
    # 同一场再挑戦、标签没变：宁缺勿错，返回 None
    assert core_with([*done, step("HIF_EXAM", old)])._unfinished_exam_label_from_trace() is None
