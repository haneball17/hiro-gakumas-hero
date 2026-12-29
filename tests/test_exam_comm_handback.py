"""12-08 Mac 偶像之路：考试最后一回合弹「通信エラー / 別の端末でログイン…」，考试循环原来要等 180 s 才交回主循环。"""

from pathlib import Path

import pytest

FIX = Path(__file__).parent / "fixtures" / "exam"


@pytest.mark.fixtures
def test_comm_error_dialog_on_real_exam_frames():
    from hiro.exec import exam

    import cv2

    kicked = cv2.imread(str(FIX / "tower-comm-kicked-mac-20261208.jpg"))
    normal = cv2.imread(str(FIX / "tower-exam-last-turn-mac-20261208.jpg"))
    assert kicked is not None and normal is not None
    assert exam._comm_error_dialog(kicked)
    assert not exam._comm_error_dialog(normal)


def test_handle_dialogs_hands_back_on_comm_error(monkeypatch):
    from hiro.exec import exam
    from hiro.loop.errors import HandBack

    monkeypatch.setattr(exam, "_comm_error_dialog", lambda img: True)
    monkeypatch.setattr(exam, "_deck_list_open", lambda img: pytest.fail("通信エラー 时不该再往下判"))
    with pytest.raises(HandBack) as e:
        exam._handle_dialogs(object())
    assert e.value.kind == "comm_error"


def test_comm_error_dialog_skips_ocr_without_dialog_header(monkeypatch):
    from hiro.exec import exam
    from hiro.vision import pages

    import numpy as np

    seen = []
    monkeypatch.setattr(pages, "dialog_header", lambda img: seen.append(img.shape))
    monkeypatch.setattr(pages, "read_dialog", lambda img: pytest.fail("没有弹窗标题条时不该读字"))
    assert not exam._comm_error_dialog(np.zeros((1280, 720, 3), np.uint8))
    assert seen == [(1280, 720, 3)]  # 截图照常走像素判
    assert not exam._comm_error_dialog("img")  # 不是截图（测试替身）：不判


# ---------------------------------------------------------------- N342：日期切换 / 数据更新框
# 12-15 Windows N.I.A MASTER（job 324e）：nia-mid2 最后一回合游戏推送数据更新，弹「データ更新 / データ更新があります。/ タイトルへ」，
# 考试循环读到了却不处理，等满 EXAM_STALL_S（180 s）才交回主循环，主循环的日切换处理点タイトルへ 回首页续跑。


@pytest.mark.fixtures
def test_forced_title_dialog_on_real_exam_frames():
    from hiro.exec import exam

    import cv2

    update = cv2.imread(str(FIX / "nia-data-update-win-20261215.jpg"))
    kicked = cv2.imread(str(FIX / "tower-comm-kicked-mac-20261208.jpg"))
    normal = cv2.imread(str(FIX / "tower-exam-last-turn-mac-20261208.jpg"))
    assert update is not None and kicked is not None and normal is not None
    assert exam._forced_title_dialog(update)
    assert not exam._comm_error_dialog(update)  # 不是通信エラー：交回的类别不同
    assert not exam._forced_title_dialog(kicked)  # 通信エラー 框也有「タイトルへ」，但标题不是日期切换 / 数据更新
    assert not exam._forced_title_dialog(normal)


@pytest.mark.parametrize("title", ["データ更新", "日付変更"])
def test_forced_title_dialog_reads_title(monkeypatch, title):
    from hiro.exec import exam
    from hiro.vision import pages

    import numpy as np

    monkeypatch.setattr(pages, "dialog_header", lambda img: (942, 1005))
    monkeypatch.setattr(pages, "read_dialog", lambda img: {"kind": "other", "title": title, "body": "タイトルへ"})
    assert exam._forced_title_dialog(np.zeros((1280, 720, 3), np.uint8))


def test_dialog_read_once_for_both_checks(monkeypatch):
    """通信エラー 和日期切换两项检查共用一次读字：同一帧上弹窗标题只 OCR 一次（考试里每拍都要判）。"""
    from hiro.exec import exam
    from hiro.vision import pages

    import numpy as np

    reads = []
    monkeypatch.setattr(pages, "dialog_header", lambda img: (942, 1005))
    monkeypatch.setattr(
        pages, "read_dialog", lambda img: reads.append(1) or {"kind": "turn_end", "title": "ターン終了確認"}
    )
    img = np.zeros((1280, 720, 3), np.uint8)
    assert not exam._comm_error_dialog(img)
    assert not exam._forced_title_dialog(img)
    assert reads == [1]
    assert not exam._comm_error_dialog(np.zeros((1280, 720, 3), np.uint8))  # 换一帧重新读
    assert reads == [1, 1]


def test_handle_dialogs_hands_back_on_forced_title(monkeypatch):
    from hiro.exec import exam
    from hiro.loop.errors import HandBack

    monkeypatch.setattr(exam, "_comm_error_dialog", lambda img: False)
    monkeypatch.setattr(exam, "_forced_title_dialog", lambda img: True)
    monkeypatch.setattr(exam, "_deck_list_open", lambda img: pytest.fail("日期切换框时不该再往下判"))
    with pytest.raises(HandBack) as e:
        exam._handle_dialogs(object())
    assert e.value.kind == "forced_title"
    assert e.value.kind != "exam_stall"  # 不占「考试没有进展」的停机次数（交回各类分开计数）
