"""日程模板（hiro.state.schedule_templates）：schema 校验、按模式 / 偶像分层合并、条件分支、优先级列表、合法性回退，
以及没有使用者模板时 H.I.F / 初 / N.I.A 的选行动和原来完全一样。写法见 docs/schedule-templates.md。"""

from __future__ import annotations

import json

from hiro.state import schedule_templates as stt

import pytest

# 抽离前硬编码在 hiro.state.knowledge 的模板（2026-12-03 之前），回归基准
OLD_TEMPLATE = {
    "produce-007": {1: "gift", 2: "training", 3: "class", 4: "training", 5: "outing", 6: "class", 8: None, 9: "training",
                    10: "class", 11: "training", 12: "shop", 14: None, 15: "training", 16: "gift", 17: "class",
                    18: "training", 19: "special_guidance"},
    "produce-008": {1: "class", 2: "training", 3: "gift", 4: "class", 5: "training", 6: "shop"},
}  # fmt: skip


def _old_option(mode, step, stamina):
    opt = OLD_TEMPLATE.get(mode, {}).get(step)
    if opt is None and step in OLD_TEMPLATE.get(mode, {}):
        return "outing" if stamina < 21 else "gift"
    return opt


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    """每个用例自己的 HIRO_HOME，不读开发机上真的模板文件。"""
    monkeypatch.setenv("HIRO_HOME", str(tmp_path / "home"))
    monkeypatch.delenv(stt.ENV, raising=False)
    stt.reset()
    yield
    stt.reset()


def _write(tmp_path, data, name="t.json"):
    p = tmp_path / name
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return p


def _use(monkeypatch, *paths):
    import os

    monkeypatch.setenv(stt.ENV, os.pathsep.join(str(p) for p in paths))
    stt.reset()


# ---------------------------------------------------------------- 内置模板 = 原来的硬编码
def test_builtin_matches_old_hardcoded_template():
    from hiro.state import knowledge

    assert knowledge.SCHEDULE_TEMPLATE == OLD_TEMPLATE
    assert knowledge.OUTING_HP_LINE == 21
    for mode in ("produce-007", "produce-008", "produce-001", "produce-004"):
        for step in range(22):
            for hp in (0, 5, 20, 21, 22, 33):
                assert knowledge.template_option(mode, step, hp) == _old_option(mode, step, hp), (mode, step, hp)


def test_builtin_file_has_no_warnings():
    t = stt.load([])
    assert t.errors == [] and t.warnings == []


def test_builtin_exec_auto_keeps_old_rule_vs_llm_split():
    """原来：差し入れ / 外出 / 相談 / 特別指導 规则直接定，课程 / 授業 交给 LLM。auto 换算后一样。"""
    for step, want in ((1, "rule"), (2, "hint"), (3, "hint"), (5, "rule"), (12, "rule"), (19, "rule")):
        res = stt.resolve("produce-007", step, stamina=30)
        assert res.builtin and res.exec == want and res.auto, step
    assert stt.resolve("produce-007", 7, stamina=30) is None  # 考试日没有模板
    assert stt.resolve("produce-001", 3, stamina=30) is None  # 初没有内置模板


# ---------------------------------------------------------------- schema
@pytest.mark.parametrize(
    "raw,want",
    [
        ("gift", stt.Spec("gift")),
        ("training:Da:sp", stt.Spec("training", "Da", True)),
        ("Training:vo", stt.Spec("training", "Vo")),
        ("class:main", stt.Spec("class", "main")),
        ("special_guidance", stt.Spec("special_guidance")),
        ("sales", stt.Spec("sales")),
        ("allowance", stt.Spec("allowance")),
    ],
)
def test_parse_spec_ok(raw, want):
    assert stt.parse_spec(raw) == want


@pytest.mark.parametrize(
    "raw",
    ["", "dance", "gift:Da", "class:sp", "training:Da:Vo", "training:xx", 3, None, "rest:sp"],
)
def test_parse_spec_rejects(raw):
    with pytest.raises(ValueError):
        stt.parse_spec(raw)


@pytest.mark.parametrize(
    "raw",
    [
        {"if": {"stamina_lt": 21}},  # 没有 then
        {"if": {"hp": 3}, "then": "gift"},  # 不认识的条件
        {"if": {"stamina_lt": "21"}, "then": "gift"},  # 值不是数字 / $参数
        {"then": "gift"},  # 没有 if
        {"do": "gift", "exec": "always"},
        {"do": []},
        {"do": "gift", "foo": 1},
        {"if": {"p_gte": 100}, "then": "shop", "exec": "rule"},  # exec 要写在叶子里
        {"note": "只有说明"},
    ],
)
def test_parse_entry_rejects(raw):
    with pytest.raises(ValueError):
        stt.parse_entry(raw, "x")


def test_parse_entry_forms():
    assert stt.parse_entry("gift") == stt.Leaf((stt.Spec("gift"),))
    assert stt.parse_entry(None) == stt.Leaf(())
    assert stt.parse_entry("builtin") == stt.Leaf(())
    lst = stt.parse_entry(["training:main:sp", "rest"])
    assert [s.text for s in lst.specs] == ["training:main:sp", "rest"]
    obj = stt.parse_entry({"do": ["shop", "gift"], "exec": "hint", "note": "n"})
    assert obj.exec == "hint" and obj.note == "n" and len(obj.specs) == 2
    br = stt.parse_entry({"if": {"p_gte": 100}, "then": "shop"})
    assert isinstance(br, stt.Branch) and br.other == stt.Leaf(())


def test_file_level_problems_are_warnings_not_crash(tmp_path):
    tf = stt.parse(
        {
            "version": 1,
            "extra": 1,
            "modes": {
                "hif.qualify": {
                    "steps": {"1": "dance", "2": "gift", "0": "gift", "x": "gift", "3-1": "gift"},
                    "foo": 1,
                },
                "hif.final": {"steps": {"1": "gift"}},
                "nia.regular": {"steps": {"1": "gift"}},
            },
            "plans": {"cute": {"modes": {}}, "logic": {"modes": {"hajime": {"steps": {"*": "rest"}}}}},
            "idols": {"": {"modes": {}}, "shro": {"steps": {}}},
            "params": {"outing_hp_line": "21"},
        },
        "u.json",
    )
    assert tf.errors == []
    text = "\n".join(tf.warnings)
    for frag in (
        "extra",
        "dance",
        "[0]",
        "[x]",
        "[3-1]",
        "foo",
        "hif.final",
        "nia.regular",
        "cute",
        "shro",
        "outing_hp_line",
    ):
        assert frag in text, frag
    # 写对的部分照常生效
    assert 2 in tf.blocks[("", "", "hif.qualify")].exact
    assert ("plans", "logic", "hajime") in tf.blocks


def test_whole_file_errors(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert stt.read_file(bad).errors
    assert stt.read_file(tmp_path / "missing.json").errors
    assert stt.parse({"version": 2}).errors
    assert stt.parse([1, 2]).errors


def test_broken_user_file_falls_back_to_builtin(tmp_path, monkeypatch):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    _use(monkeypatch, bad)
    t = stt.load()
    assert t.errors and t.files[-1].errors
    res = stt.resolve("produce-007", 1, stamina=30)
    assert res.builtin and res.primary == "gift"


# ---------------------------------------------------------------- 分层合并
LAYERED = {
    "version": 1,
    "modes": {
        "hif": {"steps": {"1": "shop", "2": "rest"}},
        "hif.qualify": {"steps": {"1": "outing"}},
        "hajime": {"steps": {"*": "rest", "3-6": "class", "4": "gift"}},
    },
    "plans": {"logic": {"modes": {"hif.qualify": {"steps": {"1": "special_guidance"}}}}},
    "idols": {
        "shro": {"modes": {"hif": {"steps": {"1": "class:Vo"}}}},
        "i_card-shro-3-007": {"modes": {"hif.qualify": {"steps": {"1": "training:Da:sp"}}}},
        "i_card-skin-kllj-3-001": {"modes": {"hif.main": {"steps": {"1": "gift"}}}},
    },
}


def test_layer_priority_card_char_plan_mode_family(tmp_path, monkeypatch):
    _use(monkeypatch, _write(tmp_path, LAYERED))

    def first(**kw):
        return stt.resolve("produce-007", 1, stamina=30, **kw)

    r = first(idol="i_card-skin-shro-3-007")  # skin id 归到偶像卡 id
    assert r.primary == "training" and r.specs[0].attr == "Da" and r.layer == "idols.i_card-shro-3-007 · hif.qualify"
    r = first(idol="i_card-shro-1-001")  # 同一角色别的卡：角色层
    assert r.specs[0].text == "class:Vo" and r.layer == "idols.shro · hif"
    r = first(idol="i_card-hski-1-001", plan="logic")
    assert r.primary == "special_guidance" and r.layer == "plans.logic · hif.qualify"
    r = first(idol="i_card-hski-1-001", plan="sense")
    assert r.primary == "outing" and r.layer == "hif.qualify"  # 模式+难度 > 模式
    assert stt.resolve("produce-008", 1, stamina=30).primary == "shop"  # 只有家族层写了
    assert stt.resolve("produce-008", 1, stamina=30, idol="i_card-kllj-3-001").primary == "gift"
    # 使用者没写的步：落到内置
    r = stt.resolve("produce-007", 5, stamina=30, idol="i_card-shro-3-007")
    assert r.builtin and r.primary == "outing"
    # 家族层第 2 天 rest 盖过内置的 hif.qualify 第 2 天（使用者整体在内置之上）
    assert stt.resolve("produce-007", 2, stamina=30).primary == "rest"


def test_step_keys_exact_over_range_over_star(tmp_path, monkeypatch):
    _use(monkeypatch, _write(tmp_path, LAYERED))
    got = {s: stt.resolve("produce-001", s, stamina=30).primary for s in (1, 3, 4, 6, 7)}
    assert got == {1: "rest", 3: "class", 4: "gift", 6: "class", 7: "rest"}
    # step 没读到：只有 "*" 能用
    r = stt.resolve("produce-001", None, stamina=30)
    assert r.primary == "rest" and r.step_key == "*"
    assert stt.resolve("produce-002", 0, stamina=30).primary == "rest"  # 家族层对所有难度都生效


def test_narrower_range_wins(tmp_path, monkeypatch):
    _use(monkeypatch, _write(tmp_path, {"modes": {"nia": {"steps": {"1-20": "gift", "5-6": "outing"}}}}))
    assert stt.resolve("produce-004", 5, stamina=30).primary == "outing"
    assert stt.resolve("produce-004", 7, stamina=30).primary == "gift"


def test_null_blocks_lower_layers(tmp_path, monkeypatch):
    """ "*": null：这一层没写的步一律交回内置规则（挡住内置的もりし模板），写了的照用。"""
    _use(monkeypatch, _write(tmp_path, {"modes": {"hif.qualify": {"steps": {"*": None, "3": "class:Da"}}}}))
    r = stt.resolve("produce-007", 1, stamina=30)
    assert r is not None and r.specs == () and r.primary is None and not r.builtin
    assert stt.resolve("produce-007", 3, stamina=30).specs[0].attr == "Da"
    assert stt.resolve("produce-008", 1, stamina=30).builtin  # 本战不受影响


def test_later_user_file_wins_and_params_merge(tmp_path, monkeypatch):
    a = _write(
        tmp_path, {"params": {"outing_hp_line": 25, "x": 1}, "modes": {"hif": {"steps": {"1": "shop"}}}}, "a.json"
    )
    b = _write(tmp_path, {"modes": {"hif": {"steps": {"1": "rest"}, "params": {"x": 2}}}}, "b.json")
    _use(monkeypatch, a, b)
    r = stt.resolve("produce-007", 1, stamina=30)
    assert r.primary == "rest" and r.file.endswith("b.json")
    assert r.params["outing_hp_line"] == 25 and r.params["x"] == 2
    assert stt.param("outing_hp_line", 21, mode="produce-007") == 25


def test_hiro_home_file_and_env_off(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    (home / stt.USER_FILE).write_text(json.dumps({"modes": {"hif": {"steps": {"1": "shop"}}}}), encoding="utf-8")
    stt.reset()
    assert stt.resolve("produce-007", 1, stamina=30).primary == "shop"
    monkeypatch.setenv(stt.ENV, "off")
    stt.reset()
    assert stt.resolve("produce-007", 1, stamina=30).primary == "gift"


def test_cache_reloads_after_edit(tmp_path, monkeypatch):
    import os
    import time

    p = _write(tmp_path, {"modes": {"hif": {"steps": {"1": "shop"}}}})
    _use(monkeypatch, p)
    assert stt.resolve("produce-007", 1, stamina=30).primary == "shop"
    p.write_text(json.dumps({"modes": {"hif": {"steps": {"1": "rest"}}}}), encoding="utf-8")
    t = time.time() + 5
    os.utime(p, (t, t))
    assert stt.resolve("produce-007", 1, stamina=30).primary == "rest"


def test_plan_lookup_only_when_plans_used(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(stt, "_plan_of", lambda idol: calls.append(idol) or "logic")
    _use(monkeypatch, _write(tmp_path, {"modes": {"hif": {"steps": {"1": "shop"}}}}))
    stt.resolve("produce-007", 1, stamina=30, idol="i_card-shro-3-007")
    assert calls == []
    _use(monkeypatch, _write(tmp_path, LAYERED, "l.json"))
    r = stt.resolve("produce-007", 1, stamina=30, idol="i_card-hski-1-001")
    assert calls == ["i_card-hski-1-001"] and r.primary == "special_guidance"


# ---------------------------------------------------------------- 条件分支
def test_builtin_day8_branch_uses_outing_line():
    r = stt.resolve("produce-007", 8, stamina=20)
    assert r.primary == "outing" and "体力 20 < 21 成立" in r.branch and r.exec == "rule"
    r = stt.resolve("produce-007", 14, stamina=21)
    assert r.primary == "gift" and "不成立" in r.branch


def test_param_override_changes_builtin_branch(tmp_path, monkeypatch):
    """改 outing_hp_line 就能改内置第 8 / 14 天的分界线，不用重写条目。"""
    _use(monkeypatch, _write(tmp_path, {"params": {"outing_hp_line": 25}}))
    assert stt.resolve("produce-007", 8, stamina=23).primary == "outing"


def test_nested_and_multi_conditions(tmp_path, monkeypatch):
    entry = {
        "if": {"p_gte": 100, "stamina_gte": 10},
        "then": "shop",
        "else": {"if": {"stamina_pct_lt": 50}, "then": "rest", "else": ["gift", "outing"]},
    }
    _use(monkeypatch, _write(tmp_path, {"modes": {"hajime": {"steps": {"5": entry}}}}))

    def at(**kw):
        return stt.resolve("produce-002", 5, **kw)

    assert at(stamina=20, max_stamina=30, produce_point=120).primary == "shop"
    assert at(stamina=9, max_stamina=30, produce_point=120).primary == "rest"  # 体力 < 10 → else → 30% < 50%
    assert [s.option for s in at(stamina=25, max_stamina=30, produce_point=50).specs] == ["gift", "outing"]
    # 条件要的字段没读到：这一步不用模板（交回内置），不猜
    r = at(stamina=20, max_stamina=30, produce_point=None)
    assert r.specs == () and "没有" in r.branch


def test_missing_param_reference_falls_back(tmp_path, monkeypatch):
    _use(
        monkeypatch,
        _write(tmp_path, {"modes": {"hif": {"steps": {"1": {"if": {"stamina_lt": "$nope"}, "then": "rest"}}}}}),
    )
    r = stt.resolve("produce-007", 1, stamina=10)  # 拼错的 $参数：这一层跳过，往下找（内置第 1 天是 gift），不挡住下层
    assert r.builtin and r.primary == "gift"


def test_undefined_param_skips_layer_with_warning(tmp_path, monkeypatch, caplog):
    import logging

    _use(
        monkeypatch,
        _write(
            tmp_path, {"modes": {"hif.qualify": {"steps": {"1": {"if": {"stamina_lt": "$nope"}, "then": "outing"}}}}}
        ),
    )
    with caplog.at_level(logging.WARNING, logger=stt.logger.name):
        r = stt.resolve("produce-007", 1, stamina=30)
    assert r.builtin and r.primary == "gift"
    assert any("$nope" in rec.getMessage() for rec in caplog.records)


def test_param_order_later_file_top_level_beats_earlier_file_block(tmp_path, monkeypatch):
    """多个文件：后面文件的顶层 params 要压过前面文件模式块里的 params（按文件从低到高，每个文件内粗 → 细）。"""
    a = _write(tmp_path, {"modes": {"hif.qualify": {"params": {"outing_hp_line": 10}}}}, "a.json")
    b = _write(tmp_path, {"params": {"outing_hp_line": 23}}, "b.json")
    _use(monkeypatch, a, b)
    r = stt.resolve("produce-007", 8, stamina=18)
    assert r.primary == "outing" and r.params["outing_hp_line"] == 23
    assert stt.param("outing_hp_line", 21, mode="produce-007") == 23
    _use(monkeypatch, b, a)  # 反过来：a 的块在后，压过 b 的顶层
    assert stt.resolve("produce-007", 8, stamina=18).primary == "gift"
    assert stt.param("outing_hp_line", 21, mode="produce-007") == 10


def test_deeply_nested_user_file_is_unusable_but_builtin_works(tmp_path, monkeypatch):
    deep = tmp_path / "deep.json"
    deep.write_text("[" * 5000 + "]" * 5000, encoding="utf-8")
    tf = stt.read_file(deep)
    assert tf.errors and not tf.blocks
    _use(monkeypatch, deep)
    r = stt.resolve("produce-007", 1, stamina=30)
    assert r.builtin and r.primary == "gift"
    from hiro.brain.deciders import _schedule_safe

    assert _schedule_safe("produce-007", 1, stamina=30).primary == "gift"


def test_deeply_nested_branches_do_not_raise():
    entry: object = "rest"
    for _ in range(3000):
        entry = {"if": {"stamina_lt": 5}, "then": "gift", "else": entry}
    tf = stt.parse({"modes": {"hif": {"steps": {"1": entry}}}})
    assert tf.errors and not tf.blocks


def test_undefined_param_problems_listed(tmp_path):
    p = _write(tmp_path, {"params": {"mine": 3}, "modes": {"hif": {"steps": {
        "1": {"if": {"stamina_lt": "$nope"}, "then": "rest"},
        "2": {"if": {"stamina_lt": "$mine"}, "then": "rest"},
        "3": {"if": {"stamina_lt": "$outing_hp_line"}, "then": "rest"}}}}})  # fmt: skip
    problems = stt.param_problems([stt.read_file(stt.BUILTIN_PATH, builtin=True), stt.read_file(p)])
    assert len(problems) == 1 and "$nope" in problems[0]


# ---------------------------------------------------------------- 优先级列表
def test_pick_first_legal_in_priority_order():
    res = stt.Resolved(mode="produce-001", step=3, specs=tuple(stt.parse_spec(x) for x in ("training:main:sp", "class:Vi", "rest")),
                       exec="rule", auto=False, builtin=False, layer="hajime", file="t.json", step_key="3")  # fmt: skip
    rows = [{"option": "training", "attr": "Vo", "sp": True}, {"option": "class", "attr": "Vi"}, {"option": "rest"}]
    spec, hits, skipped = stt.pick(res, rows, [0, 1, 2], "Vo")
    assert spec.option == "training" and hits == [0] and skipped == []
    spec, hits, skipped = stt.pick(res, rows, [1, 2], "Vo")  # 课程不合法（体力不够之类）
    assert spec.option == "class" and hits == [1] and skipped == ["课程 Vo SP不合法"]
    spec, hits, skipped = stt.pick(res, rows, [0, 1, 2], "Da")  # 主属性 Da 的 SP 课今天没有
    assert spec.option == "class" and "今天没有" in skipped[0]
    spec, hits, _ = stt.pick(res, rows, [0, 1, 2], None)  # 主属性不知道：main 不匹配，不猜
    assert spec.option == "class"
    spec, hits, skipped = stt.pick(res, rows, [], "Vo")
    assert spec is None and hits == [] and len(skipped) == 3


def test_auto_exec_by_family(tmp_path, monkeypatch):
    _use(monkeypatch, _write(tmp_path, {"modes": {
        "hif": {"steps": {"1": "training", "2": "training:Da", "3": ["gift", "class"], "4": {"do": "gift", "exec": "hint"}}},
        "hajime": {"steps": {"1": "training"}},
        "nia": {"exec": "hint", "steps": {"1": "gift", "2": {"do": "gift", "exec": "rule"}}},
    }}))  # fmt: skip
    ex = {s: stt.resolve("produce-007", s, stamina=30).exec for s in (1, 2, 3, 4)}
    assert ex == {1: "hint", 2: "rule", 3: "hint", 4: "hint"}
    assert stt.resolve("produce-001", 1, stamina=30).exec == "rule"  # 初 / N.I.A 没有 LLM：auto = 直接执行
    assert stt.resolve("produce-004", 1, stamina=30).exec == "hint"  # 块级 exec
    assert stt.resolve("produce-004", 2, stamina=30).exec == "rule"  # 条目盖过块


# ---------------------------------------------------------------- 示例文件
def test_shipped_example_is_valid():
    from pathlib import Path

    ex = Path(__file__).resolve().parents[1] / "examples" / "schedule-templates" / "example.json"
    tf = stt.read_file(ex)
    assert tf.errors == [] and tf.warnings == []
    assert tf.blocks


# ---------------------------------------------------------------- PR #353 第三轮审查
def test_conftest_forces_templates_off(monkeypatch):
    """测试入口把 HIRO_SCHEDULE_TEMPLATES 设成 off（不是 setdefault）：开发机 shell 里设过也不继承。"""
    import importlib.util
    import os
    from pathlib import Path

    monkeypatch.setenv(stt.ENV, "/some/dev/machine/templates.json")
    spec = importlib.util.spec_from_file_location("_conftest_probe", Path(__file__).parent / "conftest.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert os.environ[stt.ENV] == "off"


def test_mode_key_rejects_trailing_dot():
    for bad in ("hif.", "hajime.", "nia.", "hif.nope"):
        assert not stt._mode_key_ok(bad), bad
    for ok in ("hif", "hif.qualify", "hif.main", "hajime", "hajime.pro", "nia.master"):
        assert stt._mode_key_ok(ok), ok
    tf = stt.parse({"modes": {"hif.": {"steps": {"1": "gift"}}}})
    assert not tf.blocks and any("不认识的模式" in w for w in tf.warnings)


def test_condition_with_any_missing_reading_is_undecidable_regardless_of_key_order():
    """条件里任何一个读数 / 参数缺了就交回内置：前面的条件已经不成立也一样（不能因为键的顺序提前进 else）。"""
    for cond in ({"stamina_lt": 21, "p_gte": 100}, {"p_gte": 100, "stamina_lt": 21}):
        tf = stt.parse({"modes": {"hif.qualify": {"steps": {"1": {"if": cond, "then": "outing", "else": "gift"}}}}})
        node = tf.blocks[("", "", "hif.qualify")].exact[1]
        trail: list[str] = []
        got = stt._eval(
            node, {"stamina": 30, "produce_point": None}, {}, trail
        )  # 体力 30：stamina_lt 21 不成立；P 点没读到
        assert got is None and trail and "没有" in trail[-1], cond
        got = stt._eval(node, {"stamina": 10, "produce_point": 150}, {}, [])  # 读数齐全：照旧 AND
        assert [s.option for s in got.specs] == ["outing"]
        got = stt._eval(node, {"stamina": 30, "produce_point": 150}, {}, [])
        assert [s.option for s in got.specs] == ["gift"]
    tf = stt.parse(
        {
            "modes": {
                "hif.qualify": {
                    "steps": {"1": {"if": {"stamina_lt": 21, "p_gte": "$nope"}, "then": "outing", "else": "gift"}}
                }
            }
        }
    )
    node = tf.blocks[("", "", "hif.qualify")].exact[1]
    assert stt._eval(node, {"stamina": 30, "produce_point": 150}, {}, []) is None  # 参数没定义也一样


def test_param_problems_only_counts_params_that_can_apply(tmp_path):
    def probe(data):
        p = _write(tmp_path, data)
        return stt.param_problems([stt.read_file(stt.BUILTIN_PATH, builtin=True), stt.read_file(p)])

    step = {"if": {"stamina_lt": "$x"}, "then": "rest"}
    # 只在别的模式块里定义：不算
    assert len(probe({"modes": {"hif.qualify": {"steps": {"1": step}}, "hif.main": {"params": {"x": 5}}}})) == 1
    assert len(probe({"modes": {"hif.main": {"steps": {"1": step}}, "hajime": {"params": {"x": 5}}}})) == 1
    # 家族块里的步骤只在 qualify 定义：main 里用不到，也算缺
    assert len(probe({"modes": {"hif": {"steps": {"1": step}}, "hif.qualify": {"params": {"x": 5}}}})) == 1
    # 文件顶层跨模式可用；同模式 / 家族块里定义可用
    assert probe({"params": {"x": 5}, "modes": {"hif.qualify": {"steps": {"1": step}}}}) == []
    assert probe({"modes": {"hif": {"steps": {"1": step}, "params": {"x": 5}}}}) == []
    assert probe({"modes": {"hif.qualify": {"steps": {"1": step}}, "hif": {"params": {"x": 5}}}}) == []
    # 别的偶像层里定义的：不算
    other = {"idols": {"kllj": {"modes": {"hif": {"params": {"x": 5}}}}}}
    assert len(probe({**other, "idols": {**other["idols"], "shro": {"modes": {"hif": {"steps": {"1": step}}}}}})) == 1
    # 同偶像的卡级 / 角色级互相可用
    assert probe({"idols": {"shro": {"modes": {"hif": {"params": {"x": 5}}}},
                            "i_card-shro-3-007": {"modes": {"hif": {"steps": {"1": step}}}}}}) == []  # fmt: skip
