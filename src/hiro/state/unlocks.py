"""账号开放档案：这个账号开放了哪些模式 / 功能（设计 docs/ryugi/specs/2026-12-03-low-level-account-fallback-design.md 4.1 / 4.2）。

档案形如 {"modes": {"hif": {"state": "locked", "hint": "…で解放"}}, "features": {...}, "checked_at": "…"}，
state 是 open / locked / unknown；hint 是游戏里的解锁条件原文。键用点号路径，如 "modes.hif"、"features.difficulty.hajime.master"。
locked 的节点另带 checked_at（记下的时刻，epoch 秒）：难度锁靠它判过期（prepare_start.difficulty_locked）；没有的旧记录当已过期。
开放情况看游戏画面（切替框横幅上的锁和「…で解放」），不按 PLv 猜：12-03 实机，PLv 不低时 H.I.F 要親愛度 Lv27 照样锁着。
"""

from __future__ import annotations

import logging
import time

logger = logging.getLogger(__name__)

OPEN, LOCKED, UNKNOWN = "open", "locked", "unknown"
NAMES = {"hajime": "初", "nia": "N.I.A", "hif": "H.I.F"}


class FeatureLocked(RuntimeError):
    """这个账号还没有这项能力（模式 / 难度 / 日常入口没解锁）。各流程按兜底清单接住：跳过、换路或停下说清楚。"""

    def __init__(self, feature: str, hint: str | None = None):
        self.feature, self.hint = feature, hint
        name = label(feature)
        super().__init__(f"{name} 还没解锁" + (f"（{hint}）" if hint else ""))


def label(feature: str) -> str:
    """给人看的名字：modes.hif → H.I.F；其余用最后一段。"""
    last = feature.rsplit(".", 1)[-1]
    return NAMES.get(last, last) if feature.startswith("modes.") else last


def empty() -> dict:
    return {"modes": {}, "features": {}}


def _node(arch: dict, feature: str) -> dict | None:
    group, _, key = feature.partition(".")
    return (arch.get(group) or {}).get(key)


def state_of(arch: dict, feature: str) -> str:
    return (_node(arch, feature) or {}).get("state") or UNKNOWN


def hint_of(arch: dict, feature: str) -> str | None:
    return (_node(arch, feature) or {}).get("hint")


def _keep_old(old: dict | None, new: dict) -> bool:
    """合并时保留旧值：新的是 unknown；或者旧的是 open、新的是 locked 却没有原文（读错一次不让开放的倒退）。"""
    if not old or old.get("state") in (None, UNKNOWN):
        return False
    if new.get("state") in (None, UNKNOWN):
        return True
    return old.get("state") == OPEN and new.get("state") == LOCKED and not new.get("hint")


def merge(old: dict, new: dict) -> dict:
    out = {g: dict((old or {}).get(g) or {}) for g in ("modes", "features")}
    for g in ("modes", "features"):
        for k, v in ((new or {}).get(g) or {}).items():
            if not _keep_old(out[g].get(k), v):
                out[g][k] = {"state": v.get("state") or UNKNOWN, "hint": v.get("hint")}
                if v.get("checked_at") is not None:
                    out[g][k]["checked_at"] = v["checked_at"]
    if (old or {}).get("checked_at"):
        out["checked_at"] = old["checked_at"]
    return out


def _open_store():
    from hiro.cli.store import open_store

    return open_store()


def load() -> dict:
    """当前账号的档案；资料库打不开就返回空档案（全当 unknown），不挡任务。"""
    try:
        return _open_store().unlocks()
    except Exception as e:  # noqa: BLE001  档案只是提示，读不到照常跑
        logger.info("读不到开放档案，全当不知道：%s", e)
        return empty()


def checked_at_of(arch: dict, feature: str) -> float | None:
    """节点的记录时刻（epoch 秒）；没有 / 不是有限数字都是 None。"""
    t = (_node(arch, feature) or {}).get("checked_at")
    if isinstance(t, bool) or not isinstance(t, (int, float)) or t != t or t in (float("inf"), float("-inf")):
        return None
    return float(t)


def record(feature: str, state: str, hint: str | None = None) -> None:
    """运行中撞到锁 / 切成功时回写（下次开跑前就跳过）；写不进去只记日志。
    当前账号还没识别出来就不写：档案按账号存，不往空账号的 key 里写。"""
    group, _, key = feature.partition(".")
    try:
        store = _open_store()
        if store.current_account() is None:
            logger.info("还没识别出当前账号，开放档案不回写（%s=%s）", feature, state)
            return
        node = {"state": state, "hint": hint}
        if state == LOCKED:
            node["checked_at"] = time.time()  # 锁会因玩家推进解开：带时间，调用方按它过期
        store.save_unlocks({group: {key: node}})
    except Exception as e:  # noqa: BLE001
        logger.warning("开放档案没写成（%s=%s）：%s", feature, state, e)
