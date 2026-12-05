"""N142（12-01 Windows 随机偶像探索，3 局没租到）：目标卡「いつまでも続けばいいのに」在租借列表第 2 页（实机截图 rental-page2-target-win-20261201：
第 2 页第 2 行就是它，离线能读出），但翻到第 2 页后第一次读到的还是第 1 页的行（页码先变、列表后刷新），程序判「翻页是详情区的」不扫第 2 页，
10 轮刷新都「没见到」目标。翻页后列表没变时先多等几次再下结论。"""

from test_rental_value import FakeRentalList, _named


class SlowPageList(FakeRentalList):
    """两页的租借列表：翻页后页码马上变，列表要再读 lag 次才换成第 2 页的行。"""

    def __init__(self, rental, page1, page2, lag=2):
        super().__init__(rental, page1, visible=3, pages=2)
        self.page1, self.page2, self.lag, self.pending = page1, page2, lag, 0

    def click(self, *a):
        before = self.page
        super().click(*a)
        if self.page != before:
            self.pending = self.lag
            self.pos = 0

    def read(self):
        if self.page == 2 and self.pending > 0:
            self.pending -= 1
            self.rows = self.page1
        else:
            self.rows = self.page2 if self.page == 2 else self.page1
        return super().read()


def test_target_on_page2_found_when_list_refreshes_late(monkeypatch):
    from hiro.produce import rental

    p1 = [_named(f"a{i}", f"x{i}") for i in range(4)]
    p2 = [_named("zero", "いつまでも続けばいいのに"), _named("b1", "y1"), _named("b2", "y2")]
    fake = SlowPageList(rental, p1, p2, lag=8)
    fake.install(monkeypatch)
    score = lambda r: 1500.0 if r["card"]["name"] == "いつまでも続けばいいのに" else None  # noqa: E731
    assert rental._pick_once("Da", set(), score, refreshes=0) == "いつまでも続けばいいのに"


def test_real_detail_pager_still_detected(monkeypatch):
    """真的是详情区翻页（翻了列表一直不变，11-17 Mac p15）：照旧只扫一页、不无限等。"""
    from hiro.produce import rental

    rows = [_named(f"p{i}", f"c{i}") for i in range(6)]
    rows[1] = _named("leaf", "もうすぐ本番ですね")
    fake = FakeRentalList(rental, rows, pages=2)
    fake.install(monkeypatch)
    assert rental._pick_once("Vi", set(), lambda r: 1531.0 if r["player"] == "leaf" else 1000.0) == "もうすぐ本番ですね"


def test_real_page2_frame_has_target():
    """实机第 2 页截图（Windows 12-01，リーリヤ那局停下后截的）：目标卡读得出——问题在没去扫第 2 页，不在识别。"""
    import os
    from pathlib import Path

    from hiro.vision.support_screens import read_rental_list

    import cv2
    import pytest

    p = (
        Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures"))
        / "rental"
        / "rental-page2-target-win-20261201.jpg"
    )
    if not p.exists():
        pytest.skip(f"没有 {p.name}")
    out = read_rental_list(cv2.imread(str(p)))
    if out is None:
        pytest.skip("本机这个 OCR 后端读不出租借页（证据性测试，不是这次修的逻辑）")
    names = [(r.get("card") or {}).get("name") for r in out["rows"]]
    assert "いつまでも続けばいいのに" in names and out["pager"]["page"] == 2
