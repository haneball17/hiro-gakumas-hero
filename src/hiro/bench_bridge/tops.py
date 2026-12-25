"""TOPS（主数据内部名 Refine，2026-12-15 上线）的考试设置：第几セクション考什么、回合属性、倍率、开局牌组、过关线，以及在考试引擎上开局。

一局 TOPS = 10 个セクション，每个是 レッスン → セットアップ → 試験。这里只管試験（レッスン的目标值不在公开主数据里，等实机帧）。
依据（游戏内帮助 help-refine 分类 + gakumasu-diff 146d0c0 的 Refine* 表）：

- 第 n セクション：RefineStepAudition「refine_step_audition-refine_plan<p>-section_<nn>」→ battle config（12 回合，
  isStaticTurnParameterType = true，只有 TOPS 这样设）、对手组（只有 1 个对手，分数区间逐节涨：2.5k → 12.3 亿）、
  试验专用 P 道具（第 6 节起 pitem_01-0-017-refine）。考试设定用 RefineSetting.examSettingID（p_exam_setting-refine_global）。
- 回合属性（帮助「試験（TOPS）」）：开考スコアボーナス高的在前，从最后一回合往前排 Vo / Da / Vi；同值按 Vo → Da → Vi。
  「往前排」按 3 回合一轮循环理解（最后一回合最高、倒数第二次高、倒数第三最低，再往前重复）——**还没实机核对**，
  拿到第一批考试帧后按画面的回合属性核对；画面读到的回合属性照旧优先（中转层只信见过的回合）。
- 倍率：スコアボーナス值按 battle config 的倍率曲线（ProduceExamBattleScoreConfig refine_plan<p>：10 → 1010‰、3200 → 4200‰）插值，
  和偶像之路同一套写法（+1000、按 10 向上取整，hiro.bench_bridge.tower.score_bonus_permils）——**TOPS 上还没实机核对**。
  突破ボーナス的「スコア倍率+300%」等（ProduceEffect vocal_permil_addition-3000 …）按千分比另加（extra）。
- 开局牌组（帮助「メインメモリー編成」）：メイン回忆的牌原样带入，不足 RefineSetting.minInitialProduceCardCount（6）张时补基本卡；
  补哪几张按 RefineSetting.examContestEmbedProduceCardID 指的 ExamContestEmbedProduceCard，按偶像卡的 examEffectType 取一行、
  按表里顺序补（表是 RefineSetting 直接引用的，补的顺序是推断，未实机核对）。没编メイン时用 RefineDefaultMemory。
- 过关：只有 1 个对手，分数超过它算合格。对手实际分数只知道区间：border = scoreMax + 1（保守），optimistic = scoreMin + 1。

试验ミッション（e_trigger-refine_plan<p>-exam_mission-*）只给奖励、不影响分数，这里不建；其中 4 个场面状态
（Vo / Da / Vi ParameterUp、TurnStaminaReduceSumUp）引擎的 enums.json（客户端 3.5.1）里还没有。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from hiro.bench_bridge import tower

COLUMNS = tower.COLUMNS
SECTIONS = 10


def plan_key(plan: int) -> str:
    return f"refine_plan{int(plan)}"


def normalize_custom_id(cid: str, plan: int = 1) -> str:
    """TOPS 定制简写（'001' / 'custom_001'）→ 主数据完整 id（p_card_custom-refine_plan1-001）；完整 id 原样返回。"""
    s = str(cid).strip()
    if s.startswith("p_card_custom-"):
        return s
    if s.startswith("custom_"):
        s = s.removeprefix("custom_")
    if s.isdigit():
        return f"p_card_custom-{plan_key(plan)}-{int(s):03d}"
    return s


def permils_from_pct(bonus_pct) -> list[int]:
    """局内直接显示的スコアボーナス百分比（如 [577.0, 282.0, 250.0] 或 [376.8, 281.3, 249.3]）→ 千分比 [Vo, Da, Vi]。"""
    if len(bonus_pct) != 3:
        raise ValueError(f"bonus_pct 需要 3 项 [Vo, Da, Vi]，收到 {bonus_pct!r}")
    return [round(float(x) * 10) for x in bonus_pct]


class Master(tower.Master):
    """TOPS 用到的主数据。测试可以直接传 rows={表名: [行]}。"""

    def _first(self, table: str, **match) -> dict | None:
        return next((r for r in self.rows(table) if all(r.get(k) == v for k, v in match.items())), None)

    def setting(self, plan: int = 1) -> dict:
        row = self._first("RefineSetting", id=f"refine_setting-{plan_key(plan)}")
        if row is None:
            raise KeyError(f"refine_setting-{plan_key(plan)}")
        return row

    def audition(self, number: int, plan: int = 1) -> dict:
        key = f"refine_step_audition-{plan_key(plan)}-section_{int(number):02d}"
        row = self._first("RefineStepAudition", id=key)
        if row is None:
            raise KeyError(key)
        return row

    def npc_rows(self, group_id: str) -> list[dict]:
        return sorted(
            (r for r in self.rows("ProduceExamBattleNpcGroup") if r.get("id") == group_id),
            key=lambda r: int(r.get("number") or 0),
        )


def master() -> Master:
    return Master()


@dataclass(frozen=True)
class Section:
    number: int
    plan: int
    battle_config_id: str
    score_config_id: str
    turns: int
    static_turns: bool
    setting_id: str
    npc_min: int
    npc_max: int
    exam_items: list[str] = field(default_factory=list)
    gimmick_group: str | None = None


def section(number: int, plan: int = 1, m: Master | None = None) -> Section:
    """第 number（1–10）セクション的试验设置。查不到抛 KeyError。"""
    m = m or master()
    aud = m.audition(number, plan)
    config = m.battle_config(aud["produceExamBattleConfigId"])
    if config is None:
        raise KeyError(aud["produceExamBattleConfigId"])
    npcs = m.npc_rows(aud["produceExamBattleNpcGroupId"])
    if len(npcs) != 1:  # TOPS 每节只有 1 个对手；不是 1 个说明换了规则，别按旧规则算
        raise KeyError(f"{aud['produceExamBattleNpcGroupId']}: 对手 {len(npcs)} 个")
    return Section(
        number=int(number),
        plan=int(plan),
        battle_config_id=config["id"],
        score_config_id=config["produceExamBattleScoreConfigId"],
        turns=int(config["turn"]),
        static_turns=bool(config.get("isStaticTurnParameterType")),
        setting_id=m.setting(plan)["examSettingID"],
        npc_min=int(npcs[0]["scoreMin"]),
        npc_max=int(npcs[0]["scoreMax"]),
        exam_items=list(aud.get("produceItemIds") or ()),
        gimmick_group=aud.get("produceExamGimmickEffectGroupId") or None,
    )


def turn_types(bonus, turns: int) -> list[int]:
    """回合属性（1 Vo / 2 Da / 3 Vi），从第 1 回合起。bonus = 开考スコアボーナス [Vo, Da, Vi]（倍率或换算前的值都行，只看大小）。"""
    order = sorted((1, 2, 3), key=lambda a: (-bonus[a - 1], a))  # 高的在前，同值 Vo → Da → Vi
    return [order[(turns - 1 - i) % 3] for i in range(turns)]


def bonus_permils(sec: Section, score_bonus, extra=(0, 0, 0), m: Master | None = None) -> list[int]:
    """三属性的考试倍率（千分比）[Vo, Da, Vi]：スコアボーナス值按倍率曲线换算，再加 extra（突破ボーナス的倍率加成）。"""
    m = m or master()
    points = m.score_points(sec.score_config_id)
    if not points:
        raise KeyError(sec.score_config_id)
    return [
        math.ceil((tower._interpolate(points, c, int(v)) + 1000) / 10.0) * 10 + int(x)
        for c, v, x in zip(COLUMNS, score_bonus, extra, strict=True)
    ]


def default_memory(plan: int = 1, m: Master | None = None) -> dict:
    """没编メイン回忆时的开局（RefineDefaultMemory）：三维、体力、牌、P 道具。"""
    m = m or master()
    row = m._first("RefineDefaultMemory", planType=f"ProducePlanType_Plan{int(plan)}")
    if row is None:
        raise KeyError(f"RefineDefaultMemory Plan{plan}")
    return {
        "params": [int(row[c]) for c in COLUMNS],
        "stamina": int(row["stamina"]),
        "cards": list(row.get("produceCardIds") or ()),
        "items": list(row.get("produceItemIds") or ()),
    }


def fill_initial(cards: list[str], exam_effect_type: str, plan: int = 1, m: Master | None = None) -> list[str]:
    """开局牌不足最少张数时补基本卡（按偶像卡 examEffectType 取补卡表一行、按顺序补）。够了原样返回。"""
    m = m or master()
    st = m.setting(plan)
    need = int(st["minInitialProduceCardCount"]) - len(cards)
    if need <= 0:
        return list(cards)
    row = m._first(
        "ExamContestEmbedProduceCard", id=st["examContestEmbedProduceCardID"], examEffectType=exam_effect_type
    )
    if row is None:
        raise KeyError(f"{st['examContestEmbedProduceCardID']} {exam_effect_type}")
    pool = list(row.get("produceCardIds") or ())
    if len(pool) < need:
        raise ValueError(f"补卡表只有 {len(pool)} 张，要补 {need} 张")
    return list(cards) + pool[:need]


def objective(sec: Section) -> dict:
    """过关线：超过唯一对手的分数。对手分数只知道区间。"""
    return {"border": sec.npc_max + 1, "optimistic": sec.npc_min + 1, "rival": [sec.npc_min, sec.npc_max]}


def judge(score: int, sec: Section) -> dict:
    o = objective(sec)
    return {"pass": score >= o["border"], "maybe": score >= o["optimistic"], "border": o["border"]}


def _build_deck(em, raw_deck: list[dict], plan: int = 1) -> list:
    from gakumas_exam.cards import ExamCard  # pyright: ignore[reportMissingImports]

    max_up: dict[str, int] = {}
    for r in em.table("ProduceCard"):
        cid = r.get("id")
        if cid:
            max_up[cid] = max(max_up.get(cid, 0), int(r.get("upgradeCount") or 0))
    deck = []
    for c in raw_deck:
        cid = c["id"]
        if cid not in max_up:
            continue
        up = max(0, min(int(c.get("upgrade", 0)), max_up[cid]))
        card = ExamCard(em, cid, up)
        if c.get("customizations"):
            expanded = []
            for x in c["customizations"]:
                norm_id = normalize_custom_id(x["id"], plan)
                cnt = max(1, int(x.get("count", 1)))
                if cnt > 1 and em.customize(norm_id, cnt) is None and em.customize(norm_id, 1) is not None:
                    expanded.extend({"id": norm_id, "count": 1} for _ in range(cnt))
                else:
                    expanded.append({"id": norm_id, "count": cnt})
            card.custom_override = expanded
        deck.append(card)
    return deck


def _resolve_permils(lo: dict, sec: Section | None = None, m: Master | None = None) -> list[int]:
    if lo.get("permils") is not None:
        return [int(x) for x in lo["permils"]]
    if lo.get("bonus_pct") is not None:
        extra = lo.get("extra_permil", (0, 0, 0))
        return [p + int(x) for p, x in zip(permils_from_pct(lo["bonus_pct"]), extra, strict=True)]
    if sec is None:
        sec = section(int(lo.get("section", 1)), int(lo.get("plan", 1)), m)
    return bonus_permils(sec, lo["params"], lo.get("extra_permil", (0, 0, 0)), m)


def new_exam(lo: dict, number: int, seed: int, m: Master | None = None):
    """在 Python 版考试引擎上开第 number セクション的试验（要 Rust 版用 gakumas_exam.native.to_native(ex)）。

    lo：{"plan": 1, "params": [Vo, Da, Vi]（原始参数值）或 "bonus_pct": [Vo%, Da%, Vi%]（局内直接显示的百分比）或 "permils": [..],
         "extra_permil": [..]（可选）, "stamina": n, "max_stamina": n（可选）,
         "deck": [{"id", "upgrade", "customizations": [{"id", "count"}]（可选，含 TOPS 专用定制）}],
         "items": [P 道具 id]（不含本节的试验专用道具，这里自动加）, "drinks": [饮料 id]（可选）,
         "start_enchants": [开考附魔 id]（可选，突破ボーナス给的常驻效果）, "turn_types": [..]（可选，画面读到的）}
    """
    import hiro.sim  # noqa: F401  引擎路径 + 主数据目录

    from gakumas_exam.master import E  # pyright: ignore[reportMissingImports]
    from gakumas_exam.master import load as load_master  # pyright: ignore[reportMissingImports]
    from gakumas_exam.setup import new_exam as engine_new_exam  # pyright: ignore[reportMissingImports]

    plan = int(lo.get("plan", 1))
    sec = section(number, plan, m)
    permils = _resolve_permils(lo, sec, m)
    em = load_master()
    deck = _build_deck(em, lo["deck"], plan)
    items = list(lo.get("items") or ()) + [i for i in sec.exam_items if i not in (lo.get("items") or ())]
    return engine_new_exam(
        None,
        em,
        seed,
        deck=deck,
        items=items,
        drinks=list(lo.get("drinks") or ()),
        start_enchants=list(lo.get("start_enchants") or ()),
        turn_types=list(lo.get("turn_types") or turn_types(permils, sec.turns)),
        stamina=int(lo["stamina"]),
        max_stamina=lo.get("max_stamina"),
        setting_id=sec.setting_id,
        plan_type=E("ProducePlanType")[f"Plan{plan}"],
        exam_type=1,
        bonus_permil={1: permils[0], 2: permils[1], 3: permils[2]},
        gimmicks=[sec.gimmick_group] if sec.gimmick_group else None,
    )


def new_lesson(lo: dict, seed: int, m: Master | None = None):
    """在 Python 版考试引擎上开 TOPS 的レッスン（exam_type=0，全回合固定同一属性，缺省 Vo=1、12 回合）。"""
    import hiro.sim  # noqa: F401

    from gakumas_exam.master import E  # pyright: ignore[reportMissingImports]
    from gakumas_exam.master import load as load_master  # pyright: ignore[reportMissingImports]
    from gakumas_exam.setup import new_exam as engine_new_exam  # pyright: ignore[reportMissingImports]

    m = m or master()
    plan = int(lo.get("plan", 1))
    turns = int(lo.get("turns", 12))
    attr = int(lo.get("attr", 1))
    permils = _resolve_permils(lo, None, m)
    em = load_master()
    deck = _build_deck(em, lo["deck"], plan)
    return engine_new_exam(
        None,
        em,
        seed,
        deck=deck,
        items=list(lo.get("items") or ()),
        drinks=list(lo.get("drinks") or ()),
        start_enchants=list(lo.get("start_enchants") or ()),
        turn_types=list(lo.get("turn_types") or [attr] * turns),
        stamina=int(lo["stamina"]),
        max_stamina=lo.get("max_stamina"),
        setting_id=m.setting(plan)["examSettingID"],
        plan_type=E("ProducePlanType")[f"Plan{plan}"],
        exam_type=0,
        bonus_permil={1: permils[0], 2: permils[1], 3: permils[2]},
    )
