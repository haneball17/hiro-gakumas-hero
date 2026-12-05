"""hiro plan set-slots：编成页「写入游戏」前改方案存进第几号（不重新选卡，12-02 编成页改版）。"""

import json

from hiro.brain import formation_plan as fp

IDOL = "i_card-kcna-3-019"


def _plan(**kw):
    p = {"version": fp.PLAN_VERSION, "created": "2026-12-02 16:05:30", "family": "hif",
         "idol": {"idol_card_id": IDOL, "name": "ガラクタロード"},
         "support": {"set": 18, "own": []}, "memory": {"set": 18, "chosen": []}, "notes": [],
         "written": {"hif": {"what": ["support", "memory"], "at": "2026-11-30 17:44:55",
                             "support_set": 18, "memory_set": 18}}}  # fmt: skip
    p.update(kw)
    return p


def _save(hiro_home, plan):
    from hiro.cli import paths

    hiro_home.mkdir(parents=True, exist_ok=True)
    fp.save_plan(paths.plan_path(hiro_home).parent, plan, "hif")


def test_changes_set_and_forgets_written_part(run_cli, hiro_home):
    from hiro.cli import paths

    _save(hiro_home, _plan())
    code, env = run_cli("plan", "set-slots", "--mode", "hif", "--memory-set", "17")
    assert code == 0, env
    assert env["data"]["changed"] is True
    assert env["data"]["memory"]["set"] == 17 and env["data"]["support"]["set"] == 18
    root = paths.plan_path(hiro_home).parent
    for p in (paths.plan_path(hiro_home), fp.plan_key_path(root, IDOL, "hif")):  # 当前方案和按卡存的那份都改
        plan = json.loads(p.read_text(encoding="utf-8"))
        assert plan["memory"]["set"] == 17, p
        assert plan["written"]["hif"]["what"] == ["support"], p  # 回忆换了号：要重写；支援卡没动
        assert plan["created"] == "2026-12-02 16:05:30"  # 不重新出方案


def test_summary_written_status():
    """编成页状态标签：写进了哪几样；旧格式方案（没有 version）给 None，界面不画「还没写进游戏」。"""
    from hiro.cli.cmd_plan import summarize

    assert summarize(_plan())["written"] == {"what": ["memory", "support"], "at": "2026-11-30 17:44:55"}
    assert summarize(_plan(written={}))["written"] == {"what": [], "at": None}
    legacy = _plan()
    del legacy["version"]
    assert summarize(legacy)["written"] is None


def test_same_set_is_noop(run_cli, hiro_home):
    from hiro.cli import paths

    _save(hiro_home, _plan())
    before = paths.plan_path(hiro_home).read_text(encoding="utf-8")
    code, env = run_cli("plan", "set-slots", "--mode", "hif", "--support-set", "18", "--memory-set", "18")
    assert code == 0 and env["data"]["changed"] is False
    assert paths.plan_path(hiro_home).read_text(encoding="utf-8") == before


def test_rejects_other_mode_bad_number_and_missing_plan(run_cli, hiro_home):
    code, env = run_cli("plan", "set-slots", "--mode", "hif", "--support-set", "3")
    assert code != 0 and env["error"]["code"] == "no_plan"
    _save(hiro_home, _plan())
    code, env = run_cli("plan", "set-slots", "--mode", "nia", "--support-set", "3")
    assert code != 0 and env["error"]["code"] == "wrong_mode"
    code, env = run_cli("plan", "set-slots", "--mode", "hif", "--support-set", "21")
    assert code != 0 and env["error"]["code"] == "bad_slot"
    code, env = run_cli("plan", "set-slots", "--mode", "hif")
    assert code != 0 and env["error"]["code"] == "no_slot"


def test_plan_without_set_gets_one(run_cli, hiro_home):
    """生成时没定编成号的方案：在写入那里选了号就补上。"""
    _save(hiro_home, _plan(support={"set": None, "own": []}, memory={"set": None, "chosen": []}, written={}))
    code, env = run_cli("plan", "set-slots", "--mode", "hif", "--support-set", "19", "--memory-set", "19")
    assert code == 0, env
    assert (env["data"]["support"]["set"], env["data"]["memory"]["set"]) == (19, 19)


def test_summary_mode_matches_family_and_unmarked_plan_has_no_written():
    """界面判断方案属于哪个模式、写入状态都按 plan_family（先看 family，再按 mode 推）；没标模式的方案不画写入状态。"""
    from hiro.cli.cmd_plan import summarize

    assert summarize(_plan())["mode"] == "hif"  # 只有 family、没有 mode
    unmarked = _plan()
    del unmarked["family"]
    assert summarize(unmarked)["mode"] is None and summarize(unmarked)["written"] is None


def test_formation_rejects_slot_out_of_range(run_cli, hiro_home):
    code, env = run_cli("plan", "formation", "--idol", IDOL, "--mode", "hif", "--support-set", "25")
    assert code != 0 and env["error"]["code"] == "bad_slot"
