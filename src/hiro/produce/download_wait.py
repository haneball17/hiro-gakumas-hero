"""游戏资源下载页（「データダウンロード中 12.53%」+ 右下 NOW LOADING）上等它下完（N288，12-08 MuMu 新装实机）。

新装的模拟器 / 客户端下完基础数据后，第一次进アイドル、编成等菜单游戏还要再下资源，期间整屏是这一页。
扫偶像卡、编成菜单原来只等几秒，就报「没进到偶像详情页」「游戏不在首页」。这里给这些导航等待用：
看到下载页就隔 POLL_S 秒再看，百分比在动就一直等；不动 STALL_POLLS 次（约 3 分钟）或总共 MAX_POLLS 次（约 30 分钟）
就不再等，交回调用方照原来的样子处理（报原来的错），不会卡死。下载页上什么都不点。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable

logger = logging.getLogger(__name__)

DOWNLOAD_WORDS = ("ダウンロード中",)  # 同 hiro.runtime.loop.DOWNLOAD_WORDS
POLL_S = 3.0
STALL_POLLS = 60  # 百分比不动这么多次（约 3 分钟）就不等了
MAX_POLLS = 600  # 总共最多等这么多次（约 30 分钟）


def is_download(texts: Iterable[str]) -> bool:
    return any(w in t.replace(" ", "") for t in texts for w in DOWNLOAD_WORDS)


def _now_loading(t: str) -> bool:
    return "NOWLOADING" in t.upper().replace(" ", "").replace(".", "").replace("…", "")


def is_loading(texts: Iterable[str]) -> bool:
    """下载页（データダウンロード中）或普通读取页（右下 NOW LOADING，没有百分比）。N293（12-09 Mac 5d09）：扫完偶像卡点首页后
    游戏在读取，编成菜单只等约 6 秒就报「游戏不在首页」；OCR 常读成「NoW LOAdING..」，比较前去空格、点、统一大写。"""
    texts = list(texts)
    return is_download(texts) or any(_now_loading(t) for t in texts)


def percent(texts: Iterable[str]) -> float | None:
    """下载页上的「12.53%」；不是下载页 / 读不到返回 None。"""
    texts = [t.replace(" ", "") for t in texts]
    if not is_download(texts):
        return None
    for t in texts:
        m = re.fullmatch(r"(\d{1,3})(?:[.,](\d{1,2}))?%", t)
        if m and float(f"{m.group(1)}.{m.group(2) or 0}") <= 100:
            return float(f"{m.group(1)}.{m.group(2) or 0}")
        # 游戏写成两位小数（12.53%）；OCR 常把小数点读丢（12-08 MuMu 实机帧读成「1253%」）：按最后两位是小数
        m = re.fullmatch(r"(\d{3,5})%", t)
        if m and (v := int(m.group(1)) / 100) <= 100:
            return v
    return None


class Budget:
    """一次导航（一个编成菜单对象 / 一次 wait_marks）里所有等下载共用的额度（#504 review：原来上限按单次调用算，
    调用方重试几次就从头等几次，「一直 12.53%」能等 18 分钟、读数在动时最坏几小时）。
    有进展只认百分比比见过的最高还高（OCR 在 12.53 / 12.58 之间来回读不算在动）。"""

    def __init__(self) -> None:
        self.polls = 0  # 总共等了几次
        self.stall = 0  # 连续几次没有新高
        self.best: float | None = None

    @property
    def spent(self) -> bool:
        return self.stall >= STALL_POLLS or self.polls >= MAX_POLLS

    def see(self, p: float | None) -> None:
        if p is not None and (self.best is None or p > self.best):
            self.best, self.stall = p, 0
        else:
            self.stall += 1


def wait_out(shoot: Callable[[], object], read: Callable[[object], list[str]], sleep: Callable[[float], None],
             img=None, texts: list[str] | None = None, budget: Budget | None = None) -> tuple[object, list[str]]:  # fmt: skip
    """当前画面是下载页就等到不是（或额度用完）；返回最后一帧和它的字。不是下载页原样返回。
    budget 给了就和别的调用共用额度（用完了就不再等，原样返回这一帧）。"""
    budget = budget if budget is not None else Budget()
    if img is None:
        img = shoot()
    if texts is None:
        texts = read(img)
    if not is_loading(texts) or budget.spent:
        return img, texts
    if (p0 := percent(texts)) is not None and (budget.best is None or p0 > budget.best):
        budget.best = p0  # 起点：只记新高，不动「连续没进展」计数（#518 review：原来每次进来都清零，读取页没有百分比、额度等于不共用）
    logger.info("游戏在%s，等它完", f"下载资源（{budget.best}%）" if is_download(texts) else "读取（NOW LOADING）")
    while not budget.spent:
        sleep(POLL_S)
        budget.polls += 1
        img = shoot()
        texts = read(img)
        if not is_loading(texts):
            logger.info("下载 / 读取完了，接着走")
            budget.stall = 0  # 这一段真读完了，算进展：下一段读取页重新计「连续没进展」（总上限 MAX_POLLS 照旧）
            return img, texts
        budget.see(percent(texts))
    if budget.best is not None:
        logger.warning("资源下载等不动了（最高 %s%%，等了 %d 次），不再等", budget.best, budget.polls)
    else:
        logger.warning("读取页（NOW LOADING）等了 %d 次还没过去，不再等", budget.polls)
    return img, texts


def wait_marks(shoot: Callable[[], object], ocr: Callable[[object], list], marks: tuple[str, ...], *,
               sleep: Callable[[float], None], tries: int = 8, gap: float = 0.8,
               seen: Callable[[object, Callable[[object], list]], bool] | None = None) -> bool:  # fmt: skip
    """等画面上出现 marks 里的字（扫偶像卡进详情页 / 一览用）：下载页的帧先 wait_out 等完、不占 tries，下载额度整次共用。
    seen(img, ocr) 给了就用它判（带放大读一块的那种）；传进去的 ocr 对同一帧只读一次（#504 review：原来判下载页、判页面各读一遍）。"""
    budget = Budget()
    cache: dict[int, list] = {}

    def cached(img):
        if id(img) not in cache:
            cache.clear()
            cache[id(img)] = ocr(img)
        return cache[id(img)]

    def read(img):
        return [t for t, *_ in cached(img)]

    for _ in range(tries):
        img, texts = wait_out(shoot, read, sleep, budget=budget)
        if seen(img, cached) if seen is not None else any(m in t for t in texts for m in marks):
            return True
        sleep(gap)
    return False
