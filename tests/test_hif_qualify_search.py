"""H.I.F 选拔考试走 GNRPA（HIRO_EXAM_SEARCH_HIF，缺省关）：开关、场次换算、倍率要三项都读到。"""

from hiro.bench_bridge import advisor as A


def test_switch_default_off(monkeypatch):
    monkeypatch.delenv("HIRO_EXAM_SEARCH_HIF", raising=False)
    monkeypatch.delenv("HIRO_EXAM_SEARCH_ALGO", raising=False)
    assert A.hif_qualify_search_rounds() == set()
    assert A.exam_search_algo_spec("qualify-3") == ""
    assert not A.searched_label("qualify-3")


def test_switch_values(monkeypatch):
    monkeypatch.delenv("HIRO_EXAM_SEARCH_ALGO", raising=False)
    monkeypatch.setenv("HIRO_EXAM_SEARCH_HIF", "final")
    assert A.hif_qualify_search_rounds() == {"qualify-3"}
    assert A.exam_search_algo_spec("qualify-3") == A.EXAM_DEFAULT_ALGO
    assert A.exam_search_algo_spec("qualify-1") == ""
    assert A.exam_search_algo_spec("r2") == ""  # 本战不归它管
    monkeypatch.setenv("HIRO_EXAM_SEARCH_HIF", "all")
    assert A.hif_qualify_search_rounds() == {"qualify-1", "qualify-2", "qualify-3"}
    monkeypatch.setenv("HIRO_EXAM_SEARCH_HIF", "1,3")
    assert A.hif_qualify_search_rounds() == {"qualify-1", "qualify-3"}
    assert A.searched_label("hajime-final") and A.searched_label("qualify-3") and not A.searched_label("qualify-2")


def test_round_key():
    assert [A.round_key(x) for x in ("qualify-1", "qualify-2", "qualify-3")] == ["mid1", "mid2", "final"]
    assert A.round_key("hajime-final") == "final" and A.round_key("nia-mid2#audition-3") == "mid2"


def _adv(label, seen, calc):
    a = A.BenchAdvisor.__new__(A.BenchAdvisor)
    a.label, a.exam, a._seen_pm, a._calc_pm = label, {}, seen, calc
    return a


def test_hif_permils_need_all_three():
    calc = {"Vo": 4990, "Da": 6390, "Vi": 3150}
    pm, why = _adv("qualify-3", {"Vo": 26000}, calc)._exam_permils(quiet=True)
    assert pm is None and "三项" in why  # 初 / N.I.A 会按比例推，H.I.F 不推
    pm, _ = _adv("qualify-3", {"Vo": 26000, "Da": 23000, "Vi": 11610}, calc)._exam_permils(quiet=True)
    assert pm == {"Vo": 26000, "Da": 23000, "Vi": 11610}
    pm, _ = _adv("hajime-final", {"Vo": 26000}, calc)._exam_permils(quiet=True)
    assert pm is not None and pm["Vo"] == 26000  # 初照旧按比例推


# ---------------------------------------------------------------- 12-07：H.I.F 倍率按三维 + スター性推算，读数只核对
BASE = {"Vo": 3140, "Da": 2770, "Vi": 2410}  # 考前说明页 briefing-1 那一场（选拔①）的基础值
TRUE = {"Vo": 14130, "Da": 12470, "Vi": 10850}  # 同一帧上的实际倍率（スター性 180 達成）


class _Sess:
    def __init__(self, produce, brief=None):
        es = type("ES", (), {"brief_permil": brief})()
        self.state = type("S", (), {"produce": produce, "exam_session": es})()


def _hif(seen, produce, label="qualify-1"):
    a = A.BenchAdvisor.__new__(A.BenchAdvisor)
    a.label, a.exam, a._seen_pm, a._calc_pm = label, {}, dict(seen), {}
    a._hif_stage, a._hif_base, a._session = label, dict(BASE), _Sess(produce)
    return a


def test_hif_permils_predicted_when_only_one_read():
    a = _hif({"Da": 12470}, {"star": 180})
    pm, why = a._exam_permils(quiet=True)
    assert pm == TRUE and "推算" in why  # 原来只读到一项就整场不搜、退回 UINet
    assert a.exam["permil_resolved"] == TRUE and a._permil_note is None


def test_hif_wild_reading_ignored_and_noted():
    a = _hif({"Da": 1237020}, {"star": 180})
    pm, _ = a._exam_permils(quiet=True)
    assert pm == TRUE and "识别异常" in a._permil_note


def test_hif_learned_A_goes_into_produce_state():
    from hiro.bench_bridge import hif_permil as P

    produce = {"star": 180}
    seen = {k: P.effective(BASE[k], 300, 2000) for k in ("Vo", "Vi")}
    _pm, _ = _hif(seen, produce)._exam_permils(quiet=True)
    assert produce["audition_bonus_permil"] == 300
    # 下一场直接用记下的 A
    pm2, _ = _hif({}, produce, "qualify-2")._exam_permils(quiet=True)
    assert pm2 == {k: P.effective(BASE[k], 300, P.star_bonus("qualify-2", 180)) for k in BASE}


def test_hif_no_params_falls_back_to_three_readings():
    a = _hif({"Vo": 26000}, {"star": 180})
    a._hif_base = None
    pm, why = a._exam_permils(quiet=True)
    assert pm is None and "定不下来" in why


def test_hif_A_not_learned_when_star_bonus_not_capped():
    # スター性加成没封顶：三项一起偏可能是星数读旧了，这一场按读数修，但不把 A 记进培育局面
    from hiro.bench_bridge import hif_permil as P

    produce = {"star": 60}  # 选拔① 加成 1143
    s = P.star_bonus("qualify-1", 60)
    seen = {k: P.effective(BASE[k], 300, s) for k in ("Vo", "Vi")}
    pm, _ = _hif(seen, produce)._exam_permils(quiet=True)
    assert pm == {k: P.effective(BASE[k], 300, s) for k in BASE}
    assert "audition_bonus_permil" not in produce


def test_hif_permil_source_written_into_exam_state():
    a = _hif({"Da": 1237020}, {"star": 180})
    a._session.state.exam = {}
    a._exam_permils(quiet=True)
    ex = a._session.state.exam
    assert ex["permil_source"] == "推算" and ex["permil_final"] == TRUE and ex["permil_anomalies"]


def test_hif_briefing_permil_is_trusted():
    """rc.3 q2：考前说明页三项是本场真值（exam_session.brief_permil），推算差 2% 以内也按它。"""
    brief = {"Vo": 14310, "Da": 12470, "Vi": 10850}
    a = _hif({"Da": 12470}, {"star": 180})
    a._session.state.exam_session.brief_permil = brief
    pm, why = a._exam_permils(quiet=True)
    assert pm == brief and "说明页" in why


def test_hif_note_says_stale_params_not_misread():
    """rc.3 q1：Vo 读 1589% vs 推算 1467%（推算的三维是授業前的）。理由不写「识别异常」，写按读数、推算输入旧了。"""
    a = _hif({"Vo": 15890}, {"star": 180})
    a._exam_permils(quiet=True)
    assert "识别异常" not in a._permil_note and "按读数" in a._permil_note and "三维" in a._permil_note
