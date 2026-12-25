"""图库里没有图的新卡（11-28 【標】有村麻央）：一览里点开读名字找、第 1 步按右上文字核对；GuardedDevice 转发打字。"""

from hiro.produce import idol_select

import numpy as np
import pytest

pytestmark = pytest.mark.synthetic

NAMES = ("標", "有村麻央")


def _header(title, chara):
    return [(title, (150, 30, 320, 55)), (chara, (150, 60, 300, 90)), ("アノマリー", (600, 80, 690, 100))]


@pytest.fixture
def no_image(monkeypatch):
    monkeypatch.setattr(idol_select, "has_image", lambda skin: False)
    monkeypatch.setattr(idol_select, "card_names", lambda skin: NAMES)
    monkeypatch.setattr(idol_select.idols, "query", lambda crop, threshold=None: None)


def test_locate_taps_unknown_cards_and_reads_name(monkeypatch, no_image):
    taps, state = [], {"n": 0}

    def tap(x, y):
        taps.append((x, y))
        state["n"] += 1

    def ocr():
        return _header("標", "有村 麻央") if state["n"] == 3 else _header("ガラクタロード", "倉本 千奈")

    seq = iter(range(1000))

    def descriptor(crop):  # 每格描述子都不同（点过的格靠描述子跳过）
        v = np.full(16, 1e-3, np.float32)
        v[next(seq) % 16] = 100.0
        return v

    monkeypatch.setattr(idol_select.idols, "descriptor", descriptor)
    img = np.zeros((1280, 720, 3), np.uint8)
    hit = idol_select.locate("i_card-amao-3-018", shoot=lambda: img, swipe=lambda *a: None,
                             sleep=lambda s: None, tap=tap, ocr=ocr)  # fmt: skip
    assert hit is not None and tuple(hit.center) == taps[2]


def test_locate_without_tap_gives_up_for_card_without_image(no_image):
    img = np.zeros((1280, 720, 3), np.uint8)
    assert (
        idol_select.locate("i_card-amao-3-018", shoot=lambda: img, swipe=lambda *a: None, sleep=lambda s: None) is None
    )


def test_known_cards_are_not_tapped(monkeypatch, no_image):
    monkeypatch.setattr(idol_select.idols, "query", lambda crop, threshold=None: ("i_card-skin-shro-3-007_1.png", 3.0))
    taps = []
    img = np.zeros((1280, 720, 3), np.uint8)
    hit = idol_select.tap_and_read(img, NAMES, tap=lambda x, y: taps.append((x, y)), ocr=list,
                                   sleep=lambda s: None, tried=[])  # fmt: skip
    assert hit is None and taps == []


def test_selected_by_name(monkeypatch):
    monkeypatch.setattr(idol_select, "card_names", lambda skin: NAMES)
    texts = [("1.アイドル選択", (21, 35, 160, 59)), ("[標]", (600, 64, 693, 92)), ("有村 麻央", (442, 100, 695, 152))]
    assert idol_select.selected_by_name(texts, "i_card-amao-3-018")
    other = [("[Campus mode!!]", (497, 64, 693, 92)), ("藤田ことね", (442, 100, 695, 152))]
    assert not idol_select.selected_by_name(other, "i_card-amao-3-018")


def test_guarded_device_forwards_typing():
    from hiro.runtime.guard import GuardedDevice

    class Dev:
        name = "dmm"
        typed: list = []  # noqa: RUF012  测试用的假设备

        def type_text(self, s):
            self.typed.append(s)

        def backspace(self, n=1):
            pass

    from hiro.runtime.frame import Frame, Screen

    class _ScrDev:
        def screenshot(self):
            return np.zeros((1280, 720, 3), dtype=np.uint8)

    dev = Dev()
    scr = Screen(_ScrDev(), lambda: 0.0)
    scr.frame = Frame(np.zeros((1280, 720, 3), dtype=np.uint8), 0.0)
    g = GuardedDevice(dev, screen=scr)
    g.type_text("Mao Hajime Vo")
    assert dev.typed == ["Mao Hajime Vo"] and callable(g.backspace) and scr.frame is None

    class Bare:
        name = "x"

    assert getattr(GuardedDevice(Bare(), screen=scr), "type_text", None) is None  # 设备不会打字：照旧跳过改名


def test_locate_falls_back_to_names_when_image_never_matches(monkeypatch):
    """N134（12-01 Windows）：图库有这张卡的图，但一览里的卡面对不上，按图从头翻到底都找不到——再点开读名字找。"""
    monkeypatch.setattr(idol_select, "has_image", lambda skin: True)
    monkeypatch.setattr(idol_select, "card_names", lambda skin: NAMES)
    monkeypatch.setattr(idol_select.idols, "query", lambda crop, threshold=None: None)
    monkeypatch.setattr(idol_select.idols, "query_margin", lambda crop: None)
    seq = iter(range(1000))

    def descriptor(crop):
        v = np.full(16, 1e-3, np.float32)
        v[next(seq) % 16] = 100.0
        return v

    monkeypatch.setattr(idol_select.idols, "descriptor", descriptor)
    taps, state = [], {"n": 0}

    def tap(x, y):
        taps.append((x, y))
        state["n"] += 1

    def ocr():
        return _header("標", "有村 麻央") if state["n"] == 2 else _header("ガラクタロード", "倉本 千奈")

    img = np.zeros((1280, 720, 3), np.uint8)
    hit = idol_select.locate("i_card-amao-3-018", shoot=lambda: img, swipe=lambda *a: None,
                             sleep=lambda s: None, tap=tap, ocr=ocr)  # fmt: skip
    assert hit is not None and tuple(hit.center) == taps[1]


def test_locate_by_name_skips_image_match(monkeypatch):
    """N141（12-01 Windows）：按图选错过一次后 by_name=True，不再信图库的匹配（佑芽被当成清夏），直接读名字。"""
    monkeypatch.setattr(idol_select, "has_image", lambda skin: True)
    monkeypatch.setattr(idol_select, "card_names", lambda skin: NAMES)
    monkeypatch.setattr(idol_select, "find_on_page", lambda img, skin: pytest.fail("by_name 时不按图找"))
    monkeypatch.setattr(idol_select.idols, "query", lambda crop, threshold=None: None)
    monkeypatch.setattr(idol_select.idols, "descriptor", lambda crop: np.random.default_rng(len(crop)).random(16))
    img = np.zeros((1280, 720, 3), np.uint8)
    hit = idol_select.locate("i_card-amao-3-018", shoot=lambda: img, swipe=lambda *a: None, sleep=lambda s: None,
                             tap=lambda x, y: None, ocr=lambda: _header("標", "有村 麻央"), by_name=True)  # fmt: skip
    assert hit is not None


def test_opening_idol_selected_falls_back_to_names_when_art_does_not_match(monkeypatch):
    """N134：图库有图，但这张卡在游戏里的卡面和图库对不上——按名字点选上之后，第 1 步核对也要认得出（读右上卡名 / 角色名），
    不然会一直判「选中的不是」，选满 IDOL_TRIES 次还是停。图库认成别的卡、名字也对不上时仍判没选上。"""
    from types import SimpleNamespace

    from hiro.runtime import opening

    monkeypatch.setattr(idol_select, "has_image", lambda skin: True)
    monkeypatch.setattr(idol_select, "card_names", lambda skin: NAMES)
    monkeypatch.setattr(idol_select.idols, "query", lambda crop, threshold=None: None)

    def frame(title, chara):
        texts = [SimpleNamespace(text=t, rect=r) for t, r in
                 [("1.アイドル選択", (21, 35, 160, 59)), (title, (600, 64, 693, 92)), (chara, (442, 100, 695, 152))]]  # fmt: skip
        return SimpleNamespace(img=np.zeros((1280, 720, 3), np.uint8), texts=texts)

    assert opening.idol_selected(frame("[標]", "有村 麻央"), "i_card-amao-3-018")
    assert not opening.idol_selected(frame("[Campus mode!!]", "藤田ことね"), "i_card-amao-3-018")
    assert not opening.idol_selected(SimpleNamespace(img=np.zeros((1280, 720, 3), np.uint8)), "i_card-amao-3-018")


def test_locate_by_name_taps_target_even_if_gallery_recognises_it(monkeypatch):
    """by_name 时目标卡本身有图：图库「认得出」的是目标就照样点开读名字，不能当成「认得出、不是目标」跳过（#284 review）。"""
    monkeypatch.setattr(idol_select, "has_image", lambda skin: True)
    monkeypatch.setattr(idol_select, "card_names", lambda skin: NAMES)
    monkeypatch.setattr(idol_select.idols, "query", lambda crop, threshold=None: ("i_card-skin-amao-3-018_1.png", 3.0))
    monkeypatch.setattr(idol_select.idols, "descriptor", lambda crop: np.random.default_rng(len(crop)).random(16))
    taps = []
    img = np.zeros((1280, 720, 3), np.uint8)
    hit = idol_select.locate("i_card-amao-3-018", shoot=lambda: img, swipe=lambda *a: None, sleep=lambda s: None,
                             tap=lambda x, y: taps.append((x, y)), ocr=lambda: _header("標", "有村 麻央"),
                             by_name=True)  # fmt: skip
    assert hit is not None and taps


def test_selected_by_name_with_skin_label(monkeypatch):
    """N134（12-01 Mac）：换了皮肤的卡在第 1 步右上写「[Fluorite] '25アニメイト」，卡名后跟皮肤名；只比括号里的。"""
    from hiro.produce.idol_scan import _title_key
    from hiro.vision.textnorm import fold

    monkeypatch.setattr(idol_select, "card_names", lambda skin: (_title_key("Fluorite"), fold("有村麻央")))
    texts = [("1.アイドル選択", (21, 35, 160, 59)), ("[Fluorite] '25アニメイト", (452, 96, 693, 124)),
             ("有村 麻央", (488, 132, 695, 184))]  # fmt: skip
    assert idol_select.selected_by_name(texts, "i_card-amao-3-000")
    assert not idol_select.selected_by_name([("[Fluoritex] '25アニメイト", (452, 96, 693, 124)), ("有村 麻央", (488, 132, 695, 184))],
                                            "i_card-amao-3-000")  # fmt: skip


def test_selected_by_name_real_step1_with_skin(monkeypatch):
    """实机第 1 步（Mac 12-01，【Fluorite】有村麻央换了 '25アニメイト 皮肤）：右上读出来按名字认得出。"""
    from pathlib import Path

    from hiro.produce.idol_scan import _title_key
    from hiro.vision.ocr import screen_texts
    from hiro.vision.textnorm import fold

    import cv2

    p = Path(__file__).with_name("fixtures") / "opening" / "step1-skin-label-amao-mac-20261201.png"
    if not p.exists():
        pytest.skip(f"没有 {p.name}")
    monkeypatch.setattr(idol_select, "card_names", lambda skin: (_title_key("Fluorite"), fold("有村麻央")))
    texts = [(t.text, tuple(int(v) for v in t.rect)) for t in screen_texts(cv2.imread(str(p)))]
    assert idol_select.selected_by_name(texts, "i_card-amao-3-000")
