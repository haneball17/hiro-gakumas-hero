"""N284 / N285（12-08 Windows，第 58 张初 PRO）：写回忆编成约 20 分钟。H.I.F 片在扫描后多了 2 份新回忆，方案那份挪了 2 格；
那一格卡 / 强化 / 时机一致、能力文字像，但数字和方案不完全一样，又标了「同卡另一份」：往后读 8 格、往前 6 格，再从顶部走回去选它
（每格约 7 s，一格 5–6 分钟），日志「没有能力数字完全一样的，选了能力文字最像的一份」——也说不清选的是不是方案那份。

- 方案记下同一片里三项一样的另几份的能力数字（rivals）：选择页只列这一片，别的片的同卡回忆不会出现；
  读到数字差一点的那份，比同片每一份都更像方案那份就当场选（N285 判得清、N284 不再兜一圈）；
- 同一片按已确认的偏移先读（片和片挪的格数不一样），那一格三项一致、能力像就选；兜底选的不算确认；
- 能力数字按多重集比（不看顺序）；数字对不上的候选记日志、存一帧。"""

import json
from types import SimpleNamespace as NS

from hiro.produce import formation_writer as fw
from hiro.produce import memory_picker

import pytest

CARD = "p_card-02-men-3_002"
WANT_TEXT = ["ダンスパラメータボーナス+2.8%", "初期ビジュアル上昇+15", "試験ごとに、以降1回まで、ひなたぼっこ使用後", "ボーカルパラメータボーナス+2.1%"]  # fmt: skip


def _key(texts, card=CARD):
    return json.dumps(
        [card, 1, "mid", 59, 120, 15, 0, [{"text": t, "disabled": False} for t in texts]], ensure_ascii=False
    )


SLIP = ["ダンスパラメータボーナス+2.8%", "初期ビジュアル上昇+16", "試験ごとに、以降1回まで、ひなたぼっこ使用後", "ボーカルパラメータボーナス+2.1%"]  # fmt: skip


class Rig:
    """3 列列表；cells：位置 → 内容键（没写的是别的卡）。记读过的位置和点「決定」时选中的位置。"""

    def __init__(self, monkeypatch, cells, rows=40):
        self.cells, self.reads, self.decided, self.snaps, self.sel = cells, [], [], [], None
        monkeypatch.setattr(
            memory_picker,
            "iter_rows",
            lambda p: ((g, [{"row": g, "col": c, "center": (0, 0)} for c in range(3)]) for g in range(rows)),
        )
        monkeypatch.setattr(fw, "memory_key", lambda e: e["k"])
        from hiro.produce import memory_filter

        monkeypatch.setattr(memory_filter, "apply_slice", lambda picker, s: None)

    def picker(self):
        rig = self

        def select_checked(cell):
            rig.sel = cell["row"] * 3 + cell["col"]
            return True, "picker"

        def read():
            rig.reads.append(rig.sel)
            return {"k": rig.cells.get(rig.sel, _key(["別の能力"], card=f"p_card-00-x-{rig.sel}"))}

        return NS(select_checked=select_checked, read_selected=read, click=lambda *a: rig.decided.append(rig.sel),
                  sleep=lambda s: None, cancel=lambda: True, shoot=lambda: "frame",
                  snap=lambda img, tag: rig.snaps.append(tag))  # fmt: skip


def _target(pos=66, *, rivals=None, slice_="logic:hif", siblings=True):
    t = {"cell": [pos // 3, pos % 3], "key": _key(WANT_TEXT), "slice": slice_,
         "vs_same_card": "同卡另一份 p1-3-0：质量 13.5" if siblings else "库存里只有这一份"}  # fmt: skip
    if rivals is not None:
        t["rivals"] = rivals
    return t


# ---------------------------------------------------------------- N285：判得清是不是方案那份
def test_no_rival_in_slice_takes_near_copy_at_once(monkeypatch):
    """同一片里没有三项一样的另一份（别的片的同卡回忆选择页不列）：数字读差一个也是方案那份，读 1 格就选。"""
    rig = Rig(monkeypatch, {68: _key(SLIP)})
    fw.pick_memory(rig.picker(), _target(rivals=[]), hint={"slice": {"logic:hif": 2}} | {"d": 2})
    assert rig.decided == [68] and rig.reads == [68]


def test_closer_than_rivals_takes_near_copy(monkeypatch):
    """12-08 实况：方案那份挪到 68，数字读差一个（+15 → +16）；同片另几份最近的差 2 个以上：比它们都像，当场选，不往后读。"""
    rivals = [["1", "15", "2.1", "30"], ["1", "15", "2.1", "2.1", "2.8", "10", "15"]]
    rig = Rig(monkeypatch, {68: _key(SLIP)})
    fw.pick_memory(rig.picker(), _target(rivals=rivals))
    assert rig.decided == [68] and rig.reads == [66, 67, 68]


def test_rival_as_close_is_not_taken(monkeypatch):
    """读到的数字和同片另一份一样近（甚至就是它）：不当场选；往后找到数字完全一样的方案那份。"""
    rival = ["1", "15", "16", "2.1", "2.8"]  # 另一份正好就是 SLIP 那组数字
    rig = Rig(
        monkeypatch, {67: _key(SLIP[:1] + ["初期ビジュアル上昇+16 初期ダンス上昇+15"] + SLIP[2:]), 70: _key(WANT_TEXT)}
    )
    fw.pick_memory(rig.picker(), _target(rivals=[rival]))
    assert rig.decided == [70]


def test_old_plan_without_rivals_keeps_old_flow(monkeypatch):
    """旧方案没有 rivals：照旧（往后找完才回来选最像的那份），不当场选。"""
    rig = Rig(monkeypatch, {68: _key(SLIP)})
    fw.pick_memory(rig.picker(), _target(rivals=None))
    assert rig.decided == [68] and len(rig.reads) > 3
    assert any(t.startswith("near-pos066-at068") for t in rig.snaps)  # 数字对不上的候选存了一帧


def test_numbers_compared_as_multiset():
    assert fw._same_numbers("初期ダンス上昇+20 確率40%", "確率40% 初期ダンス上昇+20")
    assert not fw._same_numbers("初期ダンス上昇+20", "初期ダンス上昇+10")


# ---------------------------------------------------------------- N284：同一片按确认过的偏移先读
def test_same_slice_offset_reused_and_near_accepted(monkeypatch):
    """第一份在 H.I.F 片挪了 +2 格（数字完全一样，确认）；同片第二份先读 pos+2，数字差一个也选：一格搞定。"""
    hint: dict = {}
    rig = Rig(monkeypatch, {68: _key(WANT_TEXT), 36: _key(SLIP)})
    fw.pick_memory(rig.picker(), _target(66), hint=hint)
    assert hint["slice"] == {"logic:hif": 2}
    rig.reads.clear()
    fw.pick_memory(rig.picker(), _target(34), hint=hint)  # 旧方案（没有 rivals）也靠同片偏移
    assert rig.decided[-1] == 36 and rig.reads == [36]


def test_other_slice_does_not_use_offset(monkeypatch):
    """别的片不套用这一片的偏移（12-08：nia 0、hajime +1、hif +2）：先读库存那一格。"""
    hint = {"d": 2, "slice": {"logic:hif": 2}}
    rig = Rig(monkeypatch, {60: _key(WANT_TEXT)})
    fw.pick_memory(rig.picker(), _target(60, slice_="logic:hajime"), hint=hint)
    assert rig.decided == [60] and rig.reads == [60]


def test_fallback_pick_does_not_confirm_slice_offset(monkeypatch):
    """兜底选的（near / 卡一致）不算确认：不记进同片偏移。"""
    hint: dict = {}
    rig = Rig(monkeypatch, {68: _key(SLIP)})
    fw.pick_memory(rig.picker(), _target(rivals=None), hint=hint)
    assert rig.decided == [68] and "logic:hif" not in hint.get("slice", {})


# ---------------------------------------------------------------- 出方案：同片 rivals
def test_slice_rivals_from_inventory():
    from hiro.brain.formation import _inventory_position, _slice_rivals

    def raw(slot, slice_, nums_text):
        return {"cell": [slot // 3, slot % 3], "slot": slot, "slice": slice_, "stats": {"Vo": 1, "Da": 2, "Vi": 0, "hp": 0},
                "card": {"card_id": CARD, "upgrade": 1}, "timing": "mid", "abilities": [{"text": nums_text}]}  # fmt: skip

    a, b, c = raw(66, "logic:hif", "+2.8% +15"), raw(77, "logic:hif", "+15 +30"), raw(11, "logic:nia", "+2.8% +15")
    rows = [a, b, c]
    riv = _slice_rivals(rows)
    pos = _inventory_position(a, {}, None, riv)
    assert pos["rivals"] == [["15", "30"]]  # 只算同一片的（nia 那份不在选择页里）
    assert _inventory_position(c, {}, None, riv)["rivals"] == []


@pytest.mark.parametrize(("got", "ok"), [(SLIP, True), (["+99", "+98", "+97", "+96"], False)])
def test_closer_than_rivals_unit(got, ok):
    assert fw.closer_than_rivals(_key(got), _key(WANT_TEXT), [["1", "15", "2.1", "30"]]) is ok


def test_slice_offset_does_not_override_rival_evidence(monkeypatch):
    """#496 review：同片前一格确认了 +2，但这一片挪得不均匀（中间分解 / 用掉了一份），pos+2 那格是相邻的同卡另一份：
    读到的数字和 rivals 里那份一样（差 0）、和方案差 4。偏移这条不能把证据盖掉：不当场选，往下找到方案那份（这里只挪了 +1）。"""
    other = [
        "ダンスパラメータボーナス+3.5%",
        "初期ビジュアル上昇+20",
        "試験ごとに、以降1回まで、ひなたぼっこ使用後",
        "ボーカルパラメータボーナス+2.1%",
    ]
    rig = Rig(monkeypatch, {36: _key(other), 35: _key(WANT_TEXT)})
    hint = {"d": 2, "slice": {"logic:hif": 2}}
    fw.pick_memory(rig.picker(), _target(34, rivals=[["1", "2.1", "3.5", "20"]]), hint=hint)
    assert rig.decided == [35] and rig.reads[0] == 36


def test_slice_offset_still_used_without_rivals_evidence(monkeypatch):
    """rivals 里没有和读到的一样近的（同片另几份都差得远）：偏移这条照样当场选。"""
    rig = Rig(monkeypatch, {36: _key(SLIP)})
    hint = {"d": 2, "slice": {"logic:hif": 2}}
    fw.pick_memory(rig.picker(), _target(34, rivals=[["10", "40", "40", "50"]]), hint=hint)
    assert rig.decided == [36] and rig.reads == [36]
