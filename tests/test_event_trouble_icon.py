"""事件选项的「トラブル追加」角标：SIMD 把左边的图标读成「国」连进同一框（「国トラブル追加」x 504 起，event/outing-00125、
study-00100 / 00145、dmm qualifydmm1 00161、qualifydmm2 00199），框左缘不到 BADGE_X（520），整框被丢、trouble=False。
按文字主体重算左缘。替身 OCR，不靠截图，CI 上也跑。"""

from hiro.vision import event

import numpy as np


def test_strip_badge_icon_moves_left_edge_to_text_body():
    t, b = event._strip_badge_icon("国トラブル追加", (504, 746, 660, 775))
    assert t == "トラブル追加" and b[0] >= event.BADGE_X and b[1:] == (746, 660, 775)


def test_strip_badge_icon_keeps_other_boxes():
    assert event._strip_badge_icon("トラブル追加", (537, 751, 658, 775)) == ("トラブル追加", (537, 751, 658, 775))
    assert event._strip_badge_icon("-50", (611, 648, 658, 672)) == ("-50", (611, 648, 658, 672))


def test_trouble_badge_with_icon_glyph_flags_row(monkeypatch):
    x0, y0 = event.REGION[:2]
    # outing-00125 的 SIMD 实测框（整帧坐标），替身按裁出区域的相对坐标给
    fake = [("情報を集めましょう", (96, 682, 381, 715)), ("国トラブル追加", (504, 746, 660, 775)),
            ("見た目とは限りません", (96, 783, 417, 815)), ("トレーナーを頼りましょう", (93, 884, 479, 918))]  # fmt: skip
    monkeypatch.setattr(
        event,
        "ocr_boxes",
        lambda img, *a, **k: [(t, 1.0, (b[0] - x0, b[1] - y0, b[2] - x0, b[3] - y0)) for t, b in fake],
    )
    r = event.read_event_choices(np.zeros((1280, 720, 3), np.uint8))
    assert [c["trouble"] for c in r["choices"]] == [False, True, False]


def test_strip_badge_icon_leaves_long_sentences():
    # 正文长句里的「トラブル」不是角标（drink-effect-detail「…カードやトラブルによる…」）：图标字只有一个，前面超过 2 个字不动
    t, b = "スキルカードやトラブルによる効果", (120, 700, 600, 730)
    assert event._strip_badge_icon(t, b) == (t, b)
