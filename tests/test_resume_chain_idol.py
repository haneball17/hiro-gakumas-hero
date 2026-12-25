"""续打接上一段：调用方给的偶像卡和上一个没打完的任务不是同一张时，不接（12-10 审查）。

助手「接着打」12-10 起必带 --idol。游戏里手动开了别的偶像（12-09：上一段是广，游戏里是千奈），
要是还把 trace 接到广那局的基名后面，hif.Core 会从广的 trace 读回考完的场数、本战上下文，偶像对了局面却是别人的。"""

import json
import time

from hiro.cli import jobs

HIRO = "i_card-skin-shro-3-007"
CHINA = "i_card-skin-kcna-3-019"


def _prev_job(tmp_path, idol):
    jd = jobs.jobs_dir(tmp_path) / "20261208-120000-ab12"
    jd.mkdir(parents=True)
    prev = {"id": jd.name, "kind": "hif", "params": {"idol": idol, "mode": "qualify"}, "state": "stopped",
            "ended_at": time.time()}  # fmt: skip
    (jd / "job.json").write_text(json.dumps(prev), encoding="utf-8")
    traces = tmp_path / "work" / "traces"
    (traces / jd.name).mkdir(parents=True)
    return jd.name, traces


def test_resume_chain_skips_other_idol(tmp_path):
    _, traces = _prev_job(tmp_path, HIRO)
    out = jobs.resume_chain(jobs.jobs_dir(tmp_path), traces, "hif", {"command": "resume", "idol": CHINA})
    assert out == {}


def test_resume_chain_same_idol_still_chains(tmp_path):
    base, traces = _prev_job(tmp_path, HIRO)
    out = jobs.resume_chain(jobs.jobs_dir(tmp_path), traces, "hif", {"command": "resume", "idol": HIRO})
    assert out == {"trace": f"{base}-r1"}


def test_resume_titles_name_the_idol(tmp_path, monkeypatch):
    """接着打的任务标题带偶像名（12-10：原来只写「继续 H.I.F 培育」，看不出这局打的是谁）。
    偶像名来自资料库：在临时 HIRO_HOME 里写一份最小的，不读开发机缓存、不下载。"""
    monkeypatch.setenv("HIRO_HOME", str(tmp_path))
    cat = tmp_path / "catalog"
    cat.mkdir()
    zh = {"idols": {CHINA.replace("i_card-skin-", "i_card-"): {"name": "测试千奈"}}}
    (cat / "catalog.zh.json").write_text(json.dumps(zh, ensure_ascii=False), encoding="utf-8")
    name = jobs.idol_name(CHINA)
    assert name == "测试千奈"
    hif = jobs._hif_summary({"command": "resume", "idol": CHINA, "mode": "main"})
    assert hif.startswith("继续 H.I.F 培育") and name in hif
    assert "活动模式" not in hif
    assert jobs._hif_summary({"command": "resume"}) == "继续 H.I.F 培育"
    hajime = jobs.KINDS["hajime"].summary({"command": "resume", "idol": CHINA})
    assert hajime.startswith("继续 ") and name in hajime


def _age(tmp_path, base, days):
    p = jobs.jobs_dir(tmp_path) / base / "job.json"
    j = json.loads(p.read_text(encoding="utf-8"))
    j["ended_at"] = time.time() - days * 86400
    p.write_text(json.dumps(j), encoding="utf-8")


def test_resume_chain_same_idol_after_two_days(tmp_path):
    """N323（12-13 Windows 第 87 张）：12-10 21:44 停在初 LEGEND 课程中途，用户借走 Windows 约 70 小时，12-13 续打时偶像对得上，
    但超过两天没接上一段 trace：牌组账本是空的、最大体力没读到，续打那节课 GNRPA 拼不出编成退回 uinet。
    调用方明确给了同一张偶像卡时放宽到 RESUME_CHAIN_SAME_IDOL_MAX_AGE_S；偶像不明 / 不同照旧两天不接。"""
    base, traces = _prev_job(tmp_path, HIRO)
    _age(tmp_path, base, 3)
    same = jobs.resume_chain(jobs.jobs_dir(tmp_path), traces, "hif", {"command": "resume", "idol": HIRO})
    assert same == {"trace": f"{base}-r1"}
    assert jobs.resume_chain(jobs.jobs_dir(tmp_path), traces, "hif", {"command": "resume"}) == {}  # 偶像不明：两天
    assert jobs.resume_chain(jobs.jobs_dir(tmp_path), traces, "hif", {"command": "resume", "idol": CHINA}) == {}
    _age(tmp_path, base, jobs.RESUME_CHAIN_SAME_IDOL_MAX_AGE_S / 86400 + 1)
    assert jobs.resume_chain(jobs.jobs_dir(tmp_path), traces, "hif", {"command": "resume", "idol": HIRO}) == {}
