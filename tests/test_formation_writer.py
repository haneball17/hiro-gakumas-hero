"""开局自动编成（produce.formation_writer）：修正计划、支援卡列表定位与改格流程、回忆按库存位置改格（假设备）。"""

from pathlib import Path

from hiro.produce import formation_writer as fw
from hiro.produce.formation_writer import FormationWriteError, fix_plan

import cv2
import pytest

FIX = Path(__file__).with_name("fixtures") / "support"


# ------------------------------------------------------------------ 修正计划


def test_fix_plan_keeps_present_cards_and_prefers_wrong_slots():
    assert fix_plan(["a", "b", "c"], ["a", "b", "c"]) == []
    assert fix_plan(["a", "x", "c"], ["c", "a", "b"]) == [(1, "b")]  # 只换不在方案里的那格，顺序不同不动
    assert fix_plan(["a", None, "x"], ["a", "b", "c"]) == [(2, "b"), (1, "c")]  # 先换认出来的错卡，再用认不出的格子
    with pytest.raises(FormationWriteError):
        fix_plan(["a", "b"], ["c", "d", "e"])


def test_fix_plan_counts_duplicate_cards():
    """N229（12-06 Mac 回忆编成 19：叶えたい夢 / トークタイム / トークタイム / 大声援）：方案只要一份トークタイム，
    多出来的那份算可换的格子，不再报「格子不够」。"""
    cur = ["men-1_009", "act-1_021", "act-1_021", "act-1_030"]
    want = ["men-1_024", "act-1_001", "act-1_021", "men-1_007"]
    moves = fix_plan(cur, want)
    assert sorted(i for i, _ in moves) == [0, 2, 3] and sorted(c for _, c in moves) == [
        "act-1_001",
        "men-1_007",
        "men-1_024",
    ]
    assert fix_plan(["a", "a"], ["a", "a"]) == []  # 方案本来就要两份：两格都留
    assert fix_plan(["a", "a", "b"], ["a", "b", "c"]) == [(1, "c")]


@pytest.mark.lowres_sample(
    "支援卡列表样例 list-01 是 540x960 截图；自动编成默认关，DMM 支援卡列表待编成库存扫描取实机帧补进回归集"
)
def test_find_support_tile_on_real_list_frame():
    from hiro.vision.support_screens import read_support_list

    r = read_support_list(cv2.imread(str(FIX / "list-01.png")))
    tile = fw.find_support_tile(r["cards"], "s_card-3-0021")  # さみだれ
    assert tile is not None and tile["center"] == [581, 648]
    assert fw.find_support_tile(r["cards"], "s_card-x") is None
    partial = read_support_list(cv2.imread(str(FIX / "list-03.png")))
    assert all(
        fw.find_support_tile(partial["cards"], c["support_card_id"]) is None
        for c in partial["cards"]
        if c.get("partial")
    )


# ------------------------------------------------------------------ 支援卡：假设备状态机


CONTROLS = {"cancel": [220, 1157], "decide": [497, 1157], "prev": [233, 533], "next": [485, 533]}


class FakeGame:
    """第 2 步编成页 + 支援卡选择列表。列表两页、每页若干屏；点卡 = 选中，決定 = 写进打开列表的那一格。"""

    def __init__(self, slots, pages, *, select_works=True):
        self.slots = list(slots)
        self.pages = pages  # [[屏1卡ids, 屏2卡ids, ...], ...]
        self.view, self.open_slot, self.page, self.screen, self.selected = "step2", None, 0, 0, None
        self.select_works = select_works
        self.clicks = []

    # 设备
    def shoot(self):
        return self.view

    def click(self, x, y):
        self.clicks.append((x, y))
        if self.view == "step2":
            self.open_slot = next(i for i, c in enumerate(SLOT_CENTERS) if tuple(c) == (x, y))
            self.view, self.page, self.screen, self.selected = "list", 0, 0, None
        elif [x, y] == CONTROLS["decide"]:
            if self.selected is not None:
                self.slots[self.open_slot] = self.selected
            self.view = "step2"
        elif [x, y] == CONTROLS["cancel"]:
            self.view = "step2"
        elif [x, y] == CONTROLS["next"]:
            self.page, self.screen = min(self.page + 1, len(self.pages) - 1), 0
        elif [x, y] == CONTROLS["prev"]:
            self.page, self.screen = max(self.page - 1, 0), 0
        else:
            hit = next((cid for cid, c in self._tiles() if c == [x, y]), None)
            if hit and self.select_works:
                self.selected = hit

    def swipe(self, x1, y1, x2, y2, dur=None, hold=None):
        if y1 > y2:
            self.screen = min(self.screen + 1, len(self.pages[self.page]) - 1)
        else:
            self.screen = 0

    def _tiles(self):
        ids = self.pages[self.page][self.screen]
        return [(cid, [138 + 222 * (i % 3), 650 + 137 * (i // 3)]) for i, cid in enumerate(ids)]

    # 读屏
    def read_formation(self, img):
        if img != "step2":
            return None
        return {
            "view": "step2",
            "slots": [
                {"slot": i, "support_card_id": c, "center": SLOT_CENTERS[i], "name": c}
                for i, c in enumerate(self.slots)
            ],
        }

    def read_list(self, img):
        if img != "list":
            return None
        cards = [
            {"support_card_id": cid, "center": c, "partial": False, "selected": cid == self.selected}
            for cid, c in self._tiles()
        ]
        return {"page": self.page + 1, "pages": len(self.pages), "controls": CONTROLS, "cards": cards}

    def device(self):
        return fw.Device(shoot=self.shoot, click=self.click, swipe=self.swipe, sleep=lambda s: None)


SLOT_CENTERS = [[134, 774], [359, 772], [586, 774], [134, 906], [361, 906]]


def _plan(ids):
    return {"support": {"own": [{"support_card_id": i} for i in ids]}}


def test_fix_support_changes_only_wrong_slot_and_verifies():
    g = FakeGame(["a", "b", "x", "d", "e"], [[["p", "q", "r"], ["c", "s", "t"]], [["u"]]])
    done = fw.fix_support(
        g.device(), _plan(["a", "b", "c", "d", "e"]), read_formation=g.read_formation, read_list=g.read_list
    )
    assert done == [{"slot": 2, "from": "x", "to": "c"}] and g.slots == ["a", "b", "c", "d", "e"]


def test_fix_support_retaps_dropped_slot_click():
    """11-21 DMM：点支援卡格的那一下丢了（画面还是编成页）：再点一次，不报「没打开支援卡选择列表」。"""
    g = FakeGame(["a", "b", "x", "d", "e"], [[["c"]]])
    real, dropped = g.click, []

    def flaky(x, y):
        if g.view == "step2" and not dropped:
            dropped.append((x, y))
            return
        real(x, y)

    g.click = flaky
    fw.fix_support(g.device(), _plan(["a", "b", "c", "d", "e"]), read_formation=g.read_formation, read_list=g.read_list)
    assert g.slots[2] == "c" and dropped


@pytest.mark.parametrize(("name", "label"), [("训练伙伴", "「训练伙伴」"), ("s_card-3-0027", "目标支援卡")])
def test_fix_support_finds_card_on_second_page(caplog, name, label):
    card = "s_card-3-0027"
    g = FakeGame(["a", "b", "x", "d", "e"], [[["p", "q"], ["r", "s"]], [[card, "t"]]])
    plan = _plan(["a", "b", card, "d", "e"])
    plan["support"]["own"][2]["name"] = name
    with caplog.at_level("INFO", logger=fw.__name__):
        fw.fix_support(g.device(), plan, read_formation=g.read_formation, read_list=g.read_list)
    assert g.slots[2] == card
    assert caplog.messages[-3:] == [
        f"支援卡选择：在第 1/2 页第 1 屏寻找{label}",
        f"支援卡选择：在第 2/2 页第 1 屏寻找{label}",
        f"支援卡第 3 格：已写入{label}，回读核对通过",
    ]
    assert card not in caplog.text


def test_fix_support_missing_card_cancels_and_raises():
    g = FakeGame(["a", "b", "x", "d", "e"], [[["p", "q"], ["r", "s"]]])
    with pytest.raises(FormationWriteError, match="没找到"):
        fw.fix_support(
            g.device(), _plan(["a", "b", "c", "d", "e"]), read_formation=g.read_formation, read_list=g.read_list
        )
    assert g.view == "step2" and g.slots[2] == "x"  # 已经キャンセル回到第 2 步，编成没被改


def test_fix_support_does_not_decide_when_tap_did_not_select():
    g = FakeGame(["a", "b", "x", "d", "e"], [[["c"]]], select_works=False)
    with pytest.raises(FormationWriteError, match="选中"):
        fw.fix_support(
            g.device(), _plan(["a", "b", "c", "d", "e"]), read_formation=g.read_formation, read_list=g.read_list
        )
    assert tuple(CONTROLS["decide"]) not in g.clicks and g.slots[2] == "x"


def test_fix_support_noop_when_already_matching():
    g = FakeGame(["a", "b", "c", "d", "e"], [[["c"]]])
    assert (
        fw.fix_support(
            g.device(), _plan(["e", "d", "c", "b", "a"]), read_formation=g.read_formation, read_list=g.read_list
        )
        == []
    )
    assert g.clicks == []


# ------------------------------------------------------------------ 回忆


class FakeMemory:
    """第 3 步四格 + 回忆选择页（假 picker）：列表按行排，每行 3 份；cell=[行, 列] 的回忆内容键 = key{行}{列}。"""

    def __init__(self, slots, rows=20):
        self.slots = list(slots)  # 各格卡键
        self.rows = rows
        self.view, self.open_slot, self.top_row, self.selected = "step3", None, 0, None
        self.decided = []
        self.lost_clicks: set = set()

    def shoot(self):
        return self.view

    def click(self, x, y):
        if self.view == "step3":
            self.open_slot = fw.STEP3_SLOTS.index((x, y))
            self.view, self.top_row = "picker", 0

    def read_icons(self, img):
        return [{"card": c, "known": True, "slot": i} for i, c in enumerate(self.slots)]

    def picker(self, card_of):
        mem = self

        class P:
            def shoot(self):
                return "picker"

            def ocr(self, img):
                return [("キャンセル", 0, (0, 0, 1, 1)), ("決定", 0, (0, 0, 1, 1)), ("編成詳細", 0, (0, 0, 1, 1))]

            def scroll(self, rows=0, px=None):
                mem.top_row += round((px or 0) / 137.5)
                return "picker"

            def select(self, cell):
                mem.selected = (cell["row"], cell["col"])

            def select_checked(self, cell):
                if (cell["row"], cell["col"]) in mem.lost_clicks:
                    mem.lost_clicks.discard((cell["row"], cell["col"]))
                    return False, "picker"  # 点击丢了：详情栏还是上一格
                self.select(cell)
                return True, "picker"

            def read_selected(self):
                r, c = mem.selected
                return {"key_override": f"key{r}{c}", "card": card_of(r, c)}

            def click(self, x, y):
                mem.decided.append(mem.selected)
                mem.slots[mem.open_slot] = card_of(*mem.selected)
                mem.view = "step3"

            def sleep(self, s):
                pass

            def cancel(self):
                mem.view = "step3"
                return True

        return P()


@pytest.mark.parametrize(("name", "label"), [("准备运动", "「准备运动」"), ("act-3_039", "目标回忆")])
def test_fix_memory_picks_by_inventory_position(monkeypatch, caplog, name, label):
    from hiro.produce import memory_picker

    mem = FakeMemory(["act-2_062", "men-3_012", "act-3_050", "men-1_035"])
    card_of = lambda r, c: "act-3_039" if (r, c) == (7, 1) else f"other{r}{c}"  # noqa: E731
    elapsed = 0.0

    def slow_rows(_picker):
        nonlocal elapsed
        for g in range(mem.rows):
            if g == 7:
                assert caplog.messages[-1] == "回忆选择：已翻到第 4 行，已读 0 份候选"
                assert not mem.decided
            elapsed += 3.0
            yield g, [{"row": g, "col": c, "center": (0, 0)} for c in range(3)]

    monkeypatch.setattr(memory_picker, "iter_rows", slow_rows)
    monkeypatch.setattr(fw, "monotonic", lambda: elapsed)
    monkeypatch.setattr(memory_picker, "picker_open", lambda boxes: True)
    monkeypatch.setattr(fw, "memory_key", lambda e: e["key_override"])
    plan = {"memory": {"chosen": [{"card_id": "p_card-02-act-2_062"}, {"card_id": "p_card-00-men-3_012"}, {"card_id": "p_card-02-act-3_050"},
                                  {"card_id": "p_card-02-act-3_039", "name": name, "cell": [7, 1], "key": "key71"}]}}  # fmt: skip
    dev = fw.Device(shoot=mem.shoot, click=mem.click, swipe=lambda *a: None, sleep=lambda s: None)
    with caplog.at_level("INFO", logger=fw.__name__):
        done = fw.fix_memory(dev, plan, read_icons=mem.read_icons, make_picker=lambda: mem.picker(card_of))
    assert done == [{"slot": 3, "from": "men-1_035", "to": "act-3_039"}] and mem.decided == [(7, 1)]
    assert caplog.messages[-3:] == [
        "回忆选择：正在核对第 8 行第 2 列，已读 0 份候选",
        "回忆第 4 格：已确认选择，正在回读编成",
        f"回忆第 4 格：已写入{label}，回读核对通过",
    ]
    assert "act-3_039" not in caplog.text


def _dup_memory_env(monkeypatch, slots, card_of):
    from hiro.produce import memory_picker

    mem = FakeMemory(slots)
    monkeypatch.setattr(
        memory_picker,
        "iter_rows",
        lambda p: ((g, [{"row": g, "col": c, "center": (0, 0)} for c in range(3)]) for g in range(mem.rows)),
    )
    monkeypatch.setattr(memory_picker, "picker_open", lambda boxes: True)
    monkeypatch.setattr(fw, "memory_key", lambda e: e["key_override"])
    dev = fw.Device(shoot=mem.shoot, click=mem.click, swipe=lambda *a: None, sleep=lambda s: None)
    return mem, dev, lambda: mem.picker(card_of)


def _entry(card, cell=None):
    e = {"card_id": f"p_card-02-{card}"}
    if cell:
        e |= {"cell": list(cell), "key": f"key{cell[0]}{cell[1]}"}
    return e


def test_fix_memory_two_copies_in_plan_only_changes_the_odd_slot(monkeypatch):
    """当前 [a,a,b,c]、方案 [a,a,b,d]：方案本来就要两份 a，只换第 4 格（c → d），不能因为 want 去重把第 2 格也换掉。"""
    card_of = lambda r, c: "act-9_009" if (r, c) == (7, 1) else f"other{r}{c}"  # noqa: E731
    mem, dev, make_picker = _dup_memory_env(monkeypatch, ["act-1_001", "act-1_001", "act-2_002", "act-3_003"], card_of)
    plan = {
        "memory": {
            "chosen": [_entry("act-1_001"), _entry("act-1_001"), _entry("act-2_002"), _entry("act-9_009", (7, 1))]
        }
    }
    done = fw.fix_memory(dev, plan, read_icons=mem.read_icons, make_picker=make_picker)
    assert done == [{"slot": 3, "from": "act-3_003", "to": "act-9_009"}] and mem.decided == [(7, 1)]
    assert mem.slots == ["act-1_001", "act-1_001", "act-2_002", "act-9_009"]


def test_fix_memory_adds_second_copy_of_a_card(monkeypatch):
    """当前 [a,b,c,d]、方案 [a,a,b,c]：补一份 a 放进多出来的 d 格。"""
    card_of = lambda r, c: "act-1_001" if (r, c) == (5, 2) else f"other{r}{c}"  # noqa: E731
    mem, dev, make_picker = _dup_memory_env(monkeypatch, ["act-1_001", "act-2_002", "act-3_003", "act-4_004"], card_of)
    plan = {
        "memory": {
            "chosen": [
                _entry("act-1_001", (5, 2)),
                _entry("act-1_001", (6, 0)),
                _entry("act-2_002"),
                _entry("act-3_003"),
            ]
        }
    }
    done = fw.fix_memory(dev, plan, read_icons=mem.read_icons, make_picker=make_picker)
    assert done == [{"slot": 3, "from": "act-4_004", "to": "act-1_001"}] and mem.decided == [(5, 2)]


def test_fix_memory_two_copies_use_separate_inventory_positions(monkeypatch):
    """方案要两份同卡、当前两格都不对：两次移动各取一条库存位置，不能两次都点同一份。"""
    card_of = lambda r, c: "act-1_001" if (r, c) in {(7, 1), (8, 0)} else f"other{r}{c}"  # noqa: E731
    mem, dev, make_picker = _dup_memory_env(monkeypatch, ["act-5_005", "act-6_006", "act-2_002", "act-3_003"], card_of)
    plan = {
        "memory": {
            "chosen": [
                _entry("act-1_001", (7, 1)),
                _entry("act-1_001", (8, 0)),
                _entry("act-2_002"),
                _entry("act-3_003"),
            ]
        }
    }
    done = fw.fix_memory(dev, plan, read_icons=mem.read_icons, make_picker=make_picker)
    assert [d["slot"] for d in done] == [0, 1] and mem.decided == [(7, 1), (8, 0)]


def test_fix_memory_without_inventory_position_refuses():
    mem = FakeMemory(["act-2_062", "men-3_012", "act-3_050", "men-1_035"])
    plan = {"memory": {"chosen": [{"card_id": "p_card-02-act-2_062"}, {"card_id": "p_card-00-men-3_012"}, {"card_id": "p_card-02-act-3_050"},
                                  {"card_id": "p_card-02-act-3_039"}]}}  # fmt: skip
    dev = fw.Device(shoot=mem.shoot, click=mem.click, swipe=lambda *a: None, sleep=lambda s: None)
    with pytest.raises(FormationWriteError, match="重扫"):
        fw.fix_memory(dev, plan, read_icons=mem.read_icons, make_picker=lambda: None)
    assert mem.view == "step3"


def test_inventory_position_only_for_memory_scan_entries():
    from hiro.brain.formation import _inventory_position

    scan_entry = {
        "cell": [12, 2],
        "slot": 38,
        "stats": {"Vo": 10},
        "card": {"card_id": "p_card-02-act-3_039"},
        "timing": "start",
        "abilities": [],
    }
    pos = _inventory_position(scan_entry)
    assert pos["cell"] == [12, 2] and isinstance(pos["key"], str)
    assert (
        _inventory_position({"cell": [1, 2], "stats": [{"attr": "Vo"}]}) == {}
    )  # tools.memory_inventory：屏内行号，不用


def test_fix_support_waits_for_settled_slots():
    """刚翻到这个编成号时第 1 格还在动画里、读成认不出：等读数稳定后发现 5 格都对，不改任何格子（11-16 Mac 实机）。"""
    g = FakeGame(["a", "b", "c", "d", "e"], [[["p"]]])
    reads = iter([[None, "b", "c", "d", "e"]])
    real = g.read_formation

    def read_formation(img):
        page = real(img)
        nxt = next(reads, None)
        if page is not None and nxt is not None:
            page["slots"] = [{**s, "support_card_id": c} for s, c in zip(page["slots"], nxt)]
        return page

    done = fw.fix_support(
        g.device(), _plan(["a", "b", "c", "d", "e"]), read_formation=read_formation, read_list=g.read_list
    )
    assert done == [] and g.slots == ["a", "b", "c", "d", "e"]


def test_fix_memory_matches_core_when_ability_text_differs(monkeypatch):
    """同一份回忆两次读，能力文字 OCR 差一个字（11-16 Mac 实机：第 16 行附近试了 2 格都对不上 → 不开局）：卡 / 强化 / 时机 / 属性一致就算。"""
    import json

    from hiro.produce import memory_picker

    mem = FakeMemory(["act-2_062", "men-3_012", "act-3_050", "men-1_035"])
    card_of = lambda r, c: "act-3_039" if (r, c) == (7, 1) else f"other{r}{c}"  # noqa: E731
    monkeypatch.setattr(
        memory_picker,
        "iter_rows",
        lambda p: ((g, [{"row": g, "col": c, "center": (0, 0)} for c in range(3)]) for g in range(mem.rows)),
    )  # 精确行号
    monkeypatch.setattr(memory_picker, "picker_open", lambda boxes: True)

    def key(e):
        r, c = mem.selected
        return json.dumps(
            [e["card"], 1, "start", 10, 20, 0, 0, [{"text": "初期ダンス上昇+2O" if (r, c) == (7, 1) else f"x{r}{c}"}]],
            ensure_ascii=False,
        )

    monkeypatch.setattr(fw, "memory_key", key)
    want = json.dumps(["act-3_039", 1, "start", 10, 20, 0, 0, [{"text": "初期ダンス上昇+20"}]], ensure_ascii=False)
    plan = {"memory": {"chosen": [{"card_id": "p_card-02-act-2_062"}, {"card_id": "p_card-00-men-3_012"}, {"card_id": "p_card-02-act-3_050"},
                                  {"card_id": "p_card-02-act-3_039", "cell": [7, 1], "key": want}]}}  # fmt: skip
    dev = fw.Device(shoot=mem.shoot, click=mem.click, swipe=lambda *a: None, sleep=lambda s: None)
    done = fw.fix_memory(dev, plan, read_icons=mem.read_icons, make_picker=lambda: mem.picker(card_of))
    assert mem.decided == [(7, 1)] and done and done[0]["to"] == "act-3_039"


def _core_rig(monkeypatch, target_cell, ability_of, timing="start"):
    import json

    from hiro.produce import memory_picker

    mem = FakeMemory(["act-2_062", "men-3_012", "act-3_050", "men-1_035"], rows=40)
    card_of = lambda r, c: "act-3_039" if (r, c) == target_cell else f"other{r}{c}"  # noqa: E731
    monkeypatch.setattr(
        memory_picker,
        "iter_rows",
        lambda p: ((g, [{"row": g, "col": c, "center": (0, 0)} for c in range(3)]) for g in range(mem.rows)),
    )  # 精确行号
    monkeypatch.setattr(memory_picker, "picker_open", lambda boxes: True)

    def key(e):
        r, c = mem.selected
        # 属性是「当前编成 + 这份回忆」的总加成：开局时读到的和扫描时不一样
        return json.dumps([e["card"], 1, timing, 145, 160, 15, 0, [{"text": ability_of(r, c)}]], ensure_ascii=False)

    monkeypatch.setattr(fw, "memory_key", key)
    want = json.dumps(["act-3_039", 1, "start", 10, 20, 0, 0, [{"text": "初期ダンス上昇+20"}]], ensure_ascii=False)
    plan = {"memory": {"chosen": [{"card_id": "p_card-02-act-2_062"}, {"card_id": "p_card-00-men-3_012"}, {"card_id": "p_card-02-act-3_050"},
                                  {"card_id": "p_card-02-act-3_039", "cell": [7, 1], "key": want}]}}  # fmt: skip
    dev = fw.Device(shoot=mem.shoot, click=mem.click, swipe=lambda *a: None, sleep=lambda s: None)
    return mem, card_of, plan, dev


def test_fix_memory_ignores_stats_and_searches_rows_around(monkeypatch):
    """11-16：属性随当前编成变、库存行号偏了几行。卡 / 强化 / 时机一致 + 能力文字相似就选，在目标行上下 SEARCH_ROWS 行里找。"""
    mem, card_of, plan, dev = _core_rig(
        monkeypatch, (13, 1), lambda r, c: "初期ダンス上昇+2O" if (r, c) == (13, 1) else f"x{r}{c}"
    )
    done = fw.fix_memory(dev, plan, read_icons=mem.read_icons, make_picker=lambda: mem.picker(card_of))
    assert mem.decided == [(13, 1)] and done[0]["to"] == "act-3_039"  # 库存写第 7 行，实际在第 13 行


def test_fix_memory_core_only_match_on_second_pass(monkeypatch):
    """窗口里没有能力文字也像的：第二遍选第一份卡 / 强化 / 时机一致的（写日志）。"""
    mem, card_of, plan, dev = _core_rig(monkeypatch, (9, 1), lambda r, c: "全然違う能力")
    done = fw.fix_memory(dev, plan, read_icons=mem.read_icons, make_picker=lambda: mem.picker(card_of))
    assert mem.decided == [(9, 1)] and done


def test_fix_memory_no_fallback_when_timing_unread_and_ability_differs(monkeypatch):
    """入手时机没读到、能力文字也不像：可能是另一份同卡同强化的回忆，不兜底选它（CodeRabbit #211）。"""
    mem, card_of, plan, dev = _core_rig(monkeypatch, (9, 1), lambda r, c: "全然違う能力", timing=None)
    with pytest.raises(fw.FormationWriteError):
        fw.fix_memory(dev, plan, read_icons=mem.read_icons, make_picker=lambda: mem.picker(card_of))
    assert mem.decided == []


def test_fix_memory_reads_inventory_cell_first(monkeypatch):
    """11-20 MuMu：每读一格详情约 20 秒，从窗口顶读起一个槽位要 4 分钟。库存记的那格就是目标时，只读这一格。"""
    mem, card_of, plan, dev = _core_rig(
        monkeypatch, (7, 1), lambda r, c: "初期ダンス上昇+20" if (r, c) == (7, 1) else f"x{r}{c}"
    )
    reads = []
    picker = mem.picker(card_of)
    orig = type(picker).read_selected
    monkeypatch.setattr(type(picker), "read_selected", lambda self: reads.append(mem.selected) or orig(self))
    done = fw.fix_memory(dev, plan, read_icons=mem.read_icons, make_picker=lambda: picker)
    assert mem.decided == [(7, 1)] and done and reads == [(7, 1)]


def test_core_match_unread_timing_is_unknown():
    """11-20 MuMu：重读时入手时机横幅没读出来（None），卡 / 强化一致、能力文字一样的那格要认。卡没读出来、卡或强化不同不认。"""
    want = ["p_card-00-men-3_005", 1, "mid"]
    assert fw._core_match(["p_card-00-men-3_005", 1, None], want)
    assert fw._core_match(["p_card-00-men-3_005", 1, "mid"], want)
    assert not fw._core_match(["p_card-00-men-3_005", 1, "start"], want)
    assert not fw._core_match(["p_card-00-men-3_005", 0, None], want)
    assert not fw._core_match([None, 1, "mid"], want) and not fw._core_match(None, want)


def test_pick_support_list_closed_after_tap_is_not_an_error(monkeypatch):
    """11-23 Mac 初 手毬：点了列表里的卡，游戏直接放进编成格、关了列表（不用按決定）。原来再读列表读不到选中就报错，
    还在编成页上点了一次 cancel 的坐标。列表已经关了：不点 cancel、不按決定，交给写完后的回读核对。"""
    clicks = []
    shots = {"n": 0}
    cards = [{"support_card_id": "s_card-3-0027", "center": (575, 730), "partial": False, "selected": False}]
    controls = {"cancel": (130, 1180), "decide": (590, 1180), "next": (680, 700)}

    def read_list(img):
        return {"cards": cards, "controls": controls, "pages": 1} if img == "list" else None  # 点完以后列表没了

    def shoot():
        shots["n"] += 1
        return "list" if shots["n"] == 1 else "formation"

    monkeypatch.setattr(fw, "_list_to_top", lambda dev, rl: {"controls": controls, "pages": 1})
    dev = fw.Device(shoot=shoot, click=lambda x, y: clicks.append((x, y)), swipe=lambda *a: None, sleep=lambda s: None)
    fw.pick_support(dev, "s_card-3-0027", read_list=read_list)
    assert clicks == [(575, 730)]  # 只点了卡；没点 cancel / 決定


def test_fix_support_waits_while_list_is_still_opening():
    """Mac 11-24 16:15（初星助手写编成）：第 1 格改完，点第 2 格后画面在过场（既不是编成页也不是列表），
    原来直接往下走、读一次列表读不到就报「没打开支援卡选择列表」。过场时接着等，列表出来再选。"""
    g = FakeGame(["a", "b", "x", "y", "e"], [[["c", "d"]]])
    real_click, real_shoot = g.click, g.shoot
    left = {"n": 0}

    def click(x, y):
        was = g.view
        real_click(x, y)
        if was == "step2" and g.view == "list":
            left["n"] = 9  # 列表要过 9 张截图（约 4 秒）才出来，比原来等的 6 张长

    def shoot():
        if left["n"] > 0:
            left["n"] -= 1
            return "loading"
        return real_shoot()

    g.click, g.shoot = click, shoot
    fw.fix_support(g.device(), _plan(["a", "b", "c", "d", "e"]), read_formation=g.read_formation, read_list=g.read_list)
    assert g.slots == ["a", "b", "c", "d", "e"]


def test_fix_memory_applies_slice_filter_then_restores(monkeypatch):
    """D15：分片库存里的回忆，行号是片内的（这一片的筛选 + 入手排序下）。写编成前先套同样的筛选，全部写完再开一次选择页恢复排序、
    重置筛选、退出。"""
    from hiro.produce import memory_filter, memory_picker

    mem = FakeMemory(["act-2_062", "men-3_012", "act-3_050", "men-1_035"])
    card_of = lambda r, c: "act-3_039" if (r, c) == (2, 0) else f"other{r}{c}"  # noqa: E731
    log = []
    monkeypatch.setattr(memory_filter, "read_state", lambda p: (log.append("read"), {"sort": "アイドル"})[1])
    monkeypatch.setattr(memory_filter, "apply_slice", lambda p, k: log.append(f"apply {k}"))
    monkeypatch.setattr(memory_filter, "restore", lambda p, st, **kw: (log.append(f"restore {st['sort']}"), True)[1])
    monkeypatch.setattr(
        memory_picker,
        "iter_rows",
        lambda p: (
            (log.append("walk") or True)
            and ((g, [{"row": g, "col": c, "center": (0, 0)} for c in range(3)]) for g in range(mem.rows))
        ),
    )
    monkeypatch.setattr(memory_picker, "picker_open", lambda boxes: True)
    monkeypatch.setattr(fw, "memory_key", lambda e: e["key_override"])
    plan = {"memory": {"chosen": [{"card_id": "p_card-02-act-2_062"}, {"card_id": "p_card-00-men-3_012"}, {"card_id": "p_card-02-act-3_050"},
                                  {"card_id": "p_card-02-act-3_039", "cell": [2, 0], "key": "key20", "slice": "sense:hif"}]}}  # fmt: skip
    dev = fw.Device(shoot=mem.shoot, click=mem.click, swipe=lambda *a: None, sleep=lambda s: None)
    done = fw.fix_memory(dev, plan, read_icons=mem.read_icons, make_picker=lambda: mem.picker(card_of))
    assert done == [{"slot": 3, "from": "men-1_035", "to": "act-3_039"}]
    assert log[:3] == ["read", "apply sense:hif", "walk"] and log[-1] == "restore アイドル"
    assert mem.view == "step3"  # 恢复后退出了选择页


def test_plan_records_slice_and_signature():
    from hiro.brain import formation
    from hiro.produce import memory_sig

    raw = {"cell": [3, 1], "slot": 10, "stats": {"Vo": 0, "Da": 52, "Vi": 64, "hp": 0}, "slice": "common:nia",
           "card": {"card_id": "p_card-x", "upgrade": 0}, "abilities": [{"text": "初期ビジュアル上昇+15"}]}  # fmt: skip
    pos = formation._inventory_position(raw)
    assert pos["cell"] == [3, 1] and pos["slice"] == "common:nia" and pos["signature"] == memory_sig.signature(raw)
    del raw["slice"]
    assert "slice" not in formation._inventory_position(raw)


def test_fix_memory_picker_closed_skips_filter_restore(monkeypatch):
    """#116 审查严重 2：找回忆途中选择页关了（PickerClosed，编成可能被改）：停下交给人，finally 不再开选择页恢复筛选。"""
    from hiro.produce import memory_filter, memory_picker

    mem = FakeMemory(["act-2_062", "men-3_012", "act-3_050", "men-1_035"])
    log = []
    monkeypatch.setattr(memory_filter, "read_state", lambda p: {"sort": "アイドル", "dir": "desc"})
    monkeypatch.setattr(memory_filter, "apply_slice", lambda p, k: log.append("apply"))
    monkeypatch.setattr(memory_filter, "restore", lambda p, st, **kw: (log.append("restore"), True)[1])
    monkeypatch.setattr(memory_picker, "picker_open", lambda boxes: True)

    def closed(picker, target, **kw):
        raise memory_picker.PickerClosed("选择页不见了")

    monkeypatch.setattr(fw, "pick_memory", closed)
    plan = {"memory": {"chosen": [{"card_id": "p_card-02-act-2_062"}, {"card_id": "p_card-00-men-3_012"}, {"card_id": "p_card-02-act-3_050"},
                                  {"card_id": "p_card-02-act-3_039", "cell": [2, 0], "key": "key20", "slice": "sense:hif"}]}}  # fmt: skip
    dev = fw.Device(shoot=mem.shoot, click=mem.click, swipe=lambda *a: None, sleep=lambda s: None)
    with pytest.raises(fw.FormationWriteError, match="选择页关了"):
        fw.fix_memory(dev, plan, read_icons=mem.read_icons, make_picker=lambda: mem.picker(lambda r, c: "x"))
    assert "restore" not in log


def test_fix_memory_left_picker_is_write_error_and_skips_filter_restore(monkeypatch):
    """#255 审查：找回忆途中进了回忆详情页、退不回（LeftPicker）：转成 FormationWriteError（说明没改这一格），不去恢复筛选。"""
    from hiro.produce import memory_filter, memory_picker

    mem = FakeMemory(["act-2_062", "men-3_012", "act-3_050", "men-1_035"])
    log = []
    monkeypatch.setattr(memory_filter, "read_state", lambda p: {"sort": "アイドル", "dir": "desc"})
    monkeypatch.setattr(memory_filter, "apply_slice", lambda p, k: log.append("apply"))
    monkeypatch.setattr(memory_filter, "restore", lambda p, st, **kw: (log.append("restore"), True)[1])
    monkeypatch.setattr(memory_picker, "picker_open", lambda boxes: True)

    def left(picker, target, **kw):
        raise memory_picker._left_picker(picker, "进了回忆详情页")

    monkeypatch.setattr(fw, "pick_memory", left)
    plan = {"memory": {"chosen": [{"card_id": "p_card-02-act-2_062"}, {"card_id": "p_card-00-men-3_012"}, {"card_id": "p_card-02-act-3_050"},
                                  {"card_id": "p_card-02-act-3_039", "cell": [2, 0], "key": "key20", "slice": "sense:hif"}]}}  # fmt: skip
    dev = fw.Device(shoot=mem.shoot, click=mem.click, swipe=lambda *a: None, sleep=lambda s: None)
    with pytest.raises(fw.FormationWriteError, match=r"回忆详情页.*没被改"):
        fw.fix_memory(dev, plan, read_icons=mem.read_icons, make_picker=lambda: mem.picker(lambda r, c: "x"))
    assert "restore" not in log


def test_restore_filter_uses_open_picker_instead_of_tapping_tile(monkeypatch):
    """严重 2 另一半：选择页还开着时（apply_slice 后判断方向出错），恢复不能再点回忆格的位置（落在格子区、可能被当成「決定」）。"""
    from hiro.produce import memory_filter, memory_picker

    clicks = []
    monkeypatch.setattr(memory_picker, "picker_open", lambda boxes: True)
    monkeypatch.setattr(memory_filter, "restore", lambda p, st, **kw: True)

    class Pk:
        def shoot(self):
            return None

        def ocr(self, img):
            return []

        def cancel(self):
            clicks.append("cancel")
            return True

    dev = fw.Device(
        shoot=lambda: None, click=lambda x, y: clicks.append((x, y)), swipe=lambda *a: None, sleep=lambda s: None
    )
    fw._restore_filter(dev, Pk, fw.STEP3_SLOTS[0], {"sort": "アイドル"})
    assert clicks == ["cancel"]


def test_restore_filter_does_not_tap_when_page_unknown(monkeypatch):
    """#116 第二轮审查（第一轮 2 的另一半）：选择页没开着时，要确认在编成页（认得出回忆格的图标）才点格子去开选择页；
    认不出（弹窗挡着、别的画面）就不点，提示去游戏里看。弹窗还开着先关弹窗。"""
    from hiro.produce import memory_filter, memory_picker

    log = []
    monkeypatch.setattr(memory_picker, "picker_open", lambda boxes: False)
    monkeypatch.setattr(memory_filter, "close_popup", lambda p: (log.append("close_popup"), True)[1])
    monkeypatch.setattr(memory_filter, "restore", lambda p, st, **kw: (log.append("restore"), True)[1])

    class Pk:
        def shoot(self):
            return None

        def ocr(self, img):
            return []

        def cancel(self):
            log.append("cancel")
            return True

    dev = fw.Device(
        shoot=lambda: None, click=lambda x, y: log.append(("click", x, y)), swipe=lambda *a: None, sleep=lambda s: None
    )
    fw._restore_filter(dev, Pk, fw.STEP3_SLOTS[0], {"sort": "アイドル"}, read_icons=lambda img: [{"known": False}] * 4)
    assert log == ["close_popup"]  # 先关弹窗；认不出编成页：不点格子、不恢复
    log.clear()
    fw._restore_filter(dev, Pk, fw.STEP3_SLOTS[0], {"sort": "アイドル"}, read_icons=lambda img: [{"known": True}] * 4)
    assert ("click", *fw.STEP3_SLOTS[0]) in log


def test_restore_filter_on_empty_formation_menu_still_restores(monkeypatch):
    """#471 后续（rc.3 C，job d0a1）：往空的 N.I.A 17 号写，第一格就没找到、一格没写，4 格还是空的，认不出卡 →
    「看不出停在编成页」，排序 / 筛选停在 sense:hif 片没恢复（之后的扫描要入手排序，#463）。
    回忆格认不出卡、但认得出是编成菜单页（formation_menu.read_menu）时也算在编成页，照样开选择页恢复。"""
    from hiro.produce import memory_filter, memory_picker

    log = []
    opened = {"n": 0}

    def picker_open(boxes):
        return opened["n"] > 0

    monkeypatch.setattr(memory_picker, "picker_open", picker_open)
    monkeypatch.setattr(memory_filter, "close_popup", lambda p: True)
    monkeypatch.setattr(memory_filter, "restore", lambda p, st, **kw: (log.append("restore"), True)[1])
    monkeypatch.setattr(fw, "_on_menu", lambda dev, img: True)

    class Pk:
        def shoot(self):
            return None

        def ocr(self, img):
            return []

        def cancel(self):
            log.append("cancel")
            return True

    def click(x, y):
        log.append(("click", x, y))
        opened["n"] += 1

    dev = fw.Device(shoot=lambda: None, click=click, swipe=lambda *a: None, sleep=lambda s: None)
    empty = [{"known": False, "empty": True}] * 4
    fw._restore_filter(dev, Pk, fw.STEP3_SLOTS[0], {"sort": "入手"}, read_icons=lambda img: empty)
    assert log == [("click", *fw.STEP3_SLOTS[0]), "restore", "cancel"]
    log.clear()
    monkeypatch.setattr(fw, "_on_menu", lambda dev, img: False)  # 编成页也认不出：照旧不点
    opened["n"] = 0
    fw._restore_filter(dev, Pk, fw.STEP3_SLOTS[0], {"sort": "入手"}, read_icons=lambda img: empty)
    assert log == []


def test_pick_memory_says_list_drift_not_stale_inventory(monkeypatch):
    """G3（11-26 Windows，回忆多的库存）：回忆选择列表在第 5 行就数乱了（iter_rows 提前结束），目标在第 110 行，
    原来报「库存可能过期，请重扫」（刚扫完，误导）。没翻到目标行时照实说。"""
    from types import SimpleNamespace as NS

    from hiro.produce import memory_picker

    monkeypatch.setattr(
        memory_picker,
        "iter_rows",
        lambda p: ((g, [{"row": g, "col": c, "center": (0, 0)} for c in range(3)]) for g in range(6)),
    )
    picker = NS(
        select=lambda c: None,
        read_selected=dict,
        click=lambda *a: None,
        sleep=lambda s: None,
        cancel=lambda: None,
    )
    with pytest.raises(FormationWriteError) as e:
        fw.pick_memory(picker, {"cell": [110, 1], "key": "act-3_039|x"})
    assert "行号对不上" in str(e.value) and "第 110 行" in str(e.value) and "重扫" not in str(e.value)


def test_pick_memory_list_bottom_means_stale_inventory(monkeypatch):
    """rc.6 发版前审查：列表真到底（iter_end=bottom）还没到库存记的行，是回忆比扫描时少了，要提示重扫，不说「行号对不上」。"""
    from types import SimpleNamespace as NS

    from hiro.produce import memory_picker

    def rows(p):
        for g in range(6):
            yield g, [{"row": g, "col": c, "center": (0, 0)} for c in range(3)]
        p.iter_end = "bottom"

    monkeypatch.setattr(memory_picker, "iter_rows", rows)
    picker = NS(
        select=lambda c: None, read_selected=dict, click=lambda *a: None, sleep=lambda s: None, cancel=lambda: None
    )
    with pytest.raises(FormationWriteError) as e:
        fw.pick_memory(picker, {"cell": [110, 1], "key": "act-3_039|x"})
    assert "只有 6 行" in str(e.value) and "重扫" in str(e.value) and "行号对不上" not in str(e.value)


def test_fix_memory_follows_position_shift_across_columns(monkeypatch):
    """11-28 review：列表 3 列、按入手新到旧排，扫描后多了 2 份新回忆，库存记 (7, 1) 的回忆挪到了 (8, 0)（换列又换行）。
    原来只找同一列，找不到；现在按「行 × 3 + 列」往后找，读 3 格就中。第二格用第一格的偏移，直接去对的位置。"""
    import json

    from hiro.produce import memory_picker

    mem = FakeMemory(["act-2_062", "men-3_012", "act-3_050", "men-1_035"], rows=40)
    at = {(8, 0): "act-3_039", (10, 2): "act-3_050x"}  # 实际位置：(7,1)+2 → (8,0)；(10,0)+2 → (10,2)
    card_of = lambda r, c: at.get((r, c), f"other{r}{c}")  # noqa: E731
    monkeypatch.setattr(
        memory_picker,
        "iter_rows",
        lambda p: ((g, [{"row": g, "col": c, "center": (0, 0)} for c in range(3)]) for g in range(mem.rows)),
    )
    monkeypatch.setattr(memory_picker, "picker_open", lambda boxes: True)
    monkeypatch.setattr(
        fw, "memory_key", lambda e: json.dumps([e["card"], 1, "start", 0, 0, 0, 0, [{"text": e["card"]}]])
    )
    reads = []
    picker = mem.picker(card_of)
    orig = type(picker).read_selected
    monkeypatch.setattr(type(picker), "read_selected", lambda self: reads.append(mem.selected) or orig(self))
    want = lambda c: json.dumps([c, 1, "start", 0, 0, 0, 0, [{"text": c}]])  # noqa: E731
    plan = {"memory": {"chosen": [{"card_id": "p_card-02-act-2_062"}, {"card_id": "p_card-00-men-3_012"},
                                  {"card_id": "p_card-02-act-3_050x", "cell": [10, 0], "key": want("act-3_050x")},
                                  {"card_id": "p_card-02-act-3_039", "cell": [7, 1], "key": want("act-3_039")}]}}  # fmt: skip
    monkeypatch.setattr("hiro.vision.memory_icons.card_key", lambda cid: cid.split("-", 2)[-1])
    dev = fw.Device(shoot=mem.shoot, click=mem.click, swipe=lambda *a: None, sleep=lambda s: None)
    fw.fix_memory(dev, plan, read_icons=mem.read_icons, make_picker=lambda: picker)
    assert sorted(mem.decided) == [(8, 0), (10, 2)]
    first, second = reads[: reads.index(mem.decided[0]) + 1], reads[reads.index(mem.decided[0]) + 1 :]
    assert len(first) == 3 and len(second) == 2  # 第一格：原位 + 往后两格；第二格：原位 + 偏移位


def test_fix_memory_skips_cell_when_click_lost(monkeypatch):
    """11-29 审查：点格子时点击丢了，详情栏还是上一格（打开时默认选中的那份）。原来照样读详情、当成这一格点「決定」；
    现在这一格没选中就跳过，留给后面再试，「決定」只点在真选中的那一格上。"""
    from hiro.produce import memory_picker

    mem = FakeMemory(["act-2_062", "men-3_012", "act-3_050", "men-1_035"])
    mem.lost_clicks = {(7, 1)}
    card_of = lambda r, c: "act-3_039" if (r, c) == (7, 1) else f"other{r}{c}"  # noqa: E731
    mem.selected = (0, 0)  # 打开选择页时默认选中第一格
    monkeypatch.setattr(
        memory_picker,
        "iter_rows",
        lambda p: (
            (g, [{"row": g, "col": c, "center": (0, 0), "rect": (0, 0, 1, 1)} for c in range(3)])
            for g in range(mem.rows)
        ),
    )
    monkeypatch.setattr(memory_picker, "picker_open", lambda boxes: True)
    monkeypatch.setattr(memory_picker, "cell_selected", lambda img, cell: mem.selected == (cell["row"], cell["col"]))
    monkeypatch.setattr(fw, "memory_key", lambda e: e["key_override"])
    plan = {"memory": {"chosen": [{"card_id": "p_card-02-act-2_062"}, {"card_id": "p_card-00-men-3_012"}, {"card_id": "p_card-02-act-3_050"},
                                  {"card_id": "p_card-02-act-3_039", "cell": [7, 1], "key": "key71"}]}}  # fmt: skip
    dev = fw.Device(shoot=mem.shoot, click=mem.click, swipe=lambda *a: None, sleep=lambda s: None)
    done = fw.fix_memory(dev, plan, read_icons=mem.read_icons, make_picker=lambda: mem.picker(card_of))
    assert done == [{"slot": 3, "from": "men-1_035", "to": "act-3_039"}] and mem.decided == [(7, 1)]


def _two_copies_rig(monkeypatch, ability_at, siblings=True):
    """位置 (7,1) 是库存记的格子；ability_at(r, c) → 这一格的能力文字（卡都是 act-3_039、强化 / 时机一样）。"""
    import json

    from hiro.produce import memory_picker

    mem = FakeMemory(["act-2_062", "men-3_012", "act-3_050", "men-1_035"], rows=12)
    card_of = lambda r, c: "act-3_039"  # noqa: E731  同一张卡的好几份
    monkeypatch.setattr(
        memory_picker,
        "iter_rows",
        lambda p: ((g, [{"row": g, "col": c, "center": (0, 0)} for c in range(3)]) for g in range(mem.rows)),
    )
    monkeypatch.setattr(memory_picker, "picker_open", lambda boxes: True)

    def key(e):
        r, c = mem.selected
        return json.dumps([e["card"], 1, "start", 10, 20, 0, 0, [{"text": ability_at(r, c)}]], ensure_ascii=False)

    monkeypatch.setattr(fw, "memory_key", key)
    want = json.dumps(["act-3_039", 1, "start", 10, 20, 0, 0, [{"text": "初期ダンス上昇+20 初期ビジュアル上昇+20"}]],
                      ensure_ascii=False)  # fmt: skip
    plan = {"memory": {"chosen": [{"card_id": "p_card-02-act-2_062"}, {"card_id": "p_card-00-men-3_012"}, {"card_id": "p_card-02-act-3_050"},
                                  {"card_id": "p_card-02-act-3_039", "cell": [7, 1], "key": want,
                                   "vs_same_card": "同卡另一份 p0-2-1：质量 1.0（无）" if siblings else "库存里只有这一份"}]}}  # fmt: skip
    dev = fw.Device(shoot=mem.shoot, click=mem.click, swipe=lambda *a: None, sleep=lambda s: None)
    fw.fix_memory(dev, plan, read_icons=mem.read_icons, make_picker=lambda: mem.picker(card_of))
    return mem


def test_fix_memory_tells_copies_apart_by_numbers(monkeypatch):
    """11-29 审查：同一张卡的另一份只差数字（+10 / +20），相似度 0.95 以上，原来在库存位置上就选了它。数字要一样：选挪到后面那份。"""
    abil = {(7, 1): "初期ダンス上昇+10 初期ビジュアル上昇+10", (8, 0): "初期ダンス上昇+20 初期ビジュアル上昇+20"}
    mem = _two_copies_rig(monkeypatch, lambda r, c: abil.get((r, c), f"別の能力{r}{c}"))
    assert mem.decided == [(8, 0)]


def test_fix_memory_digit_ocr_slip_still_matches_first_cell(monkeypatch):
    """「+20」读成「+2O」：纠回数字后就是同一份，在库存记的那一格直接选，不往后读几十格。"""
    mem = _two_copies_rig(
        monkeypatch, lambda r, c: "初期ダンス上昇+2O 初期ビジュアル上昇+20" if (r, c) == (7, 1) else f"別の能力{r}{c}"
    )
    assert mem.decided == [(7, 1)]


def test_fix_memory_near_copy_used_after_forward_search(monkeypatch):
    """往后找完都没有数字完全一样的（读错了一位别的数字）：选能力文字最像的那份，不报找不到。"""
    mem = _two_copies_rig(
        monkeypatch, lambda r, c: "初期ダンス上昇+26 初期ビジュアル上昇+20" if (r, c) == (7, 1) else f"別の能力{r}{c}"
    )
    assert mem.decided == [(7, 1)]


def test_fix_memory_single_copy_accepts_digit_slip_at_once(monkeypatch):
    """库存里这张卡只有这一份：能力数字读得不一样（+26 / +20）也只能是 OCR 读错，在库存那一格当场选，不往后读 30 格。"""
    reads = []

    def ability(r, c):
        reads.append((r, c))
        return "初期ダンス上昇+26 初期ビジュアル上昇+20" if (r, c) == (7, 1) else f"別の能力{r}{c}"

    mem = _two_copies_rig(monkeypatch, ability, siblings=False)
    assert mem.decided == [(7, 1)] and reads == [(7, 1)]


def test_fix_memory_searches_shift_back_before_taking_near_copy(monkeypatch):
    """CodeRabbit：pos 是同卡不同数字的近似副本（+10）、pos-1（(7,0)）是数字一致的真正目标（+20）：
    必须搜完 SHIFT_BACK 与 SEARCH_ROWS 后再回退 near，不能在 forward 搜索结束时提前选了 pos。"""
    abil = {(7, 1): "初期ダンス上昇+10 初期ビジュアル上昇+20", (7, 0): "初期ダンス上昇+20 初期ビジュアル上昇+20"}
    mem = _two_copies_rig(monkeypatch, lambda r, c: abil.get((r, c), f"別の能力{r}{c}"), siblings=True)
    assert mem.decided == [(7, 0)]


def test_fix_memory_unique_core_accepts_at_inventory_cell(monkeypatch):
    """N157（12-02 Windows，回忆第 1 格 7 分钟）：库存记的那格卡 / 强化 / 时机一致但能力文字对不上，原来往后 30、往前 6 逐格读
    约 45 格再兜底选回这一格。方案里标了 core_unique（库存里这三项只有这一份）就直接收，只读这一格。"""
    mem, card_of, plan, dev = _core_rig(monkeypatch, (7, 1), lambda r, c: "全然違う能力")
    plan["memory"]["chosen"][3]["core_unique"] = True
    reads = []
    picker = mem.picker(card_of)
    orig = type(picker).read_selected
    monkeypatch.setattr(type(picker), "read_selected", lambda self: reads.append(mem.selected) or orig(self))
    done = fw.fix_memory(dev, plan, read_icons=mem.read_icons, make_picker=lambda: picker)
    assert mem.decided == [(7, 1)] and done and reads == [(7, 1)]


def test_fix_memory_unique_core_beats_number_check(monkeypatch):
    """防回退（N157 + 11-29 数字核对合并）：方案同时带 core_unique 与 vs_same_card、能力数字读得不一样（+26 / +20）：
    按 N157 在库存那一格直接选中，不进 near、不往后读。"""
    mem, card_of, plan, dev = _core_rig(monkeypatch, (7, 1), lambda r, c: "初期ダンス上昇+26")
    plan["memory"]["chosen"][3].update(core_unique=True, vs_same_card="同卡另一份 p0-2-1：质量 1.0（无）")
    reads = []
    picker = mem.picker(card_of)
    orig = type(picker).read_selected
    monkeypatch.setattr(type(picker), "read_selected", lambda self: reads.append(mem.selected) or orig(self))
    done = fw.fix_memory(dev, plan, read_icons=mem.read_icons, make_picker=lambda: picker)
    assert mem.decided == [(7, 1)] and done and reads == [(7, 1)]


def test_fix_memory_not_unique_still_searches(monkeypatch):
    """不唯一（core_unique 没标 / False）：照旧逐格比，库存那格能力文字对不上时不直接收。"""
    mem, card_of, plan, dev = _core_rig(monkeypatch, (7, 1), lambda r, c: "全然違う能力")
    plan["memory"]["chosen"][3]["core_unique"] = False
    reads = []
    picker = mem.picker(card_of)
    orig = type(picker).read_selected
    monkeypatch.setattr(type(picker), "read_selected", lambda self: reads.append(mem.selected) or orig(self))
    fw.fix_memory(dev, plan, read_icons=mem.read_icons, make_picker=lambda: picker)
    assert len(reads) > 1 and mem.decided == [(7, 1)]  # 读了一圈，兜底选回这一格


def test_fix_memory_not_unique_caps_reads_after_core_match(monkeypatch):
    """N169（12-03 Windows 第 13 张，回忆第 2 格 7 分钟）：不唯一、库存那格卡 / 强化 / 时机一致但能力文字对不上，原来往后 30、往前 6、
    同列上下 8 行逐格读一圈（43 格）再兜底选回这一格。读到三项一致的之后往后最多再读 CORE_EXTRA_READS 格、往前 6 格照读、同列不扫，就兜底选它。"""
    mem, card_of, plan, dev = _core_rig(monkeypatch, (7, 1), lambda r, c: "全然違う能力")
    reads = []
    picker = mem.picker(card_of)
    orig = type(picker).read_selected
    monkeypatch.setattr(type(picker), "read_selected", lambda self: reads.append(mem.selected) or orig(self))
    fw.fix_memory(dev, plan, read_icons=mem.read_icons, make_picker=lambda: picker)
    assert mem.decided == [(7, 1)]
    assert fw.CORE_EXTRA_READS == 8 and len(reads) == 16  # 原位 + 往后 8 + 往前 6 + 兜底再选回原位（原来 43 格）


def test_fix_memory_not_unique_still_finds_shifted_copy_with_matching_abilities(monkeypatch):
    """上限内还能找到真正那份：库存那格是另一份同卡同强化同时机的（能力不同），真正那份因新回忆往后挪了 3 格。"""
    mem, _, plan, dev = _core_rig(
        monkeypatch, (7, 1), lambda r, c: "初期ダンス上昇+20" if (r, c) == (8, 1) else "別の能力"
    )
    card_of = lambda r, c: "act-3_039" if (r, c) in ((7, 1), (8, 1)) else f"other{r}{c}"  # noqa: E731
    fw.fix_memory(dev, plan, read_icons=mem.read_icons, make_picker=lambda: mem.picker(card_of))
    assert mem.decided == [(8, 1)]  # (7,1)+3 格 = (8,1)


def test_inventory_position_marks_core_unique():
    from hiro.brain.formation import _core_counts, _inventory_position

    def entry(card, cell, ab):
        return {"cell": cell, "slot": 0, "card": {"card_id": card, "upgrade": 1}, "timing": "start", "stats": {"Vo": 1},
                "abilities": [{"text": ab}]}  # fmt: skip

    rows = [entry("act-3_039", [1, 0], "a"), entry("act-3_039", [2, 0], "b"), entry("men-3_005", [3, 0], "c")]
    counts = _core_counts(rows)
    assert _inventory_position(rows[0], counts)["core_unique"] is False  # 同卡同强化同时机有两份
    assert _inventory_position(rows[2], counts)["core_unique"] is True
    assert "core_unique" not in _inventory_position(rows[2])  # 不给计数时不标（旧调用方）


def test_empty_formation_menu_real_frame_counts_as_on_menu():
    """rc.3 C 写编成 d0a1 停下后的最后一帧（DMM，N.I.A 回忆 17 号，4 格全空）：回忆格认不出卡，但认得出是编成菜单页，
    _restore_filter 靠它判在编成页、去恢复排序 / 筛选。"""
    from pathlib import Path

    from hiro.produce import formation_menu as fm
    from hiro.vision.ocr import screen_texts

    import cv2

    p = Path(__file__).parent / "fixtures" / "formation_menu" / "nia-memory17-empty-dmm-20261208.jpg"
    if not p.exists():
        pytest.skip(f"需要样例 {p}")
    img = cv2.imread(str(p))
    ocr = lambda im: [(t.text, 1.0, tuple(int(v) for v in t.rect)) for t in screen_texts(im)]  # noqa: E731
    assert not any(r.get("known") for r in fm.read_memory_icons(img))
    assert fw._on_menu(fw.Device(shoot=None, click=None, swipe=None, ocr=ocr), img)


# ---------------------------------------------------------------- N291：列表里滑动被当成长按、误开支援卡详情页


def _longpress_list(monkeypatch, *, detail_frames=1, detail_texts=("Lv強化", "上限解放", "サポートアビリティ")):
    """支援卡列表两屏：第 1 屏没有目标，往下滑一次；那一下被当成长按，打开了另一张卡的详情页（detail_frames 次），
    点「≪」回到列表（这时已经滑到第 2 屏）。"""
    clicks, swipes = [], []
    state = {"view": "list1", "detail_left": detail_frames}
    controls = {"cancel": (130, 1180), "decide": (590, 1180), "next": (680, 700)}
    screens = {
        "list1": [{"support_card_id": "s_card-x", "center": (140, 700), "partial": False, "selected": False}],
        "list2": [{"support_card_id": "s_card-2-0007", "center": (360, 700), "partial": False, "selected": False}],
    }

    def read_list(img):
        if img not in screens:
            return None
        sel = state.get("picked")
        cards = [{**c, "selected": c["support_card_id"] == sel} for c in screens[img]]
        return {"cards": cards, "controls": controls, "pages": 1}

    def shoot():
        return state["view"]

    def swipe(*a):
        swipes.append(a)
        if state["view"] == "list1":
            state["view"] = "detail" if state["detail_left"] > 0 else "list2"

    def click(x, y):
        clicks.append((x, y))
        if state["view"] == "detail" and (x, y) == fw.SUPPORT_DETAIL_BACK:
            state["detail_left"] -= 1
            state["view"] = "list2" if state["detail_left"] <= 0 else "list1"
        elif (x, y) == (360, 700):
            state["picked"] = "s_card-2-0007"

    def ocr(img):
        return [(t, 1.0, (0, 0, 1, 1)) for t in detail_texts] if img == "detail" else []

    monkeypatch.setattr(fw, "_list_to_top", lambda dev, rl: {"controls": controls, "pages": 1})
    dev = fw.Device(shoot=shoot, click=click, swipe=swipe, ocr=ocr, sleep=lambda s: None)
    return dev, read_list, clicks, state


def test_pick_support_backs_out_of_a_detail_page_opened_by_long_press(monkeypatch):
    """N291（12-09 Windows 第 61 张）：写支援卡第 2 格时在列表里往下滑找卡，这一下被游戏当成长按，打开了另一张卡的详情页
    （Lv強化 / 上限解放），原来直接报「支援卡选择列表中途消失」停下。认出详情页就点「≪」回列表接着找。"""
    dev, read_list, clicks, _ = _longpress_list(monkeypatch)
    fw.pick_support(dev, "s_card-2-0007", read_list=read_list)
    assert fw.SUPPORT_DETAIL_BACK in clicks and (360, 700) in clicks and clicks[-1] == (590, 1180)


def test_pick_support_stops_when_detail_keeps_coming_back(monkeypatch):
    """误开详情页最多退回 2 次；再开就照旧停下（不在详情页上反复点）。"""
    dev, read_list, clicks, _ = _longpress_list(monkeypatch, detail_frames=5)
    with pytest.raises(fw.FormationWriteError, match="中途消失"):
        fw.pick_support(dev, "s_card-2-0007", read_list=read_list)
    assert clicks.count(fw.SUPPORT_DETAIL_BACK) == fw.LIST_DETAIL_RECOVER_MAX


def test_pick_support_does_not_tap_back_on_an_unknown_screen(monkeypatch):
    """列表不见了、但画面不像支援卡详情页（别的弹窗 / 回到了编成页）：不点「≪」的位置，照旧停下。"""
    dev, read_list, clicks, _ = _longpress_list(monkeypatch, detail_texts=("お知らせ",))
    with pytest.raises(fw.FormationWriteError, match="中途消失"):
        fw.pick_support(dev, "s_card-2-0007", read_list=read_list)
    assert fw.SUPPORT_DETAIL_BACK not in clicks


def test_support_detail_page_recognized_on_real_frame():
    import os
    from pathlib import Path

    from hiro.vision.ocr import screen_texts

    import cv2

    p = (
        Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures"))
        / "support"
        / "support-detail-longpress-dmm-20261209.jpg"
    )
    if not p.exists():
        pytest.skip("需要实机截图 support/support-detail-longpress-dmm-20261209.jpg")
    img = cv2.resize(cv2.imread(str(p)), (720, 1280))
    dev = fw.Device(shoot=lambda: img, click=lambda *a: None, swipe=lambda *a: None,
                    ocr=lambda im: [(t.text, 1.0, tuple(int(v) for v in t.rect)) for t in screen_texts(im)], sleep=lambda s: None)  # fmt: skip
    assert fw.support_detail_open(dev, img)


# ---------------------------------------------------------------- N291 重开：列表滑动太慢被当成长按


def test_support_list_swipes_fast_with_hold(monkeypatch):
    """N291 重开（12-09 第 62 张；066c17a 实机：DMM 上名义 1.0 s 的滑动实际 2–3 s，起步太慢被当成长按、打开详情页；
    0.3 s + 终点停 0.3 s 正常滚、不开详情页）。写编成在支援卡列表里的滑动（回顶 + 往下找）一律 0.3 s + hold。"""
    g = FakeGame(["a", "b", "x", "y", "e"], [[["c", "d"], ["f", "g"]]])
    calls = []
    real = g.swipe

    def swipe(x1, y1, x2, y2, dur=None, hold=None):
        calls.append((dur, hold))
        real(x1, y1, x2, y2, dur)

    g.swipe = swipe
    g.view, g.open_slot = "list", 0  # 列表已经从第 1 格打开（pick_support 的前提）
    dev = g.device()
    fw.pick_support(dev, "g", read_list=g.read_list)
    assert calls and all(c == (fw.LIST_SWIPE_DURATION, fw.LIST_SWIPE_HOLD) for c in calls)
    assert fw.LIST_SWIPE_DURATION <= 0.3 and fw.LIST_SWIPE_HOLD > 0


def test_tool_device_passes_hold_through():
    """写编成的设备包装把 hold 传给真设备（原来只传 duration，hold 丢了）。"""
    from types import SimpleNamespace

    from hiro.produce import formation_menu as fm

    got = []
    d = SimpleNamespace(screenshot=lambda: None, tap=lambda x, y: None, swipe=lambda *a, **k: got.append(k))
    dev = fm.tool_device(d)
    dev.swipe(1, 2, 3, 4, 0.3, 0.3)
    dev.swipe(1, 2, 3, 4)
    assert got[0] == {"duration": 0.3, "hold": 0.3} and got[1] == {"duration": 0.3, "hold": 0.0}


def test_list_to_top_keeps_swiping_until_the_list_stops():
    """N291 重开：滑动改成 0.3 s + hold 后没有惯性，一下只滚约 1.8 行（066c17a 实机：滚动 ≈ 拖动 × 0.89），
    原来固定往回滑 6 下（约 11 行）回不到一页 20 来行的列表顶。现在一直往回滑到列表不动为止（有上限）。"""
    state = {"screen": 15}
    controls = {"cancel": (130, 1180), "decide": (590, 1180), "next": (680, 700)}

    def read_list(img):
        return {"cards": [{"support_card_id": f"s{state['screen']}"}], "controls": controls, "pages": 1, "page": 1}

    def swipe(x1, y1, x2, y2, dur=None, hold=None):
        if y1 < y2:  # 往回滑
            state["screen"] = max(0, state["screen"] - 1)

    dev = fw.Device(shoot=lambda: state["screen"], click=lambda *a: None, swipe=swipe, sleep=lambda s: None)
    r = fw._list_to_top(dev, read_list)
    assert state["screen"] == 0 and r["cards"][0]["support_card_id"] == "s0"


def test_opening_rental_device_passes_hold_to_runtime_device():
    """开局第 2 步自动编成（HIRO_FORMATION_AUTOFIX=1）用 opening._RentalDevice 包一层：支援卡列表滑动带 hold（#527），
    原来它的 swipe 只收 duration，fix_support → pick_support 一滑就 TypeError。"""
    from types import SimpleNamespace

    from hiro.produce import formation_writer as fw
    from hiro.runtime.opening import _RentalDevice

    calls = []
    rt = SimpleNamespace(
        device=SimpleNamespace(swipe=lambda *a, **k: calls.append((a, k))),
        screen=SimpleNamespace(shot=lambda: SimpleNamespace(img=None)),
    )
    dev = _RentalDevice(rt)
    wd = fw.Device(shoot=dev.screenshot, click=dev.click, swipe=dev.swipe, sleep=lambda _: None)
    wd.swipe(*fw.LIST_SWIPE, fw.LIST_SWIPE_DURATION, fw.LIST_SWIPE_HOLD)
    wd.swipe(1, 2, 3, 4)
    assert calls == [
        (fw.LIST_SWIPE, {"duration": fw.LIST_SWIPE_DURATION, "hold": fw.LIST_SWIPE_HOLD}),
        ((1, 2, 3, 4), {"duration": 0.3, "hold": 0.0}),
    ]


def test_numbers_do_not_turn_hif_into_a_one():
    """N301（12-09 Windows 第 62 张，066c17a 定位）：OCR 纠错把「H.I.F」的 I（前面是「.」）纠成 1 →「H.1.F」→ 每个 H.I.F
    多算一个 '1'。H.I.F 专用能力的回忆，读没读到角标就差一个数字（库存 7 个、写编成读到 6 个，真实 5 个）。
    「.」只在前面是数字时才算数字旁边；后面跟「.」也要再往后是数字。真正的数字旁错字照纠。"""
    assert fw._numbers("H.I.F専用重複発動不可") == []
    # OCR 直接把 I 读成 1 / l / 全角点（#530 CodeRabbit）：一样不出数字，前面紧挨的真实数字照留
    assert fw._numbers("H.1.F専用重複発動不可") == []
    assert fw._numbers("H.l.F専用") == []
    assert fw._numbers("H．I．F専用") == []
    assert fw._numbers("スキルカード使用数追加+1H.1.F専用") == ["1"]
    assert fw._numbers("試験ごとに、以降2回まで、スキルカード使用数追加+1H.I.F専用") == ["2", "1"]
    assert fw._numbers("H.l.F専用") == [] and fw._numbers("H.|.F") == []
    assert fw._numbers("ボーナス+2.I%") == ["2.1"]
    assert fw._numbers("上昇+2O") == ["20"]
    assert fw._numbers("ボーナス+I.4%") == ["1.4"]
    assert fw._numbers("+I0") == ["10"]
