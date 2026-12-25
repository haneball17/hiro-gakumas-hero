"""N288（12-08 Windows MuMu，新装模拟器第一次一键全收集 e6ea）：基础数据下完后，第一次进アイドル等菜单游戏还要下资源
（「データダウンロード中 12.53%」+ NOW LOADING）。扫偶像卡只等 8×0.8 秒就「没进到偶像详情页（找不到「一覧」）」，
扫支援卡进编成菜单认不出这一页就「游戏不在首页，也没能自己退回首页」。
现在编成菜单（写编成 / 扫支援卡 / 扫回忆共用）和扫偶像卡看到下载页就等它下完（百分比在动就一直等；不动 3 分钟、
或总共 30 分钟还在下才照原来的样子往下走、报原来的错）。"""

from pathlib import Path

from hiro.produce import download_wait as dw
from hiro.produce import formation_menu as fm

import pytest

FIX = Path(__file__).with_name("fixtures")


def DL(p):
    return [
        ("データダウンロード中", (40, 1195, 210, 1225)),
        (f"{p}%", (330, 1195, 420, 1225)),
        ("NOW LOADING...", (540, 1215, 700, 1245)),
    ]


HOME = [("ホーム", (40, 1200, 120, 1230)), ("コンテスト", (500, 1200, 640, 1230)), ("アイドル", (220, 1200, 330, 1230))]
MENU = [("MENU", (0, 0, 10, 10))]


def test_percent_and_detection():
    assert dw.percent([t for t, _ in DL("12.53")]) == 12.53
    assert dw.percent([t for t, _ in HOME]) is None
    assert dw.is_download([t for t, _ in DL("0.00")])
    assert dw.percent(["データダウンロード中", "1253%"]) == 12.53  # OCR 把小数点读丢（实机帧）
    assert dw.percent(["データダウンロード中", "100%"]) == 100.0
    assert dw.percent(["データダウンロード中", "99.1%"]) == 99.1


def test_real_frame_is_download_page():
    """实机帧（MuMu 新装、进アイドル时的资源下载页）真跑 OCR。"""
    p = FIX / "pages" / "asset-download-mumu-20261208.jpg"
    if not p.exists():
        pytest.skip(f"没有 {p.name}")
    from hiro.vision.ocr import screen_texts

    import cv2

    texts = [t.text for t in screen_texts(cv2.imread(str(p)))]
    assert dw.is_download(texts) and dw.percent(texts) == pytest.approx(12.53)


class Dev:
    """每截一张换下一屏（最后一屏停住）。"""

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


@pytest.fixture
def _menu_on_marker(monkeypatch):
    monkeypatch.setattr(
        fm, "read_menu", lambda img, texts: {"mode": "hajime"} if any(t == "MENU" for t, _ in texts) else None
    )


def test_menu_waits_through_download_then_opens(_menu_on_marker):
    """编成菜单开头：几屏下载页（百分比在涨）→ 编成页，照常打开，不报「游戏不在首页」。"""
    screens = [DL(p) for p in ("12.53", "30.10", "55.00", "80.00", "99.10")] + [MENU]
    dev = Dev(screens)
    assert fm.Menu(dev).open() == {"mode": "hajime"}
    assert dev.clicks == []  # 下载页上什么都不点


def test_download_stuck_gives_up_and_old_error_stands(_menu_on_marker, monkeypatch):
    """百分比一直不动：等够 STALL_POLLS 次就不再等，照原来的样子报错（不会卡死）。"""
    monkeypatch.setattr(dw, "STALL_POLLS", 3)
    dev = Dev([DL("12.53")])
    with pytest.raises(fm.FormationWriteError, match="首页"):
        fm.Menu(dev).open()


def test_wait_marks_skips_download_frames():
    """扫偶像卡等详情页：下载页的帧不占重试次数。"""
    shots = iter([0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1])
    screens = {0: [t for t, _ in DL("40.00")], 1: ["一覧", "才能開花"]}

    def ocr(img):
        return [(t, (0, 0, 1, 1)) for t in screens[img]]

    ok = dw.wait_marks(lambda: next(shots), ocr, ("一覧",), sleep=lambda s: None, tries=2)
    assert ok


def test_budget_shared_across_retries(_menu_on_marker, monkeypatch):
    """#504 review：一直停在同一个百分比时，整个 open() 只等一份额度（不是每次 look() 各等一份）。"""
    monkeypatch.setattr(dw, "STALL_POLLS", 5)
    dev = Dev([DL("12.53")])
    with pytest.raises(fm.FormationWriteError):
        fm.Menu(dev).open()
    assert dev.sleeps.count(dw.POLL_S) == 5


def test_oscillating_percent_is_not_progress():
    """OCR 在 12.53 / 12.58 之间来回读：不算在动，额度照样用完。"""
    b = dw.Budget()
    for p in (12.53, 12.58, 12.53, 12.58, 12.53):
        b.see(p)
    assert b.best == 12.58 and b.stall == 3


def test_wait_marks_reads_each_frame_once():
    """不是下载页时，判下载页和判页面共用一次 OCR。"""
    calls = []

    def ocr(img):
        calls.append(img)
        return [("一覧", (0, 0, 1, 1))]

    shots = iter(range(10))
    ok = dw.wait_marks(lambda: next(shots), ocr, ("一覧",), sleep=lambda s: None,
                       seen=lambda im, o: any("一覧" in t for t, _ in o(im)))  # fmt: skip
    assert ok and len(calls) == 1
