"""偶像一览里玩家实际看到的卡面缩略图（N304，12-09 Windows 第 66 张重跑）。

【白線】葛城リーリヤ 换了 '25ひな祭り 衣装，一览里的缩略图是衣装的画，和偶像卡图库（特训前后两张）都不像，按图认不出，
每次都掉进按名字挨个点开（idol_select.tap_and_read），选一次约 6 分钟。按名字认出目标时把那一格的描述子（hiro.vision.idols.descriptor）
记在这里，之后按图找时连同记下的一起比（idol_select.find_on_page），按名字找时记下的别的卡也当「认得出、不是目标」不点。

文件：HIRO_HOME/learned-idol-thumbs.json，{"accounts": {账号: {卡号: {"desc": float32 的 base64, "at": 时刻}}}}。
衣装是账号自己的：按当前账号的プロデューサーID 分开（同 idol_locks）；还没识别过账号时记在空串名下。
卡号是 idol_select.card_key（kllj-3-000）。文件没有、读不了、条目坏了（长度不对 / 不是有限数）都当没有，不影响原来的找法。"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import time
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

FILE = "learned-idol-thumbs.json"


def path(home: Path | None = None) -> Path:
    return Path(home if home is not None else _home()) / FILE


def _home() -> Path:
    from hiro.cli.home import hiro_home

    return hiro_home()


def _account(home: Path | None) -> str:
    from hiro.state import idol_locks

    return idol_locks.current_account(home) or ""


def _decode(raw, dim: int) -> np.ndarray | None:
    if not isinstance(raw, dict) or not isinstance(raw.get("desc"), str):
        return None
    try:
        v = np.frombuffer(base64.b64decode(raw["desc"], validate=True), np.float32)
    except (binascii.Error, ValueError):
        return None
    return v.copy() if v.size == dim and np.isfinite(v).all() else None


def _encode(v: np.ndarray) -> str:
    return base64.b64encode(np.asarray(v, np.float32).tobytes()).decode("ascii")


def _read(p: Path) -> dict:
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _read_for_write(p: Path) -> dict:
    """写之前重读：文件不存在 / 内容坏了当空表（首次学习照常建文件）；别的读取错误（OSError）抛出，调用方不覆盖。"""
    try:
        text = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    try:
        data = json.loads(text)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


class LearnedThumbs:
    """一个账号记下的缩略图。file 为 None 时只在内存里（测试、数据目录不可用）。"""

    def __init__(self, *, dim: int, account: str = "", entries: dict[str, np.ndarray] | None = None,
                 file: Path | None = None) -> None:  # fmt: skip
        self.dim, self.account, self.file = dim, account, file
        self.entries: dict[str, np.ndarray] = dict(entries or {})

    def has(self, card: str) -> bool:
        return card in self.entries

    def get(self, card: str) -> np.ndarray | None:
        return self.entries.get(card)

    def table(self) -> tuple[tuple[str, ...], np.ndarray] | None:
        """给 hiro.vision.idols.query / query_margin 的 extra：键起成图库文件名的样子（i_card-skin-<卡号>_learned.png），
        card_key / idols._card 和图库里同一张卡的图算同一张。没有条目时 None。"""
        if not self.entries:
            return None
        cards = sorted(self.entries)
        return tuple(f"i_card-skin-{c}_learned.png" for c in cards), np.stack([self.entries[c] for c in cards])

    def learn(self, card: str, desc: np.ndarray) -> None:
        """记下（同一张卡只留最新的一份：换了衣装就覆盖）。写文件前重读一遍，保留别的进程 / 别的账号写的条目；写不了只记日志。"""
        v = np.asarray(desc, np.float32).ravel()
        if v.size != self.dim or not np.isfinite(v).all():
            return
        self.entries[card] = v.copy()
        if self.file is None:
            return
        from hiro.state.idol_locks import _write_atomic

        try:
            data = _read_for_write(self.file)
        except OSError as e:
            # 读不了（被占用等暂时性错误）：只记在内存里，不拿空表覆盖文件里别的账号 / 别的卡（#534 CodeRabbit）
            logger.info("偶像卡缩略图文件这次读不了，%s 只记在内存里：%s", card, e)
            return
        accounts = data.get("accounts")
        if not isinstance(accounts, dict):
            accounts = {}
        mine = accounts.get(self.account)
        if not isinstance(mine, dict):
            mine = {}
        mine[card] = {"desc": _encode(v), "at": time.time()}
        accounts[self.account] = mine
        data["accounts"] = accounts
        try:
            _write_atomic(self.file, data)
        except OSError as e:
            logger.info("记不下偶像卡缩略图 %s：%s", card, e)


def load(home: Path | None = None, *, dim: int) -> LearnedThumbs:
    """当前账号记下的缩略图；数据目录拿不到时给只在内存里的空表。"""
    try:
        p = path(home)
        account = _account(home)
    except Exception as e:  # noqa: BLE001  数据目录 / 信息库不可用：不学、不用，照原来的找法
        logger.info("偶像卡缩略图记录不可用：%s", e)
        return LearnedThumbs(dim=dim)
    accounts = _read(p).get("accounts")
    mine = accounts.get(account) if isinstance(accounts, dict) else None
    entries = {}
    if isinstance(mine, dict):
        for card, raw in mine.items():
            if isinstance(card, str) and (v := _decode(raw, dim)) is not None:
                entries[card] = v
    return LearnedThumbs(dim=dim, account=account, entries=entries, file=p)
