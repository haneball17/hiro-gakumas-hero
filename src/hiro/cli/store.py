"""本机信息库（HIRO_HOME/hiro.db）：每次扫描存一份快照，查询取最新一份，旧的留着看变化。

表：snapshots（一次扫描：类别、时间、来源、是否扫全）+ rows（这次扫到的每一条，JSON）。
类别：account（PLv / AP / ジュエル / プロデューサーID，一行）、idols、supports、memories、affection。

按账号分开（11-25：Mac 在两个游戏账号之间切换，切号后查到的还是上一个账号的库存）：每份快照记上当时的账号
（プロデューサーID，snapshots.account），查询只看当前账号的。当前账号记在 meta 表，读首页数值读到新的
プロデューサーID 时切过去（switch_account）。还没识别过账号时（current_account 为 None）照旧不分账号；
识别过之后，旧的不带账号的快照不再采用（不知道是谁的，重扫）。
"""

from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime
from pathlib import Path

KINDS = ("account", "idols", "supports", "memories", "affection", "game_settings", "formations")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL,
  scanned_at TEXT NOT NULL,
  source TEXT NOT NULL,
  complete INTEGER,
  count INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS rows (
  snapshot_id INTEGER NOT NULL REFERENCES snapshots(id),
  idx INTEGER NOT NULL,
  data TEXT NOT NULL,
  PRIMARY KEY (snapshot_id, idx)
);
CREATE INDEX IF NOT EXISTS snapshots_kind ON snapshots(kind, id);
CREATE TABLE IF NOT EXISTS raw (
  snapshot_id INTEGER PRIMARY KEY REFERENCES snapshots(id),
  data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS memory_slices (
  account TEXT NOT NULL,
  slice TEXT NOT NULL,
  idx INTEGER NOT NULL,
  data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS memory_slices_key ON memory_slices(account, slice);
CREATE TABLE IF NOT EXISTS slice_coverage (
  account TEXT NOT NULL,
  slice TEXT NOT NULL,
  scanned_at TEXT NOT NULL,
  full_at TEXT,
  mode TEXT NOT NULL,
  complete INTEGER,
  context TEXT,
  read INTEGER NOT NULL,
  added INTEGER NOT NULL,
  PRIMARY KEY (account, slice)
);
CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY,
  value TEXT
);
"""


def _same_context(a: dict, b: dict) -> bool:
    """两次回忆读数是不是同一个编成上下文（属性的偏移一样，签名才对得上）：都从空编成读（偏移 0）；
    或者都带偏移、而且模式、编成号、其余几格的卡都一样（#116 第三轮审查）。"""
    if bool(a.get("empty")) != bool(b.get("empty")):
        return False
    if a.get("empty"):
        return True
    return all(a.get(k) == b.get(k) for k in ("mode", "formation_set", "cards"))


def _at_slot(e: dict, i: int) -> dict:
    """回忆记录放到列表第 i 格（每行 3 格）。"""
    return {**e, "slot": i, "cell": [i // 3, i % 3]}


def _unshift(e: dict, off: dict) -> dict:
    """属性扣掉偏移（N315），原来读到的留在 stats_read。"""
    stats = e.get("stats") or {}
    out = {k: v - int(off.get(k) or 0) if isinstance(v, int | float) else v for k, v in stats.items()}
    return {**e, "stats": out, "stats_read": stats}


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.executescript(_SCHEMA)
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(snapshots)")}
        if "account" not in cols:  # 旧库：补列，原有快照的账号是 NULL（不知道是谁的）
            with self.db:
                self.db.execute("ALTER TABLE snapshots ADD COLUMN account TEXT")
        if "resume" not in {r[1] for r in self.db.execute("PRAGMA table_info(slice_coverage)")}:
            with self.db:  # #454：全读中途停了，这一片读到哪（续读用）；旧库补列，原有的是 NULL（没有续读点）
                self.db.execute("ALTER TABLE slice_coverage ADD COLUMN resume TEXT")

    def current_account(self) -> str | None:
        row = self.db.execute("SELECT value FROM meta WHERE key='account'").fetchone()
        return row[0] if row else None

    def switch_account(self, producer_id: str) -> bool:
        """当前账号切到 producer_id；返回是否真的换了账号。从一个账号换到另一个时记下切换时刻（N205：续打不接切换前的局）。"""
        prev = self.current_account()
        changed = producer_id != prev
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('account', ?)", (producer_id,))
            if changed and prev is not None:
                self.db.execute(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES ('account_switched_at', ?)", (str(time.time()),)
                )
        return changed

    def account_switched_at(self) -> float | None:
        """最近一次从一个账号换到另一个账号的时刻（epoch 秒）；没换过 None。"""
        row = self.db.execute("SELECT value FROM meta WHERE key='account_switched_at'").fetchone()
        try:
            return float(row[0]) if row else None
        except (TypeError, ValueError):
            return None

    def _scope(self) -> tuple[str, tuple]:
        """查询条件：识别过账号就只看它的快照；没识别过不限。"""
        acc = self.current_account()
        return ("", ()) if acc is None else (" AND account=?", (acc,))

    def save_snapshot(
        self,
        kind: str,
        rows: list[dict],
        source: str,
        *,
        scanned_at: str | None = None,
        complete: bool | None = None,
        raw: dict | list | None = None,
    ) -> int:
        """raw：扫描工具的原始输出（编成方案要用原格式的库存），原样另存一份。"""
        if kind not in KINDS:
            raise ValueError(f"未知类别 {kind}")
        with self.db:
            cur = self.db.execute(
                "INSERT INTO snapshots(kind, scanned_at, source, complete, count, account) VALUES (?,?,?,?,?,?)",
                (
                    kind,
                    scanned_at or now(),
                    source,
                    None if complete is None else int(complete),
                    len(rows),
                    self.current_account(),
                ),
            )
            sid = cur.lastrowid
            self.db.executemany(
                "INSERT INTO rows(snapshot_id, idx, data) VALUES (?,?,?)",
                [(sid, i, json.dumps(r, ensure_ascii=False)) for i, r in enumerate(rows)],
            )
            if raw is not None:
                self.db.execute(
                    "INSERT INTO raw(snapshot_id, data) VALUES (?,?)", (sid, json.dumps(raw, ensure_ascii=False))
                )
        return sid

    def _meta(self, row) -> dict:
        sid, scanned_at, source, complete, count = row
        return {
            "snapshot": sid,
            "scanned_at": scanned_at,
            "source": source,
            "complete": None if complete is None else bool(complete),
            "count": count,
        }

    def latest(self, kind: str) -> tuple[dict | None, list[dict]]:
        where, args = self._scope()
        row = self.db.execute(
            f"SELECT id, scanned_at, source, complete, count FROM snapshots WHERE kind=?{where} ORDER BY id DESC LIMIT 1",
            (kind, *args),
        ).fetchone()
        if row is None:
            return None, []
        rows = [
            json.loads(d)
            for (d,) in self.db.execute("SELECT data FROM rows WHERE snapshot_id=? ORDER BY idx", (row[0],))
        ]
        return self._meta(row), rows

    # ------------------------------------------------------------ 开放档案（低等级账号设计 4.1）
    def _unlocks_key(self) -> str:
        return f"unlocks:{self.current_account() or ''}"

    def unlocks(self) -> dict:
        """当前账号的开放档案（hiro.state.unlocks）；没有时是空档案。"""
        from hiro.state import unlocks as u

        row = self.db.execute("SELECT value FROM meta WHERE key=?", (self._unlocks_key(),)).fetchone()
        try:
            return json.loads(row[0]) if row else u.empty()
        except ValueError:
            return u.empty()

    def save_unlocks(self, partial: dict) -> dict:
        """按 hiro.state.unlocks.merge 合并进当前账号的档案，记读取时间；返回合并后的档案。"""
        from hiro.state import unlocks as u

        old = self.unlocks()
        arch = u.merge(old, partial)
        arch["checked_at"] = now()
        opened = [
            m
            for m in arch["modes"]
            if u.state_of(old, f"modes.{m}") == u.LOCKED and u.state_of(arch, f"modes.{m}") == u.OPEN
        ]
        with self.db:
            for m in opened:  # 模式刚解锁：之前因锁住跳过（记成全读 0 份）的片重新算没扫过（#371 CodeRabbit）
                for sl, ctx in self.db.execute(
                    "SELECT slice, context FROM slice_coverage WHERE account=? AND slice LIKE ?",
                    (self._acc(), f"%:{m}"),
                ).fetchall():
                    if json.loads(ctx or "{}").get("locked_skip"):
                        self.db.execute("DELETE FROM slice_coverage WHERE account=? AND slice=?", (self._acc(), sl))
            self.db.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                (self._unlocks_key(), json.dumps(arch, ensure_ascii=False)),
            )
        return arch

    # ------------------------------------------------------------ 回忆分片（设计 5.1 / D16 / D18）
    def _acc(self) -> str:
        return self.current_account() or ""

    def slice_entries(self, slice_key: str) -> list[dict]:
        return [
            json.loads(d)
            for (d,) in self.db.execute(
                "SELECT data FROM memory_slices WHERE account=? AND slice=? ORDER BY idx", (self._acc(), slice_key)
            )
        ]

    def save_slice(
        self,
        slice_key: str,
        entries: list[dict],
        *,
        mode: str,
        complete: bool,
        context: dict | None = None,
        scanned_at: str | None = None,
    ) -> dict:
        """存一片的扫描结果（扫描原始条目）。mode=full 且 complete：整片替换成这次读到的（卖掉、删掉的不在了）；
        全读中途停了：已有数据时只记断点、不动原来的回忆，第一次读时先存下读到的；
        增量补扫：只追加第一份资料库里已有的（按 memory_sig.KnownSet 认，先按这批读数估出属性偏移）之前的，追加的属性换算成库里的读法；
        没读完又一份已知的都没认出时不追加（N315）。返回 {read, added}。"""
        from hiro.produce.memory_sig import KnownSet

        acc, at = self._acc(), scanned_at or now()
        old = self.slice_entries(slice_key)
        replace = mode == "full" and complete
        prev = self.slice_coverage().get(slice_key) or {}
        same_ctx = _same_context(prev.get("context") or {}, context or {})
        # N315（12-10 Windows 账号 1）：同一份回忆在不同次扫描里读到的属性差一个常数偏移（选中的支援卡编成的平加成，N312），
        # 回忆编成空着、同一个编成号也会变，精确比一份都认不出（KnownSet 先估偏移再认）。读到一半预算到了（开局前补扫 --budget-s 180），估了偏移还是一份已知的都没有：
        # 没法区分新入手和读法变了，追加会整片重复入库、旧格子整体下移（找不到格子）。按上下文不同处理：不追加，只记没读完，下次全读
        # 估不出偏移（片里混着两种偏移：旧版续读拼的，N315 审查）也一样：按多数票会把少数派的旧回忆当新的追加。不追加、记没读完，
        # 下次全读整片换掉（自愈）
        known = KnownSet(old).fit(entries)
        lost = (
            not replace and old and mode != "full" and (known.offset is None or not any(known.take(e) for e in entries))
        )
        if not replace and old and (not same_ctx or lost):
            # 编成上下文不同（一个从空编成读、一个带偏移）又不是完整全读：签名对不上，合并会重复入库。不合并，旧数据和上下文不动，
            # 只标最近一次没读完（complete=0：下次全读），完整全读时间保留，原来的数据照样能用（#116 第二轮 / 第三轮审查）
            with self.db:
                self.db.execute(
                    "UPDATE slice_coverage SET scanned_at=?, mode=?, complete=0, read=?, added=0, resume=NULL"
                    " WHERE account=? AND slice=?",
                    (at, mode, len(entries), acc, slice_key),
                )
            return {"read": len(entries), "added": 0}
        # #454（12-08 Windows 实机）：已有数据的片，这次全读读到一半停了：库里原来的回忆不动、不追加，只记断点和「没读完」，
        # 读完整片再一次替换。追加「库里认不出的」会把同一份回忆存两条：两次 OCR 读法不同（截断位置、ポーナス / ボーナス）
        # 签名对不上（sense:nia 停后 133 → 153 行，十几对重复），续扫读完前自动编成可能选到重复的那份。
        # 库里还没有这一片（第一次读）时照旧先存下读到的。
        if mode == "full" and not complete and old:
            resume = entries if any(e.get("cell") for e in entries) else None
            with self.db:
                self.db.execute(
                    "UPDATE slice_coverage SET scanned_at=?, mode=?, complete=0, read=?, added=0, resume=?"
                    " WHERE account=? AND slice=?",
                    (at, mode, len(entries), None if resume is None else json.dumps(resume, ensure_ascii=False),
                     acc, slice_key),
                )  # fmt: skip
            return {"read": len(entries), "added": 0}
        shift = None
        if replace:
            known = KnownSet(old).fit(entries)
            added = sum(not known.take(e) for e in entries)
            keep = [dict(e, slice=slice_key) for e in entries]
        else:
            known = KnownSet(old).fit(entries)
            hit = [known.take(e) for e in entries]
            if mode != "full" and any(hit):
                # 增量补扫（N315 审查）：入手排序下新回忆都在最上面，只追加第一份已知之前的。已知之后又认不出的是旧回忆换了读法
                # （OCR 出入、偏移），追加就是重复入库
                picked = entries[: hit.index(True)]
            else:
                picked = [e for e, h in zip(entries, hit) if not h]
            off = known.offset or {}
            if old and any(off.values()):
                # N315：这次读数整体差一个偏移，追加的换算成库里的读法（片里不混两种偏移，N316），片的上下文照旧
                shift = off
                picked = [_unshift(e, off) for e in picked]
            new = [dict(e, slice=slice_key) for e in picked]
            # 入手排序下新回忆在最上面，旧的整体往后挪：新的放前面、整片重算格子位置（终审 C1：写编成按行 / 列找）
            added, keep = len(new), [_at_slot(e, i) for i, e in enumerate(new + old)]
        # #454：全读中途停了（预算到、任务被停）：记下这次全读读到的（带原来的格子位置），下次从这里接着读；
        # 读完整了 / 增量补扫不留续读点
        resume = entries if mode == "full" and not complete and any(e.get("cell") for e in entries) else None
        with self.db:
            self.db.execute("DELETE FROM memory_slices WHERE account=? AND slice=?", (acc, slice_key))
            self.db.executemany(
                "INSERT INTO memory_slices(account, slice, idx, data) VALUES (?,?,?,?)",
                [(acc, slice_key, i, json.dumps(e, ensure_ascii=False)) for i, e in enumerate(keep)],
            )
            self.db.execute(
                "INSERT OR REPLACE INTO slice_coverage(account, slice, scanned_at, full_at, mode, complete, context, read,"
                " added, resume) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (acc, slice_key, at, at if replace else prev.get("full_at"), mode, int(complete),
                 json.dumps((prev.get("context") if shift else context) or {}, ensure_ascii=False), len(entries), added,
                 None if resume is None else json.dumps(resume, ensure_ascii=False)),
            )  # fmt: skip
        return {"read": len(entries), "added": added}

    def slice_resume(self, slice_key: str) -> dict | None:
        """这一片上次全读没读完时读到哪（#454）：{"row": 最后读到的行号, "entries": 那次全读读到的（原来的格子位置）}；没有 None。"""
        row = self.db.execute(
            "SELECT resume FROM slice_coverage WHERE account=? AND slice=?", (self._acc(), slice_key)
        ).fetchone()
        if not row or not row[0]:
            return None
        try:
            entries = json.loads(row[0])
        except ValueError:
            return None
        rows = [e["cell"][0] for e in entries if isinstance(e, dict) and e.get("cell")]
        return {"row": max(rows), "entries": entries} if rows else None

    def slice_coverage(self) -> dict[str, dict]:
        """当前账号每一片的最近一次扫描：{片: {scanned_at, full_at（最近一次完整全读）, mode, complete, context, read, added, count}}。"""
        out = {}
        for sl, at, full_at, mode, complete, ctx, read, added in self.db.execute(
            "SELECT slice, scanned_at, full_at, mode, complete, context, read, added FROM slice_coverage WHERE account=?",
            (self._acc(),),
        ):
            count = self.db.execute(
                "SELECT COUNT(*) FROM memory_slices WHERE account=? AND slice=?", (self._acc(), sl)
            ).fetchone()[0]
            out[sl] = {"scanned_at": at, "full_at": full_at, "mode": mode, "complete": bool(complete),
                       "context": json.loads(ctx or "{}"), "read": read, "added": added, "count": count}  # fmt: skip
        return out

    def slice_summary(self) -> dict:
        """片覆盖摘要（资料库界面用，设计 5.8）：12 片里完整全读过几片、最旧的一次扫描时间、最近一次没扫完的片（待补）。"""
        from hiro.state.memory_slices import SLICES

        cov = self.slice_coverage()
        return {
            "done": sum(1 for k in SLICES if (cov.get(k) or {}).get("full_at")),
            "total": len(SLICES),
            "oldest": min((v["scanned_at"] for v in cov.values()), default=None),
            "pending": sorted(k for k, v in cov.items() if not v["complete"]),
        }

    def memories_for_plan(self, plan: str | None) -> dict | None:
        """出编成方案用的回忆库存（扫描原始格式 {entries, complete, scanned_at, source}）。
        D16：这局要的片（slices_for_plan）都完整全读过，就用片数据合并（每条带 slice）；否则整套用旧的整表扫描快照，不混用。"""
        from hiro.state.memory_slices import slices_for_plan

        need = slices_for_plan(plan)
        cov = self.slice_coverage()
        whole_meta, _ = self.latest("memories")
        whole_at = (whole_meta or {}).get("scanned_at")
        # 整表快照比这几片都新（比如按片扫描失败后改用整表扫描，N43 / #173 review）：用整表，旧片不遮住新整表
        if all((cov.get(k) or {}).get("full_at") for k in need) and (
            whole_at is None
            or min(cov[k]["full_at"] for k in need) >= whole_at  # full_at 只在完整全读时更新（#173 review）
        ):
            entries = [e for k in need for e in self.slice_entries(k)]
            return {"entries": entries, "complete": True, "source": "slices",
                    "scanned_at": min(cov[k]["scanned_at"] for k in need), "slices": need}  # fmt: skip
        return self.latest_raw("memories")

    def latest_raw(self, kind: str):
        """最新一次带原始输出的快照的原始输出；没有返回 None。"""
        where, args = self._scope()
        row = self.db.execute(
            "SELECT r.data FROM raw r JOIN snapshots s ON s.id = r.snapshot_id"
            f" WHERE s.kind=?{where.replace('account', 's.account')} ORDER BY s.id DESC LIMIT 1",
            (kind, *args),
        ).fetchone()
        return json.loads(row[0]) if row else None

    def history(self, kind: str) -> list[dict]:
        return [
            self._meta(r)
            for r in self.db.execute(
                f"SELECT id, scanned_at, source, complete, count FROM snapshots WHERE kind=?{self._scope()[0]} ORDER BY id DESC",
                (kind, *self._scope()[1]),
            )
        ]


def open_store() -> Store:
    from hiro.cli.home import ensure_home

    return Store(ensure_home() / "hiro.db")
