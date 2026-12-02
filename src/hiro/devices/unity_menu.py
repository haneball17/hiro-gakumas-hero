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
from dataclasses import dataclass, field
from typing import Any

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


@dataclass(frozen=True)
class UiSnapshot:
    active_scene: str
    top_screen: str
    modal_open: bool
    modal_title: str
    nodes: tuple[UiNode, ...]
    snapshot_seq: int | None = None
    session_key: str = ""

    def diagnostic_summary(self) -> dict[str, Any]:
        return {
            "activeScene": self.active_scene,
            "topScreen": self.top_screen,
            "modalOpen": self.modal_open,
            "modalTitle": sanitize_text(self.modal_title),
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
    exact_text: bool = True
    allow_modal: bool = False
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
    """将 /ui/snapshot 返回的 JSON 解析为结构化 UiSnapshot（兼容 nodes/elements 与实机 texts/buttons 格式）。"""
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
                )
            )
    seq = raw.get("snapshotSeq")
    modal_open = raw.get("modalOpen")
    if modal_open is None:
        modal_open = any(
            any(k in n.path for k in ("Modal", "Dialog", "Popup", "SheetRoot")) and n.active
            for n in nodes
        )
    return UiSnapshot(
        active_scene=str(raw.get("activeScene") or ""),
        top_screen=str(raw.get("topScreen") or ""),
        modal_open=bool(modal_open),
        modal_title=str(raw.get("modalTitle") or ""),
        nodes=tuple(nodes),
        snapshot_seq=int(seq) if seq is not None else None,
        session_key=session_key,
    )


def match_rule(snapshot: UiSnapshot, rule: MenuRule, *, known_prefixes: tuple[str, ...] = ()) -> UiNode:
    """在单次 UiSnapshot 内按规则定位唯一可交互、未遮挡的控件。"""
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

    candidates: list[UiNode] = []
    for node in snapshot.nodes:
        if not node.active:
            continue
        if rule.exact_path and node.path != rule.exact_path:
            continue
        if rule.path_prefix and not _match_prefix(node.path, rule.path_prefix):
            continue
        if rule.text is not None:
            norm_node = node.text.replace(" ", "")
            norm_want = rule.text.replace(" ", "")
            if rule.exact_text:
                if norm_node != norm_want:
                    continue
            elif norm_want not in norm_node:
                continue
        candidates.append(node)

    if not candidates:
        # 检查是否存在同名但路径漂移的未知路径节点
        if rule.text is not None and known_prefixes:
            drifted = [
                n.path
                for n in snapshot.nodes
                if n.active
                and n.text.replace(" ", "") == rule.text.replace(" ", "")
                and not any(n.path.startswith(p) for p in known_prefixes)
            ]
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
    ) -> None:
        self.device = device
        self.screen = screen
        self.handoff = handoff or HandoffController()
        self._clock = clock or time.monotonic
        self._sleep = sleep or time.sleep
        self._guard_fn = guard_fn
        self._known_prefixes = known_prefixes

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
        while True:
            snap = self.read_snapshot()
            try:
                node = match_rule(snap, rule, known_prefixes=self._known_prefixes)
                cx, cy = node.rect.center
                lx, ly = self.device.client_to_logical(cx, cy)
                return LocatedTarget(rule=rule, node=node, logical_xy=(lx, ly), snapshot=snap)
            except AmbiguousTargetError:
                if self._clock() >= deadline:
                    raise
                self._sleep(poll_s)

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

        # 交回人工接管后，先从当前画面重新抓帧定位
        if self.handoff.needs_relocate:
            self.screen.shot()
            self.handoff.mark_relocated()

        # 第一次定位
        first = self.locate(rule, retry_timeout_s=locate_timeout_s, poll_s=poll_s)

        # 发送前重核：同一会话新截图 + 重新读取 UI 树核对顶层界面与控件身份未变
        self.screen.shot()
        recheck_snap = self.read_snapshot()
        if recheck_snap.session_key != first.snapshot.session_key:
            raise MenuObservationError("session_changed", "发送前重核发现会话归属变化，作废本次点击")
        if recheck_snap.modal_open and not rule.allow_modal:
            raise OccludedTargetError(
                f"定位后弹出新模态框「{sanitize_text(recheck_snap.modal_title)}」，作废 {rule.rule_id} 点击",
                diagnostic=recheck_snap.diagnostic_summary(),
            )
        recheck_node = match_rule(recheck_snap, rule, known_prefixes=self._known_prefixes)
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
        self.device.tap(lx, ly)

        # 点击后核验界面转移
        if not rule.expected_next_screens and not rule.expected_text_gone:
            return recheck_snap

        deadline = self._clock() + max(0.0, verify_timeout_s)
        while True:
            after = self.read_snapshot()
            if rule.expected_next_screens and after.top_screen in rule.expected_next_screens:
                return after
            if rule.expected_text_gone and rule.text:
                still_there = any(
                    n.active and n.path == recheck_node.path and n.text.replace(" ", "") == rule.text.replace(" ", "")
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
        expected_next_screens=("IdolMenuScreen", "HomeTopScreenPresenter"),
    ),
    "home.nav.produce": MenuRule(
        rule_id="home.nav.produce",
        expected_top_screen=("HomeScreen", "HomeTopScreenPresenter"),
        path_prefix=("Canvas/Home/Footer/", "ScreenCanvas/FullScreen/HomePageGroup/UIContentArea/Pages/HomePage/"),
        text="プロデュース",
        expected_next_screens=("ProduceModeSelectScreen",),
    ),
    "home.nav.contest": MenuRule(
        rule_id="home.nav.contest",
        expected_top_screen=("HomeScreen", "HomeTopScreenPresenter"),
        path_prefix=("Canvas/Home/Footer/", "ScreenCanvas/FullScreen/HomePageGroup/UIContentArea/HomeFooter/"),
        text="コンテスト",
        expected_next_screens=("ContestTopScreen",),
    ),
    "modal.cancel": MenuRule(
        rule_id="modal.cancel",
        path_prefix=("Canvas/Modal/", "Canvas/UIContentArea/SheetMoveRoot/SheetRoot/"),
        text="キャンセル",
        allow_modal=True,
        expected_text_gone=True,
    ),
    "modal.close": MenuRule(
        rule_id="modal.close",
        path_prefix=("Canvas/Modal/", "Canvas/UIContentArea/SheetMoveRoot/SheetRoot/"),
        text="閉じる",
        allow_modal=True,
        expected_text_gone=True,
    ),
    "formation.open": MenuRule(
        rule_id="formation.open",
        expected_top_screen=("IdolMenuScreen", "HomeTopScreenPresenter"),
        path_prefix=("Canvas/IdolMenu/", "ScreenCanvas/FullScreen/HomePageGroup/UIContentArea/Pages/IdolPage/"),
        text="プロデュース編成",
        exact_text=False,
        expected_next_screens=("ProduceFormationScreen",),
    ),
    "formation.tab.support": MenuRule(
        rule_id="formation.tab.support",
        expected_top_screen="ProduceFormationScreen",
        path_prefix="Canvas/Formation/Tabs/",
        text="サポート編成",
    ),
    "formation.tab.memory": MenuRule(
        rule_id="formation.tab.memory",
        expected_top_screen="ProduceFormationScreen",
        path_prefix="Canvas/Formation/Tabs/",
        text="メモリー編成",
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
    nav = UnityMenuNavigator(
        raw_dev,
        screen,
        handoff=handoff,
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
    return device is not None and callable(getattr(device, "ui_snapshot", None)) and callable(
        getattr(device, "client_to_logical", None)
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
