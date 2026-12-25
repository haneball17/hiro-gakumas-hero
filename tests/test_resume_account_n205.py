"""N205（12-03 23:36 Mac 续打）：续打拿了上一个账号（17:37 的初 LEGEND）的 trace 当底——resume_chain 只看同种类最近一个
没打完的任务，不看账号。现在：任务记下开局时的账号（信息库当前账号）；续打时上一局账号和现在不同、或者上一局在「切换账号」之前就停了，
都不接（老任务没记账号，靠切换时间挡）。"""

import json
import time

from hiro.cli import jobs
from hiro.cli.store import Store

FKTN = "i_card-fktn-3-000"


def _job(home, jid, kind, params, state, ended=None, account=None):
    d = jobs.jobs_dir(home) / jid
    d.mkdir(parents=True)
    j = {"id": jid, "kind": kind, "params": params, "state": state, "ended_at": ended or time.time()}
    if account:
        j["account"] = account
    (d / "job.json").write_text(json.dumps(j), encoding="utf-8")


def test_resume_skips_job_of_other_account(tmp_path):
    _job(tmp_path, "20261203-173738-57f1", "hajime", {"idol": FKTN}, "failed", account="QWER5678")
    out = jobs.resume_chain(jobs.jobs_dir(tmp_path), tmp_path / "work" / "traces", "hajime", {"command": "resume"},
                            account="ZXCV9012")  # fmt: skip
    assert out == {}


def test_resume_finds_older_job_of_same_account(tmp_path):
    _job(
        tmp_path,
        "20261203-100000-aaaa",
        "hajime",
        {"idol": FKTN},
        "stopped",
        ended=time.time() - 3600,
        account="ZXCV9012",
    )
    _job(tmp_path, "20261203-173738-57f1", "hajime", {"idol": "i_card-x"}, "failed", account="QWER5678")
    out = jobs.resume_chain(jobs.jobs_dir(tmp_path), tmp_path / "work" / "traces", "hajime", {"command": "resume"},
                            account="ZXCV9012")  # fmt: skip
    assert out["trace"] == "20261203-100000-aaaa-r1" and out["idol"] == FKTN


def test_resume_skips_job_ended_before_account_switch(tmp_path):
    """老任务没记账号：在切换账号之前就停了的不接。"""
    _job(tmp_path, "20261203-173738-57f1", "hajime", {"idol": FKTN}, "failed", ended=time.time() - 7200)
    out = jobs.resume_chain(jobs.jobs_dir(tmp_path), tmp_path / "work" / "traces", "hajime", {"command": "resume"},
                            switched_at=time.time() - 600)  # fmt: skip
    assert out == {}


def test_resume_same_account_after_switching_away_and_back(tmp_path):
    """A 打的局停下后切到 B、又切回 A（切换时间更新为现在）：A 自己记了账号的那局照样接，不被切换时间挡掉。"""
    _job(tmp_path, "20261203-100000-aaaa", "hajime", {"idol": FKTN}, "stopped", ended=time.time() - 3600,
         account="ZXCV9012")  # fmt: skip
    out = jobs.resume_chain(jobs.jobs_dir(tmp_path), tmp_path / "work" / "traces", "hajime", {"command": "resume"},
                            account="ZXCV9012", switched_at=time.time() - 60)  # fmt: skip
    assert out["trace"] == "20261203-100000-aaaa-r1" and out["idol"] == FKTN


def test_switch_account_records_time_only_on_real_switch(tmp_path):
    st = Store(tmp_path / "hiro.db")
    st.switch_account("QWER5678")  # 第一次识别：不算切换
    assert st.account_switched_at() is None
    st.switch_account("QWER5678")
    assert st.account_switched_at() is None
    st.switch_account("ZXCV9012")
    assert st.account_switched_at() is not None


def test_job_records_account(tmp_path):
    st = Store(tmp_path / "hiro.db")
    st.switch_account("ZXCV9012")
    job = jobs.Job(tmp_path, jobs.KINDS["hajime"], {"command": "new", "idol": FKTN})
    assert job.describe()["account"] == "ZXCV9012"


def test_current_account_info_reads_hiro_home_env(tmp_path, monkeypatch):
    """conftest 的隔离夹具只在没给 home 也没设 HIRO_HOME 时才当作不知道账号；用例 setenv HIRO_HOME 就读那个库。"""
    from hiro.state import idol_locks

    assert idol_locks.current_account_info() == (None, None)  # 没设 HIRO_HOME：不碰开发机的库
    st = Store(tmp_path / "hiro.db")
    st.switch_account("QWER5678")
    st.switch_account("ZXCV9012")
    st.db.close()
    monkeypatch.setenv("HIRO_HOME", str(tmp_path))
    account, since = idol_locks.current_account_info()
    assert account == "ZXCV9012" and since is not None
