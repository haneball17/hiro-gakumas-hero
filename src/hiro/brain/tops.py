"""TOPS（Refine）的整局状态、奖励选择与商店决策。

开局按画面记录编成和体力。接管时只保存已观察到的信息。
卡牌优先级沿用 Sense 实机研究，其他路线尚未进行实机验证。
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# ---- 核心卡牌主数据 ID 映射（按卡名去「+」后的基础名）
CARD_NAME_TO_ID: dict[str, str] = {
    "あなたがくれた夢": "p_card-01-ido-3_215",
    "わたしだけの思い出": "p_card-01-ido-3_202",
    "正確無比な看板づくり": "p_card-01-ido-3_080",
    "ほぐれるひととき": "p_card-01-sup-3_157",
    "勝たしてもらうで！": "p_card-01-sup-3_254",
    "勝利をつかめ！": "p_card-00-sup-3_158",
    "なりきりデビル": "p_card-01-sup-3_253",
    "心のアルバム": "p_card-00-sup-3_026",
    "練習再開！": "p_card-01-sup-3_109",
    "ティーパーティ": "p_card-00-sup-3_027",
    "アドリブ": "p_card-01-act-2_030",
    "国民的アイドル": "p_card-01-men-3_006",
    "仕切り直し": "p_card-00-men-3_005",
    "アイドル宣言": "p_card-00-men-2_012",
    "演出計画": "p_card-01-men-2_034",
    "魅惑のパフォーマンス": "p_card-01-act-3_010",
    "破竹の勢い": "p_card-01-act-2_061",
    "初めてのたのしみ": "p_card-01-ido-1_063",
    "スリリング": "p_card-01-men-2_098",
    "一発勝負": "p_card-01-men-2_099",
    "アイドル魂": "p_card-00-men-3_003",
    "始まりの合図": "p_card-01-men-2_036",
    "楽観的": "p_card-01-men-1_025",
    "ひと呼吸": "p_card-01-men-1_034",
    "軽い足取り": "p_card-01-act-1_002",
    "覚醒": "p_card-01-act-3_032",
    "飛躍": "p_card-01-act-2_033",
    "エキサイト": "p_card-01-act-1_036",
    "元気な挨拶": "p_card-02-act-1_004",
    "存在感": "p_card-01-men-2_037",
    "スタンドプレー": "p_card-01-act-2_032",
    "シュプレヒコール": "p_card-01-act-2_001",
    "情熱ターン": "p_card-01-act-2_031",
    "静かな意志": "p_card-01-men-2_035",
    "紅葉ランニング": "p_card-00-sup-3_093",
    "魅惑の視線": "p_card-01-men-3_036",
    "願いの力": "p_card-01-men-2_038",
    "光のステージ": "p_card-00-sup-3_046",
    "ハイタッチ": "p_card-01-act-1_020",
    "洗練度α": "p_card-01-ref-2_123",
    "応用力α": "p_card-01-ref-1_098",
    "判断力α": "p_card-01-ref-1_097",
    "表現力α": "p_card-01-ref-1_096",
    "完成度α": "p_card-01-ref-2_121",
    "習熟度α": "p_card-01-ref-2_122",
    "主体性α": "p_card-01-ref-3_256",
    "柔軟性α": "p_card-01-ref-3_257",
    "積極性α": "p_card-01-ref-3_258",
    "適応力α": "p_card-01-ref-1_099",
    "夏夜に咲く思い出": "p_card-00-sup-3_152",
    "天賦の才": "p_card-01-men-3_034",
    "天真爛漫": "p_card-01-men-3_035",
    "準備運動": "p_card-01-act-1_022",
    "勢い任せ": "p_card-01-act-1_023",
    "成就": "p_card-01-act-3_029",
    "ペース配分": "p_card-01-act-1_074",
    "深呼吸": "p_card-01-men-1_008",
}

PITEM_NAME_TO_ID: dict[str, str] = {
    "すべてを賭けた輝き": "pitem_01-3-313-0",
    "すべてを賭けた輝き+": "pitem_01-3-313-1",
    "とろけた時間": "pitem_00-3-059-0",
    "オーバーパワーボール": "pitem_01-3-056-0",
    "天川ラーメン巡り": "pitem_00-3-010-0",
    "スカウト遮り帽": "pitem_00-3-014-0",
    "包まれるやさしさ": "pitem_01-3-136-0",
    "想定外のチケット": "pitem_01-3-322-0",
    "仲直りのきっかけ": "pitem_00-3-026-0",
    "夢にあふれた大荷物": "pitem_00-3-027-0",
    "悔しさの象徴": "pitem_00-3-012-0",
    "得体のしれないモノ": "pitem_00-3-009-0",
    "夢へのスタートライン": "pitem_01-3-123-0",
    "めちゃかわプリ": "pitem_00-3-264-0",
    "ミニホワイトボード": "pitem_01-1-099-refine",
    "プロデュース専門書（紫）": "pitem_01-3-363-refine",
    "ガラスペン（紫）": "pitem_01-3-364-refine",
    "龍の置物（紫）": "pitem_01-3-365-refine",
    "絵馬（紫）": "pitem_01-2-141-refine",
    "月替りカレンダー（紫）": "pitem_01-2-142-refine",
    "TOPS辞典（紫）": "pitem_01-2-143-refine",
    "TOPS用ファイル（紫）": "pitem_01-1-070-refine",
    "TOPS公式テキスト（紫）": "pitem_01-1-071-refine",
    "お守り（紫）": "pitem_01-1-072-refine",
    "プロデュース専門書": "pitem_01-3-387-refine",
    "ガラスペン": "pitem_01-3-388-refine",
    "龍の置物": "pitem_01-3-389-refine",
    "はつみ合格祈願": "pitem_01-3-390-refine",
    "たこの置物": "pitem_01-3-391-refine",
    "たぬきの置物": "pitem_01-3-392-refine",
    "TOPS計画表": "pitem_01-2-170-refine",
    "TOPS調査レポ": "pitem_01-2-169-refine",
    "レッスンの記録": "pitem_01-2-168-refine",
    "TOPS辞典": "pitem_01-2-167-refine",
    "月替りカレンダー": "pitem_01-2-166-refine",
    "絵馬": "pitem_01-2-165-refine",
    "TOPS用ファイル": "pitem_01-1-094-refine",
    "TOPS公式テキスト": "pitem_01-1-095-refine",
    "お守り": "pitem_01-1-096-refine",
    "スケジュール帳": "pitem_01-1-097-refine",
    "TOPSの冊子": "pitem_01-1-098-refine",
}

# RefinePark 突破定制 → ProduceCardCustomize 真实主数据 ID（经 ProduceCardCustomize 表逐项核对！）
PARK_TO_CUSTOM_ID: dict[str, str] = {
    "017": "p_card_custom-refine_plan1-021",  # 元気+12
    "018": "p_card_custom-refine_plan1-022",  # パラメータ+15（集中効果を3倍適用）
    "019": "p_card_custom-refine_plan1-023",  # 集中値増加+6
    "020": "p_card_custom-refine_plan1-024",  # パラメータ値増加+60
    "021": "p_card_custom-refine_plan1-025",  # レッスン中1回 + 除外適応力α回山札
    "022": "p_card_custom-refine_plan1-026",  # レッスン中1回 + 次ターン引く
    "023": "p_card_custom-refine_plan1-027",  # レッスン中1回 + 適応力α集中+3
    "024": "p_card_custom-refine_plan1-028",  # アイドル固有：使用数+1 + 1枚引く + レッスン中1回（禁打在夢+上！）
    "027": "p_card_custom-refine_plan1-031",  # サポート固有：使用数+1 + 2枚引く + レッスン中1回
    "068": "p_card_custom-refine_plan1-034",  # 表現力α套装
    "069": "p_card_custom-refine_plan1-035",  # 判断力α套装
    "070": "p_card_custom-refine_plan1-036",  # 応用力α套装
    "077": "p_card_custom-refine_plan1-043",  # 完成度α套装
    "078": "p_card_custom-refine_plan1-044",  # 習熟度α套装
    "079": "p_card_custom-refine_plan1-045",  # 洗練度α套装（好調+15）
}

# 会把卡改成「レッスン中1回（打出除外）」的定制：严禁打在『あなたがくれた夢+』上！
ADDS_EXILE_CUSTOMS = frozenset({"021", "022", "023", "024"})

JUNK_CARD_NAMES = (
    "勢い任せ",
    "アピールの基本",
    "ポーズの基本",
    "表現の基本",
    "ペース配分",
    "深呼吸",
    "ステップ",
    "ストレッチ",
    "成就",
    "準備運動",
    "軌道修正",
    "ファンサ",
    "情熱ターン",
    "成功への道筋",
    "前途洋々",
    "ファーストステップ",
    "意地",
    "立ち位置チェック",
    "アピール",
    "ポーズ",
)

# 前 11 名 1 級 0/11 绝不携带的「打完不消失（非 レッスン中1回）」污染循环毒瘤卡（全牌组仅保留『あなたがくれた夢+』与『アドリブ+』可循环！）
NON_EXILE_POISON_NAMES = (
    "準備運動",
    "楽観的",
    "軽い足取り",
    "スタンドプレー",
    "覚醒",
    "存在感",
    "シュプレヒコール",
    "深呼吸",  # Run29 S4：用后入弃牌堆，单删模拟过线 51/64 → 60/64
)

# 一次性除外型（レッスン中1回）絶好調覆盖卡：回合数可累加，凑 2~3 张即可填满整场 12 回合絶好調！
ZEKKOCHO_CARD_NAMES = (
    "魅惑の視線",
    "演出計画",
    "魅惑のパフォーマンス",
    "エキサイト",
)

CORE_KEEP_NAMES = frozenset(
    {
        "あなたがくれた夢",
        "わたしだけの思い出",
        "正確無比な看板づくり",
        "ほぐれるひととき",
        "演出計画",
        "勝たしてもらうで！",
        "練習再開！",
        "ティーパーティ",
        "勝利をつかめ！",
        "なりきりデビル",
        "心のアルバム",
        "夏夜に咲く思い出",
        "主体性α",
        "柔軟性α",
        "積極性α",
        "洗練度α",
        "紅葉ランニング",
        "静かな意志",
        "魅惑の視線",
        "魅惑のパフォーマンス",
        "アイドル魂",
        "願いの力",
        "仕切り直し",
        "アドリブ",
        "国民的アイドル",
        "アイドル宣言",
        "スリリング",
        "一発勝負",
        "破竹の勢い",
        "元気な挨拶",
        "飛躍",
        "天賦の才",
        "天真爛漫",
    }
)


def _normalize_card_punctuation(name: str) -> str:
    # 奖励 OCR 和选卡网格可能分别返回半角及全角的感叹号、强化符号。
    return name.replace("!", "！").replace("＋", "+")


def split_card_name(raw_name: str) -> tuple[str, int]:
    """'願いの力+++' -> ('願いの力', 3)"""
    s = _normalize_card_punctuation(raw_name or "").replace(" ", "").replace("\u3000", "").strip()
    m = re.match(r"^(.*?)(\+*)$", s)
    if not m:
        return s, 0
    return m.group(1), len(m.group(2))


def resolve_card_id(name: str) -> tuple[str | None, int]:
    base, up = split_card_name(name)
    if not base:
        return None, 0
    if base in CARD_NAME_TO_ID:
        return CARD_NAME_TO_ID[base], up
    try:
        from hiro import master

        row = next(iter(master.rows("SELECT id FROM ProduceCard WHERE name = ? AND upgradeCount = 0", base)), None)
        if row:
            CARD_NAME_TO_ID[base] = str(row[0])
            return str(row[0]), up
    except Exception:  # noqa: BLE001
        pass
    return None, up


def resolve_swap_names(out_name: str, in_name: str) -> tuple[str, str]:
    """卡名内也可能有「と」。仅在分隔位置能由两个已知卡名唯一确定时重新拆分。"""
    if not out_name or not in_name or ("と" not in out_name and "と" not in in_name):
        return out_name, in_name
    line = out_name + "と" + in_name
    pairs = [
        (line[:i], line[i + 1 :])
        for i, ch in enumerate(line)
        if ch == "と" and resolve_card_id(line[:i])[0] and resolve_card_id(line[i + 1 :])[0]
    ]
    return pairs[0] if len(pairs) == 1 else (out_name, in_name)


# 12/17 S4 回放 f02→f03。回忆定制与 TOPS 付费定制分别计数。
STEP_MEMORY_ID = (
    "p_card_custom-040_040_070-g_effect-parameter_buff_turn_add-1"
    "-g_effect-parameter_buff_turn_add-2-g_effect-parameter_buff_turn_add-4"
)


LEAP_BUFF_ID = "p_card_custom-070-g_effect-effect_add-e_effect-exam_parameter_buff-02"
LEAP_GRAVE_ID = "p_card_custom-040-g_effect-play_move_position_type_change-grave"


def _leap_reward_effects(name: str, desc: str) -> list[str]:
    # Run29 S1 奖励原文与 S5 多次回手。只对完整两段描述推定解除次数限制。
    text = re.sub(r"\s+", "", desc or "").replace("＋", "+")
    if split_card_name(name) != ("飛躍", 2) or not re.search(r"(?<!絶)好調2ターン", text):
        return []
    ids = [LEAP_BUFF_ID]
    if (
        "パラメータ+13" in text
        and "集中が6以上の場合、パラメータ+15" in text
        and "レッスン" not in text
        and "1回" not in text
        and "１回" not in text
    ):
        ids.append(LEAP_GRAVE_ID)
    return ids


def _duplicate_loop_leap(state: TopsRunState, name: str, desc: str) -> bool:
    return LEAP_GRAVE_ID in _leap_reward_effects(name, desc) and any(
        c.get("id") == "p_card-01-act-2_033" and LEAP_GRAVE_ID in (c.get("reward_memory_ids") or []) for c in state.deck
    )


def seven_turn_step(name: str, desc: str) -> bool:
    text = re.sub(r"\s+", "", desc or "")
    return split_card_name(name) == ("軽い足取り", 3) and re.search(r"(?<!絶)好調[7７]ターン", text) is not None


def has_single_memory_leap(state: TopsRunState | None) -> bool:
    if state is None:
        return False
    leaps = [c for c in state.deck if c.get("id") == "p_card-01-act-2_033"]
    return (
        len(leaps) == 1
        and leaps[0].get("upgrade") == 2
        and {LEAP_BUFF_ID, LEAP_GRAVE_ID}.issubset(leaps[0].get("reward_memory_ids") or [])
    )


def has_memory_step(state: TopsRunState | None) -> bool:
    return state is not None and any(
        c.get("name") == "軽い足取り" and c.get("memory_custom_id") == STEP_MEMORY_ID for c in state.deck
    )


def has_core_recyclable_scorer(state: TopsRunState | None) -> bool:
    """是否已拥有核心可循环终局打分载体：『アドリブ』，或已贴上突破 018（custom-022 集中3倍打分）的『あなたがくれた夢』。"""
    if state is None:
        return False
    if state.has_card("アドリブ") or has_memory_step(state):
        return True
    for c in state.deck:
        base, _ = split_card_name(str(c.get("name") or ""))
        if (base == "あなたがくれた夢" or c.get("id") == "p_card-01-ido-3_215") and (
            any(str(x.get("id", "")).endswith("-022") for x in (c.get("customizations") or []))
        ):
            return True
    return False


def is_protected_fallback_scorer(base_name: str, state: TopsRunState | None) -> bool:
    """没有主分卡时，保留一张可循环的保底输出。"""
    if split_card_name(base_name)[0] == "軽い足取り" and has_memory_step(state):
        return True
    if state is None or has_core_recyclable_scorer(state):
        return False
    base = split_card_name(base_name)[0]
    # Run30 S3：回忆飞跃++能循环，保留它即可放开准备运动。仅加好调的版本仍会除外。
    if (
        state.section >= 3
        and any(
            c.get("id") == "p_card-01-act-2_033"
            and c.get("upgrade") == 2
            and {LEAP_BUFF_ID, LEAP_GRAVE_ID}.issubset(c.get("reward_memory_ids") or [])
            for c in state.deck
        )
    ) and (base in ("飛躍", "準備運動")):
        return base == "飛躍"
    if base not in ("軽い足取り", "準備運動"):
        return False
    k_cnt = sum(1 for dc in state.deck if split_card_name(str(dc.get("name") or ""))[0] == "軽い足取り")
    j_cnt = sum(1 for dc in state.deck if split_card_name(str(dc.get("name") or ""))[0] == "準備運動")
    if base == "軽い足取り":
        return k_cnt <= 1
    return k_cnt == 0 and j_cnt <= 1


@dataclass
class TopsRunState:
    run_no: int = 0
    section: int = 1
    bonus_pct: list[float] = field(default_factory=lambda: [0.0, 0.0, 0.0])
    hp: int = 0
    max_hp: int = 0
    p_points: int = 0
    tickets: int = 0
    deck: list[dict[str, Any]] = field(default_factory=list)
    items: list[str] = field(default_factory=list)
    item_names: list[str] = field(default_factory=list)
    drinks: list[str] = field(default_factory=list)
    start_enchants: list[str] = field(default_factory=list)
    breakthroughs: list[str] = field(default_factory=list)
    lesson_retry_left: int = 1
    exam_retry_left: int = 1
    in_lesson_phase: bool = True
    pending_free_custom: str | None = None
    section_log: dict[str, Any] = field(default_factory=dict)
    idol_id: str = ""
    formation_no: int | None = None
    plan: int = 1
    settled: bool = False
    screen_only: bool = False
    lesson_attr: str = "Vo"

    def apply_lesson_result(self, *, cleared: bool, perfect: bool) -> None:
        """按本次课程结束时的加成更新进考倍率。突破奖励从下一节起生效三次。"""
        if not self.in_lesson_phase:
            return
        self.in_lesson_phase = False
        self.bonus_pct[("Vo", "Da", "Vi").index(self.lesson_attr)] += 100.0 if perfect else (50.0 if cleared else 0.0)
        recent = range(max(1, self.section - 3), self.section)
        for code, delta in (("013", (125, 0, 0)), ("016", (50, 50, 50))):
            if any(entry.startswith(f"S{section}:{code}(") for section in recent for entry in self.breakthroughs):
                for i, value in enumerate(delta):
                    self.bonus_pct[i] += value

    def sync_header(self, fields: dict[str, Any]) -> None:
        if fields.get("section"):
            self.section = int(fields["section"])
        if fields.get("hp") is not None:
            self.hp = int(fields["hp"])
        if fields.get("max_hp") is not None:
            self.max_hp = int(fields["max_hp"])
        if fields.get("p_points") is not None:
            self.p_points = int(fields["p_points"])
        if fields.get("tickets") is not None:
            self.tickets = int(fields["tickets"])
        if fields.get("bonus_pct"):
            self.bonus_pct = [float(x) for x in fields["bonus_pct"][:3]]

    def add_item_by_name(self, name: str) -> None:
        clean = name.strip().replace("(", "（").replace(")", "）")
        if not clean:
            return
        if clean not in self.item_names:
            self.item_names.append(clean)
        pid = PITEM_NAME_TO_ID.get(clean)
        if not pid:
            try:
                from hiro import master

                row = next(iter(master.rows("SELECT id FROM ProduceItem WHERE name = ?", clean)), None)
                if row:
                    pid = str(row[0])
                    PITEM_NAME_TO_ID[clean] = pid
            except Exception:  # noqa: BLE001
                pass
        if pid and pid not in self.items:
            self.items.append(pid)

    def add_reward_by_name(self, name: str, desc: str = "") -> None:
        """按主数据表自动区分道中奖励中的 P 道具、P 饮料与技能卡并写入账本。"""
        clean = (name or "").strip().replace("(", "（").replace(")", "）")
        if not clean or "再抽選チケット" in clean or "Pポイント" in clean:
            return
        if clean in PITEM_NAME_TO_ID or "（紫）" in clean:
            self.add_item_by_name(clean)
            return
        try:
            from hiro import master

            raw_name = (name or "").strip()
            for q in (clean, raw_name):
                row_it = next(iter(master.rows("SELECT id FROM ProduceItem WHERE name = ?", q)), None)
                if row_it:
                    PITEM_NAME_TO_ID[clean] = str(row_it[0])
                    self.add_item_by_name(clean)
                    return
            for q in (clean, raw_name):
                row_dr = next(iter(master.rows("SELECT id FROM ProduceDrink WHERE name = ?", q)), None)
                if row_dr:
                    if len(self.drinks) < 3:
                        self.drinks.append(str(row_dr[0]))
                    return
        except Exception:  # noqa: BLE001
            pass
        before = len(self.deck)
        self.add_card_by_name(clean, desc=desc)
        effects = _leap_reward_effects(clean, desc)
        if effects and len(self.deck) > before:
            self.deck[-1]["reward_memory_ids"] = effects

    def add_card_by_name(
        self, name: str, customizations: list[dict[str, Any]] | None = None, *, desc: str = ""
    ) -> None:
        cid, up = resolve_card_id(name)
        if not cid:
            return
        base, _ = split_card_name(name)
        self.deck.append(
            {
                "id": cid,
                "name": base,
                "upgrade": up,
                "customizations": list(customizations or []),
            }
        )

        if seven_turn_step(name, desc):
            self.deck[-1]["memory_custom_id"] = STEP_MEMORY_ID

    def remove_card_by_name(self, name: str) -> bool:
        base, _ = split_card_name(name)
        cid, _ = resolve_card_id(name)
        for i, c in enumerate(self.deck):
            if (cid and c.get("id") == cid) or c.get("name") == base:
                self.deck.pop(i)
                return True
        return False

    def add_custom_to_card(self, card_id_or_name: str, custom_id: str) -> None:
        base, _ = split_card_name(card_id_or_name)
        matches = [c for c in self.deck if c.get("id") == card_id_or_name or c.get("name") == base]
        if not matches:
            return
        # 多张同名卡（如 2 张 軽い足取り++）时，优先给尚未挂该定制的已强化卡追加
        target = next(
            (
                c
                for c in matches
                if int(c.get("upgrade", 0)) > 0
                and not any(x.get("id") == custom_id for x in (c.get("customizations") or []))
            ),
            next(
                (c for c in matches if not any(x.get("id") == custom_id for x in (c.get("customizations") or []))),
                matches[0],
            ),
        )
        custs = target.setdefault("customizations", [])
        hit = next((x for x in custs if x["id"] == custom_id), None)
        if hit:
            hit["count"] = int(hit.get("count", 1)) + 1
        else:
            custs.append({"id": custom_id, "count": 1})

    def has_item(self, name_or_id: str) -> bool:
        return name_or_id in self.items or name_or_id in self.item_names

    def has_card(self, name_or_id: str) -> bool:
        base, _ = split_card_name(name_or_id)
        return any(c.get("id") == name_or_id or c.get("name") == base for c in self.deck)

    def to_loadout(
        self,
        *,
        is_lesson: bool = False,
        attr: int = 1,
        turns: int = 12,
        drinks: list[str] | None = None,
    ) -> dict[str, Any]:
        return {
            "plan": self.plan,
            "section": self.section,
            # 实机核验：TOPS レッスン不吃試験スコアボーナス（577% 等仅作用于試験），レッスン恒按基础 100%（1000‰）计分！
            "bonus_pct": [100.0, 100.0, 100.0] if is_lesson else list(self.bonus_pct),
            "stamina": max(1, self.hp),
            "max_stamina": max(1, self.max_hp),
            "deck": [
                {
                    "id": c["id"],
                    "upgrade": int(c.get("upgrade", 0)),
                    "customizations": list(c.get("customizations") or [])
                    + ([{"id": STEP_MEMORY_ID, "count": 3}] if c.get("memory_custom_id") == STEP_MEMORY_ID else [])
                    + [
                        {"id": cid, "count": 1}
                        for cid in c.get("reward_memory_ids", [])
                        if cid in (LEAP_BUFF_ID, LEAP_GRAVE_ID)
                        and c["id"] == "p_card-01-act-2_033"
                        and not any(a.get("id") == cid for a in c.get("customizations") or [])
                    ],
                }
                for c in self.deck
                if c.get("id")
            ],
            # ミニホワイトボード（pitem_01-1-099-refine）仅在开场 T1 出牌前触发一次，实机由 TopsDeciders._card_move 处理完毕；
            # 引擎建局时滤除以防 _rebuild_rx().advance() 默认自动把开场手牌（夢+/思い出+/静かな意志+）全弃入捨札失真！
            "items": [it for it in self.items if it != "pitem_01-1-099-refine"],
            "drinks": [] if is_lesson else list(drinks if drinks is not None else self.drinks),
            "start_enchants": list(self.start_enchants),
            "attr": attr,
            "turns": int(turns),
        }

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.__dict__, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)

    @classmethod
    def load(cls, path: Path) -> TopsRunState:
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})


# ================================================================
# 1. 突破ボーナス（RefinePark）识别、评分与再抽選策略
# ================================================================
def parse_breakthrough(text: str) -> dict[str, Any]:
    """将突破ボーナス面板 OCR 文本解析成结构化条目 {code, label, free_custom, quota, add_item, add_card, ...}。"""
    try:
        from hiro.vision.textnorm import CHAR_VARIANTS

        norm_text = (text or "").translate(CHAR_VARIANTS)
    except Exception:  # noqa: BLE001
        norm_text = text or ""
    s = (
        norm_text.replace("值", "値")
        .replace("增", "増")
        .replace("效", "効")
        .replace("氣", "気")
        .replace("パラメー夕", "パラメータ")
        .replace(" ", "")
        .replace("\u3000", "")
    )
    # 三神器（紫）
    if "ガラスペン(紫)" in s or "ガラスペン（紫）" in s or ("ガラスペン" in s and "適応力" in s):
        return {"code": "063", "label": "ガラスペン（紫）", "add_item": "ガラスペン（紫）"}
    if "龍の置物(紫)" in s or "龍の置物（紫）" in s or ("龍の置物" in s and "手札に移動" in s):
        return {"code": "064", "label": "龍の置物（紫）", "add_item": "龍の置物（紫）"}
    if "プロデュース専門書(紫)" in s or "プロデュース専門書（紫）" in s or ("専門書" in s and "適応力" in s):
        return {"code": "062", "label": "プロデュース専門書（紫）", "add_item": "プロデュース専門書（紫）"}

    # α 套装（删 1 张 + 得 2 张强化定制 α）
    if "洗練度" in s and "削除" in s:
        return {"code": "079", "label": "洗練度α套装(好調+15)", "alpha_pack": "洗練度α", "custom": "079"}
    if "応用力" in s and "削除" in s:
        return {"code": "070", "label": "応用力α套装(好調+10集中+5)", "alpha_pack": "応用力α", "custom": "070"}
    if "完成度" in s and "削除" in s:
        return {"code": "077", "label": "完成度α套装", "alpha_pack": "完成度α", "custom": "077"}
    if "表現力" in s and "削除" in s:
        return {"code": "068", "label": "表現力α套装", "alpha_pack": "表現力α", "custom": "068"}
    if "判断力" in s and "削除" in s:
        return {"code": "069", "label": "判断力α套装", "alpha_pack": "判断力α", "custom": "069"}
    if "習熟度" in s and "削除" in s:
        return {"code": "078", "label": "習熟度α套装", "alpha_pack": "習熟度α", "custom": "078"}

    # SSR α 单卡
    if "主体性" in s and "獲得" in s:
        return {"code": "037", "label": "主体性αを獲得", "add_card": "主体性α"}
    if "柔軟性" in s and "獲得" in s:
        return {"code": "038", "label": "柔軟性αを獲得", "add_card": "柔軟性α"}
    if "積極性" in s and "獲得" in s:
        return {"code": "039", "label": "積極性αを獲得", "add_card": "積極性α"}

    # 免费多卡定制
    if "サポートカード固有" in s and "使用数追加" in s:
        return {"code": "027", "label": "サポート固有最多2张(使用数+1&2抽)", "free_custom": "027", "quota": 2}
    if "アイドル固有" in s and "使用数追加" in s:
        return {"code": "024", "label": "アイドル固有最多2张(使用数+1&1抽)", "free_custom": "024", "quota": 2}
    if "3倍" in s and ("集中効果" in s or "集中" in s or "適用" in s):
        return {"code": "018", "label": "3枚集中効果3倍打分", "free_custom": "018", "quota": 3}
    if "適応力" in s and "集中値増加+3" in s:
        return {"code": "023", "label": "2枚適応力α集中+3", "free_custom": "023", "quota": 2}
    if "集中値増加+6" in s and "カスタマイズ" in s:
        return {"code": "019", "label": "3枚集中+6", "free_custom": "019", "quota": 3}
    if "次のターン、スキルカードを引く" in s and "カスタマイズ" in s:
        return {"code": "022", "label": "3枚次ターン1抽", "free_custom": "022", "quota": 3}
    if "除外にある適応力" in s and "カスタマイズ" in s:
        return {"code": "021", "label": "3枚除外適応力α回山札", "free_custom": "021", "quota": 3}
    if "元気+12" in s and "カスタマイズ" in s:
        return {"code": "017", "label": "3枚元気+12", "free_custom": "017", "quota": 3}
    if "パラメータ値増加+60" in s:
        return {"code": "020", "label": "3枚パラメータ+60", "free_custom": "020", "quota": 3}

    # 倍率与金色成长道具
    if "ボーカルスコア倍率+300%" in s:
        return {"code": "009", "label": "Vo倍率+300%", "bonus_delta": [300.0, 0.0, 0.0]}
    if "ボーカルスコア倍率+125%" in s and "ダンススコア倍率+125%" in s:
        return {"code": "012", "label": "全属性倍率+125%", "bonus_delta": [125.0, 125.0, 125.0]}
    if "ダンススコア倍率+300%" in s:
        return {"code": "010", "label": "Da倍率+300%", "bonus_delta": [0.0, 300.0, 0.0]}
    if "ビジュアルスコア倍率+300%" in s:
        return {"code": "011", "label": "Vi倍率+300%", "bonus_delta": [0.0, 0.0, 300.0]}
    if "龍の置物を獲得" in s or ("龍の置物" in s and "125%" in s):
        return {"code": "013", "label": "龍の置物(課後Vo+125%×3)", "add_item": "龍の置物"}
    if "たぬきの置物" in s:
        return {"code": "016", "label": "たぬきの置物(課後全+50%×3)", "add_item": "たぬきの置物"}
    if "ガラスペンを獲得" in s or ("ガラスペン" in s and "125" in s):
        return {"code": "003", "label": "ガラスペン(課後+125P×3)", "add_item": "ガラスペン"}
    if "プロデュース専門書を獲得" in s or ("専門書" in s and "ドリンク" in s):
        return {"code": "005", "label": "プロデュース専門書(SSR飲料×4)", "add_item": "プロデュース専門書"}
    if "はつみ合格祈願" in s:
        return {"code": "014", "label": "はつみ合格祈願(Da+125%×3)", "add_item": "はつみ合格祈願"}
    if "たこの置物" in s:
        return {"code": "015", "label": "たこの置物(Vi+125%×3)", "add_item": "たこの置物"}

    # 强化 / 删卡 / P点 / 体力 / 综合包
    if "すべて強化" in s or "すベて強化" in s:
        return {"code": "004", "label": "全スキルカード強化", "upgrade_all": True}
    if "2枚まで選択して削除" in s:
        return {"code": "006", "label": "2枚まで削除", "delete_cards": 2}
    if "Pポイント+300" in s:
        return {"code": "002", "label": "Pポイント+300", "p_delta": 300}
    if "最大体力の100%分回復" in s or "最大体力上昇+20" in s:
        return {"code": "001", "label": "全回復+最大体力+20", "max_hp_delta": 20}
    if "ボーカルスコア倍率+25%" in s and "Pポイント+50" in s:
        return {"code": "008", "label": "小総合パック(+25%倍率/+50P/+5上限)", "small_pack": True}
    if "コピー" in s:
        return {"code": "007", "label": "スキルカードコピー", "copy_card": True}
    return {"code": "unknown", "label": s[:72] or "unknown"}


def score_breakthrough(info: dict[str, Any], state: TopsRunState) -> float:
    """按当前节数与已持有神器给突破ボーナス打分（严格对齐广榜前 11 名 1 級实战优先级）。"""
    code = info.get("code", "unknown")
    sec = state.section
    rem_lessons = max(0, 10 - sec)

    core_engine_codes = ("062", "018", "064", "063", "079")
    has_core_engine_bt = any(any(f":{ec}(" in b for ec in core_engine_codes) for b in state.breakthroughs)
    has_mult_bt = any(any(f":{mc}(" in b for mc in ("009", "013", "012", "016")) for b in state.breakthroughs)
    need_core_engine = 2 <= sec <= 6 and has_mult_bt and not has_core_engine_bt

    if code == "062":  # プロデュース専門書（紫）：前 6 名 6/6 全员必拿！配合全卡 001 生成手牌 α + 使用数+1 ×4T
        return 50.0 if state.has_item("プロデュース専門書（紫）") else 1160.0
    if (
        code == "018"
    ):  # 3枚 集中3倍打分（不加除外！第一优先贴『あなたがくれた夢+』变身回血+1.5x集中+3倍集中打分永动核弹，T0 1145 分！）
        return 1145.0
    if code == "064":  # 龍の置物（紫）：每 5 次 α 捞『あなたがくれた夢+』回手连打 1.5x 集中
        return 50.0 if state.has_item("龍の置物（紫）") else 1100.0
    if code == "013":  # 龍の置物（金，課後 Vo+125%×3 = +375%，前 6 名 6/6 全员必拿，早拿吃满！）
        if state.has_item("龍の置物"):
            return 50.0
        if need_core_engine:
            return 845.0  # 已拿过倍率突破且尚缺五大核心引擎突破(062/018/064/063/079)时，券足(<900)先重抽搜核心引擎，没刷到仍可保底收下！
        return 1080.0 if rem_lessons >= 3 else (680.0 if rem_lessons == 2 else 300.0)
    if code == "063":  # ガラスペン（紫）：每张適応力α集中+5（Run20 S6 补丁后消融实证 4.57×，绝对必拿！）
        return 50.0 if state.has_item("ガラスペン（紫）") else 1135.0
    if code == "079":  # 洗練度α套装（好調+15=18T & 删废卡/成就+；Run 23 S10 消融实证仅删成就+即让中位分 2.24×！）
        has_079 = any(":079(" in b for b in state.breakthroughs) or any(
            c.get("name") == "洗練度α" and bool(c.get("customizations")) for c in state.deck
        )
        if has_079 and not need_core_engine:
            return 260.0
        has_seiju = state.has_card("成就")
        return 1030.0 if sec <= 5 else (1050.0 if has_seiju else 820.0)
    if code == "027":  # サポート固有 2枚 使用数+1 & 2枚引く
        return 885.0 if need_core_engine else 980.0
    if (
        code == "024"
    ):  # アイドル固有 2枚 使用数+1 & 1枚引く（只贴『わたしだけの思い出』/『正確無比な看板づくり』，严禁贴夢+！）
        has_second_idol = state.has_card("わたしだけの思い出") or state.has_card("正確無比な看板づくり")
        if not has_second_idol:
            return 180.0
        if need_core_engine:
            return 875.0
        # 四神器（062/018/063/064）齐备后，思い出+[024] 在 Run 23 S10 消融中贡献最高 2.7× 倍增（+54%～+115%）！
        exodia_ready = (
            any(":018(" in b for b in state.breakthroughs)
            and state.has_item("プロデュース専門書（紫）")
            and state.has_item("ガラスペン（紫）")
            and state.has_item("龍の置物（紫）")
        )
        already_024 = any(":024(" in b for b in state.breakthroughs)
        return 1090.0 if (exodia_ready and not already_024) else 940.0
    if (
        code == "009"
    ):  # Vo +300%（高分倍率保底 950/930，但低于五大引擎 1030~1160，以便券足时无风险重抽最低分废槽搜 062/018/064！）
        if need_core_engine:
            return 840.0
        return 950.0 if (sec <= 3 or state.bonus_pct[0] < 920.0) else 930.0
    if code == "004":  # 全卡强化
        unup = sum(1 for c in state.deck if int(c.get("upgrade", 0)) == 0)
        return 860.0 if unup >= 5 else (640.0 if unup >= 3 else 350.0)
    if code == "023":  # 2枚 適応力α集中+3
        return 830.0
    if code == "012":  # 全属性 +125%
        return 800.0
    if code == "070":  # 応用力α套装
        return 770.0 if sec <= 5 else 600.0
    if code == "016":  # たぬきの置物（全属性+50%×3）
        return 50.0 if state.has_item("たぬきの置物") else (760.0 if rem_lessons >= 3 else 320.0)
    if code == "019":  # 3枚 集中+6
        return 710.0
    if code == "068":  # 表現力α套装
        return 690.0
    if code == "077":  # 完成度α套装
        return 680.0
    if code == "022":  # 3枚 次ターン引く
        return 640.0
    if code == "037":  # 主体性α：前 5 名 4 人不带，占突破位且永久给 α +3 耗血，不主动搜，仅无核心且不重抽时备选
        return 120.0 if state.has_card("主体性α") else 620.0
    if code == "005":  # プロデュース専門書（SSRドリンク×4）
        return 620.0 if rem_lessons >= 2 else 280.0
    if code == "003":  # ガラスペン（+125P×3）
        return 600.0 if rem_lessons >= 3 else 250.0
    if code == "006":  # 删 2 张废卡/不消失毒瘤卡
        junks = sum(
            1 for c in state.deck if c.get("name") in JUNK_CARD_NAMES or c.get("name") in NON_EXILE_POISON_NAMES
        )
        return 630.0 if junks >= 2 else 340.0
    if code == "002":  # +300P
        return 560.0
    if code == "038":  # 柔軟性α（前 11 名 0/11）
        return 120.0 if state.has_card("柔軟性α") else 550.0
    if code == "039":  # 積極性α（前 11 名 0/11）
        return 120.0 if state.has_card("積極性α") else 550.0
    if code == "008":  # 小综合包
        return 520.0
    if code == "001":  # 全回复+20体力上限
        return 510.0 if state.hp < 18 else 430.0
    if code in ("010", "011", "014", "015"):  # Da/Vi 倍率（广主 Vo，次要）
        return 380.0
    return 250.0


def should_reroll_breakthrough(
    scores: list[float],
    reroll_used_on_page: int,
    state: TopsRunState,
) -> int | None:
    """决定是否对突破ボーナス点再抽選，返回要重抽的槽位 index（0..2）或 None（直接收最高分）。
    关键机制：TOPS 突破每个槽位独立重抽（只洗最低分槽位 min_idx，绝不会丢掉当前 best_idx 保底）！"""
    if state.tickets <= 0 or not scores:
        return None
    best = max(scores)
    min_idx = min(range(len(scores)), key=lambda i: scores[i])
    min_sc = scores[min_idx]
    # 1) 已刷出 T0 四神器（062 専門書紫 1160 / 018 集中3倍 1145 / 063 ガラスペン紫 1135 / 064 龍紫 1100）：立刻收下！
    if best >= 1100.0:
        return None
    # 2) 已刷出准 T0（013 龍金 1080 / 079 洗練度α套装 1030）：
    #    因为 TOPS 重抽最低槽位 100% 零风险保留 best 保底，S4+ 券极多且尚缺 062/018/063/064 时继续洗废槽冲四神器！
    has_018 = any(":018(" in b for b in state.breakthroughs)
    has_062 = state.has_item("プロデュース専門書（紫）")
    has_063 = state.has_item("ガラスペン（紫）")
    has_064 = state.has_item("龍の置物（紫）")
    lack_exodia = not (has_018 and has_062 and has_063 and has_064)
    # Run28 S3 第二组已有 009、079、018。留住金龙，只重抽低分槽找紫笔等，至少留 12 券。
    if (
        state.section == 3
        and best == 1080.0
        and has_018
        and not has_063
        and all(any(f":{code}(" in b for b in state.breakthroughs) for code in ("009", "079"))
        and len(scores) == 3
        and min_sc < 900
        and state.tickets > 12
        and reroll_used_on_page < 3
    ):
        return min_idx
    # Run27 S5 留了16券却缺062和018。保留当前最优槽，优先争取在S6前补齐得分手段。
    # Run36：已有紫书、笔、龙时，给梦加018优于直接拿009。保留最高槽和8券。
    seek_dream = (
        has_062
        and has_063
        and has_064
        and state.has_card("あなたがくれた夢")
        and not any(
            str(a.get("id", "")).endswith("-022")
            for c in state.deck
            if c.get("id") == "p_card-01-ido-3_215"
            for a in c.get("customizations") or []
        )
    )
    if (
        state.section == 5
        and best >= 925
        and (not has_062 or seek_dream)
        and not has_018
        and len(scores) == 3
        and min_sc < best
        and state.tickets > 8
        and reroll_used_on_page < 8
    ):
        return min_idx
    if best >= 1030.0:
        if not (
            state.section >= 4 and lack_exodia and state.tickets >= 14 and reroll_used_on_page < 4 and min_sc < 900.0
        ):
            return None
        return min_idx
    # 3) 当前最好是 Tier-1 保底（925~1029，如 009 Vo+300% / 027 / 024）：
    #    因为重抽 min_idx 100% 零风险保留 best 保底，当券充裕且尚缺 018 / 062 / 063 / 064 时，积极用富余券洗最低分废槽冲四神器！
    if best >= 925.0:
        if lack_exodia and state.section >= 2 and min_sc < 900.0:
            t0_keep = 0 if state.section >= 8 else (4 if state.section >= 6 else 8)
            t0_cap = 8 if state.section >= 6 else 4
            if state.tickets > t0_keep and reroll_used_on_page < t0_cap:
                return min_idx
        return None
    # 4) 尚未刷出 >=925 保底：积极重抽最低分槽位
    max_rerolls = 10 if state.section >= 7 else (6 if state.tickets >= 10 else 3)
    min_keep_tickets = 0 if state.section >= 8 else (2 if state.section >= 5 else 4)
    if reroll_used_on_page >= max_rerolls or state.tickets <= min_keep_tickets:
        return None
    threshold = 900.0 if state.tickets >= 10 else 780.0
    if best >= threshold:
        return None
    return min_idx


def choose_free_customize_targets(
    cards: list[dict[str, Any]],
    custom_code: str,
    quota: int,
    state: TopsRunState | None = None,
) -> list[int]:
    """突破免费多卡定制选卡：返回最多 quota 个卡片 index。
    核心护栏：任何带 ADDS_EXILE_CUSTOMS（021/022/023/024）的定制绝不选『あなたがくれた夢』！"""
    adds_exile = custom_code in ADDS_EXILE_CUSTOMS
    scored: list[tuple[float, int]] = []
    for idx, c in enumerate(cards):
        if c.get("dimmed"):
            continue
        base, _ = split_card_name(c.get("name") or "")
        cid = c.get("card_id") or ""
        is_yume = base == "あなたがくれた夢" or cid == "p_card-01-ido-3_215"
        is_step = base == "軽い足取り" and has_memory_step(state)
        is_leap = (base == "飛躍" or cid == "p_card-01-act-2_033") and has_single_memory_leap(state)
        if (is_yume or is_step or is_leap or base == "アドリブ") and adds_exile:
            continue  # 铁律：绝不把『あなたがくれた夢+』改成レッスン中1回！
        if custom_code == "027":  # サポート固有：使用数+1 & 2枚引く
            if base in (
                "ほぐれるひととき",
                "勝たしてもらうで！",
                "紅葉ランニング",
                "夏夜に咲く思い出",
                "ティーパーティ",
                "勝利をつかめ！",
                "練習再開！",
            ):
                val = 120.0
            elif base in ("光のステージ", "なりきりデビル"):
                val = 95.0
            else:
                val = 50.0
        elif custom_code == "024":  # アイドル固有（夢+已在上方被 ADDS_EXILE_CUSTOMS 严格拦截）
            val = 130.0 if base in ("わたしだけの思い出", "正確無比な看板づくり") else 50.0
        elif (
            custom_code == "018"
        ):  # 集中3倍打分：模拟器验证必须贴在可循环卡（夢+/アドリブ+）与再演卡（思い出+）上（支持叠2~3层！）
            if is_yume:
                val = 150.0
            elif base == "アドリブ" or is_step or is_leap:
                val = 145.0
            elif base == "わたしだけの思い出":
                val = 135.0
            elif base in ("ハイタッチ", "光のステージ", "国民的アイドル", "一発勝負", "演出計画"):
                val = 100.0
            elif base not in JUNK_CARD_NAMES and base not in NON_EXILE_POISON_NAMES and base:
                val = 80.0
            else:
                val = 45.0
        else:  # 023 / 019 / 022 等：优先本来就是レッスン中1回且必打的核心支援/Buff卡
            if base in (
                "演出計画",
                "静かな意志",
                "紅葉ランニング",
                "魅惑の視線",
                "願いの力",
                "天真爛漫",
                "天賦の才",
                "夏夜に咲く思い出",
                "ほぐれるひととき",
            ):
                val = 105.0 if base == "演出計画" else 100.0
            elif base and base not in JUNK_CARD_NAMES and base not in NON_EXILE_POISON_NAMES:
                val = 70.0
            else:
                val = 30.0
        if custom_code != "018" and not c.get("customized"):
            val += 5.0
        scored.append((val, idx))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [idx for _, idx in scored[: max(1, quota)]]


# ================================================================
# 2. 報酬受取（开局あさり & レッスン報酬三选一）评分与再抽選
#    铁律：第一优先狂抓 P 道具（0 卡组膨胀）+ 严禁抓非『レッスン中1回』杂牌！
# ================================================================
REWARD_ITEM_SCORES: list[tuple[str, float]] = [
    # 紫 P 道具（道中最高价值，注意（紫）必须在同名金银道具之前以防子串抢匹配！）
    # Run 18 S6 24 种子消融实证：TOPS辞典(紫) 单件 +50% 中位 / +93% 上沿 / 过关率 21%→63%，絵馬(紫) 单件 +14% 中位 / 21%→33%！
    ("TOPS辞典（紫）", 780.0),  # 9/11：每4次α给好調6T！即使搭档『準備運動』(-110) 也稳压一切常规道具并避免无谓重抽！
    ("TOPS辞典(紫)", 780.0),
    ("絵馬（紫）", 620.0),  # 每3次α打2倍集中！24种子消融过关率 5/24→8/24
    ("絵馬(紫)", 620.0),
    ("月替りカレンダー（紫）", 620.0),  # 10/11：生成卡给好调2T（补丁后消融实证 1.48×！）
    ("月替りカレンダー(紫)", 620.0),
    ("TOPS公式テキスト（紫）", 380.0),  # 7/11
    ("TOPS公式テキスト(紫)", 380.0),
    ("TOPS用ファイル（紫）", 365.0),  # 6/11
    ("TOPS用ファイル(紫)", 365.0),
    ("お守り（紫）", 360.0),  # 3/11
    ("お守り(紫)", 360.0),
    # 前 11 名人手一套的核心金/银/支援 P 道具（全面高于普通技能卡，压倒性优先抓 P 道具！）
    ("包まれるやさしさ", 390.0),
    ("TOPS調査レポ", 375.0),  # 10/11：メンタル卡每10次 +1使用数
    ("ミニホワイトボード", 370.0),  # 10/11：开局弃3换3防鬼抽
    ("レッスンの記録", 360.0),  # 7/11：アクティブ卡每10次 +1使用数
    ("スケジュール帳", 355.0),  # 9/11：skip回合后下回合 +1使用数
    ("TOPS計画表", 345.0),  # 9/11：回合开始挑1张放牌顶
    ("想定外のチケット", 340.0),
    ("月替りカレンダー", 330.0),  # 8/11：开回合 +1使用数
    ("TOPS辞典", 320.0),  # 8/11：开回合抽2×3
    ("天川ラーメン巡り", 315.0),
    ("絵馬", 310.0),  # 8/11
    ("夢にあふれた大荷物", 305.0),
    ("仲直りのきっかけ", 300.0),
    ("悔しさの象徴", 295.0),
    ("得体のしれないモノ", 295.0),
    ("スカウト遮り帽", 290.0),
    ("お守り", 288.0),  # 8/11
    ("TOPS公式テキスト", 285.0),  # 7/11
    ("TOPSの冊子", 280.0),  # 6/11
    ("TOPS用ファイル", 275.0),
    # 顶级技能卡（仅保留『あなたがくれた夢+』与『アドリブ+』2张可循环卡，其余全为『レッスン中1回』！）
    ("アドリブ", 385.0),  # 尚缺循环打分卡时的抓位，已有梦卡022时见下方调整。
    ("演出計画", 325.0),  # T0 核心：絶好調4~6T + 永续Active每次固定元気+2（免掉適応力α耗血锁死≥80%血线！）
    ("ほぐれるひととき", 325.0),
    ("天真爛漫", 310.0),  # 7/11 永续回合末集中成长核心（++/+3 极强，レッスン中1回）
    ("紅葉ランニング", 295.0),
    ("国民的アイドル", 292.0),  # 11/11
    ("仕切り直し", 285.0),  # 11/11
    ("練習再開！", 285.0),  # 11/11
    ("アイドル宣言", 280.0),  # 11/11
    ("願いの力", 275.0),  # 11/11
    ("魅惑の視線", 272.0),  # 10/11
    ("勝たしてもらうで！", 268.0),
    ("わたしだけの思い出", 265.0),
    ("正確無比な看板づくり", 258.0),  # 7/11
    ("スリリング", 255.0),  # 9/11
    ("静かな意志", 252.0),  # 9/11
    ("ティーパーティ", 250.0),  # 8/11
    ("勝利をつかめ！", 248.0),
    ("一発勝負", 242.0),  # 8/11
    ("洗練度α", 238.0),  # 9/11
    ("飛躍", 236.0),  # レッスン中1回 集中爆发
    ("元気な挨拶", 234.0),  # 7/11 レッスン中1回 高持有率收尾刀
    ("なりきりデビル", 230.0),  # 5/11
    ("魅惑のパフォーマンス", 230.0),  # レッスン中1回 絶好調补位卡
    ("破竹の勢い", 225.0),  # レッスン中1回
    ("応用力α", 215.0),  # 9/11
    ("エキサイト", 210.0),  # レッスン中1回 Active 絶好調3~4T补位卡（打完除外不污染循环）
    ("アイドル魂", 240.0),  # レッスン開始時手札 + 元気+6 + 使用数+1 + 次T手牌全强化 + レッスン中1回！
    ("心のアルバム", 205.0),
    ("完成度α", 190.0),
    ("判断力α", 185.0),
    ("表現力α", 185.0),
    ("光のステージ", 180.0),
    # 0/11 不消失毒瘤卡（打完进捨札永久污染『夢+ + アドリブ+ + 適応力α』纯核心循环）：重罚负分严禁抓取！
    ("軽い足取り", -115.0),
    ("存在感", -105.0),
    ("覚醒", -135.0),
    ("スタンドプレー", -125.0),
    ("シュプレヒコール", -115.0),
    ("楽観的", -95.0),
    # 强力饮料与保血饮料（不污染卡组，0 膨胀！）
    ("初星スペシャル青汁", 220.0),
    ("初星スペシャル", 220.0),
    ("厳選初星マキアート", 218.0),
    ("厳選初星ブレンド", 215.0),
    ("初星ホエイプロテイン", 215.0),
    ("初星ブーストエナジー", 215.0),
    ("バニララテ", 205.0),
    ("センブリソーダ", 200.0),
    ("ミックススムージー", 195.0),
    ("初星黒酢", 190.0),
    ("リカバリドリンク", 185.0),
    ("キャラメルラテ", 182.0),
    ("スタミナ爆発ドリンク", 178.0),
    ("プロテイン", 175.0),
    ("アーモンドラテ", 170.0),
    ("ヘーゼルナッツラテ", 168.0),
    ("アップルラテ", 165.0),
    ("ルイボスティー", 158.0),
    ("烏龍茶", 155.0),
    ("ビタミンドリンク", 150.0),
    ("初星水", 148.0),
    ("アイスコーヒー", 145.0),
    ("ピーチラテ", 55.0),
    # 资源（不污染卡组）
    ("再抽選チケット", 140.0),
]

DRINK_SCORES: list[tuple[str, float]] = [
    ("初星スペシャル青汁X", 230.0),
    ("初星スペシャル青汁", 225.0),
    ("初星スペシャル", 225.0),
    ("厳選初星マキアート", 220.0),
    ("厳選初星ブレンド", 218.0),
    ("初星ホエイプロテイン", 216.0),
    ("初星ブーストエナジー", 215.0),
    ("バニララテ", 210.0),
    ("センブリソーダ", 202.0),
    ("ミックススムージー", 196.0),
    ("初星黒酢", 192.0),
    ("キャラメルラテ", 188.0),
    ("リカバリドリンク", 185.0),
    ("スタミナ爆発ドリンク", 178.0),
    ("ヘーゼルナッツラテ", 175.0),
    ("アーモンドラテ", 172.0),
    ("アップルラテ", 168.0),
    ("フレッシュビネガー", 165.0),
    ("ブーストエキス", 162.0),
    ("パワフル漢方ドリンク", 160.0),
    ("烏龍茶", 155.0),
    ("ビタミンドリンク", 150.0),
    ("初星水", 148.0),
    ("アイスコーヒー", 142.0),
    ("ピーチラテ", 55.0),
]


def _low_value_adlib(state: TopsRunState, text: str) -> bool:
    # 调用前已排除重复即兴。Run23 S7 与 Run28 S3 已有梦卡022时，裸即兴会稀释循环。
    compact = re.sub(r"\s+", "", text)
    if re.search(r"(?<!絶)好調[7７]ターン|集中(?:効果を?)?[3３]倍", compact):
        return False
    # Run31 S3：已有击掌++，普通即兴+叠加后过线102→77/128。
    return has_core_recyclable_scorer(state) or (
        bool(re.search(r"(?<!絶)好調[34３４]ターン", compact))
        and any(c.get("name") == "ハイタッチ" and (c.get("upgrade") or 0) >= 2 for c in state.deck)
    )


def score_setup_shop_card(preview_text: str, state: TopsRunState) -> tuple[float, str]:
    """评估セットアップ商店货架上的技能卡预览文本，返回 (购入优先级分, 识别卡名带+号)。
    已有梦卡022时，普通即兴让位给展开卡和定制预算。
    第二目标：余 P 充裕时补齐尚未持有的 11/11 顶级除外展开卡（ほぐれるひととき/演出計画/アイドル宣言/仕切り直し/練習再開！/願いの力）。"""
    s = (preview_text or "").replace(" ", "").replace("\u3000", "").strip()
    if not s:
        return 0.0, ""
    # 按卡名长度降序匹配，提取强化 '+' 号
    shop_targets: list[tuple[str, float, bool]] = [
        ("アドリブ", 420.0, True),
        ("演出計画", 340.0, True),
        ("ほぐれるひととき", 320.0, True),
        ("願いの力", 315.0, True),
        ("アイドル宣言", 305.0, False),
        ("仕切り直し", 300.0, False),
        ("練習再開！", 298.0, False),
        ("練習再開!", 298.0, False),
        ("勝たしてもらうで！", 292.0, True),
        ("勝たしてもらうで!", 292.0, True),
        ("スリリング", 285.0, False),
        ("ティーパーティ", 282.0, False),
        ("国民的アイドル", 280.0, True),
    ]
    for raw_nm, base_sc, unique_only in shop_targets:
        canon = raw_nm.replace("!", "！")
        idx = s.find(raw_nm)
        if idx < 0:
            continue
        tail = s[idx + len(raw_nm) : idx + len(raw_nm) + 4]
        m_plus = re.match(r"^(\++)", tail)
        up = len(m_plus.group(1)) if m_plus else 0
        full_nm = f"{canon}{'+' * up}"
        if canon == "アドリブ":
            if state.has_card("アドリブ") or has_memory_step(state):
                return 0.0, full_nm
            if _low_value_adlib(state, s):
                return 240.0 + min(up, 1) * 20.0, full_nm
            return base_sc + up * 25.0, full_nm
        if (
            canon == "スリリング"
            and not has_core_recyclable_scorer(state)
            and not (state.has_item("プロデュース専門書（紫）") or state.has_item("龍の置物（紫）"))
        ):
            return 0.0, full_nm
        if unique_only and state.has_card(canon):
            return 0.0, full_nm
        if not unique_only and sum(1 for c in state.deck if c.get("name") == canon) >= 1:
            return 0.0, full_nm
        return base_sc + up * 20.0, full_nm
    # 卡名被裁剪或 OCR 漏读时的精准效果特征兜底（防漏买 11/11 必带卡）
    if "以降、アクティブスキルカード使用時、固定元気+2" in s or ("絶好調" in s and "固定元気" in s):
        return (0.0, "演出計画") if state.has_card("演出計画") else (340.0, "演出計画")
    if "アクティブスキルカード使用時" in s and "集中+1" in s:
        return (0.0, "願いの力") if state.has_card("願いの力") else (315.0, "願いの力")
    if "好調3ターン" in s and "手札をすべて入れ替える" in s and "使用数追加" in s:
        return (0.0, "練習再開！") if state.has_card("練習再開！") else (298.0, "練習再開！")
    if "消費体力減少" in s and "手札をすべて入れ替える" in s and "使用数追加" in s:
        return (0.0, "仕切り直し") if state.has_card("仕切り直し") else (300.0, "仕切り直し")
    # 元気+8、使用数追加属于みずたまりスキップ+，不能据此认作アイドル宣言。
    if "集中+8" in s and "使用数追加" in s and "眠気" in s:
        return (0.0, "一発勝負") if state.has_card("一発勝負") else (285.0, "一発勝負")
    if "次に使用するスキルカード" in s and "2回発動" in s:
        return (0.0, "国民的アイドル") if state.has_card("国民的アイドル") else (280.0, "国民的アイドル")
    return 0.0, ""


def score_drink(name_or_id_or_text: str) -> float:
    """对单瓶 P 饮料评分（支持传入 drink_id、饮料名或商店预览效果文本），用于 PDRINK_MAX 择劣丢弃与商店购入判定。"""
    s = (name_or_id_or_text or "").replace(" ", "").replace("\u3000", "").strip()
    if not s:
        return 100.0
    if s.startswith("pdrink_"):
        try:
            from hiro import master

            row = next(iter(master.rows("SELECT name, rarity FROM ProduceDrink WHERE id = ?", s)), None)
            if row:
                nm, rarity = str(row[0]), str(row[1] or "")
                for key, val in DRINK_SCORES:
                    if key in nm:
                        return val
                if "Ssr" in rarity:
                    return 200.0
                if "Sr" in rarity:
                    return 170.0
                return 135.0
        except Exception:  # noqa: BLE001
            pass
    for key, val in DRINK_SCORES:
        if key in s:
            return val
    # 预览文本仅含效果字样时的兜底评估
    if "絶好調" in s:
        return 212.0
    if "手札をすべて強化" in s or ("引く" in s and "使用数追加" in s):
        return 205.0
    if "パラメータ上昇回数" in s or "上昇回数" in s or "パラメータ上" in s:
        return 225.0  # キャラメルラテ（OCR 易误读为 キャラメルラナ）
    if "除外にある適応力" in s:
        return 220.0  # バニララテ（OCR 易误读为 バニブブラ）
    if "適応力" in s and ("集中" in s or "好調" in s):
        return 205.0  # アーモンドラテ / ヘーゼルナッツラテ
    if "適応力" in s:
        return 172.0
    if "体力回復" in s or "元気+" in s:
        return 150.0
    return 115.0


def _is_master_pitem(base_name: str) -> str | None:
    """查主数据判断名称是否为 ProduceItem（返回 pitem_id，非 P 道具返回 None）。"""
    clean = (base_name or "").strip().replace("(", "（").replace(")", "）")
    if not clean:
        return None
    if clean in PITEM_NAME_TO_ID:
        return PITEM_NAME_TO_ID[clean]
    try:
        from hiro import master

        for q in (clean, (base_name or "").strip()):
            row = next(iter(master.rows("SELECT id FROM ProduceItem WHERE name = ?", q)), None)
            if row and row[0]:
                PITEM_NAME_TO_ID[clean] = str(row[0])
                return str(row[0])
    except Exception:  # noqa: BLE001
        pass
    return None


def _is_master_non_exile_card(base_name: str) -> bool | None:
    """查主数据判断技能卡打出后是否留在循环内（Grave = True，Lost = False，非卡/未知 = None）。"""
    if not base_name:
        return None
    cid = CARD_NAME_TO_ID.get(base_name)
    try:
        from hiro import master

        if cid:
            row = next(
                iter(
                    master.rows("SELECT playMovePositionType FROM ProduceCard WHERE id = ? AND upgradeCount = 0", cid)
                ),
                None,
            )
        else:
            row = next(
                iter(
                    master.rows(
                        "SELECT playMovePositionType FROM ProduceCard WHERE name = ? AND upgradeCount = 0", base_name
                    )
                ),
                None,
            )
        if row and row[0]:
            return "Lost" not in str(row[0])
    except Exception:  # noqa: BLE001
        pass
    return None


def score_reward_single(item: dict[str, str], state: TopsRunState) -> float:
    name = _normalize_card_punctuation(item.get("name") or "").replace(" ", "")
    desc = (item.get("desc") or "").replace(" ", "")
    raw = f"{name} {desc}"
    if not raw.strip():
        return 0.0
    base_name, up = split_card_name(name)
    if seven_turn_step(name, desc) and not state.has_card("アドリブ") and not state.has_card("軽い足取り"):
        return 385.0
    # Run32 S4：重复循环飞跃搭配焦糖拿铁41/64，完成度α搭配杏仁拿铁57/64。
    if base_name == "飛躍" and _duplicate_loop_leap(state, name, desc):
        return -120.0
    if base_name == "アドリブ" and (has_memory_step(state) or state.has_card("アドリブ")):
        return -120.0
    if base_name == "軽い足取り" or (not base_name and "軽い足取り" in raw):
        return -120.0
    # 0/11 不消失毒瘤卡与平庸基础废卡：塞进牌组永久污染循环且删卡需 100P，一律重罚负分！
    if base_name in NON_EXILE_POISON_NAMES:
        return -110.0 + up * 4.0
    if base_name in JUNK_CARD_NAMES:
        return -45.0 + up * 6.0
    zekko_count = sum(1 for c in state.deck if split_card_name(c.get("name") or "")[0] in ZEKKOCHO_CARD_NAMES)
    for key, val in REWARD_ITEM_SCORES:
        k = key.replace(" ", "")
        if k in name or (not name and k in raw):
            norm_key = key.replace("(", "（").replace(")", "）")
            # 已持有的唯一 P 道具不重复高估
            if norm_key in PITEM_NAME_TO_ID and (
                state.has_item(norm_key) or state.has_item(PITEM_NAME_TO_ID[norm_key])
            ):
                return 30.0
            # Run 23 S7，64 个相同种子中，原牌组过线 6 次，加记录 16 次，加紫绘马 9 次。
            # 只在后期已能反复生成适应力的牌组提高记录的优先级。
            if (
                norm_key == "レッスンの記録"
                and state.section >= 7
                and state.has_item("TOPS辞典（紫）")
                and sum(c.get("id") == "p_card-01-ref-1_096" for c in state.deck) >= 5
            ):
                return 700.0
            if norm_key in NON_EXILE_POISON_NAMES:
                return val + up * 4.0
            if norm_key == "アドリブ" and state.has_card("アドリブ"):
                return 130.0 + up * 20.0  # 11/11 均只带 1 张アドリブ+保持极简循环，已有 1 张后不再高分重复抓
            if norm_key == "アドリブ" and _low_value_adlib(state, desc):
                return 220.0 + min(up, 1) * 20.0
            # Run26 S6 帧 27174、27211：飛躍++ 打出后再次回手。
            # 有循环主力时按重复打分卡估值，保留明确标注单次使用的版本。
            if (
                norm_key == "飛躍"
                and up == 2
                and state.section >= 6
                and "レッスン中1回" not in desc
                and has_core_recyclable_scorer(state)
            ):
                return 130.0 + up * 20.0
            if norm_key == "スリリング":
                # スリリング会往循环牌库塞不消失诅咒牌『眠気』：在尚未持有アドリブ/夢+[018]或062/064前降权至 160，避免极简牌库只剩夢++眠気占死手牌槽位！
                has_purple_engine = state.has_item("プロデュース専門書（紫）") or state.has_item("龍の置物（紫）")
                if not has_core_recyclable_scorer(state) and not has_purple_engine:
                    return 160.0
            if norm_key in (
                "演出計画",
                "魅惑の視線",
                "魅惑のパフォーマンス",
                "願いの力",
                "静かな意志",
                "天真爛漫",
                "国民的アイドル",
            ) and state.has_card(norm_key):
                return 65.0 + up * 15.0  # 重複不可卡已有时降权
            if norm_key in ("エキサイト", "魅惑のパフォーマンス") and zekko_count >= 3:
                return 80.0 + up * 15.0  # 絶好調覆盖已够 3 张时不再多抓补位卡
            is_drink_or_res = (
                norm_key in PITEM_NAME_TO_ID
                or "ラテ" in norm_key
                or any(dk == norm_key for dk, _ in DRINK_SCORES)
                or norm_key in ("プロテイン", "ルイボスティー", "再抽選チケット")
            )
            return val + (0.0 if is_drink_or_res else up * 25.0)
    if any(p in name for p in NON_EXILE_POISON_NAMES):
        return -110.0 + up * 4.0
    if any(j in name for j in JUNK_CARD_NAMES):
        return -45.0 + up * 6.0
    # 区分非卡资源（Pポイント/チケット/ドリンク/Pアイテム：0 卡组膨胀）与未上榜技能卡
    if "Pポイント" in raw or "チケット" in raw:
        return 135.0
    if any(
        w in raw
        for w in ("ドリンク", "ラテ", "ティー", "茶", "ソーダ", "エナジー", "マキアート", "スムージー", "黒酢", "青汁")
    ):
        return score_drink(raw)
    pitem_id = _is_master_pitem(base_name)
    if pitem_id or ("レッスン内" in desc and ("ターン" in desc or "とき" in desc or "時" in desc)):
        norm_b = (base_name or "").replace("(", "（").replace(")", "）")
        if (norm_b and state.has_item(norm_b)) or (pitem_id and state.has_item(pitem_id)):
            return 30.0
        if "体力が50%以下" in desc:
            return 55.0  # 与 >=80% 血线『夢+』体系冲突的低血量条件道具不优先拿，但仍不污染卡组
        return 245.0  # 未列名的正面 P 道具（0 卡组膨胀，压倒性优于普通卡！）
    # 排行榜前 11 名铁律：除『あなたがくれた夢』与『アドリブ』外，凡是非『レッスン中1回』的卡一律给 -95 负分！
    if base_name not in ("あなたがくれた夢", "アドリブ"):
        non_exile = _is_master_non_exile_card(base_name)
        if non_exile is True or (non_exile is None and desc and "レッスン中1回" not in desc and "α" not in base_name):
            return -95.0
    # 未列名的『レッスン中1回』技能卡：自带「使用数追加」或「絶好調」优先，否则谨慎扣分防膨胀
    if "使用数追加" in desc:
        return 135.0 + up * 20.0
    if "絶好調" in desc and "絶好調消費" not in desc:
        return (185.0 if zekko_count < 3 else 95.0) + up * 20.0
    if up == 0:
        return -25.0
    score = 25.0 + up * 15.0
    if "好調消費" in desc or "集中消費" in desc or "消費体力増加" in desc:
        score -= 35.0
    return score


def score_reward_pair(detail: dict[str, Any], state: TopsRunState) -> float:
    items = detail.get("items") or []
    return sum(score_reward_single(it, state) for it in items)


# ================================================================
# 3. セットアップ（100P+ 商店）行动规划
# ================================================================
SETUP_001_PRIORITY = (
    "あなたがくれた夢",
    "アドリブ",
    "演出計画",
    "ほぐれるひととき",
    "わたしだけの思い出",
    "願いの力",
    "国民的アイドル",
    "紅葉ランニング",
    "静かな意志",
    "勝たしてもらうで！",
    "練習再開！",
    "仕切り直し",
    "アイドル宣言",
    "魅惑の視線",  # 放在前几张之后，方便 S1/S2 考后先从サブ换入 魅惑の視線+++ (7T絶好調) 再打001！
    "天真爛漫",
    "スリリング",
    "ティーパーティ",
    "勝利をつかめ！",
    "正確無比な看板づくり",
    "一発勝負",
    "魅惑のパフォーマンス",
    "エキサイト",
    "アイドル魂",
    "光のステージ",
    "夏夜に咲く思い出",
    "天賦の才",
    "ハイタッチ",
)

# 50P スキルカード強化优先级：只给真正高价值的白板核心卡花 50P 强化解锁 001/007（绝不给夏夜/天賦の才等过渡卡白花 50P！）
SETUP_ENHANCE_PRIORITY: tuple[tuple[str, float], ...] = (
    ("アドリブ", 300.0),
    ("演出計画", 288.0),
    ("ほぐれるひととき", 278.0),
    ("願いの力", 270.0),
    ("国民的アイドル", 260.0),
    ("天真爛漫", 252.0),
    ("わたしだけの思い出", 244.0),
    ("紅葉ランニング", 236.0),
    ("静かな意志", 228.0),
    ("仕切り直し", 222.0),
    ("練習再開！", 218.0),
    ("アイドル宣言", 214.0),
    ("魅惑の視線", 208.0),
    ("スリリング", 202.0),
    ("ティーパーティ", 198.0),
)


def choose_card_to_enhance(
    cards: list[dict[str, Any]],
    deck_ledger: list[dict[str, Any]] | None = None,
    eligible: list[int] | None = None,
) -> int | None:
    """セットアップ 50P『強化』选卡弹窗：只挑未强化（upgrade==0）的核心卡强化以解锁 001/007 定制！"""
    prio_map = dict(SETUP_ENHANCE_PRIORITY)
    best: tuple[float, int] | None = None
    for idx, c in enumerate(cards):
        if c.get("dimmed"):
            continue
        base, up = split_card_name(c.get("name") or "")
        if not base or "α" in base or base in JUNK_CARD_NAMES or base in NON_EXILE_POISON_NAMES:
            continue
        if up > 0 or int(c.get("upgrade") or 0) > 0:
            continue
        # 若账本中该卡全部副本已强化而缩略图漏检红「+」，跳过
        if deck_ledger:
            matches = [dc for dc in deck_ledger if dc.get("name") == base]
            if matches and all(int(dc.get("upgrade") or 0) > 0 for dc in matches):
                continue
        if eligible is not None:
            eligible.append(idx)
        val = prio_map.get(base)
        if val is None:
            continue
        cand = (val, -idx)
        if best is None or cand > best:
            best = cand
    return -best[1] if best is not None else None


# 已打过 1 次 001 后、P点充裕时值得追加第 2 次 Setup 定制（75P；若已带突破免费定制共2项则为150P）的核心卡及目标定制码
SETUP_SECOND_CUSTOM_TARGETS: dict[str, tuple[str, str, float]] = {
    "アドリブ": ("p_card_custom-refine_plan1-007", "回数", 165.0),  # 打分次数+1 -> 2段×(1+3)=8倍集中！
    "あなたがくれた夢": (
        "p_card_custom-refine_plan1-002",
        "集中+3",
        150.0,
    ),  # [盾]元気+3、集中+3（UI中元気为盾图标，匹配集中+3）
    "軽い足取り": ("p_card_custom-refine_plan1-007", "回数", 148.0),  # 保底打分载体追加打分次数+1
    "ほぐれるひととき": ("p_card_custom-refine_plan1-004", "捨札", 145.0),  # 双产適応力α
    "わたしだけの思い出": ("p_card_custom-refine_plan1-004", "捨札", 142.0),  # 再演×双产適応力α = 6张α！
    "天真爛漫": ("p_card_custom-refine_plan1-004", "捨札", 135.0),  # 双产適応力α
    "勝たしてもらうで！": ("p_card_custom-refine_plan1-004", "捨札", 132.0),  # 双产適応力α
}


def setup_next_custom_cost(existing_custom_count: int) -> int:
    """TOPS セットアップ单卡第 N+1 次定制 P 点消耗（含突破免费定制计入已定制次数）：0->25P, 1->75P, >=2->150P。"""
    if existing_custom_count <= 0:
        return 25
    if existing_custom_count == 1:
        return 75
    return 150


def target_exam_hp(max_hp: int) -> int:
    """进試験前体力线：在 80% 线（27/33）基础上多留 +3 缓冲（30/33），防止 T1 首张副卡扣血即跌破 80% 断掉『夢+』！"""
    return min(max_hp, math.ceil(max_hp * 0.80) + 3)


def _affordable_first_001(card: dict, points: int) -> bool:
    customs = card.get("customizations") or []
    if any(str(x.get("id", "")).endswith("-001") for x in customs):
        return False
    count = sum(int(x.get("count") or 1) for x in customs)
    return setup_next_custom_cost(count) <= points


def choose_setup_customize_card(
    cards: list[dict[str, Any]],
    tried_indices: set[int],
    *,
    p_points: int = 25,
    deck_ledger: list[dict[str, Any]] | None = None,
    eligible: list[int] | None = None,
    allow_defer_for_scroll: bool = False,
    failed_second_custom_bases: set[str] | None = None,
) -> int | None:
    """在セットアップ的カスタム选卡网格里挑最值得定制的卡：
    第一梯队（25P）：尚未打过 001 的已强化非 α 卡；
    第二梯队（75P，仅当 p_points >= 75 且已无更优未定制卡）：アドリブ+(007) / 夢+(002) / ほぐれる・思い出・天真爛漫(004)。"""
    best: tuple[float, int] | None = None
    core_missing_001 = sum(
        1
        for dc in (deck_ledger or [])
        if dc.get("name")
        and "α" not in str(dc.get("name"))
        and dc.get("name") not in JUNK_CARD_NAMES
        and dc.get("name") not in NON_EXILE_POISON_NAMES
        and int(dc.get("upgrade") or 0) > 0
        and _affordable_first_001(dc, p_points)
    )
    for idx, c in enumerate(cards):
        if idx in tried_indices or c.get("dimmed"):
            continue
        name = c.get("name") or ""
        base, up = split_card_name(name)
        if not base or "α" in base:
            continue  # α 卡不能在セットアップ定制
        ledger_up = max(
            (int(dc.get("upgrade") or 0) for dc in (deck_ledger or []) if dc.get("name") == base),
            default=0,
        )
        # 在「カスタマイズ可能スキルカード」弹窗中非 dimmed 格均为游戏判定可定制的已强化卡；
        # 若调用方显式传了 upgrade=0 且账本也无强化记录，仍尊重不可定制规则
        if c.get("upgrade") == 0 and up == 0 and ledger_up == 0:
            continue

        # 结合卡格定制绿章与账本判断该卡当前已打过几次 Setup 定制（001..007）
        setup_cust_ids: set[str] = set()
        ledger_matches = [dc for dc in (deck_ledger or []) if dc.get("name") == base]
        uncust_in_ledger = sum(
            1
            for dc in ledger_matches
            if not any(str(x.get("id", "")).endswith("-001") for x in (dc.get("customizations") or []))
        )
        for dc in ledger_matches:
            for x in dc.get("customizations") or []:
                tail = str(x.get("id", "")).rsplit("-", 1)[-1]
                if tail in ("001", "002", "003", "004", "005", "006", "007"):
                    setup_cust_ids.add(tail)
        cust_in_ledger = len(ledger_matches) - uncust_in_ledger
        if ledger_matches:
            if uncust_in_ledger == 0:
                has_001 = True
            elif cust_in_ledger == 0:
                has_001 = False
            else:
                has_001 = bool(c.get("customized"))
        else:
            has_001 = bool(c.get("customized"))

        if not has_001:
            if ledger_matches and not any(_affordable_first_001(dc, p_points) for dc in ledger_matches):
                continue
            if any(dc.get("memory_custom_id") == STEP_MEMORY_ID for dc in ledger_matches):
                prio = 250.0
            elif base in JUNK_CARD_NAMES or base in NON_EXILE_POISON_NAMES:
                prio = 55.0
            else:
                try:
                    prio = 260.0 - SETUP_001_PRIORITY.index(base) * 5.0
                except ValueError:
                    prio = 120.0
        else:
            # 已有 001：若账本中仍有尚未打 001 的已强化核心卡（可能在下半屏），先翻页打完 25P 001 再打二阶定制
            if failed_second_custom_bases and base in failed_second_custom_bases:
                continue
            min_existing_cust = min(
                (sum(int(x.get("count") or 1) for x in (dc.get("customizations") or [])) for dc in ledger_matches),
                default=1,
            )
            need_p = setup_next_custom_cost(max(1, min_existing_cust))
            if core_missing_001 > 0 or p_points < need_p or base not in SETUP_SECOND_CUSTOM_TARGETS:
                continue
            target_cid, _kw, sec_prio = SETUP_SECOND_CUSTOM_TARGETS[base]
            target_tail = target_cid.rsplit("-", 1)[-1]
            if target_tail in setup_cust_ids:
                continue
            prio = sec_prio

        if eligible is not None:
            eligible.append(idx)
        cand = (prio, -idx)
        if best is None or cand > best:
            best = cand
    # 每节セットアップ最多只允许定制 3 张卡（残り3枚）！若首屏最高分远低于沉在下半屏的未定制核心卡（如演出計画+/アドリブ+/思い出+），先返回 None 触发上滑翻页！
    if best is not None and allow_defer_for_scroll and deck_ledger and len(cards) >= 8:
        visible_bases = {split_card_name(c.get("name") or "")[0] for c in cards if c.get("name")}
        for dc in deck_ledger:
            b = dc.get("name") or ""
            if (
                b
                and b not in visible_bases
                and "α" not in b
                and b not in JUNK_CARD_NAMES
                and b not in NON_EXILE_POISON_NAMES
                and int(dc.get("upgrade") or 0) > 0
                and _affordable_first_001(dc, p_points)
            ):
                try:
                    hidden_prio = 260.0 - SETUP_001_PRIORITY.index(b) * 5.0
                except ValueError:
                    hidden_prio = 120.0
                if hidden_prio >= best[0] + 25.0:
                    return None
    return -best[1] if best is not None else None


def choose_card_to_delete(cards: list[dict[str, Any]], state: TopsRunState | None = None) -> int | None:
    """删卡弹窗（突破套装删 1 张 / 006 删 2 张 / セットアップ删卡）：
    最高优先删『打完不消失（非レッスン中1回）』的循环毒瘤卡（準備運動/楽観的/軽い足取り/スタンドプレー等 265 分），
    但在尚未拿到『アドリブ』或『夢+[018]』前，严格保护仅存的 1 张保底可循环打分卡（軽い足取り / 準備運動）防滤空 0 伤害！"""
    best: tuple[float, int] | None = None
    for idx, c in enumerate(cards):
        if c.get("dimmed"):
            continue
        base, _ = split_card_name(c.get("name") or "")
        if base in CORE_KEEP_NAMES or "α" in base:
            continue
        if not base:
            continue  # 没认出的很可能是 α 卡，绝不盲删！
        if is_protected_fallback_scorer(base, state):
            continue
        is_poison = base in NON_EXILE_POISON_NAMES
        # Run27 S4：同种子单删ファンサ过线 57→64，优先换掉未强化的循环杂牌。
        if base == "ファンサ" and state is not None and state.section >= 4:
            score = 270.0
        elif is_poison:
            score = 265.0 - NON_EXILE_POISON_NAMES.index(base) * 3.0
        elif base in ("勢い任せ", "情熱ターン"):
            score = 225.0
        elif base in JUNK_CARD_NAMES:
            score = 190.0 - JUNK_CARD_NAMES.index(base) * 3.0
        elif _is_master_non_exile_card(base) is True:
            score = 240.0
        else:
            score = 50.0
        if c.get("customized"):
            score -= 80.0 if is_poison else 120.0
        if c.get("upgrade"):
            score -= 8.0 if is_poison else 25.0
        if score <= 0:
            continue
        cand = (score, -idx)
        if best is None or cand > best:
            best = cand
    return -best[1] if best is not None else None


# ================================================================
# 4. 考后スキルカード入れ替え评估
# ================================================================
def card_swap_value(
    name: str,
    desc: str = "",
    customized: bool = False,
    is_sub: bool = False,
    state: TopsRunState | None = None,
) -> float:
    base, up = split_card_name(name)
    d = (desc or "").replace(" ", "")
    if base in ("あなたがくれた夢", "洗練度α"):
        return 1000.0  # 绝对锁定不换出
    if base == "アドリブ" and is_sub and state and _low_value_adlib(state, desc):
        return 130.0
    if base == "軽い足取り" and not is_sub and has_memory_step(state):
        return 1000.0
    if (base == "軽い足取り" and is_sub and state and not state.has_card("アドリブ") and not state.has_card(base)) and (
        seven_turn_step(name, d) or (up == 3 and customized and not d)
    ):
        return 365.0  # 缩略图只能用于探测，确认页须核验好调
    # Run20 S6 实证：从サブメモリー换入『軽い足取り++』反而挤掉除外 α 卡并把 S6 p50 砍半（38.79M → 19.90M），严禁换入！
    if (state is not None and not has_core_recyclable_scorer(state)) and (
        base == "準備運動" and not is_sub and is_protected_fallback_scorer(base, state)
    ):
        return 245.0 + (35.0 if customized else 0.0)
    if base in NON_EXILE_POISON_NAMES:
        # 一旦已有アドリブ或夢+[018]（或多余副本），不消失毒瘤卡压至全牌组最低分（10~18），优先换成除外核心卡！
        return 10.0 + up * 3.0 + (35.0 if (customized and not is_sub) else 0.0)
    val = 80.0
    table = {
        "アドリブ": 365.0,
        "演出計画": 342.0,
        "ほぐれるひととき": 330.0,
        "わたしだけの思い出": 318.0,  # 開幕手札 + 再演×2触发3次輝き/[001] + 叠3层集中強化5%！S4消融实测贡献+158%总分！
        "紅葉ランニング": 310.0,
        "ティーパーティ": 302.0,
        "スリリング": 298.0,
        "国民的アイドル": 292.0,
        "魅惑の視線": 290.0,
        "仕切り直し": 288.0,
        "練習再開！": 286.0,
        "アイドル宣言": 282.0,
        "願いの力": 282.0,
        "勝たしてもらうで！": 272.0,
        "静かな意志": 262.0,
        "正確無比な看板づくり": 260.0,
        "勝利をつかめ！": 252.0,
        "天真爛漫": 248.0,
        "一発勝負": 242.0,
        "主体性α": 240.0,
        "魅惑のパフォーマンス": 232.0,
        "元気な挨拶": 225.0,
        "応用力α": 225.0,
        "なりきりデビル": 222.0,
        "破竹の勢い": 220.0,
        "柔軟性α": 215.0,
        "積極性α": 215.0,
        "アイドル魂": 244.0,
        "心のアルバム": 208.0,
        "飛躍": 205.0,
        "完成度α": 205.0,
        "判断力α": 195.0,
        "表現力α": 190.0,
        "エキサイト": 185.0,
        "光のステージ": 175.0,
        "夏夜に咲く思い出": 175.0,
        "ハイタッチ": 140.0,
        "天賦の才": 135.0,
        "初めてのたのしみ": 95.0,
        "始まりの合図": 95.0,
        "成就": 70.0,
        "ファーストステップ": 55.0,
        "ペース配分": 45.0,
        "勢い任せ": 35.0,
    }
    if base in table:
        val = table[base]
    else:
        if _is_master_non_exile_card(base) is True:
            return 15.0 + up * 3.0
        if "使用数追加" in d:
            val += 110.0
        if "絶好調" in d:
            val += 95.0
        if "集中" in d:
            val += 45.0
    val += up * 22.0
    # サブメモリー带的是常规培育定制（非 TOPS 001 生成 α），不给 +65 虚高加分以免压过『演出計画+』/『ティーパーティ+』
    if (customized and not is_sub) or "適応力α" in d:
        val += 65.0
    return val


def should_confirm_card_swap(info: dict[str, Any], state: TopsRunState) -> bool:
    """判断『スキルカード入れ替え確認』弹窗是否应该点『決定』。"""
    out_name = info.get("out_name") or ""
    in_name = info.get("in_name") or ""
    out_base, out_up = split_card_name(out_name)
    in_base, in_up = split_card_name(in_name)
    if not out_base or not in_base:
        return False
    if out_base in ("あなたがくれた夢", "アドリブ", "演出計画", "主体性α", "柔軟性α", "積極性α", "洗練度α"):
        return False
    if out_base == "軽い足取り" and has_memory_step(state):
        return False
    if in_base == "飛躍" and _duplicate_loop_leap(state, in_name, info.get("in_desc") or ""):
        return False
    if in_base == "アドリブ" and (has_memory_step(state) or state.has_card("アドリブ")):
        return False
    allow_fallback_karui = (
        seven_turn_step(in_name, info.get("in_desc") or "")
        and not state.has_card("アドリブ")
        and not state.has_card("軽い足取り")
    )
    # 保底可循环打分载体保护：拿到アドリブ或夢+[018]前，不把仅存的準備運動换成普通一次性卡（允许直接升格为アドリブ/演出計画）
    if not allow_fallback_karui and is_protected_fallback_scorer(out_base, state):
        if out_base == "飛躍" and in_base != "アドリブ":
            return False
        if out_base == "軽い足取り" and in_base != "アドリブ":
            return False
        if out_base == "準備運動" and in_base not in ("アドリブ", "演出計画"):
            return False
    # 严禁从サブメモリー换入不消失毒瘤卡或废卡！
    if not allow_fallback_karui:
        if in_base in NON_EXILE_POISON_NAMES or in_base in JUNK_CARD_NAMES:
            return False
        if in_base not in ("あなたがくれた夢", "アドリブ") and _is_master_non_exile_card(in_base) is True:
            return False
    # 同名卡升阶（如 魅惑の視線+ → 魅惑の視線+++ / 願いの力+ → 願いの力+++）：只要强化段更高即值得换入！
    if out_base == in_base:
        return in_up > out_up
    # 重複不可卡若牌组已有另一张同名卡，游戏不允许换入（即便进了确认框也不换重复）
    if in_base != out_base and state.has_card(in_base) and "重複不可" in (info.get("in_desc") or ""):
        return False
    if out_base == "準備運動" and allow_fallback_karui:
        return True
    out_val = card_swap_value(out_name, info.get("out_desc", ""), state=state)
    in_val = card_swap_value(in_name, info.get("in_desc", ""), is_sub=True, state=state)
    return in_val >= out_val + 35.0
