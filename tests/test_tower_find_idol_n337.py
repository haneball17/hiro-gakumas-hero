"""N337（12-15 MuMu 账号 2 偶像之路 job 20261215-044033-03a1）：路线列表滑到底，篠澤広那张卡在最下面一排右边，
名字最后一个字被右下角浮动的菜单按钮（☰）挡住，Windows SIMD 读成「篠澤店」。find_idol 按相似度 ≥ 0.75 认，
三个字错一个只有 0.67 → 「列表里没找到」停机（往下滑 3 次、回到顶再找一遍都一样：卡停在同一个位置）。

修：三个字以上的名字，没有完全一致、相似度也不够时，再认「只差一个字」（替换 / 少一个 / 多一个）的那一张，
要求这一屏只有这一张这样的候选（有两张都只差一个字就不认，交回原来的「没找到」）。"""

from hiro.runtime import tower_play as tp

# 实机 MuMu（Windows SIMD）路线列表滑到底的那一屏：tower_page 读出的偶像格（job 03a1 停机后现截）
IDOLS_03A1 = [
    {"stage": None, "name": "雨夜燕", "progress": "0/81", "center": [135, 856]},
    {"stage": 11, "name": "有村麻央", "progress": "31/81", "center": [359, 855]},
    {"stage": 14, "name": "葛城リーリヤ", "progress": "37/81", "center": [583, 854]},
    {"stage": 10, "name": "清夏", "progress": "26/81", "center": [389, 1198]},
    {"stage": 14, "name": "篠澤店", "progress": "34/81", "center": [578, 1198]},
    {"stage": 10, "name": None, "progress": None, "center": [134, 983]},
]


def test_occluded_last_char_found():
    assert tp.find_idol(IDOLS_03A1, "篠澤広")["center"] == [578, 1198]


def test_one_char_missing_found():
    idols = [{"name": "篠澤", "center": [1, 1]}, {"name": "有村麻央", "center": [2, 2]}]
    assert tp.find_idol(idols, "篠澤広")["center"] == [1, 1]


def test_other_idols_not_matched():
    """这一屏没有的偶像不能被「只差一个字」认到别人头上。"""
    for name in (
        "花海咲季",
        "月村手毬",
        "藤田ことね",
        "十王星南",
        "姫崎莉波",
        "倉本千奈",
        "紫雲清夏",
        "花海佑芽",
        "秦谷美鈴",
    ):
        assert tp.find_idol(IDOLS_03A1, name) is None, name


def test_two_one_char_candidates_not_guessed():
    idols = [{"name": "篠澤店", "center": [1, 1]}, {"name": "篠澤庄", "center": [2, 2]}]
    assert tp.find_idol(idols, "篠澤広") is None


def test_short_names_keep_strict():
    """两个字的名字错一个字就只剩一个字对：不放宽。"""
    assert tp.find_idol([{"name": "清複", "center": [1, 1]}], "清夏") is None


def test_live_frame_occluded_name_fixture():
    """实机帧（MuMu 原图）：rapidocr 读成「篠澤」、SIMD 读成「篠澤店」，两种都要认到右下那张。"""
    from pathlib import Path

    import cv2
    import pytest

    path = Path(__file__).parent / "fixtures" / "tower" / "pages" / "list-shro-occluded-mumu-20261215.png"
    if not path.exists():
        pytest.skip(f"需要实机截图 tests/fixtures/tower/pages/{path.name}")
    hit = tp.tower_classify(cv2.imread(str(path)))
    assert hit.name == "TOWER_LIST" and tp.find_idol(hit.fields["idols"], "篠澤広")["center"][1] > 1150
