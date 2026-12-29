"""#425 × #386 合并事故：#386 把 read_support_list 拆成 support_list_meta / support_list_cards，#425 的「編成中」标记那行
（badges = … for t, b in texts）被合进了没有 texts 的 support_list_cards，main 上扫支援卡列表直接 NameError。"""

import numpy as np


def test_read_support_list_runs_with_given_boxes():
    from hiro.vision import support_screens as ss

    img = np.full((1280, 720, 3), 40, np.uint8)
    boxes = [("1/2", (330, 520, 390, 545)), ("決定", (460, 1140, 540, 1175)), ("編成中", (150, 600, 200, 620))]
    r = ss.read_support_list(img, boxes)
    assert r is not None and r["page"] == 1 and r["pages"] == 2 and isinstance(r["cards"], list)


def test_support_list_cards_without_texts():
    """流水线（HIRO_SCAN_PIPELINE）那条路只给图：不带文字时照常认卡，只是没有「編成中」标记。"""
    from hiro.vision import support_screens as ss

    assert ss.support_list_cards(np.full((1280, 720, 3), 40, np.uint8)) == []
