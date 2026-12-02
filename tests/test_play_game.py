"""整局脚本：从开始确认页读选拔回忆数值（第十六局实机帧：1670 / 1828 / 1011）。"""

import sys
from pathlib import Path

import cv2
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))


@pytest.mark.lowres_sample(
    "开始确认页样例 start-confirm-q16 是 540x960 截图；DMM 实机同一页（start-confirm-dmm1，1081x1921）在 DMM 回归集里两种 OCR 都过"
)
def test_parse_memory_real_frame():
    from hiro.produce.ops import ocr_boxes

    from play_game import parse_memory

    img = cv2.resize(cv2.imread(str(Path(__file__).parent / "fixtures/start-confirm-q16.png")), (720, 1280))
    assert parse_memory(ocr_boxes(img)) == (1670, 1828, 1011)


def test_parse_memory_img_strips_attr_icons():
    """DMM 版（Windows，RapidOCR）：属性图标读成数字 91459 / と2336 / 89865，旧读法只认出一个数、本战没开。
    数字框左端有彩色图标就裁掉再读；MuMu 第十六局帧在 RapidOCR 下也靠这一步读出来。"""
    from hiro.produce.ops import ocr_boxes

    import pytest
    from play_game import parse_memory_img

    for name, want in (("start-confirm-dmm1.png", (1459, 2336, 865)), ("start-confirm-q16.png", (1670, 1828, 1011))):
        f = Path(__file__).parent / "fixtures" / name
        if not f.exists():
            pytest.skip(f"需要实机截图 {f}")
        img = cv2.resize(cv2.imread(str(f)), (720, 1280))
        assert parse_memory_img(img, ocr_boxes(img), ocr_boxes) == want


def test_icon_right_edge_synthetic():
    import numpy as np
    from play_game import icon_right_edge

    img = np.full((60, 200, 3), 40, np.uint8)
    img[10:50, 20:50] = (60, 60, 230)  # 红色实心块（图标）
    img[15:45, 60:70] = 255  # 白色数字笔画
    assert icon_right_edge(img, (15, 5, 150, 55)) == 50
    assert icon_right_edge(img, (55, 5, 150, 55)) is None  # 框从数字开始：没有图标


def test_parse_memory_img_splits_merged_wide_box_and_ignores_percent():
    import numpy as np
    from play_game import parse_memory_img

    img = np.full((1280, 720, 3), 40, np.uint8)
    # 三个属性图标（左到右：x 356..386, 468..498, 590..622）
    img[478:508, 356:386] = (120, 60, 230)
    img[478:508, 468:498] = (230, 140, 40)
    img[478:508, 590:622] = (40, 180, 240)
    # 25.1% 前的小箭头
    img[510:530, 359:371] = (180, 80, 220)

    def fake_ocr(crop):
        w = crop.shape[1] // 2
        if 60 <= w <= 85:
            # 第一段（954）和第三段（1407）宽度接近，用像素均值区分
            if crop[:, :, 0].mean() > 39:
                return [("954", 0.99, (0, 0, w, 30))]
            return [("1407", 0.99, (0, 0, w, 30))]
        if w > 85:
            return [("2376", 0.99, (0, 0, w, 30))]
        return []

    # 在 468..498 放一点像素特征以区分第一段和第三段，或者用不同的图像特征
    img[478:508, 387:457] = (45, 40, 40)  # 第一段均值略高
    img[478:508, 623:700] = (35, 40, 40)  # 第三段均值略低
    boxes = [
        ("县954", 0.8, (356, 477, 457, 511)),
        ("23761407", 0.99, (461, 477, 700, 509)),
        ("25.1%", 0.99, (353, 508, 447, 533)),
    ]
    assert parse_memory_img(img, boxes, fake_ocr) == (954, 2376, 1407)

    # 反例：缺少第三个数字时安全返回 None
    img_incomplete = img.copy()
    img_incomplete[478:508, 590:622] = 40  # 只有 2 个图标
    boxes_incomplete = [
        ("县954", 0.8, (356, 477, 457, 511)),
        ("2376", 0.99, (461, 477, 580, 509)),
    ]
    assert parse_memory_img(img_incomplete, boxes_incomplete, lambda c: [("954", 0.9, (0, 0, 50, 20))]) is None


def test_home_move_confirm_variants():
    """第十八局：标题读不全、按钮读成「→OK」也要认出「ホーム移動確認」。"""
    from hiro.loop.resume_rules import is_home_move_confirm

    assert is_home_move_confirm(["ホーム移動確認", "閉じる", "→OK"])
    assert is_home_move_confirm(["ホームに移動しますか？", "※ホームに移動後は「プロデュース > 本戦」から開始す"])
    assert not is_home_move_confirm(["開始確認", "本戦へ"])


def test_vote_memory_needs_agreement():
    from play_game import vote_memory

    assert vote_memory([(1434, 2296, 1179), (1454, 2296, 1179), (1434, 2296, 1179)]) == (1434, 2296, 1179)
    assert vote_memory([(1434, 2296, 1179)]) is None
    assert vote_memory([(1434, 2296, 1179), (1454, 2290, 1179)]) is None


def test_memory_value_seen_tolerates_one_digit_confusion():
    """第十八局：开始确认页 1434 被 OCR 读成「⑨1454」，核对要放行；差两位或无关数字不放行。"""
    from hiro.produce.memory_select import memory_value_seen

    page = "Pアイドル設定⑨145445.5%229644.4%Q2117941.3%"
    assert memory_value_seen("1434", page) and memory_value_seen("2296", page) and memory_value_seen("1179", page)
    assert not memory_value_seen("1510", page) and not memory_value_seen("1424", "x1454x")


def test_child_env_keeps_caller_pythonpath(monkeypatch):
    """GKMS 第四局：PYTHONPATH 被覆盖成 src，插件 hiro_gkms_advisor 在本战考试导入失败。src 放最前，原有路径保留。"""
    import os

    import play_game

    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(["/x/plugins", "/y"]))
    parts = play_game.child_env()["PYTHONPATH"].split(os.pathsep)
    assert parts == [str(play_game.ROOT / "src"), "/x/plugins", "/y"]
    monkeypatch.delenv("PYTHONPATH")
    assert play_game.child_env()["PYTHONPATH"] == str(play_game.ROOT / "src")


def test_trace_prefix_shared_with_audit(monkeypatch, tmp_path):
    """trace 前缀：play_game 起名和 blunders 找段用同一个 HIRO_TRACE_PREFIX；不设就都不带前缀。"""
    import importlib

    import tools.audit.blunders as B
    import tools.play_game as pg

    monkeypatch.delenv("HIRO_TRACE_PREFIX", raising=False)
    assert pg._prefix() == ""
    monkeypatch.setenv("HIRO_TRACE_PREFIX", "lead35")
    assert pg._prefix() == "lead35-"
    monkeypatch.setenv("HIRO_TRACE_PREFIX", "")
    B = importlib.reload(B)
    assert B.PREFIX == ""
