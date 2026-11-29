"""固定编成位 18–20（11-29 用户本人定）：开局要写编成时一律写进支援卡 / 回忆编成 18–20 号，允许覆盖里面原来的卡，
不再停下问、不再二次确认；确认卡「开局前」一行写明写进几号、原来的卡会被换掉。设置里关掉（formation_any_slot）回到原来的做法。"""

import json

import pytest

KOTONE, KOTONE_SKIN = "i_card-fktn-3-000", "i_card-skin-fktn-3-000"
SAKI = "i_card-hski-3-000"


@pytest.fixture(autouse=True)
def _setup(monkeypatch):
    from hiro.cli import cmd_run

    monkeypatch.setattr(cmd_run, "exam_algo_problem", lambda: None)
    monkeypatch.setattr(cmd_run, "_check_memory_freshness", lambda plan_path, home: None)
    monkeypatch.delenv("HIRO_FORMATION_RESERVED", raising=False)
    monkeypatch.delenv("HIRO_AUTO_FORMATION", raising=False)


def _plan(home, sets=(None, None), written=None, idol=KOTONE, name="世界一可愛い私", at="2026-11-29 10:00:00"):
    from hiro.brain import formation_plan as fp

    plan = {
        "version": fp.PLAN_VERSION,
        "created": "2026-11-29 09:00:00",
        "idol": {"idol_card_id": idol, "name": name},
        "support": {"set": sets[0], "own": [{"support_card_id": "s_card-3-0001"}]},
        "memory": {"set": sets[1], "cards": ["p_card-01-act-2_001"]},
    }
    if written:
        plan["written"] = {"hajime": {"what": list(written), "at": at, "support_set": sets[0], "memory_set": sets[1]}}
    home.mkdir(parents=True, exist_ok=True)
    fp.save_plan(home, plan, "hajime")


def _formations(support, memory, mode="hajime"):
    from hiro.cli.store import open_store

    rows = [{"mode": mode, "kind": "support", "set": n, "filled": f, "cards": []} for n, f in support.items()]
    rows += [{"mode": mode, "kind": "memory", "set": n, "filled": f, "cards": []} for n, f in memory.items()]
    open_store().save_snapshot("formations", rows, "test")


def _saved(home, idol=KOTONE):
    return json.loads((home / "plans" / "hajime" / f"{idol}.json").read_text(encoding="utf-8"))


def _start(run_cli, *extra):
    code, env = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN, *extra)
    assert code == 3, env  # 出开局确认卡（待确认），不是报错
    return env["data"]["pending"]


def test_on_by_default_writes_into_18_without_reading(run_cli, hiro_home):
    """没读过编成位也不进游戏先读：直接定 18 号，确认卡写明原来的卡会被换掉。"""
    _plan(hiro_home)
    pend = _start(run_cli)
    assert pend["args"]["prepare"] is True
    note = pend["args"]["prepare_note"]
    assert "支援卡编成 18 号" in note and "回忆编成 18 号" in note and "原来的卡会被换掉" in note
    assert "先读取" not in note
    per = _saved(hiro_home)
    assert per["support"]["set"] == 18 and per["memory"]["set"] == 18


def test_all_full_no_longer_stops(run_cli, hiro_home):
    """1–20 号全满（G1 11-29 13:01 停下的那种）：不报 formations_full，直接覆盖 18 号。"""
    _plan(hiro_home)
    _formations(dict.fromkeys(range(1, 21), 6), dict.fromkeys(range(1, 21), 4))
    pend = _start(run_cli)
    assert pend["args"]["prepare"] is True and "overwrite" not in pend["args"]
    assert _saved(hiro_home)["support"]["set"] == 18


def test_prefers_blank_reserved_slot_from_last_scan(run_cli, hiro_home):
    _plan(hiro_home)
    _formations({18: 6, 19: 6, 20: 0}, {18: 4, 19: 0, 20: 0})
    pend = _start(run_cli)
    per = _saved(hiro_home)
    assert per["support"]["set"] == 20 and per["memory"]["set"] == 19
    assert "支援卡编成 20 号（空位）" in pend["args"]["prepare_note"]


def test_old_unwritten_slot_moves_into_reserved(run_cli, hiro_home):
    """方案里是以前挑的 7 号、还没写进游戏：改挑 18–20，不去写 7 号。"""
    _plan(hiro_home, sets=(7, 7))
    _start(run_cli)
    per = _saved(hiro_home)
    assert per["support"]["set"] == 18 and per["memory"]["set"] == 18


def test_written_plan_outside_reserved_is_left_alone(run_cli, hiro_home):
    _plan(hiro_home, sets=(7, 7), written=("memory", "support"))
    pend = _start(run_cli)
    assert not pend["args"].get("prepare")


def test_skips_slot_another_idol_is_using(run_cli, hiro_home):
    """18 号写着别的偶像的方案：先用没人占着的 19 号，免得下一局那位偶像还得重写。"""
    _plan(hiro_home, sets=(18, 18), written=("memory", "support"), idol=SAKI, name="咲季")
    _plan(hiro_home)
    _start(run_cli)
    assert _saved(hiro_home)["support"]["set"] == 19


def test_all_reserved_held_takes_oldest(run_cli, hiro_home):
    for n, (idol, at) in zip(
        (18, 19, 20), (("i_card-a", "11-29 03:00"), ("i_card-b", "11-28 03:00"), ("i_card-c", "11-29 01:00"))
    ):
        _plan(hiro_home, sets=(n, n), written=("memory", "support"), idol=idol, name=idol, at=f"2026-{at}:00")
    _plan(hiro_home)
    _start(run_cli)
    assert _saved(hiro_home)["support"]["set"] == 19


def test_named_overwrite_still_honoured(run_cli, hiro_home):
    """玩家在对话里点名「回忆 13 号可以覆盖」：照用 13 号，支援卡照样写 18 号。"""
    _plan(hiro_home)
    pend = _start(run_cli, "--overwrite", "memory=13")
    assert pend["args"]["overwrite"] == "memory=13"
    assert "回忆编成 13 号" in pend["args"]["prepare_note"] and "支援卡编成 18 号" in pend["args"]["prepare_note"]


def test_settings_switch_off_restores_old_rule(run_cli, hiro_home):
    """设置里关掉「开局用固定编成位 18–20」：回到挑空位、都满了停下问。"""
    _plan(hiro_home)
    (hiro_home / "settings.json").write_text(json.dumps({"formation_any_slot": True}), encoding="utf-8")
    _formations(dict.fromkeys(range(1, 21), 6), dict.fromkeys(range(1, 21), 4))
    _code, env = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN)
    assert env["error"]["code"] == "formations_full"


def test_env_overrides_settings(monkeypatch, hiro_home):
    from hiro.brain import formation_plan as fp

    hiro_home.mkdir(parents=True, exist_ok=True)
    assert fp.reserved_on(hiro_home) is True
    (hiro_home / "settings.json").write_text(json.dumps({"formation_any_slot": True}), encoding="utf-8")
    assert fp.reserved_on(hiro_home) is False
    monkeypatch.setenv("HIRO_FORMATION_RESERVED", "1")
    assert fp.reserved_on(hiro_home) is True


def test_mark_written_releases_other_idols_record(hiro_home):
    """琴音的方案写进 18 号后，咲季方案里「写在 18 号」的记录作废：下次咲季开局会重写，不会拿琴音的编成开局。"""
    from hiro.brain import formation_plan as fp
    from hiro.cli import paths

    _plan(hiro_home, sets=(18, 19), written=("memory", "support"), idol=SAKI, name="咲季")
    _plan(hiro_home, sets=(18, 20))
    fp.mark_written(paths.plan_path(hiro_home), "hajime", ("support", "memory"))
    saki = _saved(hiro_home, SAKI)
    assert saki["written"]["hajime"]["what"] == ["memory"]  # 回忆在 19 号，琴音写的是 20 号：不受影响
    assert fp.unwritten(saki, "hajime") == ["support"]
    assert sorted(_saved(hiro_home)["written"]["hajime"]["what"]) == ["memory", "support"]


def test_partial_write_still_releases_other_idols_record(hiro_home):
    """#227 CodeRabbit：琴音的支援卡写进 18 号、回忆写到一半失败（mark_written 没跑）：咲季方案里「支援卡写在 18 号」
    也已作废，下次咲季开局会重写支援卡，不会拿琴音的卡开局。"""
    from hiro.brain import formation_plan as fp

    _plan(hiro_home, sets=(18, 18), written=("memory", "support"), idol=SAKI, name="咲季")
    _plan(hiro_home, sets=(18, 19))
    fp.claim_slot(hiro_home, "hajime", KOTONE, "support", 18)  # 写编成动手改支援卡 18 号的格子
    # 回忆没写完：没有 claim_slot("memory", 19)、也没有 mark_written
    saki = _saved(hiro_home, SAKI)
    assert fp.unwritten(saki, "hajime") == ["support"]  # 回忆 18 号琴音没碰，咲季照旧算写着
    assert 18 in fp.recorded_slots(hiro_home, "hajime", "support")
    assert fp.unwritten(_saved(hiro_home), "hajime") == ["support", "memory"]


def test_claim_slot_undo_only_for_new_record(hiro_home):
    from hiro.brain import formation_plan as fp

    hiro_home.mkdir(parents=True, exist_ok=True)
    undo = fp.claim_slot(hiro_home, "hajime", KOTONE, "memory", 20)
    assert undo is not None and 20 in fp.recorded_slots(hiro_home, "hajime", "memory")
    undo()
    assert 20 not in fp.recorded_slots(hiro_home, "hajime", "memory")
    fp.record_slots(hiro_home, "hajime", {"memory": 19})
    assert fp.claim_slot(hiro_home, "hajime", KOTONE, "memory", 19) is None


def test_inherited_reserved_slot_is_repicked(run_cli, hiro_home):
    """#227 review：新偶像的方案沿用了上一份方案的 18 号（还没写进游戏）：照样按挑号顺序挑，18 号写着咲季就用 19 号。"""
    _plan(hiro_home, sets=(18, 18), written=("memory", "support"), idol=SAKI, name="咲季")
    _plan(hiro_home, sets=(18, 18))
    _start(run_cli)
    per = _saved(hiro_home)
    assert per["support"]["set"] == 19 and per["memory"]["set"] == 19


def test_note_says_which_slot_is_replaced(run_cli, hiro_home):
    """#227 review：点名覆盖的号照实写「你同意覆盖」；都是空位时不写「原来的卡会被换掉」。"""
    _plan(hiro_home)
    _formations({18: 0, 19: 0, 20: 0}, {18: 0, 19: 0, 20: 0})
    note = _start(run_cli, "--overwrite", "memory=13")["args"]["prepare_note"]
    assert "回忆编成 13 号（你同意覆盖，原来的卡会被换掉）" in note and "支援卡编成 18 号（空位）" in note
    assert "固定编成位，原来的卡会被换掉" not in note
