"""12-09 Windows 爬塔（花海佑芽 4–11 层）：本机没有偶像之路层绑定（~/.cache/hiro/bench/tower_bindings.json，采集来的、不进仓库），
实机编成只有回合数 / 倍率 / 体力 / 偶像、没有考试设置，complete_loadout 补不上 battle config，exam_env 取 exam["produce_exam_battle_config_id"]
KeyError，每场 TowerGnrpa 开局失败、整场退回 uinet；只在日志里各有一行，任务结果（停机原因）里看不到，用户以为搜索在打。
现在：exam_env 报清楚的 ExamUnsupported（偶像之路说明是缺层绑定 / 绑定里没有这一层）；搜索开局失败记成降级，任务结果里写明
（hiro.outcome，见 tests/test_tower_idol_card_n196.py::test_start_failure_is_announced）。"""

import pytest

pytestmark = [pytest.mark.synthetic, pytest.mark.sim_master]  # 要模拟器主数据（CI 不拉主数据：跳过）

LIVE = {"produce_id": "tower", "tower_id": "tower_001-hume", "layer": 6, "turns": 12, "max_stamina": 30,
        "score_bonus_permils": [3000, 3000, 3000], "idol_card_id": "i_card-hume-3-000",
        "produce_cards": ["p_card-01-act-1_001"]}  # fmt: skip


@pytest.fixture
def no_bindings(monkeypatch, tmp_path):
    from hiro.bench_bridge import tower as tw

    monkeypatch.setenv("HIRO_TOWER_BINDINGS", str(tmp_path / "missing.json"))
    tw._bindings.cache_clear()
    yield tmp_path / "missing.json"
    tw._bindings.cache_clear()


def test_missing_battle_config_explains_bindings(no_bindings):
    from hiro.search import exam_env
    from hiro.search.tower import complete_loadout

    with pytest.raises(exam_env.ExamUnsupported) as e:
        exam_env.exam_env(complete_loadout(dict(LIVE)), 1, guid_prefix="t")
    # #540（N243）合入后 complete_loadout 先报 TowerExamUnknown（ExamUnsupported 子类，降级路径照样接住），不再走到 exam_env
    msg = str(e.value)
    assert "层绑定" in msg and "第 6 层" in msg, msg


def test_bindings_without_this_layer(monkeypatch, tmp_path):
    import json

    from hiro.bench_bridge import tower as tw
    from hiro.search import exam_env
    from hiro.search.tower import complete_loadout

    p = tmp_path / "b.json"
    row = {"tower_id": "tower_001-hume", "layer": 21, "mechanic": "stance", "battle_config": "x", "gimmick": None,
           "npc_group": None}  # fmt: skip
    p.write_text(json.dumps({"exams": [row]}), encoding="utf-8")
    monkeypatch.setenv("HIRO_TOWER_BINDINGS", str(p))
    tw._bindings.cache_clear()
    try:
        with pytest.raises(exam_env.ExamUnsupported, match=r"tower_001-hume 第 6 层.*层绑定"):
            exam_env.exam_env(complete_loadout(dict(LIVE)), 1, guid_prefix="t")
    finally:
        tw._bindings.cache_clear()


def test_non_tower_missing_exam_is_explained():
    from hiro.search import exam_env

    lo = {k: v for k, v in LIVE.items() if k not in ("tower_id", "layer")} | {"produce_id": "produce-001"}
    with pytest.raises(exam_env.ExamUnsupported, match="考试设置"):
        exam_env.exam_env(lo, 1, guid_prefix="t")
