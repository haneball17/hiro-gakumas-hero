"""N80（11-30 / 12-01 Windows）：结束报告「6 场考试：0 / 1 / 848 / 9 / 2 / 4,123」——把初的课程也算成考试，中间 / 最终考试的分
又是考试最后一步的画面分（结算 900 Pt / 5899 Pt）。现在：课程不列；初的结算名次页（考试循环自己 observe、记在下一步的
observations_before 里）挂到这场考试上，用结算分。"""

import json

from hiro.cli import report


def _exam(seq, label, score, rem):
    return {"seq": seq, "state": {"page": {"name": "HIF_EXAM"}, "exam": {"score": score, "remaining_turns": rem},
                                  "exam_session": {"label": label}},
            "observation": {"page": {"name": "HIF_EXAM"}}, "decision": {"action": {"kind": "play_card"}, "source": "algo"}}  # fmt: skip


def _after(seq, result_score, rank=1):
    """考完回到选行动页的那一步：结算名次页在 observations_before 里（hiro.runtime.hajime 的 exam_result）。"""
    return {"seq": seq, "state": {"page": {"name": "ACTION_SELECT"}}, "observation": {"page": {"name": "ACTION_SELECT"}},
            "observations_before": [{"seq": seq - 1, "page": {"name": "HIF_EXAM_RESULT"},
                                     "fields": {"score": result_score, "rank": rank, "passed": True}}],
            "decision": {"action": {"kind": "produce_next"}, "source": "rule"}}  # fmt: skip


def _write(tmp_path, steps):
    seg = tmp_path / "20261201-175057-54d5"
    seg.mkdir()
    (seg / "steps.jsonl").write_text("\n".join(json.dumps(s) for s in steps) + "\n", encoding="utf-8")
    return seg.name


def test_lessons_not_listed_and_settled_scores_used(tmp_path):
    base = _write(tmp_path, [
        _exam(1, "hajime-lesson-da-sp", 0, 7), _exam(2, "hajime-lesson-da-sp", 9, 6),
        _exam(3, "hajime-mid1", 700, 2), _exam(4, "hajime-mid1", 848, 1), _after(6, 900),
        _exam(7, "hajime-lesson-vo-hard", 2, 9),
        _exam(8, "hajime-final", 4000, 2), _exam(9, "hajime-final", 4123, 1), _after(11, 5899),
    ])  # fmt: skip
    exams = report.exam_scores(base, tmp_path)
    assert exams == [{"label": "hajime-mid1", "score": 900}, {"label": "hajime-final", "score": 5899}]
    assert report.score_line(exams) == "2 场考试：900 / 5,899"


def test_without_result_page_falls_back_to_last_exam_score(tmp_path):
    base = _write(tmp_path, [_exam(1, "hajime-final", 4123, 1)])
    assert report.exam_scores(base, tmp_path) == [{"label": "hajime-final", "score": 4123}]


def test_hajime_result_observation_keeps_score():
    """考试循环传给 observe 的结算字段经转换后分数还在（原来传 score、转换只认 my_score，trace 里一直是空）。"""
    from hiro.vision.observe import observation

    obs = observation(1, 0.0, "HIF_EXAM_RESULT", {"my_score": 900, "rank": 1, "passed": True, "retry": None})
    assert obs.fields["score"] == 900 and obs.fields["rank"] == 1


def test_is_lesson():
    assert report.is_lesson("hajime-lesson-vo-sp") and report.is_lesson("nia-lesson-da")
    assert not report.is_lesson("hajime-mid1") and not report.is_lesson("hajime-final") and not report.is_lesson("r1")
