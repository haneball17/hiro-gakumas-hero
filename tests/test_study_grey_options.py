"""授業三选一体力不够：两项要扣 8 体力、变灰（选不了），只剩「トラブル追加」那项是亮的（12-13 Windows 第 88 张，倉本千奈 初 LEGEND，
job 20261213-213104-3ad1，体力 3/34）。判页原来只数亮按钮（option_buttons > 1），只数到 1 个就判 IDLE，180 s 停机；
外出页同样的情况已经改成亮按钮 + 灰按钮一起数（原 _outing_options，现 _event_options），授業页沿用。决策层 choose_study 本来就会选トラブル那项。"""

import os
from pathlib import Path

import cv2
import pytest

FRAME = "hajime-study-grey-win-20261213.jpg"


def _real(name):
    p = Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures")) / "pages" / name
    if not p.exists():
        pytest.skip(f"需要实机截图 pages/{name}")
    return cv2.imread(str(p))


def test_study_with_grey_choices_classified_study():
    from hiro.vision.classify import classify
    from hiro.vision.offline import load

    assert classify(load(_real(FRAME))).name == "STUDY"


def test_study_grey_choices_read_and_decided():
    """读出三项（后两项灰、要 8 体力），体力 3 时决策选トラブル那项。"""
    from hiro.brain.hajime_nia import choose_study
    from hiro.vision.extract import extract
    from hiro.vision.observe import observation
    from hiro.vision.offline import load

    raw, _ = extract("STUDY", load(_real(FRAME)))
    f = observation(1, 0.0, "STUDY", raw).fields
    chs = f["choices"]
    assert [(c["trouble"], c["cost_hp"], c["disabled"]) for c in chs] == [
        (True, None, False),
        (False, 8, True),
        (False, 8, True),
    ]
    from types import SimpleNamespace as NS

    st = NS(stamina=3, difficulty="legend", params={}, main=lambda: "vocal", family=None)
    i, reason, _ = choose_study(st, chs)
    assert i == 0 and "トラブル" in reason


def test_grey_choice_with_unread_cost_not_picked():
    """灰项的 cost_hp 漏读成 None 时原来按 0 算、被选中；执行层点灰项推进不了（CodeRabbit 在 #586 提、d23553b 核对）。灰项一律不选。"""
    from types import SimpleNamespace as NS

    from hiro.brain.hajime_nia import choose_study

    chs = [
        {"index": 0, "trouble": True, "cost_hp": None, "disabled": False},
        {"index": 1, "trouble": False, "cost_hp": None, "disabled": True},
        {"index": 2, "trouble": False, "cost_hp": 8, "disabled": True},
    ]
    st = NS(stamina=3, difficulty="legend", params={}, main=lambda: "vocal", family=None)
    i, reason, _ = choose_study(st, chs)
    assert i == 0 and "トラブル" in reason


def test_all_grey_without_trouble_still_picks_something():
    """没有トラブル项、其它项又全灰（读数有误）：照旧兜底选一个，不报错。"""
    from types import SimpleNamespace as NS

    from hiro.brain.hajime_nia import choose_study

    chs = [{"index": 0, "cost_hp": None, "disabled": True}, {"index": 1, "cost_hp": 8, "disabled": True}]
    st = NS(stamina=3, difficulty="legend", params={}, main=lambda: "vocal", family=None)
    i, _, _ = choose_study(st, chs)
    assert i in (0, 1)
