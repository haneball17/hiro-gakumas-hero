"""N123（11-30 Windows rc.19 G3r6）：滑回列表顶部时某次滑动被游戏当成长按，打开了回忆详情页（プロデュース振り返り）；
to_top 不查画面，在详情页上滑满 80 次（≈8 分钟没日志），之后读页 0 格、整片扫描作废。现在滑回顶部途中发现进了详情页就点「《」
退回选择页接着滑；退不回来就马上停（不再空滑 8 分钟）。"""

from pathlib import Path

from hiro.produce import memory_picker as mp

import cv2
import numpy as np
import pytest

PICKER = [
    ("キャンセル", 0.9, (150, 1140, 280, 1180)),
    ("決定", 0.9, (440, 1140, 510, 1180)),
    ("編成詳細", 0.9, (300, 1220, 420, 1250)),
]
DETAIL = [
    ("プロデュース振り返り", 0.9, (30, 425, 250, 460)),
    ("プロデュース履歴", 0.9, (515, 500, 695, 530)),
    ("Campus mode!!", 0.9, (125, 490, 300, 515)),
]


class FakePicker:
    """state：picker / detail。滑第 detail_at 次时变成详情页（像长按）；点「《」回选择页（back_works=False 时点了没用）。"""

    def __init__(self, detail_at=3, back_works=True, top_after=6):
        self.state, self.swipes, self.taps = "picker", 0, []
        self.detail_at, self.back_works, self.top_after = detail_at, back_works, top_after
        self.pos = 0  # 选择页滑了几次（到 top_after 后画面不再变 = 到顶）

    def _img(self):
        img = np.full((1280, 720, 3), 250, np.uint8)
        if self.state == "detail":
            img[:] = np.random.default_rng(self.swipes).integers(0, 255, img.shape, np.uint8)  # 详情页能力列表一直在滚
        else:
            img[mp.GRID_Y[0] : mp.GRID_Y[1], mp.GRID_X[0] : mp.GRID_X[1]] = min(self.pos, self.top_after) * 20
        return img

    def shoot(self):
        return self._img()

    def scroll(self, rows=0, **kw):
        self.swipes += 1
        if self.state == "picker":
            if self.swipes == self.detail_at:
                self.state = "detail"
            else:
                self.pos += 1
        return self._img()

    def ocr(self, img):
        return PICKER if self.state == "picker" else DETAIL

    def click(self, x, y):
        self.taps.append((x, y))
        if self.state == "detail" and self.back_works and (x, y) == mp.DETAIL_BACK:
            self.state = "picker"

    def sleep(self, s):
        pass


def test_to_top_backs_out_of_detail_page_and_finishes():
    p = FakePicker(detail_at=3)
    mp.to_top(p)
    assert p.taps == [mp.DETAIL_BACK] and p.state == "picker"
    assert p.swipes < 20  # 退回后接着滑到顶，没有空滑到 80 次


def test_to_top_stops_fast_when_cannot_leave_detail():
    p = FakePicker(detail_at=3, back_works=False)
    with pytest.raises(mp.LeftPicker):
        mp.to_top(p)
    assert p.swipes < 20


def animated_grid():
    img = np.full((1280, 720, 3), 250, np.uint8)
    rng = np.random.default_rng(0)
    for y in (585, 722, 859):
        for x in (35, 255, 475):
            tile = rng.integers(30, 180, (120, 210, 3), np.uint8)
            img[y : y + 120, x : x + 210] = tile
    animated = img.copy()
    grid = animated[mp.GRID_Y[0] : mp.GRID_Y[1], mp.GRID_X[0] : mp.GRID_X[1]]
    grid[grid < 180] += 12
    return img, animated


def test_grid_still_ignores_card_animation_but_not_scroll(monkeypatch):
    img, animated = animated_grid()
    roi = (mp.GRID_X[0], mp.GRID_Y[0], mp.GRID_X[1] - mp.GRID_X[0], mp.GRID_Y[1] - mp.GRID_Y[0])
    assert mp.roi_diff(img, animated, roi) > 2.0  # 旧像素判断会把静止的 SSR 闪光当成滚动
    monkeypatch.setenv("HIRO_SCAN_PIPELINE", "0")
    assert not mp.grid_still(img, animated)
    monkeypatch.setenv("HIRO_SCAN_PIPELINE", "1")
    assert mp.grid_still(img, animated)
    moved = animated.copy()
    moved[560:1040] = np.roll(moved[560:1040], -137, axis=0)
    assert not mp.grid_still(img, moved)


def test_to_top_stops_after_two_stationary_animated_frames(monkeypatch):
    monkeypatch.setenv("HIRO_SCAN_PIPELINE", "1")
    frames = animated_grid()

    class AnimatedPicker(FakePicker):
        def _img(self):
            return frames[self.swipes % 2]

    p = AnimatedPicker(detail_at=999)
    mp.to_top(p)
    assert p.swipes == 2


def test_detail_page_real_frame():
    """实机帧（G3r6 calib/0001-page000.jpg）认成回忆详情页、不是选择页。"""
    from hiro.vision.ocr import ocr_boxes

    f = Path(__file__).with_name("fixtures") / "memory" / "memory-detail-dmm-20261130.jpg"
    if not f.exists():
        pytest.skip(f"没有 {f.name}")
    boxes = ocr_boxes(cv2.imread(str(f)))
    assert mp.detail_open(boxes) and not mp.picker_open(boxes)
