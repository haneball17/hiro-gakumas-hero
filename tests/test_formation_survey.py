"""编成位现状（hiro.produce.formation_survey）：切模式、翻 1–20 号，记每个编成几格有东西；只翻页不点格子。"""

from hiro.produce import formation_menu as fm
from hiro.produce import formation_survey as m


def test_survey_reads_every_set(monkeypatch):
    seen = []
    monkeypatch.setattr(fm.Menu, "__init__", lambda self, dev: None)
    monkeypatch.setattr(fm.Menu, "open", lambda self: seen.append("open"))
    monkeypatch.setattr(fm.Menu, "ensure_mode", lambda self, mode: seen.append(mode))
    monkeypatch.setattr(fm.Menu, "ensure_tab", lambda self, tab: seen.append(tab))
    cur = {"n": 0}
    monkeypatch.setattr(fm.Menu, "ensure_set", lambda self, n: cur.__setitem__("n", n))
    full = [{"support_card_id": "s_card-3-0001", "level": 60}] * 5
    empty = [{"support_card_id": None, "level": None}] * 5
    monkeypatch.setattr(
        "hiro.produce.formation_writer._settled_step2",
        lambda dev, read, view: {"slots": full if cur["n"] in (4, 20) else empty},
    )
    icons = lambda img: [{"empty": cur["n"] != 5, "known": True, "card": "men-1"}] * 4  # noqa: E731

    class Dev:
        def shoot(self):
            return None

    out = m.survey(Dev(), "hif", read_icons=icons)
    assert seen == ["open", "hif", "support", "memory"]
    sup = {r["set"]: r["filled"] for r in out["sets"] if r["kind"] == "support"}
    mem = {r["set"]: r["filled"] for r in out["sets"] if r["kind"] == "memory"}
    assert len(sup) == 20 and sup[4] == 5 and sup[20] == 5 and sup[1] == 0
    assert mem[5] == 4 and mem[1] == 0 and out["complete"] is True and out["mode"] == "hif"


def test_survey_stop_at_blank_reads_until_first_empty(monkeypatch):
    """N33（G1 第 3 轮 11-26）：开局前只要一个空位，读到第一个空的就停；全满的那样照旧读完。"""
    seen = []
    monkeypatch.setattr(fm.Menu, "__init__", lambda self, dev: None)
    monkeypatch.setattr(fm.Menu, "open", lambda self: None)
    monkeypatch.setattr(fm.Menu, "ensure_mode", lambda self, mode: None)
    monkeypatch.setattr(fm.Menu, "ensure_tab", lambda self, tab: None)
    cur = {"n": 0}
    monkeypatch.setattr(fm.Menu, "ensure_set", lambda self, n: (cur.__setitem__("n", n), seen.append(n)))
    full = [{"support_card_id": "s_card-3-0001", "level": 60}] * 5
    monkeypatch.setattr("hiro.produce.formation_writer._settled_step2", lambda dev, read, view: {"slots": full})
    icons = lambda img: [{"empty": cur["n"] >= 3, "known": True, "card": "men-1"}] * 4  # noqa: E731

    class Dev:
        def shoot(self):
            return None

    out = m.survey(Dev(), "hajime", read_icons=icons, stop_at_blank=True)
    sup = [r for r in out["sets"] if r["kind"] == "support"]
    mem = [r for r in out["sets"] if r["kind"] == "memory"]
    assert len(sup) == 20 and all(r["filled"] == 5 for r in sup)  # 支援卡全满：读完 20 组
    assert [r["set"] for r in mem] == [1, 2, 3] and mem[-1]["filled"] == 0  # 回忆读到 3 号空的就停
    assert out["complete"] is False and out["stopped_at_blank"] is True
    assert len(seen) == 23


# ---- 低等级账号（设计 2026-12-03 low-level-account-fallback 5.1）：读所有开放的模式，锁住 / 切不过去的跳过


def _rows(mode):
    return {
        "mode": mode,
        "complete": True,
        "sets": [{"kind": "support", "set": 1, "filled": 0, "name": None, "cards": []}],
    }


def test_survey_modes_skips_locked_in_archive_without_touching(monkeypatch):
    called = []
    arch = {"modes": {"hif": {"state": "locked", "hint": "いずれかのアイドルの親愛度Lv27で解放"}}}
    out = m.survey_modes(
        None, ("hajime", "nia", "hif"), arch, survey_fn=lambda dev, mode, **kw: called.append(mode) or _rows(mode)
    )
    assert called == ["hajime", "nia"]  # 档案里锁着的不去切
    assert out["modes"] == ["hajime", "nia"] and out["complete"] is True
    assert {r["mode"] for r in out["sets"]} == {"hajime", "nia"}
    assert out["skipped"] == [{"mode": "hif", "reason": "locked", "hint": "いずれかのアイドルの親愛度Lv27で解放"}]


def test_survey_modes_mode_locked_at_runtime_is_recorded(monkeypatch):
    from hiro.state import unlocks

    rec = []
    monkeypatch.setattr(unlocks, "record", lambda f, s, h=None: rec.append((f, s, h)))

    def fn(dev, mode, **kw):
        if mode == "hif":
            raise fm.ModeLocked("modes.hif", "親愛度Lv27で解放")
        return _rows(mode)

    out = m.survey_modes(None, ("hajime", "hif"), {}, survey_fn=fn)
    assert out["modes"] == ["hajime"] and out["skipped"][0]["reason"] == "locked" and out["complete"] is True
    assert [r for r in rec if r[1] == "locked"] == [("modes.hif", "locked", "親愛度Lv27で解放")]


def test_survey_modes_success_records_open(monkeypatch):
    """读成功的模式回写 open（档案里 unknown 的变 open）；档案已是 open 的不重复写；锁住 / 读失败的不写 open。"""
    from hiro.produce.formation_writer import FormationWriteError
    from hiro.state import unlocks

    rec = []
    monkeypatch.setattr(unlocks, "record", lambda f, s, h=None: rec.append((f, s, h)))

    def fn(dev, mode, **kw):
        if mode == "nia":
            raise FormationWriteError("等不到模式切到N.I.A")
        if mode == "hif":
            raise fm.ModeLocked("modes.hif", "x")
        return _rows(mode)

    m.survey_modes(None, ("hajime", "nia", "hif"), {}, survey_fn=fn)
    assert [r for r in rec if r[1] == "open"] == [("modes.hajime", "open", None)]
    rec.clear()
    m.survey_modes(None, ("hajime",), {"modes": {"hajime": {"state": "open", "hint": None}}}, survey_fn=fn)
    assert rec == []


def test_survey_modes_switch_failure_skips_that_mode_only():
    from hiro.produce.formation_writer import FormationWriteError

    def fn(dev, mode, **kw):
        if mode == "nia":
            raise FormationWriteError("等不到模式切到N.I.A")
        return _rows(mode)

    out = m.survey_modes(None, ("hajime", "nia", "hif"), {}, survey_fn=fn)
    assert out["modes"] == ["hajime", "hif"]
    assert out["skipped"] == [{"mode": "nia", "reason": "failed", "hint": "等不到模式切到N.I.A"}]
    assert out["complete"] is False  # 开放的模式没读成：不算读全


def test_normalize_formations_uses_row_mode():
    from hiro.cli.cmd_info import normalize_formations

    inv = {"mode": "open", "sets": [{"mode": "nia", "kind": "memory", "set": 2, "filled": 0, "cards": []}]}
    assert normalize_formations(inv)[0]["mode"] == "nia"


def test_scan_formations_job_accepts_open(tmp_path):
    from hiro.cli.jobs import KINDS

    k = KINDS["scan-formations"]
    argv = k.argv({"scenario": "open"}, tmp_path)
    assert argv[argv.index("--mode") + 1] == "open" and k.summary({"scenario": "open"}) == "读取所有已开放模式的编成位"


def test_survey_modes_menu_unreachable_collapses_to_one_skip():
    """终审 Important 5 / 设计 8.1-6：编成菜单整个进不去（每个模式都失败）：记一条「编成菜单进不去」，一个模式都没读。"""
    from hiro.produce.formation_writer import FormationWriteError

    def fn(dev, mode, **kw):
        raise FormationWriteError("游戏不在首页，也没能自己退回首页：请先回到首页再试")

    out = m.survey_modes(None, ("hajime", "nia", "hif"), {}, survey_fn=fn)
    assert out["modes"] == [] and out["sets"] == []
    assert out["skipped"] == [
        {"mode": "all", "reason": "menu", "hint": "游戏不在首页，也没能自己退回首页：请先回到首页再试"}
    ]


def test_main_danger_blocked_exits_keep_scene(tmp_path, monkeypatch):
    """#371 CodeRabbit：读编成位时危险点击拦截（DangerBlocked）要按「保留现场」退出（5），一键全收集据此整体停下。"""
    import sys

    from hiro.runtime.guard import DangerBlocked

    monkeypatch.setattr(sys, "argv", ["x", "--mode", "open", "--out", str(tmp_path / "o.json")])
    monkeypatch.setattr("hiro.tool_device.open_tool_device", lambda: object())
    monkeypatch.setattr(fm, "tool_device", lambda d: d)

    def boom(*a, **kw):
        raise DangerBlocked("点在「決定」上")

    monkeypatch.setattr(m, "survey_modes", boom)
    assert m.main() == 5


def test_main_prints_menu_unreachable_skip(tmp_path, monkeypatch, capsys):
    """#371 CodeRabbit：编成菜单进不去（mode=all）时 main 打印跳过，不因查模式名抛 KeyError。"""
    import sys

    monkeypatch.setattr(sys, "argv", ["x", "--mode", "open", "--out", str(tmp_path / "o.json")])
    monkeypatch.setattr("hiro.tool_device.open_tool_device", lambda: object())
    monkeypatch.setattr(fm, "tool_device", lambda d: d)
    monkeypatch.setenv("HIRO_FORMATION_PLAN", "off")
    out = {
        "mode": "open",
        "modes": [],
        "sets": [],
        "complete": False,
        "skipped": [{"mode": "all", "reason": "menu", "hint": "游戏不在首页"}],
    }
    monkeypatch.setattr(m, "survey_modes", lambda *a, **kw: out)
    assert m.main() == 0
    assert "编成菜单进不去" in capsys.readouterr().out
