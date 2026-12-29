"""hiro.state.nia_tiers：同一次尝试幂等、异常数据保护。"""

from __future__ import annotations

import json

from hiro.state import idol_locks, nia_tiers

import pytest


@pytest.fixture(autouse=True)
def _account(monkeypatch):
    monkeypatch.setattr(idol_locks, "current_account", lambda home=None: "ZXCV9012")


def _rows(tmp_path):
    data = json.loads(nia_tiers.path(tmp_path).read_text(encoding="utf-8"))
    return data["ZXCV9012|produce-004|mid1"]


def test_same_attempt_recorded_once(tmp_path):
    """续跑 / 新进程在同一失败页再调一次：同档位、结果、分数、名次且 10 分钟内，只记一次。"""
    assert nia_tiers.record("produce-004", "mid1", 3, False, score=1000, rank=2, home=tmp_path, now=1000.0)
    assert not nia_tiers.record("produce-004", "mid1", 3, False, score=1000, rank=2, home=tmp_path, now=1100.0)
    assert len(_rows(tmp_path)) == 1


def test_real_retry_with_other_score_recorded_twice(tmp_path):
    assert nia_tiers.record("produce-004", "mid1", 3, False, score=1000, rank=2, home=tmp_path, now=1000.0)
    assert nia_tiers.record("produce-004", "mid1", 3, False, score=1500, rank=2, home=tmp_path, now=1100.0)
    assert len(_rows(tmp_path)) == 2
    assert nia_tiers.failing("produce-004", "mid1", home=tmp_path, now=1200.0) == {3}


def test_same_values_after_window_recorded_again(tmp_path):
    assert nia_tiers.record("produce-004", "mid1", 3, False, score=1000, rank=2, home=tmp_path, now=1000.0)
    assert nia_tiers.record("produce-004", "mid1", 3, False, score=1000, rank=2, home=tmp_path, now=1000.0 + 601)
    assert len(_rows(tmp_path)) == 2


def test_no_score_no_rank_not_deduped(tmp_path):
    """分数名次都没读到时没法判断是不是同一次，不去重（宁可多记，不吞真的再挑戦）。"""
    assert nia_tiers.record("produce-004", "mid1", 3, False, home=tmp_path, now=1000.0)
    assert nia_tiers.record("produce-004", "mid1", 3, False, home=tmp_path, now=1010.0)
    assert len(_rows(tmp_path)) == 2


def test_corrupt_data_is_tolerated(tmp_path):
    k = "ZXCV9012|produce-004|mid1"
    nia_tiers.path(tmp_path).write_text(
        json.dumps({k: [{"n": "x", "ok": False, "t": 1000.0}, {"n": 3, "ok": False, "t": "bad"}, "oops", None,
                        {"n": 3, "ok": False, "t": 1000.0}]}),
        encoding="utf-8",
    )  # fmt: skip
    assert nia_tiers.failing("produce-004", "mid1", home=tmp_path, now=1100.0) == set()  # 不抛
    assert nia_tiers.record("produce-004", "mid1", 2, False, home=tmp_path, now=1100.0)  # 不抛，坏行丢掉
    assert all(isinstance(r, dict) for r in _rows(tmp_path))
    nia_tiers.path(tmp_path).write_text(json.dumps({k: "not a list"}), encoding="utf-8")
    assert nia_tiers.failing("produce-004", "mid1", home=tmp_path, now=1100.0) == set()
    assert nia_tiers.record("produce-004", "mid1", 2, False, home=tmp_path, now=1100.0)
    assert len(_rows(tmp_path)) == 1


def test_score_filled_in_later_updates_same_attempt(tmp_path):
    """同一结果页先读到 rank=2、score=None，稍后读到分数：同一次尝试，补全分数，不记成两条失败。"""
    assert nia_tiers.record("produce-004", "mid1", 3, False, score=None, rank=2, home=tmp_path, now=1000.0)
    nia_tiers.record("produce-004", "mid1", 3, False, score=12345, rank=2, home=tmp_path, now=1010.0)
    rows = _rows(tmp_path)
    assert len(rows) == 1 and rows[0]["s"] == 12345 and rows[0]["r"] == 2
    assert nia_tiers.failing("produce-004", "mid1", home=tmp_path, now=1020.0) == set()


def test_score_missing_after_scored_is_same_attempt(tmp_path):
    """反过来（先有分数、后读不出）也是同一次，保留已有分数。"""
    assert nia_tiers.record("produce-004", "mid1", 3, False, score=12345, rank=2, home=tmp_path, now=1000.0)
    assert not nia_tiers.record("produce-004", "mid1", 3, False, score=None, rank=2, home=tmp_path, now=1010.0)
    rows = _rows(tmp_path)
    assert len(rows) == 1 and rows[0]["s"] == 12345


def test_same_score_twice_recorded_once(tmp_path):
    assert nia_tiers.record("produce-004", "mid1", 3, False, score=12345, rank=2, home=tmp_path, now=1000.0)
    assert not nia_tiers.record("produce-004", "mid1", 3, False, score=12345, rank=2, home=tmp_path, now=1010.0)
    assert len(_rows(tmp_path)) == 1


def test_different_scores_are_two_attempts(tmp_path):
    assert nia_tiers.record("produce-004", "mid1", 3, False, score=12345, rank=2, home=tmp_path, now=1000.0)
    assert nia_tiers.record("produce-004", "mid1", 3, False, score=13000, rank=2, home=tmp_path, now=1010.0)
    assert len(_rows(tmp_path)) == 2


def test_none_score_does_not_merge_after_window(tmp_path):
    assert nia_tiers.record("produce-004", "mid1", 3, False, score=None, rank=2, home=tmp_path, now=1000.0)
    assert nia_tiers.record("produce-004", "mid1", 3, False, score=12345, rank=2, home=tmp_path, now=1000.0 + 601)
    assert len(_rows(tmp_path)) == 2


def test_attempt_same_fills_score_and_dedups(tmp_path):
    """同一次考试（attempt 相同）：先名次后分数 → 一条并补分；同一结果页重复读（含新进程）只一条。"""
    assert nia_tiers.record("produce-004", "mid1", 3, False, rank=2, attempt=4, home=tmp_path, now=1000.0) is True
    assert nia_tiers.record("produce-004", "mid1", 3, False, score=12345, rank=2, attempt=4, home=tmp_path, now=1010.0)
    assert (
        nia_tiers.record("produce-004", "mid1", 3, False, score=12345, rank=2, attempt=4, home=tmp_path, now=1020.0)
        is False
    )
    rows = _rows(tmp_path)
    assert len(rows) == 1 and rows[0]["s"] == 12345 and rows[0]["a"] == 4


def test_attempt_differs_always_appends(tmp_path):
    """真实再挑戦（attempt 不同）：同档位同 ok 同名次、一方分数没读到也记两条；分数名次完全相同也记两条。"""
    nia_tiers.record("produce-004", "mid1", 3, False, score=12345, rank=2, attempt=4, home=tmp_path, now=1000.0)
    assert nia_tiers.record("produce-004", "mid1", 3, False, rank=2, attempt=5, home=tmp_path, now=1100.0) is True
    assert nia_tiers.record("produce-004", "mid1", 3, False, score=12345, rank=2, attempt=6, home=tmp_path, now=1200.0)
    assert len(_rows(tmp_path)) == 3


def test_attempt_none_falls_back_to_old_rule(tmp_path):
    """拿不到 attempt：退回按（档位、ok、名次、10 分钟、一方分数缺失）合并。"""
    nia_tiers.record("produce-004", "mid1", 3, False, rank=2, home=tmp_path, now=1000.0)
    nia_tiers.record("produce-004", "mid1", 3, False, score=12345, rank=2, home=tmp_path, now=1010.0)
    assert len(_rows(tmp_path)) == 1
