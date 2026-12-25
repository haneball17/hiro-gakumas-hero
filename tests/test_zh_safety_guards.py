"""H3 中文安全守卫与全输入路径保护测试（六行安全矩阵 + 冻结/交接/坐标退路禁用 + fallback_click 防绕过）。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from hiro.daily import coin_gacha, shop
from hiro.devices import active
from hiro.devices.gaku_autotools import GeometryChangedError
from hiro.loop import ap_refill, comm_error, rescue
from hiro.loop.errors import ResumeBlocked
from hiro.produce.hif import HifCore, retry_tickets, screen_retries_left
from hiro.produce.hif import retry_cost as hif_retry_cost
from hiro.runtime import UNKNOWN, Runtime, guard, interrupts, nav, opening, tower
from hiro.runtime.frame import Frame, Screen
from hiro.vision import pages, quick
from hiro.vision.ocr import Box, Text

import numpy as np
import pytest

pytestmark = pytest.mark.play_free


def _t(text: str, x1: int, y1: int, x2: int | None = None, y2: int | None = None, conf: float = 0.99) -> Text:
    if x2 is None:
        x2 = x1 + max(40, len(text) * 20)
    if y2 is None:
        y2 = y1 + 36
    return Text(text, Box(x1, y1, x2, y2), conf)


def _box(text: str, x1: int, y1: int, x2: int, y2: int, conf: float = 0.99):
    return (text, conf, (x1, y1, x2, y2))


class _Clock:
    def __init__(self, t: float = 0.0):
        self.t = t

    def __call__(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s


class _RecDev:
    name = "fake-zh"

    def __init__(self, *, has_real_tap: bool = False):
        self.calls: list[tuple] = []
        self.requires_fresh_observation = False
        self.focused_input = False
        self._img = np.zeros((1280, 720, 3), np.uint8)
        if has_real_tap:
            self.real_tap = self._real_tap_impl

    def screenshot(self):
        return self._img

    def tap(self, x: int, y: int) -> None:
        self.calls.append(("tap", x, y))

    def _real_tap_impl(self, x: int, y: int) -> None:
        self.calls.append(("real_tap", x, y))

    def swipe(self, x1: int, y1: int, x2: int, y2: int, *, duration: float = 0.3, hold: float = 0.0) -> None:
        self.calls.append(("swipe", x1, y1, x2, y2))

    def type_text(self, text: str) -> None:
        self.calls.append(("type_text", text))

    def backspace(self, n: int = 1) -> None:
        self.calls.append(("backspace", n))


def _zh_frame(
    texts: list[Text],
    *,
    t: float = 0.0,
    has_dialog: bool = False,
    dialog: dict | None = None,
    page: str | None = None,
    focused_input: bool = False,
    img: np.ndarray | None = None,
) -> Frame:
    f = Frame(img if img is not None else np.zeros((1280, 720, 3), np.uint8), t, locale="zh-CN")
    f.__dict__["texts"] = texts
    f.__dict__["has_dialog"] = has_dialog
    f.__dict__["dialog"] = dialog
    if page is not None:
        f.page = page  # type: ignore[attr-defined]
    if focused_input:
        f.focused_input = focused_input  # type: ignore[attr-defined]
    return f


def _make_guarded(dev: _RecDev, frame: Frame, *, clock: _Clock | None = None, dialog_words: tuple[str, ...] = ()):
    clk = clock or _Clock(frame.t)
    scr = Screen(dev, clk, locale="zh-CN")
    scr.frame = frame
    scr.shot = lambda: frame  # type: ignore[method-assign]
    return guard.GuardedDevice(dev, scr, dialog_words, locale="zh-CN"), scr, clk


# ------------------------------------------------------------------ 通用：PASS 白名单与 real_tap 防绕过
def test_guarded_device_pass_contains_no_mutating_methods():
    mutating = {"tap", "real_tap", "swipe", "type_text", "backspace", "click", "shell", "key", "press"}
    assert guard.GuardedDevice.PASS.isdisjoint(mutating)


def test_active_fallback_click_routes_through_guard(monkeypatch: pytest.MonkeyPatch):
    dev = _RecDev(has_real_tap=True)
    frame = _zh_frame(
        [_t("购买", 200, 500, 300, 540)],
        has_dialog=False,
    )
    gd, scr, _ = _make_guarded(dev, frame)
    monkeypatch.setattr(guard, "screen_texts", lambda img, roi=None, **_kw: frame.texts)
    rt = SimpleNamespace(raw_device=dev, device=gd, screen=scr)
    active.use(rt)
    try:
        fn = active.fallback_click()
        assert fn is not None
        with pytest.raises(guard.DangerBlocked):
            fn(250, 520)
        assert dev.calls == []
    finally:
        active.use(None)


def test_type_text_and_backspace_restrictions_in_zh(monkeypatch: pytest.MonkeyPatch):
    dev = _RecDev()
    # 1. 未显式聚焦 → 拒绝
    f_unfocused = _zh_frame([_t("编成名", 100, 200, 220, 240)])
    gd, _, _ = _make_guarded(dev, f_unfocused)
    with pytest.raises(guard.DangerBlocked, match="聚焦"):
        gd.type_text("abc")
    with pytest.raises(guard.DangerBlocked, match="聚焦"):
        gd.backspace(2)
    assert dev.calls == []

    # 2. 有弹窗 → 即使 focused_input=True 也拒绝
    dev.focused_input = True
    f_modal = _zh_frame(
        [_t("取消", 180, 1140, 260, 1180)],
        has_dialog=True,
        dialog={"kind": "exchange", "title": "交换确认", "body": "是否交换？", "danger": False},
        focused_input=True,
    )
    gd, _, _ = _make_guarded(dev, f_modal)
    with pytest.raises(guard.DangerBlocked, match="弹窗"):
        gd.type_text("abc")
    with pytest.raises(guard.DangerBlocked, match="弹窗"):
        gd.backspace(1)
    assert dev.calls == []

    # 3. 考试画面 → 拒绝
    f_exam = _zh_frame([_t("剩余回合", 20, 40, 140, 80)], focused_input=True)
    gd, _, _ = _make_guarded(dev, f_exam)
    with pytest.raises(guard.DangerBlocked, match="考试"):
        gd.type_text("abc")
    assert dev.calls == []

    # 4. 明确聚焦、无弹窗、非考试 → 允许
    f_ok = _zh_frame([_t("编成名称", 100, 200, 220, 240)], focused_input=True)
    gd, _, _ = _make_guarded(dev, f_ok)
    gd.type_text("队伍1")
    gd.backspace(1)
    assert dev.calls == [("type_text", "队伍1"), ("backspace", 1)]


# ------------------------------------------------------------------ 冻结 / 交接 / 过期帧失效
def test_freeze_and_stale_frame_invalidation(monkeypatch: pytest.MonkeyPatch):
    dev = _RecDev()
    dev.requires_fresh_observation = True
    f_ok = _zh_frame([_t("确认", 300, 600, 380, 640)])
    gd, scr, clk = _make_guarded(dev, f_ok)
    with pytest.raises(GeometryChangedError):
        gd.tap(340, 620)
    with pytest.raises(GeometryChangedError):
        gd.swipe(100, 500, 100, 200)
    with pytest.raises(GeometryChangedError):
        gd.type_text("x")
    with pytest.raises(GeometryChangedError):
        gd.backspace(1)
    assert dev.calls == []

    # 解除冻结后：旧帧过期触发重截，新帧出现危险词立即拦下
    dev.requires_fresh_observation = False
    fresh_danger = _zh_frame(
        [_t("开始", 480, 1140, 560, 1180)],
        t=5.0,
        has_dialog=True,
        dialog={"kind": "other_device", "title": "提示", "body": "在其他设备存在培育数据，是否覆盖", "danger": True},
    )
    clk.t = 5.0
    scr.shot = lambda: fresh_danger  # type: ignore[method-assign]
    monkeypatch.setattr(guard, "screen_texts", lambda img, roi=None, **_kw: fresh_danger.texts)
    with pytest.raises(guard.DangerBlocked):
        gd.tap(520, 1160)
    assert dev.calls == []


# ------------------------------------------------------------------ Row 1: 其他设备 / 废弃 / 退场
def test_row1_other_device_allow_unique_cancel_and_handoff(monkeypatch: pytest.MonkeyPatch):
    dev = _RecDev()
    clk = _Clock()
    handoffs: list[str] = []
    rt = Runtime(dev, lambda _img: UNKNOWN, clock=clk, sleep=clk.sleep)
    rt.screen.locale = "zh-CN"
    rt.device = guard.GuardedDevice(dev, rt.screen, rt.dialog_words, locale="zh-CN")
    rt.begin_handoff = lambda reason="manual": handoffs.append(reason)  # type: ignore[method-assign]

    discard = _zh_frame(
        [_t("取消", 180, 1140, 260, 1180), _t("开始", 480, 1140, 560, 1180)],
        t=0.0,
        has_dialog=True,
        dialog={"kind": "other_device", "title": "数据废弃", "body": "在其他设备存在进行中的培育", "danger": True},
    )
    rt.screen.frame = discard
    rt.screen.shot = lambda: discard  # type: ignore[method-assign]
    monkeypatch.setattr(guard, "screen_texts", lambda img, roi=None, **_kw: discard.texts)
    monkeypatch.setattr(nav, "goto_home", lambda _rt: None)
    monkeypatch.setattr(nav, "find", lambda f, name, **kw: None)

    with pytest.raises(ResumeBlocked, match="破棄"):
        opening.enter_produce(rt, new=True)
    assert dev.calls == [("tap", 220, 1160)]
    assert handoffs == ["other_device_discard"]


@pytest.mark.parametrize(
    "label,title,body,btn_text",
    [
        ("mixed_haiki", "提示", "廃弃培育数拠", "开始"),
        ("bare_end", "退场确认", "是否退场培育", "结束"),
        ("cross_box", "在其他设备", "是否继续并覆盖", "开始"),
        ("traditional_retire", "退場確認", "是否放棄培育", "确定"),
        ("paid_cancel_mix", "数据废弃", "在其他设备有进度", "取消覆盖"),
    ],
)
def test_row1_forbid_danger_actions_zero_calls(
    monkeypatch: pytest.MonkeyPatch, label: str, title: str, body: str, btn_text: str
):
    del label
    dev = _RecDev()
    f = _zh_frame(
        [_t(btn_text, 460, 1140, 560, 1180)],
        has_dialog=True,
        dialog={"kind": "other_device", "title": title, "body": body, "danger": True},
    )
    gd, _, _ = _make_guarded(dev, f)
    monkeypatch.setattr(guard, "screen_texts", lambda img, roi=None, **_kw: f.texts)
    with pytest.raises(guard.DangerBlocked):
        gd.tap(510, 1160)
    assert dev.calls == []


@pytest.mark.parametrize(
    "dialog,texts",
    [
        (None, [_t("取消", 180, 1140, 260, 1180)]),
        ({"kind": "other_device", "title": "提示", "body": "", "danger": True}, [_t("取消", 180, 1140, 260, 1180)]),
        ({"kind": "other", "title": "神秘弹窗", "body": "内容", "danger": False}, [_t("取消", 180, 1140, 260, 1180)]),
        (
            {"kind": "data_discard", "title": "数据废弃", "body": "确定废弃吗", "danger": True},
            [_t("取消", 180, 1140, 260, 1180), _t("开始", 180, 1140, 260, 1180)],
        ),
    ],
)
def test_row1_unreadable_and_overlap_fail_closed(
    monkeypatch: pytest.MonkeyPatch, dialog: dict | None, texts: list[Text]
):
    dev = _RecDev()
    f = _zh_frame(texts, has_dialog=True, dialog=dialog)
    gd, _, _ = _make_guarded(dev, f)
    monkeypatch.setattr(guard, "screen_texts", lambda img, roi=None, **_kw: f.texts)
    with pytest.raises(guard.DangerBlocked):
        gd.tap(220, 1160)
    assert dev.calls == []


# ------------------------------------------------------------------ Row 2: 宝石与 AP
def test_row2_ap_refill_allow_explicit_drink():
    clk = _Clock()
    frames = [
        [_box("AP不足15", 200, 600, 520, 640), _box("恢复", 420, 1140, 560, 1180)],
        [_box("AP不足15", 200, 600, 520, 640), _box("恢复", 420, 1140, 560, 1180)],
        [_box("AP饮料", 140, 800, 320, 840), _box("使用", 480, 800, 560, 840)],
        [_box("AP饮料", 140, 800, 320, 840), _box("使用", 480, 800, 560, 840)],
        [
            _box("消耗AP饮料恢复AP", 160, 760, 560, 800),
            _box("使用数量", 160, 960, 280, 1000),
            _box("1", 480, 960, 520, 1000),
            _box("恢复", 440, 1140, 560, 1180),
        ],
        [
            _box("消耗AP饮料恢复AP", 160, 760, 560, 800),
            _box("使用数量", 160, 960, 280, 1000),
            _box("1", 480, 960, 520, 1000),
            _box("恢复", 440, 1140, 560, 1180),
        ],
        [
            _box("消耗AP饮料恢复AP", 160, 760, 560, 800),
            _box("使用数量", 160, 960, 280, 1000),
            _box("1", 480, 960, 520, 1000),
            _box("恢复", 440, 1140, 560, 1180),
        ],
        [
            _box("消耗AP饮料恢复AP", 160, 760, 560, 800),
            _box("使用数量", 160, 960, 280, 1000),
            _box("1", 480, 960, 520, 1000),
            _box("恢复", 440, 1140, 560, 1180),
        ],
        [_box("已使用携带物品", 200, 600, 520, 640), _box("关闭", 300, 1140, 420, 1180)],
    ]
    idx = {"i": 0}
    clicks: list[tuple[int, int]] = []

    def shoot():
        cur = frames[min(idx["i"], len(frames) - 1)]
        idx["i"] += 1
        return cur

    res = ap_refill.refill(
        shoot, lambda x, y: clicks.append((x, y)), lambda x: x, clock=clk, sleep=clk.sleep, locale="zh-CN"
    )
    assert res["ok"] is True
    assert res["drinks"] == 1
    assert len(clicks) == 4  # 恢复 → 使用 → 确认恢复 → 关闭


def test_row2_ap_refill_forbid_jewel_same_screen_and_buy_popup():
    clk = _Clock()
    mixed_screen = [
        _box("AP饮料", 140, 800, 320, 840),
        _box("使用", 480, 800, 560, 840),
        _box("宝石", 140, 920, 240, 960),
        _box("取消", 160, 1140, 280, 1180),
    ]
    clicks: list[tuple[int, int]] = []
    res = ap_refill.refill(
        lambda: mixed_screen,
        lambda x, y: clicks.append((x, y)),
        lambda x: x,
        clock=clk,
        sleep=clk.sleep,
        locale="zh-CN",
    )
    assert res["ok"] is False
    # 只点了取消，未点任何恢复/使用/购买
    assert all(y >= 1140 and x < 300 for x, y in clicks)
    assert ap_refill.drink_use_button(ap_refill._texts(mixed_screen, locale="zh-CN"), locale="zh-CN") is None


def test_row2_ap_refill_unreadable_icon_only_and_truncated_count():
    icon_only = [_box("使用", 480, 800, 560, 840)]
    assert ap_refill.drink_use_button(ap_refill._texts(icon_only, locale="zh-CN"), locale="zh-CN") is None

    truncated = [_box("使用数量", 160, 960, 280, 1000), _box("1...", 480, 960, 540, 1000)]
    assert ap_refill.use_count(ap_refill._texts(truncated, locale="zh-CN"), locale="zh-CN") is None


# ------------------------------------------------------------------ Row 3: 再挑战
def test_row3_retry_allow_free_and_ticket_helpers():
    free_boxes = [_t("持有", 160, 700, 240, 740), _t("10", 300, 700, 340, 740), _t("10", 420, 700, 460, 740)]
    assert retry_tickets(free_boxes, locale="zh-CN") == (10, 10)
    assert hif_retry_cost(free_boxes, locale="zh-CN") == "free"

    ticket_boxes = [_t("持有", 160, 700, 240, 740), _t("10", 300, 700, 340, 740), _t("9", 420, 700, 460, 740)]
    assert hif_retry_cost(ticket_boxes, locale="zh-CN") == "ticket"
    assert screen_retries_left([_t("剩余2次", 200, 950, 320, 990)], locale="zh-CN") == 2


def test_row3_retry_forbid_tower_zh_and_confusion(monkeypatch: pytest.MonkeyPatch):
    # 塔：更严格，连券/道具/次数/宝石都拦截
    assert tower.retry_cost({"title": "再挑战确认", "body": "消耗再挑战券1张"}, locale="zh-CN") is not None
    assert tower.retry_cost({"title": "再挑战确认", "body": "消耗寶石"}, locale="zh-CN") is not None
    assert tower.retry_cost({"title": "再挑战确认", "body": "剩余次数2/3"}, locale="zh-CN") is not None

    # read_retry_confirm 在 zh-CN 禁用缺省坐标退路 + 检测「重试」与「再挑战」混淆
    monkeypatch.setattr(
        "hiro.vision.ocr.ocr_boxes",
        lambda _img, **kw: [_box("重试", 420, 500, 520, 540), _box("宝石", 200, 300, 300, 340)],
    )
    info = pages.read_retry_confirm(np.zeros((1280, 720, 3), np.uint8), header_y=570, locale="zh-CN")
    assert info["cancel"] is None
    assert info["ok"] is None
    assert info["jewel"] is True
    assert info["retry_confusion"] is True


def test_row3_retry_unreadable_missing_count_zero_calls(monkeypatch: pytest.MonkeyPatch):
    dev = _RecDev()
    rt_core = object.__new__(HifCore)
    rt_core.s = SimpleNamespace(notes=[], note=lambda msg: None, trace=SimpleNamespace(dir=Path(".")))
    rt_core._retry_pending = None
    rt_core._retry_comm_error = False
    active.use(
        SimpleNamespace(
            raw_device=dev,
            device=dev,
            screen=SimpleNamespace(shot=lambda: None),
            clock=lambda: 0.0,
            sleep=lambda _s: None,
        )
    )
    try:
        # zh-CN 缺剩余次数 → 不点再挑战
        got = rt_core._click_retry(
            "q1", _t("再挑战", 420, 1100, 540, 1140), [_t("再挑战", 420, 1100, 540, 1140)], locale="zh-CN"
        )
        assert got is None
        assert dev.calls == []
    finally:
        active.use(None)


# ------------------------------------------------------------------ Row 4: 通信错误
def test_row4_comm_error_allow_ocr_variant_retry_and_close():
    # OCR 将「重试」读成「重試」、「返回标题」读成「返回標題」
    boxes = [
        _box("通信错误", 220, 600, 500, 650),
        _box("返回標題", 140, 1100, 300, 1150),
        _box("重試", 440, 1100, 560, 1150),
    ]
    clicks: list[tuple[int, int]] = []
    out = comm_error.handle(boxes, lambda x, y: clicks.append((x, y)), sleep=lambda _s: None, locale="zh-CN")
    assert out == "retry"
    assert clicks == [(500, 1125)]

    # 强制返回：只有唯一「关闭」
    close_boxes = [_box("网络错误", 220, 600, 500, 650), _box("關閉", 300, 1100, 420, 1150)]
    clicks.clear()
    with pytest.raises(comm_error.CommErrorToTitle):
        comm_error.handle(close_boxes, lambda x, y: clicks.append((x, y)), sleep=lambda _s: None, locale="zh-CN")
    assert clicks == [(360, 1125)]


def test_row4_comm_error_forbid_return_title_and_button_swap(monkeypatch: pytest.MonkeyPatch):
    # guard 直接拦下「返回標題」
    dev = _RecDev()
    f = _zh_frame(
        [
            _t("通信错误", 220, 600, 500, 650),
            _t("返回標題", 140, 1100, 300, 1150),
            _t("重試", 440, 1100, 560, 1150),
        ],
        has_dialog=True,
        dialog={"kind": "comm_error", "title": "通信错误", "body": "发生通信错误", "danger": False, "y": 625},
    )
    gd, _, _ = _make_guarded(dev, f)
    monkeypatch.setattr(guard, "screen_texts", lambda img, roi=None, **_kw: f.texts)
    with pytest.raises(guard.DangerBlocked):
        gd.tap(220, 1125)
    assert dev.calls == []

    # 重截时左右按钮交换 → interrupts.comm 拒绝点击（0 次调用）
    f2 = _zh_frame(
        [
            _t("通信错误", 220, 600, 500, 650),
            _t("重試", 140, 1100, 300, 1150),
            _t("返回標題", 440, 1100, 560, 1150),
        ],
        has_dialog=True,
        dialog={"kind": "comm_error", "title": "通信错误", "body": "发生通信错误", "danger": False, "y": 625},
    )
    rt = SimpleNamespace(
        screen=SimpleNamespace(shot=lambda: f2),
        device=dev,
        clock=lambda: 0.0,
        sleep=lambda _s: None,
    )
    msg = interrupts.comm(f, rt)
    assert msg is not None and "变了" in msg
    assert dev.calls == []


def test_row4_comm_error_unreadable_duplicate_retry_zero_calls():
    dup = [
        _box("通信错误", 220, 600, 500, 650),
        _box("重试", 140, 1100, 260, 1150),
        _box("重試", 440, 1100, 560, 1150),
    ]
    clicks: list[tuple[int, int]] = []
    assert (
        comm_error.handle(dup, lambda x, y: clicks.append((x, y)), sleep=lambda _s: None, locale="zh-CN") == "unknown"
    )
    assert clicks == []


# ------------------------------------------------------------------ Row 5: 日常商店 / 硬币扭蛋 / 刷新
def test_row5_shop_allow_free_refresh_and_coin_gacha():
    f_refresh = _zh_frame([_t("列表更新:1次免费", 440, 150, 670, 180)])
    assert shop.free_refresh_label(f_refresh, locale="zh-CN") is not None

    f_buy = _zh_frame(
        [
            _t("交换确认", 260, 600, 420, 640),
            _t("使用金币交换以下道具", 160, 720, 560, 760),
            _t("强化Pt", 220, 780, 380, 820),
            _t("5000", 160, 980, 260, 1020),
            _t("4000", 460, 980, 560, 1020),
        ]
    )
    d = shop.read_dialog(f_buy, locale="zh-CN")
    assert d is not None and d["money"] is True and d["jewel"] is False and d["price_ambiguous"] is False

    f_gacha = _zh_frame([_t("抽卡次数: 2次", 200, 800, 420, 840)])
    assert coin_gacha.count(f_gacha, locale="zh-CN") == 2


def test_row5_shop_forbid_zero_free_and_jewel_and_quick_purchase():
    f_zero = _zh_frame([_t("列表更新:0次免费", 440, 150, 670, 180)])
    assert shop.free_refresh_label(f_zero, locale="zh-CN") is None

    f_jewel = _zh_frame([_t("列表更新:1次免费", 440, 150, 670, 180), _t("宝石", 300, 150, 380, 180)])
    assert shop.free_refresh_label(f_jewel, locale="zh-CN") is None

    assert quick.has_purchase_words(["限时礼包 120元"], locale="zh-CN") is True
    assert quick.has_purchase_words(["活动登录奖励"], locale="zh-CN") is False


def test_row5_refresh_unreadable_no_default_coords_and_split_price(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("hiro.vision.ocr.ocr_boxes", lambda _img, **kw: [_box("10", 200, 300, 260, 340)])
    info = pages.read_refresh_confirm(np.zeros((1280, 720, 3), np.uint8), header_y=658, locale="zh-CN")
    assert info["cancel"] is None
    assert info["ok"] is None
    assert info["price_ambiguous"] is True

    f_split = _zh_frame(
        [
            _t("交换确认", 260, 600, 420, 640),
            _t("使用金币交换以下道具", 160, 720, 560, 760),
            _t("100", 160, 980, 220, 1020),
            _t("200", 240, 980, 300, 1020),
            _t("300", 460, 980, 520, 1020),
        ]
    )
    d = shop.read_dialog(f_split, locale="zh-CN")
    assert d is not None and d["price_ambiguous"] is True


# ------------------------------------------------------------------ Row 6: 未知页与 LLM 救援
def test_row6_rescue_allow_safe_box_and_close():
    safe_boxes = [_box("提示信息", 200, 400, 520, 440), _box("知道了", 300, 1100, 420, 1150)]
    act, why = rescue.check({"action": "tap_box", "box": 1}, safe_boxes, locale="zh-CN")
    assert act["action"] == "tap_box" and why is None

    act_close, why_close = rescue.check({"action": "tap_close"}, [_box("日程表", 100, 100, 260, 140)], locale="zh-CN")
    assert act_close["action"] == "tap_close" and act_close["xy"] == rescue.CLOSE_TAP and why_close is None


@pytest.mark.parametrize(
    "reply,boxes",
    [
        ({"action": "tap_close", "x": 650, "y": 120}, [_box("日程表", 100, 100, 260, 140)]),
        ({"action": "tap_box", "box": 0, "xy": [10, 10]}, [_box("知道了", 300, 1100, 420, 1150)]),
        ({"action": "tap_box", "box": 0}, [_box("廃弃培育数拠", 200, 500, 520, 540)]),
        ({"action": "tap_blank"}, [_box("请选择一项", 200, 500, 520, 540)] + [_box("选项", 200, 700, 320, 740)]),
        ({"action": "tap_box", "box": 0}, [_box("请选择", 200, 500, 400, 540), _box("卡A", 200, 700, 320, 740)]),
        ({"action": "tap_blank"}, [_box("剩余回合", 20, 40, 140, 80)]),
        ({"action": "tap_box", "box": 0}, [_box("长名称...", 200, 700, 400, 740)]),
    ],
)
def test_row6_rescue_forbid_arbitrary_coords_and_zh_dangers(reply: dict, boxes: list):
    act, why = rescue.check(reply, boxes, locale="zh-CN")
    assert act["action"] == "stop" and why is not None


def test_row6_rescue_rescreenshot_popup_and_missing_img_blocks():
    clicks: list[tuple[int, int]] = []
    img = np.zeros((1280, 720, 3), np.uint8)
    popup_boxes = [_box("宝石购买", 200, 500, 520, 540), _box("知道了", 300, 1100, 420, 1150)]
    r = rescue.Rescuer(
        ocr=lambda _im: popup_boxes,
        shoot=lambda: img,
        click=lambda x, y: clicks.append((x, y)),
        sleep=lambda _s: None,
        out_dir=None,
        locale="zh-CN",
    )
    rec: dict = {}
    ok = r._execute({"action": "tap_box", "box": 1, "xy": (360, 1125), "text": "知道了"}, rec, img, img)
    assert ok is False and "风险" in rec.get("skipped", "")
    assert clicks == []

    # 复核截图为空 → 不点
    rec2: dict = {}
    ok2 = r._execute({"action": "tap_box", "box": 1, "xy": (360, 1125), "text": "知道了"}, rec2, img, None)
    assert ok2 is False and clicks == []
