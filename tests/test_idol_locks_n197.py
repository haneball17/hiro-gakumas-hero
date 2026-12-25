"""N197：第 1 步认出偶像卡锁着就记下；下次同卡同模式在写编成前停下（3 天内）。"""

from hiro.state import idol_locks

import pytest

_real_current_account = idol_locks.current_account


@pytest.fixture(autouse=True)
def _account(monkeypatch):
    """多数用例不关心账号：当前账号固定为 P-A（hiro.db 要写进 tmp_path，会打乱「目录里只有 idol-locks.json」的断言）。"""
    monkeypatch.setattr(idol_locks, "current_account", lambda home=None: "P-A")


def test_record_and_lookup(tmp_path):
    idol_locks.record("i_card-skin-atbm-2-000", "nia:pro", home=tmp_path, now=1000.0)
    assert idol_locks.locked("i_card-atbm-2-000", "nia:pro", home=tmp_path, now=1000.0 + 3600) == 1000.0
    assert idol_locks.locked("i_card-atbm-2-000", "nia:master", home=tmp_path, now=1000.0) is None
    assert idol_locks.locked("i_card-atbm-1-000", "nia:pro", home=tmp_path, now=1000.0) is None


def test_expires(tmp_path):
    idol_locks.record("i_card-atbm-2-000", "hif", home=tmp_path, now=0.0)
    assert idol_locks.locked("i_card-atbm-2-000", "hif", home=tmp_path, now=idol_locks.TTL_DAYS * 86400 + 1) is None


def test_scope_for():
    assert idol_locks.scope_for("hif", None) == "hif"
    assert idol_locks.scope_for("nia", "pro") == "nia:pro"
    assert idol_locks.scope_for("hajime", None) is None


def test_step1_records_lock(monkeypatch, tmp_path):
    from hiro.loop.errors import ResumeBlocked
    from hiro.runtime import opening
    from tests.test_opening import frame, rig

    import pytest

    monkeypatch.setenv("HIRO_HOME", str(tmp_path))
    monkeypatch.setattr(opening, "idol_selected", lambda f, skin: True)
    monkeypatch.setattr(opening, "step1_next_disabled", lambda img: True)
    rt, _ = rig(monkeypatch, [frame({"Produce.TextStepIndicator1": (1, 1), "Produce.Step1.ButtonNext": (500, 1160)})])
    with pytest.raises(ResumeBlocked, match="锁"):
        opening.step1(rt, "i_card-skin-atbm-2-000", scope="nia:pro")
    assert idol_locks.locked("i_card-atbm-2-000", "nia:pro", home=tmp_path) is not None


def test_prepare_start_stops_before_writing(tmp_path):
    from hiro.runtime import prepare_start

    inner = ["python", "-m", "hiro.runtime.nia_sample", "new", "--idol", "i_card-atbm-2-000", "--difficulty", "pro"]
    assert prepare_start.locked_reason("nia", inner, home=tmp_path) is None
    idol_locks.record("i_card-skin-atbm-2-000", "nia:pro", home=tmp_path)
    why = prepare_start.locked_reason("nia", inner, home=tmp_path)
    assert why and "锁着" in why and "换一张" in why
    assert prepare_start.locked_reason("nia", [*inner[:-1], "master"], home=tmp_path) is None


def test_prepare_start_main_exits_early(monkeypatch, tmp_path):
    from hiro.runtime import prepare_start

    monkeypatch.setenv("HIRO_HOME", str(tmp_path))
    idol_locks.record("i_card-atbm-2-000", "nia:pro", home=tmp_path)
    monkeypatch.setattr(prepare_start, "plan_path", lambda: (_ for _ in ()).throw(AssertionError("不该读方案")))
    rc = prepare_start.main(["--mode", "nia", "--", "x", "--idol", "i_card-atbm-2-000", "--difficulty", "pro"])
    assert rc == 7


# ---------------------------------------------------------------- PR #347 review 补的
import contextlib  # noqa: E402
import json  # noqa: E402

import pytest  # noqa: E402

INNER = ["python", "-m", "hiro.runtime.nia_sample", "new", "--idol", "i_card-atbm-2-000", "--difficulty", "pro"]


def test_clear_removes_only_that_entry(tmp_path):
    idol_locks.record("i_card-atbm-2-000", "nia:pro", home=tmp_path, now=1000.0)
    idol_locks.record("i_card-atbm-2-000", "hif", home=tmp_path, now=1000.0)
    idol_locks.clear("i_card-skin-atbm-2-000", "nia:pro", home=tmp_path)
    assert idol_locks.locked("i_card-atbm-2-000", "nia:pro", home=tmp_path, now=1001.0) is None
    assert idol_locks.locked("i_card-atbm-2-000", "hif", home=tmp_path, now=1001.0) == 1000.0
    idol_locks.clear("i_card-atbm-9-999", "hif", home=tmp_path)  # 没有这条、没有文件都不抛
    idol_locks.clear("i_card-atbm-2-000", "hif", home=tmp_path / "nope")


def _step1_to_step2(monkeypatch, scope):
    from tests.test_opening import frame, rig

    monkeypatch.setattr(opening_mod(), "idol_selected", lambda f, skin: True)
    monkeypatch.setattr(opening_mod(), "step1_next_disabled", lambda img: False)
    s1 = frame({"Produce.TextStepIndicator1": (1, 1), "Produce.Step1.ButtonNext": (500, 1160)})
    rt, _ = rig(monkeypatch, [s1], on_tap=lambda taps: [frame({"Produce.TextStepIndicator2": (1, 1)})])
    opening_mod().step1(rt, "i_card-skin-atbm-2-000", scope=scope)


def opening_mod():
    from hiro.runtime import opening

    return opening


def test_step1_reaching_step2_clears_record(monkeypatch, tmp_path):
    """玩家解锁后同一张卡能进第 2 步：把记录删掉，不用等 3 天。"""
    monkeypatch.setenv("HIRO_HOME", str(tmp_path))
    idol_locks.record("i_card-atbm-2-000", "nia:pro", home=tmp_path)
    idol_locks.record("i_card-atbm-2-000", "hif", home=tmp_path)
    _step1_to_step2(monkeypatch, "nia:pro")
    assert idol_locks.locked("i_card-atbm-2-000", "nia:pro", home=tmp_path) is None
    assert idol_locks.locked("i_card-atbm-2-000", "hif", home=tmp_path) is not None


def test_step1_without_scope_does_not_touch_records(monkeypatch, tmp_path):
    monkeypatch.setenv("HIRO_HOME", str(tmp_path))
    idol_locks.record("i_card-atbm-2-000", "nia:pro", home=tmp_path)
    monkeypatch.setattr(idol_locks, "clear", lambda *a, **k: pytest.fail("scope 为 None 不该调 clear"))
    _step1_to_step2(monkeypatch, None)
    assert idol_locks.locked("i_card-atbm-2-000", "nia:pro", home=tmp_path) is not None


def test_ignore_env_skips_check_only(monkeypatch, tmp_path):
    from hiro.runtime import prepare_start

    idol_locks.record("i_card-atbm-2-000", "nia:pro", home=tmp_path)
    monkeypatch.delenv("HIRO_IGNORE_IDOL_LOCKS", raising=False)
    assert prepare_start.locked_reason("nia", INNER, home=tmp_path)
    monkeypatch.setenv("HIRO_IGNORE_IDOL_LOCKS", "1")
    assert prepare_start.locked_reason("nia", INNER, home=tmp_path) is None
    assert idol_locks.locked("i_card-atbm-2-000", "nia:pro", home=tmp_path) is not None  # 记录还在
    monkeypatch.setenv("HIRO_IGNORE_IDOL_LOCKS", "0")
    assert prepare_start.locked_reason("nia", INNER, home=tmp_path)


def test_step1_still_records_when_ignored(monkeypatch, tmp_path):
    """HIRO_IGNORE_IDOL_LOCKS 只跳过 prepare_start 的检查；真锁时 step1 照样停并重新记。"""
    from hiro.loop.errors import ResumeBlocked
    from tests.test_opening import frame, rig

    monkeypatch.setenv("HIRO_HOME", str(tmp_path))
    monkeypatch.setenv("HIRO_IGNORE_IDOL_LOCKS", "1")
    monkeypatch.setattr(opening_mod(), "idol_selected", lambda f, skin: True)
    monkeypatch.setattr(opening_mod(), "step1_next_disabled", lambda img: True)
    rt, _ = rig(monkeypatch, [frame({"Produce.TextStepIndicator1": (1, 1), "Produce.Step1.ButtonNext": (500, 1160)})])
    with pytest.raises(ResumeBlocked, match="锁"):
        opening_mod().step1(rt, "i_card-skin-atbm-2-000", scope="nia:pro")
    assert idol_locks.locked("i_card-atbm-2-000", "nia:pro", home=tmp_path) is not None


def test_locked_reason_is_player_text_and_diagnostics_go_to_log(monkeypatch, tmp_path, caplog):
    """停下原因是玩家看的：卡名 + 模式名 + 能做的事；记录键、环境变量名、文件路径只写日志。"""
    import logging

    from hiro.cli import catalog
    from hiro.runtime import prepare_start

    monkeypatch.setattr(catalog, "idol_name", lambda idol: "雨夜燕")
    idol_locks.record("i_card-skin-atbm-2-000", "nia:pro", home=tmp_path)
    with caplog.at_level(logging.INFO):
        why = prepare_start.locked_reason("nia", INNER, home=tmp_path)
    assert why
    assert "雨夜燕" in why and "N.I.A プロ" in why and "换一张偶像卡" in why and "删掉锁定记录" in why and "日志" in why
    for tech in ("i_card", "nia:pro", "HIRO_IGNORE_IDOL_LOCKS", "idol-locks.json", str(tmp_path), "|"):
        assert tech not in why
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "i_card-atbm-2-000|nia:pro|P-A" in logged  # 实际键名
    assert "HIRO_IGNORE_IDOL_LOCKS=1" in logged and str(tmp_path / "idol-locks.json") in logged


def test_locked_reason_falls_back_to_id_without_name(monkeypatch, tmp_path):
    from hiro.cli import catalog
    from hiro.runtime import prepare_start

    monkeypatch.setattr(catalog, "idol_name", lambda idol: idol)  # 资料库没下载：原样返回编号
    idol_locks.record("i_card-atbm-2-000", "hif", home=tmp_path)
    why = prepare_start.locked_reason("hif", ["x", "--idol", "i_card-atbm-2-000"], home=tmp_path)
    assert why and "i_card-atbm-2-000" in why and "H.I.F" in why


def test_scope_label():
    assert idol_locks.scope_label("hif") == "H.I.F"
    assert idol_locks.scope_label("nia:pro") == "N.I.A プロ"
    assert idol_locks.scope_label("nia:master") == "N.I.A マスター"
    assert idol_locks.scope_label("hajime:regular") == "初 レギュラー"
    assert idol_locks.scope_label("hajime:legend") == "初 レジェンド"
    assert idol_locks.scope_label("hajime:weird") == "初 weird"


def test_locks_are_per_account(monkeypatch, tmp_path):
    """账号 A 记的锁对账号 B 不生效；切回 A 还在。"""
    acct = {"v": "P-A"}
    monkeypatch.setattr(idol_locks, "current_account", lambda home=None: acct["v"])
    idol_locks.record("i_card-atbm-2-000", "nia:pro", home=tmp_path, now=1000.0)
    assert idol_locks.locked("i_card-atbm-2-000", "nia:pro", home=tmp_path, now=1001.0) == 1000.0
    acct["v"] = "P-B"
    assert idol_locks.locked("i_card-atbm-2-000", "nia:pro", home=tmp_path, now=1001.0) is None
    from hiro.runtime import prepare_start

    assert prepare_start.locked_reason("nia", INNER, home=tmp_path) is None
    idol_locks.clear("i_card-atbm-2-000", "nia:pro", home=tmp_path)  # B 清不掉 A 的
    acct["v"] = "P-A"
    assert idol_locks.locked("i_card-atbm-2-000", "nia:pro", home=tmp_path, now=1001.0) == 1000.0
    acct["v"] = "P-B"
    idol_locks.record("i_card-atbm-2-000", "nia:pro", home=tmp_path, now=2000.0)
    acct["v"] = "P-A"
    idol_locks.clear("i_card-atbm-2-000", "nia:pro", home=tmp_path)
    acct["v"] = "P-B"
    assert idol_locks.locked("i_card-atbm-2-000", "nia:pro", home=tmp_path, now=2001.0) == 2000.0


def test_unknown_account_neither_records_nor_blocks(monkeypatch, tmp_path):
    """还没识别过账号：宁可漏拦不误拦——不写记录，也不拦（之前别的账号记的也不拦）。"""
    from hiro.runtime import prepare_start

    idol_locks.record("i_card-atbm-2-000", "nia:pro", home=tmp_path, now=1000.0)  # 账号 P-A 记的
    monkeypatch.setattr(idol_locks, "current_account", lambda home=None: None)
    assert idol_locks.locked("i_card-atbm-2-000", "nia:pro", home=tmp_path, now=1001.0) is None
    assert prepare_start.locked_reason("nia", INNER, home=tmp_path) is None
    before = (tmp_path / "idol-locks.json").read_text(encoding="utf-8")
    idol_locks.record("i_card-atbm-3-000", "hif", home=tmp_path, now=1.0)
    idol_locks.clear("i_card-atbm-2-000", "nia:pro", home=tmp_path)
    assert (tmp_path / "idol-locks.json").read_text(encoding="utf-8") == before


def test_current_account_reads_store_meta(tmp_path):
    """真实读取：信息库 meta 表里的当前账号（hiro.cli.store.Store.current_account），不需要截图；没有库 / 没识别过是 None，且不建库。"""
    from hiro.cli.store import Store

    assert _real_current_account(tmp_path) is None
    assert not (tmp_path / "hiro.db").exists()
    st = Store(tmp_path / "hiro.db")
    assert _real_current_account(tmp_path) is None
    st.switch_account("P-123")
    st.db.close()
    assert _real_current_account(tmp_path) == "P-123"
    (tmp_path / "hiro.db").write_bytes(b"not a database")
    assert _real_current_account(tmp_path) is None


def test_locked_reason_equals_form(tmp_path):
    from hiro.runtime import prepare_start

    idol_locks.record("i_card-atbm-2-000", "nia:pro", home=tmp_path)
    inner = ["python", "-m", "x", "new", "--idol=i_card-atbm-2-000", "--difficulty=pro"]
    assert prepare_start.locked_reason("nia", inner, home=tmp_path)
    assert (
        prepare_start.locked_reason("nia", ["x", "--idol=i_card-atbm-1-000", "--difficulty=pro"], home=tmp_path) is None
    )
    assert (
        prepare_start.locked_reason("nia", ["x", "--idol=i_card-atbm-2-000", "--difficulty=master"], home=tmp_path)
        is None
    )


def test_record_is_atomic(monkeypatch, tmp_path):
    import os

    calls = []
    real = os.replace
    monkeypatch.setattr(idol_locks.os, "replace", lambda a, b: (calls.append((str(a), str(b))), real(a, b))[1])
    idol_locks.record("i_card-atbm-2-000", "hif", home=tmp_path, now=5.0)
    idol_locks.clear("i_card-atbm-9-000", "hif", home=tmp_path)  # 没这条：不写
    idol_locks.record("i_card-atbm-3-000", "hif", home=tmp_path, now=6.0)
    idol_locks.clear("i_card-atbm-3-000", "hif", home=tmp_path)
    assert len(calls) == 3 and all(b == str(tmp_path / "idol-locks.json") and a != b for a, b in calls)
    assert [p.name for p in tmp_path.iterdir()] == ["idol-locks.json"]  # 没留临时文件


def test_failed_replace_keeps_old_file_and_no_tmp(monkeypatch, tmp_path):
    idol_locks.record("i_card-atbm-2-000", "hif", home=tmp_path, now=5.0)
    before = (tmp_path / "idol-locks.json").read_text(encoding="utf-8")

    def boom(a, b):
        raise OSError("disk")

    monkeypatch.setattr(idol_locks.os, "replace", boom)
    idol_locks.record("i_card-atbm-3-000", "hif", home=tmp_path, now=6.0)  # 不抛
    assert (tmp_path / "idol-locks.json").read_text(encoding="utf-8") == before
    assert [p.name for p in tmp_path.iterdir()] == ["idol-locks.json"]


@pytest.mark.parametrize("at", [1000.0 + 61, 1e18, float("inf"), float("nan"), "x", None, True, [1], 1e400])
def test_future_or_invalid_timestamp_is_no_record(tmp_path, at):
    (tmp_path / "idol-locks.json").write_text(
        '{"i_card-atbm-2-000|hif|P-A": {"at": %s}}' % (json.dumps(at) if at != 1e400 else "1e400"), encoding="utf-8"
    )
    assert idol_locks.locked("i_card-atbm-2-000", "hif", home=tmp_path, now=1000.0) is None


def test_slightly_future_timestamp_is_ok(tmp_path):
    """两次写之间时钟有一点偏差（60 秒内）不算未来。"""
    idol_locks.record("i_card-atbm-2-000", "hif", home=tmp_path, now=1030.0)
    assert idol_locks.locked("i_card-atbm-2-000", "hif", home=tmp_path, now=1000.0) == 1030.0


def test_locked_reason_survives_unconvertible_time(monkeypatch, tmp_path):
    from hiro.runtime import prepare_start

    monkeypatch.setattr(idol_locks, "locked", lambda *a, **k: 1e30)
    why = prepare_start.locked_reason("nia", INNER, home=tmp_path)
    assert why and "时间不明" in why and "换一张偶像卡" in why


def test_bad_json_file(tmp_path):
    p = tmp_path / "idol-locks.json"
    for bad in ("{not json", "", "[1, 2]", "null"):
        p.write_text(bad, encoding="utf-8")
        assert idol_locks.locked("i_card-atbm-2-000", "hif", home=tmp_path) is None
    p.write_text("{not json", encoding="utf-8")
    idol_locks.record("i_card-atbm-2-000", "hif", home=tmp_path, now=7.0)
    assert idol_locks.locked("i_card-atbm-2-000", "hif", home=tmp_path, now=8.0) == 7.0
    assert json.loads(p.read_text(encoding="utf-8")) == {"i_card-atbm-2-000|hif|P-A": {"at": 7.0}}


def test_scope_wiring_hajime_nia_hif(monkeypatch):
    from hiro.runtime import hajime, nia_sample, opening
    from tests.test_opening import frame, rig

    got = []
    monkeypatch.setattr(opening, "enter_produce", lambda rt, new: "new")
    monkeypatch.setattr(opening, "select_scenario", lambda rt, logo: None)
    monkeypatch.setattr(opening, "select_hif", lambda rt: None)
    monkeypatch.setattr(opening, "choose_mode", lambda rt, mode: "qualify")
    monkeypatch.setattr(nia_sample, "choose_difficulty", lambda rt, d, **k: None)
    monkeypatch.setattr(
        opening, "prepare", lambda rt, mode, **k: got.append((mode, k.get("scope"), k.get("idol"))) or False
    )
    monkeypatch.setattr(opening, "start", lambda rt: None)
    hajime.new_produce(None, "pro", idol="i")
    nia_sample.new_produce(None, "master", idol="i")
    rt, _ = rig(monkeypatch, [frame({})])
    opening._new_produce(rt, "qualify", idol="i")
    assert got == [("qualify", "hajime:pro", "i"), ("qualify", "nia:master", "i"), ("qualify", "hif", "i")]


def test_prepare_passes_scope_to_step1(monkeypatch):
    from hiro.runtime import opening

    got = []
    monkeypatch.setattr(opening, "step1", lambda rt, idol, **k: got.append((idol, k.get("scope"))))
    for n in ("step2", "step3", "step4"):
        monkeypatch.setattr(opening, n, lambda *a, **k: None)
    with contextlib.suppress(Exception):  # 后面的步骤不关心
        opening.prepare(None, "qualify", idol="i", scope="nia:pro")
    assert got == [("i", "nia:pro")]


def _arch(feature="difficulty.nia.master", **node):
    return {"modes": {}, "features": {feature: {"state": "locked", "hint": "N.I.A PROを1回クリアで解放", **node}}}


_MASTER = ["python", "-m", "hiro.runtime.nia_sample", "new", "--idol", "x", "--difficulty", "master"]


def test_difficulty_locked_stops_before_writing(monkeypatch):
    """N235：开放档案记着 N.I.A MASTER 没解放：写编成之前就停，原因带解放条件原文；没记 / 开放都不挡。"""
    import time

    from hiro.runtime import prepare_start as ps
    from hiro.state import unlocks

    arch = _arch(checked_at=time.time() - 3600)
    monkeypatch.setattr(unlocks, "load", lambda: arch)
    why = ps.difficulty_locked("nia", _MASTER)
    assert why and "N.I.A MASTER" in why and "N.I.A PROを1回クリアで解放" in why
    assert "HIRO_RECHECK_DIFFICULTY=1" in why and "3 天" in why  # 出口写在提示里
    assert ps.difficulty_locked("nia", ["--idol", "x", "--difficulty", "pro"]) is None  # 没记
    arch["features"]["difficulty.nia.pro"] = {"state": "open", "hint": None}
    assert ps.difficulty_locked("nia", ["--idol", "x", "--difficulty", "pro"]) is None  # 开放
    assert ps.difficulty_locked("nia", ["--idol", "x"]) is None  # 没给难度


def test_difficulty_locked_expires_after_ttl(monkeypatch):
    """锁记录超过 3 天（同 idol_locks.TTL_DAYS）不再拦；没有时间戳的旧记录按已过期，不永久拦。"""
    import time

    from hiro.runtime import prepare_start as ps
    from hiro.state import idol_locks, unlocks

    day = 86400
    for node, blocked in (
        ({"checked_at": time.time() - (idol_locks.TTL_DAYS - 1) * day}, True),
        ({"checked_at": time.time() - (idol_locks.TTL_DAYS + 1) * day}, False),
        ({}, False),  # 旧记录没有 checked_at
        ({"checked_at": "garbage"}, False),
        ({"checked_at": time.time() + 30}, True),  # 时钟误差以内（FUTURE_SLACK_S）照常拦
        (
            {"checked_at": time.time() + idol_locks.FUTURE_SLACK_S + 3600},
            False,
        ),  # 时钟往回调过：未来时刻按没有记录（#535 review）
    ):
        arch = _arch(**node)
        monkeypatch.setattr(unlocks, "load", lambda arch=arch: arch)
        assert bool(ps.difficulty_locked("nia", _MASTER)) is blocked, node


def test_recheck_difficulty_env_skips_only_difficulty_lock(monkeypatch, tmp_path):
    """HIRO_RECHECK_DIFFICULTY=1：难度锁不拦（让 choose_difficulty 去点一次并回写）；偶像卡锁照常拦；IGNORE_IDOL_LOCKS 不再管难度锁。"""
    import time

    from hiro.runtime import prepare_start as ps
    from hiro.state import idol_locks, unlocks

    arch = _arch(checked_at=time.time())
    monkeypatch.setattr(unlocks, "load", lambda: arch)
    assert ps.difficulty_locked("nia", _MASTER)
    monkeypatch.setenv(ps.IGNORE_ENV, "1")
    assert ps.difficulty_locked("nia", _MASTER)  # 偶像卡锁的开关不放行难度锁
    monkeypatch.delenv(ps.IGNORE_ENV)
    monkeypatch.setenv(ps.RECHECK_ENV, "1")
    assert ps.difficulty_locked("nia", _MASTER) is None

    # 偶像卡锁仍然拦
    monkeypatch.setattr(idol_locks, "locked", lambda idol, scope, home=None: time.time())
    monkeypatch.setattr(idol_locks, "current_account", lambda home=None: "A")
    assert ps.locked_reason("nia", _MASTER, home=tmp_path)
