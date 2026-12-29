"""场景分类回归：文件名 <帧号>-<期望场景>.jpg，期望场景已人工核对。"""

from pathlib import Path

import hiro  # noqa: F401
from hiro.vision.offline import load
from hiro.vision.scene import classify_current

import cv2
import pytest

FIX = Path(__file__).with_name("fixtures") / "scenes"
NEEDS_SIGNATURE = {
    "00041-ACTION_SELECT"
}  # 选行动页淡入（按钮、P手帳 标签半透明）：KAA 与像素兜底都判不出，靠页面签名（界面 Sprite）
# 期望之外也算对的场景。00265 是外出事件里角色说话的帧（说话人「広」+ 台词）：Apple Vision 走模板给 IDLE，SIMD / RapidOCR
# 走页面 OCR 认成事件对话、给 commu。IDLE 和 commu 都在 hiro.runtime.play.ADVANCE_PAGES，执行一样是点一下推进
ALSO_OK = {"00265-IDLE": {"commu"}}


def _cases():
    return [
        pytest.param(p, marks=pytest.mark.user_assets("sprites")) if p.stem in NEEDS_SIGNATURE else p
        for p in sorted(FIX.glob("*.jpg"))
    ]


@pytest.mark.parametrize("path", _cases(), ids=lambda p: p.stem)
def test_scene(path: Path):
    load(cv2.imread(str(path)))
    want = path.stem.split("-", 1)[1]
    assert classify_current().scene in {want} | ALSO_OK.get(path.stem, set())
