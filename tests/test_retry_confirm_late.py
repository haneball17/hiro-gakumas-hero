"""第二十局 04:06：点「再挑戦」后确认框 6 秒后才弹，旧逻辑窗口过了就当成已再挑戦，没点「決定」。"""

from types import SimpleNamespace as NS

import hiro.produce.hif as hif
from hiro.produce.hif import HifCore
from hiro.vision.ocr import Box, Text


def b(text, y):
    return Text(text, Box(490, y - 10, 510, y + 10))


DIALOG = [b("再挑戦確認", 420), b("再挑戦チケットを消費して、試験に再挑戦しますか？", 650), b("本日あと1回無料", 940),
          b("✕キャンセル", 1160), b("決定", 1160)]  # fmt: skip


def test_late_confirm_dialog_is_pressed(monkeypatch):
    clock = {"t": 0.0}
    calls = {"n": 0}
    clicks = []

    def ocr_():
        calls["n"] += 1
        if clicks and len(clicks) >= 2:
            return [b("敗退", 300)]  # 点了「決定」后确认框关闭（执行 b672e72 会核对确认框关没关）
        return DIALOG if clock["t"] >= 8.0 else [b("敗退", 300)]  # 8 秒后才弹

    monkeypatch.setattr(hif, "screen_texts", lambda *a, **k: ocr_())
    monkeypatch.setattr(hif, "device", NS(click=lambda *r: clicks.append(r), screenshot=lambda: None))
    monkeypatch.setattr(hif, "sleep", lambda s: clock.__setitem__("t", clock["t"] + s))
    monkeypatch.setattr(hif.time, "monotonic", lambda: clock["t"])
    st = HifCore.__new__(HifCore)
    st._retries_so_far = lambda label: 0
    st.s = NS(note=lambda *a: None)
    kind = st._click_retry("r2", b("再挑戦", 1160), [b("再挑戦", 1160), b("本日あと1回無料", 940)])
    assert kind == "free"
    assert len(clicks) == 2 and clicks[1][1] == 1160  # 第 2 下点的是确认框「決定」


def test_no_confirm_dialog_on_result_page_is_not_a_retry(monkeypatch):
    """12-10 第 75 张（初 LEGEND）：这一局的再挑戦次数用完，结算页「再挑戦」按钮变灰，点了不弹确认框。原来等满 15s 一次「決定」
    都没点也当成免费再挑戦，初不核对重开，停在不合格页 180s 停机。现在：还在结算页 → 没再挑戦（None）。"""
    clock = {"t": 0.0}
    clicks = []
    notes = []
    result_page = [b("不合格", 160), b("再挑戦", 1132), b("次へ", 1132)]
    monkeypatch.setattr(hif, "screen_texts", lambda *a, **k: result_page)
    monkeypatch.setattr(hif, "device", NS(click=lambda *r: clicks.append(r), screenshot=lambda: None))
    monkeypatch.setattr(hif, "sleep", lambda s: clock.__setitem__("t", clock["t"] + s))
    monkeypatch.setattr(hif.time, "monotonic", lambda: clock["t"])
    st = HifCore.__new__(HifCore)
    st._retries_so_far = lambda label: 2
    st.s = NS(note=notes.append)
    assert st._click_retry("hajime-final", b("再挑戦", 1132), result_page) is None
    assert len(clicks) == 1  # 只点了「再挑戦」本身，没点别的
    assert st._retry_pending is None and any("没弹确认框" in n for n in notes)


def test_no_confirm_dialog_but_page_left_keeps_old_behavior(monkeypatch):
    """没弹确认框、但已经离开结算页（没有「再挑戦」按钮了）：照旧当成再挑戦（考试可能直接重开），交给调用方核对。"""
    clock = {"t": 0.0}
    monkeypatch.setattr(hif, "screen_texts", lambda *a, **k: [b("ターン", 300)])
    monkeypatch.setattr(hif, "device", NS(click=lambda *r: None, screenshot=lambda: None))
    monkeypatch.setattr(hif, "sleep", lambda s: clock.__setitem__("t", clock["t"] + s))
    monkeypatch.setattr(hif.time, "monotonic", lambda: clock["t"])
    st = HifCore.__new__(HifCore)
    st._retries_so_far = lambda label: 0
    st.s = NS(note=lambda *a: None)
    assert st._click_retry("hajime-final", b("再挑戦", 1132), [b("再挑戦", 1132)]) == "free"
