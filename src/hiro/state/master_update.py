"""游戏数据（模拟器主数据）按表更新：读发布的数据包清单，只下载变了的表，组装出新版本，校验后原子切换（P2，设计稿第 5 节）。

数据包（tools/assets/pack_master.py 打，CI 发到 GitHub Release master-<提交 12 位>）：
- manifest.json：schema、commit、snapshot、tables（{表名: {sha256, rows, bytes, gz_bytes, asset}}）、
  full（整库 catalog.sqlite.gz，#209 那个文件）、requires.hiro；
- t.<表名>.<sha16>.jsonl.gz：一张表的全部记录（格式和哈希见 gakumas_exam.tables）；
- 固定 Release master-latest 里的 master-latest.json：{"commit", "manifest_url", "published_at"}。

下载地址缺省是本仓库的 GitHub Release，环境变量 HIRO_MASTER_URL 可以换（本机 HTTP 服务、以后的镜像；file:// 也行）。

写数据的地方（HIRO_HOME/master，或使用者设的 GAKUMAS_MASTER_DIR）：
    current.json          {"commit", "database", "game_db", "manifest_sha256", "previous"}
    <提交>/catalog.sqlite  <提交>/game.db  <提交>/manifest.json
    last-check.json       上次检查的结果（一天最多查一次用）
新版本在自己的目录里组装、校验、生成 game.db，全部成功才替换 current.json；任何一步失败删掉半成品，当前版本原样可用。
"""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import json
import os
import shutil
import sqlite3
import time
import urllib.error
import urllib.request
import zlib
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import hiro.sim  # noqa: F401  引擎路径（gakumas_exam.tables）
from hiro.state import master_dir

# 引擎目录由 hiro.sim 在运行时加进 sys.path，静态检查找不到
from gakumas_exam.tables import (  # pyright: ignore[reportMissingImports]
    TABLE_FORMAT,
    decode_line,
    digest_lines,
    table_digest,
    table_hashes,
    table_names,
    write_hashes,
)

SCHEMA = "hiro.master.v1"
DEFAULT_BASE = "https://github.com/matto49/hiro-gakumas-hero/releases/download"
LATEST_TAG = "master-latest"
LATEST_FILE = "master-latest.json"
FULL_RATIO = 0.5  # 要下载的表合计超过整库压缩包的这个比例，就改下整库
CHECK_INTERVAL_S = 24 * 3600  # 自动检查一天最多一次
EMPTY_SHA = hashlib.sha256(b"").hexdigest()
NEEDS_APP = "这次游戏数据要新版初星助手：到设置 →「版本与更新」先更新程序"

Progress = Callable[[dict], None]


class UpdateError(Exception):
    def __init__(self, code: str, message: str, hint: str = ""):
        super().__init__(message)
        self.code, self.message, self.hint = code, message, hint


def base_url() -> str:
    return (os.environ.get("HIRO_MASTER_URL") or os.environ.get("HIRO_MASTER_RELEASE_BASE") or DEFAULT_BASE).rstrip("/")


def latest_url(base: str | None = None) -> str:
    return f"{base or base_url()}/{LATEST_TAG}/{LATEST_FILE}"


def manifest_url_for(commit: str, base: str | None = None) -> str:
    return f"{base or base_url()}/master-{commit[:12]}/manifest.json"


def asset_url(manifest_url: str, asset: str) -> str:
    return manifest_url.rsplit("/", 1)[0] + "/" + asset


# ------------------------------------------------------------------ 网络


def _open(url: str, timeout: float):
    req = urllib.request.Request(url, headers={"User-Agent": "hiro-gakumas-hero-data"})
    return urllib.request.urlopen(req, timeout=timeout)  # noqa: S310  只连发布地址 / 使用者给的地址


def fetch_json(url: str, timeout: float = 20) -> dict:
    try:
        with _open(url, timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise UpdateError("network", f"读不到 {url}：{e}", "检查网络后重试") from None
    if not isinstance(data, dict):
        raise UpdateError("bad_manifest", f"{url} 不是 JSON 对象")
    return data


def _download(url: str, dst: Path, timeout: float = 120) -> None:
    part = dst.with_name(dst.name + ".part")
    try:
        with _open(url, timeout) as r, part.open("wb") as f:
            shutil.copyfileobj(r, f, length=1 << 20)
        part.replace(dst)
    except BaseException:
        part.unlink(missing_ok=True)
        raise


def _fetch_verified(url: str, dst: Path, check: Callable[[Path], str | None]) -> None:
    """下载并校验（check 返回错误说明或 None）；网络错误或校验不对重试一次，再不对就失败。"""
    last = ""
    for _ in range(2):
        try:
            _download(url, dst)
        except (urllib.error.URLError, OSError) as e:
            last = f"下载失败：{e}"
            continue
        err = check(dst)
        if err is None:
            return
        dst.unlink(missing_ok=True)
        last = err
    raise UpdateError("download", f"{dst.name}：{last}", "检查网络后重试")


# ------------------------------------------------------------------ 清单


def load_latest(base: str | None = None) -> dict:
    lt = fetch_json(latest_url(base))
    commit = str(lt.get("commit") or "")
    if len(commit) != 40:
        raise UpdateError("bad_manifest", "最新版本指针里没有提交号")
    lt.setdefault("manifest_url", manifest_url_for(commit, base))
    return lt


def load_manifest(url: str) -> dict:
    mf = fetch_json(url)
    if mf.get("schema") != SCHEMA:
        raise UpdateError("bad_manifest", f"数据包格式 {mf.get('schema')!r} 不认识", NEEDS_APP)
    if not isinstance(mf.get("tables"), dict) or not mf["tables"] or not isinstance(mf.get("full"), dict):
        raise UpdateError("bad_manifest", "这一版数据包还没有按表文件", "等发布流程补传后再试")
    if int(mf.get("tables_format") or TABLE_FORMAT) != TABLE_FORMAT:
        raise UpdateError("bad_manifest", "数据包的表格式和本机程序不一致", NEEDS_APP)
    mf["_url"] = url
    return mf


# ------------------------------------------------------------------ 本机状态


def _read_json(p: Path) -> dict | None:
    try:
        v = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return v if isinstance(v, dict) else None


def _write_json_atomic(p: Path, obj: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def _ro_uri(path: Path) -> str:
    return path.resolve().as_uri() + "?mode=ro"


def _ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(_ro_uri(path), uri=True)


def _snapshot_commit(path: Path) -> str | None:
    try:
        db = _ro(path)
        try:
            row = db.execute("SELECT value FROM metadata WHERE key='snapshot'").fetchone()
        finally:
            db.close()
        return json.loads(row[0])["commit"] if row else None
    except (sqlite3.Error, ValueError, KeyError, TypeError):
        return None


def status() -> dict:
    """当前版本、数据目录、game.db 是否就绪。"""
    from hiro.state import master_db

    loc = master_dir.locate()
    cat = master_dir.catalog_path(loc.dir)
    cur = master_dir.read_pointer(loc.dir) or {}
    commit = _snapshot_commit(cat) if cat else None
    mf = _read_json(cat.parent / "manifest.json") if cat else None
    gdb = master_db.default_path()
    out = {
        "commit": commit,
        "short": commit[:7] if commit else None,
        "committed_at": (mf or {}).get("committed_at"),
        "dir": str(loc.dir),
        "mode": loc.mode,
        "updatable": loc.writable is not None,
        "catalog": str(cat) if cat else None,
        "game_db": str(gdb),
        "game_db_ready": bool(commit) and gdb.is_file() and master_db.commit_of(gdb) == commit,
        "previous": cur.get("previous"),
    }
    if os.environ.get("HIRO_MASTER_DB"):
        out["game_db_ready"] = gdb.is_file()
    return out


def live_job() -> dict | None:
    """有没有正在跑的任务（HIRO_HOME/jobs 里没结束、进程还在的）。服务没在跑时上次的记录不算。"""
    from hiro.cli.home import hiro_home
    from hiro.cli.jobs import LIVE

    jobs = hiro_home() / "jobs"
    if not jobs.is_dir():
        return None
    for p in sorted(jobs.glob("*/job.json"), reverse=True):
        rec = _read_json(p)
        if not rec or rec.get("state") not in (*LIVE, "stopping"):
            continue
        pid = rec.get("pid")
        if isinstance(pid, int) and pid > 0 and _pid_alive(pid):
            return {"id": rec.get("id") or p.parent.name, "summary": rec.get("summary") or ""}
    return None


def _pid_alive(pid: int) -> bool:
    from hiro.cli.service import _is_our_python

    return _is_our_python(pid)


def program_tables() -> dict[str, str]:
    """本机程序的日程依赖哪几张表、各自的哈希（两份日程 master_tables 合起来；同名表两份记的必须一样）。"""
    out: dict[str, str] = {}
    sched = master_dir.engine_root() / "data" / "schedules"
    for name in ("hif.json", "hajime_nia.json"):
        doc = _read_json(sched / name) or {}
        for t, h in (doc.get("master_tables") or {}).items():
            out.setdefault(t, h)
    return out


def blocked_reason(mf: dict, *, check_job: bool = True) -> dict | None:
    """拒绝更新的原因（{code, message, hint}）；能更新返回 None。"""
    from hiro import version

    if check_job and (job := live_job()):
        return {"code": "job_running", "message": "正在打局，打完再更新", "hint": job.get("summary", "")}
    tables = mf.get("tables") or {}
    for t, h in program_tables().items():
        got = (tables.get(t) or {}).get("sha256", EMPTY_SHA)
        if got != h:
            return {"code": "needs_app", "message": NEEDS_APP, "hint": f"新数据里日程用到的表 {t} 变了"}
    req = (mf.get("requires") or {}).get("hiro")
    ver = version.system_version()
    if not version.satisfies(ver, req):
        return {"code": "needs_app", "message": NEEDS_APP, "hint": f"要求 {req}，本机是 {ver}"}
    return None


def local_hashes(cat: Path | None) -> dict[str, str] | None:
    if cat is None:
        return None
    db = _ro(cat)
    try:
        return table_hashes(db)
    finally:
        db.close()


def plan(mf: dict, have: dict[str, str] | None, *, full: bool = False) -> dict:
    """要下载什么：{"mode": "tables" / "full", "changed": [表名], "removed": [表名], "download_bytes"}。"""
    tables = mf["tables"]
    have = have or {}
    changed = sorted(t for t, e in tables.items() if have.get(t) != e["sha256"])
    removed = sorted(set(have) - set(tables))
    table_bytes = sum(int(tables[t].get("gz_bytes") or 0) for t in changed)
    full_bytes = int(mf["full"].get("bytes") or 0)
    use_full = full or (full_bytes > 0 and table_bytes > FULL_RATIO * full_bytes)
    return {
        "mode": "full" if use_full else "tables",
        "changed": changed,
        "removed": removed,
        "download_bytes": full_bytes if use_full else table_bytes,
        "total_tables": len(tables),
    }


# ------------------------------------------------------------------ 检查


def _last_check_path() -> Path:
    from hiro.cli.home import hiro_home

    return hiro_home() / "master" / "last-check.json"


def check(*, cached: bool = False, base: str | None = None) -> dict:
    """有没有新版本、要变几张表、下载多少字节、能不能更新。不下载表数据。cached=True 时一天内查过就用上次的结果。"""
    st = status()
    last = _read_json(_last_check_path()) if cached else None
    if (
        last
        and time.time() - float(last.get("checked_at") or 0) < CHECK_INTERVAL_S
        and last.get("for_commit") == st["commit"]
    ):
        res = dict(last["result"])
        res["current"] = st
        res["cached"] = True
        _refresh_block(res)
        return res
    lt = load_latest(base)
    res: dict = {
        "current": st,
        "latest": {"commit": lt["commit"], "short": lt["commit"][:7], "published_at": lt.get("published_at")},
    }
    if lt["commit"] == st["commit"]:
        res.update(update_available=False, can_update=False, blocked=None)
    else:
        mf = load_manifest(str(lt["manifest_url"]))
        res["latest"]["committed_at"] = mf.get("committed_at")
        res["plan"] = plan(mf, local_hashes(Path(st["catalog"])) if st["catalog"] else None)
        res["plan"].pop("removed", None)
        res["plan"]["changed_count"] = len(res["plan"].pop("changed"))
        res["requires"] = mf.get("requires") or {}
        res["update_available"] = True
        res["blocked"] = blocked_reason(mf, check_job=False)
        res["schedule_blocked"] = res["blocked"]  # 不随打局状态变的那部分（缓存后重算打局状态用）
        _refresh_block(res)
    res["checked_at"] = time.time()
    try:
        cache = {k: v for k, v in res.items() if k != "current"}
        _write_json_atomic(
            _last_check_path(), {"checked_at": res["checked_at"], "for_commit": st["commit"], "result": cache}
        )
    except OSError:
        pass
    res["cached"] = False
    return res


def _refresh_block(res: dict) -> None:
    """打局状态是现查的；日程 / 版本要求那部分沿用检查时的结论。"""
    if not res.get("update_available"):
        return
    st = res["current"]
    block = res.get("schedule_blocked")
    if block is None and not st.get("updatable"):
        block = _dev_block()
    if block is None and (job := live_job()):
        block = {"code": "job_running", "message": "正在打局，打完再更新", "hint": job.get("summary", "")}
    res["blocked"] = block
    res["can_update"] = block is None


def _dev_block() -> dict:
    return {
        "code": "dev_mode",
        "message": "开发环境的主数据跟着代码钉的版本走，不在这里更新",
        "hint": "跑 python vendor/gakumas-player/scripts/fetch_master.py",
    }


# ------------------------------------------------------------------ 组装


_SCHEMA_SQL = """
CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE records(table_name TEXT,row_id TEXT,variant INTEGER,ordinal INTEGER,payload BLOB NOT NULL,
                     PRIMARY KEY(table_name,ordinal));
CREATE INDEX lookup ON records(table_name,row_id,variant);
CREATE TABLE cards(card_id TEXT,upgrade_count INTEGER,name TEXT,rarity TEXT,plan TEXT,category TEXT,
                   hidden INTEGER,ordinal INTEGER,PRIMARY KEY(card_id,upgrade_count));
CREATE INDEX card_names ON cards(name);
"""  # 和 vendor/gakumas-player/scripts/build-master.py 建的库同结构


def _rebuild_cards(db: sqlite3.Connection) -> None:
    """cards 从 ProduceCard 派生（规则同 build-master.py）。"""
    db.execute("DELETE FROM cards")
    sql = "SELECT ordinal, payload FROM records WHERE table_name='ProduceCard' ORDER BY ordinal"
    for ordinal, payload in db.execute(sql).fetchall():
        row = json.loads(zlib.decompress(payload))
        db.execute(
            "INSERT INTO cards VALUES(?,?,?,?,?,?,?,?)",
            (
                row["id"],
                row["upgradeCount"],
                row["name"],
                row["rarity"],
                row["planType"],
                row["category"],
                row["libraryHidden"],
                ordinal,
            ),
        )


def _gz_lines(path: Path):
    with gzip.open(path, "rb") as f:
        yield from f


def _check_table_file(sha: str) -> Callable[[Path], str | None]:
    def check(p: Path) -> str | None:
        try:
            got = digest_lines(_gz_lines(p))[0]
        except (OSError, EOFError, zlib.error) as e:
            return f"解压失败：{e}"
        return None if got == sha else f"内容哈希不对：{got[:12]} ≠ {sha[:12]}"

    return check


def _verify_all(db: sqlite3.Connection, mf: dict) -> None:
    want = {t: e["sha256"] for t, e in mf["tables"].items()}
    names = table_names(db)
    if set(names) != set(want):
        extra, missing = sorted(set(names) - set(want)), sorted(set(want) - set(names))
        raise UpdateError("verify", f"组装出来的表和清单不一致（多 {extra[:5]}，少 {missing[:5]}）")
    for t in names:
        got = table_digest(db, t)[0]
        if got != want[t]:
            raise UpdateError("verify", f"表 {t} 组装后哈希不对：{got[:12]} ≠ {want[t][:12]}")


def _assemble_tables(mf: dict, pl: dict, old: Path | None, dst: Path, dl: Path, say: Progress) -> None:
    tables = mf["tables"]
    changed = pl["changed"]
    dl.mkdir(parents=True, exist_ok=True)
    files: dict[str, Path] = {}

    def one(t: str) -> str:
        e = tables[t]
        p = dl / e["asset"]
        _fetch_verified(asset_url(mf["_url"], e["asset"]), p, _check_table_file(e["sha256"]))
        files[t] = p
        return t

    done = 0
    say({"stage": "download", "done": 0, "total": len(changed), "text": f"下载 0/{len(changed)} 张表"})
    with ThreadPoolExecutor(6) as ex:
        futs = [ex.submit(one, t) for t in changed]
        try:
            for f in as_completed(futs):
                f.result()
                done += 1
                say(
                    {
                        "stage": "download",
                        "done": done,
                        "total": len(changed),
                        "text": f"下载 {done}/{len(changed)} 张表",
                    }
                )
        except BaseException:
            for f in futs:
                f.cancel()
            raise

    say({"stage": "assemble", "text": "组装主数据"})
    dst.unlink(missing_ok=True)
    db = sqlite3.connect(dst.resolve().as_uri(), uri=True)  # uri=True：ATTACH 才认 ?mode=ro
    try:
        db.executescript(_SCHEMA_SQL)
        if old is not None:
            db.execute("ATTACH DATABASE ? AS old", (_ro_uri(old),))
        for t in sorted(tables):
            if t in files:
                rows = []
                for line in _gz_lines(files[t]):
                    rid, variant, ordinal, payload = decode_line(line)
                    rows.append((t, rid, variant, ordinal, zlib.compress(payload, 6)))
                db.executemany("INSERT INTO records VALUES(?,?,?,?,?)", rows)
            else:
                if old is None:
                    raise UpdateError("assemble", f"表 {t} 没下载、本机也没有")
                db.execute("INSERT INTO records SELECT * FROM old.records WHERE table_name=?", (t,))
        db.commit()
        if old is not None:
            db.execute("DETACH DATABASE old")
        _rebuild_cards(db)
        db.execute("INSERT INTO metadata VALUES(?,?)", ("snapshot", json.dumps(mf["snapshot"])))
        write_hashes(db, {t: e["sha256"] for t, e in tables.items()})
        db.commit()
        say({"stage": "verify", "text": "逐表校验"})
        _verify_all(db, mf)
    finally:
        db.close()


def _assemble_full(mf: dict, dst: Path, dl: Path, say: Progress) -> None:
    full = mf["full"]
    dl.mkdir(parents=True, exist_ok=True)
    gz = dl / str(full["asset"])

    def check(p: Path) -> str | None:
        h = hashlib.sha256()
        with p.open("rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return None if h.hexdigest() == full["sha256"] else "压缩包哈希不对"

    say(
        {
            "stage": "download",
            "done": 0,
            "total": 1,
            "text": f"下载整库（约 {int(full.get('bytes') or 0) / (1 << 20):.1f} MB）",
        }
    )
    _fetch_verified(asset_url(mf["_url"], str(full["asset"])), gz, check)
    say({"stage": "download", "done": 1, "total": 1, "text": "下载整库完成"})
    say({"stage": "assemble", "text": "解压主数据"})
    with gzip.open(gz, "rb") as src, dst.open("wb") as out:
        shutil.copyfileobj(src, out, length=1 << 20)
    gz.unlink(missing_ok=True)
    db = sqlite3.connect(dst)
    try:
        info = json.loads(db.execute("SELECT value FROM metadata WHERE key='snapshot'").fetchone()[0])
        if info.get("commit") != mf["commit"]:
            raise UpdateError("verify", "整库里的提交号和清单不一致")
        say({"stage": "verify", "text": "逐表校验"})
        _verify_all(db, mf)
        write_hashes(db, {t: e["sha256"] for t, e in mf["tables"].items()})
        db.commit()
    finally:
        db.close()


def _switch(root: Path, commit: str, mf_sha: str, previous: str | None) -> None:
    ptr = {
        "commit": commit,
        "database": f"{commit}/catalog.sqlite",
        "game_db": f"{commit}/game.db",
        "manifest_sha256": mf_sha,
        "previous": previous,
    }
    _write_json_atomic(root / "current.json", ptr)


def _cleanup(root: Path, keep: set[str]) -> list[str]:
    """删掉当前版和上一版以外的版本目录。"""
    removed = []
    for d in root.iterdir():
        if d.is_dir() and len(d.name) == 40 and d.name not in keep:
            shutil.rmtree(d, ignore_errors=True)
            removed.append(d.name)
    return removed


def _usable(cat: Path, mf: dict) -> bool:
    """这个版本目录里已经有一份校验过的库（上次组装好了、没切过去）。"""
    if not cat.is_file():
        return False
    try:
        db = _ro(cat)
        try:
            got = table_hashes(db)
        finally:
            db.close()
    except sqlite3.Error:
        return False
    return got == {t: e["sha256"] for t, e in mf["tables"].items()}


def update(
    *, commit: str | None = None, full: bool = False, say: Progress | None = None, base: str | None = None
) -> dict:
    """更新到最新（或指定提交）。返回 {"updated", "from", "to", "mode", "download_bytes", ...}；失败抛 UpdateError。"""
    from hiro.cli.home import ensure_home
    from hiro.cli.lock import FileLock

    say = say or (lambda ev: None)
    loc = master_dir.locate()
    if loc.writable is None:
        e = _dev_block()
        raise UpdateError(e["code"], e["message"], e["hint"])
    if commit and len(commit) != 40:
        raise UpdateError("bad_args", "--commit 要 40 位提交号")
    ensure_home()
    root = loc.writable
    root.mkdir(parents=True, exist_ok=True)
    lock = FileLock(root / "update.lock")
    if not lock.acquire(blocking=False):
        raise UpdateError("busy", "已经在更新游戏数据了", "等它做完")
    try:
        return _update_locked(root, loc, commit, full, say, base)
    finally:
        lock.release()


def _update_locked(root: Path, loc, commit: str | None, full: bool, say: Progress, base: str | None) -> dict:
    from hiro.state import master_db

    say({"stage": "check", "text": "读取最新版本"})
    if commit:
        url = manifest_url_for(commit, base)
    else:
        lt = load_latest(base)
        commit, url = str(lt["commit"]), str(lt["manifest_url"])
    old_cat = master_dir.catalog_path(loc.dir)
    old_commit = _snapshot_commit(old_cat) if old_cat else None
    if old_commit == commit and loc.dir == root:
        return {"updated": False, "from": old_commit, "to": commit, "message": "已经是最新的游戏数据"}
    mf = load_manifest(url)
    if mf.get("commit") != commit:
        raise UpdateError("bad_manifest", "清单里的提交号和要更新的版本不一致")
    if block := blocked_reason(mf):
        raise UpdateError(block["code"], block["message"], block.get("hint", ""))

    target = root / commit
    created = not target.exists()
    target.mkdir(parents=True, exist_ok=True)
    cat = target / "catalog.sqlite"
    building = target / "catalog.sqlite.building"
    dl = target / ".download"
    t0 = time.time()
    try:
        if _usable(cat, mf):
            pl = {"mode": "reuse", "changed": [], "download_bytes": 0, "total_tables": len(mf["tables"])}
            say({"stage": "assemble", "text": "本机已有这一版，直接用"})
        else:
            say({"stage": "plan", "text": "比对本机数据"})
            pl = plan(mf, local_hashes(old_cat), full=full)
            say({"stage": "plan", "mode": pl["mode"], "changed": len(pl["changed"]), "total": pl["total_tables"],
                 "download_bytes": pl["download_bytes"],
                 "text": f"要下载 {str(len(pl['changed'])) + ' 张表' if pl['mode'] == 'tables' else '整库'}"
                         f"（约 {pl['download_bytes'] / (1 << 20):.1f} MB）"})  # fmt: skip
            if pl["mode"] == "full":
                _assemble_full(mf, building, dl, say)
            else:
                _assemble_tables(mf, pl, old_cat, building, dl, say)
            building.replace(cat)
        shutil.rmtree(dl, ignore_errors=True)
        mf_bytes = json.dumps({k: v for k, v in mf.items() if k != "_url"}, ensure_ascii=False, indent=2).encode()
        (target / "manifest.json").write_bytes(mf_bytes + b"\n")
        say({"stage": "game_db", "text": "重建主数据库"})
        master_db.build(cat, target / "game.db")
        if (job := live_job()) is not None:  # 下载期间开了局：先不切，下次直接用组装好的
            raise UpdateError("job_running", "正在打局，打完再更新", job.get("summary", ""))
        previous = old_commit if old_cat is not None and old_cat.parent.parent == root else None
        _switch(root, commit, hashlib.sha256(mf_bytes + b"\n").hexdigest(), previous)
    except BaseException as e:
        for p in (building, target / "game.building", target / "game.db.building"):
            p.unlink(missing_ok=True)
        shutil.rmtree(dl, ignore_errors=True)
        if created and not (isinstance(e, UpdateError) and e.code == "job_running"):
            shutil.rmtree(target, ignore_errors=True)
        if isinstance(e, UpdateError):
            raise
        if isinstance(e, (OSError, sqlite3.Error, ValueError, KeyError, zlib.error)):
            raise UpdateError("failed", f"更新没完成：{e}", "当前数据照常可用，稍后重试") from e
        raise

    removed = _cleanup(root, {commit, *([previous] if previous else [])})
    master_dir.apply_env()  # 本进程之后再读引擎（资料库同步等）用新目录
    after = _after_update(say)
    return {
        "updated": True,
        "from": old_commit,
        "to": commit,
        "short": commit[:7],
        "committed_at": mf.get("committed_at"),
        "mode": pl["mode"],
        "changed_tables": len(pl["changed"]),
        "total_tables": pl["total_tables"],
        "download_bytes": pl["download_bytes"],
        "seconds": round(time.time() - t0, 1),
        "removed_versions": removed,
        **after,
    }


def _after_update(say: Progress) -> dict:
    """收尾：重新同步攻略站资料库；让后台服务退出（它缓存着旧主数据），下次调用时用新数据拉起。失败只记下，不算更新失败。"""
    out: dict = {}
    say({"stage": "finish", "text": "同步资料库"})
    try:
        from hiro.cli.catalog import _sync

        _sync({}, timeout=30)
        out["catalog_synced"] = True
    except Exception as e:  # noqa: BLE001  资料库同步失败不影响主数据更新
        out["catalog_synced"] = False
        out["catalog_error"] = str(getattr(e, "message", e))
    out["service_restarted"] = _restart_service()
    with contextlib.suppress(OSError):
        _last_check_path().unlink(missing_ok=True)
    return out


def _restart_service() -> bool:
    """服务在跑、而且没有任务时让它退出；有任务（更新期间刚开的）就不动，打完重启后才用新数据。"""
    from hiro.cli import client

    info = client._info()
    if not client._alive(info):
        return False
    if live_job() is not None:
        return False
    client.shutdown()
    return True


def main(argv: list[str] | None = None) -> int:
    """安装脚本第 4 步用：python -m hiro.state.master_update [--full]，进度写成白话。
    退出码：0 更新好了（或已是最新）；1 失败（安装脚本改走 fetch_master.py）；3 开发环境（不在这里更新）。"""
    import sys

    argv = sys.argv[1:] if argv is None else argv

    def say(ev: dict) -> None:
        if (
            ev.get("stage") != "download"
            or ev.get("done") in (0, ev.get("total"))
            or int(ev.get("done") or 0) % 50 == 0
        ):
            print("  " + str(ev.get("text") or ""), flush=True)

    try:
        r = update(full="--full" in argv, say=say)
    except UpdateError as e:
        print(f"  {'' if e.code == 'dev_mode' else '⚠ '}{e.message}" + (f"（{e.hint}）" if e.hint else ""), flush=True)
        return 3 if e.code == "dev_mode" else 1
    if r.get("updated"):
        mb = int(r.get("download_bytes") or 0) / (1 << 20)
        print(f"  游戏数据已更新到 {r['short']}（下载约 {mb:.1f} MB，{r['seconds']} 秒）", flush=True)
    else:
        print(f"  {r.get('message') or '游戏数据已是最新'}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
