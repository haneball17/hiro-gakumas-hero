"""选用配置 strategy.json（2026-11-25 插件架构 spec 4.2）。"""

import inspect
import json
import re

from hiro import strategy


def test_missing_file_is_all_builtin(tmp_path):
    s = strategy.load(tmp_path / "nope.json")
    assert s.sources == []
    assert s.produce_for("ACTION_SELECT") is None
    assert s.exam_for("hif") is None
    assert s.warnings == []
    assert strategy.load(None).produce_for("SELECT_CARD") is None


def test_file_values(tmp_path):
    p = tmp_path / "strategy.json"
    p.write_text(
        json.dumps(
            {
                "version": 1,
                "sources": ["hook"],
                "exam": "gnrpa",
                "produce": {"ACTION_SELECT": "uinet", "SELECT_DRINK": "builtin"},
                "timeouts": {"uinet": 5},
            }
        )
    )
    s = strategy.load(p)
    assert s.sources == ["hook"]
    assert s.produce_for("ACTION_SELECT") == "uinet"
    assert s.produce_for("SELECT_DRINK") is None  # builtin = 内置
    assert s.produce_for("CONSULT") is None
    assert s.exam_for("hajime") == "gnrpa"
    assert s.timeout_for("uinet") == 5
    assert s.timeout_for("other") == strategy.DEFAULT_TIMEOUT_S


def test_overrides_beat_file():
    base = {"version": 1, "sources": ["a"], "exam": "x", "produce": {"ACTION_SELECT": "p1", "SELECT_CARD": "p2"}}
    over = strategy.parse_overrides("produce.ACTION_SELECT=p9,exam=y,exam.tower=t", "b,c")
    m = strategy.merge(base, over)
    s = strategy.from_dict(m)
    assert s.sources == ["b", "c"]
    assert s.produce_for("ACTION_SELECT") == "p9"
    assert s.produce_for("SELECT_CARD") == "p2"
    assert s.exam_for("hif") == "y"
    assert s.exam_for("tower") == "t"


def test_exam_mode_override():
    s = strategy.from_dict({"version": 1, "exam": "a", "exam.nia": "b"})
    assert s.exam_for("hif") == "a"
    assert s.exam_for("nia") == "b"


def test_unknown_page_warns():
    s = strategy.from_dict({"version": 1, "produce": {"NOT_A_PAGE": "x"}, "bogus": 1})
    assert s.produce_for("NOT_A_PAGE") is None
    assert any("NOT_A_PAGE" in w for w in s.warnings)
    assert any("bogus" in w for w in s.warnings)


def test_bad_override_warns():
    over = strategy.parse_overrides("garbage,produce.X", None)
    assert over["_warnings"]


def test_current_reads_env_file(tmp_path, monkeypatch):
    p = tmp_path / "s.json"
    p.write_text(json.dumps({"version": 1, "produce": {"STUDY": "z"}}))
    monkeypatch.setenv("HIRO_STRATEGY_FILE", str(p))
    strategy.reset()
    assert strategy.current().produce_for("STUDY") == "z"
    monkeypatch.delenv("HIRO_STRATEGY_FILE")
    strategy.reset()
    assert strategy.current().produce_for("STUDY") is None


def test_produce_pages_match_decider_table():
    from hiro.brain import deciders

    src = inspect.getsource(deciders.ProduceDeciders.decide)
    table = set(re.findall(r'"([A-Z0-9_]+)": self\.', src))
    assert table == set(strategy.PRODUCE_PAGES)


def test_produce_mode_and_idol_granularity():
    s = strategy.from_dict(
        {
            "version": 1,
            "exam": "e_global",
            "exam.tower": "builtin",
            "produce": {"SELECT_CARD": "p_global", "ACTION_SELECT": "a_global"},
            "produce.hif": {"SELECT_CARD": "p_hif", "ACTION_SELECT": "builtin"},
            "idols": {
                "shro": {
                    "exam": "e_shro",
                    "produce": {"SELECT_CARD": "p_shro"},
                    "produce.hajime": {"SELECT_CARD": "p_shro_hajime"},
                    "timeouts": {"p_shro": 12},
                },
                "i_card-skin-shro-3-007": {
                    "exam.hif": "e_campus_hif",
                    "produce.hif": {"SELECT_CARD": "p_campus_hif", "ACTION_SELECT": "a_campus_hif"},
                    "produce": {"CONSULT": "builtin"},
                },
            },
        }
    )
    assert s.warnings == []

    # 培育按模式分流（未配偶像时）
    assert s.produce_for("SELECT_CARD") == "p_global"
    assert s.produce_for("SELECT_CARD", mode="nia") == "p_global"
    assert s.produce_for("SELECT_CARD", mode="hif") == "p_hif"
    assert s.produce_for("ACTION_SELECT", mode="hif") is None  # produce.hif 显式 builtin 覆盖全局
    assert s.produce_for("ACTION_SELECT", mode="hajime") == "a_global"

    # 按角色短码回退（另一张广的卡命中 shro）
    assert s.produce_for("SELECT_CARD", mode="hif", idol="i_card-shro-3-000") == "p_shro"
    assert s.produce_for("SELECT_CARD", mode="hajime", idol="i_card-shro-3-000") == "p_shro_hajime"
    assert s.exam_for("hif", idol="i_card-shro-3-000") == "e_shro"
    assert s.timeout_for("p_shro", idol="i_card-shro-3-000") == 12

    # 精确偶像卡（皮肤 id 自动规范化）优先于角色短码与全局
    assert s.produce_for("SELECT_CARD", mode="hif", idol="i_card-shro-3-007") == "p_campus_hif"
    assert s.produce_for("SELECT_CARD", mode="hif", idol="i_card-skin-shro-3-007") == "p_campus_hif"
    assert s.produce_for("ACTION_SELECT", mode="hif", idol="i_card-shro-3-007") == "a_campus_hif"
    assert s.produce_for("SELECT_CARD", mode="hajime", idol="i_card-shro-3-007") == "p_shro_hajime"
    assert s.exam_for("hif", idol="i_card-shro-3-007") == "e_campus_hif"
    assert s.exam_for("nia", idol="i_card-shro-3-007") == "e_shro"

    # 其他偶像走全局 / 模式规则
    assert s.exam_for("hif", idol="i_card-fktn-3-000") == "e_global"
    assert s.exam_for("tower", idol="i_card-fktn-3-000") is None

    # referenced_plugins 收集全部层级并排除 builtin
    refs = set(s.referenced_plugins())
    assert ("exam_advisor", "e_campus_hif") in refs
    assert ("produce_advisor", "p_shro_hajime") in refs
    assert ("produce_advisor", "p_hif") in refs
    assert all(pid != "builtin" for _, pid in refs)


def test_options_cascade_and_isolation():
    s = strategy.from_dict(
        {
            "version": 1,
            "options": {"p1": {"a": 1, "b": [1, 2], "style": "safe"}},
            "options.hif": {"p1": {"a": 2, "mode_only": True}},
            "idols": {
                "shro": {
                    "options": {"p1": {"style": "review", "char_only": "yes"}},
                    "options.hif": {"p1": {"a": 3}},
                },
                "i_card-shro-3-007": {
                    "options": {"p1": {"card_only": 99}},
                    "options.hif": {"p1": {"a": 4}},
                },
            },
        }
    )
    assert s.warnings == []
    assert s.options_for("p1") == {"a": 1, "b": [1, 2], "style": "safe"}
    assert s.options_for("p1", mode="hif") == {"a": 2, "b": [1, 2], "style": "safe", "mode_only": True}
    assert s.options_for("p1", mode="hif", idol="i_card-shro-3-000") == {
        "a": 3,
        "b": [1, 2],
        "style": "review",
        "mode_only": True,
        "char_only": "yes",
    }
    got = s.options_for("p1", mode="hif", idol="i_card-skin-shro-3-007")
    assert got == {
        "a": 4,
        "b": [1, 2],
        "style": "review",
        "mode_only": True,
        "char_only": "yes",
        "card_only": 99,
    }
    # 修改返回值不影响策略内部缓存
    got["b"].append(999)
    assert s.options_for("p1")["b"] == [1, 2]
    assert s.options_for("missing") == {}


def test_cli_overrides_mode_idol_and_options():
    base = {
        "version": 1,
        "produce": {"SELECT_CARD": "p0"},
        "options": {"gakumas_engine": {"budget_ms": 800, "threads": 4}},
    }
    over = strategy.parse_overrides(
        "produce.hif.SELECT_CARD=p_hif,"
        "idols.i_card-skin-shro-3-007.exam.hif=gakumas_engine,"
        "idols.shro.produce.hajime.ACTION_SELECT=p_shro,"
        "options.gakumas_engine.budget_ms=1500,"
        "idols.shro.options.hif.gakumas_engine.mode=public-tree",
        None,
    )
    assert over["_warnings"] == []
    s = strategy.from_dict(strategy.merge(base, over))
    assert s.warnings == []
    assert s.produce_for("SELECT_CARD", mode="hif") == "p_hif"
    assert s.produce_for("SELECT_CARD", mode="nia") == "p0"
    assert s.exam_for("hif", idol="i_card-shro-3-007") == "gakumas_engine"
    assert s.produce_for("ACTION_SELECT", mode="hajime", idol="i_card-shro-3-007") == "p_shro"
    assert s.options_for("gakumas_engine", mode="hif", idol="i_card-shro-3-007") == {
        "budget_ms": 1500,
        "threads": 4,
        "mode": "public-tree",
    }
