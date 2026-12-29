"""#455：导入的回忆（抓包 / 游戏数据）没有扫描时记下的格子位置，开局自动编成按内容在这一片里逐格找。

能力文字样例取自 2026-12-07 作者账号的实机对照（11-30 按片扫描的 OCR 原文 vs 游戏数据导出的主数据原文）：
画面上长能力只显示前半截（「…もっとみる」），后面的数字看不到。"""

from __future__ import annotations

import json

from hiro.produce import formation_writer as fw
from hiro.produce import memory_sig

import pytest

# ------------------------------------------------------------------ 能力数字比对（画面 vs 导入）

SCREEN = [  # anomaly:hajime 「p_card-03-men-3_058」+1 的扫描 OCR 原文
    {"text": "【アノマリー専用】ビジュアルレッスン開始時、40%の…もっとみる"},
    {"text": "初期ビジュアル上昇+15"},
    {"text": "ビジュアルレッスン終了時、30%の確率で体力回復4"},
    {"text": "ボーカルパラメータボーナス+2.1%"},
    {"text": "【アノマリー専用】ダンスレッスン開始時、25％の確率です.もっとみる"},
]
EXPORT = [  # 同一份回忆的游戏数据导出（主数据原文）
    {"text": "【アノマリー専用】ビジュアルレッスン開始時、40%の確率で温存に変更"},
    {"text": "ボーカルパラメータボーナス+2.1%"},
    {"text": "初期ビジュアル上昇+15"},
    {"text": "【アノマリー専用】ダンスレッスン開始時、25%の確率ですべてのスキルカードのパラメータ値増加+2"},
    {"text": "ビジュアルレッスン終了時、30%の確率で体力回复4".replace("复", "復")},
]


def _nums(abilities):
    return memory_sig.ability_numbers(abilities)


def test_screen_distance_tolerates_truncated_abilities():
    """截断的能力后半截的数字（「+2」）画面上看不到，不算差。"""
    assert memory_sig.screen_distance(SCREEN, _nums(EXPORT)) == (0, 1)


def test_screen_distance_rejects_different_numbers():
    other = [dict(a) for a in EXPORT]
    other[1] = {"text": "ボーカルパラメータボーナス+3.5%"}  # 同卡另一份：词条数字不一样
    other[2] = {"text": "初期ビジュアル上昇+20"}
    assert memory_sig.screen_distance(SCREEN, _nums(other)) is None


def test_screen_distance_one_ocr_extra_number_only():
    noisy = [*SCREEN, {"text": "③"}]  # 图标读成数字：多一个
    assert memory_sig.screen_distance(noisy, _nums(EXPORT)) == (1, 1)
    noisier = [*noisy, {"text": "13く"}]
    assert memory_sig.screen_distance(noisier, _nums(EXPORT)) is None
    assert memory_sig.screen_distance(noisier, _nums(EXPORT), slack=2) == (2, 1)


def test_screen_distance_ignores_digits_after_ellipsis_and_merged_lines():
    """实机 OCR：「…」后面读出的乱码数字（sense:hif「13く…3CS」）不算；两条截断的能力被并成一行时按两处截断算。"""
    screen = [{"text": "H.I.F試験ごとに、以降1回まで、飛躍使用後、13く…3CS"}, {"text": "ビジュアルパラメータボーナス+3.5%"},
              {"text": "ビジュアルレッスン終了時、45%の確率で体力回復4"}, {"text": "スキルカード使用数追加+1・スキルカードを引もっとみる"},
              {"text": "ダンスパラメータボーナス+2.1%"}]  # fmt: skip
    full = ["1", "1", "2.1", "3.5", "4", "45"]
    assert memory_sig.screen_distance(screen, full) == (1, 0)  # 只多了「13」
    merged = [{"text": "【アノマリー専用】最終オーディション開始時、45%の…もっとみる【アノマリー専用】2次オーディション開始時、60%の…もっとみる"},
              {"text": "初期Pポイント+30"}]  # fmt: skip
    assert memory_sig.screen_distance(merged, ["2", "3", "30", "45", "60"]) == (0, 1)  # 「2次」读到了 2，只少「+3」


# ------------------------------------------------------------------ 出方案：片、入手时间起点、同卡另几份


def _imp(card_id, *, up=0, timing="mid", stats=None, abilities=None, **kw):
    """导入格式的一份回忆（没有 cell / slot）。"""
    return {
        "card": {"card_id": card_id, "upgrade": up},
        "timing": timing,
        "stats": stats or {"Vo": 0, "Da": 0, "Vi": 15, "hp": 0},
        "abilities": abilities if abilities is not None else [{"text": "初期ビジュアル上昇+15"}],
        **kw,
    }


def test_slice_of_uses_card_plan_and_produce():
    from hiro.state import memory_slices

    plan_of = {"p_card-03-x": "ProducePlanType_Plan3", "p_card-00-y": "ProducePlanType_Common"}.get
    assert memory_slices.slice_of(_imp("p_card-03-x", produce="nia"), plan_of=plan_of) == "anomaly:nia"
    assert memory_slices.slice_of(_imp("p_card-00-y", produce_id="produce-005"), plan_of=plan_of) == "common:nia"
    assert memory_slices.slice_of(_imp("p_card-00-y", slice="logic:hif"), plan_of=plan_of) == "logic:hif"
    assert memory_slices.slice_of(_imp("p_card-03-x"), plan_of=plan_of) is None  # 不知道获得模式
    assert memory_slices.slice_of(_imp("p_card-zz", produce="nia"), plan_of=plan_of) is None  # 卡的流派查不到


def test_acquired_at_forms():
    from hiro.brain.formation import acquired_at

    assert acquired_at({"shotTime": "1781976001989"}) == pytest.approx(1781976001.989)
    assert acquired_at({"acquired_at": 1781976001}) == 1781976001
    assert acquired_at({"acquired_at": "2026-06-20T12:00:00+09:00"}) == pytest.approx(1781924400)
    assert acquired_at({"acquired_at": "昨天"}) is None and acquired_at({}) is None


def test_content_targets_get_slice_start_and_rivals():
    from hiro.brain import formation

    a = _imp("p_card-03-x", slice="anomaly:nia", shotTime="1700000003000")
    b = _imp("p_card-03-x", slice="anomaly:nia", shotTime="1700000001000", stats={"Vo": 0, "Da": 0, "Vi": 20, "hp": 0},
             abilities=[{"text": "初期ビジュアル上昇+20"}])  # fmt: skip
    c = _imp("p_card-03-z", slice="anomaly:nia", shotTime="1700000002000")
    d = _imp("p_card-03-x", slice="anomaly:hif", stats={"Vo": 15, "Da": 0, "Vi": 0, "hp": 0})  # 别的片、没有入手时间
    twin = json.loads(json.dumps(a))  # 一模一样的另一份：选哪份都一样，不算对手
    del twin["shotTime"]
    idx = formation.content_index([a, b, c, d, twin])
    pa = formation._inventory_position(a, content=idx.get(id(a)))
    assert pa["locate"] == "content" and pa["slice"] == "anomaly:nia" and "cell" not in pa
    assert pa["est"] == 0 and idx[id(c)]["est"] == 1 and idx[id(b)]["est"] == 2  # 片内按入手新到旧
    assert pa["numbers"] == ["15"] and pa["stats"] == a["stats"] and pa["signature"] == memory_sig.signature(a)
    assert [r["numbers"] for r in pa["rivals"]] == [["20"], ["15"]]  # b（同片）、d（别的片也算，宁可多比）
    assert idx[id(d)]["est"] is None


def test_scan_records_keep_cell_path():
    from hiro.brain import formation

    raw = {"cell": [3, 1], "slot": 10, "stats": {"Vo": 0, "Da": 52, "Vi": 64, "hp": 0}, "slice": "common:nia",
           "card": {"card_id": "p_card-x", "upgrade": 0}, "abilities": [{"text": "初期ビジュアル上昇+15"}]}  # fmt: skip
    assert formation.content_index([raw]) == {}
    assert "locate" not in formation._inventory_position(raw)


def test_select_memories_marks_imported_for_content_search(monkeypatch):
    from hiro.brain.formation import select_memories
    from hiro.state import memory_slices

    # CI 没有模拟器主数据：技能卡的プラン按卡号前缀给（p_card-01 = センス）
    monkeypatch.setattr(memory_slices, "_card_plan", lambda cid: "ProducePlanType_Plan1" if "-01-" in cid else None)

    rows = [_imp(cid, up=1, timing="start", produce="hajime", shotTime=str(1700000000000 + i))
            for i, cid in enumerate(["p_card-01-men-2_037", "p_card-01-act-3_185", "p_card-01-act-2_001", "p_card-01-men-2_104"])]  # fmt: skip
    r = select_memories({"entries": rows}, plan="ProducePlanType_Plan1", profile="sense_spotlight")
    assert len(r["chosen"]) == 4
    for c in r["chosen"]:
        assert c["locate"] == "content" and c["slice"] == "sense:hajime" and c["key"] and "cell" not in c
    by_card = {c["card_id"]: c["est"] for c in r["chosen"]}
    assert by_card["p_card-01-men-2_104"] == 0 and by_card["p_card-01-men-2_037"] == 3


def test_slice_of_gift_memory_is_in_no_slice():
    """赠送回忆（游戏数据 gift=True，没有 produceId）在「獲得シナリオ」筛选里哪一片都不出现（#454 第 15 条）；
    12-07 的转换按「hif-gift 归 hif」给过 produce=hif，标了 gift 就不认 produce。"""
    from hiro.state import memory_slices

    plan_of = {"p_card-01-x": "ProducePlanType_Plan1"}.get
    assert memory_slices.slice_of(_imp("p_card-01-x", produce="hif", gift=True), plan_of=plan_of) is None
    assert memory_slices.slice_of(_imp("p_card-01-x", gift=True), plan_of=plan_of) is None
    assert memory_slices.slice_of(_imp("p_card-01-x", produce="hif", gift=False), plan_of=plan_of) == "sense:hif"


def test_select_memories_skips_imported_without_slice_and_says_why(monkeypatch):
    """rc.3 C（12-08 Windows，N.I.A 方案 ttmr-3-007）：方案 4 份里 2 份是 H.I.F 赠送回忆，写编成时在 sense:hif 片
    逐格找了 39 格（约 4.6 分钟）找不到、停下。算不出在哪一片的导入回忆不当成能自动编成的：不选，方案里写明要手动放。"""
    from hiro.brain.formation import select_memories
    from hiro.state import memory_slices

    monkeypatch.setattr(memory_slices, "_card_plan", lambda cid: "ProducePlanType_Plan1" if "-01-" in cid else None)
    cards = ["p_card-01-men-2_037", "p_card-01-act-3_185", "p_card-01-act-2_001", "p_card-01-men-2_104",
             "p_card-01-men-2_043", "p_card-01-act-1_021"]  # fmt: skip
    rows = [
        _imp(cid, up=1, timing="start", produce="nia", shotTime=str(1700000000000 + i)) for i, cid in enumerate(cards)
    ]
    rows[0]["gift"] = True  # 赠送回忆（旧转换还带着 produce=hif / nia）
    rows[2].pop("produce")  # 不知道获得模式
    r = select_memories({"entries": rows}, plan="ProducePlanType_Plan1", profile="sense_spotlight")
    chosen = {c["card_id"] for c in r["chosen"]}
    assert "p_card-01-men-2_037" not in chosen and "p_card-01-act-2_001" not in chosen and len(chosen) == 4
    assert all(c["locate"] == "content" and c["slice"] == "sense:nia" for c in r["chosen"])
    manual = {m["card_id"]: m["why"] for m in r["manual_only"]}
    assert "赠送回忆" in manual["p_card-01-men-2_037"] and "获得模式" in manual["p_card-01-act-2_001"]
    assert any("不能自动编成" in n and "手动" in n for n in r["notes"])


def test_select_memories_scan_records_unaffected(monkeypatch):
    """扫描出来的库存（有格子位置）照旧，不进 manual_only。"""
    from hiro.brain.formation import select_memories
    from hiro.state import memory_slices

    monkeypatch.setattr(memory_slices, "_card_plan", lambda cid: "ProducePlanType_Plan1" if "-01-" in cid else None)
    rows = [dict(_imp(cid, up=1, timing="start"), cell=[0, i], slot=i)
            for i, cid in enumerate(["p_card-01-men-2_037", "p_card-01-act-3_185", "p_card-01-act-2_001", "p_card-01-men-2_104"])]  # fmt: skip
    r = select_memories({"entries": rows}, plan="ProducePlanType_Plan1", profile="sense_spotlight")
    assert len(r["chosen"]) == 4 and not r.get("manual_only")


# ------------------------------------------------------------------ 写编成：按内容逐格找


def _screen(card_id, *, up=0, timing="mid", stats=None, abilities=None):
    """选择页上读到的一格（memory_picker.read_selected 的格式）。"""
    return {
        "card": {"card_id": card_id, "upgrade": up},
        "timing": timing,
        "stats": stats or {"Vo": 100, "Da": 100, "Vi": 115, "hp": 0},
        "abilities": abilities if abilities is not None else [{"text": "初期ビジュアル上昇+15"}],
    }


def _target(
    card_id="p_card-03-x", *, est=None, rivals=(), up=0, timing="mid", stats=None, abilities=None, slice_="anomaly:nia"
):
    raw = _imp(card_id, up=up, timing=timing, stats=stats, abilities=abilities)
    from hiro.produce.memory_picker import entry_key

    t = {"card_id": card_id, "key": entry_key(raw), "locate": "content", "slice": slice_, "est": est,
         "numbers": memory_sig.ability_numbers(raw["abilities"]), "stats": raw["stats"], "rivals": list(rivals)}  # fmt: skip
    if slice_ is None:
        del t["slice"]
    return t


class ContentPicker:
    """回忆选择页（假）：套过筛选后列表是 cells（按入手新到旧），每行 3 格。"""

    def __init__(self, cells):
        self.cells = list(cells)
        self.selected = None
        self.reads: list[int] = []
        self.decided: list[int] = []
        self.slices: list[str] = []
        self.cancelled = False
        self.iter_end = None

    def select_checked(self, cell):
        self.selected = cell["row"] * 3 + cell["col"]
        return True, "picker"

    def read_selected(self):
        self.reads.append(self.selected)
        return self.cells[self.selected]

    def click(self, x, y):
        assert (x, y) == fw.PICKER_DECIDE, "选择页里只点格子和「決定」"
        self.decided.append(self.selected)

    def sleep(self, s):
        pass

    def cancel(self):
        self.cancelled = True
        return True


@pytest.fixture
def picker_env(monkeypatch):
    from hiro.produce import memory_filter, memory_picker

    def iter_rows(p):
        n = len(p.cells)
        for g in range((n + 2) // 3):
            yield g, [{"row": g, "col": c, "center": (0, 0)} for c in range(3) if g * 3 + c < n]
        p.iter_end = "bottom"

    monkeypatch.setattr(memory_picker, "iter_rows", iter_rows)
    monkeypatch.setattr(memory_filter, "apply_slice", lambda p, k: p.slices.append(k))


def _others(n):
    return [_screen(f"p_card-03-o{i}") for i in range(n)]


def test_content_pick_reads_estimated_cell_first(picker_env):
    cells = _others(10)
    cells[7] = _screen("p_card-03-x")
    p = ContentPicker(cells)
    fw.pick_memory(p, _target(est=7))
    assert p.slices == ["anomaly:nia"] and p.reads == [7] and p.decided == [7]


def test_content_pick_follows_new_memories_pushing_list(picker_env):
    """导入后又打了两局：新回忆排在最前，这一份往后挪 2 格。"""
    cells = _others(12)
    cells[9] = _screen("p_card-03-x")
    p = ContentPicker(cells)
    fw.pick_memory(p, _target(est=7))
    assert p.decided == [9] and p.reads[:3] == [7, 8, 9]


def test_content_pick_without_start_reads_from_top(picker_env):
    cells = _others(8)
    cells[5] = _screen("p_card-03-x")
    p = ContentPicker(cells)
    fw.pick_memory(p, _target(est=None))
    assert p.reads == [0, 1, 2, 3, 4, 5] and p.decided == [5]


def test_content_pick_far_from_start_falls_back_to_whole_slice(picker_env):
    cells = _others(60)
    cells[1] = _screen("p_card-03-x")
    p = ContentPicker(cells)
    fw.pick_memory(p, _target(est=50))
    assert p.decided == [1]


def test_content_pick_not_found_cancels_and_stops(picker_env):
    p = ContentPicker(_others(9))
    with pytest.raises(fw.FormationWriteError, match="按内容"):
        fw.pick_memory(p, _target(est=3))
    assert p.decided == [] and p.cancelled and sorted(set(p.reads)) == list(range(9))


def test_content_pick_skips_same_card_other_copy(picker_env):
    """推算的那格是同卡另一份（能力数字更像对手）：不选，接着找。"""
    rival = {"numbers": ["20"], "stats": {"Vo": 0, "Da": 0, "Vi": 20, "hp": 0}}
    cells = _others(9)
    cells[4] = _screen("p_card-03-x", abilities=[{"text": "初期ビジュアル上昇+20"}])
    cells[6] = _screen("p_card-03-x")
    p = ContentPicker(cells)
    fw.pick_memory(p, _target(est=4, rivals=[rival]))
    assert p.decided == [6]


def test_content_pick_without_rivals_tolerates_two_noise_numbers(picker_env):
    """库存里这张卡只有这一份：卡 / 强化 / 时机对上、能力数字多读两个（「13く…3CS」）也是它。"""
    cells = _others(6)
    cells[2] = _screen("p_card-03-x", abilities=[{"text": "初期ビジュアル上昇+15"}, {"text": "13く…3CS"}])
    p = ContentPicker(cells)
    fw.pick_memory(p, _target(est=2))
    assert p.decided == [2]


def test_content_pick_checks_card_upgrade_and_timing(picker_env):
    cells = [_screen("p_card-03-x", up=1), _screen("p_card-03-x", timing="start"), _screen("p_card-03-x")]
    p = ContentPicker(cells)
    fw.pick_memory(p, _target(est=0))
    assert p.decided == [2]


# 两份同卡、能力数字一样（截断藏住了不同的那个数字）、只差属性：画面属性 = 编成其余几格的合计（常数偏移）+ 这一份
TIE_A = {"Vo": 0, "Da": 0, "Vi": 15, "hp": 0}
TIE_B = {"Vo": 15, "Da": 0, "Vi": 0, "hp": 0}
OFFSET = {"Vo": 40, "Da": 52, "Vi": 64, "hp": 3}


def _shown(stats):
    return {k: stats[k] + OFFSET[k] for k in stats}


def test_content_pick_tie_resolved_by_stats(picker_env):
    cells = _others(9)
    cells[3] = _screen("p_card-03-x", stats=_shown(TIE_B))
    cells[5] = _screen("p_card-03-x", stats=_shown(TIE_A))
    p = ContentPicker(cells)
    fw.pick_memory(p, _target(est=3, stats=TIE_A, rivals=[{"numbers": ["15"], "stats": TIE_B}]))
    assert p.decided == [5]


def test_content_pick_tie_unresolved_stops(picker_env):
    """只找到一份分不清的（另一份不在这片里）：不猜，停下。"""
    cells = _others(9)
    cells[3] = _screen("p_card-03-x", stats=_shown(TIE_A))
    p = ContentPicker(cells)
    with pytest.raises(fw.FormationWriteError, match="分不清"):
        fw.pick_memory(p, _target(est=3, stats=TIE_A, rivals=[{"numbers": ["15"], "stats": TIE_B}]))
    assert p.decided == [] and p.cancelled


def test_content_pick_without_slice_stops_before_touching_list(picker_env):
    p = ContentPicker(_others(3))
    with pytest.raises(fw.FormationWriteError, match="获得模式"):
        fw.pick_memory(p, _target(est=0, slice_=None))
    assert p.slices == [] and p.reads == [] and p.decided == []


def test_fix_memory_accepts_content_targets(picker_env, monkeypatch):
    from hiro.produce import memory_filter, memory_picker

    monkeypatch.setattr(memory_filter, "read_state", lambda p: {"sort": "アイドル"})
    monkeypatch.setattr(memory_filter, "restore", lambda p, st, **kw: True)
    monkeypatch.setattr(memory_picker, "picker_open", lambda boxes: True)
    slots = ["act-2_062", "men-3_012", "act-3_050", "men-1_035"]
    want = "p_card-03-act-3_039"
    cells = _others(9)
    cells[4] = _screen(want)
    p = ContentPicker(cells)
    p.shoot = lambda: "picker"
    p.ocr = lambda img: []
    decide = p.click
    p.click = lambda x, y: (decide(x, y), slots.__setitem__(3, "act-3_039"))  # 「決定」后编成第 4 格换成这份

    plan = {"memory": {"chosen": [{"card_id": "p_card-02-act-2_062"}, {"card_id": "p_card-00-men-3_012"},
                                  {"card_id": "p_card-02-act-3_050"}, {**_target(want, est=4), "card_id": want}]}}  # fmt: skip
    dev = fw.Device(shoot=lambda: "step3", click=lambda x, y: None, swipe=lambda *a: None, sleep=lambda s: None)
    done = fw.fix_memory(
        dev, plan, read_icons=lambda img: [{"card": c, "known": True} for c in slots], make_picker=lambda: p
    )
    assert done == [{"slot": 3, "from": "men-1_035", "to": "act-3_039"}] and p.decided == [4]


# ------------------------------------------------------------------ 开局前的库存新旧检查


def test_content_plan_skips_position_staleness(tmp_path, monkeypatch):
    """按内容找的回忆不靠位置：导入后打了很多局也不要求重扫（位置检查只管扫描记录）。"""
    from datetime import datetime

    from hiro.cli import cmd_run
    from hiro.cli.store import Store

    plan = {
        "created": "2026-12-07 10:00:00",
        "memory": {"set": 9, "chosen": [{"locate": "content", "slice": "logic:hajime"}]},
    }
    path = tmp_path / "formation-plan.json"
    path.write_text(json.dumps(plan), encoding="utf-8")
    Store(tmp_path / "hiro.db")
    monkeypatch.setattr(Store, "slice_coverage", lambda self: {"logic:hajime": {"scanned_at": "2026-12-07 09:00:00"}})
    ended = datetime.strptime("2026-12-07 11:00:00", "%Y-%m-%d %H:%M:%S").timestamp()
    for i in range(cmd_run.STALE_NEW_OK + 1):
        d = tmp_path / "jobs" / f"20261207-1{i:05d}-aaaa"
        d.mkdir(parents=True, exist_ok=True)
        (d / "job.json").write_text(
            json.dumps({"kind": "hajime", "state": "done", "ended_at": ended}), encoding="utf-8"
        )
    cmd_run._check_memory_freshness(path, tmp_path)  # 不拦


def test_content_pick_logs_start_and_where_found(picker_env, caplog):
    """#471 后续：实机日志里要看得出推算起点准不准——起点是第几格、第几次读中、和起点差几格。"""
    import logging

    cells = _others(12)
    cells[9] = _screen("p_card-03-x")
    p = ContentPicker(cells)
    with caplog.at_level(logging.INFO):
        fw.pick_memory(p, dict(_target(est=7), name="シュプレヒコール"))
    assert "按内容找「シュプレヒコール」：推算起点第 8 格" in caplog.text
    assert "anomaly:nia" not in caplog.text
    assert "第 10 格读中（读了 3 格，比推算起点往后 2 格）" in caplog.text


def test_content_pick_logs_how_many_read_when_not_found(picker_env, caplog):
    import logging

    p = ContentPicker(_others(9))
    with caplog.at_level(logging.INFO), pytest.raises(fw.FormationWriteError):
        fw.pick_memory(p, dict(_target(est=None), name="シュプレヒコール"))
    assert "没有入手时间、从头读" in caplog.text and "没读中（读了 9 格）" in caplog.text


def test_real_import_without_gift_produce_not_chosen():
    """rc.3 C 实机复现（12-08 Windows）：19 份赠送回忆 produce 留空导入，plan formation --idol i_card-ttmr-3-007 --mode nia
    原来照样选上 act-2_001+1 start（hif-gift-001，slice 为空），写编成时找不到。现在不选，方案里写明；选上的都有片。
    数据在私有 fixtures；要主数据（HIRO_MASTER_DB）。"""
    from pathlib import Path

    from hiro.brain.formation import select_memories
    from hiro.state.catalog import CatalogUnavailable
    from hiro.state.memory_priority import profile_for_idol

    p = Path(__file__).parent / "fixtures" / "memory_import" / "acc1-nogift-20261208.json"
    if not p.exists():
        pytest.skip(f"需要样例 {p}")
    inv = json.loads(p.read_text(encoding="utf-8"))
    try:
        r = select_memories(inv, plan="ProducePlanType_Plan1", profile=profile_for_idol("i_card-ttmr-3-007")[0])
    except CatalogUnavailable:
        pytest.skip("没有主数据")
    assert len(r["chosen"]) == 4 and all(c["locate"] == "content" and c.get("slice") for c in r["chosen"])
    assert not any(c["card_id"].endswith("act-2_001") and c["timing"] == "start" for c in r["chosen"])
    gifts = {(m["card_id"], m["why"]) for m in r["manual_only"]}
    assert ("p_card-01-act-2_001", "不知道是哪个获得模式（初 / N.I.A / H.I.F）的") in gifts
    # 19 份赠送回忆里センス / 共通的才参与选（别的流派先筛掉了），都没有获得模式
    raw = {(e["card"]["card_id"], e["timing"]) for e in inv["entries"] if not e.get("produce")}
    assert r["manual_only"] and all((m["card_id"], m.get("timing", "start")) for m in r["manual_only"])
    assert all(m["card_id"] in {c for c, _t in raw} for m in r["manual_only"])
    strong = [m for m in r["manual_only"] if m["would_choose"]]
    # d0a1 方案里那两份赠送回忆（存在感 / シュプレヒコール）分数够进方案：点名；其余只报份数
    assert {m["card_id"] for m in strong} == {"p_card-01-act-2_001", "p_card-01-men-2_037"}
    assert all(
        not m["name"].startswith("p_card") and any(m["name"] in n and "手动" in n for n in r["notes"]) for m in strong
    )


def test_content_pick_logs_direct_hit_on_start(picker_env, caplog):
    """rc.3 C 第二轮（job 1f0b）：起点直接读中也要写一行，原来只有挪了位置才写（4 份只有 1 份有日志）。"""
    import logging

    cells = _others(10)
    cells[7] = _screen("p_card-03-x")
    with caplog.at_level(logging.INFO):
        fw.pick_memory(ContentPicker(cells), dict(_target(est=7), name="X"))
    assert "「X」在第 8 格读中（读了 1 格，就是推算起点）" in caplog.text
