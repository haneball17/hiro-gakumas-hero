"""「廃棄確認」弹窗单次提交安全契约：点「はい」后结果不明或弹窗未关时，禁止自动补点重复提交（M2/D-13 安全加固）；
延迟生效关闭场景也同样只提交一次「はい」。"""

from hiro.contracts.action import Action
from hiro.produce import drink_swap
from hiro.produce.ops import Run

import numpy as np

YES = (521, 1161)


class Game:
    """bar → detail（捨てる）→ confirm（はい）→ closed；ignore 次数内点「はい」不生效。"""

    def __init__(self, ignore=1, late=None):
        self.state, self.ignore, self.taps, self.t = "bar", ignore, [], 0.0
        self.late, self.close_at = late, None  # late：第一下点击延迟这么多秒才生效

    def shoot(self):
        if self.close_at is not None and self.t >= self.close_at:
            self.state, self.close_at = "closed", None
        img = np.zeros((1280, 720, 3), np.uint8)
        img[0, 0, 0] = self.state == "closed"  # 帧里记下拍摄时框是否已关，旧帧不会跟着变
        return img

    def click(self, x, y):
        self.taps.append((x, y))
        if self.state == "bar":
            self.state = "detail"
        elif self.state == "detail" and (x, y) == (606, 890):
            self.state = "confirm"
        elif self.state == "confirm" and (x, y) == YES:
            if self.late is not None:
                self.close_at, self.late = self.t + self.late, None
            elif self.ignore:
                self.ignore -= 1
            else:
                self.state = "closed"

    def ocr(self, img):
        if img[0, 0, 0]:
            return []
        b = lambda t, x, y: (t, 1.0, (x - 30, y - 15, x + 30, y + 15))  # noqa: E731
        return {"detail": [b("Pドリンク詳細", 150, 560), b("捨てる", 606, 890)],
                "confirm": [b("Pドリンク詳細", 150, 560), b("廃棄確認", 120, 970), b("いいえ", 240, 1161), b("はい", *YES)],
                }.get(self.state, [])  # fmt: skip

    def clock(self):
        self.t += 0.5
        return self.t


def _run(g, monkeypatch):
    monkeypatch.setattr(drink_swap, "slot_empty", lambda img, c: False)
    monkeypatch.setattr(drink_swap, "occupied", lambda img, slots=None: 3 if g.state == "closed" else 4)
    monkeypatch.setattr(drink_swap, "bar_center", lambda i, slots=None: (100, 1200))
    return Run(
        Action.activate_effect(1),
        "SELECT_DRINK",
        g.shoot,
        g.click,
        g.clock,
        lambda s: None,
        label="饮料替换",
        ocr=g.ocr,
    )


def test_first_yes_ignored_stops_without_duplicate_submit(monkeypatch):
    """「廃棄確認」点一次「はい」后弹窗未关：结果不明，禁止自动重复提交（不补点第二次）。"""
    g = Game(ignore=1)
    err = drink_swap.discard_owned(_run(g, monkeypatch), 0)
    assert err and "弹窗没关" in err and "结果不明，禁止重复提交" in err
    assert g.taps.count(YES) == 1 and g.state == "confirm"


def test_gives_up_without_retap_when_confirm_stuck(monkeypatch):
    """弹窗一直不关时：只提交一次「はい」，返回结果不明错误，禁止重复提交。"""
    g = Game(ignore=99)
    err = drink_swap.discard_owned(_run(g, monkeypatch), 0)
    assert err and "弹窗没关" in err and "结果不明，禁止重复提交" in err
    assert g.taps.count(YES) == 1


def test_late_close_not_retapped(monkeypatch):
    """第一下点击延迟生效：until 超时那一刻框还在，补点前重拍框已关，不能再点第二下。"""
    g = Game(ignore=0, late=drink_swap.STEP_TIMEOUT + 0.2)
    assert drink_swap.discard_owned(_run(g, monkeypatch), 0) is None
    assert g.taps.count(YES) == 1 and g.state == "closed"
