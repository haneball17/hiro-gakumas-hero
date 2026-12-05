"""偶像之路考试页（hiro.vision.tower）：顶部 6 人名次条上自己的名次和分数、各人分数，Mac 15 层实机帧。
缺口（8a3a1e7 11-14）：自己的分数读成屏幕中间的加分动画（5,442，实际 34,368）；H.I.F 判页也认不出这页。"""

from pathlib import Path

import pytest

FIX = Path(__file__).parent / "fixtures" / "tower"


def _img(name):
    import cv2

    path = FIX / name
    if not path.exists():
        pytest.skip(f"需要实机截图 tests/fixtures/tower/{name}")
    return cv2.imread(str(path))


@pytest.mark.parametrize(("name", "rank", "scores"), [
    # 1st 的 98,543 最后一位被特效线挡住，读成 9854，比右边小 → 给 None，不猜
    ("exam-rank4-mac15.jpg", 4, [None, 67840, 42137, 34368, 23709, 23545]),
    ("exam-rank5-mac15.jpg", 5, [34849, 26793, 11491, 9557, 5015, 4815]),
    ("exam-rank1-start-mac15.jpg", 1, [0, 0, 0, 0, 0, 0]),
    # N183（12-03 Mac 第 40 张花海咲季 23 层）：自己那列是红底，只能靠白框；舞台蓝光让 3rd 那列青色比例到 0.15–0.18，
    # 原来青色先判 → 认成第 3，分数读成 2nd / 3rd 两个数拼起来（582,675,553 / 652,181,277），考试分数从此卡住
    ("exam-rank6-red-mac-20261203.jpg", 6, [86194, 58267, 55536, 21108, 10492, 0]),
    ("exam-rank6-red-stagecyan-mac-20261203.jpg", 6, [113725, 112414, 69389, 34050, 22755, 0]),
])  # fmt: skip
def test_read_tower_ranking(name, rank, scores):
    from hiro.vision import hif, tower

    img = _img(name)
    if "red" not in name:  # 判页只认青色底（初 LEGEND 不能被判成偶像之路）；红底那列走 HIF_EXAM，只验读分
        assert tower.is_tower_exam(img) and not hif.is_hif_exam(img)
    t = tower.read_tower_ranking(img)
    assert t["my_rank"] == rank and t["scores"] == scores and t["my_score"] == scores[rank - 1]
    r = hif.read_ranking(img)  # read_hif_exam 走的入口：分数取名次条，不取中间的加分动画
    assert r["my_rank_index"] == rank and r["my_score"] == scores[rank - 1]


def test_stage_cyan_does_not_beat_white_frame():
    """N183：另一帧（第 2 场景光）同样只看白框认成第 6，不读出 9 位数。"""
    from hiro.vision import hif, tower

    img = _img("exam-rank6-red-stagecyan2-mac-20261203.jpg")
    t = tower.read_tower_ranking(img)
    assert t["my_rank"] == 6 and t["my_score"] == 0
    assert hif.read_ranking(img)["my_score"] == 0


def test_layout_is_right_aligned_with_divider():
    from hiro.vision.tower import layout

    cols = layout(4)
    assert [c[0] for c in cols] == [1, 2, 3, 4, 5, 6] and cols[-1][2] == 710
    assert cols[3][2] - cols[3][1] == 127 and cols[2][2] - cols[2][1] == 69
    assert cols[3][1] - cols[2][2] == 2 + 13  # 3rd / 4th 之间的分隔


def test_status_turn_count_not_misread():
    """好調「12ターン」：ddddocr 把单位的「タ」读成 5（125）。先用整行 OCR 认「数字 + 单位」。"""
    from hiro.vision.status import read_status_column

    st = {
        e["key"]: e["value"]
        for e in read_status_column(_img("exam-status-12turn-mac15.jpg"), cache=None)
        if e.get("key")
    }
    assert st["examparameterbuff"] == 12 and st["examlessonbuff"] == 15


def test_hand_close_art_scores_checked_by_name():
    """灰着的トークタイム+ 卡面和準備運動 只差 0.005（0.710 对 0.705）：差不到 ART_MARGIN 就读卡名核对，不再认成準備運動（8a3a1e7 11-14）。"""
    from hiro.vision.hif import read_hand

    hand, _ = read_hand(_img("exam-status-12turn-mac15.jpg"))
    assert hand[2]["name"] == "トークタイム+" and hand[2]["source"] == "name" and hand[2]["art_name"] == "準備運動"


def test_nia_strip_with_divider_after_first():
    """N180（12-03 Windows 第 16 张 N.I.A MASTER 2 次试镜，要第 1 才过）：6 人名次条的分隔线在 1st 后面（偶像之路在 3rd / 4th 之间），
    按偶像之路版式算列，自己那列（3rd）的白框对不上 → 退到 H.I.F 读法，分数一直读成 5,040（实际 14,106），引擎局面跟着错。
    分隔线位置按白框 + 分数从高到低能读通的那种版式定。"""
    from hiro.vision import hif, tower

    path = Path(__file__).parent / "fixtures" / "nia" / "exam-rank3-divider-after-1st-win-20261203.jpg"
    if not path.exists():
        pytest.skip(f"需要实机截图 {path}")
    import cv2

    img = cv2.imread(str(path))
    t = tower.read_tower_ranking(img)
    assert t is not None and t["my_rank"] == 3 and t["my_score"] == 14106
    assert t["scores"][0] == 26776 and t["scores"][3:] == [8978, 7716, 7609]
    r = hif.read_ranking(img)
    assert r["my_rank_index"] == 3 and r["my_score"] == 14106


def test_layout_divider_position():
    from hiro.vision.tower import layout

    cols = layout(3, cut=1)
    assert cols[1][1] - cols[0][2] == 2 + 13  # 1st / 2nd 之间的分隔
    assert cols[2][1] - cols[1][2] == 2 and cols[-1][2] == 710
    assert layout(4) == layout(4, cut=3)  # 缺省同偶像之路


def test_nia_cyan_column_with_divider_after_first():
    """同一场的 T3 帧：自己第 6、那列是青色底，原来按偶像之路的位置读，中间三格读成 1201 / 164 / 130（实际 2012 / 1642 / 1307），
    还是从高到低、看不出错。现在按缝里的白色分隔线定位置。"""
    from hiro.vision import tower

    path = Path(__file__).parent / "fixtures" / "nia" / "exam-rank6-cyan-divider-after-1st-win-20261203.jpg"
    if not path.exists():
        pytest.skip(f"需要实机截图 {path}")
    import cv2

    t = tower.read_tower_ranking(cv2.imread(str(path)))
    assert t is not None and t["my_rank"] == 6 and t["my_score"] == 0
    assert t["scores"][:3] == [4381, 2012, 1642] and t["scores"][4] == 1125
