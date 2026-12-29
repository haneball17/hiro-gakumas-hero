"""N191：DMM 截图的 WGC 后端（HIRO_DMM_CAPTURE=wgc，缺省关）。WGC 本身只能在 Windows 实机上测；这里测客户区裁剪和开关。"""

from typing import ClassVar

from hiro.devices.wgc_capture import client_crop

import numpy as np
import pytest

pytestmark = pytest.mark.synthetic


def test_client_crop_cuts_title_bar_and_borders():
    # 可见边框 (100, 50)–(657, 1050)：557x1000；客户区左上角 (108, 81)，541x961（标题栏 31、左右边 8）
    frame = np.zeros((1000, 557, 4), np.uint8)
    sl = client_crop(frame.shape, (100, 50, 657, 1050), (108, 81), (541, 961))
    assert sl == (slice(31, 992), slice(8, 549))
    assert frame[sl].shape[:2] == (961, 541)


def test_client_crop_rejects_size_mismatch_and_out_of_bounds():
    frame = np.zeros((1000, 557, 4), np.uint8)
    assert client_crop(frame.shape, (100, 50, 700, 1050), (108, 81), (541, 961)) is None  # 窗口正在变大小
    assert client_crop(frame.shape, (100, 50, 657, 1050), (90, 81), (541, 961)) is None  # 客户区在边框外
    assert client_crop(frame.shape, (100, 50, 657, 1050), (108, 81), (600, 961)) is None


def test_wgc_is_an_accepted_capture_method(monkeypatch):
    from hiro.devices import wgc_capture
    from hiro.devices.dmm_win32 import DmmWin32Device

    monkeypatch.setattr(wgc_capture, "available", lambda: True)
    monkeypatch.setenv("HIRO_DMM_CAPTURE", "wgc")
    assert DmmWin32Device(api=object()).capture == "wgc"
    monkeypatch.delenv("HIRO_DMM_CAPTURE")
    assert DmmWin32Device(api=object()).capture == "printwindow"  # 缺省仍是 PrintWindow


def test_wgc_without_package_falls_back_to_printwindow(monkeypatch, caplog):
    """开关开了但 windows-capture 没装上（setup 自检没过已卸掉）：退回 PrintWindow、日志写明，不报错停机。"""
    from hiro.devices import wgc_capture
    from hiro.devices.dmm_win32 import DmmWin32Device

    monkeypatch.setattr(wgc_capture, "available", lambda: False)
    monkeypatch.setenv("HIRO_DMM_CAPTURE", "wgc")
    with caplog.at_level("WARNING"):
        dev = DmmWin32Device(api=object())
    assert dev.capture == "printwindow" and "PrintWindow" in caplog.text


def test_opencv_conflict_detects_both_builds(monkeypatch):
    from importlib import metadata

    from hiro.devices import wgc_capture

    class D:
        def __init__(self, name):
            self.metadata = {"Name": name}

    monkeypatch.setattr(metadata, "distributions", lambda: [D("numpy"), D("opencv-python-headless")])
    assert wgc_capture.opencv_conflict() is False
    monkeypatch.setattr(metadata, "distributions", lambda: [D("opencv_python"), D("opencv-python-headless")])
    assert wgc_capture.opencv_conflict() is True


def test_pyproject_has_no_wgc_extra():
    """windows-capture 故意不进可选组（会拉完整版 opencv-python）。"""
    from pathlib import Path

    text = (Path(__file__).parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    code = [
        ln for ln in text.splitlines() if not ln.lstrip().startswith("#")
    ]  # Python 3.10 没有 tomllib：去掉注释行再查
    assert not any("windows-capture" in ln for ln in code)
    assert not any(ln.strip().startswith("wgc =") for ln in code)


def test_session_without_package_explains_how_to_install(monkeypatch):
    import builtins

    from hiro.devices import wgc_capture

    real = builtins.__import__

    def no_wgc(name, *a, **k):
        if name == "windows_capture":
            raise ImportError("no module")
        return real(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", no_wgc)
    with pytest.raises(RuntimeError, match=r"重跑 setup\.ps1"):
        wgc_capture.WgcSession(1)


class _FakeWin32:
    """边框 (0,0)–(w,h)，客户区去掉标题栏 30、左右边 8。"""

    def __init__(self, w, h):
        self.w, self.h = w, h

    def frame_bounds(self, hwnd):
        return (0, 0, self.w, self.h)

    def client_origin(self, hwnd):
        return (8, 30)

    def client_size(self, hwnd):
        return (self.w - 16, self.h - 38)


class _FakeSession:
    """latest() 依次给 frames 里的帧（用完重复最后一帧）。"""

    made: ClassVar[list] = []

    def __init__(self, hwnd, frames):
        self.hwnd, self.closed, self.frames = hwnd, False, list(frames)
        _FakeSession.made.append(self)

    def latest(self, timeout=0):
        return self.frames.pop(0) if len(self.frames) > 1 else self.frames[0]

    def stop(self):
        self.closed = True


def _frame(w, h):
    return np.zeros((h, w, 4), np.uint8)


def _capturer(monkeypatch, win, sessions):
    """WgcCapturer：第 n 次开会话给 sessions[n] 里的帧。"""
    from hiro.devices import wgc_capture

    it = iter(sessions)
    _FakeSession.made = []
    monkeypatch.setattr(wgc_capture, "WgcSession", lambda hwnd: _FakeSession(hwnd, next(it)))
    monkeypatch.setattr(wgc_capture, "RESIZE_WAIT_S", 0.2)
    monkeypatch.setattr(wgc_capture.time, "sleep", lambda s: None)
    return wgc_capture.WgcCapturer(win)


def test_grab_waits_for_frames_after_window_resize(monkeypatch):
    """12-06 Windows 第 24 张续打：开局 fit_dmm_window 把窗口从 542x992 调大，紧接着截图拿到的还是旧尺寸的帧，
    「和窗口边框对不上」当成设备错误停机。窗口刚变大小：等新尺寸的帧出来再裁。"""
    win = _FakeWin32(575, 1032)
    cap = _capturer(monkeypatch, win, [[_frame(542, 992), _frame(542, 992), _frame(575, 1032)]])
    img = cap.grab(1)
    assert img.shape[:2] == (1032 - 38, 575 - 16) and len(_FakeSession.made) == 1


def test_grab_restarts_session_when_frame_size_never_follows(monkeypatch):
    """等不到新尺寸的帧（帧池还是旧尺寸）：重开一次会话（按现在的窗口尺寸建帧池）再截。"""
    win = _FakeWin32(575, 1032)
    cap = _capturer(monkeypatch, win, [[_frame(542, 992)], [_frame(575, 1032)]])
    img = cap.grab(1)
    assert img.shape[:2] == (994, 559) and len(_FakeSession.made) == 2 and _FakeSession.made[0].closed


def test_grab_still_fails_if_mismatch_persists(monkeypatch):
    win = _FakeWin32(575, 1032)
    cap = _capturer(monkeypatch, win, [[_frame(542, 992)], [_frame(542, 992)]])
    with pytest.raises(OSError, match="对不上"):
        cap.grab(1)
