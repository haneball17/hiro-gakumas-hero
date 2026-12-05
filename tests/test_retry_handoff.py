"""考试没过线时把再挑戦交给人：HIRO_RETRY_HANDOFF=1（hiro.runtime.retry_handoff）。看画面判断，不用人删文件（用户 11-21）。"""

from hiro.loop import pause_flag
from hiro.runtime import retry_handoff as rh

import pytest


class Rig:
    def __init__(self, tmp_path, screens, timeout="60"):
        self.t, self.screens = 0.0, list(screens)
        self.env = {"HIRO_RETRY_HANDOFF": "1", "HIRO_RETRY_HANDOFF_TIMEOUT_S": timeout, "HIRO_WAIT_FILE": str(tmp_path / "w.txt"),
                    "HIRO_NOTIFY": "0"}  # fmt: skip
        self.path = tmp_path / "w.txt"
        self.paused = []
        self.outcomes = []

    def sleep(self, s):
        self.t += s
        self.paused.append(pause_flag.paused())

    def look(self, outcome=False):
        s = self.screens.pop(0) if len(self.screens) > 1 else self.screens[0]
        self.outcomes.append(outcome)
        return "result" if s in ("passed", "failed") and not outcome else s  # 不要求读结果时结算页只报 result

    def run(self):
        return rh.wait(
            "qualify-2", look=self.look, sleep=self.sleep, clock=lambda: self.t, notifier=lambda *a: None, env=self.env
        )


def test_defaults():
    assert not rh.enabled({}) and rh.enabled({"HIRO_RETRY_HANDOFF": "1"}) and rh.timeout_s({}) == 60


def test_nobody_touches_result_page_goes_back_to_program_after_60s(tmp_path):
    r = Rig(tmp_path, ["result"])
    assert r.run() == "auto" and 60 <= r.t < 60 + 2 * rh.POLL_S
    assert not r.path.exists() and all(r.paused)


def test_user_plays_and_passes(tmp_path):
    """点了再挑戦（确认框 / 读取）→ 考试中很久（不计时）→ 离开结算页：程序接着走。"""
    screens = ["result"] * 5 + ["other"] * 3 + ["exam"] * 400 + ["other"]
    r = Rig(tmp_path, screens)
    assert r.run() == "user" and r.t > 400 * rh.POLL_S


def test_user_plays_fails_again_gets_another_minute(tmp_path):
    screens = ["result"] * 3 + ["exam"] * 50 + ["result"]
    r = Rig(tmp_path, screens)
    assert r.run() == "auto"
    assert r.t >= (3 + 50) * rh.POLL_S + 60  # 回到结算页后重新计 60 秒


def test_user_declines_by_leaving_result_page(tmp_path):
    r = Rig(tmp_path, ["result"] * 3 + ["other"])
    assert r.run() == "user"


def test_short_other_blip_is_not_leaving(tmp_path):
    """点再挑戦后的确认框只停几秒、随后进考试：不算离开。"""
    r = Rig(tmp_path, ["result"] * 2 + ["other"] * 3 + ["exam"] * 5 + ["result"])
    assert r.run() == "auto"


def test_mid_exam_unrecognized_frames_do_not_end_handoff(tmp_path):
    """11-24 mao3：你打到一半，考试画面有 30 秒认不成考试（选中卡的放大图、移动框、你点开的审查日程面板）→ 不能判你打完了、抢过去自己打。"""
    screens = ["result"] * 3 + ["exam"] * 20 + ["other"] * 15 + ["exam"] * 20 + ["result"]
    r = Rig(tmp_path, screens)
    assert r.run() == "auto"  # 打完回到结算页（又没过）：照常再给 60 秒，最后交回程序
    assert r.t >= (3 + 20 + 15 + 20) * rh.POLL_S + 60


def test_played_then_left_needs_longer(tmp_path):
    """打过之后离开（过线进了下一页）：要离开 AWAY_PLAYED_S 才交回。"""
    r = Rig(tmp_path, ["result"] * 2 + ["exam"] * 10 + ["other"])
    assert r.run() == "user"
    assert r.t >= (2 + 10) * rh.POLL_S + rh.AWAY_PLAYED_S


def test_user_plays_and_passes_back_on_result_page(tmp_path, caplog):
    """12-02 千奈 H.I.F qualify-2：你亲手打过线了，回到结算页（过线的结算页也有「再挑戦」按钮）。
    以前当成「也没过」又等 60 秒；读到玩家行「突破」就说过线了，马上交回程序接着走。"""
    r = Rig(tmp_path, ["result"] * 3 + ["exam"] * 50 + ["passed"])
    with caplog.at_level("WARNING", logger="hiro.runtime.retry_handoff"):
        assert r.run() == "user"
    assert r.t <= (3 + 50 + rh.PASS_POLLS) * rh.POLL_S
    assert not any(r.outcomes[:3])  # 没打过之前不读突破 / 敗退（整页 OCR 贵）
    assert "也没过" not in caplog.text and "过线" in caplog.text


def test_result_after_play_unknown_outcome_makes_no_claim(tmp_path, caplog):
    """回到结算页但还没读出突破 / 敗退（名单入场动画）：不说「也没过」，照旧给 60 秒。"""
    r = Rig(tmp_path, ["result"] * 3 + ["exam"] * 5 + ["result"])
    with caplog.at_level("WARNING", logger="hiro.runtime.retry_handoff"):
        assert r.run() == "auto"
    assert "也没过" not in caplog.text


def test_failed_after_play_says_so(tmp_path, caplog):
    r = Rig(tmp_path, ["result"] * 3 + ["exam"] * 5 + ["failed"])
    with caplog.at_level("WARNING", logger="hiro.runtime.retry_handoff"):
        assert r.run() == "auto"
    assert "也没过" in caplog.text
    assert r.t >= (3 + 5) * rh.POLL_S + 60


def test_window_move_is_labelled_retry_not_unread_story(tmp_path, monkeypatch):
    """挪 DMM 窗口的日志写「再挑戦交给人」，不写成「未读剧情」（12-02 被当成剧情误判）。"""
    from hiro.runtime import unread_story

    whys = []
    monkeypatch.setattr(unread_story, "_show_game", lambda env, why="未读剧情": whys.append(why))
    Rig(tmp_path, ["other"]).run()
    assert whys == ["再挑戦交给人"]


def test_pass_read_one_poll_late_still_counts(tmp_path):
    """回到结算页第一拍名单还在入场（读不出突破 / 敗退），下一拍才读到突破：照样算过线、交回程序。"""
    r = Rig(tmp_path, ["result"] * 3 + ["exam"] * 5 + ["result", "passed"])
    assert r.run() == "user" and r.t <= (3 + 5 + 1 + rh.PASS_POLLS) * rh.POLL_S


def test_passed_without_playing_is_just_result_page(tmp_path):
    """没打过就读到「突破」（读错）：不当成你打过线了，照旧按结算页计时交回程序决定。"""
    r = Rig(tmp_path, ["passed"])
    assert r.run() == "auto" and r.t >= 60


def test_handoff_screen_reads_pass_on_result_page(monkeypatch):
    """hif.handoff_screen：带再挑戦的结算页按玩家行的突破 / 敗退分 passed / failed，读不出是 result；考试中 exam；别的 other。"""
    from types import SimpleNamespace as NS

    import hiro.produce.hif as hif
    import hiro.vision.hif as vh

    retry = [NS(text="再挑戦", rect=NS(center=NS(y=1100)))]
    state = {"exam": False, "texts": retry, "passed": True}
    monkeypatch.setattr(vh, "is_hif_exam", lambda img: state["exam"])
    monkeypatch.setattr(vh, "is_hif_result", lambda img: True)
    monkeypatch.setattr(vh, "read_hif_result", lambda img: {"passed": state["passed"]})
    monkeypatch.setattr(hif, "screen_texts", lambda img: state["texts"])
    assert hif.handoff_screen(None, True) == "passed"
    assert hif.handoff_screen(None) == "result"  # 不要求读结果：不跑整页 OCR
    state["passed"] = False
    assert hif.handoff_screen(None, True) == "failed"
    state["passed"] = None
    assert hif.handoff_screen(None, True) == "result"
    state["texts"] = []
    assert hif.handoff_screen(None) == "other"
    state["exam"] = True
    assert hif.handoff_screen(None) == "exam"


def test_single_passed_read_is_not_enough(tmp_path):
    """打完回到结算页只有一拍读到「突破」、下一拍又是敗退（读错）：不交回程序点次へ（选拔没过点次へ = 培育结束）。"""
    r = Rig(tmp_path, ["result"] * 2 + ["exam"] * 5 + ["passed", "failed"])
    assert r.run() == "auto"


class _DeletingRig(Rig):
    """第 n 拍你删了等人文件（手动「继续」）。"""

    def __init__(self, tmp_path, screens, at):
        super().__init__(tmp_path, screens)
        self.at = at

    def sleep(self, s):
        super().sleep(s)
        if len(self.paused) == self.at:
            self.path.unlink(missing_ok=True)


def test_manual_continue_on_failed_result_page_goes_back_to_program(tmp_path):
    """删等人文件时画面还在没过线的结算页：交回程序按规则决定（不能当成你处理过了，程序直接点次へ = 选拔没过结束培育）。"""
    r = _DeletingRig(tmp_path, ["failed"], at=3)
    assert r.run() == "auto"


def test_manual_continue_after_passing_retry(tmp_path):
    """打过、连着两拍读到突破（上一拍 + 删文件这一拍）：你处理完了。"""
    r = _DeletingRig(tmp_path, ["result"] * 2 + ["exam"] * 5 + ["passed"], at=9)
    assert r.run() == "user"


def test_manual_continue_single_passed_read_goes_back_to_program(tmp_path):
    """删文件那一拍才第一次读到突破（可能读错）：交回程序按新画面重读再定，不当成你处理完（会点次へ）。"""
    r = _DeletingRig(tmp_path, ["result"] * 2 + ["exam"] * 5 + ["passed"], at=8)
    assert r.run() == "auto"


def test_manual_continue_after_failed_retry_goes_back_to_program(tmp_path):
    """打过、回到结算页读到敗退时删文件：交回程序决定再挑戦，不能当成你处理过了（点次へ = 选拔没过结束培育）。"""
    r = _DeletingRig(tmp_path, ["result"] * 2 + ["exam"] * 5 + ["failed"], at=8)
    assert r.run() == "auto"


def test_wait_reports_whether_you_played(tmp_path):
    info = {}
    r = Rig(tmp_path, ["result"] * 2 + ["exam"] * 3 + ["failed"])
    assert (
        rh.wait(
            "qualify-2", look=r.look, sleep=r.sleep, clock=lambda: r.t, notifier=lambda *a: None, env=r.env, info=info
        )
        == "auto"
    )
    assert info == {"tried": True, "outcome": "failed"}
    info = {}
    r = Rig(tmp_path, ["result"])
    rh.wait("qualify-2", look=r.look, sleep=r.sleep, clock=lambda: r.t, notifier=lambda *a: None, env=r.env, info=info)
    assert info == {"tried": False, "outcome": None}


def test_manual_continue_off_result_page(tmp_path):
    r = _DeletingRig(tmp_path, ["other"] * 2, at=1)
    assert r.run() == "user"


RESULT_TEXTS = ("1位", "突破", "敗退", "48,603Pt")  # 结算名单（按钮被通知盖住时还读得到）
OTHER_TEXTS = ("レッスン", "おでかけ", "相談")  # 离开结算页后的画面


def _retry_core(
    monkeypatch,
    *,
    tried,
    after,
    result_page=lambda n: True,
    button_after=lambda n: True,
    outcome=None,
    page_texts=RESULT_TEXTS,
    in_exam=False,
):
    """_retry_if_failed：交接前读到敗退；交接交回程序（auto）之后：你打过没有（tried）、结算结果每拍读到的 passed（after）。"""
    from types import SimpleNamespace as NS

    import hiro.produce.hif as hif
    import hiro.vision.hif as vh

    st = {"handed": False, "reads": 0, "pages": 0}
    clicks = []
    core = hif.HifCore.__new__(hif.HifCore)
    core.rec, core.s = NS(log=lambda *a, **k: None), NS(observe=lambda **k: None, note=lambda *a: None)

    def handoff(label):
        core._handoff_ran, core._handoff_tried, core._handoff_outcome, st["handed"] = True, tried, outcome, True
        return False

    def read(img):
        if not st["handed"]:
            return {"passed": False, "score": 1}
        st["reads"] += 1
        return {"passed": after(st["reads"]), "score": 1}

    def is_result(img):
        st["pages"] += 1
        return True if not st["handed"] else result_page(st["pages"])

    def texts(img):
        if st["handed"]:
            st["texts"] = st.get("texts", 0) + 1
        if st["handed"] and not button_after(st["texts"]):
            return [NS(text=t, rect=NS(center=NS(y=600))) for t in page_texts]
        return [NS(text="再挑戦" + ("（新）" if st["handed"] else ""), rect=NS(center=NS(y=1100)))]

    core._handoff_retry = handoff
    core._click_retry = lambda label, btn, texts: clicks.append(btn.text) or None
    core._stop = lambda page, why, **k: clicks.append("停机")
    monkeypatch.setattr(hif, "device", NS(screenshot=lambda: None))
    monkeypatch.setattr(hif, "sleep", lambda s: None)
    monkeypatch.setattr(vh, "is_hif_result", is_result)
    monkeypatch.setattr(vh, "read_hif_result", read)
    monkeypatch.setattr(vh, "is_hif_exam", lambda img: in_exam)
    monkeypatch.setattr(hif, "screen_texts", texts)
    monkeypatch.setattr(hif, "button_text", lambda t, w: w in t)
    return core, clicks


def test_untouched_handoff_retries_with_fresh_button_even_if_title_template_flickers(monkeypatch):
    """没人动、60 秒后交回程序：还是交接前确认过的敗退页，用新画面的按钮再挑戦；标题模板一帧没认出（DMM 0.61 贴阈值）不能放弃。"""
    core, clicks = _retry_core(monkeypatch, tried=False, after=lambda n: None, result_page=lambda n: False)
    core._retry_if_failed("qualify-2")
    assert clicks == ["再挑戦（新）"]


def test_program_does_not_retry_after_user_passed(monkeypatch):
    """12-02 审查：你亲手打过线后走开，读不出突破、60 秒后交回程序（auto）；以前拿交接前那张图的按钮点再挑戦，多用一次免费次数 / 券。"""
    core, clicks = _retry_core(monkeypatch, tried=True, after=lambda n: True)
    assert core._retry_if_failed("qualify-2") is False and clicks == []


def test_program_retries_when_your_retry_also_failed(monkeypatch):
    core, clicks = _retry_core(monkeypatch, tried=True, after=lambda n: None if n == 1 else False)
    core._retry_if_failed("qualify-2")
    assert clicks == ["再挑戦（新）"]


def test_unreadable_after_play_uses_result_read_while_waiting(monkeypatch):
    """你打过、交回时重读不出：按等你时最后读到的结果（敗退 → 再挑戦；过线 → 不再挑戦）。"""
    core, clicks = _retry_core(monkeypatch, tried=True, after=lambda n: None, outcome="failed")
    core._retry_if_failed("qualify-2")
    assert clicks == ["再挑戦（新）"]
    core, clicks = _retry_core(monkeypatch, tried=True, after=lambda n: None, outcome="passed")
    assert core._retry_if_failed("qualify-2") is False and clicks == []


def test_unreadable_after_play_and_while_waiting_stops(monkeypatch):
    """两边都没读到：再挑戦可能多花一次、点次へ可能结束培育，都不可逆 → 停机交给人。"""
    core, clicks = _retry_core(monkeypatch, tried=True, after=lambda n: None)
    assert core._retry_if_failed("qualify-2") is False and clicks == ["停机"]


def test_program_does_not_retry_when_button_gone(monkeypatch):
    """交回时已经离开结算页（你点了次へ，画面上没有结算名单）：不再挑戦，照常收尾。"""
    core, clicks = _retry_core(
        monkeypatch, tried=False, after=lambda n: False, button_after=lambda n: False, page_texts=OTHER_TEXTS
    )
    assert core._retry_if_failed("qualify-2") is False and clicks == []


def test_no_button_when_you_already_restarted_the_exam(monkeypatch):
    """交回那一刻你刚点了再挑戦、已经在考试里：不停机、不再点，按考试重开交给主循环接着打（不能当离页，否则这场没人打、空闲停机）。"""
    import hiro.produce.hif as hif

    monkeypatch.setattr(hif.HifCore, "exams_done", 2)
    core, clicks = _retry_core(
        monkeypatch, tried=False, after=lambda n: False, button_after=lambda n: False, page_texts=(), in_exam=True
    )
    core.exam_count = 2
    assert core._retry_if_failed("qualify-2") is True and clicks == []
    assert core.exam_restarted and core.exam_count == 1 and hif.HifCore.exams_done == 1


@pytest.mark.parametrize(
    "page_texts",
    [RESULT_TEXTS, ()],  # 名单还读得到（通知盖住按钮）；整屏读不出字（过渡 / 黑帧）
)
def test_button_unreadable_without_proof_of_leaving_stops(monkeypatch, page_texts):
    """PR #381 审查：连看 3 帧都没读到「再挑戦」、又不能正面确认离开了结算页（标题模板 3 帧都抖掉也一样）：
    不能当成不再挑戦去点次へ（选拔没过 = 结束培育），停机交给人。"""
    core, clicks = _retry_core(
        monkeypatch,
        tried=False,
        after=lambda n: False,
        button_after=lambda n: False,
        result_page=lambda n: False,
        page_texts=page_texts,
    )
    core._retry_if_failed("qualify-2")
    assert clicks == ["停机"]


def test_button_missed_on_one_frame_still_retries(monkeypatch):
    """交回那一帧没认出「再挑戦」（过渡帧 / 系统通知盖着）：再看一帧，认出来照样再挑戦。"""
    core, clicks = _retry_core(monkeypatch, tried=False, after=lambda n: False, button_after=lambda n: n > 1)
    core._retry_if_failed("qualify-2")
    assert clicks == ["再挑戦（新）"]


def test_new_attempt_discards_previous_result(tmp_path):
    """交接里你打了两次：第 1 次读到敗退，第 2 次回到结算页读不出——不能拿第 1 次的「没过」当第 2 次的结果。"""
    info = {}
    r = Rig(tmp_path, ["result"] * 2 + ["exam"] * 5 + ["failed"] + ["exam"] * 5 + ["result"])
    rh.wait("qualify-2", look=r.look, sleep=r.sleep, clock=lambda: r.t, notifier=lambda *a: None, env=r.env, info=info)
    assert info == {"tried": True, "outcome": None}
