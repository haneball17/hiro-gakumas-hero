"""TOPS（Refine）识别、策略层与搜索出牌回归测试。"""

from __future__ import annotations

import os
from pathlib import Path

from hiro.bench_bridge import tops as bridge_tops
from hiro.brain import tops as brain_tops
from hiro.contracts import Action, GameState
from hiro.search.tops import TopsDeciders
from hiro.vision import card_move
from hiro.vision.tops import read_tops_ranking, tops_classify

import cv2
import pytest
import tops_samples

SHOTS_DIR = Path(os.getenv("HIRO_TOPS_SHOTS", Path(__file__).parent / "fixtures/tops/shots")).resolve()


@pytest.mark.parametrize("value", ["31/33", "♥31/33", "❤️ 31 / 33"])
def test_tops_header_heart_icon(value):
    from hiro.vision.ocr import Box, Text
    from hiro.vision.tops import read_tops_header

    box = Box(290, 60, 430, 90)
    assert read_tops_header([Text(value, box)]) == {"hp": 31, "max_hp": 33}
    for invalid in ("♥34/33", "x31/33", "♥31/33x"):
        assert read_tops_header([Text(invalid, box)]) == {}


def test_card_move_spec_from_title_and_text():
    assert card_move.spec_from_title("手札へ移動") == ("hand", 1)
    assert card_move.spec_from_title("✦ 山札へ移動") == ("deck_top", 1)
    assert card_move.spec_from_title("山札の一番上へ移動") == ("deck_top", 1)
    assert card_move.spec_from_title("捨札へ移動") == ("grave", 1)
    assert card_move.spec_from_title("移動") is None
    # 021/078 定制：「除外にある適応力αを1枚まで選択し、山札のランダムな位置に移動」不应被「除外」误判成 lost
    assert card_move.spec_from_text("除外にある適応力αを1枚まで選択し、山札のランダムな位置に移動") == ("deck_top", 1)


def test_tops_bridge_new_lesson_and_permils_from_pct():
    assert bridge_tops.permils_from_pct([376.8, 281.3, 249.3]) == [3768, 2813, 2493]
    assert bridge_tops.normalize_custom_id("001") == "p_card_custom-refine_plan1-001"
    st = tops_samples.seed_run5_s2_swap()
    ex = bridge_tops.new_lesson(st.to_loadout(is_lesson=True, attr=1, turns=9), seed=7)
    assert ex.limit_turn == 9
    assert ex.turn_types == [1] * 9
    assert ex.bonus_permil == {1: 1000, 2: 1000, 3: 1000}


def test_tops_brain_protects_yume_from_exile_custom_and_loves_focus3x():
    cards = [
        {"index": 0, "name": "あなたがくれた夢", "card_id": "p_card-01-ido-3_215", "upgrade": 1, "customized": True},
        {"index": 1, "name": "静かな意志", "card_id": "p_card-01-men-2_035", "upgrade": 1, "customized": True},
        {"index": 2, "name": "魅惑の視線", "card_id": "p_card-01-men-3_036", "upgrade": 1, "customized": True},
        {"index": 3, "name": "勢い任せ", "card_id": "p_card-01-act-1_023", "upgrade": 0, "customized": False},
    ]
    # 023 会加「レッスン中1回」，绝不能选 index 0（あなたがくれた夢+）！
    picks_023 = brain_tops.choose_free_customize_targets(cards, "023", 2)
    assert 0 not in picks_023
    assert set(picks_023) == {1, 2}

    # 018（集中3倍打分）不加除外，优先给可循环的『あなたがくれた夢+』！
    picks_018 = brain_tops.choose_free_customize_targets(cards, "018", 2)
    assert picks_018[0] == 0

    # 删卡只删废卡『勢い任せ』
    assert brain_tops.choose_card_to_delete(cards) == 3


def test_tops_brain_breakthrough_and_swap_rules():
    st = tops_samples.seed_run5_s2_swap()
    senmon = brain_tops.parse_breakthrough("プロデュース専門書（紫）を獲得")
    ryu = brain_tops.parse_breakthrough("龍の置物（紫）を獲得")
    ryu_gold = brain_tops.parse_breakthrough("龍の置物を獲得")
    pen = brain_tops.parse_breakthrough("ガラスペン（紫）を獲得")
    shutai = brain_tops.parse_breakthrough("主体性αを獲得")
    junansei = brain_tops.parse_breakthrough("柔軟性αを獲得")
    da = brain_tops.parse_breakthrough("ダンススコア倍率+300%")
    assert brain_tops.score_breakthrough(senmon, st) == 1160.0
    assert brain_tops.score_breakthrough(ryu, st) == 1100.0
    assert brain_tops.score_breakthrough(ryu_gold, st) == 1080.0
    assert brain_tops.score_breakthrough(pen, st) == 1135.0
    assert brain_tops.score_breakthrough(shutai, st) == 620.0
    assert brain_tops.score_breakthrough(junansei, st) == 550.0
    assert brain_tops.score_breakthrough(da, st) < 500
    # 只有低分选项（含降权后的 主体性α 620）且有 21 张券时应触发再抽選
    assert brain_tops.should_reroll_breakthrough([380.0, 620.0, 560.0], 0, st) == 0
    # 已有 Tier-0/1 顶级突破时不再再抽選
    assert brain_tops.should_reroll_breakthrough([380.0, 1040.0, 560.0], 0, st) is None

    # 道中前 11 名高持有率核心道具优先级（全面高于普通技能卡）与记账分类核验
    assert brain_tops.score_reward_single({"name": "月替りカレンダー（紫）", "desc": ""}, st) == 620.0
    assert brain_tops.score_reward_single({"name": "TOPS調査レポ", "desc": ""}, st) == 375.0
    # 道中抓到白板洗練度α(3T好調)时绝不阻碍突破 079 洗練度α+[045](18T好調+删卡) 评为 1030 分！
    st_raw_senren = tops_samples.from_formation_2(run_no=16)
    assert brain_tops.score_reward_single({"name": "TOPS辞典（紫）", "desc": ""}, st_raw_senren) == 780.0
    st_raw_senren.section = 3
    st_raw_senren.add_card_by_name("洗練度α")
    senren_bt = brain_tops.parse_breakthrough("スキルカードを1枚削除し、洗練度α+を獲得（好調+15）")
    assert brain_tops.score_breakthrough(senren_bt, st_raw_senren) == 1030.0
    # セットアップ首屏只有エキサイト+而演出計画+沉在下半屏时，allow_defer_for_scroll=True 应返回 None 先触发上滑翻页！
    st_raw_senren.add_card_by_name("エキサイト+")
    st_raw_senren.add_card_by_name("演出計画+")
    vis_page1 = [{"name": "エキサイト", "upgrade": 1, "customized": False, "dimmed": False}] * 8
    assert (
        brain_tops.choose_setup_customize_card(
            vis_page1, set(), p_points=100, deck_ledger=st_raw_senren.deck, allow_defer_for_scroll=True
        )
        is None
    )
    assert (
        brain_tops.choose_setup_customize_card(
            vis_page1, set(), p_points=100, deck_ledger=st_raw_senren.deck, allow_defer_for_scroll=False
        )
        == 0
    )
    assert brain_tops.score_reward_single({"name": "ミニホワイトボード", "desc": ""}, st) == 370.0
    assert brain_tops.score_reward_single({"name": "レッスンの記録", "desc": ""}, st) == 360.0
    assert brain_tops.score_reward_single({"name": "スケジュール帳", "desc": ""}, st) == 355.0
    assert brain_tops.score_reward_single({"name": "TOPS計画表", "desc": ""}, st) == 345.0
    assert brain_tops.score_reward_single({"name": "アイドル宣言+", "desc": ""}, st) == 305.0
    st.add_reward_by_name("ミニホワイトボード")
    assert "pitem_01-1-099-refine" in st.items

    # 当前 Run 5 S2 实机弹窗：勢い任せ → 天真爛漫++ 应判定为换入（True）
    assert brain_tops.should_confirm_card_swap(
        {
            "out_name": "勢い任せ",
            "out_desc": "パラメータ+6",
            "in_name": "天真爛漫++",
            "in_desc": "集中+1 重複不可レッスン中1回",
        },
        st,
    )
    # 核心卡『あなたがくれた夢+』绝不换出
    assert not brain_tops.should_confirm_card_swap(
        {"out_name": "あなたがくれた夢+", "out_desc": "", "in_name": "天真爛漫++", "in_desc": ""},
        st,
    )


def test_tops_deciders_card_move_prioritizes_yume_and_handles_unknown_alpha():
    td = TopsDeciders()
    st_with_yume = GameState(
        page_fields={
            "destination": "hand",
            "count": 1,
            "candidates": [
                {"index": 0, "card_id": None, "upgrade": None},
                {"index": 1, "card_id": "p_card-01-ido-3_215", "upgrade": 1},
                {"index": 2, "card_id": "p_card-01-act-1_023", "upgrade": 0},
            ],
        }
    )
    d = td.decide("EXAM_CARD_MOVE", st_with_yume)
    assert d.source == "rule"
    assert d.action.args == {"pick_indexes": [1]}

    # 全是未入图库的 α 卡（card_id=None）时也能稳定返回 rule 而不触发 fallback 停机
    st_all_alpha = GameState(
        page_fields={
            "destination": "hand",
            "count": 1,
            "candidates": [{"index": i, "card_id": None, "upgrade": None} for i in range(5)],
        }
    )
    d2 = td.decide("EXAM_CARD_MOVE", st_all_alpha)
    assert d2.source == "rule"
    assert d2.action.args == {"pick_indexes": [0]}


@pytest.mark.skipif(not SHOTS_DIR.is_dir(), reason="本地 TOPS 真帧目录不在")
@pytest.mark.parametrize(
    ("filename", "expected_page"),
    [
        ("00001.png", "TOPS_TOP"),
        ("01695.png", "TOPS_CONTEST"),
        ("01696.png", "TOPS_RESUME"),
        ("03209.png", "TOPS_PREP_1"),
        ("03212.png", "TOPS_PREP_2"),
        ("03213.png", "TOPS_PREP_3"),
        ("03215.png", "TOPS_REWARD"),
        ("03236.png", "TOPS_LESSON_SELECT"),
        ("03248.png", "TOPS_LESSON"),
        ("03505.png", "TOPS_LESSON"),
        ("02101.png", "TOPS_LESSON_RESULT"),
        ("03320.png", "TOPS_SETUP"),
        ("02157.png", "TOPS_SETUP_HEAL_CONFIRM"),
        ("03323.png", "TOPS_SETUP_CUSTOMIZE"),
        ("03326.png", "TOPS_SETUP_CUSTOMIZE_MENU"),
        ("02171.png", "TOPS_SETUP_CUSTOMIZE_CONFIRM"),
        ("01436.png", "TOPS_EXAM_BRIEFING"),
        ("03151.png", "TOPS_EXAM"),
        ("03186.png", "EXAM_CARD_MOVE"),
        ("01121.png", "TOPS_EXAM_RESULT"),
        ("01329.png", "TOPS_EXAM_RESULT"),
        ("01330.png", "TOPS_RETRY_CONFIRM"),
        ("03708.png", "TOPS_BREAKTHROUGH"),
        ("01704.png", "TOPS_REROLL_CONFIRM"),
        ("03443.png", "SKILL_CARD_REMOVAL"),
        ("03714.png", "TOPS_FREE_CUSTOMIZE"),
        ("03455.png", "TOPS_CARD_SWAP"),
        ("03731.png", "TOPS_CARD_SWAP_CONFIRM"),
        ("03204.png", "TOPS_FINAL_RESULT"),
    ],
)
def test_local_tops_frames_classify(filename: str, expected_page: str):
    img = cv2.imread(str(SHOTS_DIR / filename))
    assert img is not None
    hit = tops_classify(img)
    assert hit.name == expected_page


@pytest.mark.skipif(not SHOTS_DIR.is_dir(), reason="本地 TOPS 真帧目录不在")
def test_local_tops_2col_ranking():
    r_2nd = read_tops_ranking(cv2.imread(str(SHOTS_DIR / "03151.png")))
    assert r_2nd is not None and r_2nd["my_rank"] == 2 and r_2nd["my_score"] == 12222 and r_2nd["rival_score"] == 15330
    r_1st = read_tops_ranking(cv2.imread(str(SHOTS_DIR / "01683.png")))
    assert r_1st is not None and r_1st["my_rank"] == 1 and r_1st["my_score"] == 34957 and r_1st["rival_score"] == 19147


def test_build_deck_expands_stacked_refine_customizations():
    from gakumas_exam import native

    lo = {
        "plan": 1,
        "bonus_pct": [500.0, 300.0, 250.0],
        "stamina": 33,
        "max_stamina": 33,
        "deck": [{"id": "p_card-01-ido-3_215", "upgrade": 1, "customizations": [{"id": "001", "count": 2}]}] * 6,
        "items": ["pitem_01-3-313-0"],
    }
    ex = bridge_tops.new_exam(lo, 1, seed=1)
    rx = native.to_native(ex)
    rx.advance()
    rx.step(("play", 0))
    rx.advance()
    alphas = [
        g for z in ("hand", "deck", "grave", "lost") for g in rx.zone(z) if rx.card_info(g)[0] == "p_card-01-ref-1_099"
    ]
    assert len(alphas) == 2


def test_probe_live_save_syncs_snapshot_and_unsupported_raw_save(monkeypatch):
    import sys
    import time as _time
    import types
    from dataclasses import dataclass

    from hiro.search.tops import TopsExamStateSource

    @dataclass
    class FakeSnap:
        observation: dict
        mtime_ns: int
        label: str

    now_t = _time.time()
    fresh_ns = int(now_t * 1_000_000_000)

    # Case A: LiveExam(profile).read() 在 TOPS produceId 下抛 Unsupported，但已填好 le._raw[mtime_ns]
    init_args = []

    class FakeLiveUnsupported:
        def __init__(self, profile):
            init_args.append(profile)
            self.last_playing = None
            self._raw = {}

        def read(self):
            self._raw = {
                fresh_ns: {
                    "produceId": "produce-refine",
                    "vocalBonusPermil": 18500,
                    "danceBonusPermil": 4200,
                    "visualBonusPermil": 3500,
                    "itemList": [{"_id": "pitem_01-3-313-0"}, {"_id": "pitem_01-3-364-refine"}],
                    "handList": [
                        {
                            "_guid": "g-1",
                            "_baseUpgradeCount": 1,
                            "_cardData": {
                                "_id": "p_card-01-ido-3_215",
                                "_upgradeCount": 1,
                                "_customizeCountList": [1, 1],
                            },
                            "_affectGrowEffectIdList": [
                                "g_effect-effect_add-e_effect-exam_multiple_lesson_buff_lesson-0015-2000-01"
                            ],
                        },
                        {
                            "_guid": "g-2",
                            "_baseUpgradeCount": 1,
                            "_cardData": {
                                "_id": "p_card-01-act-2_030",
                                "_upgradeCount": 1,
                                "_customizeCountList": [1, 0, 1],
                            },
                            "_affectGrowEffectIdList": [],
                        },
                    ],
                    "deckList": [
                        {
                            "_guid": f"g-{i}",
                            "_baseUpgradeCount": 1,
                            "_cardData": {
                                "_id": "p_card-00-sup-3_093",
                                "_upgradeCount": 1,
                                "_customizeCountList": [1, 0],
                            },
                            "_affectGrowEffectIdList": ["g_effect-effect_add-e_effect-exam_card_draw-0002"],
                        }
                        for i in range(3, 8)
                    ],
                    "graveList": [],
                    "lostList": [],
                    "holdList": [],
                    "removedCardList": [],
                    "futureDeckList": [],
                    "pastDeckList": [],
                    "playingCard": {},
                }
            }
            raise RuntimeError("This snapshot adapter is scoped to HIF selection/finals")

    fake_mod = types.SimpleNamespace(LiveExam=FakeLiveUnsupported)
    monkeypatch.setitem(sys.modules, "hiro_private.live", fake_mod)

    rs_state = tops_samples.from_formation_2(run_no=6)
    src = TopsExamStateSource(rs_state)
    sentinel_profile = object()
    src.begin({"exam": "tops-s8-exam", "profile": sentinel_profile})
    src.started_wall_t = now_t
    src._probe_live_save()

    assert init_args == [sentinel_profile]
    assert src.consume_live_save_sync() is True
    assert len(rs_state.deck) == 7
    assert rs_state.deck[0]["name"] == "あなたがくれた夢"
    assert rs_state.deck[1]["name"] == "アドリブ"
    assert rs_state.bonus_pct == [1850.0, 420.0, 350.0]
    assert "pitem_01-3-364-refine" in rs_state.items
    yume_custs = {x["id"] for x in rs_state.deck[0]["customizations"]}
    assert "p_card_custom-refine_plan1-022" in yume_custs

    # Case B: LiveExam(profile).read() 正常返回 Snapshot(observation, mtime_ns, label)
    class FakeLiveSnap:
        def __init__(self, profile):
            self.last_playing = None
            self._raw = {}

        def read(self):
            cards = {
                f"c-{i}": {
                    "card_id": "p_card-01-ido-3_215" if i == 0 else "p_card-01-men-2_038",
                    "effective_upgrade": 1,
                    "customize_counts": [],
                    "customizes": [{"id": "p_card_custom-refine_plan1-001", "count": 1}],
                    "native": {"_affectGrowEffectIdList": []},
                }
                for i in range(6)
            }
            obs = {
                "scalars": {"vocalBonusPermil": 12000, "danceBonusPermil": 3000, "visualBonusPermil": 2800},
                "cards": cards,
                "zones": {
                    "hand": ["c-0", "c-1"],
                    "deck": ["c-2", "c-3", "c-4", "c-5"],
                    "grave": [],
                    "lost": [],
                    "hold": [],
                    "playing": [],
                },
                "items": [{"_id": "pitem_01-3-313-0"}],
            }
            return FakeSnap(observation=obs, mtime_ns=fresh_ns, label="main")

    monkeypatch.setitem(sys.modules, "hiro_private.live", types.SimpleNamespace(LiveExam=FakeLiveSnap))
    rs2 = tops_samples.from_formation_2(run_no=7)
    src2 = TopsExamStateSource(rs2)
    src2.begin({"exam": "tops-s5-exam", "profile": None})
    src2.started_wall_t = now_t
    src2._probe_live_save()
    assert len(rs2.deck) == 6
    assert rs2.deck[0]["customizations"] == [{"id": "p_card_custom-refine_plan1-001", "count": 1}]
    assert rs2.bonus_pct == [1200.0, 300.0, 280.0]


def test_tops_deciders_card_move_hp_and_phase_awareness():
    run_st = tops_samples.from_formation_2(run_no=6)
    run_st.max_hp = 33
    run_st.drinks = []
    td = TopsDeciders(run_state=run_st)

    cands = [
        {"index": 0, "card_id": None, "upgrade": None},  # 適応力α
        {"index": 1, "card_id": "p_card-01-ido-3_215", "upgrade": 1},  # あなたがくれた夢+
        {"index": 2, "card_id": "p_card-01-act-2_030", "upgrade": 1},  # アドリブ+
        {"index": 3, "card_id": "p_card-00-sup-3_093", "upgrade": 1},  # 紅葉ランニング+ (+1使用数)
    ]

    # 1) HP=30/33 (>=80%), T5 蓄爆期 (rem=8) -> 选『あなたがくれた夢+』(index 1)
    run_st.hp = 30
    d1 = td.decide(
        "EXAM_CARD_MOVE",
        GameState(page_fields={"destination": "hand", "count": 1, "remaining_turns": 8, "candidates": cands}),
    )
    assert d1.action.args == {"pick_indexes": [1]}

    # 2) HP=30/33 (>=80%), T12 终局 Vo 爆发 (rem=1)：基准实测満血下『夢+』(+1使用数+产α+集中3倍) 仍优于耗行动的アドリブ+；若候选无夢+则选『アドリブ+』
    d2 = td.decide(
        "EXAM_CARD_MOVE",
        GameState(page_fields={"destination": "hand", "count": 1, "remaining_turns": 1, "candidates": cands}),
    )
    assert d2.action.args == {"pick_indexes": [1]}
    cands_no_yume = [c for c in cands if c["card_id"] != "p_card-01-ido-3_215"]
    d2b = td.decide(
        "EXAM_CARD_MOVE",
        GameState(page_fields={"destination": "hand", "count": 1, "remaining_turns": 1, "candidates": cands_no_yume}),
    )
    assert d2b.action.args == {"pick_indexes": [2]}

    # 3) HP=18/33 (<80%) 且无回血饮料, T9 Vo 爆发 (rem=4) -> 严禁选断回合的『夢+』(index 1)，改选 +1使用数续连卡『紅葉ランニング+』(index 3)！
    run_st.hp = 18
    run_st.drinks = []
    d3 = td.decide(
        "EXAM_CARD_MOVE",
        GameState(page_fields={"destination": "hand", "count": 1, "remaining_turns": 4, "candidates": cands}),
    )
    assert d3.action.args["pick_indexes"][0] != 1
    assert d3.action.args == {"pick_indexes": [3]}

    # 4) HP=18/33 但包里有真回血饮料『初星水』(pdrink_00-1-001) -> 仍可捞『夢+』(index 1)
    run_st.drinks = ["pdrink_00-1-001"]
    d4 = td.decide(
        "EXAM_CARD_MOVE",
        GameState(page_fields={"destination": "hand", "count": 1, "remaining_turns": 8, "candidates": cands}),
    )
    assert d4.action.args == {"pick_indexes": [1]}


def test_setup_second_customization_and_024_second_idol():
    st = tops_samples.from_formation_2(run_no=6)
    p024 = brain_tops.parse_breakthrough(
        "アイドル固有スキルカードを2枚まで選択して以下のカスタマイズを付与 スキルカード使用数追加+1"
    )
    assert p024["code"] == "024"
    # 只有夢+时低分；加入『わたしだけの思い出+』后升至高优先级，且定制目标严禁选夢+
    assert brain_tops.score_breakthrough(p024, st) < 300.0
    st.add_card_by_name("わたしだけの思い出+")
    assert brain_tops.score_breakthrough(p024, st) >= 850.0
    targets = brain_tops.choose_free_customize_targets(
        [
            {"index": 0, "name": "あなたがくれた夢+", "card_id": "p_card-01-ido-3_215", "upgrade": 1},
            {"index": 1, "name": "わたしだけの思い出+", "card_id": "p_card-01-ido-3_202", "upgrade": 1},
        ],
        "024",
        2,
    )
    assert targets == [1]

    # Setup 第 2 次定制 (75P)：全部已强化卡已有 001 后，P>=75 时应选中『アドリブ+』追加 007
    ledger = [
        {
            "id": "p_card-01-ido-3_215",
            "name": "あなたがくれた夢",
            "upgrade": 1,
            "customizations": [
                {"id": "p_card_custom-refine_plan1-001", "count": 1},
                {"id": "p_card_custom-refine_plan1-002", "count": 1},
            ],
        },
        {
            "id": "p_card-01-act-2_030",
            "name": "アドリブ",
            "upgrade": 1,
            "customizations": [{"id": "p_card_custom-refine_plan1-001", "count": 1}],
        },
    ]
    grid = [
        {"name": "あなたがくれた夢+", "upgrade": 1, "customized": True, "dimmed": False},
        {"name": "アドリブ+", "upgrade": 1, "customized": True, "dimmed": False},
    ]
    assert brain_tops.choose_setup_customize_card(grid, set(), p_points=50, deck_ledger=ledger) is None
    assert brain_tops.choose_setup_customize_card(grid, set(), p_points=80, deck_ledger=ledger) == 1


def test_advisor_joint_evaluation_macro_and_gnrpa():
    from hiro.brain.cards import CardView
    from hiro.brain.state import BattleState, ExamMemory
    from hiro.search.tops import TopsExamAdvisor, TopsExamStateSource

    st = tops_samples.seed_run5_s2_swap()
    st.section = 8
    st.hp = 33
    src = TopsExamStateSource(st)
    adv = TopsExamAdvisor(st, src)
    adv._step_budget = lambda: 0.05
    adv.on_round_start(1, {"exam": "tops-s8-exam"})
    assert adv.rx is not None

    bstate = BattleState(
        exam="tops-s8-exam",
        turn=1,
        remaining_turns=12,
        hp=33,
        max_hp=33,
        genki=0,
        score=0,
        hand=[
            CardView(0, "魅惑の視線+", "p_card-01-men-3_036", 1, True, "mental", 0, 0, None, ""),
            CardView(1, "あなたがくれた夢+", "p_card-01-ido-3_215", 1, True, "active", 4, 0, None, ""),
            CardView(2, "勢い任せ", "p_card-01-act-1_023", 0, True, "active", 3, 0, None, ""),
        ],
        drinks=[],
    )
    legal = [
        Action.from_legal("play:0"),
        Action.from_legal("play:1"),
        Action.from_legal("play:2"),
        Action.from_legal("skip"),
    ]
    dec = adv.decide(bstate, ExamMemory("tops-s8-exam"), [], legal)
    assert dec.source == "sim"
    assert "TOPS " in dec.reason
    # T1 满血应先打『あなたがくれた夢+』(play:1)，绝不在 T1 浪费『魅惑の視線+』(play:0)
    assert dec.action.legal_key() == "play:1"


def test_exam_continues_scoring_and_lesson_survival(monkeypatch):
    from hiro.brain.cards import CardView, DrinkView
    from hiro.brain.state import BattleState, ExamMemory
    from hiro.search.tops import TopsExamAdvisor, TopsExamStateSource

    # 超过旧 110% 及模拟封顶线后，仍把动作交给正常搜索。
    import gakumas_exam_rs as rs

    calls = []

    def search(*args, **kwargs):
        calls.append(kwargs)
        return {"best": ("play", 0), "scores": [10000] * 8}

    monkeypatch.setattr(rs, "search", search)
    st = tops_samples.from_formation_2(run_no=7)
    st.section = 1
    st.hp = 24
    src = TopsExamStateSource(st)
    adv = TopsExamAdvisor(st, src)
    adv.on_round_start(1, {"exam": "tops-s1-exam"})

    bs_heal = BattleState(
        exam="tops-s1-exam",
        turn=6,
        remaining_turns=7,
        hp=24,
        max_hp=33,
        genki=0,
        score=3000,
        hand=[
            CardView(0, "勢い任せ", "p_card-01-act-1_023", 0, True, "active", 3, 0, None, ""),
            CardView(1, "あなたがくれた夢+", "p_card-01-ido-3_215", 1, True, "active", 4, 0, None, ""),
        ],
        drinks=[],
    )
    legal = [Action.from_legal("play:0"), Action.from_legal("play:1"), Action.from_legal("skip")]
    d_heal = adv.decide(bs_heal, ExamMemory("tops-s1-exam"), [], legal)
    assert d_heal.source == "sim"
    assert len(calls) == 1

    bs_full = BattleState(
        exam="tops-s1-exam",
        turn=6,
        remaining_turns=7,
        hp=33,
        max_hp=33,
        genki=0,
        score=9000,
        hand=[CardView(0, "勢い任せ", "p_card-01-act-1_023", 0, True, "active", 3, 0, None, "")],
        drinks=[],
    )
    d_full = adv.decide(
        bs_full, ExamMemory("tops-s1-exam"), [], [Action.from_legal("play:0"), Action.from_legal("skip")]
    )
    assert d_full.source == "sim"
    assert d_full.action.legal_key() == "play:0"
    assert len(calls) == 2
    assert all("score_cap" not in kw for kw in calls)

    # 2) レッスン开场极低血量（HP=2 <= 6, 元気=0）且有保命饮料时，T1 立即喝饮料破局
    adv.on_round_start(1, {"exam": "tops-s2-lesson"})
    bs_low_lesson = BattleState(
        exam="tops-s2-lesson",
        turn=1,
        remaining_turns=9,
        hp=2,
        max_hp=33,
        genki=0,
        score=0,
        hand=[],
        drinks=[DrinkView(0, "初星水", "pdrink_00-1-001", "体力回復")],
    )
    d_drink = adv.decide(
        bs_low_lesson, ExamMemory("tops-s2-lesson"), [], [Action.from_legal("drink:0"), Action.from_legal("skip")]
    )
    assert d_drink.action.legal_key() == "drink:0"

    # 3) 奖励评分：『準備運動 + 天真爛漫++』必须大幅压过『深呼吸 + 覚醒』（负面「好調消費」不加分）
    pair_tenshin = {
        "items": [
            {"name": "準備運動", "desc": "パラメータ+6 集中+2"},
            {"name": "天真爛漫++", "desc": "元気+2 集中+1 以降、ターン終了時、集中が3以上の場合、集中+2"},
        ]
    }
    pair_kakusei = {
        "items": [
            {"name": "深呼吸", "desc": "集中+2 集中が3以上の場合、好調3ターン"},
            {"name": "覚醒", "desc": "好調消費1ターン パラメータ+3(2回) 集中+4 重複不可"},
        ]
    }
    assert brain_tops.score_reward_pair(pair_tenshin, st) > brain_tops.score_reward_pair(pair_kakusei, st) + 150.0


def test_run7_postmortem_fixes_swap_bloat_and_duplicate_customize():
    st = tops_samples.from_formation_2(run_no=8)

    # 1) 考后サブ换卡：魅惑の視線+ -> 魅惑の視線+++ 与 願いの力+ -> 願いの力++ 均应确认换入
    assert brain_tops.should_confirm_card_swap({"out_name": "魅惑の視線+", "in_name": "魅惑の視線+++"}, st) is True
    assert brain_tops.should_confirm_card_swap({"out_name": "願いの力+", "in_name": "願いの力++"}, st) is True
    assert brain_tops.should_confirm_card_swap({"out_name": "願いの力+", "in_name": "願いの力+"}, st) is False

    # 2) 道中奖励防废卡膨胀：『TOPS調査レポ + ヘーゼルナッツラテ』（0 废卡）应优于『月替りカレンダー(紫) + ファンサ』
    clean_pair = {
        "items": [
            {"name": "TOPS調査レポ", "desc": "メンタルスキルカードを10回使用するごとに使用数追加+1"},
            {"name": "ヘーゼルナッツラテ", "desc": "適応力αを捨札に3枚生成"},
        ]
    }
    bloated_pair = {
        "items": [
            {"name": "月替りカレンダー(紫)", "desc": "直接効果でスキルカードを生成時、好調2ターン"},
            {"name": "ファンサ", "desc": "パラメータ+10"},
        ]
    }
    assert brain_tops.score_reward_single({"name": "軌道修正", "desc": "パラメータ+6 集中+2"}, st) < 0
    # 月替りカレンダー(紫) 补丁后消融实证 1.48×（620分），即使搭档废卡仍值得抢抓！
    assert brain_tops.score_reward_pair(bloated_pair, st) > brain_tops.score_reward_pair(clean_pair, st)

    # 3) Setup カスタム：缩略图 upgrade=None 的『願いの力』及第 2 张未挂绿章的『軽い足取り++』均能正常选中打 001
    st.add_card_by_name("軽い足取り++")
    st.add_custom_to_card("軽い足取り++", "p_card_custom-refine_plan1-001")
    st.add_card_by_name("軽い足取り++")
    grid = [
        {"name": "願いの力", "upgrade": None, "customized": False, "dimmed": False},
        {"name": "軽い足取り", "upgrade": 1, "customized": True, "dimmed": False},
        {"name": "軽い足取り", "upgrade": None, "customized": False, "dimmed": False},
    ]
    assert brain_tops.choose_setup_customize_card(grid, set(), p_points=30, deck_ledger=st.deck) == 0
    assert brain_tops.choose_setup_customize_card(grid, {0}, p_points=30, deck_ledger=st.deck) == 2

    # 4) Run 8 S3 T12 护栏：当名次条处于 2nd（my_rank=2）时，即便 OCR 把竖白框线误读成前导 '1'（91,217 -> 191,217），也绝不能触发 Rule 0c 提前 SKIP！
    from hiro.brain.cards import CardView
    from hiro.brain.state import BattleState, ExamMemory
    from hiro.search.tops import TopsExamAdvisor, TopsExamStateSource

    st3 = tops_samples.from_formation_2(run_no=9)
    st3.section = 3
    src3 = TopsExamStateSource(st3)
    src3.last_ranking = {"my_rank": 2, "my_score": 191217, "rival_score": 114130}
    adv3 = TopsExamAdvisor(st3, src3)
    adv3._step_budget = lambda: 0.05
    adv3.on_round_start(1, {"exam": "tops-s3-exam"})
    bs_rank2 = BattleState(
        exam="tops-s3-exam",
        turn=12,
        remaining_turns=1,
        hp=25,
        max_hp=33,
        genki=0,
        score=191217,
        hand=[CardView(0, "適応力α", "p_card-01-ref-1_099", 0, True, "active", 2, 0, None, "")],
        drinks=[],
    )
    dec_r2 = adv3.decide(
        bs_rank2, ExamMemory("tops-s3-exam"), [], [Action.from_legal("play:0"), Action.from_legal("skip")]
    )
    assert dec_r2.action.legal_key() == "play:0"


def test_run9_rescue_fixes_lesson_hud_chain_cards_and_non_vo_alpha_hold():
    from hiro.search.tops import CID_ALPHA, CID_SHISEN, FREE_ACTION_CHAIN_CARDS, macro_policy_action

    from gakumas_exam import native

    # 1) FREE_ACTION_CHAIN_CARDS 主数据校准：移除无 +1使用数 的『ひと呼吸』，加入『適応力α』与『魅惑の視線』
    assert "p_card-01-men-1_034" not in FREE_ACTION_CHAIN_CARDS
    assert CID_ALPHA in FREE_ACTION_CHAIN_CARDS
    assert CID_SHISEN in FREE_ACTION_CHAIN_CARDS

    # 低血量（<80% HP）龍の置物（紫）检索：『適応力α』必须严格压过『ひと呼吸』与『あなたがくれた夢+』，绝不断回合！
    run_st = tops_samples.from_formation_2(run_no=9)
    run_st.hp = 16
    run_st.max_hp = 33
    td = TopsDeciders(run_state=run_st)
    cands = [
        {"index": 0, "card_id": "p_card-01-men-1_034", "upgrade": 0},  # ひと呼吸（无+1使用数）
        {"index": 1, "card_id": "p_card-01-ref-1_099", "upgrade": 0},  # 適応力α（+1使用数+1抽）
        {"index": 2, "card_id": "p_card-01-ido-3_215", "upgrade": 1},  # あなたがくれた夢+（<80%无+1）
    ]
    d_move = td.decide(
        "EXAM_CARD_MOVE",
        GameState(page_fields={"destination": "hand", "count": 1, "remaining_turns": 4, "candidates": cands}),
    )
    assert d_move.action.args == {"pick_indexes": [1]}

    # 2) 試験非 Vo 回合（T8 Da，rem_turns=5 紧邻 T9 Vo 爆发前）且山札已有 >=2 张『適応力α』待抽时：
    #    应停手 end 保住山札内的『適応力α』留给 T9 Vo 高倍率回合爆发，而在 T9 Vo 回合正常连打爆发！
    lo = {
        "plan": 1,
        "bonus_pct": [677.0, 282.0, 250.0],
        "stamina": 30,
        "max_stamina": 33,
        "deck": [{"id": "p_card-01-ref-1_099", "upgrade": 0, "customizations": []}] * 10,
        "items": ["pitem_01-3-313-0", "pitem_01-3-365-refine"],
    }
    rx = native.to_native(bridge_tops.new_exam(lo, 3, seed=7))
    rx.advance()
    for _ in range(7):  # T1 -> T8 (rem_turns = 5, Da 回合)
        rx.step(("end",))
        rx.advance()
    # 往山札与手牌补足適応力α模拟 T8 蓄爆完成态
    rx.set_zone("hand", [rx.new_card("p_card-01-ref-1_099", 0)])
    rx.set_zone("deck", [rx.new_card("p_card-01-ref-1_099", 0) for _ in range(4)])
    assert int(rx.current_turn) == 8
    act_t8_da = macro_policy_action(rx, section=3, is_lesson=False)
    assert act_t8_da == ("end",)
    rx.step(("end",))
    rx.advance()
    assert int(rx.current_turn) == 9  # T9 Vo 爆发回合！
    act_t9_vo = macro_policy_action(rx, section=3, is_lesson=False)
    assert act_t9_vo[0] == "play"


def test_top11_deck_architecture_and_node_completeness_upgrades():
    from hiro.search.tops import macro_policy_action
    from hiro.vision.tops import read_breakthrough_slot_detail

    import numpy as np
    from gakumas_exam import native

    st = tops_samples.from_formation_2(run_no=14)
    # Run 20 S6 补丁后消融实证：单张『軽い足取り++』把 p50 从 38.79M 砍到 19.90M（-49%），无论何时都严禁抓入或从サブ换入！
    assert brain_tops.score_reward_single({"name": "軽い足取り++", "desc": "パラメータ+8"}, st) == -120.0
    assert brain_tops.should_confirm_card_swap({"out_name": "準備運動", "in_name": "軽い足取り++"}, st) is False
    st.add_card_by_name("アドリブ+")

    # 1) 『演出計画』T0 置顶 + P 道具压倒性优先 + 持有アドリブ后不消失毒瘤卡重罚负分 + 禁从サブ换入『軽い足取り++』
    assert "演出計画" in brain_tops.CORE_KEEP_NAMES
    assert "軽い足取り" not in brain_tops.CORE_KEEP_NAMES
    assert (
        brain_tops.score_reward_single({"name": "演出計画+", "desc": "絶好調4ターン 固定元気+2 レッスン中1回"}, st)
        == 350.0
    )
    assert (
        brain_tops.score_reward_single({"name": "エキサイト+", "desc": "パラメータ+10 絶好調4ターン レッスン中1回"}, st)
        == 235.0
    )
    for poison in ("軽い足取り++", "存在感+", "覚醒+", "スタンドプレー+", "シュプレヒコール+", "楽観的+", "準備運動"):
        assert brain_tops.score_reward_single({"name": poison, "desc": "パラメータ+8"}, st) < -85.0
    assert brain_tops.card_swap_value("演出計画+", is_sub=True) > brain_tops.card_swap_value(
        "紅葉ランニング+", is_sub=True
    )
    assert brain_tops.should_confirm_card_swap({"out_name": "軽い足取り++", "in_name": "演出計画+"}, st) is True
    assert brain_tops.should_confirm_card_swap({"out_name": "準備運動", "in_name": "軽い足取り++"}, st) is False

    # 2) 删卡与 50P 强化优先级：不消失毒瘤卡（準備運動 / 軽い足取り++）最高优删除，高于自带レッスン中1回的ペース配分與勢い任せ；
    #    50P 強化优先升级白板『アドリブ』/『演出計画』以解锁 001/007！
    del_grid = [
        {"name": "ペース配分", "upgrade": 0, "customized": False, "dimmed": False},
        {"name": "勢い任せ", "upgrade": 0, "customized": False, "dimmed": False},
        {"name": "軽い足取り++", "upgrade": 1, "customized": False, "dimmed": False},
        {"name": "準備運動", "upgrade": 0, "customized": False, "dimmed": False},
    ]
    assert brain_tops.choose_card_to_delete(del_grid) == 3  # 準備運動 (265)
    assert brain_tops.choose_card_to_delete(del_grid[:3]) == 2  # 軽い足取り++ (251) > 勢い任せ (225) > ペース配分 (178)

    enh_grid = [
        {"name": "準備運動", "upgrade": 0, "dimmed": False},
        {"name": "天賦の才", "upgrade": 0, "dimmed": False},
        {"name": "演出計画", "upgrade": 0, "dimmed": False},
        {"name": "アドリブ", "upgrade": 0, "dimmed": False},
        {"name": "アドリブ+", "upgrade": 1, "dimmed": False},
    ]
    assert brain_tops.choose_card_to_enhance(enh_grid) == 3  # 白板アドリブ (300) > 演出計画 (288) > 天賦の才 (172)

    # 3) 饮料评分：SSR / バニララテ > 初星水 > ピーチラテ
    assert (
        brain_tops.score_drink("pdrink_01-3-015")
        > brain_tops.score_drink("pdrink_00-1-001")
        > brain_tops.score_drink("pdrink_01-1-013")
    )

    # 4) 突破ボーナス详情裁切框扩至 y=360..825：确保 y=775 处的「集中効果を3倍適用」不再被 y=750 截断成 unknown！
    canvas = np.full((1280, 720, 3), 245, dtype=np.uint8)
    cv2.putText(canvas, "3x", (100, 780), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (20, 20, 20), 2)
    det_box = read_breakthrough_slot_detail(canvas)
    assert isinstance(det_box["text"], str)
    p018 = brain_tops.parse_breakthrough(
        "スキルカードを3枚まで選択して以下のカスタマイズを付与 パラメータ上昇量に集中效果を3倍適用"
    )
    assert p018["code"] == "018"
    p019 = brain_tops.parse_breakthrough(
        "突破ボーナス 中 スキルカードを3枚まで選択して以下のカスタマイズを付与 効果值成長:集中值增加+6"
    )
    assert p019["code"] == "019"
    p023 = brain_tops.parse_breakthrough(
        "スキルカードを2枚まで選択して以下のカスタマイズを付与 効果追加:適応力αの集中值增加+3"
    )
    assert p023["code"] == "023"

    # 5) 搜索引擎：a) T8 (rem_turns=5 <= zekko_window) 已有残余絶好調（演出計画+余1T）时，绝不封锁『魅惑の視線+』，允许立即累加絶好調！
    #             b) T1 前期快速滤牌：『レッスン中1回』功能卡优先于不消失杂牌『準備運動』打掉进除外区！
    lo = st.to_loadout(is_lesson=False, turns=12)
    rx = native.to_native(bridge_tops.new_exam(lo, 4, seed=11))
    rx.advance()
    g_junbi = rx.new_card("p_card-01-act-1_022", 0)  # 準備運動 (Grave)
    g_excite = rx.new_card("p_card-01-act-1_036", 1)  # エキサイト+ (Lost, 絶好調4T)
    rx.set_zone("hand", [g_junbi, g_excite])
    act_t1 = macro_policy_action(rx, section=4, is_lesson=False)
    assert act_t1 == ("play", 1)  # 优先打掉除外型 エキサイト+ 而不是不消失的 準備運動！

    for _ in range(7):  # 推进到 T8 (rem_turns = 5)
        rx.step(("end",))
        rx.advance()
    assert int(rx.current_turn) == 8
    # 先开『演出計画+』挂上残余絶好調，再验证同处窗口内的『魅惑の視線+』不被 zekko_active 锁死 (-100)！
    g_enshutsu = rx.new_card("p_card-01-men-2_034", 1)
    g_shisen = rx.new_card("p_card-01-men-3_036", 1)
    rx.set_zone("hand", [g_enshutsu, g_shisen, rx.new_card("p_card-01-act-1_022", 0)])
    rx.stamina = 30
    rx.step(("play", 0))  # 打出 演出計画+ -> zekko_active == True
    rx.advance()
    # 给额外使用数模拟常规连段态，手牌只留 魅惑の視線+ 与 準備運動
    rx.set_zone("hand", [rx.new_card("p_card-01-men-3_036", 1), rx.new_card("p_card-01-act-1_022", 0)])
    act_t8_zekko = macro_policy_action(rx, section=4, is_lesson=False)
    assert act_t8_zekko == ("play", 0)  # 立即开出 魅惑の視線+ 累加絶好調！


def test_run14_s3_replay_four_fixes():
    from hiro.brain.cards import CardView, DrinkView
    from hiro.brain.state import BattleState, ExamMemory
    from hiro.contracts import Action
    from hiro.search.tops import ONE_TIME_FINISHER_CARDS, TopsExamAdvisor, TopsExamStateSource

    # Fix 1B: バスに揺られて / 初めてのたのしみ / パンプアップ 已纳入一次性大刀保护池（禁在前期 Vi/Da 白烧）
    for cid in ("p_card-01-ido-3_071", "p_card-01-ido-1_063", "p_card-01-act-1_069"):
        assert cid in ONE_TIME_FINISHER_CARDS

    # Fix 2: 突破 018 (1145.0) 高于 064 龍紫 (1100.0) 与 013 金龍 (1080.0)，仅次于 062 専門書紫 (1160.0)，且第一优先贴『あなたがくれた夢+』
    st = tops_samples.from_formation_2(run_no=14)
    sc_062 = brain_tops.score_breakthrough({"code": "062"}, st)
    sc_018 = brain_tops.score_breakthrough({"code": "018"}, st)
    sc_064 = brain_tops.score_breakthrough({"code": "064"}, st)
    sc_013 = brain_tops.score_breakthrough({"code": "013"}, st)
    assert sc_062 > sc_018 > sc_064 > sc_013
    assert sc_018 == 1145.0

    # Fix 3: 可循环打分载体保底（无アドリブ且夢+无018时：保留仅存的1张準備運動/軽い足取り，スリリング降权至160，アドリブ第一抓位385+）
    assert brain_tops.score_reward_single({"name": "アドリブ", "desc": "パラメータ+10"}, st) == 385.0
    assert brain_tops.score_reward_single({"name": "スリリング+", "desc": "眠気 レッスン中1回"}, st) == 160.0
    del_grid_sole = [
        {"name": "準備運動", "upgrade": 0, "customized": False, "dimmed": False},
        {"name": "勢い任せ", "upgrade": 0, "customized": False, "dimmed": False},
    ]
    assert brain_tops.choose_card_to_delete(del_grid_sole, state=st) == 1  # 保住仅存的準備運動，先删勢い任せ！
    # 一旦夢+贴上 018（-022），立即解除準備運動保护、优先删掉準備運動！
    st.add_custom_to_card("あなたがくれた夢+", "p_card_custom-refine_plan1-022")
    assert brain_tops.has_core_recyclable_scorer(st) is True
    assert brain_tops.choose_card_to_delete(del_grid_sole, state=st) == 0

    # Fix 1A & 1C: T2 Da (rem=11) 在 HP=8 时 GNRPA 严禁越权早交『魅惑の視線+』；HP=18 无甲时严禁裸打『成就+』砸穿 <14
    st_s3 = tops_samples.from_formation_2(run_no=14)
    st_s3.section = 3
    src = TopsExamStateSource(st_s3)
    adv = TopsExamAdvisor(st_s3, src)
    adv._step_budget = lambda: 0.04
    adv.on_round_start(1, {"exam": "tops-s3-exam"})
    mem_t2 = ExamMemory("tops-s3-exam")
    mem_t2.turn = 2
    bs_t2 = BattleState(
        exam="tops-s3-exam",
        turn=2,
        remaining_turns=11,
        hp=8,
        max_hp=33,
        genki=0,
        score=0,
        hand=[
            CardView(0, "魅惑の視線+", "p_card-01-men-3_036", 1, True, "mental", 0, 0, None, ""),
            CardView(1, "バスに揺られて+", "p_card-01-ido-3_071", 1, True, "active", 0, 0, None, ""),
        ],
        drinks=[],
    )
    dec_t2 = adv.decide(
        bs_t2, mem_t2, [], [Action.from_legal("play:0"), Action.from_legal("play:1"), Action.from_legal("skip")]
    )
    assert dec_t2.action.legal_key() == "skip"  # 既不早开魅惑の視線+，也不在 T2 Da 白烧バスに揺られて+！

    # Fix 4: S2 試験封锁 SSR バニララテ，且最多只允许喝 1 瓶 R アップルラテ
    st_s2 = tops_samples.from_formation_2(run_no=14)
    st_s2.section = 2
    st_s2.drinks = ["pdrink_01-3-015", "pdrink_01-1-012", "pdrink_01-1-012"]
    src2 = TopsExamStateSource(st_s2)
    adv2 = TopsExamAdvisor(st_s2, src2)
    adv2.on_round_start(1, {"exam": "tops-s2-exam"})
    mem_s2 = ExamMemory("tops-s2-exam")
    mem_s2.turn = 9
    bs_s2 = BattleState(
        exam="tops-s2-exam",
        turn=9,
        remaining_turns=4,
        hp=30,
        max_hp=33,
        genki=4,
        score=5000,
        hand=[CardView(0, "適応力α", "p_card-01-ref-1_099", 0, True, "active", 0, 0, None, "")],
        drinks=[
            DrinkView(0, "バニララテ", "pdrink_01-3-015", True),
            DrinkView(1, "アップルラテ", "pdrink_01-1-012", True),
            DrinkView(2, "アップルラテ", "pdrink_01-1-012", True),
        ],
    )
    assert adv2._align_rx(bs_s2, mem_s2)
    assert "pdrink_01-3-015" not in list(adv2.rx.drinks)  # SSR バニララテ严格封存
    adv2._drinks_used_this_exam = 1
    assert adv2._align_rx(bs_s2, mem_s2)
    assert list(adv2.rx.drinks) == []  # S2 已喝满 1 瓶 R 饮料后立即封口


def test_setup_custom_cost_with_free_custom_and_failed_guard():
    assert brain_tops.setup_next_custom_cost(0) == 25
    assert brain_tops.setup_next_custom_cost(1) == 75
    assert brain_tops.setup_next_custom_cost(2) == 150

    # 『わたしだけの思い出+』已有 001 + 突破免费 028 共 2 项定制 -> Setup 再定制需 150P（85P 时绝不重复点入！）
    ledger = [
        {
            "id": "p_card-01-ido-3_202",
            "name": "わたしだけの思い出",
            "upgrade": 1,
            "customizations": [
                {"id": "p_card_custom-refine_plan1-001", "count": 1},
                {"id": "p_card_custom-refine_plan1-028", "count": 1},
            ],
        },
        {
            "id": "p_card-01-ido-3_215",
            "name": "あなたがくれた夢",
            "upgrade": 1,
            "customizations": [{"id": "p_card_custom-refine_plan1-001", "count": 1}],
        },
    ]
    grid = [
        {"name": "わたしだけの思い出+", "upgrade": 1, "customized": True, "dimmed": False},
        {"name": "あなたがくれた夢+", "upgrade": 1, "customized": True, "dimmed": False},
    ]
    assert brain_tops.choose_setup_customize_card(grid, set(), p_points=85, deck_ledger=ledger) == 1
    assert (
        brain_tops.choose_setup_customize_card(
            grid,
            set(),
            p_points=85,
            deck_ledger=ledger,
            failed_second_custom_bases={"あなたがくれた夢"},
        )
        is None
    )
    assert (
        brain_tops.choose_setup_customize_card(
            grid,
            set(),
            p_points=150,
            deck_ledger=ledger,
            failed_second_custom_bases={"あなたがくれた夢"},
        )
        == 0
    )


def test_risk_free_bt_reroll_for_t0_and_setup_shop_adlib():
    st = tops_samples.from_formation_2(run_no=17)
    st.section = 3
    st.tickets = 20
    # 槽位 0 已有 009 Vo+300% (950 分保底)，槽位 1/2 为 380/520 废槽，且尚缺 018 与 062：
    # 应无风险重抽最低分槽位 1（保留槽位 0 的 950 保底不丢），冲刺 062 (1160) / 018 (1145)！
    assert brain_tops.should_reroll_breakthrough([950.0, 380.0, 520.0], 0, st) == 1
    # 一旦刷出 T0 (018=1145 或 062=1160)，立即停手收下
    assert brain_tops.should_reroll_breakthrough([950.0, 1145.0, 520.0], 1, st) is None
    # 达到当页 T0 追猎上限 (4 次) 后稳收 950 保底，绝不烧光券
    assert brain_tops.should_reroll_breakthrough([950.0, 380.0, 520.0], 4, st) is None
    # 即使已有 062+018，只要仍缺 064 龍の置物（紫）或 063 ガラスペン（紫）且券足，面对 027(980)/079(1030) 仍无风险洗最低废槽追四神器！
    st5 = tops_samples.from_formation_2(run_no=19)
    st5.section = 5
    st5.tickets = 25
    st5.breakthroughs = ["S3:018(3枚集中効果3倍打分)"]
    st5.add_item_by_name("プロデュース専門書（紫）")
    assert brain_tops.score_breakthrough({"code": "063"}, st5) == 1135.0
    assert brain_tops.should_reroll_breakthrough([980.0, 690.0, 770.0], 0, st5) == 1
    assert brain_tops.should_reroll_breakthrough([1030.0, 690.0, 770.0], 0, st5) == 1
    st5.add_item_by_name("龍の置物（紫）")
    assert brain_tops.should_reroll_breakthrough([980.0, 690.0, 770.0], 0, st5) == 1  # 仍缺 063 ガラスペン（紫）！
    st5.add_item_by_name("ガラスペン（紫）")
    assert brain_tops.should_reroll_breakthrough([980.0, 690.0, 770.0], 0, st5) is None
    assert brain_tops.should_reroll_breakthrough([1030.0, 690.0, 770.0], 0, st5) is None
    # 严禁抓或换入『軽い足取り++』（Run 20 S6 消融实证 -49% p50）
    assert brain_tops.score_reward_single({"name": "軽い足取り++", "desc": "パラメータ+10 好調2ターン"}, st5) == -120.0
    assert brain_tops.should_confirm_card_swap({"out_name": "表現力α", "in_name": "軽い足取り++"}, st5) is False

    # セットアップ商店技能卡货架：未持有『アドリブ』时给 420+ 最高优购入分；持有后归 0 不重复买
    sc, nm = brain_tops.score_setup_shop_card("アドリブ+ 好調7ターン 集中効果3倍 レッスン中1回ではない", st)
    assert sc >= 420.0 and nm == "アドリブ+"
    st.add_card_by_name("アドリブ+")
    sc2, _ = brain_tops.score_setup_shop_card("アドリブ+ 好調7ターン", st)
    assert sc2 == 0.0


@pytest.mark.parametrize("frame", [1, 2])
def test_local_tops_shop_preview_is_not_confirmation(frame):
    path = SHOTS_DIR.parent / "runs" / f"run30_s5_cancel_loop{frame}.png"
    if not path.exists():
        pytest.skip("Run30 S5 screenshots unavailable")
    hit = tops_classify(cv2.imread(str(path)))
    assert hit.name == "TOPS_SETUP"
    assert hit.fields["p_points"] == 150


def test_local_tops_distinguish_memory_only_leap():
    from hiro.runtime.tops_play import TopsPlay
    from hiro.vision import deck

    path = Path(__file__).resolve().parents[1] / "traces/tops-play/frames/36598.jpg"
    if not path.exists():
        pytest.skip("Run32 S6 removal screen unavailable")
    img = cv2.imread(str(path))
    cards = deck.read_card_dialog(img, deck.REMOVAL_GRID)["cards"]
    i = TopsPlay._plain_leap_index(img, cards)
    assert i is not None and cards[i]["center"] == (287, 604)
    assert TopsPlay._plain_leap_index(img, [cards[i]]) is None
    assert TopsPlay._plain_leap_index(img, list(reversed(cards))) == len(cards) - 1 - i
    img[615:648, 110:170] = 0
    assert TopsPlay._plain_leap_index(img, cards) is None


def test_local_tops_pink_animation_in_multi_card_hand():
    from types import SimpleNamespace

    from hiro.exec import exam

    state = SimpleNamespace(hand=[None] * 4)
    for n, want in [(37196, False), (37197, True), (37198, False), (35957, True), (34680, False)]:
        path = Path(__file__).resolve().parents[1] / f"traces/tops-play/frames/{n}.jpg"
        if not path.exists():
            pytest.skip("Local animation frames unavailable")
        img = cv2.imread(str(path))
        assert exam._tops_effect_transition("tops-s2-lesson", state, img) == want
        assert not exam._tops_effect_transition("hif-exam", state, img)


def test_local_tops_purple_book_once_per_turn_four_total():
    import json

    import hiro.sim  # noqa: F401

    from gakumas_exam import native

    lo = tops_samples.seed_run5_s2_swap().to_loadout()
    book = "pitem_01-3-363-refine"
    lo["items"] = [book]
    lo["stamina"] = lo["max_stamina"] = 50
    rx = native.to_native(bridge_tops.new_exam(lo, 6, seed=223))
    rx.advance()

    def uses():
        return dict(json.loads(rx.export_json())["items"])[book]

    # Run35 S6 首回合连续生成卡牌，专业书只能补一次手牌和行动。
    for turn in range(1, 6):
        assert rx.current_turn == turn
        rx.set_zone("hand", [rx.new_card("p_card-01-ref-2_123", 1) for _ in range(2)])
        rx.step(("play", 0))
        rx.advance()
        assert uses() == min(turn, 4)
        if turn <= 4:
            assert rx.current_turn == turn
            rx.step(("play", 0))
            rx.advance()
            assert uses() == turn
        if rx.current_turn == turn:
            rx.step(("end",))
            rx.advance()


@pytest.mark.skipif(not SHOTS_DIR.is_dir(), reason="本地 TOPS 真帧目录不在")
def test_desktop_tops_opening_replay(tmp_path):
    from types import SimpleNamespace

    from hiro.runtime.tops_play import TopsPlay

    # 确认页没有拍到下滑后的截图，用首排的另外两张牌模拟第二行。
    bottom = cv2.imread(str(SHOTS_DIR / "03213.png"))
    bottom[400:587] = bottom[442:629].copy()
    bottom[565:631, 405:680] = (118, 117, 70)
    bottom[565:631, 405:540] = bottom[495:561, 405:540]
    taps = []
    rt = SimpleNamespace(
        device=SimpleNamespace(tap=lambda *xy: taps.append(xy), swipe=lambda *a, **kw: None, screenshot=lambda: bottom),
        sleep=lambda _: None,
    )
    game = TopsPlay(None, scratch_dir=tmp_path, desktop=True, allow_retry=False, max_runs=1)
    handlers = game.handlers()
    for n in (1695, 1, 3209, 3212, 3213):
        img = cv2.imread(str(SHOTS_DIR / f"{n:05d}.png"))
        hit = tops_classify(img)
        handlers[hit.name](rt, SimpleNamespace(img=img), hit)
    assert len(taps) == 5 and taps[-1] == pytest.approx((359, 1089), abs=15)
    assert game.state.run_no == 1 and game.state.section == 1
    assert len(game.state.deck) == 6 and game.state.deck[-2:] == game.state.deck[:2]
    assert len(game.state.items) == 3 and game.state.idol_id == "i_card-shro-3-018"


def test_local_tops_enhancement_prices():
    from hiro.vision.ocr import screen_texts
    from hiro.vision.tops import _enhance_price

    root = Path(__file__).resolve().parents[1] / "traces/tops-play/frames"
    for seq, expected in [(32153, 50), (44998, 100), (44999, 100)]:
        path = root / f"{seq}.jpg"
        if not path.exists():
            pytest.skip("Local enhancement frames unavailable")
        img = cv2.imread(str(path))
        assert _enhance_price(screen_texts(img), grid=seq == 44999) == expected
        if seq == 44998:
            assert tops_classify(img).fields["enhance_price"] == expected


@pytest.mark.skipif(not SHOTS_DIR.is_dir(), reason="本地 TOPS 真帧目录不在")
def test_failed_exam_settles_then_enters_next_run(tmp_path):
    from types import SimpleNamespace as NS

    from hiro.runtime.tops_play import TopsPlay

    previous = tmp_path / "previous.json"
    state = tops_samples.from_formation_2(run_no=1)
    state.section = 1
    state.idol_id = "i_card-shro-3-018"
    state.save(previous)
    game = TopsPlay(None, scratch_dir=tmp_path, desktop=True, allow_retry=False, max_runs=2, resume_from=previous)
    taps = []
    rt = NS(device=NS(tap=lambda *xy: taps.append(xy)))
    handlers = game.handlers()
    for n, page in [
        (1329, "TOPS_EXAM_RESULT"),
        (1330, "TOPS_RETRY_CONFIRM"),
        (1334, "TOPS_FINAL_RESULT"),
        (1335, "TOPS_FINAL_RESULT"),
        (1336, "TOPS_TOP"),
        (1338, "TOPS_PREP_1"),
    ]:
        img = cv2.imread(str(SHOTS_DIR / f"{n:05d}.png"))
        hit = tops_classify(img)
        assert hit.name == page
        if page == "TOPS_FINAL_RESULT":
            assert hit.fields["grade"] == 10 and hit.fields["total_score"] == 163
        handlers[page](rt, NS(img=img), hit)
    assert len(taps) == 5
    for actual, center in zip(taps[:3], [(380, 1132), (237, 1160), (359, 1161)], strict=True):
        assert actual == pytest.approx(center, abs=15)
    assert game.runs_done == 1 and game.next_run_no == 2 and not game.finished
    assert game.state.section_log["1"]["passed"] is False


def test_first_visit_tops_story_and_contest(monkeypatch):
    from hiro.vision import tops
    from hiro.vision.ocr import Box, Text

    import numpy as np

    img = np.zeros((1280, 720, 3), dtype=np.uint8)
    texts = [Text("ToPS", Box(418, 680, 518, 734)), Text("コンテスト", Box(430, 878, 580, 920))]
    monkeypatch.setattr(tops, "screen_texts", lambda *args, **kw: texts)
    hit = tops_classify(img)
    assert hit.name == "TOPS_CONTEST" and hit.fields["tops_pos"] == (468, 707)
    texts[:] = [
        Text("~初星プロデューサー等級試験~", Box(28, 70, 270, 93)),
        Text("以 SKIP", Box(180, 1180, 260, 1220)),
        Text("、ログ", Box(310, 1180, 400, 1220)),
        Text("D▶ AUTO", Box(425, 1180, 545, 1220)),
    ]
    assert tops_classify(img).name == "TOPS_SPLASH"
    texts.pop()
    assert tops_classify(img).name == "TOPS_TOP"


def test_setup_exit_confirm_preserves_prompt_settings(monkeypatch, tmp_path):
    from types import SimpleNamespace as NS

    from hiro.runtime.tops_play import STAY, TopsPlay
    from hiro.vision import tops
    from hiro.vision.ocr import Box, Text

    import numpy as np

    texts = [
        Text("セットアップ終了確認", Box(45, 775, 406, 825)),
        Text("セットアップを終了して試験へ進みますか?", Box(68, 902, 654, 940)),
        Text("次回以降表示しない", Box(250, 981, 490, 1021)),
        Text("キャンセル", Box(125, 1130, 338, 1188)),
    ]
    img = np.zeros((1280, 720, 3), dtype=np.uint8)
    monkeypatch.setattr(tops, "screen_texts", lambda *a, **kw: texts)
    taps = []
    rt = NS(clock=lambda: 1, device=NS(tap=lambda *xy: taps.append(xy)))
    game = TopsPlay(None, scratch_dir=tmp_path, desktop=True)
    game._started = True
    handler = game.handlers()["TOPS_SETUP_EXIT_CONFIRM"]
    assert handler(rt, None, tops_classify(img)) == STAY
    texts.append(Text("次へ", Box(480, 1130, 562, 1188)))
    hit = tops_classify(img)
    assert hit.name == "TOPS_SETUP_EXIT_CONFIRM"
    handler(rt, None, hit)
    assert handler(rt, None, hit) == STAY
    assert taps == [(521, 1159)]
