"""游戏数据（模拟器主数据）按表更新：读发布的数据包清单，只下载变了的表，组装出新版本，校验后原子切换（P2，设计稿第 5 节）。

数据包（tools/assets/pack_master.py 打，CI 发到 GitHub Release master-<提交 12 位>）：
- manifest.json：schema、commit、snapshot、tables（{表名: {sha256, rows, bytes, gz_bytes, asset}}）、
  full（整库 master-<提交 12 位>.sqlite.gz，#209 那个文件）、requires.hiro；
- t.<表名>.<sha16>.jsonl.gz：一张表的全部记录（格式和哈希见 gakumas_exam.tables）；
- 固定 Release master-latest 里的 master-latest.json：{"commit", "manifest_url", "published_at"}。
  只用它的 commit：清单地址按下载地址和提交号自己拼（manifest_url 只给人看），不跟着指针去别的主机。

清单里的提交号、表名、文件名都先按固定格式校验（提交号 40 位十六进制、按表文件 t.<表名>.<哈希前 16 位>.jsonl.gz、
整库 master-<提交 12 位>.sqlite.gz），对不上整份拒绝，不拼进本机路径；下载超过清单写的大小就中止。

下载地址缺省是本仓库的 GitHub Release，环境变量 HIRO_MASTER_URL 可以换（本机 HTTP 服务、以后的镜像；file:// 也行）。

写数据的地方（HIRO_HOME/master，或使用者设的 GAKUMAS_MASTER_DIR）：
    current.json          {"commit", "database", "game_db", "manifest_sha256", "previous"}
    <提交>/catalog.sqlite  <提交>/game.db  <提交>/manifest.json
    last-check.json       上次检查的结果（一天最多查一次用）
    local-hashes.json     旧库（没记表哈希）当场算出来的各表哈希，按库文件的路径、大小、修改时间缓存
    <提交>/.hiro-data-update  这个版本目录是更新建的（清理旧版本只删带它的，使用者自己放的快照不动）
    <提交>.repair/        当前指针正引用 <提交>/、又要重装同一版（本机库坏了、--full）时换用的目录；再修一次换回 <提交>/
新版本在当前指针没引用的目录里组装、校验、生成 game.db，全部成功才替换 current.json；任何一步失败删掉半成品，当前版本原样可用。
按表更新时从本机旧库拷过来的表坏了（记录解压不了、哈希对不上），清掉这次的半成品、自动改下整库重试一次。
"""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import time
import urllib.error
import urllib.request
import zlib
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

import hiro.sim  # noqa: F401  引擎路径（gakumas_exam.tables）
from hiro.state import master_dir

# 引擎目录由 hiro.sim 在运行时加进 sys.path，静态检查找不到
from gakumas_exam.tables import (  # pyright: ignore[reportMissingImports]
    TABLE_FORMAT,
    compute_all,
    decode_line,
    digest_lines,
    stored_hashes,
    table_digest,
    table_hashes,
    table_names,
    write_hashes,
)

logger = logging.getLogger(__name__)

SCHEMA = "hiro.master.v1"
DEFAULT_BASE = "https://github.com/matto49/hiro-gakumas-hero/releases/download"
LATEST_TAG = "master-latest"
LATEST_FILE = "master-latest.json"
FULL_RATIO = 0.5  # 要下载的表合计超过整库压缩包的这个比例，就改下整库
CHECK_INTERVAL_S = 24 * 3600  # 自动检查一天最多一次
EMPTY_SHA = hashlib.sha256(b"").hexdigest()
NEEDS_APP = "这次游戏数据要新版初星助手：到设置 →「版本与更新」先更新程序"
MARKER = ".hiro-data-update"  # 版本目录里有它 = 更新建的，清理时可以删
REPAIR_SUFFIX = ".repair"  # 同一版重装时换用的目录名后缀（<提交>.repair），见 _target_dir

_HEX40 = re.compile(r"[0-9a-f]{40}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_TABLE = re.compile(r"[A-Za-z0-9_]+")

Progress = Callable[[dict], None]


class UpdateError(Exception):
    def __init__(self, code: str, message: str, hint: str = ""):
        super().__init__(message)
        self.code, self.message, self.hint = code, message, hint


class _ReuseFailed(UpdateError):
    """按表更新时，从本机旧库拷过来的表（没变的那些）坏了：读不出、记录解压不了、哈希和清单对不上。
    下载的文件没问题，_update_locked 接住后清掉半成品、改下整库重试（#230 复审）。"""

    def __init__(self, table: str, why: object):
        super().__init__("verify", f"本机旧数据里的表 {table} 坏了：{why}", "改下整库")
        self.table = table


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


class _Oversize(Exception):
    """下载的内容比清单写的大（中止，不写完）。"""


def _download(url: str, dst: Path, timeout: float = 120, max_bytes: int | None = None) -> None:
    part = dst.with_name(dst.name + ".part")
    try:
        with _open(url, timeout) as r, part.open("wb") as f:
            got = 0
            while chunk := r.read(1 << 20):
                got += len(chunk)
                if max_bytes is not None and got > max_bytes:
                    raise _Oversize(f"比清单写的 {max_bytes} 字节大")
                f.write(chunk)
        part.replace(dst)
    except BaseException:
        part.unlink(missing_ok=True)
        raise


def _fetch_verified(url: str, dst: Path, check: Callable[[Path], str | None], max_bytes: int | None = None) -> None:
    """下载并校验（check 返回错误说明或 None）；网络错误、超出大小或校验不对重试一次，再不对就失败。"""
    last = ""
    for _ in range(2):
        try:
            _download(url, dst, max_bytes=max_bytes)
        except _Oversize as e:
            last = f"下载中止：{e}"
            continue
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


def is_commit(value: object) -> bool:
    """40 位小写十六进制提交号（会拼进本机路径，别的写法一律不认）。"""
    return isinstance(value, str) and _HEX40.fullmatch(value) is not None


def load_latest(base: str | None = None) -> dict:
    lt = fetch_json(latest_url(base))
    commit = lt.get("commit")
    if not is_commit(commit):
        raise UpdateError("bad_manifest", "最新版本指针里的提交号不对")
    # 清单地址自己按下载地址拼，不跟着指针里的 manifest_url 去别处
    lt["manifest_url"] = manifest_url_for(str(commit), base)
    return lt


UPSTREAM_API = "https://api.github.com/repos/vertesan/gakumasu-diff"  # 游戏数据的上游（发布的数据包从这里打包）


def upstream_api() -> str | None:
    """上游查询地址：HIRO_MASTER_UPSTREAM 覆盖，设成空 = 不查上游。"""
    v = os.environ.get("HIRO_MASTER_UPSTREAM")
    if v is None:
        return UPSTREAM_API
    return v.strip().rstrip("/") or None


def _api_json(url: str, timeout: float):
    with _open(url, timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def upstream_status(published: str, api: str | None = None, timeout: float = 5) -> dict | None:
    """上游 gakumasu-diff 的最新提交，以及我们发布的数据包（published）落后几个提交（N319：只比发布的版本，
    数据包没人发的时候助手一直说「已经是最新」）。不查上游时 None；查不到返回 {"error": …}，不影响检查本身。
    最多两次请求，每次超时 5 s（国内网络连 api.github.com 慢时，打开运行环境页最坏多等 10 s，不是 20 s）。"""
    api = upstream_api() if api is None else (api.rstrip("/") or None)
    if not api:
        return None
    try:
        head = _api_json(f"{api}/commits?per_page=1", timeout)[0]
        sha, date = str(head["sha"]), str(head["commit"]["committer"]["date"])
        behind: int | None = 0
        if sha != published:
            behind = int(_api_json(f"{api}/compare/{published}...{sha}", timeout)["ahead_by"])
    except (urllib.error.URLError, OSError, ValueError, KeyError, IndexError, TypeError) as e:
        return {"error": f"查不到上游 gakumasu-diff 的最新提交：{e}"}
    if not is_commit(sha):
        return {"error": f"上游返回的提交号不对：{sha!r}"}
    res: dict = {"commit": sha, "short": sha[:7], "committed_at": date, "behind": behind}
    if behind == 0:
        res["note"] = "发布的数据包和上游 gakumasu-diff 最新一致"
    else:
        res["note"] = (
            f"上游 gakumasu-diff 已有更新的提交 {sha[:7]}（{date[:10]}），比发布的数据包 {published[:7]} 新 {behind} 个提交；"
            "要等项目把新数据打包发布，这里才能更新"
        )
    return res


def _bad(why: str) -> UpdateError:
    return UpdateError("bad_manifest", f"数据包清单不对：{why}", "等发布流程修好后再试")


def _size(v: object) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


def _validate_manifest(mf: dict) -> None:
    """提交号、表名、文件名、哈希、大小都按固定格式查一遍：文件名会拼进本机路径，提交号会当目录名。"""
    commit = mf.get("commit")
    if not is_commit(commit):
        raise _bad("提交号不是 40 位十六进制")
    commit = str(commit)
    snap = mf.get("snapshot")
    if not isinstance(snap, dict) or snap.get("commit") != commit:
        raise _bad("snapshot 里的提交号和清单不一致")
    for t, e in mf["tables"].items():
        if not isinstance(t, str) or _TABLE.fullmatch(t) is None:
            raise _bad(f"表名 {t!r} 不对")
        if not isinstance(e, dict):
            raise _bad(f"表 {t} 的条目不对")
        sha = e.get("sha256")
        if not isinstance(sha, str) or _HEX64.fullmatch(sha) is None:
            raise _bad(f"表 {t} 的哈希不对")
        if e.get("asset") != f"t.{t}.{sha[:16]}.jsonl.gz":
            raise _bad(f"表 {t} 的文件名 {e.get('asset')!r} 不对")
        if _size(e.get("gz_bytes")) is None:
            raise _bad(f"表 {t} 没写文件大小")
    full = mf["full"]
    if full.get("asset") != f"master-{commit[:12]}.sqlite.gz":
        raise _bad(f"整库文件名 {full.get('asset')!r} 不对")
    if not isinstance(full.get("sha256"), str) or _HEX64.fullmatch(full["sha256"]) is None:
        raise _bad("整库的哈希不对")
    if not _size(full.get("bytes")):
        raise _bad("整库没写文件大小")


def load_manifest(url: str) -> dict:
    mf = fetch_json(url)
    if mf.get("schema") != SCHEMA:
        raise UpdateError("bad_manifest", f"数据包格式 {mf.get('schema')!r} 不认识", NEEDS_APP)
    if not isinstance(mf.get("tables"), dict) or not mf["tables"] or not isinstance(mf.get("full"), dict):
        raise UpdateError("bad_manifest", "这一版数据包还没有按表文件", "等发布流程补传后再试")
    if int(mf.get("tables_format") or TABLE_FORMAT) != TABLE_FORMAT:
        raise UpdateError("bad_manifest", "数据包的表格式和本机程序不一致", NEEDS_APP)
    _validate_manifest(mf)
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


def _hash_cache_path() -> Path:
    from hiro.cli.home import hiro_home

    return hiro_home() / "master" / "local-hashes.json"


def local_hashes(cat: Path | None) -> dict[str, str] | None:
    """本机库的各表哈希。库里记着就直接用；旧库没记时当场算（全库约 6 秒），算完按库文件的路径、大小、修改时间缓存，
    下次检查不再重算（不写回库里：开发环境的库有整库哈希校验）。"""
    if cat is None:
        return None
    st = cat.stat()
    key = {"path": str(cat.resolve()), "size": st.st_size, "mtime_ns": st.st_mtime_ns}
    db = _ro(cat)
    try:
        stored = stored_hashes(db)
        if stored is not None:
            return stored
        cached = _read_json(_hash_cache_path())
        if cached and cached.get("key") == key and isinstance(cached.get("hashes"), dict):
            return cached["hashes"]
        got = compute_all(db)
    finally:
        db.close()
    with contextlib.suppress(OSError):
        _write_json_atomic(_hash_cache_path(), {"key": key, "hashes": got})
    return got


def readable_hashes(cat: Path | None) -> tuple[dict[str, str] | None, bool]:
    """(本机各表哈希, 本机库是不是坏了)。库读不出（不是 sqlite、表结构坏了、读盘出错）时按「全都变了」处理、整库下载修好，
    界面上的「更新」就能修，不用手敲 --full（#230 复审）。"""
    try:
        return local_hashes(cat), False
    except (sqlite3.Error, OSError) as e:
        logger.warning("本机游戏数据库读不出（%s），按整库下载处理：%r", cat, e)
        return None, True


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


def _check_key(st: dict) -> dict:
    """缓存的检查结果只在这几样都没变时用：当前数据版本、程序版本、日程依赖的表（程序更新后要重新判断）。"""
    from hiro import version

    tables = json.dumps(program_tables(), sort_keys=True).encode()
    return {
        "for_commit": st["commit"],
        "for_app": version.system_version(),
        "for_schedule": hashlib.sha256(tables).hexdigest(),
    }


def check(*, cached: bool = False, base: str | None = None) -> dict:
    """有没有新版本、要变几张表、下载多少字节、能不能更新。不下载表数据。cached=True 时一天内查过就用上次的结果。"""
    st = status()
    key = _check_key(st)
    last = _read_json(_last_check_path()) if cached else None
    if (
        last
        and time.time() - float(last.get("checked_at") or 0) < CHECK_INTERVAL_S
        and all(last.get(k) == v for k, v in key.items())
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
    # latest 是项目发布的数据包（master-latest 指针），不是上游：顺带报上游最新、落后几个提交（N319）
    if (up := upstream_status(str(lt["commit"]))) is not None:
        res["upstream"] = up
    if lt["commit"] == st["commit"]:
        res.update(update_available=False, can_update=False, blocked=None)
    else:
        mf = load_manifest(str(lt["manifest_url"]))
        res["latest"]["committed_at"] = mf.get("committed_at")
        have, broken = readable_hashes(Path(st["catalog"])) if st["catalog"] else (None, False)
        res["plan"] = plan(mf, have, full=broken)
        res["plan"]["local_broken"] = broken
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
        _write_json_atomic(_last_check_path(), {"checked_at": res["checked_at"], **key, "result": cache})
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


def _verify_all(db: sqlite3.Connection, mf: dict, reused: frozenset[str] = frozenset()) -> None:
    """逐表复算哈希和清单比。reused：从本机旧库拷过来的表，它们出错时抛 _ReuseFailed（调用方改下整库）。"""
    want = {t: e["sha256"] for t, e in mf["tables"].items()}
    names = table_names(db)
    if set(names) != set(want):
        extra, missing = sorted(set(names) - set(want)), sorted(set(want) - set(names))
        if lost := sorted(set(missing) & reused):
            raise _ReuseFailed(lost[0], "一条记录都没有")
        raise UpdateError("verify", f"组装出来的表和清单不一致（多 {extra[:5]}，少 {missing[:5]}）")
    for t in names:
        try:
            got = table_digest(db, t)[0]
        except zlib.error as e:
            if t in reused:
                raise _ReuseFailed(t, f"记录解压不了（{e}）") from e
            raise
        if got != want[t]:
            if t in reused:
                raise _ReuseFailed(t, f"哈希不对 {got[:12]} ≠ {want[t][:12]}")
            raise UpdateError("verify", f"表 {t} 组装后哈希不对：{got[:12]} ≠ {want[t][:12]}")


def _inside(directory: Path, name: str) -> Path:
    """directory 下的文件 name；名字带路径、跑出目录就拒绝（清单已按格式校验过，这里再兜一次）。"""
    p = directory / name
    if p.resolve().parent != directory.resolve():
        raise _bad(f"文件名 {name!r} 不对")
    return p


def _assemble_tables(mf: dict, pl: dict, old: Path | None, dst: Path, dl: Path, say: Progress) -> None:
    tables = mf["tables"]
    changed = pl["changed"]
    dl.mkdir(parents=True, exist_ok=True)
    files: dict[str, Path] = {}

    def one(t: str) -> str:
        e = tables[t]
        p = _inside(dl, e["asset"])
        _fetch_verified(asset_url(mf["_url"], e["asset"]), p, _check_table_file(e["sha256"]), max_bytes=e["gz_bytes"])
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
    reused = frozenset(set(tables) - set(files))
    dst.unlink(missing_ok=True)
    db = sqlite3.connect(dst.resolve().as_uri(), uri=True)  # uri=True：ATTACH 才认 ?mode=ro
    try:
        db.executescript(_SCHEMA_SQL)
        if old is not None:
            db.execute("ATTACH DATABASE ? AS old", (_ro_uri(old),))
            if (
                reused
                and not db.execute("SELECT 1 FROM old.sqlite_master WHERE type='table' AND name='records'").fetchone()
            ):
                # 旧库的 metadata 还在、records 表没了：查表时是 OperationalError（会被当成磁盘满那类直接抛出），
                # 这里先认出来，按「本机旧库坏了」改下整库（#238 复审）
                raise _ReuseFailed("records", "旧库里没有 records 表")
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
                try:
                    db.execute("INSERT INTO records SELECT * FROM old.records WHERE table_name=?", (t,))
                except sqlite3.OperationalError:
                    raise  # 磁盘满、被锁这类不是旧库坏了
                except sqlite3.DatabaseError as e:
                    raise _ReuseFailed(t, f"读不出（{e}）") from e
        db.commit()
        if old is not None:
            db.execute("DETACH DATABASE old")
        try:
            _rebuild_cards(db)
        except (zlib.error, ValueError, KeyError) as e:
            if "ProduceCard" in reused:
                raise _ReuseFailed("ProduceCard", f"记录解压不了（{e}）") from e
            raise
        db.execute("INSERT INTO metadata VALUES(?,?)", ("snapshot", json.dumps(mf["snapshot"])))
        write_hashes(db, {t: e["sha256"] for t, e in tables.items()})
        db.commit()
        say({"stage": "verify", "text": "逐表校验"})
        _verify_all(db, mf, reused)
    finally:
        db.close()


def _assemble_full(mf: dict, dst: Path, dl: Path, say: Progress) -> None:
    full = mf["full"]
    dl.mkdir(parents=True, exist_ok=True)
    gz = _inside(dl, str(full["asset"]))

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
    _fetch_verified(asset_url(mf["_url"], str(full["asset"])), gz, check, max_bytes=int(full["bytes"]))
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


def _version_commit(name: str) -> str | None:
    """版本目录名 → 提交号：<提交> 或同一版重装时换用的 <提交>.repair；别的名字返回 None。"""
    base = name.removesuffix(REPAIR_SUFFIX)
    return base if is_commit(base) else None


def _pointer_dirs(root: Path) -> set[str]:
    """root/current.json 现在引用的版本目录名（catalog.sqlite 和 game.db 所在的目录）。"""
    cur = master_dir.read_pointer(root)
    if cur is None:
        return set()
    out = set()
    for rel in (cur.get("database") or f"{cur['commit']}/catalog.sqlite", cur.get("game_db")):
        parts = Path(str(rel)).parts if rel else ()
        if len(parts) >= 2:
            out.add(parts[0])
    return out


def _target_dir(root: Path, commit: str) -> Path:
    """新版本在哪组装：缺省 root/<提交>；当前指针正引用它（同一版重装：本机库坏了、--full）就换 root/<提交>.repair，
    再修一次换回来。正在用的目录在新库校验通过、切指针之前一个字节都不动。"""
    live = _pointer_dirs(root)
    for name in (commit, commit + REPAIR_SUFFIX):
        if name not in live:
            return root / name
    raise UpdateError("failed", "当前指针同时引用了这一版的两个目录，没有地方组装", "删掉 current.json 后重试")


def _switch(root: Path, dirname: str, commit: str, mf_sha: str, previous: str | None) -> None:
    ptr = {
        "commit": commit,
        "database": f"{dirname}/catalog.sqlite",
        "game_db": f"{dirname}/game.db",
        "manifest_sha256": mf_sha,
        "previous": previous,
    }
    _write_json_atomic(root / "current.json", ptr)
    with contextlib.suppress(OSError):
        (root / master_dir.STALE_POINTER).unlink(missing_ok=True)  # 安装脚本退回时挪开的旧指针，有新指针就不用留了


def _cleanup(root: Path, keep: set[str]) -> list[str]:
    """删掉 keep（当前版和上一版的目录名）以外、由更新建的版本目录（带 MARKER 的）。
    使用者自己放进来的快照（比如对账旧对局用的）不动。"""
    removed = []
    for d in root.iterdir():
        if d.is_dir() and _version_commit(d.name) and d.name not in keep and (d / MARKER).is_file():
            shutil.rmtree(d, ignore_errors=True)
            removed.append(d.name)
    return removed


def _smoke_open(target: Path, commit: str) -> None:
    """切换前用引擎真的打开一次新库（和以后读它的路一样：current.json → catalog.sqlite → 提交号对得上），
    再核一遍日程依赖的表。打不开就不切。临时指针放在 target/.smoke，用完删掉。"""
    from gakumas_exam.catalog import Catalog  # pyright: ignore[reportMissingImports]
    from gakumas_exam.errors import Unsupported  # pyright: ignore[reportMissingImports]

    stage = target / ".smoke"
    stage.mkdir(exist_ok=True)
    _write_json_atomic(stage / "current.json", {"commit": commit, "database": "../catalog.sqlite"})
    saved = {k: os.environ.get(k) for k in ("GAKUMAS_MASTER_DIR", "GAKUMAS_MASTER_COMMIT")}
    os.environ["GAKUMAS_MASTER_DIR"] = str(stage.resolve())
    os.environ.pop("GAKUMAS_MASTER_COMMIT", None)
    try:
        cat = Catalog()
        try:
            want = program_tables()
            got = cat.table_hashes(list(want))
        finally:
            cat.db.close()
        bad = sorted(t for t in want if got.get(t) != want[t])
        if bad:
            raise UpdateError("verify", f"新库里日程用到的表 {bad[0]} 和程序记的不一致")
    except (Unsupported, sqlite3.Error, OSError, ValueError, KeyError, TypeError) as e:
        raise UpdateError("verify", f"引擎打不开新库：{e}", "当前数据照常可用，稍后重试") from e
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(stage, ignore_errors=True)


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
    if commit and not is_commit(commit):
        raise UpdateError("bad_args", "--commit 要 40 位小写十六进制提交号")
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
    if old_commit == commit and loc.dir == root and not full:  # --full：库读得出提交号、表或 game.db 却坏了时用来修
        return {"updated": False, "from": old_commit, "to": commit, "message": "已经是最新的游戏数据"}
    mf = load_manifest(url)
    if mf.get("commit") != commit:
        raise UpdateError("bad_manifest", "清单里的提交号和要更新的版本不一致")
    if block := blocked_reason(mf):
        raise UpdateError(block["code"], block["message"], block.get("hint", ""))

    cur = master_dir.read_pointer(root) if loc.dir == root else None
    repair = cur is not None and cur.get("commit") == commit  # 同一版重装：在另一个目录组装，校验完再切指针
    target = _target_dir(root, commit)
    created = not target.exists()
    target.mkdir(parents=True, exist_ok=True)
    if created:
        (target / MARKER).write_text("由 hiro data update 建，可以删\n", encoding="utf-8")
    cat = target / "catalog.sqlite"
    building = target / "catalog.sqlite.building"
    dl = target / ".download"
    t0 = time.time()
    try:
        if not full and _usable(cat, mf):
            pl = {"mode": "reuse", "changed": [], "download_bytes": 0, "total_tables": len(mf["tables"])}
            say({"stage": "assemble", "text": "本机已有这一版，直接用"})
        else:
            say({"stage": "plan", "text": "比对本机数据"})
            # --full 不读本机库；本机库坏了（读不出各表哈希）时不用 --full 也自动整库下载修好
            have, broken = (None, False) if full else readable_hashes(old_cat)
            pl = plan(mf, have, full=full or broken)
            _say_plan(say, pl)
            if pl["mode"] == "full":
                _assemble_full(mf, building, dl, say)
            else:
                try:
                    _assemble_tables(mf, pl, old_cat, building, dl, say)
                except _ReuseFailed as e:
                    # 下载的表都对，是本机旧库里没变的表坏了：清掉这次的半成品，改下整库再来一次（不用使用者手敲 --full）
                    logger.warning("%s，改下整库重试", e.message)
                    building.unlink(missing_ok=True)
                    shutil.rmtree(dl, ignore_errors=True)
                    pl = plan(mf, None, full=True)
                    pl["retried_full"] = True
                    _say_plan(say, pl, "本机旧数据有坏的表，改下整库")
                    _assemble_full(mf, building, dl, say)
            building.replace(cat)
        shutil.rmtree(dl, ignore_errors=True)
        mf_bytes = json.dumps({k: v for k, v in mf.items() if k != "_url"}, ensure_ascii=False, indent=2).encode()
        (target / "manifest.json").write_bytes(mf_bytes + b"\n")
        say({"stage": "game_db", "text": "重建主数据库"})
        master_db.build(cat, target / "game.db")
        say({"stage": "verify", "text": "用引擎打开新库试一次"})
        _smoke_open(target, commit)
        if (job := live_job()) is not None:  # 下载期间开了局：先不切，下次直接用组装好的
            raise UpdateError("job_running", "正在打局，打完再更新", job.get("summary", ""))
        if repair:  # 同一版重装：上一版还是原来记的那个
            previous = cur.get("previous") if cur else None
        else:
            previous = old_commit if old_cat is not None and old_cat.parent.parent == root else None
        _switch(root, target.name, commit, hashlib.sha256(mf_bytes + b"\n").hexdigest(), previous)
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

    keep = {target.name, *([previous, previous + REPAIR_SUFFIX] if previous else [])}
    removed = _cleanup(root, keep)  # 同一版重装时，换下来的坏目录也在这里删
    master_dir.apply_env()  # 本进程之后再读引擎（资料库同步等）用新目录
    after = _after_update(say)
    return {
        "updated": True,
        "from": old_commit,
        "to": commit,
        "short": commit[:7],
        "committed_at": mf.get("committed_at"),
        "mode": pl["mode"],
        "retried_full": bool(pl.get("retried_full")),
        "repaired": repair,
        "changed_tables": len(pl["changed"]),
        "total_tables": pl["total_tables"],
        "download_bytes": pl["download_bytes"],
        "seconds": round(time.time() - t0, 1),
        "removed_versions": removed,
        **after,
    }


def _say_plan(say: Progress, pl: dict, why: str = "") -> None:
    what = f"{len(pl['changed'])} 张表" if pl["mode"] == "tables" else "整库"
    text = f"{why + '：' if why else ''}要下载 {what}（约 {pl['download_bytes'] / (1 << 20):.1f} MB）"
    say({"stage": "plan", "mode": pl["mode"], "changed": len(pl["changed"]), "total": pl["total_tables"],
         "download_bytes": pl["download_bytes"], "text": text})  # fmt: skip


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


# ------------------------------------------------------------------ 安装脚本退回之后


def _committed_at(cat: Path | None) -> datetime | None:
    """这一版数据在上游的提交时间（版本目录里 manifest.json 的 committed_at）；没记、读不出返回 None。
    hiro data update 装的版本记着（发布时从 GitHub 查的，查不到也是空）；fetch_master.py 下到源码目录的那份一般没有。"""
    raw = (_read_json(cat.parent / "manifest.json") or {}).get("committed_at") if cat else None
    if not isinstance(raw, str) or not raw:
        return None
    try:
        t = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _home_keep_reason(home: Path) -> str | None:
    """安装脚本退回 fetch_master.py 之后，HIRO_HOME/master 指着的那份数据要不要留着用（#238 评审）。
    返回留下的理由；None = 挪开指针、改读源码目录里代码钉的那一版。

    hiro data update 失败不一定是 HIRO_HOME/master 的数据坏了（离线、这次的新数据要新版程序……），而 fetch_master.py 在
    源码目录已有钉的版本时不联网直接成功。无条件挪指针，会把在设置页更新到更新数据的使用者切回钉的旧版本。所以只有下面几种才挪：
    - 指针指的库不在、打不开、库里的提交号和指针对不上（坏了）；
    - 和源码目录那份是同一版（挪不挪数据都一样，按原来的做法改读源码目录）；
    - 日程依赖的表和这份程序记的对不上（这份程序用不了它）；
    - 两边都记着提交时间，HIRO_HOME/master 那份不比源码目录的新。
    分不清新旧（源码目录那份一般没记提交时间）时，只要库打得开、日程依赖的表对得上就留着：这份程序的日程校验能过，
    最坏是多用一阵稍旧但对得上的数据、等下次在设置页更新；反过来挪开，可能把能用的更新的数据悄悄降回旧版。选不降级的那边。"""
    cat = master_dir.catalog_path(home)
    cur = master_dir.read_pointer(home)
    if cat is None or cur is None:
        return None
    commit = _snapshot_commit(cat)
    if commit is None or commit != cur.get("commit"):
        return None
    src_cat = master_dir.catalog_path(master_dir.repo_master_dir())
    if src_cat is not None and _snapshot_commit(src_cat) == commit:
        return None
    want = program_tables()
    try:
        db = _ro(cat)
        try:
            got = table_hashes(db, list(want))
        finally:
            db.close()
    except (sqlite3.Error, ValueError, zlib.error):
        return None
    if any(got.get(t) != h for t, h in want.items()):
        return None
    home_at, src_at = _committed_at(cat), _committed_at(src_cat)
    if home_at is not None and src_at is not None:
        return "比代码钉的版本新、这份程序能用" if home_at > src_at else None
    return "这份程序能用、分不清和代码钉的版本谁新，不降级"


def use_source_data() -> tuple[str, str]:
    """安装脚本第 4 步退回 fetch_master.py 成功之后：该挪就把安装版改读源码目录里刚下载的数据（master_dir.retire_home_pointer）。
    返回 (结果, 说明)："moved"（挪到的文件名）/ "kept"（留下的理由，见 _home_keep_reason）/ "noop"（不是安装版、没有指针）。
    和 hiro data update 拿同一把 update.lock：设置页正在更新时不碰指针，抛 UpdateError("busy")；挪不动抛 OSError。"""
    from hiro.cli.lock import FileLock

    if master_dir.home_pointer() is None:
        return "noop", ""
    home = master_dir.home_master_dir()
    lock = FileLock(home / "update.lock")
    if not lock.acquire(blocking=False):
        raise UpdateError("busy", "正在更新游戏数据，这次不改安装版读哪份数据", "等它做完")
    try:
        if (why := _home_keep_reason(home)) is not None:
            short = str((master_dir.read_pointer(home) or {}).get("commit") or "")[:7]
            return "kept", f"{short}：{why}"
        moved = master_dir.retire_home_pointer()
        return ("moved", moved.name) if moved is not None else ("noop", "")
    finally:
        lock.release()


def main(argv: list[str] | None = None) -> int:
    """安装脚本第 4 步用：python -m hiro.state.master_update [--full]，进度写成白话。
    退出码：0 更新好了（或已是最新）；1 失败（安装脚本改走 fetch_master.py）；3 开发环境（不在这里更新）。

    python -m hiro.state.master_update --use-source-data：退回 fetch_master.py 成功之后调，安装版改读刚下载到源码目录的数据
    （见 use_source_data）。退出码 0 = 挪好了、留着更新的数据或不用挪，1 = 挪不动或正在更新游戏数据。"""
    import sys

    argv = sys.argv[1:] if argv is None else argv
    if "--use-source-data" in argv:
        try:
            what, detail = use_source_data()
        except UpdateError as e:
            print(f"  ⚠ {e.message}（{e.hint}）", flush=True)
            return 1
        except OSError as e:
            print(f"  ⚠ 安装版还会读 HIRO_HOME/master 里的旧数据（current.json 挪不动：{e}）", flush=True)
            return 1
        if what == "moved":
            print(
                f"  安装版改读刚下载的数据；原来的指针挪成 {detail}，以后在设置页更新游戏数据会重新启用 HIRO_HOME/master",
                flush=True,
            )
        elif what == "kept":
            print(f"  安装版继续用 HIRO_HOME/master 里的游戏数据 {detail}", flush=True)
        return 0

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
