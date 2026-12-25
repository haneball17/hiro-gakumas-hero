"""N330（12-14 Windows 第 89 张 有村麻央 初 LEGEND，job 20261214-112753-06e4）：授業选了トラブル项「威嚇のため」后弹出「チェンジ」选卡页
（标题 / 按钮「チェンジ」，和授業セレクトチェンジ第 2 步同一个对话框，DialogCardChange2.Title 0.957），签名判页排在模板前面，判成了 SKILL_CARD_REMOVAL：
按删卡规则选了眠気（游戏不让换トラブル卡，点了 10 s 没反应），再换了オトメゴコロ+；眠気还被记成「删不成」，6 分钟后相談删卡没删它（N328）。
签名判成删卡页时再看换卡第 2 步标题，命中改判 SKILL_CARD_CHANGE_2（换卡规则本来就排除トラブル）；真删卡页不受影响。"""

from pathlib import Path

import pytest

FIX = Path(__file__).parent / "fixtures"
CHANGE = FIX / "pages" / "hajime-change-after-trouble-win-20261214.jpg"
REMOVALS = [
    FIX / "events" / n for n in ("removal-none-00141.jpg", "removal-sel0-00142.jpg", "removal-sel6-00146.jpg")
] + [
    FIX / "deck_dialog" / "dmm-remove-art-loaded.jpg",
    FIX / "deck" / "removal-q14-01.jpg",
    FIX / "deck" / "removal-kaa.png",
]


def _classify(p: Path):
    from hiro.vision.classify import classify
    from hiro.vision.offline import load

    import cv2

    if not p.exists():
        pytest.skip(f"需要实机截图 {p.relative_to(FIX)}")
    return classify(load(cv2.imread(str(p))))


def test_change_dialog_after_trouble_option_is_change2():
    assert _classify(CHANGE).name == "SKILL_CARD_CHANGE_2"


@pytest.mark.parametrize("p", REMOVALS, ids=lambda p: p.name)
def test_real_removal_pages_stay_removal(p):
    assert _classify(p).name == "SKILL_CARD_REMOVAL"
