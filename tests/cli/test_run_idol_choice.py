"""N97：开初 / N.I.A 没给偶像卡时，报错带上候选卡（这个模式最近用过的在前，再补库存里的 SSR），
助手拿去调 choose_idol 出能点的选择卡，不再回文字列表让玩家打字。"""

import json

from hiro.cli.jobs import jobs_dir
from hiro.cli.store import open_store


def _idols(*rows):
    open_store().save_snapshot(
        "idols", [{"id": i, "name": f"【{i}】", "idol": i.split("-")[-3], "rarity": r} for i, r in rows], "test"
    )


def _job(home, jid, kind, idol=None):
    d = jobs_dir(home) / jid
    d.mkdir(parents=True)
    params = {"idol": idol} if idol else {"command": "resume"}
    (d / "job.json").write_text(
        json.dumps({"id": jid, "kind": kind, "params": params, "state": "done"}), encoding="utf-8"
    )


def test_no_idol_error_lists_recent_then_ssr(run_cli, hiro_home):
    _idols(
        ("i_card-skin-hski-3-001", "SSR"),
        ("i_card-skin-ttmr-3-002", "SSR"),
        ("i_card-skin-shro-3-007", "SSR"),
        ("i_card-skin-kllj-1-001", "R"),
        ("i_card-skin-fktn-2-003", "SR"),
    )
    _job(hiro_home, "20261210-100000-aaaa", "hajime", "i_card-skin-fktn-2-003")
    _job(hiro_home, "20261212-100000-bbbb", "hajime", "i_card-skin-shro-3-007")
    _job(hiro_home, "20261212-110000-cccc", "hajime")  # 续打段没有 --idol
    _job(hiro_home, "20261213-100000-dddd", "nia", "i_card-skin-ttmr-3-002")  # 别的模式不算
    _job(hiro_home, "20261214-100000-eeee", "hajime", "i_card-skin-shro-3-007")  # 重复的只留一次

    code, env = run_cli("run", "start", "hajime")
    assert code != 0
    err = env["error"]
    assert err["code"] == "bad_args"
    assert err["data"]["candidates"] == [
        "i_card-skin-shro-3-007",  # 最近用过的，新的在前
        "i_card-skin-fktn-2-003",
        "i_card-skin-hski-3-001",  # 再补库存里的 SSR
        "i_card-skin-ttmr-3-002",
    ]


def test_no_idol_error_without_any_data(run_cli):
    code, env = run_cli("run", "start", "nia")
    assert code != 0
    assert env["error"]["code"] == "bad_args"
    assert env["error"]["data"]["candidates"] == []


def test_recent_idol_no_longer_in_inventory_is_skipped(run_cli, hiro_home):
    _idols(("i_card-skin-hski-3-001", "SSR"))
    _job(hiro_home, "20261212-100000-bbbb", "hajime", "i_card-skin-gone-3-001")
    _code, env = run_cli("run", "start", "hajime")
    assert env["error"]["data"]["candidates"] == ["i_card-skin-hski-3-001"]


def test_recent_skin_id_maps_to_inventory_id(run_cli, hiro_home):
    """开局时 --idol 可能带 skin（i_card-skin-…），库存里是卡号：候选给库存里的编号。"""
    _idols(("i_card-hski-3-001", "SSR"), ("i_card-shro-3-007", "SR"))
    _job(hiro_home, "20261212-100000-bbbb", "hajime", "i_card-skin-shro-3-007")
    _code, env = run_cli("run", "start", "hajime")
    assert env["error"]["data"]["candidates"] == ["i_card-shro-3-007", "i_card-hski-3-001"]
