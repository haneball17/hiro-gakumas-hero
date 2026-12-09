"""AP 药补充（hiro.loop.ap_refill.refill）离线合成验收用例：
覆盖正常缺口、预留本战 AP、读不到使用数、使用数不符/库存受限、ジュエル拦阻、结果不明不重提、输入冻结透传。"""

from __future__ import annotations

from hiro.loop import ap_refill

import pytest


def _clock():
    t = [0.0]
    return t, (lambda: t[0]), (lambda s: t.__setitem__(0, t[0] + s))


def _box(text: str, x: int, y: int):
    return (text, 0.99, (x - 30, y - 15, x + 30, y + 15))


class _FakeRefillUI:
    def __init__(
        self,
        *,
        gap: int = 5,
        extra_ap: int = 0,
        max_stock: int = 5,
        hide_count: bool = False,
        override_count: int | None = None,
        inject_jewel: bool = False,
        confirm_never_closes: bool = False,
        merged_count_box: bool = False,
        raise_on_submit: Exception | None = None,
        post_confirm_empty_frames: int = 0,
        post_confirm_stays_confirm: bool = False,
        post_confirm_always_empty: bool = False,
        post_confirm_mode: str = "reconciled",
        list_slide_in: bool = False,
    ):
        self.gap = gap
        self.extra_ap = extra_ap
        self.max_stock = max_stock
        self.hide_count = hide_count
        self.override_count = override_count
        self.inject_jewel = inject_jewel
        self.confirm_never_closes = confirm_never_closes
        self.merged_count_box = merged_count_box
        self.raise_on_submit = raise_on_submit
        self.post_confirm_empty_frames = post_confirm_empty_frames
        self.post_confirm_stays_confirm = post_confirm_stays_confirm
        self.post_confirm_always_empty = post_confirm_always_empty
        self.post_confirm_mode = post_confirm_mode
        self.list_slide_in = list_slide_in
        self.stage = "shortfall"
        self.count = 1
        self.before_ap = max(0, 20 - gap)
        self.clicks: list[tuple[int, int]] = []
        self.submit_clicks = 0
        self.cancel_clicks = 0
        self.close_clicks = 0
        self.logs: list[str] = []
        self._after_polls = 0
        self._list_polls = 0

    def shoot(self):
        return None

    def ocr(self, _img):
        if self.stage == "shortfall":
            return [_box(f"APが{self.gap}不足しています", 360, 600), _box("回復する", 500, 900)]
        if self.stage == "list":
            self._list_polls += 1
            if self.list_slide_in and self._list_polls == 1:
                return [_box("APドリンク", 200, 1210), _box("使う", 550, 1210), _box("閉じる", 360, 1260)]
            return [_box("APドリンク", 200, 938), _box("使う", 550, 938), _box("閉じる", 360, 1100)]
        if self.stage == "confirm":
            boxes = [_box("APドリンクを消費して、APを回復しますか？", 360, 500)]
            if self.inject_jewel:
                boxes.append(_box("ジュエルを消費します", 360, 650))
            shown = self.override_count if self.override_count is not None else self.count
            if not self.hide_count:
                if self.merged_count_box:
                    boxes.append(_box(f"使用数 0→{shown}", 300, 900))
                else:
                    boxes.extend([_box("使用数", 160, 900), _box("0 →", 300, 900), _box(str(shown), 450, 900)])
            after_ap = self.before_ap + shown * ap_refill.AP_PER_DRINK
            boxes.extend(
                [
                    _box("AP", 160, 950),
                    _box(f"{self.before_ap} → {after_ap}", 360, 950),
                    _box("キャンセル", 200, 1080),
                    _box("回復する", 500, 1080),
                ]
            )
            return boxes
        if self.stage == "after_confirm":
            self._after_polls += 1
            if self.post_confirm_always_empty or self._after_polls <= self.post_confirm_empty_frames:
                return []
            if self.post_confirm_stays_confirm:
                return [
                    _box("APドリンクを消費して、APを回復しますか？", 360, 500),
                    _box("使用数", 160, 900),
                    _box(str(self.count), 450, 900),
                    _box("回復する", 500, 1080),
                ]
            if self.post_confirm_mode == "stacked_bg_only":
                # 复现堆叠弹窗：前层确认框仍在，OCR 漏读确认文案，只读出后层 AP回復 / APドリンク / 閉じる
                return [_box("AP回復", 160, 200), _box("APドリンク", 200, 600), _box("閉じる", 360, 1100)]
            if self.post_confirm_mode == "fuzzy_page_only":
                return [_box("開始確認", 80, 50), _box("本戦", 360, 1100)]
            if self.post_confirm_mode == "stale_ap":
                return [
                    _box(f"{self.before_ap}/100", 360, 80),
                    _box("開始確認", 80, 50),
                    _box("本戦", 360, 1100),
                ]
            if self.post_confirm_mode == "delayed_toast":
                if self._after_polls == 1:
                    return [_box("AP回復", 160, 200), _box("APドリンク", 200, 600), _box("閉じる", 360, 1100)]
                return [
                    _box("51/100", 360, 80),
                    _box("開始確認", 80, 50),
                    _box("持ち物を使用しました", 360, 620),
                ]
            if self.post_confirm_mode == "toast":
                after_ap = self.before_ap + self.count * ap_refill.AP_PER_DRINK
                return [
                    _box(f"{after_ap}/100", 360, 80),
                    _box("開始確認", 80, 50),
                    _box("持ち物を使用しました", 360, 620),
                    _box("H.I.F本戦へ", 360, 1100),
                    _box(f"{after_ap}→{after_ap - 20}", 360, 1140),
                ]
            after_ap = self.before_ap + self.count * ap_refill.AP_PER_DRINK
            return [
                _box(f"{after_ap}/100", 360, 80),
                _box("AP回復", 160, 200),
                _box("APドリンク", 200, 600),
                _box("閉じる", 360, 1100),
            ]
        return []

    def click(self, x: int, y: int):
        self.clicks.append((x, y))
        if self.stage == "shortfall" and y == 900:
            self.stage = "list"
        elif self.stage == "list" and x == 550 and y == 938:
            self.stage = "confirm"
        elif self.stage == "confirm":
            if (x, y) == ap_refill.PLUS_TAP:
                if self.count < self.max_stock:
                    self.count += 1
            elif y >= 1000 and x >= 360:  # 回復する
                self.submit_clicks += 1
                if self.raise_on_submit is not None:
                    raise self.raise_on_submit
                if not self.confirm_never_closes:
                    self.stage = "after_confirm"
            elif y >= 1000 and x < 360:  # キャンセル
                self.cancel_clicks += 1
                self.stage = "after_confirm"
        elif self.stage == "after_confirm" and y == 1100:
            self.close_clicks += 1
            self.stage = "done"


def test_refill_normal_shortfall_1_drink():
    ui = _FakeRefillUI(gap=10, merged_count_box=True)
    _, clock, sleep = _clock()
    r = ap_refill.refill(ui.shoot, ui.click, ui.ocr, extra_ap=0, sleep=sleep, clock=clock, log=ui.logs.append)
    assert r == {"ok": True, "drinks": 1, "shortfall": 10, "error": None}
    assert ui.submit_clicks == 1 and ui.cancel_clicks == 0 and ui.stage == "done"


def test_refill_qualify_reserves_extra_ap_2_drinks():
    ui = _FakeRefillUI(gap=5)
    _, clock, sleep = _clock()
    r = ap_refill.refill(ui.shoot, ui.click, ui.ocr, extra_ap=20, sleep=sleep, clock=clock, log=ui.logs.append)
    assert r == {"ok": True, "drinks": 2, "shortfall": 5, "error": None}
    assert ui.submit_clicks == 1 and ui.cancel_clicks == 0 and ui.stage == "done"


def test_refill_cancels_when_use_count_unreadable():
    ui = _FakeRefillUI(gap=5, hide_count=True)
    _, clock, sleep = _clock()
    r = ap_refill.refill(ui.shoot, ui.click, ui.ocr, extra_ap=20, sleep=sleep, clock=clock, log=ui.logs.append)
    assert not r["ok"] and r["drinks"] == 0 and "使用数" in (r["error"] or "")
    assert ui.submit_clicks == 0 and ui.cancel_clicks == 1


def test_refill_cancels_when_count_mismatches_or_stock_limited():
    # 库存只有 1 瓶，需要 2 瓶
    ui_stock = _FakeRefillUI(gap=5, max_stock=1)
    _, clock, sleep = _clock()
    r1 = ap_refill.refill(
        ui_stock.shoot, ui_stock.click, ui_stock.ocr, extra_ap=20, sleep=sleep, clock=clock, log=ui_stock.logs.append
    )
    assert not r1["ok"] and r1["drinks"] == 0 and "不符" in (r1["error"] or "")
    assert ui_stock.submit_clicks == 0 and ui_stock.cancel_clicks == 1

    # 读到 3 瓶但预期 2 瓶
    ui_over = _FakeRefillUI(gap=5, override_count=3)
    _, clock, sleep = _clock()
    r2 = ap_refill.refill(
        ui_over.shoot, ui_over.click, ui_over.ocr, extra_ap=20, sleep=sleep, clock=clock, log=ui_over.logs.append
    )
    assert not r2["ok"] and r2["drinks"] == 0 and ui_over.submit_clicks == 0 and ui_over.cancel_clicks == 1


def test_refill_cancels_on_jewel_in_confirm():
    ui = _FakeRefillUI(gap=5, inject_jewel=True)
    _, clock, sleep = _clock()
    r = ap_refill.refill(ui.shoot, ui.click, ui.ocr, extra_ap=20, sleep=sleep, clock=clock, log=ui.logs.append)
    assert not r["ok"] and r["drinks"] == 0 and "ジュエル" in (r["error"] or "")
    assert ui.submit_clicks == 0 and ui.cancel_clicks == 1


def test_refill_stops_without_resubmit_if_confirm_does_not_close():
    ui = _FakeRefillUI(gap=5, confirm_never_closes=True)
    _, clock, sleep = _clock()
    r = ap_refill.refill(ui.shoot, ui.click, ui.ocr, extra_ap=20, sleep=sleep, clock=clock, log=ui.logs.append)
    assert not r["ok"] and r["drinks"] == 0 and "禁止重复提交" in (r["error"] or "")
    assert ui.submit_clicks == 1


def test_refill_propagates_input_guard_error_without_retry():
    class _Frozen(RuntimeError):
        pass

    ui = _FakeRefillUI(gap=5, raise_on_submit=_Frozen("unknown input outcome"))
    _, clock, sleep = _clock()
    with pytest.raises(_Frozen, match="unknown input outcome"):
        ap_refill.refill(ui.shoot, ui.click, ui.ocr, extra_ap=0, sleep=sleep, clock=clock, log=ui.logs.append)
    assert ui.submit_clicks == 1


def test_refill_empty_ocr_then_positive_evidence_succeeds():
    ui = _FakeRefillUI(gap=15, post_confirm_empty_frames=1, post_confirm_mode="toast")
    _, clock, sleep = _clock()
    r = ap_refill.refill(ui.shoot, ui.click, ui.ocr, extra_ap=0, sleep=sleep, clock=clock, log=ui.logs.append)
    assert r == {"ok": True, "drinks": 1, "shortfall": 15, "error": None}
    assert ui.submit_clicks == 1 and ui.cancel_clicks == 0


def test_refill_empty_ocr_then_still_on_confirm_does_not_report_ok():
    ui = _FakeRefillUI(gap=15, post_confirm_empty_frames=1, post_confirm_stays_confirm=True)
    _, clock, sleep = _clock()
    r = ap_refill.refill(ui.shoot, ui.click, ui.ocr, extra_ap=0, sleep=sleep, clock=clock, log=ui.logs.append)
    assert not r["ok"] and r["drinks"] == 0 and "禁止重复提交" in (r["error"] or "")
    assert ui.submit_clicks == 1 and ui.cancel_clicks == 0


def test_refill_continuous_empty_ocr_stops_safely():
    ui = _FakeRefillUI(gap=15, post_confirm_always_empty=True)
    _, clock, sleep = _clock()
    r = ap_refill.refill(ui.shoot, ui.click, ui.ocr, extra_ap=0, sleep=sleep, clock=clock, log=ui.logs.append)
    assert not r["ok"] and r["drinks"] == 0 and "禁止重复提交" in (r["error"] or "")
    assert ui.submit_clicks == 1 and ui.cancel_clicks == 0


def test_refill_waits_for_ap_list_slide_in_before_clicking_use():
    ui = _FakeRefillUI(gap=9, list_slide_in=True, post_confirm_mode="toast")
    _, clock, sleep = _clock()
    r = ap_refill.refill(ui.shoot, ui.click, ui.ocr, extra_ap=20, sleep=sleep, clock=clock, log=ui.logs.append)
    assert r == {"ok": True, "drinks": 2, "shortfall": 9, "error": None}
    assert (550, 1210) not in ui.clicks
    assert (550, 938) in ui.clicks
    assert ui.submit_clicks == 1 and ui.cancel_clicks == 0


def test_refill_rejects_stacked_background_ap_list_without_closing():
    ui = _FakeRefillUI(gap=9, post_confirm_mode="stacked_bg_only")
    _, clock, sleep = _clock()
    r = ap_refill.refill(ui.shoot, ui.click, ui.ocr, extra_ap=20, sleep=sleep, clock=clock, log=ui.logs.append)
    assert not r["ok"] and r["drinks"] == 0 and "禁止重复提交" in (r["error"] or "")
    assert ui.submit_clicks == 1 and ui.close_clicks == 0


def test_refill_rejects_fuzzy_page_and_stale_ap():
    for mode in ("fuzzy_page_only", "stale_ap"):
        ui = _FakeRefillUI(gap=9, post_confirm_mode=mode)
        _, clock, sleep = _clock()
        r = ap_refill.refill(ui.shoot, ui.click, ui.ocr, extra_ap=20, sleep=sleep, clock=clock, log=ui.logs.append)
        assert not r["ok"] and r["drinks"] == 0 and ui.submit_clicks == 1


def test_refill_delayed_toast_after_background_text_succeeds():
    ui = _FakeRefillUI(gap=9, post_confirm_mode="delayed_toast")
    _, clock, sleep = _clock()
    r = ap_refill.refill(ui.shoot, ui.click, ui.ocr, extra_ap=20, sleep=sleep, clock=clock, log=ui.logs.append)
    assert r == {"ok": True, "drinks": 2, "shortfall": 9, "error": None}
    assert ui.submit_clicks == 1 and ui.cancel_clicks == 0


def test_refill_reconciled_ap_succeeds_without_toast():
    ui = _FakeRefillUI(gap=9, post_confirm_mode="reconciled")
    _, clock, sleep = _clock()
    r = ap_refill.refill(ui.shoot, ui.click, ui.ocr, extra_ap=20, sleep=sleep, clock=clock, log=ui.logs.append)
    assert r == {"ok": True, "drinks": 2, "shortfall": 9, "error": None}
    assert ui.submit_clicks == 1 and ui.close_clicks == 1 and ui.stage == "done"
