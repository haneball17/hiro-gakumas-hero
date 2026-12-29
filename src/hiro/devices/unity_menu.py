"""DMM Unity 菜单观测、规则定位、点击前双重核验与脱敏回放（任务 3）。

设计要点：
- 从 GakuAutoTools /ui/snapshot 读取场景、顶层界面、控件文本、稳定路径、可交互状态、遮挡标记与客户区矩形；
- 仅收下已核对的节点路径规则，未知路径保留脱敏诊断并停机；
- 同名控件限时重读，仍不唯一则报当前页与候选；缺失、禁用、被遮挡控件一律拒绝点击；
- 发送菜单点击前，从同一会话重核顶层界面、控件与客户区映射，并用同一会话的新截图执行现有
  hiro.runtime.guard.check_tap（继续拦截付费货币、破棄/リタイア、跨设备覆盖等危险操作）；
- 人工接管期间暂停自动输入并保留会话操作权，交回后重核会话并从当前画面重新定位。
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from hiro.contracts.localization import MatchStatus, SemanticContext
from hiro.devices.dmm_locale import resolve_dmm_locale
from hiro.loop.errors import ResumeBlocked
from hiro.runtime.frame import Screen
from hiro.runtime.guard import DangerBlocked, check_tap

logger = logging.getLogger(__name__)

# 脱敏正则：剥离玩家 ID、疑似令牌与个人昵称字段
_REDACT_PATTERNS = (
    (re.compile(r"(プロデューサーID\s*[:：]\s*)([A-Za-z0-9_-]{4,})"), r"\1<redacted-id>"),
    (re.compile(r"(X-Gaku-Token\s*[:=]\s*)(\S+)", re.IGNORECASE), r"\1<redacted-token>"),
)
_SENSITIVE_PATH_FRAGMENTS = ("ProducerName", "PlayerId", "UserId", "AccountToken")


class MenuObservationError(ResumeBlocked):
    """Unity 菜单定位或核验失败，停在安全点。"""

    def __init__(self, code: str, message: str, *, diagnostic: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.diagnostic = dict(diagnostic or {})


class MissingTargetError(MenuObservationError):
    def __init__(self, message: str, *, diagnostic: dict[str, Any] | None = None):
        super().__init__("missing_target", message, diagnostic=diagnostic)


class AmbiguousTargetError(MenuObservationError):
    def __init__(self, message: str, *, diagnostic: dict[str, Any] | None = None):
        super().__init__("ambiguous_target", message, diagnostic=diagnostic)


class DisabledTargetError(MenuObservationError):
    def __init__(self, message: str, *, diagnostic: dict[str, Any] | None = None):
        super().__init__("disabled_target", message, diagnostic=diagnostic)


class OccludedTargetError(MenuObservationError):
    def __init__(self, message: str, *, diagnostic: dict[str, Any] | None = None):
        super().__init__("occluded_target", message, diagnostic=diagnostic)


class UnknownMenuPathError(MenuObservationError):
    def __init__(self, message: str, *, diagnostic: dict[str, Any] | None = None):
        super().__init__("unknown_menu_path", message, diagnostic=diagnostic)


class TransitionNotObservedError(MenuObservationError):
    def __init__(self, message: str, *, diagnostic: dict[str, Any] | None = None):
        super().__init__("transition_not_observed", message, diagnostic=diagnostic)


class HandoffPausedError(ResumeBlocked):
    """人工接管期间暂停自动输入。"""


@dataclass(frozen=True)
class UiRect:
    x: float
    y: float
    width: float
    height: float

    @property
    def valid(self) -> bool:
        return self.width > 0 and self.height > 0

    @property
    def center(self) -> tuple[float, float]:
        return (self.x + self.width / 2.0, self.y + self.height / 2.0)


# 中文模式下禁止靠纯文本别名全局匹配的高歧义短词（如 ProduceRetire 与普通完成键同为「结束」）
AMBIGUOUS_BARE_LABELS_ZH = frozenset({"结束", "結束"})
_MODAL_PATH_MARKERS = ("Modal", "Dialog", "Popup", "SheetRoot")


@dataclass(frozen=True)
class UiNode:
    path: str
    text: str
    interactable: bool
    active: bool
    occluded: bool
    rect: UiRect
    layer: str = ""
    sorting_order: int = 0
    has_occluded: bool = False
    has_sorting_order: bool = False


@dataclass(frozen=True)
class UiSnapshot:
    active_scene: str
    top_screen: str
    modal_open: bool
    modal_title: str
    nodes: tuple[UiNode, ...]
    snapshot_seq: int | None = None
    session_key: str = ""
    coord_system: str = ""
    frame_seq: int | None = None
    resource_epoch: str = ""
    modal_open_explicit: bool = False

    def diagnostic_summary(self) -> dict[str, Any]:
        return {
            "activeScene": self.active_scene,
            "topScreen": self.top_screen,
            "modalOpen": self.modal_open,
            "modalTitle": sanitize_text(self.modal_title),
            "snapshotSeq": self.snapshot_seq,
            "coordSystem": self.coord_system,
            "frameSeq": self.frame_seq,
            "resourceEpoch": self.resource_epoch,
            "nodeCount": len(self.nodes),
            "samplePaths": [n.path for n in self.nodes[:12]],
        }


@dataclass(frozen=True)
class MenuRule:
    """一条明确的 Unity 菜单点击规则。"""

    rule_id: str
    expected_scene: str | tuple[str, ...] | None = None
    expected_top_screen: str | tuple[str, ...] | None = None
    path_prefix: str | tuple[str, ...] = ""
    exact_path: str | None = None
    text: str | None = None
    zh_text: tuple[str, ...] = ()
    resource_key: str | None = None
    semantic_id: str | None = None
    exact_text: bool = True
    allow_modal: bool = False
    modal_only_in_zh: bool = False
    expected_next_screens: tuple[str, ...] = ()
    expected_text_gone: bool = False
    dialog_words: tuple[str, ...] = ()


def _match_str_or_tuple(actual: str, expected: str | tuple[str, ...] | None) -> bool:
    if expected is None:
        return True
    if isinstance(expected, tuple):
        return actual in expected
    return actual == expected


def _match_prefix(path: str, prefix: str | tuple[str, ...]) -> bool:
    if not prefix:
        return True
    if isinstance(prefix, tuple):
        return any(path.startswith(p) for p in prefix if p)
    return path.startswith(prefix)


@dataclass(frozen=True)
class LocatedTarget:
    rule: MenuRule
    node: UiNode
    logical_xy: tuple[int, int]
    snapshot: UiSnapshot


def sanitize_text(text: str) -> str:
    out = text or ""
    for pat, repl in _REDACT_PATTERNS:
        out = pat.sub(repl, out)
    return out


def sanitize_snapshot(raw: dict[str, Any]) -> dict[str, Any]:
    """生成可脱敏保存与离线回放的 Unity UI 快照。"""
    clean_nodes: list[dict[str, Any]] = []
    for item in raw.get("nodes") or raw.get("elements") or []:
        if not isinstance(item, dict):
            continue
        path = str(item.get("path") or "")
        text = str(item.get("text") or "")
        if any(frag in path for frag in _SENSITIVE_PATH_FRAGMENTS):
            text = "<redacted>"
        else:
            text = sanitize_text(text)
        clean_nodes.append(
            {
                "path": path,
                "text": text,
                "interactable": bool(item.get("interactable", True)),
                "active": bool(item.get("active", True)),
                "occluded": bool(item.get("occluded", False)),
                "layer": str(item.get("layer") or ""),
                "sortingOrder": int(item.get("sortingOrder") or 0),
                "rect": dict(item.get("rect") or {}),
            }
        )
    return {
        "activeScene": str(raw.get("activeScene") or ""),
        "topScreen": str(raw.get("topScreen") or ""),
        "modalOpen": bool(raw.get("modalOpen", False)),
        "modalTitle": sanitize_text(str(raw.get("modalTitle") or "")),
        "snapshotSeq": raw.get("snapshotSeq"),
        "nodes": clean_nodes,
    }


def _parse_ui_rect(raw_rect: Any) -> UiRect:
    if isinstance(raw_rect, (list, tuple)) and len(raw_rect) >= 4:
        return UiRect(
            x=float(raw_rect[0]),
            y=float(raw_rect[1]),
            width=float(raw_rect[2]),
            height=float(raw_rect[3]),
        )
    if isinstance(raw_rect, dict):
        return UiRect(
            x=float(raw_rect.get("x", 0.0)),
            y=float(raw_rect.get("y", 0.0)),
            width=float(raw_rect.get("width", raw_rect.get("w", 0.0))),
            height=float(raw_rect.get("height", raw_rect.get("h", 0.0))),
        )
    return UiRect(0.0, 0.0, 0.0, 0.0)


def parse_snapshot(raw: dict[str, Any], *, session_key: str = "") -> UiSnapshot:
    """将 /ui/snapshot 返回的 JSON 解析为结构化 UiSnapshot（兼容 nodes/elements 与实机 texts/buttons 格式）。

    不假设 G1 实机 texts/buttons 必带 resourceKey / sortingOrder / occluded 字段。
    """
    nodes: list[UiNode] = []
    raw_items = raw.get("nodes") or raw.get("elements")
    if raw_items:
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            nodes.append(
                UiNode(
                    path=str(item.get("path") or ""),
                    text=str(item.get("text") or ""),
                    interactable=bool(item.get("interactable", True)),
                    active=bool(item.get("active", True)),
                    occluded=bool(item.get("occluded", False)),
                    rect=_parse_ui_rect(item.get("rect")),
                    layer=str(item.get("layer") or ""),
                    sorting_order=int(item.get("sortingOrder") or 0),
                    has_occluded=("occluded" in item and item.get("occluded") is not None),
                    has_sorting_order=("sortingOrder" in item and item.get("sortingOrder") is not None),
                )
            )
    else:
        for item in list(raw.get("buttons") or []) + list(raw.get("texts") or []):
            if not isinstance(item, dict):
                continue
            if item.get("hasRect") is False:
                continue
            nodes.append(
                UiNode(
                    path=str(item.get("path") or ""),
                    text=str(item.get("text") or item.get("name") or ""),
                    interactable=bool(item.get("interactable", True)),
                    active=bool(item.get("active", True)),
                    occluded=bool(item.get("occluded", False)),
                    rect=_parse_ui_rect(item.get("rect")),
                    layer=str(item.get("layer") or ""),
                    sorting_order=int(item.get("sortingOrder") or 0),
                    has_occluded=("occluded" in item and item.get("occluded") is not None),
                    has_sorting_order=("sortingOrder" in item and item.get("sortingOrder") is not None),
                )
            )
    seq = raw.get("snapshotSeq")
    frame_seq = raw.get("frameSeq")
    modal_open_raw = raw.get("modalOpen")
    modal_open_explicit = modal_open_raw is not None
    if modal_open_raw is None:
        modal_open = any(any(k in n.path for k in _MODAL_PATH_MARKERS) and n.active for n in nodes)
    else:
        modal_open = bool(modal_open_raw)
    return UiSnapshot(
        active_scene=str(raw.get("activeScene") or ""),
        top_screen=str(raw.get("topScreen") or ""),
        modal_open=modal_open,
        modal_title=str(raw.get("modalTitle") or ""),
        nodes=tuple(nodes),
        snapshot_seq=int(seq) if seq is not None else None,
        session_key=session_key,
        coord_system=str(raw.get("coordSystem") or ""),
        frame_seq=int(frame_seq) if frame_seq is not None else None,
        resource_epoch=str(raw.get("resourceEpoch") or ""),
        modal_open_explicit=modal_open_explicit,
    )


def _norm_zh_label(text: str, *, allow_modal: bool) -> str:
    from hiro.vision.localify_dict import normalize_display_text

    scope = "dialog" if allow_modal else "button"
    norm, _ = normalize_display_text(text, field_scope=scope)
    return norm.replace(" ", "")


def _is_modal_path(path: str) -> bool:
    return any(k in path for k in _MODAL_PATH_MARKERS)


def _text_matches_rule(
    node: UiNode,
    rule: MenuRule,
    snapshot: UiSnapshot,
    *,
    locale: str = "ja",
    dictionary: Any = None,
) -> tuple[bool, bool]:
    """返回 (matched, ambiguous)。ja 模式逐字保持原行为；zh-CN 复用 H2 规整与本地词典消歧。"""
    if rule.text is None and not rule.zh_text and rule.resource_key is None and rule.semantic_id is None:
        return True, False

    if locale != "zh-CN":
        if rule.text is None:
            return True, False
        norm_node = node.text.replace(" ", "")
        norm_want = rule.text.replace(" ", "")
        ok = (norm_node == norm_want) if rule.exact_text else (norm_want in norm_node)
        return ok, False

    # zh-CN 模式下，裸「结束」禁止经纯文本别名命中退场/确认/取消等规则
    raw_compact = node.text.replace(" ", "")
    norm_node = _norm_zh_label(node.text, allow_modal=rule.allow_modal)

    # 先查 H2 本地词典（若提供且就绪）
    if dictionary is not None and getattr(dictionary, "is_ready", False):
        ctx = SemanticContext(
            page=snapshot.top_screen or None,
            modal=(snapshot.modal_title or "modal") if snapshot.modal_open else None,
            control_path=node.path or None,
            purpose=rule.rule_id,
        )
        scope = "dialog" if rule.allow_modal else "button"
        hit = dictionary.match(
            node.text,
            context=ctx,
            source="snapshot",
            frame_seq=snapshot.frame_seq,
            field_scope=scope,
        )
        if hit.status is MatchStatus.AMBIGUOUS and (
            norm_node in AMBIGUOUS_BARE_LABELS_ZH
            or (rule.resource_key and any(c.key == rule.resource_key for c in hit.candidates))
            or (rule.semantic_id and any(c.semantic_id == rule.semantic_id for c in hit.candidates))
            or (
                rule.text
                and any((c.jp_text or "").replace(" ", "") == rule.text.replace(" ", "") for c in hit.candidates)
            )
        ):
            return False, True
        if hit.is_unique and hit.matched is not None:
            matched_cand = hit.matched
            if rule.resource_key and matched_cand.key == rule.resource_key:
                return True, False
            if rule.semantic_id and matched_cand.semantic_id == rule.semantic_id:
                return True, False
            if (
                rule.text
                and matched_cand.jp_text
                and matched_cand.jp_text.replace(" ", "") == rule.text.replace(" ", "")
            ):
                return True, False

    # 裸「结束」不走文本别名匹配（除非上面已通过词典 + 上下文规则唯一确认）
    if raw_compact in AMBIGUOUS_BARE_LABELS_ZH or norm_node in AMBIGUOUS_BARE_LABELS_ZH:
        if rule.rule_id in ("modal.cancel", "modal.close", "retire", "produce.retire", "modal.confirm"):
            return False, True
        if not (rule.exact_path and node.path == rule.exact_path):
            return False, False

    # 构造明确允许的标签集合（原文 + 显式声明的 zh_text 别名）
    wants: list[str] = []
    if rule.text is not None:
        wants.append(rule.text.replace(" ", ""))
    for alias in rule.zh_text:
        norm_alias = _norm_zh_label(alias, allow_modal=rule.allow_modal)
        if norm_alias and norm_alias not in wants:
            wants.append(norm_alias)
    if not wants:
        return False, False

    # modal.cancel 在 zh-CN 下仅允许在弹窗上下文内命中「取消」/「キャンセル」
    if rule.rule_id == "modal.cancel" and not (snapshot.modal_open and _is_modal_path(node.path)):
        return False, False

    for want in wants:
        if rule.exact_text:
            if norm_node == want or raw_compact == want:
                return True, False
        elif want in norm_node or want in raw_compact:
            return True, False
    return False, False


def _epoch_str(epoch: Any) -> str:
    if epoch is None:
        return ""
    if isinstance(epoch, str):
        return epoch
    fp = getattr(epoch, "fingerprint", None)
    if callable(fp):
        return str(fp())
    return str(epoch)


def match_rule(
    snapshot: UiSnapshot,
    rule: MenuRule,
    *,
    known_prefixes: tuple[str, ...] = (),
    locale: str | None = None,
    dictionary: Any = None,
) -> UiNode:
    """在单次 UiSnapshot 内按规则定位唯一可交互、未遮挡的控件。"""
    eff_locale = resolve_dmm_locale(locale)
    if rule.expected_scene and not _match_str_or_tuple(snapshot.active_scene, rule.expected_scene):
        raise MissingTargetError(
            f"规则 {rule.rule_id} 期望场景 {rule.expected_scene!r}，当前为 {snapshot.active_scene!r}",
            diagnostic=snapshot.diagnostic_summary(),
        )
    if rule.expected_top_screen and not _match_str_or_tuple(snapshot.top_screen, rule.expected_top_screen):
        raise MissingTargetError(
            f"规则 {rule.rule_id} 期望顶层界面 {rule.expected_top_screen!r}，当前为 {snapshot.top_screen!r}",
            diagnostic=snapshot.diagnostic_summary(),
        )
    if snapshot.modal_open and not rule.allow_modal:
        raise OccludedTargetError(
            f"规则 {rule.rule_id} 被顶层模态弹窗「{sanitize_text(snapshot.modal_title)}」遮挡",
            diagnostic=snapshot.diagnostic_summary(),
        )
    if eff_locale == "zh-CN" and rule.modal_only_in_zh and not snapshot.modal_open:
        raise MissingTargetError(
            f"规则 {rule.rule_id} 仅在模态弹窗打开时可用，当前无顶层弹窗",
            diagnostic=snapshot.diagnostic_summary(),
        )

    candidates: list[UiNode] = []
    ambiguous_hits: list[UiNode] = []
    for node in snapshot.nodes:
        if not node.active:
            continue
        if rule.exact_path and node.path != rule.exact_path:
            continue
        if rule.path_prefix and not _match_prefix(node.path, rule.path_prefix):
            continue
        matched, is_ambiguous = _text_matches_rule(
            node,
            rule,
            snapshot,
            locale=eff_locale,
            dictionary=dictionary,
        )
        if is_ambiguous:
            ambiguous_hits.append(node)
            continue
        if not matched:
            continue
        candidates.append(node)

    if not candidates:
        if ambiguous_hits:
            raise AmbiguousTargetError(
                f"规则 {rule.rule_id} 命中歧义语义控件：{[n.path for n in ambiguous_hits]}",
                diagnostic={**snapshot.diagnostic_summary(), "ambiguousPaths": [n.path for n in ambiguous_hits]},
            )
        # 检查是否存在同名但路径漂移的未知路径节点
        if (rule.text is not None or rule.zh_text) and known_prefixes:
            drifted: list[str] = []
            for n in snapshot.nodes:
                if not n.active or any(n.path.startswith(p) for p in known_prefixes):
                    continue
                if eff_locale != "zh-CN":
                    if rule.text is not None and n.text.replace(" ", "") == rule.text.replace(" ", ""):
                        drifted.append(n.path)
                else:
                    # 构造临时忽略路径的核对：确保路径漂移检查与初始匹配使用同一规整语义
                    probe_rule = MenuRule(
                        rule_id=rule.rule_id,
                        text=rule.text,
                        zh_text=rule.zh_text,
                        resource_key=rule.resource_key,
                        semantic_id=rule.semantic_id,
                        exact_text=True,
                        allow_modal=rule.allow_modal,
                    )
                    m_ok, _ = _text_matches_rule(n, probe_rule, snapshot, locale=eff_locale, dictionary=dictionary)
                    if m_ok:
                        drifted.append(n.path)
            if drifted:
                raise UnknownMenuPathError(
                    f"规则 {rule.rule_id} 发现未知节点路径（疑似游戏版本变动）：{drifted}",
                    diagnostic={**snapshot.diagnostic_summary(), "driftedPaths": drifted},
                )
        raise MissingTargetError(
            f"页面 {snapshot.top_screen or snapshot.active_scene} 缺少目标控件 {rule.rule_id}（text={rule.text!r}）",
            diagnostic=snapshot.diagnostic_summary(),
        )

    if len(candidates) > 1:
        raise AmbiguousTargetError(
            f"规则 {rule.rule_id} 命中 {len(candidates)} 个同名控件：{[c.path for c in candidates]}",
            diagnostic={**snapshot.diagnostic_summary(), "candidates": [c.path for c in candidates]},
        )

    node = candidates[0]
    if not node.interactable:
        raise DisabledTargetError(
            f"目标控件 {rule.rule_id}（{node.path}）当前不可交互（disabled）",
            diagnostic={**snapshot.diagnostic_summary(), "path": node.path},
        )
    if node.occluded:
        raise OccludedTargetError(
            f"目标控件 {rule.rule_id}（{node.path}）被其他界面遮挡",
            diagnostic={**snapshot.diagnostic_summary(), "path": node.path},
        )
    if not node.rect.valid:
        raise MissingTargetError(
            f"目标控件 {rule.rule_id}（{node.path}）可点击区域无效：{node.rect}",
            diagnostic={**snapshot.diagnostic_summary(), "path": node.path},
        )
    return node


class HandoffController:
    """人工接管控制器：接管期间暂停自动输入、保留操作权占位，交回后强制重核会话并重定位。"""

    def __init__(self) -> None:
        self._active = False
        self._reason = ""
        self._session_key = ""
        self._needs_relocate = False

    @property
    def is_handed_off(self) -> bool:
        return self._active

    @property
    def reason(self) -> str:
        return self._reason

    @property
    def needs_relocate(self) -> bool:
        return self._needs_relocate

    def begin(self, *, session_key: str, reason: str) -> None:
        self._active = True
        self._reason = reason
        self._session_key = session_key
        self._needs_relocate = True
        logger.info("进入人工接管（暂停自动输入，保留会话操作权）：%s", reason)

    def resume(self, *, current_session_key: str) -> None:
        if self._session_key and current_session_key and self._session_key != current_session_key:
            raise MenuObservationError(
                "handoff_session_changed",
                f"人工接管交回时会话已变化：原 {self._session_key}，现 {current_session_key}",
            )
        self._active = False
        self._reason = ""
        self._needs_relocate = True
        logger.info("人工接管结束，交回自动任务并要求从当前画面重新定位")

    def mark_relocated(self) -> None:
        self._needs_relocate = False

    def assert_auto_input_allowed(self) -> None:
        if self._active:
            raise HandoffPausedError(f"当前处于人工接管期间（{self._reason}），暂停自动输入")


class UnityMenuNavigator:
    """面向处理器的 Unity 菜单定位与安全点击执行器。"""

    def __init__(
        self,
        device: Any,
        screen: Screen,
        *,
        handoff: HandoffController | None = None,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
        guard_fn: Callable[..., None] = check_tap,
        known_prefixes: tuple[str, ...] = (),
        locale: str | None = None,
        dictionary: Any = None,
        expected_epoch: Any = None,
    ) -> None:
        self.device = device
        self.screen = screen
        self.handoff = handoff or HandoffController()
        self._clock = clock or time.monotonic
        self._sleep = sleep or time.sleep
        self._guard_fn = guard_fn
        self._known_prefixes = known_prefixes
        self._locale = locale
        self._dictionary = dictionary
        self._expected_epoch = _epoch_str(expected_epoch)

    @property
    def locale(self) -> str:
        if self._locale is not None:
            return resolve_dmm_locale(self._locale)
        scr_loc = getattr(self.screen, "locale", None)
        return resolve_dmm_locale(scr_loc)

    def read_snapshot(self) -> UiSnapshot:
        raw = self.device.ui_snapshot(include_buttons=True)
        return parse_snapshot(raw, session_key=getattr(self.device, "session_key", ""))

    def locate(
        self,
        rule: MenuRule,
        *,
        retry_timeout_s: float = 1.5,
        poll_s: float = 0.25,
    ) -> LocatedTarget:
        """定位规则对应的唯一目标；同名控件限时重读，仍不唯一则报 AmbiguousTargetError。"""
        deadline = self._clock() + max(0.0, retry_timeout_s)
        eff_locale = self.locale
        while True:
            snap = self.read_snapshot()
            try:
                node = match_rule(
                    snap,
                    rule,
                    known_prefixes=self._known_prefixes,
                    locale=eff_locale,
                    dictionary=self._dictionary,
                )
                cx, cy = node.rect.center
                lx, ly = self.device.client_to_logical(cx, cy)
                return LocatedTarget(rule=rule, node=node, logical_xy=(lx, ly), snapshot=snap)
            except AmbiguousTargetError:
                if self._clock() >= deadline:
                    raise
                self._sleep(poll_s)

    def _check_cross_read_consistency(
        self,
        first: UiSnapshot,
        recheck: UiSnapshot,
        frame: Any,
        rule: MenuRule,
    ) -> None:
        if recheck.session_key != first.session_key:
            raise MenuObservationError("session_changed", "发送前重核发现会话归属变化，作废本次点击")
        if first.coord_system and recheck.coord_system and first.coord_system != recheck.coord_system:
            raise MenuObservationError(
                "coord_system_changed",
                f"发送前重核坐标系变化：{first.coord_system} -> {recheck.coord_system}，作废本次点击",
                diagnostic=recheck.diagnostic_summary(),
            )
        if (
            first.snapshot_seq is not None
            and recheck.snapshot_seq is not None
            and recheck.snapshot_seq < first.snapshot_seq
        ):
            raise MenuObservationError(
                "snapshot_seq_regressed",
                f"发送前重核快照序号倒退：{first.snapshot_seq} -> {recheck.snapshot_seq}，作废本次点击",
                diagnostic=recheck.diagnostic_summary(),
            )
        if first.top_screen and recheck.top_screen and first.top_screen != recheck.top_screen:
            raise MenuObservationError(
                "page_changed",
                f"发送前重核顶层页面变化：{first.top_screen} -> {recheck.top_screen}，作废本次点击",
                diagnostic=recheck.diagnostic_summary(),
            )
        if first.active_scene and recheck.active_scene and first.active_scene != recheck.active_scene:
            raise MenuObservationError(
                "page_changed",
                f"发送前重核场景变化：{first.active_scene} -> {recheck.active_scene}，作废本次点击",
                diagnostic=recheck.diagnostic_summary(),
            )
        cur_dict_epoch = _epoch_str(getattr(self._dictionary, "epoch", None)) if self._dictionary is not None else ""
        frame_epoch = _epoch_str(getattr(frame, "resource_epoch", None))
        snap_epoch = recheck.resource_epoch
        if self._expected_epoch and snap_epoch and snap_epoch != self._expected_epoch:
            raise MenuObservationError(
                "epoch_changed",
                f"发送前重核资源纪元变化：期望 {self._expected_epoch[:12]}，快照 {snap_epoch[:12]}",
                diagnostic=recheck.diagnostic_summary(),
            )
        if self._expected_epoch and cur_dict_epoch and cur_dict_epoch != self._expected_epoch:
            raise MenuObservationError(
                "epoch_changed",
                f"词典资源纪元已变化：期望 {self._expected_epoch[:12]}，当前 {cur_dict_epoch[:12]}",
                diagnostic=recheck.diagnostic_summary(),
            )
        if first.resource_epoch and snap_epoch and first.resource_epoch != snap_epoch:
            raise MenuObservationError(
                "epoch_changed",
                f"两次快照资源纪元不一致：{first.resource_epoch[:12]} -> {snap_epoch[:12]}",
                diagnostic=recheck.diagnostic_summary(),
            )
        if frame_epoch and snap_epoch and frame_epoch != snap_epoch:
            raise MenuObservationError(
                "snapshot_frame_contradiction",
                f"截图与快照资源纪元不一致：{frame_epoch[:12]} vs {snap_epoch[:12]}",
                diagnostic=recheck.diagnostic_summary(),
            )
        if recheck.modal_open and not rule.allow_modal:
            raise OccludedTargetError(
                f"定位后弹出新模态框「{sanitize_text(recheck.modal_title)}」，作废 {rule.rule_id} 点击",
                diagnostic=recheck.diagnostic_summary(),
            )

    def click_rule(
        self,
        rule: MenuRule,
        *,
        locate_timeout_s: float = 1.5,
        verify_timeout_s: float = 3.0,
        poll_s: float = 0.25,
    ) -> UiSnapshot:
        """定位 -> 发送前同一会话重核树+几何+新截图守卫 -> 点击 -> 核验界面转移。"""
        self.handoff.assert_auto_input_allowed()
        if getattr(self.device, "is_input_frozen", False) or getattr(self.device, "input_outcome_unknown", False):
            raise MenuObservationError(
                "input_outcome_unknown",
                "上一笔输入结果不明，拒绝盲发或视觉补点，须先只读核验",
            )

        eff_locale = self.locale

        # 交回人工接管后，先从当前画面重新抓帧定位
        if self.handoff.needs_relocate or getattr(self.device, "requires_fresh_observation", False):
            self.screen.shot()
            self.handoff.mark_relocated()

        # 第一次定位
        first = self.locate(rule, retry_timeout_s=locate_timeout_s, poll_s=poll_s)

        # 发送前重核：同一会话新截图 + 重新读取 UI 树核对顶层界面与控件身份未变
        frame = self.screen.shot()
        recheck_snap = self.read_snapshot()
        # 截图与快照弹窗状态矛盾时重读一次；仍矛盾按遮挡拒绝（fail closed）
        if not rule.allow_modal and not recheck_snap.modal_open and getattr(frame, "has_dialog", False):
            frame = self.screen.shot()
            recheck_snap = self.read_snapshot()
            if not recheck_snap.modal_open and getattr(frame, "has_dialog", False):
                raise OccludedTargetError(
                    f"截图检测到弹窗而快照未报告弹窗，矛盾未消除，作废 {rule.rule_id} 点击",
                    diagnostic=recheck_snap.diagnostic_summary(),
                )
        self._check_cross_read_consistency(first.snapshot, recheck_snap, frame, rule)

        recheck_node = match_rule(
            recheck_snap,
            rule,
            known_prefixes=self._known_prefixes,
            locale=eff_locale,
            dictionary=self._dictionary,
        )
        if recheck_node.path != first.node.path:
            raise MenuObservationError(
                "target_changed",
                f"发送前重核目标变化：{first.node.path} -> {recheck_node.path}，作废本次点击",
                diagnostic=recheck_snap.diagnostic_summary(),
            )
        lx, ly = self.device.client_to_logical(*recheck_node.rect.center)

        # 用同一会话的新截图执行既有危险操作守卫（付费货币、破棄/リタイア、跨设备覆盖等）
        try:
            self._guard_fn(self.screen, lx, ly, rule.dialog_words)
        except DangerBlocked:
            raise

        self.handoff.assert_auto_input_allowed()
        if hasattr(self.device, "begin_guarded_intent"):
            with self.device.begin_guarded_intent("tap"):
                self.device.tap(lx, ly)
        else:
            self.device.tap(lx, ly)
        if getattr(self.device, "is_input_frozen", False) or getattr(self.device, "input_outcome_unknown", False):
            raise MenuObservationError(
                "input_outcome_unknown",
                f"点击 {rule.rule_id} 后输入结果不明，禁止改走视觉补点，须只读核验",
                diagnostic=recheck_snap.diagnostic_summary(),
            )

        if getattr(self.device, "requires_fresh_observation", False):
            self.screen.shot()

        # 点击后核验界面转移
        if not rule.expected_next_screens and not rule.expected_text_gone:
            return recheck_snap

        deadline = self._clock() + max(0.0, verify_timeout_s)
        while True:
            after = self.read_snapshot()
            if rule.expected_next_screens and after.top_screen in rule.expected_next_screens:
                return after
            if rule.expected_text_gone and (rule.text or rule.zh_text):
                still_there = any(
                    n.active
                    and n.path == recheck_node.path
                    and _text_matches_rule(
                        n,
                        rule,
                        after,
                        locale=eff_locale,
                        dictionary=self._dictionary,
                    )[0]
                    for n in after.nodes
                )
                if not still_there:
                    return after
            if self._clock() >= deadline:
                raise TransitionNotObservedError(
                    f"点击 {rule.rule_id} 后界面未按预期转移（仍停留在 {after.top_screen or after.active_scene}）",
                    diagnostic=after.diagnostic_summary(),
                )
            self._sleep(poll_s)


# 已规划的菜单迁移规则模板（真实节点路径须在候选包实机录制脱敏核对后锁定）
MENU_MIGRATION_RULES: dict[str, MenuRule] = {
    "title.tap_to_start": MenuRule(
        rule_id="title.tap_to_start",
        expected_scene="Title",
        expected_top_screen="TitleScreen",
        path_prefix="Canvas/Title/",
        text="TAP TO START",
        exact_text=False,
        expected_next_screens=("HomeScreen", "LoginBonusModal", "NoticeModal"),
    ),
    "home.nav.idol": MenuRule(
        rule_id="home.nav.idol",
        expected_top_screen=("HomeScreen", "HomeTopScreenPresenter"),
        path_prefix=("Canvas/Home/Footer/", "ScreenCanvas/FullScreen/HomePageGroup/UIContentArea/HomeFooter/"),
        text="アイドル",
        zh_text=("偶像",),
        expected_next_screens=("IdolMenuScreen", "HomeTopScreenPresenter"),
    ),
    "home.nav.produce": MenuRule(
        rule_id="home.nav.produce",
        expected_top_screen=("HomeScreen", "HomeTopScreenPresenter"),
        path_prefix=("Canvas/Home/Footer/", "ScreenCanvas/FullScreen/HomePageGroup/UIContentArea/Pages/HomePage/"),
        text="プロデュース",
        zh_text=("培育", "制作"),
        expected_next_screens=("ProduceModeSelectScreen",),
    ),
    "home.nav.contest": MenuRule(
        rule_id="home.nav.contest",
        expected_top_screen=("HomeScreen", "HomeTopScreenPresenter"),
        path_prefix=("Canvas/Home/Footer/", "ScreenCanvas/FullScreen/HomePageGroup/UIContentArea/HomeFooter/"),
        text="コンテスト",
        zh_text=("竞赛", "竞技场"),
        expected_next_screens=("ContestTopScreen",),
    ),
    "modal.cancel": MenuRule(
        rule_id="modal.cancel",
        path_prefix=("Canvas/Modal/", "Canvas/UIContentArea/SheetMoveRoot/SheetRoot/"),
        text="キャンセル",
        zh_text=("取消",),
        resource_key="common.cancel",
        allow_modal=True,
        modal_only_in_zh=True,
        expected_text_gone=True,
    ),
    "modal.close": MenuRule(
        rule_id="modal.close",
        path_prefix=("Canvas/Modal/", "Canvas/UIContentArea/SheetMoveRoot/SheetRoot/"),
        text="閉じる",
        zh_text=("关闭",),
        allow_modal=True,
        modal_only_in_zh=True,
        expected_text_gone=True,
    ),
    "formation.open": MenuRule(
        rule_id="formation.open",
        expected_top_screen=("IdolMenuScreen", "HomeTopScreenPresenter"),
        path_prefix=("Canvas/IdolMenu/", "ScreenCanvas/FullScreen/HomePageGroup/UIContentArea/Pages/IdolPage/"),
        text="プロデュース編成",
        zh_text=("培育编成", "制作编成"),
        exact_text=False,
        expected_next_screens=("ProduceFormationScreen",),
    ),
    "formation.tab.support": MenuRule(
        rule_id="formation.tab.support",
        expected_top_screen="ProduceFormationScreen",
        path_prefix="Canvas/Formation/Tabs/",
        text="サポート編成",
        zh_text=("支援编成",),
    ),
    "formation.tab.memory": MenuRule(
        rule_id="formation.tab.memory",
        expected_top_screen="ProduceFormationScreen",
        path_prefix="Canvas/Formation/Tabs/",
        text="メモリー編成",
        zh_text=("回忆编成",),
    ),
}


def navigator_for_runtime(rt: Any) -> UnityMenuNavigator | None:
    """为运行中的 Runtime 返回共享的 UnityMenuNavigator；非 GakuAutoTools 设备返回 None。"""
    existing = getattr(rt, "menu_navigator", None)
    if existing is not None:
        return existing
    raw_dev = getattr(rt, "raw_device", None) or getattr(rt, "device", None)
    from hiro.devices import is_gaku_autotools_device

    if not is_gaku_autotools_device(raw_dev):
        return None
    screen = getattr(rt, "screen", None)
    if screen is None:
        return None
    handoff = getattr(rt, "handoff", None) or HandoffController()
    prefixes: set[str] = set()
    for r in MENU_MIGRATION_RULES.values():
        if isinstance(r.path_prefix, tuple):
            prefixes.update(p for p in r.path_prefix if p)
        elif r.path_prefix:
            prefixes.add(r.path_prefix)
    from hiro.vision.localify_dict import current_dictionary

    locale = resolve_dmm_locale(getattr(rt, "locale", None))
    nav = UnityMenuNavigator(
        raw_dev,
        screen,
        handoff=handoff,
        locale=locale,
        dictionary=current_dictionary(locale=locale),
        expected_epoch=getattr(screen, "resource_epoch", None),
        clock=getattr(rt, "clock", None),
        sleep=getattr(rt, "sleep", None),
        known_prefixes=tuple(sorted(prefixes)),
    )
    rt.handoff = handoff
    rt.menu_navigator = nav
    return nav


def try_click_rule(
    rt: Any,
    rule_id: str,
    *,
    locate_timeout_s: float = 1.5,
    verify_timeout_s: float = 3.0,
    poll_s: float = 0.25,
) -> bool:
    """若当前 Runtime 使用 GakuAutoTools 设备，按迁移规则执行 Unity 菜单定位与守卫点击；否则返回 False。"""
    nav = navigator_for_runtime(rt)
    if nav is None:
        return False
    rule = MENU_MIGRATION_RULES[rule_id]
    nav.click_rule(
        rule,
        locate_timeout_s=locate_timeout_s,
        verify_timeout_s=verify_timeout_s,
        poll_s=poll_s,
    )
    return True


def is_unity_menu_device(device: Any) -> bool:
    """判断设备是否支持 GakuAutoTools Unity UI 树菜单观测。"""
    return (
        device is not None
        and callable(getattr(device, "ui_snapshot", None))
        and callable(getattr(device, "client_to_logical", None))
    )


def navigator_for(
    device: Any,
    screen: Screen,
    *,
    handoff: HandoffController | None = None,
    known_prefixes: tuple[str, ...] = (
        "Canvas/Title/",
        "Canvas/Home/Footer/",
        "Canvas/Modal/",
        "Canvas/IdolMenu/",
        "Canvas/Formation/Tabs/",
    ),
) -> UnityMenuNavigator | None:
    """为支持 Unity UI 树的 DMM 设备构造菜单导航器；非 DMM 设备返回 None。"""
    if not is_unity_menu_device(device):
        return None
    return UnityMenuNavigator(device, screen, handoff=handoff, known_prefixes=known_prefixes)
