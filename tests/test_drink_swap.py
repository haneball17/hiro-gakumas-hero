"""满格换饮料（hiro.produce.drink_swap）离线合成验收用例：
覆盖详情弹窗/廃棄確認滑入动画稳定后再点击、指定饮料名核对防错删、确认框不关安全停机、输入冻结/断连透传不重试。"""

from __future__ import annotations

import numpy as np
import pytest

from hiro.devices.base import DeviceGone
from hiro.devices.gaku_autotools import InputFrozenError
from hiro.produce import drink_swap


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
        raise_on_discard: Exception | None = None,
    ):
        self.detail_name = detail_name
        self.confirm_never_closes = confirm_never_closes
        self.raise_on_discard = raise_on_discard
        self.stage = "select"
        self.occupied_slots = 4
        self.receive_lit = False
        self.detail_poll = 0
        self.confirm_poll = 0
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
            elif abs(x - drink_swap.RECEIVE_TAP[0]) <= 80 and abs(y - drink_swap.RECEIVE_TAP[1]) <= 40:
                if self.receive_lit:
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
        elif self.stage == "confirm":
            if abs(x - 521) <= 60 and abs(y - 1161) <= 25:
                self.yes_clicks += 1
                if not self.confirm_never_closes:
                    self.occupied_slots = 3
                    self.stage = "select"


def test_swap_waits_for_detail_and_confirm_slide_in_before_clicking() -> None:
    ui = _FakeDrinkSwapUI(detail_name="アイスコーヒー")
    clock, sleep = _clock()
    held = [
        {"index": i, "drink_id": f"d{i}", "name": "アイスコーヒー" if i == 3 else f"drink{i}", "center": [drink_swap.BAR_X[i], 1213]}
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
        {"index": i, "drink_id": f"d{i}", "name": "アイスコーヒー" if i == 3 else f"drink{i}", "center": [drink_swap.BAR_X[i], 1213]}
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
        {"index": i, "drink_id": f"d{i}", "name": "フレッシュビネガー" if i == 1 else f"drink{i}", "center": [drink_swap.BAR_X[i], 1213]}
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
        {"index": i, "drink_id": f"d{i}", "name": "アイスコーヒー" if i == 3 else f"drink{i}", "center": [drink_swap.BAR_X[i], 1213]}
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
