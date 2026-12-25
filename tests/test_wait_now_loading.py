"""N293（12-09 Mac 一键全收集 5d09）：扫完偶像卡点首页，游戏在普通读取页（NOW LOADING，没有下载百分比），
扫支援卡进编成菜单只等约 6 秒就「游戏不在首页，也没能自己退回首页」。N288 只等「データダウンロード中」；现在读取页也等
（共用同一份额度；没有百分比时不动 STALL_POLLS 次就放弃，交回原来的报错）。"""

from pathlib import Path

from hiro.produce import download_wait as dw
from hiro.produce import formation_menu as fm

import pytest

FIX = Path(__file__).with_name("fixtures")
LOADING = [("NoW LOAdING..", (540, 1215, 700, 1245))]
MENU = [("MENU", (0, 0, 10, 10))]


def test_now_loading_is_loading_not_download():
    texts = [t for t, _ in LOADING]
    assert dw.is_loading(texts) and not dw.is_download(texts)
    assert dw.is_loading(["データダウンロード中", "12.53%"])
    assert not dw.is_loading(["ホーム", "コンテスト"])


def test_real_now_loading_frame():
    p = FIX / "pages" / "now-loading-after-idol-scan-mac-20261209.jpg"
    if not p.exists():
        pytest.skip(f"没有 {p.name}")
    from hiro.vision.ocr import screen_texts

    import cv2

    texts = [t.text for t in screen_texts(cv2.imread(str(p)))]
    assert dw.is_loading(texts)


class Dev:
    def __init__(self, screens):
        self.screens, self.i, self.clicks, self.sleeps = screens, -1, [], []

    def shoot(self):
        self.i = min(self.i + 1, len(self.screens) - 1)
        return self.i

    def ocr(self, img):
        return [(t, 1.0, b) for t, b in self.screens[img]]

    def click(self, x, y):
        self.clicks.append((x, y))

    def sleep(self, s):
        self.sleeps.append(s)

    def snap(self, img, tag):
        pass


def test_menu_waits_through_now_loading(monkeypatch):
    monkeypatch.setattr(
        fm, "read_menu", lambda img, texts: {"mode": "hif"} if any(t == "MENU" for t, _ in texts) else None
    )
    dev = Dev([LOADING] * 8 + [MENU])  # 8 拍读取页（约 24 秒）后到编成页
    assert fm.Menu(dev).open() == {"mode": "hif"}
    assert dev.clicks == []


def test_now_loading_forever_gives_up(monkeypatch):
    monkeypatch.setattr(fm, "read_menu", lambda img, texts: None)
    monkeypatch.setattr(dw, "STALL_POLLS", 4)
    dev = Dev([LOADING])
    with pytest.raises(fm.FormationWriteError, match="首页"):
        fm.Menu(dev).open()
    assert dev.sleeps.count(dw.POLL_S) == 4


def test_stall_not_reset_by_reentering_on_loading(monkeypatch):
    """#518 review：读取页没有百分比时，同一份额度里重进 wait_out 不清零「连续没进展」——卡住的读取页总共只等 STALL_POLLS 次。"""
    monkeypatch.setattr(dw, "STALL_POLLS", 5)
    b = dw.Budget()
    texts = [t for t, _ in LOADING]
    sleeps = []
    for _ in range(3):  # 调用方重试 3 次，每次都还是读取页
        dw.wait_out(lambda: 0, lambda img: texts, sleeps.append, budget=b)
    assert b.spent and len(sleeps) == 5


def test_finished_loading_resets_stall_for_next_one(monkeypatch):
    """一段读取真读完了算进展：下一段读取页重新计。"""
    monkeypatch.setattr(dw, "STALL_POLLS", 5)
    b = dw.Budget()
    seq = iter([["NOW LOADING"]] * 3 + [["ホーム"]] + [["NOW LOADING"]] * 3 + [["ホーム"]])
    dw.wait_out(lambda: 0, lambda img: next(seq), lambda s: None, budget=b)
    assert b.stall == 0 and not b.spent
    dw.wait_out(lambda: 0, lambda img: next(seq), lambda s: None, budget=b)
    assert b.stall == 0 and not b.spent


def test_wait_marks_waits_through_now_loading():
    """扫偶像卡等详情页：读取页的帧不占 tries。"""
    shots = iter([0] * 6 + [1])
    screens = {0: ["NoW LOAdING.."], 1: ["一覧"]}
    ok = dw.wait_marks(lambda: next(shots), lambda img: [(t, (0, 0, 1, 1)) for t in screens[img]], ("一覧",),
                       sleep=lambda s: None, tries=2)  # fmt: skip
    assert ok
