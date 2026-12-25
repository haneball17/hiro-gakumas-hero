"""N196（12-03 Windows 第 21 张 葛城リーリヤ【Howling over the World】偶像之路）：编成页读到的卡名和主数据不是一字不差，
idol_card_id 查不到，loadout 里没这个键，TowerGnrpa 开局 KeyError: 'idol_card_id'，整场退回 uinet，只在日志里有一行。
现在：卡名按规整后比、再按相似度找同一偶像的卡；还查不到就看牌组里有没有这张偶像卡的专属技能卡（ProduceCard.originIdolCardId）；
都不行 loadout 不写、exam_env 报清楚的 ExamUnsupported；搜索开局失败另外打一行显眼的提示，任务结束时再列一遍。"""

from hiro.runtime import tower_play

import pytest

pytestmark = pytest.mark.synthetic

CARDS = [("i_card-kllj-3-012", "Howling over the World"), ("i_card-kllj-3-015", "Atmosphere"),
         ("i_card-kllj-3-006", "Campus mode!!"), ("i_card-kllj-3-010", "桜フォトグラフ")]  # fmt: skip


@pytest.fixture
def master(monkeypatch):
    from hiro import master as m

    def rows(sql, *args):
        if "FROM IdolCard WHERE name = ?" in sql:
            return [(cid,) for cid, name in CARDS if name == args[0] and args[1] == "kllj"]
        if "FROM IdolCard WHERE characterId = ?" in sql:
            return [(cid, name) for cid, name in CARDS] if args[0] == "kllj" else []
        if "originIdolCardId" in sql:
            return [("i_card-kllj-3-012",)] if args[0] == "p_card-02-ido-3_132" else []
        return []

    monkeypatch.setattr(m, "rows", rows)


@pytest.mark.parametrize(
    "read", ["Howling over the World", "Howlingover theWorld", "HowIing over the WorId", " howling over the world "]
)
def test_title_variants_resolve(master, read):
    assert tower_play.idol_card_id(read, "kllj") == "i_card-kllj-3-012"


def test_unrelated_or_ambiguous_title_stays_none(master):
    assert tower_play.idol_card_id("全然違う", "kllj") is None
    assert tower_play.idol_card_id(None, "kllj") is None


def test_falls_back_to_signature_card_in_deck(master):
    deck = ["p_card-02-men-2_004+1", "p_card-02-ido-3_132+1"]
    assert tower_play.idol_card_from_deck(deck, "kllj") == "i_card-kllj-3-012"
    assert tower_play.idol_card_from_deck(["p_card-02-men-2_004"], "kllj") is None


def test_exam_env_explains_missing_idol_card():
    from hiro.search import exam_env

    with pytest.raises(exam_env.ExamUnsupported, match="偶像卡"):
        exam_env.require_idol_card({"produce_id": "tower", "layer": 21})


def test_start_failure_is_announced(capsys, monkeypatch, tmp_path):
    """搜索开局失败：显眼提示一次，并记进任务结果的降级汇总（12-09：原来只在任务日志末尾列一遍，任务结果里没有）。"""
    from hiro import outcome
    from hiro.bench_bridge import advisor

    monkeypatch.setenv(outcome.ENV, str(tmp_path / "outcome.jsonl"))
    outcome._reset_for_tests()
    advisor.announce_start_failure("偶像之路 第 21 层", "TowerGnrpa", "ExamUnsupported: 编成里没有偶像卡")
    out = capsys.readouterr().out
    assert "⚠" in out and "TowerGnrpa" in out and "第 21 层" in out and "uinet" in out
    o = outcome.read(tmp_path / "outcome.jsonl")
    assert "编成里没有偶像卡" in o.degraded_text() and "第 21 层" in o.degraded_text()


def test_resolve_prefers_exact_title_then_reconciles_with_deck(master):
    exact, how = tower_play.resolve_idol_card("Howling over the World", "kllj", None)
    assert exact == "i_card-kllj-3-012" and how == "卡名"
    fuzzy, how = tower_play.resolve_idol_card("HowIing over the WorId", "kllj", ["p_card-02-ido-3_132"])
    assert fuzzy == "i_card-kllj-3-012" and "对得上" in how
    # 卡名相似指向别的卡、专属卡指向 3-012：信专属卡
    card, how = tower_play.resolve_idol_card("Atmospher", "kllj", ["p_card-02-ido-3_132"])
    assert card == "i_card-kllj-3-012" and "按专属卡" in how
    assert tower_play.resolve_idol_card("全然違う", "kllj", None) == (None, "认不出")


def test_conflicting_deck_origins_are_ignored(monkeypatch):
    from hiro import master as m

    origin = {"a": "i_card-kllj-3-012", "b": "i_card-kllj-3-015"}
    monkeypatch.setattr(
        m, "rows", lambda sql, *args: [(origin[args[0]],)] if "originIdolCardId" in sql and args[0] in origin else []
    )
    assert tower_play.idol_card_from_deck(["a", "b"], "kllj") is None


def test_announce_survives_broken_stdout(monkeypatch):
    import builtins

    from hiro.bench_bridge import advisor

    def boom(*a, **k):
        raise OSError("pipe closed")

    monkeypatch.setattr(builtins, "print", boom)
    advisor.announce_start_failure("偶像之路", "TowerGnrpa", "x")  # 不抛
