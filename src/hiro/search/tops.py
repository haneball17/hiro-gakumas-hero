"""TOPS（Refine）课程与试验出牌引擎（验证固定套路宏策略 Macro-Routine + Rust GNRPA 联合推演 + 实时存档校准 + 动态检索）。

核心机制：
1. TopsExamStateSource：
   - hand_from_plugin = False（执行器直接按画面槽位点击，100% 兼容全部新 α 卡）。
   - 試験叠加 read_tops_ranking（2 列名次条精确读分），レッスン叠加 read_lesson_hud（CLEAR/PERFECT 剩余分）。
   - 开场通过 LiveExam(self.profile) 探测 PlayCover 实时加密考试存档（兼容 Snapshot(observation, mtime_ns, label)、
     last_playing 以及非 H.I.F produceId 抛 Unsupported 后从 le._raw[mtime_ns] 按 ZONE_FIELDS 提取完整牌组、强化、TOPS 定制、P 道具与三属性倍率）。
2. TopsExamAdvisor：
   - 联合盘算（Joint Evaluation）：在同一批 8 个平行洗牌世界上，同台推演 (A) 经离线模拟器定量验证的 1-Step Rust Probe
     固定套路宏策略（Macro-Routine Rollout：锁 ≥80% 血线循环『あなたがくれた夢+』、防『適応力α』自動除外、『国民的アイドル』
     绑定『願いの力』/『ほぐれるひととき』、『魅惑の視線』卡准 T6~T12/饮品接力覆盖全 Vo 回合、『主体性α』锁 T8/T11 爆发前夜）
     与 (B) 热启动下的 Rust 多世界 GNRPA 搜索（gakumas_exam_rs.search），择优执行终局过关率/中位分更高的第一手动作。
   - レッスン达成 PERFECT 后立即优先回血（夢+）或 SKIP 保 ≥80% 体力出课。
3. TopsDeciders：
   - 接管『龍の置物（紫）』等触发的 EXAM_CARD_MOVE，结合实时血量（80% 线 + 回血饮料感知）与剩余回合阶段动态决策检索目标：
     HP ≥ 80%（或有回血饮料）蓄爆期优先捞『あなたがくれた夢+』滚集中，T12 终局爆发优先捞『アドリブ+』（按实际定制计分）；
     HP < 80% 且无回血饮料时严禁捞会直接断回合的『夢+』，自动改捞『柔軟性α』/『紅葉ランニング』/『適応力α』不断连。
"""

from __future__ import annotations

import collections
import contextlib
import importlib
import json
import logging
import math
import random
import time
from pathlib import Path
from typing import Any

from hiro.brain.state import BattleState, ExamMemory
from hiro.brain.tops import TopsRunState, has_memory_step, has_single_memory_leap, split_card_name
from hiro.contracts import Action, ActionKind, Candidate
from hiro.contracts import Decision as DecisionContract
from hiro.defaults.exam_state import OVERLAY_LAYOUTS, read_screen, screen_fields, screen_state
from hiro.vision.tops import read_lesson_hud, read_tops_ranking

logger = logging.getLogger("hiro.search.tops")

WARM = 2.0  # 跨步热启动先验权重

# ================================================================
# 核心卡牌与饮料常量（供 1-Step Probe 固定套路宏策略与龍の置物检索共用）
# ================================================================
CID_YUME = "p_card-01-ido-3_215"  # あなたがくれた夢+ (HP>=80%: +1使用数, +20%回血, 集中増加量追加+2(2T))
CID_OMOIDE = "p_card-01-ido-3_202"  # わたしだけの思い出+ (再演×2 at HP>=80%, 集中強化+5%)
CID_KANBAN = "p_card-01-ido-3_080"  # 正確無比な看板づくり+ (+1使用数, 好調)
CID_ADLIB = "p_card-01-act-2_030"  # アドリブ+ (可循环捨札! 通常+为好調4T，额外打分取决于定制)
CID_ALPHA = "p_card-01-ref-1_099"  # 適応力α (+1使用数, +1抽, 自動除外! Active卡触发願いの力!)
CID_SHUTAI = "p_card-01-ref-3_256"  # 主体性α (+10张適応力α进山札, 耗1行动, αコスト+3)
CID_JUUNAN = "p_card-01-ref-3_257"  # 柔軟性α (所有α集中+5, +1使用数)
CID_SEKKYOKU = "p_card-01-ref-3_258"  # 積極性α (所有α打分次数+2, +1使用数)
CID_SENREN = "p_card-01-ref-2_123"  # 洗練度α (好調+18T with 079, 耗1行动, 捨札产1α)
CID_SHISEN = "p_card-01-men-3_036"  # 魅惑の視線 (絶好調 + 消費体力減少 + +1使用数)
CID_SHIKIRI = "p_card-00-men-3_005"  # 仕切り直し (全换手牌+2抽 + 消費体力減少 + +1使用数)
CID_RENSHUU = "p_card-01-sup-3_109"  # 練習再開！ (全换手牌 + 好調 + +1使用数)
CID_KOUYOU = "p_card-00-sup-3_093"  # 紅葉ランニング (+1使用数, 2抽, 元気+4)
CID_KOKUMIN = "p_card-01-men-3_006"  # 国民的アイドル (+1使用数, 下一张卡双发)
CID_NEGAI = "p_card-01-men-2_038"  # 願いの力 (永久：每次打Active卡[含適応力α!]集中+1)
CID_HOGURERU = "p_card-01-sup-3_157"  # ほぐれるひととき (T3+: 集中増加量増加+50%(3T))
CID_KATASHITE = "p_card-01-sup-3_254"  # 勝たしてもらうで！ (集中強化10%×3)
CID_SHIZUKA = "p_card-01-men-2_035"  # 静かな意志
CID_TENSHIN = "p_card-01-men-3_035"  # 天真爛漫
CID_TENPU = "p_card-01-men-3_034"  # 天賦の才
CID_NATSUYO = "p_card-00-sup-3_152"  # 夏夜に咲く思い出
CID_SLEEP = "p_card-00-acc-0_002"  # 眠気

ONE_TIME_GROWTH_CARDS = frozenset(
    {
        CID_NEGAI,
        CID_HOGURERU,
        CID_OMOIDE,
        CID_KATASHITE,
        CID_SENREN,
        CID_TENSHIN,
        CID_SHIZUKA,
        CID_TENPU,
        CID_NATSUYO,
        "p_card-01-ref-1_098",  # 応用力α
        "p_card-01-ref-1_097",  # 判断力α
        "p_card-01-ref-1_096",  # 表現力α
        "p_card-01-ref-2_121",  # 完成度α
        "p_card-01-ref-2_122",  # 習熟度α
        "p_card-01-men-2_099",  # 一発勝負
        "p_card-01-men-2_036",  # 始まりの合図
        "p_card-00-men-3_003",  # アイドル魂
        "p_card-01-sup-3_111",  # なりきりデビル
        "p_card-01-act-2_033",  # 飛躍
    }
)

FREE_ACTION_CHAIN_CARDS = frozenset(
    {
        CID_ALPHA,
        CID_SHISEN,
        CID_JUUNAN,
        CID_SEKKYOKU,
        CID_KOUYOU,
        CID_KOKUMIN,
        CID_SHIKIRI,
        CID_RENSHUU,
        CID_KANBAN,
        "p_card-00-men-2_012",  # アイドル宣言
        "p_card-01-men-2_098",  # スリリング
        "p_card-01-men-2_099",  # 一発勝負
        "p_card-00-sup-3_027",  # ティーパーティ
        "p_card-00-sup-3_158",  # 勝利をつかめ！
        "p_card-00-men-3_003",  # アイドル魂（開局手札 + 元気+6 + 使用数+1 + レッスン中1回）
    }
)

NON_EXILE_FILLER_CIDS = frozenset(
    {
        "p_card-01-act-1_022",  # 準備運動
        "p_card-01-men-1_025",  # 楽観的
        "p_card-01-act-1_002",  # 軽い足取り
        "p_card-01-act-2_032",  # スタンドプレー
        "p_card-01-act-3_032",  # 覚醒
        "p_card-01-men-2_037",  # 存在感
        "p_card-01-act-2_001",  # シュプレヒコール
        "p_card-01-act-2_031",  # 情熱ターン
        "p_card-01-act-1_023",  # 勢い任せ
        "p_card-01-men-1_008",  # 深呼吸
    }
)

HEAL_DRINK_IDS = frozenset(
    {
        "pdrink_00-1-004",  # 烏龍茶
        "pdrink_02-1-006",  # ルイボスティー
        "pdrink_00-2-001",  # ミックススムージー
        "pdrink_00-2-003",  # リカバリドリンク
        "pdrink_00-1-001",  # 初星水
    }
)

TRUE_HP_HEAL_DRINK_IDS = frozenset(
    {
        "pdrink_02-1-006",  # ルイボスティー（回血）
        "pdrink_00-2-001",  # ミックススムージー
        "pdrink_00-2-003",  # リカバリドリンク
        "pdrink_00-1-001",  # 初星水
    }
)

ZEKKO_DRINK_IDS = frozenset(
    {
        "pdrink_02-3-007",  # 厳選初星ブレンド (絶好調)
    }
)

# S1~S2 試験严格封存给 S3+ 的高价值 SSR / T0 饮料（所有 pdrink_XX-3-YYY 均为 SSR，外加センブリソーダ）
SSR_HOLD_EARLY_DRINK_IDS = frozenset(
    {
        "pdrink_01-3-015",  # バニララテ (SSR)
        "pdrink_01-3-014",  # キャラメルラテ (SSR)
        "pdrink_01-3-012",  # 初星黒酢 (SSR)
        "pdrink_02-3-007",  # 厳選初星ブレンド (SSR)
        "pdrink_01-3-002",  # 厳選初星マキアート (SSR)
        "pdrink_00-3-005",  # 初星スペシャル青汁 (SSR)
        "pdrink_00-3-013",  # 初星スペシャル青汁X (SSR)
        "pdrink_00-3-001",  # 初星ホエイプロテイン (SSR)
        "pdrink_01-3-004",  # 初星ブーストエナジー (SSR)
        "pdrink_00-2-010",  # センブリソーダ (SR T0)
    }
)

ONE_TIME_FINISHER_CARDS = frozenset(
    {
        "p_card-01-act-2_033",  # 飛躍（レッスン中1回大刀）
        "p_card-01-act-1_020",  # ハイタッチ+/++（レッスン中1回2倍集中大刀）
        "p_card-02-act-1_004",  # 元気な挨拶+
        "p_card-01-act-2_062",  # 大声援+
        "p_card-01-ido-3_071",  # バスに揺られて（レッスン中1回 2×集中大刀，带[028]双发严禁在Vi/Da白烧！）
        "p_card-01-ido-1_063",  # 初めてのたのしみ（レッスン中1回固有打分卡）
        "p_card-01-ido-2_026",  # 初めてのたのしみ（异编号兼容）
        "p_card-01-act-1_069",  # パンプアップ（レッスン中1回打分卡）
        "p_card-01-act-2_061",  # 破竹の勢い（レッスン中1回高倍率打分卡）
    }
)

_EXILE_CID_CACHE: dict[str, bool] = {}
_CARD_MASTER_NAME_CACHE: dict[str, str] = {}
_ITEM_MASTER_NAME_CACHE: dict[str, str] = {}


def _is_exile_cid(cid: str) -> bool:
    """判断技能卡主数据是否为『レッスン中1回』（打出后移入 lost 除外区，不留在洗牌循环）。"""
    if not cid:
        return False
    hit = _EXILE_CID_CACHE.get(cid)
    if hit is not None:
        return hit
    if cid in (CID_YUME, CID_ADLIB) or cid in NON_EXILE_FILLER_CIDS:
        _EXILE_CID_CACHE[cid] = False
        return False
    res = True
    try:
        from hiro import master

        row = next(
            iter(master.rows("SELECT playMovePositionType FROM ProduceCard WHERE id = ? AND upgradeCount = 0", cid)),
            None,
        )
        if row and row[0]:
            res = "Lost" in str(row[0])
    except Exception:  # noqa: BLE001
        pass
    _EXILE_CID_CACHE[cid] = res
    return res


def _resolve_master_card_name(cid: str) -> str:
    if not cid:
        return ""
    if cid in _CARD_MASTER_NAME_CACHE:
        return _CARD_MASTER_NAME_CACHE[cid]
    from hiro.brain.tops import CARD_NAME_TO_ID

    for nm, mid in CARD_NAME_TO_ID.items():
        if mid == cid:
            _CARD_MASTER_NAME_CACHE[cid] = nm
            return nm
    try:
        from hiro import master

        row = next(iter(master.rows("SELECT name FROM ProduceCard WHERE id = ? AND upgradeCount = 0", cid)), None)
        if row and row[0]:
            nm = str(row[0])
            _CARD_MASTER_NAME_CACHE[cid] = nm
            return nm
    except Exception:  # noqa: BLE001
        pass
    return cid


def _resolve_master_item_name(pid: str) -> str:
    if not pid:
        return ""
    if pid in _ITEM_MASTER_NAME_CACHE:
        return _ITEM_MASTER_NAME_CACHE[pid]
    from hiro.brain.tops import PITEM_NAME_TO_ID

    for nm, mid in PITEM_NAME_TO_ID.items():
        if mid == pid:
            _ITEM_MASTER_NAME_CACHE[pid] = nm
            return nm
    try:
        from hiro import master

        row = next(iter(master.rows("SELECT name FROM ProduceItem WHERE id = ?", pid)), None)
        if row and row[0]:
            nm = str(row[0])
            _ITEM_MASTER_NAME_CACHE[pid] = nm
            return nm
    except Exception:  # noqa: BLE001
        pass
    return pid


_CUSTOM_TABLES_CACHE: tuple[dict[str, list[str]], dict[str, list[str]], dict[str, str]] | None = None


def _load_custom_lookup_tables() -> tuple[dict[str, list[str]], dict[str, list[str]], dict[str, str]]:
    """加载 (RefineProduceCardCustomizeGroup, ProduceCard默认定制表, GrowEffectId->RefineCustomId) 供存档精确解析。"""
    global _CUSTOM_TABLES_CACHE
    if _CUSTOM_TABLES_CACHE is not None:
        return _CUSTOM_TABLES_CACHE
    refine_groups: dict[str, list[str]] = {}
    base_groups: dict[str, list[str]] = {}
    grow_to_custom: dict[str, str] = {}
    try:
        import hiro.sim  # noqa: F401

        from gakumas_exam.master import load as load_master  # pyright: ignore[reportMissingImports]

        em = load_master()
        try:
            for r in em.table("RefineProduceCardCustomizeGroup"):
                if str(r.get("id", "")).endswith("plan1") and r.get("produceCardId"):
                    refine_groups[str(r["produceCardId"])] = list(r.get("produceCardCustomizeIds") or [])
        except Exception:  # noqa: BLE001
            pass
        for r in em.table("ProduceCard"):
            cid = r.get("id")
            if cid and int(r.get("upgradeCount") or 0) == 0:
                base_groups[str(cid)] = list(r.get("produceCardCustomizeIds") or [])
        for r in em.table("ProduceCardCustomize"):
            cz_id = str(r.get("id") or "")
            if "refine_plan1" in cz_id:
                gids = list(r.get("produceCardGrowEffectIds") or [])
                if len(gids) == 1:
                    grow_to_custom.setdefault(str(gids[0]), cz_id)
                for gid in gids:
                    if "022" in cz_id or "027" in cz_id or "028" in cz_id or "031" in cz_id or "045" in cz_id:
                        grow_to_custom.setdefault(str(gid), cz_id)
    except Exception:  # noqa: BLE001
        pass
    _CUSTOM_TABLES_CACHE = (refine_groups, base_groups, grow_to_custom)
    return _CUSTOM_TABLES_CACHE


def _decode_card_customizations(
    cid: str,
    customize_counts: list[int] | None,
    affect_grows: list[str] | None = None,
    explicit_customs: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """从存档卡记录还原 customizations: [{'id': 'p_card_custom-...', 'count': n}]。"""
    out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for x in explicit_customs or []:
        cz_id = x.get("id") or x.get("produceCardCustomizeId")
        cnt = int(x.get("count") or x.get("customizeCount") or 0)
        if cz_id and cnt > 0:
            out.append({"id": str(cz_id), "count": cnt})
            seen_ids.add(str(cz_id))

    counts = [int(v) for v in (customize_counts or [])]
    if any(v > 0 for v in counts):
        refine_groups, base_groups, _ = _load_custom_lookup_tables()
        ref_ids = refine_groups.get(cid) or []
        base_ids = base_groups.get(cid) or []
        if ref_ids and len(counts) == len(ref_ids):
            id_list = ref_ids
        elif base_ids and len(counts) == len(base_ids):
            id_list = base_ids
        elif ref_ids:
            id_list = ref_ids
        else:
            id_list = base_ids
        for cz_id, cnt in zip(id_list, counts):
            if cnt > 0 and cz_id not in seen_ids:
                out.append({"id": str(cz_id), "count": int(cnt)})
                seen_ids.add(str(cz_id))

    if affect_grows:
        _, _, grow_to_custom = _load_custom_lookup_tables()
        for gid in affect_grows:
            cz_id = grow_to_custom.get(str(gid))
            if cz_id and cz_id not in seen_ids:
                out.append({"id": cz_id, "count": 1})
                seen_ids.add(cz_id)
    return out


# ================================================================
# 1-Step Rust Probe 固定套路宏策略（克服裸 GNRPA 在 80~200 步长链上的随机短视）
# ================================================================
ZEKKO_TURN_DURS: dict[str, tuple[int, int, int, int]] = {
    CID_SHISEN: (4, 5, 6, 7),
    "p_card-01-men-2_034": (3, 4, 5, 6),  # 演出計画
    "p_card-01-act-1_036": (3, 4, 4, 4),  # エキサイト
    "p_card-01-act-3_010": (3, 4, 4, 4),  # 魅惑のパフォーマンス
}


def _zekko_remaining_turns(rx) -> int:
    """读取当前『絶好調』（ParameterBuffMultiplePerTurnStatusEffect）剩余回合数。"""
    try:
        st = json.loads(rx.export_json()).get("status") or {}
        best = 0
        for ef in st.get("effects") or []:
            if ef.get("cls") == "ParameterBuffMultiplePerTurnStatusEffect":
                best = max(best, int(ef.get("turn") or 0))
        return best
    except Exception:  # noqa: BLE001
        return 0


def _total_zekko_reach(rx, all_live_guids: list[str], cur_zek_rem: int | None = None) -> int:
    """计算当前已生效『絶好調』+ 手牌/山札/捨札中尚未打出的『絶好調』卡总覆盖回合数。"""
    tot = _zekko_remaining_turns(rx) if cur_zek_rem is None else cur_zek_rem
    for g in all_live_guids:
        cid, up, _ = rx.card_info(g)
        durs = ZEKKO_TURN_DURS.get(cid)
        if durs is not None:
            tot += durs[min(max(0, int(up)), len(durs) - 1)]
    return tot


def _has_zekko_active(rx) -> bool:
    try:
        return "ParameterBuffMultiplePerTurnStatusEffect" in rx.export_json()
    except Exception:  # noqa: BLE001
        return False


def loop_scorer_id(state: TopsRunState | None) -> str:
    if has_memory_step(state):
        return "p_card-01-act-1_002"
    # Run33 S6 T7、T8 仅余回忆飞跃却按一次性牌跳过。仅对确认可循环的
    # 单张飞跃启用，避免把同名普通卡当作可循环牌。
    if (
        state is not None
        and state.section >= 5
        and not state.in_lesson_phase
        and not state.has_card("アドリブ")
        and has_single_memory_leap(state)
    ):
        return "p_card-01-act-2_033"
    return CID_ADLIB


def _order_grave_for_dragon(rx, scorer_id: str = CID_ADLIB) -> None:
    """将公开无序的捨札按当前最优『龍の置物（紫）』检索优先级排序（不碰未知山札），使 Rust 内部推演贴合真实检索。"""
    grave = list(rx.zone("grave"))
    if len(grave) <= 1:
        return
    hp = int(rx.stamina)
    need80 = math.ceil(max(1, int(rx.max_stamina)) * 0.80)
    turn = int(rx.current_turn)
    rem = max(1, int(rx.limit_turn) - turn + 1)
    tt = list(rx.turn_types)
    is_vo = (tt[turn - 1] == 1) if 1 <= turn <= len(tt) else True

    def key_fn(g: str) -> float:
        cid = rx.card_info(g)[0]
        if cid == CID_YUME:
            return -1160.0 if (hp >= need80 or (rem >= 2 and not is_vo)) else -180.0
        if cid == scorer_id:
            return -1080.0 if (is_vo and rem == 1) else -880.0
        if cid in (CID_NEGAI, CID_HOGURERU, "p_card-01-men-2_034"):
            return -1040.0
        if cid == CID_SHISEN and rem <= 8:
            return -1010.0
        if cid == CID_ALPHA:
            return -900.0
        return -400.0

    grave.sort(key=key_fn)
    rx.set_zone("grave", grave)


def _order_dragon_before_5th_alpha(rx, scorer_id: str = CID_ADLIB) -> None:
    """在推演世界即将打出第 5/10/15 张適応力α 时，精确模拟实机『龍の置物（紫）』从捨札∪山札[1:]挑最优先卡回手（而非 Rust 默认抽 deck[0]）。"""
    deck = list(rx.zone("deck"))
    grave = list(rx.zone("grave"))
    hand = list(rx.zone("hand"))
    hand_cids = {rx.card_info(g)[0] for g in hand}
    hp = int(rx.stamina)
    max_hp = max(1, int(rx.max_stamina))
    need80 = math.ceil(max_hp * 0.80)
    turn = int(rx.current_turn)
    rem = max(1, int(rx.limit_turn) - turn + 1)
    tt = list(rx.turn_types)
    is_vo = (tt[turn - 1] == 1) if 1 <= turn <= len(tt) else True
    natural_draw = rx.card_info(deck[0])[0] if deck else None
    all_guids = hand + deck + grave
    z_reach = _total_zekko_reach(rx, all_guids)

    prio: list[str] = []
    if ((hp >= need80) or (rem >= 2 and (not is_vo or hp + (max_hp * 20 // 100) >= need80))) and (
        CID_YUME not in hand_cids and natural_draw != CID_YUME
    ):
        prio.append(CID_YUME)
    if "p_card-01-men-2_034" not in hand_cids and natural_draw != "p_card-01-men-2_034":
        prio.append("p_card-01-men-2_034")
    if CID_NEGAI not in hand_cids and natural_draw != CID_NEGAI and (hp >= 18 or int(rx.block) >= 6):
        prio.append(CID_NEGAI)
    if z_reach >= rem and CID_SHISEN not in hand_cids and natural_draw != CID_SHISEN:
        prio.append(CID_SHISEN)
    if is_vo and rem == 1 and scorer_id not in hand_cids:
        prio.append(scorer_id)
    prio.append(CID_ALPHA)
    prio.append(scorer_id)

    found_g = None
    for t_cid in prio:
        for g in list(grave):
            if rx.card_info(g)[0] == t_cid:
                found_g = g
                grave.remove(g)
                break
        if found_g is not None:
            break
        if len(deck) >= 2:
            for g in deck[1:]:
                if rx.card_info(g)[0] == t_cid:
                    found_g = g
                    deck.remove(g)
                    break
            if found_g is not None:
                break
    if found_g is not None:
        if deck:
            deck.insert(1, found_g)
        else:
            grave.insert(0, found_g)
        rx.set_zone("deck", deck)
        rx.set_zone("grave", grave)


def _free_sleep_action(rx, action, key, sleep_keys, unblocked):
    # Run36 44348：有追加行动时，套路选眠气却被过滤，后续搜索提前用了视线和三杯苹果。
    if not action or action[0] != "play" or key not in sleep_keys or key not in unblocked:
        return False
    hand = list(rx.zone("hand"))
    idx = int(action[1])
    if not 0 <= idx < len(hand) or rx.card_info(hand[idx])[0] != CID_SLEEP:
        return False
    probe = rx.clone()
    probe.step(action)
    probe.advance()
    return (
        not probe.ended
        and probe.current_turn == rx.current_turn
        and probe.remaining_actions >= 1
        and probe.stamina >= rx.stamina
    )


def _lone_sleep_key(state, available_keys: set[str], max_hp: int) -> str | None:
    """Run26 S6 帧 27106：满血空过没有收益，清掉唯一的眠气可避免下回合再抽。"""
    if max_hp <= 0 or state.hp != max_hp or (state.remaining_turns or 0) <= 1:
        return None
    if len(state.hand or []) != 1:
        return None
    card = state.hand[0]
    key = f"play:{card.slot}"
    if card.card_id == CID_SLEEP and card.available and available_keys == {"skip", key}:
        return key
    return None


def _safe_vo_chain(state: BattleState, chosen: str, legal: set[str], scorer: str, max_hp: int) -> list[str]:
    """Run28 S6 30801：末两次 Vo 不先用即兴收尾，优先无损追加行动。"""
    if (
        state.remaining_turns not in (1, 4)
        or not max_hp
        or state.hp is None
        or state.hp * 5 < max_hp * 4
        or int(state.genki or 0) < 5
    ):
        return []
    plays = {f"play:{c.slot}": c for c in state.hand if c.available and f"play:{c.slot}" in legal}
    if chosen not in plays or plays[chosen].card_id != scorer:
        return []
    return [key for cid in (CID_YUME, CID_ALPHA) for key, c in plays.items() if c.card_id == cid]


def _prefer_solo_leap(state, scorer, macro_key, search_key, m_eval, g_eval):
    # Run35 42174：两边都没过线，跳过的中位优势小于飞跃首段分，且低分尾部更差。
    if (
        scorer != "p_card-01-act-2_033"
        or search_key != "skip"
        or state.remaining_turns not in (1, 4)
        or len(state.hand or []) != 1
        or not state.max_hp
        or state.hp != state.max_hp
        or (state.genki or 0) < 5
    ):
        return False
    c = state.hand[0]
    return bool(
        c.available
        and c.card_id == scorer
        and macro_key == f"play:{c.slot}"
        and m_eval[0] == g_eval[0] == 0
        and m_eval[2] >= g_eval[2]
        and 0 < g_eval[1] - m_eval[1] <= (c.badge_score or 0)
    )


def _prefer_play_over_tied_drink(section, is_lesson, remaining, macro_key, search_key, m_eval, g_eval, border):
    # Run32 S2 35439：末回合两种打法都得34027，保留苹果拿铁。
    return (
        not is_lesson
        and section < 10
        and remaining == 1
        and border > 0
        and macro_key.startswith("drink:")
        and search_key.startswith("play:")
        and m_eval == g_eval
        and g_eval[0] == 1
        and g_eval[2] > border
    )


def _prefer_final_chain(state: BattleState, macro_key: str, search_key: str) -> bool:
    """末回合保留能得分且追加行动的出牌，避免先出深呼吸结束考试。"""
    if state.remaining_turns != 1 or not state.max_hp or state.hp is None:
        return False
    cards = {f"play:{c.slot}": c for c in state.hand if c.available}
    chain, other = cards.get(macro_key), cards.get(search_key)
    return bool(
        chain
        and other
        and other.card_id == "p_card-01-men-1_008"
        and not other.badge_score
        and chain.card_id in (CID_YUME, CID_ALPHA)
        and (chain.badge_score or 0) > 0
        and state.hp * 5 >= state.max_hp * 4
    )


def macro_policy_action(rx, *, section: int = 10, is_lesson: bool = False, scorer_id: str = CID_ADLIB) -> tuple:
    """TOPS 1-Step Rust Probe 固定套路宏策略（微秒级一步预演，零误断回合、零適応力α误除外，S1~S9 达标后自动控血收手）。"""
    acts = [tuple(a) for a in rx.legal_actions()]
    if not acts:
        return ("end",)
    if len(acts) == 1:
        return acts[0]

    play_acts = [a for a in acts if a[0] == "play"]
    drink_acts = [a for a in acts if a[0] == "drink"]
    if not play_acts and not drink_acts:
        return acts[0]

    turn = int(rx.current_turn)
    limit_turn = int(rx.limit_turn)
    rem_turns = max(1, limit_turn - turn + 1)
    hp = int(rx.stamina)
    max_hp = max(1, int(rx.max_stamina))
    need_hp80 = math.ceil(max_hp * 0.80)
    genki = int(rx.block)
    cur_score = int(rx.score)
    cur_focus = int(rx.lesson_buff)

    turn_types = list(rx.turn_types)
    cur_attr = turn_types[turn - 1] if 1 <= turn <= len(turn_types) else 1
    next_attr = turn_types[turn] if 1 <= turn < len(turn_types) else 1
    is_vo = is_lesson or (cur_attr == 1)
    next_is_vo = next_attr == 1
    is_late_vo = is_vo and rem_turns <= 4
    is_final_vo = is_vo and rem_turns == 1

    hand_guids = list(rx.zone("hand"))
    playable_slots = {int(a[1]): a for a in play_acts}
    hand_cards = []
    for idx, g in enumerate(hand_guids):
        if idx in playable_slots:
            cid, up, _ = rx.card_info(g)
            hand_cards.append((idx, cid, up, playable_slots[idx]))
    hand_cids = {cid for _, cid, _, _ in hand_cards}
    drinks = list(rx.drinks)
    all_live_guids = list(hand_guids) + list(rx.zone("deck")) + list(rx.zone("grave"))
    has_loop_scorer = any(rx.card_info(g)[0] == scorer_id for g in all_live_guids)
    cur_zek_rem = _zekko_remaining_turns(rx) if (not is_lesson) else 0
    zekko_active = cur_zek_rem > 0
    shisen_ready = is_lesson or (_total_zekko_reach(rx, all_live_guids, cur_zek_rem) >= rem_turns)

    # ---- 饮料策略
    if drink_acts and not is_lesson:
        need_shield = (hp < need_hp80) or (hp <= need_hp80 + 2 and genki < 4)
        if need_shield and (CID_YUME in hand_cids or CID_OMOIDE in hand_cids or hp <= 16 or section <= 6):
            for a in drink_acts:
                did = drinks[int(a[1])] if int(a[1]) < len(drinks) else ""
                if did in HEAL_DRINK_IDS:
                    probe = rx.clone()
                    probe.step(a)
                    probe.advance()
                    if (hp < need_hp80 and int(probe.stamina) > hp) or (
                        hp >= need_hp80 and (int(probe.stamina) > hp or int(probe.block) > genki)
                    ):
                        return a
        # TOPS 专属ラテ/黒酢饮料精准释放时机：手牌有夢+(>=80%HP)/魅惑の視線(窗口内)/演出計画/願いの力时先打关键Buff牌，且α爆发饮料留给 T9/T12 高集中 Vo 爆发（或 T6 已开絶好調且集中>=55）！
        has_priority_buff_card = (
            (CID_YUME in hand_cids and hp >= need_hp80)
            or "p_card-01-men-2_034" in hand_cids
            or CID_NEGAI in hand_cids
            or (CID_SHISEN in hand_cids and shisen_ready)
        )
        vo_alpha_drink_ready = is_vo and (rem_turns <= 4 or (rem_turns <= 7 and zekko_active and cur_focus >= 55))
        tops_cond_drinks = {
            "pdrink_01-1-012",
            "pdrink_01-1-013",
            "pdrink_01-2-011",
            "pdrink_01-3-012",
            "pdrink_01-3-014",
            "pdrink_01-2-012",
            "pdrink_01-3-015",
        }
        if not has_priority_buff_card:
            for a in drink_acts:
                did = drinks[int(a[1])] if int(a[1]) < len(drinks) else ""
                if did in (
                    "pdrink_01-1-012",
                    "pdrink_01-2-011",
                ):  # アップルラテ / ヘーゼルナッツラテ：留到 T9/T12 高集中 Vo 爆发！
                    if vo_alpha_drink_ready:
                        return a
                elif (
                    did == "pdrink_01-1-013"
                ):  # ピーチラテ（全手牌弃换）：仅手牌既无夢+也无適応力α且手牌>=2张卡手时换牌，绝不在有α时误丢手牌α！
                    if (
                        len(hand_guids) >= 2
                        and CID_YUME not in hand_cids
                        and CID_ALPHA not in hand_cids
                        and len(rx.zone("deck")) + len(rx.zone("grave")) > 0
                    ):
                        return a
                elif (
                    did == "pdrink_01-3-012"
                ):  # 初星黒酢：山札/捨札检索 1 张回手 + 下 2 张 0 耗血（手牌满5张时禁喝防吞牌！）
                    if len(hand_guids) < 5 and hp >= need_hp80 and CID_YUME not in hand_cids:
                        return a
                elif did in (
                    "pdrink_01-3-014",
                    "pdrink_01-2-012",
                ):  # キャラメルラテ(次数+1) / アーモンドラテ(集中+3)：仅高集中 Vo 回合手牌有 α 时喝！
                    if vo_alpha_drink_ready and CID_ALPHA in hand_cids:
                        return a
                elif did == "pdrink_01-3-015":  # バニララテ：手牌未满(<5张)时从除外区捞 1 张適応力α回手续连！
                    if (
                        len(hand_guids) < 5
                        and vo_alpha_drink_ready
                        and any(rx.card_info(g)[0] == CID_ALPHA for g in rx.zone("lost"))
                    ):
                        return a
                elif did == "pdrink_01-3-002":  # 厳選初星マキアート：永续每回合末集中+1，尽早喝满12回合收益！
                    return a
        if not has_priority_buff_card and (is_late_vo or (section <= 6 and is_vo and rem_turns <= 4)):
            for a in drink_acts:
                did = drinks[int(a[1])] if int(a[1]) < len(drinks) else ""
                if did in tops_cond_drinks:
                    continue
                if did in ZEKKO_DRINK_IDS:
                    if not zekko_active or is_final_vo:
                        return a
                    continue
                if did not in HEAL_DRINK_IDS or hp < need_hp80:
                    return a

    alpha_in_hand = sum(1 for _, cid, _, _ in hand_cards if cid == CID_ALPHA)
    has_negai_in_hand = CID_NEGAI in hand_cids

    best_score = -1e12
    best_act: tuple = ("end",) if ("end",) in acts else acts[0]

    for _, cid, up, act in hand_cards:
        probe = rx.clone()
        probe.step(act)
        probe.advance()
        ends_turn = bool(probe.ended) or (int(probe.current_turn) > turn)
        after_hp = int(probe.stamina)
        after_focus = int(probe.lesson_buff)
        score_gain = int(probe.score) - cur_score
        focus_gain = after_focus - cur_focus
        keeps_hp80 = after_hp >= need_hp80

        if cid == CID_SLEEP:
            # 眠気是 レッスン中1回：仅在有额外使用数（不结束回合）时顺手免费除外净化牌库，绝不白耗回合！
            if not ends_turn:
                s = 1620.0
            else:
                continue
        elif not ends_turn:
            if cid == CID_YUME:
                s = 2120.0 if (hp >= need_hp80 or after_hp > hp) else 1550.0
            elif cid in (CID_JUUNAN, CID_SEKKYOKU):
                s = 1960.0
            elif cid == CID_KOKUMIN:
                if (
                    has_negai_in_hand
                    or "p_card-01-men-2_034" in hand_cids
                    or CID_TENSHIN in hand_cids
                    or (turn >= 3 and CID_HOGURERU in hand_cids)
                ):
                    s = 2050.0
                elif CID_YUME in hand_cids and (
                    turn >= 4
                    or not any(rx.card_info(g)[0] == CID_NEGAI for g in list(rx.zone("deck")) + list(rx.zone("grave")))
                ):
                    s = 2040.0
                elif turn >= 4:
                    # T4 起绝不把『国民的アイドル』憋在手牌/弃牌卡死 2 卡永动循环！立刻打出翻倍当回合最强卡并自我除外！
                    s = 1925.0
                else:
                    s = -50.0
            elif (
                cid == "p_card-01-men-2_034"
            ):  # 演出計画+（永续アクティブ出牌固定元気+2 & 絶好調4T，先开才能让后续每张Active白嫖+2甲！）
                s = 2090.0
            elif cid == CID_NEGAI:
                s = 2050.0
            elif cid in (
                CID_KANBAN,
                "p_card-01-ido-3_075",
            ):  # 正確無比な看板づくり（開幕手札 + 好調5T + 使用数+1 + 触发輝き！）
                s = 1990.0
            elif cid == CID_HOGURERU:
                s = 1980.0
            elif cid == CID_SENREN:
                s = 1942.0
            elif cid == CID_KOUYOU:
                s = 1920.0
            elif cid in (CID_OMOIDE, CID_KATASHITE):
                s = 1960.0
            elif cid == CID_SHISEN:
                # 精确累计絶好調覆盖回合：演出計画+(4T)+魅惑の視線+(5T)=9T 可从 T4 (rem=9) 无缝覆盖到 T12 Vo！
                if is_lesson:
                    s = 1940.0 if not zekko_active else 1720.0
                elif shisen_ready or (hp <= 4 and genki == 0 and turn >= 4):
                    s = 1950.0 if not zekko_active else 1920.0
                else:
                    s = -100.0
            elif cid == "p_card-01-act-3_029" and not is_lesson:
                # 成就+（好調 7T，9费高耗血）：不结束回合时只要守住健康血线即可除外滤牌，严禁无甲砸穿 80% 线！
                s = 1865.0 if (keeps_hp80 or after_hp >= hp or (rem_turns <= 7 and after_hp >= 18)) else -80.0
            elif cid in ("p_card-01-act-1_036", "p_card-01-act-3_010") and not is_lesson:
                # エキサイト / 魅惑のパフォーマンス（一次性除外型絶好調3~4T）：有额外使用数时随时开出累加絶好調并自我除外滤牌！
                s = 1912.0 if (not zekko_active or rem_turns <= 9) else 1760.0
            elif cid in (CID_SHIKIRI, CID_RENSHUU):
                s = 1260.0 if alpha_in_hand == 0 else 1120.0
            elif cid == CID_SHUTAI:
                if is_lesson and turn >= 3 and (hp >= 16 or genki >= 5):
                    s = 1850.0
                elif (
                    rem_turns <= 5
                    and (is_vo or next_is_vo)
                    and (alpha_in_hand == 0 or is_vo)
                    and (hp >= 18 or genki >= 5 or is_final_vo)
                ):
                    s = 1890.0
                else:
                    s = -100.0
            elif cid == CID_ALPHA:
                if is_lesson:
                    if cur_focus < 4 and after_hp < 8 and rem_turns > 3:
                        s = 110.0
                    elif after_hp >= 4 or genki > 0:
                        s = 1850.0
                    else:
                        s = 80.0
                elif is_final_vo:
                    s = 1865.0
                elif is_vo:
                    s = 1855.0 if (after_hp >= 3 or genki > 0) else 1200.0
                else:
                    # 試験非 Vo（Vi/Da）回合適応力α铁律：
                    # 1) HP≥80% 时保护 80% 线（有甲0掉血或手牌有夢+可立即回满时继续抽穿）；
                    # 2) 关键修复：若当前已经 <80% 且手牌无夢+，必须继续打 α（after_hp >= 15）过牌捞夢+/演出計画+并触发龍紫，绝不可卡死连 SKIP！
                    can_yume_recover = (CID_YUME in hand_cids) and (after_hp >= need_hp80 - 6)
                    already_below80_recovering = (hp < need_hp80) and (CID_YUME not in hand_cids) and (after_hp >= 15)
                    if keeps_hp80 or after_hp >= hp or can_yume_recover or already_below80_recovering:
                        s = 1780.0
                    else:
                        s = 80.0
            elif cid == scorer_id:
                s = 1880.0 if is_late_vo else (1680.0 if (keeps_hp80 or after_hp >= hp) else 1280.0)
            elif cid in ONE_TIME_FINISHER_CARDS and (up >= 1 or cid != "p_card-01-act-1_020"):
                # 关键修复：已有可循环核心『アドリブ+』时，趁额外使用数提前除外『飛躍++』/『ハイタッチ++』滤空牌库（32种子消融验证中位分 102k→270k，max 807k）！
                # 若尚无『アドリブ+』，仍留到 Vo 爆发回合！
                if is_vo and rem_turns <= 7:
                    s = 1875.0
                elif is_lesson and rem_turns <= 3:
                    s = 1650.0
                elif has_loop_scorer and (not is_lesson) and (keeps_hp80 or after_hp >= hp or after_hp >= 15):
                    s = 1820.0
                else:
                    s = 75.0
            elif cid in ONE_TIME_GROWTH_CARDS:
                s = 1840.0 if keeps_hp80 else 1580.0
            else:
                s = 1600.0 + min(150.0, focus_gain * 5.0 + score_gain * 1e-5)
                if not keeps_hp80 and after_hp < hp and not is_late_vo:
                    s -= 250.0
        else:
            if is_final_vo and not is_lesson:
                if cid == CID_YUME and score_gain <= 0:
                    s = 130.0
                else:
                    s = 500.0 + score_gain * 1e-3 + (250.0 if cid == scorer_id else 0.0)
            elif is_late_vo and not is_lesson:
                if cid == CID_YUME and hp < need_hp80 and after_hp >= need_hp80:
                    s = 1150.0
                elif cid == CID_YUME and score_gain <= 0:
                    s = 130.0
                else:
                    s = 650.0 + score_gain * 1e-3 + (250.0 if cid == scorer_id else 0.0)
            elif is_lesson:
                # レッスン在达标 PERFECT 前优先铺元気/集中/好調，低血量时禁为几十点微弱分榨干最后体力
                genki_gain = max(0, int(probe.block) - genki)
                hp_spent = max(0, hp - after_hp)
                if cid == CID_NEGAI:
                    s = 940.0
                elif cid == CID_HOGURERU and turn >= 3:
                    s = 930.0
                elif cid == CID_SENREN:
                    s = 920.0
                elif cid == CID_YUME and after_hp > hp:
                    s = 910.0
                elif (
                    hp <= 12
                    and hp_spent > 0
                    and after_hp < 4
                    and rem_turns > 2
                    and score_gain < 220
                    and focus_gain <= 0
                ):
                    s = 95.0
                else:
                    s = (
                        650.0
                        + score_gain * 2.0
                        + focus_gain * 28.0
                        + genki_gain * (22.0 if hp <= 18 else 10.0)
                        - hp_spent * (18.0 if hp <= 14 else 4.0)
                    )
            else:
                # 低血量（HP<80%）第一优先打『あなたがくれた夢+』回血重返 ≥80% 永动线！
                if cid == CID_YUME and hp < need_hp80 and after_hp > hp:
                    s = 1280.0
                elif cid == "p_card-01-men-2_034":  # 演出計画+（永续アクティブ固定元気+2！）
                    s = 1200.0
                elif cid == CID_NEGAI:
                    s = 1140.0 if after_hp >= 10 else 760.0
                elif cid == CID_SHISEN:
                    s = 1090.0 if shisen_ready else -100.0
                elif cid == CID_HOGURERU:
                    s = 1040.0 if turn >= 3 else -50.0
                elif cid == CID_SENREN:
                    s = 1020.0
                elif cid == CID_SHUTAI:
                    s = 915.0 if (rem_turns <= 5 and next_is_vo and (hp >= 20 or genki >= 5)) else -100.0
                elif cid == "p_card-01-act-3_029":
                    s = 980.0 if (keeps_hp80 or after_hp >= hp or after_hp >= 14) else -80.0
                elif cid in ("p_card-01-act-1_036", "p_card-01-act-3_010"):
                    # エキサイト / 魅惑のパフォーマンス（一次性除外型絶好調3~4T）：无絶好調时前中期即可接力桥接、或中后段累加覆盖 Vo 回合！
                    s = 950.0 if ((not zekko_active or rem_turns <= 8) and after_hp >= 12) else 90.0
                elif cid in (CID_OMOIDE, CID_KATASHITE, CID_TENSHIN):
                    s = 980.0 if (keeps_hp80 or after_hp >= 18) else 720.0
                elif cid in ONE_TIME_GROWTH_CARDS:
                    s = 940.0 if (keeps_hp80 or after_hp >= 14 or is_vo) else 95.0
                elif cid == CID_YUME:
                    s = 910.0 if after_hp > hp else 300.0
                elif cid == scorer_id:
                    s = 820.0 if (is_vo or keeps_hp80 or after_hp >= hp or after_hp >= 14) else 95.0
                elif cid in ONE_TIME_FINISHER_CARDS and (up >= 1 or cid != "p_card-01-act-1_020"):
                    if is_vo and rem_turns <= 7:
                        s = 920.0 + score_gain * 1e-2
                    elif has_loop_scorer and (keeps_hp80 or after_hp >= hp or after_hp >= 12):
                        s = 965.0
                    else:
                        s = 70.0
                else:
                    if (not is_vo and after_hp < 12 and after_hp < hp and focus_gain <= 4) or (
                        not is_vo and after_hp < 7 and after_hp < hp
                    ):
                        s = 80.0
                    else:
                        s = (
                            600.0 + (score_gain * 1e-2 if is_vo else 0.0)
                            if (is_vo or keeps_hp80 or genki >= 3 or after_hp >= 12)
                            else 90.0
                        )

        # T1~T11 全程快速出清滤牌铁律：守住夢+ 80% 血线的前提下，优先把『レッスン中1回』过渡/功能牌打掉进除外区（顺手产[001]α抽空牌库成2卡永动）；
        # 非 Vo 回合严禁为了打不消失杂牌（準備運動等）跌破 80%（27/33）血线或抢占未除外功能牌的出清回合！
        if (
            not is_lesson
            and not is_vo
            and cid != scorer_id
            and cid in NON_EXILE_FILLER_CIDS
            and not keeps_hp80
            and after_hp < hp
        ):
            s = min(s, 75.0)
        elif (not is_lesson and rem_turns >= 2) or turn <= 6:
            if cid != scorer_id and cid in NON_EXILE_FILLER_CIDS:
                s -= 140.0
            elif (
                s >= 400.0
                and cid != CID_ALPHA
                and cid not in ONE_TIME_FINISHER_CARDS
                and cid not in (CID_SHISEN, CID_SHUTAI, "p_card-01-act-3_029")
                and _is_exile_cid(cid)
                and (keeps_hp80 or after_hp >= 18 or zekko_active)
            ):
                s += 95.0

        # 铁律：手牌同时有『あなたがくれた夢+』且当前 HP>=80% 时，严禁先打其他扣血牌跌破 80% 导致夢+断连！
        if not is_lesson and cid != CID_YUME and (CID_YUME in hand_cids) and (hp >= need_hp80) and (not keeps_hp80):
            s -= 850.0
        # 非 Vo 回合绝不把体力打穿至 <7（留足 Vo 回合爆发与夢+回血启动血量），而 Vo 回合全力放行爆发！
        if (
            not is_lesson
            and not is_vo
            and after_hp < 7
            and after_hp < hp
            and cid
            not in (
                CID_YUME,
                CID_SHISEN,
                CID_NEGAI,
                "p_card-01-men-2_034",
            )
        ):
            s = min(s, 75.0)

        # S7 实机 T6：飞跃结算后回合已结束，剩余两张适应力没能打出。
        # 高血量且有护盾时先用可追加行动的 α，保留飞跃收尾。
        if (
            not is_lesson
            and is_vo
            and section >= 6
            and cid == "p_card-01-act-2_033"
            and alpha_in_hand
            and hp >= need_hp80
            and genki >= 5
        ):
            s = min(s, 1100.0)

        if s > best_score:
            best_score = s
            best_act = act

    if best_score < 120.0 and ("end",) in acts:
        return ("end",)
    return best_act


def rollout_macro(
    rx, *, section: int, is_lesson: bool = False, max_steps: int = 380, scorer_id: str = CID_ADLIB
) -> int:
    """推演至终局，所有关卡都按实际模拟得分比较，过线后继续计分。"""
    sim = rx.clone()
    steps = 0
    alpha_cnt = 0
    dragon_turn = -1
    has_dragon = False
    try:
        items_raw = json.loads(sim.export_json()).get("items") or []
        has_dragon = any((x[0] if isinstance(x, (list, tuple)) else x) == "pitem_01-3-365-refine" for x in items_raw)
    except Exception:
        has_dragon = False
    while not sim.ended and steps < max_steps:
        sim.advance()
        if sim.ended:
            break
        if has_dragon and 3 <= int(sim.turn_card_play_count) <= 12:
            _order_grave_for_dragon(sim, scorer_id)
        act = macro_policy_action(sim, section=section, is_lesson=is_lesson, scorer_id=scorer_id)
        if act[0] == "play":
            hand = list(sim.zone("hand"))
            idx = int(act[1])
            if 0 <= idx < len(hand) and sim.card_info(hand[idx])[0] == CID_ALPHA:
                if has_dragon and (alpha_cnt + 1) % 5 == 0 and int(sim.current_turn) != dragon_turn:
                    _order_dragon_before_5th_alpha(sim, scorer_id)
                    dragon_turn = int(sim.current_turn)
                alpha_cnt += 1
        sim.step(act)
        steps += 1
    return int(sim.score)


def _sample_worlds(rx, n: int = 8, base_seed: int = 42, scorer_id: str = CID_ADLIB) -> list:
    """生成 n 个共享手牌/弃牌/除外/状态、仅随机洗混未知山札顺序的平行世界。"""
    worlds = []
    base_deck = list(rx.zone("deck"))
    for i in range(n):
        w = rx.clone()
        rng = random.Random(base_seed + i * 9973)
        shuffled = list(base_deck)
        rng.shuffle(shuffled)
        w.set_zone("deck", shuffled)
        _order_grave_for_dragon(w, scorer_id)
        worlds.append(w)
    return worlds


# ================================================================
# TopsExamStateSource（含修复后的 _probe_live_save 实时存档精确同步）
# ================================================================
def _apply_tops_ranking(raw: dict, rk: dict, target_score: int | None, *, npc_cap: int | None = None) -> None:
    # BattleState 与 rank_consistency 均从 1 开始。两人榜不沿用常规考试的多列对手。
    if rk.get("my_score") is not None:
        raw["my_score"] = rk["my_score"]
    elif rk.get("my_rank") == 2 and raw.get("my_score") is not None:
        # 过滤名次条后，通用 OCR 仍可能把同一条边框当作前导 1 写入 session。
        bounds = [int(v) for v in (rk.get("rival_score"), npc_cap) if v is not None]
        if bounds and int(raw["my_score"]) > min(bounds):
            raw["my_score"] = None
            raw.pop("my_score_read", None)
            raw.pop("my_score_votes", None)
    raw["my_rank_index"] = int(rk["my_rank"])
    rival = rk.get("rival_score")
    raw["npc_scores"] = [rival] if rival is not None else []
    raw["rank_line"] = rival if rival is not None else target_score


class TopsExamStateSource:
    """TOPS 专用 ExamStateSource：手牌槽位与画面严格 1:1 对应，兼容全部新 α 卡，并支持 LiveExam 精确存档校准。"""

    hand_from_plugin = False

    def __init__(self, run_state: TopsRunState):
        self.run_state = run_state
        self.profile = None
        self.state_save_path: Path | None = None
        self.target_score: int | None = None
        self.session = None
        self.exam_label = "tops-exam"
        self.is_lesson = False
        self.started_wall_t = 0.0
        self.lesson_clear_target: int | None = None
        self.lesson_perfect_target: int | None = None
        self.last_raw: dict[str, Any] = {}
        self.last_lesson_hud: dict[str, Any] = {}
        self.last_ranking: dict[str, Any] | None = None
        self.last_remaining_turns: int | None = None
        self._suspect_rem: int | None = None
        self._suspect_rem_hits: int = 0
        self._probed_save = False
        self._live_save_synced = False
        self._npc_caps: dict[int, int] = {}

    def npc_cap(self) -> int:
        """只缓存当前数据源的静态关卡上限，实时对手分每帧另读。"""
        from hiro.bench_bridge import tops

        section = max(1, min(10, int(self.run_state.section)))
        if section not in self._npc_caps:
            self._npc_caps[section] = int(tops.section(section, plan=self.run_state.plan).npc_max)
        return self._npc_caps[section]

    def confidence(self) -> str:
        return "screen"

    def begin(self, context: dict) -> None:
        self.exam_label = str(context.get("exam") or "tops-exam")
        self.is_lesson = "lesson" in self.exam_label
        self.profile = context.get("profile")
        self.target_score = context.get("target_score")
        self.session = context.get("session")
        self.started_wall_t = time.time()
        self.lesson_clear_target = None
        self.lesson_perfect_target = None
        self.last_raw = {}
        self.last_lesson_hud = {}
        self.last_ranking = None
        self.last_remaining_turns = None
        self._suspect_rem = None
        self._suspect_rem_hits = 0
        self._probed_save = False
        self._live_save_synced = False

    def consume_live_save_sync(self) -> bool:
        """若刚刚从实时存档同步了全新精确牌组，通知 TopsExamAdvisor 重建一次 Rust 引擎实例。"""
        if self._live_save_synced:
            self._live_save_synced = False
            return True
        return False

    def _probe_live_save(self) -> None:
        """探测 PlayCover 容器是否写出了新鲜的 ExamSaveData；兼容 Snapshot / last_playing / le._raw (ZONE_FIELDS)。"""
        if self._probed_save:
            return
        self._probed_save = True
        try:
            from gakumas_exam.snapshot import ZONE_FIELDS  # pyright: ignore[reportMissingImports]
            from hiro_private.live import LiveExam  # pyright: ignore[reportMissingImports]
        except Exception:  # noqa: BLE001
            return

        try:
            le = LiveExam(self.profile)
            snap = None
            try:
                snap = le.read()
            except Exception:  # noqa: BLE001
                # TOPS 的 produceId 不在 ('produce-007', 'produce-008') 时 snapshot.project 会抛 Unsupported，
                # 但此时 le._raw 已经被写入 {info.st_mtime_ns: raw}！
                snap = None

            if snap is None:
                snap = getattr(le, "last_playing", None)

            mtime_ns = 0
            obs: dict[str, Any] | None = None
            raw: dict[str, Any] | None = None
            raw_map = getattr(le, "_raw", None) or {}

            if snap is not None:
                mtime_ns = int(getattr(snap, "mtime_ns", 0) or 0)
                obs = getattr(snap, "observation", None)
                raw = raw_map.get(mtime_ns)
            elif raw_map:
                mtime_ns, raw = max(raw_map.items(), key=lambda kv: int(kv[0]))

            min_ns = int((self.started_wall_t - 15.0) * 1_000_000_000)
            if mtime_ns <= 0 or mtime_ns < min_ns:
                return

            cards: list[dict[str, Any]] = []
            # 1) 优先从 le._raw[mtime_ns] 按 ZONE_FIELDS + playingCard 提取完整物理牌与定制
            if isinstance(raw, dict):
                seen_guids: set[str] = set()
                raw_entries: list[dict[str, Any]] = []
                for zone_name, field_key in ZONE_FIELDS.items():
                    if zone_name in ("removed", "future", "past"):
                        continue
                    for entry in raw.get(field_key) or []:
                        if isinstance(entry, dict):
                            raw_entries.append(entry)
                pc = raw.get("playingCard")
                if isinstance(pc, dict) and (pc.get("_cardData") or {}).get("_id"):
                    raw_entries.append(pc)

                for entry in raw_entries:
                    guid = str(entry.get("_guid") or "")
                    if guid and guid in seen_guids:
                        continue
                    if guid:
                        seen_guids.add(guid)
                    cd = entry.get("_cardData") or {}
                    cid = cd.get("_id") or entry.get("produceCardId")
                    if not cid:
                        continue
                    up = int(cd.get("_upgradeCount", entry.get("_baseUpgradeCount", entry.get("upgradeCount", 0))) or 0)
                    custs = _decode_card_customizations(
                        str(cid),
                        cd.get("_customizeCountList"),
                        entry.get("_affectGrowEffectIdList"),
                        entry.get("customizes"),
                    )
                    cards.append(
                        {
                            "id": str(cid),
                            "name": _resolve_master_card_name(str(cid)),
                            "upgrade": up,
                            "customizations": custs,
                        }
                    )

                # 同步 P 道具、道具名、饮料与三属性倍率（千分比 -> 百分比）
                raw_items = [
                    str(it["_id"]) for it in (raw.get("itemList") or []) if isinstance(it, dict) and it.get("_id")
                ]
                if raw_items:
                    self.run_state.items = list(dict.fromkeys(raw_items))
                    self.run_state.item_names = [_resolve_master_item_name(it) for it in self.run_state.items]
                raw_drinks = [
                    str(dr["_id"])
                    for dr in (raw.get("drinkList") or [])
                    if isinstance(dr, dict) and dr.get("_id") and not dr.get("_isUsed")
                ]
                if raw_drinks or "drinkList" in raw:
                    self.run_state.drinks = raw_drinks[:3]
                vo_pm = int(raw.get("vocalBonusPermil") or 0)
                da_pm = int(raw.get("danceBonusPermil") or 0)
                vi_pm = int(raw.get("visualBonusPermil") or 0)
                if not self.is_lesson and vo_pm > 0 and da_pm > 0 and vi_pm > 0:
                    self.run_state.bonus_pct = [vo_pm / 10.0, da_pm / 10.0, vi_pm / 10.0]

            # 2) 回退从公开投影 snap.observation["cards"] / ["zones"] 提取
            if not cards and isinstance(obs, dict):
                obs_cards = obs.get("cards") or {}
                obs_zones = obs.get("zones") or {}
                seen_inst: set[str] = set()
                for z in ("hand", "deck", "grave", "lost", "hold", "playing"):
                    for inst in obs_zones.get(z) or []:
                        if inst in seen_inst or inst not in obs_cards:
                            continue
                        seen_inst.add(inst)
                        c_rec = obs_cards[inst]
                        cid = c_rec.get("card_id")
                        if not cid:
                            continue
                        up = int(c_rec.get("effective_upgrade", 0) or 0)
                        nat = c_rec.get("native") or {}
                        custs = _decode_card_customizations(
                            str(cid),
                            c_rec.get("customize_counts"),
                            nat.get("_affectGrowEffectIdList"),
                            c_rec.get("customizes"),
                        )
                        cards.append(
                            {
                                "id": str(cid),
                                "name": _resolve_master_card_name(str(cid)),
                                "upgrade": up,
                                "customizations": custs,
                            }
                        )
                obs_items = [
                    str(it["_id"]) for it in (obs.get("items") or []) if isinstance(it, dict) and it.get("_id")
                ]
                if obs_items:
                    self.run_state.items = list(dict.fromkeys(obs_items))
                    self.run_state.item_names = [_resolve_master_item_name(it) for it in self.run_state.items]
                if isinstance(obs.get("drinks"), list):
                    obs_drinks = [
                        str(dr.get("drink_id") or dr.get("_id"))
                        for dr in obs["drinks"]
                        if isinstance(dr, dict) and (dr.get("drink_id") or dr.get("_id")) and not dr.get("consumed")
                    ]
                    if obs_drinks:
                        self.run_state.drinks = obs_drinks[:3]
                scalars = obs.get("scalars") or {}
                vo_pm = int(scalars.get("vocalBonusPermil") or 0)
                da_pm = int(scalars.get("danceBonusPermil") or 0)
                vi_pm = int(scalars.get("visualBonusPermil") or 0)
                if not self.is_lesson and vo_pm > 0 and da_pm > 0 and vi_pm > 0:
                    self.run_state.bonus_pct = [vo_pm / 10.0, da_pm / 10.0, vi_pm / 10.0]

            if len(cards) >= 6:
                self.run_state.deck = cards
                self._live_save_synced = True
                save_path = getattr(self, "state_save_path", None)
                if save_path is not None:
                    with contextlib.suppress(Exception):
                        self.run_state.save(save_path)
                n_cust = sum(len(c.get("customizations") or []) for c in cards)
                logger.info(
                    "[%s] 从 PlayCover 实时存档同步精确牌组 %d 张（定制 %d 项，道具 %d 件）",
                    self.exam_label,
                    len(cards),
                    n_cust,
                    len(self.run_state.items),
                )
        except Exception:  # noqa: BLE001
            logger.debug("[%s] 实时存档探测跳过", self.exam_label, exc_info=True)

    def read(self, frame, memory: ExamMemory) -> tuple[BattleState | None, str]:
        raw = read_screen(frame.img)
        if raw.get("hand_layout") in OVERLAY_LAYOUTS:
            return None, f"hand_{raw['hand_layout']}"

        if self.is_lesson:
            lh = read_lesson_hud(frame.img)
            self.last_lesson_hud = lh
            for key, source, lower, upper in (
                ("remaining_turns", "remaining", 1, 12),
                ("hp", "hp", 0, self.run_state.max_hp),
                ("genki", "genki", 0, 999),
            ):
                value = lh.get(source)
                if value is not None and lower <= value <= upper:
                    raw[key] = value
            cr, pr = lh.get("clear_remain"), lh.get("perfect_remain")
            if (cr is not None and cr > 0 and self.lesson_clear_target is None) or (
                cr is not None and self.lesson_clear_target is not None and cr > self.lesson_clear_target
            ):
                self.lesson_clear_target = cr
            if pr is not None and pr > 0:
                est = (self.lesson_clear_target or 0) + pr
                if self.lesson_perfect_target is None or est > self.lesson_perfect_target:
                    self.lesson_perfect_target = est
            if lh.get("perfect_done"):
                my_score = self.lesson_perfect_target or 100000
            elif pr is not None and self.lesson_perfect_target is not None:
                my_score = max(0, self.lesson_perfect_target - pr)
            elif cr is not None and self.lesson_clear_target is not None:
                my_score = max(0, self.lesson_clear_target - cr)
            else:
                my_score = 0
            raw["my_score"] = my_score
            raw["rank_line"] = self.lesson_perfect_target or (
                int(self.lesson_clear_target * 5) if self.lesson_clear_target else None
            )
        else:
            from hiro.vision.hand_slots import raised_card

            rk = read_tops_ranking(frame.img)
            self.score_in_animation = bool(rk and rk.get("my_rank") in (1, 2) and raised_card(frame.img) is not None)
            if rk is not None and rk.get("my_rank") == 2 and rk.get("my_score") is not None:
                # 物理不变量：处于 2nd 时我方分数绝不可能超过对手或本节对手封顶分（防竖框线被误读成前导 '1'）
                sec_cap = self.npc_cap()
                riv_now = rk.get("rival_score")
                upper_bound = int(riv_now) if riv_now is not None else sec_cap
                if int(rk["my_score"]) > upper_bound:
                    logger.warning(
                        "[%s] 拦截名次条 2nd 分数越界误读：my_score=%s > 上界 %s，忽略该次分数读数",
                        self.exam_label,
                        rk["my_score"],
                        upper_bound,
                    )
                    rk["my_score"] = None
            self.last_ranking = rk
            if rk is not None:
                _apply_tops_ranking(raw, rk, self.target_score, npc_cap=self.npc_cap())

        self.last_raw = raw
        fields = screen_fields(raw, self.session, frame.img)
        if raw.get("my_score") is not None:
            fields["my_score"] = raw["my_score"]
        if raw.get("rank_line") is not None:
            fields["rank_line"] = raw["rank_line"]
        cand_rem = fields.get("remaining_turns")
        if cand_rem is None and frame is not None:
            cand_rem = getattr(frame, "remaining", None)
        if cand_rem is not None:
            cand_rem_i = int(cand_rem)
            if self.last_remaining_turns is not None and (self.last_remaining_turns - cand_rem_i) >= 3:
                if self._suspect_rem == cand_rem_i:
                    self._suspect_rem_hits += 1
                else:
                    self._suspect_rem = cand_rem_i
                    self._suspect_rem_hits = 1
                if self._suspect_rem_hits < 3:
                    logger.warning(
                        "[%s] 拦截单帧残りターン数截断噪点：%d -> %d（保留 %d）",
                        self.exam_label,
                        self.last_remaining_turns,
                        cand_rem_i,
                        self.last_remaining_turns,
                    )
                    fields["remaining_turns"] = self.last_remaining_turns
                else:
                    self._suspect_rem = None
                    self._suspect_rem_hits = 0
                    self.last_remaining_turns = cand_rem_i
            else:
                self._suspect_rem = None
                self._suspect_rem_hits = 0
                self.last_remaining_turns = cand_rem_i
        state = screen_state(memory, self.profile, fields, frame, target_score=self.target_score)
        if state.remaining_turns is not None:
            self.last_remaining_turns = int(state.remaining_turns)
        # 通用识别及 frame 也可能带入横幅误读，保留动画前最后一次可靠记录。
        if self.is_lesson and self.last_lesson_hud.get("perfect_done"):
            state.hp = None
        elif state.hp is not None:
            self.run_state.hp = int(state.hp)
        self.run_state.drinks = [did for d in state.drinks if (did := getattr(d, "drink_id", None))]
        return state, "tops_screen"

    def previews(self, state: BattleState) -> list:
        return []

    def executed(self, action: Action, result) -> None:
        pass

    def end(self, result: dict | None) -> None:
        pass


# ================================================================
# TopsExamAdvisor（固定套路宏策略推演 vs Rust GNRPA 搜索 联合盘算）
# ================================================================
class TopsExamAdvisor:
    """TOPS 专用 ExamAdvisor：固定套路宏策略推演 vs Rust GNRPA 搜索同世界联合盘算 + レッスン控血收尾 + 规则兜底。"""

    def __init__(self, run_state: TopsRunState, source: TopsExamStateSource):
        self.run_state = run_state
        self.source = source
        self.exam_label = "tops-exam"
        self.is_lesson = False
        self.rx = None
        self.prev = None
        self.policy: dict = {}
        self.hand_slot_map: list[int] = []
        self.drink_slot_map: list[int] = []
        self.limit_turn = 12
        self._aligned_once: bool = False
        self._suspect_raw_turn: int | None = None
        self._suspect_turn_hits: int = 0
        self._suspect_focus_drop_hits: int = 0
        self._suspect_kouchou_spike: int | None = None
        self._last_synced_kouchou: int = 0
        self._suspect_kouchou_drop_hits: int = 0
        self._initial_drink_count: int | None = None
        self._drinks_used_this_exam: int = 0

    def _rebuild_rx(self, *, lesson_turns: int | None = None) -> None:
        import hiro.sim  # noqa: F401
        from hiro.bench_bridge import tops

        from gakumas_exam import native  # pyright: ignore[reportMissingImports]

        turns = int(lesson_turns) if (self.is_lesson and lesson_turns) else 12
        attr = ("Vo", "Da", "Vi").index(self.run_state.lesson_attr) + 1 if self.is_lesson else 1
        lo = self.run_state.to_loadout(is_lesson=self.is_lesson, attr=attr, turns=turns)
        sec_no = max(1, min(10, int(self.run_state.section)))
        ex = tops.new_lesson(lo, seed=100 + sec_no) if self.is_lesson else tops.new_exam(lo, sec_no, seed=200 + sec_no)
        if not self.is_lesson:
            self.source.npc_cap()
        self.rx = native.to_native(ex)
        self.rx.advance()
        self.limit_turn = int(self.rx.limit_turn)
        self._aligned_once = False
        self._suspect_raw_turn = None
        self._suspect_turn_hits = 0
        self._suspect_focus_drop_hits = 0
        self._verified_score = None
        self._verified_lead = None
        self._suspect_kouchou_spike = None
        self._last_synced_kouchou = 0
        self._suspect_kouchou_drop_hits = 0
        logger.info(
            "[%s] Rust 引擎就绪：section=%d is_lesson=%s turns=%d deck=%d items=%d bonus_pct=%s",
            self.exam_label,
            sec_no,
            self.is_lesson,
            self.limit_turn,
            len(lo["deck"]),
            len(lo["items"]),
            lo["bonus_pct"],
        )

    def _accept_focus(self, current, value):
        # Run35 42204–42207：598→6→缺失→6→634，截断不能累计成连续下调。
        if value < 0 or value > 9999 or (current >= 100 and value * 5 < current):
            self._suspect_focus_drop_hits = 0
            return False
        if value < current and current >= 10:
            self._suspect_focus_drop_hits += 1
            return self._suspect_focus_drop_hits >= 3
        self._suspect_focus_drop_hits = 0
        return True

    def _align_live_score(self, rx, observed):
        # Run31 S2 34678/34680：实分连续18099，不能把引擎虚高分当作实分下限。
        previous_lead = getattr(self, "_verified_lead", None)
        self._verified_lead = None
        previous = getattr(self, "_verified_score", None)
        self._verified_score = None
        if observed is None:
            return
        score = int(observed)
        if self.is_lesson:
            rx.score = score
            return
        rank = self.source.last_ranking or {}
        # Run33 S4 37948–37950：领先后模拟分虚高。要求连续两次实分都超过对手
        # 上限、分数递增且未出现数量级跳变，避免动画、缺位或旧分触发回调。
        if (
            rank.get("my_rank") == 1
            and rank.get("my_score") == score
            and not getattr(self.source, "score_in_animation", False)
            and 0 < self.source.npc_cap() < score
            and 0 < int(rank.get("rival_score") or 0) <= self.source.npc_cap()
            and int(rx.score) * 4 > score * 5
        ):
            self._verified_lead = score
            if previous_lead is not None and previous_lead < score <= previous_lead * 1.25:
                logger.info("[%s] 超过对手上限后连续递增实分校准 %d → %d", self.exam_label, rx.score, score)
                rx.score = score
                self._verified_lead = None
                return
        if rank.get("my_rank") == 2:
            rival = rank.get("rival_score")
            cap = self.source.npc_cap()
            if score > cap or (rival is not None and score > int(rival)):
                return
            # 35957 的出牌动画仍显示旧分。仅在引擎误判领先且两次均无出牌动画时纠偏。
            if (
                rival is not None
                and rank.get("my_score") == score
                and score > 0
                and not getattr(self.source, "score_in_animation", False)
            ):
                self._verified_score = score
                if previous == score and int(rx.score) > int(rival) >= score:
                    logger.info("[%s] 连续两帧第2名实分校准 %d → %d", self.exam_label, rx.score, score)
                    rx.score = score
                    return
        if score >= int(rx.score):
            rx.score = score

    def on_round_start(self, round_no: int, context: dict) -> None:
        self.exam_label = str((context or {}).get("exam") or "tops-exam")
        self.is_lesson = "lesson" in self.exam_label
        self.policy = {}
        self.prev = None
        self.hand_slot_map = []
        self.drink_slot_map = []
        self._aligned_once = False
        self._suspect_raw_turn = None
        self._suspect_turn_hits = 0
        self._suspect_focus_drop_hits = 0
        self._verified_score = None
        self._verified_lead = None
        self._suspect_kouchou_spike = None
        self._last_synced_kouchou = 0
        self._suspect_kouchou_drop_hits = 0
        self._initial_drink_count = None
        self._drinks_used_this_exam = 0
        if self.run_state.screen_only:
            self.rx = None
            return
        try:
            self._rebuild_rx()
        except Exception:  # noqa: BLE001
            logger.exception("[%s] Rust 引擎初始化失败，本场将走 TOPS 确定性规则出牌", self.exam_label)
            self.rx = None

    def on_round_end(self, result: dict | None) -> None:
        self.policy = {}

    def not_executed(self, action: str, why: str) -> None:
        if action.startswith("drink:"):
            self._drinks_used_this_exam = max(0, self._drinks_used_this_exam - 1)
        if self.prev is not None:
            self.rx = self.prev.clone()
            logger.info("[%s] 动作 %s 未生效（%s），引擎回退到出牌前局面", self.exam_label, action, why)  # 不算降级

    def _step_budget(self) -> float:
        if self.is_lesson:
            return 1.2
        sec = int(self.run_state.section)
        if sec <= 3:
            return 2.2
        if sec <= 6:
            return 4.0
        return 5.5

    def _align_rx(self, state: BattleState, memory: ExamMemory) -> bool:
        rem = state.remaining_turns
        need_rebuild = self.source.consume_live_save_sync()
        lesson_t: int | None = None
        if (
            self.is_lesson
            and int(memory.turn) <= 1
            and rem is not None
            and 4 <= int(rem) <= 12
            and int(rem) != self.limit_turn
        ):
            need_rebuild = True
            lesson_t = int(rem)
        if need_rebuild:
            try:
                self._rebuild_rx(lesson_turns=lesson_t or (self.limit_turn if self.is_lesson else None))
                self.prev = None
                self.policy = {}
            except Exception:  # noqa: BLE001
                logger.exception("[%s] 重建引擎失败，保留原引擎实例", self.exam_label)

        rx = self.rx
        if rx is None:
            return False
        rx_turn = int(rx.current_turn)
        mem_turn = max(1, min(self.limit_turn, int(getattr(memory, "turn", 1) or 1)))
        if rem is not None:
            raw_turn = max(1, min(self.limit_turn, self.limit_turn - int(rem) + 1))
            if self._aligned_once and raw_turn > rx_turn + 2:
                if self._suspect_raw_turn == raw_turn:
                    self._suspect_turn_hits += 1
                else:
                    self._suspect_raw_turn = raw_turn
                    self._suspect_turn_hits = 1
                if self._suspect_turn_hits < 3:
                    cur_turn = max(rx_turn, min(mem_turn, rx_turn + 1))
                    logger.warning(
                        "[%s] 拦截单帧跳回合 OCR 噪点：rem=%s -> raw_turn=%d > rx.current_turn(%d)+2，采用 cur_turn=%d",
                        self.exam_label,
                        rem,
                        raw_turn,
                        rx_turn,
                        cur_turn,
                    )
                else:
                    self._suspect_raw_turn = None
                    self._suspect_turn_hits = 0
                    cur_turn = raw_turn
            else:
                self._suspect_raw_turn = None
                self._suspect_turn_hits = 0
                cur_turn = raw_turn
        else:
            cur_turn = max(rx_turn if self._aligned_once else 1, mem_turn)

        if (self.prev is not None and (rx.ended or int(rx.current_turn) > cur_turn)) and (
            not self.prev.ended and int(self.prev.current_turn) <= cur_turn
        ):
            rx = self.rx = self.prev.clone()

        if rx.ended or int(rx.current_turn) > cur_turn:
            logger.warning(
                "[%s] 引擎回合超前或已结束（rx.current_turn=%s, ended=%s > cur_turn=%d），自愈重建并对齐至 T%d",
                self.exam_label,
                getattr(rx, "current_turn", None),
                rx.ended,
                cur_turn,
                cur_turn,
            )
            try:
                self._rebuild_rx(lesson_turns=self.limit_turn if self.is_lesson else None)
                self.prev = None
                self.policy = {}
                rx = self.rx
            except Exception:  # noqa: BLE001
                logger.exception("[%s] 自愈重建引擎失败", self.exam_label)
                return False
            if rx is None:
                return False

        guard = 0
        while not rx.ended and int(rx.current_turn) < cur_turn and guard < 12:
            rx.step(("end",))
            rx.advance()
            guard += 1
        if rx.ended:
            return False

        pools: dict[str, dict[str, list[str]]] = {
            z: collections.defaultdict(list) for z in ("hand", "deck", "grave", "lost")
        }
        for z in pools:
            for g in rx.zone(z):
                cid = rx.card_info(g)[0]
                pools[z][cid].append(g)

        def take(cid: str, up: int | None) -> str | None:
            for z in ("hand", "deck", "grave", "lost"):
                if pools[z].get(cid):
                    g = pools[z][cid].pop(0)
                    if up is None:
                        return g  # 无法识别强化数时保留账本或已同步的值
                    try:
                        if rx.card_info(g)[1] != up:
                            rx.set_card_upgrade(g, up)
                    except Exception:  # noqa: BLE001
                        pass
                    return g
            try:
                return rx.new_card(cid, max(0, up or 0))
            except Exception:  # noqa: BLE001
                try:
                    return rx.new_card(cid, 0)
                except Exception:  # noqa: BLE001
                    return None

        rx_hand: list[str] = []
        slot_map: list[int] = []
        for v in state.hand:
            cid = getattr(v, "card_id", None)
            if not cid:
                continue
            g = take(cid, getattr(v, "upgrade", None))
            if g is not None:
                rx_hand.append(g)
                slot_map.append(int(v.slot))

        if not rx_hand and any(getattr(v, "available", False) for v in state.hand):
            return False

        leftover_hand = [g for lst in pools["hand"].values() for g in lst]
        deck_rest = leftover_hand + [g for lst in pools["deck"].values() for g in lst]
        grave_rest = [g for lst in pools["grave"].values() for g in lst]
        lost_rest = [g for lst in pools["lost"].values() for g in lst]

        rx.set_zone("hand", rx_hand)
        rx.set_zone("deck", deck_rest)
        rx.set_zone("grave", grave_rest)
        rx.set_zone("lost", lost_rest)
        self.hand_slot_map = slot_map

        if state.hp is not None:
            rx.stamina = int(state.hp)
        if state.genki is not None:
            rx.block = int(state.genki)
        self._align_live_score(rx, state.score)

        st_map = (self.source.last_raw or {}).get("status") or {}
        focus = st_map.get("examlessonbuff")
        if focus is None:
            self._suspect_focus_drop_hits = 0
        else:
            val = int(focus)
            cur_lb = int(rx.lesson_buff)
            accept_focus = self._accept_focus(cur_lb, val)
            if accept_focus and abs(cur_lb - val) >= 2:
                self._suspect_focus_drop_hits = 0
                with contextlib.suppress(Exception):
                    rx.override_status("LessonBuffStatusEffect", False, val)
        if "examparameterbuff" in st_map and st_map["examparameterbuff"] is not None:
            p_val = int(st_map["examparameterbuff"])
            # 拦截好調图标数字尾随飙升噪点（如 24 -> 245）与特效遮挡截断暴跌（如 61 -> 6；正常好調每回合最多自然衰减 1）
            if p_val > 135:
                if self._suspect_kouchou_spike == p_val:
                    accept_p = True
                else:
                    self._suspect_kouchou_spike = p_val
                    accept_p = False
            elif self._last_synced_kouchou >= 10 and p_val < self._last_synced_kouchou - 2:
                self._suspect_kouchou_drop_hits += 1
                accept_p = self._suspect_kouchou_drop_hits >= 3
            else:
                self._suspect_kouchou_spike = None
                self._suspect_kouchou_drop_hits = 0
                accept_p = True
            if accept_p:
                self._suspect_kouchou_drop_hits = 0
                self._last_synced_kouchou = p_val
                with contextlib.suppress(Exception):
                    rx.override_status("ParameterBuffStatusEffect", True, p_val)
        if "examstaminaconsumptiondownfix" in st_map and st_map["examstaminaconsumptiondownfix"] is not None:
            with contextlib.suppress(Exception):
                rx.override_status(
                    "StaminaConsumptionDownFixStatusEffect", False, int(st_map["examstaminaconsumptiondownfix"])
                )
        if "examparameterbuffmultipleperturn" in st_map and st_map["examparameterbuffmultipleperturn"] is not None:
            z_val = int(st_map["examparameterbuffmultipleperturn"])
            if 1 <= z_val <= 15:
                with contextlib.suppress(Exception):
                    rx.override_status("ParameterBuffMultiplePerTurnStatusEffect", True, z_val)

        rx_drinks: list[str] = []
        d_map: list[int] = []
        sec_no_align = max(1, min(10, int(self.run_state.section)))
        if (not self.is_lesson and state.drinks) and (
            self._initial_drink_count is None or len(state.drinks) > self._initial_drink_count
        ):
            self._initial_drink_count = len(state.drinks)
        used_by_diff = (
            max(0, self._initial_drink_count - len(state.drinks))
            if (not self.is_lesson and self._initial_drink_count is not None)
            else 0
        )
        drinks_used_so_far = max(self._drinks_used_this_exam, used_by_diff)

        cur_hp_align = int(state.hp) if state.hp is not None else self.run_state.hp
        # S1~S2 跨节省药铁律：S1 零喝药（除非 HP<=8 保命），S2 最多只准喝 1 瓶 R 饮料，且 S1~S2 全程封存 SSR 饮料留给 S3+！
        early_drink_cap_hit = not self.is_lesson and (
            (sec_no_align == 1 and cur_hp_align > 8)
            or (sec_no_align == 2 and drinks_used_so_far >= 1 and cur_hp_align > 6)
        )
        allow_drinks = not early_drink_cap_hit and (
            not self.is_lesson
            or (
                (state.hp is not None and int(state.hp) <= 6)
                or (
                    len(state.drinks) >= 3
                    and (state.remaining_turns or 99) <= 2
                    and not self.source.last_lesson_hud.get("perfect_done")
                )
            )
        )
        if allow_drinks:
            has_alpha_in_hand = any(getattr(v, "card_id", None) == CID_ALPHA for v in state.hand)
            has_lost_cards = bool(rx.zone("lost")) or int(rx.current_turn) >= 3
            for d in state.drinks:
                did = getattr(d, "drink_id", None)
                if not did or f"drink:{d.slot}" in memory.blocked:
                    continue
                if not self.is_lesson and sec_no_align <= 2:
                    # S1~S2 严禁动用 SSR 饮料（バニララテ/キャラメルラテ/初星黒酢/厳選初星ブレンド等）及高价值 SR ラテ；S2 仅允许最多 1 瓶 R 饮料
                    if did in SSR_HOLD_EARLY_DRINK_IDS or "-3-" in did:
                        continue
                    if "-2-" in did and not (did in HEAL_DRINK_IDS and cur_hp_align <= 8):
                        continue
                # 防 GNRPA 随机空喝手牌/除外目标型ラテ触发「効果対象が存在しません（使用確認）」白白浪费饮料！
                if did in ("pdrink_01-3-014", "pdrink_01-2-012") and not has_alpha_in_hand:
                    continue
                if did == "pdrink_01-3-015" and not has_lost_cards:
                    continue
                rx_drinks.append(did)
                d_map.append(int(d.slot))
        rx.drinks = rx_drinks
        self.drink_slot_map = d_map
        _order_grave_for_dragon(rx, loop_scorer_id(self.run_state))
        self._aligned_once = True
        return True

    def _map_rx_action(self, act: tuple) -> str | None:
        if not act:
            return None
        kind = act[0]
        if kind == "end":
            return "skip"
        if kind == "play" and len(act) > 1:
            idx = int(act[1])
            if 0 <= idx < len(self.hand_slot_map):
                return f"play:{self.hand_slot_map[idx]}"
        if kind == "drink" and len(act) > 1:
            idx = int(act[1])
            if 0 <= idx < len(self.drink_slot_map):
                return f"drink:{self.drink_slot_map[idx]}"
        return None

    def decide(self, state: BattleState, memory: ExamMemory, previews: list, legal: list[Action]) -> DecisionContract:
        t0 = time.monotonic()
        scorer_id = loop_scorer_id(self.run_state)
        sleep_keys = {
            f"play:{v.slot}" for v in (state.hand or []) if v.card_id == CID_SLEEP or "眠気" in (v.name or "")
        }
        action_keys = {key for a in legal if (key := a.legal_key())}
        unblocked = action_keys - set(memory.blocked)
        legal_keys = unblocked - sleep_keys
        if not legal_keys:
            legal_keys = (action_keys - sleep_keys) or {"skip"}

        # ---- 规则 0a：レッスン开场极低体力（HP<=6 且元気<3）紧急喝 1 瓶回血/元気/减耗饮料破局，绝不连点 8 回合 SKIP 暴毙！
        if (
            self.is_lesson
            and not self.source.last_lesson_hud.get("perfect_done")
            and (state.hp is not None and int(state.hp) <= 6)
            and int(state.genki or 0) < 3
        ):
            for d in state.drinks:
                dk = f"drink:{d.slot}"
                dname = d.name or ""
                if dk in legal_keys and (
                    getattr(d, "drink_id", None) in HEAL_DRINK_IDS
                    or any(
                        w in dname
                        for w in (
                            "初星水",
                            "ルイボス",
                            "スムージー",
                            "烏龍茶",
                            "プロテイン",
                            "黒酢",
                            "センブリ",
                            "スペシャル",
                            "エナジー",
                        )
                    )
                ):
                    return DecisionContract(
                        action=Action.from_legal(dk),
                        reason=f"レッスン开场极低血量（HP {state.hp}/{self.run_state.max_hp}）：紧急喝『{dname or dk}』破局",
                        source="rule",
                        confidence=0.98,
                        seconds=round(time.monotonic() - t0, 3),
                        decider="battle",
                    )

        # ---- 规则 0b：レッスン已达 PERFECT 时立即控血出课（有夢+且正收益回血先打夢+，否则直接 SKIP！）
        if self.is_lesson and self.source.last_lesson_hud.get("perfect_done"):
            cur_hp = int(state.hp if state.hp is not None else self.run_state.hp)
            max_hp = max(1, int(self.run_state.max_hp))
            cur_genki = int(state.genki or 0)
            net_yume_hp = min(max_hp, max(0, cur_hp - max(0, 4 - cur_genki)) + (max_hp * 20 // 100))
            if net_yume_hp > cur_hp:
                for v in state.hand:
                    k = f"play:{v.slot}"
                    if k in legal_keys and (v.card_id == CID_YUME or "あなたがくれた夢" in (v.name or "")):
                        return DecisionContract(
                            action=Action.from_legal(k),
                            reason=f"レッスン已 PERFECT：打出『{v.name}』回血（当前体力 {cur_hp}/{max_hp} → {net_yume_hp}）",
                            source="rule",
                            confidence=1.0,
                            seconds=round(time.monotonic() - t0, 3),
                            decider="battle",
                        )
            if "skip" in legal_keys:
                return DecisionContract(
                    action=Action.from_legal("skip"),
                    reason=f"レッスン已 PERFECT：立即 SKIP 保体力出课（当前体力 {state.hp if state.hp is not None else '未读出'}/{max_hp}）",
                    source="rule",
                    confidence=1.0,
                    seconds=round(time.monotonic() - t0, 3),
                    decider="battle",
                )

        # ---- 主路径：固定套路宏策略推演 (A) vs 热启动下 Rust GNRPA 搜索 (B) 同 8 世界联合盘算！
        if self.rx is not None:
            try:
                rs = importlib.import_module("gakumas_exam_rs")

                if self._align_rx(state, memory):
                    self.prev = self.rx.clone()
                    sleep_key = None if self.is_lesson else _lone_sleep_key(state, unblocked, self.run_state.max_hp)
                    if sleep_key:
                        for act in self.rx.legal_actions():
                            if act[0] == "play" and self._map_rx_action(act) == sleep_key:
                                self.rx.step(act)
                                self.rx.advance()
                                return DecisionContract(
                                    action=Action.from_legal(sleep_key),
                                    reason="TOPS 满体力仅剩眠气，打出除外",
                                    source="rule",
                                    confidence=1.0,
                                    seconds=round(time.monotonic() - t0, 3),
                                    decider="battle",
                                )
                    sec_no = max(1, min(10, int(self.run_state.section)))
                    seed_now = int(time.time() * 1000) & 0xFFFFFFFF

                    rival_border = 0
                    if self.is_lesson:
                        est_perfect = self.source.lesson_perfect_target or (
                            int(self.source.lesson_clear_target * 5) if self.source.lesson_clear_target else 1000
                        )
                        rival_border = int(est_perfect)
                    else:
                        rk_rival = (self.source.last_ranking or {}).get("rival_score") or 0
                        rival_border = max(self.source.npc_cap(), int(rk_rival))

                    # (A) 计算经离线模拟器验证的 1-Step Probe 固定套路首选动作
                    macro_rx_act = macro_policy_action(
                        self.rx, section=sec_no, is_lesson=self.is_lesson, scorer_id=scorer_id
                    )
                    macro_key = self._map_rx_action(macro_rx_act)
                    if (
                        not self.is_lesson
                        and macro_key is not None
                        and state.remaining_turns == self.rx.limit_turn - self.rx.current_turn + 1
                        and _free_sleep_action(self.rx, macro_rx_act, macro_key, sleep_keys, unblocked)
                    ):
                        legal_keys.add(macro_key)
                    if not macro_key or macro_key not in legal_keys:
                        macro_rx_act = None
                        macro_key = None

                    # (A+) 同质『適応力α』极速通道：当全手牌可打牌 100% 均为同质適応力α且套路确认应继续打 α（无待喝饮料）时，
                    # 无需耗费 4.0~5.5s 在 5 张完全相同的適応力α之间跑多世界 GNRPA（既提速 10 倍，又彻底消除 4.5s 等待期延迟抽牌过时重试！）
                    if macro_rx_act is not None and macro_key is not None and macro_rx_act[0] == "play":
                        rx_acts_now = [tuple(a) for a in self.rx.legal_actions()]
                        rx_play_slots = [int(a[1]) for a in rx_acts_now if a[0] == "play"]
                        rx_hand_chk = list(self.rx.zone("hand"))
                        playable_cids_chk = {
                            self.rx.card_info(rx_hand_chk[i])[0] for i in rx_play_slots if 0 <= i < len(rx_hand_chk)
                        }
                        has_drink_cand = any(a[0] == "drink" for a in rx_acts_now)
                        if playable_cids_chk == {CID_ALPHA} and not has_drink_cand:
                            self.rx.step(macro_rx_act)
                            self.rx.advance()
                            border_txt = f" vs 目标 {rival_border:,}" if rival_border > 0 else ""
                            return DecisionContract(
                                action=Action.from_legal(macro_key),
                                reason=f"TOPS 同质適応力α极速连段（模拟出牌后集中={int(self.rx.lesson_buff)}，模拟得分={int(self.rx.score):,}{border_txt}）",
                                source="sim",
                                confidence=0.99,
                                seconds=round(time.monotonic() - t0, 3),
                                decider="battle",
                            )

                    # (B) 运行跨步热启动下的 Rust 多世界 GNRPA 搜索
                    kw: dict[str, Any] = {
                        "worlds": 8,
                        "seconds": self._step_budget(),
                        "threads": 0,
                        "seed": seed_now,
                    }
                    if self.is_lesson:
                        kw["rivals"] = [rival_border]
                        kw["pass_rank"] = 1
                        if self.source.lesson_clear_target and not self.source.last_lesson_hud.get("clear_done"):
                            kw["clear_score"] = int(self.source.lesson_clear_target)
                    else:
                        kw["rivals"] = [rival_border]
                        kw["pass_rank"] = 1
                    if self.policy:
                        kw["prior"] = {k: v * WARM for k, v in self.policy.items()}

                    try:
                        r = rs.search(self.rx.clone(), 0, [], **kw)
                    except TypeError:
                        for drop in ("prior", "pass_rank", "clear_score"):
                            kw.pop(drop, None)
                        r = rs.search(self.rx.clone(), 0, [], **kw)

                    self.policy = r.get("policy") or {}
                    cands_rx: list[tuple] = []
                    if r.get("best"):
                        cands_rx.append(tuple(r["best"]))
                    for v in r.get("votes") or []:
                        a_tup = tuple(v[0])
                        if a_tup not in cands_rx:
                            cands_rx.append(a_tup)
                    for a_tup in self.rx.legal_actions():
                        if tuple(a_tup) not in cands_rx:
                            cands_rx.append(tuple(a_tup))

                    gnrpa_key = None
                    gnrpa_rx_act = None
                    cur_t_now = int(self.rx.current_turn)
                    rem_turns_now = max(1, int(self.rx.limit_turn) - cur_t_now + 1)
                    tt_now = list(self.rx.turn_types)
                    is_vo_now = (tt_now[cur_t_now - 1] == 1) if 1 <= cur_t_now <= len(tt_now) else True
                    cur_hp_now = int(self.rx.stamina)
                    rx_hand_now = list(self.rx.zone("hand"))
                    rx_drinks_now = list(self.rx.drinks)
                    alpha_combo_drinks = {
                        "pdrink_01-1-012",
                        "pdrink_01-2-011",
                        "pdrink_01-3-014",
                        "pdrink_01-2-012",
                        "pdrink_01-3-015",
                    }
                    all_live_now = list(rx_hand_now) + list(self.rx.zone("deck")) + list(self.rx.zone("grave"))
                    has_loop_scorer_now = any(self.rx.card_info(g)[0] == scorer_id for g in all_live_now)
                    shisen_ready_now = _total_zekko_reach(self.rx, all_live_now) >= rem_turns_now
                    for a_tup in cands_rx:
                        # 硬护栏：禁止 GNRPA 因随机 rollout 短视在非爆发窗口越权提前烧掉絶好調启动件、一次性大刀或 α 爆发饮料！
                        if not self.is_lesson:
                            if a_tup[0] == "play" and int(a_tup[1]) < len(rx_hand_now):
                                g_cid, g_up, _ = self.rx.card_info(rx_hand_now[int(a_tup[1])])
                                if (
                                    g_cid in ONE_TIME_FINISHER_CARDS and (g_up >= 1 or g_cid != "p_card-01-act-1_020")
                                ) and ((not has_loop_scorer_now) and (not is_vo_now or rem_turns_now > 7)):
                                    continue
                                # 精确累计絶好調覆盖回合：总覆盖 >= 剩余回合时允许 GNRPA 提前开出『魅惑の視線』 Seamless 覆盖至 T12 Vo！
                                if (g_cid == CID_SHISEN) and (
                                    not shisen_ready_now and not (cur_hp_now <= 4 and int(self.rx.block) == 0)
                                ):
                                    continue
                                if g_cid == "p_card-01-act-3_029":
                                    # 硬锁：拦截 GNRPA 在前期（T1~T5）或非 Vo 无护甲时裸打 9 费『成就+』把血量砸穿 <14 断掉『夢+』！
                                    probe_sj = self.rx.clone()
                                    probe_sj.step(a_tup)
                                    after_sj_hp = int(probe_sj.stamina)
                                    if (rem_turns_now > 7 and after_sj_hp < 16) or (
                                        not is_vo_now and int(self.rx.block) < 3 and after_sj_hp < 14
                                    ):
                                        continue
                                if (
                                    g_cid == "p_card-01-act-1_036"
                                    and rem_turns_now > 8
                                    and int(self.rx.remaining_actions) < 2
                                    and _has_zekko_active(self.rx)
                                ):
                                    continue
                                if g_cid == CID_ALPHA and not is_vo_now:
                                    probe_al = self.rx.clone()
                                    probe_al.step(a_tup)
                                    after_al_hp = int(probe_al.stamina)
                                    need_hp80_now = math.ceil(max(1, int(self.rx.max_stamina)) * 0.80)
                                    has_yume_now = any(self.rx.card_info(g)[0] == CID_YUME for g in rx_hand_now)
                                    already_low_rec = (
                                        (cur_hp_now < need_hp80_now) and (not has_yume_now) and (after_al_hp >= 15)
                                    )
                                    if (
                                        after_al_hp < need_hp80_now
                                        and after_al_hp < cur_hp_now
                                        and not (has_yume_now and after_al_hp >= need_hp80_now - 6)
                                        and not already_low_rec
                                    ):
                                        continue
                                if not is_vo_now and g_cid != scorer_id and g_cid in NON_EXILE_FILLER_CIDS:
                                    probe_nf = self.rx.clone()
                                    probe_nf.step(a_tup)
                                    need_hp80_nf = math.ceil(max(1, int(self.rx.max_stamina)) * 0.80)
                                    if int(probe_nf.stamina) < need_hp80_nf and int(probe_nf.stamina) < cur_hp_now:
                                        continue
                            elif a_tup[0] == "drink" and int(a_tup[1]) < len(rx_drinks_now):
                                d_id = rx_drinks_now[int(a_tup[1])]
                                if d_id in ("pdrink_01-3-015", "pdrink_01-3-012") and len(rx_hand_now) >= 5:
                                    continue
                                if d_id in alpha_combo_drinks and (
                                    not is_vo_now or (rem_turns_now > 4 and int(self.rx.lesson_buff) < 45)
                                ):
                                    continue
                            # 严禁 GNRPA 在手牌有 0 体力损耗的可循环牌（如高元気下的準備運動+/アドリブ+/軽い足取り/满80%血夢+）时无故空过回合白丢分与集中！
                            if (a_tup == ("end",) and macro_rx_act is not None and macro_rx_act != ("end",)) and (
                                macro_rx_act[0] == "play" and int(macro_rx_act[1]) < len(rx_hand_now)
                            ):
                                m_cid = self.rx.card_info(rx_hand_now[int(macro_rx_act[1])])[0]
                                if not _is_exile_cid(m_cid):
                                    probe_m = self.rx.clone()
                                    probe_m.step(macro_rx_act)
                                    need_hp80_m = math.ceil(max(1, int(self.rx.max_stamina)) * 0.80)
                                    if int(probe_m.stamina) >= max(cur_hp_now, need_hp80_m):
                                        continue
                        mapped = self._map_rx_action(a_tup)
                        if mapped and mapped in legal_keys:
                            gnrpa_key = mapped
                            gnrpa_rx_act = a_tup
                            break

                    ws = r.get("worlds") or []
                    raw_rs = [int(w[4]) for w in ws if len(w) > 4]
                    rs_scores = sorted(raw_rs)
                    rs_p50 = rs_scores[len(rs_scores) // 2] if rs_scores else int(self.rx.score)
                    rs_p25 = rs_scores[len(rs_scores) // 4] if rs_scores else rs_p50
                    rs_pass = sum(1 for sc in raw_rs if sc > rival_border) if rival_border > 0 else 0

                    # 同批 8 个平行洗牌世界联合盘算 (A) Macro-Routine vs (B) GNRPA
                    chosen_key = gnrpa_key or macro_key
                    chosen_rx = gnrpa_rx_act or macro_rx_act
                    winner_tag = "GNRPA"
                    pred_p50 = rs_p50
                    pred_hi = rs_scores[int(len(rs_scores) * 0.85)] if rs_scores else rs_p50

                    if macro_rx_act is not None and macro_key is not None:
                        if gnrpa_rx_act is None or gnrpa_rx_act == macro_rx_act:
                            worlds = _sample_worlds(self.rx, n=4, base_seed=seed_now, scorer_id=scorer_id)
                            m_scores = []
                            for w in worlds:
                                wm = w.clone()
                                wm.step(macro_rx_act)
                                wm.advance()
                                m_scores.append(
                                    rollout_macro(wm, section=sec_no, is_lesson=self.is_lesson, scorer_id=scorer_id)
                                )
                            m_scores.sort()
                            chosen_key = macro_key
                            chosen_rx = macro_rx_act
                            winner_tag = "套路+GNRPA一致"
                            pred_p50 = max(rs_p50, m_scores[len(m_scores) // 2])
                            pred_hi = max(pred_hi, m_scores[-1])
                        else:
                            worlds = _sample_worlds(self.rx, n=8, base_seed=seed_now, scorer_id=scorer_id)
                            m_scores, g_scores = [], []
                            for w in worlds:
                                wm = w.clone()
                                wm.step(macro_rx_act)
                                wm.advance()
                                m_scores.append(
                                    rollout_macro(wm, section=sec_no, is_lesson=self.is_lesson, scorer_id=scorer_id)
                                )

                                wg = w.clone()
                                wg.step(gnrpa_rx_act)
                                wg.advance()
                                g_scores.append(
                                    rollout_macro(wg, section=sec_no, is_lesson=self.is_lesson, scorer_id=scorer_id)
                                )
                            m_scores.sort()
                            g_scores.sort()
                            m_p50, m_p25 = m_scores[len(m_scores) // 2], m_scores[len(m_scores) // 4]
                            g_p50, g_p25 = g_scores[len(g_scores) // 2], g_scores[len(g_scores) // 4]
                            m_pass = sum(1 for sc in m_scores if sc > rival_border) if rival_border > 0 else 0
                            g_pass = sum(1 for sc in g_scores if sc > rival_border) if rival_border > 0 else 0
                            m_rate = round(m_pass / max(1, len(m_scores)), 4)
                            g_rate = round(g_pass / max(1, len(g_scores)), 4)
                            rs_rate = round(rs_pass / max(1, len(raw_rs)), 4)

                            m_eval = (m_rate, m_p50, m_p25)
                            g_macro_eval = (g_rate, g_p50, g_p25)
                            rem_turns = max(1, int(self.rx.limit_turn) - int(self.rx.current_turn) + 1)
                            # レッスン / 最后1回合残局斩杀 / GNRPA 自身搜索胜率严格高于套路且中位已稳过目标线时采纳搜索分；
                            # 其余試験回合（含 T11 rem_turns==2）一律在同 8 个平行洗牌世界上按同一套路续盘同种子公平比选，彻底杜绝跨种子随机噪声导致空过！
                            if self.is_lesson or rem_turns == 1 or (rs_rate > m_rate and rs_p50 > rival_border):
                                g_eval = max(g_macro_eval, (rs_rate, rs_p50, rs_p25))
                            else:
                                g_eval = g_macro_eval

                            # 跨节省药护栏：饮料在 TOPS 中跨节保留至 S7~S10！在 S1~S8 試験中，若不喝药的套路首步（macro_rx_act）
                            # 在悲观分位（p25）已稳超对手封顶线 1.08x，严禁 GNRPA 仅因单场模拟器「药留到终局无残值」而白喝爆发药刷超杀分！
                            save_carryover_drink = (
                                not self.is_lesson
                                and sec_no <= 8
                                and gnrpa_rx_act is not None
                                and gnrpa_rx_act[0] == "drink"
                                and macro_rx_act[0] != "drink"
                                and rival_border > 0
                                and m_rate >= g_rate
                                and m_p25 >= int(rival_border * 1.08)
                                and int(self.rx.stamina) >= math.ceil(max(1, int(self.rx.max_stamina)) * 0.80)
                            )

                            # 早盘噪声防早喝护栏：8 次平行世界单格步长 12.5%，T1~T4 (rem_turns>=9) 且非绝境时，
                            # 严禁仅凭 1 局采样差（g_eval[0] - m_rate < 0.25）强行提前烧掉套路保留的跨节饮料！
                            early_noisy_drink = (
                                not self.is_lesson
                                and sec_no <= 8
                                and rem_turns >= 9
                                and gnrpa_rx_act is not None
                                and gnrpa_rx_act[0] == "drink"
                                and macro_rx_act[0] != "drink"
                                and (g_eval[0] - m_rate) < 0.25
                            )

                            comparison = (
                                f"过线率/中位/P25 G[{gnrpa_key}]={g_eval[0]:.1%}/{g_eval[1]:,}/{g_eval[2]:,} "
                                f"M[{macro_key}]={m_rate:.1%}/{m_p50:,}/{m_p25:,}"
                            )
                            if g_eval != g_macro_eval:
                                comparison += " G采用搜索分"
                            if save_carryover_drink and g_eval > m_eval:
                                comparison += " 保留饮料"
                            if early_noisy_drink and g_eval > m_eval:
                                comparison += " 防早喝噪声"
                            keep_chain = (
                                not self.is_lesson
                                and g_eval[0] <= m_rate
                                and gnrpa_key is not None
                                and _prefer_final_chain(state, macro_key, gnrpa_key)
                            )
                            if keep_chain and g_eval > m_eval:
                                comparison += " 末回合保留追加行动"
                            tied_play = _prefer_play_over_tied_drink(
                                sec_no, self.is_lesson, rem_turns, macro_key, gnrpa_key, m_eval, g_eval, rival_border
                            )
                            if tied_play:
                                comparison += " 同分留饮料"
                            if (
                                not self.is_lesson
                                and is_vo_now
                                and rem_turns_now == state.remaining_turns
                                and _prefer_solo_leap(state, scorer_id, macro_key, gnrpa_key, m_eval, g_eval)
                            ):
                                keep_chain = True
                                comparison += " 单飞跃保底得分"
                            if tied_play or (
                                g_eval > m_eval
                                and not save_carryover_drink
                                and not early_noisy_drink
                                and not keep_chain
                            ):
                                chosen_key = gnrpa_key
                                chosen_rx = gnrpa_rx_act
                                winner_tag = f"联合盘算→GNRPA胜({comparison})"
                                pred_p50 = g_eval[1]
                                pred_hi = max(pred_hi, g_scores[-2])
                            else:
                                chosen_key = macro_key
                                chosen_rx = macro_rx_act
                                winner_tag = f"联合盘算→套路胜({comparison})"
                                pred_p50 = m_p50
                                pred_hi = m_scores[-2]

                    if chosen_key is not None and chosen_rx is not None:
                        if (
                            not self.is_lesson
                            and is_vo_now
                            and rem_turns_now == state.remaining_turns
                            and int(self.rx.remaining_actions) == 1
                        ):
                            chain = _safe_vo_chain(state, chosen_key, legal_keys, scorer_id, self.run_state.max_hp)
                            if chain:
                                moves = {self._map_rx_action(a): a for a in self.rx.legal_actions() if a[0] == "play"}
                                for key in chain:
                                    if key not in moves:
                                        continue
                                    probe = self.rx.clone()
                                    probe.step(moves[key])
                                    probe.advance()
                                    if (
                                        probe.ended
                                        or int(probe.current_turn) != cur_t_now
                                        or int(probe.stamina) < cur_hp_now
                                        or int(probe.remaining_actions) < 1
                                    ):
                                        continue
                                    self.rx = probe
                                    return DecisionContract(
                                        action=Action.from_legal(key),
                                        reason=f"TOPS Vo 先续连，保留收尾牌 {chosen_key}",
                                        source="rule",
                                        confidence=0.98,
                                        seconds=round(time.monotonic() - t0, 3),
                                        decider="battle",
                                    )
                        if chosen_key.startswith("drink:"):
                            self._drinks_used_this_exam += 1
                        self.rx.step(chosen_rx)
                        self.rx.advance()
                        border_txt = f" vs 目标 {rival_border:,}" if rival_border > 0 else ""
                        return DecisionContract(
                            action=Action.from_legal(chosen_key),
                            reason=f"TOPS {winner_tag}：预测中位 {pred_p50:,} / 上沿 {pred_hi:,}{border_txt}",
                            source="sim",
                            confidence=0.96,
                            seconds=round(time.monotonic() - t0, 3),
                            decider="battle",
                        )
            except Exception:  # noqa: BLE001
                from hiro import outcome

                outcome.degraded("TOPS 考试决策", "联合搜索异常", fallback="规则出牌", where=self.exam_label)
                logger.exception("[%s] 联合盘算异常，回退 TOPS 规则出牌", self.exam_label)

        return self._fallback_decide(state, legal_keys, t0)

    def _fallback_decide(self, state: BattleState, legal_keys: set[str], t0: float) -> DecisionContract:
        """确定性 TOPS 规则兜底：先打 +1使用数卡与会自動除外的適応力α，再挂核心永续 Buff，严控夢+ 80% 线与視線/主体性窗口。"""
        hp = state.hp if state.hp is not None else self.run_state.hp
        max_hp = max(1, self.run_state.max_hp)
        need_hp80 = math.ceil(max_hp * 0.80)
        rem = state.remaining_turns if state.remaining_turns is not None else 6
        is_vo_turn = self.is_lesson or (rem in (10, 7, 4, 1))

        has_yume = any(
            f"play:{v.slot}" in legal_keys and (v.card_id == CID_YUME or "あなたがくれた夢" in (v.name or ""))
            for v in state.hand
        )
        if not self.is_lesson and has_yume and hp < need_hp80:
            for d in state.drinks:
                dk = f"drink:{d.slot}"
                if dk in legal_keys and any(
                    w in (d.name or "") for w in ("ルイボス", "スムージー", "初星水", "烏龍茶", "ラテ")
                ):
                    return DecisionContract(
                        action=Action.from_legal(dk),
                        reason=f"TOPS 规则：先喝『{d.name}』拉回 80% 体力线激活『夢+』使用数+1",
                        source="rule",
                        confidence=0.9,
                        seconds=round(time.monotonic() - t0, 3),
                        decider="battle",
                    )

        scored: list[tuple[float, str, str]] = []
        for v in state.hand:
            k = f"play:{v.slot}"
            if k not in legal_keys:
                continue
            base, up = split_card_name(v.name or "")
            cid = v.card_id or ""
            if base == "あなたがくれた夢" or cid == CID_YUME:
                s = 500.0 if hp >= need_hp80 else 195.0
            elif base in ("柔軟性α", "積極性α", "紅葉ランニング", "アイドル宣言", "スリリング"):
                s = 490.0
            elif base == "国民的アイドル":
                s = 485.0
            elif base == "適応力α" or cid == CID_ALPHA:
                # 適応力α 打出即除外、留手结束回合进捨札：非 Vo 回合不乱烧宝贵 α 或跌破 80% 血线
                if self.is_lesson or is_vo_turn:
                    s = 475.0 if hp >= 4 else 150.0
                else:
                    s = 320.0 if (hp >= need_hp80 + 3 and rem not in (5, 2)) else 80.0
            elif base == "魅惑の視線":
                s = 470.0 if rem <= (7 if up >= 3 else 5) else 130.0
            elif base in ("仕切り直し", "練習再開！"):
                s = 430.0
            elif base == "主体性α":
                s = 420.0 if rem <= 5 else 130.0
            elif base in (
                "願いの力",
                "ほぐれるひととき",
                "洗練度α",
                "わたしだけの思い出",
                "勝たしてもらうで！",
                "静かな意志",
                "天真爛漫",
            ):
                s = 395.0
            elif base in ("応用力α", "判断力α", "表現力α", "完成度α", "習熟度α", "天賦の才", "夏夜に咲く思い出"):
                s = 370.0
            elif base == "アドリブ":
                s = 385.0 if (is_vo_turn or rem <= 2) else 250.0
            elif base == "眠気":
                s = -100.0
            else:
                s = 230.0 if (is_vo_turn or rem <= 2) else 140.0
            scored.append((s, k, v.name or cid or k))

        scored.sort(key=lambda x: -x[0])
        if scored and (scored[0][0] >= 180.0 or "skip" not in legal_keys):
            best_s, best_k, best_name = scored[0]
            return DecisionContract(
                action=Action.from_legal(best_k),
                reason=f"TOPS 规则兜底：打出『{best_name}』（优先级 {best_s:.0f}）",
                source="rule",
                confidence=0.8,
                seconds=round(time.monotonic() - t0, 3),
                decider="battle",
            )
        pick_k = "skip" if "skip" in legal_keys else next(iter(legal_keys))
        return DecisionContract(
            action=Action.from_legal(pick_k),
            reason="TOPS 规则兜底：保留爆发窗口关键牌，SKIP",
            source="rule",
            confidence=0.8,
            seconds=round(time.monotonic() - t0, 3),
            decider="battle",
        )


# ================================================================
# TopsDeciders（血量 80% 线 + 回合阶段感知的龍の置物 EXAM_CARD_MOVE 动态检索）
# ================================================================
MOVE_TO_HAND_BASE_PRIORITY: dict[str, float] = {
    CID_JUUNAN: 1040.0,  # 柔軟性α (+1使用数, α集中+5)
    CID_SEKKYOKU: 1035.0,  # 積極性α (+1使用数, α次数+2)
    CID_NEGAI: 1015.0,  # 願いの力
    CID_HOGURERU: 1010.0,  # ほぐれるひととき
    CID_OMOIDE: 995.0,  # わたしだけの思い出
    "p_card-01-men-2_034": 975.0,  # 演出計画+ (絶好調4T & 永续アクティブ固定元気+2！)
    CID_KOUYOU: 970.0,  # 紅葉ランニング (+1使用数, 2抽)
    CID_KOKUMIN: 955.0,  # 国民的アイドル (+1使用数)
    "p_card-00-men-2_012": 950.0,  # アイドル宣言 (+1使用数, 2抽)
    "p_card-01-men-2_098": 945.0,  # スリリング (+1使用数, 1抽)
    "p_card-00-sup-3_027": 940.0,  # ティーパーティ (+1使用数, 1抽, 手牌全强化)
    CID_RENSHUU: 935.0,  # 練習再開！ (+1使用数)
    CID_SHIKIRI: 930.0,  # 仕切り直し (+1使用数)
    "p_card-01-men-2_099": 928.0,  # 一発勝負 (+1使用数, 1抽, 集中+8)
    CID_KANBAN: 925.0,  # 正確無比な看板づくり (+1使用数)
    CID_ALPHA: 910.0,  # 適応力α (+1使用数, 1抽)
    CID_KATASHITE: 890.0,  # 勝たしてもらうで！
    CID_ADLIB: 880.0,  # アドリブ+ (回收优先级，打分取决于定制)
    CID_TENSHIN: 860.0,  # 天真爛漫
    CID_SHIZUKA: 840.0,  # 静かな意志
    CID_SENREN: 810.0,  # 洗練度α
    "p_card-01-ref-1_098": 790.0,  # 応用力α
    "p_card-01-ref-2_121": 780.0,  # 完成度α
    "p_card-01-sup-3_253": 775.0,  # なりきりデビル
    "p_card-01-act-2_033": 770.0,  # 飛躍
    CID_NATSUYO: 760.0,  # 夏夜に咲く思い出
    CID_TENPU: 755.0,  # 天賦の才
    "p_card-00-sup-3_026": 750.0,  # 心のアルバム
    "p_card-01-men-1_025": 740.0,  # 楽観的
}


class TopsDeciders:
    """供 run_exam 局内弹窗（特别是龍の置物（紫）触发的 EXAM_CARD_MOVE）调用的血量与回合阶段感知决策器。"""

    def __init__(
        self,
        delegate=None,
        *,
        run_state: TopsRunState | None = None,
        exam_source: TopsExamStateSource | None = None,
    ):
        self.delegate = delegate
        self.run_state = run_state
        self.exam_source = exam_source

    def decide(self, page: str, state, **kw) -> DecisionContract:
        if page == "EXAM_CARD_MOVE":
            return self._card_move(state)
        if self.delegate is not None:
            return self.delegate.decide(page, state, **kw)
        raise RuntimeError(f"TopsDeciders 未处理页面 {page}")

    def _resolve_live_battle_context(self, state) -> tuple[int, int, int, bool]:
        """提取当前 (hp, max_hp, remaining_turns, has_true_heal_drink)。"""
        pf = getattr(state, "page_fields", None) or {}
        battle = getattr(state, "battle", None)
        last_raw = (self.exam_source.last_raw if self.exam_source is not None else None) or {}

        max_hp = int(
            pf.get("max_hp")
            or getattr(battle, "max_hp", None)
            or (self.run_state.max_hp if self.run_state is not None else None)
            or last_raw.get("max_stamina")
            or 0
        )
        hp_val = pf.get("hp")
        if hp_val is None and battle is not None:
            hp_val = getattr(battle, "hp", None)
        if hp_val is None:
            hp_val = last_raw.get("stamina")
        if hp_val is None and self.run_state is not None:
            hp_val = self.run_state.hp
        hp = int(hp_val if hp_val is not None else 0)

        rem_val = pf.get("remaining_turns")
        if rem_val is None and battle is not None:
            rem_val = getattr(battle, "remaining_turns", None)
        if rem_val is None and self.exam_source is not None:
            rem_val = self.exam_source.last_remaining_turns
        if rem_val is None:
            rem_val = last_raw.get("remaining_turns")
        if rem_val is None:
            rem_val = last_raw.get("remaining")
        rem_turns = int(rem_val if rem_val is not None else 6)

        drink_ids: list[str] = list(pf.get("drinks") or [])
        if not drink_ids and self.run_state is not None:
            drink_ids = list(self.run_state.drinks or [])
        has_heal_drink = any(d in TRUE_HP_HEAL_DRINK_IDS for d in drink_ids)
        return hp, max_hp, max(1, rem_turns), has_heal_drink

    def _card_move(self, state) -> DecisionContract:
        pf = getattr(state, "page_fields", None) or {}
        raw = sorted(pf.get("candidates") or [], key=lambda c: c.get("index", 0))
        dest = pf.get("destination") or "hand"
        n = max(1, int(pf.get("count") or 1))
        if not raw:
            return DecisionContract(
                Action.ui(ActionKind.WAIT, why="EXAM_CARD_MOVE 候选为空"),
                "技能卡移动：候选为空",
                "fallback",
                0.1,
                decider="card_move",
            )
        move_out = dest in ("lost", "grave")
        can_cancel = bool(pf.get("can_cancel"))
        hp, max_hp, rem_turns, has_heal_drink = self._resolve_live_battle_context(state)
        need_hp80 = math.ceil(max_hp * 0.80)
        # 只在已知体力不足且没有恢复手段时降低选牌优先级。
        prefer_yume = not max_hp or hp >= need_hp80 or has_heal_drink
        is_vo_turn = rem_turns in (10, 7, 4, 1)
        is_final_vo = rem_turns == 1

        junk_cids = {
            "p_card-01-act-1_023",  # 勢い任せ
            "p_card-01-act-1_074",  # ペース配分
            "p_card-01-men-1_008",  # 深呼吸
            "p_card-01-act-1_022",  # 準備運動
            "p_card-01-act-3_029",  # 成就
            "p_card-01-act-1_020",  # ハイタッチ
        }

        # 计划表在首轮抽牌前置顶，梦卡本来就会进入起手。紫龙直接回手仍按原策略。
        opening_top = (
            dest == "deck_top"
            and n == 1
            and self.run_state is not None
            and self.run_state.has_item("TOPS計画表")
            and self.exam_source is not None
            and self.exam_source.last_remaining_turns is None
            and len(raw) >= 3
            # Run29 S5：22 张牌首屏只读到 20 格，未识别格仍占位。
            and len(raw) >= min(20, len(self.run_state.deck) - 1)
            and any(c.get("card_id") == CID_YUME for c in raw)
        )

        # Run29 S3：三张初始卡已经占满手牌，置顶影响后续抽牌。
        fixed_opening = opening_top and {CID_YUME, CID_OMOIDE, "p_card-01-men-2_035"}.issubset(
            c.get("card_id") for c in raw
        )

        def score_cand(c: dict) -> float:
            cid = c.get("card_id")
            if opening_top:
                if cid == CID_NEGAI:
                    return 1250.0
                if cid == "p_card-01-men-2_034":
                    return 1270.0 if fixed_opening else 1230.0
            if cid == CID_SLEEP:  # 眠気
                return 1000.0 if move_out else -1000.0

            if move_out:
                # 弃牌/除外弹窗（如ミニホワイトボード开局弃3换3）：只丢废卡与开局T1不该早打的后段爆发卡（魅惑の視線/アドリブ），保留所有T1展开与核心卡！
                if cid is None:
                    return -400.0
                if cid in junk_cids:
                    return 300.0 - int(c.get("upgrade") or 0) * 20.0
                if rem_turns >= 9 and cid == CID_SHISEN:
                    return 220.0  # T1 弃入捨札先换展开牌，等中段洗牌再抽回开绝好调！
                if rem_turns >= 9 and cid == loop_scorer_id(self.run_state):
                    return 180.0
                if cid == CID_YUME:
                    return -1200.0
                if cid in MOVE_TO_HAND_BASE_PRIORITY:
                    return -MOVE_TO_HAND_BASE_PRIORITY[cid]
                # 已强化卡通常已挂或可发挥高价值，默认不主动弃置；仅未强化的非核心过渡卡开局换牌滤抽
                if int(c.get("upgrade") or 0) > 0:
                    return -120.0
                return 80.0

            # 移入手牌 / 山札顶 / 保留区（龍の置物（紫） / TOPS計画表）：动态感知 80% 血线与回合阶段！
            if cid is None:
                # TOPS 卡格里认不出的非压暗卡即为新 α 卡（主要是適応力α，自带+1使用数+1抽，低血也能安全续连！）
                return 905.0

            if cid == CID_YUME:
                if prefer_yume:
                    # 离线基准证实：只要 HP >= 80%（或有回血饮料可拉回 80%），即使 T12 捞『夢+』（不耗行动+产α+叠集中+集中3倍）也全面优于耗行动的アドリブ+！
                    return 1160.0
                # 关键护栏：HP < 80% 且无回血饮料时，打夢+没有+1使用数会直接结束回合（尤其断掉 T9/T12 Vo α无限连）！降权到所有续连卡之后！
                return 180.0

            if cid == loop_scorer_id(self.run_state):
                if is_final_vo:
                    return 1090.0 if prefer_yume else 895.0
                if is_vo_turn and rem_turns <= 4:
                    return 900.0 if prefer_yume else 620.0
                return 860.0 if prefer_yume else 520.0

            if cid == CID_SHISEN:
                return 990.0 if rem_turns <= 7 else 520.0

            if cid == CID_SHUTAI:
                return 940.0 if (rem_turns <= 5 and hp >= 18) else 360.0

            if not prefer_yume and cid in FREE_ACTION_CHAIN_CARDS:
                # 低血量时，自带+1使用数的过牌/续连卡最高优先，保证爆发回合不断连！
                return MOVE_TO_HAND_BASE_PRIORITY.get(cid, 930.0) + 40.0

            return MOVE_TO_HAND_BASE_PRIORITY.get(cid, 400.0 + int(c.get("upgrade") or 0) * 30.0)

        ordered = sorted(raw, key=lambda c: (-score_cand(c), c.get("index", 0)))
        if move_out and can_cancel:
            picks = [int(c.get("index", 0)) for c in ordered if score_cand(c) > 0][:n]
        else:
            picks = [int(c.get("index", 0)) for c in ordered[:n]]
        act = Action(ActionKind.ACTIVATE_EFFECT, {"pick_indexes": picks})
        cands = [
            Candidate(
                Action(ActionKind.ACTIVATE_EFFECT, {"pick_indexes": [int(c.get("index", 0))]}),
                note=str(c.get("card_id") or "αカード"),
            )
            for c in ordered[:4]
        ]
        hp_label = f"{hp}/{max_hp}" if max_hp else "未知"
        phase_tag = f"HP={hp_label},rem={rem_turns}"
        return DecisionContract(
            action=act,
            reason=f"TOPS 技能卡移动（→{dest}, {phase_tag}）：选槽位 {picks}（{[c.get('card_id') or 'α' for c in ordered[:n]]}）",
            source="rule",
            confidence=0.96,
            candidates=cands,
            decider="card_move",
        )
