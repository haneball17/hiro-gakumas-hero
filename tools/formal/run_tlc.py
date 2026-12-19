"""Run TLC against project TLA+ specs using a pinned tla2tools.jar (v1.7.4)."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
TLA2TOOLS_VERSION = "1.7.4"
TLA2TOOLS_URL = f"https://github.com/tlaplus/tlaplus/releases/download/v{TLA2TOOLS_VERSION}/tla2tools.jar"
TLA2TOOLS_SHA256 = "936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88"
DEFAULT_CACHE_JAR = ROOT / "cache" / "formal" / f"tla2tools-{TLA2TOOLS_VERSION}.jar"
DEFAULT_SPEC = ROOT / "formal" / "dmm_input_freeze" / "GakuInputFreeze.tla"
DEFAULT_COVERAGE = ROOT / "formal" / "coverage.json"

_PARSE_ERROR_PATTERNS = (
    "Parsing or semantic analysis failed",
    "Semantic errors:",
    "Parse error",
    "Fatal errors while parsing",
    "Configuration file error",
    "TLC threw an unexpected exception",
)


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


def parse_tlc_output(
    stdout: str,
    stderr: str,
    returncode: int,
    *,
    expected_invariant: str | None = None,
    timed_out: bool = False,
) -> dict[str, Any]:
    """Strictly parse TLC output and verify positive or negative expectations."""
    text = f"{stdout}\n{stderr}"
    states_m = re.search(r"(\d+)\s+states generated,\s+(\d+)\s+distinct states found", text)
    depth_m = re.search(r"The depth of the complete state graph search is (\d+)\.", text)
    if depth_m:
        depth: int | None = int(depth_m.group(1))
    else:
        trace_depths = [int(x) for x in re.findall(r"^State\s+(\d+):", text, re.MULTILINE)]
        depth = max(trace_depths) if trace_depths else None
    inv_m = re.search(r"Error:\s+Invariant\s+(\w+)\s+is violated\.", text)
    violated_invariant = inv_m.group(1) if inv_m else None
    no_error = "Model checking completed. No error has been found." in text
    parse_error = any(pat in text for pat in _PARSE_ERROR_PATTERNS)

    if expected_invariant is None:
        ok = (not timed_out) and (not parse_error) and returncode == 0 and no_error and (violated_invariant is None)
        failure_reason = (
            ""
            if ok
            else (
                "timeout"
                if timed_out
                else "parse_error"
                if parse_error
                else f"invariant_violated:{violated_invariant}"
                if violated_invariant
                else f"unexpected_returncode:{returncode}"
                if returncode != 0
                else "missing_completion_banner"
            )
        )
    else:
        ok = (not timed_out) and (not parse_error) and returncode == 12 and violated_invariant == expected_invariant
        failure_reason = (
            ""
            if ok
            else (
                "timeout"
                if timed_out
                else "parse_error"
                if parse_error
                else f"unexpected_returncode:{returncode}"
                if returncode != 12
                else f"wrong_invariant:got={violated_invariant},want={expected_invariant}"
            )
        )

    return {
        "ok": ok,
        "returncode": returncode,
        "timed_out": timed_out,
        "parse_error": parse_error,
        "no_error": no_error,
        "states_generated": int(states_m.group(1)) if states_m else None,
        "distinct_states": int(states_m.group(2)) if states_m else None,
        "depth": depth,
        "expected_invariant": expected_invariant,
        "violated_invariant": violated_invariant,
        "failure_reason": failure_reason,
    }


def check_coverage_freshness(
    manifest_path: Path = DEFAULT_COVERAGE,
    repo_root: Path = ROOT,
) -> dict[str, Any]:
    """Verify every watched production file in formal/coverage.json matches its recorded SHA-256 digest."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    watched: dict[str, str] = dict(manifest.get("watched_files") or {})
    stale_files: dict[str, dict[str, str]] = {}
    missing_files: list[str] = []

    for rel_path, expected_sha in sorted(watched.items()):
        target = repo_root / rel_path
        if not target.is_file():
            missing_files.append(rel_path)
            continue
        actual_sha = hashlib.sha256(target.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
        if actual_sha.lower() != expected_sha.lower():
            stale_files[rel_path] = {"expected": expected_sha.lower(), "actual": actual_sha.lower()}

    stale_models: list[str] = []
    for model in manifest.get("models") or ():
        model_files = set(model.get("watched_files") or ())
        if any(f in stale_files or f in missing_files for f in model_files):
            stale_models.append(str(model.get("id") or model.get("spec")))

    return {
        "fresh": (not stale_files) and (not missing_files),
        "source_commit": manifest.get("source_commit"),
        "checked_files": len(watched),
        "stale_files": stale_files,
        "missing_files": missing_files,
        "stale_models": stale_models,
    }


def run_single_tlc(
    spec_path: Path,
    cfg_path: Path,
    jar_path: Path,
    *,
    expected_invariant: str | None = None,
    timeout_s: float = 120.0,
) -> dict[str, Any]:
    java_bin = (os.environ.get("JAVA") or "").strip() or "java"
    t0 = time.perf_counter()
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
        try:
            proc = subprocess.run(
                cmd,
                cwd=spec_path.parent,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_s,
                check=False,
            )
            parsed = parse_tlc_output(
                proc.stdout,
                proc.stderr,
                proc.returncode,
                expected_invariant=expected_invariant,
            )
        except subprocess.TimeoutExpired as exc:
            out = exc.stdout if isinstance(exc.stdout, str) else (exc.stdout or b"").decode("utf-8", "replace")
            err = exc.stderr if isinstance(exc.stderr, str) else (exc.stderr or b"").decode("utf-8", "replace")
            parsed = parse_tlc_output(out, err, -1, expected_invariant=expected_invariant, timed_out=True)
    parsed["duration_s"] = round(time.perf_counter() - t0, 3)
    return parsed


def run_suite(
    manifest_path: Path = DEFAULT_COVERAGE,
    repo_root: Path = ROOT,
    *,
    jar_path: Path | None = None,
    repeats: int = 1,
    timeout_s: float = 120.0,
) -> dict[str, Any]:
    """Run all positive and negative TLC configurations declared in formal/coverage.json."""
    resolved_jar = jar_path if jar_path is not None else ensure_tla2tools_jar()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    configs: list[tuple[str, str, str, str | None]] = []
    seen_neg: set[str] = set()
    for model in manifest.get("models") or ():
        spec_rel = str(model["spec"])
        pos_rel = str(model["positive_config"])
        configs.append(("positive", spec_rel, pos_rel, None))
        for prop in model.get("properties") or ():
            for neg in prop.get("negative_configs") or ():
                neg_rel = str(neg["config"])
                if neg_rel in seen_neg:
                    continue
                seen_neg.add(neg_rel)
                configs.append(("negative", spec_rel, neg_rel, str(neg["expected_invariant"])))

    results: list[dict[str, Any]] = []
    n_runs = max(1, int(repeats))
    for kind, spec_rel, cfg_rel, exp_inv in configs:
        durations: list[float] = []
        last: dict[str, Any] = {}
        for _ in range(n_runs):
            res = run_single_tlc(
                repo_root / spec_rel,
                repo_root / cfg_rel,
                resolved_jar,
                expected_invariant=exp_inv,
                timeout_s=timeout_s,
            )
            durations.append(float(res["duration_s"]))
            last = res
        results.append(
            {
                "kind": kind,
                "spec": spec_rel,
                "config": cfg_rel,
                "repeats": n_runs,
                "median_s": round(statistics.median(durations), 3),
                "durations_s": durations,
                **last,
            }
        )

    passed = sum(1 for r in results if r["ok"])
    return {
        "ok": passed == len(results) and len(results) > 0,
        "total": len(results),
        "passed": passed,
        "failed": len(results) - passed,
        "tla2tools_version": TLA2TOOLS_VERSION,
        "results": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run TLC model checker on a TLA+ specification.")
    parser.add_argument("--spec", type=Path, default=DEFAULT_SPEC, help="Path to .tla specification file.")
    parser.add_argument("--config", type=Path, default=None, help="Path to .cfg file (defaults to SPEC.cfg).")
    parser.add_argument(
        "--ensure-jar",
        action="store_true",
        help="Ensure tla2tools.jar v1.7.4 is present and print its path without running TLC.",
    )
    parser.add_argument(
        "--check-freshness",
        action="store_true",
        help="Verify watched production file SHA-256 digests in formal/coverage.json.",
    )
    parser.add_argument(
        "--suite",
        action="store_true",
        help="Run all positive and negative configs registered in formal/coverage.json.",
    )
    parser.add_argument("--manifest", type=Path, default=DEFAULT_COVERAGE, help="Path to coverage manifest JSON.")
    parser.add_argument("--repo-root", type=Path, default=ROOT, help="Repository root for manifest checks.")
    parser.add_argument("--repeats", type=int, default=1, help="Number of runs per config in --suite mode.")
    parser.add_argument("--timeout", type=float, default=120.0, help="Per-config TLC timeout in seconds.")
    parser.add_argument("--json-out", type=Path, default=None, help="Optional JSON report path.")
    args = parser.parse_args(argv)

    if args.check_freshness:
        report = check_coverage_freshness(args.manifest.resolve(), args.repo_root.resolve())
        payload = json.dumps(report, ensure_ascii=False, indent=2)
        if args.json_out is not None:
            args.json_out.parent.mkdir(parents=True, exist_ok=True)
            args.json_out.write_text(payload, encoding="utf-8")
        print(payload)
        return 0 if report["fresh"] else 1

    jar_path = ensure_tla2tools_jar()
    if args.ensure_jar:
        print(jar_path)
        return 0

    if args.suite:
        report = run_suite(
            args.manifest.resolve(),
            args.repo_root.resolve(),
            jar_path=jar_path,
            repeats=args.repeats,
            timeout_s=args.timeout,
        )
        payload = json.dumps(report, ensure_ascii=False, indent=2)
        if args.json_out is not None:
            args.json_out.parent.mkdir(parents=True, exist_ok=True)
            args.json_out.write_text(payload, encoding="utf-8")
        print(payload)
        return 0 if report["ok"] else 1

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
