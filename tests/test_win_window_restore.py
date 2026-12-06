"""win_window.restore 的 Windows API 替身测试（N211 review）：用假 user32，不依赖 Windows。
重点：最小化的窗口外框只有标题栏大小，居中要按还原后的尺寸算，否则还原后底边出屏。"""

from hiro.devices import win_window

import pytest

WORK = (0, 0, 1920, 1032)
HWND = 4242
SWP_FLAGS = 0x0001 | 0x0004 | 0x0010  # NOSIZE | NOZORDER | NOACTIVATE
START = (380, 0, 955, 1032)
MINIMIZED = (-32000, -32000, -31840, -31972)  # 160x28
RESTORED_SIZE = (575, 1032)


class FakeUser32:
    def __init__(self, rect, *, iconic=False, restored_size=RESTORED_SIZE):
        self.rect = rect
        self.iconic = iconic
        self.restored_size = restored_size
        self.calls = []

    def IsIconic(self, hwnd):  # noqa: N802
        return int(self.iconic)

    def GetWindowRect(self, hwnd, ref):  # noqa: N802
        r = ref._obj
        r.left, r.top, r.right, r.bottom = self.rect
        return 1

    def ShowWindow(self, hwnd, cmd):  # noqa: N802
        self.calls.append(("ShowWindow", hwnd, cmd))
        if self.iconic and cmd == 4:  # 还原：外框变回真实尺寸
            self.iconic = False
            w, h = self.restored_size
            self.rect = (self.rect[0], self.rect[1], self.rect[0] + w, self.rect[1] + h)
        return 1

    def SetWindowPos(self, hwnd, after, x, y, cx, cy, flags):  # noqa: N802
        self.calls.append(("SetWindowPos", hwnd, x, y, cx, cy, flags))
        w, h = self.rect[2] - self.rect[0], self.rect[3] - self.rect[1]
        self.rect = (x, y, x + w, y + h)
        return 1


@pytest.fixture
def fake(monkeypatch):
    def make(rect, **kw):
        u = FakeUser32(rect, **kw)
        monkeypatch.setattr(win_window, "_user32", lambda: u)
        monkeypatch.setattr(win_window, "find", lambda title=win_window.WINDOW_TITLE: HWND)
        monkeypatch.setattr(win_window, "work_area", lambda: WORK)
        return u

    return make


def set_pos_calls(u):
    return [c for c in u.calls if c[0] == "SetWindowPos"]


def test_restore_moves_back_to_start(fake):
    u = fake((680, 0, 1255, 1032))
    assert win_window.restore(START) == (380, 0)
    assert set_pos_calls(u) == [("SetWindowPos", HWND, 380, 0, 0, 0, SWP_FLAGS)]


def test_restore_already_at_start_does_not_move(fake):
    u = fake(START)
    assert win_window.restore(START) is None
    assert u.calls == []


def test_restore_minimized_without_start_centers_by_restored_size(fake):
    u = fake(MINIMIZED, iconic=True)
    pos = win_window.restore(None)
    assert [c[:3] for c in u.calls if c[0] == "ShowWindow"] == [("ShowWindow", HWND, 4)]
    w, h = RESTORED_SIZE
    assert pos == win_window.center_pos(w, h, WORK)
    left, top, right, bottom = u.rect
    assert (left, top) == pos
    assert WORK[0] <= left and right <= WORK[2] and WORK[1] <= top and bottom <= WORK[3]  # 还原后完整落在工作区内
    assert set_pos_calls(u)[0][-1] == SWP_FLAGS


def test_restore_minimized_with_valid_start_shows_then_moves_back(fake):
    u = fake(MINIMIZED, iconic=True)
    assert win_window.restore(START) == (380, 0)
    assert [c[0] for c in u.calls] == ["ShowWindow", "SetWindowPos"]
    assert u.calls[0] == ("ShowWindow", HWND, 4)
    assert u.calls[1] == ("SetWindowPos", HWND, 380, 0, 0, 0, SWP_FLAGS)


def test_restore_returns_none_when_window_missing(monkeypatch):
    monkeypatch.setattr(win_window, "find", lambda title=win_window.WINDOW_TITLE: None)
    assert win_window.restore(START) is None
