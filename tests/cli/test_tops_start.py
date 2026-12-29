from types import SimpleNamespace as NS

from hiro.cli import cmd_run, jobs
from hiro.loop.errors import ResumeBlocked
from hiro.runtime import tops_play

import pytest

# 任务入口测试使用模拟设备，不依赖 OCR。仅真实截图回放需要 play。
pytestmark = pytest.mark.play_free


@pytest.mark.parametrize("retry", [False, True])
def test_tops_confirmation_and_launch(run_cli, tmp_path, monkeypatch, retry):
    calls = []
    monkeypatch.setattr(cmd_run, "_tops_search_available", lambda: True)
    monkeypatch.setattr(cmd_run.client, "data", lambda op, data: calls.append((op, data)) or {})
    flags = ["--max-runs", "3", "--tops-retry"] if retry else []
    code, env = run_cli("run", "start", "tops", *flags)
    assert code == 3 and not calls
    pending = env["data"]["pending"]
    assert pending["access"] == "all" and ("再挑战券" in pending["summary"]) == retry
    assert run_cli("confirm", pending["id"])[0] == 0
    ((op, data),) = calls
    assert op == "start" and data["kind"] == "tops"
    job_dir = tmp_path / "jobs" / "job-1"
    argv = jobs.KINDS["tops"].argv(data["params"], job_dir)
    captured = []
    monkeypatch.setattr(tops_play, "run", lambda args: captured.append(args) or 0)
    tops_play.main(argv[argv.index("hiro.runtime.tops_play") + 1 :])
    (args,) = captured
    assert args.desktop and args.trace == job_dir.name and args.scratch_dir == str(job_dir / "tops")
    assert args.max_runs == (3 if retry else 1) and args.tops_retry == retry


@pytest.mark.parametrize(
    "flags",
    [
        ["tops", "--max-runs", "0"],
        ["tops", "--max-runs", "11"],
        ["tops", "--command", "resume"],
        ["daily", "--tops-retry"],
        ["daily", "--tops-takeover"],
        ["tops", "--tops-takeover", "--command", "resume"],
    ],
)
def test_tops_invalid_settings(run_cli, flags):
    code, env = run_cli("run", "start", *flags)
    assert code == 2 and env["error"]["code"] == "bad_args"


def prepare(game, rt, monkeypatch, idol, formation, plan=1):
    from hiro.bench_bridge import tops
    from hiro.vision import tops_opening

    rt.device.swipe = lambda *a, **kw: None
    rt.sleep = lambda _: None
    rt.device.screenshot = lambda: "bottom"
    header = {"idol_id": idol, "next_pos": (100, 990)}
    fields = {"idol_id": idol, "bonus_pct": [181, 211, 158], "max_hp": 39, "start_pos": (350, 1089)}
    monkeypatch.setattr(tops_play, "tops_classify", lambda _: NS(name="TOPS_PREP_3", fields=fields))
    monkeypatch.setattr(tops_play.tops_routes, "configured", lambda: list(tops_play.tops_routes.ROUTES))
    monkeypatch.setattr(tops_play.tops_routes, "idol_plan", lambda _: plan)

    def setting(actual):
        assert actual == plan
        return {"minInitialProduceCardCount": 6}

    monkeypatch.setattr(tops, "master", lambda: NS(setting=setting))
    cards = [{"id": f"card-{i}", "name": f"card-{i}", "upgrade": 0} for i in range(6)]
    monkeypatch.setattr(tops_opening, "read_opening", lambda *a: (cards, [("item", "测试道具")]))
    handlers = game.handlers()
    handlers["TOPS_PREP_1"](rt, None, NS(fields=header))
    handlers["TOPS_PREP_2"](rt, None, NS(fields={**header, "formation_no": formation}))
    with pytest.raises(ResumeBlocked):
        handlers["TOPS_PREP_3"](rt, None, NS(fields={**fields, "idol_id": "wrong"}))
    handlers["TOPS_PREP_3"](rt, NS(img="top"), NS(fields=fields))
    assert (game.state.idol_id, game.state.formation_no) == (idol, formation)
    assert game.state.hp == game.state.max_hp == 39
    assert game.state.bonus_pct == [181, 211, 158]
    assert game.state.items == ["item"] and game.state.deck == cards


def test_tops_desktop_guard_and_limit(tmp_path, monkeypatch):
    game = tops_play.TopsPlay(None, scratch_dir=tmp_path, desktop=True, allow_retry=False, max_runs=1)
    taps = []
    rt = NS(device=NS(tap=lambda *xy: taps.append(xy)))
    hit = NS(fields={})
    assert game.state.section == 1
    for action in [game.on_resume, game.on_prep_2, game.on_prep_3]:
        with pytest.raises(ResumeBlocked):
            action(rt, None, hit)
    with pytest.raises(ResumeBlocked):
        game.handlers()["TOPS_EXAM"](rt, None, hit)
    assert not taps
    prepare(game, rt, monkeypatch, "i_card-hski-3-018", 5)
    assert game.state.run_no == 1
    game.on_retry_ticket_confirm(rt, None, NS(fields={"has_free_retry": True, "cancel": (3, 5)}))
    assert taps[-1] == (3, 5)
    assert game.on_final_result(rt, None, NS(fields={"grade": 10})) == tops_play.END
    assert game.finished and game.runs_done == 1 and len(taps) == 4


def test_tops_multiple_runs_and_progress(tmp_path, monkeypatch):
    events = []
    monkeypatch.setattr(tops_play.progress, "report", lambda text, page: events.append((text, page)))
    game = tops_play.TopsPlay(None, scratch_dir=tmp_path, desktop=True, max_runs=2)
    handlers = game.handlers()
    rt = NS(device=NS(tap=lambda *xy: None))
    for n in (1, 2):
        prepare(game, rt, monkeypatch, "i_card-ttmr-3-018", n)
        assert game.state.run_no == n
        assert not game._pending_exam_retry and game._swap_advanced_from == 0
        assert game.exam_source.run_state is game.state
        game._swap_advanced_from = 1
        game._pending_exam_retry = True
        game.state.section = 6
        handlers["TOPS_EXAM_BRIEFING"](rt, None, NS(fields={}))
        assert events[-1] == (f"第 {n}/2 局 · 第 6 关", "TOPS_EXAM_BRIEFING")
        handlers["TOPS_FINAL_RESULT"](rt, None, NS(fields={"grade": 6, "total_score": 115157}))
        assert events[-1] == (f"第 {n}/2 局 · 6 级 · 115,157 分", "TOPS_FINAL_RESULT")
        assert game.finished == (n == 2)


def test_tops_resume_account_and_settlement(run_cli, hiro_home, monkeypatch):
    import json

    from hiro.brain.tops import TopsRunState

    account = ["A"]
    monkeypatch.setattr(jobs, "_account_info", lambda _: (account[0], None))
    monkeypatch.setattr(cmd_run, "_tops_search_available", lambda: True)
    calls = []
    monkeypatch.setattr(cmd_run.client, "data", lambda op, data: calls.append(data) or {})
    d = jobs.jobs_dir(hiro_home) / "previous"
    path = d / "tops" / "tops_live_state.json"
    state = TopsRunState(
        run_no=3, section=5, idol_id="i_card-hski-3-018", formation_no=7, deck=[{"id": "a", "name": "a"}]
    )
    state.save(path)
    (d / "job.json").write_text(json.dumps({"account": "A", "kind": "tops", "state": "stopped", "ended_at": 1}))
    account[0] = "B"
    assert jobs.tops_checkpoint(hiro_home) is None
    account[0] = "A"
    assert jobs.tops_checkpoint(hiro_home) == path
    rejected = d.parent / "rejected"
    (rejected / "tops").mkdir(parents=True)
    (rejected / "job.json").write_text(
        json.dumps({"account": "A", "kind": "tops", "state": "stopped", "params": {"tops_takeover": True}})
    )
    assert jobs.tops_checkpoint(hiro_home) is None
    (rejected / "tops" / "takeover_rejected").touch()
    assert jobs.tops_checkpoint(hiro_home) == path
    code, env = run_cli("run", "start", "tops", "--command", "resume")
    assert code == 3, env
    assert run_cli("confirm", env["data"]["pending"]["id"])[0] == 0
    argv = jobs.KINDS["tops"].argv(calls[0]["params"], d)
    assert argv[argv.index("--resume-job") + 1] == d.name
    game = tops_play.TopsPlay(
        None, scratch_dir=d.parent / "resumed" / "tops", desktop=True, resume_from=path, max_runs=1
    )
    assert game.state == state
    rt = NS(device=NS(tap=lambda *xy: None))
    with pytest.raises(ResumeBlocked):
        game.handlers()["TOPS_PREP_1"](rt, None, NS(fields={}))
    game.on_resume(rt, None, NS(fields={"resume": (40, 50)}))
    assert game.on_final_result(rt, None, NS(fields={"grade": 7})) == tops_play.END
    assert TopsRunState.load(game.state_path).settled
    assert not TopsRunState.load(path).settled
    game.state.save(path)
    assert jobs.tops_checkpoint(hiro_home) is None


def test_tops_results_only_report_observed_grades(tmp_path, monkeypatch):
    from hiro.cli import report

    game = tops_play.TopsPlay(None, scratch_dir=tmp_path, desktop=True, max_runs=2)
    (game.runs_dir / "steps.jsonl").touch()
    rt = NS(device=NS(tap=lambda *xy: None))
    for grade in (1, None):
        prepare(game, rt, monkeypatch, "i_card-ttmr-3-018", 2)
        game.state.section = 4
        game.on_final_result(rt, None, NS(fields={"grade": grade, "total_score": 40000}))
    rows = report.tops_results("runs", tmp_path)
    assert [row["grade"] for row in rows] == [None, None]
    assert report.tops_line(rows) == "TOPS 完成 2 局 · 末局第 4 关 · 等级未识别 · 40,000 分"
    assert game.finished and not game.achieved_grade


def test_tops_route_and_resume_require_visible_buttons(tmp_path):
    game = tops_play.TopsPlay(None, scratch_dir=tmp_path, desktop=True)
    rt = NS(device=NS(tap=lambda *_: pytest.fail("不能盲点")))
    assert game.on_tops_top(rt, None, NS(fields={})) == tops_play.STAY
    game._started = True
    assert game.on_resume(rt, None, NS(fields={})) == tops_play.STAY


def test_ticket_requires_explicit_request_and_visible_confirmation(tmp_path):
    game = tops_play.TopsPlay(None, scratch_dir=tmp_path, desktop=True, allow_retry=True)
    game.state.section = 5
    taps = []
    rt = NS(device=NS(tap=lambda *xy: taps.append(xy)))
    offer = NS(fields={"retry_pos": (450, 1150), "end_pos": (200, 1150), "has_free_retry": True})
    ticket = NS(fields={"cancel": (201, 1150), "has_free_retry": True})
    game._pending_exam_retry = True
    assert game.on_retry_ticket_confirm(rt, None, ticket) == tops_play.STAY
    assert not taps
    ticket.fields.update(confirm=(470, 1150), uses_jewel=True)
    game.on_retry_ticket_confirm(rt, None, ticket)
    game.on_retry_confirm(rt, None, offer)
    assert taps == [(201, 1150), (200, 1150)]
    ticket.fields.update(uses_jewel=False)
    game.on_retry_ticket_confirm(rt, None, ticket)
    assert taps[-1] == (201, 1150)
    game._pending_exam_retry = True
    game.on_retry_confirm(rt, None, offer)
    game.on_retry_ticket_confirm(rt, None, ticket)
    assert taps[-2:] == [(450, 1150), (470, 1150)]


def test_tops_first_account_and_device_change(hiro_home, monkeypatch):
    import json

    from hiro.brain.tops import TopsRunState

    monkeypatch.setattr(jobs, "_account_info", lambda _: ("A", None))
    monkeypatch.setenv("HIRO_DEVICE", "scrcpy")
    monkeypatch.setenv("HIRO_ADB", "device-one")
    device = jobs.tops_device_key(hiro_home)
    assert "device-one" not in device
    d = jobs.jobs_dir(hiro_home) / "first"
    state = TopsRunState(run_no=1, section=2, idol_id="test", deck=[{"id": "a"}])
    path = d / "tops" / "tops_live_state.json"
    state.save(path)
    (d / "job.json").write_text(json.dumps({"account": None, "kind": "tops", "state": "stopped"}))
    assert jobs.tops_checkpoint(hiro_home) is None
    trace = hiro_home / "work" / "traces" / d.name
    trace.mkdir(parents=True)
    (trace / "run.json").write_text(json.dumps({"account": "A", "tops_device": device}))
    assert jobs.tops_checkpoint(hiro_home) == path
    monkeypatch.setenv("HIRO_ADB", "device-two")
    assert jobs.tops_checkpoint(hiro_home) is None


def test_tops_occlusion_invalidates_old_tap(tmp_path, monkeypatch):
    from hiro.devices import active
    from hiro.runtime.loop import TakeoverInterrupted

    taps = []
    device = NS(tap=lambda *xy: taps.append(xy), swipe=lambda *a: None)
    game = tops_play.TopsPlay(None, scratch_dir=tmp_path, desktop=True)
    visible = iter([True, True, False, False])
    monkeypatch.setattr(tops_play, "_is_game_space_occluded", lambda: next(visible))
    waits = []
    monkeypatch.setattr(active, "sleep", waits.append)
    tops_play._wrap_space_occlusion_guard(device, game)
    with pytest.raises(TakeoverInterrupted):
        device.tap(1, 2)
    device.tap(4, 5)
    assert waits == [4, 0.8] and taps == [(4, 5)]


@pytest.mark.parametrize(("date_change", "takeover"), [(False, False), (True, False), (False, True)])
@pytest.mark.play
def test_tops_worker_resume_real_frames(hiro_home, monkeypatch, date_change, takeover):
    import json
    from pathlib import Path

    from hiro import devices
    from hiro.brain.tops import TopsRunState
    from hiro.cli import report
    from hiro.produce.hif import HifCore

    import cv2

    root = Path(__file__).resolve().parents[1] / "fixtures/tops/shots"
    if not (root / "01335.png").exists():
        pytest.skip("需本地 TOPS 中断与结算截图")
    for key in ("recorder", "session", "use_llm", "llm_spec"):
        monkeypatch.setattr(HifCore, key, getattr(HifCore, key))
    d = jobs.jobs_dir(hiro_home) / "previous"
    work = hiro_home / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    monkeypatch.setenv("HIRO_DEVICE", "adb")
    monkeypatch.setattr(jobs, "_account_info", lambda _: ("A", None))
    state = TopsRunState(
        run_no=3,
        section=1,
        idol_id="i_card-shro-3-018",
        max_hp=33,
        hp=28,
        formation_no=4,
        deck=[{"id": "a", "name": "a"}],
    )
    state.save(d / "tops" / "tops_live_state.json")
    (d / "job.json").write_text(json.dumps({"account": "A", "kind": "tops", "state": "stopped"}))
    events = []
    taps = []

    frames = [3320 if takeover else 1696, 1329, 1330, 1335]
    if date_change:
        from hiro.loop.date_change import DateChanged
        from hiro.runtime import play

        monkeypatch.setattr(play, "recover_date_change", lambda rt, session: events.append("recovered"))
        frames = [1694, 1695, *frames]

    def capture():
        events.append("capture")
        if date_change and len(events) == 2:
            raise DateChanged()
        if len(events) > 24:
            pytest.fail(f"未推进到结算 {taps}")
        return cv2.imread(str(root / f"{frames[len(taps)]:05d}.png"))

    device = NS(
        name="replay",
        connect=lambda: events.append("connect"),
        close=lambda: events.append("close"),
        alive=lambda: True,
        screenshot=capture,
        tap=lambda *xy: taps.append(xy),
        swipe=lambda *a: pytest.fail("unexpected swipe"),
    )
    monkeypatch.setattr(devices, "open_device", lambda: device)
    job = d.parent / "next"
    monkeypatch.setattr(tops_play.tops_routes, "configured", lambda: ["Sense"])
    params = {"tops_takeover": True} if takeover else {"command": "resume", "tops_job": d.name}
    argv = jobs.KINDS["tops"].argv(params, job)
    assert tops_play.main(argv[argv.index("hiro.runtime.tops_play") + 1 :]) == 0
    assert events[-1] == "close"
    # Vision 与 SIMD 的文字框中心不同，仍须落在对应按钮中央。
    assert taps[-2] == pytest.approx((380, 1132), abs=15)
    assert taps[-1] == pytest.approx((237, 1160), abs=15)
    if takeover:
        saved = TopsRunState.load(job / "tops" / "tops_live_state.json")
        assert saved.screen_only and not saved.deck and saved.settled
        assert len(taps) == 3 and taps[0][0] > 600
    else:
        # 「再開する」橙色按钮范围 x=370..630，y=1115..1200。
        x, y = taps[-3]
        assert 420 <= x <= 580 and 1135 <= y <= 1180
    assert events.count("recovered") == int(date_change)
    if date_change:
        assert len(taps) == 5 and taps[0] == tops_play.CONTEST_TAB
    rows = report.tops_results("next", work / "traces")
    assert [(row["grade"], row["score"]) for row in rows] == [(10, 163)]


@pytest.mark.parametrize(("route", "plan"), [("Sense", 1), ("Logic", 2), ("Anomaly", 3)])
def test_tops_route_from_confirmation_to_exam(route, plan, run_cli, tmp_path, monkeypatch):
    from hiro.bench_bridge import tops

    calls = []
    monkeypatch.setattr(cmd_run, "configured", lambda: list(tops_play.tops_routes.ROUTES))
    monkeypatch.setattr(cmd_run, "_tops_search_available", lambda: True)
    monkeypatch.setattr(cmd_run.client, "data", lambda op, data: calls.append(data) or {})
    code, env = run_cli("run", "start", "tops", "--tops-route", route)
    assert code == 3, env
    pending = env["data"]["pending"]
    assert route in pending["summary"]
    assert run_cli("confirm", pending["id"])[0] == 0
    argv = jobs.KINDS["tops"].argv(calls[0]["params"], tmp_path)
    assert argv[argv.index("--tops-route") + 1] == route
    game = tops_play.TopsPlay(None, scratch_dir=tmp_path, desktop=True, route=route)
    taps = []
    rt = NS(device=NS(tap=lambda *xy: taps.append(xy)))
    monkeypatch.setattr(tops_play.tops_routes, "configured", cmd_run.configured)
    routes = {"Sense": (210, 815), "Logic": (360, 815), "Anomaly": (510, 815)}
    game.on_tops_top(rt, None, NS(fields={"routes": routes}))
    assert taps == [routes[route]]
    prepare(game, rt, monkeypatch, "test-idol", 7, plan)
    assert game.state.to_loadout(is_lesson=False)["plan"] == plan
    monkeypatch.setattr(tops, "section", lambda n, plan: NS(npc_max=100 * plan + n))
    assert game.exam_source.npc_cap() == 100 * plan + 1
    resumed = tops_play.TopsPlay(None, scratch_dir=tmp_path / "resume", desktop=True, resume_from=game.state_path)
    assert resumed.route == route and resumed.state.plan == plan


def test_tops_route_requires_full_data_visible_entry_and_matching_idol(run_cli, tmp_path, monkeypatch):
    routes = tops_play.tops_routes

    def rows(sql, *args):
        if "RefineSetting" in sql:
            return [("refine_setting-refine_plan1",), ("refine_setting-refine_plan2",)]
        if "IdolCard" in sql:
            return [("ProducePlanType_Plan2",)]
        return [
            (f"refine_step_audition-refine_plan{p}-section_{n:02d}",)
            for p in [1, 2, 3]
            for n in range(1, 10 if p == 2 else 11)
        ]

    monkeypatch.setattr(routes.master, "rows", rows)
    assert run_cli("run", "tops-routes")[1]["data"]["routes"] == ["Sense"]
    assert run_cli("run", "start", "tops", "--tops-route", "Logic")[0] == 2
    assert run_cli("run", "start", "daily", "--tops-route", "Sense")[0] == 2
    game = tops_play.TopsPlay(None, scratch_dir=tmp_path, desktop=True, route="Sense")
    rt = NS(device=NS(tap=lambda *xy: pytest.fail("路线不符不能点击")))
    with pytest.raises(ResumeBlocked):
        game.on_tops_top(rt, None, NS(fields={"routes": {"Logic": (210, 815)}}))
    with pytest.raises(ResumeBlocked):
        game.on_prep_1(rt, None, NS(fields={"idol_id": "test-idol", "next_pos": (212, 1090)}))


def test_tops_takeover_confirmation(run_cli, tmp_path, monkeypatch):
    monkeypatch.setattr(cmd_run, "_tops_search_available", lambda: True)
    calls = []
    monkeypatch.setattr(cmd_run.client, "data", lambda op, data: calls.append(data) or {})
    code, env = run_cli("run", "start", "tops", "--tops-takeover")
    assert code == 3 and not calls
    pending = env["data"]["pending"]
    assert "可见手牌" in pending["summary"]
    assert run_cli("confirm", pending["id"])[0] == 0
    argv = jobs.KINDS["tops"].argv(calls[0]["params"], tmp_path)
    assert "--tops-takeover" in argv and "--resume-job" not in argv and "hiro.account_guard" not in argv


@pytest.mark.parametrize(
    "change",
    [
        {"hp": 20},
        {"hp": None},
        {"section": 0},
        {"hp": 39},
        {"heal_popup": True},
        {"page": "home"},
        {"page": "TOPS_DATA_DISCARD"},
    ],
)
def test_tops_takeover_stops_before_input(tmp_path, monkeypatch, change):
    game = tops_play.TopsPlay(None, scratch_dir=tmp_path, desktop=True)
    monkeypatch.setattr(tops_play.tops_routes, "configured", lambda: ["Sense"])
    monkeypatch.setattr(tops_play.time, "sleep", lambda _: None)
    fields = {"hp": 24, "max_hp": 32, "section": 3}
    changed = fields | change
    name = changed.pop("page", "TOPS_SETUP")
    frames = iter([NS(name=name, fields=fields if change == {"hp": 20} else changed), NS(name=name, fields=changed)])
    monkeypatch.setattr(tops_play, "tops_classify", lambda _: next(frames))
    with pytest.raises(ResumeBlocked):
        game.take_over(NS(screenshot=lambda: None))
    assert not game.state_path.exists() and not game._started


@pytest.mark.parametrize(
    "frame,section,hp,lesson", [(3215, 1, 33, True), (3236, 1, 33, True), (3320, 1, 31, False), (3708, 2, 17, False)]
)
@pytest.mark.play
def test_tops_takeover_checkpoint(tmp_path, monkeypatch, frame, section, hp, lesson):
    from pathlib import Path

    import cv2

    path = Path(__file__).resolve().parents[1] / f"fixtures/tops/shots/{frame:05d}.png"
    if not path.exists():
        pytest.skip("需本地 TOPS 接管截图")
    monkeypatch.setattr(tops_play.tops_routes, "configured", lambda: ["Sense"])
    game = tops_play.TopsPlay(None, scratch_dir=tmp_path / "first", desktop=True)
    game.take_over(NS(screenshot=lambda: cv2.imread(str(path))))
    restored = tops_play.TopsPlay(None, scratch_dir=tmp_path / "next", desktop=True, resume_from=game.state_path)
    assert restored.state.screen_only and not restored.state.deck and not restored.state.idol_id
    assert (restored.state.section, restored.state.hp, restored.state.in_lesson_phase) == (section, hp, lesson)
    advisor = restored.exam_advisor
    monkeypatch.setattr(advisor, "_rebuild_rx", lambda: pytest.fail("不能用不完整牌组模拟"))
    advisor.on_round_start(1, {"exam": "tops-exam"})
    assert advisor.rx is None


def test_takeover_without_deck_plays_visible_legal_card(tmp_path, monkeypatch):
    from hiro.search.tops import Action

    game = tops_play.TopsPlay(None, scratch_dir=tmp_path, desktop=True, route="Logic")
    monkeypatch.setattr(tops_play.tops_routes, "configured", lambda: ["Sense", "Logic"])
    monkeypatch.setattr(tops_play.time, "sleep", lambda _: None)
    hit = NS(name="TOPS_SETUP", fields={"hp": 25, "max_hp": 30, "section": 6})
    monkeypatch.setattr(tops_play, "tops_classify", lambda _: hit)
    game.take_over(NS(screenshot=lambda: None))
    assert game.state.plan == 2 and game.state.screen_only
    advisor = game.exam_advisor
    advisor.on_round_start(1, {"exam": "tops-exam"})
    hand = [NS(slot=i, card_id="", name=name) for i, name in enumerate(["アドリブ", "test"])]
    state = NS(hp=None, remaining_turns=1, hand=hand, drinks=[])
    choice = advisor.decide(state, NS(blocked=[]), [], [Action.from_legal(k) for k in ("play:1", "skip")])
    assert choice.action.legal_key() == "play:1"


def test_tops_waits_for_preparation_buttons_before_scrolling(tmp_path, monkeypatch):
    game = tops_play.TopsPlay(None, scratch_dir=tmp_path, desktop=True, route="Sense")
    game._selected_idol = "a"
    rt = NS(clock=lambda: 0)
    hit = NS(fields={"idol_id": "a", "max_hp": 30, "bonus_pct": [150, 200, 170]})
    assert game.on_prep_2(rt, None, hit) == tops_play.STAY
    game._formation = 1
    for now in (0, 0.2, 0.5):
        rt.clock = lambda t=now: t
        assert game.on_prep_3(rt, None, hit) == tops_play.STAY
    rt.clock = lambda: 5
    with pytest.raises(ResumeBlocked, match="挑战按钮"):
        game.on_prep_3(rt, None, hit)
    with pytest.raises(ResumeBlocked, match="回忆编成"):
        game.on_prep_2(rt, None, hit)
    assert not game.state_path.exists()


def test_empty_main_memory_stops_before_opening_picker(tmp_path):
    game = tops_play.TopsPlay(None, scratch_dir=tmp_path, desktop=True, route="Sense")
    rt = NS(clock=lambda: 0, device=NS(tap=lambda *xy: pytest.fail("unexpected input")))
    hit = NS(fields={"empty_main": True, "idol_id": "a", "next_pos": (373, 1090)})
    assert game.on_prep_1(rt, None, hit) == tops_play.STAY
    rt.clock = lambda: 5
    with pytest.raises(ResumeBlocked, match="主回忆"):
        game.on_prep_1(rt, None, hit)
    assert not game.state_path.exists()


@pytest.mark.parametrize("available", [True, False])
def test_tops_checks_its_own_engine_in_cli_and_desktop(run_cli, monkeypatch, available):
    from hiro.cli import main

    monkeypatch.setattr(cmd_run, "_tops_search_available", lambda: available)
    monkeypatch.setattr(cmd_run, "exam_algo_problem", lambda **kw: pytest.fail("TOPS 不依赖 UINet"))
    code, result = run_cli("run", "start", "tops")
    assert code == 3
    assert ("gakumas_exam_rs" in result["data"]["pending"]["summary"]) is not available

    frames = []
    monkeypatch.setenv("HIRO_DESKTOP_START_PREVIEW", "1")
    monkeypatch.setattr(main, "emit", frames.append)
    assert main.main(["run", "start", "tops"]) == 3
    assert len(frames) == 1
    assert ("gakumas_exam_rs" in frames[0]["data"]["exam_warning"]) is not available
