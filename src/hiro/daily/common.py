"""日常任务共用：按钮亮没亮、颜色找点、滚动条、取一帧，以及两个日常专用中断（说明框 / ジュエル框看守、单项超时）。

颜色找点和滚动条是 KAA 同名做法的移植（kotonebot.backend.color.find、kaa.game_ui.elements.scrollbar），不 import KAA / kotonebot。
带颜色的模板匹配（hist_match / find_colored）、只看白色部分的匹配（white_match / find_white）、两张图一样不一样（same）
移植自 kotonebot.backend.image 的 colored=True、kaa.game_ui.WhiteFilter 和 raw find。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass

from hiro.daily_guard import classify_popup
from hiro.vision.ocr import Box
from hiro.vision.ui_templates import PACK, Match, normalize, primary_button_enabled, tpl

import numpy as np

logger = logging.getLogger(__name__)


def enabled(f, m) -> bool | None:
    """主按钮（橙底）亮没亮：True 亮、False 灰、None 认不出（同 KAA GakumasPrimaryButtonPrefab.q(enabled=...)）。测试替身换这一个。"""
    return primary_button_enabled(f.img, m)


def frame(rt, timeout: float = 5.0):
    """取一帧（过检查点和中断层；中断处理过的那一拍不算）。"""
    return rt.wait_until(lambda f: True, timeout)[1]


def _hex(color: str) -> tuple[int, int, int]:
    c = color.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def has_color(img: np.ndarray, color: str, rect: Box, threshold: float = 0.95) -> bool:
    """rect 里有没有接近 color（#RRGGBB）的像素。同 kotonebot color.find：HLS 空间加权距离（H 权重 2、环形），
    除以 √6 归一化，距离 ≤ 1 - threshold 算命中。"""
    import cv2

    crop = normalize(img)[rect.y1 : rect.y2, rect.x1 : rect.x2]
    if crop.size == 0:
        return False
    target = cv2.cvtColor(np.array([[_hex(color)]], np.uint8), cv2.COLOR_RGB2HLS)[0, 0].astype(np.float32)
    hls = cv2.cvtColor(crop, cv2.COLOR_BGR2HLS).astype(np.float32)
    dh = np.abs(hls[..., 0] - target[0])
    dh = np.minimum(dh, 180 - dh) / 90
    dl = np.abs(hls[..., 1] - target[1]) / 255
    ds = np.abs(hls[..., 2] - target[2]) / 255
    dist = np.sqrt((dh * 2) ** 2 + dl**2 + ds**2) / np.sqrt(6)
    return bool((dist <= 1 - threshold).any())


@dataclass(frozen=True)
class Scrollbar:
    """滚动条把手在轨道里的位置（轨道坐标）。position = 把手下沿 / 轨道高，1 表示到底。"""

    thumb_start: int
    thumb_height: int
    track_height: int

    @property
    def position(self) -> float:
        return (self.thumb_start + self.thumb_height) / self.track_height


def scrollbar(img: np.ndarray, rect: tuple[int, int, int, int]) -> Scrollbar | None:
    """rect=(x, y, w, h) 是滚动条轨道。同 KAA analyze_scrollbar_track：灰度 140–142 的像素按行求平均，取最长的连续段当把手；
    把手比轨道 5% 还短（或没有）返回 None。"""
    import cv2

    x, y, w, h = rect
    track = normalize(img)[y : y + h, x : x + w]
    if track.size == 0:
        return None
    gray = cv2.cvtColor(track, cv2.COLOR_BGR2GRAY)
    binary = cv2.inRange(gray, 140, 142)
    bar = cv2.inRange(cv2.reduce(binary, dim=1, rtype=cv2.REDUCE_AVG, dtype=cv2.CV_8U), 100, 255)
    contours, _ = cv2.findContours(bar, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    _, ty, _, th = cv2.boundingRect(max(contours, key=lambda c: cv2.boundingRect(c)[3]))
    if th <= 0 or th < track.shape[0] * 0.05:
        return None
    return Scrollbar(int(ty), int(th), int(track.shape[0]))


def scroll_by(rt, rect: tuple[int, int, int, int], bar: Scrollbar, fraction: float) -> None:
    """拖把手往下 fraction 个轨道高（同 KAA scrollbar.by：0.3 秒拖完）。"""
    x, y, w, _ = rect
    cx, src = x + w // 2, y + bar.thumb_start + bar.thumb_height // 2
    rt.device.swipe(cx, src, cx, src + int(bar.track_height * fraction), duration=0.3)


class Popup:
    """日常专用中断（替代 run_daily 的后台 PopupGuard，判据同 hiro.daily_guard.classify_popup）：
    - 含ジュエル的确认框：马上点「キャンセル」（不等第二拍：任务这一拍可能正要点确认）；
    - 只有「閉じる」的说明框（〜獲得 / お知らせ / リクエスト受け取り 等）：连续 confirm 拍都在才点，转场帧不碰。
    只在 frame.has_dialog（橙黄标题条）时 OCR。on_action(kind, img) 每次动手后回调（run_daily 用来存图）。"""

    streak_exempt = True  # 管「含ジュエル的确认框马上取消」：中断层的连续处理上限（N143）不跳过它

    def __init__(self, on_action: Callable[[str, object], None] | None = None, *, confirm: int = 2):
        self.on_action, self.confirm = on_action, confirm
        self.actions: list[tuple[str, tuple[int, int]]] = []
        self._last, self._hits = None, 0

    def __call__(self, f, rt) -> str | None:
        hit = classify_popup(f.boxes) if f.has_dialog else None
        if hit is None:
            self._last, self._hits = None, 0
            return None
        self._hits = self._hits + 1 if hit == self._last else 1
        self._last = hit
        kind, pos = hit
        if kind != "cancel" and self._hits < self.confirm:
            return None
        rt.device.tap(*pos)
        self.actions.append(hit)
        self._last, self._hits = None, 0
        if self.on_action is not None:
            self.on_action(kind, f.img)
        return "要花钻石的确认框 → 取消" if kind == "cancel" else "说明框 → 关闭"


class PartialStop(Exception):
    """一项做到一半停下（超时、弹窗…）：result 是已经做了的（照样报给人看），这一项算失败（CodeRabbit #197）。
    stop_all：画面可能还停在框 / 结果页上（关不掉、没确认回到安全页面），后面的项都不跑，交给人（CodeRabbit #197 / #198）。"""

    def __init__(self, result: str, reason: str, *, stop_all: bool = False):
        super().__init__(reason)
        self.result, self.reason, self.stop_all = result, reason, stop_all


class DialogStuck(Exception):
    """点了「キャンセル」框还在（没读到按钮 / 点了没反应）：不能接着点别的格子（下一格会读到这个旧框，买错东西），
    整个日常停下（stop_all），交给人（CodeRabbit #197 / #198）。"""

    stop_all = True


class TaskTimeout(Exception):
    """日常单项超过时限（Deadline 抛）。"""


class Deadline:
    """日常专用中断：每拍看一眼，超过 seconds 就抛 TaskTimeout（替代 run_daily 靠 kotonebot flow 的打断）。start() 每项开头调。"""

    def __init__(self, seconds: float, clock: Callable[[], float]):
        self.seconds, self.clock = seconds, clock
        self.t0 = clock()

    def start(self) -> None:
        self.t0 = self.clock()

    def __call__(self, f, rt) -> str | None:
        if self.clock() - self.t0 > self.seconds:
            raise TaskTimeout(f"超时 {self.seconds:.0f}s")
        return None


# ---------------------------------------------------------------- 匹配小工具


def find_all(f, name: str) -> list[Match]:
    """模板在这一帧的所有命中（同 KAA find_all）。测试替身换这一个函数。"""
    return tpl(name).find_all(f.img)


def hist_match(roi: np.ndarray, template: np.ndarray, threshold: float = 0.9) -> bool:
    """两张同尺寸 BGR 图颜色像不像：上中下三段各算 8x8x8 颜色直方图的相关系数，平均 ≥ threshold（同 kotonebot hist_match）。"""
    import cv2

    if roi.shape != template.shape:
        return False
    h = roi.shape[0] // 3
    score = 0.0
    for a, b in ((roi[:h], template[:h]), (roi[h : 2 * h], template[h : 2 * h]), (roi[2 * h :], template[2 * h :])):
        ha = cv2.calcHist([a], [0, 1, 2], None, [8, 8, 8], [0, 256, 0, 256, 0, 256])
        hb = cv2.calcHist([b], [0, 1, 2], None, [8, 8, 8], [0, 256, 0, 256, 0, 256])
        cv2.normalize(ha, ha)
        cv2.normalize(hb, hb)
        score += cv2.compareHist(ha, hb, cv2.HISTCMP_CORREL)
    return score / 3 >= threshold


def template_bgr(name: str) -> np.ndarray:
    """素材包里模板的彩色原图（ui_templates 只存灰度用的那份）。"""
    import cv2

    img = cv2.imread(str(PACK / tpl(name).file), cv2.IMREAD_COLOR)
    if img is None:
        raise FileNotFoundError(PACK / tpl(name).file)
    return img


def find_colored(f, name: str) -> Match | None:
    """灰度命中里颜色也对的第一个（同 KAA .q(colored=True)：勾选框没勾 / 勾上了灰度几乎一样，只能看颜色）。"""
    img, color = normalize(f.img), template_bgr(name)
    for m in tpl(name).find_all(f.img):
        x1, y1, x2, y2 = m.rect
        if hist_match(img[y1:y2, x1:x2], color):
            return m
    return None


WHITE_LOW, WHITE_HIGH = (0, 0, 200), (180, 30, 255)  # 同 KAA WhiteFilter（HSV）


def white_match(img: np.ndarray, template: np.ndarray, *, threshold: float = 0.7) -> Match | None:
    """只看白色部分匹配（图标是白色镂空、底色会变的按钮，如考试 / 竞赛的 SKIP）：画面和模板都先取 HSV 白色掩码再匹配。"""
    from hiro.vision.ocr import Box as _Box

    import cv2

    def mask(x):
        return cv2.inRange(cv2.cvtColor(x, cv2.COLOR_BGR2HSV), np.array(WHITE_LOW), np.array(WHITE_HIGH))

    screen, t = mask(img), mask(template)
    th, tw = t.shape[:2]
    if screen.shape[0] < th or screen.shape[1] < tw or not t.any() or not screen.any():
        return None
    res = cv2.matchTemplate(screen, t, cv2.TM_CCOEFF_NORMED)
    _, score, _, (x, y) = cv2.minMaxLoc(res)
    return Match(_Box(x, y, x + tw, y + th), float(score)) if score >= threshold else None


def find_white(f, name: str, *, threshold: float = 0.7) -> Match | None:
    return white_match(normalize(f.img), template_bgr(name), threshold=threshold)


def same(a: np.ndarray, b: np.ndarray, threshold: float = 0.95) -> bool:
    """两张同尺寸图是不是同一张（灰度相关 ≥ threshold，同 kotonebot raw image.find(a, b)）。"""
    import cv2

    if a.shape != b.shape:
        return False
    ga, gb = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY), cv2.cvtColor(b, cv2.COLOR_BGR2GRAY)
    return float(cv2.matchTemplate(ga, gb, cv2.TM_CCOEFF_NORMED).max()) >= threshold
