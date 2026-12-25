"""换卡阶段 1 按列找候选角标（纯逻辑，不要参考截图；test_card_ops.py 整个文件要 kaa_refs 截图，本机 / CI 都跳过）。"""

from types import SimpleNamespace

from hiro.produce import card_ops


def test_stage1_mark_four_candidates():
    """12-09 job 2cf0（千奈 H.I.F 本战前授業セレクトチェンジ）：候选 4 张（第 4 张带「イベント」）时整排居中左移半列，
    角标在 144 / 283 / 421 / 560（实机帧量的）。原来只认 3 张的列位置 213 / 352 / 491，第 0 列找不到，空等 187s 停机。"""

    class M:
        def __init__(self, x):
            self.rect = SimpleNamespace(x1=x, y1=947, w=20, h=20)

    four = [M(560), M(144), M(421), M(283)]
    assert [card_ops._stage1_mark(four, i).rect.x1 for i in range(4)] == [144, 283, 421, 560]
    missing_left = [M(283), M(421), M(560)]  # 4 张里第 0 张角标漏检：不能把 283 当成第 0 张
    assert card_ops._stage1_mark(missing_left, 0) is None and card_ops._stage1_mark(missing_left, 1).rect.x1 == 283
    # 按识别给的卡面中心 x 找（识别：153 / 292 / 430 / 569）
    assert card_ops._stage1_mark(four, 0, x=153).rect.x1 == 144 and card_ops._stage1_mark(four, 3, x=569).rect.x1 == 560
    assert card_ops._stage1_mark(missing_left, 0, x=153) is None  # 那一张角标没找到：等下一帧，不点旁边那张


def test_stage1_mark_three_candidates_unchanged():
    """3 张候选（KAA 参考图）照旧：213 / 352 / 491；第 0 张漏检不错位。"""

    class M:
        def __init__(self, x):
            self.rect = SimpleNamespace(x1=x, y1=946, w=20, h=20)

    full = [M(491), M(213), M(352)]
    assert [card_ops._stage1_mark(full, i).rect.x1 for i in range(3)] == [213, 352, 491]
    missing_left = [M(352), M(491)]
    assert card_ops._stage1_mark(missing_left, 1).rect.x1 == 352 and card_ops._stage1_mark(missing_left, 0) is None
    # qualify6 r2 #29：识别多读的那张中心在两列之间（310），按最近的列（中心 362）
    assert card_ops._stage1_mark(full, 1, x=310).rect.x1 == 352


def test_stage1_ignores_stray_marks_off_the_row():
    """实机帧上卡面图案偶尔在别的高度也匹配到角标（12-09 023a r2 #168：y=886 的 306；mao4 #248：y=923 的 357），
    不能因此认不出这一排、也不能把它当成一列。"""

    class M:
        def __init__(self, x, y=947):
            self.rect = SimpleNamespace(x1=x, y1=y, w=20, h=20)

    a = [M(213, 946), M(306, 886), M(352), M(490, 945)]
    assert [card_ops._stage1_mark(a, i).rect.x1 for i in range(3)] == [213, 352, 490]
    b = [M(214), M(352), M(357, 923), M(491)]
    assert [card_ops._stage1_mark(b, i).rect.x1 for i in range(3)] == [214, 352, 491]


def test_stage1_stray_mark_at_far_edge_is_not_a_fifth_column():
    """复审 #2：没见过 5 张候选；3 张加一个同高、在最右边的误检（640），不能判成 5 张让按序号点错位（第 1 张点到第 0 张）。"""

    class M:
        def __init__(self, x):
            self.rect = SimpleNamespace(x1=x, y1=947, w=20, h=20)

    row = [M(213), M(352), M(491), M(640)]
    assert [card_ops._stage1_mark(row, i).rect.x1 for i in range(3)] == [213, 352, 491]
