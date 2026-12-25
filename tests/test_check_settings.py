"""开局前设置检查：读 5 个开关（改之前全 OFF / 改之后全 ON，实机截图）。"""

import sys
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
FIX = Path(__file__).parent / "fixtures/settings"


def _read(name):
    # 原来先 importorskip("kotonebot")：去 KAA 后 OCR 走 hiro.vision.ocr，不再要 kotonebot。还装着旧 kotonebot 的机器上
    # （Mac）它导入时抛 AttributeError（ctypes.WinDLL）而不是 ImportError，跳不过去、整条失败；没装的机器又一直被跳过、等于没测。
    # 没装 play 组时由 conftest 按 hiro.produce 自动跳过
    from hiro.produce.ops import ocr_boxes

    from check_settings import read_toggles

    img = cv2.resize(cv2.imread(str(FIX / name)), (720, 1280))
    return read_toggles(ocr_boxes(img))


def test_after_all_on():
    a, b = _read("after-01-commu.png"), _read("after-02-skip.png")
    merged = {k: a[k] or b[k] for k in a}
    assert set(merged.values()) == {"ON"}, merged


def test_before_skip_section_off():
    r = _read("03-produce-01.png")
    assert r["支援事件剧情跳过"] == "OFF" and r["开始说明剧情跳过"] == "OFF" and r["親愛度映像跳过"] == "OFF", r
