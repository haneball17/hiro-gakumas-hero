"""开局前升级支援卡的游戏流程（N278 PR 5，hiro.produce.support_upgrade）：假设备按点击回放 12-10 Windows DMM 实机帧
（tests/fixtures/support_upgrade/），详情页 / 面板的识别真跑 rapidocr（先 source test-env.sh，HIRO_OCR=rapidocr）。
「選択」列表的读数是假的（只给卡的位置）：列表认卡另有测试。

每个用例都核对：选择列表上从没点过「決定」，最后是点列表「キャンセル」离开（长按会把那张卡设成选中项，点決定会改编成）。"""

import os
from pathlib import Path

from hiro.produce import support_upgrade as up
from hiro.produce.formation_writer import Device
from hiro.vision import support_upgrade_screens as su

import cv2
import numpy as np
import pytest

FIX = Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures")) / "support_upgrade"
LIST = "list-selected-after-longpress-dmm.jpg"
FORMATION = "step2-after-list-cancel-dmm.jpg"
JEWEL = "<jewel>"  # 合成的「ジュエル」确认框（实机没见过，升级只花 Pt）
CONTROLS = {"cancel": [220, 1157], "decide": [497, 1157], "next": [485, 530], "prev": [235, 530]}
A, B, C = "s_card-3-0079", "s_card-3-0090", "s_card-3-0069"
CENTERS = {A: (360, 780), B: (580, 780), C: (140, 920)}
# 帧上右上角的卡名：A、B 都回放「やっと見つけたぞ！」的帧，C 回放「ぐぬぬぬぬ…………！」（Lv 40/40）的帧。
# 卡号只用来在假列表里定位；详情页卡名核对按帧上的名字给
YATTO, GUNUNU = "やっと見つけたぞ！", "ぐぬぬぬぬ…………！"

_IMG: dict = {}
_OCR: dict = {}
_DETAIL: dict = {}
_PANEL: dict = {}
_TITLE: dict = {}


def _img(name):
    if name not in _IMG:
        if name == JEWEL:
            _IMG[name] = np.zeros((1280, 720, 3), np.uint8)
        else:
            p = FIX / name
            if not p.exists():
                pytest.skip(f"需要实机截图 support_upgrade/{name}")
            _IMG[name] = cv2.imread(str(p))
    return _IMG[name]


def _texts(name):
    if name == JEWEL:
        return [("ジュエルを使用してLv強化しますか？", (90, 560, 630, 600)), ("キャンセル", (170, 760, 310, 790)),
                ("強化する", (450, 760, 560, 790))]  # fmt: skip
    if name not in _OCR:
        _OCR[name] = su.screen_boxes(_img(name))
    return _OCR[name]


class Card:
    def __init__(self, detail="detail-lv1of40-dmm.jpg", panel="panel-plus1-dmm.jpg", after_max="panel-max-dmm.jpg",
                 after_plus="panel-gt-dmm.jpg", after_confirm=("after-confirm-anim-dmm.jpg", "detail-lv2of40-dmm.jpg"),
                 longpress_fails=0, vanish_after_fail=False, drift=None, drift_after=2, late_detail=None,
                 detail_to_list_after=None):  # fmt: skip
        self.detail, self.panel, self.after_max, self.after_plus = detail, panel, after_max, after_plus
        self.first_detail = detail
        self.after_confirm, self.longpress_fails = list(after_confirm), longpress_fails
        self.vanish_after_fail = vanish_after_fail  # 长按没打开详情页之后，列表里再也找不到这张卡（滚走了 / 认错）
        self.drift = drift  # 调好面板后再截一张时面板变成这一帧（点击晚到、读数后来又变了）
        self.drift_after = drift_after  # 调好的面板截到第几张时变成 drift
        self.late_detail = late_detail  # 长按后详情页晚到：再截这么多张还是列表，下一次截图 / 长按时已经是详情页
        self.detail_to_list_after = detail_to_list_after  # 详情页截了这么多张后自己回到列表（不是程序点的）
        self.detail_shots = 0
        self.vanished = False


class Game:
    """按点击切画面：列表 →（长按）详情页 →（Lv強化）面板 →（>> / >）面板 →（Lv強化）动画 → 详情页 →（≪）列表 →（キャンセル）第 2 步。"""

    def __init__(self, cards: dict[str, Card]):
        self.cards = cards
        self.view, self.card, self.frame = "list", None, LIST
        self.t = 0.0
        self.taps, self.longpress, self.confirms, self.bad = [], [], [], []
        self.presses = []  # 所有原地长按（画面, x, y），不管落在哪个画面
        self.late = None  # [卡, 还要截几张列表]：长按后详情页晚到
        self.list_cancelled = False
        self.confirm_i = 0
        self.panel_shots = 0

    def near(self, x, y, xy, r=30):
        return abs(x - xy[0]) <= r and abs(y - xy[1]) <= r

    def arrive(self):
        if self.late is not None and self.late[1] <= 0:
            cid = self.late[0]
            self.view, self.card, self.frame, self.late = "detail", cid, self.cards[cid].detail, None

    def shoot(self):
        self.arrive()
        if self.late is not None:
            self.late[1] -= 1
        if self.view == "confirming":
            seq = self.cards[self.card].after_confirm
            name = seq[min(self.confirm_i, len(seq) - 1)]
            self.confirm_i += 1
            if self.confirm_i >= len(seq):
                self.view, self.frame = ("jewel" if name == JEWEL else "detail"), name
            return _img(name)
        c = self.cards.get(self.card)
        if self.view == "panel" and c is not None and c.drift and self.frame == c.after_max:
            self.panel_shots += 1
            if self.panel_shots >= c.drift_after:
                self.frame = c.drift
        if self.view == "detail" and c is not None and c.detail_to_list_after is not None:
            c.detail_shots += 1
            if c.detail_shots > c.detail_to_list_after:
                self.view, self.card, self.frame = "list", None, LIST
        return _img(self.frame)

    def name_of(self, img):
        return next(n for n, i in _IMG.items() if i is img)

    def ocr(self, img):
        return [(t, 1.0, b) for t, b in _texts(self.name_of(img))]

    def click(self, x, y):
        c = self.cards.get(self.card)
        if self.view == "confirming":  # 动画还没放完就点了（详情页头部已经是新等级）：按动画放完处理
            last = c.after_confirm[-1]
            self.view, self.frame = ("jewel" if last == JEWEL else "detail"), last
        self.taps.append((self.view, (x, y)))
        if self.view == "list":
            if self.near(x, y, CONTROLS["decide"]):
                self.bad.append(("決定", x, y))
                self.view, self.frame = "formation", FORMATION
            elif self.near(x, y, CONTROLS["cancel"]):
                self.list_cancelled = True
                self.view, self.frame = "formation", FORMATION
        elif self.view == "detail":
            if self.near(x, y, su.DETAIL_UPGRADE):
                self.view, self.frame = "panel", c.panel
            elif self.near(x, y, su.DETAIL_BACK):
                self.view, self.frame, self.card = "list", LIST, None
        elif self.view == "panel":
            if self.near(x, y, su.PANEL_MAX):
                self.frame = c.after_max
            elif self.near(x, y, su.PANEL_PLUS):
                self.frame = c.after_plus
            elif self.near(x, y, su.PANEL_CANCEL):
                self.view, self.frame = "detail", c.detail
            elif self.near(x, y, su.PANEL_CONFIRM):
                self.confirms.append(self.card)
                self.view, self.confirm_i = "confirming", 0
                c.detail = c.after_confirm[-1]
            if self.view == "panel" and self.frame.startswith("detail"):  # 点了以后面板收起来了
                self.view = "detail"
        elif self.view == "jewel" and self.near(x, y, (240, 775)):
            self.view, self.frame = "detail", c.first_detail

    def swipe(self, x1, y1, x2, y2, dur=None, hold=None):
        self.arrive()
        if (x1, y1) == (x2, y2):
            self.presses.append((self.view, x1, y1))
        if self.view != "list" or (x1, y1) != (x2, y2):
            return  # 列表滚动（这里一屏装得下）
        self.longpress.append((x1, y1, hold))
        cid = next((k for k, xy in CENTERS.items() if xy == (x1, y1)), None)
        card = self.cards.get(cid)
        if card is None:
            return
        if card.late_detail is not None:
            self.late, card.late_detail = [cid, card.late_detail], None
            return
        if card.longpress_fails > 0:
            card.longpress_fails -= 1
            card.vanished = card.vanish_after_fail
            return
        self.view, self.card, self.frame = "detail", cid, card.detail

    def sleep(self, s):
        self.t += s

    def device(self):
        return Device(shoot=self.shoot, click=self.click, swipe=self.swipe, ocr=self.ocr, sleep=self.sleep)

    def read_list(self, img):
        if self.name_of(img) != LIST:
            return None
        cards = [
            {"support_card_id": cid, "center": CENTERS[cid], "partial": False, "selected": False}
            for cid, c in self.cards.items()
            if not c.vanished
        ]
        return {"cards": cards, "controls": dict(CONTROLS), "page": 1, "pages": 1}

    def read_detail(self, img, texts):
        name = self.name_of(img)
        if name not in _DETAIL:
            _DETAIL[name] = su.read_detail(img, texts)
        return _DETAIL[name]

    def read_panel(self, img, texts):
        name = self.name_of(img)
        if name not in _PANEL:
            _PANEL[name] = su.read_panel(img, texts)
        return _PANEL[name]

    def read_title(self, img, texts, name):
        key = (self.name_of(img), name)
        if key not in _TITLE:
            _TITLE[key] = su.detail_title(img, texts, name)
        return _TITLE[key]

    def run(self, items, **kw):
        kw.setdefault("read_panel", self.read_panel)
        kw.setdefault("read_title", self.read_title)
        return up.upgrade(self.device(), items, open_list=lambda: None, read_list=self.read_list,
                          read_detail=self.read_detail, clock=lambda: self.t, **kw)  # fmt: skip

    def check_left_list(self):
        assert not self.bad, f"选择列表上点了決定：{self.bad}"
        assert self.list_cancelled and self.view == "formation"
        assert not any(v == "list" and self.near(x, y, CONTROLS["decide"]) for v, (x, y) in self.taps)


def item(cid, now, target, pt, name=YATTO):
    return up.Item(card_id=cid, target=target, level_now=now, pt=pt, name=name)


def test_two_cards_upgraded_then_list_left_by_cancel():
    """A：Lv1 → 2（默认 +1，不用按）；B：Lv1 → 40（当前上限，按「>>」）。消耗 = 主数据 totalExp 差（80、75,900，实机对过）。"""
    g = Game({A: Card(), B: Card(after_confirm=("after-confirm-anim-dmm.jpg", "detail-capped-dmm.jpg"))})
    done = g.run([item(A, 1, 2, 80), item(B, 1, 40, 75_900)])
    assert [(d["support_card_id"], d["from"], d["to"], d["pt"]) for d in done] == [(A, 1, 2, 80), (B, 1, 40, 75_900)]
    assert g.confirms == [A, B]
    assert ("panel", su.PANEL_MAX) in g.taps and ("panel", su.PANEL_PLUS) not in g.taps
    assert all(h == up.LONG_PRESS_HOLD_S for _x, _y, h in g.longpress) and len(g.longpress) == 2
    g.check_left_list()


class SnapGame(Game):
    """存帧的设备（calib 记下 tag 和帧名）。"""

    def __init__(self, cards):
        super().__init__(cards)
        self.snaps = []

    def device(self):
        dev = super().device()
        dev.calib = lambda img, tag: self.snaps.append((tag, self.name_of(img)))
        return dev


def test_success_snaps_detail_page_without_extra_taps():
    """N278 PR 6：回读核对通过后存一帧详情页（以后翻看 Lv20 / Lv40 有没有事件解放提示框）；只存帧，点击和不存帧时一模一样。"""

    def cards():
        return {A: Card(), B: Card(after_confirm=("after-confirm-anim-dmm.jpg", "detail-capped-dmm.jpg"))}

    items = [item(A, 1, 2, 80), item(B, 1, 40, 75_900)]
    plain = Game(cards())
    plain.run(items)
    g = SnapGame(cards())
    g.run(items)
    assert [(t, n) for t, n in g.snaps if t.startswith("upgrade-ok-")] == [
        (f"upgrade-ok-{A}", "detail-lv2of40-dmm.jpg"),
        (f"upgrade-ok-{B}", "detail-capped-dmm.jpg"),
    ]
    assert g.taps == plain.taps and g.longpress == plain.longpress and g.presses == plain.presses
    assert g.confirms == plain.confirms == [A, B]
    g.check_left_list()


def test_target_below_cap_uses_single_steps():
    """目标不是当前上限（Lv1 → 3）：按「>」补够，不按「>>」。"""
    g = Game({A: Card(after_confirm=("after-confirm-anim-dmm.jpg", "detail-lv2of40-dmm.jpg"))})
    with pytest.raises(up.UpgradeStop, match="不是 Lv3"):  # 假设备没有 Lv3 的详情帧：只核对按键，确认后回读必然对不上
        g.run([item(A, 1, 3, 240)])
    assert [xy for v, xy in g.taps if v == "panel"].count(su.PANEL_PLUS) == 1 and ("panel", su.PANEL_MAX) not in g.taps
    assert g.confirms == [A]
    g.check_left_list()


def test_pt_short_upgrades_nothing():
    """第一张卡的面板上读到持有 Pt 比全部卡合计少：面板キャンセル，一张都不升，退出码 8。"""
    g = Game({A: Card(), B: Card()})

    def poor(img, texts):
        p = g.read_panel(img, texts)
        return None if p is None else {**p, "held": 1_000}  # 合成：持有 1,000 Pt（实机没拍到 Pt 不够的样子）

    with pytest.raises(up.UpgradeStop) as e:
        g.run([item(A, 1, 2, 80), item(B, 1, 40, 75_900)], read_panel=poor)
    assert e.value.code == up.PT_SHORT_EXIT == 8
    assert e.value.message.startswith("支援卡强化 Pt 不够：要 75,980，持有 1,000")
    assert g.confirms == [] and e.value.done == []
    assert ("panel", su.PANEL_CANCEL) in g.taps
    g.check_left_list()


def test_detail_level_mismatch_stops_as_stale_inventory():
    g = Game({A: Card()})
    with pytest.raises(up.UpgradeStop, match="库存过期，请重扫支援卡") as e:
        g.run([item(A, 5, 40, 75_000)])
    assert e.value.code == up.UPGRADE_FAIL_EXIT and "方案里是 Lv5，游戏里是 Lv1" in e.value.message
    assert ("detail", su.DETAIL_UPGRADE) not in g.taps and g.confirms == []
    g.check_left_list()


def test_cap_below_target_stops_before_opening_panel():
    """游戏里上限 40，方案要 50（库存里突破次数读错 / 过期）：不开面板，停下。"""
    g = Game({A: Card()})
    with pytest.raises(up.UpgradeStop, match="上限是 Lv40，升不到方案的 Lv50"):
        g.run([item(A, 1, 50, 100_000)])
    assert ("detail", su.DETAIL_UPGRADE) not in g.taps and g.confirms == []
    g.check_left_list()


def test_max_button_cannot_reach_target():
    """按了「>>」面板停在 Lv3（Pt 不够时可能这样）：面板キャンセル、不确认。"""
    g = Game({B: Card(after_max="panel-gt-dmm.jpg")})
    with pytest.raises(up.UpgradeStop, match="到不了 Lv40（停在 Lv3）"):
        g.run([item(B, 1, 40, 75_900)])
    assert g.confirms == [] and ("panel", su.PANEL_CANCEL) in g.taps
    g.check_left_list()


def test_cost_differs_from_master_cancels():
    g = Game({A: Card()})
    with pytest.raises(up.UpgradeStop, match="面板上要 80 Pt，主数据算的是 48 Pt"):
        g.run([item(A, 1, 2, 48)])
    assert g.confirms == [] and ("panel", su.PANEL_CANCEL) in g.taps
    g.check_left_list()


def test_reread_after_confirm_mismatch_stops():
    """点了确认，约 20 秒后详情页还是 Lv1：停下，说明 Pt 可能已经花了；这张卡不算升好。"""
    g = Game({A: Card(after_confirm=("after-confirm-anim-dmm.jpg", "detail-lv1of40-dmm.jpg"))})
    with pytest.raises(up.UpgradeStop, match="详情页是 Lv1，不是 Lv2") as e:
        g.run([item(A, 1, 2, 80)])
    assert g.confirms == [A] and e.value.done == []
    assert "Pt 可能已经花了" in e.value.message
    g.check_left_list()


def test_long_press_not_opening_detail_retries_then_stops():
    g = Game({A: Card(longpress_fails=99)})
    with pytest.raises(up.UpgradeStop, match=f"{up.LONG_PRESS_TRIES} 次都没打开详情页"):
        g.run([item(A, 1, 2, 80)])
    assert len(g.longpress) == up.LONG_PRESS_TRIES and g.confirms == []
    g.check_left_list()


def test_long_press_retry_succeeds():
    g = Game({A: Card(longpress_fails=1)})
    done = g.run([item(A, 1, 2, 80)])
    assert len(g.longpress) == 2 and [d["to"] for d in done] == [2]
    g.check_left_list()


def test_already_at_target_and_capped_panel_are_skipped():
    """C 在游戏里已经是 Lv40（= 目标）：不开面板、跳过；B 面板只有「MAX Lv40」（已到上限）：跳过；A 照常升。
    Pt 合计在第一张真要升的卡（A）上按剩下的卡算。"""
    g = Game({C: Card(detail="detail-capped-dmm.jpg"), B: Card(panel="panel-capped-dmm.jpg"), A: Card()})
    done = g.run([item(C, 1, 40, 75_900, GUNUNU), item(B, 1, 40, 75_900), item(A, 1, 2, 80)])
    assert [(d["support_card_id"], d.get("skipped"), d["to"]) for d in done] == [(C, "already", 40), (B, "capped", None),
                                                                                  (A, None, 2)]  # fmt: skip
    assert g.confirms == [A]
    g.check_left_list()


def test_jewel_prompt_after_confirm_is_cancelled():
    g = Game({A: Card(after_confirm=(JEWEL,))})
    with pytest.raises(up.UpgradeStop, match="ジュエル"):
        g.run([item(A, 1, 2, 80)])
    assert ("jewel", (240, 775)) in g.taps  # 点的是框里的キャンセル
    g.check_left_list()


def test_card_not_in_list_stops_after_cancel():
    g = Game({A: Card()})
    with pytest.raises(up.UpgradeStop, match="没找到"):
        g.run([item(B, 1, 40, 75_900)])
    assert g.longpress == [] and g.confirms == []
    g.check_left_list()


def test_long_press_opened_another_card_stops_without_spending():
    """长按到了旁边的卡（同稀有度、同等级、同上限，等级 / 上限 / 消耗都比不出来）：详情页右上角卡名对不上，
    「≪」回列表、停下，不开面板。"""
    g = Game({A: Card()})
    with pytest.raises(up.UpgradeStop, match="不是「みいつけた。」") as e:
        g.run([item(A, 1, 2, 80, "みいつけた。")])
    assert e.value.code == up.UPGRADE_FAIL_EXIT
    assert ("detail", su.DETAIL_UPGRADE) not in g.taps and g.confirms == []
    assert ("detail", su.DETAIL_BACK) in g.taps
    g.check_left_list()


def test_detail_title_read_for_capped_card():
    """「ぐぬぬぬぬ…………！」整帧读成「<cacawaぬ...」，裁图读得出：照样认得出是这张卡。"""
    g = Game({C: Card(detail="detail-capped-dmm.jpg")})
    done = g.run([item(C, 1, 40, 75_900, GUNUNU)])
    assert [d.get("skipped") for d in done] == ["already"]
    g.check_left_list()


def test_long_press_retry_without_card_in_list_stops():
    """长按没打开详情页、回来列表里找不到这张卡了（还在滚 / 认错）：不按旧坐标再按，停下。"""
    g = Game({A: Card(longpress_fails=1, vanish_after_fail=True)})
    with pytest.raises(up.UpgradeStop, match="找不到"):
        g.run([item(A, 1, 2, 80)])
    assert len(g.longpress) == 1 and g.confirms == []
    g.check_left_list()


def test_pt_short_detected_before_max_button():
    """Pt 不够时「>>」可能只跳到买得起的等级（实机没拍到）：在默认 +1 的面板上就拿持有 Pt 比合计，退出码 8，不按「>>」。"""
    g = Game({B: Card(after_max="panel-gt-dmm.jpg")})

    def poor(img, texts):
        p = g.read_panel(img, texts)
        return None if p is None else {**p, "held": 1_000}

    with pytest.raises(up.UpgradeStop) as e:
        g.run([item(B, 1, 40, 75_900)], read_panel=poor)
    assert e.value.code == up.PT_SHORT_EXIT
    assert e.value.message.startswith(up.pt_short_message(75_900, 1_000))
    assert ("panel", su.PANEL_MAX) not in g.taps and g.confirms == []
    g.check_left_list()


def test_pt_short_with_unreadable_remaining_still_exit_8():
    """持有 Pt 不够 +1 级时剩余可能是负数 / 读不出（消耗 None）：照样按持有 Pt 报不够，退出码 8。"""
    g = Game({A: Card()})

    def poor(img, texts):
        p = g.read_panel(img, texts)
        return None if p is None else {**p, "held": 50, "left": None, "cost": None}

    with pytest.raises(up.UpgradeStop) as e:
        g.run([item(A, 1, 2, 80)], read_panel=poor)
    assert e.value.code == up.PT_SHORT_EXIT and e.value.message.startswith(up.pt_short_message(80, 50))
    assert g.confirms == []
    g.check_left_list()


def test_panel_changed_before_confirm_cancels():
    """调好「>>」（Lv1→40）、核对过消耗后，确认前再截一张面板变成 Lv1→3：不确认，面板キャンセル。"""
    g = Game({B: Card(drift="panel-gt-dmm.jpg")})
    with pytest.raises(up.UpgradeStop, match="确认前") as e:
        g.run([item(B, 1, 40, 75_900)])
    assert e.value.code == up.UPGRADE_FAIL_EXIT
    assert g.confirms == [] and ("panel", su.PANEL_CANCEL) in g.taps
    g.check_left_list()


def test_panel_gone_after_max_button_stops_without_more_taps():
    """按了「>>」后面板收起来了（读不到面板）：不拿旧读数再按「>>」/「>」，不点面板キャンセル（画面不是面板），不确认。"""
    g = Game({B: Card(after_max="detail-lv1of40-dmm.jpg")})
    with pytest.raises(up.UpgradeStop, match="点击后强化面板读不出来，没有升级") as e:
        g.run([item(B, 1, 40, 75_900)])
    assert e.value.code == up.UPGRADE_FAIL_EXIT
    assert [xy for _v, xy in g.taps].count(su.PANEL_MAX) == 1
    assert su.PANEL_PLUS not in [xy for _v, xy in g.taps]
    assert ("detail", su.PANEL_CANCEL) not in g.taps and g.confirms == []
    g.check_left_list()


class _SlowPanelGame(Game):
    """点「>>」后第 1 张截图还是点之前的面板（点击还没生效），之后面板收起成详情页（独立复核 a8d30f46 找到的时序）。"""

    def __init__(self, cards):
        super().__init__(cards)
        self.pending = 0

    def click(self, x, y):
        before = self.frame
        super().click(x, y)
        if self.near(x, y, su.PANEL_MAX) and self.view == "detail":
            self.pending, self.after = 1, self.frame
            self.view, self.frame = "panel", before

    def shoot(self):
        if self.pending:
            self.pending -= 1
            img = _img(self.frame)
            self.view, self.frame = "detail", self.after
            return img
        return super().shoot()


def test_stale_panel_frame_then_gone_never_taps_panel_buttons_off_panel():
    """点「>>」后先截到一张点之前的旧面板、随后面板收起：这一轮最后一帧不是面板，不能拿那张旧帧再按「>>」/「>」，
    也不在非面板画面上点面板キャンセル；不确认。"""
    g = _SlowPanelGame({B: Card(after_max="detail-lv1of40-dmm.jpg")})
    with pytest.raises(up.UpgradeStop) as e:
        g.run([item(B, 1, 40, 75_900)])
    assert e.value.code == up.UPGRADE_FAIL_EXIT
    off_panel = [(v, xy) for v, xy in g.taps if v != "panel" and xy in (su.PANEL_MAX, su.PANEL_PLUS, su.PANEL_CANCEL)]
    assert off_panel == []
    assert g.confirms == []


def test_verified_card_counted_even_if_back_to_list_stops(monkeypatch):
    """回读核对通过后点「≪」时停下（back_to_list 抛 UpgradeStop）：这张卡已经升好，要进 e.done（方案 / 库存要记新等级）。"""
    g = Game({A: Card()})
    real = up._Flow.back_to_list

    def back(self, why=""):
        if g.confirms:
            raise up.UpgradeStop("测试：点「≪」前画面不对")
        return real(self, why)

    monkeypatch.setattr(up._Flow, "back_to_list", back)
    with pytest.raises(up.UpgradeStop) as e:
        g.run([item(A, 1, 2, 80)])
    assert g.confirms == [A]
    assert [(d["support_card_id"], d["to"]) for d in e.value.done] == [(A, 2)]


def test_device_error_mid_run_keeps_done():
    """第 2 张卡截图时设备断了（不是 UpgradeStop）：异常照原样往上抛，但带上已经升好的第 1 张（.done）。"""
    from hiro.devices.base import DeviceUnavailable

    g = Game({A: Card(), B: Card(after_confirm=("after-confirm-anim-dmm.jpg", "detail-capped-dmm.jpg"))})
    shoot = g.shoot

    def flaky():
        if g.confirms == [A] and g.view == "list":
            raise DeviceUnavailable("测试：设备断了")
        return shoot()

    g.shoot = flaky
    with pytest.raises(DeviceUnavailable) as e:
        g.run([item(A, 1, 2, 80), item(B, 1, 40, 75_900)])
    assert [(d["support_card_id"], d["to"]) for d in getattr(e.value, "done", [])] == [(A, 2)]


def test_late_detail_after_long_press_is_not_pressed_again():
    """长按后详情页过了 OPEN_WAIT_S 才出来：再按前重截一张，已经是详情页就不按（按下去会落在详情页的按钮上），停下。"""
    shots = int(up.OPEN_WAIT_S / up.POLL_S) + 1  # 等详情页那一轮截的张数：之后的下一张就是详情页
    g = Game({A: Card(late_detail=shots)})
    with pytest.raises(up.UpgradeStop, match=r"详情页过了 6 秒才出来.*没有再按") as e:
        g.run([item(A, 1, 2, 80)])
    assert e.value.code == up.UPGRADE_FAIL_EXIT
    assert [v for v, _x, _y in g.presses] == ["list"]
    assert ("detail", su.DETAIL_UPGRADE) not in g.taps and g.confirms == []
    g.check_left_list()


def test_other_card_detail_gone_before_back_does_not_tap_back():
    """卡名对不上，要点「≪」时画面已经不是详情页（自己回到了列表）：不点「≪」（列表上那个位置可能是别的东西），停下。"""
    g = Game({A: Card(detail_to_list_after=2)})
    with pytest.raises(up.UpgradeStop, match="不是「みいつけた。」") as e:
        g.run([item(A, 1, 2, 80, "みいつけた。")])
    assert e.value.code == up.UPGRADE_FAIL_EXIT
    assert not any(g.near(x, y, su.DETAIL_BACK) for _v, (x, y) in g.taps)
    assert ("detail", su.DETAIL_UPGRADE) not in g.taps and g.confirms == []
    g.check_left_list()


def test_panel_must_match_twice_before_confirm():
    """确认前要连着两张新截图都是核对过的 Lv1→40、75,900 Pt：第 1 张对、第 2 张变成 Lv1→3，不确认，面板キャンセル。"""
    g = Game({B: Card(drift="panel-gt-dmm.jpg", drift_after=3)})
    with pytest.raises(up.UpgradeStop, match="确认前") as e:
        g.run([item(B, 1, 40, 75_900)])
    assert e.value.code == up.UPGRADE_FAIL_EXIT
    assert g.confirms == [] and ("panel", su.PANEL_CANCEL) in g.taps
    g.check_left_list()


def test_stop_after_first_card_says_what_was_upgraded():
    """第 1 张升好了，第 2 张才发现库存过期：停下说明里写出已经升好的卡（花掉的 Pt 在哪）。"""
    g = Game({A: Card(), B: Card()})
    with pytest.raises(up.UpgradeStop, match="库存过期") as e:
        g.run([item(A, 1, 2, 80, YATTO), item(B, 5, 40, 75_000)])
    assert [d["support_card_id"] for d in e.value.done] == [A]
    assert "停下前已经升好：「やっと見つけたぞ！」Lv1→2（80 Pt）" in e.value.message
    g.check_left_list()


def test_missing_card_name_stops_before_touching_the_game():
    g = Game({A: Card()})
    opened = []
    with pytest.raises(up.UpgradeStop, match="卡名"):
        up.upgrade(g.device(), [item(A, 1, 2, 80, None)], open_list=lambda: opened.append(1), read_list=g.read_list)
    assert opened == [] and g.taps == []


def test_unknown_master_cost_stops_before_touching_the_game():
    g = Game({A: Card()})
    opened = []
    with pytest.raises(up.UpgradeStop, match="主数据查不到"):
        up.upgrade(g.device(), [item(A, 1, 2, None)], open_list=lambda: opened.append(1), read_list=g.read_list)
    assert opened == [] and g.taps == []


def test_parse_spec():
    assert up.parse_spec("s_card-3-0079:40, s_card-2-0002:50") == [("s_card-3-0079", 40), ("s_card-2-0002", 50)]
    for bad in ("s_card-3-0079", "s_card-3-0079:x", ":40", "s_card-3-0079:61"):
        with pytest.raises(ValueError):
            up.parse_spec(bad)


# ---------------------------------------------------------------- 游戏里已经手动升过一点（12-10 第 78 张：方案 Lv1、游戏 Lv2、目标 40）
# 面板帧都是 Lv1 上拍的：按 Lv2 改写读数（+1 是 Lv2→3、160 Pt；「>>」是 Lv2→40、75,900 − 80 = 75,820 Pt）
LV2_PANEL = {"panel-plus1-dmm.jpg": (3, 160), "panel-max-dmm.jpg": (40, 75_820)}
MASTER_0079 = {(1, 2): 80, (1, 3): 240, (1, 40): 75_900, (2, 3): 160, (2, 40): 75_820}  # s_card-3-0079 的 totalExp 差


def _lv2_panel(g, held=None):
    def read(img, texts):
        p = g.read_panel(img, texts)
        hit = LV2_PANEL.get(g.name_of(img))
        if p is None or p.get("capped") or hit is None or g.card != A:
            return p if p is None or held is None else {**p, "held": held}
        have = p["held"] if held is None else held
        return {**p, "from": 2, "to": hit[0], "cost": hit[1], "held": have, "left": have - hit[1]}

    return read


@pytest.fixture
def master_0079(monkeypatch):
    from hiro.brain import support_upgrade as cost_of

    asked = []

    def cost(cid, now, target):
        asked.append((cid, now, target))
        return MASTER_0079.get((now, target))

    monkeypatch.setattr(cost_of, "cost", cost)
    return asked


def _lv2_card():
    return Card(detail="detail-lv2of40-dmm.jpg", after_confirm=("after-confirm-anim-dmm.jpg", "detail-capped-dmm.jpg"))


def test_game_level_above_plan_continues_from_actual_level(master_0079):
    """方案 Lv1、游戏里已经手动升到 Lv2、目标 40：按游戏里的 Lv2 接着升，消耗按主数据 Lv2→40 重算（75,820），
    面板「Lv2 → Lv40」、75,820 Pt 才确认；结果记 from=2、pt=75,820。"""
    g = Game({A: _lv2_card()})
    done = g.run([item(A, 1, 40, 75_900)], read_panel=_lv2_panel(g))
    assert [(d["support_card_id"], d["from"], d["to"], d["pt"]) for d in done] == [(A, 2, 40, 75_820)]
    assert (A, 2, 40) in master_0079
    assert g.confirms == [A] and ("panel", su.PANEL_MAX) in g.taps
    g.check_left_list()


def test_panel_from_plan_level_while_game_is_higher_stops_before_max(master_0079):
    """详情页读到 Lv2（方案 Lv1）、面板却还是「Lv1 → …」（真实 Lv1 面板帧）：面板和详情页对不上，按「>>」前就停，不确认。"""
    g = Game({A: _lv2_card()})
    with pytest.raises(up.UpgradeStop, match="对不上"):
        g.run([item(A, 1, 40, 75_900)])
    assert ("panel", su.PANEL_MAX) not in g.taps and g.confirms == []
    g.check_left_list()


@pytest.mark.master  # 真主数据：s_card-3-0079 totalExp Lv40 75,900 − Lv2 80 = 75,820
def test_game_level_above_plan_uses_real_master_cost():
    g = Game({A: _lv2_card()})
    done = g.run([item(A, 1, 40, 75_900)], read_panel=_lv2_panel(g))
    assert [(d["from"], d["to"], d["pt"]) for d in done] == [(2, 40, 75_820)]


def test_actual_level_pt_check_uses_recomputed_total(master_0079):
    """持有 75,850：按方案 Lv1 算要 75,900（不够），按游戏里的 Lv2 重算只要 75,820（够）——照升。"""
    g = Game({A: _lv2_card()})
    done = g.run([item(A, 1, 40, 75_900)], read_panel=_lv2_panel(g, held=75_850))
    assert [(d["from"], d["pt"]) for d in done] == [(2, 75_820)] and g.confirms == [A]
    g.check_left_list()


def test_actual_level_pt_total_includes_remaining_cards(master_0079):
    """第一张真要升的卡按实际等级重算后，合计还要加上后面的卡：75,820 + 80 = 75,900 > 持有 75,850 → 一张不升，退出码 8。"""
    g = Game({A: _lv2_card(), B: Card()})
    with pytest.raises(up.UpgradeStop) as e:
        g.run([item(A, 1, 40, 75_900), item(B, 1, 2, 80)], read_panel=_lv2_panel(g, held=75_850))
    assert e.value.code == up.PT_SHORT_EXIT
    assert e.value.message.startswith(up.pt_short_message(75_900, 75_850))
    assert g.confirms == [] and e.value.done == [] and ("panel", su.PANEL_MAX) not in g.taps
    g.check_left_list()


def test_actual_level_cost_unknown_stops_before_panel(monkeypatch):
    """游戏等级在方案和目标之间、但主数据查不到实际等级的消耗：不开面板，停下。"""
    from hiro.brain import support_upgrade as cost_of

    monkeypatch.setattr(cost_of, "cost", lambda cid, now, target: None)
    g = Game({A: _lv2_card()})
    with pytest.raises(up.UpgradeStop, match="主数据查不到") as e:
        g.run([item(A, 1, 40, 75_900)], read_panel=_lv2_panel(g))
    assert e.value.code == up.UPGRADE_FAIL_EXIT
    assert ("detail", su.DETAIL_UPGRADE) not in g.taps and g.confirms == []
    g.check_left_list()


def test_game_level_below_plan_is_stale(master_0079):
    """游戏 Lv1 比方案的 Lv2 还低：库存过期，不开面板、不花 Pt。"""
    g = Game({A: Card()})
    with pytest.raises(up.UpgradeStop, match="库存过期，请重扫支援卡") as e:
        g.run([item(A, 2, 40, 75_820)])
    assert "方案里是 Lv2，游戏里是 Lv1" in e.value.message
    assert ("detail", su.DETAIL_UPGRADE) not in g.taps and g.confirms == [] and master_0079 == []
    g.check_left_list()


def test_game_level_above_target_is_stale(master_0079):
    """游戏 Lv40 比目标 Lv30 还高：库存过期，不开面板。"""
    g = Game({C: Card(detail="detail-capped-dmm.jpg")})
    with pytest.raises(up.UpgradeStop, match="库存过期，请重扫支援卡") as e:
        g.run([item(C, 1, 30, 21_000, GUNUNU)])
    assert "游戏里是 Lv40" in e.value.message
    assert ("detail", su.DETAIL_UPGRADE) not in g.taps and g.confirms == [] and master_0079 == []
    g.check_left_list()


def test_device_error_while_leaving_after_stop_keeps_done(monkeypatch):
    """第 1 张升好、第 2 张库存过期停下，收尾退出列表时设备又出错：新异常也要带上 done（第 1 张要记进方案和库存）。"""
    from hiro.devices.base import DeviceUnavailable

    def broken_leave(self):
        raise DeviceUnavailable("测试：收尾时设备断了")

    monkeypatch.setattr(up._Flow, "leave", broken_leave)
    g = Game({A: Card(), B: Card()})
    with pytest.raises(DeviceUnavailable) as e:
        g.run([item(A, 1, 2, 80), item(B, 5, 40, 75_000)])
    assert [(d["support_card_id"], d["to"]) for d in getattr(e.value, "done", [])] == [(A, 2)]
