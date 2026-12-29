"""公开仓库里不能出现真实的游戏 P-ID（プロデューサーID）。

真实 ID 以前被写回过测试好几次，所以每次跑测试都扫一遍。仓库里不留真实 ID 的任何痕迹：明文和哈希都不放，
哈希列表放在仓库 secret HIRO_REAL_PID_DIGESTS（逗号或空白分隔的加盐 PBKDF2 哈希），CI 里作为环境变量传进来。
本地没设这个变量时，扫描用例跳过（候选串的写法测试照样跑）。CI 里 HIRO_PID_GUARD_REQUIRED=true（本仓库的
push 和同仓库分支的 PR）时变量缺了算失败，免得 secret 丢了检查悄悄失效；fork 来的 PR 拿不到 secret，跳过。

P-ID 只有 8 位，普通 sha256 用显卡几分钟就能穷举反推，所以用迭代 20 万次的 PBKDF2；仓库里候选串只有十几个，扫一遍约 1 秒。
扫的是 git 跟踪的文本文件里「8 位、只有大写字母和数字、同时含字母和数字、前后不挨着字母数字」的串
（中文紧挨着 ID 时 \\b 不算边界，所以用前后断言）。测试和文档里要用 P-ID 时写明显是假的值，如 QWER5678 / ZXCV9012。
要加新的真实 ID：本地用 _digest 算出哈希，追加到 secret 里（gh secret set HIRO_REAL_PID_DIGESTS，Dependabot 那份也改），不要提交进仓库。
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SALT = b"hiro-pid-guard-v1"
ROUNDS = 200_000
MAX_BYTES = 5_000_000
CANDIDATE = re.compile(rb"(?<![A-Za-z0-9])[A-Z0-9]{8}(?![A-Za-z0-9])")

HEX64 = re.compile(r"[0-9a-f]{64}")


def _real_digests() -> frozenset[str]:
    raw = os.environ.get("HIRO_REAL_PID_DIGESTS", "")
    return frozenset(d for d in re.split(r"[\s,]+", raw.strip().lower()) if HEX64.fullmatch(d))


def _digest(pid: bytes) -> str:
    return hashlib.pbkdf2_hmac("sha256", pid, SALT, ROUNDS).hex()


def _candidates(data: bytes) -> set[bytes]:
    return {t for t in CANDIDATE.findall(data) if re.search(rb"[0-9]", t) and re.search(rb"[A-Z]", t)}


def _tracked_text_files() -> list[Path]:
    try:
        out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("不在 git 仓库里，扫不了跟踪的文件")
    return [ROOT / f.decode("utf-8", "surrogateescape") for f in out.split(b"\0") if f]


def test_candidate_pattern():
    assert _candidates(b"P-ID QWER5678") == {b"QWER5678"}
    assert _candidates("账号ZXCV9012（假）".encode()) == {b"ZXCV9012"}  # 紧挨中文也认
    assert _candidates(b"ABCDEFGH 12345678 QWER56789 aQWER5678") == set()


def test_no_real_pids_in_repo():
    digests = _real_digests()
    if not digests:
        if os.environ.get("HIRO_PID_GUARD_REQUIRED") == "true":
            pytest.fail("CI 里没拿到 HIRO_REAL_PID_DIGESTS（仓库 secret），真实 P-ID 检查没法跑")
        pytest.skip("没设 HIRO_REAL_PID_DIGESTS（哈希列表在仓库 secret 里），跳过真实 P-ID 扫描")
    found: dict[str, list[str]] = {}
    for path in _tracked_text_files():
        try:
            data = path.read_bytes()[:MAX_BYTES]
        except OSError:
            continue
        if b"\0" in data[:8192]:
            continue
        for tok in _candidates(data):
            found.setdefault(tok.decode(), []).append(str(path.relative_to(ROOT)))
    leaked = {tok: files for tok, files in found.items() if _digest(tok.encode()) in digests}
    # 报文件位置，不回显 ID 本身（CI 日志是公开的）
    assert not leaked, "仓库里出现了真实的游戏 P-ID，换成假的值：" + "；".join(
        sorted({f for files in leaked.values() for f in files})
    )
