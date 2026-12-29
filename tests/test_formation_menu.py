"""编成菜单写入（hiro.produce.formation_menu）：菜单页读取（实机帧在私有 fixtures）、导航（假设备）、写入后回读核对。"""

import dataclasses
from pathlib import Path
from types import SimpleNamespace as NS

from hiro.produce import formation_menu as fm
from hiro.produce.formation_writer import Device, FormationWriteError

import numpy as np
import pytest

FIX = Path(__file__).parent / "fixtures" / "formation_menu"


def _frame(name):
    import cv2

    p = FIX / f"{name}.jpg"
    if not p.exists():
        pytest.skip(f"需要样例 {p}")
    return cv2.imread(str(p))


def _ocr(img):
    from hiro.vision.ocr import screen_texts

    return [(t.text, 1.0, tuple(int(v) for v in t.rect)) for t in screen_texts(img)]


@pytest.mark.parametrize("name, want", [
    ("hajime-support1", {"mode": "hajime", "tab": "support", "number": 1}),
    ("hif-memory1", {"mode": "hif", "tab": "memory", "number": 1}),
    ("hif-support20", {"mode": "hif", "tab": "support", "number": 20}),  # 编号 OCR 是「三 20/20」
    ("hif-memory20", {"mode": "hif", "tab": "memory", "number": 20}),
    ("switch-dialog", None),  # 切替框盖着
    ("hif-memory-picker", None),  # 回忆选择页
    ("home-popup", None),
])  # fmt: skip
def test_read_menu_on_device_frames(name, want):
    img = _frame(name)
    m = fm.read_menu(img, fm._texts(img, _ocr))
    if want is None:
        assert m is None
    else:
        assert {k: m[k] for k in want} == want and m["buttons"]["switch"] is not None


def test_read_memory_icons_big_row():
    """上排大图标：協調 11-17 写好的 メモリー編成 20 = 方案的四张卡；H.I.F 1 号第 4 格分数刚过线、靠领先认出。"""
    assert [r["card"] for r in fm.read_memory_icons(_frame("hif-memory20"))] == [
        "men-2_004",
        "act-1_037",
        "act-3_039",
        "men-3_002",
    ]
    reads = fm.read_memory_icons(_frame("hif-memory1"))
    assert all(r["known"] for r in reads) and reads[3]["card"] == "act-3_049"


def test_read_mode_labels():
    t = lambda s: [(s, (63, 45, 250, 70))]  # noqa: E731
    assert fm.read_mode(t("定期公演『初』")) == "hajime"
    assert fm.read_mode(t("HatsuboshiIDOLFESTIVAL")) == "hif"
    assert fm.read_mode(t("NEXTIDOLAUDITION")) == "nia"
    assert fm.read_mode([("定期公演『初』", (63, 300, 250, 330))]) is None  # 不在左上角


# ---------------------------------------------------------------- 导航（假设备）
class FakeGame:
    """菜单状态机：shoot 给当前状态，click 按坐标改状态；read_menu / _texts 换成读状态。"""

    def __init__(self, mode="hajime", tab="support", number=1, where="menu"):
        self.mode, self.tab, self.number, self.where = mode, tab, number, where
        self.pick = None
        self.locked: set[str] = set()  # 没解锁的模式：横幅带「…で解放」，点了选不上
        self.clicks = []

    def shoot(self):
        return dict(vars(self))

    def click(self, x, y):
        self.clicks.append((x, y))
        if self.where == "home":
            if (x, y) == fm.IDOL_TAB:
                self.where = "idol_panel"
        elif self.where == "idol_panel":
            if (x, y) == (243, 832):
                self.where = "submenu"  # 「プロデュース編成・スキルカード」→ 弹出子菜单
            else:
                raise AssertionError(f"点了不该点的地方 {(x, y)}（{self.where}）")
        elif self.where == "submenu":
            if (x, y) == (198, 579):
                self.where = "menu"
            else:
                raise AssertionError(f"点了不该点的地方 {(x, y)}（{self.where}）")
        elif self.where == "dialog":
            banner = next((k for k, v in fm.MODE_BANNERS.items() if v == (x, y)), None)
            if banner and banner not in self.locked:
                self.pick = banner
            elif banner:
                pass  # 锁住的横幅：游戏只弹提示，选不上
            elif (x, y) == (232, 1161):
                self.where = "menu"  # キャンセル（框的中心）
            elif (x, y) == (522, 1161):
                self.mode, self.where = self.pick or self.mode, "menu"
        elif (x, y) == (569, 58):
            self.where = "dialog"
        elif (x, y) == (128, 1092):
            self.tab = "support"
        elif (x, y) == (333, 1093):
            self.tab = "memory"
        elif (x, y) == fm.MEMORY_TILES[0] and self.tab == "memory":
            self.where = "picker"
        elif (x, y) == fm.ARROWS["next"]:
            self.number = min(20, self.number + 1)
        elif (x, y) == fm.ARROWS["prev"]:
            self.number = max(1, self.number - 1)
        else:
            raise AssertionError(f"点了不该点的地方 {(x, y)}（{self.where}）")


def _menu_texts(img):
    if img["where"] == "home":
        return [("ホーム", (330, 1180, 390, 1200)), ("コンテスト", (430, 1180, 520, 1200))]
    if img["where"] == "idol_panel":  # 11-17 Mac 实机：アイドル 面板上是「プロデュース編成・スキルカード」
        return [("プロデュース編成・スキルカード", (110, 818, 376, 846)), ("ホーム", (330, 1180, 390, 1200))]
    if img["where"] == "submenu":  # 弹出的子菜单（实机帧 01-menu-wait-fail：「プロデュース編成」(198,579)）
        return [("編成", (100, 520, 156, 542)), ("プロデュース編成", (140, 567, 256, 591)), ("スキルカード", (130, 630, 220, 654)),
                ("プロデュース編成・スキルカード", (110, 818, 376, 846))]  # fmt: skip
    if img["where"] == "dialog":
        locks = [("いずれかのアイドルの親愛度Lv27で解放", (100, fm.MODE_BANNERS[m][1] + 5, 620, fm.MODE_BANNERS[m][1] + 35))
                 for m in sorted(img["locked"])]  # fmt: skip
        return [("キャンセル", (154, 1144, 311, 1178)), ("決定", (493, 1146, 551, 1176)), *locks]
    return [("menu", (0, 0, 1, 1))]


def _fake_read_menu(img, texts):
    if img["where"] != "menu":
        return None
    return {"mode": img["mode"], "tab": img["tab"], "number": img["number"],
            "buttons": {"switch": (569, 58), "support_tab": (128, 1092), "memory_tab": (333, 1093)}}  # fmt: skip


@pytest.fixture
def game(monkeypatch):
    monkeypatch.setattr(fm, "read_menu", _fake_read_menu)
    g = FakeGame()
    dev = Device(shoot=g.shoot, click=g.click, swipe=lambda *a: None, ocr=lambda img: [(t, 1.0, b) for t, b in _menu_texts(img)],
                 sleep=lambda s: None)  # fmt: skip
    return g, dev


def test_menu_from_home_switch_mode_tab_and_set(game):
    g, dev = game
    g.where = "home"
    menu = fm.Menu(dev)
    menu.open()
    assert g.where == "menu"
    assert menu.ensure_mode("hif")["mode"] == "hif"
    assert menu.ensure_tab("memory")["tab"] == "memory"
    assert menu.ensure_set(5)["number"] == 5
    assert menu.ensure_set(3)["number"] == 3
    assert g.clicks.count(fm.ARROWS["next"]) == 4 and g.clicks.count(fm.ARROWS["prev"]) == 2


def test_menu_stops_off_page(game):
    g, dev = game
    g.where = "somewhere"
    with pytest.raises(FormationWriteError, match="不在首页"):
        fm.Menu(dev).open()


def test_ensure_mode_noop_when_already_there(game):
    g, dev = game
    fm.Menu(dev).ensure_mode("hajime")
    assert g.clicks == []  # 已经是这个模式：一下都不点


def test_ensure_set_stuck_arrow_stops(game, monkeypatch):
    """点了箭头编号不变（翻不动 / 点没生效）：等一会儿就停，不乱点。"""
    _g, dev = game
    monkeypatch.setattr(fm, "WAIT_TRIES", 2)
    dev.click = lambda x, y: None
    with pytest.raises(FormationWriteError, match="编成号从 1 变"):
        fm.Menu(dev).ensure_set(2)
    with pytest.raises(ValueError):
        fm.Menu(dev).ensure_set(21)


def test_ensure_set_retaps_dropped_arrow(game, monkeypatch):
    """11-21 DMM：翻号时有一下点击丢了：编号没变就再点（最多 ARROW_RETRIES 次）。"""
    g, dev = game
    monkeypatch.setattr(fm, "WAIT_TRIES", 2)
    real, dropped = g.click, []

    def flaky(x, y):
        if (x, y) == fm.ARROWS["next"] and g.number == 2 and not dropped:
            dropped.append(1)
            return
        real(x, y)

    dev.click = flaky
    assert fm.Menu(dev).ensure_set(4)["number"] == 4 and dropped == [1]


def test_ensure_tab_retaps_dropped_click(game, monkeypatch):
    """N52（G3 第 4 轮 11-26 Windows DMM）：切页签那一下点击丢了：没切过去就再点，不是点一次 14 秒就停。"""
    g, dev = game
    g.where, g.tab = "menu", "memory"
    monkeypatch.setattr(fm, "WAIT_TRIES", 2)
    real, dropped = g.click, []

    def flaky(x, y):
        if (x, y) == (128, 1092) and not dropped:
            dropped.append(1)
            return
        real(x, y)

    dev.click = flaky
    assert fm.Menu(dev).ensure_tab("support")["tab"] == "support" and dropped == [1]


def test_ensure_tab_gives_up_with_plain_message(game, monkeypatch):
    g, dev = game
    g.where, g.tab = "menu", "memory"
    monkeypatch.setattr(fm, "WAIT_TRIES", 1)
    dev.click = lambda x, y: None  # 一直没反应
    with pytest.raises(fm.FormationWriteError, match="支援卡") as e:
        fm.Menu(dev).ensure_tab("support")
    assert "support" not in str(e.value)


# ---------------------------------------------------------------- 写入 + 回读
PLAN = {"memory": {"set": 20, "chosen": [{"card_id": f"p_card-02-men-2_00{i}", "cell": [i, 0], "key": "k"} for i in range(1, 5)]},
        "support": {"set": 20, "own": [{"support_card_id": f"s_card-{i}"} for i in range(5)]}}  # fmt: skip


def _reads(cards):
    return [{"slot": i, "card": c, "known": c is not None} for i, c in enumerate(cards)]


def test_write_memory_only_changes_wrong_slots_and_reads_back(monkeypatch):
    seq = [_reads(["men-2_001", "act-9_999", "men-2_003", None])] * 2 + [
        _reads(["men-2_001", "men-2_002", "men-2_003", "men-2_004"])
    ] * 2
    it = iter(seq)
    monkeypatch.setattr(fm, "read_memory_icons", lambda img: next(it))
    calls = []
    monkeypatch.setattr(
        fm, "fix_memory", lambda dev, plan, **kw: calls.append(kw["slots"]) or [{"slot": 1}, {"slot": 3}]
    )
    dev = Device(shoot=lambda: None, click=None, swipe=None, sleep=lambda s: None)
    assert fm.write_memory(dev, PLAN, make_picker=None) == [{"slot": 1}, {"slot": 3}]
    assert calls == [fm.MEMORY_TILES]


def test_write_memory_totals_check_error_does_not_fail_the_write(monkeypatch):
    """回读已经通过：参数合计核对（只是核对、写日志）里 OCR / 截图出异常，不能让写编成算失败（#492 review）。"""
    seq = [_reads(["men-2_001", "act-9_999", "men-2_003", None])] * 2 + [
        _reads(["men-2_001", "men-2_002", "men-2_003", "men-2_004"])
    ] * 2
    it = iter(seq)
    monkeypatch.setattr(fm, "read_memory_icons", lambda img: next(it))
    monkeypatch.setattr(fm, "fix_memory", lambda dev, plan, **kw: [{"slot": 1}, {"slot": 3}])

    def boom(dev, plan):
        raise RuntimeError("OCR 后端挂了")

    monkeypatch.setattr(fm, "check_memory_totals", boom)
    dev = Device(shoot=lambda: None, click=None, swipe=None, sleep=lambda s: None)
    assert fm.write_memory(dev, PLAN, make_picker=None) == [{"slot": 1}, {"slot": 3}]


def test_write_memory_read_back_mismatch_stops(monkeypatch):
    it = iter(
        [_reads(["men-2_001", None, "men-2_003", "men-2_004"])] * 2
        + [_reads(["men-2_001", "act-1_001", "men-2_003", "men-2_004"])] * 2
    )
    monkeypatch.setattr(fm, "read_memory_icons", lambda img: next(it))
    monkeypatch.setattr(fm, "fix_memory", lambda dev, plan, **kw: [{"slot": 1}])
    dev = Device(shoot=lambda: None, click=None, swipe=None, sleep=lambda s: None)
    with pytest.raises(FormationWriteError, match="回读还差"):
        fm.write_memory(dev, PLAN, make_picker=None)


def test_write_memory_dry_run_touches_nothing(monkeypatch):
    monkeypatch.setattr(fm, "read_memory_icons", lambda img: _reads(["men-2_001", "x-1_1", "men-2_003", "men-2_004"]))
    monkeypatch.setattr(fm, "fix_memory", lambda *a, **k: pytest.fail("dry-run 不该写"))
    dev = Device(shoot=lambda: None, click=lambda *a: pytest.fail("dry-run 不该点"), swipe=None, sleep=lambda s: None)
    assert fm.write_memory(dev, PLAN, make_picker=None, dry_run=True) == [
        {"slot": 1, "to": "men-2_002", "dry_run": True}
    ]


def test_write_support_uses_formation_view_and_reads_back(monkeypatch):
    pages = iter([{"view": "formation", "slots": [{"support_card_id": f"s_card-{i}"} for i in (0, 1, 9, 3, 4)]}] * 2
                 + [{"view": "formation", "slots": [{"support_card_id": f"s_card-{i}"} for i in range(5)]}] * 2)  # fmt: skip
    seen = []
    monkeypatch.setattr(fm, "fix_support", lambda dev, plan, **kw: seen.append(kw["view"]) or [{"slot": 2}])
    dev = Device(shoot=lambda: None, click=None, swipe=None, sleep=lambda s: None)
    assert fm.write_support(dev, PLAN, read_formation=lambda img: next(pages), read_list=None) == [{"slot": 2}]
    assert seen == ["formation"]


def test_run_order_and_sets(game, monkeypatch):
    g, dev = game
    done = []
    monkeypatch.setattr(
        fm, "write_support", lambda dev, plan, **kw: done.append(("support", g.mode, g.tab, g.number)) or []
    )
    monkeypatch.setattr(
        fm, "write_memory", lambda dev, plan, mp, **kw: done.append(("memory", g.mode, g.tab, g.number)) or []
    )
    out = fm.run(dev, {"support": {"set": 4}, "memory": {"set": 6}}, "nia")
    assert done == [("support", "nia", "support", 4), ("memory", "nia", "memory", 6)] and out == {
        "support": [],
        "memory": [],
    }
    with pytest.raises(FormationWriteError, match="memory.set"):  # noqa: RUF043
        fm.run(dev, {"support": {"set": 4}, "memory": {}}, "nia", what=("memory",))


def test_menu_requires_ocr():
    with pytest.raises(ValueError):
        fm.Menu(NS(ocr=None))


def test_open_taps_submenu_item_on_device_frame(monkeypatch):
    """11-17 Mac：アイドル 面板弹出的子菜单（实机帧）。要点子菜单里的「プロデュース編成」(198,579)，
    不是面板按钮「プロデュース編成・スキルカード」(243,832)。"""
    img = _frame("idol-submenu")
    clicks = []
    state = {"menu": False}
    monkeypatch.setattr(
        fm,
        "read_menu",
        lambda im, texts: {"mode": "hajime", "tab": "support", "number": 1, "buttons": {}} if state["menu"] else None,
    )

    def click(x, y):
        clicks.append((x, y))
        state["menu"] = True

    dev = Device(shoot=lambda: img, click=click, swipe=lambda *a: None, ocr=_ocr, sleep=lambda s: None)
    fm.Menu(dev).open()
    assert len(clicks) == 1 and abs(clicks[0][0] - 198) < 20 and abs(clicks[0][1] - 579) < 20


def test_set_number_reread_when_digit_dropped(monkeypatch):
    """11-20 Windows MuMu：整帧 OCR 把「9/20」读成「/20」，认不出编成页、翻号卡住。裁下来按 2 倍重读能认出编号
    （不手动放大：review #11，RapidOCR 4 倍以上会多读杂字）。"""
    import hiro.vision.ocr as ocr

    seen = []

    def fake(img, scale=3.0, **kw):
        seen.append((img.shape, scale))
        return [("9/20", 0.9, (0, 0, 1, 1))]

    monkeypatch.setattr(ocr, "ocr_boxes", fake)
    img = np.zeros((1280, 720, 3), np.uint8)
    texts = [("/20", (82, 948, 139, 975)), ("おまかせ", (573, 950, 655, 973))]
    assert fm._set_number(img, texts) == 9
    ((shape, scale),) = seen
    assert (
        shape[1] == 139 + 10 - (82 - fm.SET_NUMBER_LEFT) and scale == 2
    )  # 只裁「/20」左边一小块，原尺寸交给 OCR 按 2 倍读
    assert fm._set_number(img, [("8/20", (60, 948, 139, 975))]) == 8 and len(seen) == 1  # 读全了不重读
    monkeypatch.setattr(ocr, "ocr_boxes", lambda img, scale=3.0, **kw: [("/20", 0.9, (0, 0, 1, 1))])
    assert fm._set_number(img, texts) is None  # 重读也没有编号：不猜


def test_submenu_item_tolerates_ocr_misread():
    """11-21 DMM：子菜单「プロデュース編成」被读成「プロデュース綿成」。"""
    from hiro.produce.formation_menu import _is_panel, _is_submenu_item

    assert _is_submenu_item("プロデュース編成") and _is_submenu_item("プロデュース綿成")
    assert not _is_submenu_item("プロデュース編成・スキルカード") and not _is_submenu_item("プロデュース")
    assert (
        _is_panel("プロデュース編成・スキルカード")
        and _is_panel("プロデュース綿成・スキルカード")
        and not _is_panel("プロデュース綿成")
    )


def test_find_tolerates_hen_misread():
    """11-21 DMM 小窗口：「編成」读成「綿成 / 縞成」（textnorm 容错，不再列易混字）。"""
    from hiro.produce.formation_menu import _find

    texts = [
        ("サポート編成", (70, 1080, 189, 1104)),
        ("メモリー綿成", (276, 1081, 394, 1103)),
        ("縞成詳細", (566, 1078, 665, 1107)),
    ]
    assert _find(texts, "メモリー編成", y_min=1040) == (276, 1081, 394, 1103)
    assert _find(texts, "サポート編成", y_min=1040) == (70, 1080, 189, 1104)  # 不会认成「メモリー綿成」


def test_open_memory_picker_from_empty_set_and_report_original(game, monkeypatch):
    """11-26 实机：回忆选择页顶栏 = 这份回忆 + 编成里其余 3 格。从全空的编成进去，读到的就是回忆本身的属性（设计 5.3）。
    返回进去前的编成号，扫完切回去。"""
    g, dev = game
    g.mode, g.tab, g.number = "hif", "memory", 20
    # 终审 I4：不只信资料库的编成快照，切过去后现场看 4 格是不是都空
    monkeypatch.setattr(fm, "read_memory_icons", lambda img: [{"empty": img["number"] == 19}] * 4)
    got = fm.open_picker(
        dev,
        "memory",
        ready=lambda img: img["where"] == "picker",
        use_set=lambda mode: ("hif", 19) if mode == "hif" else None,
    )
    assert g.where == "picker" and g.number == 19
    assert got == {"mode": "hif", "set": 20, "used": 19, "used_mode": "hif", "empty": True}


def test_open_memory_picker_without_empty_set_stays(game, monkeypatch):
    g, dev = game
    g.mode, g.tab, g.number = "hif", "memory", 20
    monkeypatch.setattr(fm, "read_memory_icons", lambda img: [{"empty": img["number"] == 19}] * 4)
    got = fm.open_picker(dev, "memory", ready=lambda img: img["where"] == "picker", use_set=lambda mode: None)
    assert g.number == 20 and got == {"mode": "hif", "set": 20, "used": None, "used_mode": None, "empty": False}


def test_snapshot_says_empty_but_set_is_not(game, monkeypatch):
    """快照说 19 号空，现场有回忆（快照之后被写过）：empty=False，属性带偏移，入库时不当作本身属性。"""
    g, dev = game
    g.mode, g.tab, g.number = "hif", "memory", 20
    monkeypatch.setattr(
        fm, "read_memory_icons", lambda img: [{"empty": True}, {"empty": False}, {"empty": True}, {"empty": True}]
    )
    got = fm.open_picker(dev, "memory", ready=lambda img: img["where"] == "picker", use_set=lambda mode: ("hif", 19))
    assert got["used"] == 19 and got["empty"] is False


def test_empty_check_waits_for_icons_to_settle(game, monkeypatch):
    """#478：要去现场核对快照里不知道空不空的编成位，单帧不够——翻过来的头一两帧卡面还在过场、整排看着是空的
    （formation_survey 批量读的注释、11-29 审查）。要读稳了才算空，读稳后有卡就是 empty=False。"""
    g, dev = game
    g.mode, g.tab, g.number = "nia", "memory", 20
    seen = []

    def icons(img):
        seen.append(img["number"])
        if img["number"] != 17:
            return [{"empty": False, "known": True, "card": "x"}] * 4
        n = sum(1 for x in seen if x == 17)
        return (
            [{"empty": True, "known": False, "card": None}] * 4
            if n <= 2
            else [{"empty": False, "known": True, "card": "act-1_021"}] * 4
        )

    monkeypatch.setattr(fm, "read_memory_icons", icons)
    got = fm.open_picker(dev, "memory", ready=lambda img: img["where"] == "picker", use_set=lambda mode: ("nia", 17))
    assert got["used"] == 17 and got["empty"] is False


def test_open_picker_switches_mode_for_empty_set_and_back(game, monkeypatch):
    """当前模式（初）没有空编成：切到 H.I.F 的 19 号扫，扫完（back_to）切回初的 10 号。"""
    g, dev = game
    g.mode, g.tab, g.number = "hajime", "memory", 10
    monkeypatch.setattr(
        fm, "read_memory_icons", lambda img: [{"empty": img["mode"] == "hif" and img["number"] == 19}] * 4
    )
    got = fm.open_picker(dev, "memory", ready=lambda img: img["where"] == "picker", use_set=lambda mode: ("hif", 19))
    assert (
        g.mode == "hif"
        and g.number == 19
        and got == {"mode": "hajime", "set": 10, "used": 19, "used_mode": "hif", "empty": True}
    )
    g.where = "menu"  # 扫完点キャンセル回到编成页
    fm.back_to(dev, got)
    assert (g.mode, g.number) == ("hajime", 10)


def test_open_picker_switches_back_when_picker_never_opens(game, monkeypatch):
    """#116 第二轮审查次要：切到空编成后选择页打不开（报错停下），要把模式和编成号切回去。"""
    g, dev = game
    g.mode, g.tab, g.number = "hajime", "memory", 10
    monkeypatch.setattr(fm, "read_memory_icons", lambda img: [{"empty": True}] * 4)
    from hiro.produce.formation_writer import FormationWriteError

    orig = g.click
    g.click = lambda x, y: (
        None if (x, y) == fm.MEMORY_TILES[0] else orig(x, y)
    )  # 点回忆格没反应：选择页打不开、还在编成页
    dev.click = g.click
    with pytest.raises(FormationWriteError):
        fm.open_picker(dev, "memory", ready=lambda img: False, use_set=lambda mode: ("hif", 19))
    assert (g.mode, g.number) == ("hajime", 10)


# ---------------------------------------------------------------- blank_only（#134 review：开局前自动准备不覆盖玩家后来填的编成位）
def test_write_memory_blank_only_stops_when_slot_has_cards(monkeypatch):
    reads = [dict(r, empty=r["card"] is None) for r in _reads(["act-9_999", None, None, None])]
    monkeypatch.setattr(fm, "read_memory_icons", lambda img: reads)
    monkeypatch.setattr(fm, "fix_memory", lambda *a, **k: pytest.fail("有卡时不该写"))
    dev = Device(shoot=lambda: None, click=None, swipe=None, sleep=lambda s: None)
    with pytest.raises(FormationWriteError, match="已经有卡"):
        fm.write_memory(dev, PLAN, make_picker=None, blank_only=True)


def test_write_memory_blank_only_writes_into_empty_slot(monkeypatch):
    empty = [{"slot": i, "card": None, "known": False, "empty": True} for i in range(4)]
    it = iter([empty] * 4 + [_reads(["men-2_001", "men-2_002", "men-2_003", "men-2_004"])] * 2)
    monkeypatch.setattr(fm, "read_memory_icons", lambda img: next(it))
    monkeypatch.setattr(fm, "fix_memory", lambda dev, plan, **kw: [{"slot": i} for i in range(4)])
    dev = Device(shoot=lambda: None, click=None, swipe=None, sleep=lambda s: None)
    assert len(fm.write_memory(dev, PLAN, make_picker=None, blank_only=True)) == 4


def test_write_support_blank_only_stops_when_slot_has_cards(monkeypatch):
    page = {
        "view": "formation",
        # 认不出的卡：support_card_id 是 None，但读得到等级（同编成位调查的口径），也算有卡
        "slots": [{"support_card_id": None, "level": 40}] + [{"support_card_id": None, "level": None}] * 4,
    }
    monkeypatch.setattr(fm, "fix_support", lambda *a, **k: pytest.fail("有卡时不该写"))
    dev = Device(shoot=lambda: None, click=None, swipe=None, sleep=lambda s: None)
    with pytest.raises(FormationWriteError, match="已经有卡"):
        fm.write_support(dev, PLAN, read_formation=lambda img: page, read_list=None, blank_only=True)


def test_write_support_blank_only_writes_into_empty_slot(monkeypatch):
    """支援卡格没有 empty 字段：全空（认不出卡、也读不到等级）时照常写（#134 review）。"""
    empty = {"view": "formation", "slots": [{"support_card_id": None, "level": None}] * 5}
    full = {"view": "formation", "slots": [{"support_card_id": f"s_card-{i}", "level": 40} for i in range(5)]}
    pages = iter([empty] * 4 + [full] * 2)
    monkeypatch.setattr(fm, "fix_support", lambda dev, plan, **kw: [{"slot": i} for i in range(5)])
    dev = Device(shoot=lambda: None, click=None, swipe=None, sleep=lambda s: None)
    done = fm.write_support(dev, PLAN, read_formation=lambda img: next(pages), read_list=None, blank_only=True)
    assert len(done) == 5


# ---------------------------------------------------------------- N63：动手写之前就记编成号（写到一半停下，重试别把自己写的当成玩家的）
def test_write_memory_calls_on_write_before_fixing(monkeypatch):
    empty = [{"slot": i, "card": None, "known": False, "empty": True} for i in range(4)]
    it = iter([empty] * 4 + [_reads(["men-2_001", "men-2_002", "men-2_003", "men-2_004"])] * 2)
    monkeypatch.setattr(fm, "read_memory_icons", lambda img: next(it))
    order = []
    monkeypatch.setattr(
        fm, "fix_memory", lambda dev, plan, **kw: order.append("fix") or [{"slot": i} for i in range(4)]
    )
    dev = Device(shoot=lambda: None, click=None, swipe=None, sleep=lambda s: None)
    fm.write_memory(dev, PLAN, make_picker=None, blank_only=True, on_write=lambda: order.append("record"))
    assert order == ["record", "fix"]


def test_write_memory_on_write_not_called_when_refused_or_nothing_to_do(monkeypatch):
    calls = []
    reads = [dict(r, empty=r["card"] is None) for r in _reads(["act-9_999", None, None, None])]
    monkeypatch.setattr(fm, "read_memory_icons", lambda img: reads)
    dev = Device(shoot=lambda: None, click=None, swipe=None, sleep=lambda s: None)
    with pytest.raises(FormationWriteError, match="已经有卡"):
        fm.write_memory(dev, PLAN, make_picker=None, blank_only=True, on_write=lambda: calls.append(1))
    done = _reads(["men-2_001", "men-2_002", "men-2_003", "men-2_004"])
    monkeypatch.setattr(fm, "read_memory_icons", lambda img: done)
    fm.write_memory(dev, PLAN, make_picker=None, on_write=lambda: calls.append(1))  # 已经是方案的卡：不用改
    fm.write_memory(dev, PLAN, make_picker=None, dry_run=True, on_write=lambda: calls.append(1))
    assert calls == []


def test_write_support_calls_on_write_only_when_changing(monkeypatch):
    empty = {"view": "formation", "slots": [{"support_card_id": None, "level": None}] * 5}
    full = {"view": "formation", "slots": [{"support_card_id": f"s_card-{i}", "level": 40} for i in range(5)]}
    pages = iter([empty] * 4 + [full] * 2)
    order = []
    monkeypatch.setattr(fm, "fix_support", lambda dev, plan, **kw: order.append("fix") or [{"slot": 0}])
    dev = Device(shoot=lambda: None, click=None, swipe=None, sleep=lambda s: None)
    fm.write_support(
        dev, PLAN, read_formation=lambda img: next(pages), read_list=None, on_write=lambda: order.append("record")
    )
    assert order == ["record", "fix"]


def test_run_passes_kind_and_set_to_on_write(monkeypatch):
    """#191 review：run() 里的接线——每一样按自己的 kind 和编成号回调（循环里绑定，不能都变成最后一样）。"""

    class FakeMenu:
        def __init__(self, dev):
            pass

        def open(self):
            pass

        def ensure_mode(self, mode):
            pass

        def ensure_tab(self, kind):
            pass

        def ensure_set(self, n):
            pass

    monkeypatch.setattr(fm, "Menu", FakeMenu)
    monkeypatch.setattr(fm, "write_support", lambda dev, plan, *, on_write=None, **kw: on_write() or [])
    monkeypatch.setattr(fm, "write_memory", lambda dev, plan, mp, *, on_write=None, **kw: on_write() or [])
    got = []
    plan = {"support": {"set": 18}, "memory": {"set": 13}}
    fm.run(None, plan, "hajime", on_write=lambda kind, n: got.append((kind, n)))
    assert got == [("support", 18), ("memory", 13)]


def _fail_fix_memory(monkeypatch, after_reads):
    """fix_memory 中途抛错；之后回读这一页给 after_reads。"""
    from hiro.produce.memory_filter import MemoryFilterError

    empty = [{"slot": i, "card": None, "known": False, "empty": True} for i in range(4)]
    it = iter([empty] * 4 + [after_reads] * 4)
    monkeypatch.setattr(fm, "read_memory_icons", lambda img: next(it))

    def boom(*a, **k):
        raise MemoryFilterError("认不出排序方向")

    monkeypatch.setattr(fm, "fix_memory", boom)
    return Device(shoot=lambda: None, click=None, swipe=None, sleep=lambda s: None)


def test_record_undone_when_write_failed_before_any_change(monkeypatch):
    """#191 review：动手前记了号，结果一格都没改就失败（这一页和动手前一样）：撤掉记录。"""
    empty = [{"slot": i, "card": None, "known": False, "empty": True} for i in range(4)]
    dev = _fail_fix_memory(monkeypatch, empty)
    undone = []
    with pytest.raises(RuntimeError):
        fm.write_memory(dev, PLAN, make_picker=None, blank_only=True, on_write=lambda: lambda: undone.append(1))
    assert undone == [1]


def test_record_kept_when_write_failed_after_partial_change(monkeypatch):
    """写了两格才失败（N63 现场）：保留记录，重试时能接着覆盖自己写了一半的。"""
    dev = _fail_fix_memory(monkeypatch, _reads(["men-2_001", "men-2_002", None, None]))
    undone = []
    with pytest.raises(RuntimeError):
        fm.write_memory(dev, PLAN, make_picker=None, blank_only=True, on_write=lambda: lambda: undone.append(1))
    assert undone == []


def test_ensure_set_stops_on_misread_number(game, monkeypatch):
    """11-29 审查：翻号只凭一帧 OCR。17 读成 18 时原来就当到了，写进玩家的 17 号。点一下编号只会变 1：读到的不是 ±1 就停下。"""
    g, dev = game
    g.number = 16
    real = _fake_read_menu

    def misread(img, texts):
        m = real(img, texts)
        if m is not None and m["number"] == 17:
            m = dict(m, number=18)  # 17 一直读成 18
        return m

    monkeypatch.setattr(fm, "read_menu", misread)
    with pytest.raises(FormationWriteError, match="读数不可信"):
        fm.Menu(dev).ensure_set(18)
    assert g.number != 18  # 没有停在 17 当成 18 往下写


def test_ensure_set_confirms_target_twice(game, monkeypatch):
    """到了目标号要再读一次：第二次读到别的号（一帧读歪）就接着翻，不按读歪的那一帧返回。"""
    g, dev = game
    g.number = 18
    reads = iter([18, 17])  # 第一帧把真正的 17 读成 18，第二帧读对了

    def flaky(img, texts):
        m = _fake_read_menu(img, texts)
        if m is not None:
            n = next(reads, None)
            m = dict(m, number=n if n is not None else m["number"])
        return m

    g.number = 17
    monkeypatch.setattr(fm, "read_menu", flaky)
    assert fm.Menu(dev).ensure_set(18)["number"] == 18
    assert g.number == 18 and g.clicks.count(fm.ARROWS["next"]) == 1


def test_settle_reads_blank_needs_more_frames():
    """全没认出的读数要连续 4 次一样才算稳；认出卡的连续 2 次一样就算。"""
    from hiro.produce.formation_writer import settle_reads

    seq = iter([[None] * 3, [None] * 3, [None] * 3, ["a", None, "b"], ["a", None, "b"]])
    calls = []
    got = settle_reads(lambda: calls.append(1) or next(seq), lambda r: r, tries=10, gap=0, sleep=lambda s: None)
    assert got == ["a", None, "b"] and len(calls) == 5
    blank = settle_reads(lambda: [None] * 3, lambda r: r, tries=10, gap=0, sleep=lambda s: None)
    assert blank == [None] * 3
    seq2 = iter([None, ["x"], ["x"]])  # 页面没认出（None）不算
    assert settle_reads(lambda: next(seq2), lambda r: r, tries=5, gap=0, sleep=lambda s: None) == ["x"]


def test_ensure_set_one_misread_frame_does_not_stop(game, monkeypatch):
    """11-29 复查：一帧读歪不能直接停下。游戏在 17，第一帧读成 18，要去 17：按两次一样的读数算，照样到 17、不点箭头。"""
    g, dev = game
    g.number = 17
    frames = iter([18])

    def flaky(img, texts):
        m = _fake_read_menu(img, texts)
        n = next(frames, None)
        return dict(m, number=n) if m is not None and n is not None else m

    monkeypatch.setattr(fm, "read_menu", flaky)
    assert fm.Menu(dev).ensure_set(17)["number"] == 17 and g.clicks == []


def test_ensure_set_double_tap_is_verified_by_bounce(game, monkeypatch):
    """点一下箭头游戏翻了两号（16 → 18）：不停下，按读数到 18；因为跳过号，往旁边翻一下再翻回来核对，读数对得上就用。"""
    g, dev = game
    g.number = 16
    real_click = g.click
    first = {"done": False}

    def click(x, y):
        real_click(x, y)
        if (x, y) == fm.ARROWS["next"] and not first["done"]:
            first["done"] = True
            real_click(x, y)  # 第一下被游戏算了两次

    dev = dataclasses.replace(dev, click=click)
    assert fm.Menu(dev).ensure_set(18)["number"] == 18
    assert g.number == 18 and fm.ARROWS["prev"] in g.clicks  # 往回翻了一下核对


def test_ensure_set_unstable_initial_read_triggers_bounce(game, monkeypatch):
    """_stable_number 在 SET_REREADS 次内一直没读稳、最后一帧恰好落到目标号时，不能直接返回：必须走 _bounce_ok 核对。"""
    g, dev = game
    g.number = 16
    seq = iter([1, 2, 3, 4, 18])  # 4 次重读全不一致，最后一帧恰好误读成目标 18

    def flaky(img, texts):
        m = _fake_read_menu(img, texts)
        if m is not None and g.number == 16:
            n = next(seq, None)
            if n is not None:
                return dict(m, number=n)
        return m

    monkeypatch.setattr(fm, "read_menu", flaky)
    with pytest.raises(FormationWriteError, match="读数不可信"):
        fm.Menu(dev).ensure_set(18)
    assert g.clicks  # 走了 _bounce_ok 核对而非直接信任未读稳的 18

    # 若真在 18 号、只是刚开始读数抖动，往旁边翻再翻回来读稳后照样通过
    g2, dev2 = game
    g2.number = 18
    seq2 = iter([1, 2, 3, 4, 18])

    def flaky2(img, texts):
        m = _fake_read_menu(img, texts)
        if m is not None and g2.number == 18:
            n = next(seq2, None)
            if n is not None:
                return dict(m, number=n)
        return m

    monkeypatch.setattr(fm, "read_menu", flaky2)
    assert fm.Menu(dev2).ensure_set(18)["number"] == 18
    assert fm.ARROWS["prev"] in g2.clicks and fm.ARROWS["next"] in g2.clicks


def test_read_mode_hif_split_or_partial():
    """N133：「Hatsuboshi IDOL FESTIVAL」被 OCR 拆开读也认得出 H.I.F。"""
    assert fm.read_mode([("Hatsuboshi", (63, 45, 160, 70)), ("IDOL", (165, 45, 205, 70))]) == "hif"
    assert fm.read_mode([("IDOL FESTIV", (120, 45, 300, 70))]) == "hif"


def test_switch_dialog_retap_when_first_tap_ignored(game, monkeypatch):
    """N133（12-01 Windows）：点「プロデュース切替」第一下没生效、页面还是菜单：补点一次就出框，不报错。"""
    g, dev = game
    real = g.click
    ignored = {"n": 0}

    def flaky(x, y):
        if (x, y) == (569, 58) and ignored["n"] == 0:
            ignored["n"] += 1
            g.clicks.append((x, y))  # 点了但游戏没反应
            return
        real(x, y)

    dev.click = flaky
    assert fm.Menu(dev).ensure_mode("hif")["mode"] == "hif"
    assert g.clicks.count((569, 58)) == 2


def test_switch_dialog_never_opens_saves_frame_and_stops(game, monkeypatch):
    g, dev = game
    snaps = []
    dev.click = lambda x, y: g.clicks.append((x, y))  # 怎么点都没反应
    dev.calib = lambda img, tag: snaps.append(tag)
    with pytest.raises(FormationWriteError, match="切替框"):
        fm.Menu(dev).ensure_mode("hif")
    assert g.clicks.count((569, 58)) == fm.RETAP_MAX and snaps == ["switch-dialog-missing"]


# ---- 低等级账号（设计 2026-12-03 low-level-account-fallback 4.1 / 4.2）


def test_read_switch_dialog_on_locked_hif_frame():
    """12-03 低等级账号实机：H.I.F 横幅带锁「いずれかのアイドルの親愛度Lv27で解放」，初 / N.I.A 开放。"""
    img = _frame("switch-hif-locked")
    got = fm.read_switch_dialog(fm._texts(img, _ocr))
    assert got["hif"]["state"] == "locked" and "親愛度" in got["hif"]["hint"]
    assert got["hajime"]["state"] == "open" and got["nia"]["state"] == "open"


def test_read_switch_dialog_all_open_frame():
    """H.I.F 已开放的账号（11-17 实机帧）：三个都是 open，没有误判。"""
    got = fm.read_switch_dialog(fm._texts(_frame("switch-dialog"), _ocr))
    assert {m: v["state"] for m, v in got.items()} == {"hajime": "open", "nia": "open", "hif": "open"}


def test_read_switch_dialog_not_a_dialog_is_none():
    assert fm.read_switch_dialog([("menu", (0, 0, 1, 1))]) is None


def test_ensure_mode_locked_cancels_and_raises(game):
    """切到没解锁的模式：读出锁就点キャンセル、抛 ModeLocked（带原文），不点横幅、不点決定。"""
    from hiro.state.unlocks import FeatureLocked

    g, dev = game
    g.locked = {"hif"}
    with pytest.raises(fm.ModeLocked) as ei:
        fm.Menu(dev).ensure_mode("hif")
    assert isinstance(ei.value, FeatureLocked) and isinstance(ei.value, FormationWriteError)
    assert ei.value.feature == "modes.hif" and "親愛度Lv27" in ei.value.hint
    assert (522, 1161) not in g.clicks and fm.MODE_BANNERS["hif"] not in g.clicks
    assert g.where == "menu" and g.mode == "hajime"


def test_ensure_mode_success_records_open(game, monkeypatch):
    """档案误记 locked、实际切成功：把档案改回 open（成功路径也能纠正，不只靠读首页数值）。"""
    from hiro.state import unlocks

    rec = []
    monkeypatch.setattr(unlocks, "record", lambda f, s, h=None: rec.append((f, s, h)))
    _g, dev = game
    assert fm.Menu(dev).ensure_mode("nia")["mode"] == "nia"
    assert rec == [("modes.nia", "open", None)]


def test_ensure_mode_locked_does_not_record_open(game, monkeypatch):
    from hiro.state import unlocks

    rec = []
    monkeypatch.setattr(unlocks, "record", lambda f, s, h=None: rec.append((f, s, h)))
    g, dev = game
    g.locked = {"hif"}
    with pytest.raises(fm.ModeLocked):
        fm.Menu(dev).ensure_mode("hif")
    assert rec == []


def test_ensure_mode_open_target_still_switches_when_other_locked(game):
    g, dev = game
    g.locked = {"hif"}
    assert fm.Menu(dev).ensure_mode("nia")["mode"] == "nia"


def test_read_unlocks_opens_dialog_reads_and_cancels(game):
    g, dev = game
    g.locked = {"hif"}
    got = fm.Menu(dev).read_unlocks()
    assert got["hif"]["state"] == "locked" and got["hajime"]["state"] == "open"
    assert g.where == "menu" and (522, 1161) not in g.clicks


def test_read_unlocks_dialog_never_opens_is_all_unknown(game):
    g, dev = game
    dev.click = lambda x, y: g.clicks.append((x, y))
    got = fm.Menu(dev).read_unlocks()
    assert {v["state"] for v in got.values()} == {"unknown"}


def test_open_picker_locked_empty_set_mode_falls_back_to_current(game, monkeypatch):
    """低等级账号设计 5.1：挑的空编成在没解锁的模式里（切过去撞锁）：回写档案，不切模式，从当前编成进选择页。"""
    from hiro.state import unlocks

    rec = []
    monkeypatch.setattr(unlocks, "record", lambda f, s, h=None: rec.append((f, s)))
    g, dev = game
    g.mode, g.tab, g.number = "hajime", "memory", 10
    g.locked = {"hif"}
    monkeypatch.setattr(fm, "read_memory_icons", lambda img: [{"empty": False}] * 4)
    got = fm.open_picker(dev, "memory", ready=lambda img: img["where"] == "picker", use_set=lambda mode: ("hif", 19))
    assert (g.mode, g.number, g.where) == ("hajime", 10, "picker")
    assert got["used"] is None and got["used_mode"] is None and got["empty"] is False
    assert rec == [("modes.hif", "locked")]


def test_open_picker_closes_leftover_switch_dialog_before_falling_back(game, monkeypatch):
    """#371 CodeRabbit：切空编成时切替框开着却等不到（_open_switch 超时）：先点キャンセル关掉，再从当前编成进。"""
    g, dev = game
    g.mode, g.tab, g.number = "hajime", "memory", 10
    monkeypatch.setattr(fm, "read_memory_icons", lambda img: [{"empty": False}] * 4)

    def stuck(self, m):
        self.dev.click(*m["buttons"]["switch"])  # 框其实出来了，但没认出来
        raise FormationWriteError("点了プロデュース切替 3 次，没看到切替框")

    monkeypatch.setattr(fm.Menu, "_open_switch", stuck)
    got = fm.open_picker(dev, "memory", ready=lambda img: img["where"] == "picker", use_set=lambda mode: ("nia", 3))
    assert (g.mode, g.number, g.where) == ("hajime", 10, "picker") and got["used"] is None


@pytest.mark.parametrize("name, want", [
    ("hajime-support7", 7),  # N217（12-05 Mac）：RapidOCR 稳定把「7/20」读成「1/20」
    ("hajime-support8", 8),
    ("hajime-support13", 13),
    ("hajime-support1", 1),
    ("hif-support20", 20),
    ("hif-memory20", 20),
])  # fmt: skip
def test_set_number_from_page_dots(name, want):
    """编成号先按底部 20 个圆点里橙色那个的位置读（不靠 OCR），OCR 只在圆点读不出时兜底。"""
    img = _frame(name)
    assert fm._set_number(img, fm._texts(img, _ocr)) == want
    assert fm._dot_number(img) == want


def test_tool_device_saves_failure_frames(tmp_path, monkeypatch):
    """#479：编成补读「等不到プロデュース編成页」时 wait_menu 会 snap 最后一帧，但 tool_device 没接 calib，
    初星助手任务里一张都没存下（job 2ee9 只剩 live 的最后 8 帧）。现在存进 HIRO_CALIB_DIR/<时间>-编成菜单/，有上限。"""
    import sys
    import types

    monkeypatch.setenv("HIRO_CALIB_DIR", str(tmp_path))
    fake_ocr = types.ModuleType("hiro.vision.ocr")
    fake_ocr.screen_texts = lambda img: []
    monkeypatch.setitem(sys.modules, "hiro.vision.ocr", fake_ocr)
    d = NS(screenshot=lambda: None, tap=lambda x, y: None, swipe=lambda *a, **k: None)
    dev = fm.tool_device(d)
    img = np.zeros((1280, 720, 3), np.uint8)
    for _ in range(fm.SNAP_MAX + 5):
        dev.snap(img, "menu-wait-fail-プロデュース編成页")
    files = sorted(tmp_path.glob("*-编成菜单/*.jpg"))
    assert len(files) == fm.SNAP_MAX
    assert files[0].name == "01-menu-wait-fail-プロデュース編成页.jpg"


def test_wait_menu_failure_logs_last_frame_text(game, caplog):
    """#479：等不到编成页时日志写最后一帧 OCR 读到的字，离线分得清是画面换了还是 OCR 读空了。"""
    import logging

    g, dev = game
    g.where = "home"
    with caplog.at_level(logging.INFO), pytest.raises(FormationWriteError, match="等不到プロデュース編成页"):
        fm.Menu(dev).wait_menu(why="プロデュース編成页")
    assert "最后一帧 OCR 2 段：ホーム、コンテスト" in caplog.text


# ---------------------------------------------------------------- #471 后续：停在本战「開始確認」页时回首页
@pytest.mark.parametrize("name, want", [
    ("formation_menu/hif-memory20", {"Vo": 40, "Da": 15, "Vi": 35, "hp": 0}),
    ("formation_menu/nia-memory17-empty-dmm-20261208", {"Vo": 0, "Da": 0, "Vi": 0, "hp": 0}),
])  # fmt: skip
def test_read_param_totals_on_device_frames(name, want):
    """回忆编成页上排「ボーカル +40 / ダンス +15 / ビジュアル +35 / 体力 +0」= 四份回忆的参数合计。"""
    img = _frame(name.split("/", 1)[1])
    assert fm.read_param_totals(img, fm._texts(img, _ocr)) == want


def _totals_dev(totals, monkeypatch):
    monkeypatch.setattr(fm, "read_param_totals", lambda img, texts: dict(zip(("Vo", "Da", "Vi", "hp"), totals)))
    texts: list = []
    return Device(shoot=lambda: None, click=None, swipe=None, ocr=lambda img: [(t, 1.0, b) for t, b in texts],
                  sleep=lambda s: None)  # fmt: skip


def _content_plan(stats):
    return {"memory": {"chosen": [{"card_id": f"c{i}", "locate": "content", "stats": s} for i, s in enumerate(stats)]}}


STATS4 = [{"Vo": 15, "Da": 0, "Vi": 0, "hp": 0}, {"Vo": 0, "Da": 20, "Vi": 0, "hp": 0},
          {"Vo": 0, "Da": 0, "Vi": 15, "hp": 0}, {"Vo": 15, "Da": 15, "Vi": 15, "hp": 0}]  # fmt: skip


def test_totals_match_plan_logged(caplog, monkeypatch):
    import logging

    with caplog.at_level(logging.INFO):
        assert fm.check_memory_totals(_totals_dev([30, 35, 30, 0], monkeypatch), _content_plan(STATS4)) is True
    assert "参数合计" in caplog.text and "对上" in caplog.text


def test_totals_mismatch_warns_but_does_not_stop(caplog, monkeypatch):
    """同卡另一份（属性不一样）被放进去了：合计对不上，写一条警告，不停下（页面合计 = 四份之和还没实机核过）。"""
    import logging

    with caplog.at_level(logging.INFO):
        assert fm.check_memory_totals(_totals_dev([30, 35, 30, 5], monkeypatch), _content_plan(STATS4)) is False
    assert "对不上" in caplog.text


def test_totals_only_cards_when_plan_has_no_own_stats(caplog, monkeypatch):
    """扫描出来的方案（cell 位置）属性带着其余几格的偏移，不是每份自己的：日志写明只核了卡。"""
    import logging

    plan = {"memory": {"chosen": [{"card_id": "c", "cell": [0, i]} for i in range(4)]}}
    with caplog.at_level(logging.INFO):
        assert fm.check_memory_totals(_totals_dev([0, 0, 0, 0], monkeypatch), plan) is None
    assert "只核了卡" in caplog.text


# ---------------------------------------------------------------- 翻号前不再重复确认当前号（12-09 提速探索）


def _count_ocr(dev):
    n = {"ocr": 0}
    real = dev.ocr

    def ocr(img):
        n["ocr"] += 1
        return real(img)

    dev.ocr = ocr
    return n


def test_next_set_skips_reconfirming_the_set_just_confirmed(game, monkeypatch):
    """探索（12-09）：ensure_set 开头连读两次 OCR 确认当前号，可上一号刚刚确认过、中间没点过东西（每号多 2 次整屏 OCR + 0.5 s）。
    现在上一号确认的结果缓存下来，底部圆点（像素）还是那一号就直接用。"""
    g, dev = game
    monkeypatch.setattr(fm, "_dot_number", lambda img: img["number"] if isinstance(img, dict) else None)
    menu = fm.Menu(dev)
    menu.ensure_set(2)
    n = _count_ocr(dev)
    assert menu.ensure_set(3)["number"] == 3 and g.number == 3
    assert n["ocr"] <= 3  # 原来 5 次：开头确认 2 次 + 点后等号变 1 次 + 读稳 2 次


def test_cached_set_is_not_trusted_when_dots_disagree(game, monkeypatch):
    """缓存的号和圆点对不上（中间被翻过 / 别的原因）、或圆点读不出（被弹窗盖住）：照旧读稳再翻。"""
    g, dev = game
    dots = {"on": True}
    monkeypatch.setattr(fm, "_dot_number", lambda img: img["number"] if dots["on"] and isinstance(img, dict) else None)
    menu = fm.Menu(dev)
    menu.ensure_set(2)
    g.number = 7  # 中间被翻到了 7
    assert menu.ensure_set(3)["number"] == 3 and g.number == 3
    menu.ensure_set(4)
    dots["on"] = False
    n = _count_ocr(dev)
    assert menu.ensure_set(5)["number"] == 5 and n["ocr"] >= 5  # 圆点读不出：退回原来的确认


def test_switching_tab_drops_the_cached_set(game, monkeypatch):
    _, dev = game
    monkeypatch.setattr(fm, "_dot_number", lambda img: img["number"] if isinstance(img, dict) else None)
    menu = fm.Menu(dev)
    menu.ensure_set(2)
    menu.ensure_tab("memory")
    n = _count_ocr(dev)
    menu.ensure_set(3)
    assert n["ocr"] >= 3  # 换了页签：不用上一页签的缓存（开头读稳 2 次 + 点后认页 1 次；用缓存时只有 1 次）


def test_cached_set_needs_the_same_menu_page_not_just_the_dots():
    """复核（12-09）：914 张夹具里有 2 张非编成页（获得页 acquire-gold-bar 等）的底部圆点也读成了 15。只看圆点的话，画面被换掉后
    可能在别的页上盲点箭头。缓存时连底部页签那条带一起存，命中前比一下，不像同一页就不用缓存（照旧读稳：先认页再点）。"""
    import os
    from pathlib import Path

    import cv2

    fix = Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures"))
    menu_p, other_p = fix / "formation_menu" / "hajime-support7.jpg", fix / "pages" / "acquire-gold-bar.jpg"
    if not (menu_p.exists() and other_p.exists()):
        pytest.skip("需要实机截图 formation_menu/hajime-support7.jpg、pages/acquire-gold-bar.jpg")
    menu_img = cv2.resize(cv2.imread(str(menu_p)), (720, 1280))
    other = cv2.resize(cv2.imread(str(other_p)), (720, 1280))
    assert fm._same_menu_page(menu_img, menu_img.copy())
    assert not fm._same_menu_page(menu_img, other)


def test_arrow_step_waits_on_dots_then_reads_page_once(game, monkeypatch):
    """探索（12-09）：点箭头后要整屏 OCR 等号变（≥1 次）+ 读稳（2 次 + 0.5 s），而读号本来就优先信底部圆点（N217）。
    现在点完先看圆点（像素）：连续两帧是目标号（同一页）就只做 1 次 OCR 认页。"""
    g, dev = game
    monkeypatch.setattr(fm, "_dot_number", lambda img: img["number"] if isinstance(img, dict) else None)
    menu = fm.Menu(dev)
    menu.fast_steps = True  # 只读扫描才开
    menu.ensure_set(1)
    n = _count_ocr(dev)
    assert menu.ensure_set(4)["number"] == 4 and g.number == 4
    assert n["ocr"] <= 3  # 翻 3 步：每步 1 次（原来每步 ≥ 3 次）


def test_arrow_step_falls_back_when_dots_unreadable(game, monkeypatch):
    g, dev = game
    monkeypatch.setattr(fm, "_dot_number", lambda img: None)
    menu = fm.Menu(dev)
    assert menu.ensure_set(4)["number"] == 4 and g.number == 4  # 圆点读不出：照旧 OCR 等号变 + 读稳


def _dots_from_dict(monkeypatch):
    monkeypatch.setattr(fm, "_dot_number", lambda img: img["number"] if isinstance(img, dict) else None)


def test_dot_fast_step_is_only_for_read_only_survey(game, monkeypatch):
    """复核（12-09）：写编成也走 ensure_set，写错号会覆盖玩家的编成——只读扫描才用圆点快速翻号，写编成照旧 OCR 等号变 + 读稳。"""
    _, dev = game
    _dots_from_dict(monkeypatch)
    menu = fm.Menu(dev)  # 缺省：写编成用的
    menu.ensure_set(1)
    n = _count_ocr(dev)
    menu.ensure_set(2)
    assert n["ocr"] >= 3  # 照旧：等号变 ≥1 + 读稳 2


def test_dot_fast_step_catches_a_late_second_flip(game, monkeypatch):
    """复核（12-09）：一下点击被游戏算成两次、第二次晚一会儿才生效：到号后观察窗口太短会把 18 当到了、实际停在 19。
    现在圆点要连续 ≥ 0.5 s 是目标号、认页后再看一眼圆点：第二次翻号在这期间生效就看得出来、照旧走读稳 + 回弹核对。"""
    g, dev = game
    _dots_from_dict(monkeypatch)
    menu = fm.Menu(dev)
    menu.fast_steps = True
    menu.ensure_set(17)
    late = {"armed": False, "t": 0.0, "done": False}
    real_click, real_shoot, real_sleep = dev.click, dev.shoot, dev.sleep

    def flip_if_due():
        if late["armed"] and late["t"] >= 0.4:  # 号变后约 0.4 s 第二次翻号才生效
            g.number = min(20, g.number + 1)
            late["armed"] = False

    def click(x, y):
        real_click(x, y)
        if (x, y) == fm.ARROWS["next"] and not late["done"]:
            late.update(armed=True, t=0.0, done=True)

    def sleep(sec):
        late["t"] += sec
        real_sleep(sec)

    def shoot():
        flip_if_due()
        return real_shoot()

    dev.click, dev.shoot, dev.sleep = click, shoot, sleep
    got = menu.ensure_set(18)["number"]
    late["t"] = 9.0
    flip_if_due()  # 返回之后时间照样走：第二次翻号该生效还是会生效
    assert got == 18 and g.number == 18


def test_dot_fast_step_needs_two_frames_and_matching_page_read(game, monkeypatch):
    g, dev = game
    menu = fm.Menu(dev)
    menu.fast_steps = True
    menu.ensure_set(1)
    seq = iter([2, 1, 2] + [2] * 20)  # 先闪一下 2、又回 1：不能凭一帧就认
    monkeypatch.setattr(fm, "_dot_number", lambda img: next(seq) if isinstance(img, dict) else None)
    assert menu.ensure_set(2)["number"] == 2 and g.number == 2
    # 圆点到号、但认页读到的号不是（read_menu 给别的号）：回退，不多点箭头
    menu2 = fm.Menu(dev)
    menu2.fast_steps = True
    menu2.ensure_set(2)
    monkeypatch.setattr(fm, "_dot_number", lambda img: 3 if isinstance(img, dict) else None)
    real = fm.read_menu
    reads = {"n": 0}

    def flaky(img, texts):
        m = real(img, texts)
        reads["n"] += 1
        return {**m, "number": 9} if m and reads["n"] == 1 else m

    monkeypatch.setattr(fm, "read_menu", flaky)
    clicks = len(g.clicks)
    assert menu2._dots_reached(3, None) is None and len(g.clicks) == clicks


def test_dot_fast_step_rejects_other_page_with_matching_dots(monkeypatch):
    """非编成页（获得页 acquire-gold-bar）底部圆点也读成 15：同页带对不上，不认（认页那一步就算读出 15 也不认）。"""
    import os
    from pathlib import Path

    import cv2

    fix = Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures"))
    a, b = fix / "formation_menu" / "hajime-support7.jpg", fix / "pages" / "acquire-gold-bar.jpg"
    if not (a.exists() and b.exists()):
        pytest.skip("需要实机截图")
    menu_img, other = (cv2.resize(cv2.imread(str(p)), (720, 1280)) for p in (a, b))
    assert fm._dot_number(other) == 15

    class Dev:
        ocr = staticmethod(lambda img: [])

        def shoot(self):
            return other

        def sleep(self, s):
            pass

    monkeypatch.setattr(fm, "read_menu", lambda img, texts: {"number": 15, "mode": "hajime", "tab": "support"})
    menu = fm.Menu(Dev())
    assert menu._dots_reached(15, menu_img) is None
    assert menu._dots_reached(15, other.copy()) is not None  # 同一页（带一样）才认：确认上面是同页检查挡下的
