"""主数据按表的文本格式和哈希（只用标准库）。日程校验、打包脚本（tools/assets/pack_master.py）、
bump_master.py、客户端更新（hiro data update）都调这里，保证几处算出来的哈希一样。

一张表的文本：按 ordinal 排序，每条记录一行 `["<row_id>",<variant>,<ordinal>,<payload 原文>]`，换行结尾。
payload 原文就是 catalog.sqlite 里 zlib.decompress(payload) 的字节，不重新序列化。表的哈希是这份文本（未压缩）的 SHA256。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import zlib
from collections.abc import Iterable, Iterator
from pathlib import Path

from .errors import Unsupported

TABLE_FORMAT = 1  # 表文本格式的版本；改了格式或哈希算法要加一，发布流程据此重发按表文件
META_KEY = "table_sha256"  # catalog.sqlite 的 metadata 里记各表哈希的那条
_LINE = re.compile(rb",(-?\d+),(-?\d+),")


def encode_row(row_id: str, variant: int, ordinal: int, payload: bytes) -> bytes:
    rid = json.dumps(row_id, ensure_ascii=False).encode()
    return b"[" + rid + b"," + str(int(variant)).encode() + b"," + str(int(ordinal)).encode() + b"," + payload + b"]\n"


def decode_line(line: bytes) -> tuple[str, int, int, bytes]:
    """一行 → (row_id, variant, ordinal, payload 原文)。payload 原样取出，不经 JSON 解析再序列化。"""
    line = line.rstrip(b"\n")
    if not line.startswith(b"[") or not line.endswith(b"]"):
        raise ValueError("表文件的行格式不对")
    text = line.decode()
    row_id, end = json.JSONDecoder().raw_decode(text, 1)
    if not isinstance(row_id, str):
        raise ValueError("表文件的 row_id 不是字符串")
    pos = len(text[:end].encode())
    m = _LINE.match(line, pos)
    if m is None:
        raise ValueError("表文件的 variant / ordinal 读不出来")
    return row_id, int(m.group(1)), int(m.group(2)), line[m.end() : -1]


def table_names(db: sqlite3.Connection) -> list[str]:
    return [r[0] for r in db.execute("SELECT DISTINCT table_name FROM records ORDER BY table_name")]


def table_lines(db: sqlite3.Connection, table: str) -> Iterator[bytes]:
    sql = "SELECT row_id, variant, ordinal, payload FROM records WHERE table_name=? ORDER BY ordinal"
    for row_id, variant, ordinal, payload in db.execute(sql, (table,)):
        yield encode_row(row_id, variant, ordinal, zlib.decompress(payload))


def digest_lines(lines: Iterable[bytes]) -> tuple[str, int, int]:
    """(sha256, 行数, 字节数)。"""
    h = hashlib.sha256()
    rows = size = 0
    for line in lines:
        h.update(line)
        rows += 1
        size += len(line)
    return h.hexdigest(), rows, size


def table_digest(db: sqlite3.Connection, table: str) -> tuple[str, int, int]:
    return digest_lines(table_lines(db, table))


def table_sha256(db: sqlite3.Connection, table: str) -> str:
    return table_digest(db, table)[0]


def compute_all(db: sqlite3.Connection) -> dict[str, str]:
    return {t: table_sha256(db, t) for t in table_names(db)}


def stored_hashes(db: sqlite3.Connection) -> dict[str, str] | None:
    """metadata 里记着的各表哈希；旧库没有这条返回 None。"""
    try:
        row = db.execute("SELECT value FROM metadata WHERE key=?", (META_KEY,)).fetchone()
    except sqlite3.Error:
        return None
    if not row:
        return None
    try:
        value = json.loads(row[0])
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def write_hashes(db: sqlite3.Connection, hashes: dict[str, str]) -> None:
    db.execute("INSERT OR REPLACE INTO metadata VALUES(?,?)", (META_KEY, json.dumps(dict(sorted(hashes.items())))))


def table_hashes(db: sqlite3.Connection, tables: Iterable[str] | None = None) -> dict[str, str]:
    """各表哈希：库里记着就用记着的（新构建 / 新组装的库都写），没有就当场从 records 算。tables=None 取全部。"""
    stored = stored_hashes(db)
    if tables is None:
        return stored if stored is not None else compute_all(db)
    out = {}
    for t in tables:
        if stored is not None and t in stored:
            out[t] = stored[t]
        else:
            out[t] = table_sha256(db, t)  # 库里没有这张表时就是空文本的哈希
    return out


def schedule_hint(directory: Path | None = None) -> str:
    """日程和主数据对不上时告诉人怎么办：数据在仓库目录里是开发环境，其余是安装版（数据在 HIRO_HOME/master）。"""
    repo = (Path(__file__).resolve().parents[1] / "data" / "master").resolve()
    here = Path(directory or os.environ.get("GAKUMAS_MASTER_DIR") or repo).resolve()
    if here == repo:
        return "开发环境：跑 python vendor/gakumas-player/scripts/fetch_master.py 换成代码钉的主数据版本"
    return "到初星助手的「设置 → 运行环境」更新游戏数据"


def check_master_tables(document: dict, catalog, label: str) -> None:
    """日程只认它依赖的几张表的内容（document['master_tables']：{表名: 哈希}），不再要求主数据提交号相等。
    有一张不等就 Unsupported。旧格式的日程（没有 master_tables）仍按提交号比。"""
    want = document.get("master_tables")
    if not want:
        if document.get("master_commit") != catalog.info["commit"]:
            raise Unsupported(f"{label}和主数据版本不一致（{schedule_hint(catalog.root)}）")
        return
    got = catalog.table_hashes(list(want))
    bad = sorted(t for t, h in want.items() if got.get(t) != h)
    if bad:
        raise Unsupported(f"{label}依赖的主数据表变了：{'、'.join(bad)}（{schedule_hint(catalog.root)}）")
