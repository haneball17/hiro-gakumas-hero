"""N315（12-10 Windows 账号 1）：同一批回忆在不同次扫描里读到的属性带不同的常数偏移，增量补扫一份也认不出。

数据是实机扫描片段（tests/data/n315-memory-offset.json，原始数据在 digital-hiro/.temp/n315-incremental）：
- 2683（H.I.F 17 号空编成）和 4a72（N.I.A 16 号空编成）读的 common:hif，卡的顺序一样，属性差一个常数；
- 4f2a 和 2391（都是 N.I.A 16 号，相隔几分钟）读的 sense:hajime 前 12 份，属性一模一样。
同一个编成上下文隔天也会变（4d2a→2683 都是 H.I.F 17 号，0 份认出），所以不能靠比上下文挡住：偏移是这个模式当前选中的
支援卡编成的平加成（N312，12-13 b27f1e3 在 MuMu 上切支援编成 1 / 20 重扫定的），不在 context 里。
同一对扫描之间，所有片的偏移是同一个常数向量（12-07～12-10 六次扫描、12 片逐对回放，见 digital-hiro/.temp/n315-incremental/replay），
所以 KnownSet 从读到的回忆里估出这个向量、扣掉再认。"""

import json
from pathlib import Path

from hiro import memory_scan
from hiro.cli.store import Store, _at_slot
from hiro.memory_refresh import PlanMemoryMissing, check_plan_memories
from hiro.produce import memory_picker as mp
from hiro.produce.memory_sig import KnownSet, signature

import pytest

DATA = json.loads((Path(__file__).parent / "data" / "n315-memory-offset.json").read_text(encoding="utf-8"))
HIF17, NIA16 = DATA["n315_2683_hif17"], DATA["n315_4a72_nia16"]
SAME_A, SAME_B = DATA["n315_4f2a_nia16"], DATA["n315_2391_nia16"]


def _ents(run):
    return [dict(e) for e in run["entries"]]


def _ident(rows):
    return [(e["card"]["card_id"], e["stats"], e.get("cell")) for e in rows]


OFFSET = {"Vo": -114, "Da": -13, "Vi": 111, "hp": 0}  # 4a72（N.I.A 16 号）读数 − 2683（H.I.F 17 号）读数


def _shift(e, d):
    return dict(e, stats={k: v + d.get(k, 0) for k, v in e["stats"].items()})


def test_known_set_recognizes_memories_read_with_another_offset():
    """偏移不同：精确比一份也认不出；先按这批读数估出常数偏移（fit）再认，除了 OCR 读岔的那格都认出。
    读岔的是第 [2, 2] 格：能力数字两次差 2 个，不是偏移的问题。"""
    exact = KnownSet(_ents(HIF17), offset=False)
    assert sum(exact.take(e) for e in _ents(NIA16)) == 0
    ks = KnownSet(_ents(HIF17)).fit(_ents(NIA16))
    assert ks.offset == OFFSET
    assert [e["cell"] for e in _ents(NIA16) if not ks.take(e)] == [[2, 2]]


def test_take_locks_the_offset_once_two_memories_agree():
    """补扫时一格一格认（memory_picker 连续 3 格已知就停）：第一格只投票，第二格同一个偏移再出现就锁定，之后按它认。"""
    ks = KnownSet(_ents(HIF17))
    got = [ks.take(e) for e in _ents(NIA16)]
    assert got[0] is False and got[1] is True and ks.offset == OFFSET
    assert sum(got) == 9


def test_same_offset_is_recognized_from_the_first_memory():
    """偏移一样（同一天、同一编成）：第一格就认出，偏移是 0。"""
    ks = KnownSet(_ents(SAME_A))
    assert [ks.take(e) for e in _ents(SAME_B)] == [True] * len(SAME_B["entries"])
    assert ks.offset == {"Vo": 0, "Da": 0, "Vi": 0, "hp": 0}


def test_no_common_offset_recognizes_nothing():
    """每格差的不一样（不是同一个常数）：估不出偏移，一份也不认。"""
    noisy = [_shift(e, {"Vo": 7 * (i + 1)}) for i, e in enumerate(_ents(NIA16))]
    ks = KnownSet(_ents(HIF17)).fit(noisy)
    assert ks.offset is None and sum(ks.take(e) for e in noisy) == 0
    ks = KnownSet(_ents(HIF17))
    assert sum(ks.take(e) for e in noisy) == 0


def _store(path, base, ctx):
    st = Store(path)
    st.save_slice("common:hif", base, mode="full", complete=True, context=ctx, scanned_at="2026-12-10 12:49:58")
    return st


def test_unfinished_incremental_that_knows_nothing_leaves_slice_alone(tmp_path):
    """开局前补扫（--incremental --budget-s 180）读到一半预算到了，这次读到的一份也认不出（每格差的不一样，估不出偏移）：
    不当新回忆追加（原来会整片重复入库、旧格子整体下移），旧数据不动，只记最近一次没读完（下次全读）。
    上下文一样也可能这样，所以按两种上下文都测。"""
    for ctx in ({"mode": "nia", "formation_set": 16, "empty": True}, HIF17["context"]):
        st = _store(tmp_path / f"{ctx['mode']}.db", _ents(HIF17), HIF17["context"])
        before = st.slice_entries("common:hif")
        noisy = [_shift(e, {"Vo": 7 * (i + 1)}) for i, e in enumerate(_ents(NIA16)[:6])]
        r = st.save_slice("common:hif", noisy, mode="incremental", complete=False, context=ctx,
                          scanned_at="2026-12-10 20:20:00")  # fmt: skip
        assert r == {"read": 6, "added": 0}
        assert _ident(st.slice_entries("common:hif")) == _ident(before)
        cov = st.slice_coverage()["common:hif"]
        assert cov["complete"] is False and cov["full_at"] == "2026-12-10 12:49:58"
        assert cov["context"] == HIF17["context"]  # 旧数据是在哪读的照旧
        assert st.slice_resume("common:hif") is None  # 增量补扫读到的不当续读点


def test_incremental_with_another_offset_adds_only_new_memories_in_baseline_terms(tmp_path):
    """N315 实机场景：基线是 H.I.F 17 号读的，这次在 N.I.A 16 号补扫（属性整体差 OFFSET）。新入手的一份在最上面，
    下面是旧回忆：认出旧的、只追加新的那份；追加的属性换算回基线的读法（扣掉偏移），片里不混两种偏移（N316）。
    读完（连续已知停下）和预算停下（没读完）都一样。"""
    fresh = dict(_ents(NIA16)[0], card={"card_id": "p_card-new", "name": "新", "upgrade": 0}, card_text="新入手")
    for complete in (True, False):
        st = _store(tmp_path / f"o{complete}.db", _ents(HIF17), HIF17["context"])
        seen = [fresh, *_ents(NIA16)[:5]]
        r = st.save_slice("common:hif", seen, mode="incremental", complete=complete, context=NIA16["context"])
        assert r == {"read": 6, "added": 1}, (complete, r)
        rows = st.slice_entries("common:hif")
        assert len(rows) == len(HIF17["entries"]) + 1
        assert rows[0]["card_text"] == "新入手"
        assert rows[0]["stats"] == {k: v - OFFSET[k] for k, v in fresh["stats"].items()}
        assert _ident(rows[1:]) == _ident([_at_slot(e, i + 1) for i, e in enumerate(_ents(HIF17))])
        assert st.slice_coverage()["common:hif"]["context"] == HIF17["context"]  # 片里还是基线的读法


def test_incremental_only_appends_what_comes_before_the_first_known(tmp_path):
    """入手排序下新回忆都在最上面：第一份认出来的之后再有认不出的，是旧回忆换了读法（OCR 出入），不是新入手的，不追加。"""
    ctx = SAME_A["context"]
    base, again = _ents(SAME_A), _ents(SAME_B)
    fresh = dict(again[0], stats={**again[0]["stats"], "Vo": again[0]["stats"]["Vo"] + 7}, card_text="新入手")
    variant = dict(again[1], stats={**again[1]["stats"], "Da": again[1]["stats"]["Da"] + 1})  # 旧回忆、属性读岔一位
    for complete, tail in ((False, []), (True, again[2:5])):  # 预算停下 / 连续已知停下
        st = Store(tmp_path / f"c{complete}.db")
        st.save_slice("sense:hajime", base, mode="full", complete=True, context=ctx, scanned_at="2026-12-08 16:48:36")
        seen = [fresh, again[0], variant, *tail]
        r = st.save_slice("sense:hajime", seen, mode="incremental", complete=complete, context=ctx)
        assert r["added"] == 1, (complete, r)
        rows = st.slice_entries("sense:hajime")
        assert len(rows) == len(base) + 1 and rows[0]["card_text"] == "新入手"


def test_resume_overlap_accepts_a_constant_offset():
    """#454 续读：上次读到第 R 行停了，隔天接着读，这次属性偏移不同（N315 几乎每次扫描都变）。第 0 行、第 R 行的卡、强化、时机都一样，
    属性整行差同一个常数：照样接着读，给出偏移（这次 − 上次）。要求属性一模一样的话大片在开局前补扫的预算里永远读不完（N315 审查）。"""
    prior = {tuple(e["cell"]): e for e in _ents(HIF17)}
    now = _ents(NIA16)
    assert mp._resume_offset(now, prior, 0) == OFFSET and mp._resume_offset(now, prior, 3) == OFFSET
    prior = {tuple(e["cell"]): e for e in _ents(SAME_A)}
    assert mp._resume_offset(_ents(SAME_B), prior, 0) == {"Vo": 0, "Da": 0, "Vi": 0, "hp": 0}


def test_resume_overlap_rejects_a_row_whose_cells_differ_by_different_amounts():
    """一行里几格差的不一样（不是同一个偏移）：对不上，从头读。卡对不上照旧对不上。"""
    prior = {tuple(e["cell"]): e for e in _ents(HIF17)}
    now = _ents(NIA16)
    now[1] = _shift(now[1], {"Vo": 5})
    assert mp._resume_offset(now, prior, 0) is None
    assert mp._resume_offset(now, prior, 3) == OFFSET
    now[9] = dict(now[9], card={"card_id": "x", "upgrade": 0})
    assert mp._resume_offset(now, prior, 3) is None


def test_merge_resumed_converts_last_reads_rows_into_this_reads_terms():
    """续读拼片：上次读的第 1..R-1 行换算成这次的读法（加偏移），一片里只有一种偏移（N316），增量补扫才认得出。"""
    now = [e for e in _ents(NIA16) if e["cell"][0] in (0, 3)]
    merged = memory_scan._merge_resumed(_ents(HIF17), now, 3, OFFSET)
    assert [e["cell"] for e in merged] == [e["cell"] for e in _ents(NIA16)]
    assert [e["stats"] for e in merged] == [e["stats"] for e in _ents(NIA16)]


def test_plan_memory_check_compares_signatures_exactly(tmp_path):
    """开局前核对方案的回忆还在（memory_refresh.check_plan_memories）：库存是几片拼的，各片基线来自不同次扫描，偏移不一样，
    不能估一个偏移套到所有片上（N315 审查：会把真在的报成不在）。签名和库里一样才算在。"""
    hif, nia = _ents(HIF17), _ents(SAME_A)
    reread = [_shift(hif[0], OFFSET), _shift(hif[3], OFFSET)]  # 方案按另一次读数出的签名（hif 片后来整片重读过）
    chosen = [{"card_id": e["card"]["card_id"], "signature": signature(e)} for e in [*reread, nia[0], nia[5]]]

    class St:
        def memories_for_plan(self, style):
            return {"entries": hif + nia}

    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"memory": {"chosen": chosen}}), encoding="utf-8")
    with pytest.raises(PlanMemoryMissing) as ex:
        check_plan_memories(plan, None, store=St())
    msg = str(ex.value)
    assert hif[0]["card"]["card_id"] in msg and hif[3]["card"]["card_id"] in msg
    assert nia[0]["card"]["card_id"] not in msg and nia[5]["card"]["card_id"] not in msg


def test_take_does_not_guess_after_fit_could_not_decide():
    """fit 拿整批读数估不出偏移（两个向量打平）：之后 take 不再自己从头投票锁一个（N315 审查），一份都不认。"""
    reads = [_shift(e, {"Vo": 30}) if i < 2 else e for i, e in enumerate(_ents(NIA16)[:4])]
    ks = KnownSet(_ents(HIF17)).fit(reads)
    assert ks.offset is None
    assert [ks.take(e) for e in reads] == [False] * 4


def _mixed_slice():
    """旧版 #454 续读拼出来的片：第 0 行是第二次读的（偏移另一个），其余是第一次读的。"""
    return [_shift(e, {"Vo": 55, "Da": -55}) if e["cell"][0] == 0 else e for e in _ents(HIF17)]


def test_fit_on_a_slice_holding_two_offsets_is_undecided():
    """片里混着两种偏移（第 0 行一种、其余一种）：两个向量都有好几票，分不清，不估。"""
    ks = KnownSet(_mixed_slice()).fit(_ents(NIA16)[:7])
    assert ks.offset is None


def test_incremental_on_a_slice_holding_two_offsets_appends_nothing(tmp_path):
    """N315 审查：旧版续读拼出来的混合偏移片上增量补扫，没有新回忆。原来按多数票锁偏移，第 0 行的旧回忆被当成新的追加、格子整体下移。
    现在估不出偏移就不追加，只记没读完，下次全读把这片整片换掉（自愈）。读完（连续已知停下）和预算停下都一样。"""
    for complete in (True, False):
        st = _store(tmp_path / f"m{complete}.db", _mixed_slice(), HIF17["context"])
        before = st.slice_entries("common:hif")
        r = st.save_slice(
            "common:hif", _ents(NIA16)[:7], mode="incremental", complete=complete, context=NIA16["context"]
        )
        assert r == {"read": 7, "added": 0}, (complete, r)
        assert _ident(st.slice_entries("common:hif")) == _ident(before)
        assert st.slice_coverage()["common:hif"]["complete"] is False


def _mem(card, vo, da=50, vi=40, nums=("10", "3")):
    return {"card": {"card_id": card, "upgrade": 0}, "card_text": card, "stats": {"Vo": vo, "Da": da, "Vi": vi, "hp": 0},
            "abilities": [{"text": f"ボーカル上昇+{nums[0]}"}, {"text": f"{nums[1]}回"}]}  # fmt: skip


def _twin_case():
    """d23553b #579 审查：库里有一份 c（Vo100）和一份 d；这次读数整体 Vo+10。最上面是两份一模一样的新回忆 c（Vo130，只是 Vo 不同），
    下面一份已知的 d。两份新的都经由库里那一份 c 投「Vo+30」，压过 d 投的真偏移「Vo+10」。"""
    old = [_mem("c", 100), _mem("d", 60, da=70)]
    reads = [_mem("c", 130), _mem("c", 130), _mem("d", 70, da=70)]
    return old, reads


def test_votes_count_distinct_old_memories():
    """一份已有回忆对同一个偏移只算一票（能同时认领的份数）：两份新回忆经由同一份旧回忆投的向量只有 1 票，和真偏移打平，不估。"""
    old, reads = _twin_case()
    assert KnownSet(old).fit(reads).offset is None
    ks = KnownSet(old)
    assert [ks.take(e) for e in reads] == [False, False, False] and ks.offset is None


def test_twin_new_memories_never_written_with_a_wrong_offset(tmp_path):
    """同上的读数入库（预算停下 / 连续已知停下）：估不出偏移就不追加、记没读完（下次全读），不会按错的偏移扣值写库。"""
    old, reads = _twin_case()
    for complete in (False, True):
        st = Store(tmp_path / f"t{complete}.db")
        st.save_slice(
            "logic:hif", old, mode="full", complete=True, context={"empty": True}, scanned_at="2026-12-13 10:00:00"
        )
        r = st.save_slice("logic:hif", reads, mode="incremental", complete=complete, context={"empty": True})
        assert r["added"] == 0, (complete, r)
        assert [e["stats"]["Vo"] for e in st.slice_entries("logic:hif")] == [100, 60]
        assert st.slice_coverage()["logic:hif"]["complete"] is False


def test_two_distinct_old_memories_still_lock_the_true_offset():
    """真偏移照样两份就锁：两份不同的已知回忆都差 Vo+10。"""
    old = [_mem("c", 100), _mem("d", 60, da=70), _mem("e", 20, vi=90)]
    reads = [_mem("n", 1), _mem("d", 70, da=70), _mem("e", 30, vi=90)]
    ks = KnownSet(old).fit(reads)
    assert ks.offset == {"Vo": 10, "Da": 0, "Vi": 0, "hp": 0}
    assert [ks.take(e) for e in reads] == [False, True, True]


def test_identical_old_twins_count_as_one_memory():
    """库里本来就有两份一模一样的 c（真实数据里有：c993 logic-nia 的 p_card-02-men-2_054），两份一模一样的新 c 经由这两份投的
    错向量也只算 1 票（按内容算，不按下标）：和真偏移打平，不估、不按错偏移写库（#579 加固的对抗审查）。"""
    old = [_mem("c", 100), _mem("c", 100), _mem("d", 60, da=70), _mem("e", 20, vi=90)]
    reads = [_mem("x", 200), _mem("c", 130), _mem("c", 130), _mem("d", 70, da=70)]
    assert KnownSet(old).fit(reads).offset is None


def test_near_twins_vote_through_the_closest_match_first():
    """库里同卡同属性的两份只差一个能力数字（o1: 10,3；o2: 10,3,5）。先读到 o2 的精确读数、再读到 o1 少读一个数字的读数：
    前者要先经由 o2（数字一样），不能占掉 o1，后者才能经由 o1，真偏移两票照样锁定（和读到的顺序无关）。"""
    o1, o2 = _mem("c", 100), _mem("c", 100)
    o2["abilities"] = [*o2["abilities"], {"text": "5"}]
    old = [o1, o2, _mem("d", 60, da=70)]
    a2 = dict(_mem("c", 110), abilities=o2["abilities"])
    b1 = dict(_mem("c", 110), abilities=[{"text": "ボーカル上昇+10"}])
    for reads in ([_mem("n", 1), a2, b1], [_mem("n", 1), b1, a2]):
        assert KnownSet(old).fit(reads).offset == {"Vo": 10, "Da": 0, "Vi": 0, "hp": 0}, reads


def _crossed_case():
    """d23553b #582 审查（CodeRabbit memory_sig.py:134）：库里 A=c[10,3]、B=c[10,3,5]（同属性）和一份 d；读数整体 Vo+10。
    X=c[10,3,5] 经由 A、B 都能投，Y=c[10,5] 只能经由 B（和 A 差 2 个数字）。贪心「先认最接近的」时 X 先占掉 B，Y 就没得投；
    要像二分图匹配那样把 X 挪到 A，两种读序都是两票。"""
    a, b = _mem("c", 100), _mem("c", 100)
    b["abilities"] = [*b["abilities"], {"text": "5"}]
    x = dict(_mem("c", 110), abilities=b["abilities"])
    y = dict(_mem("c", 110), abilities=[{"text": "ボーカル上昇+10"}, {"text": "5"}])
    return [a, b, _mem("d", 60, da=70)], x, y


def test_fit_matches_cells_to_old_memories_regardless_of_read_order():
    old, x, y = _crossed_case()
    for reads in ([x, y], [y, x]):
        assert KnownSet(old).fit(reads).offset == {"Vo": 10, "Da": 0, "Vi": 0, "hp": 0}, reads


def test_take_reassigns_an_earlier_cell_to_lock_the_true_offset():
    old, x, y = _crossed_case()
    for first, second in ((x, y), (y, x)):
        known = KnownSet(old)
        assert not known.take(first)
        assert known.take(second)
        assert known.offset == {"Vo": 10, "Da": 0, "Vi": 0, "hp": 0}


def test_long_augmenting_chain_does_not_exhaust_the_stack():
    """#582 对抗审查：同卡同属性的旧回忆能力数字连成一条链（C_k = {k, k+1}），最后一格只能经由 C_0，增广路要走完整条链。
    格 {k} 先认 C_{k-1}，前面每格都占着下一格要的那份。递归写法每格一层栈，链长过递归上限就 RecursionError；
    这里把上限压低到 200、链长 300。"""
    import sys

    n = 300
    old = [dict(_mem("c", 100), abilities=[{"text": f"{k}回"}, {"text": f"{k + 1}回"}]) for k in range(n + 1)]
    reads = [dict(_mem("c", 110), abilities=[{"text": f"{k}回"}]) for k in range(1, n + 1)]
    reads.append(dict(_mem("c", 110), abilities=[{"text": "0回"}]))
    known, limit = KnownSet(old), sys.getrecursionlimit()
    sys.setrecursionlimit(200)
    try:
        offset = known.fit(reads).offset
    finally:
        sys.setrecursionlimit(limit)
    assert offset == {"Vo": 10, "Da": 0, "Vi": 0, "hp": 0}
