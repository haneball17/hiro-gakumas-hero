"""下载并校验官方 scrcpy-server（Apache-2.0），供 HIRO_DEVICE=scrcpy 使用。"""

from __future__ import annotations

import argparse
import hashlib
import os
import sys
import tempfile
import urllib.request
from pathlib import Path

SCRCPY_VERSION = "5.0.1"
SERVER_NAME = f"scrcpy-server-v{SCRCPY_VERSION}"
SERVER_URL = f"https://github.com/Genymobile/scrcpy/releases/download/v{SCRCPY_VERSION}/{SERVER_NAME}"
SERVER_SHA256 = "764eb6f79811d5211fe9df341120882ba9994c7a61b897d7bf3fb662e53bc536"
DEFAULT_DIR = Path(__file__).resolve().parents[2] / "cache" / "scrcpy"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def ensure_server(dest_dir: Path = DEFAULT_DIR, *, force: bool = False) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / SERVER_NAME
    if not force and target.is_file() and sha256_file(target) == SERVER_SHA256:
        return target
    req = urllib.request.Request(SERVER_URL, headers={"User-Agent": "hiro-gakumas-hero"})
    fd, tmp_name = tempfile.mkstemp(dir=dest_dir, prefix=f".{SERVER_NAME}.", suffix=".part")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as out, urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310
            while chunk := resp.read(1 << 16):
                out.write(chunk)
        digest = sha256_file(tmp)
        if digest != SERVER_SHA256:
            raise RuntimeError(f"{SERVER_NAME} SHA256 不匹配：期望 {SERVER_SHA256}，实际 {digest}")
        os.replace(tmp, target)
        return target
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def main() -> int:
    ap = argparse.ArgumentParser(description=f"下载并校验 {SERVER_NAME}")
    ap.add_argument("--out", type=Path, default=DEFAULT_DIR, help="输出目录（缺省 cache/scrcpy）")
    ap.add_argument("--force", action="store_true", help="强制重新下载")
    args = ap.parse_args()
    try:
        path = ensure_server(args.out, force=args.force)
    except Exception as exc:  # noqa: BLE001
        print(f"下载失败：{exc}", file=sys.stderr)
        return 1
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
