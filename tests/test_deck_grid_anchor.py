"""牌组一览卡格的行锚点：滑到底那一屏第一个落在列网格上的「字母」是效果图标的误检时，不能拿它定行网格。

12-03 千奈 H.I.F 本战（DMM，job 20261203-192818-071c）：18 张的一览滑到底后，(277, 583) 的误检恰好落在第 2 列上（卡格 y=459），
被当成第一行，真正的三行（卡格 y=492 / 645 / 800）都差 33 像素被「不在网格行上」丢掉，这一屏只认出 1 张、整行丢弃后 0 张；
三次读牌都拼不全，牌组没记账，R1 / R2 搜索一步都没开。下面的字母坐标是那两帧 _marks 的实测输出（截图不进仓库）。
"""

import hiro  # noqa: F401
from hiro.vision import deck

import numpy as np

# 首屏：第 1–3 行整行可见（第 4 行露一半，卡格出视口）
TOP_MARKS = [(212, 438), (372, 439), (533, 480), (548, 480), (58, 527), (110, 529), (271, 529), (380, 527), (432, 529),
             (592, 529), (212, 633), (111, 684), (272, 684), (380, 680), (432, 684), (593, 684), (51, 824), (66, 824),
             (212, 824), (254, 815), (277, 804), (111, 837), (272, 837), (432, 837), (540, 833), (593, 837), (219, 912),
             (212, 977)]  # fmt: skip
# 滑到底：第 2 行只露下半（卡格出视口），第 3–5 行整行可见（4 + 4 + 2 张）；(277, 583) 是误检
BOTTOM_MARKS = [(212, 413), (111, 463), (272, 463), (380, 460), (432, 463), (593, 463), (51, 603), (66, 603), (212, 603),
                (254, 595), (277, 583), (111, 616), (272, 616), (432, 616), (540, 613), (593, 616), (219, 691), (111, 770),
                (212, 756), (272, 770), (432, 770), (593, 770), (212, 835), (227, 835), (111, 923), (272, 923)]  # fmt: skip


class _Card:
    _id, name = "p_card-x", "x"


def _grid(monkeypatch, marks):
    monkeypatch.setattr(deck, "_marks", lambda img, region: marks)
    monkeypatch.setattr(deck, "match_grid_card", lambda crop: _Card())
    monkeypatch.setattr(deck, "_plus", lambda cell: 0)
    monkeypatch.setattr(deck, "_customized", lambda cell: False)
    img = np.full((1280, 720, 3), 230, np.uint8)
    cards = deck._left_filled_rows(deck.read_card_grid(img, deck.LIST_VIEW, "list"))
    return [(c["row"], c["col"], c["rect"][1]) for c in cards]


def test_bottom_screen_ignores_stray_mark_that_lands_on_a_column(monkeypatch):
    got = _grid(monkeypatch, BOTTOM_MARKS)
    assert [(r, c) for r, c, _ in got] == [
        (0, 0),
        (0, 1),
        (0, 2),
        (0, 3),
        (1, 0),
        (1, 1),
        (1, 2),
        (1, 3),
        (2, 0),
        (2, 1),
    ]
    assert sorted({y for _, _, y in got}) == [492, 646, 799]


def test_top_screen_unchanged(monkeypatch):
    got = _grid(monkeypatch, TOP_MARKS)
    assert len(got) == 12 and [r for r, _, _ in got] == [0] * 4 + [1] * 4 + [2] * 4
