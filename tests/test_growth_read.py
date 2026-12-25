"""选行动页成长率读不准（12-10 job 20261210-210257-cea8 千奈选拔）：Vo 实际 20.0%，6 次里 4 次读成 0%、2 次没读到；
没读到的那次只把 Da / Vi 写进 growth_permil，拼 LLM 局面时 growth_permil["Vo"] KeyError，选行动重读 3 次停机。

1. 解析：OCR 乱码「20.0.0%入」原来用 re.search 抠出「0.0」→ 0%；现在格式对不上就是读不出（None），不猜。
2. 观测：三项没读全不写 growth_permil（沿用上一次），不再写只有两项的字典。
3. 局面：成长率缺项写「未读到」，不崩。"""

from hiro.brain.deciders import ProduceDeciders
from hiro.brain.state import CAMPUS_HIRO
from hiro.contracts import GameState
from hiro.vision import action, parse
from hiro.vision.observe import produce_observation

import cv2
import numpy as np
import pytest


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("20.0%", 20.0),
        ("51.0 %", 51.0),
        ("2O.0%", 20.0),  # O 当 0
        ("37,1%", 37.1),  # 逗号当小数点
        ("≈37.1%", 37.1),  # 前面的图标残渣不算数字
        ("〜44:4%", 44.4),  # DMM + RapidOCR 把小数点读成冒号（pages._growth_pct 记过）
        ("20.0.0%入", None),  # 12-10 停机那一局的读数：原来读成 0%
        ("20..0%入", None),
        ("%20.0", None),
        ("20.%0个", None),
        ("200%", None),  # 没有小数点：不知道是 20.0 还是 200
        ("", None),
    ],
)
def test_pct_is_strict(text, want):
    assert parse.pct(text) == want


@pytest.mark.parametrize(
    ("text", "want"),
    [("400", 400), ("P 400", 400), ("4O0", 400), ("12 3", 123), ("", None), ("12a3", None), ("123456", None)],
)
def test_integer_is_strict(text, want):
    assert parse.integer(text, digits=(1, 5)) == want


@pytest.mark.parametrize(
    ("text", "want"),
    [("/3000", 3000), ("13000", 3000), ("I3000", 3000), ("3000", 3000), ("30000", None), ("/300", None), ("", None)],
)
def test_cap_is_strict(text, want):
    assert parse.cap(text) == want


def test_garbled_growth_is_not_read_as_zero(monkeypatch):
    texts = iter(["20.0.0%入", "51.0%", "37.1%"])  # 按 Vo / Da / Vi 的顺序读
    monkeypatch.setattr(action, "ocr", lambda crop, **kw: [(next(texts), 0.9)])
    assert action.read_growth(np.zeros((1280, 720, 3), np.uint8)) == {"vo": None, "da": 51.0, "vi": 37.1}


def test_partial_growth_is_not_observed():
    obs = produce_observation({"growth_pct": {"vo": None, "da": 51.0, "vi": 37.1}})
    assert obs.get("growth_permil") is None
    obs = produce_observation({"growth_pct": {"vo": 20.0, "da": 51.0, "vi": 37.1}})
    assert obs["growth_permil"] == {"Vo": 1200, "Da": 1510, "Vi": 1371}


@pytest.mark.master
def test_situation_without_growth_does_not_crash():
    from hiro.state.context import situation

    produce = {"idol_card_id": "i_card-shro-3-007", "mode": "produce-007", "step": 4, "stamina": 30, "max_stamina": 33,
               "produce_point": 100, "params": {"Vo": 195, "Da": 899, "Vi": 391}, "growth_permil": {"Da": 1510, "Vi": 1371},
               "star": 10}  # fmt: skip
    st = GameState.from_dict(
        {"mode": "produce", "page": {"name": "ACTION_SELECT", "area": "produce"}, "produce": produce}
    )
    pd = ProduceDeciders(CAMPUS_HIRO, None)
    ps = pd.produce_state(st)
    attrs = situation(ps)["属性"]
    assert "未读到" in attrs["Vo"] and "195" in attrs["Vo"]
    assert attrs["Da"].startswith("899（成长率 151.0%")


@pytest.mark.master
def test_action_select_without_growth_keeps_full_state():
    """成长率一次都还没读全（开局 / 续跑头几帧）：不能让 produce_state() 变 None、整步走「状态不全」兜底（12-10 审查）。"""
    produce = {"idol_card_id": "i_card-shro-3-007", "mode": "produce-007", "step": 4, "stamina": 30, "max_stamina": 33,
               "produce_point": 100, "params": {"Vo": 200, "Da": 300, "Vi": 150}, "star": 10}  # fmt: skip
    options = [{"option": "training", "attr": a, "hp_cost": 6} for a in ("Vo", "Da", "Vi")] + [{"option": "rest"}]
    st = GameState.from_dict(
        {
            "mode": "produce",
            "page": {"name": "ACTION_SELECT", "area": "produce"},
            "produce": produce,
            "page_fields": {"options": options},
        }
    )
    pd = ProduceDeciders(CAMPUS_HIRO, None)
    ps = pd.produce_state(st)
    assert ps is not None and ps.growth_permil == {}
    assert "growth_permil" in pd.unknown_fields(st, ps)  # 补的是占位，仍当没观测到
    d = pd.decide("ACTION_SELECT", st)
    assert "状态不全" not in " ".join([d.reason or "", *d.warnings]), (d.source, d.reason)


@pytest.mark.master
def test_main_attr_unknown_without_growth():
    """没配主属性、支援卡没认出、成长率没读全：三项按 1000 同分会默认选 Vo，现在说不知道（「只上主属性」规则不触发）。"""
    from hiro.state.context import main_attr_basis, situation

    produce = {"idol_card_id": "i_card-shro-3-007", "mode": "produce-007", "step": 4, "stamina": 30, "max_stamina": 33,
               "produce_point": 100, "params": {"Vo": 200, "Da": 300, "Vi": 150}, "growth_permil": {"Da": 1510, "Vi": 1371},
               "star": 10}  # fmt: skip
    st = GameState.from_dict(
        {"mode": "produce", "page": {"name": "ACTION_SELECT", "area": "produce"}, "produce": produce}
    )
    ps = ProduceDeciders(None, None).produce_state(st)
    ps.main_attr, ps.supports = None, []
    assert main_attr_basis(ps)[0] is None
    assert situation(ps)["主属性"].startswith("未知（")
    ps.growth_permil = {"Vo": 1200, "Da": 1510, "Vi": 1371}
    assert main_attr_basis(ps)[0] == "Da"


def test_main_attr_support_tie_without_growth_is_unknown(monkeypatch):
    """支援卡张数并列（Vo 2 / Da 2）、成长率缺 Vo：不按 1000 占位分出 Vo，主属性未知；有明确多数时照用多数（12-13 审查）。"""
    from hiro.state import context
    from hiro.state.produce import ProduceState

    ps = ProduceState.__new__(ProduceState)
    ps.main_attr, ps.growth_permil = None, {"Da": 1510, "Vi": 1371}
    monkeypatch.setattr(context, "support_counts", lambda state: {"Vo": 2, "Da": 2, "Vi": 1})
    assert context.main_attr_basis(ps)[0] is None
    ps.growth_permil = {"Vo": 1200, "Da": 1510, "Vi": 1371}
    assert context.main_attr_basis(ps)[0] == "Da"  # 读全了：并列按成长率
    ps.growth_permil = {"Da": 1510}
    monkeypatch.setattr(context, "support_counts", lambda state: {"Vo": 3, "Da": 2, "Vi": 0})
    assert context.main_attr_basis(ps)[0] == "Vo"  # 明确多数不看成长率


def _pill(text: str, w: int = 86, h: int = 30):
    """合成的成长率药丸：灰底上的半透明深色圆角条、左边粉色箭头、游戏字体白字（字高约 14 像素，和 720 宽画面一致）。"""
    from hiro.vision import assets

    from PIL import Image, ImageDraw, ImageFont

    font = ImageFont.truetype(str(assets.font_path()), 20)
    im = Image.new("RGB", (w, h), (150, 160, 170))
    dr = ImageDraw.Draw(im)
    dr.rounded_rectangle((2, 3, w - 3, h - 4), radius=11, fill=(70, 70, 80))
    dr.polygon([(8, 18), (14, 11), (20, 18)], fill=(220, 80, 150))
    dr.text((24, 5), text, font=font, fill=(250, 250, 250))
    return cv2.cvtColor(np.array(im), cv2.COLOR_RGB2BGR)


@pytest.mark.user_assets("font")
@pytest.mark.parametrize(
    ("text", "width", "want"),
    [
        ("20.0%", 86, 20.0),
        ("51.0%", 86, 51.0),
        ("37.1%", 86, 37.1),
        ("100.0%", 110, 100.0),
        ("100.0%", 86, None),  # 超出框、字被切：不猜，交给 OCR
        ("20.0", 86, None),  # 没有「%」
        ("2O.0%", 86, None),  # 认不出的字
    ],
)
def test_pill_glyphs(text, width, want):
    from hiro.vision.digits import read_pill_pct

    img = _pill(text, w=width)
    assert read_pill_pct(img, (0, 0, img.shape[1], img.shape[0])) == want


@pytest.mark.user_assets("font")
def test_growth_prefers_glyphs(monkeypatch):
    """字体比对认得出就不问 OCR；认不出的那项才走 OCR + 严格解析。"""
    img = np.full((1280, 720, 3), (150, 160, 170), np.uint8)
    for a, text in (("vo", "20.0%"), ("da", "51.0%")):
        x1, y1, x2, y2 = action.GROWTH_BOXES[a]
        img[y1:y2, x1:x2] = _pill(text, w=x2 - x1, h=y2 - y1)
    asked = []

    def fake_ocr(crop, **_kw):
        asked.append(crop.shape)
        return [("37.1%", 0.9)]

    monkeypatch.setattr(action, "ocr", fake_ocr)
    assert action.read_growth(img) == {"vo": 20.0, "da": 51.0, "vi": 37.1}
    assert len(asked) == 1  # 只有 Vi（框里没画药丸）问了 OCR


@pytest.mark.master
def test_unknown_main_attr_does_not_pick_unrecognized_lesson():
    """主属性未知（None）时，属性没认出的课程（attr None）不能因为 None == None 被当成「主属性课程」直接定（12-10 复审）。"""
    produce = {"idol_card_id": "i_card-shro-3-007", "mode": "produce-007", "step": 4, "stamina": 30, "max_stamina": 33,
               "produce_point": 100, "params": {"Vo": 200, "Da": 300, "Vi": 150}, "star": 10}  # fmt: skip
    options = [{"option": "training", "attr": None, "hp_cost": 6}, {"option": "training", "attr": "Da", "hp_cost": 6}]
    st = GameState.from_dict(
        {
            "mode": "produce",
            "page": {"name": "ACTION_SELECT", "area": "produce"},
            "produce": produce,
            "page_fields": {"options": [*options, {"option": "rest"}]},
        }
    )
    d = ProduceDeciders(None, None).decide("ACTION_SELECT", st)
    text = " ".join([d.reason or "", *d.warnings])
    assert "只上主属性" not in text and "主属性 None" not in text, (d.source, d.reason)


@pytest.mark.user_assets("font")
def test_pill_cut_digit_is_not_dropped():
    """框没对准、数字被框边切到：返回 None 交给 OCR，不能少一位拼出格式对的错数（12-10 复审：00079 Da 框下移 6 像素，
    「51.0%」的「0」上沿贴框顶被当背景丢掉 → 5.1；左边切掉首位 → 1.0）。"""
    from hiro.vision.digits import read_pill_pct

    pill = _pill("51.0%")
    img = np.full((80, 140, 3), (150, 160, 170), np.uint8)
    img[25:55, 20:106] = pill
    assert read_pill_pct(img, (20, 25, 106, 55)) == 51.0  # 对准时读得出
    assert read_pill_pct(img, (20 + 31, 25, 106, 55)) is None  # 左边切掉「5」的一半
    assert read_pill_pct(img, (20 + 37, 25, 106, 55)) is None  # 「5」整个在框外，框里从「1」开始（箭头不在框里）

    # 中间的「0」和上面的亮背景连成一块、贴到框顶（其余字不贴）
    white = (pill.min(axis=2) > 200).astype(np.uint8)
    _n, _lab, stats, _c = cv2.connectedComponentsWithStats(white)
    tall = sorted((s for s in stats[1:] if s[3] >= 10), key=lambda s: s[0])
    x, y, w, _h, _a = tall[2]  # 5、1、0、%
    assert x > tall[1][0]
    img[25 : 25 + y + 1, 20 + x + w // 2 - 1 : 20 + x + w // 2 + 2] = 255
    assert read_pill_pct(img, (20, 25, 106, 55)) is None
