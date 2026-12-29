"""H.I.F 考试倍率三层（hiro.bench_bridge.hif_permil，12-07 用户定）：按三维 + スター性 + 场次推算 → 画面读数只用来核对 → 兜底值也校验。

真值：考前说明页实机帧 pages/briefing-1.jpg（选拔①，スター性 180 達成，三维 568 / 559 / 528 → 1413% / 1247% / 1085%），
基础值 3140 / 2770 / 2410 是按该场得分曲线插值 + 1000 取整到 10 的结果（A = 500、S 封顶 2000 → × 4.5）。
"""

from hiro.bench_bridge import hif_permil as P

import pytest

BASE = {"Vo": 3140, "Da": 2770, "Vi": 2410}
TRUE = {"Vo": 14130, "Da": 12470, "Vi": 10850}


def test_star_bonus_matches_gkms_formula():
    # 选拔①：BL 50 / W 70
    assert P.star_bonus("qualify-1", 0) == 200
    assert P.star_bonus("qualify-1", 25) == 600  # 200 + 800 × 25 / 50
    assert P.star_bonus("qualify-1", 50) == 1000
    assert P.star_bonus("qualify-1", 85) == 1500  # 1000 + 1000 × 35 / 70
    assert P.star_bonus("qualify-1", 180) == 2000  # 封顶
    # 本战②：BL 800 / W 325，向上取整
    assert P.star_bonus("r2", 900) == 1308  # ceil(1000 + 100000 / 325)
    assert P.star_bonus("lesson", 100) is None


def test_effective_reproduces_briefing_frame():
    s = P.star_bonus("qualify-1", 180)
    assert {a: P.effective(BASE[a], 500, s) for a in BASE} == TRUE


def test_prediction_wins_when_readings_agree():
    r = P.resolve(BASE, {"Da": 12470}, star=180, stage="qualify-1")
    assert r.permil == TRUE and r.source == "推算" and not r.anomalies


def test_wild_reading_is_flagged_and_ignored():
    # 群友日志里的「123702%」：远超推算范围，不用，记识别异常
    r = P.resolve(BASE, {"Da": 1237020}, star=180, stage="qualify-1")
    assert r.permil == TRUE
    assert r.anomalies and "Da" in r.anomalies[0]


def test_single_off_reading_in_range_is_used_for_that_attr_only():
    # 只有一项偏 10% 但在可能范围内：画面没读错，多半是推算用的三维旧了（rc.3 q1：Vo 授業后没再读三维）。这一项按读数，
    # 记成说明（不是「识别异常」）；不据此改 A，其余两项照推算
    vo = int(TRUE["Vo"] * 0.9)
    r = P.resolve(BASE, {"Vo": vo}, star=180, stage="qualify-1")
    assert r.permil == {**TRUE, "Vo": vo} and r.a == P.DEFAULT_A
    assert not r.anomalies and r.notes and "三维" in r.notes[0] and "按读数" in r.notes[0]


def test_briefing_reading_wins_even_within_2pct():
    # rc.3 q2：考前说明页读到 Vo 2016%（本场真值），推算 1991%（差 1.25%）。说明页是本场真值，直接用，不被 2% 容差盖掉
    brief = {"Vo": 14310, "Da": TRUE["Da"], "Vi": TRUE["Vi"]}
    r = P.resolve(BASE, {}, star=180, stage="qualify-1", trusted=brief)
    assert r.permil == brief and r.source == "说明页读数" and not r.anomalies
    assert r.notes and "Vo" in r.notes[0]


def test_partial_briefing_overrides_only_its_attrs():
    r = P.resolve(BASE, {}, star=180, stage="qualify-1", trusted={"Vo": 14310})
    assert r.permil == {**TRUE, "Vo": 14310} and "说明页" in r.source


def test_briefing_out_of_range_is_an_anomaly():
    r = P.resolve(BASE, {}, star=180, stage="qualify-1", trusted={"Da": 1237020})
    assert r.permil == TRUE and r.anomalies and "说明页" in r.anomalies[0]


def test_consistent_offset_on_two_attrs_corrects_A():
    # 两项读数都比推算低同样的比例：A 不是 500，按读数修正后三项都跟着改
    seen = {"Vo": P.effective(BASE["Vo"], 300, 2000), "Vi": P.effective(BASE["Vi"], 300, 2000)}
    r = P.resolve(BASE, seen, star=180, stage="qualify-1")
    assert r.a == 300
    assert r.permil == {a: P.effective(BASE[a], 300, 2000) for a in BASE}
    assert "A" in r.source and not r.anomalies


def test_learned_A_is_used_directly():
    r = P.resolve(BASE, {}, star=180, stage="qualify-1", a=300)
    assert r.permil == {a: P.effective(BASE[a], 300, 2000) for a in BASE} and r.source == "推算"


def test_star_unknown_one_reading_fixes_all_three():
    # スター性没读到：一项可信读数定出共同系数，另外两项按基础值换算
    s = P.star_bonus("qualify-1", 60)  # 1143
    seen = {"Da": P.effective(BASE["Da"], 500, s)}
    r = P.resolve(BASE, seen, star=None, stage="qualify-1")
    assert r.permil == {a: P.effective(BASE[a], 500, s) for a in BASE}
    assert "スター性" in r.source


def test_star_unknown_out_of_range_reading_is_dropped():
    r = P.resolve(BASE, {"Vo": 999999}, star=None, stage="qualify-1")
    assert r.anomalies and r.source.startswith("估算")
    lo, hi = P.bounds(BASE)["Vo"]
    assert lo <= r.permil["Vo"] <= hi


def test_star_unknown_no_reading_gives_checked_estimate():
    r = P.resolve(BASE, {}, star=None, stage="qualify-1")
    assert r.source.startswith("估算") and r.permil is not None
    for a, (lo, hi) in P.bounds(BASE).items():
        assert lo <= r.permil[a] <= hi


def test_no_base_falls_back_to_readings_only():
    assert P.resolve(None, {"Vo": 14130}, star=180, stage="qualify-1").permil is None
    r = P.resolve(None, TRUE, star=180, stage="qualify-1")
    assert r.permil == TRUE and r.source == "读数"


def test_stage_of_labels():
    assert [P.stage_of(x) for x in ("qualify-1", "qualify-3#retry", "r1", "R2", "hajime-final", None)] == [
        "qualify-1",
        "qualify-3",
        "r1",
        "r2",
        None,
        None,
    ]


@pytest.mark.sim_master
def test_base_for_reproduces_real_save():
    # 攻略站题库存档 AS-227HBGHS（i_card-shro-3-016 选拔①，三维 453 / 654 / 314）：A=500、スター性封顶时逐项等于实际倍率
    base = P.base_for("i_card-shro-3-016", "qualify-1", {"Vo": 453, "Da": 654, "Vi": 314})
    assert base == {"Vo": 2880, "Da": 2980, "Vi": 1930}
    assert {k: P.effective(base[k], 500, 2000) for k in base} == {"Vo": 12960, "Da": 13410, "Vi": 8690}
    assert P.base_for("i_card-shro-3-016", "qualify-1", {"Vo": 453}) is None  # 三维不全
    assert P.base_for("i_card-shro-3-016", "lesson", {"Vo": 1, "Da": 1, "Vi": 1}) is None
