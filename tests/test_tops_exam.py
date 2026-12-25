"""hiro.bench_bridge.tops：TOPS（主数据 Refine*）的考试设置。纯函数用合成主数据；最后两条用真主数据开局（没构建时跳过）。"""

from hiro.bench_bridge import tops as T

import pytest
import tops_samples

BC = "p_exam_battle_config-refine_plan1-section_06"
SC = "p_exam_battle_score_config-refine_plan1"
ROWS = {
    "RefineSetting": [
        {
            "id": "refine_setting-refine_plan1",
            "minInitialProduceCardCount": 6,
            "examContestEmbedProduceCardID": "exam_contest_embed_produce_card-refine_global",
            "examSettingID": "p_exam_setting-refine_global",
            "produceDrinkLimitCount": 3,
        }
    ],
    "RefineStepAudition": [
        {
            "id": "refine_step_audition-refine_plan1-section_06",
            "produceExamBattleConfigId": BC,
            "produceExamGimmickEffectGroupId": "",
            "produceItemIds": ["pitem_01-0-017-refine"],
            "produceExamBattleNpcGroupId": "p_npc_group-refine_plan1-section_06",
        }
    ],
    "ProduceExamBattleConfig": [
        {
            "id": BC,
            "turn": 12,
            "vocal": 1,
            "dance": 1,
            "visual": 1,
            "isStaticTurnParameterType": True,
            "produceExamBattleScoreConfigId": SC,
        }
    ],
    "ProduceExamBattleScoreConfig": [
        {"id": SC, "parameter": 3200, "vocalPermil": 4200, "dancePermil": 4200, "visualPermil": 4200},
        {"id": SC, "parameter": 10, "vocalPermil": 1010, "dancePermil": 1010, "visualPermil": 1010},
    ],
    "ProduceExamBattleNpcGroup": [
        {"id": "p_npc_group-refine_plan1-section_06", "number": 1, "scoreMin": 17084430, "scoreMax": 17429570},
        {"id": "p_npc_group-tower_001-shro-exam_review-stage_012", "number": 1, "scoreMin": 1, "scoreMax": 2},
    ],
    "RefineDefaultMemory": [
        {
            "planType": "ProducePlanType_Plan1",
            "vocal": 100,
            "dance": 100,
            "visual": 100,
            "stamina": 25,
            "produceCardIds": ["a", "b", "c", "d", "e"],
            "produceItemIds": [],
        }
    ],
    "ExamContestEmbedProduceCard": [
        {
            "id": "exam_contest_embed_produce_card-refine_global",
            "examEffectType": "ProduceExamEffectType_ExamReview",
            "produceCardIds": ["r1", "r2", "r3"],
        },
        {
            "id": "exam_contest_embed_produce_card-refine_global",
            "examEffectType": "ProduceExamEffectType_ExamParameterBuff",
            "produceCardIds": ["p1", "p2", "p3"],
        },
    ],
}


@pytest.fixture
def m():
    return T.Master(rows=ROWS)


def test_turn_types_static_from_last_turn():
    # 帮助「試験（TOPS）」：开考スコアボーナス高的在前，从最后一回合往前排；同值按 Vo → Da → Vi
    assert T.turn_types([100, 100, 100], 12) == [3, 2, 1] * 4
    assert T.turn_types([200, 300, 100], 12) == [3, 1, 2] * 4  # Da 最高 → 最后一回合 Da，倒数第二 Vo，倒数第三 Vi
    assert T.turn_types([300, 100, 300], 12) == [2, 3, 1] * 4  # Vo、Vi 同值：Vo 先排
    assert T.turn_types([1, 2, 3], 4) == [3, 1, 2, 3]  # 回合数不是 3 的倍数：从后往前循环（Vi→Da→Vo→Vi），最前面截断


def test_section_reads_refine_rows(m):
    s = T.section(6, m=m)
    assert s.battle_config_id == BC
    assert (s.turns, s.static_turns) == (12, True)
    assert (s.npc_min, s.npc_max) == (17084430, 17429570)
    assert s.exam_items == ["pitem_01-0-017-refine"]
    assert s.setting_id == "p_exam_setting-refine_global"


def test_section_missing_raises(m):
    with pytest.raises(KeyError):
        T.section(7, m=m)


def test_bonus_permils_follow_score_curve(m):
    s = T.section(6, m=m)
    # 曲线 10 → 1010‰、3200 → 4200‰ 之间线性：100 → 1100；同偶像之路 +1000、按 10 向上取整
    assert T.bonus_permils(s, [100, 10, 3200], m=m) == [2100, 2010, 5200]
    assert T.bonus_permils(s, [5000, 0, 100], m=m) == [5200, 2010, 2100]  # 曲线两端外取端点
    assert T.bonus_permils(s, [100, 100, 100], extra=[3000, 0, 1250], m=m) == [
        5100,
        2100,
        3350,
    ]  # 突破ボーナス的倍率加成另加


def test_fill_initial_uses_embed_cards(m):
    assert T.fill_initial(["a", "b", "c", "d", "e"], "ProduceExamEffectType_ExamParameterBuff", m=m) == [
        "a",
        "b",
        "c",
        "d",
        "e",
        "p1",
    ]
    assert T.fill_initial(["a"] * 6, "ProduceExamEffectType_ExamReview", m=m) == ["a"] * 6
    with pytest.raises(ValueError):  # 补卡表不够补（真主数据每行 5 张，主回忆至少 1 张，不会出现）：不自己编
        T.fill_initial(["a", "b"], "ProduceExamEffectType_ExamReview", m=m)
    with pytest.raises(KeyError):
        T.fill_initial(["a"], "ProduceExamEffectType_ExamFullPower", m=m)


def test_default_memory(m):
    d = T.default_memory(1, m=m)
    assert d["params"] == [100, 100, 100]
    assert d["stamina"] == 25
    assert d["cards"] == ["a", "b", "c", "d", "e"]


def test_objective_beats_single_rival(m):
    s = T.section(6, m=m)
    o = T.objective(s)
    assert o["border"] == 17429571  # 保守：超过对手区间上限
    assert o["optimistic"] == 17084431
    assert T.judge(17429571, s)["pass"] is True
    assert T.judge(17100000, s) == {"pass": False, "maybe": True, "border": 17429571}


# ---------------------------------------------------------------- 真主数据


def _real():
    from hiro.sim import master_ready

    if not master_ready():
        pytest.skip("模拟器主数据没构建")
    return T.Master()


def test_real_master_has_ten_sections():
    rm = _real()
    rows = [T.section(n, m=rm) for n in range(1, 11)]
    assert [r.turns for r in rows] == [12] * 10
    assert all(r.static_turns for r in rows)
    assert [r.npc_min for r in rows] == sorted(r.npc_min for r in rows)  # 对手分数一节比一节高
    assert rows[0].exam_items == [] and rows[5].exam_items == ["pitem_01-0-017-refine"]


def test_real_new_exam_plays_to_end():
    rm = _real()
    from gakumas_exam.newgame import play, random_policy
    from gakumas_exam.rng import NativeRandom

    d = T.default_memory(1, m=rm)
    lo = {
        "plan": 1,
        "params": d["params"],
        "stamina": d["stamina"],
        "deck": [
            {"id": c, "upgrade": 0} for c in T.fill_initial(d["cards"], "ProduceExamEffectType_ExamParameterBuff", m=rm)
        ],
        "items": [],
    }
    ex = T.new_exam(lo, 6, seed=3, m=rm)
    assert ex.limit_turn == 12
    assert ex.turn_types == T.turn_types(T.bonus_permils(T.section(6, m=rm), d["params"], m=rm), 12)
    assert [it["_id"] for it in ex.items] == ["pitem_01-0-017-refine"]
    assert ex.stamina == 25
    assert len(ex.all_cards()) == 6
    score = play(ex, random_policy(NativeRandom(1)))
    assert ex.ended and score > 0


def test_real_rust_matches_python_on_tops_cards():
    """TOPS 新卡（α 系）、TOPS 专用定制、试验专用 P 道具：Python / Rust 逐步走同样的动作，每步导出局面一致，Rust 没有未实现的效果。"""
    rm = _real()
    import json

    from gakumas_exam import native
    from gakumas_exam.rng import NativeRandom

    if not native.available():
        pytest.skip("没装 Rust 后端 gakumas_exam_rs")
    basic = [{"id": c} for c in T.default_memory(1, m=rm)["cards"]]
    g = next(
        r for r in rm.rows("RefineProduceCardCustomizeGroup") if r["produceCardCustomizeIds"]
    )  # 有 TOPS 专用定制的卡
    up = max(int(r["upgradeCount"]) for r in rm.cat.by_id("ProduceCard", g["produceCardId"]))
    custom = {
        "id": g["produceCardId"],
        "upgrade": up,
        "customizations": [{"id": g["produceCardCustomizeIds"][0], "count": 1}],
    }
    decks = [
        basic + [{"id": "p_card-01-ref-1_096", "upgrade": 1}] * 3,  # 表現力α
        basic + [{"id": "p_card-01-ref-1_099", "upgrade": 1}] * 3,  # 適応力α（捨札生成 / 除外→山札）
        basic + [custom, custom],
    ]
    for deck in decks:
        for seed in range(2):
            ex = T.new_exam({"plan": 1, "params": [400, 300, 200], "stamina": 30, "deck": deck}, 6, seed, m=rm)
            rx = native.to_native(ex)
            pol = NativeRandom(seed + 11)
            for _ in range(400):
                ex.advance()
                rx.advance()
                assert native.diff(native.export_state(ex), json.loads(rx.export_json()), limit=5) == []
                if ex.ended:
                    break
                acts = ex.legal_actions()
                a = acts[pol.integer(0, len(acts))]
                ex.step(a)
                rx.step(a)
            assert ex.ended and rx.unimplemented == 0


def test_align_rx_ignores_single_frame_rem1_noise_and_self_heals():
    """回归：T1(rem=12) -> 单帧 OCR 截断噪点(rem=1) -> T2(rem=11) 绝不把 advisor.rx.current_turn 快进锁死在 T12，且超前回合可自愈重建。"""
    _real()

    from gakumas_exam import native

    if not native.available():
        pytest.skip("没装 Rust 后端 gakumas_exam_rs")

    from hiro.brain.cards import CardView
    from hiro.brain.state import BattleState, ExamMemory
    from hiro.contracts import Action
    from hiro.search.tops import TopsExamAdvisor, TopsExamStateSource

    st = tops_samples.from_formation_2(run_no=9)
    st.section = 3
    src = TopsExamStateSource(st)
    adv = TopsExamAdvisor(st, src)
    adv._step_budget = lambda: 0.04
    adv.on_round_start(1, {"exam": "tops-s3-exam"})
    assert adv.rx is not None

    hand = [CardView(0, "あなたがくれた夢+", "p_card-01-ido-3_215", 1, True, "mental", 4, 0, None, "")]
    legal = [Action.from_legal("play:0"), Action.from_legal("skip")]
    mem = ExamMemory("tops-s3-exam")

    # 1) T1 (rem=12) 正常对齐
    mem.observe_turn(12)
    bs_t1 = BattleState(
        exam="tops-s3-exam", turn=1, remaining_turns=12, hp=29, max_hp=33, genki=0, score=0, hand=hand, drinks=[]
    )
    adv.decide(bs_t1, mem, [], legal)
    assert int(adv.rx.current_turn) in (1, 2)

    # 2) 单帧 OCR 把 "11"/"10" 截断误读成 rem=1：advisor.rx.current_turn 必须保持在 1~2，绝不能连跑 11 次 end 跳到 12！
    mem.observe_turn(1)  # 即使 memory.turn 被推进了 +1（T1 -> T2）
    bs_noise = BattleState(
        exam="tops-s3-exam",
        turn=mem.turn,
        remaining_turns=1,
        hp=29,
        max_hp=33,
        genki=0,
        score=1200,
        hand=hand,
        drinks=[],
    )
    assert adv._align_rx(bs_noise, mem) is True
    assert 1 <= int(adv.rx.current_turn) <= 2
    adv.prev = adv.rx.clone()  # 模拟 decide() 写入 self.prev

    # 3) T2 (rem=11) 恢复正常读数：确认保持在 T2
    mem.observe_turn(11)
    bs_t2 = BattleState(
        exam="tops-s3-exam", turn=2, remaining_turns=11, hp=28, max_hp=33, genki=0, score=1800, hand=hand, drinks=[]
    )
    assert adv._align_rx(bs_t2, mem) is True
    assert int(adv.rx.current_turn) == 2

    # 4) 自愈重建验证：即便 rx 与 prev 都被外部强制推到了 T12，遇到 T5 (rem=8) 也能立刻自愈重建回 T5！
    while not adv.rx.ended and int(adv.rx.current_turn) < 12:
        adv.rx.step(("end",))
        adv.rx.advance()
    adv.prev = adv.rx.clone()
    assert int(adv.rx.current_turn) == 12 and int(adv.prev.current_turn) == 12

    bs_t5 = BattleState(
        exam="tops-s3-exam", turn=5, remaining_turns=8, hp=25, max_hp=33, genki=4, score=30767, hand=hand, drinks=[]
    )
    assert adv._align_rx(bs_t5, mem) is True
    assert int(adv.rx.current_turn) == 5


def test_focus_truncation_guard_and_homogeneous_alpha_fast_path():
    _real()
    from gakumas_exam import native

    if not native.available():
        pytest.skip("没装 Rust 后端 gakumas_exam_rs")

    from hiro.brain.cards import CardView
    from hiro.brain.state import BattleState, ExamMemory
    from hiro.contracts import Action
    from hiro.search.tops import CID_ALPHA, TopsExamAdvisor, TopsExamStateSource

    st = tops_samples.from_formation_2(run_no=16)
    st.section = 6
    src = TopsExamStateSource(st)
    adv = TopsExamAdvisor(st, src)
    adv.on_round_start(1, {"exam": "tops-s6-exam"})
    assert adv.rx is not None

    mem = ExamMemory("tops-s6-exam")
    mem.observe_turn(7)
    alpha_hand = [CardView(i, "適応力α", CID_ALPHA, 0, True, "active", 3, 0, None, "") for i in range(4)]
    legal = [Action.from_legal(f"play:{i}") for i in range(4)] + [Action.from_legal("skip")]

    # 1) 正常同步集中=382，好調=24
    src.last_raw = {"status": {"examlessonbuff": 382, "examparameterbuff": 24}}
    bs = BattleState(
        exam="tops-s6-exam",
        turn=6,
        remaining_turns=7,
        hp=33,
        max_hp=33,
        genki=30,
        score=775997,
        hand=alpha_hand,
        drinks=[],
    )
    assert adv._align_rx(bs, mem) is True
    assert int(adv.rx.lesson_buff) == 382

    # 2) 单帧特效截断集中 382 -> 3 & 好調噪点 24 -> 245：必须拦截，保留集中 382！
    src.last_raw = {"status": {"examlessonbuff": 3, "examparameterbuff": 245}}
    assert adv._align_rx(bs, mem) is True
    assert int(adv.rx.lesson_buff) == 382

    # 3) 全手牌同质適応力α极速通道：0.2s 内瞬时决策，不跑 4.0s GNRPA
    dec = adv.decide(bs, mem, [], legal)
    assert dec.action.legal_key().startswith("play:")
    assert "极速连段" in dec.reason
    assert "模拟得分=" in dec.reason
    assert dec.seconds < 0.25


def test_exam_card_add_trigger_parity_py_and_rs():
    """回归：ExamCardAdd (8) 必须在 Python 与 Rust 双引擎触发『062 プロデュース専門書（紫）』与『月替りカレンダー（紫）』。"""
    _real()
    import json

    from gakumas_exam import native

    if not native.available():
        pytest.skip("没装 Rust 后端 gakumas_exam_rs")

    def run_once(items):
        lo = {
            "plan": 1,
            "bonus_pct": [677.0, 282.0, 250.0],
            "stamina": 33,
            "deck": [
                {
                    "id": "p_card-01-ido-3_215",
                    "upgrade": 1,
                    "customizations": [{"id": "p_card_custom-refine_plan1-001", "count": 1}],
                },
                {"id": "p_card-01-ref-1_098", "upgrade": 1, "customizations": []},
            ],
            "items": items,
            "drinks": [],
        }
        ex = T.new_exam(lo, 3, seed=42)
        rx = native.to_native(ex)
        ex.advance()
        rx.advance()
        act = ("play", 1)  # 応用力α -> 直接生成 1 张 適応力α
        ex.step(act)
        ex.advance()
        rx.step(act)
        rx.advance()
        snap_py = native.export_state(ex)
        py_alphas = sum(
            1 for z in ("hand", "deck", "grave", "lost") for c in ex.zones[z] if c.card_id == "p_card-01-ref-1_099"
        )
        rs_snap = json.loads(rx.export_json())
        diffs = native.diff(snap_py, rs_snap, limit=5)
        return py_alphas, diffs

    py0, d0 = run_once([])
    py1, d1 = run_once(["pitem_01-3-363-refine", "pitem_01-2-142-refine"])
    assert py0 == 1 and d0 == []
    assert py1 == 2 and d1 == []  # 062 触发 ExamCardAdd 额外在手牌生成第 2 张 適応力α（Python 与 Rust 完全一致！）


def test_configured_routes_play_with_each_idol_and_item_version():
    """逐个验证有考试配置的偶像卡，混入实际固有卡和道具，检查对局能走完。"""
    from importlib import import_module

    from hiro import master
    from hiro.state.tops_routes import ROUTES, configured, idol_plan
    from hiro.vision.tops_opening import selected_idol

    rm = _real()
    native = import_module("gakumas_exam.native")
    rng_module = import_module("gakumas_exam.rng")

    if not native.available():
        pytest.skip("没装 Rust 后端 gakumas_exam_rs")
    routes = configured()
    assert routes
    for route in routes:
        plan = ROUTES[route]
        rows = master.rows(
            "SELECT i.id, i.name, c.lastName || c.firstName, i.produceCardId, i.produceStamina, "
            "i.beforeProduceItemId, i.afterProduceItemId, i.examEffectType "
            "FROM IdolCard i JOIN Character c ON i.characterId=c.id WHERE i.planType=? ORDER BY i.id",
            f"ProducePlanType_Plan{plan}",
        )
        assert rows
        base = T.default_memory(plan, m=rm)
        for i, (cid, title, name, card, hp, before, after, effect) in enumerate(rows):
            assert selected_idol(title + name) == cid and idol_plan(cid) == plan
            cards = T.fill_initial([card, *base["cards"][:4]], effect, plan, m=rm)
            for upgrade, item in enumerate((before, after)):
                deck = [{"id": c, "upgrade": upgrade if j == 0 else 0} for j, c in enumerate(cards)]
                lo = {"plan": plan, "params": base["params"], "stamina": hp, "deck": deck, "items": [item]}
                section = i % T.SECTIONS + 1
                rx = native.to_native(T.new_exam(lo, section, seed=i, m=rm))
                rng = rng_module.NativeRandom(i + 5)
                for _ in range(500):
                    rx.advance()
                    if rx.ended:
                        break
                    actions = rx.legal_actions()
                    assert actions, (cid, item, section)
                    rx.step(actions[rng.integer(0, len(actions))])
                assert rx.ended, (cid, item, section)
