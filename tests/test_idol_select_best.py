"""偶像一览找卡：同一列里同一张卡有好几个窗口都过线时，取距离最小（对得最齐）的那个，不取第一个过线的。
11-25：十王星南「Our Chant」在第 2 行第 4 列，y=704 的窗口（一半盖着第 1 行的花海咲季）距离 11.8 先过了线，
点它的中心落在花海咲季上，第 1 步选了 5 次都不对、退出。"""

import os
from pathlib import Path

from hiro.produce import idol_select
from hiro.vision import idols
from hiro.vision.ui_templates import box

import numpy as np
import pytest


@pytest.mark.synthetic
def test_find_on_page_takes_best_aligned_window(monkeypatch):
    _x0, y0, _w, _h = box("Produce.BoxIdolOverviewIdols").xywh
    x_col4 = idol_select.COLS[3]
    best_y = y0 + 232  # 第 2 行对齐的位置

    def query_margin(crop):
        # 用裁剪图左上角像素编码出 (x, y)：只有第 4 列有这张卡，离对齐位置越远距离越大
        col, y = int(crop[0, 0, 0]), int(crop[0, 0, 1]) * 8
        if col != 4:
            return None
        d = 4.0 + abs(y - best_y) / 12
        return ("i_card-skin-jsna-3-006_1.png", d, d + 5)

    img = np.zeros((1280, 720, 3), np.uint8)
    for i, x in enumerate(idol_select.COLS):
        for y in range(0, 1280, 1):
            img[y, x, 0], img[y, x, 1] = i + 1, min(255, y // 8)
    monkeypatch.setattr(idols, "query_margin", query_margin)
    hit = idol_select.find_on_page(img, "i_card-jsna-3-006")
    assert hit is not None and hit.x1 == x_col4
    assert abs(hit.y1 - best_y) <= idol_select.ROW_STEP  # 不是最上面那个刚过线的窗口


def test_find_on_page_real_frame_row2():
    path = (
        Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures"))
        / "pages"
        / "idol-overview-jsna-3-006-row2.jpg"
    )
    if not path.exists() or not idols._db()[0]:
        pytest.skip("需要实机截图 pages/idol-overview-jsna-3-006-row2.jpg 和偶像卡图库")
    import cv2

    img = cv2.imread(str(path))
    hit = idol_select.find_on_page(img, "i_card-jsna-3-006")
    assert hit is not None and hit.x1 == idol_select.COLS[3]
    assert (
        abs(hit.y1 - 800) <= idol_select.ROW_STEP
    )  # 对齐第 2 行（离线实测最佳 y=800 距离 4.0；y=704 那个 11.8 盖着第 1 行）


@pytest.mark.synthetic
def test_find_on_page_sure_skips_near_tie(monkeypatch):
    """N253：sure 时距离过了线、但只比别的卡近一点（哪张都不太像）的格不算命中；够近的（< SURE_HIT）不看领先多少。不 sure 照旧。"""
    img = np.zeros((1280, 720, 3), np.uint8)
    monkeypatch.setattr(idols, "query_margin", lambda crop: ("i_card-skin-hrnm-1-001_0.png", 11.6, 11.9))
    assert idol_select.find_on_page(img, "i_card-hrnm-1-001", sure=True) is None
    assert idol_select.find_on_page(img, "i_card-hrnm-1-001") is not None
    monkeypatch.setattr(idols, "query_margin", lambda crop: ("i_card-skin-hrnm-1-001_0.png", 10.0, 13.0))
    assert idol_select.find_on_page(img, "i_card-hrnm-1-001", sure=True) is not None
    monkeypatch.setattr(idols, "query_margin", lambda crop: ("i_card-skin-hrnm-1-001_0.png", 5.0, 5.5))
    assert idol_select.find_on_page(img, "i_card-hrnm-1-001", sure=True) is not None


def _pages_locate(monkeypatch, pages):
    """locate 逐页：pages[i] 是第 i 页 query_margin 的返回（每格一样）；翻到最后一页画面不变 = 到底。"""
    state = {"page": 0}

    def shoot():
        img = np.zeros((1280, 720, 3), np.uint8)
        img[0, 0, 0] = state["page"]  # 不在判到底的取样区里：只靠 page 编号区分
        img[600, 42, 0] = min(state["page"], len(pages) - 1) + 1
        return img

    def swipe(x1, y1, x2, y2, d):
        if y2 < y1:  # 上滑翻下一页；下拉回顶
            state["page"] = min(state["page"] + 1, len(pages) - 1)
        else:
            state["page"] = 0

    monkeypatch.setattr(idols, "query_margin", lambda crop: pages[state["page"]])
    monkeypatch.setattr(idol_select, "has_image", lambda skin: True)
    hit = idol_select.locate("i_card-hrnm-1-001", shoot=shoot, swipe=swipe, sleep=lambda s: None)
    return hit, state["page"]


def test_locate_skips_near_tie_until_sure_hit_further_down(monkeypatch):
    """N253：第 1 页只有分不出的近似平局，第 3 页有确定的命中 → 不点第 1 页，翻到第 3 页。"""
    other = ("i_card-skin-ttmr-3-009_1.png", 13.0, 13.5)
    tie = ("i_card-skin-hrnm-1-001_0.png", 11.6, 11.9)
    sure = ("i_card-skin-hrnm-1-001_0.png", 5.4, 9.9)
    hit, page = _pages_locate(monkeypatch, [tie, other, sure, other])
    assert hit is not None and page == 2


def test_locate_falls_back_to_near_tie_when_no_sure_hit(monkeypatch):
    """盖着锁图标的卡只有近似平局（实测 11.3、领先约 1.0）：第一遍翻到底没有确定的，回顶部放宽再找就点它，不掉进按名字找。"""
    other = ("i_card-skin-ttmr-3-009_1.png", 13.0, 13.5)
    tie = ("i_card-skin-hrnm-1-001_0.png", 11.3, 12.3)
    hit, page = _pages_locate(monkeypatch, [other, tie, other])
    assert hit is not None and page == 1


def _page(name):
    path = Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures")) / "pages" / name
    if not path.exists() or not idols._db()[0]:
        pytest.skip(f"需要实机截图 pages/{name} 和偶像卡图库")
    import cv2

    return cv2.imread(str(path))


def test_find_on_page_real_frame_no_target_near_tie():
    """12-06 Windows 第 32 张找【初心】姫崎莉波时的一屏（没有莉波）。实机原始帧里第 3 列第 2 行【雪解けに】月村手毬那格莉波
    11.6、领先 0.3 被误点；存成 JPEG 后那格变成 13.5，原规则也不命中，所以红→绿用同一帧里的另一格断言：找 fktn-1-001 时
    第 1 列 y≈768 那格原规则误命中（11.0、领先 0.22），其实是 fktn-3-011（确定命中）。"""
    img = _page("idol-overview-want-hrnm-1-001-no-target-20261206.jpg")
    assert idol_select.find_on_page(img, "i_card-hrnm-1-001", sure=True) is None
    loose = idol_select.find_on_page(img, "i_card-fktn-1-001")
    if loose is None:
        pytest.skip("图库和本机不同：原规则在这一帧上不误命中 fktn-1-001")
    assert loose.x1 == idol_select.COLS[0]
    assert idol_select.find_on_page(img, "i_card-fktn-1-001", sure=True) is None
    real = idol_select.find_on_page(img, "i_card-fktn-3-011", sure=True)
    assert real is not None and real.x1 == idol_select.COLS[0] and abs(real.y1 - loose.y1) < idol_select.CARD_H // 2


def test_find_on_page_real_frame_hrnm_1_001():
    img = _page("idol-overview-hrnm-1-001-row1-20261206.jpg")
    hit = idol_select.find_on_page(img, "i_card-hrnm-1-001", sure=True)
    assert hit is not None and hit.x1 == idol_select.COLS[0] and abs(hit.y1 - 768) <= idol_select.ROW_STEP
