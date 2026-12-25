"""TOPS 策略只从本次候选中选择。下标与屏幕坐标的对应关系留在运行时。"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from hiro import strategy
from hiro.brain import plugin_gate
from hiro.contracts import Action, Decision

if TYPE_CHECKING:
    from hiro.brain.tops import TopsRunState

logger = logging.getLogger(__name__)


def _invalid(page: str, d: Decision, count: int | None, kw: dict) -> str | None:
    args = d.action.args
    idx = args.get("select")
    if set(args) != {"select"} or type(idx) is not int or count is None or not 0 <= idx < count:
        return "需要当前候选列表内的整数下标"
    return None


def choose(page: str, state: TopsRunState, choices: list[dict[str, Any]]) -> int | None:
    """返回原列表下标；未配置、无候选、放弃、越界或超时时保留内置决策。"""
    if not choices or not enabled(page, state):
        return None
    idol = state.idol_id or None
    view = {
        k: getattr(state, k)
        for k in (
            "idol_id",
            "formation_no",
            "plan",
            "run_no",
            "section",
            "hp",
            "max_hp",
            "bonus_pct",
            "p_points",
            "tickets",
            "deck",
            "item_names",
            "drinks",
            "breakthroughs",
            "screen_only",
            "lesson_attr",
        )
    }
    d, error = plugin_gate.produce_decide(
        page,
        view,
        len(choices),
        {"choices": choices},
        context=lambda: {"mode": "tops", "family": "tops", "idol": idol},
        invalid=_invalid,
        mode="tops",
        idol=idol,
    )
    if error:
        logger.warning("TOPS %s：%s", page, error)
    if d is None:
        return None
    idx = d.action.args["select"]
    logger.info("TOPS %s 插件 %s 选中候选 %d：%s", page, d.plugin, idx, d.reason)
    return idx


class PriorityAdvisor:
    """按配置中名字、ID 或突破编号的先后次序匹配，没命中时交还内置策略。"""

    id = "tops_priority"
    version = "1.0"
    contracts = "1"
    pages = frozenset(strategy.TOPS_PAGES)

    def begin(self, context: dict) -> None:
        pass

    def end(self, result: dict | None) -> None:
        pass

    def decide(self, page: str, state: dict, *, n_options: int | None, kw: dict) -> Decision | None:
        # 连续多局可能换角色，不缓存第一局的角色配置。
        opts = strategy.current().options_for(self.id, "tops", state["idol_id"])
        priority = opts.get(page)
        if not isinstance(priority, list):
            return None
        for key in priority:
            if not isinstance(key, str) or not key:
                continue
            for i, c in enumerate(kw["choices"]):
                if key in c["keys"]:
                    return Decision(Action.event_select(i), reason=f"优先选择 {key}", source="plugin")
        return None


def enabled(page: str, state: TopsRunState) -> bool:
    return strategy.current().produce_for(page, "tops", getattr(state, "idol_id", None)) is not None


def pick_reward(state: TopsRunState, details: list[dict], scores: list[float]) -> int | None:
    choices = []
    slots = []
    for i, detail in enumerate(details):
        items = detail.get("items") or []
        names = [it["name"] for it in items if it.get("name")]
        if names:
            slots.append(i)
            choices.append({"keys": names, "items": items, "score": scores[i]})
    idx = choose("TOPS_REWARD", state, choices)
    return slots[idx] if idx is not None else None


def pick_breakthrough(state: TopsRunState, infos: list[dict], scores: list[float]) -> int | None:
    slots = [i for i, info in enumerate(infos) if info.get("code") not in (None, "", "unknown")]
    choices = [{"keys": [infos[i]["code"], infos[i]["label"]], "bonus": infos[i], "score": scores[i]} for i in slots]
    idx = choose("TOPS_BREAKTHROUGH", state, choices)
    return slots[idx] if idx is not None else None


def pick_card(
    page: str, state: TopsRunState, cards: list[dict], eligible: list[int], default: int | None
) -> int | None:
    from hiro.brain.tops import split_card_name

    choices = []
    for i in eligible:
        c = cards[i]
        name, up = split_card_name(c["name"])
        choices.append(
            {
                "keys": [name, c.get("card_id")],
                "name": name,
                "upgrade": c.get("upgrade", up),
                "customized": bool(c.get("customized")),
            }
        )
    idx = choose(page, state, choices)
    return eligible[idx] if idx is not None else default
