"""N245（12-06 18:09 Windows 账号 1 第 29 张 scan:formations）：上一局偶像之路停在第 26 层「不合格」名次页（再挑戦 / 一覧に戻る），
读编成位进编成菜单时只认 閉じる / キャンセル / 戻る / 底栏「ホーム」，不到 1 分钟「游戏不在首页，也没能自己退回首页」。
现在同 runtime.nav.goto_home：点「一覧に戻る」回层选择页，再点那里左下的 ⌂；绝不点「再挑戦」「挑戦する」。"""

import os
from pathlib import Path

from hiro.produce import formation_menu as fm

import pytest
from test_formation_menu_finals_start import HOME, MENU, Dev, TransitDev, _menu_on_marker  # noqa: F401  autouse：MENU 屏当成编成菜单

# 实机帧（tower/pages/60_failed_ranking.png、20_after_back.png）SIMD 读到的底部的字
FAILED_RANKING = [
    ("不合格", (40, 120, 200, 170)),
    ("24,508Pt", (213, 955, 335, 985)),
    ("再挑戦", (89, 1144, 168, 1175)),
    ("→", (249, 1143, 294, 1176)),
    ("一覧に戻る", (306, 1143, 453, 1176)),
]
LAYERS = [
    ("獲得する", (61, 956, 148, 985)),
    ("挑戦する", (423, 969, 539, 1004)),
    ("ステージ別ランキング", (25, 1057, 187, 1080)),
    ("Pランキング", (69, 1117, 164, 1137)),
]
TOWER_BACK_BUTTON = (256, 1130, 464, 1190)  # 结果页 / 名次页「一覧に戻る」按钮（同 tests/test_finish.py）


def _in(xy, box) -> bool:
    return box[0] <= xy[0] <= box[2] and box[1] <= xy[1] <= box[3]


def _never_retry_or_challenge(clicks) -> bool:
    retry, challenge = (60, 1130, 210, 1190), (400, 950, 560, 1020)
    return not any(_in(xy, retry) or _in(xy, challenge) for xy in clicks)


def test_failed_ranking_goes_home_via_back_and_layers_icon():
    dev = Dev([FAILED_RANKING, LAYERS, HOME, MENU])
    assert fm.Menu(dev).open() == {"mode": "hif"}
    assert dev.clicks[:2] == [(379, 1159), fm.HOME_ICON]
    assert _never_retry_or_challenge(dev.clicks)


def test_blank_transition_after_back_then_layers_icon():
    """点「一覧に戻る」后一拍是过场空帧，层选择页晚一拍才出来：照样点左下 ⌂。"""
    dev = TransitDev([FAILED_RANKING, [], LAYERS, HOME, MENU])
    assert fm.Menu(dev).open() == {"mode": "hif"}
    assert dev.clicks[:2] == [(379, 1159), fm.HOME_ICON]
    assert _never_retry_or_challenge(dev.clicks)


def test_tower_taps_are_capped():
    """点了没反应、一直停在名次页：最多点 TOWER_TRIES 次就照旧报「不在首页」，不无限点。"""
    dev = Dev([FAILED_RANKING])
    with pytest.raises(fm.FormationWriteError, match="首页"):
        fm.Menu(dev).open()
    assert len(dev.clicks) == fm.TOWER_TRIES
    assert _never_retry_or_challenge(dev.clicks)


@pytest.mark.parametrize(
    ("name", "want"),
    [
        ("60_failed_ranking.png", "back"),
        ("09_result.png", "back"),
        ("100_perfect_result.png", "back"),
        ("20_after_back.png", "home"),
    ],
)
def test_real_tower_frames(name, want):
    """实机帧真跑 OCR：结果页 / 不合格名次页给的点落在「一覧に戻る」按钮里，层选择页给左下 ⌂。"""
    p = Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures")) / "tower" / "pages" / name
    if not p.exists():
        pytest.skip(f"需要实机截图 tower/pages/{name}")
    from hiro.vision.ocr import screen_texts

    import cv2

    img = cv2.resize(cv2.imread(str(p)), (720, 1280))
    texts = [(t.text.replace(" ", ""), tuple(int(v) for v in t.rect)) for t in screen_texts(img)]
    xy = fm._tower_step(texts)
    assert xy is not None
    if want == "back":
        assert _in(xy, TOWER_BACK_BUTTON)
    else:
        assert xy == fm.HOME_ICON
