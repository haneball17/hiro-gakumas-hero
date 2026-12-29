"""回忆分片（资料库扫描设计 5.1）：一片 = 一个流派（技能卡的プラン）× 一个获得模式（プロデュース），共 12 片。
游戏回忆选择页的「ソート・フィルタ」能按这两组筛选；扫描一次只扫一片，资料库按片记录。"""

from __future__ import annotations

PLANS = ("sense", "logic", "anomaly", "common")
PRODUCES = ("hajime", "nia", "hif")
SLICES = tuple(f"{p}:{m}" for p in PLANS for m in PRODUCES)


def slice_key(plan: str, produce: str) -> str:
    if plan not in PLANS or produce not in PRODUCES:
        raise ValueError(f"没有这一片：{plan} × {produce}")
    return f"{plan}:{produce}"


PLAN_CODES = {"sense": "ProducePlanType_Plan1", "logic": "ProducePlanType_Plan2", "anomaly": "ProducePlanType_Plan3",
              "common": "ProducePlanType_Common"}  # fmt: skip


def _card_plan(card_id: str) -> str | None:
    try:
        from hiro import master

        c = master.card(card_id)
    except Exception:  # noqa: BLE001  主数据不在
        return None
    return c.plan_type if c else None


def slice_of(entry: dict, *, plan_of=None) -> str | None:
    """一份回忆在哪一片（#455：导入的回忆没有扫描时记的片）：有 slice 就用；否则流派看技能卡的プラン（同游戏筛选，
    12-07 实机对照）、获得模式看 produce（hajime / nia / hif）或 produce_id（produce-005 这种）。认不出、赠送回忆（gift）返回 None。"""
    if entry.get("slice") in SLICES:
        return entry["slice"]
    if entry.get("gift"):
        # 赠送回忆（新手礼物、H.I.F 赠送…，游戏数据里没有 produceId）在「獲得シナリオ」筛选里哪一片都不出现（#454 第 15 条）；
        # 12-07 的转换给过 produce=hif，标了 gift 就不认（rc.3 C：在 sense:hif 片找了 39 格找不到）
        return None
    from hiro.state.modes import family

    produce = entry.get("produce") if entry.get("produce") in PRODUCES else family(entry.get("produce_id"))
    card_id = (entry.get("card") or {}).get("card_id")
    code = (plan_of or _card_plan)(card_id) if card_id else None
    plan = next((k for k, v in PLAN_CODES.items() if v == code), None)
    return slice_key(plan, produce) if plan and produce in PRODUCES else None


def slices_for_plan(plan: str | None) -> list[str]:
    """一局要用的片：偶像卡流派的 3 片 + 共通的 3 片；流派不知道（None）时 12 片全要。"""
    if plan is None:
        return list(SLICES)
    return [slice_key(plan, m) for m in PRODUCES] + [slice_key("common", m) for m in PRODUCES]


# 游戏「ソート・フィルタ」弹窗里的复选框文字（按包含找；11-26 实机）
PLAN_LABELS = {"sense": "センス", "logic": "ロジック", "anomaly": "アノマリー", "common": "共通"}
PRODUCE_LABELS = {"hajime": "定期公演", "nia": "AUDITION", "hif": "FESTIVAL"}


SWITCH = "HIRO_MEMORY_SLICES"


def enabled() -> bool:
    """「回忆按片扫描」开关（D10 用户 11-26 18:14 定：缺省开）：环境变量 HIRO_MEMORY_SLICES 设了以它为准；没设看初星助手设置
    （HIRO_HOME/settings.json 的 memory_slices_off，玩家在设置里关了才是 true）。关着时扫描回忆照旧整表滚动扫、出方案照旧用整表快照。"""
    import json
    import os

    v = os.environ.get(SWITCH)
    if v is not None and v.strip():
        return v.strip().lower() in ("1", "on", "true", "yes")
    try:
        from hiro.cli.home import hiro_home

        return not json.loads((hiro_home() / "settings.json").read_text(encoding="utf-8")).get("memory_slices_off")
    except (OSError, ValueError, AttributeError):
        return True  # 没有设置文件（命令行直接用、初星助手还没存过设置）：按缺省开
