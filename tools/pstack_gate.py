"""pstack 统一离线门禁：守卫与回放必验（零跳过）、ruff 检查/格式、basedpyright 与基线棘轮。"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

REQUIRED_TESTS: tuple[str, ...] = (
    "tests/test_pstack_guards.py::test_no_kaa_or_kotonebot_imports",
    "tests/test_pstack_guards.py::test_contracts_layer_isolation",
    "tests/test_pstack_guards.py::test_pure_state_modules_have_no_io_network_or_device",
    "tests/test_pstack_guards.py::test_no_forbidden_assets_or_secrets_tracked",
    "tests/test_pstack_guards.py::test_safety_runtime_guard_blocks_jewel_and_retire",
    "tests/test_pstack_guards.py::test_safety_ap_refill_rejects_jewel_dialog",
    "tests/test_pstack_guards.py::test_safety_opening_other_device_discard_never_taps_start",
    "tests/test_pstack_guards.py::test_safety_comm_error_never_taps_to_title",
    "tests/test_pstack_guards.py::test_pstack_skills_and_agents_pointer",
    "tests/test_pstack_replay.py::test_demo_replays_and_builds_view",
    "tests/test_pstack_replay.py::test_regressed_score_is_reported_and_filtered",
    "tests/test_pstack_replay.py::test_replay_rejects_missing_or_empty_run[missing]",
    "tests/test_pstack_replay.py::test_replay_rejects_missing_or_empty_run[empty]",
    "tests/test_pstack_replay.py::test_golden_case_cli_rejects_no_matches",
)

BATCH1_DMM_FILES: frozenset[str] = frozenset(
    {
        "src/hiro/devices/gaku_autotools.py",
        "src/hiro/devices/dmm_lifecycle.py",
        "src/hiro/devices/unity_menu.py",
        "src/hiro/devices/exam_direct.py",
        "src/hiro/devices/dmm_components.py",
    }
)

BaselineEntry = tuple[str, str, int, int, int]


def _norm_path(path: str) -> str:
    norm = path.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def baseline_counter(data: dict) -> Counter[BaselineEntry]:
    """将 basedpyright baseline.json 归一化为多重集 Counter，保留同键重复条目计数。"""
    counts: Counter[BaselineEntry] = Counter()
    files = data.get("files") or {}
    if not isinstance(files, dict):
        raise ValueError("baseline.json 的 files 字段必须是字典")
    for raw_path, entries in files.items():
        norm = _norm_path(str(raw_path))
        if not isinstance(entries, list):
            continue
        for item in entries:
            if not isinstance(item, dict):
                continue
            rng = item.get("range") or {}
            key: BaselineEntry = (
                norm,
                str(item.get("code") or ""),
                int(rng.get("startColumn") or 0),
                int(rng.get("endColumn") or 0),
                int(rng.get("lineCount") or 0),
            )
            counts[key] += 1
    return counts


def compare_baselines(
    cur_data: dict,
    base_data: dict | None,
    *,
    allow_growth: bool = False,
) -> dict:
    """比较当前基线与基准基线，校验 Batch 1 零豁免及无未授权增长。"""
    cur = baseline_counter(cur_data)
    batch1_counts = {f: sum(cnt for (path, *_), cnt in cur.items() if path == f) for f in sorted(BATCH1_DMM_FILES)}
    batch1_total = sum(batch1_counts.values())
    errors: list[str] = []
    if batch1_total > 0:
        nonzero = {k: v for k, v in batch1_counts.items() if v > 0}
        errors.append(f"Batch 1 DMM 目标文件基线必须为 0，当前存在：{nonzero}")

    added_list: list[dict] = []
    removed_count = 0
    base_total = None
    if base_data is not None:
        base = baseline_counter(base_data)
        base_total = sum(base.values())
        added = cur - base
        removed = base - cur
        removed_count = sum(removed.values())
        for (path, code, sc, ec, lc), delta in sorted(added.items()):
            added_list.append(
                {
                    "file": path,
                    "code": code,
                    "startColumn": sc,
                    "endColumn": ec,
                    "lineCount": lc,
                    "added_count": delta,
                }
            )
        if added_list and not allow_growth:
            preview = "; ".join(
                f"{it['file']}[{it['code']}@col{it['startColumn']}] +{it['added_count']}" for it in added_list[:10]
            )
            errors.append(
                f"basedpyright 基线新增 {sum(added.values())} 条豁免（未传 --allow-baseline-growth）：{preview}"
            )

    return {
        "ok": not errors,
        "current_total": sum(cur.values()),
        "base_total": base_total,
        "removed_total": removed_count,
        "added_total": sum(it["added_count"] for it in added_list),
        "added": added_list,
        "batch1_total": batch1_total,
        "errors": errors,
    }


def _case_full_name(case: ET.Element) -> str:
    classname = case.attrib.get("classname", "")
    name = case.attrib.get("name", "")
    parts = classname.split(".") if classname else []
    if len(parts) >= 2:
        mod = "/".join(parts) + ".py"
        return f"{mod}::{name}"
    return f"{classname}::{name}" if classname else name


def verify_junit_cases(xml_path: Path, required: tuple[str, ...] = REQUIRED_TESTS) -> dict:
    """解析 pytest JUnit XML，确认全部必验用例都已运行、通过且零跳过。"""
    root = ET.parse(xml_path).getroot()
    cases = root.findall(".//testcase")
    skipped = 0
    failed = 0
    by_name: dict[str, ET.Element] = {}
    for case in cases:
        full = _case_full_name(case)
        by_name[full] = case
        if case.find("skipped") is not None:
            skipped += 1
        if case.find("failure") is not None or case.find("error") is not None:
            failed += 1

    missing: list[str] = []
    bad_required: list[str] = []
    for req in required:
        matched = by_name.get(req)
        if matched is None:
            # 兼容 pytest classname 含函数嵌套或路径差异的后缀匹配
            req_test = req.split("::", 1)[1]
            req_file = req.split("::", 1)[0].removesuffix(".py").replace("/", ".")
            matched = next(
                (
                    c
                    for c in cases
                    if c.attrib.get("name") == req_test and req_file in (c.attrib.get("classname") or "")
                ),
                None,
            )
        if matched is None:
            missing.append(req)
            continue
        if matched.find("skipped") is not None:
            bad_required.append(f"skipped:{req}")
        elif matched.find("failure") is not None or matched.find("error") is not None:
            bad_required.append(f"failed:{req}")

    ok = bool(cases) and skipped == 0 and failed == 0 and not missing and not bad_required
    return {
        "ok": ok,
        "total": len(cases),
        "skipped": skipped,
        "failed": failed,
        "missing": missing,
        "bad_required": bad_required,
    }


def _resolve_tool(python_exe: Path, tool_name: str) -> list[str]:
    scripts_dir = python_exe.parent
    for cand in (scripts_dir / f"{tool_name}.exe", scripts_dir / tool_name):
        if cand.is_file():
            return [str(cand)]
    found = shutil.which(tool_name)
    if found:
        return [found]
    return [str(python_exe), "-m", tool_name]


def _detect_env_profile(python_exe: Path) -> str:
    """识别当前环境是 CI 同口径 .[dev]（ci-dev）还是含实机依赖 .[play]（local-play）。"""
    if python_exe.resolve() == Path(sys.executable).resolve():
        has_play = any(
            importlib.util.find_spec(mod) is not None for mod in ("ddddocr", "faiss", "rapidocr_onnxruntime")
        )
        return "local-play" if has_play else "ci-dev"
    probe = "import importlib.util; print(any(importlib.util.find_spec(m) is not None for m in ('ddddocr','faiss','rapidocr_onnxruntime')))"
    res = subprocess.run([str(python_exe), "-c", probe], capture_output=True, text=True, check=False)
    return "local-play" if res.stdout.strip() == "True" else "ci-dev"


def _run_cmd(cmd: list[str], *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=ROOT,
        env=env or {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONPATH": str(ROOT / "src")},
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def run_gate(
    *,
    python_exe: Path | None = None,
    base_ref: str | None = None,
    allow_baseline_growth: bool = False,
) -> dict:
    py = (python_exe or Path(sys.executable)).resolve()
    env_profile = _detect_env_profile(py)
    steps: dict[str, dict] = {}

    # 1. 必验守卫与合成回放测试（JUnit 零跳过校验）
    guard_files = ["tests/test_pstack_guards.py", "tests/test_pstack_replay.py"]
    if (ROOT / "tests/test_pstack_gate.py").is_file():
        guard_files.append("tests/test_pstack_gate.py")
    with tempfile.TemporaryDirectory() as td:
        xml_path = Path(td) / "pstack-gate.xml"
        pt_res = _run_cmd([str(py), "-m", "pytest", "-v", f"--junitxml={xml_path}", *guard_files])
        junit_summary = (
            verify_junit_cases(xml_path) if xml_path.is_file() else {"ok": False, "error": "missing_junitxml"}
        )
        steps["pytest_guards"] = {
            "ok": pt_res.returncode == 0 and junit_summary["ok"],
            "returncode": pt_res.returncode,
            "junit": junit_summary,
            "stdout": pt_res.stdout[-3000:],
            "stderr": pt_res.stderr[-2000:],
        }

    # 2. ruff check .
    ruff_cmd = _resolve_tool(py, "ruff")
    rc = _run_cmd([*ruff_cmd, "check", "."])
    steps["ruff_check"] = {
        "ok": rc.returncode == 0,
        "returncode": rc.returncode,
        "output": (rc.stdout + rc.stderr)[-3000:],
    }

    # 3. ruff format --check .
    rf = _run_cmd([*ruff_cmd, "format", "--check", "."])
    steps["ruff_format"] = {
        "ok": rf.returncode == 0,
        "returncode": rf.returncode,
        "output": (rf.stdout + rf.stderr)[-3000:],
    }

    # 4. basedpyright（显式 --pythonpath 防止拾取工作区 .venv，--baselinemode=lock 保持只读）
    bp_cmd = _resolve_tool(py, "basedpyright")
    bp = _run_cmd([*bp_cmd, "--pythonpath", str(py), "--baselinemode=lock", "--outputjson"])
    bp_errors: list[dict] = []
    bp_summary: dict = {}
    parse_err = None
    try:
        bp_json = json.loads(bp.stdout)
        bp_summary = bp_json.get("summary") or {}
        for diag in bp_json.get("generalDiagnostics") or []:
            if diag.get("severity") == "error":
                bp_errors.append(
                    {
                        "file": _norm_path(str(diag.get("file") or "")),
                        "line": (diag.get("range") or {}).get("start", {}).get("line", 0) + 1,
                        "rule": diag.get("rule"),
                        "message": str(diag.get("message") or "").splitlines()[0],
                    }
                )
    except ValueError as exc:
        parse_err = f"basedpyright JSON 解析失败：{exc}"
    bp_ok = parse_err is None and len(bp_errors) == 0 and int(bp_summary.get("errorCount", len(bp_errors))) == 0
    steps["basedpyright"] = {
        "ok": bp_ok,
        "env_profile": env_profile,
        "python": str(py),
        "error_count": len(bp_errors),
        "errors": bp_errors[:20],
        "parse_error": parse_err,
        "stderr": bp.stderr[-1500:],
    }

    # 5. 基线棘轮检查
    cur_data = json.loads((ROOT / ".basedpyright/baseline.json").read_text(encoding="utf-8"))
    base_data = None
    if base_ref:
        git_show = _run_cmd(["git", "show", f"{base_ref}:.basedpyright/baseline.json"])
        if git_show.returncode != 0:
            steps["baseline_ratchet"] = {
                "ok": False,
                "errors": [f"无法读取基准 {base_ref}:.basedpyright/baseline.json"],
            }
        else:
            base_data = json.loads(git_show.stdout)
            steps["baseline_ratchet"] = compare_baselines(cur_data, base_data, allow_growth=allow_baseline_growth)
    else:
        steps["baseline_ratchet"] = compare_baselines(cur_data, None, allow_growth=allow_baseline_growth)

    overall_ok = all(step["ok"] for step in steps.values())
    return {
        "ok": overall_ok,
        "env_profile": env_profile,
        "python": str(py),
        "base_ref": base_ref,
        "steps": steps,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--base-ref", default=None, help="对比 .basedpyright/baseline.json 的基准 Git 引用")
    ap.add_argument("--allow-baseline-growth", action="store_true", help="允许新增基线豁免（仅上游同步 PR 审查后用）")
    ap.add_argument("--python", type=Path, default=None, help="显式指定 Python 解释器（用于复现 CI .[dev] 口径）")
    ap.add_argument("--json", type=Path, default=None, help="输出结构化门禁 JSON 报告")
    args = ap.parse_args(argv)

    res = run_gate(
        python_exe=args.python,
        base_ref=args.base_ref,
        allow_baseline_growth=args.allow_baseline_growth,
    )
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"[pstack-gate] ok={res['ok']} env={res['env_profile']} python={res['python']}")
    for name, info in res["steps"].items():
        status = "PASS" if info["ok"] else "FAIL"
        extra = ""
        if name == "pytest_guards":
            j = info.get("junit") or {}
            extra = f" (cases={j.get('total')}, skipped={j.get('skipped')}, failed={j.get('failed')})"
        elif name == "basedpyright":
            extra = f" (errors={info.get('error_count')})"
        elif name == "baseline_ratchet":
            extra = (
                f" (cur={info.get('current_total')}, base={info.get('base_total')}, "
                f"added={info.get('added_total')}, removed={info.get('removed_total')}, batch1={info.get('batch1_total')})"
            )
        print(f"  - {name}: {status}{extra}")
        if not info["ok"]:
            for err in info.get("errors") or []:
                print(f"      * {err}")
            if info.get("output"):
                print(info["output"])
            if info.get("stdout"):
                print(info["stdout"])
            if info.get("stderr"):
                print(info["stderr"])
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
