"""TOPS 的路线由考试配置决定。仅有默认回忆并不代表这条路线可用。"""

from __future__ import annotations

import sqlite3

from hiro import master
from hiro.state.catalog import CatalogUnavailable

ROUTES = {"Sense": 1, "Logic": 2, "Anomaly": 3}
BUTTONS = {"Sense": "センス", "Logic": "ロジック", "Anomaly": "アノマリー"}


def configured() -> list[str]:
    """开局前核对路线设置和十关数据。是否正在开放还需看游戏入口。"""
    try:
        settings = {r[0] for r in master.rows("SELECT id FROM RefineSetting")}
        exams = {r[0] for r in master.rows("SELECT id FROM RefineStepAudition")}
    except (CatalogUnavailable, sqlite3.Error):
        return []
    return [
        name
        for name, plan in ROUTES.items()
        if f"refine_setting-refine_plan{plan}" in settings
        and all(f"refine_step_audition-refine_plan{plan}-section_{n:02d}" in exams for n in range(1, 11))
    ]


def idol_plan(idol_id: str) -> int | None:
    rows = master.rows("SELECT planType FROM IdolCard WHERE id = ?", idol_id)
    return next((n for n in ROUTES.values() if rows and rows[0][0] == f"ProducePlanType_Plan{n}"), None)


def can_resume(state: dict) -> bool:
    if state.get("settled") or not 1 <= state.get("section", 0) <= 10:
        return False
    if state.get("screen_only") is True:
        return (
            state.get("plan") in ROUTES.values()
            and state.get("run_no", 0) > 0
            and 10 <= state.get("max_hp", 0) <= 150
            and 0 <= state.get("hp", -1) <= state["max_hp"]
        )
    return bool(state.get("idol_id") and state.get("deck"))
