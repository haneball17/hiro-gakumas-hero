"""Win32 只读诊断，使用假的窗口接口。"""

import time

from hiro.devices.base import DeviceGone, DeviceUnavailable
from hiro.devices.dmm_win32 import DmmWin32Device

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


def device(api, **kw):
    return DmmWin32Device(api=api, sleep=lambda s: None, **kw)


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


def test_open_device_dmm_has_no_maa():
    import subprocess
    import sys

    from hiro.devices import open_device

    with pytest.raises(ValueError, match="迁移"):
        open_device("dmm-win32")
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
    assert api.posted == [] and api.win == win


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


def test_win32_diagnostic_has_no_input():
    api = FakeWin32()
    dev = device(api)
    dev.connect()
    for method in ("tap", "swipe", "type_text", "backspace", "fit_window", "exit"):
        assert not hasattr(dev, method)
    assert not api.posted
