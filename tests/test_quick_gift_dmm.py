"""12-08 筱泽広选拔（DMM）：第 1 天选了差し入れ，GIFT 页 181 秒没有操作停机。

快速判页认礼物箱要先认出左上「差し入れ」标签（灰度模板），阈值 0.9；DMM 小窗口截图放大后这个分数恒为 0.866–0.876
（本机 14 局 DMM trace 全部如此；MuMu 0.93–0.97），点礼物袋那条路在 DMM 上从来没生效，一直靠 LLM 兜底点过去，
这次兜底超时就停了。本机 9019 张竖屏帧里这个分数不是 ≤ 0.6 就是 ≥ 0.87，中间没有。

DMM 上分数偏低来自渲染（单纯 720→547→720 缩放只降到 0.96），合成图复现不了，这里把标签分数固定成实测值；
真实帧另见 GIFT_FRAMES。"""

import os

from hiro.vision import quick as q

import cv2
import numpy as np
import pytest

DMM_LABEL_SCORE = 0.871  # 20261208-155738-ea2d 第 63–155 帧（GIFT 页）实测


@pytest.fixture(autouse=True)
def _no_ocr(monkeypatch):
    """不是礼物箱时 quick_page 会往下走到要局部 OCR 的分支：CI 和工作树里没有 OCR 模型，这里一律当读不到字。"""
    import hiro.vision.ocr

    monkeypatch.setattr(hiro.vision.ocr, "ocr", lambda crop, scale=2: [])


def _gift_box_frame():
    """礼物箱：灰底上一个高饱和高亮的礼物袋（read_gift 取最大的彩色连通块）。"""
    img = np.full((1280, 720, 3), 110, np.uint8)
    cv2.circle(img, (468, 985), 40, (0, 0, 255), -1)
    return img


def test_dmm_gift_label_score_still_taps_bag(monkeypatch):
    real = q._score
    monkeypatch.setattr(
        q, "_score", lambda gray, name: DMM_LABEL_SCORE if name == "quick_gift_label" else real(gray, name)
    )
    r = q.quick_page(_gift_box_frame())
    assert r is not None and r["page"] == "GIFT"
    x, y = r["tap"]
    assert abs(x - 468) <= 3 and abs(y - 985) <= 3


def test_no_gift_label_not_gift(monkeypatch):
    """没有「差し入れ」标签（本机帧最高 0.6）：同一个彩色块不当礼物袋点。"""
    real = q._score
    monkeypatch.setattr(q, "_score", lambda gray, name: 0.6 if name == "quick_gift_label" else real(gray, name))
    r = q.quick_page(_gift_box_frame())
    assert r is None or r["page"] != "GIFT"


def _dmm_scores(monkeypatch, **fixed):
    real = q._score
    fixed = {"quick_gift_label": DMM_LABEL_SCORE, **fixed}
    monkeypatch.setattr(q, "_score", lambda gray, name: fixed[name] if name in fixed else real(gray, name))


def test_dmm_drink_gain_effect_not_tapped(monkeypatch):
    """袋子打开后的「Pドリンク獲得」光效：DMM 上这个模板分数 0.74–0.78（152 帧；MuMu 0.93–1.0，别的画面 ≤ 0.57）。
    认不出时光效是最大的彩色块，会被当礼物袋点到淡入中的选饮料弹窗上。"""
    _dmm_scores(monkeypatch, quick_drink_gain=0.76)
    r = q.quick_page(_gift_box_frame())
    assert r is not None and r["page"] == "TRANSITION" and r["fields"]["kind"] == "gift_effect" and r["tap"] is None


def test_gift_label_with_bottom_bubble_not_bag(monkeypatch):
    """礼物流程里底部弹出消息气泡（「…にチェンジしました」）：卡图是最大的彩色块，不当礼物袋点（本机 2 帧）。"""
    _dmm_scores(monkeypatch)
    img = _gift_box_frame()
    img[1000:1080, :] = 255  # 底部白色气泡
    r = q.quick_page(img)
    assert r is None or r["page"] != "GIFT"


@pytest.mark.synthetic  # 不读 tests/fixtures，由 GIFT_FRAMES 决定跑不跑
def test_real_dmm_gift_frames():
    """实机帧（私有，不进仓库）：GIFT_FRAMES 指向 20261208-155738-ea2d 的 frames 目录。"""
    d = os.environ.get("GIFT_FRAMES")
    if not d:
        pytest.skip("要 GIFT_FRAMES 指向 20261208-155738-ea2d 的 frames 目录")
    for name in ("00064", "00100", "00155"):
        img = cv2.resize(cv2.imread(os.path.join(d, name + ".jpg")), (720, 1280))
        r = q.quick_page(img)
        assert r is not None and r["page"] == "GIFT" and r["tap"] is not None, name
