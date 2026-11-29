"""把构建好的模拟器主数据 catalog.sqlite 打成数据包，供 GitHub Release 分发（master-<commit12>）。

一个 Release 里放：
- master-<commit12>.sqlite.gz：整库压缩包（#209，约 38 MB；安装脚本的 fetch_master.py 和 hiro data update 的整库模式用）；
- t.<表名>.<sha16>.jsonl.gz：每张表一个文件（hiro data update 按表更新只下载变了的；格式和哈希见 gakumas_exam.tables）；
- manifest.json：两者的清单（下面的字段）；旧字段 file / sha256 / sqlite_sha256 等保留给 fetch_master.py 用。

相比在玩家电脑上逐个下载 309 个 YAML（~216 MB）再花 1–2 分钟用 PyYAML 建库，按表全部文件约 6 MB，整库约 38 MB。

用法：
    python tools/assets/pack_master.py [--commit <40位>] --out dist/ [--committed-at <ISO 时间>]
    # 已发过整库、还没有按表文件的 Release：用它原来的 manifest，只补按表文件和新 manifest（不重打整库）
    python tools/assets/pack_master.py --commit <40位> --out dist/ --existing-manifest old-manifest.json
    # 最新版本指针（固定 Release master-latest 里的 master-latest.json）
    python tools/assets/pack_master.py --commit <40位> --latest dist/master-latest.json --manifest-url <url>
    # 这一版的 Release 发到哪一步了（CI 用）：打印 new / supplement / done
    python tools/assets/pack_master.py --release-state manifest.json --assets assets.json

发布时 manifest.json 最后单独上传：清单在，就说明它列的文件先传过了；release_state 还会逐个核对文件在不在、大小对不对。
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import shutil
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MASTER_ROOT = ROOT / "vendor" / "gakumas-player" / "data" / "master"
EPOCH = 1795564800
for _p in (ROOT / "vendor" / "gakumas-player", ROOT / "src"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from gakumas_exam.tables import TABLE_FORMAT, table_lines, table_names  # noqa: E402  # pyright: ignore[reportMissingImports]

SCHEMA = "hiro.master.v1"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def resolve_commit(commit: str | None = None, master_root: Path = MASTER_ROOT) -> str:
    if commit:
        return commit.strip()
    cur = master_root / "current.json"
    if not cur.is_file():
        raise FileNotFoundError(f"找不到 {cur}，请先构建主数据或传 --commit")
    return str(json.loads(cur.read_text(encoding="utf-8"))["commit"])


def requires_hiro() -> str:
    from hiro.version import MASTER_REQUIRES_HIRO

    return MASTER_REQUIRES_HIRO


def _gz_open(path: Path):
    raw = path.open("wb")
    return raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw, compresslevel=6, mtime=EPOCH)


def pack_tables(db: sqlite3.Connection, out_dir: Path) -> dict:
    """每张表导出一个确定性的 .jsonl.gz（同一份库导两次逐字节相同），返回 manifest 的 tables。"""
    tables = {}
    for t in table_names(db):
        h = hashlib.sha256()
        rows = size = 0
        tmp = out_dir / f".{t}.part"
        raw, gz = _gz_open(tmp)
        with raw, gz:
            for line in table_lines(db, t):
                h.update(line)
                gz.write(line)
                rows += 1
                size += len(line)
        sha = h.hexdigest()
        asset = f"t.{t}.{sha[:16]}.jsonl.gz"
        tmp.replace(out_dir / asset)
        tables[t] = {
            "sha256": sha,
            "rows": rows,
            "bytes": size,
            "gz_bytes": (out_dir / asset).stat().st_size,
            "asset": asset,
        }
    return tables


def pack(
    commit: str,
    out_dir: Path,
    *,
    master_root: Path = MASTER_ROOT,
    existing: dict | None = None,
    committed_at: str | None = None,
) -> dict:
    """master_root/<commit>/catalog.sqlite → out_dir 里的整库压缩包（existing 给了就不重打）、按表文件和 manifest.json。"""
    snap = master_root / commit
    sqlite_path = snap / "catalog.sqlite"
    if not sqlite_path.is_file():
        raise FileNotFoundError(f"找不到 {sqlite_path}")
    short = commit[:12]
    tag = f"master-{short}"
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    sqlite_sha = sha256_file(sqlite_path)

    if existing is not None:
        # 补传：整库文件沿用 Release 里已有的那份，必须就是从它解出来的这份库
        if existing.get("commit") != commit or existing.get("sqlite_sha256") != sqlite_sha:
            raise ValueError("--existing-manifest 和这份 catalog.sqlite 对不上（提交号或库的 SHA256 不同）")
        asset, gz_sha, gz_bytes = existing["file"], existing["sha256"], int(existing["bytes"])
        manifest_sha = existing.get("manifest_sha256", "")
    else:
        asset = f"{tag}.sqlite.gz"
        out = out_dir / asset
        tmp = out.with_suffix(".gz.part")
        raw, gz = _gz_open(tmp)
        with sqlite_path.open("rb") as src, raw, gz:
            shutil.copyfileobj(src, gz, length=1 << 20)
        tmp.replace(out)
        gz_sha, gz_bytes = sha256_file(out), out.stat().st_size
        mf_path = snap / "manifest.json"
        manifest_sha = sha256_file(mf_path) if mf_path.is_file() else ""

    db = sqlite3.connect(f"file:{sqlite_path.resolve()}?mode=ro", uri=True)
    try:
        snapshot = json.loads(db.execute("SELECT value FROM metadata WHERE key='snapshot'").fetchone()[0])
        if snapshot.get("commit") != commit:
            raise ValueError(f"catalog.sqlite 里的提交号是 {snapshot.get('commit')}，不是 {commit}")
        tables = pack_tables(db, out_dir)
    finally:
        db.close()

    meta = {
        "schema": SCHEMA,
        "tag": tag,
        "commit": commit,
        "committed_at": committed_at,
        # 以下几项是 #209 的整库字段（fetch_master.py 读）
        "file": asset,
        "sha256": gz_sha,
        "bytes": gz_bytes,
        "sqlite_sha256": sqlite_sha,
        "sqlite_bytes": sqlite_path.stat().st_size,
        "manifest_sha256": manifest_sha,
        # 按表更新（hiro data update）
        "snapshot": snapshot,
        "tables_format": TABLE_FORMAT,
        "tables": tables,
        "full": {"asset": asset, "sha256": gz_sha, "bytes": gz_bytes},
        "requires": {"hiro": requires_hiro()},
    }
    (out_dir / "manifest.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return meta


def release_state(manifest: dict | None, assets: dict[str, int]) -> str:
    """Release 里已有的清单（没有为 None）和文件（{文件名: 字节数}）→ 这一版发到哪一步了：
    - new：没有清单，或清单里的整库文件不在 / 大小不对（上次传到一半）：从 YAML 重新建库、全部重传，清单最后传；
    - supplement：整库在，按表文件缺了、大小不对，或表格式 / 版本要求和代码不一致：用已发的整库补传按表文件和新清单；
    - done：清单列的每个文件都在、大小对得上，表格式和版本要求也和代码一致。"""
    if not manifest:
        return "new"
    full = manifest.get("full") or {"asset": manifest.get("file"), "bytes": manifest.get("bytes")}
    if not full.get("asset") or assets.get(str(full["asset"])) != full.get("bytes"):
        return "new"
    tables = manifest.get("tables")
    if (
        not isinstance(tables, dict)
        or not tables
        or manifest.get("tables_format") != TABLE_FORMAT
        or (manifest.get("requires") or {}).get("hiro") != requires_hiro()
    ):
        return "supplement"
    for e in tables.values():
        if not isinstance(e, dict) or assets.get(str(e.get("asset"))) != e.get("gz_bytes"):
            return "supplement"
    return "done"


def write_latest(commit: str, out: Path, manifest_url: str, published_at: str | None = None) -> dict:
    ptr = {
        "commit": commit,
        "manifest_url": manifest_url,
        "published_at": published_at or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(ptr, indent=2) + "\n", encoding="utf-8")
    return ptr


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--commit", default=None, help="主数据 40 位 commit（默认读 current.json）")
    ap.add_argument(
        "--out", help="输出目录（整库 master-<commit12>.sqlite.gz、按表文件 t.*.jsonl.gz 与 manifest.json）"
    )
    ap.add_argument(
        "--master-root", default=str(MASTER_ROOT), help="主数据目录（默认仓库的 vendor/gakumas-player/data/master）"
    )
    ap.add_argument("--existing-manifest", help="Release 里已有的 manifest.json：沿用它的整库文件，只补按表文件")
    ap.add_argument("--committed-at", default=None, help="上游提交时间（ISO 8601），写进 manifest")
    ap.add_argument("--latest", help="写最新版本指针 master-latest.json 到这个路径（要同时给 --manifest-url）")
    ap.add_argument("--manifest-url", help="最新版本 manifest.json 的下载地址")
    ap.add_argument(
        "--release-state", metavar="MANIFEST", help="Release 里已有的 manifest.json（文件不存在 = 没有清单）"
    )
    ap.add_argument("--assets", help="Release 里已有的文件 {文件名: 字节数}（JSON 文件，和 --release-state 一起用）")
    args = ap.parse_args(argv)
    if args.release_state:
        if not args.assets:
            ap.error("--release-state 要同时给 --assets")
        mf_path = Path(args.release_state)
        manifest = json.loads(mf_path.read_text(encoding="utf-8")) if mf_path.is_file() else None
        assets = json.loads(Path(args.assets).read_text(encoding="utf-8")) or {}
        print(release_state(manifest, assets))
        return 0
    master_root = Path(args.master_root)
    commit = resolve_commit(args.commit, master_root)
    if args.latest:
        if not args.manifest_url:
            ap.error("--latest 要同时给 --manifest-url")
        print(json.dumps(write_latest(commit, Path(args.latest), args.manifest_url), ensure_ascii=False))
        return 0
    if not args.out:
        ap.error("要给 --out")
    existing = json.loads(Path(args.existing_manifest).read_text(encoding="utf-8")) if args.existing_manifest else None
    meta = pack(commit, Path(args.out), master_root=master_root, existing=existing, committed_at=args.committed_at)
    brief = {k: v for k, v in meta.items() if k not in ("tables", "snapshot")}
    brief["tables"] = len(meta["tables"])
    brief["tables_gz_bytes"] = sum(t["gz_bytes"] for t in meta["tables"].values())
    print(json.dumps(brief, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
