"""日程模板接进选行动决策器（ProduceDeciders.action_select）：H.I.F 的规则直接执行 / 交给 LLM 参考、初 / N.I.A 的优先级列表，
模板里的动作不合法时安全回退到内置规则 / LLM，模板出错不影响决策。"""

from __future__ import annotations

import json
from dataclasses import replace

from hiro.brain.deciders import ProduceDeciders
from hiro.brain.llm import LLMResult
from hiro.brain.state import CAMPUS_HIRO
from hiro.contracts import ActionKind, GameState
from hiro.state import schedule_templates as stt

import pytest


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("HIRO_HOME", str(tmp_path / "home"))
    monkeypatch.delenv(stt.ENV, raising=False)
    stt.reset()
    yield
    stt.reset()


@pytest.fixture
def use(tmp_path, monkeypatch):
    def _use(data):
        p = tmp_path / "t.json"
        p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        monkeypatch.setenv(stt.ENV, str(p))
        stt.reset()

    return _use


class FakeLLM:
    def __init__(self, choice=0):
        self.choice, self.users = choice, []

    def ask_json(self, system, user):
        self.users.append(json.loads(user))
        return LLMResult(data={"choice": self.choice, "reason": "fake"}, raw="", seconds=0.0)


# ---------------------------------------------------------------- H.I.F
LESSONS = [{"option": "training", "attr": a, "hp_cost": 6, "sp": False} for a in ("Vo", "Da", "Vi")] + [
    {"option": "training", "attr": "Da", "hp_cost": 8, "sp": True},
    {"option": "rest"},
]
DAY1 = [{"option": "shop"}, {"option": "gift"}, {"option": "special_guidance"}, {"option": "rest"}]


def _hif(step, options, *, mode="produce-007", stamina=30, p=150, idol="i_card-shro-3-007"):
    produce = {"idol_card_id": idol, "mode": mode, "step": step, "stamina": stamina, "max_stamina": 33, "produce_point": p,
               "params": {"Vo": 400, "Da": 600, "Vi": 300}, "growth_permil": {"Vo": 1100, "Da": 1300, "Vi": 1000}, "star": 10}  # fmt: skip
    return GameState.from_dict({"mode": "produce", "page": {"name": "ACTION_SELECT", "area": "produce"}, "produce": produce,
                                "page_fields": {"options": options}})  # fmt: skip


def _decide(gs, llm=None):
    return ProduceDeciders(CAMPUS_HIRO, llm).decide("ACTION_SELECT", gs)


def _args(d):
    a = d.action.args
    return a.get("option"), a.get("attr"), a.get("sp")


@pytest.mark.master
def test_hif_no_user_template_keeps_builtin_reason():
    d = _decide(_hif(1, DAY1))
    assert d.source == "rule" and _args(d)[0] == "gift"
    assert d.reason == "社区模板：第 1 天 差し入れ（规则直接定，不调 LLM）" and d.warnings == []


@pytest.mark.master
def test_hif_user_rule_picks_exact_lesson(use):
    use({"modes": {"hif.qualify": {"steps": {"2": "training:Vi"}}}})
    d = _decide(_hif(2, LESSONS))
    assert d.source == "rule" and _args(d)[:2] == ("training", "Vi")
    assert d.reason.startswith("日程模板（hif.qualify（t.json））：第 2 天") and "不调 LLM" in d.reason


@pytest.mark.master
def test_hif_user_rule_main_attr_sp(use):
    use({"idols": {"shro": {"modes": {"hif": {"steps": {"2": "training:main:sp"}}}}}})
    d = _decide(_hif(2, LESSONS))
    assert _args(d) == ("training", "Da", True) and "idols.shro · hif" in d.reason


@pytest.mark.master
def test_hif_priority_list_skips_missing_option(use):
    use({"modes": {"hif.qualify": {"steps": {"1": ["outing", "special_guidance", "gift"]}}}})
    d = _decide(_hif(1, DAY1))
    assert d.source == "rule" and _args(d)[0] == "special_guidance"
    assert "跳过 外出今天没有" in d.reason


@pytest.mark.master
def test_hif_illegal_template_falls_back_with_warning(use):
    """SP 课要 8 体力，只剩 7（普通课 6 还能上）：模板动作不合法，不硬选，交回内置（这里没有 LLM → 兜底），并记一条 warning。"""
    use({"modes": {"hif.qualify": {"steps": {"2": "training:Da:sp"}}}})
    d = _decide(_hif(2, LESSONS, stamina=7))
    assert _args(d) != ("training", "Da", True)
    assert any("交回内置规则" in w and "不合法" in w for w in d.warnings), d.warnings
    d = _decide(_hif(2, LESSONS, stamina=4))  # 只剩休息合法：照原来「只有一个体力够的行动」，模板不参与
    assert _args(d)[0] == "rest" and d.source == "rule"


@pytest.mark.master
def test_hif_template_option_not_on_page_falls_back(use):
    """玩家写的外出今天没有：记 warning，内置模板（第 1 天 差し入れ）接着用，不再像没有模板一样走兜底。"""
    use({"modes": {"hif.qualify": {"steps": {"1": "outing"}}}})
    d = _decide(_hif(1, DAY1))
    assert d.source == "rule" and _args(d)[0] == "gift" and d.reason.startswith("社区模板：第 1 天")
    assert any("今天没有" in w for w in d.warnings)


@pytest.mark.master
def test_hif_hint_goes_to_llm_with_player_template(use):
    use({"modes": {"hif.qualify": {"steps": {"2": {"do": "training:Vi", "exec": "hint", "note": "补 Vi"}}}}})
    llm = FakeLLM(choice=0)
    d = _decide(_hif(2, LESSONS), llm)
    assert d.source == "llm" and len(llm.users) == 1  # 主属性课程规则没抢先定
    u = llm.users[0]
    assert u["社区模板"]["今天"] == "training"  # 社区原模板照给
    assert u["玩家日程模板"]["今天"] == ["training:Vi"] and "补 Vi" in u["玩家日程模板"]["怎么用"]


@pytest.mark.master
def test_hif_hint_llm_invalid_falls_back_to_template_choice(use):
    use({"modes": {"hif.qualify": {"steps": {"2": {"do": "training:Vi", "exec": "hint"}}}}})
    d = _decide(_hif(2, LESSONS), FakeLLM(choice=99))
    assert d.source == "fallback" and _args(d)[:2] == ("training", "Vi")


@pytest.mark.master
def test_hif_llm_payload_unchanged_without_user_template():
    llm = FakeLLM(choice=0)
    _decide(
        _hif(3, [{"option": "class", "attr": a, "hp_cost": 5} for a in ("Vo", "Da", "Vi")] + [{"option": "rest"}]), llm
    )
    assert "玩家日程模板" not in llm.users[0] and llm.users[0]["社区模板"]["今天"] == "class"


@pytest.mark.master
def test_hif_other_idol_template_does_not_apply(use):
    use({"idols": {"kllj": {"modes": {"hif": {"steps": {"1": "shop"}}}}}})
    d = _decide(_hif(1, DAY1))
    assert _args(d)[0] == "gift" and d.reason.startswith("社区模板")
    d = _decide(_hif(1, DAY1, idol="i_card-kllj-3-001"))
    assert _args(d)[0] == "shop" and "idols.kllj" in d.reason


@pytest.mark.master
def test_hif_null_hands_day_back_to_builtin_rules(use):
    """ "*": null 挡住内置的もりし模板：第 1 天不再按模板直接差し入れ，交给兜底 / LLM（不算模板失败，没有 warning）。"""
    use({"modes": {"hif.qualify": {"steps": {"*": None}}}})
    d = _decide(_hif(1, DAY1))
    assert d.source == "fallback" and d.warnings == [] and "社区模板：无" in d.reason


@pytest.mark.master
def test_hif_rest_blocked_still_respected(use):
    """模板写了休息，但休息被拦（明天开考零收益之类）：不选休息。"""
    use({"modes": {"hif.qualify": {"steps": {"12": "rest"}}}})
    d = _decide(_hif(12, [{"option": "shop"}, {"option": "special_guidance"}, {"option": "rest"}], stamina=30))
    assert _args(d)[0] != "rest"


@pytest.mark.master
def test_hif_template_error_never_breaks_decision(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("broken")

    monkeypatch.setattr(stt, "resolve", boom)
    d = _decide(_hif(1, DAY1))
    # 选行动页上真能执行的动作（不是 decider=action_select 的 WAIT）
    assert d.action.kind == ActionKind.PRODUCE_NEXT and d.action.args["option"] in {o["option"] for o in DAY1}
    assert d.decider == "action_select"


@pytest.mark.master
def test_hif_user_layer_error_still_uses_builtin_template(monkeypatch):
    """使用者那层读 / 解析出错：重试只有内置的模板，第 1 天照内置选 差し入れ。"""

    def boom():
        raise RuntimeError("broken user files")

    monkeypatch.setattr(stt, "user_paths", boom)
    d = _decide(_hif(1, DAY1))
    assert d.action.kind == ActionKind.PRODUCE_NEXT and _args(d)[0] == "gift" and d.source == "rule"
    assert d.reason == "社区模板：第 1 天 差し入れ（规则直接定，不调 LLM）"


# ---------------------------------------------------------------- 初 / N.I.A
def _opt(option, attr=None, sp=None, hp_cost=None):
    return {"option": option, "attr": attr, "sp": sp, "hp_cost": hp_cost}


def _hn(options, *, mode="produce-001", step=3, stamina=30, max_stamina=30, p=0, idol="i_card-shro-3-007", main="Vo"):
    return GameState(produce={"mode": mode, "step": step, "stamina": stamina, "max_stamina": max_stamina, "produce_point": p,
                              "params": {"Vo": 300, "Da": 200, "Vi": 150}, "idol_card_id": idol, "main_attr": main},
                     page_fields={"options": options})  # fmt: skip


def _act(gs):
    return ProduceDeciders(CAMPUS_HIRO, None).action_select(gs)


CLASSES = [_opt("class", "Vo"), _opt("class", "Da"), _opt("class", "Vi"), _opt("rest")]


def test_hajime_no_template_unchanged():
    from hiro.brain.hajime_nia import Status, choose_action

    gs = _hn([_opt("allowance"), _opt("outing"), _opt("rest")], stamina=28)
    d = _act(gs)
    st = Status(mode="produce-001", step=3, stamina=28, max_stamina=30, produce_point=0,
                params={"Vo": 300, "Da": 200, "Vi": 150}, main_attr="Vo", idol="i_card-shro-3-007")  # fmt: skip
    _, reason, _ = choose_action(st, [_opt("allowance"), _opt("outing"), _opt("rest")])
    assert d.reason == reason and d.action.args["option"] == "allowance" and d.warnings == []


def test_hajime_star_priority_list(use):
    use({"modes": {"hajime": {"steps": {"*": ["class:Vi", "rest"]}}}})
    d = _act(_hn(CLASSES))
    assert d.source == "rule" and d.action.args["option"] == "class" and d.action.args["attr"] == "Vi"
    assert d.reason.startswith("日程模板（hajime（t.json））：第 3 周 授業 Vi")


def test_hajime_main_attr_and_lesson_tiebreak(use):
    use({"modes": {"hajime.regular": {"steps": {"3": "training"}}}})
    opts = [_opt("training", "Vo", False, 5), _opt("training", "Da", True, 7), _opt("rest")]
    d = _act(_hn(opts))
    assert (d.action.args["attr"], d.action.args["sp"]) == ("Da", True)  # 只写 training：内置挑法（SP 优先）
    use({"modes": {"hajime.regular": {"steps": {"3": "training:main"}}}})
    d = _act(_hn(opts))
    assert d.action.args["attr"] == "Vo"


def test_hajime_rest_blocked_when_full_skips_to_next(use):
    use({"modes": {"hajime": {"steps": {"*": ["rest", "allowance"]}}}})
    d = _act(_hn([_opt("rest"), _opt("allowance"), _opt("gift")], stamina=30))
    assert d.action.args["option"] == "allowance" and "跳过 休息（休息被拦" in d.reason


def test_hajime_master_rest_before_week6_is_illegal(use):
    use({"modes": {"hajime.master": {"steps": {"*": "rest"}}}})
    d = _act(_hn([_opt("rest"), _opt("gift")], mode="produce-003", step=3, stamina=10))
    assert d.action.args["option"] == "gift"
    assert any("交回内置规则" in w for w in d.warnings)


def test_shop_needs_points(use):
    use({"modes": {"hajime": {"steps": {"*": ["shop", "gift"]}}}})
    assert _act(_hn([_opt("shop"), _opt("gift")], p=0)).action.args["option"] == "gift"
    assert _act(_hn([_opt("shop"), _opt("gift")], p=150)).action.args["option"] == "shop"


def test_nia_lesson_stamina_and_step_specific(use):
    use({"modes": {"nia.pro": {"steps": {"3": ["training:Vi:sp", "sales"], "4": "gift"}}}})
    opts = [_opt("training", "Vi", True, 8), _opt("training", "Vo", True, 8), _opt("sales")]
    d = _act(_hn(opts, mode="produce-004", stamina=5))
    assert d.action.args["option"] == "sales" and "体力 5 不够" in d.reason
    d = _act(_hn(opts, mode="produce-004", stamina=20))
    assert (d.action.args["option"], d.action.args["attr"]) == ("training", "Vi")
    d = _act(_hn([_opt("gift"), _opt("outing")], mode="produce-004", step=4))
    assert d.action.args["option"] == "gift"
    d = _act(_hn([_opt("gift"), _opt("outing")], mode="produce-005", step=4))  # MASTER 没写 → 内置
    assert "日程模板" not in d.reason


def test_nia_param_cap_blocks_lesson(use, monkeypatch):
    from hiro.brain import hajime_nia

    monkeypatch.setattr(hajime_nia, "param_cap", lambda mode: 300)
    use({"modes": {"nia": {"steps": {"*": ["training:Vo", "gift"]}}}})
    d = _act(_hn([_opt("training", "Vo", False, 4), _opt("gift")], mode="produce-004"))
    assert d.action.args["option"] == "gift" and "到上限" in d.reason


def test_conditions_in_hajime(use):
    use({"modes": {"hajime": {"steps": {"*": {"if": {"stamina_pct_lt": 50}, "then": "rest", "else": "gift"}}}}})
    assert _act(_hn([_opt("rest"), _opt("gift")], stamina=10)).action.args["option"] == "rest"
    assert _act(_hn([_opt("rest"), _opt("gift")], stamina=25)).action.args["option"] == "gift"


def test_hint_in_hajime_only_notes(use):
    use({"modes": {"hajime": {"exec": "hint", "steps": {"*": "rest"}}}})
    d = _act(_hn([_opt("allowance"), _opt("outing"), _opt("rest")], stamina=28))
    assert d.action.args["option"] == "allowance"  # 内置规则照旧
    assert any("建议" in w and "不调 LLM" in w for w in d.warnings)


def test_idol_card_specific_hajime(use):
    use({"idols": {"i_card-shro-3-007": {"modes": {"hajime": {"steps": {"*": "gift"}}}}}})
    opts = [_opt("allowance"), _opt("gift"), _opt("rest")]
    assert _act(_hn(opts, stamina=28)).action.args["option"] == "gift"
    assert _act(_hn(opts, stamina=28, idol="i_card-hski-1-001")).action.args["option"] == "allowance"


def test_declined_option_not_chosen_by_template(use):
    use({"modes": {"hajime": {"steps": {"*": ["shop", "gift"]}}}})
    gs = _hn([_opt("shop"), _opt("gift")], p=150)
    gs = GameState(produce=gs.produce, page_fields={"options": gs.page_fields["options"], "declined_options": ["shop"]})
    assert _act(gs).action.args["option"] == "gift"


def test_farm_mode_ignores_templates(use, monkeypatch):
    from hiro.brain import farm

    use({"modes": {"hajime": {"steps": {"*": "gift"}}}})
    monkeypatch.setattr(farm, "mode", lambda: "bad")
    monkeypatch.setattr(farm, "pick_action", lambda *a, **k: None)
    monkeypatch.setattr(farm, "junk_cards", lambda *a, **k: [])
    monkeypatch.setattr(farm, "target_cards", list)
    d = _act(_hn([_opt("allowance"), _opt("gift"), _opt("rest")], stamina=28))
    assert d.action.args["option"] == "allowance" and "日程模板" not in d.reason


def test_hajime_template_error_never_breaks_decision(use, monkeypatch):
    from hiro.brain import hajime_nia

    use({"modes": {"hajime": {"steps": {"*": "gift"}}}})

    def boom(*a, **k):
        raise RuntimeError("broken")

    monkeypatch.setattr(hajime_nia, "choose_by_template", boom)
    d = _act(_hn([_opt("allowance"), _opt("gift"), _opt("rest")], stamina=28))
    assert d.action.args["option"] == "allowance" and any("出错" in w for w in d.warnings)


def test_missing_produce_point_is_undecidable_not_zero(use):
    """P 点没读到（None）：使用者的 p_gte 条件判断不了、交回内置；读到的 0 保留，条件照算。"""
    use({"modes": {"hajime": {"steps": {"*": {"if": {"p_gte": 100}, "then": "shop", "else": "gift"}}}}})
    opts = [_opt("allowance"), _opt("gift"), _opt("rest")]
    assert _act(_hn(opts, stamina=28, p=None)).action.args["option"] == "allowance"  # 内置规则
    assert _act(_hn(opts, stamina=28, p=0)).action.args["option"] == "gift"  # 0 是读到的值，p_gte 100 不成立 → else


def test_without_state_keeps_read_zero_stamina(use):
    opts = [{"option": "gift"}, {"option": "outing"}, {"option": "rest"}]

    def pick(stamina):
        produce = {"mode": "produce-007", "step": 8, "stamina": stamina, "idol_card_id": "i_card-shro-3-007"}
        return ProduceDeciders(CAMPUS_HIRO, None)._action_select_without_state(opts, produce).action.args["option"]

    assert pick(0) == "outing"  # 读到 0 体力（< 21）：外出
    assert pick(None) == "gift"  # 没读到：仍按内置的缺省 33


# ---------------------------------------------------------------- 状态不全降级路径
def _nostate(produce, opts, profile=CAMPUS_HIRO):
    return ProduceDeciders(profile, None)._action_select_without_state(opts, produce)


def test_without_state_uses_resolved_idol(use):
    """卡级 / 角色级模板在状态不全时也要匹配：原始局面有 idol_card_id 用它，没有用本局配置的偶像。"""
    use({"idols": {"kllj": {"modes": {"hif.qualify": {"steps": {"1": "shop"}}}}}})
    opts = [{"option": "shop"}, {"option": "gift"}, {"option": "rest"}]
    base = {"mode": "produce-007", "step": 1, "stamina": 30}
    assert _nostate(base, opts).action.args["option"] == "gift"  # 配置的偶像是 shro：kllj 的模板不适用
    assert (
        _nostate({**base, "idol_card_id": "i_card-kllj-3-001"}, opts).action.args["option"] == "shop"
    )  # 局面里有就用局面的
    kllj = replace(CAMPUS_HIRO, idol_id="i_card-kllj-3-001")
    assert _nostate(base, opts, kllj).action.args["option"] == "shop"  # 局面没写偶像：本局配置指定的偶像
    assert _nostate({**base, "idol_card_id": "i_card-shro-3-007"}, opts, kllj).action.args["option"] == "gift"


def test_without_state_player_template_gets_raw_stamina(use):
    """玩家模板的条件收到原始体力：没读到（None）判断不了，不能拿内置的缺省 33 去比；读到的 0 照常比较。"""
    use({"modes": {"hif.qualify": {"steps": {"1": {"if": {"stamina_gte": 21}, "then": "shop", "else": "rest"}}}}})
    opts = [{"option": "shop"}, {"option": "gift"}, {"option": "rest"}]

    def pick(stamina):
        return _nostate({"mode": "produce-007", "step": 1, "stamina": stamina}, opts).action.args["option"]

    assert pick(None) != "shop"  # 33 ≥ 21 会误选 相談
    assert pick(None) == "gift"  # 玩家那条判断不了 → 交回内置模板（缺省 33 只给内置用）：第 1 天 差し入れ
    assert pick(0) == "rest" and pick(30) == "shop"


def test_without_state_explicit_hint_is_not_executed_directly(use):
    opts = [{"option": "gift"}, {"option": "shop"}, {"option": "rest"}]
    produce = {"mode": "produce-007", "step": 1, "stamina": 30}
    use({"modes": {"hif.qualify": {"steps": {"1": {"do": "shop", "exec": "hint"}}}}})
    d = _nostate(produce, opts)
    assert d.action.args["option"] == "gift"  # 玩家的 hint 不直接执行：照内置模板（第 1 天 差し入れ）
    assert "选 shop" not in d.reason
    use({"modes": {"hif.qualify": {"steps": {"1": {"do": "shop", "exec": "rule"}}}}})
    d = _nostate(produce, opts)
    assert "按日程模板" in d.reason and d.action.args["option"] == "shop"
    use({"modes": {"hif.qualify": {"steps": {"1": "shop"}}}})  # auto + 非课程动作 = rule：照旧
    assert _nostate(produce, opts).action.args["option"] == "shop"


# ---------------------------------------------------------------- 取消过的选项
def test_all_declined_options_do_not_let_template_pick_one(use):
    """这一周的选项都被取消过：不让模板在「全部可选」里再选到取消项，走原来的路径（和没有模板时一样）。"""
    opts = [_opt("shop"), _opt("gift"), _opt("allowance"), _opt("rest")]
    declined = [o["option"] for o in opts]
    gs0 = _hn(opts, p=150, stamina=28)
    gs = GameState(produce=gs0.produce, page_fields={"options": opts, "declined_options": declined})
    plain = _act(gs)
    use({"modes": {"hajime": {"steps": {"*": ["shop", "gift"]}}}})
    d = _act(gs)
    assert d.action.args == plain.action.args and d.reason == plain.reason
    assert d.source == plain.source


# ---------------------------------------------------------------- 玩家模板没有合法匹配时用内置模板
@pytest.mark.master
def test_hif_user_template_miss_reuses_builtin_template(use):
    """玩家写的动作今天都没有：保留 warning，再用内置模板走规则（第 12 天内置是 相談）。"""
    use({"modes": {"hif.qualify": {"steps": {"12": "outing"}}}})
    d = _decide(_hif(12, [{"option": "shop"}, {"option": "special_guidance"}, {"option": "rest"}]))
    assert d.source == "rule" and _args(d)[0] == "shop" and d.reason.startswith("社区模板：第 12 天")
    assert any("外出今天没有" in w and "交回内置规则" in w for w in d.warnings)


@pytest.mark.master
def test_hif_user_template_miss_builtin_preference_in_fallback(use):
    """内置模板只给倾向（授業）时，兜底评分也带上它：体力低（7）时休息自己有加分，没有内置的授業偏好就会去休息。"""
    use({"modes": {"hif.qualify": {"steps": {"3": "outing"}}}})
    opts = [{"option": "class", "attr": a, "hp_cost": 5} for a in ("Vo", "Da", "Vi")] + [{"option": "rest"}]
    d = _decide(_hif(3, opts, stamina=7))
    assert d.source == "fallback" and _args(d)[0] == "class" and "社区模板：class" in d.reason
    assert any("外出今天没有" in w for w in d.warnings)


@pytest.mark.master
def test_hif_null_still_masks_builtin_template(use):
    use({"modes": {"hif.qualify": {"steps": {"12": None}}}})
    d = _decide(_hif(12, [{"option": "shop"}, {"option": "special_guidance"}, {"option": "rest"}]))
    assert d.warnings == [] and "社区模板：无" in d.reason


# ---------------------------------------------------------------- 兜底评分按模板顺序
@pytest.mark.master
def test_fallback_priority_not_beaten_by_later_template_action(use):
    """优先级列表：先找第一个合法动作，只在它的命中项里评分；后面的模板动作不能凭成长率高胜过前面的。"""
    use({"modes": {"hif.qualify": {"steps": {"2": {"do": ["training:Vi", "training:Da"], "exec": "hint"}}}}})
    d = _decide(_hif(2, LESSONS[:3] + [{"option": "rest"}]))  # 成长率 Da 1300 > Vi 1000
    assert d.source == "fallback" and _args(d)[:2] == ("training", "Vi")
    # 第一个动作不合法时才轮到下一个
    d = _decide(_hif(2, [{"option": "training", "attr": "Da", "hp_cost": 6, "sp": False}, {"option": "rest"}]))
    assert _args(d)[:2] == ("training", "Da")


@pytest.mark.master
def test_hif_user_attr_lesson_with_sp_and_normal_keeps_attr(use):
    """玩家写 training:Vi（auto），页面上普通 Vi 课和 SP Vi 课都合法：在这两项里挑，不交回规则改选主属性 Da（CodeRabbit #353）。"""
    opts = LESSONS + [{"option": "training", "attr": "Vi", "hp_cost": 8, "sp": True}]
    use({"modes": {"hif.qualify": {"steps": {"2": "training:Vi"}}}})
    d = _decide(_hif(2, opts))
    assert _args(d)[:2] == ("training", "Vi") and d.reason.startswith("日程模板")


def test_without_state_player_actions_all_missing_falls_back_to_builtin(use):
    """状态不全、玩家模板写的动作页面上一个都没有：改用内置模板（第 1 天 差し入れ），同完整状态路径；显式 null 仍屏蔽内置。"""
    opts = [{"option": "shop"}, {"option": "gift"}, {"option": "rest"}]
    produce = {"mode": "produce-007", "step": 1, "stamina": 30}
    use({"modes": {"hif.qualify": {"steps": {"1": ["outing", "special_guidance"]}}}})
    d = _nostate(produce, opts)
    assert d.action.args["option"] == "gift" and "按日程模板" in d.reason
    use({"modes": {"hif.qualify": {"steps": {"1": None}}}})
    assert "按日程模板" not in _nostate(produce, opts).reason  # 显式 null：内置这一步也不用
