"""N278 PR 3：开局检查里问玩家「发现了更好的支援卡，是否将支援卡升级？」（开关 HIRO_SUPPORT_UPGRADE_ASK；PR 6 起缺省开，=0 关）。

推荐率方案里有自有卡现在等级 < 不用重复卡能升到的等级（level_reach），开局又没带 --support-upgrade：不出开局确认卡，
报 support_upgrade_ask，error.data 带要升级的卡、合计 Pt 和能直接重发的开局参数。玩家选了以后带 --support-upgrade 重发：
- no：按现在的等级重排方案（编成号沿用原方案的）、存盘，确认卡「开局前」写明没升级；
- yes：方案不动，强制开局前准备，确认卡写明升哪几张、约多少 Pt，任务把 --upgrade 传给 prepare_start（PR 5 起在开局前真的升级）。"""

import json
import logging
from pathlib import Path

import pytest

KOTONE, KOTONE_SKIN = "i_card-fktn-3-000", "i_card-skin-fktn-3-000"
DATA = Path(__file__).parent / "data"
ASK = "发现了更好的支援卡，是否将支援卡升级？"
NO_NOTE = "没有升级支援卡：按现在的等级重排了方案"
PT = {"s_card-3-0001": 207700, "s_card-2-0002": 15520}


@pytest.fixture(autouse=True)
def _setup(monkeypatch):
    from hiro.brain import support_upgrade
    from hiro.cli import cmd_run

    monkeypatch.setattr(cmd_run, "exam_algo_problem", lambda: None)
    monkeypatch.setattr(cmd_run, "_check_memory_freshness", lambda plan_path, home: None)
    monkeypatch.delenv("HIRO_FORMATION_RESERVED", raising=False)
    monkeypatch.delenv("HIRO_AUTO_FORMATION", raising=False)
    monkeypatch.delenv("HIRO_SUPPORT_SET", raising=False)
    monkeypatch.delenv("HIRO_MEMORY_SET", raising=False)
    monkeypatch.delenv("HIRO_SUPPORT_UPGRADE_ASK", raising=False)
    monkeypatch.setenv("HIRO_DEVICE", "dmm")  # 自动升级实机验过的设备（produce.support_upgrade.UPGRADE_DEVICES）
    monkeypatch.setattr(support_upgrade, "_card", lambda cid: None)  # 稀有度按卡号认
    monkeypatch.setattr(support_upgrade, "cost", lambda cid, now, target: PT.get(cid))


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("HIRO_SUPPORT_UPGRADE_ASK", "1")


def _own(levels=((1, 60), (20, 40), (60, 60))):
    ids = ("s_card-3-0001", "s_card-2-0002", "s_card-3-0003")
    names = ("甲", "乙", "丙")
    return [
        {"support_card_id": cid, "name": n, "attr": "Da", "level": now, "level_now": now, "level_reach": reach}
        for cid, n, (now, reach) in zip(ids, names, levels)
    ]


def _plan(home, *, own=None, method="rate", levels=None, sets=(18, 19), written=True, idol=KOTONE):
    from hiro.brain import formation_plan as fp

    sup = {"set": sets[0], "own": _own() if own is None else own}
    if method:
        sup["method"] = method
    if levels:
        sup["levels"] = levels
    plan = {
        "version": fp.PLAN_VERSION,
        "created": "2026-12-10 09:00:00",
        "idol": {"idol_card_id": idol, "name": "世界一可愛い私"},
        "mode": "produce-003",
        "support": sup,
        "memory": {"set": sets[1], "cards": ["p_card-01-act-2_001"]},
    }
    if written:
        plan["written"] = {"hajime": {"what": ["memory", "support"], "at": "2026-12-10 09:30:00",
                                      "support_set": sets[0], "memory_set": sets[1]}}  # fmt: skip
    home.mkdir(parents=True, exist_ok=True)
    return fp.save_plan(home, plan, "hajime")


def _saved(home, idol=KOTONE):
    return json.loads((home / "plans" / "hajime" / f"{idol}.json").read_text(encoding="utf-8"))


def _pending_view(env):
    """去掉每次都不一样的 id / 过期时间，比较两次出卡是否一样。"""
    p = dict(env["data"]["pending"])
    p.pop("id", None)
    p.pop("expires_at", None)
    return {**env["data"], "pending": p, "message": None}


@pytest.fixture
def fake_build(monkeypatch, run_cli):
    """formation_plan.build 换成假的：记下参数；support_levels="now" 出一份只用满级卡的方案（不升级就不用 Lv1 卡）。
    make_plan 本身照跑（读信息库库存、存盘、设为当前方案）。"""
    import hiro.brain.formation_plan as fp

    seen = []

    def build(idol, **kw):
        seen.append(kw)
        now = kw.get("support_levels") == "now"
        own = _own(((60, 60), (40, 40), (60, 60))) if now else _own()
        sup = {"set": kw.get("support_set"), "own": own, "method": "rate"}
        if now:
            sup["levels"] = "now"
        return {
            "version": fp.PLAN_VERSION,
            "created": "2026-12-10 10:00:00",
            "idol": {"idol_card_id": KOTONE, "name": "世界一可愛い私"},
            "mode": kw.get("mode"),
            "support": sup,
            "memory": {"set": kw.get("memory_set"), "cards": ["p_card-01-act-2_001"]},
        }

    monkeypatch.setattr(fp, "build", build)
    code, env = run_cli("info", "import", "--kind", "supports", str(DATA / "support-inventory.json"))
    assert code == 0, env
    return seen


# ---------------------------------------------------------------- 开关缺省开（PR 6，DMM 实机验收 12-10 通过后）
@pytest.mark.parametrize("value", [None, "", "1", " true "])
def test_switch_on_by_default(run_cli, hiro_home, monkeypatch, value):
    if value is not None:
        monkeypatch.setenv("HIRO_SUPPORT_UPGRADE_ASK", value)
    _plan(hiro_home)
    code, env = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN)
    assert code != 3 and env["error"]["code"] == "support_upgrade_ask", env


# ---------------------------------------------------------------- 开关关着（=0）：和以前一样
@pytest.mark.parametrize("value", ["0", "false", "off", " OFF ", "no"])
def test_switch_off_starts_as_before(run_cli, hiro_home, monkeypatch, value):
    monkeypatch.setenv("HIRO_SUPPORT_UPGRADE_ASK", value)
    path = _plan(hiro_home)
    before = path.read_bytes()
    code, env = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN)
    assert code == 3, env
    args = env["data"]["pending"]["args"]
    assert not args.get("prepare_upgrade") and not args.get("support_upgrade") and not args.get("prepare")
    assert path.read_bytes() == before


def test_switch_off_ignores_choice_byte_identical(run_cli, hiro_home, monkeypatch):
    """=0 关掉时带了 --support-upgrade（开关在问完以后被关掉）：当没带，出的确认卡和不带时一模一样，方案文件不动。
    不支持自动升级的设备上 --support-upgrade yes 也当没带（开关关着不拦）。"""
    monkeypatch.setenv("HIRO_SUPPORT_UPGRADE_ASK", "0")
    path = _plan(hiro_home, written=False)
    _c, plain = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN)
    before = path.read_bytes()
    for device in ("dmm", "maatools"):
        monkeypatch.setenv("HIRO_DEVICE", device)
        for choice in ("yes", "no"):
            code, env = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN, "--support-upgrade", choice)
            assert code == 3, env
            assert _pending_view(env) == _pending_view(plain)
            assert path.read_bytes() == before


# ---------------------------------------------------------------- 还不能自动升级的设备（不在 UPGRADE_DEVICES）
# 手动升级、重扫支援卡不会改已有方案里的 level_now：不在「编成方案」页重新生成，下次开局照样问（PR 6 review 问题 1）
UNSUPPORTED = (
    "这台设备还不能自动升级支援卡，请到游戏里手动升级后重扫支援卡，并在「编成方案」页重新生成方案，或选「不升级」"
)


@pytest.mark.parametrize("device", ["dmm", "auto_win32"])
def test_ask_marks_device_supported(run_cli, hiro_home, monkeypatch, device):
    """桌面版在 Windows 上不设 HIRO_DEVICE（auto 解析成 dmm）是用得最多的路径，也要算能升级（PR 6 review 问题 2）。"""
    import sys

    if device == "auto_win32":
        monkeypatch.delenv("HIRO_DEVICE", raising=False)
        monkeypatch.setattr(sys, "platform", "win32")
    _plan(hiro_home)
    _c, env = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN)
    data = env["error"]["data"]
    assert data["upgrade_supported"] is True and "upgrade_reason" not in data


@pytest.mark.parametrize("device", ["maatools", "mumu", "auto_darwin"])
def test_unsupported_device_still_asks_with_reason(run_cli, hiro_home, monkeypatch, device):
    import sys

    if device == "auto_darwin":
        monkeypatch.delenv("HIRO_DEVICE", raising=False)
        monkeypatch.setattr(sys, "platform", "darwin")
    else:
        monkeypatch.setenv("HIRO_DEVICE", device)
    _plan(hiro_home)
    code, env = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN)
    assert code != 3 and env["error"]["code"] == "support_upgrade_ask", env
    data = env["error"]["data"]
    assert data["upgrade_supported"] is False and data["upgrade_reason"] == UNSUPPORTED
    assert "「编成方案」页重新生成方案" in env["error"]["hint"], env["error"]["hint"]
    assert [i["support_card_id"] for i in data["items"]] == ["s_card-3-0001", "s_card-2-0002"]


def test_unsupported_device_rejects_yes_up_front(run_cli, hiro_home, monkeypatch):
    from hiro.cli import pending

    monkeypatch.setenv("HIRO_DEVICE", "maatools")
    path = _plan(hiro_home)
    before = path.read_bytes()
    code, env = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN, "--support-upgrade", "yes")
    assert code == 2 and env["ok"] is False, env
    err = env["error"]
    assert err["code"] == "support_upgrade_unsupported" and err["message"] == UNSUPPORTED, err
    assert "「编成方案」页重新生成方案" in err["hint"], err
    assert pending.listing() == [] and path.read_bytes() == before


def test_unsupported_device_no_still_replans(run_cli, hiro_home, monkeypatch, fake_build):
    monkeypatch.setenv("HIRO_DEVICE", "maatools")
    _plan(hiro_home)
    code, env = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN, "--support-upgrade", "no")
    assert code == 3, env
    assert fake_build[-1]["support_levels"] == "now"


# ---------------------------------------------------------------- 开关开着：问
def test_asks_with_items_and_reissue_args(run_cli, hiro_home, on):
    from hiro.cli import pending

    path = _plan(hiro_home)
    before = path.read_bytes()
    code, env = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN, "--difficulty", "pro", "--boost", "on")
    assert code != 3 and env["ok"] is False, env
    err = env["error"]
    assert err["code"] == "support_upgrade_ask" and err["message"] == ASK and err["hint"]
    data = err["data"]
    assert data["items"] == [
        {"support_card_id": "s_card-3-0001", "name": "甲", "rarity": "SSR", "level_now": 1, "level_target": 60,
         "pt": 207700},
        {"support_card_id": "s_card-2-0002", "name": "乙", "rarity": "SR", "level_now": 20, "level_target": 40,
         "pt": 15520},
    ]  # fmt: skip
    assert data["pt_total"] == 223220 and data["pt_have"] is None
    assert data["args"] == ["hajime", "--idol", KOTONE_SKIN, "--difficulty", "pro", "--boost", "on"]
    assert pending.listing() == []  # 不出开局确认卡
    assert path.read_bytes() == before


def test_reissue_args_roundtrip(run_cli, hiro_home, on):
    """data.args 加上 --support-upgrade 能直接重发；args 里不带 run start、不带 --support-upgrade。"""
    _plan(hiro_home)
    _c, env = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN, "--exam-search", "none", "--no-llm")
    args = env["error"]["data"]["args"]
    assert args[:1] == ["hajime"] and "--support-upgrade" not in args and "--no-llm" in args
    code, env = run_cli("run", "start", *args, "--support-upgrade", "yes")
    assert code == 3, env
    a = env["data"]["pending"]["args"]
    assert a["no_llm"] is True and a["exam_search"] == "none"


def test_pt_total_unknown_when_any_card_unknown(run_cli, hiro_home, on, monkeypatch):
    from hiro.brain import support_upgrade

    monkeypatch.setattr(support_upgrade, "cost", lambda cid, now, target: None)
    _plan(hiro_home)
    _c, env = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN)
    data = env["error"]["data"]
    assert data["pt_total"] is None and [i["pt"] for i in data["items"]] == [None, None]


def test_new_plan_made_at_start_also_asks(run_cli, hiro_home, on, fake_build):
    """这张卡在这个模式还没有方案：开局检查自动出一份（按能升到的等级排），出完同样要问。"""
    code, env = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN)
    assert code != 3 and env["error"]["code"] == "support_upgrade_ask", env
    assert fake_build[-1]["support_levels"] == "reach"
    assert [i["support_card_id"] for i in env["error"]["data"]["items"]] == ["s_card-3-0001", "s_card-2-0002"]


# ---------------------------------------------------------------- 跳过
@pytest.mark.parametrize(
    "case",
    ["method_value", "levels_now", "no_items", "support_set_env", "memory_only_given_still_asks"],
)
def test_skip_conditions(run_cli, hiro_home, on, monkeypatch, case):
    if case == "method_value":
        _plan(hiro_home, method=None)
    elif case == "levels_now":
        _plan(hiro_home, levels="now")  # 玩家上次已经选了不升级
    elif case == "no_items":
        _plan(hiro_home, own=_own(((60, 60), (40, 40), (60, 60))))
    elif case == "support_set_env":
        _plan(hiro_home)
        monkeypatch.setenv("HIRO_SUPPORT_SET", "3")
    else:
        _plan(hiro_home)
    extra = ("--memory-set", "5") if case == "memory_only_given_still_asks" else ()
    code, env = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN, *extra)
    if case == "memory_only_given_still_asks":
        assert env["error"]["code"] == "support_upgrade_ask", env
        assert env["error"]["data"]["args"] == ["hajime", "--idol", KOTONE_SKIN, "--memory-set", "5"]
        return
    assert code == 3, env


def test_support_set_given_skips(run_cli, hiro_home, on):
    _plan(hiro_home)
    code, env = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN, "--support-set", "3")
    assert code == 3, env


def test_hif_main_skips(run_cli, hiro_home, on):
    _plan(hiro_home)
    code, env = run_cli("run", "start", "hif", "--mode", "main")
    assert code == 3, env


def test_formation_plan_env_elsewhere_skips(run_cli, hiro_home, on, tmp_path, monkeypatch):
    other = tmp_path / "other-plan.json"
    _plan(hiro_home)
    other.write_bytes((hiro_home / "formation-plan.json").read_bytes())
    monkeypatch.setenv("HIRO_FORMATION_PLAN", str(other))
    code, env = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN)
    assert code == 3, env


def test_choice_with_support_set_is_bad_args(run_cli, hiro_home, on):
    _plan(hiro_home)
    code, env = run_cli(
        "run", "start", "hajime", "--idol", KOTONE_SKIN, "--support-set", "3", "--support-upgrade", "no"
    )
    assert code == 2 and env["error"]["code"] == "bad_args", env
    assert "--support-upgrade" in env["error"]["message"] and "--support-set" in env["error"]["message"]


# ---------------------------------------------------------------- 不升级
def test_no_replans_by_current_level_and_confirm_card_survives(run_cli, hiro_home, on, fake_build, monkeypatch):
    _plan(hiro_home, sets=(18, 19))
    code, env = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN, "--support-upgrade", "no")
    assert code == 3, env
    kw = fake_build[-1]
    assert kw["support_levels"] == "now" and kw["support_set"] == 18 and kw["memory_set"] == 19
    assert kw["mode"] == "produce-003"  # 难度沿用原方案的（出方案时的 produce id）
    per = _saved(hiro_home)
    assert per["support"]["levels"] == "now" and "written" not in per
    pend = env["data"]["pending"]
    a = pend["args"]
    assert a["prepare"] is True and a["prepare_note"].startswith(NO_NOTE) and not a.get("prepare_upgrade")
    assert a["support_upgrade"] == "no"
    assert pend["plan"]["support"]["levels"] == "now"  # 确认卡按重排后的方案画
    assert NO_NOTE in pend["summary"]
    # 存盘在出卡之前：点确认时方案快照对得上，不报 plan_changed
    started = []
    monkeypatch.setattr(
        "hiro.cli.client.data", lambda op, body=None: started.append((op, body)) or {"job": {"id": "j1"}}
    )
    code, env = run_cli("confirm", pend["id"])
    assert code == 0 and env["ok"] is True, env
    assert "support_upgrade" not in started[0][1]["params"]  # 回答不进任务参数：再打一把要重新问
    # 之后再开局不再问（方案记着 levels=now）
    code, env = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN)
    assert code == 3, env


def test_no_keeps_source(run_cli, hiro_home, on, fake_build):
    """原方案是开局时自动出的（source=auto）：重排后照样记 auto。"""
    from hiro.brain import formation_plan as fp

    path = _plan(hiro_home)
    plan = fp.load(path)
    fp.save_plan(hiro_home, dict(plan, source="auto"), "hajime")
    code, env = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN, "--support-upgrade", "no")
    assert code == 3, env
    per = _saved(hiro_home)
    assert per["source"] == "auto" and per["support"]["levels"] == "now"


# ---------------------------------------------------------------- 升级
def test_yes_forces_prepare_with_upgrade_note(run_cli, hiro_home, on, tmp_path):
    from hiro.cli import jobs

    path = _plan(hiro_home)  # 编成已经写进游戏：原来不用准备
    before = path.read_bytes()
    code, env = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN, "--support-upgrade", "yes")
    assert code == 3, env
    pend = env["data"]["pending"]
    a = pend["args"]
    assert a["prepare"] is True and a["prepare_what"] == "support,memory"
    assert a["prepare_upgrade"] == "s_card-3-0001:60,s_card-2-0002:40"
    assert a["prepare_note"] == "把 甲 Lv1→60、乙 Lv20→40 升级（约 223,220 Pt）"
    assert "开局前：把 甲 Lv1→60、乙 Lv20→40 升级（约 223,220 Pt）" in pend["summary"]
    assert path.read_bytes() == before  # 方案不动
    argv = jobs.KINDS["hajime"].argv(a, tmp_path)
    i = argv.index("hiro.runtime.prepare_start")
    sep = argv.index("--", i)
    assert argv[argv.index("--upgrade", i) + 1] == "s_card-3-0001:60,s_card-2-0002:40" and argv.index("--upgrade") < sep


def test_yes_with_unwritten_plan_combines_notes(run_cli, hiro_home, on):
    _plan(hiro_home, sets=(None, None), written=False)
    code, env = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN, "--support-upgrade", "yes")
    assert code == 3, env
    note = env["data"]["pending"]["args"]["prepare_note"]
    assert note.startswith("把 甲 Lv1→60、乙 Lv20→40 升级（约 223,220 Pt）；") and "支援卡编成 18 号" in note


def test_yes_unknown_pt(run_cli, hiro_home, on, monkeypatch):
    from hiro.brain import support_upgrade

    monkeypatch.setattr(support_upgrade, "cost", lambda cid, now, target: None)
    _plan(hiro_home)
    _c, env = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN, "--support-upgrade", "yes")
    assert env["data"]["pending"]["args"]["prepare_note"] == "把 甲 Lv1→60、乙 Lv20→40 升级（要多少 Pt 查不到）"


def test_no_upgrade_flag_without_choice(tmp_path):
    from hiro.cli import jobs

    argv = jobs.KINDS["hajime"].argv({"idol": KOTONE, "prepare": True}, tmp_path)
    assert "--upgrade" not in argv


def test_prepare_start_upgrades_before_start(hiro_home, monkeypatch, caplog):
    """PR 5 起 prepare_start 真的升级（hiro.produce.support_upgrade，假设备的流程测试见 tests/test_support_upgrade_flow.py）：
    编成已写也要升；升完接着开局。这里只看参数接上了：卡、现在等级（方案里的）、目标、主数据消耗。"""
    from hiro.runtime import prepare_start as ps

    path = _plan(hiro_home)
    monkeypatch.setenv("HIRO_FORMATION_PLAN", str(path))
    monkeypatch.setenv("HIRO_DEVICE", "dmm")  # 升级只在 DMM 上放开
    for name in ("roster_reason", "locked_reason", "difficulty_locked"):
        monkeypatch.setattr(ps, name, lambda mode, inner: None)
    ran, ups = [], []
    monkeypatch.setattr(ps, "_exec", lambda argv: ran.append(argv) or 0)
    monkeypatch.setattr(ps, "_write", lambda *a, **k: pytest.fail("编成已写，不该再写"))
    monkeypatch.setattr(ps, "_ensure_home", lambda: None)
    monkeypatch.setattr(ps, "_run_upgrade", lambda items: ups.append([(i.card_id, i.level_now, i.target, i.pt) for i in items])
                        or [{"support_card_id": i.card_id, "from": i.level_now, "to": i.target, "pt": i.pt} for i in items])  # fmt: skip
    caplog.set_level(logging.INFO)
    opts = ps.argparse.Namespace(mode="hajime", what="support,memory", overwrite="", out=None,
                                 upgrade="s_card-3-0001:60,s_card-2-0002:40")  # fmt: skip
    assert ps._main_with_opts(opts, ["x"]) == 0
    assert ran == [["x"]]
    assert ups == [[("s_card-3-0001", 1, 60, 207700), ("s_card-2-0002", 20, 40, 15520)]]


def test_prepare_start_cli_parses_upgrade(monkeypatch):
    from hiro.runtime import prepare_start as ps

    seen = []
    monkeypatch.setattr(ps, "_main_with_opts", lambda opts, inner: seen.append((opts, inner)) or 0)
    assert ps.main(["--mode", "hajime", "--upgrade", "s_card-3-0001:60", "--", "x"]) == 0
    assert seen[0][0].upgrade == "s_card-3-0001:60" and seen[0][1] == ["x"]
    assert ps.main(["--mode", "hajime", "--", "x"]) == 0
    assert seen[1][0].upgrade == ""


# ---------------------------------------------------------------- 出错信封带 data
def test_error_envelope_data_only_when_present():
    from hiro.cli.main import fail

    assert fail("x", "m", "h") == {"ok": False, "error": {"code": "x", "message": "m", "hint": "h"}}
    assert fail("x", "m", "h", data={"a": 1})["error"]["data"] == {"a": 1}


def test_cli_error_data_defaults_none():
    from hiro.cli.registry import CliError

    assert CliError("x", "m").data is None
    assert CliError("x", "m", "h", data={"a": 1}, exit_code=2).data == {"a": 1}


def test_existing_errors_have_no_data_key(run_cli, hiro_home, on):
    _code, env = run_cli("run", "start", "nia", "--difficulty", "legend", "--idol", KOTONE_SKIN)
    assert env["error"]["code"] == "bad_args" and "data" not in env["error"]


# ---------------------------------------------------------------- 审查（N278 PR 3 review）
def _restart_argv(kind, params):
    """和桌面版 common.StartArgv 一样按任务参数拼回 run start（首页「再打一把」/「再试一次」）。"""
    argv = ["run", "start", kind]
    for k in sorted(params):
        v, flag = params[k], "--" + k.replace("_", "-")
        if v is True:
            argv.append(flag)
        elif v not in (None, False, ""):
            argv += [flag, str(v)]
    return argv


def _confirm_params(run_cli, monkeypatch, pend_id):
    started = []
    monkeypatch.setattr(
        "hiro.cli.client.data", lambda op, body=None: started.append((op, body)) or {"job": {"id": "j1"}}
    )
    code, env = run_cli("confirm", pend_id)
    assert code == 0 and env["ok"] is True, env
    return started[0][1]["params"]


@pytest.mark.parametrize("why", ["指定", "攻略 前 100 名"])
def test_no_keeps_player_main_attr_and_sp_counts(run_cli, hiro_home, on, fake_build, why):
    """玩家在方案页指定的主属性、SP 卡张数：不升级重排时照样沿用（不然换成攻略主属性 / 缺省 2 / 1，选卡全变）。"""
    from hiro.brain import formation_plan as fp

    plan = fp.load(_plan(hiro_home))
    plan["idol"] = dict(plan["idol"], main_why=why, default_main="Vi")
    plan["support"] = dict(plan["support"], main_attr="Vi", sub_attr="Da", sp_need={"Vi": 3, "Da": 0})
    fp.save_plan(hiro_home, plan, "hajime")
    code, env = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN, "--support-upgrade", "no")
    assert code == 3, env
    kw = fake_build[-1]
    assert kw["support_levels"] == "now"
    assert kw["main_attr"] == ("Vi" if why == "指定" else None)  # 攻略 / 缺省给的主属性：重排时照样由出方案算
    assert kw["sp_main"] == 3 and kw["sp_sub"] == 0


def test_replayed_yes_asks_again(run_cli, hiro_home, on, monkeypatch):
    """上次选了升级：首页「再打一把」按任务参数重发，也要重新问（卡和 Pt 可能变了，全自动下确认卡会被自动点掉）。"""
    _plan(hiro_home)
    code, env = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN, "--support-upgrade", "yes")
    assert code == 3, env
    params = _confirm_params(run_cli, monkeypatch, env["data"]["pending"]["id"])
    assert params["prepare_upgrade"] == "s_card-3-0001:60,s_card-2-0002:40"  # 任务要用
    assert "support_upgrade" not in params
    code, env = run_cli(*_restart_argv("hajime", params))
    assert env["ok"] is False and env["error"]["code"] == "support_upgrade_ask", env


def test_replayed_no_does_not_replan_regenerated_plan(run_cli, hiro_home, on, fake_build, monkeypatch):
    """上次选了不升级、之后玩家在方案页按能升到的等级重出了方案：再打一把要重新问，不能悄悄按现在的等级重排覆盖。"""
    _plan(hiro_home)
    code, env = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN, "--support-upgrade", "no")
    assert code == 3, env
    params = _confirm_params(run_cli, monkeypatch, env["data"]["pending"]["id"])
    assert "support_upgrade" not in params
    _plan(hiro_home)  # 方案页重出（levels=reach）
    n = len(fake_build)
    code, env = run_cli(*_restart_argv("hajime", params))
    assert env["ok"] is False and env["error"]["code"] == "support_upgrade_ask", env
    assert len(fake_build) == n and "levels" not in _saved(hiro_home)["support"]


OLD = "把 甲 Lv1→60 升级（约 999 Pt）"


@pytest.mark.parametrize("switch", ["off", "levels_now"])
def test_stale_upgrade_dropped_when_not_asking(run_cli, hiro_home, monkeypatch, switch):
    """重试 / 再打一把带回上次的 --prepare-upgrade 和升级那句：这次不问（开关关 / 方案已按现在的等级排）就都不带，
    编成已写好时也不因为它强制开局前准备。"""
    monkeypatch.setenv("HIRO_SUPPORT_UPGRADE_ASK", "1" if switch == "levels_now" else "0")
    _plan(hiro_home, levels="now" if switch == "levels_now" else None)
    code, env = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN, "--prepare", "--prepare-note", OLD,
                        "--prepare-what", "support,memory", "--prepare-upgrade", "s_card-3-0001:60")  # fmt: skip
    assert code == 3, env
    a = env["data"]["pending"]["args"]
    assert not a.get("prepare_upgrade") and not a.get("prepare") and not a.get("prepare_note"), a
    assert OLD not in env["data"]["pending"]["summary"]


def test_stale_upgrade_sentence_replaced_on_yes(run_cli, hiro_home, on):
    """上次的升级那句和这次不同（卡 / Pt 变了）：确认卡只写这次的，不出两句。"""
    _plan(hiro_home)
    code, env = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN, "--prepare", "--prepare-note", OLD,
                        "--prepare-what", "support,memory", "--support-upgrade", "yes")  # fmt: skip
    assert code == 3, env
    assert env["data"]["pending"]["args"]["prepare_note"] == "把 甲 Lv1→60、乙 Lv20→40 升级（约 223,220 Pt）"


def test_stale_no_upgrade_note_dropped(run_cli, hiro_home, monkeypatch):
    """开关关着（=0）、带回上次「没有升级支援卡」那句，其余准备照旧（这句不在了）。"""
    monkeypatch.setenv("HIRO_SUPPORT_UPGRADE_ASK", "0")
    _plan(hiro_home)
    code, env = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN, "--prepare",
                        "--prepare-note", f"{NO_NOTE}；写入支援卡编成 18 号，写后自动核对")  # fmt: skip
    assert code == 3, env
    assert env["data"]["pending"]["args"]["prepare_note"] == "写入支援卡编成 18 号，写后自动核对"


# ---------------------------------------------------------------- N339：别的偶像卡开局前升过的卡，这份方案里的等级跟着信息库走
def _inventory(run_cli, tmp_path, levels: dict, source="support_upgrade"):
    """信息库导入一份支援卡快照（只含 levels 里这几张，和 prepare_start._record_upgrades 写的同一种）。"""
    cards = {cid: {"support_card_id": cid, "name": cid, "attr": "Da", "rarity": "SupportCardRarity_Ssr", "level": lv}
             for cid, lv in levels.items()}  # fmt: skip
    f = tmp_path / "supports.json"
    f.write_text(json.dumps({"source": source, "cards": cards}), encoding="utf-8")
    code, env = run_cli("info", "import", "--kind", "supports", str(f))
    assert code == 0, env


def test_cards_upgraded_for_another_idol_are_not_asked_again(run_cli, hiro_home, on, tmp_path):
    """第 93 张（12-15）：第 89 张给别的偶像卡开局前把甲、乙升好了（信息库快照已是新等级），
    这张偶像卡 12-02 存下的方案里还是旧等级，开局检查照着旧方案又问了一遍。现在按信息库的等级判断，不问。
    只在内存里按信息库算，方案文件不改（方案不分账号，存进去会把一个账号的等级带到另一个账号，#N339 对抗审查）。"""
    path = _plan(hiro_home)
    before = path.read_bytes()
    _inventory(run_cli, tmp_path, {"s_card-3-0001": 60, "s_card-2-0002": 40})
    code, env = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN)
    assert code == 3, env
    assert path.read_bytes() == before


def test_only_cards_still_below_reach_are_asked(run_cli, hiro_home, on, tmp_path):
    _plan(hiro_home)
    _inventory(run_cli, tmp_path, {"s_card-3-0001": 60, "s_card-2-0002": 30})
    _c, env = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN)
    items = env["error"]["data"]["items"]
    assert [(i["support_card_id"], i["level_now"], i["level_target"]) for i in items] == [("s_card-2-0002", 30, 40)]


def test_lower_inventory_level_never_lowers_the_plan(run_cli, hiro_home, on, tmp_path):
    """信息库里的等级比方案里低（旧扫描）：不往下改，照方案的等级问。"""
    path = _plan(hiro_home)
    before = path.read_bytes()
    _inventory(run_cli, tmp_path, {"s_card-2-0002": 10})
    _c, env = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN)
    items = env["error"]["data"]["items"]
    assert [(i["support_card_id"], i["level_now"]) for i in items] == [("s_card-3-0001", 1), ("s_card-2-0002", 20)]
    assert path.read_bytes() == before


def test_plan_without_level_reach_is_left_alone(run_cli, hiro_home, on, tmp_path):
    """旧方案没有 level_reach（level 是能升到的等级）：不按信息库改 level。"""
    own = [{"support_card_id": "s_card-3-0001", "name": "甲", "attr": "Da", "level": 60}]
    path = _plan(hiro_home, own=own)
    before = path.read_bytes()
    _inventory(run_cli, tmp_path, {"s_card-3-0001": 30})
    _inventory(run_cli, tmp_path, {"s_card-3-0001": 70})
    code, env = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN)
    assert code == 3, env
    assert path.read_bytes() == before


@pytest.mark.parametrize("case", ["switch_off", "support_set_given"])
def test_levels_not_refreshed_when_not_asking(run_cli, hiro_home, monkeypatch, tmp_path, case):
    """开关关着 / 给了支援卡编成号（不问升级）：方案文件原样不动，开局和以前一模一样。"""
    path = _plan(hiro_home)
    before = path.read_bytes()
    _inventory(run_cli, tmp_path, {"s_card-3-0001": 60, "s_card-2-0002": 40})
    if case == "switch_off":
        monkeypatch.setenv("HIRO_SUPPORT_UPGRADE_ASK", "0")
        extra = ()
    else:
        extra = ("--support-set", "3")
    code, env = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN, *extra)
    assert code == 3, env
    assert path.read_bytes() == before


def test_levels_follow_the_current_account(run_cli, hiro_home, on):
    """方案不分账号：账号 B 的卡已经升好、不问；切回账号 A（这张卡还是 Lv20）照样要问，不能被 B 的等级带走。"""
    from hiro.cli.cmd_info import import_inventory
    from hiro.cli.store import open_store

    _plan(hiro_home, own=_own(((60, 60), (20, 40), (60, 60))))

    def snap(account, lv):
        open_store().switch_account(account)
        import_inventory("supports", {"source": "list", "cards": {"s_card-2-0002": {"support_card_id": "s_card-2-0002",
                                                                                     "level": lv}}}, source="t")  # fmt: skip

    def asked():
        _c, env = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN)
        return (env.get("error") or {}).get("code") == "support_upgrade_ask"

    snap("A", 20)
    assert asked()
    snap("B", 40)
    assert not asked()
    open_store().switch_account("A")
    assert asked()


def test_plan_show_lists_only_cards_still_below_reach(run_cli, hiro_home, tmp_path):
    """编成方案页（plan show）和开局检查一样按信息库的等级算要升级的卡，不再列已经升好的。"""
    _plan(hiro_home)
    _inventory(run_cli, tmp_path, {"s_card-3-0001": 60, "s_card-2-0002": 30})
    for args in ((), ("--idol", KOTONE, "--mode", "hajime")):
        code, env = run_cli("plan", "show", *args)
        assert code == 0, env
        up = env["data"]["support"]["upgrade"]
        assert [(u["support_card_id"], u["level_now"]) for u in up] == [("s_card-2-0002", 30)], up


def test_confirm_card_lists_only_cards_still_below_reach(run_cli, hiro_home, on, tmp_path):
    """开局确认卡上的方案摘要也按信息库的等级算要升级的卡；方案文件照旧不改（卡的哈希按磁盘上的算，确认时对得上）。"""
    path = _plan(hiro_home, own=_own(((60, 60), (20, 40), (60, 60))))
    before = path.read_bytes()
    _inventory(run_cli, tmp_path, {"s_card-2-0002": 40})
    code, env = run_cli("run", "start", "hajime", "--idol", KOTONE_SKIN)
    assert code == 3, env
    summary = env["data"]["pending"]["plan"]
    assert summary["support"]["upgrade"] == [], summary["support"]
    assert path.read_bytes() == before


def test_prepare_start_upgrade_uses_current_levels(hiro_home, monkeypatch, run_cli, tmp_path):
    """N339 复审：开局检查按信息库的等级问、卡上的 Pt 合计也按它算；开局前准备要按同一套等级出 Item（现在等级、消耗），
    不然剩下几张按方案里的旧等级算出的 Pt 偏高，持有 Pt 在两个合计之间时会误报「Pt 不够」、一张都不升。"""
    from hiro.brain import support_upgrade
    from hiro.runtime import prepare_start as ps

    monkeypatch.setattr(support_upgrade, "cost", lambda cid, now, target: (target - now) * 100)
    path = _plan(hiro_home)
    _inventory(run_cli, tmp_path, {"s_card-2-0002": 30})
    monkeypatch.setenv("HIRO_FORMATION_PLAN", str(path))
    for name in ("roster_reason", "locked_reason", "difficulty_locked"):
        monkeypatch.setattr(ps, name, lambda mode, inner: None)
    ups = []
    monkeypatch.setattr(ps, "_exec", lambda argv: 0)
    monkeypatch.setattr(ps, "_ensure_home", lambda: None)
    monkeypatch.setattr(ps, "_run_upgrade", lambda items: ups.append([(i.card_id, i.level_now, i.target, i.pt) for i in items])
                        or [{"support_card_id": i.card_id, "from": i.level_now, "to": i.target, "pt": i.pt} for i in items])  # fmt: skip
    opts = ps.argparse.Namespace(mode="hajime", what="support,memory", overwrite="", out=None,
                                 upgrade="s_card-3-0001:60,s_card-2-0002:40")  # fmt: skip
    assert ps._main_with_opts(opts, ["x"]) == 0
    assert ups == [[("s_card-3-0001", 1, 60, 5900), ("s_card-2-0002", 30, 40, 1000)]]
