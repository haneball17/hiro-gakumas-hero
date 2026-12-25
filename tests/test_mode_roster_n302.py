"""N302（12-09 Windows 第 63 张）：偶像不在这个模式的可选名单里（N.I.A 没有氷渡香名江）时，开局前就停，不写编成、不在偶像一览里翻 10 分钟。
名单来自主数据 ProduceCharacter（每个培育模式一组可选角色）。"""

from types import SimpleNamespace

from hiro.runtime import prepare_start

import pytest

ROWS = [{"produceId": f"produce-00{i}", "characterId": c} for i in (1, 2, 3, 6) for c in ("amao", "hkne", "shro")]
ROWS += [{"produceId": f"produce-00{i}", "characterId": c} for i in (4, 5, 7, 8) for c in ("amao", "shro")]


@pytest.fixture(autouse=True)
def _catalog(monkeypatch):
    cat = SimpleNamespace(rows_merged=lambda table: ROWS if table == "ProduceCharacter" else [])
    monkeypatch.setattr("hiro.state.context.catalog", lambda: cat)
    monkeypatch.setattr("hiro.cli.catalog.idol_name", lambda idol: "氷渡香名江" if "hkne" in idol else idol)


def _inner(idol, difficulty=None):
    return ["python", "-m", "x", "new", "--idol", idol, *(["--difficulty", difficulty] if difficulty else [])]


def test_idol_not_in_nia_roster_stops_before_writing():
    why = prepare_start.roster_reason("nia", _inner("i_card-hkne-2-000", "pro"))
    assert why and "氷渡香名江" in why and "N.I.A" in why


def test_idol_in_roster_passes():
    assert prepare_start.roster_reason("nia", _inner("i_card-shro-3-018", "pro")) is None
    assert prepare_start.roster_reason("hajime", _inner("i_card-hkne-2-000", "regular")) is None
    assert prepare_start.roster_reason("hajime", _inner("i_card-skin-hkne-2-000", "legend")) is None  # skin id 也认


def test_hif_and_unknown_difficulty():
    assert prepare_start.roster_reason("hif", _inner("i_card-hkne-2-000")) is not None
    assert prepare_start.roster_reason("nia", _inner("i_card-hkne-2-000")) is not None  # 不知道难度：N.I.A 各档都没有
    assert prepare_start.roster_reason("hajime", _inner("i_card-hkne-2-000")) is None


def test_no_master_data_does_not_block(monkeypatch):
    def boom():
        raise RuntimeError("主数据没下载")

    monkeypatch.setattr("hiro.state.context.catalog", boom)
    assert prepare_start.roster_reason("nia", _inner("i_card-hkne-2-000", "pro")) is None


def test_main_exits_early_without_reading_the_plan(monkeypatch, tmp_path):
    monkeypatch.setenv("HIRO_HOME", str(tmp_path))
    monkeypatch.setattr(prepare_start, "plan_path", lambda: (_ for _ in ()).throw(AssertionError("不该读方案")))
    rc = prepare_start.main(["--mode", "nia", "--", *_inner("i_card-hkne-2-000", "pro")])
    assert rc == 7


def test_character_unknown_to_master_does_not_block():
    """主数据里哪个模式都没有的角色（新偶像、主数据还没跟上游戏更新）：不拦（#531 review）。"""
    assert prepare_start.roster_reason("nia", _inner("i_card-newi-3-000", "pro")) is None


def test_stop_message_mentions_updating_game_data():
    why = prepare_start.roster_reason("nia", _inner("i_card-hkne-2-000", "pro"))
    assert why and "更新游戏数据" in why
