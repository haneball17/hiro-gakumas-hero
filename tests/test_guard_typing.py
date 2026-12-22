"""写编成的设备是 ToolDevice（GuardedDevice）：type_text / backspace 要转发，改名才会真的打字（11-28 review）。"""

import pytest

pytestmark = pytest.mark.synthetic


def test_tool_device_forwards_typing_to_formation_writer():
    from hiro.produce.formation_menu import tool_device
    from hiro.runtime.guard import GuardedDevice

    class Dev:
        name = "dmm"

        def __init__(self):
            self.typed = []

        def screenshot(self):
            return None

        def tap(self, x, y):
            pass

        def swipe(self, *a, **k):
            pass

        def type_text(self, s):
            self.typed.append(s)

        def backspace(self, n=1):
            self.typed.append(f"<bs{n}>")

    from hiro.runtime.frame import Frame, Screen

    import numpy as np

    class FakeDev:
        def __init__(self, img):
            self._img = img

        def screenshot(self):
            return self._img

    raw = Dev()
    scr = Screen(FakeDev(np.zeros((1280, 720, 3), dtype=np.uint8)), lambda: 0.0)
    scr.frame = Frame(np.zeros((1280, 720, 3), dtype=np.uint8), scr.clock())
    w = tool_device(GuardedDevice(raw, screen=scr))
    assert w.type_text is not None and w.backspace is not None
    w.backspace(3)
    assert scr.frame is None  # 输入后旧观测立即失效
    scr.frame = Frame(np.zeros((1280, 720, 3), dtype=np.uint8), scr.clock())
    w.type_text("Mao Hajime Vo")
    assert scr.frame is None
    assert raw.typed == ["<bs3>", "Mao Hajime Vo"]

    # 危险弹窗开着时：type_text / backspace 必须被拦截且底层零调用
    from hiro.runtime.guard import DangerBlocked

    raw.typed.clear()
    danger_frame = Frame(np.zeros((1280, 720, 3), dtype=np.uint8), scr.clock())
    danger_frame.__dict__["has_dialog"] = True
    danger_frame.__dict__["dialog"] = {"title": "破棄確認", "body": "", "danger": True}
    scr.frame = danger_frame
    with pytest.raises(DangerBlocked):
        GuardedDevice(raw, screen=scr).type_text("x")
    with pytest.raises(DangerBlocked):
        GuardedDevice(raw, screen=scr).backspace(1)
    assert raw.typed == []

    # screen=None 必须失败关闭且零调用
    with pytest.raises(RuntimeError):
        GuardedDevice(raw, screen=None).type_text("x")
    assert raw.typed == []

    class Bare:
        name = "x"

    assert getattr(GuardedDevice(Bare(), screen=scr), "type_text", None) is None  # 不会打字的设备：照旧跳过改名
