"""LIVE 看 / 跳 / 照片谁选：HIRO_LIVE=play|watch|pick|auto（hiro.runtime.live_mode）。"""

from hiro.runtime import live_mode as lm
from hiro.runtime import photo_pick

import pytest

W, H = 1280, 720
SONG = [("Campus mode!!", (640, 200)), ("作詞 某某", (640, 400)), ("TAP TO START", (640, 650))]
PLAYING = [("", (0, 0))]
WITH_SKIP = [("SKIP", (1200, 50))]
CONFIRM = [("LIVEをスキップしますか？", (640, 300)), ("キャンセル", (500, 500)), ("スキップ", (780, 500))]


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def _env(tmp_path, live, **kw):
    return {"HIRO_LIVE": live, "HIRO_WAIT_FILE": str(tmp_path / "wait.txt"), "HIRO_NOTIFY": "0", **kw}


def _driver(env, clk, frames=(), closed=None):
    seq = iter(frames)
    shots = lambda: (W, H, next(seq, frames[-1] if frames else PLAYING))  # noqa: E731
    d = lm.LiveDriver(env=env, clock=clk)
    d.wait_kw = {
        "sleep": clk.sleep,
        "clock": clk,
        "notifier": lambda *a: None,
        "close": (lambda what, why=None: closed.append(what)) if closed is not None else (lambda *a, **k: None),
    }
    return d, shots


def test_modes_and_photo_override():
    assert lm.mode({}) == "play" and lm.mode({"HIRO_LIVE": "bad"}) == "play"
    assert [lm.photo_override({"HIRO_LIVE": m}) for m in lm.MODES] == [None, "stop", "stop", "auto"]
    assert photo_pick.mode({"HIRO_LIVE": "auto", "HIRO_PHOTO_PICK": "stop"}) == "auto"  # 全自动不等照片
    assert photo_pick.mode({"HIRO_LIVE": "pick"}) == "stop"
    assert photo_pick.mode({"HIRO_PHOTO_PICK": "stop"}) == "stop"


def test_find_skip_only_top_right_and_confirm():
    assert lm.find_skip(W, H, WITH_SKIP) == (1200, 50)
    assert lm.find_skip(W, H, [("SKIP", (100, 650))]) is None
    assert lm.find_confirm(CONFIRM) == (780, 500)
    assert lm.find_confirm([("キャンセル", (500, 500)), ("OK", (780, 500))]) is None  # 没有问句不点


def test_play_taps_start_and_never_skips(tmp_path):
    clk, taps = Clock(), []
    d, shots = _driver(_env(tmp_path, "play"), clk)
    assert d.step(W, H, SONG, lambda x, y: taps.append((x, y)), shots) == "start" and taps == [(640, 650)]
    for _ in range(10):
        clk.t += 10
        assert d.step(W, H, WITH_SKIP, lambda x, y: taps.append((x, y)), shots) is None
    assert taps == [(640, 650)]


def test_auto_skips_and_confirms(tmp_path):
    clk, taps = Clock(), []
    d, shots = _driver(_env(tmp_path, "auto"), clk)
    tap = lambda x, y: taps.append((x, y))  # noqa: E731
    assert d.step(W, H, SONG, tap, shots) == "start"
    clk.t += 2
    assert d.step(W, H, WITH_SKIP, tap, shots) == "skip"
    assert d.step(W, H, CONFIRM, tap, shots) == "confirm"
    assert taps == [(640, 650), (1200, 50), (780, 500)]


def test_pick_reveals_menu_when_skip_hidden(tmp_path):
    clk, taps = Clock(), []
    d, shots = _driver(_env(tmp_path, "pick"), clk)
    tap = lambda x, y: taps.append((x, y))  # noqa: E731
    assert d.step(W, H, PLAYING, tap, shots) is None
    clk.t += lm.REVEAL_S
    assert d.step(W, H, PLAYING, tap, shots) == "reveal" and taps == [(640, 360)]
    for _ in range(20):
        clk.t += lm.REVEAL_S
        d.step(W, H, PLAYING, tap, shots)
    assert len(taps) == lm.REVEAL_MAX  # 有上限


def test_watch_user_starts(tmp_path):
    clk, taps = Clock(), []
    d, shots = _driver(_env(tmp_path, "watch"), clk, frames=[SONG, PLAYING, PLAYING])
    assert d.step(W, H, SONG, lambda x, y: taps.append((x, y)), shots) == "watched"
    assert taps == [] and not (tmp_path / "wait.txt").exists()
    clk.t += 5
    assert d.step(W, H, WITH_SKIP, lambda x, y: taps.append((x, y)), shots) is None  # 你在看：不跳
    assert taps == []


def test_watch_delete_file_skips_this_live(tmp_path):
    clk, taps = Clock(), []
    env = _env(tmp_path, "watch")
    d, _ = _driver(env, clk)

    def shots():
        (tmp_path / "wait.txt").unlink(missing_ok=True)
        return W, H, SONG

    d.wait_kw["sleep"] = lambda s: (clk.sleep(s), (tmp_path / "wait.txt").unlink(missing_ok=True))
    assert d.step(W, H, SONG, lambda x, y: taps.append((x, y)), shots) == "start"
    assert d.step(W, H, WITH_SKIP, lambda x, y: taps.append((x, y)), shots) == "skip"
    assert taps == [(640, 650), (1200, 50)]


def test_watch_timeout_closes_game(tmp_path):
    clk, closed = Clock(), []
    d, shots = _driver(_env(tmp_path, "watch", HIRO_LIVE_TIMEOUT_S="30"), clk, frames=[SONG], closed=closed)
    with pytest.raises(lm.LiveWatchTimeout):
        d.step(W, H, SONG, lambda x, y: None, shots)
    assert closed == ["emulator"] and clk.t == pytest.approx(30)


def test_new_live_resets(tmp_path):
    clk, taps = Clock(), []
    d, shots = _driver(_env(tmp_path, "watch"), clk, frames=[PLAYING, PLAYING])
    assert d.step(W, H, SONG, lambda x, y: taps.append((x, y)), shots) == "watched"
    clk.t += 1
    assert d.step(W, H, SONG, lambda x, y: taps.append((x, y)), shots) == "start"  # 同一场：不再等第二次
    clk.t += lm.NEW_LIVE_GAP_S + 1
    assert d.step(W, H, SONG, lambda x, y: taps.append((x, y)), shots) == "watched"  # 下一场重新等


def _live_frame(icon: bool, bg=(120, 140, 160)):
    """横屏 LIVE 帧：有噪声的背景，icon=True 时右上角画跳过图标（⏭，和实机同位置 (1194, 79) 附近）。"""
    import cv2
    import numpy as np

    rng = np.random.default_rng(0)
    img = np.clip(np.full((720, 1280, 3), bg, np.int16) + rng.integers(-25, 25, (720, 1280, 3)), 0, 255).astype(
        np.uint8
    )
    if icon:
        x, y = 1183, 62
        cv2.line(img, (x + 1, y + 1), (x + 1, y + 32), (245, 245, 245), 4)
        cv2.line(img, (x + 1, y + 1), (x + 18, y + 17), (245, 245, 245), 3)
        cv2.line(img, (x + 1, y + 32), (x + 18, y + 17), (245, 245, 245), 3)
        cv2.rectangle(img, (x + 19, y), (x + 21, y + 33), (245, 245, 245), -1)
    return img


def test_find_skip_icon():
    """11-28 用户：LIVE 跳过从没生效过。实机右上角是没有字的 ⏭ 图标，原来只认「SKIP」字。"""
    p = lm.find_skip_icon(_live_frame(True))
    assert p is not None and abs(p[0] - 1194) <= 6 and abs(p[1] - 79) <= 6
    assert lm.find_skip_icon(_live_frame(False)) is None
    import numpy as np

    assert lm.find_skip_icon(np.zeros((720, 1280, 3), np.uint8)) is None  # 黑屏
    assert lm.find_skip_icon(np.zeros((1280, 720, 3), np.uint8)) is None  # 竖屏不找
    import cv2

    big = cv2.resize(_live_frame(True), (1920, 1080))
    q = lm.find_skip_icon(big)
    assert q is not None and abs(q[0] - 1791) <= 9 and abs(q[1] - 118) <= 9  # 原生分辨率按比例


def test_auto_taps_skip_icon(tmp_path):
    clk = Clock()
    d, shots = _driver(_env(tmp_path, "auto"), clk)
    taps = []
    assert d.step(W, H, PLAYING, lambda x, y: taps.append((x, y)), shots, img=_live_frame(True)) == "skip"
    assert len(taps) == 1 and taps[0][0] > 1150 and taps[0][1] < 120
    assert d.step(W, H, CONFIRM, lambda x, y: taps.append((x, y)), shots) == "confirm" and taps[-1] == (780, 500)


LIVE_END = [("0/50", (1140, 250)), ("ライブ終了確認", (450, 378)), ("Pライブを終了しますか?", (475, 459)), ("撮影可能枚数が残っています", (490, 494)),
            ("キャンセル", (520, 599)), ("終了する", (801, 599))]  # fmt: skip


def test_live_end_confirm_dialog():
    """11-28 实机：点了跳过图标后是「ライブ終了確認：Pライブを終了しますか? 撮影可能枚数が残っています」，按钮「終了する」（没有「スキップ」字）。"""
    assert lm.find_confirm(LIVE_END) == (801, 599)
    assert lm.find_confirm([("キャンセル", (520, 599)), ("終了する", (801, 599))]) is None  # 没有问句不点


def test_skip_icon_not_retapped_while_dialog_comes_up(tmp_path):
    clk = Clock()
    d, shots = _driver(_env(tmp_path, "auto"), clk)
    taps = []
    frame = _live_frame(True)
    assert d.step(W, H, PLAYING, lambda x, y: taps.append((x, y)), shots, img=frame) == "skip"
    clk.t += 0.4
    assert d.step(W, H, PLAYING, lambda x, y: taps.append((x, y)), shots, img=frame) is None  # 刚点过：等确认框
    assert len(taps) == 1
    assert d.step(W, H, LIVE_END, lambda x, y: taps.append((x, y)), shots, img=frame) == "confirm" and taps[-1] == (
        801,
        599,
    )


def test_watch_live_without_start_page_notifies_once(tmp_path):
    """12-17 H.I.F 选拔突破后的 LIVE：已读剧情一跳过就直接横屏开播，没有「TAP TO START」曲目页。
    原来 watch 只在曲目页停，整场 LIVE 不知会，到选照片才通知。现在播了 NO_START_PAGE_S 秒还没曲目页就发一次通知，照样不点。"""
    clk, taps, notes = Clock(), [], []
    d, shots = _driver(_env(tmp_path, "watch"), clk)
    d.wait_kw["notifier"] = lambda t, b: notes.append(t)
    tap = lambda x, y: taps.append((x, y))  # noqa: E731
    assert d.step(W, H, PLAYING, tap, shots) is None and notes == []  # 刚开播：可能曲目页还没出来
    clk.t += lm.NO_START_PAGE_S
    assert d.step(W, H, PLAYING, tap, shots) == "noted" and len(notes) == 1
    clk.t += 5
    assert d.step(W, H, WITH_SKIP, tap, shots) is None and len(notes) == 1 and taps == []  # 不再通知、不跳


def test_play_mode_live_without_start_page_does_not_notify(tmp_path):
    clk, notes = Clock(), []
    d, shots = _driver(_env(tmp_path, "play"), clk)
    d.wait_kw["notifier"] = lambda t, b: notes.append(t)
    d.step(W, H, PLAYING, lambda x, y: None, shots)
    clk.t += lm.NO_START_PAGE_S + 1
    assert d.step(W, H, PLAYING, lambda x, y: None, shots) is None and notes == []


def test_exam_does_not_tap_landscape_start_prompt_in_watch_mode(monkeypatch):
    """考试执行层的「横画面で開始 / TAP TO START」提示：watch 时不替人点，交给 live_mode.watch_wait 等人。"""
    from types import SimpleNamespace as NS

    from hiro.exec import exam

    monkeypatch.setenv("HIRO_LIVE", "watch")
    clk = Clock()
    monkeypatch.setattr(lm, "_driver", [lm.LiveDriver(clock=clk)])  # 不动全局那个（测试间顺序依赖）
    waited, clicks = [], []
    monkeypatch.setattr(lm, "watch_wait", lambda **kw: waited.append(1) or "user")
    monkeypatch.setattr(exam, "device", NS(screenshot=lambda: None, click=lambda x, y: clicks.append((x, y))))
    monkeypatch.setattr(exam, "sleep", lambda s: None)
    box = lambda t, x, y: NS(text=t, rect=NS(center=NS(x=x, y=y)))  # noqa: E731
    boxes = [box("横画面で開始します", 360, 500), box("TAP TO START", 360, 900)]
    monkeypatch.setattr(exam, "screen_texts", lambda img: boxes)
    assert exam._confirm_dialog(boxes, [b.text for b in boxes]) is True
    assert waited == [1] and clicks == []
    clk.t += 2  # 提示框闪了一下又读到：同一场不再等人 / 通知
    assert exam._confirm_dialog(boxes, [b.text for b in boxes]) is True and waited == [1]
    monkeypatch.setenv("HIRO_LIVE", "play")
    assert exam._confirm_dialog(boxes, [b.text for b in boxes]) is True and clicks == [(360, 900)]


def test_exam_watch_prompt_new_live_drops_previous_skip(monkeypatch):
    """上一场 LIVE 删等人文件（这场不看）留下 skip_this：下一场在考试层的提示上你说要看，这场不能照上一场跳过。
    删等人文件那场：skip_this 要配上 last，之后 30 秒内的横屏帧照样跳过。"""
    from types import SimpleNamespace as NS

    from hiro.exec import exam

    monkeypatch.setenv("HIRO_LIVE", "watch")
    clk = Clock()
    d = lm.LiveDriver(clock=clk)
    monkeypatch.setattr(lm, "_driver", [d])
    answer = ["file"]
    monkeypatch.setattr(lm, "watch_wait", lambda **kw: answer[0])
    monkeypatch.setattr(exam, "device", NS(screenshot=lambda: None, click=lambda x, y: None))
    monkeypatch.setattr(exam, "sleep", lambda s: None)
    assert exam._watch_live() is False and d.skip_this and d.last == clk.t
    clk.t += 1
    taps = []
    d.step(W, H, WITH_SKIP, lambda x, y: taps.append((x, y)), lambda: (W, H, WITH_SKIP))
    assert taps  # 这场不看：跳
    clk.t += 5
    answer[0] = "user"
    d.watched = False
    assert exam._watch_live() is True and not d.skip_this and d.watched


def test_live_start_noted_is_not_a_tap(monkeypatch):
    """scenes.live_start：没曲目页时发了通知（noted）不算点了（不当作画面动过去）。"""
    from types import SimpleNamespace as NS

    from hiro.runtime import scenes

    import numpy as np

    monkeypatch.setattr(lm, "_driver", [NS(step=lambda *a, **k: "noted")])
    monkeypatch.setattr(scenes, "_fullscreen_dy", lambda rt: 0)
    frame = NS(img=np.zeros((720, 1280, 3), np.uint8), texts=[])
    assert scenes.live_start(NS(), frame) is False
    monkeypatch.setattr(lm, "_driver", [NS(step=lambda *a, **k: "start")])
    assert scenes.live_start(NS(), frame) is True
