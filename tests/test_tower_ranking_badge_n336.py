"""N336（12-15 MuMu 账号 2 偶像之路 job 20261215-031457-33c8）：过关名次页左上「2位」徽章是白字压在浅青色光晕上，
Windows SIMD 实机帧读成「R」「8」，读不到「位」。过关名次页的判据要求「位」→ 判 unknown：考试循环的 exam_over 一直 False，
空转 180 s 交回主循环，主循环又 60 s 认不出停机；名次页的结算分没记，报告退回考试状态里的分数（128,848，名次页 59,176）。

修：偶像之路自己的判页（tower_classify / exam_over）里，「位」没读到时左栏名次标签（1st–6th）读到 ≥3 个也算名次页；
徽章没读到时名次不取徽章附近的杂字（「8」），留空，自己那行按名字认。共用判页不放宽：初 / N.I.A 的考试结果页也是
1st–6th + Pt +「次へ」（rapidocr 夹具缓存 951 帧里放宽会多认 4 张初 / N.I.A 结果页）。"""

from pathlib import Path

from hiro.runtime import tower_play as tp
from hiro.vision.classify import UNKNOWN
from hiro.vision.tower import tower_page

import pytest

FIX = Path(__file__).parent / "fixtures" / "tower" / "pages"

# 实机 MuMu（Windows SIMD）停在过关名次页时现场截图的整屏 OCR（job 33c8 停机后同一页面）
SIMD_BADGE_UNREAD = [
    ("R", (54, 180, 67, 193)), ("8", (56, 193, 70, 207)), ("華月ゆりか", (214, 332, 358, 362)), ("1st", (38, 339, 130, 405)),
    ("61,725Pt", (213, 380, 335, 410)), ("篠澤広", (213, 475, 307, 509)), ("2nd", (31, 481, 146, 556)), ("ログ", (607, 502, 657, 531)),
    ("59,176Pt", (213, 524, 335, 554)), ("風間りおん", (214, 619, 360, 652)), ("3rd", (33, 622, 135, 696)), ("金", (563, 656, 569, 662)),
    ("45,824Pt", (214, 668, 335, 698)), ("0", (507, 673, 523, 694)), ("神崎けい", (212, 763, 333, 796)), ("4th", (38, 784, 127, 837)),
    ("全", (561, 800, 569, 806)), ("29,813Pt", (214, 812, 335, 840)), ("白崎あいり", (216, 909, 356, 939)), ("5th", (33, 911, 133, 985)),
    ("★", (559, 941, 570, 954)), ("14,943Pt", (214, 956, 335, 986)), ("宮地こはる", (214, 1053, 356, 1083)), ("7", (243, 1133, 299, 1185)),
    ("次へ", (347, 1140, 413, 1178)),
]  # fmt: skip


def test_tower_ranking_without_badge_word():
    name, f = tower_page(None, SIMD_BADGE_UNREAD, in_tower=True)
    assert name == "TOWER_RANKING" and f["next"] == [380, 1159]
    assert f["my_rank"] is None  # 徽章没读到：不拿杂字「8」当名次
    assert [(r["rank"], r["name"], r["score"]) for r in f["rows"]] == [
        (1, "華月ゆりか", 61725), (2, "篠澤広", 59176), (3, "風間りおん", 45824), (4, "神崎けい", 29813), (5, "白崎あいり", 14943)]  # fmt: skip
    assert tp.my_row(f, "篠澤広")["score"] == 59176  # 自己那行按名字认


def test_shared_classifier_not_loosened():
    """共用判页（不在偶像之路里）照旧要「位」：初 / N.I.A 的考试结果页同样有 1st–6th + Pt +「次へ」。"""
    assert tower_page(None, SIMD_BADGE_UNREAD) is None


def test_badge_word_read_keeps_badge_rank():
    boxes = [("2", (81, 147, 139, 219)), ("位", (128, 187, 157, 216))] + SIMD_BADGE_UNREAD[2:]
    name, f = tower_page(None, boxes, in_tower=True)
    assert name == "TOWER_RANKING" and f["my_rank"] == 2


def test_too_few_rank_labels_not_ranking():
    boxes = [b for b in SIMD_BADGE_UNREAD if b[0] not in ("3rd", "4th", "5th")]
    assert tower_page(None, boxes, in_tower=True) is None


def test_exam_over_and_tower_classify_on_badge_unread(monkeypatch):
    from hiro.vision import classify as cls
    from hiro.vision import hif, pages

    monkeypatch.setattr(hif, "_match", lambda *a, **k: (0.07, None))  # 「残りターン」不在
    monkeypatch.setattr(pages, "_texts", lambda img: SIMD_BADGE_UNREAD)
    monkeypatch.setattr(cls, "classify", lambda img: UNKNOWN)  # 共用判页认不出（实机 33c8）
    assert tp.exam_over(object())
    monkeypatch.setattr(tp, "_next_button", lambda img: True)  # 「次へ」按钮模板命中
    hit = tp.tower_classify(object())
    assert hit.name == "TOWER_RANKING" and hit.fields["next"] == [380, 1159]
    monkeypatch.setattr(tp, "_next_button", lambda img: False)  # 没有「次へ」：不多做整帧 OCR，照旧 unknown
    monkeypatch.setattr(pages, "_texts", lambda img: pytest.fail("不该 OCR"))
    assert tp.tower_classify(None).name == "unknown"


def test_live_frame_badge_unread_fixture():
    """实机帧（MuMu 原图）。SIMD 读不到「位」；rapidocr / Vision 读得到，这时走原判据，结果一样。"""
    import cv2

    path = FIX / "ranking-badge-unread-mumu-20261215.png"
    if not path.exists():
        pytest.skip("需要实机截图 tests/fixtures/tower/pages/ranking-badge-unread-mumu-20261215.png")
    img = cv2.imread(str(path))
    assert tp.exam_over(img)
    hit = tp.tower_classify(img)
    assert hit.name == "TOWER_RANKING" and tp.my_row(hit.fields, "篠澤広")["score"] == 59176


def test_on_ranking_badge_unread_uses_row_rank(tmp_path, monkeypatch):
    """徽章没读到（my_rank 为 None）：名次记按名字认出的那行的名次，结算分照记（N306 不再漏）。"""
    from types import SimpleNamespace as NS

    from tests.test_tower_play import _play, _rt  # noqa: PLC0415  复用 tower_play 测试的替身

    monkeypatch.setenv("HIRO_TOWER_CACHE", str(tmp_path / "cache"))
    _, f = tower_page(None, SIMD_BADGE_UNREAD, in_tower=True)
    p = _play(tmp_path)
    p.layer = 14
    p.idol_name = "篠澤広"
    rt, taps = _rt()
    assert p.on_ranking(rt, None, NS(fields=f)) is tp.DONE and taps == [(380, 1159)]
    assert p.run.rankings[14][0]["my_rank"] == 2
    (obs,) = p.core.s.observed
    assert obs["scene"] == "TOWER_EXAM_RESULT" and obs["fields"]["score"] == 59176 and obs["fields"]["rank"] == 2
