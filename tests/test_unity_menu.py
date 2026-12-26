"""Unity 菜单观测、安全点击双重核验、脱敏回放与人工接管离线测试（任务 3）。"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any

from hiro.devices.unity_menu import (
    MENU_MIGRATION_RULES,
    AmbiguousTargetError,
    DisabledTargetError,
    HandoffController,
    HandoffPausedError,
    MenuObservationError,
    MenuRule,
    MissingTargetError,
    OccludedTargetError,
    TransitionNotObservedError,
    UnityMenuNavigator,
    UnknownMenuPathError,
    sanitize_snapshot,
)
from hiro.runtime.frame import Screen
from hiro.runtime.guard import DangerBlocked

import numpy as np
import pytest


class _FakeMenuDevice:
    def __init__(self, snapshots: list[dict[str, Any]], *, session_key: str = "pid=100|dir=e:\\game\\gakumas"):
        self.snapshots = list(snapshots)
        self.session_key = session_key
        self.taps: list[tuple[int, int]] = []
        self.shots = 0
        self.intents = []
        self.approved = False

    @contextmanager
    def begin_guarded_intent(self, kind):
        self.intents.append(kind)
        self.approved = kind == "tap"
        try:
            yield
        finally:
            self.approved = False

    def ui_snapshot(self, **_kw: Any) -> dict[str, Any]:
        if len(self.snapshots) > 1:
            return self.snapshots.pop(0)
        return self.snapshots[0]

    def screenshot(self) -> np.ndarray:
        self.shots += 1
        return np.full((1280, 720, 3), 64, dtype=np.uint8)

    def client_to_logical(self, cx: float, cy: float) -> tuple[int, int]:
        return round(cx), round(cy)

    def tap(self, x: int, y: int) -> None:
        assert self.approved
        self.taps.append((x, y))


def _node(
    path: str,
    text: str,
    *,
    x: float = 200,
    y: float = 1100,
    w: float = 100,
    h: float = 60,
    interactable: bool = True,
    active: bool = True,
    occluded: bool = False,
) -> dict[str, Any]:
    return {
        "path": path,
        "text": text,
        "interactable": interactable,
        "active": active,
        "occluded": occluded,
        "rect": {"x": x, "y": y, "width": w, "height": h},
    }


def _make_nav(
    snapshots: list[dict[str, Any]],
    *,
    guard_fn=lambda *_args, **_kw: None,
    handoff: HandoffController | None = None,
    known_prefixes: tuple[str, ...] = (),
):
    now = [0.0]

    def clock() -> float:
        return now[0]

    def sleep(dt: float) -> None:
        now[0] += dt

    dev = _FakeMenuDevice(snapshots)
    screen = Screen(dev, clock)
    nav = UnityMenuNavigator(
        dev,
        screen,
        handoff=handoff,
        clock=clock,
        sleep=sleep,
        guard_fn=guard_fn,
        known_prefixes=known_prefixes,
    )
    return dev, nav


def test_sanitize_snapshot_strips_sensitive_fields() -> None:
    raw = {
        "activeScene": "Title",
        "topScreen": "TitleScreen",
        "modalOpen": False,
        "modalTitle": "X-Gaku-Token: abc123456",
        "nodes": [
            _node("Canvas/Title/ProducerId", "プロデューサーID: ABCD1234EF"),
            _node("Canvas/Title/ProducerName", "秘密昵称"),
            _node("Canvas/Title/StartBtn", "TAP TO START"),
        ],
    }
    clean = sanitize_snapshot(raw)
    assert "abc123456" not in clean["modalTitle"]
    assert "ABCD1234EF" not in clean["nodes"][0]["text"]
    assert clean["nodes"][1]["text"] == "<redacted>"
    assert clean["nodes"][2]["text"] == "TAP TO START"


def test_normal_menu_click_verifies_transition() -> None:
    home_snap = {
        "activeScene": "Home",
        "topScreen": "HomeScreen",
        "modalOpen": False,
        "nodes": [_node("Canvas/Home/Footer/IdolBtn", "アイドル", x=186, y=1100, w=100, h=60)],
    }
    idol_snap = {
        "activeScene": "Home",
        "topScreen": "IdolMenuScreen",
        "modalOpen": False,
        "nodes": [],
    }
    dev, nav = _make_nav([home_snap, home_snap, idol_snap])
    after = nav.click_rule(MENU_MIGRATION_RULES["home.nav.idol"])
    assert after.top_screen == "IdolMenuScreen"
    assert dev.taps == [(236, 1130)]
    assert dev.shots == 1  # 点击前用同一会话新截图执行守卫


def test_ambiguous_missing_disabled_occluded_and_unknown_path() -> None:
    rule = MENU_MIGRATION_RULES["home.nav.idol"]

    # 同名控件 -> 限时重读后仍不唯一报 AmbiguousTargetError
    dup = {
        "activeScene": "Home",
        "topScreen": "HomeScreen",
        "modalOpen": False,
        "nodes": [
            _node("Canvas/Home/Footer/IdolBtnA", "アイドル"),
            _node("Canvas/Home/Footer/IdolBtnB", "アイドル"),
        ],
    }
    dev, nav = _make_nav([dup])
    with pytest.raises(AmbiguousTargetError):
        nav.click_rule(rule, locate_timeout_s=0.3, poll_s=0.1)
    assert dev.taps == []

    # 缺失控件
    empty = {"activeScene": "Home", "topScreen": "HomeScreen", "modalOpen": False, "nodes": []}
    _, nav = _make_nav([empty])
    with pytest.raises(MissingTargetError):
        nav.click_rule(rule)

    # 未知路径漂移（版本变动）
    drifted = {
        "activeScene": "Home",
        "topScreen": "HomeScreen",
        "modalOpen": False,
        "nodes": [_node("Canvas/NewHomeV2/Footer/IdolBtn", "アイドル")],
    }
    _, nav = _make_nav([drifted], known_prefixes=("Canvas/Home/Footer/",))
    with pytest.raises(UnknownMenuPathError) as unk:
        nav.click_rule(rule)
    assert "Canvas/NewHomeV2/Footer/IdolBtn" in unk.value.diagnostic["driftedPaths"]

    # 禁用控件
    disabled = {
        "activeScene": "Home",
        "topScreen": "HomeScreen",
        "modalOpen": False,
        "nodes": [_node("Canvas/Home/Footer/IdolBtn", "アイドル", interactable=False)],
    }
    _, nav = _make_nav([disabled])
    with pytest.raises(DisabledTargetError):
        nav.click_rule(rule)

    # 被遮挡控件
    occluded = {
        "activeScene": "Home",
        "topScreen": "HomeScreen",
        "modalOpen": False,
        "nodes": [_node("Canvas/Home/Footer/IdolBtn", "アイドル", occluded=True)],
    }
    _, nav = _make_nav([occluded])
    with pytest.raises(OccludedTargetError):
        nav.click_rule(rule)


def test_popup_after_locate_aborts_click_and_transition_timeout_fails() -> None:
    rule = MENU_MIGRATION_RULES["home.nav.idol"]
    home_snap = {
        "activeScene": "Home",
        "topScreen": "HomeScreen",
        "modalOpen": False,
        "nodes": [_node("Canvas/Home/Footer/IdolBtn", "アイドル")],
    }
    popup_snap = {
        "activeScene": "Home",
        "topScreen": "HomeScreen",
        "modalOpen": True,
        "modalTitle": "プロデュースデータの破棄",
        "nodes": [_node("Canvas/Home/Footer/IdolBtn", "アイドル")],
    }
    # 定位时无弹窗，发送前重核时弹出新弹窗 -> 立即作废点击
    dev, nav = _make_nav([home_snap, popup_snap])
    with pytest.raises(OccludedTargetError):
        nav.click_rule(rule)
    assert dev.taps == []

    # 点击后画面未转移 -> 报 TransitionNotObservedError
    dev2, nav2 = _make_nav([home_snap, home_snap, home_snap])
    with pytest.raises(TransitionNotObservedError):
        nav2.click_rule(rule, verify_timeout_s=0.3, poll_s=0.1)
    assert len(dev2.taps) == 1


def test_guard_blocks_jewel_discard_and_cross_device_overwrite() -> None:
    modal_confirm = MenuRule(
        rule_id="modal.dangerous_confirm",
        path_prefix="Canvas/Modal/",
        text="開始する",
        allow_modal=True,
    )
    snap = {
        "activeScene": "Home",
        "topScreen": "ProduceConfirm",
        "modalOpen": True,
        "modalTitle": "プロデュースデータの破棄",
        "nodes": [_node("Canvas/Modal/ConfirmBtn", "開始する")],
    }

    def strict_guard(_screen, _x, _y, _words):
        raise DangerBlocked("危险弹窗「プロデュースデータの破棄」开着，只能点キャンセル")

    dev, nav = _make_nav([snap, snap], guard_fn=strict_guard)
    with pytest.raises(DangerBlocked):
        nav.click_rule(modal_confirm)
    assert dev.taps == [] and dev.intents == []


def test_handoff_pauses_auto_input_and_relocates_after_resume() -> None:
    rule = MENU_MIGRATION_RULES["home.nav.idol"]
    home_snap = {
        "activeScene": "Home",
        "topScreen": "HomeScreen",
        "modalOpen": False,
        "nodes": [_node("Canvas/Home/Footer/IdolBtn", "アイドル")],
    }
    idol_snap = {
        "activeScene": "Home",
        "topScreen": "IdolMenuScreen",
        "modalOpen": False,
        "nodes": [],
    }
    handoff = HandoffController()
    dev, nav = _make_nav([home_snap, home_snap, idol_snap], handoff=handoff)

    # 人工接管期间暂停自动输入
    handoff.begin(session_key=dev.session_key, reason="玩家正在处理安全弹窗/观看剧情")
    with pytest.raises(HandoffPausedError):
        nav.click_rule(rule)
    assert dev.taps == []

    # 交回时若会话已切换则拒绝继续
    with pytest.raises(MenuObservationError):
        handoff.resume(current_session_key="pid=9999|dir=e:\\game\\gakumas")

    # 同一会话交回后强制重抓当前画面重新定位再继续
    handoff.resume(current_session_key=dev.session_key)
    after = nav.click_rule(rule)
    assert after.top_screen == "IdolMenuScreen"
    assert dev.shots >= 2  # 交回重定位抓帧 + 点击前守卫抓帧
    assert len(dev.taps) == 1
    assert dev.intents == ["tap"] and not dev.approved


def test_runtime_integrates_unity_navigator_and_handoff() -> None:
    from hiro.devices.unity_menu import navigator_for_runtime, try_click_rule
    from hiro.runtime.loop import Runtime
    from hiro.vision.classify import UNKNOWN, PageHit

    home_snap = {
        "activeScene": "Home",
        "topScreen": "HomeScreen",
        "modalOpen": False,
        "nodes": [_node("Canvas/Home/Footer/ProduceBtn", "プロデュース")],
    }
    produce_snap = {
        "activeScene": "Produce",
        "topScreen": "ProduceModeSelectScreen",
        "modalOpen": False,
        "nodes": [],
    }
    dev = _FakeMenuDevice([home_snap, home_snap, produce_snap])
    dev.name = "dmm-gakuautotools"

    rt = Runtime(raw_device=dev, classify=lambda _img: PageHit(UNKNOWN, "other"))
    nav = navigator_for_runtime(rt)
    assert nav is not None
    nav._guard_fn = lambda *_a, **_kw: None

    # 人工接管期间阻止 try_click_rule
    rt.begin_handoff("玩家手动处理")
    with pytest.raises(HandoffPausedError):
        try_click_rule(rt, "home.nav.produce")

    # 交回后重新定位并成功点击
    rt.end_handoff()
    assert try_click_rule(rt, "home.nav.produce") is True
    assert len(dev.taps) == 1
    assert dev.intents == ["tap"] and not dev.approved

    # 非 GakuAutoTools 设备返回 False，保持原有视觉路径
    other_dev = _FakeMenuDevice([])
    other_dev.name = "maatools"
    other_rt = Runtime(raw_device=other_dev, classify=lambda _img: PageHit(UNKNOWN, "other"))
    assert navigator_for_runtime(other_rt) is None
    assert try_click_rule(other_rt, "home.nav.produce") is False


def test_menu_real_write_guard_and_post_accept_refresh(tmp_path, monkeypatch):
    from hiro_local.bridge.device_bridge import create_gaku_device

    from test_gaku_autotools_device import _FakeGakuServer

    monkeypatch.setenv("HIRO_HOME", str(tmp_path))
    server = _FakeGakuServer()
    try:
        dev = create_gaku_device(port=server.port, token=server.token, lease_check=lambda: True)
        dev.connect()
        home = {
            "activeScene": "Home",
            "topScreen": "HomeScreen",
            "modalOpen": False,
            "nodes": [_node("Canvas/Home/Footer/IdolBtn", "アイドル")],
        }
        dest = {"activeScene": "Home", "topScreen": "IdolMenuScreen", "modalOpen": False, "nodes": []}
        monkeypatch.setattr(dev, "ui_snapshot", lambda **kw: dest if server.received_inputs else home)
        nav = UnityMenuNavigator(dev, Screen(dev, lambda: 0.0), guard_fn=lambda *_: None)
        assert nav.click_rule(MENU_MIGRATION_RULES["home.nav.idol"]).top_screen == "IdolMenuScreen"
        assert [path for path, _ in server.received_inputs] == ["/input/tap"]
        assert not dev.requires_fresh_observation
    finally:
        server.close()
