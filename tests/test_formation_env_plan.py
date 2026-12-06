"""开局编成方案分侧覆盖与 hajime / nia 命令行编成号核对（不依赖主数据，CI 无主数据环境也能运行）。"""

import json
from types import SimpleNamespace as NS

from hiro import formation_env

import pytest


def _plan() -> dict:
    return {
        "version": 2,
        "created": "2026-11-30 10:00:00",
        "idol": {"idol_card_id": "i_card-shro-3-007", "name": "広"},
        "main_attr": "Da",
        "support": {"set": 20, "own": [{"support_card_id": "s_card-3-0001"}]},
        "memory": {"set": 20, "cards": ["p_card-02-men-2_004", "p_card-02-act-1_037"]},
    }


def _reset_env(monkeypatch, *, support_set=None, memory_set=None, memory_cards=()):
    for k, v in (
        ("SUPPORT_SET", support_set),
        ("MEMORY_SET", memory_set),
        ("MEMORY_CARDS", memory_cards),
        ("ACTIVE_PLAN", None),
        ("PLAN_MAIN_ATTR", None),
    ):
        monkeypatch.setattr(formation_env, k, v)


def test_apply_formation_plan_single_side_and_both_override(monkeypatch, tmp_path):
    plan = _plan()
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan), encoding="utf-8")
    monkeypatch.delenv("HIRO_FORMATION_PLAN", raising=False)

    # 1) 只指定支援卡编成号：只剥离 support，回忆侧照常从方案填充 MEMORY_SET 与 MEMORY_CARDS
    _reset_env(monkeypatch, support_set=4)
    part = formation_env.apply_formation_plan("i_card-skin-shro-3-007", str(path))
    assert part is not None and "support" not in part and "memory" in part
    assert formation_env.SUPPORT_SET == 4 and formation_env.MEMORY_SET == 20
    assert tuple(plan["memory"]["cards"]) == formation_env.MEMORY_CARDS

    # 2) 只指定回忆编成号：只剥离 memory，不填充 MEMORY_CARDS，保留支援卡侧
    _reset_env(monkeypatch, memory_set=5)
    part2 = formation_env.apply_formation_plan("i_card-skin-shro-3-007", str(path))
    assert part2 is not None and "memory" not in part2 and "support" in part2
    assert formation_env.SUPPORT_SET == 20 and formation_env.MEMORY_SET == 5 and formation_env.MEMORY_CARDS == ()

    # 3) 两侧均指定与方案不同的编成号：整份方案不用
    _reset_env(monkeypatch, support_set=4, memory_set=5)
    assert formation_env.apply_formation_plan("i_card-skin-shro-3-007", str(path)) is None
    assert formation_env.ACTIVE_PLAN is None and formation_env.MEMORY_CARDS == ()


def test_hajime_and_nia_cli_sets_checked_against_plan(monkeypatch, tmp_path):
    """hajime / nia 通过 --support-set / --memory-set 传编成号（不设环境变量）时，apply_formation_plan 分侧核对并隔离 trace 目录。"""
    from hiro.brain import guides
    from hiro.runtime import hajime, nia_sample

    plan = _plan()
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("hiro.contracts.trace.TRACES", tmp_path / "traces")
    monkeypatch.setenv("HIRO_FORMATION_PLAN", str(path))
    monkeypatch.setattr(guides, "refresh_if_stale", lambda: None)
    monkeypatch.setattr("hiro.devices.open_device", lambda: (_ for _ in ()).throw(RuntimeError("stop-after-plan")))

    # 1) hajime 只给 --support-set 4（!= 20）：剥离 support，回忆侧照常从方案填充 20 和 MEMORY_CARDS
    _reset_env(monkeypatch)
    with pytest.raises(RuntimeError, match="stop-after-plan"):
        hajime.run(
            NS(
                idol="i_card-skin-shro-3-007",
                command="new",
                support_set=4,
                memory_set=None,
                difficulty="regular",
                main_attr=None,
                final_rank=None,
                no_llm=True,
                llm=None,
                trace=None,
                out=str(tmp_path / "out1"),
            )
        )
    assert formation_env.ACTIVE_PLAN is not None and "support" not in formation_env.ACTIVE_PLAN
    assert formation_env.MEMORY_SET == 20 and tuple(plan["memory"]["cards"]) == formation_env.MEMORY_CARDS

    # 2) nia 两侧都给（4 / 5 != 20 / 20）：ACTIVE_PLAN 为 None，MEMORY_CARDS 不被方案污染
    _reset_env(monkeypatch)
    with pytest.raises(RuntimeError, match="stop-after-plan"):
        nia_sample.run(
            NS(
                idol="i_card-skin-shro-3-007",
                command="new",
                support_set=4,
                memory_set=5,
                difficulty="pro",
                main_attr="Da",
                no_llm=True,
                llm=None,
                trace=None,
                out=str(tmp_path / "out2"),
            )
        )
    assert formation_env.ACTIVE_PLAN is None and formation_env.MEMORY_CARDS == ()
