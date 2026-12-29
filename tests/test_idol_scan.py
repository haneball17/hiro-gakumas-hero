"""偶像卡库存扫描（hiro.produce.idol_scan）：读一览页顶部、逐格点卡、滑到底去重、最后点「<<」不点決定。"""

from hiro.produce import idol_scan as m


def head(title, chara, rarity="SSR", plan="ロジック", effect="好印象"):
    return [(title, (150, 25, 320, 55)), (rarity, (60, 45, 110, 72)), (chara, (150, 60, 320, 88)),
            (plan, (610, 78, 690, 100)), ("おすすめ効果", (500, 108, 650, 130)), (effect, (540, 150, 650, 178))]  # fmt: skip


def test_read_header():
    got = m.read_header(head("世界一可愛い私", "藤田 ことね"))
    assert got == {
        "title": "世界一可愛い私",
        "character": "藤田ことね",
        "rarity": "SSR",
        "plan": "logic",
        "effect": "好印象",
    }
    assert m.read_header([("L", (640, 80, 660, 95)), ("L", (660, 80, 680, 95))]) is None  # 详情页的单字图标
    assert m.read_header([("世界一可愛い私", (150, 25, 320, 55))]) is None  # 只有卡名没有角色：不猜
    # 11-25 DMM：扫到最后读出「【rr】LL」：没有プラン也没有稀有度的不是卡的详情
    assert m.read_header([("rr", (150, 25, 320, 55)), ("LL", (150, 60, 320, 88))]) is None
    # 11-28：卡名只有一个字（【標】有村麻央、【め】篠澤広）也要认，单个英文字母（「L」图标）照旧不算
    assert m.read_header(head("標", "有村 麻央"))["title"] == "標"
    assert m.read_header(head("め", "篠澤 広"))["character"] == "篠澤広"
    assert m.read_header(head("L", "有村 麻央")) is None
    # R 卡稀有度常读不到：有プラン就算
    assert m.read_header(head("学園生活", "篠澤 広", rarity=""))["plan"] == "logic"


def test_scan_dedupes_until_two_idle_screens_then_backs_out():
    cards = [("A卡", "有村麻央"), ("B卡", "姫崎莉波"), ("C卡", "葛城リーリヤ")]
    state = {"screen": 0, "last": None}
    taps, swipes = [], []

    def tap(x, y):
        taps.append((x, y))
        if (x, y) != m.BACK:
            # 第 0 屏：前 3 格是三张卡，其余格重复第 3 张；之后的屏都是已见过的卡
            i = m.COL_X.index(x) + 4 * m.ROW_Y.index(y)
            state["last"] = cards[min(i, 2)] if state["screen"] == 0 else cards[i % 3]

    def swipe(*a):
        swipes.append(a)
        state["screen"] += 1

    out = m.scan(
        lambda: None, tap, swipe, lambda img: head(*state["last"]) if state["last"] else [], sleep=lambda s: None
    )
    assert [c["title"] for c in out["idols"]] == ["A卡", "B卡", "C卡"] and out["complete"] is True
    assert taps[-1] == m.BACK and len(swipes) == 2  # 第 1、2 屏没有新卡：两次空屏就停，不再滑


def test_swipe_stays_inside_the_grid_and_overlaps():
    """11-23 实测：原来的滑动起点 (360,1000) 压在「プラン ALL」筛选按钮上，列表不动，只读到第一屏 8 张就当成到底。
    滑动要在卡片网格里（避开 y≈975–1025、x≥205 的筛选按钮），而且一次挪动（实测约为手指距离的 1.5 倍）小于点击覆盖的高度，屏与屏有重叠。"""
    x1, y1, _x2, y2 = m.SWIPE
    in_filter_bar = 205 <= x1 <= 695 and 975 <= y1 <= 1025
    assert not in_filter_bar and m.GRID_TOP < y2 < y1 < m.GRID_BOTTOM
    assert (y1 - y2) * 1.5 < (m.ROW_Y[-1] - m.ROW_Y[0])


def test_attach_ids_matches_fullwidth_punctuation(monkeypatch):
    """主数据卡名是全角「！」（Yellow Big Bang！），OCR 读成半角「!」：全角半角统一后要对上。"""

    class Cat:
        def rows_merged(self, table):
            if table == "Character":
                return [{"id": "fktn", "lastName": "藤田", "firstName": "ことね"}]
            return [{"id": "i_card-fktn-3-001", "name": "Yellow Big Bang！", "characterId": "fktn"},
                    {"id": "i_card-fktn-3-006", "name": "White Night! White Wish!", "characterId": "fktn"}]  # fmt: skip

    monkeypatch.setattr("hiro.state.context.catalog", lambda: Cat())
    inv = {"idols": [{"title": "Yellow Big Bang!", "character": "藤田ことね"},
                     {"title": "White Night! White Wish!", "character": "藤田ことね"}]}  # fmt: skip
    got = m.attach_ids(inv)["idols"]
    assert [c["idol_card_id"] for c in got] == ["i_card-fktn-3-001", "i_card-fktn-3-006"]


class _IdolCat:
    def rows_merged(self, table):
        if table == "Character":
            return [
                {"id": "fktn", "lastName": "藤田", "firstName": "ことね"},
                {"id": "ttmr", "lastName": "月村", "firstName": "手毬"},
            ]
        return [{"id": "i_card-fktn-2-000", "name": "カワイイ♡はじめました", "characterId": "fktn", "rarity": "IdolCardRarity_Sr"},
                {"id": "i_card-ttmr-1-000", "name": "学園生活", "characterId": "ttmr", "rarity": "IdolCardRarity_R"}]  # fmt: skip


def test_attach_ids_matches_heart_variants(monkeypatch):
    """主数据「カワイイ♡はじめました」，OCR 读成实心「♥」。"""
    monkeypatch.setattr("hiro.state.context.catalog", lambda: _IdolCat())
    got = m.attach_ids({"idols": [{"title": "カワイイ♥はじめました", "character": "藤田ことね", "rarity": "SR"}]})[
        "idols"
    ]
    assert got[0]["idol_card_id"] == "i_card-fktn-2-000"


def test_attach_ids_matches_hime_variant(monkeypatch):
    """12-10 Windows 一键全收集：角色名「姫崎莉波」OCR 读成中文字形「姬崎莉波」，没对上编号（入库又和上次带编号的那条并存）。"""

    class Cat:
        def rows_merged(self, table):
            if table == "Character":
                return [{"id": "hrnm", "lastName": "姫崎", "firstName": "莉波"}]
            return [
                {
                    "id": "i_card-hrnm-2-000",
                    "name": "『私らしさ』のはじまり",
                    "characterId": "hrnm",
                    "rarity": "IdolCardRarity_Sr",
                }
            ]

    monkeypatch.setattr("hiro.state.context.catalog", lambda: Cat())
    got = m.attach_ids({"idols": [{"title": "『私らしさ』のはじまり", "character": "姬崎莉波", "rarity": None}]})[
        "idols"
    ]
    assert got[0]["idol_card_id"] == "i_card-hrnm-2-000" and got[0]["rarity"] == "SR"


def test_attach_ids_fills_rarity_from_master(monkeypatch):
    """稀有度 OCR 常读不到（R 卡的「学園生活」几乎全空）：对上 id 后按主数据补；读到了的不改。"""
    monkeypatch.setattr("hiro.state.context.catalog", lambda: _IdolCat())
    got = m.attach_ids({"idols": [{"title": "学園生活", "character": "月村手毬", "rarity": None},
                                  {"title": "カワイイ♡はじめました", "character": "藤田ことね", "rarity": "SR"}]})["idols"]  # fmt: skip
    assert [c["rarity"] for c in got] == ["R", "SR"]


def test_import_reattaches_missing_idol_ids(monkeypatch):
    """入库时再对一次主数据：旧扫描（id 空、稀有度空）重新导入就能补上，不用重扫。"""
    from hiro.cli.cmd_info import normalize_idols

    monkeypatch.setattr("hiro.state.context.catalog", lambda: _IdolCat())
    rows = normalize_idols(
        {"idols": [{"title": "学園生活", "character": "月村手毬", "rarity": None, "idol_card_id": None}]}
    )
    assert (rows[0]["id"], rows[0]["rarity"]) == ("i_card-ttmr-1-000", "R")


def test_import_retries_memory_card_name(monkeypatch):
    """回忆扫描时卡名没对上（card 为空、只有 card_text），入库时按卡名再对一次。"""
    from hiro.cli.cmd_info import normalize_memories

    monkeypatch.setattr(
        "hiro.vision.deck.card_from_name",
        lambda t, candidates=None, allow_prefix=False: (  # 入库时开着丢尾字兜底（终审 I8）
            {"card_id": "p_card-02-act-3_001", "name": "200%スマイル", "upgrade": 1} if t == "200％スマイル＋" else None
        ),
    )
    rows = normalize_memories({"entries": [{"card": None, "card_text": "200％スマイル＋", "stats": {}}]})
    assert (rows[0]["card_id"], rows[0]["card"]) == ("p_card-02-act-3_001", "200%スマイル")


def test_page_seen_ignores_notice_back_button():
    """G1 第 3 轮：「お知らせ」详情框的「一覧に戻る」不算详情页的「一覧」。"""
    notice = [("お知らせ", (40, 90, 200, 130)), ("一覧に戻る", (60, 1110, 220, 1150))]
    assert not m.page_seen(None, lambda img: notice, m.DETAIL_MARKS)
    assert m.page_seen(None, lambda img: [("一覧", (40, 860, 110, 900))], m.DETAIL_MARKS)


def test_close_info_popups_closes_late_notice_then_waits_for_quiet():
    """回首页后公告晚一拍才弹：第一眼干净、第二眼有框 → 点「閉じる」，之后连着两眼干净才收手。"""
    home = [("ホーム", (300, 1180, 420, 1220))]
    notice = [
        ("お知らせ", (40, 90, 200, 130)),
        ("一覧に戻る", (60, 1110, 220, 1150)),
        ("閉じる", (300, 1180, 420, 1220)),
    ]
    screens = iter([home, notice, home, home, home])
    taps = []
    n = m.close_info_popups(lambda: next(screens), lambda x, y: taps.append((x, y)), lambda s: s, sleep=lambda s: None)
    assert n == 1 and taps == [(360, 1200)]


def test_close_info_popups_never_touches_jewel_confirm():
    jewel = [("ジュエルを消費して回復しますか", (40, 500, 680, 540)), ("回復する", (420, 1180, 600, 1220))]
    taps = []
    n = m.close_info_popups(lambda: jewel, lambda x, y: taps.append((x, y)), lambda s: s, sleep=lambda s: None)
    assert n == 0 and taps == []


def test_scan_retries_swipe_when_list_did_not_move():
    """11-28 DMM：滑动没生效（列表没动），原来两屏没新卡就当成到底，99 张只扫了 28 张。滑完画面没动要再滑。"""
    import numpy as np

    pages = [[("A卡", "有村麻央")], [("B卡", "姫崎莉波")]]
    state = {"page": 0, "last": None, "drops": 1, "swipes": 0}

    def shoot():
        img = np.zeros((1280, 720, 3), np.uint8)
        img[m.GRID_TOP : m.GRID_BOTTOM] = 40 * state["page"] + 10
        return img

    def tap(x, y):
        if (x, y) != m.BACK:
            state["last"] = pages[min(state["page"], 1)][0]

    def swipe(*a):
        state["swipes"] += 1
        if state["drops"]:  # 第一次滑没生效
            state["drops"] -= 1
            return
        state["page"] = min(state["page"] + 1, 1)

    out = m.scan(shoot, tap, swipe, lambda img: head(*state["last"]) if state["last"] else [], sleep=lambda s: None)
    assert [c["title"] for c in out["idols"]] == ["A卡", "B卡"] and out["complete"] is True


def test_scan_stops_when_list_cannot_move():
    import numpy as np

    swipes = []
    out = m.scan(lambda: np.zeros((1280, 720, 3), np.uint8), lambda x, y: None, lambda *a: swipes.append(a),
                 lambda img: head("A卡", "有村麻央"), sleep=lambda s: None)  # fmt: skip
    assert out["complete"] is True and len(swipes) == 1 + m.SWIPE_RETRIES  # 滑了又滑都不动：到底


def test_scan_stops_when_list_lost(monkeypatch):
    """N203（12-03 Mac 一键全收集）：读完第 1 张后画面回到首页，scan 继续按网格坐标盲点，点开了活动页、又差点点进培育。
    N212 起每次点击前核还在不在一览；不在就停（ListLost），不再盲点，已读到的卡带在异常里。"""
    monkeypatch.setenv(
        "HIRO_SCAN_PIPELINE", "0"
    )  # 假 OCR 按点击次数给读数，只对同步逐张读成立；流水线那条路见 tests/test_scan_pipeline.py 的偶像卡用例
    import pytest

    taps = []
    states = iter([True, False])  # 第 1 下前还在一览，第 2 下前已经离开

    def tap(x, y):
        taps.append((x, y))

    ocr = lambda img: head("A卡", "有村麻央") if len(taps) == 1 else []  # noqa: E731
    with pytest.raises(m.ListLost) as e:
        m.scan(lambda: None, tap, lambda *a: None, ocr, sleep=lambda s: None, on_list=lambda img: next(states))
    assert len(taps) == 1  # 离开一览后第一下就不点
    assert [c["title"] for c in e.value.partial["idols"]] == ["A卡"]


def test_scan_keeps_going_when_still_on_list(monkeypatch):
    monkeypatch.setenv(
        "HIRO_SCAN_PIPELINE", "0"
    )  # 假 OCR 按点击次数给读数，只对同步逐张读成立；流水线那条路见 tests/test_scan_pipeline.py 的偶像卡用例
    taps = []
    ocr = lambda img: head("A卡", "有村麻央") if len(taps) == 1 else []  # noqa: E731
    out = m.scan(lambda: None, lambda x, y: taps.append((x, y)), lambda *a: None, ocr, sleep=lambda s: None,
                 on_list=lambda img: True)  # fmt: skip
    assert [c["title"] for c in out["idols"]] == ["A卡"]


def test_scan_last_tap_leaves_list_is_not_reported_complete(monkeypatch):
    """一屏最后一下点完画面已经离开一览（读不到卡头就 continue）：屏末先核，抛 ListLost，不点 BACK、不报完整（CodeRabbit #367）。"""
    monkeypatch.setenv(
        "HIRO_SCAN_PIPELINE", "0"
    )  # 假 OCR 按点击次数给读数，只对同步逐张读成立；流水线那条路见 tests/test_scan_pipeline.py 的偶像卡用例
    import pytest

    cells = len(m.ROW_Y) * len(m.COL_X)
    taps = []
    ocr = lambda img: head("A卡", "有村麻央") if len(taps) == 1 else []  # noqa: E731
    with pytest.raises(m.ListLost) as e:
        m.scan(lambda: None, lambda x, y: taps.append((x, y)), lambda *a: None, ocr, sleep=lambda s: None,
               on_list=lambda img: len(taps) < cells)  # fmt: skip
    assert len(taps) == cells and m.BACK not in taps
    assert e.value.partial["complete"] is False and [c["title"] for c in e.value.partial["idols"]] == ["A卡"]


def test_scan_leaving_list_during_swipe_does_not_tap_back():
    """滑动时离开了一览（网格看起来没动 = 滑不动）：不当成到底、不盲点 BACK，抛 ListLost。"""
    import numpy as np
    import pytest

    taps, swipes = [], []
    with pytest.raises(m.ListLost):
        m.scan(lambda: np.zeros((1280, 720, 3), np.uint8), lambda x, y: taps.append((x, y)),
               lambda *a: swipes.append(a), lambda img: head("A卡", "有村麻央"), sleep=lambda s: None,
               on_list=lambda img: not swipes)  # fmt: skip
    assert m.BACK not in taps and len(swipes) >= 1


class _HskiCat:
    def rows_merged(self, table):
        if table == "Character":
            return [{"id": "hski", "lastName": "花海", "firstName": "咲季"}]
        return [{"id": "i_card-hski-2-000", "name": "わたしが一番！", "characterId": "hski", "rarity": "IdolCardRarity_Sr"},
                {"id": "i_card-hski-1-000", "name": "学園生活", "characterId": "hski", "rarity": "IdolCardRarity_R"}]  # fmt: skip


def test_attach_ids_drops_same_card_read_twice(monkeypatch):
    """N254（12-06 Windows）：【わたしが一番!】一次读成「ー番」，按卡名原文去重两条都留下、又都对上同一张卡 → 只留一条，
    卡名和主数据一字不差的那条优先（哪怕后读到）。"""
    monkeypatch.setattr("hiro.state.context.catalog", lambda: _HskiCat())
    inv = {"idols": [{"title": "わたしがー番!", "character": "花海咲季", "rarity": None, "plan": "logic"},
                     {"title": "学園生活", "character": "花海咲季", "rarity": None},
                     {"title": "わたしが一番!", "character": "花海咲季", "rarity": "SR", "plan": "logic"}]}  # fmt: skip
    got = m.attach_ids(inv)["idols"]
    assert [c["idol_card_id"] for c in got] == ["i_card-hski-2-000", "i_card-hski-1-000"]
    assert got[0]["title"] == "わたしが一番!"


def test_dedupe_keeps_unmatched_and_first_of_equal():
    idols = [{"title": "A", "character": "x", "idol_card_id": "i1"}, {"title": "?", "character": "y", "idol_card_id": None},
             {"title": "A2", "character": "x", "idol_card_id": "i1"}, {"title": "?", "character": "y", "idol_card_id": None}]  # fmt: skip
    got = m.dedupe_ids(idols)
    assert [c["title"] for c in got] == ["A", "?", "?"]


def test_import_dedupes_old_scan_with_ids(monkeypatch):
    """N254 修之前的扫描结果（id 都有、同一张卡两条）入库时也只留一条。"""
    from hiro.cli.cmd_info import normalize_idols

    rows = normalize_idols({"idols": [
        {"title": "わたしがー番!", "character": "花海咲季", "rarity": "SR", "idol_card_id": "i_card-hski-2-000"},
        {"title": "わたしが一番!", "character": "花海咲季", "rarity": "SR", "idol_card_id": "i_card-hski-2-000"}]})  # fmt: skip
    assert [r["id"] for r in rows] == ["i_card-hski-2-000"]


def test_scan_log_fills_rarity_from_master(monkeypatch, caplog):
    """N254 附带：稀有度角标没读到时，进度日志按主数据补（12-06 Windows 96 张里 80 张日志写 None）；结果里的 rarity 不在扫描时改。"""
    monkeypatch.setattr("hiro.state.context.catalog", lambda: _HskiCat())
    texts = head("学園生活", "花海 咲季", rarity="")
    with caplog.at_level("INFO", logger="hiro.produce.idol_scan"):
        out = m.scan(
            lambda: None, lambda x, y: None, lambda *a: None, lambda img: texts, sleep=lambda s: None, max_screens=2
        )
    assert "【学園生活】花海咲季 R logic" in caplog.text
    assert out["idols"][0]["rarity"] is None


# ---------------------------------------------------------------- 每行只点一次、不点卡缝（12-09 提速探索）


def _list_frame(name):
    import os
    from pathlib import Path

    import cv2
    import pytest

    p = Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures")) / "idol_scan" / name
    if not p.exists():
        pytest.skip(f"需要实机截图 idol_scan/{name}")
    return cv2.resize(cv2.imread(str(p)), (720, 1280))


def test_tap_points_one_per_visible_card_row():
    """探索（12-09，Mac 2ebf）：每屏固定点 4 个高度 × 4 列 = 16 下（每下约 1.25 s），一屏只露出约 1.7 行，
    240 下只认出 74 张，69% 点在已读的卡或卡缝上。现在按像素找出露出来的卡片行，每行在露出部分的中间点一次。"""
    import pytest

    top = m.tap_points(_list_frame("list-top-20261204.jpg"))  # 行带 598–791、817–（被底部挡住）
    assert sorted({y for _, y in top}) == [pytest.approx(694, abs=6), pytest.approx(888, abs=6)]
    assert len(top) == 8 and {x for x, _ in top} == set(m.COL_X)
    scrolled = m.tap_points(
        _list_frame("list-scrolled1-win-dmm-20261206.jpg")
    )  # 行带 573–704（上沿被挡）、730–923、949–
    ys = sorted({y for _, y in scrolled})
    assert len(ys) == 2 and 590 < ys[0] < 704 and 730 < ys[1] < 923  # 底下只露 11 像素的那行不点
    for _, y in top + scrolled:
        assert m.GRID_TOP < y < m.GRID_BOTTOM


def test_tap_points_skip_empty_cells_in_last_row():
    """最后一行不满 4 张：空格（白底）不点。"""
    img = _list_frame("list-top-20261204.jpg").copy()
    img[598:800, 445 - 80 : 615 + 80] = 245  # 第一行右边两格抹成白底
    pts = m.tap_points(img)
    assert (445, pts[0][1]) not in pts and (615, pts[0][1]) not in pts
    assert (105, pts[0][1]) in pts


def test_tap_points_fall_back_to_fixed_grid_when_not_an_image():
    assert m.tap_points(None) == [(x, y) for y in m.ROW_Y for x in m.COL_X]


def _one_screen_list(flaky_first_read_of):
    """一屏 3 张卡（固定网格前 3 格），之后滑不动；flaky_first_read_of 那张卡第一次读卡头读不出（返回空），再点一次就正常。"""
    cards = [("A卡", "有村麻央"), ("B卡", "姫崎莉波"), ("C卡", "葛城リーリヤ")]
    state = {"last": None, "reads": {}}

    def tap(x, y):
        if (x, y) == m.BACK or y not in m.ROW_Y:
            return
        i = m.COL_X.index(x) + 4 * m.ROW_Y.index(y)
        state["last"] = cards[i] if i < 3 else None

    def shoot():
        return ("frame", state["last"])  # 不是图片：tap_points 退回固定 16 下；截图时就带上当前卡（流水线异步识别）

    def ocr(img):
        c = img[1] if isinstance(img, tuple) else None
        if c is None:
            return []
        n = state["reads"][c] = state["reads"].get(c, 0) + 1
        return [] if (c == flaky_first_read_of and n == 1) else head(*c)

    return shoot, tap, ocr


def test_scan_retaps_once_when_a_header_read_fails():
    """复核（12-09）：每屏只点一次后，约 40% 的卡全程只被点 1 次；那一下卡头读不出就漏卡、还报 complete。读不出就原位补点一次。"""
    shoot, tap, ocr = _one_screen_list(("B卡", "姫崎莉波"))
    out = m.scan(shoot, tap, lambda *a: None, ocr, sleep=lambda s: None, max_screens=1)
    assert "B卡" in [c["title"] for c in out["idols"]]


def test_batched_scan_retaps_once_when_a_header_read_fails(monkeypatch):
    monkeypatch.setenv("HIRO_SCAN_PIPELINE", "1")
    shoot, tap, ocr = _one_screen_list(("B卡", "姫崎莉波"))
    out = m.scan(shoot, tap, lambda *a: None, ocr, sleep=lambda s: None, max_screens=1, on_list=lambda img: True)
    assert "B卡" in [c["title"] for c in out["idols"]]
