"""Windows DMM H.I.F 本战 R2 首批考试可见状态直接读取与整组回退（任务 5）。

设计要点：
- 首批仅覆盖 H.I.F 本战 R2 的三项可见状态：remaining_turns（剩余回合）、hp（当前体力）、score（当前分数）；
- 三个数值必须来自同一 DMM 会话、同一考试实例、同一决策点的一次原子稳定快照，全部校验通过后整组采用；
- 任一字段缺失、类型/范围非法、界面被弹窗遮挡、分数滚动不稳定、会话/考试归属不匹配，
  或出牌后无法通过快照序号/游戏帧号确认新鲜度时（HTTP 返回时间戳不能单独证明已更新），
  一律整组回退到同一会话的现有视觉识别，绝不混拼半组直接读数与半组视觉读数；
- 双路对照默认关闭（HIRO_DMM_R2_DUAL_COMPARE=1 仅在实机验收时手动开启）：
  开启时仍由视觉读数决定出牌，同时记录直接读数、视觉读数、差值与回退原因。
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from hiro_local.gaku_client.r2 import decode_r2_ui_snapshot
from hiro_local_core.contracts import DecisionPoint, DualCompareDiff, R2Choice, R2Sample
from hiro_local_core.r2 import IDENTITY_STOP_REASONS, R2Selector
from hiro_local_core.r2 import R2_FIELDS as CORE_R2_FIELDS
from hiro_local_core.r2 import is_hif_r2 as _core_is_hif_r2

logger = logging.getLogger(__name__)
DEFAULT_FAULT_STATE_FILE = Path.home() / ".hiro" / "dmm-r2-fault-state.json"

R2_FIELDS = CORE_R2_FIELDS
TRUSTED_R2_SOURCE_KINDS = frozenset({"runtime_model", "committed_state"})

# 已知客户端布局节点路径片段（来自 hiro.vision.hif / 客户端布局，待实机采样校准锁定）
_TURN_PATH_HINTS = ("ExamAuditionTurnView/txt/TurnValue", "RemainingTurn", "TurnValue")
_TURN_LABEL_EXCLUDES = ("ExamAuditionTurnView/TurnValue",)
_EXTRA_TURN_PATH_HINTS = ("ExtraTurn", "AddTurn", "TurnPlus")
_HP_PATH_HINTS = ("GaugeRoot/Text/StaminaValue", "HpValue", "HPValue")
_HP_EXCLUDES = ("CostGroup/", "HandPresenter/")
_SCORE_PATH_HINTS = ("MyScoreValue", "PlayerScoreValue", "ScoreValue", "CurrentScore", "ExamAuditionScoreRankingView")
_GENKI_PATH_HINTS = ("GenkiValue",)
_PITEM_CHARGE_PATH_HINTS = ("PItemCharge", "ItemCount", "RemainCount", "LimitValue")
_ATTR_PATH_HINTS = ("TurnType", "LessonType", "AttrName", "ParamType", "ExamAuditionBonusScheduleView/Root/TypeName")
_MULTIPLIER_PATH_HINTS = ("Multiplier", "BonusRate", "Percent", "RateValue", "BonusTextLayout/BonusValue")
_RANK_PATH_HINTS = ("RankValue", "MyRank", "RankingPosition")
_HAND_CARD_PATH_HINTS = ("HandCard", "SkillCardSlot", "CardSlot", "ExamCardButtonImage")
_DRINK_PATH_HINTS = ("DrinkSlot", "PDrink", "DrinkItem")
_STATUS_PATH_HINTS = ("StatusEffect", "BuffIcon", "ExamStatus", "ExamMainBuffView", "ExamBuffList")

_INT_RE = re.compile(r"^\s*([0-9][0-9,]*)\s*$")
_EXTRA_RE = re.compile(r"^\s*\+\s*([1-9])\s*$")
_PCT_RE = re.compile(r"(\d{2,4})\s*%")


def is_hif_r2(exam_label: str | None) -> bool:
    """判断当前考试标签是否属于 H.I.F 本战 R2（支持 r2 / r2#2 等重试后缀）。"""
    return _core_is_hif_r2(exam_label)


def dual_compare_enabled(env: dict[str, str] | None = None) -> bool:
    """双路对照默认关闭，仅在实机验收时显式设 HIRO_DMM_R2_DUAL_COMPARE=1 开启。"""
    src = os.environ if env is None else env
    val = (src.get("HIRO_DMM_R2_DUAL_COMPARE") or "0").strip().lower()
    return val in ("1", "true", "on", "yes")


def parse_r2_fault_inject(env: dict[str, str] | None = None) -> tuple[int, str] | None:
    """解析可移除的实机故障注入配置 HIRO_DMM_R2_FAULT_INJECT_DP（格式：<决策点序号>[:<字段名>]）。"""
    src = os.environ if env is None else env
    raw = (src.get("HIRO_DMM_R2_FAULT_INJECT_DP") or "").strip()
    if not raw or raw in ("0", "off", "false", "none"):
        return None
    dp_str, _, field_raw = raw.partition(":")
    try:
        dp = int(dp_str.strip())
    except ValueError:
        return None
    if dp <= 0:
        return None
    target_field = (field_raw.strip() or "score").lower()
    if target_field not in R2_FIELDS:
        target_field = "score"
    return dp, target_field


def r2_fault_run_id(env: dict[str, str] | None = None) -> str | None:
    """获取整局 R2 故障注入验收身份 HIRO_DMM_R2_FAULT_RUN_ID；未设置返回 None。"""
    src = os.environ if env is None else env
    raw = (src.get("HIRO_DMM_R2_FAULT_RUN_ID") or "").strip()
    return raw or None


def r2_fault_state_path(env: dict[str, str] | None = None) -> Path:
    """获取 R2 单次注入持久化状态文件路径。"""
    src = os.environ if env is None else env
    raw = (src.get("HIRO_DMM_R2_FAULT_STATE_FILE") or "").strip()
    return Path(raw) if raw else DEFAULT_FAULT_STATE_FILE


def is_r2_fault_consumed(
    *,
    run_id: str | None = None,
    session: Any = None,
    env: dict[str, str] | None = None,
) -> bool:
    """检查当前验收局（或当前 session）是否已消耗过一次受控 R2 故障注入。"""
    if session is not None and getattr(session, "_r2_fault_injected_done", False):
        return True
    rid = run_id if run_id is not None else r2_fault_run_id(env)
    if not rid:
        return False
    path = r2_fault_state_path(env)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return False
    runs = data.get("runs") if isinstance(data, dict) else None
    return isinstance(runs, dict) and rid in runs


def mark_r2_fault_consumed(
    *,
    run_id: str | None = None,
    session: Any = None,
    decision_point: int,
    field_name: str,
    snapshot_seq: int | None = None,
    env: dict[str, str] | None = None,
) -> None:
    """记录当前验收局（及 session）已消耗本局唯一的 R2 故障注入。"""
    if session is not None:
        with contextlib.suppress(Exception):
            session._r2_fault_injected_done = True
    rid = run_id if run_id is not None else r2_fault_run_id(env)
    if not rid:
        return
    path = r2_fault_state_path(env)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {}
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        data = {}
    runs = data.get("runs")
    if not isinstance(runs, dict):
        runs = {}
    runs[rid] = {
        "decision_point": decision_point,
        "field": field_name,
        "snapshot_seq": snapshot_seq,
        "at": time.time(),
    }
    data["runs"] = runs
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".tmp-{os.getpid()}")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def maybe_inject_r2_fault(
    snap: DirectExamSnapshot | None,
    *,
    decision_point: int,
    already_injected: bool,
    env: dict[str, str] | None = None,
    eligible: bool = True,
    run_id: str | None = None,
    session: Any = None,
) -> tuple[DirectExamSnapshot | None, bool]:
    """按 HIRO_DMM_R2_FAULT_INJECT_DP 在首个健康决策点单次移除一个字段，整局只触发一次。"""
    spec = parse_r2_fault_inject(env)
    if spec is None:
        return snap, already_injected
    rid = run_id if run_id is not None else r2_fault_run_id(env)
    if already_injected or is_r2_fault_consumed(run_id=rid, session=session, env=env):
        return snap, True
    if snap is None:
        return snap, False
    if not eligible:
        return snap, False
    target_dp, target_field = spec
    if decision_point < target_dp:
        return snap, False
    mark_r2_fault_consumed(
        run_id=rid,
        session=session,
        decision_point=decision_point,
        field_name=target_field,
        snapshot_seq=snap.snapshot_seq,
        env=env,
    )
    logger.info(
        "R2 受控单次故障注入已触发：run_id=%s, dp=%d, field=%s, snapshot_seq=%s",
        rid or "<session>",
        decision_point,
        target_field,
        snap.snapshot_seq,
    )
    return replace(snap, **{target_field: None}), True


@dataclass(frozen=True)
class DirectExamSnapshot:
    """一次来自 GakuAutoTools 的原子考试可见状态快照。"""

    session_key: str
    exam_id: str
    decision_point: int
    snapshot_seq: int | None
    remaining_turns: int | None
    hp: int | None
    score: int | None
    stable: bool | None = True
    occluded: bool | None = False
    modal_open: bool = False
    http_received_at: float = 0.0
    source_kind: str = "runtime_model"
    state_seq: int | None = None
    exam_instance_id: str | None = None
    action_reflected: bool | None = True
    available: bool = True

    def values(self) -> dict[str, int | None]:
        return {
            "remaining_turns": self.remaining_turns,
            "hp": self.hp,
            "score": self.score,
        }


@dataclass(frozen=True)
class DualCompareRecord:
    """双路对照单步核对记录（用于实机验收核对分数滚动、回合切换、遮挡与整组回退）。"""

    decision_point: int
    direct_values: dict[str, int | None] | None
    vision_values: dict[str, int | None]
    diffs: dict[str, tuple[int | None, int | None]]
    fallback_reason: str | None
    snapshot_seq: int | None
    effective_source: str  # "vision" | "direct"


@dataclass(frozen=True)
class R2Resolution:
    """单次决策点的三项数值解析结果（整组直接读数或整组视觉回退）。"""

    values: dict[str, int | None]
    source: str  # "direct" | "vision"
    fallback_reason: str | None = None
    compare_record: DualCompareRecord | None = None


class HifR2DirectObserver:
    """H.I.F 本战 R2 首批三项数值直接读取器，内部委托 hiro_local_core.r2.R2Selector 保证原子整组采用与整组回退。"""

    def __init__(
        self,
        *,
        session_key: str,
        exam_id: str,
        exam_label: str = "r2",
        dual_compare: bool | None = None,
        strict_identity_stop: bool = True,
    ) -> None:
        self.session_key = session_key
        self.exam_id = exam_id
        self.exam_label = exam_label
        self.dual_compare = dual_compare_enabled() if dual_compare is None else bool(dual_compare)
        self._selector = R2Selector(
            binding_key=session_key,
            exam_id=exam_id,
            exam_label=exam_label,
            dual_compare=self.dual_compare,
            strict_identity_stop=strict_identity_stop,
        )
        self._last_committed_seq: int | None = None
        self._last_committed_state_seq: int | None = None
        self._bound_exam_instance_id: str | None = None
        self._requires_seq_advance = False
        self.compare_log: list[DualCompareRecord] = []
        self.source_counts: dict[str, int] = {"direct": 0, "vision": 0}
        self.fallback_counts: dict[str, int] = {}
        self.last_resolution: R2Resolution | None = None

    def _to_point(
        self,
        decision_point: int,
        snap: DirectExamSnapshot | None,
        *,
        sample_id: str | None = None,
    ) -> DecisionPoint:
        return DecisionPoint(
            binding_key=snap.session_key if snap is not None else self.session_key,
            exam_id=snap.exam_id if snap is not None else self.exam_id,
            decision_id=decision_point,
            sample_id=sample_id,
        )

    def _to_sample(self, snap: DirectExamSnapshot | None, *, point: DecisionPoint) -> R2Sample | None:
        if snap is None:
            return None
        return R2Sample(
            point=point,
            source_kind=snap.source_kind,
            available=snap.available,
            exam_instance_id=snap.exam_instance_id,
            state_seq=snap.state_seq,
            snapshot_seq=snap.snapshot_seq,
            stable=snap.stable,
            occluded=snap.occluded,
            modal_open=snap.modal_open,
            action_reflected=snap.action_reflected,
            remaining_turns=snap.remaining_turns,
            hp=snap.hp,
            score=snap.score,
        )

    def _sync_from_selector(self, choice: R2Choice | None = None) -> None:
        self._last_committed_seq = self._selector.last_committed_seq
        self._last_committed_state_seq = self._selector.last_committed_state_seq
        self._bound_exam_instance_id = self._selector.bound_exam_instance_id
        self._requires_seq_advance = self._selector.requires_seq_advance
        self.source_counts = dict(self._selector.source_counts)
        self.fallback_counts = dict(self._selector.fallback_counts)
        if choice is not None and not choice.from_cache and choice.compare_diff is not None:
            self.compare_log.append(self._to_compare_record(choice.compare_diff))

    @staticmethod
    def _to_compare_record(diff: DualCompareDiff) -> DualCompareRecord:
        return DualCompareRecord(
            decision_point=diff.decision_id,
            direct_values=diff.direct_values,
            vision_values=diff.vision_values,
            diffs=diff.diffs,
            fallback_reason=diff.fallback_reason,
            snapshot_seq=diff.snapshot_seq,
            effective_source=diff.effective_source,
        )

    def _to_resolution(self, choice: R2Choice) -> R2Resolution:
        source = "stop" if choice.kind == "stop" else ("direct" if choice.kind == "direct" else "vision")
        rec = self._to_compare_record(choice.compare_diff) if choice.compare_diff is not None else None
        res = R2Resolution(
            values=dict(choice.raw_values),
            source=source,
            fallback_reason=choice.reason,
            compare_record=rec,
        )
        self.last_resolution = res
        return res

    def summary(self) -> dict[str, Any]:
        """按来源汇总本次 R2 考试决策的直接读取/视觉回退次数与回退原因分布。"""
        return self._selector.summary()

    def try_direct_only(
        self,
        *,
        decision_point: int,
        direct_snapshot: DirectExamSnapshot | None,
        sample_id: str | None = None,
    ) -> tuple[R2Resolution | None, str | None]:
        """非双路对照模式下，先校验直接快照；通过时整组采用并跳过三项视觉回退。"""
        pt = self._to_point(decision_point, direct_snapshot, sample_id=sample_id)
        sample = self._to_sample(direct_snapshot, point=pt)
        choice, reason = self._selector.try_direct_only(pt, sample)
        self._sync_from_selector(choice)
        if choice is not None:
            return self._to_resolution(choice), None
        return None, reason

    def mark_action_sent(self) -> None:
        """出牌/动作发出后，若此前已采用过直接快照，则要求下一次直接读数必须有严格递增的逻辑状态序号（state_seq）。"""
        self._selector.mark_action_sent()
        self._sync_from_selector()

    def _validate_snapshot(
        self,
        snap: DirectExamSnapshot | None,
        *,
        expected_decision_point: int,
    ) -> str | None:
        """校验快照是否可整组采用；返回 None 表示合法，否则返回明确的整组回退原因。"""
        pt = self._to_point(expected_decision_point, snap)
        return self._selector.validate(pt, self._to_sample(snap, point=pt))

    def resolve(
        self,
        *,
        decision_point: int,
        vision_fields: dict[str, Any],
        direct_snapshot: DirectExamSnapshot | None,
        sample_id: str | None = None,
    ) -> R2Resolution:
        """在当前决策点整合直接读数与视觉读数（绝不混拼半组字段）。"""
        pt = self._to_point(decision_point, direct_snapshot, sample_id=sample_id)
        sample = self._to_sample(direct_snapshot, point=pt)
        vision_triple = {k: vision_fields.get(k) for k in R2_FIELDS}
        choice = self._selector.select(pt, sample, lambda: vision_triple)
        self._sync_from_selector(choice)
        return self._to_resolution(choice)

    def apply_to_exam_fields(
        self,
        exam_fields: dict[str, Any],
        *,
        decision_point: int,
        direct_snapshot: DirectExamSnapshot | None,
        sample_id: str | None = None,
    ) -> tuple[dict[str, Any], R2Resolution]:
        """返回更新后的 exam_fields 副本与解析元数据，供 ExamStateSource 接入。"""
        res = self.resolve(
            decision_point=decision_point,
            vision_fields=exam_fields,
            direct_snapshot=direct_snapshot,
            sample_id=sample_id,
        )
        merged = dict(exam_fields)
        for k in R2_FIELDS:
            merged[k] = res.values[k]
        return merged, res

    def can_use_direct(
        self,
        *,
        decision_point: int,
        direct_snapshot: DirectExamSnapshot | None,
    ) -> tuple[bool, str | None]:
        """在不触发视觉识别前预判：当前决策点能否整组采用直接读数（双路对照开启时仍需跑视觉）。"""
        pt = self._to_point(decision_point, direct_snapshot)
        return self._selector.can_use_direct(pt, self._to_sample(direct_snapshot, point=pt))


@dataclass
class R2SourceStats:
    """按实际来源汇总 H.I.F 本战 R2 决策点的三项读数使用情况。"""

    direct: int = 0
    vision: int = 0
    fallback_reasons: dict[str, int] = field(default_factory=dict)

    def record(self, source: str, fallback_reason: str | None = None) -> None:
        if source == "direct":
            self.direct += 1
        else:
            self.vision += 1
            if fallback_reason:
                self.fallback_reasons[fallback_reason] = self.fallback_reasons.get(fallback_reason, 0) + 1

    def summary_text(self) -> str:
        parts = [f"直接读取 {self.direct} 次", f"视觉回退 {self.vision} 次"]
        if self.fallback_reasons:
            reasons = "、".join(f"{k}={v}" for k, v in sorted(self.fallback_reasons.items()))
            parts.append(f"回退原因({reasons})")
        return "H.I.F R2 首批数值来源汇总：" + "，".join(parts)

    def to_dict(self) -> dict[str, Any]:
        return {
            "direct": self.direct,
            "vision": self.vision,
            "fallback_reasons": dict(self.fallback_reasons),
        }


def _parse_strict_int(val: Any) -> int | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, int):
        return val if val >= 0 else None
    m = _INT_RE.match(str(val))
    if not m:
        return None
    return int(m.group(1).replace(",", ""))


def _node_matches(path: str, hints: tuple[str, ...]) -> bool:
    return any(h in path for h in hints)


def extract_r2_snapshot_from_ui(
    raw_ui: dict[str, Any] | None,
    *,
    session_key: str,
    exam_id: str,
    decision_point: int,
    http_received_at: float = 0.0,
    allow_legacy_ui_texts: bool = False,
) -> DirectExamSnapshot | None:
    """将 GakuAutoTools /ui/snapshot 委托给 hiro_local.gaku_client.r2 解码为 DirectExamSnapshot。"""
    pt = DecisionPoint(binding_key=session_key, exam_id=exam_id, decision_id=decision_point)
    sample = decode_r2_ui_snapshot(
        raw_ui,
        point=pt,
        allow_legacy_ui_texts=allow_legacy_ui_texts,
    )
    if sample is None:
        return None
    return DirectExamSnapshot(
        session_key=session_key,
        exam_id=exam_id,
        decision_point=decision_point,
        snapshot_seq=sample.snapshot_seq,
        remaining_turns=sample.remaining_turns,
        hp=sample.hp,
        score=sample.score,
        stable=sample.stable,
        occluded=sample.occluded,
        modal_open=sample.modal_open,
        http_received_at=http_received_at,
        source_kind=sample.source_kind,
        state_seq=sample.state_seq,
        exam_instance_id=sample.exam_instance_id,
        action_reflected=sample.action_reflected,
        available=sample.available,
    )


def inventory_extended_fields(
    raw_ui: dict[str, Any] | None,
    *,
    card_name_index: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    """任务 6：同步盘点 H.I.F 本战 R2 快照中的扩展可见字段，记录覆盖、歧义与 BattleState 对应关系。

    规则：
    - 优先核对手牌身份与是否可打；快照只给卡名时，仅当 card_name_index 唯一对应单个 card_id 才填 card_id，
      同名卡无法区分时将 card_id 保留为 None 并记录歧义候选；
    - 依次盘点饮料、状态效果（元气/好印象/干劲等）、P 道具次数、当前属性倍率与名次。
    """
    nodes = (raw_ui or {}).get("nodes") or (raw_ui or {}).get("elements") or []
    index = card_name_index or {}

    hand_entries: list[dict[str, Any]] = []
    drink_entries: list[dict[str, Any]] = []
    status_entries: list[dict[str, Any]] = []
    genki: int | None = None
    pitem_charges: int | None = None
    attr_text: str | None = None
    multiplier_pct: int | None = None
    rank_val: int | None = None

    for item in nodes:
        if not isinstance(item, dict) or not item.get("active", True):
            continue
        path = str(item.get("path") or "")
        text = str(item.get("text") or "").strip()
        interactable = bool(item.get("interactable", True))

        if _node_matches(path, _HAND_CARD_PATH_HINTS):
            upgrade = 1 if text.endswith("+") else 0
            base_name = text[:-1].strip() if upgrade else text
            candidates = list(index.get(base_name, []))
            card_id = candidates[0] if len(candidates) == 1 else None
            ambiguity = (
                f"同名卡歧义({len(candidates)}个候选：{candidates})"
                if len(candidates) > 1
                else ("主数据未匹配" if not candidates and base_name else None)
            )
            hand_entries.append(
                {
                    "path": path,
                    "raw_name": text,
                    "base_name": base_name,
                    "upgrade": upgrade,
                    "card_id": card_id,
                    "playable": interactable,
                    "ambiguity": ambiguity,
                    "battle_state_field": "BattleState.hand",
                }
            )
        elif _node_matches(path, _DRINK_PATH_HINTS):
            drink_entries.append(
                {
                    "path": path,
                    "name": text,
                    "usable": interactable,
                    "battle_state_field": "BattleState.drinks",
                }
            )
        elif _node_matches(path, _GENKI_PATH_HINTS):
            genki = _parse_strict_int(text)
        elif _node_matches(path, _STATUS_PATH_HINTS):
            status_entries.append({"path": path, "text": text, "battle_state_field": "BattleState.buffs"})
        elif _node_matches(path, _PITEM_CHARGE_PATH_HINTS):
            pitem_charges = _parse_strict_int(text)
        elif _node_matches(path, _ATTR_PATH_HINTS) and text:
            attr_text = text
        elif _node_matches(path, _MULTIPLIER_PATH_HINTS):
            m = _PCT_RE.search(text)
            if m:
                multiplier_pct = int(m.group(1))
        elif _node_matches(path, _RANK_PATH_HINTS):
            rank_val = _parse_strict_int(text)

    return {
        "hand": {
            "covered": bool(hand_entries),
            "count": len(hand_entries),
            "ambiguous_count": sum(1 for h in hand_entries if h["ambiguity"]),
            "battle_state_field": "BattleState.hand",
            "items": hand_entries,
        },
        "drinks": {
            "covered": bool(drink_entries),
            "count": len(drink_entries),
            "battle_state_field": "BattleState.drinks",
            "items": drink_entries,
        },
        "statuses": {
            "genki": genki,
            "genki_covered": genki is not None,
            "pitem_charges": pitem_charges,
            "pitem_charges_covered": pitem_charges is not None,
            "effects_count": len(status_entries),
            "effects": status_entries,
            "battle_state_fields": [
                "BattleState.genki",
                "BattleState.impression",
                "BattleState.motivation",
                "BattleState.buffs",
                "BattleState.pitem_charges",
            ],
        },
        "turn_context": {
            "attr": attr_text,
            "multiplier_pct": multiplier_pct,
            "rank": rank_val,
            "covered": any(v is not None for v in (attr_text, multiplier_pct, rank_val)),
            "battle_state_fields": ["BattleState.attr", "BattleState.multiplier_pct", "BattleState.rank"],
        },
    }


class _RawCachedFrame:
    """缓存已读取的视觉 raw 字典，避免预检视觉三项后 inner.read 重复运行整帧识别。"""

    def __init__(self, frame: Any, raw: dict[str, Any]) -> None:
        self._frame = frame
        self.raw = raw

    def __getattr__(self, name: str) -> Any:
        return getattr(self._frame, name)


class _DirectOverrideFrame:
    """在直接读数通过校验时向底层 ExamStateSource 提供覆盖后的三项读数，避免三项视觉回退覆盖记账。"""

    def __init__(self, frame: Any, values: dict[str, int | None], raw_override: dict[str, Any] | None = None) -> None:
        self._frame = frame
        self.remaining = values["remaining_turns"]
        self.hp = values["hp"]
        self.score = values["score"]
        raw = raw_override if raw_override is not None else getattr(frame, "raw", None)
        if isinstance(raw, dict):
            patched = dict(raw)
            patched["remaining_turns"] = values["remaining_turns"]
            patched["hp"] = values["hp"]
            patched["score"] = values["score"]
            patched["my_score"] = values["score"]
            self.raw = patched
        else:
            self.raw = {
                "remaining_turns": values["remaining_turns"],
                "hp": values["hp"],
                "score": values["score"],
                "my_score": values["score"],
            }

    def __getattr__(self, name: str) -> Any:
        return getattr(self._frame, name)


class DmmR2ExamStateSource:
    """Windows DMM H.I.F 本战 R2 考试可见状态主来源包装器。

    - 每个决策点先由统一入口尝试读取三项直接读数（remaining_turns / hp / score）；
    - 直接读数通过校验时，跳过三项视觉回退，并让记账（ExamMemory）与策略（BattleState）共用这组直接读数；
    - 任一字段缺失/无效/弹窗遮挡/不稳定/过期时，整组回退到同一会话的视觉识别；下次决策自动重新尝试切回；
    - 双路对照（HIRO_DMM_R2_DUAL_COMPARE=1）默认关闭，开启时仍由视觉读数决定出牌并记录差异。
    """

    def __init__(
        self,
        inner: Any,
        *,
        observer: HifR2DirectObserver,
        fetch_snapshot: Callable[[int], DirectExamSnapshot | None],
        vision_triple_reader: Callable[[Any], dict[str, int | None]] | None = None,
    ) -> None:
        self.inner = inner
        self.observer = observer
        self._fetch_snapshot = fetch_snapshot
        self._vision_triple_reader = vision_triple_reader
        self._decision_point = 0
        self._fault_run_id: str | None = r2_fault_run_id()
        self._fault_injected = is_r2_fault_consumed(run_id=self._fault_run_id)
        self.last_resolution: R2Resolution | None = None
        self._rec: Any = None
        self._session: Any = None

    def begin(self, context: dict[str, Any]) -> None:
        ctx = context or {}
        self._rec = ctx.get("rec")
        self._session = ctx.get("session")
        self._decision_point = 0
        self._fault_run_id = r2_fault_run_id()
        self._fault_injected = is_r2_fault_consumed(run_id=self._fault_run_id, session=self._session)
        self.inner.begin(context)

    def prepare_frame(self, frame: Any) -> Any:
        """在进度更新与恢复记忆判断之前集中校验并选择 R2 三项直接读数。"""
        cached = getattr(frame, "_prepared_r2_wrap", None)
        if isinstance(cached, dict) and cached.get("observer") is self.observer:
            return cached
        dp = self._decision_point + 1
        raw_snap = self._fetch_snapshot(dp)
        _, raw_reason = self.observer.can_use_direct(decision_point=dp, direct_snapshot=raw_snap)
        was_injected = self._fault_injected
        snap, self._fault_injected = maybe_inject_r2_fault(
            raw_snap,
            decision_point=dp,
            already_injected=self._fault_injected,
            eligible=(raw_reason is None),
            run_id=self._fault_run_id,
            session=self._session,
        )
        if not was_injected and self._fault_injected and self._session is not None and hasattr(self._session, "note"):
            self._session.note(f"R2 受控单次故障注入触发（dp={dp}，run_id={self._fault_run_id or 'session'}）")
        direct_res, _ = self.observer.try_direct_only(decision_point=dp, direct_snapshot=snap)
        prepared = {
            "observer": self.observer,
            "decision_point": dp,
            "snap": snap,
            "direct_res": direct_res,
        }
        if direct_res is not None:
            try:
                frame.remaining = direct_res.values["remaining_turns"]
                frame.hp = direct_res.values["hp"]
            except Exception:  # noqa: BLE001
                pass
        with contextlib.suppress(Exception):
            frame._prepared_r2_wrap = prepared
        return prepared

    def read(self, frame: Any, memory: Any) -> tuple[Any | None, str]:
        prepared = getattr(frame, "_prepared_r2_wrap", None)
        if isinstance(prepared, dict) and prepared.get("observer") is self.observer:
            self._decision_point = prepared["decision_point"]
            dp = prepared["decision_point"]
            snap = prepared["snap"]
            direct_res = prepared["direct_res"]
        else:
            self._decision_point += 1
            dp = self._decision_point
            raw_snap = self._fetch_snapshot(dp)
            _, raw_reason = self.observer.can_use_direct(decision_point=dp, direct_snapshot=raw_snap)
            was_injected = self._fault_injected
            snap, self._fault_injected = maybe_inject_r2_fault(
                raw_snap,
                decision_point=dp,
                already_injected=self._fault_injected,
                eligible=(raw_reason is None),
                run_id=self._fault_run_id,
                session=self._session,
            )
            if (
                not was_injected
                and self._fault_injected
                and self._session is not None
                and hasattr(self._session, "note")
            ):
                self._session.note(f"R2 受控单次故障注入触发（dp={dp}，run_id={self._fault_run_id or 'session'}）")
            # 1. 非双路对照模式下，先校验直接快照；通过则直接采用，不运行三项视觉回退
            direct_res, _ = self.observer.try_direct_only(decision_point=dp, direct_snapshot=snap)

        if direct_res is not None:
            self.last_resolution = direct_res
            raw_base = getattr(frame, "raw", None)
            if raw_base is None and getattr(frame, "img", None) is not None:
                from hiro.defaults.exam_state import read_screen

                raw_base = read_screen(frame.img, skip_fields=frozenset(R2_FIELDS))
            patched_frame = _DirectOverrideFrame(
                frame, direct_res.values, raw_override=raw_base if isinstance(raw_base, dict) else {}
            )
            state, why = self.inner.read(patched_frame, memory)
            if state is None:
                return None, why
            # 确保记账与 BattleState 共用同一组直接读数
            if (
                getattr(state, "remaining_turns", None) != direct_res.values["remaining_turns"]
                or getattr(state, "hp", None) != direct_res.values["hp"]
                or getattr(state, "score", None) != direct_res.values["score"]
            ):
                state = replace(
                    state,
                    remaining_turns=direct_res.values["remaining_turns"],
                    hp=direct_res.values["hp"],
                    score=direct_res.values["score"],
                )
            if hasattr(memory, "last_remaining") and direct_res.values["remaining_turns"] is not None:
                memory.last_remaining = direct_res.values["remaining_turns"]
            return state, "dmm_r2_direct"

        if self.observer._selector.strict_identity_stop:
            pre_reason = prepared.get("pre_reason") if isinstance(prepared, dict) else None
            if pre_reason is None:
                pre_reason = self.observer._validate_snapshot(snap, expected_decision_point=dp)
            if pre_reason in IDENTITY_STOP_REASONS:
                from hiro.devices.gaku_autotools import SessionMismatchError

                raise SessionMismatchError(f"R2 身份或考试实例不匹配，强制停机：{pre_reason}")

        # 2. 整组回退到同一会话的视觉识别（或双路对照模式）：
        # 必须在调用 inner.read（会推进 ExamMemory 记账与模拟器状态）前完成视觉三项完整性校验。
        frame_for_inner = frame
        if self._vision_triple_reader is not None:
            vision_vals = self._vision_triple_reader(frame)
        else:
            from hiro.defaults.exam_state import OVERLAY_LAYOUTS, read_screen

            raw = getattr(frame, "raw", None)
            if raw is None and getattr(frame, "img", None) is not None:
                raw = read_screen(frame.img)
                frame_for_inner = _RawCachedFrame(frame, raw)
            if isinstance(raw, dict) and raw.get("hand_layout") in OVERLAY_LAYOUTS:
                return None, "hand_overlay"
            raw_dict = raw if isinstance(raw, dict) else {}
            raw_score = raw_dict.get("score")
            if raw_score is None:
                raw_score = raw_dict.get("my_score")
            vision_vals = {
                "remaining_turns": (
                    raw_dict.get("remaining_turns")
                    if raw_dict.get("remaining_turns") is not None
                    else getattr(frame, "remaining", None)
                ),
                "hp": raw_dict.get("hp") if raw_dict.get("hp") is not None else getattr(frame, "hp", None),
                "score": raw_score if raw_score is not None else getattr(frame, "score", None),
            }

        res = self.observer.resolve(
            decision_point=dp,
            vision_fields=vision_vals,
            direct_snapshot=snap,
        )
        self.last_resolution = res
        if res.source == "stop":
            from hiro.devices.gaku_autotools import SessionMismatchError

            raise SessionMismatchError(f"R2 身份或考试实例不匹配，强制停机：{res.fallback_reason}")
        if res.source == "vision":
            missing = [k for k in R2_FIELDS if res.values.get(k) is None]
            if missing:
                return None, f"r2_vision_incomplete:{','.join(missing)}"

        state, why = self.inner.read(frame_for_inner, memory)
        if state is None:
            return None, why
        return state, why

    def confidence(self) -> str:
        return self.inner.confidence()

    def executed(self, action: Any, result: Any) -> None:
        self.observer.mark_action_sent()
        self.inner.executed(action, result)

    def previews(self, state: Any) -> list | None:
        return self.inner.previews(state)

    def summary(self) -> dict[str, Any]:
        return self.observer.summary()

    def end(self, result: dict[str, Any] | None) -> None:
        info = self.summary()
        if self._rec is not None:
            self._rec.log("dmm_r2_direct_summary", **info)
        if self._session is not None and hasattr(self._session, "note"):
            self._session.note(
                f"DMM R2 直接读取汇总：direct={info['direct_count']}，vision={info['vision_count']}"
                + (f"，回退原因={info['fallback_reasons']}" if info["fallback_reasons"] else "")
            )
        self.inner.end(result)
