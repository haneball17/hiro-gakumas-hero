"""编成名和编成登记（用户 11-28）：起名规则、改名流程（假游戏）、登记、读编成位记名字、plan slots。"""

import dataclasses

from hiro.brain import formation_names as fn
from hiro.produce import formation_menu as fm
from hiro.produce.formation_writer import Device

import pytest

pytestmark = pytest.mark.synthetic


def test_auto_name_and_check():
    assert fn.auto_name("i_card-shro-3-007", "hif", "Da") == "Hiro HIF Da"
    assert fn.auto_name("i_card-skin-fktn-3-001", "hajime", "Vo") == "Koto Hajime Vo"  # 超过 14 个字：偶像名截短
    assert len(fn.auto_name("i_card-atbm-3-000", "nia", "Vi")) <= fn.MAX_LEN
    assert fn.auto_name("i_card-zzzz-3-000", "hif") == "Zzzz HIF"  # 不认识的偶像：用代码
    assert fn.check_name("Hiro HIF Da") is None
    assert "最多 14" in fn.check_name("A" * 15)
    assert "中文" in fn.check_name("広 HIF")
    assert fn.same_name("hiro hif da", "Hiro HIF Da") and fn.same_name("HlRO HIF Da", "Hiro HIF Da")
    assert not fn.same_name("メモリー編成 9", "Hiro HIF Da")


class Game:
    """编成页 + 改名框。"""

    def __init__(self, name="メモリー編成 9"):
        self.where, self.name, self.buf, self.selected, self.typed = "menu", name, "", False, []

    def shoot(self):
        return {"where": self.where, "name": self.name, "buf": self.buf}

    def click(self, x, y):
        if self.where == "menu" and (x, y) == fm.NAME_PENCIL:
            self.where, self.buf, self.selected = "dialog", self.name, False
        elif self.where == "dialog" and abs(x - 360) < 5 and abs(y - 972) < 5:
            self.selected = True  # 点输入框：原名全选
        elif self.where == "dialog" and (x, y) == (238, 1159):
            self.where = "menu"
        elif self.where == "dialog" and (x, y) == (500, 1159):
            self.where, self.name = "menu", self.buf
        else:
            raise AssertionError(f"点了不该点的地方 {(x, y)}（{self.where}）")

    def type_text(self, text):
        assert self.selected, "没点输入框就打字"
        self.buf += text
        self.typed.append(text)

    def backspace(self, n):
        self.buf = self.buf[:-n] if n < len(self.buf) else ""


def _ocr(img):
    if img["where"] == "menu":
        return [(img["name"], 1.0, (230, 110, 440, 140)), ("9/20", 1.0, (60, 950, 140, 975))]
    return [("メモリー編成名変更", 1.0, (40, 800, 340, 840)), *([(img["buf"], 1.0, (190, 958, 400, 986))] if img["buf"] else []),
            (f"{len(img['buf'])}/14", 1.0, (480, 1008, 545, 1030)), ("キャンセル", 1.0, (170, 1145, 306, 1173)),
            ("決定", 1.0, (470, 1145, 530, 1173))]  # fmt: skip


@pytest.fixture
def game(monkeypatch):
    monkeypatch.setattr(fm, "read_menu", lambda img, texts: {"number": 9} if img["where"] == "menu" else None)
    g = Game()
    dev = Device(shoot=g.shoot, click=g.click, swipe=lambda *a: None, ocr=_ocr, sleep=lambda s: None,
                 type_text=g.type_text, backspace=g.backspace)  # fmt: skip
    return g, dev


def test_rename_types_and_saves(game):
    g, dev = game
    assert fm.rename(dev, "Hiro HIF Da") == "renamed"
    assert g.name == "Hiro HIF Da" and g.where == "menu"
    assert fm.rename(dev, "Hiro HIF Da") == "same"  # 已经是这个名字：不点铅笔


def test_rename_cancels_when_text_reads_wrong(game):
    g, dev = game
    g.type_text = lambda text: g.buf.__add__("")  # noqa: B023  游戏没收到字
    dev.type_text = lambda text: None
    why = fm.rename(dev, "Hiro HIF Da")
    assert "没保存" in why and g.name == "メモリー編成 9" and g.where == "menu"  # 点了キャンセル


def test_rename_ignores_pencil_icon_in_field(game):
    """11-29 DMM：输入框右端的铅笔图标被 OCR 读成「CI」，打进去的「Mao HIF Vo」读成「MaoHIFVo CI」，判成打错没保存。"""
    g, dev = game
    plain = dev.ocr

    def ocr(img):
        out = plain(img)
        return out + [("CI", 0.6, (505, 958, 535, 986))] if img["where"] == "dialog" else out

    dev = dataclasses.replace(dev, ocr=ocr)
    assert fm.rename(dev, "Mao HIF Vo") == "renamed"
    assert g.name == "Mao HIF Vo"


def test_rename_refuses_bad_names_and_untypable_device(game):
    g, dev = game
    assert "中文" in fm.rename(dev, "広")
    dev.type_text = None
    assert "不能打字" in fm.rename(dev, "Hiro")
    assert g.where == "menu" and g.name == "メモリー編成 9"


def test_header_name():
    texts = [("Hiro", (230, 110, 300, 140)), ("HIF Da", (310, 110, 400, 140)), ("+52", (280, 200, 320, 230))]
    assert fm.header_name(texts) == "Hiro HIF Da"
    assert fm.header_name([("+0", (300, 120, 330, 140))]) is None


def test_registry_written_seen_and_state(tmp_path):
    plan = {"idol": {"idol_card_id": "i_card-shro-3-007", "name": "Campus mode!!"}, "main_attr": "Da",
            "support": {"set": 18, "main_attr": "Da", "own": [{"support_card_id": f"s_card-{i}"} for i in range(5)]},
            "memory": {"set": 4, "cards": ["p_card-a", "p_card-b"]}}  # fmt: skip
    fn.record_written(tmp_path, "hif", "support", 18, plan, name="Hiro HIF Da", game_name="Hiro HIF Da")
    fn.record_written(tmp_path, "hif", "memory", 4, plan, name=None, game_name=None)
    s = fn.slots(tmp_path, "hif")
    (sup,), (mem,) = s["support"], s["memory"]
    assert sup["set"] == 18 and sup["state"] == "program" and sup["cards"][0] == "s_card-0" and sup["main_attr"] == "Da"
    assert mem["cards"] == ["p_card-a", "p_card-b"] and mem["name"] is None
    import time

    time.sleep(1.1)  # seen_at 要晚于 written_at（按秒记）
    fn.record_seen(tmp_path, "hif", [
        {"kind": "support", "set": 18, "filled": 5, "name": "Mine"},  # 游戏里被改名了
        {"kind": "support", "set": 3, "filled": 4, "name": "サポートカード編成3"},  # 玩家自己的
        {"kind": "support", "set": 4, "filled": 0, "name": "サポートカード編成4"},
        {"kind": "memory", "set": 5, "filled": None, "name": None},  # 读不到：不记
    ])  # fmt: skip
    st = {r["set"]: r["state"] for r in fn.slots(tmp_path, "hif")["support"]}
    assert st == {3: "user", 4: "empty", 18: "renamed"}
    assert [r["set"] for r in fn.slots(tmp_path, "hif")["memory"]] == [4]


def test_survey_records_names(monkeypatch, tmp_path):
    from hiro.produce import formation_survey as fs

    class Menu:
        def __init__(self, dev):
            self.last_texts, self.n = [], 0

        def open(self):
            pass

        def ensure_mode(self, mode):
            pass

        def ensure_tab(self, kind):
            pass

        def ensure_set(self, n):
            self.last_texts = [(f"Set {n}", (230, 110, 400, 140))]

    monkeypatch.setattr(fm, "Menu", Menu)
    out = fs.survey(Device(shoot=lambda: None, click=None, swipe=None), "hif", kinds=("memory",), read_icons=lambda img: [{"empty": True}] * 4, sets=range(1, 3),
                    read_formation=None)  # fmt: skip
    assert [(r["set"], r["name"], r["filled"]) for r in out["sets"]] == [(1, "Set 1", 0), (2, "Set 2", 0)]


def test_dmm_type_text_and_backspace():
    from hiro.devices import dmm_win32 as dw

    sent = []

    class Api:
        def find(self, title):
            return 7

        def is_window(self, h):
            return True

        def post(self, h, msg, wp, lp):
            sent.append((msg, wp))

    d = dw.DmmWin32Device(api=Api(), sleep=lambda s: None)
    d.type_text("Hi 1")
    d.backspace(2)
    assert sent[:4] == [(dw.WM_CHAR, ord(c)) for c in "Hi 1"]
    assert sent[4:] == [(dw.WM_KEYDOWN, dw.VK_BACK), (dw.WM_KEYUP, dw.VK_BACK)] * 2
    with pytest.raises(ValueError):
        d.type_text("広")


def test_adb_type_text():
    from hiro.devices.adb import AdbDevice

    cmds = []
    d = AdbDevice.__new__(AdbDevice)
    d._cmd = lambda *a, **k: cmds.append(a) or b""
    d.type_text("Hiro HIF Da")
    d.backspace(3)
    assert cmds == [("shell", "input text Hiro%sHIF%sDa"), ("shell", "input keyevent 67 67 67")]
    with pytest.raises(ValueError):
        d.type_text("a;rm")


def test_overwritable_keeps_player_names():
    """11-28 review：写编成时原来总改名，会冲掉玩家自己起的名字。缺省名 / 程序起的名字才改。"""
    from hiro.brain.formation_names import overwritable

    for ok in ("メモリー編成 18", "サポートカード編成18", "Mao Hajime Vo", "Hiro HIF Da", "HiroHIFDa", "TsubaHajimeVi"):
        assert overwritable(ok), ok
    # 没读到（纯数字名会被滤掉读成 None）也不改（CodeRabbit #213）；去掉空格后不是偶像名 + 模式的不算程序名
    for keep in ("好印象", "My Best", "Mao main", "Saki-Vo", "", None, "MyHIF", "My HIF", "Team HIF Da", "123"):
        assert not overwritable(keep), keep
    assert overwritable("Campus", ours=("Campus",)) and not overwritable("Campus")  # 登记里记着是程序起的


def test_program_names_from_registry(tmp_path):
    """先命名、再换偶像写同一个号：登记里记着这个号是程序起的名字，认得出（CodeRabbit #213）。"""
    from hiro.brain import formation_names as fn

    plan = {"idol": {"idol_card_id": "i_card-shro-3-007"}, "memory": {"cards": ["a"]}}
    fn.record_written(tmp_path, "hif", "memory", 4, plan, name="Hiro HIF Da", game_name="HiroHIFDa")
    ours = fn.program_names(tmp_path, "hif", "memory", 4)
    assert fn.overwritable("HiroHIFDa", ours) and fn.program_names(tmp_path, "hif", "memory", 5) == ()


def test_refused_rename_does_not_mark_player_name_as_ours(tmp_path):
    """改名被拒（玩家起的名字）时 name=None、读回来的是玩家名：不能当成程序起的，下次照样不覆盖（CodeRabbit #213）。"""
    from hiro.brain import formation_names as fn

    plan = {"idol": {"idol_card_id": "i_card-shro-3-007"}, "memory": {"cards": ["a"]}}
    fn.record_written(tmp_path, "hif", "memory", 4, plan, name=None, game_name="My Best")
    assert fn.program_names(tmp_path, "hif", "memory", 4) == ()
    fn.record_written(tmp_path, "hif", "memory", 5, plan, name="Hiro HIF Da", game_name="Other")
    assert fn.program_names(tmp_path, "hif", "memory", 5) == ("Hiro HIF Da",)


def test_rename_ignores_pencil_merged_into_text_box(game):
    """OCR 把名字和铅笔图标合成一个框（「MaoHIFVo CI」）：字数对（10/14）、读到的以名字开头只多两个字，算打对了。"""
    g, dev = game
    assert g.name != "Mao HIF Vo"
    plain = dev.ocr

    def ocr(img):
        if img["where"] != "dialog" or not img["buf"]:
            return plain(img)
        return [(t + " CI", c, b) if t == img["buf"] else (t, c, b) for t, c, b in plain(img)]

    assert fm.rename(dataclasses.replace(dev, ocr=ocr), "Mao HIF Vo") == "renamed"
    assert g.name == "Mao HIF Vo"
    assert fn.typed_matches("MaoHIFVo CI", "Mao HIF Vo") and not fn.typed_matches("MaoHIF", "Mao HIF Vo")
    assert not fn.typed_matches("Mao HIF Vo XYZW", "Mao HIF Vo")
