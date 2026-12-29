"""N311（12-10 MuMu 一键全收集 0462）：扫完偶像卡，游戏推「データ更新 / データ更新があります。/ タイトルへ」框，
盖在偶像卡详情页上。扫支援卡进编成菜单（Menu.open）只认首页 / 编成页 / 返回按钮，不认这个框，6 秒后「游戏不在首页」。
现在认出日付変更 / データ更新 这类强制回标题的框，走回首页那一层的恢复（nav.recover_forced_title），回首页后接着开菜单。"""

from pathlib import Path
from typing import Any, cast

from hiro.loop.date_change import forced_title_dialog
from hiro.produce import formation_menu as fm
from hiro.produce.formation_writer import FormationWriteError
from hiro.runtime import nav

import pytest

FIX = Path(__file__).with_name("fixtures") / "date_change"
REAL = FIX / "data-update-over-idol-detail-mumu-20261210.jpg"

DATA_UPDATE = [("データ更新", (60, 1190, 260, 1230)), ("データ更新があります。", (60, 1290, 400, 1325)),
               ("タイトルへ", (390, 1430, 560, 1470))]  # fmt: skip
DATE_CHANGE = [("日付変更", (60, 950, 240, 990)), ("日付が変わりました。", (60, 1050, 400, 1085)),
               ("タイトルへ", (290, 1140, 440, 1180))]  # fmt: skip
HOME = [("ホーム", (40, 1200, 120, 1230)), ("コンテスト", (500, 1200, 640, 1230)), ("アイドル", (220, 1200, 330, 1230))]
BLANK: list = []
MENU = [("MENU", (0, 0, 10, 10))]


class Dev:
    """一屏一屏往后走：点击或恢复（advance）才换下一屏。"""

    def __init__(self, screens):
        self.screens, self.i, self.clicks = screens, 0, []

    def shoot(self) -> Any:
        return self.i

    def ocr(self, img: Any) -> list:
        return [(t, 1.0, b) for t, b in self.screens[img]]

    def click(self, x, y):
        self.clicks.append((x, y))
        self.advance()

    def advance(self):
        self.i = min(self.i + 1, len(self.screens) - 1)

    def sleep(self, s):
        pass

    def snap(self, img, tag):
        pass


@pytest.fixture(autouse=True)
def _menu_on_marker(monkeypatch):
    monkeypatch.setattr(
        fm, "read_menu", lambda img, texts: {"mode": "hif"} if any(t == "MENU" for t, _ in texts) else None
    )


def _recovery(monkeypatch, dev, ok=True):
    calls = []

    def fake(shoot, tap):
        calls.append(shoot())
        if ok:
            dev.i = dev.screens.index(HOME) if HOME in dev.screens else dev.i
        return ok

    monkeypatch.setattr(nav, "recover_forced_title", fake)
    return calls


def test_forced_title_dialog_texts():
    assert forced_title_dialog(t for t, _ in DATA_UPDATE)
    assert forced_title_dialog(t for t, _ in DATE_CHANGE)
    assert not forced_title_dialog(t for t, _ in HOME)
    assert not forced_title_dialog(["データ更新"])  # 只有标题、没有「タイトルへ」按钮不算


@pytest.mark.parametrize("dialog", [DATA_UPDATE, DATE_CHANGE])
def test_menu_open_recovers_then_opens(monkeypatch, dialog):
    dev = Dev([dialog, HOME, MENU])
    calls = _recovery(monkeypatch, dev)
    assert fm.Menu(cast(Any, dev)).open() == {"mode": "hif"}
    assert calls == [0]  # 在框那一屏交给回首页那一层，一次
    assert dev.clicks == [] or dev.clicks[0] != (475, 1450)  # Menu 自己不去点「タイトルへ」（由恢复那一层点）


def test_dialog_after_transition_frame(monkeypatch):
    """点完回主页还在过场（空帧）时第一轮循环就退出了，框晚一拍出来：HOME_TRIES 那一段也要认。"""
    dev = Dev([BLANK, DATA_UPDATE, HOME, MENU])

    def sleep(s):
        if dev.i == 0:
            dev.advance()

    dev.sleep = sleep
    calls = _recovery(monkeypatch, dev)
    assert fm.Menu(cast(Any, dev)).open() == {"mode": "hif"}
    assert calls == [1]


def test_recovery_fails_says_why(monkeypatch):
    dev = Dev([DATA_UPDATE, HOME, MENU])
    _recovery(monkeypatch, dev, ok=False)
    with pytest.raises(FormationWriteError, match="回标题后没能回到首页"):
        fm.Menu(cast(Any, dev)).open()


def test_repeated_dialog_gives_up(monkeypatch):
    """回标题回来又是这个框：一个菜单对象最多恢复 FORCED_TITLE_MAX 次，不打转。"""
    dev = Dev([DATA_UPDATE])
    calls = []
    monkeypatch.setattr(nav, "recover_forced_title", lambda shoot, tap: calls.append(1) or True)
    with pytest.raises(FormationWriteError, match="反复要求回标题"):
        fm.Menu(cast(Any, dev)).open()
    assert len(calls) == fm.FORCED_TITLE_MAX


def test_real_frame_recognized_and_recovered(monkeypatch):
    """实机帧（MuMu 900x1600，データ更新 框盖在偶像卡详情页上）：真跑 OCR 认得出，交给回首页那一层。"""
    if not REAL.exists():
        pytest.skip("需要实机截图 date_change/data-update-over-idol-detail-mumu-20261210.jpg")
    from hiro.vision.ocr import screen_texts

    import cv2

    img = cv2.imread(str(REAL))
    texts = [t.text for t in screen_texts(img)]
    assert forced_title_dialog(texts)

    class RealDev(Dev):
        def shoot(self) -> Any:
            return img if self.i == 0 else self.i

        def ocr(self, img: Any) -> list:
            if self.i == 0:
                return [(t.text, 1.0, tuple(int(v) for v in t.rect)) for t in screen_texts(img)]
            return super().ocr(self.i)

    dev = RealDev([None, HOME, MENU])
    calls = []

    def fake(shoot, tap):
        calls.append(1)
        dev.i = 1
        return True

    monkeypatch.setattr(nav, "recover_forced_title", fake)
    assert fm.Menu(cast(Any, dev)).open() == {"mode": "hif"}
    assert calls == [1]


def test_back_home_still_uses_shared_recovery(monkeypatch):
    """nav.recover_date_change_home（back_home 接日切换用）改成调共用的 recover_forced_title。"""
    from types import SimpleNamespace as NS

    seen = []
    monkeypatch.setattr(nav, "recover_forced_title", lambda shoot, tap: seen.append((shoot(), tap)) or True)
    tap = object()
    rt = NS(screen=NS(shot=lambda: NS(img="IMG")), device=NS(tap=tap))
    assert nav.recover_date_change_home(rt) is True
    assert seen == [("IMG", tap)]


def test_dialog_over_menu_page_still_recovers(monkeypatch):
    """#551 review：框盖在编成页上，底下「プロデュース編成」等字还读得到（read_menu 认得出），也要先恢复，不能直接返回。"""
    over_menu = MENU + DATA_UPDATE
    dev = Dev([over_menu, MENU])
    calls = []

    def fake(shoot, tap):
        calls.append(shoot())
        dev.i = 1
        return True

    monkeypatch.setattr(nav, "recover_forced_title", fake)
    assert fm.Menu(cast(Any, dev)).open() == {"mode": "hif"}
    assert calls == [0]


def test_unrelated_notice_mentioning_data_update_is_not_a_dialog(monkeypatch):
    """首页公告里提到「データ更新」、按钮不在下半屏：不当强制回标题框，不回标题。"""
    notice = [*HOME, ("データ更新のお知らせ", (60, 300, 400, 330)), ("タイトルへ", (300, 420, 420, 450))]
    dev = Dev([notice, MENU])
    monkeypatch.setattr(nav, "recover_forced_title", lambda shoot, tap: pytest.fail("不该回标题"))
    monkeypatch.setattr(fm.Menu, "_tap_idol_panel", lambda self, *a, **k: None, raising=False)
    menu = fm.Menu(cast(Any, dev))
    assert menu._forced_title(notice) is False


def test_counter_resets_each_open(monkeypatch):
    """同一个菜单对象多次 open()（formation_survey）：每次 open 各自最多恢复 FORCED_TITLE_MAX 次。"""
    dev = Dev([DATA_UPDATE, HOME, MENU])
    menu = fm.Menu(cast(Any, dev))
    monkeypatch.setattr(nav, "recover_forced_title", lambda shoot, tap: (setattr(dev, "i", 2), True)[1])
    for _ in range(fm.FORCED_TITLE_MAX + 1):
        dev.i = 0
        assert menu.open() == {"mode": "hif"}
