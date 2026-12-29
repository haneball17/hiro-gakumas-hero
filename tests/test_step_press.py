"""关键点击 hiro.exec.step.press（issue #453，设计稿 docs/ryugi/specs/2026-12-07-key-step-retry-design.md）：
等稳再点、点前存帧、等预期结果、没确认到按 kind 重试；失败或重试过的点击前后帧一律存。假设备、假时钟。"""

from hiro import shots
from hiro.exec import step

import numpy as np
import pytest

pytestmark = pytest.mark.synthetic  # 只用自己画的纯色图；源码里的 .jpg 是存帧的文件名

TARGET = (115, 95)


def _img(v: int) -> np.ndarray:
    return np.full((1280, 720, 3), v, np.uint8)


BASE = _img(100)
OPENED = BASE.copy()
OPENED[300:1100, 40:680] = 255  # 盖上来的面板（不盖住点击位置）
ELSEWHERE = _img(30)  # 整屏换成别的画面
MOVED = BASE.copy()
MOVED[400:1200] = 200  # 点击位置那块没变、画面其余部分变了（advance：可能已经推进了一步）


def panel(img) -> bool:
    return int(img[700, 360, 0]) == 255


class Dev:
    """swallow：前几下点击被吞；after：点击（没被吞）后的画面；late：点击后过这么多秒才生效；anim：开头几帧在点击位置闪。"""

    def __init__(self, *, swallow=0, after=OPENED, late=None, anim=0, anim_forever=False):
        self.screen, self.swallow, self.after, self.late = BASE, swallow, after, late
        self.anim, self.anim_forever = anim, anim_forever
        self.t, self.taps, self.tap_times, self.sleeps, self.shots = 0.0, [], [], [], 0
        self.flip_at = None

    def shoot(self):
        self.shots += 1
        if self.flip_at is not None and self.t >= self.flip_at:
            self.screen, self.flip_at = self.after, None
        if self.anim_forever or self.shots <= self.anim:
            img = self.screen.copy()
            img[60:130, 45:185] = 0 if self.shots % 2 else 255
            return img
        return self.screen

    def click(self, x, y):
        self.taps.append((x, y))
        self.tap_times.append(self.t)
        if self.swallow > 0:
            self.swallow -= 1
        elif self.late is not None:
            self.flip_at = self.t + self.late
        else:
            self.screen = self.after

    def clock(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s

    def press(self, kind="open", **kw):
        kw.setdefault("timeout", 2.0)
        return step.press("probe", TARGET, expect=panel, kind=kind, shoot=self.shoot, click=self.click, clock=self.clock,
                          sleep=self.sleep, **kw)  # fmt: skip


@pytest.fixture(autouse=True)
def _calib(tmp_path, monkeypatch):
    monkeypatch.setattr(step, "_kept", {})
    monkeypatch.setenv("HIRO_CALIB_DIR", str(tmp_path))
    monkeypatch.setenv("HIRO_SAVE_SHOTS", "off")
    monkeypatch.delenv("HIRO_SHOTS_KEEP_ERROR", raising=False)
    return tmp_path


def _saved(root) -> list[str]:
    return sorted(p.name for p in root.rglob("*.jpg"))


def test_once_ok_no_frames_when_shots_off(_calib):
    d = Dev()
    r = d.press()
    assert r.ok and r.reason == "confirmed" and d.taps == [TARGET] and r.retries == 0
    assert r.frames == [] and _saved(_calib) == []


def test_once_ok_saves_frames_when_shots_all(_calib, monkeypatch):
    monkeypatch.setenv("HIRO_SAVE_SHOTS", "all")
    r = Dev().press()
    assert r.ok and len(r.frames) == 2 and len(_saved(_calib)) == 2  # 点前、点后各一张


def test_swallowed_click_retaps_and_keeps_frames_even_when_off(_calib):
    d = Dev(swallow=1)
    r = d.press()
    assert r.ok and r.reason == "confirmed" and d.taps == [TARGET, TARGET] and r.retries == 1
    names = _saved(_calib)
    assert len(names) == 4 and any("before" in n for n in names) and any("after" in n for n in names)


def test_already_took_effect_before_retry_does_not_retap():
    d = Dev(late=2.5)  # 等确认的 2 秒里没出来，补点前（等过间隔）出来了
    r = d.press()
    assert r.ok and r.reason == "late" and d.taps == [TARGET]


def test_target_gone_does_not_retap():
    d = Dev(after=ELSEWHERE)
    r = d.press()
    assert not r.ok and r.reason == "gone" and d.taps == [TARGET]


def test_commit_never_retaps(_calib):
    d = Dev(swallow=99)
    r = d.press(kind="commit")
    assert not r.ok and r.reason == "unconfirmed" and d.taps == [TARGET]
    assert len(_saved(_calib)) == 2  # 没确认到：前后帧照存


def test_advance_does_not_retap_when_screen_moved_but_open_does():
    a = Dev(after=MOVED)
    ra = a.press(kind="advance")
    assert not ra.ok and ra.reason == "gone" and a.taps == [TARGET]
    o = Dev(after=MOVED)
    ro = o.press(kind="open")
    assert not ro.ok and ro.reason == "unconfirmed" and o.taps == [TARGET] * 3


def test_retries_back_off_increasingly():
    d = Dev(swallow=99)
    r = d.press(retries=2)
    assert not r.ok and r.reason == "unconfirmed" and d.taps == [TARGET] * 3
    backs = [s for s in d.sleeps if s in step.BACKOFF]
    assert backs == list(step.BACKOFF[:2])
    assert d.tap_times[2] - d.tap_times[1] > d.tap_times[1] - d.tap_times[0]


def test_waits_for_stable_before_click():
    d = Dev(anim=6)
    r = d.press()
    assert r.ok and r.attempts[0]["settled"] is True
    assert d.shots > 6 and d.tap_times[0] > 0  # 闪完才点


def test_settle_timeout_still_clicks():
    d = Dev(anim_forever=True)
    r = d.press(retries=0)
    assert d.taps == [TARGET] and r.attempts[0]["settled"] is False
    assert r.attempts[0]["settle_s"] >= step.SETTLE_MAX


def test_unknown_kind_rejected():
    with pytest.raises(ValueError):
        Dev().press(kind="maybe")


def test_logs_one_event_per_press():
    events = []

    def log(kind, *, image=None, **data):  # 同 hiro.recorder.Recorder.log 的签名
        events.append((kind, data))
        return len(events)

    d = Dev(swallow=1)
    r = d.press(log=log)
    assert r.ok
    assert len(events) == 1
    kind, data = events[0]
    assert kind == "step_press" and data["name"] == "probe" and data["step_kind"] == "open"
    assert data["ok"] is True and data["reason"] == "confirmed" and data["taps"] == [list(TARGET)] * 2
    assert len(data["attempts"]) == 2 and len(data["frames"]) == 4


def test_keep_error_off_respected(_calib, monkeypatch):
    monkeypatch.setenv("HIRO_SHOTS_KEEP_ERROR", "0")
    r = Dev(swallow=99).press()
    assert not r.ok and r.frames == [] and _saved(_calib) == []


def test_kept_frames_capped_per_run(_calib):
    """#460（matto 12-08）：失败 / 补点过的点击前后帧每局最多留 KEEP_PAIRS 对，超出的不再存（trace 事件照写）。"""
    got = []
    for _ in range(4):
        r = Dev(swallow=99).press(retries=2)  # 每次点 3 下没开：3 对
        got.append(len(r.frames) // 2)
    assert got == [3, 3, 3, step.KEEP_PAIRS - 9]
    assert len(_saved(_calib)) == 2 * step.KEEP_PAIRS
    assert all(shots.PRESS_MARK in p.parent.name for p in _calib.rglob("*.jpg"))


def test_once_ok_frames_not_counted_against_cap(_calib, monkeypatch):
    """一次就成的按截图设置存（设成保存时），不占出错现场的名额。"""
    monkeypatch.setenv("HIRO_SAVE_SHOTS", "all")
    for _ in range(6):
        assert Dev().press().ok
    r = Dev(swallow=99).press(retries=2)
    assert len(r.frames) == 6


def test_cap_only_when_shots_off(_calib, monkeypatch):
    """截图设成保存（all / 7d）时本来就都留：失败点击的前后帧不设上限。"""
    monkeypatch.setenv("HIRO_SAVE_SHOTS", "7d")
    got = [len(Dev(swallow=99).press(retries=2).frames) // 2 for _ in range(4)]
    assert got == [3, 3, 3, 3]
