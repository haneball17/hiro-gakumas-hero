"""满格换饮料（hiro.produce.drink_swap）离线合成验收用例：
覆盖详情弹窗/廃棄確認滑入动画稳定后再点击、指定饮料名核对防错删、确认框不关安全停机、输入冻结/断连透传不重试。"""

from __future__ import annotations

from hiro.devices.base import DeviceGone
from hiro.devices.gaku_autotools import InputFrozenError
from hiro.produce import drink_swap

import numpy as np
import pytest


def _clock():
    t = [0.0]
    return (lambda: t[0]), (lambda s: t.__setitem__(0, t[0] + s))


def _box(text: str, x: int, y: int, *, w: int = 80, h: int = 30):
    return (text, 0.99, (x - w // 2, y - h // 2, x + w // 2, y + h // 2))


def _make_frame(*, occupied_slots: int = 4, receive_lit: bool = False, stage: str = "select") -> np.ndarray:
    img = np.zeros((1280, 720, 3), dtype=np.uint8)
    # 填充 4 个底栏饮料格饱和度（BGR 饱和橙色 vs 灰色）
    for i in range(4):
        cx, cy = drink_swap.BAR_X[i], drink_swap.BAR_Y["produce"]
        color = (30, 140, 240) if i < occupied_slots else (120, 120, 120)
        img[cy - 28 : cy + 28, cx - 28 : cx + 28] = color
    rx, ry, rw, rh = drink_swap.RECEIVE_BTN
    if stage == "select":
        img[ry : ry + rh, rx : rx + rw] = (30, 160, 250) if receive_lit else (90, 100, 110)
    else:
        img[ry : ry + rh, rx : rx + rw] = (10, 10, 10)
    return img


class _FakeDrinkSwapUI:
    def __init__(
        self,
        *,
        detail_name: str = "アイスコーヒー",
        confirm_never_closes: bool = False,
        confirm_empty_polls_after_yes: int = 0,
        confirm_delayed_success_polls: int = 0,
        confirm_always_empty_after_yes: bool = False,
        raise_on_discard: Exception | None = None,
        raise_on_yes: Exception | None = None,
    ):
        self.detail_name = detail_name
        self.confirm_never_closes = confirm_never_closes
        self.confirm_empty_polls_after_yes = confirm_empty_polls_after_yes
        self.confirm_delayed_success_polls = confirm_delayed_success_polls
        self.confirm_always_empty_after_yes = confirm_always_empty_after_yes
        self.raise_on_discard = raise_on_discard
        self.raise_on_yes = raise_on_yes
        self.stage = "select"
        self.occupied_slots = 4
        self.receive_lit = False
        self.detail_poll = 0
        self.confirm_poll = 0
        self.post_yes_poll = 0
        self.clicks: list[tuple[int, int]] = []
        self.discard_clicks = 0
        self.yes_clicks = 0

    def shoot(self) -> np.ndarray:
        return _make_frame(
            occupied_slots=self.occupied_slots,
            receive_lit=self.receive_lit,
            stage=self.stage,
        )

    def ocr(self, _img: np.ndarray) -> list:
        if self.stage == "detail":
            self.detail_poll += 1
            # 第 1 帧模拟滑入中途（y≈1213），第 2 帧及之后稳定在 (604, 938)
            dy = 275 if self.detail_poll == 1 else 0
            return [
                _box("Pドリンク詳細", 164, 861 + dy, w=200),
                _box(self.detail_name, 290, 940 + dy, w=180),
                _box("捨てる", 604, 938 + dy, w=68),
                _box("キャンセル", 238, 1160 + dy, w=140),
            ]
        if self.stage == "confirm":
            self.confirm_poll += 1
            # 第 1 帧模拟确认框滑入中途，第 2 帧及之后稳定在 (521, 1161)
            dy = 110 if self.confirm_poll == 1 else 0
            return [
                _box("廃棄確認", 164, 860 + dy, w=160),
                _box("いいえ", 238, 1161 + dy, w=120),
                _box("はい", 521, 1161 + dy, w=120),
            ]
        if self.stage == "confirm_after_yes":
            self.post_yes_poll += 1
            if self.confirm_always_empty_after_yes:
                return []
            if self.post_yes_poll <= self.confirm_empty_polls_after_yes:
                return []
            return [
                _box("廃棄確認", 164, 860, w=160),
                _box("いいえ", 238, 1161, w=120),
                _box("はい", 521, 1161, w=120),
            ]
        if self.stage == "delayed_success":
            self.post_yes_poll += 1
            if self.post_yes_poll <= self.confirm_delayed_success_polls:
                return []
            self.occupied_slots = 3
            self.stage = "select"
            return []
        return []

    def click(self, x: int, y: int) -> None:
        self.clicks.append((x, y))
        if self.stage == "select":
            # 点底栏饮料
            if abs(y - drink_swap.BAR_Y["produce"]) <= 40:
                self.stage = "detail"
                self.detail_poll = 0
            # 点候选饮料
            elif any(abs(x - cx) <= 45 and abs(y - cy) <= 45 for cx, cy in drink_swap.OFFER_CENTERS):
                self.receive_lit = True
            # 点「受け取る」
            elif (
                abs(x - drink_swap.RECEIVE_TAP[0]) <= 80
                and abs(y - drink_swap.RECEIVE_TAP[1]) <= 40
                and self.receive_lit
            ):
                self.stage = "done"
        elif self.stage == "detail":
            # 只有点到稳定坐标 (604, 938) 才触发廃棄確認；点到动画中途坐标 (604, 1213) 会点空
            if abs(x - 604) <= 40 and abs(y - 938) <= 25:
                self.discard_clicks += 1
                if self.raise_on_discard is not None:
                    raise self.raise_on_discard
                self.stage = "confirm"
                self.confirm_poll = 0
            elif abs(x - 238) <= 80 and abs(y - 1160) <= 30:
                self.stage = "select"
        elif self.stage in ("confirm", "confirm_after_yes") and abs(x - 521) <= 60 and abs(y - 1161) <= 25:
            self.yes_clicks += 1
            if self.raise_on_yes is not None:
                raise self.raise_on_yes
            if self.confirm_always_empty_after_yes or self.confirm_empty_polls_after_yes > 0:
                self.stage = "confirm_after_yes"
            elif self.confirm_delayed_success_polls > 0:
                self.stage = "delayed_success"
            elif not self.confirm_never_closes:
                self.occupied_slots = 3
                self.stage = "select"


def test_swap_waits_for_detail_and_confirm_slide_in_before_clicking() -> None:
    ui = _FakeDrinkSwapUI(detail_name="アイスコーヒー")
    clock, sleep = _clock()
    held = [
        {
            "index": i,
            "drink_id": f"d{i}",
            "name": "アイスコーヒー" if i == 3 else f"drink{i}",
            "center": [drink_swap.BAR_X[i], 1213],
        }
        for i in range(4)
    ]
    res = drink_swap.discard_then_receive(
        3,
        2,
        held=held,
        shoot=ui.shoot,
        click=ui.click,
        clock=clock,
        sleep=sleep,
        ocr=ui.ocr,
        calib=False,
    )
    assert res.ok is True
    assert ui.discard_clicks == 1
    assert ui.yes_clicks == 1
    assert ui.stage == "done"
    assert (604, 938) in ui.clicks
    assert (604, 1213) not in ui.clicks
    assert (521, 1161) in ui.clicks


def test_swap_cancels_when_detail_drink_name_mismatches() -> None:
    ui = _FakeDrinkSwapUI(detail_name="烏龍茶")
    clock, sleep = _clock()
    held = [
        {
            "index": i,
            "drink_id": f"d{i}",
            "name": "アイスコーヒー" if i == 3 else f"drink{i}",
            "center": [drink_swap.BAR_X[i], 1213],
        }
        for i in range(4)
    ]
    res = drink_swap.discard_then_receive(
        3,
        2,
        held=held,
        shoot=ui.shoot,
        click=ui.click,
        clock=clock,
        sleep=sleep,
        ocr=ui.ocr,
        calib=False,
    )
    assert res.ok is False
    assert "不符" in (res.error or "")
    assert ui.discard_clicks == 0
    assert ui.yes_clicks == 0
    assert ui.stage == "select"


def test_swap_stops_safely_when_confirm_never_closes() -> None:
    ui = _FakeDrinkSwapUI(detail_name="フレッシュビネガー", confirm_never_closes=True)
    clock, sleep = _clock()
    held = [
        {
            "index": i,
            "drink_id": f"d{i}",
            "name": "フレッシュビネガー" if i == 1 else f"drink{i}",
            "center": [drink_swap.BAR_X[i], 1213],
        }
        for i in range(4)
    ]
    res = drink_swap.discard_then_receive(
        1,
        0,
        held=held,
        shoot=ui.shoot,
        click=ui.click,
        clock=clock,
        sleep=sleep,
        ocr=ui.ocr,
        calib=False,
    )
    assert res.ok is False
    assert "弹窗没关" in (res.error or "")
    assert ui.discard_clicks == 1
    assert ui.yes_clicks == 1


@pytest.mark.parametrize("exc", [InputFrozenError("frozen"), DeviceGone("gone")])
def test_swap_propagates_input_frozen_and_device_gone_without_retry(exc: Exception) -> None:
    ui = _FakeDrinkSwapUI(detail_name="アイスコーヒー", raise_on_discard=exc)
    clock, sleep = _clock()
    held = [
        {
            "index": i,
            "drink_id": f"d{i}",
            "name": "アイスコーヒー" if i == 3 else f"drink{i}",
            "center": [drink_swap.BAR_X[i], 1213],
        }
        for i in range(4)
    ]
    with pytest.raises(type(exc)):
        drink_swap.discard_then_receive(
            3,
            2,
            held=held,
            shoot=ui.shoot,
            click=ui.click,
            clock=clock,
            sleep=sleep,
            ocr=ui.ocr,
            calib=False,
        )
    assert ui.discard_clicks == 1


@pytest.mark.parametrize("exc", [InputFrozenError("frozen"), DeviceGone("gone")])
def test_swap_propagates_input_frozen_and_device_gone_on_confirm_yes_without_retry(exc: Exception) -> None:
    ui = _FakeDrinkSwapUI(detail_name="アイスコーヒー", raise_on_yes=exc)
    clock, sleep = _clock()
    held = [
        {
            "index": i,
            "drink_id": f"d{i}",
            "name": "アイスコーヒー" if i == 3 else f"drink{i}",
            "center": [drink_swap.BAR_X[i], 1213],
        }
        for i in range(4)
    ]
    with pytest.raises(type(exc)):
        drink_swap.discard_then_receive(
            3,
            2,
            held=held,
            shoot=ui.shoot,
            click=ui.click,
            clock=clock,
            sleep=sleep,
            ocr=ui.ocr,
            calib=False,
        )
    assert ui.discard_clicks == 1
    assert ui.yes_clicks == 1


def test_swap_never_resubmits_when_ocr_misses_then_confirm_still_visible() -> None:
    ui = _FakeDrinkSwapUI(detail_name="アイスコーヒー", confirm_empty_polls_after_yes=2)
    clock, sleep = _clock()
    held = [
        {
            "index": i,
            "drink_id": f"d{i}",
            "name": "アイスコーヒー" if i == 3 else f"drink{i}",
            "center": [drink_swap.BAR_X[i], 1213],
        }
        for i in range(4)
    ]
    res = drink_swap.discard_then_receive(
        3,
        2,
        held=held,
        shoot=ui.shoot,
        click=ui.click,
        clock=clock,
        sleep=sleep,
        ocr=ui.ocr,
        calib=False,
    )
    assert res.ok is False
    assert "禁止重复提交" in (res.error or "")
    assert ui.discard_clicks == 1
    assert ui.yes_clicks == 1
    assert ui.occupied_slots == 4
    assert ui.stage == "confirm_after_yes"


def test_swap_succeeds_after_delayed_ocr_and_slot_reduction() -> None:
    ui = _FakeDrinkSwapUI(detail_name="アイスコーヒー", confirm_delayed_success_polls=2)
    clock, sleep = _clock()
    held = [
        {
            "index": i,
            "drink_id": f"d{i}",
            "name": "アイスコーヒー" if i == 3 else f"drink{i}",
            "center": [drink_swap.BAR_X[i], 1213],
        }
        for i in range(4)
    ]
    res = drink_swap.discard_then_receive(
        3,
        2,
        held=held,
        shoot=ui.shoot,
        click=ui.click,
        clock=clock,
        sleep=sleep,
        ocr=ui.ocr,
        calib=False,
    )
    assert res.ok is True
    assert ui.discard_clicks == 1
    assert ui.yes_clicks == 1
    assert ui.occupied_slots == 3
    assert ui.stage == "done"


def test_swap_stops_safely_when_post_yes_ocr_always_empty_and_slots_unchanged() -> None:
    ui = _FakeDrinkSwapUI(detail_name="アイスコーヒー", confirm_always_empty_after_yes=True)
    clock, sleep = _clock()
    held = [
        {
            "index": i,
            "drink_id": f"d{i}",
            "name": "アイスコーヒー" if i == 3 else f"drink{i}",
            "center": [drink_swap.BAR_X[i], 1213],
        }
        for i in range(4)
    ]
    res = drink_swap.discard_then_receive(
        3,
        2,
        held=held,
        shoot=ui.shoot,
        click=ui.click,
        clock=clock,
        sleep=sleep,
        ocr=ui.ocr,
        calib=False,
    )
    assert res.ok is False
    assert "禁止重复提交" in (res.error or "")
    assert ui.discard_clicks == 1
    assert ui.yes_clicks == 1
    assert ui.occupied_slots == 4


def _paint_checkbox(img: np.ndarray, y: int, on: bool) -> None:
    color = (20, 140, 240) if on else (180, 180, 180)
    img[y - 13 : y + 13, 616:642] = color


class _FakeOverflowScrollUI:
    def __init__(self, *, start_at_bottom: bool = False):
        self.scroll = 1 if start_at_bottom else 0
        self.new_on = False
        self.owned_on = [True, True, True, True]
        self.done = False

    def shoot(self) -> np.ndarray:
        img = np.zeros((1280, 720, 3), dtype=np.uint8)
        if self.done:
            return img
        if self.scroll == 0:
            _paint_checkbox(img, 360, self.new_on)
            _paint_checkbox(img, 720, self.owned_on[0])
        else:
            for i, y in enumerate((340, 560, 740, 910)):
                _paint_checkbox(img, y, self.owned_on[i])
        return img

    def ocr(self, _img: np.ndarray) -> list:
        if self.done:
            return []
        left = 4 - (sum(self.owned_on) + int(self.new_on))
        if self.scroll == 0:
            return [
                _box("Pドリンク所持上限", 200, 90, w=260),
                _box("手持ちのドリンク", 200, 580, w=240),
                _box(f"あと{left}個選択", 360, 1180, w=160),
                _box("残す", 360, 1140, w=140),
            ]
        return [
            _box("Pドリンク所持上限", 200, 90, w=260),
            _box("保持しておくドリンクを選んでください。", 260, 190, w=400),
            _box(f"あと{left}個選択", 360, 1180, w=160),
            _box("残す", 360, 1140, w=140),
        ]

    def click(self, x: int, y: int) -> None:
        if self.scroll == 0:
            if abs(y - 360) <= 25 and x > 580:
                self.new_on = not self.new_on
            elif abs(y - 720) <= 25 and x > 580:
                self.owned_on[0] = not self.owned_on[0]
            elif abs(y - 1140) <= 30 and self.new_on and sum(self.owned_on) == 3:
                self.done = True
        else:
            for i, cy in enumerate((340, 560, 740, 910)):
                if abs(y - cy) <= 25 and x > 580:
                    self.owned_on[i] = not self.owned_on[i]

    def swipe(self, _x1: int, y1: int, _x2: int, y2: int) -> None:
        if y2 < y1:
            self.scroll = 1
        elif y2 > y1:
            self.scroll = 0


def test_overflow_scrolls_past_header_and_back_successfully() -> None:
    ui = _FakeOverflowScrollUI(start_at_bottom=False)
    clock, sleep = _clock()
    res = drink_swap.resolve_overflow(
        1,
        shoot=ui.shoot,
        click=ui.click,
        swipe=ui.swipe,
        clock=clock,
        sleep=sleep,
        ocr=ui.ocr,
        calib=False,
    )
    assert res.ok is True
    assert ui.done is True
    assert ui.owned_on == [True, False, True, True]
    assert ui.new_on is True


def test_overflow_recovers_when_initially_scrolled_to_bottom() -> None:
    ui = _FakeOverflowScrollUI(start_at_bottom=True)
    clock, sleep = _clock()
    res = drink_swap.resolve_overflow(
        1,
        shoot=ui.shoot,
        click=ui.click,
        swipe=ui.swipe,
        clock=clock,
        sleep=sleep,
        ocr=ui.ocr,
        calib=False,
    )
    assert res.ok is True
    assert ui.done is True
    assert ui.owned_on == [True, False, True, True]
    assert ui.new_on is True


def test_discard_owned_handles_slow_dialog_close_over_4s_and_clears_flag() -> None:
    """点击「はい」后前几帧弹窗仍在（>4s），8s 内关闭且槽位减少判成功且只发 1 次确认。"""
    clock, sleep = _clock()
    taps: list[tuple[int, int]] = []
    # 0: bar, 1..2: detail, 3: confirm, 4..7: 仍见 confirm (>4s), 8+: 弹窗关闭且槽位减 1 并领新饮料
    ocr_seq = [
        [],
        [_box("Pドリンク詳細", 160, 560), _box("テスト飲料", 300, 630), _box("捨てる", 590, 637)],
        [_box("Pドリンク詳細", 160, 560), _box("テスト飲料", 300, 630), _box("捨てる", 590, 637)],
        [_box("廃棄確認", 130, 960), _box("はい", 520, 1160)],
        [_box("廃棄確認", 130, 960), _box("はい", 520, 1160)],
        [_box("廃棄確認", 130, 960), _box("はい", 520, 1160)],
        [_box("廃棄確認", 130, 960), _box("はい", 520, 1160)],
        [_box("廃棄確認", 130, 960), _box("はい", 520, 1160)],
        [_box("受け取る", 360, 1094)],
    ]
    idx = {"i": 0}
    yes_sent = {"done": False}
    received = {"done": False}

    def shoot():
        if received["done"]:
            return _make_frame(occupied_slots=4, receive_lit=False, stage="done")
        cur = min(idx["i"], len(ocr_seq) - 1)
        if cur >= 8:
            return _make_frame(occupied_slots=3, receive_lit=True, stage="select")
        return _make_frame(occupied_slots=4, receive_lit=False, stage="select")

    def ocr(_im):
        if received["done"]:
            return []
        cur = min(idx["i"], len(ocr_seq) - 1)
        if cur >= 3 and not yes_sent["done"]:
            return ocr_seq[3]
        idx["i"] += 1
        return ocr_seq[cur]

    def click(x, y):
        taps.append((x, y))
        if abs(x - 520) <= 50 and abs(y - 1160) <= 30:
            yes_sent["done"] = True
        elif yes_sent["done"] and abs(x - drink_swap.RECEIVE_TAP[0]) <= 80 and abs(y - drink_swap.RECEIVE_TAP[1]) <= 40:
            received["done"] = True

    def _slow_sleep(dt: float):
        sleep(dt + 0.9)

    res = drink_swap.discard_then_receive(
        0,
        2,
        held=[{"index": 0, "name": "テスト飲料", "center": [drink_swap.BAR_X[0], 1213]}],
        shoot=shoot,
        click=click,
        clock=clock,
        sleep=_slow_sleep,
        ocr=ocr,
        calib=False,
    )
    assert res.ok is True
    assert taps.count((520, 1160)) == 1  # 绝不重复提交「はい」


def test_on_pdrink_max_returns_cleanly_when_already_left_overflow_page(monkeypatch) -> None:
    """PDRINK_MAX 点「離れる」后画面已离开溢出页（如切回 ACTION_SELECT），不再误报 3 次没点到停机。"""
    from hiro.contracts import Action, ActionKind, Decision, GameState, Observation
    from hiro.produce import hif as hif_mod

    class _DummySession:
        def __init__(self):
            self.state = GameState(page="PDRINK_MAX", page_fields={"held": [], "incoming": []})
            self.recorded = []

        def observe(self, scene=None):
            return Observation(seq=1, t=0.0, page=scene or "PDRINK_MAX", fields={})

        def record(self, obs, decision=None, timings_ms=None):
            self.recorded.append((obs, decision))

        def note(self, msg):
            pass

    class _DummyDeciders:
        def decide(self, scene, state):
            return Decision(action=Action(ActionKind.DISCARD_DRINK, {"slot": None}), source="rule", reason="不换")

    core = object.__new__(hif_mod.HifCore)
    core.s = _DummySession()
    core.deciders = _DummyDeciders()
    core._skip_incoming_drink = False
    stopped = []
    core._stop = lambda page, reason, **kw: stopped.append((page, reason))

    monkeypatch.setattr(hif_mod, "_confirm_on_top", lambda _im: False)
    monkeypatch.setattr(hif_mod, "_pending_only", lambda _st, _sc: False)
    monkeypatch.setattr(hif_mod, "sleep", lambda _s: None)
    monkeypatch.setattr(
        hif_mod, "device", type("D", (), {"screenshot": lambda _s: np.zeros((1280, 720, 3), dtype=np.uint8)})()
    )
    monkeypatch.setattr(drink_swap, "skip_incoming", lambda **_kw: False)
    monkeypatch.setattr(drink_swap, "on_overflow_page", lambda _im: False)

    core.on_pdrink_max()
    assert stopped == []
    assert core._skip_incoming_drink is False


def test_slot_empty_handles_main_差し入れ_tinted_empty_slot_around_sat_51() -> None:
    """本战差し入れ背景透出使第 3 空槽饱和度约 51（有饮料格 63–109），slot_empty 仍应判空、occupied 从 4 降为 3。"""
    img = _make_frame(occupied_slots=4)
    # 把第 3 格（最右空槽）改为 HSV S≈51 的偏彩空槽背景（BGR=(130, 160, 162) -> S≈51）
    cx, cy = drink_swap.BAR_X[3], drink_swap.BAR_Y["produce"]
    img[cy - 28 : cy + 28, cx - 28 : cx + 28] = (130, 160, 162)
    assert drink_swap.slot_empty(img, (cx, cy)) is True
    assert drink_swap.occupied(img, None) == 3


def test_swap_waits_for_confirm_dialog_ready_before_tapping_yes() -> None:
    ui = _FakeDrinkSwapUI(detail_name="フレッシュビネガー")
    t = [0.0]
    confirm_seen_time: list[float] = []
    yes_click_time: list[float] = []

    def clock() -> float:
        return t[0]

    def sleep(dt: float) -> None:
        t[0] += dt

    def tracking_ocr(img: np.ndarray) -> list:
        boxes = ui.ocr(img)
        if ui.stage == "confirm" and not confirm_seen_time:
            confirm_seen_time.append(t[0])
        return boxes

    def tracking_click(x: int, y: int) -> None:
        if ui.stage == "confirm" and 460 <= x <= 590 and 1110 <= y <= 1210:
            yes_click_time.append(t[0])
        ui.click(x, y)

    held = [
        {
            "index": i,
            "drink_id": f"d{i}",
            "name": "フレッシュビネガー" if i == 2 else f"drink{i}",
            "center": [drink_swap.BAR_X[i], 1213],
        }
        for i in range(4)
    ]
    res = drink_swap.discard_then_receive(
        2,
        1,
        held=held,
        shoot=ui.shoot,
        click=tracking_click,
        clock=clock,
        sleep=sleep,
        ocr=tracking_ocr,
        calib=False,
    )
    assert res.ok is True
    assert ui.yes_clicks == 1
    assert confirm_seen_time and yes_click_time
    assert yes_click_time[0] - confirm_seen_time[0] >= drink_swap.CONFIRM_READY_DELAY
