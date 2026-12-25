"""DMM 版（Windows）设备：自己调 Win32（不依赖 MaaFramework / KAA）。截图 PrintWindow（缺省，同 KAA）或 GDI，
点击 / 滑动用「挪窗口让目标点落在光标下 + PostMessage」（同 KAA 的 SendMessageImpl）。系统调用由假的 Win32 接口代替。"""

import itertools
import time

from hiro.devices.base import DeviceGone, DeviceUnavailable
from hiro.devices.dmm_win32 import WM_ACTIVATE, WM_LBUTTONDOWN, WM_LBUTTONUP, WM_MOUSEMOVE, DmmWin32Device

import numpy as np
import pytest

pytestmark = pytest.mark.synthetic


def bgr(w, h, value=90):
    return np.full((h, w, 3), value, np.uint8)


class FakeWin32:
    """一个 541x961 客户区的游戏窗口：外框左上角 (100, 50)，客户区比外框偏 (8, 31)；光标停在 (1000, 800)。"""

    def __init__(self, image=None, hwnd=42):
        self.hwnd = hwnd
        self.image = bgr(541, 961) if image is None else image
        self.win = [100, 50, 557, 1000]  # x, y, w, h
        self.cursor = (1000, 800)
        self.posted: list[tuple[int, int, int]] = []
        self.captures: list[str] = []
        self.cursor_errors = 0
        self.capture_fail = 0

    def find(self, title):
        return self.hwnd

    def is_window(self, hwnd):
        return hwnd is not None and hwnd == self.hwnd

    def client_origin(self, hwnd):
        return self.win[0] + 8, self.win[1] + 31

    def window_rect(self, hwnd):
        return tuple(self.win)

    def move_window(self, hwnd, x, y, w, h):
        self.win = [x, y, w, h]

    def cursor_pos(self):
        if self.cursor_errors:
            self.cursor_errors -= 1
            err = OSError(5, "GetCursorPos", "拒绝访问。")
            err.winerror = 5
            raise err
        return self.cursor

    def post(self, hwnd, msg, wparam, lparam):
        self.posted.append((msg, wparam, lparam))

    def capture(self, hwnd, method):
        self.captures.append(method)
        if self.capture_fail:
            self.capture_fail -= 1
            raise OSError("PrintWindow failed")
        return self.image


def lparam(x, y):
    return (y << 16) | (x & 0xFFFF)


def device(api, **kw):
    return DmmWin32Device(api=api, sleep=lambda s: None, **kw)


def test_screenshot_tap_aligns_window_under_cursor(monkeypatch):
    monkeypatch.delenv("HIRO_DMM_CAPTURE", raising=False)
    api = FakeWin32()
    dev = device(api)
    dev.connect()
    assert dev.name == "dmm-win32"
    assert dev.screenshot().shape == (1280, 720, 3)  # 原生 541x961 拉伸到 720x1280（同 KAA）
    assert set(api.captures) == {"printwindow"}  # 缺省 PrintWindow，和 KAA 一样
    dev.tap(360, 1280)
    nx, ny = 270, 960  # 换回原生像素、夹在画面内
    # 窗口挪到客户区 (270, 960) 正好落在光标 (1000, 800) 下
    assert api.client_origin(42)[0] + nx == 1000 and api.client_origin(42)[1] + ny == 800
    msgs = [m for m, _, _ in api.posted]
    assert msgs == [WM_ACTIVATE, WM_LBUTTONDOWN, WM_LBUTTONUP]
    assert api.posted[1][2] == lparam(nx, ny) and api.posted[2][2] == lparam(nx, ny)
    assert dev.alive()


def test_swipe_holds_at_the_end_then_releases():
    api = FakeWin32()
    dev = device(api)
    dev.connect()
    api.posted.clear()
    dev.swipe(100, 900, 100, 300, duration=0.05, hold=0.05)
    msgs = [m for m, _, _ in api.posted]
    assert msgs[1] == WM_LBUTTONDOWN and msgs[-1] == WM_LBUTTONUP and msgs.count(WM_MOUSEMOVE) >= 3
    assert api.posted[1][2] == lparam(75, 676) and api.posted[-2] == (WM_MOUSEMOVE, 1, lparam(75, 225))
    # 终点也对齐在光标下
    ox, oy = api.client_origin(42)
    assert (ox + 75, oy + 225) == api.cursor


class SlowMoveWin32(FakeWin32):
    """每步多耗 move_s 秒的游戏窗口（N300：Windows 上 time.sleep 按 15.6 ms 取整、挪窗口也要时间）；时钟由假 sleep 和挪窗口推进。"""

    def __init__(self, move_s):
        super().__init__()
        self.now = 100.0
        self.move_s = move_s

    def move_window(self, hwnd, x, y, w, h):
        super().move_window(hwnd, x, y, w, h)
        self.now += self.move_s

    def sleep(self, s):
        assert s >= 0
        self.now += s

    def post(self, hwnd, msg, wparam, lparam):
        super().post(hwnd, msg, wparam, lparam)
        if msg == WM_LBUTTONDOWN:
            self.down_at = self.now
        elif msg == WM_LBUTTONUP:
            self.up_at = self.now


def _timed_swipe(move_s, duration, hold):
    api = SlowMoveWin32(move_s)
    dev = DmmWin32Device(api=api, sleep=api.sleep, clock=lambda: api.now)
    dev.connect()
    api.posted.clear()
    dev.swipe(360, 1000, 360, 725, duration=duration, hold=hold)
    took = api.up_at - api.down_at  # 按下到松开（按下前等光标停稳、对齐窗口不算）
    moves = [lp for m, _, lp in api.posted if m == WM_MOUSEMOVE]
    return api, took, moves


@pytest.mark.parametrize(("duration", "hold"), [(1.0, 0.4), (0.3, 0.3)])
def test_swipe_takes_about_its_nominal_time_when_moving_the_window_is_slow(duration, hold):
    """N300（12-09 Windows 第 62 张）：原来按步数每步睡 1/60 s，每步实际多耗几十 ms，名义 1.0 s + 0.4 s 的滑动实际 4.3 s、被当成长按。
    现在按真实时间推进：总时长贴近名义 duration + hold，终点照样停住再松手。"""
    api, took, moves = _timed_swipe(0.04, duration, hold)
    assert took == pytest.approx(duration + hold, abs=2 * 0.04 + 0.01)  # 滑动段、停留段末尾各可能多挪一次窗口
    assert moves[-1] == lparam(270, 544)  # 终点（原生像素）
    msgs = [m for m, _, _ in api.posted]
    assert msgs[1] == WM_LBUTTONDOWN and msgs[-1] == WM_LBUTTONUP
    # 起点之后第一下就已经离开起点（不在原地等）；移动轨迹单调往上，不回头
    ys = [lp >> 16 for lp in moves]
    assert ys[0] < 750 and all(b <= a for a, b in itertools.pairwise(ys))


def test_swipe_keeps_60fps_steps_when_moving_the_window_is_fast():
    """挪窗口很快时和原来一样：一步 1/60 s，名义 0.3 s 走满 18 步，再停 hold。"""
    _, took, moves = _timed_swipe(0.0, 0.3, 0.1)
    assert took == pytest.approx(0.4, abs=0.001)
    assert len(moves) == 18 + 6


def test_capture_method_from_env(monkeypatch):
    monkeypatch.setenv("HIRO_DMM_CAPTURE", "gdi")
    api = FakeWin32()
    device(api).connect()
    assert set(api.captures) == {"gdi"}
    with pytest.raises(ValueError, match="HIRO_DMM_CAPTURE"):
        DmmWin32Device(api=FakeWin32(), capture="dxgi")  # 代码里直接传错：照旧报错


def test_unknown_capture_env_falls_back_to_printwindow(monkeypatch, caplog):
    """N206（12-03 Windows）：应用内更新换掉了代码（没有 wgc），环境变量 HIRO_DMM_CAPTURE=wgc 还在，
    每个任务一启动就「HIRO_DMM_CAPTURE='wgc' 不认识」失败。环境变量里不认识的值：记警告、按 printwindow 照常截图。"""
    monkeypatch.setenv("HIRO_DMM_CAPTURE", "dxgi")  # 这份代码不认识的值（当时是 wgc：那份代码里还没有）
    api = FakeWin32()
    with caplog.at_level("WARNING"):
        dev = DmmWin32Device(api=api)
    assert dev.capture == "printwindow"
    assert any("HIRO_DMM_CAPTURE" in r.getMessage() and "printwindow" in r.getMessage() for r in caplog.records)
    dev.connect()
    assert set(api.captures) == {"printwindow"}


def test_connect_refuses_missing_window_and_black_frames():
    api = FakeWin32()
    api.hwnd = None
    with pytest.raises(DeviceUnavailable, match="找不到游戏窗口"):
        device(api).connect()
    with pytest.raises(DeviceUnavailable, match="全黑"):
        device(FakeWin32(image=np.zeros((961, 541, 3), np.uint8))).connect()


def test_capture_failure_retries_once_then_reports_gone_or_unavailable():
    api = FakeWin32()
    dev = device(api)
    dev.connect()
    api.capture_fail = 1
    assert dev.screenshot().shape == (1280, 720, 3)  # 失败一次，重新找窗口再截成功
    api.capture_fail = 2
    with pytest.raises(DeviceUnavailable):  # 窗口还在，截两次都失败
        dev.screenshot()
    api.hwnd = None
    with pytest.raises(DeviceGone):  # 窗口没了（游戏关了 / 闪退）
        dev.screenshot()
    assert not dev.alive()


def test_tap_waits_while_desktop_is_unavailable():
    """UAC / 锁屏 / 远程切桌面时读光标报「拒绝访问」：等桌面恢复再点，不让主循环连崩（hiro.devices.desktop）。"""
    api = FakeWin32()
    dev = device(api)
    dev.connect()
    api.posted.clear()
    api.cursor_errors = 2
    dev.tap(360, 640)
    assert [m for m, _, _ in api.posted][-2:] == [WM_LBUTTONDOWN, WM_LBUTTONUP]


def test_open_device_dmm_has_no_maa():
    import subprocess
    import sys

    from hiro.devices import open_device

    assert open_device("dmm-win32").name == "dmm-win32"
    code = (
        "import sys, hiro.devices, hiro.devices.dmm_win32;"
        "bad = sorted(m for m in sys.modules if m.split('.')[0] in ('maa', 'kotonebot', 'kaa'));"
        "print(bad); sys.exit(1 if bad else 0)"
    )
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stdout + r.stderr


def test_look_only_does_not_restore_minimized_window():
    """hiro game screen（游戏运行现状页没任务时只看一眼）：不还原玩家最小化的窗口，直接说原因（11-29 复审）。"""

    class Minimized(FakeWin32):
        restored = False

        def is_minimized(self, hwnd):
            return True

        def restore_if_minimized(self, hwnd):
            self.restored = True
            return True

    api = Minimized()
    dev = device(api)
    dev.restore_minimized = False
    with pytest.raises(DeviceUnavailable, match="最小化"):
        dev.connect()
    assert not api.restored
    task = device(Minimized())  # 任务照旧还原
    task.connect()
    assert task.api().restored


class HungWin32(FakeWin32):
    """游戏窗口「応答なし」：前 hung 次查询都说无响应（IsHungAppWindow）。"""

    def __init__(self, hung):
        super().__init__()
        self.hung = hung
        self.hung_checks = 0

    def is_hung(self, hwnd):
        self.hung_checks += 1
        if self.hung:
            self.hung -= 1
            return True
        return False


def test_hung_window_waits_then_continues(caplog):
    """N181（12-03 Windows 扫回忆）：游戏窗口无响应时 PrintWindow / SetWindowPos 会一直等它，任务无声卡死 24 分钟。
    现在先查窗口响不响应：无响应就记一条警告、等它恢复，恢复了照常截图 / 点击。"""
    api = HungWin32(hung=0)
    dev = device(api)
    dev.connect()
    api.hung, api.captures = 3, []
    with caplog.at_level("WARNING"):
        assert dev.screenshot().shape == (1280, 720, 3)
    assert "无响应" in caplog.text and api.captures == ["printwindow"]
    api.hung, api.posted = 2, []
    dev.tap(360, 640)
    assert [m for m, _, _ in api.posted] == [WM_ACTIVATE, WM_LBUTTONDOWN, WM_LBUTTONUP]


def test_hung_window_too_long_raises_clear_error_without_touching_it():
    """一直无响应：到时限报「游戏窗口 N 秒无响应」，不去截图 / 挪窗口（这两个调用会跟着卡死），也不重试第二轮。"""
    from hiro.devices import dmm_win32

    api = HungWin32(hung=0)
    dev = device(api)
    dev.connect()
    api.hung, api.captures, api.posted = 10**6, [], []
    win = list(api.win)
    with pytest.raises(DeviceUnavailable, match=r"游戏窗口 \d+ 秒无响应"):
        dev.screenshot()
    assert api.captures == []
    checks = api.hung_checks
    with pytest.raises(DeviceUnavailable, match=r"游戏窗口 \d+ 秒无响应"):
        dev.tap(360, 640)
    assert api.posted == [] and api.win == win
    assert api.hung_checks - checks <= dmm_win32.HUNG_WAIT_S / dmm_win32.HUNG_POLL_S + 1  # 只等一轮


def test_look_only_minimized_and_hung_reports_minimized_without_waiting():
    """只看画面、窗口最小化又无响应：直接报最小化，不先白等 HUNG_WAIT_S 秒。"""

    class MinimizedHung(HungWin32):
        def is_minimized(self, hwnd):
            return True

    api = MinimizedHung(hung=10**6)
    slept = []
    dev = DmmWin32Device(api=api, sleep=slept.append)
    dev.restore_minimized = False
    with pytest.raises(DeviceUnavailable, match="最小化"):
        dev.connect()
    assert api.hung_checks == 0 and slept == []


def test_release_foreground_does_not_attach_thread_input():
    """N185 复审：交焦点只调一次 SetForegroundWindow(任务栏)；不挂到游戏输入线程重试（游戏卡住时 AttachThreadInput 会跟着卡死）。"""
    from hiro.devices.dmm_win32 import Win32

    calls = []

    class User32:
        fg = 7

        def FindWindowW(self, cls, name):  # noqa: N802
            return 99

        def SetForegroundWindow(self, h):  # noqa: N802
            calls.append(("SetForegroundWindow", h))
            return 0  # 被系统拒绝

        def GetForegroundWindow(self):  # noqa: N802
            return self.fg

        def __getattr__(self, name):
            calls.append((name,))
            return lambda *a: 1

    w = Win32.__new__(Win32)
    w.user32 = User32()
    assert w.release_foreground(7) is False
    assert calls == [("SetForegroundWindow", 99)]
    w.user32.fg = 99
    assert w.release_foreground(7) is True


def test_fake_without_is_hung_is_not_checked():
    """老的测试替身 / 没有 IsHungAppWindow 的接口：不查，照旧。"""
    api = FakeWin32()
    assert not hasattr(api, "is_hung")
    device(api).connect()


class ForegroundWin32(FakeWin32):
    """游戏是前台活动窗口；release_foreground 能否把焦点交出去由 can_release 决定。"""

    def __init__(self, can_release=True):
        super().__init__()
        self.foreground = True
        self.can_release = can_release
        self.releases = 0

    def is_foreground(self, hwnd):
        return self.foreground

    def release_foreground(self, hwnd):
        self.releases += 1
        if self.can_release:
            self.foreground = False
        return not self.foreground


def test_foreground_game_hands_focus_away_before_tapping():
    """N185（12-03 Windows）：游戏是前台活动窗口时 PostMessage 点击 / 滑动被当成长按（进回忆 / 支援卡详情页，写编成失败）。
    发输入前先把焦点交出去，交出去了照常点。"""
    api = ForegroundWin32()
    dev = device(api)
    dev.connect()
    api.posted = []
    dev.tap(360, 640)
    assert api.releases == 1 and not api.foreground
    assert [m for m, _, _ in api.posted] == [WM_ACTIVATE, WM_LBUTTONDOWN, WM_LBUTTONUP]


def test_foreground_game_that_cannot_be_released_warns_once(caplog):
    """交不出去（系统不让后台进程改前台窗口）：照点，但记警告说清楚原因；连续点不重复刷屏。"""
    api = ForegroundWin32(can_release=False)
    dev = device(api)
    dev.connect()
    with caplog.at_level("WARNING"):
        dev.tap(360, 640)
        dev.swipe(100, 900, 100, 300, duration=0.05)
        dev.tap(360, 640)
    warns = [r for r in caplog.records if "前台活动窗口" in r.getMessage()]
    assert len(warns) == 1 and "长按" in warns[0].getMessage()
    assert api.releases == 3  # 每次输入前都试一次


def test_background_game_is_not_touched():
    api = ForegroundWin32()
    api.foreground = False
    dev = device(api)
    dev.connect()
    dev.tap(360, 640)
    assert api.releases == 0


class CoveredWin32(FakeWin32):
    """游戏被初星助手窗口盖住；raise_no_activate 能否把游戏提到助手上面由 can_raise 决定。"""

    def __init__(self, can_raise=True):
        super().__init__()
        self.covered = True
        self.can_raise = can_raise
        self.raises = 0

    def covering_helper(self, hwnd):
        return 777 if self.covered else None

    def raise_no_activate(self, hwnd):
        self.raises += 1
        if self.can_raise:
            self.covered = False


def test_covered_game_is_left_behind_helper_by_default(monkeypatch, caplog):
    """12-15 用户：初星助手在前台时，每点一下游戏就被提到助手上面，运行时没法看助手（运行状态页）。缺省不再提 Z 序：
    提上来也没防住卡死（12-15 job 165609-c614 前面反复提过照样卡住）。只提示一次，点击照常发、不重新对齐；
    HIRO_DMM_RAISE_COVERED=1 恢复原来的做法。"""
    monkeypatch.delenv("HIRO_DMM_RAISE_COVERED", raising=False)
    monkeypatch.delenv("HIRO_DMM_CAPTURE", raising=False)
    api = CoveredWin32()
    moves = []
    orig = api.move_window
    api.move_window = lambda h, x, y, w, hh: (moves.append((x, y)), orig(h, x, y, w, hh))
    dev = device(api)
    dev.connect()
    api.posted = []
    with caplog.at_level("INFO"):
        dev.tap(360, 640)
        dev.swipe(100, 900, 100, 300, duration=0.05)
        dev.tap(360, 640)
    assert api.raises == 0 and api.covered
    assert [m for m, _, _ in api.posted][-2:] == [WM_LBUTTONDOWN, WM_LBUTTONUP]
    notes = [r for r in caplog.records if "盖住了游戏" in r.getMessage()]
    assert len(notes) == 1 and notes[0].levelname == "INFO" and "HIRO_DMM_RAISE_COVERED" in notes[0].getMessage()
    assert "未响应" in notes[0].getMessage()
    moves.clear()
    dev.tap(360, 640)
    assert len(moves) == 1  # 没提 Z 序：按下前不再对齐第二次


def test_gdi_capture_still_raises_covered_game_by_default(monkeypatch):
    """gdi 截窗口 DC，被助手挡住的部分会截成助手的画面：没设 HIRO_DMM_RAISE_COVERED 时照旧提上来；显式关掉才不提。"""
    monkeypatch.delenv("HIRO_DMM_RAISE_COVERED", raising=False)
    assert DmmWin32Device(api=FakeWin32(), capture="gdi").raise_covered
    assert not DmmWin32Device(api=FakeWin32(), capture="printwindow").raise_covered
    monkeypatch.setenv("HIRO_DMM_RAISE_COVERED", "0")
    assert not DmmWin32Device(api=FakeWin32(), capture="gdi").raise_covered


def test_raise_covered_env_restores_old_behaviour(monkeypatch):
    monkeypatch.setenv("HIRO_DMM_RAISE_COVERED", "1")
    api = CoveredWin32()
    dev = device(api)
    dev.connect()
    dev.tap(360, 640)
    assert api.raises == 1 and not api.covered


def test_game_covered_by_helper_is_raised_without_activation():
    """N189（12-03 Windows）：最大化的初星助手盖住游戏时游戏偶发「応答なし」（N181），把游戏切成前台又会让点击变长按（N185），
    任务进程还交不出前台。点之前若助手盖着游戏，把游戏在 Z 序上提到助手上面（不激活、不挪光标、不改助手大小）。"""
    api = CoveredWin32()
    dev = device(api, raise_covered=True)
    dev.connect()
    api.posted = []
    dev.tap(360, 640)
    assert api.raises == 1 and not api.covered
    assert [m for m, _, _ in api.posted] == [WM_ACTIVATE, WM_LBUTTONDOWN, WM_LBUTTONUP]
    dev.tap(360, 640)
    assert api.raises == 1  # 不再被盖住：不重复提


def test_helper_still_covering_warns_once_and_taps(caplog):
    api = CoveredWin32(can_raise=False)
    dev = device(api, raise_covered=True)
    dev.connect()
    with caplog.at_level("WARNING"):
        dev.tap(360, 640)
        dev.tap(360, 640)
    warns = [r for r in caplog.records if "盖住了游戏" in r.getMessage()]
    assert len(warns) == 1 and "缩小" in warns[0].getMessage()
    assert api.posted[-1][0] == WM_LBUTTONUP  # 照常点


def test_fake_without_cover_api_is_not_checked():
    api = FakeWin32()
    assert not hasattr(api, "covering_helper")
    device(api).connect()


def test_only_our_own_stranded_topmost_is_demoted():
    """只补自己留下的置顶：我们提过 Z 序、取消没做成时下一次补上；用户自己设的置顶（我们没提过）不动（CodeRabbit #336）。"""
    api = CoveredWin32()
    api.topmost, api.demotes, api.demote_works = False, 0, False

    def raise_no_activate(hwnd):
        api.raises += 1
        api.covered = False
        api.topmost = not api.demote_works  # 取消置顶没做成：留着置顶

    def demote(hwnd):
        api.demotes += 1
        api.topmost = False

    api.raise_no_activate, api.is_topmost, api.demote = raise_no_activate, (lambda h: api.topmost), demote
    dev = device(api, raise_covered=True)
    dev.connect()
    dev.tap(360, 640)  # 提了 Z 序，置顶没取消掉
    assert api.raises == 1 and api.topmost
    dev.tap(360, 640)  # 下一次先补上
    assert api.demotes == 1 and not api.topmost

    user = CoveredWin32()
    user.covered, user.topmost = False, True  # 用户自己设的置顶，我们没提过
    user.is_topmost, user.demote = (lambda h: user.topmost), (lambda h: setattr(user, "topmost", False))
    d2 = device(user, raise_covered=True)
    d2.connect()
    d2.tap(360, 640)
    assert user.topmost  # 不动


def test_realigns_after_raise():
    """提 Z 序时等了一下：按下前重新对齐一次（光标可能动了），点击照常落在目标上。"""
    api = CoveredWin32()
    moves = []
    orig = api.move_window
    api.move_window = lambda h, x, y, w, hh: (moves.append((x, y)), orig(h, x, y, w, hh))
    dev = device(api, raise_covered=True)
    dev.connect()
    dev.tap(360, 640)
    assert len(moves) >= 2  # 对齐两次


def test_already_topmost_game_covered_is_warned_not_raised(caplog):
    """游戏本来就置顶（用户或 PowerToys 设的）又被盖住：不走 TOPMOST→NOTOPMOST（末尾的 NOTOPMOST 会去掉用户的置顶），只警告，置顶原样保留。"""
    api = CoveredWin32()
    api.topmost, api.demotes = True, 0
    api.is_topmost = lambda h: api.topmost
    api.demote = lambda h: (setattr(api, "demotes", api.demotes + 1), setattr(api, "topmost", False))
    dev = device(api, raise_covered=True)
    dev.connect()
    with caplog.at_level("WARNING"):
        dev.tap(360, 640)
        dev.tap(360, 640)
    assert api.raises == 0 and api.demotes == 0 and api.topmost
    assert not dev._promoted
    warns = [r for r in caplog.records if "盖住了游戏" in r.getMessage()]
    assert len(warns) == 1
    assert api.posted[-1][0] == WM_LBUTTONUP  # 照常点


def test_failed_raise_cools_down_instead_of_retrying_every_click(monkeypatch):
    """提不上去后冷却：COVER_WARN_EVERY_S 内不再重试提 Z 序（不再多等 0.05s、不再对齐），过了冷却再试一次。"""
    from hiro.devices import dmm_win32

    now = [1000.0]
    monkeypatch.setattr(dmm_win32.time, "monotonic", lambda: now[0])
    api = CoveredWin32(can_raise=False)
    dev = device(api, raise_covered=True)
    dev.connect()
    dev.tap(360, 640)
    dev.tap(360, 640)
    assert api.raises == 1
    now[0] += dmm_win32.COVER_WARN_EVERY_S + 1
    dev.tap(360, 640)
    assert api.raises == 2


class BlockingWin32(FakeWin32):
    """capture 卡在游戏窗口线程上（PrintWindow 发 WM_PRINT 等不到回应），直到 release 被 set。"""

    def __init__(self):
        super().__init__()
        import threading

        self.block = False
        self.release = threading.Event()
        self.started = threading.Event()  # 卡住的那次截图已经开始（测试据此放行，不靠固定延时，CodeRabbit #337）

    def capture(self, hwnd, method):
        self.captures.append(method)
        if self.block:
            self.started.set()
            self.release.wait(5)
        return self.image


def _fast(monkeypatch):
    from hiro.devices import dmm_win32

    monkeypatch.setattr(dmm_win32, "CAPTURE_TIMEOUT_S", 0.05)
    monkeypatch.setattr(dmm_win32, "HUNG_WAIT_S", 0.3)
    monkeypatch.setattr(dmm_win32, "HUNG_POLL_S", 0.05)


def test_capture_stuck_then_recovers(monkeypatch, caplog):
    """N190（12-03 Windows 第 20 张）：游戏窗口在一次 PrintWindow 进行中变「応答なし」，调用前的 IsHungAppWindow 检查（N181）兜不住，
    任务无声卡住。截图放到守护线程里、join 超时就按无响应等；卡住的那次返回后重截一张新的照常继续。"""
    import threading

    _fast(monkeypatch)
    api = BlockingWin32()
    dev = device(api)
    dev.connect()
    api.block, api.captures = True, []

    def release_after_timeout():  # 截图真的开始、并且等过了截图超时之后才放行
        api.started.wait(5)
        time.sleep(dmm_win32.CAPTURE_TIMEOUT_S * 2)
        api.release.set()

    from hiro.devices import dmm_win32

    threading.Thread(target=release_after_timeout, daemon=True).start()
    with caplog.at_level("WARNING"):
        assert dev.screenshot().shape == (1280, 720, 3)
    assert "截图" in caplog.text and "无响应" in caplog.text
    assert len(api.captures) >= 2  # 卡住的那次 + 恢复后重截


def test_capture_stuck_forever_raises_and_does_not_pile_up_threads(monkeypatch):
    _fast(monkeypatch)
    api = BlockingWin32()
    dev = device(api)
    dev.connect()
    api.block, api.captures = True, []
    try:
        with pytest.raises(DeviceUnavailable, match=r"游戏窗口 \d+ 秒无响应"):
            dev.screenshot()
        assert len(api.captures) == 1
        with pytest.raises(DeviceUnavailable, match=r"游戏窗口 \d+ 秒无响应"):
            dev.screenshot()  # 上一次还卡着：先等它，不再开新的截图线程
        assert len(api.captures) == 1
    finally:
        api.release.set()
