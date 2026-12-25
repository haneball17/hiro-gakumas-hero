"""N351（12-15 Windows DMM 第 111 张 hume-3-009 N.I.A PRO，job 1d2f，最終 T3–T5）：N.I.A 最終的顶部名次条只有两张卡——
1st NPC 卡（x 223–292）、白色分隔竖线（x 295–298）、玩家卡（白框 x 307–428），右侧没有 4th–6th 卡，six_strip_right 为 False，
被当成 H.I.F 本战 3 人条读。本战的玩家卡位置表（左缘 223 / 292 / 361）对不上 307，22 帧里 21 帧读不出分（reduce 沿用旧分）；
02524 上 _finals_me_right 把断开的白顶边按容差 10 吸附到 414，读数框 292+5 起包进了分隔线，三票 [None, 字体 0, ddddocr 10]，
「掉开头位」规则让 0 也支持 10，分数 10 一直留到 T4。玩家第 1 名时（20261203-035229 那局）玩家卡 223–345、分隔线 352–356、NPC 卡在右边。
实机帧在 tests/fixtures/nia_final_strip/（没有就跳过）；合成图的用例 CI 上也跑。"""

from pathlib import Path

import cv2
import numpy as np
import pytest

FIX = Path(__file__).parent / "fixtures" / "nia_final_strip"


def _img(name):
    p = FIX / name
    if not p.exists():
        pytest.skip(f"需要实机截图 tests/fixtures/nia_final_strip/{name}")
    img = cv2.imread(str(p))
    assert img is not None
    return img


RAPIDOCR_NONE = {"rank2-score373-win-1d2f-02532.jpg", "rank1-score19058-run-20261203-035229-00171.jpg"}


@pytest.mark.parametrize(("name", "rank", "score"), [
    ("rank2-score0-hif-snap10-win-1d2f-02524.jpg", 2, 0),  # 旧读法：分隔线读成「1」，ddddocr 10 胜出
    ("rank2-score0-win-1d2f-02531.jpg", 2, 0),
    ("rank2-score373-win-1d2f-02532.jpg", 2, 373),
    ("rank2-score746-win-1d2f-02533.jpg", 2, 746),
    ("rank2-score3090-preview-win-1d2f-02536.jpg", 2, 3090),  # 选中卡时的预览分
    ("rank2-score1429-win-1d2f-02537.jpg", 2, 1429),
    ("rank2-score3090-win-1d2f-02541.jpg", 2, 3090),
    ("rank2-score172-run-20261203-035229-00143.jpg", 2, 172),
    ("rank2-score4047-bright-run-20261203-035229-00166.jpg", 2, 4047),  # 亮背景：分隔线和白框之间的缝也是白的
    ("rank2-score23936-run-20261203-035229-00174.jpg", 2, 23936),  # 5 位数末位伸出白框
    ("rank1-score0-run-20261203-035229-00132.jpg", 1, 0),
    ("rank1-score19058-run-20261203-035229-00171.jpg", 1, 19058),
])  # fmt: skip
def test_nia_final_strip_reads_player_score(name, rank, score):
    from hiro.vision import hif

    r = hif.read_ranking(_img(name))
    assert r["my_rank_index"] == rank
    # RapidOCR 后端这两帧放大 OCR、字体两票都读不出（只剩 ddddocr 一票），不过半给 None（沿用上一拍），不给错值；SIMD / Vision 读对
    assert r["my_score"] == score or (
        hif.ocr_engine() == "rapidocr" and name in RAPIDOCR_NONE and r["my_score"] is None
    )
    # N.I.A 最終只有 1 位 NPC（分数不读），也没有本战的轮次
    assert r["npc_scores"] == [None] and r["finals_round"] is None


def test_nia_final_02524_not_ten():
    """整帧读：02524 的玩家分是 0，不能是分隔线「1」拼上真实分数的 10；剩余回合 10 也不能把 finals_round 推成本战 R2。"""
    from hiro.vision import hif

    r = hif.read_hif_exam(_img("rank2-score0-hif-snap10-win-1d2f-02524.jpg"), cache=None)
    assert r["my_score"] == 0 and r["my_rank_index"] == 2
    assert r["finals_round"] is None


def test_nia_final_popup_occluded_gives_none():
    """1172 的加分弹字盖住了分隔线和玩家分数：读不出给 None（沿用上一拍），不给弹字或分隔线拼出来的数。"""
    from hiro.vision import hif

    r = hif.read_ranking(_img("rank2-popup-occluded-win-1d2f-02538.jpg"))
    assert r["my_score"] is None


def test_nia_final_score_box_excludes_divider(monkeypatch):
    """三种读法拿到的玩家分数框都不能包进分隔线（x 295–298）。"""
    from hiro.vision import digits, hif

    img = _img("rank2-score0-hif-snap10-win-1d2f-02524.jpg")
    boxes = []
    monkeypatch.setattr(hif, "_ocr_int", lambda _img, box: boxes.append(box))

    def font(_img, box):
        boxes.append(box)
        return None, {}

    monkeypatch.setattr(hif, "read_score", font)
    monkeypatch.setattr(digits, "read_dddd", lambda _img, box: boxes.append(box))
    hif.read_finals_ranking(img)
    assert boxes and all(x1 > 299 for x1, _y1, _x2, _y2 in boxes)


# ---------------------------------------------------------------- 合成图（CI 上也跑）


def _strip(divider=None, edges=(), top=None):
    """深色背景上画名次条的白色结构：divider=(x0, x1) 分隔竖线，edges=玩家卡白框左右竖边的 x，top=(x0, x1) 白框顶边。
    左上 1st 徽章画成橙金色，让 is_finals_strip 成立。"""
    img = np.full((1280, 720, 3), 60, np.uint8)
    img[5:45, 230:300] = (0, 140, 255)  # BGR 橙金：H≈16、S、V 都高
    if divider:
        img[8:165, divider[0] : divider[1]] = 255
    for x in edges:
        img[5:165, x : x + 2] = 255
    if top:
        img[5:9, top[0] : top[1]] = 255
    return img


def test_synthetic_layout_rank2():
    from hiro.vision import hif

    img = _strip(divider=(295, 299), edges=(307, 427))
    assert hif.is_finals_strip(img)
    assert hif._nia_final_layout(img) == (2, 307)


def test_synthetic_layout_rank1():
    from hiro.vision import hif

    assert hif._nia_final_layout(_strip(divider=(352, 356), edges=(223, 343))) == (1, 223)


@pytest.mark.parametrize("kw", [
    {"edges": (292, 412)},  # H.I.F 本战第 2 名：没有分隔线
    {"edges": (223, 343)},  # H.I.F 本战第 1 名
    {"divider": (295, 299)},  # 只有一条竖线、没有玩家卡白框
    {"edges": (307, 427)},  # 白框在、分隔线被特效盖住：交回本战读法（再由分隔线检查拦）
])  # fmt: skip
def test_synthetic_not_nia_final(kw):
    from hiro.vision import hif

    assert hif._nia_final_layout(_strip(**kw)) is None


def test_synthetic_all_white_not_nia_final():
    """整片发白（转场 / 课程页白底）：每一列都是白的，不算分隔线 + 白框。"""
    from hiro.vision import hif

    img = np.full((1280, 720, 3), 255, np.uint8)
    img[5:45, 230:300] = (0, 140, 255)
    assert hif._nia_final_layout(img) is None


def _record_reads(monkeypatch, value=5):
    from hiro.vision import digits, hif

    boxes = []

    def ocr(_img, box):
        boxes.append(box)
        return value

    def font(_img, box):
        boxes.append(box)
        return value, {}

    def dddd(_img, box):
        boxes.append(box)
        return value

    monkeypatch.setattr(hif, "_ocr_int", ocr)
    monkeypatch.setattr(hif, "read_score", font)
    monkeypatch.setattr(digits, "read_dddd", dddd)
    return boxes


def test_synthetic_nia_rank2_reads_card_box(monkeypatch):
    from hiro.vision import hif

    boxes = _record_reads(monkeypatch, 746)
    r = hif.read_finals_ranking(_strip(divider=(295, 299), edges=(307, 427)))
    assert (r["my_rank_index"], r["my_score"], r["npc_scores"], r["finals_round"]) == (2, 746, [None], None)
    assert r.get("nia_final") is True
    assert len(boxes) == 3 and all(b[0] >= 312 and b[2] <= 435 for b in boxes)


def test_synthetic_hif_snap_onto_divider_refused(monkeypatch):
    """02524 的形状：N.I.A 玩家卡只露出右竖边（左竖边被特效盖住，认不成 N.I.A 最終），白顶边右端吸附到本战第 2 名的 414，
    读数框（292+5 起）会包进 x 295–298 的分隔线：不读、给 None（原来三票里 ddddocr 读出分隔线「1」+ 0 = 10）。"""
    from hiro.vision import hif

    boxes = _record_reads(monkeypatch, 10)
    img = _strip(divider=(295, 299), edges=(427,), top=(330, 412))
    assert hif._nia_final_layout(img) is None
    assert hif._finals_me_right(img) == 414
    r = hif.read_finals_ranking(img)
    assert r["my_score"] is None
    assert all(b[0] > 299 for b in boxes)
