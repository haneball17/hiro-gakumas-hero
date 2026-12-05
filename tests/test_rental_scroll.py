"""租借列表按像素滑动（带惯性）时不漏行：N79（11-29 Mac G1）往回找时一次挪了约 450px，最好的那行整行跳过 → 停机。"""

import pytest

PITCH = 196  # 相邻两行 PLv 中心的间距（实机帧量的）
FULL = (579, 885)  # PLv 中心在这个范围里，卡片整张露出来（读得出卡和玩家名）
TOP = 539  # 再往上到这里：玩家名被分页栏挡住（player None），卡还读得出（N79 那一行扫到时就是这样）
COVERED = 1040  # 再往下到这里：露出 PLv 但卡片被底部控件挡住（covered，不认卡）
INERTIA = 1.25  # 实机：拖 360px 挪了约 450px


class PxRentalList:
    """一长串行，按像素位置算哪几行露出来；swipe 挪 拖动距离 × INERTIA，到头就停。"""

    def __init__(self, rental, rows, first_cy=600):
        self.rental, self.rows, self.first_cy = rental, rows, first_cy
        self.off, self.clicked = 0.0, []
        self.max_off = max(0.0, first_cy + PITCH * (len(rows) - 1) - FULL[1])

    def click(self, *a):
        self.clicked.append(a)

    def swipe(self, x1, y1, x2, y2, *a, **k):
        self.off = min(self.max_off, max(0.0, self.off + (y1 - y2) * INERTIA))

    def screenshot(self):
        return None

    def read(self):
        out = []
        for i, r in enumerate(self.rows):
            cy = self.first_cy + PITCH * i - self.off
            if TOP <= cy <= COVERED:
                covered = cy > FULL[1]
                out.append({**r, "player": r["player"] if cy >= FULL[0] else None, "card": None if covered else r["card"],
                            "covered": covered, "center": [360, cy + 17]})  # fmt: skip
        return {
            "rows": out,
            "controls": {"decide": [497, 1157], "cancel": [220, 1157]},
            "pager": {"page": 1, "pages": 1, "prev": [233, 533], "next": [485, 533]},
        }

    def install(self, monkeypatch):
        r = self.rental
        monkeypatch.setattr(r, "device", self)
        monkeypatch.setattr(r, "_ensure_plan_fit", lambda: None)
        monkeypatch.setattr(r, "progress", lambda why: None)
        monkeypatch.setattr(r, "_sleep", lambda s: None)
        monkeypatch.setattr(r, "_rows", self.read)
        monkeypatch.setattr(
            r, "_tap_and_decide", lambda row, ctrl: self.clicked.append(("pick", row["player"])) or True
        )


def _row(player, name):
    return {"player": player, "card": {"support_card_id": name, "level": 60, "name": name, "breaks": 4}}


def test_swipe_step_fits_full_row_window():
    """一次挪动（带惯性）不超过一行整张露出的范围，每一行至少整张露出一次。"""
    from hiro.produce import rental

    for s in (rental.SWIPE, rental.SWIPE_BACK):
        assert abs(s[1] - s[3]) * INERTIA <= FULL[1] - FULL[0]


@pytest.mark.parametrize("best", range(20))
def test_pick_once_finds_best_row_anywhere(monkeypatch, best):
    """20 行的列表，最好的一张放在任一行：扫的时候看得到，回去也找得到（往回找时不整行跳过）。"""
    from hiro.produce import rental

    rows = [_row(f"p{i}", f"c{i}") for i in range(20)]
    rows[best] = _row("chamiria", "ぐぬぬぬぬ…………！")
    fake = PxRentalList(rental, rows)
    fake.install(monkeypatch)
    score = lambda row: 1355.0 if row["card"]["name"].startswith("ぐぬ") else 1000.0  # noqa: E731
    assert rental._pick_once("Da", set(), score, refreshes=0) == "ぐぬぬぬぬ…………！"
    assert fake.clicked[-1][0] == "pick"
