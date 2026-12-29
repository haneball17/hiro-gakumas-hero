"""设置「存储空间」：统计、删除、按设置清理、截图存不存（用户 11-28）。"""

import json
import time

from hiro import shots
from hiro.cli import storage

import pytest

pytestmark = pytest.mark.synthetic  # 只造假文件，不读游戏截图


def _job(home, jid, kind="hajime", state="done", trace=None, frames=3, ended=None, review=False, started=None):
    d = home / "jobs" / jid
    (d / "frames").mkdir(parents=True)
    for i in range(frames):
        (d / "frames" / f"{i:05d}.jpg").write_bytes(b"x" * 1000)
    rec = {"id": jid, "kind": kind, "state": state, "params": {"trace": trace} if trace else {},
           "summary": f"{kind} 一局", "started_at": started or storage._job_time(jid), "ended_at": ended}  # fmt: skip
    (d / "job.json").write_text(json.dumps(rec), encoding="utf-8")
    (d / "events.jsonl").write_text("{}\n", encoding="utf-8")
    if review:
        (d / "review.html").write_text("r" * 500, encoding="utf-8")
    t = home / "work" / "traces" / (trace or jid)
    (t / "frames").mkdir(parents=True)
    (t / "frames" / "00001.jpg").write_bytes(b"y" * 2000)
    (t / "steps.jsonl").write_text("{}\n", encoding="utf-8")
    return d


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setattr(storage, "_daily_root", lambda: tmp_path / "daily")
    return h


def test_usage_splits_shots_record_review(home):
    _job(home, "20261127-100000-aaaa", ended=time.time(), review=True)
    (home / "work" / "reports").mkdir(parents=True)
    (home / "work" / "reports" / "a.log").write_text("l" * 300, encoding="utf-8")
    u = storage.usage(home)
    (row,) = u["jobs"]
    assert row["shots"] == 5000 and row["shot_count"] == 4 and row["review"] == 500
    assert row["record"] > 0 and not row["resumable"]  # 打完了：能整局删
    cats = {c["id"]: c["bytes"] for c in u["categories"]}
    assert cats["shots"] == 5000 and cats["logs"] == 300 and cats["review"] == 500
    assert u["prefs"]["shots"] == "off" and u["prefs"]["cap_gb"] == 2  # 缺省


def test_delete_shots_keeps_record(home):
    d = _job(home, "20261127-100000-aaaa", ended=time.time(), review=True)
    r = storage.delete(home, ["20261127-100000-aaaa"], "shots")
    assert r["deleted"] == ["20261127-100000-aaaa"] and r["freed"] == 5500
    assert not (d / "frames").exists() and not (d / "review.html").exists()
    assert (d / "job.json").exists() and (home / "work/traces/20261127-100000-aaaa/steps.jsonl").exists()


def test_delete_all_spares_resumable_record_and_running(home):
    _job(home, "20261126-100000-done", ended=time.time())
    _job(home, "20261127-100000-fail", state="failed", ended=time.time())  # 最近一局初没打完：能接着打
    _job(home, "20261127-110000-live", kind="daily", state="running", started=time.time() - 60)
    r = storage.delete(home, ["20261126-100000-done", "20261127-100000-fail", "20261127-110000-live"], "all")
    assert not (home / "jobs/20261126-100000-done").exists()
    assert not (home / "work/traces/20261126-100000-done").exists()
    assert r["kept_record"] == ["20261127-100000-fail"]
    assert (home / "work/traces/20261127-100000-fail/steps.jsonl").exists()
    assert not (home / "jobs/20261127-100000-fail/frames").exists()  # 截图照删
    assert r["skipped"] == ["20261127-110000-live"] and (home / "jobs/20261127-110000-live/frames").exists()
    with pytest.raises(storage.CliError):
        storage.delete(home, ["x"], "everything")


def test_after_job_and_prune_follow_settings(home):
    old = time.time() - 9 * storage.DAY
    _job(home, "20261118-100000-old", ended=old)
    _job(home, "20261127-100000-new", ended=time.time())
    # 缺省（不保存）：正常结束删光，出错停下留着
    assert storage.after_job(home, "20261127-100000-new", ok=False) == 0
    assert storage.after_job(home, "20261127-100000-new", ok=True) == 5000
    (home / "settings.json").write_text(json.dumps({"shots": "7d", "log_days": "7"}), encoding="utf-8")
    logs = home / "work" / "reports"
    logs.mkdir(parents=True)
    (logs / "old.log").write_text("x", encoding="utf-8")
    import os

    os.utime(logs / "old.log", (old, old))
    storage.prune(home)
    assert not (home / "jobs/20261118-100000-old/frames").exists() and not (logs / "old.log").exists()
    assert (home / "work/traces/20261118-100000-old/steps.jsonl").exists()
    (home / "settings.json").write_text(json.dumps({"shots": "all"}), encoding="utf-8")
    assert storage.after_job(home, "20261118-100000-old", ok=True) == 0  # 都留：不删


def test_prune_cap_drops_oldest_shots_first(home, monkeypatch):
    _job(home, "20261120-100000-a", ended=time.time(), frames=10)
    _job(home, "20261121-100000-b", ended=time.time(), frames=10)
    (home / "settings.json").write_text(json.dumps({"shots": "all", "storage_cap": "1"}), encoding="utf-8")
    monkeypatch.setattr(storage, "GB", 20000)  # 上限 20 KB：删掉最旧的一局就够
    storage.prune(home)
    assert not (home / "jobs/20261120-100000-a/frames").exists()
    assert (home / "jobs/20261121-100000-b/frames").exists()


def test_daily_dirs_belong_to_daily_job(home, tmp_path):
    _job(home, "20261127-173020-dddd", kind="daily", ended=time.time() + 600, frames=0)
    dd = tmp_path / "daily" / "20261127-173022"
    dd.mkdir(parents=True)
    (dd / "shop-before.png").write_bytes(b"p" * 700)
    (row,) = storage.usage(home)["jobs"]
    assert row["shots"] == 2000 + 700 and row["shot_count"] == 2
    storage.delete(home, ["20261127-173020-dddd"], "shots")
    assert not dd.exists()


def test_env_from_settings(home):
    assert storage.env_from_settings(home) == {"HIRO_SAVE_SHOTS": "off", "HIRO_SAVE_DAILY_SHOTS": "off",
                                               "HIRO_SHOTS_KEEP_ERROR": "1"}  # fmt: skip
    (home / "settings.json").write_text(json.dumps({"shots": "all", "daily_shots": "7d", "error_shots_off": True}))
    assert storage.env_from_settings(home) == {"HIRO_SAVE_SHOTS": "all", "HIRO_SAVE_DAILY_SHOTS": "7d",
                                               "HIRO_SHOTS_KEEP_ERROR": "0"}  # fmt: skip


def test_rolling_shots(tmp_path, monkeypatch):
    monkeypatch.setattr(shots, "_dirs", {})
    monkeypatch.setenv("HIRO_SAVE_SHOTS", "off")
    monkeypatch.setenv("HIRO_SHOTS_KEEP_ERROR", "0")
    for i in range(6):
        p = tmp_path / f"{i}.jpg"
        p.write_bytes(b"x")
        shots.written(tmp_path, p)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["3.jpg", "4.jpg", "5.jpg"]  # 只留驾驶舱要的 3 张
    monkeypatch.setenv("HIRO_SAVE_SHOTS", "all")
    monkeypatch.setattr(shots, "_dirs", {})
    for i in range(6, 10):
        p = tmp_path / f"{i}.jpg"
        p.write_bytes(b"x")
        shots.written(tmp_path, p)
    assert len(list(tmp_path.iterdir())) == 7
    monkeypatch.delenv("HIRO_SAVE_SHOTS")
    assert shots.mode() == "all"  # 命令行直接跑：照旧都存


def test_drop_daily(tmp_path, monkeypatch):
    a, b = tmp_path / "a.png", tmp_path / "b.png"
    a.write_bytes(b"1")
    b.write_bytes(b"2")
    summary = [{"task": "x", "ok": True, "before": str(a)}, {"task": "y", "ok": False, "before": str(b)}]
    monkeypatch.setenv("HIRO_SAVE_DAILY_SHOTS", "off")
    assert shots.drop_daily(summary) == 1 and not a.exists() and b.exists()  # 出错那项留着


def test_child_env_has_shot_settings(hiro_home):
    from hiro.cli.jobs import KINDS, Job

    hiro_home.mkdir(parents=True, exist_ok=True)
    (hiro_home / "settings.json").write_text(json.dumps({"shots": "all"}), encoding="utf-8")
    env = Job(hiro_home, KINDS["hajime"], {"command": "resume"}).child_env()
    assert env["HIRO_SAVE_SHOTS"] == "all" and env["HIRO_SAVE_DAILY_SHOTS"] == "off"


def test_trace_name_cannot_escape(home):
    """job.json 里的 trace 带路径（../）时按任务编号找，删不到 traces 外面。"""
    _job(home, "20261127-100000-aaaa", ended=time.time(), trace="../../victim")
    j = storage.Job(home, home / "jobs" / "20261127-100000-aaaa")
    assert j.trace == home / "work" / "traces" / "20261127-100000-aaaa"


def test_resume_chain_all_locked(home):
    """11-28 review：失败 → 续打又失败，两段都不能整局删（再续打要读前面每一段）；最近一次打完之前的照常能删。"""
    _job(home, "20261127-080000-aaaa", state="done", ended=time.time())
    _job(home, "20261127-090000-bbbb", state="failed", ended=time.time())
    _job(home, "20261127-100000-cccc", state="failed", ended=time.time(), trace="20261127-090000-bbbb-r1")
    rows = {r["id"]: r for r in storage.usage(home)["jobs"]}
    assert rows["20261127-090000-bbbb"]["resumable"] and rows["20261127-100000-cccc"]["resumable"]
    assert not rows["20261127-080000-aaaa"]["resumable"]


def test_trace_dot_or_drive_cannot_escape(home):
    for i, bad in enumerate((".", "C:x", "..")):
        d = home / "jobs" / f"20261127-11000{i}-eeee"
        d.mkdir(parents=True)
        (d / "job.json").write_text(json.dumps({"params": {"trace": bad}}), encoding="utf-8")
        assert storage.Job(home, d).trace == home / "work" / "traces" / d.name, bad  # 不认，按任务号


def test_log_days_keeps_run_reports(home, monkeypatch):
    import os

    monkeypatch.setattr(
        storage,
        "prefs",
        lambda h: {"shots": "all", "daily_shots": "all", "keep_error": True, "log_days": 7, "cap_gb": 0},
    )
    runs = home / "work" / "reports" / "runs"
    runs.mkdir(parents=True)
    (runs / "x.json").write_text("{}", encoding="utf-8")
    (home / "work" / "reports" / "old.log").write_text("l", encoding="utf-8")
    for f in (runs / "x.json", home / "work" / "reports" / "old.log"):
        os.utime(f, (1, 1))
    storage.prune(home)
    assert (runs / "x.json").exists() and not (home / "work" / "reports" / "old.log").exists()


def test_paused_job_with_live_process_is_protected(home):
    """暂停到第二天、进程还在：照样当在跑，不删截图；进程没了才放开（CodeRabbit #215）。"""
    import os

    started = time.time() - 2 * storage.DAY
    _job(home, "20261126-100000-paus", state="paused", started=started)
    rec_p = home / "jobs/20261126-100000-paus/job.json"
    rec = json.loads(rec_p.read_text(encoding="utf-8"))
    rec["pid"] = os.getpid()
    rec_p.write_text(json.dumps(rec), encoding="utf-8")
    assert storage.delete(home, ["20261126-100000-paus"], "shots")["skipped"] == ["20261126-100000-paus"]
    rec["pid"] = 2**22 + 12345  # 不存在的进程
    rec_p.write_text(json.dumps(rec), encoding="utf-8")
    assert storage.delete(home, ["20261126-100000-paus"], "shots")["deleted"] == ["20261126-100000-paus"]


def test_delete_reports_undeletable_as_partial(home, monkeypatch):
    """删不掉的（文件被占用）：不报已删、不算腾出的空间（CodeRabbit #215）。"""
    _job(home, "20261127-100000-aaaa", ended=time.time())
    monkeypatch.setattr(storage.shutil, "rmtree", lambda p, ignore_errors=False: None)
    r = storage.delete(home, ["20261127-100000-aaaa"], "shots")
    assert r["partial"] == ["20261127-100000-aaaa"] and r["deleted"] == [] and r["freed"] == 0


def test_rolling_counts_frames_left_from_earlier_run(tmp_path, monkeypatch):
    """续打：目录里上一段留下的截图也算进上限，同一帧的 jpg 和原生 png 一起删（CodeRabbit #215）。"""
    import os

    monkeypatch.setattr(shots, "_dirs", {})
    monkeypatch.setenv("HIRO_SAVE_SHOTS", "off")
    monkeypatch.setenv("HIRO_SHOTS_KEEP_ERROR", "0")
    for i in range(5):
        for name in (f"{i}.jpg", f"{i}.native.png"):
            (tmp_path / name).write_bytes(b"x")
            os.utime(tmp_path / name, (1000 + i, 1000 + i))
    p = tmp_path / "5.jpg"
    p.write_bytes(b"x")
    shots.written(tmp_path, p)
    assert sorted(f.name for f in tmp_path.iterdir()) == ["3.jpg", "3.native.png", "4.jpg", "4.native.png", "5.jpg"]


def test_drop_daily_includes_timeout_and_popup_shots(tmp_path, monkeypatch):
    files = [tmp_path / n for n in ("b.png", "t.png", "p1.png")]
    for f in files:
        f.write_bytes(b"1")
    summary = [{"task": "x", "ok": True, "before": str(files[0]), "timeout_shot": str(files[1]),
                "popups": [{"kind": "k", "shot": str(files[2])}]}]  # fmt: skip
    monkeypatch.setenv("HIRO_SAVE_DAILY_SHOTS", "off")
    assert shots.drop_daily(summary) == 3 and not any(f.exists() for f in files)


def test_agent_cannot_run_storage_deletes():
    from hiro.cli.main import AGENT_READONLY_DENY

    assert {"storage delete", "storage clear-cache", "storage prune"} <= AGENT_READONLY_DENY


# ---- 11-29 审查 / 用户定 ----


def test_cap_cleanup_keeps_review_page(home, monkeypatch):
    """自动清理上限只删截图，复盘页留着；能选 10 / 20 GB（用户 11-29：缺省 2 GB）。"""
    d = _job(home, "20261120-100000-a", ended=time.time(), frames=10, review=True)
    _job(home, "20261121-100000-b", ended=time.time(), frames=10)
    (home / "settings.json").write_text(json.dumps({"shots": "all", "storage_cap": "1"}), encoding="utf-8")
    monkeypatch.setattr(storage, "GB", 20000)
    storage.prune(home)
    assert not (d / "frames").exists() and (d / "review.html").exists()
    (home / "settings.json").write_text(json.dumps({"storage_cap": "20"}), encoding="utf-8")
    assert storage.prefs(home)["cap_gb"] == 20


def test_resume_lock_expires_and_skips_tower(home):
    """「能接着打」只锁续打真会接上的：停下不超过续打能接的最长时间（同一偶像 14 天，N323）的 hif / hajime / nia；
    更早的、偶像之路的都能整局删。"""
    old = time.time() - 15 * 86400
    _job(home, "20261120-090000-aaaa", state="failed", ended=old, started=old)
    _job(home, "20261127-090000-bbbb", kind="tower", state="failed", ended=time.time())
    rows = {r["id"]: r for r in storage.usage(home)["jobs"]}
    assert not rows["20261120-090000-aaaa"]["resumable"] and not rows["20261127-090000-bbbb"]["resumable"]


def test_collect_all_step_dirs_are_not_shots(home):
    """一键全收集各步的结果目录（放着 out.json）不当截图删。"""
    d = _job(home, "20261127-100000-aaaa", kind="collect-all", ended=time.time())
    (d / "1-idols").mkdir()
    (d / "1-idols" / "out.json").write_text("{}", encoding="utf-8")
    storage.delete(home, ["20261127-100000-aaaa"], "shots")
    assert (d / "1-idols" / "out.json").exists() and not (d / "frames").exists()


def test_cap_keeps_latest_failed_job_frames(home, monkeypatch):
    """N90（11-29 Mac G2）：运行环境（src 1.4 GB）也算进总占用，缺省 2 GB 时每局结束的自动清理都把截图删光，
    连刚出错停下、按「出错留画面」该留着的那局也删了（停机帧日志说存了、文件不在，没法查）。最近一局出错停下的截图不自动删。"""
    _job(home, "20261120-100000-a", ended=time.time(), frames=10, state="failed")
    _job(home, "20261121-100000-b", ended=time.time(), frames=10)
    _job(home, "20261122-100000-c", ended=time.time(), frames=10, state="failed")
    (home / "src").mkdir()
    (home / "src" / "big.bin").write_bytes(b"z" * 100_000)  # 运行环境：删不掉的占用
    (home / "settings.json").write_text(json.dumps({"storage_cap": "1"}), encoding="utf-8")
    monkeypatch.setattr(storage, "GB", 20000)
    storage.prune(home)
    assert (home / "jobs/20261122-100000-c/frames").exists()  # 最近一局出错的留着
    assert not (home / "jobs/20261120-100000-a/frames").exists()  # 更早出错的照删
    assert not (home / "jobs/20261121-100000-b/frames").exists()
    # 设成出错也不留画面时照删
    (home / "settings.json").write_text(json.dumps({"storage_cap": "1", "error_shots_off": True}), encoding="utf-8")
    storage.prune(home)
    assert not (home / "jobs/20261122-100000-c/frames").exists()


def test_delete_shots_also_drops_agent_frame_copies(home):
    # CodeRabbit #373 第三轮：hiro job frame 给模型看的画面副本也算这局的截图，删截图 / 自动清理时一起删
    _job(home, "20261127-100000-aaaa", ended=time.time())
    af = home / "work" / "agent-frames"
    af.mkdir(parents=True)
    (af / "20261127-100000-aaaa-00002.jpg").write_bytes(b"z" * 700)
    (af / "20261127-100000-bbbb-00001.jpg").write_bytes(b"z" * 700)
    r = storage.delete(home, ["20261127-100000-aaaa"], "shots")
    assert r["freed"] == 5700
    assert not (af / "20261127-100000-aaaa-00002.jpg").exists()
    assert (af / "20261127-100000-bbbb-00001.jpg").exists()  # 别的任务的不动


def _press_frames(d, name="20261208-101010-press-schedule_probe_open", pairs=1):
    p = d / "calib" / name
    p.mkdir(parents=True)
    for i in range(pairs):
        (p / f"{2 * i + 1:02d}-{i + 1}-before.jpg").write_bytes(b"p" * 100)
        (p / f"{2 * i + 2:02d}-{i + 1}-after.jpg").write_bytes(b"p" * 100)
    return p


def test_after_job_keeps_press_frames_when_shots_off(home):
    """#460（matto 12-08）：截图「不保存」、任务正常结束时，失败 / 补点过的关键点击前后帧（calib/*-press-*）单独留下；
    别的截图（任务帧、trace 帧、calib 里别的排查截图）照删。"""
    d = _job(home, "20261208-100000-aaaa", ended=time.time())
    press = _press_frames(d, pairs=2)
    other = d / "calib" / "20261208-101500-换卡"
    other.mkdir()
    (other / "01-x.jpg").write_bytes(b"o" * 100)
    freed = storage.after_job(home, "20261208-100000-aaaa", ok=True)
    assert press.is_dir() and len(list(press.iterdir())) == 4
    assert not other.exists() and not (d / "frames").exists()
    assert not (home / "work/traces/20261208-100000-aaaa/frames").exists()
    assert freed == 5000 + 100


def test_prune_cap_also_clears_press_frames(home, monkeypatch):
    """留下的关键点击帧算进占用，按总量上限清理时和别的截图一起清（hiro storage prune）。"""
    d = _job(home, "20261208-100000-aaaa", ended=time.time())
    press = _press_frames(d)
    storage.after_job(home, "20261208-100000-aaaa", ok=True)
    assert press.is_dir()
    assert storage.usage(home)["jobs"][0]["shots"] == 200
    (home / "settings.json").write_text(json.dumps({"storage_cap": "1"}), encoding="utf-8")
    monkeypatch.setattr(storage, "GB", 1)  # 上限 1 字节：都要清
    storage.prune(home)
    assert not press.exists()


def test_usage_reports_free_space(home):
    """存储空间「数据目录」一节写所在盘还剩多少（设计 2026-12-07 2.2）。"""
    assert storage.usage(home)["free"] > 0


def test_unfinished_record_kept_while_same_idol_resume_can_chain(home):
    """N323：同一张偶像卡的续打两天以上也接上一段，存储页对应地多保护这些没打完的局的记录。"""
    _job(home, "20261120-100000-fail", state="failed", ended=time.time() - 5 * storage.DAY)
    r = storage.delete(home, ["20261120-100000-fail"], "all")
    assert r["kept_record"] == ["20261120-100000-fail"]
    assert (home / "work/traces/20261120-100000-fail/steps.jsonl").exists()
