"""开局前准备里升级支援卡（N278 PR 5，hiro.runtime.prepare_start --upgrade）：回首页之后、读 / 写编成之前做；
编成已经写好也要做（不挂在「有没写的编成」里）。升好的卡把方案里的等级改成新等级，并给信息库补一份支援卡快照（来源 support_upgrade），
下次出方案、开局检查不会再按旧等级问。没给 --upgrade 时什么都不做（开关在开局检查那一层，PR 3）。"""

import json

from hiro.produce import support_upgrade as up
from hiro.runtime import prepare_start as ps

import pytest

KOTONE = "i_card-fktn-3-000"
A, B = "s_card-3-0079", "s_card-2-0002"
COST = {(A, 1, 40): 75_900, (B, 20, 50): 30_000}


@pytest.fixture(autouse=True)
def _old_rule(monkeypatch):
    monkeypatch.setenv("HIRO_FORMATION_RESERVED", "0")
    monkeypatch.setenv("HIRO_DEVICE", "dmm")  # 升级只在 DMM 上放开（support_upgrade.UPGRADE_DEVICES）


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HIRO_HOME", str(h))
    monkeypatch.setenv("HIRO_FORMATION_PLAN", str(h / "formation-plan.json"))
    from hiro.brain import support_upgrade

    monkeypatch.setattr(support_upgrade, "cost", lambda cid, now, target: COST.get((cid, now, target)))
    # 卡名：A 用主数据的名字，B 主数据查不到、用方案里记的
    monkeypatch.setattr(support_upgrade, "card_name", lambda cid: {A: "やっと見つけたぞ！"}.get(cid))
    return h


def _plan(home, *, written=True):
    from hiro.brain import formation_plan as fp

    own = [{"support_card_id": A, "name": "やっと見つけたぞ！", "level": 40, "level_now": 1, "level_reach": 40},
           {"support_card_id": B, "name": "B", "level": 50, "level_now": 20, "level_reach": 50},
           {"support_card_id": "s_card-3-0001", "name": "C", "level": 60, "level_now": 60, "level_reach": 60}]  # fmt: skip
    plan = {"version": fp.PLAN_VERSION, "created": "2026-12-10 10:00:00", "idol": {"idol_card_id": KOTONE, "name": "琴音"},
            "support": {"set": 4, "own": own, "method": "rate"}, "memory": {"set": 5}}  # fmt: skip
    if written:
        plan["written"] = {"hajime": {"what": ["memory", "support"]}}
    fp.save_plan(home, plan, "hajime")


def _inventory():
    from hiro.cli.cmd_info import import_inventory

    cards = {A: {"support_card_id": A, "name": "やっと見つけたぞ！", "level": 1, "breaks": 0, "rarity": "SSR"},
             B: {"support_card_id": B, "name": "B", "level": 20, "breaks": 4, "rarity": "SR"}}  # fmt: skip
    import_inventory("supports", {"cards": cards, "source": "list", "scanned_at": "2026-12-10 09:00:00"}, source="scan")


@pytest.fixture
def calls(monkeypatch):
    log = []
    monkeypatch.setattr(ps, "_survey", lambda mode, kinds=(): log.append(("survey",)) or {"sets": []})
    monkeypatch.setattr(ps, "_write", lambda mode, what=(), blank_only=(): log.append(("write",)) or 0)
    monkeypatch.setattr(ps, "_exec", lambda argv: log.append(("exec",)) or 0)
    monkeypatch.setattr(ps, "_check_memory_freshness", lambda plan_path, home: None)
    monkeypatch.setattr(ps, "_go_home", lambda: log.append(("home",)))
    monkeypatch.setattr(ps, "_ensure_home", lambda: log.append(("ensure_home",)))
    return log


def _fake_run(log, result=None, stop=None):
    def run(items):
        log.append(("upgrade", [(i.card_id, i.level_now, i.target, i.pt, i.name) for i in items]))
        if stop is not None:
            raise stop
        return (
            result
            if result is not None
            else [{"support_card_id": i.card_id, "from": i.level_now, "to": i.target, "pt": i.pt} for i in items]
        )

    return run


def _saved(home):
    return json.loads((home / "formation-plan.json").read_text(encoding="utf-8"))


def test_upgrade_runs_even_when_formations_are_written(home, calls, monkeypatch, tmp_path):
    _plan(home, written=True)
    _inventory()
    monkeypatch.setattr(ps, "_run_upgrade", _fake_run(calls))
    out = tmp_path / "prepare.json"
    rc = ps.main(["--mode", "hajime", "--upgrade", f"{A}:40,{B}:50", "--out", str(out), "--", "x"])
    assert rc == 0
    assert [c[0] for c in calls] == ["ensure_home", "upgrade", "exec"]
    assert calls[1][1] == [(A, 1, 40, 75_900, "やっと見つけたぞ！"), (B, 20, 50, 30_000, "B")]
    own = {o["support_card_id"]: o for o in _saved(home)["support"]["own"]}
    assert (own[A]["level_now"], own[A]["level"]) == (40, 40) and (own[B]["level_now"], own[B]["level"]) == (50, 50)
    assert _saved(home)["written"]["hajime"]["what"] == ["memory", "support"]  # 写过的记录不动
    from hiro.brain import support_upgrade

    assert support_upgrade.upgrade_items(_saved(home)["support"]) == []  # 下次不再问
    from hiro.cli.store import open_store

    meta, rows = open_store().latest("supports")
    assert meta["source"] == "support_upgrade"
    assert {r["id"]: r["level"] for r in rows} == {A: 40, B: 50}
    assert {r["id"]: r["breaks"] for r in rows} == {A: 0, B: 4}
    rec = json.loads(out.read_text(encoding="utf-8"))
    assert [(d["support_card_id"], d["to"]) for d in rec["upgraded"]] == [(A, 40), (B, 50)]


def test_upgrade_before_survey_and_write(home, calls, monkeypatch):
    """编成号没定、也没写：先升级，再读编成位、写编成（只回一次首页）。"""
    from hiro.brain import formation_plan as fp

    _plan(home, written=False)
    plan = fp.load(home / "formation-plan.json")
    plan["support"]["set"] = plan["memory"]["set"] = None
    fp.save_plan(home, plan, "hajime")
    monkeypatch.setattr(ps, "_run_upgrade", _fake_run(calls))
    ps.main(["--mode", "hajime", "--upgrade", f"{A}:40", "--", "x"])
    assert [c[0] for c in calls][:3] == ["ensure_home", "upgrade", "survey"]
    assert [c[0] for c in calls].count("ensure_home") == 1


def test_no_upgrade_flag_does_nothing(home, calls, monkeypatch):
    _plan(home, written=True)
    monkeypatch.setattr(ps, "_run_upgrade", _fake_run(calls))
    assert ps.main(["--mode", "hajime", "--", "x"]) == 0
    assert [c[0] for c in calls] == ["exec"]


def test_pt_short_stops_with_exit_8(home, calls, monkeypatch, capsys):
    _plan(home)
    monkeypatch.setattr(
        ps, "_run_upgrade", _fake_run(calls, stop=up.UpgradeStop(up.pt_short_message(105_900, 1_000), up.PT_SHORT_EXIT))
    )
    rc = ps.main(["--mode", "hajime", "--upgrade", f"{A}:40,{B}:50", "--", "x"])
    assert rc == 8
    assert not [c for c in calls if c[0] in ("exec", "write", "survey")]
    assert "支援卡强化 Pt 不够：要 105,900，持有 1,000" in capsys.readouterr().out
    own = {o["support_card_id"]: o for o in _saved(home)["support"]["own"]}
    assert own[A]["level_now"] == 1  # 一张都没升：方案不动


def test_stop_after_first_card_records_what_was_upgraded(home, calls, monkeypatch, capsys):
    _plan(home)
    _inventory()
    stop = up.UpgradeStop("库存过期，请重扫支援卡：B 方案里是 Lv20，游戏里是 Lv25，没有升级")
    stop_done = [{"support_card_id": A, "from": 1, "to": 40, "pt": 75_900}]

    def run(items):
        calls.append(("upgrade",))
        stop.done = stop_done
        raise stop

    monkeypatch.setattr(ps, "_run_upgrade", run)
    rc = ps.main(["--mode", "hajime", "--upgrade", f"{A}:40,{B}:50", "--", "x"])
    assert rc == up.UPGRADE_FAIL_EXIT == 9
    assert "库存过期，请重扫支援卡" in capsys.readouterr().out
    own = {o["support_card_id"]: o for o in _saved(home)["support"]["own"]}
    assert own[A]["level_now"] == 40 and own[B]["level_now"] == 20
    from hiro.cli.store import open_store

    meta, rows = open_store().latest("supports")
    assert meta["source"] == "support_upgrade" and {r["id"]: r["level"] for r in rows} == {A: 40, B: 20}


def test_device_error_after_first_card_still_records_it(home, calls, monkeypatch):
    """升好第 1 张后设备断了（不是 UpgradeStop）：异常照原样往上抛，但先把 .done 里升好的卡记进方案和库存。"""
    from hiro.devices.base import DeviceUnavailable

    _plan(home)
    _inventory()
    err = DeviceUnavailable("测试：设备断了")

    def run(items):
        calls.append(("upgrade",))
        err.done = [{"support_card_id": A, "from": 1, "to": 40, "pt": 75_900}]  # type: ignore[attr-defined]
        raise err

    monkeypatch.setattr(ps, "_run_upgrade", run)
    with pytest.raises(DeviceUnavailable):
        ps.main(["--mode", "hajime", "--upgrade", f"{A}:40,{B}:50", "--", "x"])
    own = {o["support_card_id"]: o for o in _saved(home)["support"]["own"]}
    assert own[A]["level_now"] == 40 and own[B]["level_now"] == 20


def test_card_not_in_plan_stops_before_touching_the_game(home, calls, monkeypatch, capsys):
    _plan(home)
    monkeypatch.setattr(ps, "_run_upgrade", _fake_run(calls))
    rc = ps.main(["--mode", "hajime", "--upgrade", "s_card-3-0999:40", "--", "x"])
    assert rc == up.UPGRADE_FAIL_EXIT
    assert not [c for c in calls if c[0] in ("upgrade", "exec", "ensure_home")]
    assert "s_card-3-0999" in capsys.readouterr().out


@pytest.mark.parametrize("device", ["mumu", "maatools", "adb"])
def test_upgrade_only_on_verified_devices(home, calls, monkeypatch, capsys, device):
    """长按开详情页只在 DMM 上实机验过（Mac 上点卡会直接放进编成格；长按要是被当成点击，编成就被改了）：
    别的设备停下说明，不回首页、不碰游戏。"""
    _plan(home)
    monkeypatch.setenv("HIRO_DEVICE", device)
    monkeypatch.setattr(ps, "_run_upgrade", _fake_run(calls))
    rc = ps.main(["--mode", "hajime", "--upgrade", f"{A}:40", "--", "x"])
    assert rc == up.UPGRADE_FAIL_EXIT
    assert calls == []
    assert "只在 Windows DMM 上实机验过" in capsys.readouterr().out


def test_bad_upgrade_arg_is_usage_error(home, calls, monkeypatch):
    _plan(home)
    monkeypatch.setattr(ps, "_run_upgrade", _fake_run(calls))
    assert ps.main(["--mode", "hajime", "--upgrade", f"{A}", "--", "x"]) == 2
    assert not [c for c in calls if c[0] in ("upgrade", "exec")]


def test_skipped_card_already_at_target_is_recorded(home, calls, monkeypatch):
    """游戏里已经是目标等级（跳过、没花 Pt）：方案和库存也按游戏里的等级记。"""
    _plan(home)
    _inventory()
    res = [{"support_card_id": A, "from": 40, "to": 40, "pt": 0, "skipped": "already"}]
    monkeypatch.setattr(ps, "_run_upgrade", _fake_run(calls, result=res))
    assert ps.main(["--mode", "hajime", "--upgrade", f"{A}:40", "--", "x"]) == 0
    own = {o["support_card_id"]: o for o in _saved(home)["support"]["own"]}
    assert own[A]["level_now"] == 40
