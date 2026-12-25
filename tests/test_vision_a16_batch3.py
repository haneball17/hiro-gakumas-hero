"""A16 第三批（11-26，macOS 27.2.1 的 Vision）：私有截图测试里还失败的几类读法，这里用假 OCR 框测文字规则，CI 可跑。"""

import numpy as np
import pytest


def test_tower_rank_label_uses_suffix():
    """名次标签「3rd」读成「Srd」：后缀 rd 定名次 3，不按 S 当 5；「2ndl」结尾多一个字也认。"""
    from hiro.vision.tower import _ranking_fields

    # 标签顺序故意打乱：按行序兜底会得到 [1, 2, 3, 4, 5]，只有真认出标签才是 [3, 1, 5, 2, 4]（#133 review）
    rows = [("Srd", 377), ("Ist", 520), ("Sth", 662), ("2ndl", 808), ("4th", 951)]  # 每行名次都和行号不同
    boxes = []
    for i, (label, y) in enumerate(rows):
        boxes.append((label, (45, y - 25, 125, y + 25)))
        boxes.append((f"{90000 - i * 10000:,}Pt", (480, y - 5, 640, y + 25)))
    got = [r["rank"] for r in _ranking_fields(boxes)["rows"]]
    assert got == [3, 1, 5, 2, 4]


def test_tower_conditions_strip_star_icon():
    from hiro.vision.tower import tower_dialog

    boxes = [
        ("★（・3位以上でクリア", (100, 500, 500, 530)),
        ("・2位以上でクリア", (100, 560, 500, 590)),
        ("1位でクリア", (100, 620, 500, 650)),
    ]
    name, f = tower_dialog({"title": "条件", "body": ""}, boxes)
    assert name == "TOWER_LAYER_INFO"
    assert [(c["star"], c["text"]) for c in f["conditions"]] == [
        (1, "3位以上でクリア"),
        (2, "2位以上でクリア"),
        (3, "1位でクリア"),
    ]


@pytest.mark.parametrize(
    ("text", "want"), [("選抜試験1/", "exam_title"), ("選抜試験2", "exam_title"), ("選抜試験1まで", None)]
)
def test_exam_title_tolerates_trailing_slash(text, want):
    from hiro.vision.pages import _transition_kind

    assert _transition_kind([(text, (283, 616, 566, 668))]) == want


def test_sales_option_text_reread_without_icon(monkeypatch):
    """话题按钮：整屏读成「日学生時代の話」时，裁掉图标再读；再读读不到就保留原来的。"""
    import hiro.vision.ocr
    from hiro.vision import nia

    img = np.zeros((1280, 720, 3), np.uint8)
    monkeypatch.setattr(hiro.vision.ocr, "ocr", lambda crop, scale=2: [("学生時代の話", 0.9)])
    assert nia._option_text(img, 700, "日学生時代の話") == "学生時代の話"
    monkeypatch.setattr(hiro.vision.ocr, "ocr", lambda crop, scale=2: [])
    assert nia._option_text(img, 700, "日学生時代の話") == "日学生時代の話"
    assert nia._option_text(None, 700, "学生時代の話") == "学生時代の話"


@pytest.mark.parametrize("start", ["オーディション開始", "オテデイション開始", "オーディシヨン開始"])
def test_audition_start_button_misreads(start, monkeypatch):
    from hiro.vision import nia

    monkeypatch.setattr(nia, "read_votes", lambda img: 4680)
    texts = [
        (start, 0.9, (240, 870, 480, 910)),
        ("4,000以上", 0.9, (300, 930, 450, 960)),
        ("条件なし", 0.9, (320, 1045, 440, 1070)),
    ]
    f = nia.read_audition_select(texts, np.zeros((1280, 720, 3), np.uint8))
    assert f is not None and f["expanded"] and f["chosen_need"] == 4000


# N333（12-14 Windows 第 92 张，偶像之路第 21 / 22 层）：SIMD OCR 读的名次页原文（trace 帧 00165 / 00070，Windows 上复跑）。
# 「Pt」后面多读出一两个杂字（「Pt|」「PtI」「Pt1」），PT_RE 只容一个，整行分数丢掉：第 22 层只剩 1 / 3 / 5 名，
# 第 21 层现场那帧丢的是自己那行（第 1 名 1,022,382），结算分没记，报告退回考试画面分 495,237。
_N333_L22 = [
    ("1", 104, 179), ("888.", 64, 181), ("位", 142, 200), ("藤田ことね", 286, 347), ("1st", 83, 373), ("ログ", 633, 373),
    ("849,966Pt", 297, 394), ("白草四音", 273, 491), ("2nd", 88, 517), ("322,883Pt|", 299, 538), ("天城さくら", 285, 635),
    ("3rd", 85, 659), ("231,730Pt", 284, 682), ("1", 402, 684), ("鳴海ひかり", 284, 779), ("4th", 82, 806),
    ("140,316PtI", 308, 826), ("森下ほのか", 284, 923), ("5th", 83, 950), ("70,368Pt", 290, 970),
]  # fmt: skip


def _boxes(items):
    return [(t, (x - 40, y - 12, x + 40, y + 12)) for t, x, y in items]


def test_tower_ranking_tolerates_noise_after_pt():
    from hiro.vision.tower import _ranking_fields

    f = _ranking_fields(_boxes(_N333_L22))
    assert [(r["rank"], r["score"]) for r in f["rows"]] == [
        (1, 849966), (2, 322883), (3, 231730), (4, 140316), (5, 70368)
    ]  # fmt: skip
    assert f["my_rank"] == 1


def test_tower_ranking_own_row_with_noise_still_read():
    """第 21 层自己那行 7 位分数后面带杂字：照样读出来，my_row 认得到（结算分才会记进 trace）。"""
    from hiro.runtime.tower_play import my_row
    from hiro.vision.tower import _ranking_fields

    items = [("1", 105, 179), ("位", 142, 199), ("藤田ことね", 286, 347), ("1st", 83, 373), ("1,022,382Pt1", 298, 394),
             ("白草 四音", 273, 491), ("2nd", 88, 517), ("757,827Pt", 285, 537)]  # fmt: skip
    f = _ranking_fields(_boxes(items))
    mine = my_row(f, "藤田ことね")
    assert mine is not None and mine["score"] == 1022382 and mine["rank"] == 1


def test_tower_ranking_page_detected_when_most_pt_have_noise():
    """d23553b 审 #598：判名次页原来数「以 pt 结尾」的框 ≥ 3。杂字多到只剩 ≤ 2 行干净时整页判不出，改成和行解析一样按 PT_RE 数。"""
    from hiro.vision.tower import tower_page

    items = [("1", 104, 179), ("位", 142, 200), ("藤田ことね", 286, 347), ("1st", 83, 373), ("849,966Pt|", 297, 394),
             ("白草四音", 273, 491), ("2nd", 88, 517), ("322,883PtI", 299, 538), ("天城さくら", 285, 635), ("3rd", 85, 659),
             ("231,730Pt1", 284, 682), ("鳴海ひかり", 284, 779), ("4th", 82, 806), ("140,316Pt", 308, 826),
             ("次へ", 380, 1160)]  # fmt: skip
    page = tower_page(np.zeros((1280, 720, 3), np.uint8), _boxes(items))
    assert page is not None and page[0] == "TOWER_RANKING"
    assert [r["score"] for r in page[1]["rows"]] == [849966, 322883, 231730, 140316]
