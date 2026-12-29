"""N289（12-08 Windows MuMu 一键全收集 e6ea）：`adb exec-out screencap` 偶发卡满 15 秒（23:47:55、00:07:30 两次），
AdbDevice 把超时直接当 DeviceGone 抛出，不重连也不重试，整步失败（回忆已读 293 份照样记失败）。
平时一帧约 214 ms（对照实验每组 60 帧 0 次超时），偶发卡死原因未明。现在：截图超时 8 秒，超时先 adb connect 再试一次，
还超时才抛 DeviceGone（照旧交给上层）。"""

import struct

from hiro.devices.adb import AdbDevice, AdbTimeout
from hiro.devices.base import DeviceGone

import numpy as np
import pytest


def raw_screencap(w=1080, h=1920):
    return struct.pack("<III", w, h, 1) + np.tile(np.array((10, 20, 30, 255), np.uint8), w * h).tobytes()


class HangingAdb:
    """screencap 前 n 次卡住（超时）。"""

    def __init__(self, hangs, tap_hangs=0):
        self.hangs, self.cmds, self.timeouts = hangs, [], []
        self.tap_hangs, self.taps = tap_hangs, []

    def __call__(self, argv, timeout):
        args = argv[3:] if argv[1] == "-s" else argv[1:]
        self.cmds.append(args)
        if args[0] == "connect":
            return 0, b"already connected", b""
        if args[0] == "shell" and args[1].startswith("input"):
            self.taps.append(args[1])
            if self.tap_hangs:
                self.tap_hangs -= 1
                raise AdbTimeout(f"adb 超时（{timeout}s）：shell {args[1]}")
            return 0, b"", b""
        if args == ["exec-out", "screencap"]:
            self.timeouts.append(timeout)
            if self.hangs:
                self.hangs -= 1
                raise AdbTimeout(f"adb 超时（{timeout}s）：exec-out screencap")
            return 0, raw_screencap(), b""
        return 0, b"", b""


def test_screencap_timeout_reconnects_and_retries_once():
    fake = HangingAdb(hangs=1)
    dev = AdbDevice("127.0.0.1:16448", adb="adb", run=fake)
    assert dev.screenshot().shape == (1280, 720, 3)
    assert ["connect", "127.0.0.1:16448"] in fake.cmds
    assert fake.timeouts[0] <= 8.0  # 截图不再等满 15 秒


def test_screencap_timeout_twice_still_gone():
    fake = HangingAdb(hangs=2)
    dev = AdbDevice("127.0.0.1:16448", adb="adb", run=fake)
    with pytest.raises(DeviceGone, match="超时"):
        dev.screenshot()


def test_usb_serial_retries_without_connect():
    """USB 序列号（没有冒号）：不 adb connect，直接再试一次。"""
    fake = HangingAdb(hangs=1)
    dev = AdbDevice("emulator-5554", adb="adb", run=fake)
    dev.screenshot()
    assert not any(c[0] == "connect" for c in fake.cmds)


def test_timeout_is_device_gone_subclass():
    """上层照旧按 DeviceGone 接（不改调用方）。"""
    assert issubclass(AdbTimeout, DeviceGone)


def test_tap_timeout_is_not_retried():
    """点击超时不重发：超时不代表没送到，再点一次可能点两下（決定 等）。"""
    fake = HangingAdb(hangs=0, tap_hangs=1)
    dev = AdbDevice("127.0.0.1:16448", adb="adb", run=fake)
    dev.screenshot()
    with pytest.raises(DeviceGone, match="超时"):
        dev.tap(360, 640)
    assert len(fake.taps) == 1


def test_screencap_timeout_short_only_for_local_emulators():
    from hiro.devices.adb import screencap_timeout

    assert screencap_timeout("127.0.0.1:16448", env={}) == 8.0
    assert screencap_timeout("emulator-5554", env={}) == 8.0
    assert screencap_timeout("192.168.1.20:5555", env={}) == 15.0  # 局域网真机：大帧本来就慢
    assert screencap_timeout("R5CT1234", env={}) == 15.0  # USB 真机
    assert screencap_timeout("127.0.0.1:16448", env={"HIRO_ADB_SCREENCAP_TIMEOUT": "20"}) == 20.0
