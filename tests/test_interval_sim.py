"""轮间按计算选（协调 4a 第八局本战分析 B3，用户确认）：选项、配对评估、R2 开局合成与决策器接线。"""

from hiro.brain.deciders import ProduceDeciders
from hiro.brain.state import CAMPUS_HIRO
from hiro.contracts import GameState
from hiro.sim import interval as iv

import pytest

DECK = [("p_card-02-men-2_004", 1), ("p_card-02-act-3_186", 1), ("p_card-02-act-3_039", 1), ("p_card-02-act-1_037", 1),
        ("p_card-02-act-2_062", 1), ("p_card-00-men-3_005", 1), ("p_card-00-men-3_003", 0), ("p_card-02-men-2_057", 1),
        ("p_card-02-ido-3_105", 1), ("p_card-02-men-1_031", 0), ("p_card-02-men-2_111", 0), ("p_card-00-acc-0_002", 0)]  # fmt: skip
SETUP = iv.R2Setup(deck=DECK, drinks=[], hp=18, max_hp=33, permil={"Vo": 35190, "Da": 32360, "Vi": 20240}, star=865)
SHELF = {"cards": [{"index": 4, "price": 30, "purchased": False, "card_id": "p_card-02-act-1_071", "name": "がむしゃら+", "upgrade": 1}],
         "drinks": [{"index": 7, "price": 100, "purchased": False, "drink_id": "pdrink_02-3-010", "name": "特製ハツボシエキス"}],
         "upgrade": {"price": 100, "available": True, "left": 1}, "recover": {"available": True, "price_per_2hp": 10}}  # fmt: skip


def test_options_and_costs():
    opts = {o.key: o for o in iv.options(SHELF, SETUP, 575)}
    assert {"hp19", "hp24", "hp33", "drink7", "card4"} <= set(opts)
    assert opts["hp19"].cost == 10 and opts["hp33"].cost == 80 and len(opts["hp33"].actions) == 8
    s = opts["card4"].apply(SETUP)
    assert (
        s.star == 865 and ("p_card-02-act-1_071", 1) in s.deck and len(s.deck) == len(DECK) + 1
    )  # 买卡不算星星（第九局复盘）
    assert opts["drink7"].apply(SETUP).drinks == ["pdrink_02-3-010"]
    assert all(o.cost <= 60 for o in iv.options(SHELF, SETUP, 60))  # 买不起的不列


def test_star_factor_continuous():
    assert iv.star_factor(800) == 2.0 and iv.star_factor(780) < 2.0 < iv.star_factor(880) <= 3.0


@pytest.mark.sim_master  # 真跑模拟：要主数据（fetch_master.py）
def test_play_is_deterministic_and_coupled():
    a = iv.play(SETUP, 1, "expert", worlds=2, depth=1)
    assert a == iv.play(SETUP, 1, "expert", worlds=2, depth=1)  # 不设时间预算：可复现，方案之间才能配对
    more = iv._with(SETUP, deck=SETUP.deck + [("p_card-02-act-1_071", 1)])
    env, base = iv._env(more, 3), iv._env(SETUP, 3)
    iv._couple(env, base, 3)
    # 牌组不足 22 张时引擎补基本卡（多一张卡就少补一张），所以只比非基本卡：两边都有的卡相对顺序不变
    core = lambda e: [e.cards[i].split(":")[0] for i in e.zones["hand"] + e.zones["deck"] if "-0_" not in e.cards[i]]  # noqa: E731
    seq = core(env)
    seq.remove("p_card-02-act-1_071@1")
    assert seq == core(base)


@pytest.mark.sim_master  # 真跑模拟：要主数据（fetch_master.py）
def test_search_returns_auditable_table():
    opts = [o for o in iv.options(SHELF, SETUP, 575) if o.key in ("hp19", "drink7")]
    r = iv.search(SETUP, opts, 575, seeds=range(2), workers=1, worlds=2, depth=1)
    assert {tuple(x["options"]) for x in r["combos"]} >= {(), ("hp19",), ("drink7",)}
    assert all({"gain", "gain_se", "mean", "cost", "labels"} <= set(x) for x in r["combos"])


def _interval_state(hp=18, p=575):
    return GameState(page_fields={"stamina": hp, "max_stamina": 33, "produce_point": p, "interval": SHELF},
                     produce={"mode": "produce-008", "star": 865, "drink_capacity": 4})  # fmt: skip


@pytest.mark.master  # 决策器 / 状态机经 catalog 查主数据 game.db；CI 没有主数据时跳过
def test_decider_executes_sim_plan(monkeypatch):
    plan = {"target_hp": 24, "buy": [7], "labels": ["回体力到 24/33", "买饮料 特製ハツボシエキス"], "gain": 50000, "gain_se": 9000,
            "cost": 130, "rows": [{"labels": ["x"], "cost": 130, "mean": 300000, "gain": 50000, "gain_se": 9000}], "seconds": 1.0,
            "policy": "expert", "seeds": [0]}  # fmt: skip
    monkeypatch.setattr(iv, "plan_tiered", lambda *a, **k: plan)
    dec = ProduceDeciders(CAMPUS_HIRO, None)
    d = dec.decide("HIF_ROUND_INTERVAL", _interval_state(hp=18))
    # 用户 2026-11-02：轮间默认是社区方案（plan_tiered），没有偏离时 source=rule；偏离社区默认时才是 sim
    assert d.action.args == {"service": "recover", "target_hp": 24} and dec.interval_target_hp == 24
    assert d.source == "rule" and "比不买 +50,000" in d.reason
    d = dec.decide("HIF_ROUND_INTERVAL", _interval_state(hp=24, p=545))
    assert d.action.args == {"index": 7}
    d = dec.decide("HIF_ROUND_INTERVAL", _interval_state(hp=24, p=445))  # P 点已减少：买到了（purchased 还没刷新）
    assert d.action.kind.value == "IntervalEnd"


@pytest.mark.master  # 决策器 / 状态机经 catalog 查主数据 game.db；CI 没有主数据时跳过
def test_rule_fallback_targets_half_hp_and_skips_junk(monkeypatch):
    monkeypatch.setattr(iv, "plan_tiered", lambda *a, **k: None)
    shelf = dict(SHELF, drinks=[])
    st = GameState(page_fields={"stamina": 12, "max_stamina": 33, "produce_point": 575, "interval": shelf},
                   produce={"mode": "produce-008", "star": 865, "drink_capacity": 4})  # fmt: skip
    dec = ProduceDeciders(CAMPUS_HIRO, None)
    d = dec.decide("HIF_ROUND_INTERVAL", st)
    assert d.action.args == {"service": "recover", "target_hp": 17} and dec.interval_target_hp == 17
    assert "目标 17" in d.reason
    st.page_fields["stamina"] = 17
    d = dec.decide("HIF_ROUND_INTERVAL", st)
    assert d.action.kind.value == "IntervalEnd"  # 不为ワッペン 买 がむしゃら+（废卡），不回满


def test_rule_fallback_tells_executor_the_same_hp_target(monkeypatch):
    """12-02 千奈 H.I.F 本战 R1 后轮间（DMM）：规则兜底按偶像定体力目标 40（22/40 → 回体力），没写 interval_target_hp，
    执行侧只能用「刚过半血」21 → 「体力 22/40 已到目标 21」失败，决策还要回体力，同一局面连续 3 次停机（续跑又停一次）。
    规则路径和模拟路径一样，把目标交给执行侧（hif._interval 的 hp_target 取 max(兜底, interval_target_hp)）。"""
    import hiro.state.knowledge as kn

    monkeypatch.setattr(iv, "plan_tiered", lambda *a, **k: None)
    monkeypatch.setattr(kn, "interval_hp_target", lambda idol, max_hp: max_hp)  # 千奈：回到 40
    st = GameState(page_fields={"stamina": 22, "max_stamina": 40, "produce_point": 162, "interval": dict(SHELF, drinks=[], cards=[])},
                   produce={"mode": "produce-008", "star": 865, "drink_capacity": 4})  # fmt: skip
    dec = ProduceDeciders(CAMPUS_HIRO, None)
    d = dec.decide("HIF_ROUND_INTERVAL", st)
    assert d.action.args == {"service": "recover", "target_hp": 40} and "目标 40" in d.reason
    assert dec.interval_target_hp == 40


def test_plan_runs_with_missing_attr_permil(monkeypatch):
    """第十局续跑：读回的 R1 倍率只有 Vo / Da（画面没读到 Vi 回合），plan() 曾直接返回 None、轮间走兜底什么都没买。"""
    monkeypatch.setattr(
        iv, "CONTEXT", {"deck": [list(c) for c in DECK], "drinks": [], "permil": {"Vo": 35680, "Da": 30870}}
    )
    seen = {}

    def fake_search(setup, opts, p, **kw):
        seen["permil"] = setup.permil
        return {
            "combos": [{"options": [], "labels": [], "gain": 0, "gain_se": 0, "cost": 0, "mean": 1}],
            "seconds": 0,
            "policy": "heuristic",
            "seeds": [0],
        }

    monkeypatch.setattr(iv, "search", fake_search)
    res = iv.plan(SHELF, hp=21, max_hp=33, p=250, star=900)
    assert res is not None and seen["permil"] == {"Vo": 35680, "Da": 30870, "Vi": 30870}


def test_final_interval_buys_every_nonnegative_option():
    """第十二局 R1→R2 轮间（本战最后一个轮间，之后 P 点没用）：剩 389P、体力 20/33，旧逻辑「没有选项显著好过不买」直接结束。
    最后一个轮间改为期望 ≥ 0 就按期望从高到低买：回体力只取一档，饮料不超空位，买不起的跳过，负期望不买。"""
    shelf = {"cards": [{"index": 0, "price": 50, "card_id": "p_card-00-men-2_014", "name": "ハイテンション+", "upgrade": 1},
                       {"index": 5, "price": 50, "card_id": "p_card-02-act-2_047", "name": "ありがとうの言葉+", "upgrade": 1}],
             "drinks": [{"index": 6, "price": 100, "drink_id": "pdrink_02-3-006", "name": "厳選初星ティー"},
                        {"index": 7, "price": 50, "drink_id": "pdrink_02-1-006", "name": "ルイボスティー"}],
             "upgrade": {"price": 100, "available": True, "left": 1}, "recover": {"available": True, "price_per_2hp": 10}}  # fmt: skip
    setup = iv._with(SETUP, hp=20)
    opts = iv.options(shelf, setup, 389, upgrade_target=("p_card-02-act-3_186", 0))
    gains = {"upgrade": 9000, "drink6": 4777, "hp24": 4500, "hp33": 3000, "drink7": 800, "card5": -2000, "card0": 100}
    rows = [{"options": [k], "gain": g, "gain_se": 4000} for k, g in gains.items()]
    chosen = [o.key for o, _ in iv.greedy_final(rows, opts, 389, drinks_held=0, drink_capacity=4)]
    assert chosen == [
        "upgrade",
        "drink6",
        "hp24",
        "drink7",
    ]  # hp33 同组只取一档；ありがとう 负期望；ハイテンション 冲突牌（小牌组）不买
    assert iv.greedy_final(rows, opts, 150, drinks_held=0, drink_capacity=4)[0][0].key == "upgrade"


@pytest.mark.master  # 决策器 / 状态机经 catalog 查主数据 game.db；CI 没有主数据时跳过
def test_decider_executes_final_plan_with_upgrade(monkeypatch):
    plan = {"target_hp": 24, "buy": [7], "upgrade": "p_card-02-act-3_186", "labels": ["回体力到 24/33", "买饮料 特製", "强化 せのび"],
            "gain": 25770, "gain_se": 4169, "cost": 270, "significant": True, "final": True,
            "rows": [{"labels": ["x"], "cost": 270, "mean": 300000, "gain": 25770, "gain_se": 4169}], "seconds": 1.0, "policy": "heuristic",
            "seeds": [0]}  # fmt: skip
    monkeypatch.setattr(iv, "plan_tiered", lambda *a, **k: plan)
    dec = ProduceDeciders(CAMPUS_HIRO, None)
    assert dec.decide("HIF_ROUND_INTERVAL", _interval_state(hp=20, p=389)).action.args == {
        "service": "recover",
        "target_hp": 24,
    }
    assert dec.interval_target_hp == 24  # 执行侧离开前的体力检查用同一个目标
    d = dec.decide("HIF_ROUND_INTERVAL", _interval_state(hp=24, p=369))
    assert d.action.args == {"index": 7}
    d = dec.decide("HIF_ROUND_INTERVAL", _interval_state(hp=24, p=269))
    assert d.action.kind.value == "IntervalUpgradeCard" and d.action.args == {"card_id": "p_card-02-act-3_186"}
    assert dec.decide("HIF_ROUND_INTERVAL", _interval_state(hp=24, p=169)).action.kind.value == "IntervalEnd"


def test_no_process_pool_when_workers_capped(monkeypatch):
    """Windows 第十五局：spawn 起的模拟子进程把内存吃满。HIRO_SIM_WORKERS=1（Windows 默认）时预热也不能起进程池。"""
    from hiro.sim import resource as rv

    monkeypatch.setenv("HIRO_SIM_WORKERS", "1")
    monkeypatch.setattr(iv, "_pool", lambda *a, **k: (_ for _ in ()).throw(AssertionError("不该起进程池")))
    iv.CONTEXT.clear()
    iv.CONTEXT.update(deck=[("p_card-02-act-3_039", 1)], permil={"Vo": 30000, "Da": 30000, "Vi": 20000})
    iv._prewarm_r2()
    assert rv.prewarm("r1", deck=[("p_card-02-act-3_039", 1)], max_hp=33) is False
    assert iv.sim_workers(4) == 1
    iv.CONTEXT.clear()


@pytest.mark.master
def test_interval_loop_preserves_explicit_target_hp_over_fallback(monkeypatch):
    """复现 27/35、决策目标 35、旧执行兜底 18：interval_loop 应把决策的 target_hp=35 原样交给执行器，不被兜底 18 覆盖。"""
    from hiro.contracts import Action, ActionKind, Decision, ExecutionResult
    from hiro.produce.interval import interval_loop

    plan = {"target_hp": 35, "buy": [], "labels": ["回体力到 35/35"], "gain": 10000, "gain_se": 1000,
            "cost": 40, "rows": [{"labels": ["x"], "cost": 40, "mean": 100000, "gain": 10000, "gain_se": 1000}],
            "seconds": 0.5, "policy": "expert", "seeds": [0]}  # fmt: skip
    monkeypatch.setattr(iv, "plan_tiered", lambda *a, **k: plan)
    dec = ProduceDeciders(CAMPUS_HIRO, None)
    st = GameState(page_fields={"stamina": 27, "max_stamina": 35, "produce_point": 200, "interval": SHELF},
                   produce={"mode": "produce-008", "star": 865, "drink_capacity": 4})  # fmt: skip

    seen_actions: list[Action] = []
    step = [0]

    def observe():
        return {
            "stamina": 27 if step[0] == 0 else 35,
            "max_stamina": 35,
            "produce_point": 200 if step[0] == 0 else 160,
            "interval": SHELF,
        }

    def decide(pf):
        st.page_fields = pf
        return dec.decide("HIF_ROUND_INTERVAL", st)

    def execute(action, _pf):
        seen_actions.append(action)
        step[0] += 1
        return ExecutionResult(action=action, ok=True, taps=[], waited_s=0.0, page_before="HIF_ROUND_INTERVAL",
                               page_after="HIF_ROUND_INTERVAL", expected_transition=None, retries=0, error=None, seconds=0.1)  # fmt: skip

    def status():
        return (35, 35, 160)

    assert interval_loop(observe, decide, None, execute=execute, hp_target=lambda m: m // 2 + 1, status=status) is True
    buys = [a for a in seen_actions if a.kind is ActionKind.INTERVAL_BUY]
    assert len(buys) == 1
    assert buys[0].args == {"service": "recover", "target_hp": 35}
    assert seen_actions[-1].kind is ActionKind.INTERVAL_END

    # 没有显式 target_hp 时，interval_loop 仍按 hp_target(max_hp) 补全既有契约
    seen_fallback: list[Action] = []
    step_fb = [0]

    def decide_no_target(_pf):
        if step_fb[0] == 0:
            return Decision(Action(ActionKind.INTERVAL_BUY, {"service": "recover"}), "no explicit target", "rule", 0.8)
        return Decision(Action(ActionKind.INTERVAL_END), "done", "rule", 0.8)

    def execute_fb(action, _pf):
        seen_fallback.append(action)
        step_fb[0] += 1
        return ExecutionResult(action=action, ok=True, taps=[], waited_s=0.0, page_before="HIF_ROUND_INTERVAL",
                               page_after="HIF_ROUND_INTERVAL", expected_transition=None, retries=0, error=None, seconds=0.1)  # fmt: skip

    assert (
        interval_loop(
            observe, decide_no_target, None, execute=execute_fb, hp_target=lambda m: m // 2 + 1, status=status
        )
        is True
    )
    buys_fb = [a for a in seen_fallback if a.kind is ActionKind.INTERVAL_BUY]
    assert len(buys_fb) == 1
    assert buys_fb[0].args == {"service": "recover", "target_hp": 18}


def _run_interval_loop(dec, page, produce):
    """真决策器 + hif 的执行目标 + 按 interval._recover 规则判失败的假执行（体力已到目标 → 失败），跑完整个轮间。"""
    from hiro.contracts import Action, ActionKind, ExecutionResult
    from hiro.produce.hif import interval_hp_goal
    from hiro.produce.interval import interval_loop

    pf, results = dict(page), []

    def execute(action: Action, _pf) -> ExecutionResult:
        a = action.args or {}
        if action.kind is ActionKind.INTERVAL_BUY and a.get("service") == "recover":
            hp, m, t = pf["stamina"], pf["max_stamina"], a.get("target_hp")
            goal = m if t is None else min(t, m)
            if hp >= goal:
                return ExecutionResult(action=action.kind.value, ok=False, error=f"体力 {hp}/{m} 已到目标 {t}")
            pf["produce_point"] -= 10 * -(-(goal - hp) // 2)
            pf["stamina"] = goal
        return ExecutionResult(action=action.kind.value, ok=True)

    left = interval_loop(lambda: dict(pf), lambda p: dec.decide("HIF_ROUND_INTERVAL", GameState(page_fields=p, produce=produce)),
                         lambda d, r: results.append(r), execute=execute,
                         status=lambda: (pf["stamina"], pf["max_stamina"], pf["produce_point"]),
                         hp_target=lambda m: interval_hp_goal(dec, m))  # fmt: skip
    return left, pf, [r.error for r in results if not r.ok]


def test_rule_fallback_recover_runs_to_target_in_interval_loop(monkeypatch):
    """12-02 千奈本战：规则兜底说「回体力到目标 40（22/40）」，执行拿到目标 21 →「已到目标 21」×3 → 重复无效动作停机。"""
    import hiro.state.knowledge as kn

    monkeypatch.setattr(iv, "plan_tiered", lambda *a, **k: None)
    monkeypatch.setattr(kn, "interval_hp_target", lambda idol, max_hp: max_hp)
    page = {"stamina": 22, "max_stamina": 40, "produce_point": 162, "interval": dict(SHELF, drinks=[], cards=[])}
    left, pf, fails = _run_interval_loop(
        ProduceDeciders(CAMPUS_HIRO, None), page, {"mode": "produce-008", "star": 865, "drink_capacity": 4}
    )
    assert left and fails == [] and pf["stamina"] == 40


def test_no_shelf_recover_runs_to_target_in_interval_loop():
    """货架没认出（轮间第一帧 / 刷新后）：决策说回满，执行不能按刚过半血判「已到目标」。"""
    page = {"stamina": 20, "max_stamina": 33, "produce_point": 162}
    left, pf, fails = _run_interval_loop(
        ProduceDeciders(CAMPUS_HIRO, None), page, {"mode": "produce-008", "star": 865, "drink_capacity": 4}
    )
    assert left and fails == [] and pf["stamina"] == 33


def test_no_shelf_after_plan_keeps_planned_target():
    """刷新货架后一帧没认出：之前已定目标 24（模拟方案），不能改成回满 33，把方案留给饮料的 P 花掉。"""
    from hiro.contracts import ActionKind

    dec = ProduceDeciders(CAMPUS_HIRO, None)
    dec.interval_target_hp = 24
    produce = {"mode": "produce-008", "star": 865, "drink_capacity": 4}
    d = dec.decide(
        "HIF_ROUND_INTERVAL",
        GameState(page_fields={"stamina": 24, "max_stamina": 33, "produce_point": 162}, produce=produce),
    )
    assert d.action.kind is ActionKind.WAIT and dec.interval_target_hp == 24, d.reason
    left, pf, fails = _run_interval_loop(dec, {"stamina": 20, "max_stamina": 33, "produce_point": 162}, produce)
    assert left and fails == [] and pf["stamina"] == 24 and pf["produce_point"] == 142
