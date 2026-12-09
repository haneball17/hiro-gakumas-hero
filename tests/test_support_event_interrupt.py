"""本战/育成「サポートイベント効果」只有 OK 的说明弹窗由中断层自动点掉；含危险/取消字样或非目标框不点。"""

from types import SimpleNamespace
from typing import NamedTuple

from hiro.runtime import interrupts


class _Pt(NamedTuple):
    x: int
    y: int


def _t(text: str, x: int, y: int):
    return SimpleNamespace(text=text, conf=0.99, rect=SimpleNamespace(center=_Pt(x, y)))


def _rt(t: float = 10.0):
    taps = []
    dev = SimpleNamespace(tap=lambda x, y: taps.append((x, y)))
    rt = SimpleNamespace(device=dev, clock=lambda: t, sleep=lambda s: None)
    return rt, taps


def test_support_event_info_taps_ok_and_debounces():
    rt, taps = _rt(10.0)
    frame = SimpleNamespace(
        has_dialog=True,
        dialog={
            "kind": "other",
            "title": "サポートイベント効果",
            "body": "効果は発揮されませんでした。",
            "danger": False,
            "y": 936,
        },
        texts=[_t("サポートイベント効果", 218, 935), _t("X", 270, 1159), _t("OK", 381, 1160)],
    )
    assert interrupts.support_event_info(frame, rt) == "サポートイベント効果：点 OK"
    assert taps == [(381, 1160)]
    # 1.5s 内防抖不重复点
    assert interrupts.support_event_info(frame, rt) == "サポートイベント効果：刚点过 OK，等框关"
    assert taps == [(381, 1160)]


def test_support_event_info_accepts_ocr_0k():
    rt, taps = _rt(20.0)
    frame = SimpleNamespace(
        has_dialog=True,
        dialog={"kind": "other", "title": "サポートイベント効果", "body": "...", "danger": False, "y": 936},
        texts=[_t("サポートイベント効果", 218, 935), _t("×0K", 360, 1160)],
    )
    assert interrupts.support_event_info(frame, rt) == "サポートイベント効果：点 OK"
    assert taps == [(360, 1160)]


def test_support_event_info_rejects_danger_block_words_and_missing_ok():
    rt, taps = _rt(30.0)
    base = {
        "has_dialog": True,
        "dialog": {"kind": "other", "title": "サポートイベント効果", "body": "...", "danger": False, "y": 936},
    }
    # 含 キャンセル / ジュエル / 決定 等拦阻词：不点
    for word in ("キャンセル", "ジュエル", "決定", "使う"):
        f = SimpleNamespace(**base, texts=[_t(word, 200, 1160), _t("OK", 381, 1160)])
        assert interrupts.support_event_info(f, rt) is None
    # danger=True：不点
    f_danger = SimpleNamespace(
        has_dialog=True,
        dialog={"kind": "other", "title": "サポートイベント効果", "body": "...", "danger": True, "y": 936},
        texts=[_t("OK", 381, 1160)],
    )
    assert interrupts.support_event_info(f_danger, rt) is None
    # 没有 OK 按钮：不点
    f_no_ok = SimpleNamespace(**base, texts=[_t("サポートイベント効果", 218, 935)])
    assert interrupts.support_event_info(f_no_ok, rt) is None
    assert taps == []
