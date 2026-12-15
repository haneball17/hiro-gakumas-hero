"""Run TLC against project TLA+ specs using a pinned tla2tools.jar (v1.7.4)."""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TLA2TOOLS_VERSION = "1.7.4"
TLA2TOOLS_URL = f"https://github.com/tlaplus/tlaplus/releases/download/v{TLA2TOOLS_VERSION}/tla2tools.jar"
TLA2TOOLS_SHA256 = "936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88"
DEFAULT_CACHE_JAR = ROOT / "cache" / "formal" / f"tla2tools-{TLA2TOOLS_VERSION}.jar"
DEFAULT_SPEC = ROOT / "formal" / "dmm_input_freeze" / "GakuInputFreeze.tla"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def ensure_tla2tools_jar() -> Path:
    """Return a verified tla2tools.jar path, downloading v1.7.4 into cache/formal/ if needed."""
    env_jar = (os.environ.get("TLA2TOOLS") or "").strip()
    if env_jar:
        jar_path = Path(env_jar).expanduser().resolve()
        if not jar_path.is_file():
            raise FileNotFoundError(f"TLA2TOOLS 指向的文件不存在：{jar_path}")
        return jar_path

    if DEFAULT_CACHE_JAR.is_file():
        actual = _sha256_file(DEFAULT_CACHE_JAR)
        if actual == TLA2TOOLS_SHA256:
            return DEFAULT_CACHE_JAR
        DEFAULT_CACHE_JAR.unlink()

    DEFAULT_CACHE_JAR.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = DEFAULT_CACHE_JAR.with_suffix(".jar.tmp")
    try:
        with urllib.request.urlopen(TLA2TOOLS_URL, timeout=60) as resp, tmp_path.open("wb") as out:  # noqa: S310
            shutil.copyfileobj(resp, out)
        actual = _sha256_file(tmp_path)
        if actual != TLA2TOOLS_SHA256:
            raise ValueError(f"tla2tools.jar SHA256 不匹配：got={actual}, want={TLA2TOOLS_SHA256}")
        os.replace(tmp_path, DEFAULT_CACHE_JAR)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink()
        raise
    return DEFAULT_CACHE_JAR


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run TLC model checker on a TLA+ specification.")
    parser.add_argument("--spec", type=Path, default=DEFAULT_SPEC, help="Path to .tla specification file.")
    parser.add_argument("--config", type=Path, default=None, help="Path to .cfg file (defaults to SPEC.cfg).")
    parser.add_argument(
        "--ensure-jar",
        action="store_true",
        help="Ensure tla2tools.jar v1.7.4 is present and print its path without running TLC.",
    )
    args = parser.parse_args(argv)

    jar_path = ensure_tla2tools_jar()
    if args.ensure_jar:
        print(jar_path)
        return 0

    spec_path = args.spec.resolve()
    if not spec_path.is_file():
        print(f"找不到规约文件：{spec_path}", file=sys.stderr)
        return 2
    cfg_path = (args.config if args.config is not None else spec_path.with_suffix(".cfg")).resolve()
    if not cfg_path.is_file():
        print(f"找不到配置文件：{cfg_path}", file=sys.stderr)
        return 2

    java_bin = (os.environ.get("JAVA") or "").strip() or "java"
    with tempfile.TemporaryDirectory(prefix="tlc-meta-") as metadir:
        cmd = [
            java_bin,
            "-XX:+UseParallelGC",
            "-cp",
            str(jar_path),
            "tlc2.TLC",
            "-workers",
            "1",
            "-fp",
            "0",
            "-lncheck",
            "final",
            "-metadir",
            metadir,
            "-config",
            str(cfg_path),
            str(spec_path),
        ]
        proc = subprocess.run(cmd, cwd=spec_path.parent, check=False)
        return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
