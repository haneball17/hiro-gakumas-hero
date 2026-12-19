"""Phase 2 Batch 3：runtime/ 主循环状态恢复、暂停/停止检查点、过期帧重截与安全开局行为测试。"""

from __future__ import annotations

import threading
from types import SimpleNamespace

from hiro.loop.comm_error import CommErrorToTitle
from hiro.loop.date_change import DateChanged
from hiro.loop.errors import ResumeBlocked
from hiro.runtime import DONE, UNKNOWN, DangerBlocked, Frame, Runtime, guard, nav, opening
from hiro.vision.ocr import Box, Text
from hiro.vision.ui_templates import Match

import numpy as np
import pytest

pytestmark = [pytest.mark.synthetic, pytest.mark.play_free]


def _text(label: str, x: int, y: int) -> Text:
    return Text(label, Box(x - 30, y - 12, x + 30, y + 12))


def _frame(
    texts: list[Text] | None = None, *, dialog: dict | None = None, seen: dict | None = None, fill: int = 0
) -> Frame:
    f = Frame(np.full((1280, 720, 3), fill, np.uint8), 0.0)
    f.__dict__.update(texts=list(texts or []), has_dialog=dialog is not None, dialog=dialog)
    f.seen = seen or {}
    return f


class _FakeDev:
    name = "fake"

    def __init__(self) -> None:
        self.taps: list[tuple[int, int]] = []

    def screenshot(self) -> np.ndarray:
        return np.zeros((1280, 720, 3), np.uint8)

    def tap(self, x: int, y: int) -> None:
        self.taps.append((x, y))


def _rt(frames: list[Frame], *, classify=lambda _img: UNKNOWN):
    now = {"t": 0.0}
    dev = _FakeDev()
    rt = Runtime(dev, classify, clock=lambda: now["t"], sleep=lambda s: now.__setitem__("t", now["t"] + s))
    q = list(frames)

    def shot() -> Frame:
        f = q.pop(0) if len(q) > 1 else q[0]
        f.t = now["t"]
        rt.screen.frame = f
        return f

    rt.screen.shot = shot
    return rt, dev, now


def test_runtime_recovers_comm_error_and_propagates_to_title_and_date_change(monkeypatch: pytest.MonkeyPatch) -> None:
    """通信错误可重试时点リトライ，强制回标题抛 CommErrorToTitle，日期切换抛 DateChanged。"""
    retry_f = _frame(
        [_text("通信エラー", 150, 975), _text("タイトルへ", 240, 1160), _text("リトライ", 490, 1160)],
        dialog={"kind": "comm_error", "title": "通信エラー", "danger": False, "y": 900},
    )
    rt, dev, _ = _rt([retry_f, retry_f])
    monkeypatch.setattr(guard, "screen_texts", lambda img, roi: retry_f.texts)
    _, note = rt.tick()
    assert note == "通信エラー：retry"
    assert dev.taps == [(490, 1160)]

    close_f = _frame(
        [_text("通信エラー", 150, 975), _text("タイトルへ", 240, 1160), _text("閉じる", 360, 1160)],
        dialog={"kind": "comm_error", "title": "通信エラー", "danger": False, "y": 900},
    )
    rt2, dev2, _ = _rt([close_f, close_f])
    monkeypatch.setattr(guard, "screen_texts", lambda img, roi: close_f.texts)
    with pytest.raises(CommErrorToTitle):
        rt2.tick()
    assert dev2.taps == [(360, 1160)]

    rt3, _, _ = _rt([_frame([])])
    rt3.handlers["PAGE"] = lambda *_a: (_ for _ in ()).throw(DateChanged("date"))
    rt3.classify = lambda _img: SimpleNamespace(name="PAGE", area="produce", fields={})  # type: ignore[assignment]
    with pytest.raises(DateChanged):
        rt3.step()


def test_runtime_pause_resume_and_stop_checkpoints() -> None:
    """flow 暂停检查点阻塞直到恢复；stop 信号在检查点立刻抛出 ResumeBlocked。"""
    rt, _, _ = _rt([_frame([])])
    rt.flow.request_pause()
    done = threading.Event()

    def worker() -> None:
        rt.checkpoint()
        done.set()

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    assert not done.wait(0.05)
    rt.flow.request_resume()
    assert done.wait(1.0)

    from hiro.runtime.loop import stop

    rt.handlers["STOP_PAGE"] = lambda *_a: stop("用户停止")
    rt.classify = lambda _img: SimpleNamespace(name="STOP_PAGE", area="produce", fields={})  # type: ignore[assignment]
    with pytest.raises(ResumeBlocked, match="用户停止"):
        rt.run(lambda: False)


def test_guard_rechecks_stale_frame_after_fresh_ttl(monkeypatch: pytest.MonkeyPatch) -> None:
    """帧超过 FRESH_S (0.5s) 后再次点击必须重截，拦截期间弹出的危险框。"""
    safe = _frame([_text("決定", 500, 1160)])
    retire = _frame(
        [_text("リタイア", 500, 1160), _text("キャンセル", 200, 1160)],
        dialog={"kind": "retire", "title": "プロデュース・リタイア確認", "danger": True, "y": 600},
    )
    rt, dev, now = _rt([safe, retire])
    monkeypatch.setattr(
        guard,
        "word_at",
        lambda fr, x, y: next(
            (t.text for t in fr.texts if t.rect.x1 - 6 <= x <= t.rect.x2 + 6 and t.rect.y1 - 6 <= y <= t.rect.y2 + 6),
            None,
        ),
    )
    rt.screen.shot()
    now["t"] = 1.0  # > FRESH_S (0.5s)
    with pytest.raises(DangerBlocked):
        rt.device.tap(500, 1160)
    assert dev.taps == []
    rt.device.tap(200, 1160)
    assert dev.taps == [(200, 1160)]


def test_opening_other_device_discard_cancels_and_stops(monkeypatch: pytest.MonkeyPatch) -> None:
    """开局遇到别设备进行中的破弃框只点キャンセル并停机。"""
    home = _frame([], seen={"Daily.ButtonHomeCurrent": (359, 1155)})
    discard = _frame(
        [_text("キャンセル", 220, 1160), _text("開始する", 500, 1160)],
        seen={"Produce.BreakProduceDialog.Title": (360, 500)},
    )
    rt, dev, _ = _rt([home, discard])
    monkeypatch.setattr(
        nav,
        "find",
        lambda f, name, **kw: (
            Match(Box(*(p := f.seen[name]), p[0] + 1, p[1] + 1), 0.9) if name in getattr(f, "seen", {}) else None
        ),
    )
    monkeypatch.setattr(guard, "word_at", lambda f, x, y: None)
    with pytest.raises(ResumeBlocked, match="破棄"):
        opening.enter_produce(rt, new=True)
    assert dev.taps[-1] == (220, 1160)
    assert (500, 1160) not in dev.taps
    assert DONE is not None
