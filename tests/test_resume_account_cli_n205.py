"""N205：换账号后续跑不能接上一个账号的 trace。

12-03 23:36 Mac：换到另一个账号（一键全收集读到新的プロデューサーID），续跑「初」却接了上一个账号在 17:37 开的 LEGEND trace
（「续跑：从之前的 trace 记账恢复现有卡 15 种」），只是被「プロデュースデータの破棄」框挡住才没跑歪。
修：trace 的 run.json 记开局时的账号；续跑找上一段时只认同账号的；没记账号的旧 trace 早于最近一次换账号就不认。
"""

import json
import os
from pathlib import Path

from hiro.runtime import segments
from hiro.state import idol_locks

import pytest


def _trace(root: Path, name: str, started: float, account: str | None = None, **meta) -> Path:
    d = root / name
    (d / "frames").mkdir(parents=True)
    run = {"started": started, **meta}
    if account is not None:
        run["account"] = account
    (d / "run.json").write_text(json.dumps(run), encoding="utf-8")
    os.utime(d, (started, started))
    return d


@pytest.fixture
def acct(monkeypatch):
    """当前账号 / 换到它的时间（信息库 meta）。"""
    box = {"account": None, "since": None}
    monkeypatch.setattr(idol_locks, "current_account_info", lambda home=None: (box["account"], box["since"]))
    return box


def test_trace_name_skips_other_account(tmp_path, acct):
    _trace(tmp_path, "hajime-20261203-173738", 1000.0, account="QWER5678")
    acct.update(account="ZXCV9012", since=2000.0)
    name = segments.trace_name("hajime", "resume", root=tmp_path)
    assert not name.startswith("hajime-20261203-173738"), name  # 新起一个，不接上一个账号的


def test_trace_name_keeps_same_account(tmp_path, acct):
    _trace(tmp_path, "hajime-20261203-233638", 3000.0, account="ZXCV9012")
    acct.update(account="ZXCV9012", since=2000.0)
    assert segments.trace_name("hajime", "resume", root=tmp_path) == "hajime-20261203-233638-r1"


def test_trace_name_legacy_trace_before_switch_skipped(tmp_path, acct):
    """N205 原样：上一个账号的 trace 是旧代码开的（run.json 没 account），早于换账号。"""
    _trace(tmp_path, "hajime-20261203-173738", 1000.0)
    acct.update(account="ZXCV9012", since=2000.0)
    assert not segments.trace_name("hajime", "resume", root=tmp_path).startswith("hajime-20261203-173738")


def test_trace_name_legacy_trace_after_switch_kept(tmp_path, acct):
    """没记账号、但比最近一次换账号晚开的 trace：就是这个账号的（升级前开的局），照常接。"""
    _trace(tmp_path, "hajime-20261203-233638", 3000.0)
    acct.update(account="ZXCV9012", since=2000.0)
    assert segments.trace_name("hajime", "resume", root=tmp_path) == "hajime-20261203-233638-r1"


def test_trace_name_unknown_account_unchanged(tmp_path, acct):
    """还没识别过账号（没跑过读首页数值）：和原来一样接最近一段。"""
    _trace(tmp_path, "hajime-20261203-173738", 1000.0, account="QWER5678")
    assert segments.trace_name("hajime", "resume", root=tmp_path) == "hajime-20261203-173738-r1"


def test_trace_name_prefers_same_account_over_newer_other(tmp_path, acct):
    _trace(tmp_path, "nia-20261203-100000", 1000.0, account="ZXCV9012")
    _trace(tmp_path, "nia-20261203-200000", 2500.0, account="QWER5678")
    acct.update(account="ZXCV9012", since=500.0)
    assert segments.trace_name("nia", "resume", root=tmp_path) == "nia-20261203-100000-r1"


def test_last_run_identity_skips_other_account(tmp_path, acct):
    from hiro import run_hif

    _trace(tmp_path, "20261203-100000", 1000.0, account="ZXCV9012", mode="main", idol="i_card-skin-a")
    _trace(tmp_path, "20261203-200000", 2500.0, account="QWER5678", mode="main", idol="i_card-skin-b")
    acct.update(account="ZXCV9012", since=500.0)
    prev = run_hif.last_run_identity("main", root=tmp_path)
    assert prev is not None and prev["idol"] == "i_card-skin-a"


def test_trace_writer_records_account(tmp_path, monkeypatch):
    from hiro.contracts.trace import TraceWriter

    monkeypatch.setattr(idol_locks, "current_account_info", lambda home=None: ("ZXCV9012", 2000.0))
    tw = TraceWriter(root=tmp_path, name="hajime-20261204-000000", meta={"mode": "hajime"})
    run = json.loads((tw.dir / "run.json").read_text(encoding="utf-8"))
    assert run["account"] == "ZXCV9012"


def test_current_account_info_reads_switch_time(tmp_path):
    """换号时刻用 #370 的 account_switched_at（第一次识别账号不算换）。"""
    from hiro.cli.store import Store

    st = Store(tmp_path / "hiro.db")
    st.switch_account("QWER5678")
    assert idol_locks.current_account_info(tmp_path) == ("QWER5678", None)
    st.switch_account("ZXCV9012")
    since = st.account_switched_at()
    assert since is not None
    st.db.close()
    assert idol_locks.current_account_info(tmp_path) == ("ZXCV9012", since)
