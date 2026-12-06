"""开局第 2 步支援卡核对（hiro.produce.formation_steps.check_support）：等翻页动画停、全认不出不算通过（账号 2 11-16）。"""

from hiro.produce import formation_steps
from hiro.produce.formation_check import FormationMismatch

import pytest

PLAN = {"support": {"set": 20, "own": [{"support_card_id": f"s{i}"} for i in range(5)]}}


def _reads(seq, monkeypatch):
    it = iter(seq)
    monkeypatch.setattr("hiro.vision.support_screens.read_support_formation", lambda img: next(it))


def _page(ids):
    return {"view": "step2", "number": 20, "slots": [{"support_card_id": i} for i in ids]}


def test_waits_for_settled_then_passes(monkeypatch, caplog):
    _reads([_page([None] * 5), _page([None, "s1", "s2", "s3", "s4"]), _page([f"s{i}" for i in range(5)])], monkeypatch)
    caplog.set_level("INFO")
    formation_steps.check_support("img", PLAN, 20, shoot=lambda: "img", sleep=lambda s: None)
    assert "核对通过" in caplog.text


def test_all_unknown_after_waiting_is_not_a_pass(monkeypatch):
    _reads([_page([None] * 5)] * 20, monkeypatch)
    with pytest.raises(FormationMismatch, match="都认不出"):
        formation_steps.check_support("img", PLAN, 20, shoot=lambda: "img", sleep=lambda s: None)


def test_partial_unknown_logs_incomplete(monkeypatch, caplog):
    _reads([_page([None, "s1", "s2", "s3", "s4"])] * 20, monkeypatch)
    caplog.set_level("INFO")
    formation_steps.check_support("img", PLAN, 20, shoot=lambda: "img", sleep=lambda s: None)
    assert "核对不完整" in caplog.text and "核对通过" not in caplog.text


def test_two_blank_reads_do_not_count_as_settled(monkeypatch, caplog):
    """11-21 DMM：翻号后动画慢，连续几帧 5 格全空。两次全空不算「稳了」，接着等到认出来。"""
    _reads([_page([None] * 5)] * 4 + [_page([f"s{i}" for i in range(5)])], monkeypatch)
    caplog.set_level("INFO")
    formation_steps.check_support("img", PLAN, 20, shoot=lambda: "img", sleep=lambda s: None)
    assert "核对通过" in caplog.text


def test_step3_blank_reads_keep_waiting(monkeypatch):
    """第 3 步回忆图标：两次一格认不出不算停稳，等到认出来的那一帧。"""
    frames = iter(["blank", "blank", "blank", "full"])
    reads = {"blank": [{"known": False}] * 4, "full": [{"known": True, "card": c} for c in ("a", "b", "c", "d")]}
    monkeypatch.setattr("hiro.vision.memory_icons.read_step3_icons", lambda img: reads[img])
    monkeypatch.setattr("hiro.vision.memory_icons.card_key", lambda c: c)
    img = formation_steps.settled_step3(
        lambda: next(frames), {"memory": {"cards": ["a", "b", "c", "d"]}}, sleep=lambda s: None
    )
    assert img == "full"


def test_unrecognized_page_is_not_a_pass(monkeypatch, caplog):
    """11-29 审查：等完还没认出第 2 步页面（标题 OCR 读歪），原来只记警告、照样打「核对通过」。现在停下，不开局。"""
    _reads([None] * 20, monkeypatch)
    caplog.set_level("INFO")
    with pytest.raises(FormationMismatch, match="没认出第 2 步"):
        formation_steps.check_support("img", PLAN, 20, shoot=lambda: "img", sleep=lambda s: None)
    assert "核对通过" not in caplog.text


def test_mismatch_is_clean_stop_and_forgets_written(monkeypatch, tmp_path):
    """对不上：FormationMismatch 是 ResumeBlocked（主循环干净地停，退出码 3）；方案文件里支援卡的「已写入」去掉，下次开局会重写。"""
    import json

    from hiro.brain import formation_plan as fp
    from hiro.loop.errors import ResumeBlocked

    plan = dict(PLAN, version=fp.PLAN_VERSION, family="hif", idol={"idol_card_id": "i_card-amao-3-018"},
                written={"hif": {"what": ["memory", "support"]}})  # fmt: skip
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan), encoding="utf-8")
    monkeypatch.setenv("HIRO_FORMATION_PLAN", str(path))
    _reads([_page(["s0", "s1", "s2", "s3", "x9"])] * 20, monkeypatch)
    with pytest.raises(ResumeBlocked, match="方案外的卡"):
        formation_steps.check_support("img", plan, 20, shoot=lambda: "img", sleep=lambda s: None)
    assert fp.unwritten(json.loads(path.read_text(encoding="utf-8")), "hif") == ["support"]
    assert issubclass(FormationMismatch, ResumeBlocked)
    from hiro.produce.memory_select import MemoryMismatch

    assert issubclass(MemoryMismatch, ResumeBlocked)


def test_forget_written_leaves_other_idol_alone(tmp_path):
    import json

    from hiro.brain import formation_plan as fp

    path = tmp_path / "plan.json"
    path.write_text(json.dumps({"idol": {"idol_card_id": "i_card-kcna-3-019"}, "written": {"hif": {"what": ["support"]}}}),
                    encoding="utf-8")  # fmt: skip
    assert fp.forget_written(path, "hif", ("support",), idol="i_card-skin-amao-3-018") is False
    assert fp.forget_written(path, "hif", ("support",), idol="i_card-skin-kcna-3-019") is True
    assert "hif" not in json.loads(path.read_text(encoding="utf-8"))["written"]


def test_other_set_skips_plan_check(monkeypatch, caplog):
    """任务指定了别的编成号（不是方案的号）：不按方案核对（原来必定核对不过）。"""
    _reads([_page(["x1", "x2", "x3", "x4", "x5"])] * 20, monkeypatch)
    caplog.set_level("INFO")
    formation_steps.check_support("img", PLAN, 7, shoot=lambda: "img", sleep=lambda s: None)
    assert "不按方案核对" in caplog.text
    formation_steps.check_support("img", PLAN, "auto", shoot=lambda: "img", sleep=lambda s: None)


def test_number_only_mismatch_keeps_written(monkeypatch, tmp_path):
    """只是编成号读得和方案不一样（卡都对）：照样停下，但不把方案记成「没写进游戏」（号读歪不该触发重写）。"""
    import json

    from hiro.brain import formation_plan as fp

    plan = dict(PLAN, version=fp.PLAN_VERSION, family="hif", idol={"idol_card_id": "i_card-amao-3-018"},
                written={"hif": {"what": ["memory", "support"]}})  # fmt: skip
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan), encoding="utf-8")
    monkeypatch.setenv("HIRO_FORMATION_PLAN", str(path))
    _reads([dict(_page([f"s{i}" for i in range(5)]), number=19)] * 20, monkeypatch)
    with pytest.raises(FormationMismatch, match="编成号"):
        formation_steps.check_support("img", plan, 20, shoot=lambda: "img", sleep=lambda s: None)
    assert fp.unwritten(json.loads(path.read_text(encoding="utf-8")), "hif") == []


def test_rental_decide_failure_is_reported(monkeypatch):
    """租借「決定」点了 3 次列表还开着：返回失败、原因写明（原来当成功，第 2 步「次へ」20 秒超时）。"""
    from hiro.produce import rental

    monkeypatch.setattr(rental, "device", type("D", (), {"click": staticmethod(lambda *a: None)}))
    monkeypatch.setattr(rental, "_sleep", lambda s: None)
    monkeypatch.setattr(rental, "_list_still_open", lambda: True)
    row = {"card": {"name": "x"}, "center": (1, 1)}
    assert rental._tap_and_decide(row, {}) is False
    monkeypatch.setattr(rental, "_list_still_open", lambda: False)
    assert rental._tap_and_decide(row, {}) is True


def test_card_problems_only_for_real_card_differences():
    """清「已写入」只在卡真的对不上时：编成号读得不一样（屏幕上是别的号的卡）、卡都认不出（识别问题）都不算。"""
    cp = formation_steps._card_problems
    assert cp(["编成里有方案外的卡：x"])
    assert not cp(["编成号 19 不是方案的 20", "编成里有方案外的卡：x"])
    assert not cp(["四格回忆都认不出（画面还在切换…）"])


def test_rental_decide_failed_survives_fallback_and_closes_list(monkeypatch):
    """复查：退回兜底那一轮「決定」没点上，原因不能被外层盖成「没找到卡」（会叫人去加好友）；列表要关掉。"""
    from hiro.produce import rental

    clicks = []
    monkeypatch.setattr(rental, "device", type("D", (), {"click": staticmethod(lambda *a: clicks.append(a))}))
    monkeypatch.setattr(rental, "_sleep", lambda s: None)
    monkeypatch.setattr(rental, "_ensure_plan_fit", lambda: None)
    monkeypatch.setattr(rental, "progress", lambda why: None)
    monkeypatch.setattr(rental, "_list_still_open", lambda: True)
    row = {
        "player": "p",
        "center": (360, 600),
        "card": {"support_card_id": "s1", "name": "x", "attr": "Da", "level": 60},
    }
    monkeypatch.setattr(rental, "_rows", lambda: {"rows": [row], "controls": {"cancel": (220, 1157)}, "pager": {}})
    monkeypatch.setattr(rental, "swipe", lambda *a: None, raising=False)
    monkeypatch.setattr(rental.device, "swipe", staticmethod(lambda *a, **k: None), raising=False)
    assert rental._pick_once("Da", set(), None, refreshes=0) is None
    assert rental.last_failure() == {"reason": "decide_failed"}
    assert clicks[-1] == (220, 1157)  # 关掉了列表


def test_rental_decide_failed_through_scorer_fallback_and_closes_list(monkeypatch):
    """审查：带 scorer（全部打不上分返回 None）走 fallback 回退分支时，決定点不上也保留 decide_failed、关掉列表。"""
    from hiro.produce import rental

    clicks = []
    monkeypatch.setattr(rental, "device", type("D", (), {"click": staticmethod(lambda *a: clicks.append(a))}))
    monkeypatch.setattr(rental, "_sleep", lambda s: None)
    monkeypatch.setattr(rental, "_ensure_plan_fit", lambda: None)
    monkeypatch.setattr(rental, "progress", lambda why: None)
    monkeypatch.setattr(rental, "_list_still_open", lambda: True)
    monkeypatch.setattr(rental, "FALLBACK_ON", True)
    row = {
        "player": "p",
        "center": (360, 600),
        "card": {"support_card_id": "s1", "name": "x", "attr": "Da", "level": 60},
    }
    lst = {"rows": [row], "controls": {"cancel": (220, 1157)}, "pager": {}}
    monkeypatch.setattr(rental, "_rows", lambda: lst)
    monkeypatch.setattr(rental, "_seek", lambda match, sc, ex: (row, lst, None, []))
    monkeypatch.setattr(rental.device, "swipe", staticmethod(lambda *a, **k: None), raising=False)
    assert (
        rental._pick_once(
            "Da",
            set(),
            scorer=lambda c: None,
            refreshes=0,
            fallback=lambda a: a == "Da",
            _record_failure=True,
        )
        is None
    )
    assert rental.last_failure() == {"reason": "decide_failed", "refreshes": 0, "max_refreshes": 0}
    assert clicks[-1] == (220, 1157)


def test_check_support_skips_when_plan_has_no_own(monkeypatch):
    """单侧指定支援卡编成号剥离 support 后，plan['support'] 没有 own：安全跳过，即使识别不到页面也不误报。"""
    _reads([None] * 20, monkeypatch)
    formation_steps.check_support("img", {"memory": {"set": 20}}, 4, shoot=lambda: "img", sleep=lambda s: None)
