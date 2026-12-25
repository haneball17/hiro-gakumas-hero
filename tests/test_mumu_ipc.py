"""N346（12-15 用户定 (c)）：MuMu 截图走 external_renderer_ipc（nemu_capture_display），缺省关，拿不到帧退回 adb。

12-15 Windows MuMu 6.8.8 实测（.temp/collect-all-25min-20261213/n346-nemu-api-notes.md）：nx_device\\12.0\\shell\\sdk 的 dll +
MuMu 根目录 connect 成功；按游戏包名取到 display 2（900×1600 游戏画面），display 0 是模拟器桌面；帧是 RGBA、上下颠倒，
翻过来后和 adb screencap 除动画区域外逐字节相同；一帧 5.4 ms（adb 166 ms）。这里用假的底层接口测逻辑，ctypes 绑定只能在 Windows 上实测。
"""

from hiro.devices import mumu_ipc

import numpy as np
import pytest


def _rgba_flipped(bgr: np.ndarray) -> bytes:
    """把一张 BGR 图做成 nemu 给的样子：RGBA、上下颠倒。"""
    rgba = np.dstack([bgr[..., 2], bgr[..., 1], bgr[..., 0], np.full(bgr.shape[:2], 255, np.uint8)])
    return rgba[::-1].tobytes()


class FakeLib:
    def __init__(self, frame: np.ndarray | None, *, handle=1, display=2):
        self.frame, self.handle, self.display = frame, handle, display
        self.calls: list = []

    def connect(self, root: str, index: int) -> int:
        self.calls.append(("connect", root, index))
        return self.handle

    def disconnect(self, h: int) -> None:
        self.calls.append(("disconnect", h))

    def display_id(self, h: int, package: str) -> int:
        self.calls.append(("display", h, package))
        return self.display

    def capture(self, h: int, display: int):
        self.calls.append(("capture", h, display))
        if self.frame is None:
            return None
        hh, w = self.frame.shape[:2]
        return w, hh, _rgba_flipped(self.frame)


def _img(h=16, w=9):
    rng = np.random.default_rng(0)
    return rng.integers(0, 256, (h, w, 3), dtype=np.uint8)


@pytest.mark.parametrize(
    ("env", "platform", "want"),
    [({}, "win32", False), ({"HIRO_MUMU_IPC": "1"}, "win32", True), ({"HIRO_MUMU_IPC": "1"}, "darwin", False),
     ({"HIRO_MUMU_IPC": "0"}, "win32", False)],
)  # fmt: skip
def test_switch_defaults_off_and_windows_only(env, platform, want):
    assert mumu_ipc.enabled(env, platform=platform) is want


def test_dll_search_order_newest_layout_first():
    root = r"C:\Program Files\Netease\MuMu"
    have = {
        root + r"\nx_device\12.0\shell\sdk\external_renderer_ipc.dll",
        root + r"\nx_main\sdk\external_renderer_ipc.dll",
    }
    assert mumu_ipc.find_dll([root], exists=have.__contains__) == (
        root,
        root + r"\nx_device\12.0\shell\sdk\external_renderer_ipc.dll",
    )
    assert mumu_ipc.find_dll([root], exists=lambda p: False) is None


def test_roots_from_install_dirs():
    dirs = [r"C:\Program Files\Netease\MuMu\nx_main", r"C:\Program Files\Netease\MuMuPlayer-12.0\shell", r"D:\MuMu"]
    assert mumu_ipc.roots(dirs) == [
        r"C:\Program Files\Netease\MuMu",
        r"C:\Program Files\Netease\MuMuPlayer-12.0",
        r"D:\MuMu",
    ]


def test_frame_is_flipped_and_converted_to_bgr():
    img = _img()
    cap = mumu_ipc.NemuCapture(FakeLib(img), root="R", index=2, package="pkg")
    got = cap.frame(expect=img.shape)
    assert got is not None and np.array_equal(got, img)
    lib = cap.lib
    assert ("connect", "R", 2) in lib.calls and ("display", 1, "pkg") in lib.calls and ("capture", 1, 2) in lib.calls


def test_no_frame_until_adb_shape_known_or_when_shape_differs():
    img = _img()
    cap = mumu_ipc.NemuCapture(FakeLib(img), root="R", index=2, package="pkg")
    assert cap.frame(expect=None) is None  # 第一张让 adb 截：先知道画面多大
    assert cap.frame(expect=(9, 16, 3)) is None  # 和 adb 截的宽高不一样（横竖屏 / 拿错了显示）：退回 adb


def test_display_lookup_failure_falls_back_without_using_display_zero():
    """display 0 是模拟器桌面（12-15 实测）：按包名取不到显示时不拿 0 顶上，退回 adb。"""
    img = _img()
    lib = FakeLib(img, display=-1)
    cap = mumu_ipc.NemuCapture(lib, root="R", index=2, package="pkg")
    assert cap.frame(expect=img.shape) is None
    assert not any(c[0] == "capture" for c in lib.calls)


def test_connect_failure_falls_back():
    img = _img()
    cap = mumu_ipc.NemuCapture(FakeLib(img, handle=0), root="R", index=2, package="pkg")
    assert cap.frame(expect=img.shape) is None


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_pauses_after_repeated_failures_then_tries_again():
    """连续 MAX_FAILS 次失败（游戏重启时取不到显示等）先停 COOLDOWN_S 秒只用 adb，过后再试（N346 审查：原来整场不再试）。"""
    img = _img()
    lib, clock = FakeLib(None), Clock()
    cap = mumu_ipc.NemuCapture(lib, root="R", index=2, package="pkg", clock=clock)
    for _ in range(mumu_ipc.MAX_FAILS):
        assert cap.frame(expect=img.shape) is None
    n = len(lib.calls)
    lib.frame = img
    assert cap.frame(expect=img.shape) is None and len(lib.calls) == n  # 停着：不调 dll
    clock.t += mumu_ipc.COOLDOWN_S + 1
    assert cap.frame(expect=img.shape) is not None


def test_capture_failure_reconnects_next_time():
    """截图出错后断开、下次重新连（MuMu 重启后旧句柄不能用）。"""
    img = _img()
    lib = FakeLib(None)
    cap = mumu_ipc.NemuCapture(lib, root="R", index=2, package="pkg")
    assert cap.frame(expect=img.shape) is None
    lib.frame = img
    assert cap.frame(expect=img.shape) is not None
    assert [c[0] for c in lib.calls].count("connect") == 2 and ("disconnect", 1) in lib.calls


def test_rechecks_with_adb_periodically():
    """N346 审查：一直拿得到帧时也每 RECHECK_S 秒让 adb 截一张（核宽高、横竖屏），并重新按包名取显示。"""
    img = _img()
    lib, clock = FakeLib(img), Clock()
    cap = mumu_ipc.NemuCapture(lib, root="R", index=2, package="pkg", clock=clock)
    assert cap.frame(expect=img.shape) is not None
    clock.t += mumu_ipc.RECHECK_S + 1
    assert cap.frame(expect=img.shape) is None  # 这张让 adb 截，不算失败
    assert cap.fails == 0
    assert cap.frame(expect=img.shape) is not None
    assert [c[0] for c in lib.calls].count("display") == 2


def test_failure_rechecks_display_id_next_time():
    """游戏重启后 display id 可能变：截图失败后下次重新按包名取。"""
    img = _img()
    lib = FakeLib(None)
    cap = mumu_ipc.NemuCapture(lib, root="R", index=2, package="pkg")
    assert cap.frame(expect=img.shape) is None
    lib.frame = img
    assert cap.frame(expect=img.shape) is not None
    assert sum(c[0] == "display" for c in lib.calls) == 2


def test_adb_device_uses_capture_and_falls_back_to_screencap():
    from hiro.devices.adb import AdbDevice

    img = np.zeros((1600, 900, 3), np.uint8)
    img[0, 0] = (1, 2, 3)
    raw = np.zeros((1600, 900, 4), np.uint8)
    head = np.array([900, 1600, 1, 0], "<u4").tobytes()
    cmds = []

    def run(argv, timeout):
        cmds.append(argv)
        return 0, head + raw.tobytes(), b""

    class Cap:
        def __init__(self):
            self.expects = []
            self.out: np.ndarray | None = None
            self.verdicts: list[str] = []

        def frame(self, expect):
            self.expects.append(expect)
            return self.out

        def accept(self):
            self.verdicts.append("accept")

        def reject(self, why):
            self.verdicts.append("reject")

    cap = Cap()
    d = AdbDevice("127.0.0.1:16448", adb="adb", run=run, capture=cap)
    d.screenshot()
    assert sum("screencap" in a for a in cmds) == 1 and cap.expects == [None]
    cap.out = img
    out = d.screenshot()
    assert sum("screencap" in a for a in cmds) == 1  # 这张走 nemu，没调 adb
    assert cap.expects[-1] == (1600, 900, 3) and out.shape[:2] == (1280, 720)
    assert cap.verdicts == ["accept"]  # 内容和 adb 那张对得上：告诉截图接口这张能用
    cap.out = None
    d.screenshot()
    assert sum("screencap" in a for a in cmds) == 2  # 拿不到帧：退回 adb


@pytest.mark.parametrize(
    ("serial", "env", "want"),
    [("127.0.0.1:16448", {}, 2), ("127.0.0.1:16384", {"HIRO_EMULATOR_INSTANCE": "0"}, 0),
     ("127.0.0.1:16416", {"HIRO_ADB": "127.0.0.1:16416"}, 1),
     ("127.0.0.1:16416", {"HIRO_ADB": "127.0.0.1:16416", "HIRO_EMULATOR_INSTANCE": "0"}, None),
     ("127.0.0.1:5555", {"HIRO_ADB": "127.0.0.1:5555", "HIRO_EMULATOR_INSTANCE": "1"}, None),
     ("127.0.0.1:5555", {"HIRO_EMULATOR_INSTANCE": "1"}, 1)],
)  # fmt: skip
def test_instance_matches_the_adb_serial(serial, env, want):
    """N346 审查：截图连的实例要和点击走的 adb 是同一个。能从端口推出实例号就用它；和 HIRO_EMULATOR_INSTANCE 对不上、
    或者自己指定了不认识的 adb 地址，就不开（截一个实例、点另一个实例最危险）。"""
    assert mumu_ipc.instance_for(serial, env) == want


def test_capture_for_off_or_missing_dll_gives_none(monkeypatch):
    assert mumu_ipc.capture_for("127.0.0.1:16448", "pkg", {}) is None  # 开关关着
    monkeypatch.setattr(mumu_ipc, "enabled", lambda env=None, platform=None: True)
    monkeypatch.setattr(mumu_ipc, "find_dll", lambda cands, exists=None: None)
    assert mumu_ipc.capture_for("127.0.0.1:16448", "pkg", {"HIRO_MUMU_ROOT": r"D:\MuMu"}) is None


def test_capture_for_uses_root_override_and_serial_instance(monkeypatch):
    seen = {}
    monkeypatch.setattr(mumu_ipc, "enabled", lambda env=None, platform=None: True)
    monkeypatch.setattr(
        mumu_ipc, "find_dll", lambda cands, exists=None: seen.setdefault("c", cands) and (cands[0], "x.dll")
    )
    monkeypatch.setattr(mumu_ipc, "CtypesLib", lambda dll: FakeLib(_img()))
    cap = mumu_ipc.capture_for("127.0.0.1:16448", "pkg", {"HIRO_MUMU_ROOT": r"D:\MuMu"})
    assert seen["c"] == [r"D:\MuMu"] and cap is not None and cap.index == 2 and cap.root == r"D:\MuMu"


def test_open_device_mumu_without_switch_has_no_capture(monkeypatch):
    from hiro.devices import mumu, open_device

    monkeypatch.delenv("HIRO_MUMU_IPC", raising=False)
    monkeypatch.setattr(mumu, "serial", lambda *a, **kw: "127.0.0.1:16448")
    monkeypatch.setattr(mumu, "adb_path", lambda *a, **kw: "adb")
    assert open_device("mumu").capture is None


def test_adb_device_close_disconnects_capture():
    from hiro.devices.adb import AdbDevice

    img = _img(1600, 900)
    lib = FakeLib(img)
    cap = mumu_ipc.NemuCapture(lib, root="R", index=2, package="pkg")
    cap.frame(expect=img.shape)
    AdbDevice("127.0.0.1:16448", adb="adb", run=lambda argv, timeout: (0, b"", b""), capture=cap).close()
    assert ("disconnect", 1) in lib.calls and cap.handle == 0


def test_looks_same_tolerates_animation_but_not_another_screen():
    """d23553b 复核 1：宽高一样但不是游戏的显示（桌面、换了显示）要认出来：缩小后比平均绝对差。"""
    yy, xx = np.mgrid[0:1600, 0:900]
    img = np.dstack([xx * 255 // 900, yy * 255 // 1600, ((xx // 100 + yy // 100) % 2) * 255]).astype(np.uint8)
    anim = img.copy()
    anim[1270:1495, 188:819] = 0  # 动画那一块整个变了（12-15 实测 TAP TO START + 水波那块）
    other = 255 - img
    assert mumu_ipc.looks_same(img, img) and mumu_ipc.looks_same(img, anim)
    assert not mumu_ipc.looks_same(img, other)


def test_first_ipc_frame_after_adb_is_checked_against_it():
    """adb 截过一张（第一张、退回、定期核对）之后的第一张 IPC 帧和它比内容，对不上算失败、这张用 adb。"""
    from hiro.devices.adb import AdbDevice

    adb_img = np.zeros((1600, 900, 4), np.uint8)
    head = np.array([900, 1600, 1, 0], "<u4").tobytes()
    cmds = []

    def run(argv, timeout):
        cmds.append(argv)
        return 0, head + adb_img.tobytes(), b""

    lib = FakeLib(np.full((1600, 900, 3), 200, np.uint8))  # 宽高一样、内容是别的画面
    cap = mumu_ipc.NemuCapture(lib, root="R", index=2, package="pkg")
    d = AdbDevice("127.0.0.1:16448", adb="adb", run=run, capture=cap)
    d.screenshot()
    d.screenshot()
    assert sum("screencap" in a for a in cmds) == 2 and cap.fails == 1  # 内容对不上：退回 adb、记一次失败
    lib.frame = np.zeros((1600, 900, 3), np.uint8)  # 换回游戏画面
    d.screenshot()
    assert sum("screencap" in a for a in cmds) == 2 and cap.fails == 0  # 对上了：走 IPC，失败计数清零
    d.screenshot()
    assert sum("screencap" in a for a in cmds) == 2  # 之后不再每张都比


def _record_degraded(monkeypatch) -> list:
    from hiro import outcome

    got: list = []
    monkeypatch.setattr(outcome, "degraded", lambda what, why, **kw: got.append((what, why, kw)))
    return got


def test_switch_on_but_unusable_records_a_degradation(monkeypatch):
    """开关开着却用不上（实例对不上、找不到 dll、dll 加载不了）：任务结果里要看得到，不只留在日志（CI test_outcome_entries）。"""
    got = _record_degraded(monkeypatch)
    monkeypatch.setattr(mumu_ipc, "enabled", lambda env=None, platform=None: True)
    assert mumu_ipc.capture_for("127.0.0.1:16448", "pkg", {"HIRO_EMULATOR_INSTANCE": "0"}) is None
    monkeypatch.setattr(mumu_ipc, "find_dll", lambda cands, exists=None: None)
    assert mumu_ipc.capture_for("127.0.0.1:16448", "pkg", {"HIRO_MUMU_ROOT": r"D:\MuMu"}) is None
    monkeypatch.setattr(mumu_ipc, "find_dll", lambda cands, exists=None: (r"D:\MuMu", r"D:\MuMu\x.dll"))

    def bad(dll):
        raise OSError("bad image")

    monkeypatch.setattr(mumu_ipc, "CtypesLib", bad)
    assert mumu_ipc.capture_for("127.0.0.1:16448", "pkg", {"HIRO_MUMU_ROOT": r"D:\MuMu"}) is None
    assert [(w, kw["fallback"]) for w, _why, kw in got] == [("MuMu 截图接口", "adb 截图")] * 3
    assert "bad image" in got[2][1]


def test_single_miss_is_not_a_degradation_but_cooldown_is(monkeypatch):
    """单张退回 adb 不记（每张都可能走，一局会记很多）；连续失败进冷却记一次。"""
    got = _record_degraded(monkeypatch)
    cap = mumu_ipc.NemuCapture(FakeLib(None), root="R", index=2, package="pkg", clock=Clock())
    for _ in range(mumu_ipc.MAX_FAILS - 1):
        cap.frame((16, 9, 3))
    assert got == []
    cap.frame((16, 9, 3))
    assert len(got) == 1 and got[0][0] == "MuMu 截图接口" and got[0][2]["fallback"] == "adb 截图"


def test_content_mismatch_every_time_reaches_cooldown(monkeypatch):
    """IPC 一直给宽高一样、内容不对的画面（桌面 / 换了显示）：连续 MAX_FAILS 次后进冷却、记一次降级，
    不在 0 和 1 之间来回（#609 CodeRabbit：拿到帧就清零的话永远到不了 MAX_FAILS，每张多一次重连）。"""
    from hiro.devices.adb import AdbDevice

    got = _record_degraded(monkeypatch)
    head = np.array([900, 1600, 1, 0], "<u4").tobytes()
    adb_img = np.zeros((1600, 900, 4), np.uint8)
    cmds = []

    def run(argv, timeout):
        cmds.append(argv)
        return 0, head + adb_img.tobytes(), b""

    lib = FakeLib(np.full((1600, 900, 3), 200, np.uint8))
    cap = mumu_ipc.NemuCapture(lib, root="R", index=2, package="pkg", clock=Clock())
    d = AdbDevice("127.0.0.1:16448", adb="adb", run=run, capture=cap)
    for _ in range(1 + mumu_ipc.MAX_FAILS):  # 第一张走 adb，之后每张 IPC 都对不上
        d.screenshot()
    assert cap.disabled and len(got) == 1
    n = len(lib.calls)
    d.screenshot()
    assert len(lib.calls) == n  # 冷却中不再调 dll
