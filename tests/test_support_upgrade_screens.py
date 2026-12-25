"""支援卡详情页 / Lv強化 面板识别（N278 PR 5，hiro.vision.support_upgrade_screens）：12-10 Windows DMM 实机帧，
真跑 rapidocr（先 source test-env.sh，HIRO_OCR=rapidocr），不抄 OCR 文字。

帧（tests/fixtures/support_upgrade/）：
- detail-lv1of40：やっと見つけたぞ！ SSR Lv 1/40 详情页（面板キャンセル后回到的详情页和它是同一张截图，没有单独的帧）；
  detail-lv2of40：升完 +1 后 Lv 2/40；
  detail-capped：ぐぬぬぬぬ…………！ Lv 40/40；after-confirm-anim：点了面板「Lv強化」后原地「1 → 2」动画（头部已是 Lv 2/40）
- panel-plus1 / panel-reopen-plus1：Lv強化 面板默认 +1（Lv1→2，1,403,028 → 1,402,948，-80）；panel-gt：按一次「>」（Lv1→3，-240）；
  panel-max：再按「>>」（Lv1→40 MAX，-75,900）；panel-capped：已到上限的卡（MAX Lv 40、最大までLv強化されています）
- list-*、step2-*：選択列表 / 第 2 步，不是详情页也不是面板
- ../support/support-detail-longpress-dmm-20261209.jpg：12-09 N291 误开的详情页（こいつらめんどくさー SSR Lv 60/60）
- *-mumu.png：12-13 MuMu 实例 2 账号 2（b27f1e3 拍，900×1600，只看没升级）：detail-lv1of40（R 頼れる先輩お姉さん）、
  detail-lv55of60（SSR さみだれ）、detail-lv60of60（SSR 夏を楽しみましょう!）、panel-plus1-lv55（Lv55→56，395,903 → 388,163，-7,740）、
  list-select（H.I.F 支援编成 1 的選択列表）。缩到 720 宽再放大读，小号斜体「60」常读成「80」、「/」读成「7」，剩余 Pt 开头的「3」会丢"""

import os
from pathlib import Path

from hiro.vision import support_upgrade_screens as su

import cv2
import pytest

FIX = Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures")) / "support_upgrade"

DETAILS = {
    "detail-lv1of40-dmm.jpg": (1, 40),
    "detail-lv2of40-dmm.jpg": (2, 40),
    "detail-capped-dmm.jpg": (40, 40),
    "after-confirm-anim-dmm.jpg": (2, 40),
    # N291：列表里滑动被当成长按打开的详情页。满级 Lv 60/60 是金色描边字，几种倍数读出来都是「y6ov8o」「Lv60160」这类，
    # 凑不够两票一致：等级给 None（升级流程读不出就停下），不瞎猜。要升级的卡不会是 60/60（已经到目标就跳过）
    "../support/support-detail-longpress-dmm-20261209.jpg": (None, None),
    "detail-lv1of40-mumu.png": (1, 40),
    "detail-lv55of60-mumu.png": (55, 60),
    # 满级 60/60 在 MuMu 上 Vision 读成「Lv60/80」「Lv60780」，同 DMM 那张：凑不够两票，给 None；SIMD 读得出 60/60。
    # 两种都对（读不出就停下、不瞎猜），错的是读成 60/80 这类
    "detail-lv60of60-mumu.png": ((60, 60), (None, None)),
}
PANELS = {  # (Lv a, Lv b, MAX, 持有, 剩余, 消耗)
    "panel-plus1-dmm.jpg": (1, 2, False, 1_403_028, 1_402_948, 80),
    "panel-reopen-plus1-dmm.jpg": (1, 2, False, 1_403_028, 1_402_948, 80),
    "panel-gt-dmm.jpg": (1, 3, False, 1_403_028, 1_402_788, 240),
    "panel-max-dmm.jpg": (1, 40, True, 1_403_028, 1_327_128, 75_900),
    "panel-plus1-lv55-mumu.png": (55, 56, False, 395_903, 388_163, 7_740),
}
OTHERS = ("list-lvdesc-dmm.jpg", "list-filtered-dmm.jpg", "list-selected-after-longpress-dmm.jpg",
          "step2-after-list-cancel-dmm.jpg", "list-select-mumu.png")  # fmt: skip

_TEXTS: dict = {}


def frame(name):
    p = (FIX / name).resolve()
    if not p.exists():
        pytest.skip(f"需要实机截图 support_upgrade/{name}")
    return cv2.imread(str(p))


def texts(name):
    """整帧 OCR（真跑 rapidocr），同一帧只跑一次。"""
    if name not in _TEXTS:
        _TEXTS[name] = su.screen_boxes(frame(name))
    return _TEXTS[name]


@pytest.mark.parametrize("name", sorted(DETAILS))
def test_detail_page_detected_and_level_read(name):
    img, t = frame(name), texts(name)
    assert su.is_detail(t) and not su.is_panel(t)
    d = su.read_detail(img, t)
    want = DETAILS[name]
    ok = want if isinstance(want[0], tuple) else (want,)  # 几种读数都对时给元组的元组
    assert d is not None and (d["level"], d["cap"]) in ok, d


TITLES = {  # 详情页右上角的卡名（主数据 SupportCard.name）
    "detail-lv1of40-dmm.jpg": "やっと見つけたぞ！",
    "detail-lv2of40-dmm.jpg": "やっと見つけたぞ！",
    "after-confirm-anim-dmm.jpg": "やっと見つけたぞ！",
    "detail-capped-dmm.jpg": "ぐぬぬぬぬ…………！",  # 整帧读成「<cacawaぬ...oooo.」，裁图读得出「ぐぬぬぬぬ」
    "../support/support-detail-longpress-dmm-20261209.jpg": "こいつらめんどくさー",  # 读成「…くさ一」
    "detail-lv1of40-mumu.png": "頼れる先輩お姉さん",
    "detail-lv55of60-mumu.png": "さみだれ",
    "detail-lv60of60-mumu.png": "夏を楽しみましょう！",  # 读成「…ましよう!」
}
OTHER_NAMES = ("みいつけた。", "いつまでも続けばいいのに")


@pytest.mark.parametrize("name", sorted(TITLES))
def test_detail_title_matches_own_card_only(name):
    """长按打开的详情页核对卡名：自己的名字认得出；别的卡（含名字很像、短很多的）认不出。"""
    img, t = frame(name), texts(name)
    ok, seen = su.detail_title(img, t, TITLES[name])
    assert ok, seen
    for other in [n for n in {*TITLES.values(), *OTHER_NAMES} if n != TITLES[name]]:
        assert not su.detail_title(img, t, other)[0], (other, seen)


def test_title_match_rules():
    assert su.title_match("やっと見つけたぞ！", "やっと見っけたぞ!")  # 小「っ」读错一个字
    assert not su.title_match("やっと見つけたぞ！", "")
    assert not su.title_match("やっと見つけたぞ！", "みいつけた。")


@pytest.mark.parametrize("name", sorted(PANELS))
def test_panel_detected_and_read(name):
    img, t = frame(name), texts(name)
    assert su.is_panel(t) and not su.is_detail(t) and not su.is_capped_panel(t)
    p = su.read_panel(img, t)
    a, b, mx, held, left, cost = PANELS[name]
    assert p is not None and not p["capped"]
    assert (p["from"], p["to"], p["max"]) == (a, b, mx)
    assert (p["held"], p["left"], p["cost"]) == (held, left, cost)


def test_capped_panel():
    img, t = frame("panel-capped-dmm.jpg"), texts("panel-capped-dmm.jpg")
    assert su.is_panel(t) and su.is_capped_panel(t) and not su.is_detail(t)
    p = su.read_panel(img, t)
    assert p is not None and p["capped"] and p["max"] and p["to"] == 40 and p["held"] is None


@pytest.mark.parametrize("name", OTHERS)
def test_list_and_step2_are_neither(name):
    t = texts(name)
    assert not su.is_detail(t) and not su.is_panel(t) and not su.is_capped_panel(t)
    assert su.read_detail(frame(name), t) is None and su.read_panel(frame(name), t) is None


def test_no_jewel_prompt_on_these_frames():
    for name in [*DETAILS, *PANELS, "panel-capped-dmm.jpg"]:
        assert su.jewel_prompt(texts(name)) is None


def test_jewel_prompt_finds_cancel():
    t = [
        ("ジュエルを消費して強化しますか？", (100, 500, 600, 540)),
        ("キャンセル", (150, 800, 300, 840)),
        ("OK", (450, 800, 550, 840)),
    ]
    assert su.jewel_prompt(t) == (225, 820)
    assert su.jewel_prompt([("ジュエルが足りません", (100, 500, 600, 540))]) == ()  # 认不出キャンセル：不盲点


def test_pt_parsing_rejects_garbage():
    assert su._pt("1,403,028") == 1_403_028 and su._pt("1.402.948") == 1_402_948 and su._pt("-75,900") == 75_900
    assert su._pt("ş") is None and su._pt("") is None and su._pt("12a3") is None


def test_panel_cost_inconsistent_with_held_minus_left_is_none(monkeypatch):
    """持有 − 剩余 和红字消耗对不上（读错一位）：消耗给 None，不拿一个可能错的数去和主数据比。"""
    img, t = frame("panel-plus1-dmm.jpg"), texts("panel-plus1-dmm.jpg")
    monkeypatch.setattr(su, "_red_cost", lambda img: 81)
    p = su.read_panel(img, t)
    assert p is not None and p["cost"] is None and p["held"] == 1_403_028
