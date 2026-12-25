"""账号开放档案（设计 2026-12-03 low-level-account-fallback 4.1 / 4.2）：每个账号开放了哪些模式 / 功能。"""

from hiro.state import unlocks

import pytest


def test_merge_unknown_never_overwrites_known():
    old = {"modes": {"hif": {"state": "locked", "hint": "親愛度Lv27で解放"}, "nia": {"state": "open", "hint": None}}}
    new = {"modes": {"hif": {"state": "unknown", "hint": None}, "nia": {"state": "unknown", "hint": None}}}
    got = unlocks.merge(old, new)
    assert got["modes"]["hif"] == {"state": "locked", "hint": "親愛度Lv27で解放"}
    assert got["modes"]["nia"]["state"] == "open"


def test_merge_locked_to_open_and_open_to_locked_needs_hint():
    old = {"modes": {"hif": {"state": "locked", "hint": "x"}, "nia": {"state": "open", "hint": None}}}
    got = unlocks.merge(
        old, {"modes": {"hif": {"state": "open", "hint": None}, "nia": {"state": "locked", "hint": None}}}
    )
    assert got["modes"]["hif"]["state"] == "open"  # 解锁了
    assert got["modes"]["nia"]["state"] == "open"  # 开放过的，没有锁住证据（原文）不倒退
    got = unlocks.merge(got, {"modes": {"nia": {"state": "locked", "hint": "初星課題で解放"}}})
    assert got["modes"]["nia"] == {"state": "locked", "hint": "初星課題で解放"}


def test_state_of_defaults_to_unknown():
    arch = {"modes": {"hif": {"state": "locked", "hint": "x"}}, "features": {}}
    assert unlocks.state_of(arch, "modes.hif") == "locked"
    assert unlocks.state_of(arch, "modes.nia") == "unknown"
    assert unlocks.state_of({}, "features.difficulty.hajime.master") == "unknown"
    assert unlocks.hint_of(arch, "modes.hif") == "x"


def test_feature_locked_message_carries_hint():
    e = unlocks.FeatureLocked("modes.hif", "いずれかのアイドルの親愛度Lv27で解放")
    assert e.feature == "modes.hif" and "親愛度Lv27" in str(e) and "H.I.F" in str(e)
    assert isinstance(e, RuntimeError)


@pytest.fixture
def store(tmp_path):
    from hiro.cli.store import Store

    return Store(tmp_path / "hiro.db")


def test_store_unlocks_per_account(store):
    store.switch_account("AAA")
    store.save_unlocks({"modes": {"hif": {"state": "locked", "hint": "x"}}})
    store.switch_account("BBB")
    assert unlocks.state_of(store.unlocks(), "modes.hif") == "unknown"  # 别的账号的不串
    store.save_unlocks({"modes": {"hif": {"state": "open", "hint": None}}})
    store.switch_account("AAA")
    arch = store.unlocks()
    assert unlocks.state_of(arch, "modes.hif") == "locked" and arch.get("checked_at")


def test_record_writes_back_and_load_reads(tmp_path, monkeypatch):
    from hiro.cli.store import open_store

    monkeypatch.setenv("HIRO_HOME", str(tmp_path / "home"))
    open_store().switch_account("AAA")
    unlocks.record("modes.hif", "locked", "親愛度Lv27で解放")
    arch = unlocks.load()
    assert unlocks.state_of(arch, "modes.hif") == "locked" and unlocks.hint_of(arch, "modes.hif") == "親愛度Lv27で解放"


def test_record_locked_stamps_checked_at(tmp_path, monkeypatch):
    """locked 记录带 checked_at（给 prepare_start 判过期）；open 不带；merge 保留节点时间戳。"""
    import time

    from hiro.cli.store import open_store

    monkeypatch.setenv("HIRO_HOME", str(tmp_path / "home"))
    open_store().switch_account("AAA")
    t0 = time.time()
    unlocks.record("features.difficulty.nia.master", "locked", "x解放")
    node = unlocks.load()["features"]["difficulty.nia.master"]
    assert node["state"] == "locked" and t0 - 1 <= node["checked_at"] <= time.time() + 1
    unlocks.record("features.difficulty.nia.master", "open")
    assert "checked_at" not in unlocks.load()["features"]["difficulty.nia.master"]


def test_load_never_raises(monkeypatch):
    def boom():
        raise OSError("db locked")

    monkeypatch.setattr(unlocks, "_open_store", boom)
    assert unlocks.load() == {"modes": {}, "features": {}}
    unlocks.record("modes.hif", "locked", "x")  # 回写失败只记日志


def test_record_without_current_account_writes_nothing(tmp_path, monkeypatch):
    """当前账号还没识别出来：不往空账号（unlocks:）写，免得之后串到别的账号。"""
    from hiro.cli.store import open_store

    monkeypatch.setenv("HIRO_HOME", str(tmp_path / "home"))
    unlocks.record("modes.hif", "locked", "親愛度Lv27で解放")
    st = open_store()
    assert st.db.execute("SELECT COUNT(*) FROM meta WHERE key LIKE 'unlocks:%'").fetchone()[0] == 0
    assert unlocks.state_of(st.unlocks(), "modes.hif") == "unknown"


def test_unlocking_a_mode_clears_its_locked_skip_slices(store):
    """#371 CodeRabbit：模式解锁后，之前因锁住跳过（记成全读 0 份）的回忆片要重新算「没扫过」。"""
    store.switch_account("AAA")
    store.save_unlocks({"modes": {"hif": {"state": "locked", "hint": "x"}}})
    store.save_slice(
        "common:hif", [], mode="full", complete=True, context={"locked_skip": True}, scanned_at="2026-12-04 00:00:00"
    )
    store.save_slice("common:nia", [], mode="full", complete=True, context={}, scanned_at="2026-12-04 00:00:00")
    store.save_unlocks({"modes": {"hif": {"state": "open", "hint": None}}})
    cov = store.slice_coverage()
    assert "common:hif" not in cov and "common:nia" in cov


def test_danger_blocked_leaves_flag_for_batch(tmp_path, monkeypatch):
    """#371 CodeRabbit：任何子任务被危险拦截，都在 HIRO_DANGER_FLAG 留记号，一键全收集据此整体停下、保留现场。"""
    from hiro.runtime.guard import DangerBlocked

    flag = tmp_path / "danger"
    monkeypatch.setenv("HIRO_DANGER_FLAG", str(flag))
    DangerBlocked("要点的「購入」含「購入」：拦下 (1, 2)")
    assert flag.is_file() and "購入" in flag.read_text(encoding="utf-8")
