"""偶像卡在某个模式里锁着的记录（N197，12-03 Mac 第 44 张【初志貫徹】雨夜燕 N.I.A PRO）。

第 1 步「次へ」持续灰（opening.step1，N188）时记下 (偶像卡, 模式范围)；下一次同一张卡开同一个模式，开局前准备（prepare_start）
在写编成之前就停下、写明原因，不再白写 11 分钟编成、再花几分钟在偶像一览里按名字找（锁着的卡发灰带锁图标，按图认不出）。
记录 TTL_DAYS 天后作废：锁可能因为玩家推进解开了。文件：HIRO_HOME/idol-locks.json。
按账号分开：卡锁不锁取决于账号进度，Mac 会在两个账号间切换，键里带当前账号的プロデューサーID（信息库 meta 表里的当前账号，
开局前就能读到、不用截图）。还没识别过账号（信息库里没有）时不记、不拦——宁可漏拦也不误拦别的账号的卡。
范围：hif（H.I.F 选拔 / 本战）、nia:<难度>、hajime:<难度>。偶像卡 id 去掉 skin- 前缀，和开局编成方案里的 idol_card_id 一致。"""

from __future__ import annotations

import contextlib
import json
import math
import os
import time
from pathlib import Path

TTL_DAYS = 3
FILE = "idol-locks.json"
FUTURE_SLACK_S = 60  # 时间戳比现在晚多少秒以内算时钟误差；再晚按坏记录处理


def path(home: Path | None = None) -> Path:
    if home is None:
        from hiro.cli.home import hiro_home

        home = hiro_home()
    return Path(home) / FILE


def card_key(idol: str) -> str:
    """i_card-skin-atbm-2-000 → i_card-atbm-2-000（开局编成方案里的 idol_card_id）。"""
    return idol.replace("i_card-skin-", "i_card-", 1)


def current_account(home: Path | None = None) -> str | None:
    """信息库（HIRO_HOME/hiro.db，hiro.cli.store）里当前账号的プロデューサーID；没有库、没识别过账号、库读不了都是 None。
    只读：库不存在不建，不走 open_store（它会建目录、补表）。"""
    return current_account_info(home)[0]


def current_account_info(home: Path | None = None) -> tuple[str | None, float | None]:
    """(当前账号的プロデューサーID, 换到这个账号的时间)；不知道的项为 None（同 current_account，只读、出错当作不知道）。"""
    p = Path(home if home is not None else _home()) / "hiro.db"
    if not p.is_file():
        return None, None
    try:
        from hiro.cli.store import Store

        st = Store(p)
        try:
            return st.current_account() or None, st.account_switched_at()
        finally:
            st.db.close()
    except Exception:  # noqa: BLE001  库坏了 / 被占用：当作不知道账号（不拦）
        return None, None


def trace_matches_account(trace_dir: Path, account: str | None, since: float | None) -> bool:
    """这段 trace 能不能当「当前账号」的上一段接着打（N205：换账号后续跑接了上一个账号的 trace）。
    不知道当前账号：都算（同原来）。trace 记了账号（run.json 的 account）：一致才算。
    没记账号的旧 trace：开局早于最近一次换账号（since）就不算，晚于或不知道换号时间算。"""
    if not account:
        return True
    import json

    try:
        run = json.loads((Path(trace_dir) / "run.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        run = {}
    if run.get("account"):
        return run["account"] == account
    started = run.get("started")
    if since is not None and isinstance(started, (int, float)):
        return started >= since
    return True


def _home() -> Path:
    from hiro.cli.home import hiro_home

    return hiro_home()


def key(idol: str, scope: str, account: str) -> str:
    """文件里的键：card_key(idol)|scope|账号（プロデューサーID）。"""
    return f"{card_key(idol)}|{scope}|{account}"


_DIFFICULTY_LABEL = {
    "regular": "レギュラー",
    "pro": "プロ",
    "master": "マスター",
    "legend": "レジェンド",
}  # 同 hiro.runtime.hajime / nia_sample 的 DIFFICULTY_WORDS 第一项；那边要拉进 cv2，这里只要显示名


def scope_label(scope: str) -> str:
    """范围 → 玩家看得懂的模式名：hif → H.I.F，nia:pro → N.I.A プロ，hajime:regular → 初 レギュラー。"""
    mode, _, diff = scope.partition(":")
    name = {"hif": "H.I.F", "nia": "N.I.A", "hajime": "初"}.get(mode, mode)
    return f"{name} {_DIFFICULTY_LABEL.get(diff, diff)}" if diff else name


def _load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_atomic(p: Path, data: dict) -> None:
    """同目录临时文件 + os.replace（同 master_update._write_json_atomic；那边要拉进模拟器，这里只要几行所以不引）。
    临时文件名带 pid，开局命令和别的进程同时写也不会写到同一个临时文件。写不成功不留临时文件、不动原文件。"""
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, p)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def record(idol: str, scope: str, *, home: Path | None = None, now: float | None = None) -> None:
    if (acct := current_account(home)) is None:  # 不知道是哪个账号：不记（记了会拦到别的账号）
        return
    p = path(home)
    data = _load(p)
    data[key(idol, scope, acct)] = {"at": time.time() if now is None else now}
    with contextlib.suppress(OSError):  # 记不下来不影响停机本身
        _write_atomic(p, data)


def clear(idol: str, scope: str, *, home: Path | None = None) -> None:
    """删掉这条记录（第 1 步认到第 2 步：卡其实能选，记录作废）。没有这条就不写文件。"""
    if (acct := current_account(home)) is None:
        return
    p = path(home)
    data = _load(p)
    if data.pop(key(idol, scope, acct), None) is None:
        return
    with contextlib.suppress(OSError):
        _write_atomic(p, data)


def locked(idol: str, scope: str, *, home: Path | None = None, now: float | None = None) -> float | None:
    """当前账号 TTL_DAYS 天内记过锁着：返回记下的时刻；过期、时间戳是未来（超过 60 秒）、不是有限数字都按没有记录。"""
    if (acct := current_account(home)) is None:  # 宁可漏拦不误拦
        return None
    row = _load(path(home)).get(key(idol, scope, acct))
    if not isinstance(row, dict):
        return None
    raw = row.get("at")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    try:
        t = float(raw)
    except (OverflowError, ValueError):
        return None
    if not math.isfinite(t):
        return None
    cur = time.time() if now is None else now
    age = cur - t  # 负数：记录时间在未来
    return t if -FUTURE_SLACK_S <= age < TTL_DAYS * 86400 else None


def scope_for(mode: str, difficulty: str | None) -> str | None:
    """开局命令的模式 → 范围；初 / N.I.A 不知道难度时 None（不查，免得误拦）。"""
    if mode == "hif":
        return "hif"
    return f"{mode}:{difficulty}" if mode in ("hajime", "nia") and difficulty else None
