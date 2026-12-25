"""游戏数据按表更新（P2）：表文本格式与哈希、打包、组装、拒绝条件、日程按表校验、主数据目录、版本要求、hiro data 命令。

全部用临时目录里的小 catalog.sqlite 和 file:// 地址，不联网、不读仓库里的主数据。
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shlex
import sqlite3
import subprocess
import zlib
from pathlib import Path

import hiro.sim  # noqa: F401  引擎路径
from hiro import version
from hiro.state import master_dir, master_update

import pytest
from gakumas_exam.errors import Unsupported
from gakumas_exam.tables import check_master_tables, decode_line, encode_row, table_hashes

pytestmark = [pytest.mark.synthetic, pytest.mark.play_free]

ROOT = Path(__file__).resolve().parents[1]
C1, C2 = "1" * 40, "2" * 40


def _load_pack():
    spec = importlib.util.spec_from_file_location("pack_master", ROOT / "tools" / "assets" / "pack_master.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


pack_master = _load_pack()

SCHEMA_SQL = master_update._SCHEMA_SQL


def _card(cid: str, up: int, name: str) -> dict:
    return {"id": cid, "upgradeCount": up, "name": name, "rarity": "ProduceCardRarity_R", "planType": "ProducePlanType_Common",
            "category": "ProduceCardCategory_ActiveSkill", "libraryHidden": False, "playEffects": []}  # fmt: skip


def make_catalog(path: Path, commit: str, tables: dict[str, list[dict]], *, hashes: bool = False) -> Path:
    """和 build-master.py 同结构的小库。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.executescript(SCHEMA_SQL)
    for t, rows in tables.items():
        for i, row in enumerate(rows):
            payload = json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode()
            db.execute(
                "INSERT INTO records VALUES(?,?,?,?,?)",
                (t, str(row.get("id", "")), row.get("upgradeCount", -1), i, zlib.compress(payload, 6)),
            )
            if t == "ProduceCard":
                db.execute("INSERT INTO cards VALUES(?,?,?,?,?,?,?,?)", (row["id"], row["upgradeCount"], row["name"], row["rarity"], row["planType"], row["category"], row["libraryHidden"], i))  # fmt: skip
    info = {"commit": commit, "tables": len(tables), "rows": sum(map(len, tables.values()))}
    db.execute("INSERT INTO metadata VALUES(?,?)", ("snapshot", json.dumps(info)))
    if hashes:
        from gakumas_exam.tables import compute_all, write_hashes

        write_hashes(db, compute_all(db))
    db.commit()
    db.close()
    return path


def base_tables() -> dict[str, list[dict]]:
    return {
        "ProduceCard": [_card("p_card-1", 0, "アピールの基本"), _card("p_card-1", 1, "アピールの基本+")],
        "Produce": [{"id": "produce-007", "steps": 20}],
        "IdolCard": [{"id": "i_card-a", "name": "学園生活"}],
        "Weird": [{"id": "x", "text": "改行\n入り「」 ", "n": [1, {"a": None}]}],
    }


def new_tables() -> dict[str, list[dict]]:
    t = base_tables()
    t["IdolCard"] = t["IdolCard"] + [{"id": "i_card-b", "name": "メタモルフォーゼ"}]
    t["ProduceCard"] = t["ProduceCard"] + [_card("p_card-2", 0, "新しいカード")]
    del t["Weird"]
    t["NewTable"] = [{"id": "n1"}]
    return t


def publish(www: Path, master_root: Path, commit: str, *, latest: bool = True) -> dict:
    out = www / f"master-{commit[:12]}"
    meta = pack_master.pack(commit, out, master_root=master_root)
    if latest:
        pack_master.write_latest(commit, www / "master-latest" / "master-latest.json", (out / "manifest.json").as_uri())
    return meta


def _records(path: Path) -> list:
    db = sqlite3.connect(path)
    try:
        rows = [
            (t, r, v, o, zlib.decompress(p))
            for t, r, v, o, p in db.execute("SELECT * FROM records ORDER BY table_name, ordinal")
        ]
        cards = db.execute("SELECT * FROM cards ORDER BY card_id, upgrade_count").fetchall()
        snap = db.execute("SELECT value FROM metadata WHERE key='snapshot'").fetchone()[0]
    finally:
        db.close()
    return [rows, cards, json.loads(snap)]


@pytest.fixture
def env(tmp_path, monkeypatch):
    """发布端（两版的包放在 www）+ 一个可写的主数据目录（GAKUMAS_MASTER_DIR，使用者自己设的那种）。"""
    src = tmp_path / "build"
    make_catalog(src / C1 / "catalog.sqlite", C1, base_tables())
    make_catalog(src / C2 / "catalog.sqlite", C2, new_tables())
    www = tmp_path / "www"
    home = tmp_path / "home"
    data = tmp_path / "data"
    monkeypatch.setenv("HIRO_HOME", str(home))
    monkeypatch.setenv("GAKUMAS_MASTER_DIR", str(data))
    monkeypatch.delenv("HIRO_MASTER_DIR_AUTO", raising=False)
    monkeypatch.delenv("HIRO_MASTER_DB", raising=False)
    monkeypatch.delenv("HIRO_APP_VERSION", raising=False)
    monkeypatch.setenv("HIRO_MASTER_URL", www.as_uri())
    monkeypatch.setenv("HIRO_MASTER_UPSTREAM", "")  # 测试不联网查上游（上游的用例自己打桩）
    monkeypatch.setattr(master_update, "program_tables", dict)
    monkeypatch.setattr(master_update, "_after_update", lambda say: {})
    return {"src": src, "www": www, "home": home, "data": data, "tmp": tmp_path}


# ------------------------------------------------------------------ 表格式


def test_row_roundtrip_keeps_payload_bytes():
    payload = json.dumps({"a": "改行\n「」 ", "b": [1, 2.5, None]}, ensure_ascii=False, separators=(",", ":")).encode()
    line = encode_row('id-"1"', -1, 7, payload)
    assert line.endswith(b"]\n") and b"\n" not in line[:-1]
    assert decode_line(line) == ('id-"1"', -1, 7, payload)
    with pytest.raises(ValueError):
        decode_line(b'{"x":1}\n')


def test_pack_is_deterministic_and_keeps_fetch_master_fields(tmp_path):
    src = tmp_path / "build"
    make_catalog(src / C1 / "catalog.sqlite", C1, base_tables())
    a = pack_master.pack(C1, tmp_path / "a", master_root=src)
    b = pack_master.pack(C1, tmp_path / "b", master_root=src)
    files = sorted(p.name for p in (tmp_path / "a").iterdir())
    assert files == sorted(p.name for p in (tmp_path / "b").iterdir())
    for name in files:
        assert (tmp_path / "a" / name).read_bytes() == (tmp_path / "b" / name).read_bytes(), name
    assert a == b
    assert set(a["tables"]) == {"ProduceCard", "Produce", "IdolCard", "Weird"}
    t = a["tables"]["Produce"]
    assert t["asset"] == f"t.Produce.{t['sha256'][:16]}.jsonl.gz" and t["rows"] == 1
    # fetch_master.py 读的 #209 字段还在；整库就是 full
    assert a["file"] == f"master-{C1[:12]}.sqlite.gz" and a["full"] == {
        "asset": a["file"],
        "sha256": a["sha256"],
        "bytes": a["bytes"],
    }
    assert a["requires"] == {"hiro": version.MASTER_REQUIRES_HIRO} and a["schema"] == master_update.SCHEMA


def test_pack_existing_manifest_supplements_without_regzip(tmp_path):
    src = tmp_path / "build"
    make_catalog(src / C1 / "catalog.sqlite", C1, base_tables())
    old = pack_master.pack(C1, tmp_path / "old", master_root=src)
    legacy = {
        k: old[k]
        for k in (
            "schema",
            "tag",
            "commit",
            "file",
            "sha256",
            "bytes",
            "sqlite_sha256",
            "sqlite_bytes",
            "manifest_sha256",
        )
    }
    meta = pack_master.pack(C1, tmp_path / "new", master_root=src, existing=legacy)
    assert not (tmp_path / "new" / old["file"]).exists()  # 整库不重打
    assert meta["full"]["sha256"] == old["sha256"] and meta["tables"] == old["tables"]
    with pytest.raises(ValueError):
        pack_master.pack(C1, tmp_path / "bad", master_root=src, existing={**legacy, "sqlite_sha256": "0" * 64})


# ------------------------------------------------------------------ 组装


def test_fresh_install_then_partial_update_matches_source(env, monkeypatch):
    publish(env["www"], env["src"], C1)
    events: list[dict] = []
    r = master_update.update(say=events.append)
    assert r["updated"] and r["to"] == C1 and r["from"] is None and r["mode"] == "tables" and r["changed_tables"] == 4
    assert _records(env["data"] / C1 / "catalog.sqlite") == _records(env["src"] / C1 / "catalog.sqlite")
    assert (env["data"] / C1 / "game.db").is_file()
    cur = json.loads((env["data"] / "current.json").read_text(encoding="utf-8"))
    assert cur["commit"] == C1 and cur["game_db"] == f"{C1}/game.db" and cur["previous"] is None
    assert any(e.get("stage") == "download" for e in events)

    meta2 = publish(env["www"], env["src"], C2)
    downloaded: list[str] = []
    real = master_update._download

    def counting(url, dst, timeout=120, max_bytes=None):
        downloaded.append(url.rsplit("/", 1)[1])
        real(url, dst, timeout, max_bytes)

    monkeypatch.setattr(master_update, "_download", counting)
    r = master_update.update()
    # 只下载变了的表：IdolCard、ProduceCard、NewTable（Weird 删掉；Produce 没变，从本机拷）
    assert sorted(downloaded) == sorted(meta2["tables"][t]["asset"] for t in ("IdolCard", "ProduceCard", "NewTable"))
    assert r["changed_tables"] == 3 and r["from"] == C1 and r["to"] == C2
    assert _records(env["data"] / C2 / "catalog.sqlite") == _records(env["src"] / C2 / "catalog.sqlite")
    db = sqlite3.connect(env["data"] / C2 / "catalog.sqlite")
    assert set(json.loads(db.execute("SELECT value FROM metadata WHERE key='table_sha256'").fetchone()[0])) == set(
        meta2["tables"]
    )
    db.close()
    cur = json.loads((env["data"] / "current.json").read_text(encoding="utf-8"))
    assert cur["commit"] == C2 and cur["previous"] == C1
    # 引擎从这个目录读得到新版本
    from gakumas_exam.catalog import Catalog

    c = Catalog()
    assert c.info["commit"] == C2 and c.one("IdolCard", "i_card-b")["name"] == "メタモルフォーゼ"
    assert master_update.status()["game_db_ready"] is True
    assert master_update.update()["updated"] is False


def test_full_mode_equals_tables_mode(env, tmp_path, monkeypatch):
    publish(env["www"], env["src"], C1)
    r = master_update.update(full=True)
    assert r["mode"] == "full" and r["download_bytes"] > 0
    full = _records(env["data"] / C1 / "catalog.sqlite")
    assert full == _records(env["src"] / C1 / "catalog.sqlite")
    other = tmp_path / "other"
    monkeypatch.setenv("GAKUMAS_MASTER_DIR", str(other))
    master_update.update()
    assert _records(other / C1 / "catalog.sqlite") == full


def test_full_mode_ignores_corrupt_local_catalog(env):
    """本机库坏了（读不出各表哈希）：按表更新失败，--full 不读本机库、整库下载照样能修好（#230 评审 ④）。"""
    publish(env["www"], env["src"], C1)
    master_update.update()
    publish(env["www"], env["src"], C2)
    (env["data"] / C1 / "catalog.sqlite").write_bytes(b"not a sqlite database" * 64)
    r = master_update.update(full=True)
    assert r["updated"] and r["to"] == C2 and r["mode"] == "full"
    assert _records(env["data"] / C2 / "catalog.sqlite") == _records(env["src"] / C2 / "catalog.sqlite")


def test_corrupt_local_catalog_check_and_update_fall_back_to_full(env):
    """本机库坏了：检查不报错、计划整库下载；界面的「更新」（不带 --full）也自动整库下载修好（#230 复审）。"""
    publish(env["www"], env["src"], C1)
    master_update.update()
    publish(env["www"], env["src"], C2)
    (env["data"] / C1 / "catalog.sqlite").write_bytes(b"not a sqlite database" * 64)
    res = master_update.check()
    assert res["update_available"] and res["can_update"]
    assert res["plan"]["mode"] == "full" and res["plan"]["local_broken"] is True
    r = master_update.update()
    assert r["updated"] and r["to"] == C2 and r["mode"] == "full"
    assert _records(env["data"] / C2 / "catalog.sqlite") == _records(env["src"] / C2 / "catalog.sqlite")


def test_bad_table_hash_fails_and_keeps_current(env):
    publish(env["www"], env["src"], C1)
    master_update.update()
    meta2 = publish(env["www"], env["src"], C2)
    asset = env["www"] / f"master-{C2[:12]}" / meta2["tables"]["IdolCard"]["asset"]
    import gzip

    asset.write_bytes(gzip.compress(b'["i_card-a",-1,0,{"id":"i_card-a","name":"x"}]\n'))
    before = (env["data"] / "current.json").read_bytes()
    with pytest.raises(master_update.UpdateError) as e:
        master_update.update()
    assert e.value.code == "download" and "哈希" in e.value.message
    assert (env["data"] / "current.json").read_bytes() == before
    assert not (env["data"] / C2).exists()  # 半成品删掉
    from gakumas_exam.catalog import Catalog

    assert Catalog().info["commit"] == C1


def test_assembled_mismatch_fails(env, monkeypatch):
    """下载的文件都对、组装出来却和清单对不上（例如本机旧库被改坏）：整次失败，不切换。"""
    publish(env["www"], env["src"], C1)
    master_update.update()
    publish(env["www"], env["src"], C2)
    real = master_update.table_digest
    monkeypatch.setattr(
        master_update, "table_digest", lambda db, t: ("0" * 64, 0, 0) if t == "Produce" else real(db, t)
    )
    with pytest.raises(master_update.UpdateError) as e:
        master_update.update()
    assert e.value.code == "verify"
    assert json.loads((env["data"] / "current.json").read_text(encoding="utf-8"))["commit"] == C1


def _break_record(cat: Path, table: str, payload: bytes) -> None:
    """把库里 table 的第一条记录的 payload 换掉（模拟本机库里某张表坏了；提交号、记着的表哈希都还读得出）。"""
    db = sqlite3.connect(cat)
    rid = db.execute("SELECT rowid FROM records WHERE table_name=? ORDER BY ordinal LIMIT 1", (table,)).fetchone()[0]
    db.execute("UPDATE records SET payload=? WHERE rowid=?", (payload, rid))
    db.commit()
    db.close()


@pytest.mark.parametrize(
    ("table", "payload"),
    [
        ("Produce", b"not zlib"),  # 逐表校验时解压不了
        ("ProduceCard", b"not zlib"),  # 重建 cards 时就解压不了
        ("Produce", zlib.compress(b'{"id":"produce-007","steps":99}')),  # 解得开、内容被改了：哈希对不上
    ],
    ids=["verify-zlib", "cards-zlib", "verify-hash"],
)
def test_corrupt_reused_table_retries_full(env, table, payload):
    """按表更新时从本机旧库拷过来的表（没变的）坏了：清掉这次的半成品，自动改下整库，一次就修好（#230 复审）。"""
    c3 = "3" * 40
    t3 = new_tables()
    t3["IdolCard"] = t3["IdolCard"] + [{"id": "i_card-c", "name": "c"}]  # 只变 IdolCard：Produce、ProduceCard 从本机拷
    make_catalog(env["src"] / c3 / "catalog.sqlite", c3, t3)
    for c in (C1, C2):
        publish(env["www"], env["src"], c)
        master_update.update()
    publish(env["www"], env["src"], c3)
    _break_record(env["data"] / C2 / "catalog.sqlite", table, payload)
    assert master_update.check()["plan"]["mode"] == "tables"  # 旧库读得出各表哈希，检查时看不出来
    events: list[dict] = []
    r = master_update.update(say=events.append)
    assert r["updated"] and r["to"] == c3 and r["mode"] == "full" and r["retried_full"] is True
    assert _records(env["data"] / c3 / "catalog.sqlite") == _records(env["src"] / c3 / "catalog.sqlite")
    assert any("改下整库" in str(e.get("text")) for e in events)
    left = {p.name for p in (env["data"] / c3).iterdir()}
    assert not left & {".download", "catalog.sqlite.building", "game.building"}
    assert json.loads((env["data"] / "current.json").read_text(encoding="utf-8"))["commit"] == c3


def test_old_catalog_without_records_table_retries_full(env):
    """旧库 metadata 完好、records 表没了：不报「no such table」，同样改下整库（#238 复审）。"""
    import sqlite3

    publish(env["www"], env["src"], C1)
    master_update.update()
    old = env["data"] / C1 / "catalog.sqlite"
    with sqlite3.connect(old) as db:
        db.execute("DROP TABLE records")
    publish(env["www"], env["src"], C2)
    r = master_update.update()
    assert r["updated"] and r["to"] == C2 and r["mode"] == "full" and r["retried_full"] is True
    assert _records(env["data"] / C2 / "catalog.sqlite") == _records(env["src"] / C2 / "catalog.sqlite")


def test_downloaded_table_failure_does_not_retry_full(env, monkeypatch):
    """坏的是下载下来的表（不是本机拷的）：照旧失败，不改下整库。"""
    publish(env["www"], env["src"], C1)
    master_update.update()
    publish(env["www"], env["src"], C2)
    real = master_update.table_digest
    monkeypatch.setattr(
        master_update, "table_digest", lambda db, t: ("0" * 64, 0, 0) if t == "IdolCard" else real(db, t)
    )
    called = []
    monkeypatch.setattr(master_update, "_assemble_full", lambda *a, **k: called.append(1))
    with pytest.raises(master_update.UpdateError) as e:
        master_update.update()
    assert e.value.code == "verify" and "IdolCard" in e.value.message and not called


def _pointer(env) -> dict:
    return json.loads((env["data"] / "current.json").read_text(encoding="utf-8"))


def test_repair_current_version_builds_aside_then_switches(env):
    """当前指针已经是最新版、本机库却坏了：在 <提交>.repair 组装、校验、生成 game.db，最后一次切指针；
    坏掉的旧目录切完才删。再坏一次就换回 <提交>/（#230 评审）。"""
    publish(env["www"], env["src"], C1)
    master_update.update()
    publish(env["www"], env["src"], C2)
    master_update.update()
    assert _pointer(env)["previous"] == C1
    for live, aside in ((C2, C2 + master_update.REPAIR_SUFFIX), (C2 + master_update.REPAIR_SUFFIX, C2)):
        (env["data"] / live / "catalog.sqlite").write_bytes(b"not a sqlite database" * 64)
        r = master_update.update()
        assert r["updated"] and r["repaired"] and r["to"] == C2 and r["mode"] == "full"
        cur = _pointer(env)
        assert (
            cur["commit"] == C2
            and cur["database"] == f"{aside}/catalog.sqlite"
            and cur["game_db"] == f"{aside}/game.db"
        )
        assert cur["previous"] == C1  # 上一版还是原来记的
        assert _records(env["data"] / aside / "catalog.sqlite") == _records(env["src"] / C2 / "catalog.sqlite")
        assert not (env["data"] / live).exists()  # 换下来的坏目录删了
        assert (env["data"] / C1).is_dir()
        from gakumas_exam.catalog import Catalog

        cat = Catalog()
        try:
            assert cat.info["commit"] == C2
        finally:
            cat.db.close()
        assert master_update.status()["game_db_ready"] is True
    # 修好之后的下一次正常更新：上一版记成修好的那一版，修复目录当上一版留着
    c3 = "3" * 40
    t3 = new_tables()
    t3["IdolCard"] = t3["IdolCard"] + [{"id": "i_card-c", "name": "c"}]
    make_catalog(env["src"] / c3 / "catalog.sqlite", c3, t3)
    publish(env["www"], env["src"], c3)
    r = master_update.update()
    assert r["mode"] == "tables" and _pointer(env)["previous"] == C2
    assert sorted(p.name for p in env["data"].iterdir() if p.is_dir()) == sorted([C2, c3])


@pytest.mark.parametrize("fail_at", ["game_db", "smoke"])
def test_failed_repair_leaves_live_dir_untouched(env, monkeypatch, fail_at):
    """修当前版本时 game.db 生成或试开失败：指针引用的目录一个字节都没动，修复目录删掉。"""
    from hiro.state import master_db

    publish(env["www"], env["src"], C1)
    master_update.update()
    live = env["data"] / C1
    (live / "catalog.sqlite").write_bytes(b"not a sqlite database" * 64)
    before = {p.name: p.read_bytes() for p in live.iterdir() if p.is_file()}
    ptr = (env["data"] / "current.json").read_bytes()
    if fail_at == "game_db":
        monkeypatch.setattr(master_db, "build", lambda *a, **k: (_ for _ in ()).throw(OSError("磁盘满了")))
    else:
        monkeypatch.setattr(
            master_update, "_smoke_open", lambda *a: (_ for _ in ()).throw(master_update.UpdateError("verify", "x"))
        )
    with pytest.raises(master_update.UpdateError):
        master_update.update()
    assert {p.name: p.read_bytes() for p in live.iterdir() if p.is_file()} == before
    assert (env["data"] / "current.json").read_bytes() == ptr
    assert not (env["data"] / (C1 + master_update.REPAIR_SUFFIX)).exists()


def test_full_repairs_current_version_whose_commit_still_reads(env):
    """提交号读得出、表却坏了：不带 --full 照旧说「已经是最新」；--full 整库重装，同样在另一个目录组装后切指针。"""
    publish(env["www"], env["src"], C1)
    master_update.update()
    _break_record(env["data"] / C1 / "catalog.sqlite", "Produce", b"not zlib")
    assert master_update.update()["updated"] is False
    r = master_update.update(full=True)
    assert r["updated"] and r["repaired"] and r["mode"] == "full"
    aside = C1 + master_update.REPAIR_SUFFIX
    assert _pointer(env)["database"] == f"{aside}/catalog.sqlite"
    assert _records(env["data"] / aside / "catalog.sqlite") == _records(env["src"] / C1 / "catalog.sqlite")


def test_switch_happens_last(env, monkeypatch):
    """game.db 生成失败：current.json 不动。"""
    publish(env["www"], env["src"], C1)
    from hiro.state import master_db

    monkeypatch.setattr(master_db, "build", lambda *a, **k: (_ for _ in ()).throw(OSError("磁盘满了")))
    with pytest.raises(master_update.UpdateError) as e:
        master_update.update()
    assert e.value.code == "failed" and "磁盘满了" in e.value.message
    assert not (env["data"] / "current.json").exists()
    assert not (env["data"] / C1).exists()


def test_keeps_current_and_previous_only(env):
    c3 = "3" * 40
    t3 = new_tables()
    t3["IdolCard"].append({"id": "i_card-c", "name": "c"})
    make_catalog(env["src"] / c3 / "catalog.sqlite", c3, t3)
    for c in (C1, C2, c3):
        publish(env["www"], env["src"], c)
        master_update.update()
    assert sorted(p.name for p in env["data"].iterdir() if p.is_dir()) == sorted([C2, c3])


def test_migration_uses_repo_data_as_current(env, monkeypatch, tmp_path):
    """安装模式第一次更新：HIRO_HOME/master 还没有，拿源码目录里的旧数据算差异，写进 HIRO_HOME/master。"""
    repo_master = tmp_path / "repo-master"
    make_catalog(repo_master / C1 / "catalog.sqlite", C1, base_tables())
    (repo_master / "current.json").write_text(
        json.dumps({"commit": C1, "database": f"{C1}/catalog.sqlite"}), encoding="utf-8"
    )
    monkeypatch.delenv("GAKUMAS_MASTER_DIR")
    monkeypatch.setattr(master_dir, "install_mode", lambda: True)
    monkeypatch.setattr(master_dir, "repo_master_dir", lambda: repo_master)
    monkeypatch.setenv("HIRO_APP_VERSION", "99.0.0")  # 安装版由初星助手传版本；读不出版本会被拒绝
    assert master_dir.locate().dir == repo_master  # 还没更新过：照旧读源码目录
    publish(env["www"], env["src"], C2)
    r = master_update.update()
    assert r["changed_tables"] == 3
    home_master = env["home"] / "master"
    assert master_dir.locate().dir == home_master
    assert json.loads((home_master / "current.json").read_text(encoding="utf-8"))["previous"] is None
    assert (repo_master / C1 / "catalog.sqlite").is_file()  # 旧数据不删


def _install_mode_with_repo_data(env, monkeypatch, tmp_path) -> Path:
    repo_master = tmp_path / "repo-master"
    make_catalog(repo_master / C1 / "catalog.sqlite", C1, base_tables())
    (repo_master / "current.json").write_text(
        json.dumps({"commit": C1, "database": f"{C1}/catalog.sqlite"}), encoding="utf-8"
    )
    monkeypatch.delenv("GAKUMAS_MASTER_DIR")
    monkeypatch.setattr(master_dir, "install_mode", lambda: True)
    monkeypatch.setattr(master_dir, "repo_master_dir", lambda: repo_master)
    monkeypatch.setenv("HIRO_APP_VERSION", "99.0.0")
    return repo_master


def _schedule_wants_repo_weird(monkeypatch, repo_master: Path) -> None:
    """让这份程序的日程依赖 Weird 表、按源码目录那份（C1）记哈希：C2 删了这张表，HIRO_HOME/master 的 C2 就用不了。"""
    db = sqlite3.connect(repo_master / C1 / "catalog.sqlite")
    try:
        want = table_hashes(db, ["Weird"])
    finally:
        db.close()
    monkeypatch.setattr(master_update, "program_tables", lambda: dict(want))


def test_setup_fallback_makes_install_read_fetched_data(env, monkeypatch, tmp_path):
    """安装脚本第 4 步退回 fetch_master.py（下到源码目录）之后，HIRO_HOME/master 那份这份程序用不了（日程依赖的表对不上）：
    安装版改读源码目录那份，HIRO_HOME/master 的旧指针挪开、版本目录不删；下次更新重新启用 HIRO_HOME/master，
    那一版的目录还在就直接用（#230 评审）。"""
    repo_master = _install_mode_with_repo_data(env, monkeypatch, tmp_path)
    home_master = env["home"] / "master"
    publish(env["www"], env["src"], C2)
    master_update.update()
    assert master_dir.locate().dir == home_master
    _schedule_wants_repo_weird(monkeypatch, repo_master)
    assert master_update.main(["--use-source-data"]) == 0
    assert master_dir.locate().dir == repo_master
    from hiro.state import master_db

    assert master_db.sim_catalog_path() == repo_master / C1 / "catalog.sqlite"
    assert (home_master / master_dir.STALE_POINTER).is_file() and (home_master / C2 / "catalog.sqlite").is_file()
    assert master_update.main(["--use-source-data"]) == 0  # 再跑一次：没有指针，不动
    monkeypatch.setattr(master_update, "program_tables", dict)  # 程序更新了，日程认 C2
    _no_download(monkeypatch)
    r = master_update.update()
    assert r["updated"] and r["mode"] == "reuse" and r["to"] == C2
    assert master_dir.locate().dir == home_master and not (home_master / master_dir.STALE_POINTER).exists()


def _set_committed_at(version_dir: Path, when: str | None) -> None:
    mf_path = version_dir / "manifest.json"
    mf = json.loads(mf_path.read_text(encoding="utf-8")) if mf_path.is_file() else {}
    mf["committed_at"] = when
    mf_path.write_text(json.dumps(mf), encoding="utf-8")


@pytest.mark.parametrize(
    ("home_at", "src_at", "kept"),
    [
        (None, None, True),  # 分不清新旧：能用就留着，不降级
        ("2026-11-20T08:00:00Z", None, True),
        ("2026-11-20T08:00:00Z", "2026-11-01T08:00:00Z", True),  # 确定更新
        ("2026-11-01T08:00:00Z", "2026-11-20T08:00:00Z", False),  # 确定更旧：改读源码目录
        ("2026-11-20T08:00:00Z", "2026-11-20T08:00:00Z", False),
    ],
)
def test_setup_fallback_keeps_newer_working_home_data(env, monkeypatch, tmp_path, capsys, home_at, src_at, kept):
    """在设置页更新到了更新的数据（和这份程序对得上），之后重跑安装脚本时更新暂时失败、退回 fetch_master.py：
    不把使用者切回代码钉的旧版本（#238 评审）。"""
    repo_master = _install_mode_with_repo_data(env, monkeypatch, tmp_path)
    home_master = env["home"] / "master"
    publish(env["www"], env["src"], C2)
    master_update.update()
    _set_committed_at(home_master / C2, home_at)
    if src_at is not None:
        _set_committed_at(repo_master / C1, src_at)
    capsys.readouterr()
    assert master_update.main(["--use-source-data"]) == 0
    out = capsys.readouterr().out
    if kept:
        assert master_dir.locate().dir == home_master and (home_master / "current.json").is_file()
        assert not (home_master / master_dir.STALE_POINTER).exists()
        assert f"继续用 HIRO_HOME/master 里的游戏数据 {C2[:7]}" in out
    else:
        assert master_dir.locate().dir == repo_master and (home_master / master_dir.STALE_POINTER).is_file()


@pytest.mark.parametrize("how", ["garbage", "missing", "wrong_commit"])
def test_setup_fallback_retires_broken_home_data(env, monkeypatch, tmp_path, how):
    """HIRO_HOME/master 指着的库坏了（不是 sqlite、文件没了、库里的提交号和指针对不上）：挪开指针，改读源码目录那份。"""
    repo_master = _install_mode_with_repo_data(env, monkeypatch, tmp_path)
    home_master = env["home"] / "master"
    publish(env["www"], env["src"], C2)
    master_update.update()
    cat = home_master / C2 / "catalog.sqlite"
    if how == "garbage":
        cat.write_bytes(b"not a sqlite database" * 100)
    elif how == "missing":
        cat.unlink()
    else:
        cat.unlink()
        make_catalog(cat, "3" * 40, new_tables())
    assert master_update.main(["--use-source-data"]) == 0
    assert master_dir.locate().dir == repo_master and (home_master / master_dir.STALE_POINTER).is_file()
    assert (home_master / C2).is_dir()  # 版本目录不删


def test_setup_fallback_same_commit_reads_source_dir(env, monkeypatch, tmp_path):
    """HIRO_HOME/master 和源码目录是同一版：照原来的做法改读源码目录（数据一样，挪不挪都不降级）。"""
    repo_master = _install_mode_with_repo_data(env, monkeypatch, tmp_path)
    home_master = env["home"] / "master"
    publish(env["www"], env["src"], C1)
    master_update.update()
    assert master_dir.locate().dir == home_master
    assert master_update.main(["--use-source-data"]) == 0
    assert master_dir.locate().dir == repo_master and (home_master / master_dir.STALE_POINTER).is_file()


def test_use_source_data_waits_for_running_update(env, monkeypatch, tmp_path, capsys):
    """设置页正在更新游戏数据（拿着 update.lock）时，安装脚本的退回不碰指针：返回 1，指针原样；锁放了再跑就照常挪。"""
    from hiro.cli.lock import FileLock

    repo_master = _install_mode_with_repo_data(env, monkeypatch, tmp_path)
    home_master = env["home"] / "master"
    publish(env["www"], env["src"], C1)
    master_update.update()  # 同一版：不拿锁的话会被挪开
    lk = FileLock(home_master / "update.lock")
    assert lk.acquire(blocking=False)
    try:
        capsys.readouterr()
        assert master_update.main(["--use-source-data"]) == 1
        assert "正在更新游戏数据" in capsys.readouterr().out
        assert (home_master / "current.json").is_file() and master_dir.locate().dir == home_master
        with pytest.raises(master_update.UpdateError) as e:
            master_update.use_source_data()
        assert e.value.code == "busy"
    finally:
        lk.release()
    assert master_update.main(["--use-source-data"]) == 0
    assert master_dir.locate().dir == repo_master


def test_use_source_data_leaves_dev_and_user_dirs_alone(env, monkeypatch):
    publish(env["www"], env["src"], C1)
    master_update.update()
    assert master_update.main(["--use-source-data"]) == 0  # 使用者自己设的 GAKUMAS_MASTER_DIR：不动
    assert (env["data"] / "current.json").is_file()
    monkeypatch.delenv("GAKUMAS_MASTER_DIR")
    home_master = env["home"] / "master"
    home_master.mkdir(parents=True, exist_ok=True)
    (home_master / "current.json").write_text(json.dumps({"commit": C1}), encoding="utf-8")
    monkeypatch.setattr(master_dir, "install_mode", lambda: False)  # 开发环境：不动
    assert master_dir.retire_home_pointer() is None and (home_master / "current.json").is_file()


@pytest.mark.parametrize("script", ["setup.sh", "setup.ps1"])
def test_setup_scripts_switch_install_to_fetched_data(script):
    """两个安装脚本：fetch_master.py 成功之后、生成 game.db 之前把安装版切到刚下载的数据。"""
    text = (ROOT / "scripts" / script).read_text(encoding="utf-8")
    step = text.split("4/6 游戏数据", 1)[1].split("5/6", 1)[0]
    fetch = step.index("vendor/gakumas-player/scripts/fetch_master.py")
    use = step.index("-m hiro.state.master_update --use-source-data")
    assert fetch < use < step.index("-m hiro.state.master_db")


def test_design_doc_full_asset_name_is_what_client_accepts(tmp_path):
    """设计稿里 full.asset 的写法就是客户端认的整库文件名（#230 评审）。"""
    import re

    doc = (ROOT / "docs" / "ryugi" / "specs" / "2026-11-26-master-data-update-design.md").read_text(encoding="utf-8")
    names = re.findall(r'full: \{"asset": "([^"]+)"', doc)
    assert names == ["master-<提交 12 位>.sqlite.gz"]
    make_catalog(tmp_path / "m" / C1 / "catalog.sqlite", C1, base_tables())
    mf = pack_master.pack(C1, tmp_path / "out", master_root=tmp_path / "m")
    assert mf["full"]["asset"] == names[0].replace("<提交 12 位>", C1[:12])
    master_update._validate_manifest(mf)
    with pytest.raises(master_update.UpdateError):
        master_update._validate_manifest({**mf, "full": {**mf["full"], "asset": "catalog.sqlite.gz"}})


# ------------------------------------------------------------------ 拒绝条件


def _no_download(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("不该下载")

    monkeypatch.setattr(master_update, "_download", boom)


def test_refuses_while_job_running(env, monkeypatch):
    publish(env["www"], env["src"], C1)
    job = env["home"] / "jobs" / "20261129-000000-abcd"
    job.mkdir(parents=True)
    (job / "job.json").write_text(
        json.dumps({"id": job.name, "state": "running", "pid": os.getpid(), "summary": "H.I.F 培育"}), encoding="utf-8"
    )
    _no_download(monkeypatch)
    with pytest.raises(master_update.UpdateError) as e:
        master_update.update()
    assert e.value.code == "job_running" and e.value.message == "正在打局，打完再更新"
    # 进程已经不在的「running」记录（服务崩了留下的）不算
    (job / "job.json").write_text(json.dumps({"state": "running", "pid": 2**22 + 12345}), encoding="utf-8")
    assert master_update.live_job() is None


def test_refuses_when_schedule_tables_change(env, monkeypatch):
    publish(env["www"], env["src"], C1)
    monkeypatch.setattr(master_update, "program_tables", lambda: {"Produce": "f" * 64})
    _no_download(monkeypatch)
    with pytest.raises(master_update.UpdateError) as e:
        master_update.update()
    assert e.value.code == "needs_app" and e.value.message == master_update.NEEDS_APP and "Produce" in e.value.hint


def test_refuses_when_app_too_old(env, monkeypatch):
    publish(env["www"], env["src"], C1)
    monkeypatch.setenv("HIRO_APP_VERSION", "0.1.1-rc.9")
    _no_download(monkeypatch)
    with pytest.raises(master_update.UpdateError) as e:
        master_update.update()
    assert e.value.code == "needs_app" and "0.1.1-rc.9" in e.value.hint


def test_program_tables_reads_both_schedules():
    got = master_update.program_tables()
    assert set(got) == {"Produce", "ProduceSetting", "ProduceStepOpenLesson"}
    assert all(len(h) == 64 for h in got.values())


def test_dev_mode_refuses(monkeypatch, tmp_path):
    monkeypatch.delenv("GAKUMAS_MASTER_DIR", raising=False)
    monkeypatch.setenv("HIRO_HOME", str(tmp_path / "home"))
    with pytest.raises(master_update.UpdateError) as e:
        master_update.update()
    assert e.value.code == "dev_mode"


# ------------------------------------------------------------------ 检查


def test_check_reports_plan_and_caches(env, monkeypatch):
    publish(env["www"], env["src"], C1)
    master_update.update()
    publish(env["www"], env["src"], C2)
    r = master_update.check()
    assert r["update_available"] and r["can_update"] and r["blocked"] is None and not r["cached"]
    assert r["latest"]["short"] == C2[:7] and r["plan"]["changed_count"] == 3 and r["plan"]["mode"] == "tables"
    assert r["plan"]["download_bytes"] > 0
    assert (env["home"] / "master" / "last-check.json").is_file()
    # 一天内再查：用上次的结果，但打局状态现查
    monkeypatch.setattr(
        master_update, "load_latest", lambda base=None: (_ for _ in ()).throw(AssertionError("不该联网"))
    )
    monkeypatch.setattr(master_update, "live_job", lambda: {"id": "j", "summary": "H.I.F"})
    r2 = master_update.check(cached=True)
    assert r2["cached"] and not r2["can_update"] and r2["blocked"]["code"] == "job_running"


def test_check_when_latest(env):
    publish(env["www"], env["src"], C1)
    master_update.update()
    r = master_update.check()
    assert r["update_available"] is False and r["current"]["commit"] == C1


def _fake_upstream(monkeypatch, head: str, ahead: int | None = None, fail: bool = False):
    calls = []

    def api(url, timeout):
        calls.append(url)
        if fail:
            raise OSError("offline")
        if "/commits?" in url:
            return [{"sha": head, "commit": {"committer": {"date": "2026-12-10T11:04:59Z"}}}]
        assert "/compare/" in url
        return {"ahead_by": ahead}

    monkeypatch.setattr(master_update, "_api_json", api)
    monkeypatch.setenv("HIRO_MASTER_UPSTREAM", "https://api.example/repos/x/gakumasu-diff")
    return calls


def test_check_reports_upstream_ahead_of_published(env, monkeypatch):
    """N319：发布的数据包已是最新（update_available=False），但上游 gakumasu-diff 还有新提交：报上游和落后几个。"""
    publish(env["www"], env["src"], C1)
    master_update.update()
    up = "06fa354" + "0" * 33
    calls = _fake_upstream(monkeypatch, up, ahead=3)
    r = master_update.check()
    assert r["update_available"] is False
    assert r["upstream"]["commit"] == up and r["upstream"]["behind"] == 3
    assert (
        "06fa354" in r["upstream"]["note"] and "3 个提交" in r["upstream"]["note"] and C1[:7] in r["upstream"]["note"]
    )
    assert any(f"/compare/{C1}...{up}" in c for c in calls)


def test_check_upstream_same_or_unreachable(env, monkeypatch):
    publish(env["www"], env["src"], C1)
    master_update.update()
    calls = _fake_upstream(monkeypatch, C1)
    r = master_update.check()
    assert r["upstream"]["behind"] == 0 and "一致" in r["upstream"]["note"]
    assert not any("/compare/" in c for c in calls)  # 一样就不用比
    _fake_upstream(monkeypatch, C1, fail=True)
    r = master_update.check()  # 查不到上游：检查照常，只多一条 error
    assert r["update_available"] is False and "error" in r["upstream"]
    monkeypatch.setenv("HIRO_MASTER_UPSTREAM", "")
    assert "upstream" not in master_update.check()  # 关掉就不查


def test_manifest_without_tables_is_rejected(env):
    out = env["www"] / f"master-{C1[:12]}"
    out.mkdir(parents=True)
    (out / "manifest.json").write_text(
        json.dumps({"schema": master_update.SCHEMA, "commit": C1, "file": "x"}), encoding="utf-8"
    )
    pack_master.write_latest(C1, env["www"] / "master-latest" / "master-latest.json", (out / "manifest.json").as_uri())
    with pytest.raises(master_update.UpdateError) as e:
        master_update.update()
    assert e.value.code == "bad_manifest"


def test_after_update_restarts_service_and_syncs(monkeypatch, tmp_path):
    calls = []
    from hiro.cli import catalog, client

    monkeypatch.setattr(catalog, "_sync", lambda a, timeout=60: calls.append("sync"))
    monkeypatch.setattr(client, "_info", lambda: {"port": 1, "token": "t"})
    monkeypatch.setattr(client, "_alive", lambda info: True)
    monkeypatch.setattr(client, "shutdown", lambda: calls.append("shutdown"))
    monkeypatch.setattr(master_update, "live_job", lambda: None)
    monkeypatch.setenv("HIRO_HOME", str(tmp_path))
    out = master_update._after_update(lambda ev: None)
    assert calls == ["sync", "shutdown"] and out["catalog_synced"] and out["service_restarted"]
    monkeypatch.setattr(master_update, "live_job", lambda: {"id": "j"})
    assert master_update._restart_service() is False


# ------------------------------------------------------------------ 日程按表校验


class _Cat:
    def __init__(self, path: Path, commit: str, root: Path | None = None):
        self.db = sqlite3.connect(path)
        self.info = {"commit": commit}
        self.root = root

    def table_hashes(self, tables):
        return table_hashes(self.db, tables)


def test_schedule_check_by_table_hash(tmp_path):
    p = make_catalog(tmp_path / "c.sqlite", C1, base_tables())  # 旧库：没有 table_sha256，当场算
    cat = _Cat(p, C1)
    want = table_hashes(cat.db, ["Produce"])
    check_master_tables({"master_commit": "0" * 40, "master_tables": want}, cat, "日程")  # 提交号不同也认
    with pytest.raises(Unsupported, match="Produce"):
        check_master_tables({"master_tables": {"Produce": "0" * 64}}, cat, "日程")
    # 旧格式（只有 master_commit）照旧按提交号
    check_master_tables({"master_commit": C1}, cat, "日程")
    with pytest.raises(Unsupported):
        check_master_tables({"master_commit": C2}, cat, "日程")
    # 新库记着 table_sha256 时直接用记着的
    p2 = make_catalog(tmp_path / "c2.sqlite", C1, base_tables(), hashes=True)
    assert table_hashes(sqlite3.connect(p2), ["Produce"]) == want


def test_schedule_mismatch_hint_by_mode(tmp_path):
    from gakumas_exam.tables import schedule_hint

    repo = Path(hiro.sim.ROOT) / "data" / "master"
    assert "fetch_master.py" in schedule_hint(repo)
    assert "设置" in schedule_hint(tmp_path)


def test_real_schedules_pin_master_tables():
    for name, tables in (
        ("hif.json", {"Produce", "ProduceSetting", "ProduceStepOpenLesson"}),
        ("hajime_nia.json", {"Produce"}),
    ):
        doc = json.loads((Path(hiro.sim.ROOT) / "data" / "schedules" / name).read_text(encoding="utf-8"))
        assert set(doc["master_tables"]) == tables


# ------------------------------------------------------------------ 主数据目录


def test_locate_modes(monkeypatch, tmp_path):
    monkeypatch.delenv("GAKUMAS_MASTER_DIR", raising=False)
    monkeypatch.delenv("HIRO_MASTER_DIR_AUTO", raising=False)
    monkeypatch.setenv("HIRO_HOME", str(tmp_path / "home"))
    # 开发环境：仓库里的数据，默认 HIRO_HOME 下有 master/ 也不读
    (tmp_path / "home" / "master").mkdir(parents=True)
    (tmp_path / "home" / "master" / "current.json").write_text('{"commit": "x"}', encoding="utf-8")
    loc = master_dir.locate()
    assert loc.mode == "repo" and loc.dir == master_dir.repo_master_dir() and loc.writable is None
    # 上级进程算好传下来的不当成使用者设的
    master_dir.apply_env()
    assert os.environ["GAKUMAS_MASTER_DIR"] == str(master_dir.repo_master_dir())
    assert master_dir.locate().mode == "repo"
    # 使用者设的
    monkeypatch.setenv("GAKUMAS_MASTER_DIR", str(tmp_path / "mine"))
    assert master_dir.locate() == master_dir.Location(tmp_path / "mine", "env", tmp_path / "mine")
    # 安装模式：HIRO_HOME/src 就是代码目录。用普通目录当代码目录（不建符号链接：Windows 没开开发者模式时建不了），
    # install_mode 照样走真实的目录比较
    monkeypatch.delenv("GAKUMAS_MASTER_DIR")
    monkeypatch.delenv("HIRO_MASTER_DIR_AUTO")
    src = tmp_path / "home" / "src"
    src.mkdir()
    monkeypatch.setattr(master_dir, "REPO", src)
    assert master_dir.install_mode()
    loc = master_dir.locate()
    assert loc.mode == "install" and loc.dir == tmp_path / "home" / "master" and loc.writable == loc.dir


def test_game_db_path_per_version(env, monkeypatch):
    publish(env["www"], env["src"], C1)
    master_update.update()
    from hiro.state import master_db

    assert master_db.default_path() == env["data"] / C1 / "game.db"
    assert master_db.sim_catalog_path() == env["data"] / C1 / "catalog.sqlite"
    assert hiro.sim.master_ready()
    monkeypatch.setenv("HIRO_MASTER_DB", str(env["tmp"] / "mine.db"))
    assert master_db.default_path() == env["tmp"] / "mine.db"


# ------------------------------------------------------------------ 版本


@pytest.mark.parametrize(
    ("ver", "spec", "ok"),
    [
        ("0.1.1-rc.15", ">=0.1.1-rc.15", True),
        ("0.1.1-rc.10", ">=0.1.1-rc.9", True),
        ("0.1.1-rc.9", ">=0.1.1-rc.10", False),
        ("0.1.1", ">=0.1.1-rc.15", True),
        ("0.1.1-rc.15", ">=0.1.1", False),
        ("v0.2.0", ">=0.1.1-rc.15", True),
        ("0.1.0", ">=0.1.1-rc.1", False),
        ("1.0.0-alpha", ">=1.0.0-alpha.1", False),
        ("1.0.0-beta", ">=1.0.0-alpha.5", True),
        (None, ">=9.0.0", True),
        ("0.1.1", "", True),
        ("0.1.1", "<=0.2.0", False),
        ("dev", ">=0.1.0", False),
    ],
)
def test_satisfies(ver, spec, ok):
    assert version.satisfies(ver, spec) is ok


def test_system_version(monkeypatch, tmp_path):
    monkeypatch.setenv("HIRO_APP_VERSION", "v0.1.1-rc.15")
    assert version.system_version() == "0.1.1-rc.15"
    monkeypatch.delenv("HIRO_APP_VERSION")
    monkeypatch.setattr(master_dir, "install_mode", lambda: False)
    assert version.system_version() is None  # 开发环境：不拦
    monkeypatch.setattr(master_dir, "install_mode", lambda: True)
    monkeypatch.setattr(master_dir, "source_root", lambda: tmp_path)
    # 安装版读不出版本（文件缺了 / 装的是分支）：按不满足，版本要求不失效
    assert version.system_version() == version.UNKNOWN
    assert not version.satisfies(version.system_version(), ">=0.0.1")
    (tmp_path / ".hiro-source.json").write_text(
        json.dumps({"source": "tag", "ref": "desktop-v0.1.1-rc.16"}), encoding="utf-8"
    )
    assert version.system_version() == "0.1.1-rc.16"
    (tmp_path / ".hiro-source.json").write_text(json.dumps({"source": "main", "ref": "main"}), encoding="utf-8")
    assert version.system_version() == version.UNKNOWN


# ------------------------------------------------------------------ 命令行


def test_cli_data_commands(env, capsys):
    from hiro.cli import main

    publish(env["www"], env["src"], C1)
    code, out = main.run(["data", "check"])
    assert code == 0 and out["data"]["update_available"] is True
    code, out = main.run(["data", "update"])
    assert code == 0 and out["data"]["to"] == C1
    lines = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    assert lines and all(x["event"] == "progress" and x["text"] for x in lines)
    code, out = main.run(["data", "status"])
    assert code == 0 and out["data"]["commit"] == C1 and out["data"]["game_db_ready"] is True
    code, out = main.run(["data", "update", "--commit", "abc"])
    assert code == 1 and out["error"]["code"] == "bad_args"


def test_cli_update_denied_in_agent_sandbox(monkeypatch):
    from hiro.cli import main

    monkeypatch.setenv("HIRO_AGENT_SANDBOX", "1")
    code, out = main.run(["data", "update"])
    assert code == 1 and out["error"]["code"] == "agent_readonly"


# ------------------------------------------------------------------ 清单校验、下载、锁、清理（审阅补的）


def _mf_path(env, commit: str) -> Path:
    return env["www"] / f"master-{commit[:12]}" / "manifest.json"


def _edit_manifest(env, commit: str, fn) -> None:
    p = _mf_path(env, commit)
    mf = json.loads(p.read_text(encoding="utf-8"))
    fn(mf)
    p.write_text(json.dumps(mf), encoding="utf-8")


def _set_table(t: str, **kw):
    return lambda mf: mf["tables"][t].update(kw)


def _set_snapshot_commit(mf):
    mf["snapshot"]["commit"] = C2


def _rename_table(mf):
    mf["tables"]["../Produce"] = mf["tables"].pop("Produce")


def _set_commit(mf):
    mf["commit"] = "G" * 40


@pytest.mark.parametrize(
    "mutate",
    [
        _set_table("Produce", asset="../../../../escaped.gz"),
        _set_table("Produce", asset="t.Produce.0123456789abcdef.jsonl.gz"),  # 和哈希对不上
        _set_table("Produce", gz_bytes=None),
        lambda mf: mf["full"].update(asset="../../escaped.gz"),
        lambda mf: mf["full"].update(sha256="x"),
        _rename_table,
        _set_snapshot_commit,  # snapshot 和清单的提交号不一致：引擎会打不开
        _set_commit,
    ],
    ids=[
        "table-escape",
        "table-name-hash",
        "table-size",
        "full-escape",
        "full-sha",
        "table-name",
        "snapshot",
        "commit",
    ],
)
@pytest.mark.parametrize("full", [False, True])
def test_bad_manifest_rejected_before_download(env, monkeypatch, mutate, full):
    publish(env["www"], env["src"], C1)
    _edit_manifest(env, C1, mutate)
    _no_download(monkeypatch)
    with pytest.raises(master_update.UpdateError) as e:
        master_update.update(full=full)
    assert e.value.code == "bad_manifest"
    assert not (env["data"] / "current.json").exists() and not (env["data"] / C1).exists()
    assert not list(env["tmp"].rglob("escaped.gz"))


def test_latest_pointer_commit_must_be_hex_and_manifest_url_is_ignored(env, monkeypatch):
    publish(env["www"], env["src"], C1)
    latest = env["www"] / "master-latest" / "master-latest.json"
    ptr = json.loads(latest.read_text(encoding="utf-8"))
    latest.write_text(json.dumps({**ptr, "commit": "../" * 13 + "a"}), encoding="utf-8")
    with pytest.raises(master_update.UpdateError) as e:
        master_update.update()
    assert e.value.code == "bad_manifest"
    with pytest.raises(master_update.UpdateError) as e:
        master_update.update(commit="Z" * 40)
    assert e.value.code == "bad_args"
    # 指针里的 manifest_url 指到别处也不跟：清单地址按下载地址和提交号自己拼
    latest.write_text(json.dumps({**ptr, "manifest_url": "file:///nowhere/evil/manifest.json"}), encoding="utf-8")
    assert master_update.load_latest()["manifest_url"] == master_update.manifest_url_for(C1)
    assert master_update.update()["to"] == C1


def test_download_larger_than_manifest_aborts(env):
    meta = publish(env["www"], env["src"], C1)
    asset = env["www"] / f"master-{C1[:12]}" / meta["tables"]["IdolCard"]["asset"]
    asset.write_bytes(asset.read_bytes() + b"\0" * 4096)
    with pytest.raises(master_update.UpdateError) as e:
        master_update.update()
    assert e.value.code == "download" and "下载中止" in e.value.message
    assert not (env["data"] / C1).exists() and not (env["data"] / "current.json").exists()


def test_fetch_verified_retries_once(tmp_path, monkeypatch):
    calls: list[int] = []

    def flaky(url, dst, timeout=120, max_bytes=None):
        calls.append(1)
        dst.write_bytes(b"bad" if len(calls) == 1 else b"good")

    monkeypatch.setattr(master_update, "_download", flaky)
    dst = tmp_path / "x.gz"
    master_update._fetch_verified("u", dst, lambda p: None if p.read_bytes() == b"good" else "不对")
    assert len(calls) == 2 and dst.read_bytes() == b"good"
    # 两次都不对：失败，不留文件
    calls.clear()
    with pytest.raises(master_update.UpdateError) as e:
        master_update._fetch_verified("u", dst, lambda p: "内容哈希不对")
    assert len(calls) == 2 and e.value.code == "download" and "内容哈希不对" in e.value.message
    assert not dst.exists()


def test_full_mode_bad_hash_fails_and_cleans(env):
    meta = publish(env["www"], env["src"], C1)
    gz = env["www"] / f"master-{C1[:12]}" / meta["full"]["asset"]
    gz.write_bytes(b"\x1f\x8b" + b"x" * 10)
    with pytest.raises(master_update.UpdateError) as e:
        master_update.update(full=True)
    assert e.value.code == "download" and "压缩包哈希不对" in e.value.message
    assert not (env["data"] / C1).exists() and not (env["data"] / "current.json").exists()


def test_busy_when_another_update_holds_lock(env, monkeypatch):
    from hiro.cli.lock import FileLock

    publish(env["www"], env["src"], C1)
    env["data"].mkdir(parents=True, exist_ok=True)
    lk = FileLock(env["data"] / "update.lock")
    assert lk.acquire(blocking=False)
    try:
        _no_download(monkeypatch)
        with pytest.raises(master_update.UpdateError) as e:
            master_update.update()
        assert e.value.code == "busy"
    finally:
        lk.release()


def test_job_started_during_update_keeps_built_version(env, monkeypatch):
    """下载期间开了局：不切换，组装好的版本目录留着；打完再更新时直接用，不再下载。"""
    publish(env["www"], env["src"], C1)
    calls = {"n": 0}

    def job_after_first_call():
        calls["n"] += 1
        return None if calls["n"] == 1 else {"id": "j", "summary": "H.I.F 培育"}

    monkeypatch.setattr(master_update, "live_job", job_after_first_call)
    with pytest.raises(master_update.UpdateError) as e:
        master_update.update()
    assert e.value.code == "job_running"
    assert not (env["data"] / "current.json").exists()
    assert (env["data"] / C1 / "catalog.sqlite").is_file() and (env["data"] / C1 / master_update.MARKER).is_file()
    monkeypatch.setattr(master_update, "live_job", lambda: None)
    _no_download(monkeypatch)
    r = master_update.update()
    assert r["updated"] and r["mode"] == "reuse" and r["to"] == C1


def test_cleanup_keeps_snapshots_it_did_not_create(env):
    """使用者自己放在 GAKUMAS_MASTER_DIR 里的快照（对账旧对局用的）不删，只删更新建的旧版本。"""
    mine = env["data"] / ("4" * 40)
    make_catalog(mine / "catalog.sqlite", "4" * 40, base_tables())
    (env["data"] / "source-files.json").parent.mkdir(parents=True, exist_ok=True)
    (env["data"] / "source-files.json").write_text("{}", encoding="utf-8")
    c3 = "3" * 40
    t3 = new_tables()
    t3["IdolCard"].append({"id": "i_card-c", "name": "c"})
    make_catalog(env["src"] / c3 / "catalog.sqlite", c3, t3)
    for c in (C1, C2, c3):
        publish(env["www"], env["src"], c)
        master_update.update()
    left = sorted(p.name for p in env["data"].iterdir() if p.is_dir())
    assert left == sorted([C2, c3, mine.name])
    assert (mine / "catalog.sqlite").is_file() and (env["data"] / "source-files.json").is_file()


def test_engine_must_open_new_catalog_before_switch(env, monkeypatch):
    """逐表哈希都对、库里的提交号却不对（引擎会报 Catalog/pointer version mismatch）：不切换。"""
    publish(env["www"], env["src"], C1)
    real = master_update._assemble_tables

    def broken_snapshot(mf, pl, old, dst, dl, say):
        real(mf, pl, old, dst, dl, say)
        db = sqlite3.connect(dst)
        db.execute("UPDATE metadata SET value=? WHERE key='snapshot'", (json.dumps({"commit": C2}),))
        db.commit()
        db.close()

    monkeypatch.setattr(master_update, "_assemble_tables", broken_snapshot)
    with pytest.raises(master_update.UpdateError) as e:
        master_update.update()
    assert e.value.code == "verify" and "引擎打不开新库" in e.value.message
    assert not (env["data"] / "current.json").exists() and not (env["data"] / C1).exists()
    assert os.environ["GAKUMAS_MASTER_DIR"] == str(env["data"])  # 试开时改的环境变量还原了


def test_local_hashes_of_old_db_are_cached(env, monkeypatch):
    cat = make_catalog(env["tmp"] / "old" / C1 / "catalog.sqlite", C1, base_tables())  # 旧库：没记表哈希
    n = {"compute": 0}
    real = master_update.compute_all

    def counting(db):
        n["compute"] += 1
        return real(db)

    monkeypatch.setattr(master_update, "compute_all", counting)
    first = master_update.local_hashes(cat)
    assert master_update.local_hashes(cat) == first and n["compute"] == 1
    assert (env["home"] / "master" / "local-hashes.json").is_file()
    # 库文件变了（大小 / 修改时间）就重算
    db = sqlite3.connect(cat)
    db.execute("INSERT INTO metadata VALUES('x','y')")
    db.commit()
    db.close()
    os.utime(cat, ns=(1, 1))
    master_update.local_hashes(cat)
    assert n["compute"] == 2
    # 库里记着哈希的不算、不缓存
    new = make_catalog(env["tmp"] / "new" / C1 / "catalog.sqlite", C1, base_tables(), hashes=True)
    master_update.local_hashes(new)
    assert n["compute"] == 2


def test_check_cache_depends_on_app_version_and_schedule(env, monkeypatch):
    publish(env["www"], env["src"], C1)
    monkeypatch.setenv("HIRO_APP_VERSION", "0.1.1-rc.9")
    r = master_update.check()
    assert r["blocked"]["code"] == "needs_app"
    assert master_update.check(cached=True)["cached"] is True
    # 程序更新了：不用「要新程序」的旧结论
    monkeypatch.setenv("HIRO_APP_VERSION", "9.0.0")
    r = master_update.check(cached=True)
    assert r["cached"] is False and r["can_update"] is True
    # 日程依赖的表变了（程序更新带来的）：同样重查
    monkeypatch.setattr(master_update, "program_tables", lambda: {"Produce": "f" * 64})
    r = master_update.check(cached=True)
    assert r["cached"] is False and r["blocked"]["code"] == "needs_app"


def test_check_app_version_against_requirement(tmp_path):
    mygo = tmp_path / "mygo.json"
    mygo.write_text(json.dumps({"version": "0.0.1"}), encoding="utf-8")
    assert version.check_app(mygo) is not None and version.main(["--check-app", str(mygo)]) == 1
    mygo.write_text(json.dumps({"version": "99.0.0"}), encoding="utf-8")
    assert version.check_app(mygo) is None and version.main(["--check-app", str(mygo)]) == 0
    assert version.check_app(tmp_path / "missing.json") is not None
    # 发版时（desktop-v* 标签）CI 要跑这条核对
    wf = (ROOT / ".github" / "workflows" / "desktop.yml").read_text(encoding="utf-8")
    assert "python3 -m hiro.version --check-app app/mygo.json" in wf


def test_master_update_workflow_publishes_only_on_manual_dispatch():
    """合入 main 不能自动发数据包：没有 push 触发，publish-prebuilt 只在手动触发时跑；
    写 master-latest 指针前要和 main 当前钉的 DEFAULT_COMMIT 比（#230 评审 ①⑤）。"""
    wf = (ROOT / ".github" / "workflows" / "master-update.yml").read_text(encoding="utf-8")
    on = wf.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
    triggers = {
        ln.strip().rstrip(":")
        for ln in on.splitlines()
        if ln.startswith("  ") and not ln.startswith("   ") and not ln.strip().startswith("#")
    }
    assert triggers == {"schedule", "workflow_dispatch"}
    job = wf.split("\n  publish-prebuilt:\n", 1)[1].split("\n  bump:\n", 1)[0]
    ifs = [ln.strip() for ln in job.splitlines() if ln.startswith("    if:")]
    assert ifs == ["if: github.event_name == 'workflow_dispatch'"]
    pointer = job.split("更新最新版本指针 master-latest", 1)[1]
    assert "git show FETCH_HEAD:vendor/gakumas-player/scripts/fetch_master.py" in pointer


def _pointer_step_script() -> str:
    """master-update.yml 里「更新最新版本指针 master-latest」那一步的 run 脚本（去掉 YAML 缩进）。"""
    wf = (ROOT / ".github" / "workflows" / "master-update.yml").read_text(encoding="utf-8")
    step = wf.split("- name: 更新最新版本指针 master-latest\n", 1)[1].split("\n  bump:\n", 1)[0]
    body = step.split("run: |\n", 1)[1]
    return "\n".join(ln[10:] for ln in body.splitlines()) + "\n"


_FAKE_BIN = {
    # git show FETCH_HEAD:...fetch_master.py 输出 main 现在钉的 DEFAULT_COMMIT（由 MAIN_COMMIT 给）
    "git": 'if [ "$1" = show ]; then echo "DEFAULT_COMMIT = \\"$MAIN_COMMIT\\""; fi\n',
    "gh": 'echo "gh $*" >> "$CALLS"\nif [ "$1 $2" = "release view" ]; then echo "{}"; fi\n',
    "python": 'if [ "$2" = --release-state ]; then echo done; fi\n',
}


def _run_pointer_step(tmp_path: Path, main_commit: str, commit: str) -> list[str]:
    import shutil

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in _FAKE_BIN.items():
        (bin_dir / name).write_text("#!/bin/sh\n" + body, encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    calls = tmp_path / "calls.txt"
    calls.write_text("", encoding="utf-8")
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "MAIN_COMMIT": main_commit,
        "COMMIT": commit,
        "TAG": f"master-{commit[:12]}",
        "GITHUB_REPOSITORY": "o/r",
        "RUNNER_TEMP": str(tmp_path / "runner"),
        "CALLS": str(calls),
    }
    bash = shutil.which("bash")
    assert bash is not None
    # 和 CI 一样用 bash -eo pipefail：workflow 顶层 defaults.run.shell 是 bash（见 test_workflow_runs_with_pipefail）
    r = subprocess.run(
        [bash, "-eo", "pipefail", "-c", _pointer_step_script()], env=env, capture_output=True, text=True, timeout=30
    )
    assert r.returncode == 0, r.stdout + r.stderr
    return calls.read_text(encoding="utf-8").splitlines()


_needs_bash = pytest.mark.skipif(os.name == "nt" or __import__("shutil").which("bash") is None, reason="要 bash")


@_needs_bash
def test_master_latest_pointer_skipped_when_commit_is_not_mains(tmp_path):
    """重跑旧提交的发布任务：main 现在钉的不是本次发布的提交，只补 Release，不上传 master-latest 指针（#230 评审 ⑤）。"""
    calls = _run_pointer_step(tmp_path, main_commit=C2, commit=C1)
    assert calls == []


@_needs_bash
def test_master_latest_pointer_uploaded_when_commit_is_mains(tmp_path):
    calls = _run_pointer_step(tmp_path, main_commit=C1, commit=C1)
    assert any(c.startswith("gh release upload master-latest") for c in calls), calls


# master-update.yml 取 DEFAULT_COMMIT 的写法（四处一样）：grep -E + cut，BSD / GNU 都能跑，原来的 grep -oP 只有 GNU grep 有
_EXTRACT = "grep -oE '^DEFAULT_COMMIT = \"[0-9a-f]{40}' {file} | cut -d'\"' -f2"


def _extract(path: Path) -> subprocess.CompletedProcess:
    import shutil

    bash = shutil.which("bash")
    assert bash is not None
    cmd = _EXTRACT.replace("{file}", shlex.quote(str(path)))
    return subprocess.run([bash, "-o", "pipefail", "-c", cmd], capture_output=True, text=True, timeout=10)


def test_workflow_runs_with_pipefail():
    """取提交号的 grep | cut 读不到时，要靠 pipefail 让步骤失败。Actions 不写 shell 时 Linux 缺省是 bash -e（没有 pipefail），
    显式 shell: bash 才是 bash --noprofile --norc -eo pipefail：workflow 顶层必须声明，否则这里测试用的 shell 和 CI 对不上（#606 CodeRabbit）。"""
    wf = (ROOT / ".github" / "workflows" / "master-update.yml").read_text(encoding="utf-8")
    assert re.search(r"^defaults:\n  run:\n    shell: bash\n", wf, re.M), (
        "master-update.yml 顶层要有 defaults.run.shell: bash"
    )
    assert not re.search(r"^\s+shell:(?! bash$)", wf.split("\njobs:\n", 1)[1], re.M), "有步骤把 shell 改成了别的"


@_needs_bash
def test_workflow_default_commit_extraction(tmp_path):
    """master-update.yml 里取 DEFAULT_COMMIT 的四处写法一样，照原样跑：从真的 fetch_master.py 取出钉的提交号，
    注释掉的、名字带前缀的、不是 40 位的都不算；读不到时退出码非 0（workflow 用 shell: bash = -eo pipefail，靠它让那步失败）。"""
    wf = (ROOT / ".github" / "workflows" / "master-update.yml").read_text(encoding="utf-8")
    sites = re.findall(r"grep -o[A-Z] '[^']+'[^|)]*\| cut -d'\"' -f2", wf)
    assert len(sites) == 4 and "grep -oP" not in wf, sites
    assert all(_EXTRACT.split(" {file}")[0] in site for site in sites), sites
    fetch = ROOT / "vendor" / "gakumas-player" / "scripts" / "fetch_master.py"
    want = re.search(r'^DEFAULT_COMMIT = "([0-9a-f]{40})"$', fetch.read_text(encoding="utf-8"), re.M)
    assert want is not None
    r = _extract(fetch)
    assert r.returncode == 0 and r.stdout == want.group(1) + "\n", r.stdout + r.stderr
    fake = tmp_path / "fetch_master.py"
    fake.write_text(
        f'# DEFAULT_COMMIT = "{C2}"\nOLD_DEFAULT_COMMIT = "{C2}"\nDEFAULT_COMMIT = "abc"\nDEFAULT_COMMIT = "{C1}"\n',
        encoding="utf-8",
    )
    r = _extract(fake)
    assert r.stdout == C1 + "\n"
    fake.write_text("X = 1\n", encoding="utf-8")
    r = _extract(fake)
    assert r.returncode != 0 and r.stdout == ""  # 读不到：指针那步靠 || true 接住，走「不更新指针」


def test_release_state(tmp_path):
    out = tmp_path / "dist"
    make_catalog(tmp_path / "m" / C1 / "catalog.sqlite", C1, base_tables())
    mf = pack_master.pack(C1, out, master_root=tmp_path / "m")
    files = {p.name: p.stat().st_size for p in out.iterdir() if p.name != "manifest.json"}
    assert pack_master.release_state(None, {}) == "new"
    assert pack_master.release_state(mf, {**files, "manifest.json": 1}) == "done"
    # 整库没传完：从头来
    assert pack_master.release_state(mf, {k: v for k, v in files.items() if k != mf["full"]["asset"]}) == "new"
    assert pack_master.release_state(mf, {**files, mf["full"]["asset"]: 3}) == "new"
    # 按表文件缺一个 / 大小不对：补传
    one = mf["tables"]["Produce"]["asset"]
    assert pack_master.release_state(mf, {k: v for k, v in files.items() if k != one}) == "supplement"
    assert pack_master.release_state(mf, {**files, one: 1}) == "supplement"
    # 只有 #209 整库字段（没有按表文件）、版本要求变了：补传
    old = {k: mf[k] for k in ("schema", "commit", "file", "sha256", "bytes")}
    assert pack_master.release_state(old, files) == "supplement"
    assert pack_master.release_state({**mf, "requires": {"hiro": ">=0.0.1"}}, files) == "supplement"
    # 命令行
    (tmp_path / "assets.json").write_text(json.dumps(files), encoding="utf-8")
    assert (
        pack_master.main(["--release-state", str(out / "manifest.json"), "--assets", str(tmp_path / "assets.json")])
        == 0
    )
