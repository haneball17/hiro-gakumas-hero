"""偶像之路（tower）：编成 → 我们的引擎（gakumas_exam，Rust 后端）开局，和搜索的终局目标（用户 11-14：偶像之塔用 GNRPA 搜、追求三星）。

编成写法同 bench 题目 / HIRO_TOWER_LOADOUT（gkms.exam_loadout.v1）：produce_cards（「卡ID+强化/定制ID*次数」）、produce_item_ids、
starting_stamina / max_stamina、score_bonus_permils、exam（gimmick / battle_config / npc_group，缺了用 hiro.bench_bridge.tower.layer_exam 补）。
离线对拍（设计稿「偶像之路第 1 步」）：机关、回合属性（按 battle_config 的三属性权重随机，和 GKMS 逐种子一致）、倍率都是现有能力；
随机出牌 200 局的分布，集中 / やる気 和 GKMS 一致，好印象还差约 2 万（待查）。
"""

from __future__ import annotations

import logging
import os

from hiro.search.exam_env import (
    ExamUnsupported,
    bonus_permils,  # noqa: F401  原在这里，别处按 hiro.search.tower.bonus_permils 引用
)

logger = logging.getLogger(__name__)

# N243：没有层绑定（tower_bindings.json，采集数据、不进仓库）时，按编成页的三属性和倍率反推这一层的 battle_config。
# 会把这一场的出牌从 uinet 换成偶像之路搜索，按惯例开关缺省关（HIRO_TOWER_INFER_CONFIG=1 开）
INFER_ENV = "HIRO_TOWER_INFER_CONFIG"


class TowerExamUnknown(ExamUnsupported):
    """偶像之路这一层的考试设置（battle_config）查不到：搜索开不了局。原来是 exam_env 里裸的 KeyError（N243）。"""


def _infer_on() -> bool:
    return os.environ.get(INFER_ENV, "").strip().lower() in ("1", "true", "on", "yes")


def complete_loadout(lo: dict) -> dict:
    """编成缺的考试设置（机关 / battle_config / 对手组 / 层道具）用 layer_exam 补；已有的不动。
    battle_config 补不上（没有层绑定）时：开关 HIRO_TOWER_INFER_CONFIG 开着就按编成页三属性 + 倍率反推（tower.infer_battle_config）；
    还是没有就抛 TowerExamUnknown，原因写清楚（执行层据此整场退回 uinet，并在任务日志打 ⚠）。"""
    from hiro.bench_bridge import tower as tw

    lo = dict(lo)
    ex = dict(lo.get("exam") or {})
    lex = None
    if not (ex.get("produce_exam_battle_config_id") and ex.get("produce_exam_gimmick_effect_group_id")):
        mechanic = lo.get("mechanic")
        if mechanic is None and _infer_on() and not tw.layer_mechanics(lo["tower_id"], int(lo["layer"])):
            # 没有层绑定（N243）：这一层考哪种机制按主回忆偶像卡的考试类型定，机关 / 对手组 / 层道具再按命名规则查
            mechanic = tw.idol_mechanic(lo.get("idol_card_id"))
            if mechanic:
                lo["mechanic"] = mechanic
        lex = tw.layer_exam(lo["tower_id"], int(lo["layer"]), mechanic)
        for k, v in ((lex or {}).get("exam") or {}).items():
            if v is not None and not ex.get(k):
                ex[k] = v
        items = list(lo.get("produce_item_ids") or [])
        for i in (lex or {}).get("exam", {}).get("produce_item_ids") or []:
            if i not in items:
                items.append(i)
        lo["produce_item_ids"] = items
    if not ex.get("produce_exam_battle_config_id"):
        where = f"偶像之路 {lo.get('tower_id')} 第 {lo.get('layer')} 层"
        why = "没有层绑定（tower_bindings.json）"
        if _infer_on():
            cid, how = tw.infer_battle_config(
                lo["tower_id"],
                lo.get("stage_params") or [],
                _permil_list(lo.get("score_bonus_permils")),
                lo.get("turns"),
            )
            if cid:
                logger.info("%s：%s，%s → %s", where, why, how, cid)
                ex["produce_exam_battle_config_id"] = cid
                _check_gimmick(ex, lex, where)
            else:
                raise TowerExamUnknown(f"{where}的考试设置查不到：{why}，按画面倍率也反推不出（{how}）")
        else:
            raise TowerExamUnknown(f"{where}的考试设置查不到：{why}；设 {INFER_ENV}=1 可按编成页三属性 + 倍率反推")
    lo["exam"] = ex
    lo["produce_cards"] = with_initial_cards(list(lo.get("produce_cards") or []), lo.get("idol_card_id"))
    return lo


def _check_gimmick(ex: dict, lex: dict | None, where: str) -> None:
    """反推出 battle_config 之后：机关（gimmick）要么已经定了，要么这一层没有机关；有几个变体分不出时不开局（CodeRabbit #540）。
    倍率只定得出 battle_config，定不出机关；按「没有机关」的模型出牌不如整场 uinet。机制都不知道时列不出变体，同样不开局。"""
    if ex.get("produce_exam_gimmick_effect_group_id"):
        return
    variants = (lex or {}).get("gimmick_variants")
    if variants is None:
        raise TowerExamUnknown(f"{where}的机关查不到：不知道这一层考哪种机制，列不出机关变体")
    if len(variants) > 1:
        raise TowerExamUnknown(f"{where}的机关不确定：{len(variants)} 个变体（{', '.join(variants)}），画面上分不出")


def _permil_list(pm) -> list[int]:
    """score_bonus_permils 的两种写法（[Vo, Da, Vi] / {"1": …, "2": …, "3": …}）→ [Vo, Da, Vi]；读不全返回 []。"""
    if isinstance(pm, dict):
        pm = [pm.get(k, pm.get(int(k))) for k in ("1", "2", "3")]
    if not isinstance(pm, (list, tuple)) or len(pm) != 3:
        return []
    vals = [int(v) for v in pm if isinstance(v, (int, float))]
    return vals if len(vals) == 3 else []


def with_initial_cards(cards: list, idol: str | None) -> list:
    """编成页读到的牌组补上游戏开局另加的 2 张基本卡（tower.Master.idol_initial_cards，同 bench_bridge.screen._with_initial_cards）：
    已经在里面的不重复加（bench 题本来就带）。没有偶像 id / 主数据时原样返回。"""
    if not cards or not idol:
        return cards
    try:
        from hiro.bench_bridge.tower import master

        extra = master().idol_initial_cards(idol)
    except Exception:  # noqa: BLE001
        return cards
    from hiro.search.loadout import parse_deck_entry

    have = {parse_deck_entry(c)[0] for c in cards}
    return cards + [c for c in extra if c not in have]


def tower_env(lo: dict, seed: int):
    """编成 → 我们的引擎对局（FidelityBattle，Rust 后端时是 NativeBattle，.rx 是 gakumas_exam_rs.Exam）。通用部分在 exam_env。"""
    from hiro.search.exam_env import exam_env

    return exam_env(lo, seed, guid_prefix="card-tower")


def objective(lo: dict, rivals: list | None = None) -> dict:
    """search / plan_many 的目标参数：rivals（对手终局分，优先用画面读到的；没有用主数据区间的上限，保守）、通关条件。"""
    from hiro.bench_bridge import tower as tw

    out: dict = {"rivals": [], "lost_ssr_max": None, "debuffs_min": None}
    if rivals:
        out["rivals"] = sorted((int(x) for x in rivals), reverse=True)
    else:
        lex = tw.layer_exam(lo["tower_id"], int(lo["layer"]), lo.get("mechanic")) or {}
        out["rivals"] = sorted((int(hi) for _, hi in lex.get("rivals") or []), reverse=True)
    for c in tw.star_conditions(int(lo["layer"])):
        if c.get("field") == "lost_ssr" and c.get("op") == "<=":
            out["lost_ssr_max"] = int(c["value"])
        elif c.get("field") == "debuffs" and c.get("op") == ">=":
            out["debuffs_min"] = int(c["value"])
    return out


EVAL_SECONDS = 1.0  # 编成评估：每个世界搜多少秒（协调 11-14 同意：16 个世界 × GNRPA）


def rust_available() -> bool:
    try:
        import gakumas_exam_rs as rs
    except ImportError:
        return False
    return hasattr(rs, "plan_many")


def evaluate_rust(loadouts: list[dict], seeds: list[int], *, budget_s: float | None = None, detail: bool = True, workers: int | None = None,
                  seconds: float | None = None, **_) -> list[list]:  # fmt: skip
    """编成评估（接口同 hiro.bench_bridge.tower.evaluate）：每个编成按每个种子开一局，plan_many 在每个世界里从开局搜一整局
    （世界内牌序当真，偏乐观但对所有编成一样）。detail=True 时每局 {score, first, stars, conditions}，否则终局分。
    不依赖 GKMS（用户 11-14：编成评估不绑死 uinet / GKMS）。budget_s 不够跑完时，按时间缩每个世界的秒数。"""
    import gakumas_exam_rs as rs

    secs = EVAL_SECONDS if seconds is None else float(seconds)
    n = max(1, len(loadouts) * len(seeds))
    threads = 0 if not workers else int(workers)
    if budget_s is not None:
        import os

        cores = max(1, (os.cpu_count() or 2) - 1) if not threads else threads  # noqa: SIM212
        secs = max(0.1, min(secs, float(budget_s) * cores / n * 0.9))
    out = []
    for lo in loadouts:
        lo = complete_loadout(lo)
        obj = objective(lo, lo.get("rivals"))
        rxs = [tower_env(lo, int(s)).rx for s in seeds]
        res = rs.plan_many(rxs, seconds=secs, threads=threads, seed=int(seeds[0]) if seeds else 0, **obj)
        top = max(obj["rivals"]) if obj["rivals"] else None
        has_cond = obj["lost_ssr_max"] is not None or obj["debuffs_min"] is not None
        row = []
        for _value, raw, stars in res:
            if not detail:
                row.append(int(raw))
                continue
            first = top is not None and raw > top
            conds = (
                [{"text": "通关条件", "field": None, "got": None, "ok": (stars >= 3) if first else None}]
                if has_cond
                else []
            )
            row.append({"score": int(raw), "first": bool(first), "stars": int(stars), "conditions": conds})
        out.append(row)
    return out
