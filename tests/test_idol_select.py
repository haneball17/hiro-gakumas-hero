"""编成第 1 步选偶像：hiro.vision.idols（偶像卡图库，和 KAA idols 库同一套描述子）+ hiro.produce.idol_select（翻页找卡）。
和 KAA idols_db 的对照（120 张，第一名和距离全一致）在 （作者本机，未发布）。"""

from hiro.produce import idol_select
from hiro.vision import idols
from hiro.vision.ui_templates import box

import cv2
import numpy as np
import pytest

pytestmark = pytest.mark.skipif(
    not idols._db()[0], reason="没有偶像卡图（KAA 公开数据 idol_cards/，HIRO_KAA_GAME_DATA）"
)


def _card(key):
    return cv2.imread(str(idols._idol_dir() / key))


def test_query_finds_itself():
    key = idols._db()[0][7]
    hit = idols.query(_card(key))
    assert hit is not None and hit[0] == key and hit[1] < 1e-3


def _overview(key, col=1):
    """合成一屏偶像一览：key 那张卡贴在第 col 列第一行，其余空白。"""
    img = np.full((1280, 720, 3), 235, np.uint8)
    _x0, y0, _w, _h = box("Produce.BoxIdolOverviewIdols").xywh
    x = idol_select.COLS[col]
    img[y0 : y0 + idol_select.CARD_H, x : x + idol_select.CARD_W] = cv2.resize(
        _card(key), (idol_select.CARD_W, idol_select.CARD_H)
    )
    return img


def test_locate_finds_card_without_scrolling():
    key = idols._db()[0][20]
    skin = key.rsplit("_", 1)[0]
    swipes = []
    hit = idol_select.locate(
        skin, shoot=lambda: _overview(key), swipe=lambda *a: swipes.append(a), sleep=lambda s: None
    )
    assert hit is not None and hit.x1 == idol_select.COLS[1]
    assert swipes == []  # 一览打开就在最上面：不回顶、第一屏就找到（11-27 用户）


def test_locate_gives_up_at_list_end(monkeypatch):
    monkeypatch.setattr(
        idol_select, "has_image", lambda skin: True
    )  # 按图找的路径（图库没图的另见 test_idol_select_by_name）
    blank = np.full((1280, 720, 3), 235, np.uint8)
    swipes = []
    assert (
        idol_select.locate(
            "i_card-skin-none-0-000", shoot=lambda: blank, swipe=lambda *a: swipes.append(a), sleep=lambda s: None
        )
        is None
    )
    # 第二屏和第一屏一样：只有一屏或打开时就在底，分不清，回顶再翻一遍（CodeRabbit #211）；回顶拉一下画面不变 = 已在顶
    assert len(swipes) == 1 + 1 + 1


def test_locate_opened_at_bottom_finds_card_above():
    """打开时就停在底部（第一次上滑画面不变），目标在上面：回顶后找到。"""
    key = idols._db()[0][20]
    skin = key.rsplit("_", 1)[0]
    blank = np.full((1280, 720, 3), 235, np.uint8)
    state = {"top": False}

    def swipe(x1, y1, x2, y2, d):
        if y2 > y1:
            state["top"] = True

    hit = idol_select.locate(skin, shoot=lambda: _overview(key) if state["top"] else blank, swipe=swipe,
                             sleep=lambda s: None)  # fmt: skip
    assert hit is not None


def test_locate_back_to_top_when_not_found_below():
    """打开时不在顶上（目标在上面）：往下翻到底没有，回顶部再找一遍。"""
    key = idols._db()[0][20]
    skin = key.rsplit("_", 1)[0]
    blank = np.full((1280, 720, 3), 235, np.uint8)
    other = blank.copy()
    other[600:620] = 0  # 和 blank 不同的一屏（在偶像列表框里）
    state = {"top": False, "shots": 0}
    screens = [other, blank, blank]

    def shoot():
        if state["top"]:
            return _overview(key)
        state["shots"] += 1
        return screens[min(state["shots"] - 1, 2)]

    swipes = []

    def swipe(x1, y1, x2, y2, d):
        swipes.append((y1, y2))
        if y2 > y1:  # 往下拉 = 回顶
            state["top"] = True

    hit = idol_select.locate(skin, shoot=shoot, swipe=swipe, sleep=lambda s: None)
    assert hit is not None
    assert sum(1 for y1, y2 in swipes if y2 > y1) == 2  # 第一下回到顶（画面变了），第二下画面不变 = 到顶


def test_go_top_pulls_until_screen_stops_changing():
    """CodeRabbit #418：第一遍只认确定的命中（N253），顶部的锁卡要靠回顶后第二遍；固定拉 8 下在卡多的账号回不到顶。
    改成拉到画面不变为止（上限 MAX_PAGES）：离顶 15 下也能回去、找到顶上的卡。"""
    key = idols._db()[0][20]
    skin = key.rsplit("_", 1)[0]
    state = {"pos": 15, "bottom_seen": False}

    def screen(pos):
        img = np.full((1280, 720, 3), 235, np.uint8)
        img[600:620, 100 + pos * 10 : 110 + pos * 10] = 0  # 每个位置画面不同（在偶像列表框里）
        return img

    def shoot():
        return _overview(key) if state["pos"] == 0 else screen(state["pos"])

    def swipe(x1, y1, x2, y2, d):
        if y2 > y1:
            state["pos"] = max(0, state["pos"] - 1)  # 往下拉 = 往顶部走一下

    hit = idol_select.locate(skin, shoot=shoot, swipe=swipe, sleep=lambda s: None)
    assert hit is not None and state["pos"] == 0
