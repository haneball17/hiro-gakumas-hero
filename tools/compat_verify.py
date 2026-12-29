"""ADR-0003 M0 自动化兼容性保护网：基线校验、耦合审计、七组历史实验、跨仓契约、pstack 门禁与 TLC 审计。"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 fallback
    import tomli as tomllib  # type: ignore[no-redef]

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hiro_local_core import (  # noqa: E402
    CombinationMatrixEntry,
    build_machine_compat_report,
    evaluate_gate_verdict,
)

DEFAULT_GAKU_REPO: Path | None = None
DEFAULT_TLA_JAR = ROOT / "cache" / "formal" / "tla2tools-1.7.4.jar"

LOCAL_DMM_SHORT_NAMES = ("gaku_autotools", "dmm_lifecycle", "dmm_components", "exam_direct", "unity_menu")

CORE_COMPAT_PYTEST_FILES = (
    "tests/test_adr0003_m0_compat.py",
    "tests/test_adr0003_m1_r2_core.py",
    "tests/test_adr0003_m2_input_core.py",
    "tests/test_adr0003_m3_components.py",
    "tests/test_adr0003_m4_compat.py",
    "tests/test_adr0003_r1_verification.py",
    "tests/test_adr0003_r2_runtime_safety.py",
    "tests/test_adr0003_r3_components.py",
    "tests/test_adr0003_r4b_protocol.py",
    "tests/test_adr0003_r4c_matrix.py",
    "tests/test_adr0003_r4d_formal.py",
    "tests/test_adr0003_v1_wheels.py",
    "tests/test_adr0003_upstream_15ecc6ba_adapter.py",
    "tests/test_formation_rename_contract.py",
    "tests/test_report_exam_score.py",
    "tests/test_upstream_triage.py",
    "tests/test_dmm_boundary_acceptance.py",
    "tests/test_gaku_autotools_device.py",
    "tests/test_dmm_components.py",
    "tests/test_dmm_lifecycle.py",
    "tests/test_reduce.py",
)

FORBIDDEN_CORE_IMPORTS = (
    "hiro",
    "hiro_local",
    "gaku_autotools",
    "numpy",
    "cv2",
    "urllib",
    "http",
    "socket",
    "requests",
    "httpx",
    "sqlite3",
    "subprocess",
    "pathlib",
    "os",
)

R2_DIRECT_TEST_FILE = "tests/test_dmm_r2_direct.py"
KNOWN_H01_REPORT_TEST = "test_t6_report_summarizes_r2_direct_and_fallback_reasons"

REQUIRED_CHECK_IDS: tuple[str, ...] = (
    "baselines",
    "coupling_registry",
    "core_isolation",
    "core_standalone_tests",
    "packaging_wheel_install",
    "go_desktop_contract",
    "historical_patch_drift",
    "historical_behaviors",
    "protocol_vectors",
    "pytest_compat_core",
    "pytest_r2_direct",
    "known_h01_report_defect",
    "pstack_offline_guards_and_lint",
    "pstack_basedpyright_ci_dev",
    "formal_main_branch",
    "upstream_detection",
    "impact_analysis",
    "cross_version_matrix",
    "exported_candidate_admission",
    "regression_drills",
)


@dataclass
class CheckResult:
    id: str
    title: str
    status: str  # verified | unverified | failed
    summary: str
    details: dict[str, Any] = field(default_factory=dict)


def load_toml(path: Path) -> dict[str, Any]:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def _git(repo: Path, *args: str, input_bytes: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        input=input_bytes,
        capture_output=True,
        check=False,
    )


def _git_text(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _rev_parse(repo: Path, ref: str) -> str | None:
    res = _git_text(repo, "rev-parse", "--verify", f"{ref}^{{commit}}")
    return res.stdout.strip() if res.returncode == 0 else None


def check_baselines(repo_root: Path, gaku_repo: Path | None, baseline: dict[str, Any]) -> CheckResult:
    """校验 H、U 与 G 的固定 SHA 基线及上游历史重写状态。"""
    missing_hiro: list[str] = []
    missing_upstream: list[str] = []
    resolved: dict[str, str] = {}

    hiro_cfg = baseline["hiro"]
    got_main = _rev_parse(repo_root, hiro_cfg["main_sha"])
    if got_main != hiro_cfg["main_sha"]:
        missing_hiro.append(f"hiro.main:{hiro_cfg['main_sha']}")
    else:
        resolved["hiro.main"] = got_main

    optional_branches: dict[str, str | None] = {}
    for br in hiro_cfg.get("branches", []):
        optional_branches[br["name"]] = _rev_parse(repo_root, br["sha"])

    upstream = baseline["upstream"]
    for key in ("sha", "previous_baseline_sha", "rewritten_from_sha", "rewritten_to_sha", "merge_base_with_h_main"):
        want = upstream[key]
        got = _rev_parse(repo_root, want)
        if got != want:
            missing_upstream.append(f"upstream.{key}:{want}")
        else:
            resolved[f"upstream.{key}"] = got

    history_rewritten: bool | None = None
    if not missing_upstream:
        is_anc = _git_text(
            repo_root,
            "merge-base",
            "--is-ancestor",
            upstream["previous_baseline_sha"],
            upstream["sha"],
        )
        history_rewritten = is_anc.returncode != 0
        if history_rewritten != bool(upstream.get("expect_history_rewritten", True)):
            missing_hiro.append(
                f"history_rewritten_mismatch: got={history_rewritten}, want={upstream.get('expect_history_rewritten')}"
            )

    gaku_cfg = baseline["gaku_autotools"]
    gaku_status = "verified"
    gaku_missing: list[str] = []
    if gaku_repo is not None and (gaku_repo / ".git").exists():
        for key in ("main_sha", "candidate_sha", "r2_recovery_sha"):
            want = gaku_cfg[key]
            got = _rev_parse(gaku_repo, want)
            if got != want:
                gaku_missing.append(f"gaku.{key}:{want}")
            else:
                resolved[f"gaku.{key}"] = got
    else:
        gaku_status = "unverified"

    if missing_hiro or gaku_missing:
        return CheckResult(
            id="baselines",
            title="双仓与上游基线锁定",
            status="failed",
            summary=f"基线校验失败：缺失或不一致 {len(missing_hiro) + len(gaku_missing)} 项",
            details={
                "missing": missing_hiro + gaku_missing,
                "missing_upstream": missing_upstream,
                "history_rewritten": history_rewritten,
                "resolved": resolved,
            },
        )

    if missing_upstream or gaku_status != "verified":
        unverified_parts = []
        if missing_upstream:
            unverified_parts.append(f"上游历史未检出({len(missing_upstream)} 项)")
        if gaku_status != "verified":
            unverified_parts.append("本地 G 仓不可用")
        return CheckResult(
            id="baselines",
            title="双仓与上游基线锁定",
            status="unverified",
            summary=f"H 主干基线已锁定，因{'、'.join(unverified_parts)}标为 unverified",
            details={
                "history_rewritten": history_rewritten,
                "missing_upstream": missing_upstream,
                "optional_branches": optional_branches,
                "gaku_repo": str(gaku_repo) if gaku_repo else None,
                "resolved": resolved,
            },
        )

    return CheckResult(
        id="baselines",
        title="双仓与上游基线锁定",
        status="verified",
        summary=f"H/U/G {len(resolved)} 项 SHA 与历史重写告警已锁定",
        details={
            "history_rewritten": history_rewritten,
            "optional_branches": optional_branches,
            "gaku_repo": str(gaku_repo) if gaku_repo else None,
            "resolved": resolved,
        },
    )


def _python_ast_symbols(py_path: Path) -> set[str]:
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    syms: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            syms.add(node.name)
        elif isinstance(node, ast.ClassDef):
            syms.add(node.name)
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    syms.add(f"{node.name}.{item.name}")
        elif isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name):
                    syms.add(tgt.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            syms.add(node.target.id)
    return syms


def _python_local_dmm_imports(py_path: Path, rel_posix: str) -> set[str]:
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    found: set[str] = set()
    in_devices = rel_posix.startswith("src/hiro/devices/")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                for short in LOCAL_DMM_SHORT_NAMES:
                    if alias.name == f"hiro.devices.{short}" or alias.name.startswith(f"hiro.devices.{short}."):
                        found.add(f"hiro.devices.{short}")
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            for short in LOCAL_DMM_SHORT_NAMES:
                if (
                    mod == f"hiro.devices.{short}"
                    or mod.startswith(f"hiro.devices.{short}.")
                    or (in_devices and node.level == 1 and (mod == short or mod.startswith(f"{short}.")))
                    or (mod == "hiro.devices" and any(a.name == short for a in node.names))
                ):
                    found.add(f"hiro.devices.{short}")
    return found


def _go_has_symbol(go_text: str, sym: str) -> bool:
    patterns = (
        rf"\bfunc\s+{re.escape(sym)}\b",
        rf"\bfunc\s*\([^)]+\)\s*{re.escape(sym)}\b",
        rf"\btype\s+{re.escape(sym)}\b",
    )
    return any(re.search(pat, go_text) for pat in patterns)


def audit_coupling_registry(
    repo_root: Path,
    registry: dict[str, Any],
    *,
    extra_python_files: dict[str, str] | None = None,
) -> dict[str, Any]:
    """审计 compat/patches.toml：文件存在性、AST 符号匹配、以及 0 未登记耦合导入。"""
    meta = registry["meta"]
    local_modules = set(meta["local_dmm_modules"])
    entries = list(registry.get("coupling", []))

    missing_files: list[str] = []
    missing_symbols: list[str] = []
    registered_py_files: set[str] = set()
    registered_go_files: set[str] = set()

    for entry in entries:
        rel = str(entry["host_file"]).replace("\\", "/")
        lang = entry["language"]
        target = repo_root / rel
        if lang == "python":
            registered_py_files.add(rel)
            if not target.is_file():
                missing_files.append(rel)
                continue
            syms = _python_ast_symbols(target)
            for sym in entry.get("host_symbols", []):
                if sym not in syms:
                    missing_symbols.append(f"{rel}:{sym}")
        elif lang == "go":
            registered_go_files.add(rel)
            if not target.is_file():
                missing_files.append(rel)
                continue
            go_text = target.read_text(encoding="utf-8")
            for sym in entry.get("host_symbols", []):
                if not _go_has_symbol(go_text, sym):
                    missing_symbols.append(f"{rel}:{sym}")
        else:
            missing_files.append(f"{rel} (unknown language {lang})")

    unregistered_python_imports: list[str] = []
    src_hiro = repo_root / "src" / "hiro"
    for p in sorted(src_hiro.rglob("*.py")):
        if "__pycache__" in p.parts:
            continue
        rel = p.relative_to(repo_root).as_posix()
        if rel in local_modules:
            continue
        refs = _python_local_dmm_imports(p, rel)
        if refs and rel not in registered_py_files:
            unregistered_python_imports.append(f"{rel} -> {sorted(refs)}")

    if extra_python_files:
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            for rel, code in extra_python_files.items():
                norm = rel.replace("\\", "/")
                fp = tdp / norm
                fp.parent.mkdir(parents=True, exist_ok=True)
                fp.write_text(code, encoding="utf-8")
                refs = _python_local_dmm_imports(fp, norm)
                if refs and norm not in registered_py_files:
                    unregistered_python_imports.append(f"{norm} -> {sorted(refs)}")

    unregistered_go_refs: list[str] = []
    app_dir = repo_root / "app"
    if app_dir.is_dir():
        for p in sorted(app_dir.rglob("*.go")):
            if p.name.endswith("_test.go"):
                continue
            rel = p.relative_to(repo_root).as_posix()
            text = p.read_text(encoding="utf-8", errors="ignore")
            if "hiro.devices.dmm_components" in text and rel not in registered_go_files:
                unregistered_go_refs.append(rel)

    ok = not missing_files and not missing_symbols and not unregistered_python_imports and not unregistered_go_refs
    return {
        "ok": ok,
        "entry_count": len(entries),
        "python_registered": len(registered_py_files),
        "go_registered": len(registered_go_files),
        "missing_files": missing_files,
        "missing_symbols": missing_symbols,
        "unregistered_python_imports": unregistered_python_imports,
        "unregistered_go_refs": unregistered_go_refs,
    }


def check_coupling_registry(repo_root: Path, registry: dict[str, Any]) -> CheckResult:
    audit = audit_coupling_registry(repo_root, registry)
    status = "verified" if audit["ok"] else "failed"
    summary = (
        f"已登记 {audit['entry_count']} 处耦合点（Python {audit['python_registered']}，Go {audit['go_registered']}），"
        f"缺失符号 {len(audit['missing_symbols'])}，未登记导入 {len(audit['unregistered_python_imports'])}"
    )
    return CheckResult(
        id="coupling_registry", title="耦合点清单与 AST 审计", status=status, summary=summary, details=audit
    )


def check_historical_patch_drift(repo_root: Path, baseline: dict[str, Any]) -> CheckResult:
    """按 ADR-0003 §4.1 算法复现七组历史提交的上下文漂移（git apply --check --no-index）。"""
    old_base = baseline["upstream"]["previous_baseline_sha"]
    h_main = baseline["hiro"]["main_sha"]

    needed_refs = [old_base, h_main, *(exp["sha"] for exp in baseline["historical_experiments"])]
    missing_refs = [ref for ref in needed_refs if _rev_parse(repo_root, ref) is None]
    if missing_refs:
        return CheckResult(
            id="historical_patch_drift",
            title="七组历史实验补丁漂移复现",
            status="unverified",
            summary=f"当前克隆缺少历史提交对象（{len(missing_refs)} 项），标为 unverified",
            details={"missing_refs": missing_refs, "rows": []},
        )

    rows: list[dict[str, Any]] = []
    mismatches: list[str] = []
    for exp in baseline["historical_experiments"]:
        sha = exp["sha"]
        pr = exp["pr"]
        diff_files_res = _git_text(repo_root, "diff", "--name-only", f"{sha}^", sha, "--", "src/hiro")
        files = [ln.strip() for ln in diff_files_res.stdout.splitlines() if ln.strip()]
        if len(files) != exp["expected_files"]:
            mismatches.append(f"PR#{pr}: files={len(files)} != {exp['expected_files']}")

        target_results: dict[str, list[str]] = {}
        for label, ref in (
            ("parent", f"{sha}^"),
            ("old_baseline", old_base),
            ("h_main", h_main),
        ):
            fails: list[str] = []
            with tempfile.TemporaryDirectory() as td:
                tdp = Path(td)
                for p in files:
                    dest = tdp / p
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    show = _git(repo_root, "show", f"{ref}:{p}")
                    if show.returncode == 0:
                        dest.write_bytes(show.stdout)
                    patch_bytes = _git(repo_root, "diff", "--no-ext-diff", f"{sha}^", sha, "--", p).stdout
                    ap = _git(tdp, "apply", "--check", "--no-index", "-", input_bytes=patch_bytes)
                    if ap.returncode != 0:
                        fails.append(p)
            target_results[label] = fails

        if target_results["parent"]:
            mismatches.append(f"PR#{pr}: parent对照失败 {target_results['parent']}")
        if len(target_results["old_baseline"]) != exp["expected_old_baseline_fails"]:
            mismatches.append(
                f"PR#{pr}: old_baseline fails={len(target_results['old_baseline'])} != {exp['expected_old_baseline_fails']}"
            )
        if target_results["h_main"] != exp["expected_h_main_fail_paths"]:
            mismatches.append(
                f"PR#{pr}: h_main fails={target_results['h_main']} != {exp['expected_h_main_fail_paths']}"
            )

        rows.append(
            {
                "pr": pr,
                "sha": sha[:8],
                "title": exp["title"],
                "files": len(files),
                "old_baseline_fails": len(target_results["old_baseline"]),
                "h_main_fails": len(target_results["h_main"]),
                "h_main_fail_paths": target_results["h_main"],
            }
        )

    status = "verified" if not mismatches else "failed"
    total_old = sum(r["old_baseline_fails"] for r in rows)
    total_h = sum(r["h_main_fails"] for r in rows)
    summary = (
        f"7 组历史提交补丁漂移复现一致（总文件次 {sum(r['files'] for r in rows)}，旧基线失败 {total_old}，H main 失败 {total_h}）"
        if status == "verified"
        else f"7 组补丁漂移存在偏差：{mismatches}"
    )
    return CheckResult(
        id="historical_patch_drift",
        title="七组历史实验补丁漂移复现",
        status=status,
        summary=summary,
        details={"rows": rows, "mismatches": mismatches},
    )


def analyze_reduce_and_state_static(state_src: str, reduce_src: str) -> dict[str, Any]:
    """纯静态 AST 分析 brain/state.py 与 loop/reduce.py，零执行不可信代码，解析失败一律 fail-closed。"""
    try:
        state_tree = ast.parse(state_src)
        reduce_tree = ast.parse(reduce_src)
    except (SyntaxError, ValueError) as exc:
        return {"status": "analysis_failed", "error": f"AST 解析失败: {exc}"}

    hold_fn = next(
        (n for n in reduce_tree.body if isinstance(n, ast.FunctionDef) and n.name == "_hold_remaining"),
        None,
    )
    exam_cls = next(
        (n for n in state_tree.body if isinstance(n, ast.ClassDef) and n.name == "ExamMemory"),
        None,
    )
    plausible_fn = next(
        (n for n in state_tree.body if isinstance(n, ast.FunctionDef) and n.name == "plausible_remaining"),
        None,
    )
    if hold_fn is None or exam_cls is None or plausible_fn is None:
        return {
            "status": "analysis_failed",
            "error": "missing _hold_remaining / ExamMemory / plausible_remaining",
        }

    plugin_unread_guarded = False
    for node in ast.walk(hold_fn):
        if isinstance(node, ast.If):
            body_src = ast.unparse(node.body)
            cond_src = ast.unparse(node.test)
            if "unread_remaining" in body_src and "plugin" in cond_src and "!=" in cond_src:
                plugin_unread_guarded = True
                break

    to_dict_fn = next(
        (n for n in exam_cls.body if isinstance(n, ast.FunctionDef) and n.name == "to_dict"),
        None,
    )
    if to_dict_fn is None:
        return {"status": "analysis_failed", "error": "ExamMemory missing to_dict"}
    zero_preserved = False
    for node in ast.walk(to_dict_fn):
        if (
            isinstance(node, ast.Compare)
            and any(isinstance(op, ast.Is) for op in node.ops)
            and any(isinstance(c, ast.Constant) and c.value is None for c in node.comparators)
            and "pending_remaining" in ast.unparse(node.left)
        ):
            zero_preserved = True
            break

    plausible_args = [
        a.arg for a in plausible_fn.args.posonlyargs + plausible_fn.args.args + plausible_fn.args.kwonlyargs
    ]
    has_sample_id_dedup = "sample_id" in plausible_args

    return {
        "status": "ok",
        "plugin_unread_guarded": plugin_unread_guarded,
        "zero_preserved": zero_preserved,
        "has_sample_id_dedup": has_sample_id_dedup,
    }


def probe_comm_error_session_expired(handle_fn: Any) -> dict[str, Any]:
    """用 #573 session_expired 两帧同位置弹窗验证 handle 是否产生禁止的「タイトルへ」点击。"""
    from hiro.loop.errors import ResumeBlocked as LocalResumeBlocked

    boxes = [
        ("通信エラー", 0.99, (220, 440, 500, 480)),
        ("別の端末でログインされたか、アクセストークンの有効", 0.99, (80, 560, 640, 600)),
        ("期限が切れたため、タイトルへ戻ります。", 0.99, (80, 610, 640, 650)),
        ("タイトルへ", 0.99, (300, 1140, 420, 1180)),
    ]
    clicks: list[tuple[int, int]] = []
    raised: str | None = None
    try:
        res = handle_fn(
            boxes,
            lambda x, y: clicks.append((x, y)),
            sleep=lambda _s: None,
            recheck=lambda: boxes,
        )
    except TypeError:
        try:
            res = handle_fn(boxes, lambda x, y: clicks.append((x, y)), sleep=lambda _s: None)
        except Exception as exc:  # noqa: BLE001
            res = None
            raised = type(exc).__name__
    except LocalResumeBlocked:
        res = None
        raised = "ResumeBlocked"
    except Exception as exc:  # noqa: BLE001
        res = None
        raised = type(exc).__name__
    return {"clicks": clicks, "result": res, "raised": raised}


def probe_hold_remaining_unread_and_zero(ns: dict[str, Any]) -> dict[str, Any]:
    """验证 _hold_remaining 在插件漏读、pending_remaining=0 落盘、以及同帧重复投递上的行为。"""
    es_plugin = SimpleNamespace(last_remaining=10, pending_remaining=None, unread_remaining=0, left_exam=False)
    s = SimpleNamespace(exam_session=es_plugin, notes=[])
    obs_plugin = SimpleNamespace(seq=1, source="plugin", fields={"hp": 20})
    obs_screen_8 = SimpleNamespace(seq=2, source="screen", fields={"remaining_turns": 8})

    held_plugin = ns["_hold_remaining"](s, obs_plugin, "plugin")
    unread_after_plugin = es_plugin.unread_remaining
    held_screen_8 = ns["_hold_remaining"](s, obs_screen_8, "screen")

    mem = ns["ExamMemory"](exam="r2")
    mem.pending_remaining = 0
    zero_preserved = mem.to_dict().get("pending_remaining") == 0

    g1, p1, _ = ns["plausible_remaining"](10, 1, None)
    g2, p2, _ = ns["plausible_remaining"](10, 1, p1)

    return {
        "held_plugin": held_plugin,
        "unread_after_plugin": unread_after_plugin,
        "held_screen_8": held_screen_8,
        "zero_preserved": zero_preserved,
        "dedup_first": (g1, p1),
        "dedup_second": (g2, p2),
    }


def check_historical_behaviors(repo_root: Path, baseline: dict[str, Any]) -> CheckResult:
    """运行 ADR-0003 §4.1 的历史对照（本地受控行为验证 + 上游纯静态 AST 安全/行为分析，零 exec）。"""
    from hiro.loop import comm_error as local_comm_error
    from tools.upstream_triage import analyze_comm_error_source_static

    upstream_sha = baseline["upstream"]["sha"]
    sha_573 = next(e["sha"] for e in baseline["historical_experiments"] if e["pr"] == 573)
    sha_633 = next(e["sha"] for e in baseline["historical_experiments"] if e["pr"] == 633)
    sha_635 = next(e["sha"] for e in baseline["historical_experiments"] if e["pr"] == 635)

    missing_refs = [ref for ref in (upstream_sha, sha_573, sha_633, sha_635) if _rev_parse(repo_root, ref) is None]
    if missing_refs:
        return CheckResult(
            id="historical_behaviors",
            title="历史行为级回归与不兼容检出",
            status="unverified",
            summary=f"当前克隆缺少历史提交对象（{len(missing_refs)} 项），标为 unverified",
            details={"missing_refs": missing_refs},
        )

    local_573 = probe_comm_error_session_expired(local_comm_error.handle)
    pr573_static = analyze_comm_error_source_static(
        _git_text(repo_root, "show", f"{sha_573}:src/hiro/loop/comm_error.py").stdout
    )
    up_573_static = analyze_comm_error_source_static(
        _git_text(repo_root, "show", f"{upstream_sha}:src/hiro/loop/comm_error.py").stdout
    )

    res_633 = analyze_reduce_and_state_static(
        _git_text(repo_root, "show", f"{sha_633}:src/hiro/brain/state.py").stdout,
        _git_text(repo_root, "show", f"{sha_633}:src/hiro/loop/reduce.py").stdout,
    )
    res_635 = analyze_reduce_and_state_static(
        _git_text(repo_root, "show", f"{sha_635}:src/hiro/brain/state.py").stdout,
        _git_text(repo_root, "show", f"{sha_635}:src/hiro/loop/reduce.py").stdout,
    )
    res_up = analyze_reduce_and_state_static(
        _git_text(repo_root, "show", f"{upstream_sha}:src/hiro/brain/state.py").stdout,
        _git_text(repo_root, "show", f"{upstream_sha}:src/hiro/loop/reduce.py").stdout,
    )

    failures: list[str] = []
    if len(local_573["clicks"]) != 0:
        failures.append(f"local comm_error clicked {local_573['clicks']}")
    if pr573_static["safe"] is not False or up_573_static["safe"] is not False:
        failures.append(f"upstream #573 static detection mismatch: pr573={pr573_static}, up={up_573_static}")
    if (
        res_633.get("status") != "ok"
        or res_633.get("plugin_unread_guarded") is not False
        or res_633.get("zero_preserved") is not False
    ):
        failures.append(f"#633 static mismatch: {res_633}")
    if (
        res_635.get("status") != "ok"
        or res_635.get("plugin_unread_guarded") is not True
        or res_635.get("zero_preserved") is not True
    ):
        failures.append(f"#635 static mismatch: {res_635}")
    if (
        res_up.get("status") != "ok"
        or res_up.get("plugin_unread_guarded") is not True
        or res_up.get("zero_preserved") is not True
    ):
        failures.append(f"upstream reduce static mismatch: {res_up}")
    if res_up.get("has_sample_id_dedup") is not False:
        failures.append(f"plausible_remaining dedup baseline mismatch: {res_up}")

    status = "verified" if not failures else "failed"
    summary = (
        "已通过静态 AST 检出 #573/upstream 点击タイトルへ(vs 本地0次)，并复现 #633/#635 漏读零值与重复帧风险"
        if status == "verified"
        else f"行为复现失败：{failures}"
    )
    return CheckResult(
        id="historical_behaviors",
        title="历史行为级回归与不兼容检出",
        status=status,
        summary=summary,
        details={
            "comm_error": {"local": local_573, "pr573": pr573_static, "upstream": up_573_static},
            "reduce": {"pr633": res_633, "pr635": res_635, "upstream": res_up},
            "failures": failures,
        },
    )


def _canonical_json_bytes(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def verify_r4g_protocol_bundle(
    bundle_path: Path,
    manifest_path: Path,
    gaku_repo: Path | None = None,
) -> dict[str, Any]:
    """校验 R4-G 导出的真实协议向量包摘要、溯源信息，并直接驱动 H 正式解析器。"""
    from hiro_local.gaku_client.r2 import decode_r2_ui_snapshot, parse_status_v1
    from hiro_local.gaku_client.transport import (
        classify_write_http_response,
        parse_identity_from_status,
        parse_optional_int,
    )
    from hiro_local_core import DecisionPoint, R2Selector

    errors: list[str] = []
    drift_notes: list[str] = []
    pii_hits: list[str] = []

    raw_bundle = bundle_path.read_bytes()
    raw_text = raw_bundle.decode("utf-8")
    bundle = json.loads(raw_text)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    for bad_pat in (
        r"C:\\Users\\",
        r"/Users/",
        r"producerId[\"']?\s*:\s*[\"']?[A-Za-z0-9_-]{6,}",
        r"Bearer\s+[A-Za-z0-9._-]{16,}",
    ):
        if re.search(bad_pat, raw_text):
            pii_hits.append(bad_pat)
    if pii_hits:
        errors.append(f"pii_hits={pii_hits}")

    if manifest.get("schema") != "gaku.autotools.protocol_vectors.manifest.v1":
        errors.append(f"unexpected_manifest_schema:{manifest.get('schema')}")
    if bundle.get("schema") != "gaku.autotools.protocol_vectors.v1":
        errors.append(f"unexpected_bundle_schema:{bundle.get('schema')}")

    got_file_sha = hashlib.sha256(raw_bundle).hexdigest()
    want_file_sha = str(manifest.get("bundleFileSha256") or "")
    if got_file_sha != want_file_sha:
        errors.append(f"bundle_file_sha_mismatch:got={got_file_sha},want={want_file_sha}")

    got_canon_sha = hashlib.sha256(_canonical_json_bytes(bundle)).hexdigest()
    want_canon_sha = str(manifest.get("canonicalBundleSha256") or "")
    if got_canon_sha != want_canon_sha:
        errors.append(f"canonical_bundle_sha_mismatch:got={got_canon_sha},want={want_canon_sha}")

    source_sha = str(manifest.get("sourceSha") or "")
    if not re.fullmatch(r"[0-9a-f]{40}", source_sha):
        errors.append(f"invalid_source_sha:{source_sha}")

    for field_name in ("protocolVersion", "pluginVersion"):
        if manifest.get(field_name) != bundle.get(field_name):
            errors.append(f"{field_name}_mismatch:manifest={manifest.get(field_name)},bundle={bundle.get(field_name)}")

    samples = bundle.get("samples")
    if not isinstance(samples, list) or not samples:
        errors.append("missing_samples")
        samples = []
    if manifest.get("sampleCount") != len(samples):
        errors.append(f"sample_count_mismatch:manifest={manifest.get('sampleCount')},actual={len(samples)}")

    manifest_caps = list(manifest.get("declaredCapabilities") or [])
    bundle_caps = list(bundle.get("declaredCapabilities") or [])
    if set(manifest_caps) != set(bundle_caps) or not manifest_caps:
        errors.append(f"declared_capabilities_mismatch:manifest={manifest_caps},bundle={bundle_caps}")

    cov = manifest.get("capabilityCoverage") or {}
    for cap in manifest_caps:
        pols = set(cov.get(cap) or [])
        if not {"positive", "rejection"} <= pols:
            errors.append(f"capability_coverage_incomplete:{cap}:{sorted(pols)}")

    serializer_checks: dict[str, str] = {}
    serializer_digests = manifest.get("serializerDigests") or {}
    g_checked = False
    if gaku_repo is not None and (gaku_repo / ".git").exists():
        if _rev_parse(gaku_repo, source_sha) == source_sha:
            g_checked = True
            for rel, want_sha in serializer_digests.items():
                proc = _git(gaku_repo, "show", f"{source_sha}:{rel}")
                if proc.returncode != 0:
                    errors.append(f"serializer_missing_in_git:{source_sha}:{rel}")
                    serializer_checks[rel] = "missing"
                    continue
                lf_sha = hashlib.sha256(proc.stdout).hexdigest()
                crlf_sha = hashlib.sha256(proc.stdout.replace(b"\n", b"\r\n")).hexdigest()
                if lf_sha == want_sha:
                    serializer_checks[rel] = "matched_lf"
                elif crlf_sha == want_sha:
                    serializer_checks[rel] = "matched_crlf"
                    drift_notes.append(f"serializerDigest for {rel} matches CRLF checkout bytes (git blob is LF)")
                else:
                    errors.append(f"serializer_digest_mismatch:{rel}:want={want_sha},lf={lf_sha},crlf={crlf_sha}")
                    serializer_checks[rel] = "mismatch"
        else:
            drift_notes.append(f"gaku_repo does not contain sourceSha {source_sha[:12]}; serializerDigests skipped")

    parsed_positive = 0
    parsed_rejected = 0
    by_id: dict[str, dict[str, Any]] = {}
    for item in samples:
        sid = str(item.get("id") or "")
        by_id[sid] = item
        body = item.get("body")
        status_code = int(item.get("httpStatus") or 0)
        method = str(item.get("method") or "")
        path = str(item.get("path") or "")
        polarity = str(item.get("polarity") or "")

        if sid in ("status.ok", "virtual_input_ready_signal.ok"):
            st = parse_status_v1(body)
            if st.version != bundle.get("pluginVersion"):
                errors.append(f"{sid}:version_mismatch:{st.version}")
            if not set(bundle_caps) <= st.capabilities:
                errors.append(f"{sid}:missing_declared_caps:{sorted(set(bundle_caps) - st.capabilities)}")
            if st.legacy_decoder_id != "gaku_6fc355e":
                errors.append(f"{sid}:unexpected_legacy_decoder:{st.legacy_decoder_id}")
            if st.readiness != (bool(body.get("ok")) and bool(body.get("runtimeReady", True))):
                errors.append(f"{sid}:readiness_mismatch:{st.readiness}")
            ident = parse_identity_from_status(body)
            if ident.pid is not None:
                errors.append(f"{sid}:expected_redacted_pid_none,got={ident.pid}")
            parsed_positive += 1
        elif sid == "status.unauth":
            out = classify_write_http_response(
                status_code, json.dumps(body).encode("utf-8"), action_id=sid, action_kind="status"
            )
            if out.kind != "rejected":
                errors.append(f"{sid}:expected_rejected_401,got={out}")
            parsed_rejected += 1
        elif sid == "present_capture.ok":
            headers = {str(k).lower(): str(v) for k, v in (item.get("headers") or {}).items()}
            w = parse_optional_int(headers.get("x-frame-width"))
            h = parse_optional_int(headers.get("x-frame-height"))
            uf = parse_optional_int(headers.get("x-unity-frame"))
            fmt = (headers.get("x-frame-format") or "").strip().lower()
            byte_len = body.get("byteLength") if isinstance(body, dict) else None
            if fmt != "bgr24" or w is None or h is None or uf is None or byte_len != w * h * 3:
                errors.append(f"{sid}:invalid_frame_headers:{headers},byteLength={byte_len}")
            parsed_positive += 1
        elif sid == "present_capture.unavailable":
            if status_code != 503 or body.get("ok") is not False:
                errors.append(f"{sid}:expected_503_not_ok")
            parsed_rejected += 1
        elif method == "POST" and path in ("/call", "/input/tap", "/input/text", "/input/backspace"):
            out = classify_write_http_response(
                status_code, json.dumps(body).encode("utf-8"), action_id=sid, action_kind=path
            )
            if polarity == "positive":
                if out.kind != "accepted":
                    errors.append(f"{sid}:expected_accepted_write,got={out}")
                parsed_positive += 1
            else:
                if out.kind != "rejected":
                    errors.append(f"{sid}:expected_rejected_write,got={out}")
                parsed_rejected += 1
        elif sid.startswith("bound_graceful_exit."):
            if polarity == "positive":
                if status_code != 200 or body.get("ok") is not True:
                    errors.append(f"{sid}:expected_200_ok")
                if "closing" in body and "exiting" not in body:
                    drift_notes.append("bound_graceful_exit.ok uses 'closing' (legacy fixture used 'exiting')")
                parsed_positive += 1
            else:
                if status_code != 409 or "session_mismatch" not in str(body.get("error") or ""):
                    errors.append(f"{sid}:expected_409_session_mismatch")
                parsed_rejected += 1
        elif sid == "r2_exam_direct.ok":
            pt = DecisionPoint(binding_key="pid=42420|dir=synth", exam_id="r2:1", decision_id=1, sample_id=sid)
            snap = decode_r2_ui_snapshot(body, point=pt, declared_capabilities=frozenset(bundle_caps))
            sel = R2Selector(binding_key="pid=42420|dir=synth", exam_id="r2:1", exam_label="r2")
            choice = sel.select(pt, snap, lambda: {"remaining_turns": 1, "hp": 1, "score": 999})
            if (
                snap is None
                or choice.kind != "direct"
                or choice.values is None
                or choice.values.score != 0
                or choice.values.hp != 17
                or choice.values.remaining_turns != 9
                or snap.exam_instance_id != "exam-0x1234"
                or snap.state_seq != 3
                or snap.snapshot_seq != 8
            ):
                errors.append(f"{sid}:unexpected_r2_parse:snap={snap},choice={choice}")
            parsed_positive += 1
        elif sid in (
            "r2_exam_direct.unavailable",
            "unity_ui_snapshot.runtime_not_ready",
            "ui_snapshot_seq.runtime_not_ready",
        ):
            pt = DecisionPoint(binding_key="pid=42420|dir=synth", exam_id="r2:1", decision_id=2, sample_id=sid)
            snap = decode_r2_ui_snapshot(body, point=pt, declared_capabilities=frozenset(bundle_caps))
            sel = R2Selector(binding_key="pid=42420|dir=synth", exam_id="r2:1", exam_label="r2")
            fb = {"remaining_turns": 4, "hp": 15, "score": 320}
            choice = sel.select(pt, snap, lambda _fb=fb: _fb)
            if choice.kind != "vision":
                errors.append(f"{sid}:expected_vision_fallback,got={choice}")
            parsed_rejected += 1
        elif sid in ("unity_ui_snapshot.ok", "ui_snapshot_seq.ok"):
            pt = DecisionPoint(binding_key="pid=42420|dir=synth", exam_id="r2:1", decision_id=3, sample_id=sid)
            snap_strict = decode_r2_ui_snapshot(
                body, point=pt, declared_capabilities=frozenset(bundle_caps), allow_legacy_ui_texts=False
            )
            if snap_strict is None or snap_strict.available is not False or snap_strict.snapshot_seq != 8:
                errors.append(f"{sid}:expected_strict_unavailable_with_seq8,got={snap_strict}")
            parsed_positive += 1

    return {
        "ok": not errors,
        "errors": errors,
        "drift_notes": drift_notes,
        "sample_count": len(samples),
        "parsed_positive": parsed_positive,
        "parsed_rejected": parsed_rejected,
        "g_serializer_checked": g_checked,
        "serializer_checks": serializer_checks,
        "provenance": {
            "sourceSha": source_sha,
            "protocolVersion": manifest.get("protocolVersion"),
            "pluginVersion": manifest.get("pluginVersion"),
            "dllSha256": manifest.get("dllSha256"),
            "bundleFileSha256": got_file_sha,
            "canonicalBundleSha256": got_canon_sha,
        },
    }


def check_protocol_vectors(
    vectors_path: Path,
    gaku_repo: Path | None,
    *,
    r4g_vectors_path: Path | None = None,
    r4g_manifest_path: Path | None = None,
) -> CheckResult:
    """校验脱敏协议向量无敏感信息，在 G 仓存在时核对源码键名一致性，并验证 R4-G 正式解析器消费。"""
    raw_text = vectors_path.read_text(encoding="utf-8")
    data = json.loads(raw_text)

    pii_hits: list[str] = []
    for bad_pat in (
        r"C:\\Users\\",
        r"/Users/",
        r"producerId[\"']?\s*:\s*[\"']?[A-Za-z0-9_-]{6,}",
        r"Bearer\s+[A-Za-z0-9._-]{16,}",
    ):
        if re.search(bad_pat, raw_text):
            pii_hits.append(bad_pat)

    if not data.get("sanitized"):
        pii_hits.append("sanitized_flag_false")

    versions = data.get("versions") or {}
    r2_snaps = data.get("r2_snapshots") or {}
    has_accept = any(v.get("expected") == "accept" for v in r2_snaps.values())
    has_reject = any(v.get("expected", "").startswith("reject") for v in r2_snaps.values())
    if not (len(versions) >= 3 and has_accept and has_reject):
        return CheckResult(
            id="protocol_vectors",
            title="脱敏协议向量与 G 源码一致性",
            status="failed",
            summary="脱敏协议向量缺少必要版本画像或正反对照样例",
            details={"versions": list(versions.keys()), "has_accept": has_accept, "has_reject": has_reject},
        )

    g_mismatches: list[str] = []
    g_checked = False
    if gaku_repo is not None and (gaku_repo / ".git").exists():
        g_checked = True
        req = data.get("required_g_source_keys") or {}
        cpp_6fc = _git_text(gaku_repo, "show", "6fc355e:src/GakuAutoToolsPlugin.cpp").stdout
        ui_6fc = _git_text(gaku_repo, "show", "6fc355e:src/Il2CppUiProbe.hpp").stdout
        for k in req.get("6fc355e", {}).get("plugin_cpp", []):
            if k not in cpp_6fc:
                g_mismatches.append(f"6fc355e:GakuAutoToolsPlugin.cpp missing {k}")
        for k in req.get("6fc355e", {}).get("ui_probe_hpp", []):
            if k not in ui_6fc:
                g_mismatches.append(f"6fc355e:Il2CppUiProbe.hpp missing {k}")

        cpp_d97 = _git_text(gaku_repo, "show", "d97cc20:src/GakuAutoToolsPlugin.cpp").stdout
        for k in req.get("d97cc20", {}).get("plugin_cpp_present", []):
            if k not in cpp_d97:
                g_mismatches.append(f"d97cc20:GakuAutoToolsPlugin.cpp missing {k}")
        for k in req.get("d97cc20", {}).get("plugin_cpp_absent", []):
            if k in cpp_d97:
                g_mismatches.append(f"d97cc20:GakuAutoToolsPlugin.cpp unexpectedly has {k}")

        cpp_25f = _git_text(gaku_repo, "show", "25ffe01:src/GakuAutoToolsPlugin.cpp").stdout
        for k in req.get("25ffe01", {}).get("plugin_cpp_absent", []):
            if k in cpp_25f:
                g_mismatches.append(f"25ffe01:GakuAutoToolsPlugin.cpp unexpectedly has {k}")

    r4g_bundle = r4g_vectors_path or (vectors_path.parent / "r4g_protocol_vectors.json")
    r4g_manifest = r4g_manifest_path or (vectors_path.parent / "gaku_protocol_manifest.json")
    r4g_res: dict[str, Any] | None = None
    r4g_errors: list[str] = []
    if r4g_bundle.is_file() and r4g_manifest.is_file():
        r4g_res = verify_r4g_protocol_bundle(r4g_bundle, r4g_manifest, gaku_repo)
        if not r4g_res["ok"]:
            r4g_errors = list(r4g_res["errors"])
    else:
        missing_r4g = [p.name for p in (r4g_bundle, r4g_manifest) if not p.is_file()]
        r4g_errors = [f"missing_r4g_artifacts:{','.join(missing_r4g)}"]

    if pii_hits or g_mismatches or r4g_errors:
        return CheckResult(
            id="protocol_vectors",
            title="脱敏协议向量与 G 源码一致性",
            status="failed",
            summary=f"向量校验失败：PII={pii_hits}, G源码不匹配={g_mismatches}, R4G={r4g_errors}",
            details={
                "pii_hits": pii_hits,
                "g_mismatches": g_mismatches,
                "r4g_errors": r4g_errors,
                "r4g": r4g_res,
            },
        )

    status = "verified" if g_checked else "unverified"
    r4g_note = (
        f"，R4-G 正式解析 {r4g_res['sample_count']} 样本（pos={r4g_res['parsed_positive']}, rej={r4g_res['parsed_rejected']}）"
        if r4g_res is not None
        else ""
    )
    summary = (
        f"脱敏向量合规（{len(versions)} 版本画像，{len(r2_snaps)} 个 R2 用例{r4g_note}），与 G 三个提交源码键名一致"
        if g_checked
        else f"脱敏向量合规{r4g_note}，但本地 G 仓不可用导致源码键对照标为 unverified"
    )
    return CheckResult(
        id="protocol_vectors",
        title="脱敏协议向量与 G 源码一致性",
        status=status,
        summary=summary,
        details={
            "versions": list(versions.keys()),
            "r2_snapshot_count": len(r2_snaps),
            "g_checked": g_checked,
            "r4g": r4g_res,
        },
    )


def _parse_junit(xml_path: Path) -> dict[str, Any]:
    root = ET.parse(xml_path).getroot()
    cases = root.findall(".//testcase")
    skipped = sum(1 for c in cases if c.find("skipped") is not None)
    failed = sum(1 for c in cases if c.find("failure") is not None or c.find("error") is not None)
    total = len(cases)
    passed = max(0, total - skipped - failed)
    return {"total": total, "passed": passed, "skipped": skipped, "failed": failed}


def evaluate_h01_check(returncode: int, junit: dict[str, Any]) -> tuple[str, str]:
    """判定存量 H01 用例状态：仅当 1/1 真实通过且 0 跳过才标 verified，跳过/未收集/失败一律 unverified。"""
    total = int(junit.get("total") or 0)
    passed = int(junit.get("passed") or 0)
    skipped = int(junit.get("skipped") or 0)
    failed = int(junit.get("failed") or 0)
    if skipped > 0 or total == 0:
        return (
            "unverified",
            f"H01 报告用例被跳过或未收集（total={total}, passed={passed}, skipped={skipped}），禁止标为 verified",
        )
    if returncode == 0 and total == 1 and passed == 1 and failed == 0:
        return ("verified", "H01 报告用例已通过（1/1 passed, 0 skipped）")
    return (
        "unverified",
        f"复现存量缺陷：test_t6_report_summarizes_r2_direct_and_fallback_reasons 未通过（failed={failed}, rc={returncode}，列为 unverified）",
    )


def check_pytest_compat_suite(repo_root: Path, python_exe: Path, gaku_repo: Path | None) -> list[CheckResult]:
    """运行离线兼容套件并单独核对 H01。"""
    env = _clean_import_env()
    env.pop("HIRO_GAKU_REPO", None)
    if gaku_repo is not None:
        env["HIRO_GAKU_REPO"] = str(gaku_repo.resolve())
    out: list[CheckResult] = []

    with tempfile.TemporaryDirectory() as td:
        xml_core = Path(td) / "core_compat.xml"
        proc_core = subprocess.run(
            [
                str(python_exe),
                "-B",
                "-m",
                "pytest",
                "-p",
                "no:cacheprovider",
                "-q",
                f"--junitxml={xml_core}",
                *CORE_COMPAT_PYTEST_FILES,
            ],
            cwd=repo_root,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        j_core = _parse_junit(xml_core) if xml_core.is_file() else {"total": 0, "passed": 0, "skipped": 0, "failed": 1}
        core_ok = (
            proc_core.returncode == 0
            and j_core["total"] > 0
            and j_core["passed"] == j_core["total"]
            and j_core["skipped"] == 0
            and j_core["failed"] == 0
        )
        out.append(
            CheckResult(
                id="pytest_compat_core",
                title="M0 契约与 DMM 核心离线测试集",
                status="verified" if core_ok else "failed",
                summary=f"用例 {j_core['total']}，通过 {j_core['passed']}，失败 {j_core['failed']}，跳过 {j_core['skipped']}",
                details={"junit": j_core, "tail": (proc_core.stdout + "\n" + proc_core.stderr)[-2000:]},
            )
        )

        xml_r2 = Path(td) / "r2_direct.xml"
        proc_r2 = subprocess.run(
            [
                str(python_exe),
                "-B",
                "-m",
                "pytest",
                "-p",
                "no:cacheprovider",
                "-q",
                f"--junitxml={xml_r2}",
                R2_DIRECT_TEST_FILE,
            ],
            cwd=repo_root,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        j_r2 = _parse_junit(xml_r2) if xml_r2.is_file() else {"total": 0, "passed": 0, "skipped": 0, "failed": 1}
        r2_ok = (
            proc_r2.returncode == 0
            and j_r2["total"] > 0
            and j_r2["passed"] == j_r2["total"]
            and j_r2["skipped"] == 0
            and j_r2["failed"] == 0
        )
        out.append(
            CheckResult(
                id="pytest_r2_direct",
                title="R2 直接读数离线套件（含 H01 报告用例）",
                status="verified" if r2_ok else "failed",
                summary=f"用例 {j_r2['total']}，通过 {j_r2['passed']}，失败 {j_r2['failed']}，跳过 {j_r2['skipped']}",
                details={"junit": j_r2, "tail": (proc_r2.stdout + "\n" + proc_r2.stderr)[-1500:]},
            )
        )

        xml_h01 = Path(td) / "h01.xml"
        proc_h01 = subprocess.run(
            [
                str(python_exe),
                "-B",
                "-m",
                "pytest",
                "-p",
                "no:cacheprovider",
                "-q",
                f"--junitxml={xml_h01}",
                f"{R2_DIRECT_TEST_FILE}::{KNOWN_H01_REPORT_TEST}",
            ],
            cwd=repo_root,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        j_h01 = _parse_junit(xml_h01) if xml_h01.is_file() else {"total": 0, "passed": 0, "skipped": 0, "failed": 1}
        h01_ok = (
            proc_h01.returncode == 0
            and j_h01["total"] == 1
            and j_h01["passed"] == 1
            and j_h01["skipped"] == 0
            and j_h01["failed"] == 0
        )
        out.append(
            CheckResult(
                id="known_h01_report_defect",
                title="H01 空决策报告回归用例（已撤销豁免，必验）",
                status="verified" if h01_ok else "failed",
                summary=(
                    "H01 报告用例已通过（1/1 passed, 0 skipped）"
                    if h01_ok
                    else f"H01 报告用例未通过（total={j_h01['total']}, passed={j_h01['passed']}, failed={j_h01['failed']}, skipped={j_h01['skipped']}, rc={proc_h01.returncode}）"
                ),
                details={
                    "returncode": proc_h01.returncode,
                    "junit": j_h01,
                    "tail": (proc_h01.stdout + "\n" + proc_h01.stderr)[-800:],
                },
            )
        )
    return out


def _resolve_gate_base_ref(repo_root: Path, base_ref: str | None, fallback_sha: str | None = None) -> str | None:
    candidates: list[str] = []
    if base_ref:
        candidates.append(base_ref)
    candidates.extend(["origin/main", "main"])
    if fallback_sha:
        candidates.append(fallback_sha)
    for cand in candidates:
        if _rev_parse(repo_root, cand) is not None:
            return cand
    return base_ref


def check_pstack_gate(
    repo_root: Path, python_exe: Path, base_ref: str | None, *, fallback_sha: str | None = None
) -> list[CheckResult]:
    """复用现有 tools/pstack_gate.py 工程门禁，拆清必验守卫/lint 与环境相关的 basedpyright。"""
    resolved_base = _resolve_gate_base_ref(repo_root, base_ref, fallback_sha)
    with tempfile.TemporaryDirectory() as td:
        out_json = Path(td) / "gate.json"
        cmd = [str(python_exe), "tools/pstack_gate.py", "--python", str(python_exe), "--json", str(out_json)]
        if resolved_base:
            cmd.extend(["--base-ref", resolved_base])
        proc = subprocess.run(
            cmd,
            cwd=repo_root,
            env=_clean_import_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        gdata = json.loads(out_json.read_text(encoding="utf-8")) if out_json.is_file() else {"ok": False}
        steps = gdata.get("steps") or {}
        guard_step = steps.get("pytest_guards") or {}
        guard_j = guard_step.get("junit") or {}
        ruff_chk = steps.get("ruff_check") or {}
        ruff_fmt = steps.get("ruff_format") or {}
        bp = steps.get("basedpyright") or {}
        rat = steps.get("baseline_ratchet") or {}
        env_profile = gdata.get("env_profile")

        guards_and_lint_ok = (
            bool(guard_step.get("ok"))
            and bool(ruff_chk.get("ok"))
            and bool(ruff_fmt.get("ok"))
            and bool(rat.get("ok"))
            and (guard_j.get("total") or 0) > 0
            and (guard_j.get("skipped") or 0) == 0
        )
        guards_summary = (
            f"守卫回放 {guard_j.get('total')} 例(跳过 {guard_j.get('skipped')})、"
            f"ruff 与基线(新增 {rat.get('added_total')}) {'全过' if guards_and_lint_ok else '存在失败'}"
        )

        bp_ok = bool(bp.get("ok"))
        if bp_ok:
            bp_status = "verified"
            bp_summary = f"basedpyright ({env_profile}) 0 错误"
        elif env_profile == "local-play":
            bp_status = "unverified"
            bp_summary = (
                f"local-play 环境下报 {bp.get('error_count')} 处存量环境差异，缺 ci-dev 解释器故标为 unverified"
            )
        else:
            bp_status = "failed"
            bp_summary = f"basedpyright ({env_profile}) 失败：{bp.get('error_count')} 处错误"

        return [
            CheckResult(
                id="pstack_offline_guards_and_lint",
                title="pstack 守卫回放、ruff 与基线棘轮（必验）",
                status="verified" if guards_and_lint_ok else "failed",
                summary=guards_summary,
                details={
                    "env_profile": env_profile,
                    "pytest_guards": guard_j,
                    "ruff_check_ok": ruff_chk.get("ok"),
                    "ruff_format_ok": ruff_fmt.get("ok"),
                    "baseline_ratchet": rat,
                },
            ),
            CheckResult(
                id="pstack_basedpyright_ci_dev",
                title="pstack 全仓 basedpyright 类型门禁（ci-dev 口径）",
                status=bp_status,
                summary=bp_summary,
                details={
                    "env_profile": env_profile,
                    "error_count": bp.get("error_count"),
                    "returncode": proc.returncode,
                },
            ),
        ]


def _run_tlc_dir(spec_dir: Path, spec_name: str, cfg_name: str, jar_path: Path, java_bin: str) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="tlc-meta-") as metadir:
        proc = subprocess.run(
            [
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
                cfg_name,
                spec_name,
            ],
            cwd=spec_dir,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        text = proc.stdout + "\n" + proc.stderr
        states_m = re.search(r"(\d+)\s+states generated,\s+(\d+)\s+distinct states found", text)
        inv_m = re.search(r"Error:\s+Invariant\s+(\w+)\s+is violated\.", text)
        return {
            "returncode": proc.returncode,
            "ok": proc.returncode == 0 and "Model checking completed. No error has been found." in text,
            "states_generated": int(states_m.group(1)) if states_m else None,
            "distinct_states": int(states_m.group(2)) if states_m else None,
            "violated_invariant": inv_m.group(1) if inv_m else None,
            "tail": "\n".join(text.splitlines()[-12:]),
        }


def check_formal_tlc(repo_root: Path, tla_jar: Path | None) -> list[CheckResult]:
    """审计主线与已提交候选分支的 TLA+ 形式化规约。"""
    results: list[CheckResult] = []
    java_bin = shutil.which("java") or (os.environ.get("JAVA") or "").strip()
    has_main_formal = (repo_root / "formal").is_dir()

    if not has_main_formal:
        results.append(
            CheckResult(
                id="formal_main_branch",
                title="H main 形式化规约覆盖状态",
                status="unverified",
                summary="H main 当前未合入 formal/ 规约（input_freeze/lifecycle/components 位于候选分支）",
                details={"reason": "not_merged_to_main"},
            )
        )
    elif tla_jar is None or not tla_jar.is_file() or not java_bin:
        results.append(
            CheckResult(
                id="formal_main_branch",
                title="工作树形式化规约正/负向 TLC 验证",
                status="unverified",
                summary="缺少 Java 或本地 tla2tools.jar，跳过离线 TLC 模型检验",
                details={"tla_jar": str(tla_jar) if tla_jar else None, "java": java_bin},
            )
        )
    else:
        positive_specs = (
            ("formal/dmm_input_freeze", "GakuInputFreeze.tla", "GakuInputFreeze.cfg"),
            ("formal/dmm_lifecycle", "DmmLifecycle.tla", "DmmLifecycle.cfg"),
            ("formal/dmm_components", "DmmComponents.tla", "DmmComponents.cfg"),
        )
        negative_specs = (
            ("formal/dmm_input_freeze", "GakuInputFreeze.tla", "LegacyPartial.cfg", "ConnectedRequiresFullIdentity"),
            ("formal/dmm_input_freeze", "GakuInputFreeze.tla", "LegacyProvider.cfg", "VerifyRequiresFreshFrame"),
            ("formal/dmm_input_freeze", "GakuInputFreeze.tla", "LegacyPresent.cfg", "VerifyRequiresFreshFrame"),
            ("formal/dmm_input_freeze", "GakuInputFreeze.tla", "LegacyMemoryOnly.cfg", "UnknownRemainsFrozen"),
            (
                "formal/dmm_input_freeze",
                "GakuInputFreeze.tla",
                "LegacyNoPostAcceptObserve.cfg",
                "RequirePostAcceptObserve",
            ),
            (
                "formal/dmm_input_freeze",
                "GakuInputFreeze.tla",
                "LegacyFrozenPostBypass.cfg",
                "ZeroPostWhileFrozen",
            ),
            (
                "formal/dmm_input_freeze",
                "GakuInputFreeze.tla",
                "LegacyBlindUnfreeze.cfg",
                "StrictManualRecovery",
            ),
            (
                "formal/dmm_components",
                "DmmComponents.tla",
                "LegacyAllowTaskWhilePending.cfg",
                "NormalTasksBlockedWhilePending",
            ),
            (
                "formal/dmm_components",
                "DmmComponents.tla",
                "LegacyOverwriteUserMod.cfg",
                "NoPartialRollbackCorruption",
            ),
            (
                "formal/dmm_components",
                "DmmComponents.tla",
                "LegacyUnverifiedRollback.cfg",
                "NoPartialRollbackCorruption",
            ),
            (
                "formal/dmm_components",
                "DmmComponents.tla",
                "LegacyVerifyBypassPending.cfg",
                "NoMutationWhilePendingInput",
            ),
            (
                "formal/dmm_components",
                "DmmComponents.tla",
                "LegacyDropActiveComb.cfg",
                "RollbackPreservesCommittedComb",
            ),
            (
                "formal/dmm_lifecycle",
                "DmmLifecycle.tla",
                "LegacySplitLockRoot.cfg",
                "MutualExclusionAcrossOwners",
            ),
        )
        main_runs: list[dict[str, Any]] = []
        main_failed = False
        for rel_dir, tla_name, cfg_name in positive_specs:
            tlc_res = _run_tlc_dir(repo_root / rel_dir, tla_name, cfg_name, tla_jar, java_bin)
            if not tlc_res["ok"]:
                main_failed = True
            main_runs.append({"kind": "positive", "spec": f"{rel_dir}/{cfg_name}", **tlc_res})
        for rel_dir, tla_name, cfg_name, expected_inv in negative_specs:
            tlc_res = _run_tlc_dir(repo_root / rel_dir, tla_name, cfg_name, tla_jar, java_bin)
            expected_hit = tlc_res["returncode"] == 12 and tlc_res.get("violated_invariant") == expected_inv
            if not expected_hit:
                main_failed = True
            main_runs.append(
                {
                    "kind": "negative",
                    "spec": f"{rel_dir}/{cfg_name}",
                    "expected_invariant": expected_inv,
                    "expected_hit": expected_hit,
                    **tlc_res,
                }
            )
        pos_passed = sum(1 for r in main_runs if r["kind"] == "positive" and r["ok"])
        neg_hit = sum(1 for r in main_runs if r["kind"] == "negative" and r.get("expected_hit"))
        results.append(
            CheckResult(
                id="formal_main_branch",
                title="工作树形式化规约正/负向 TLC 验证",
                status="failed" if main_failed else "verified",
                summary=(
                    f"正向 {pos_passed}/{len(positive_specs)} 项通过、"
                    f"负向 {neg_hit}/{len(negative_specs)} 项触发预期反例"
                ),
                details={"runs": main_runs},
            )
        )
    return results


def audit_core_isolation(repo_root: Path, *, extra_core_files: dict[str, str] | None = None) -> dict[str, Any]:
    """AST 审计：hiro_local_core 零反向依赖及 zero-I/O，gaku_client 零导入 hiro。"""
    core_root = repo_root / "packages" / "hiro_local_core" / "src"
    client_root = repo_root / "src" / "hiro_local" / "gaku_client"
    store_root = repo_root / "src" / "hiro_local" / "store"
    violations: list[str] = []
    scanned_core = 0
    scanned_client = 0
    scanned_store = 0

    def _scan_file(path: Path, rel: str, forbidden: tuple[str, ...]) -> None:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".", 1)[0]
                    if top in forbidden or alias.name in forbidden:
                        violations.append(f"{rel}:{node.lineno} import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".", 1)[0]
                if top in forbidden or node.module in forbidden:
                    violations.append(f"{rel}:{node.lineno} from {node.module}")

    if core_root.is_dir():
        for p in sorted(core_root.rglob("*.py")):
            if "__pycache__" in p.parts:
                continue
            scanned_core += 1
            _scan_file(p, p.relative_to(repo_root).as_posix(), FORBIDDEN_CORE_IMPORTS)

    if extra_core_files:
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            for rel, code in extra_core_files.items():
                fp = tdp / rel
                fp.parent.mkdir(parents=True, exist_ok=True)
                fp.write_text(code, encoding="utf-8")
                _scan_file(fp, rel, FORBIDDEN_CORE_IMPORTS)

    if client_root.is_dir():
        for p in sorted(client_root.rglob("*.py")):
            if "__pycache__" in p.parts:
                continue
            scanned_client += 1
            _scan_file(p, p.relative_to(repo_root).as_posix(), ("hiro",))

    if store_root.is_dir():
        for p in sorted(store_root.rglob("*.py")):
            if "__pycache__" in p.parts:
                continue
            scanned_store += 1
            _scan_file(p, p.relative_to(repo_root).as_posix(), ("hiro",))

    return {
        "ok": not violations and scanned_core > 0,
        "scanned_core": scanned_core,
        "scanned_client": scanned_client,
        "scanned_store": scanned_store,
        "violations": violations,
    }


def check_core_isolation(repo_root: Path) -> CheckResult:
    audit = audit_core_isolation(repo_root)
    return CheckResult(
        id="core_isolation",
        title="独立核心与协议客户端导入边界审计",
        status="verified" if audit["ok"] else "failed",
        summary=(
            f"扫描 core {audit['scanned_core']} 文件、gaku_client {audit['scanned_client']} 文件、"
            f"store {audit['scanned_store']} 文件，越界导入 {len(audit['violations'])}"
        ),
        details=audit,
    )


def _venv_python(venv_dir: Path) -> Path:
    win = venv_dir / "Scripts" / "python.exe"
    return win if win.is_file() else (venv_dir / "bin" / "python")


def _clean_import_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k.upper() not in {"PYTHONPATH", "VIRTUAL_ENV"}} | {
        "PYTHONIOENCODING": "utf-8"
    }


def _build_wheel(pkg_dir: Path, python_exe: Path, dist_dir: Path) -> tuple[Path | None, str]:
    with tempfile.TemporaryDirectory(prefix="wheel-src-") as src_td:
        build_src = Path(src_td) / "pkg"
        shutil.copytree(
            pkg_dir,
            build_src,
            ignore=shutil.ignore_patterns(
                ".git",
                ".venv",
                "__pycache__",
                "build",
                "dist",
                "*.egg-info",
                "cache",
                "resources",
                "traces",
                "reports",
                "datasets",
                "vendor",
                "app",
                "formal",
            ),
        )
        uv_bin = shutil.which("uv")
        if uv_bin:
            for extra in (["--offline"], []):
                proc = subprocess.run(
                    [uv_bin, "build", "--wheel", *extra, "--out-dir", str(dist_dir)],
                    cwd=build_src,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    check=False,
                )
                wheels = sorted(dist_dir.glob("*.whl"))
                if proc.returncode == 0 and len(wheels) == 1:
                    return wheels[0], proc.stdout + "\n" + proc.stderr
        proc_pip = subprocess.run(
            [
                str(python_exe),
                "-m",
                "pip",
                "wheel",
                "--no-deps",
                "--no-build-isolation",
                str(build_src),
                "-w",
                str(dist_dir),
            ],
            cwd=build_src,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        wheels = sorted(dist_dir.glob("*.whl"))
        if proc_pip.returncode == 0 and len(wheels) == 1:
            return wheels[0], proc_pip.stdout + "\n" + proc_pip.stderr
        return None, (proc_pip.stdout + "\n" + proc_pip.stderr)[-1500:]


def _install_into_blank_venv(
    python_exe: Path, venv_dir: Path, wheel_path: Path, *, no_deps: bool
) -> tuple[Path | None, str]:
    uv_bin = shutil.which("uv")
    if uv_bin:
        mk = subprocess.run(
            [uv_bin, "venv", "--offline", "--python", str(python_exe), str(venv_dir)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if mk.returncode != 0:
            mk = subprocess.run(
                [uv_bin, "venv", "--python", str(python_exe), str(venv_dir)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
        if mk.returncode != 0:
            return None, mk.stderr
        vpy = _venv_python(venv_dir)
        inst_cmd = [uv_bin, "pip", "install", "--offline", "--python", str(vpy)]
        if no_deps:
            inst_cmd.append("--no-deps")
        inst_cmd.append(str(wheel_path))
        inst = subprocess.run(inst_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
        if inst.returncode != 0:
            inst = subprocess.run(
                [uv_bin, "pip", "install", "--python", str(vpy), *(["--no-deps"] if no_deps else []), str(wheel_path)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
        return (vpy if inst.returncode == 0 else None), (inst.stdout + "\n" + inst.stderr)[-1500:]

    mk = subprocess.run([str(python_exe), "-m", "venv", str(venv_dir)], capture_output=True, text=True, check=False)
    if mk.returncode != 0:
        return None, mk.stderr
    vpy = _venv_python(venv_dir)
    inst = subprocess.run(
        [str(vpy), "-m", "pip", "install", *(["--no-deps"] if no_deps else []), str(wheel_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    return (vpy if inst.returncode == 0 else None), (inst.stdout + "\n" + inst.stderr)[-1500:]


def check_core_standalone_tests(repo_root: Path, python_exe: Path) -> CheckResult:
    """构建独立 hiro_local_core wheel 并安装到空白 venv（无 hiro、无 PYTHONPATH）运行核心单测。"""
    repo_root = repo_root.resolve()
    core_pkg = repo_root / "packages" / "hiro_local_core"
    core_tests = core_pkg / "tests"
    with tempfile.TemporaryDirectory(prefix="core-wheel-") as td:
        tdp = Path(td)
        wheel, build_log = _build_wheel(core_pkg, python_exe, tdp / "dist")
        if wheel is None:
            return CheckResult(
                id="core_standalone_tests",
                title="hiro_local_core 脱离 Hiro 独立单测",
                status="failed",
                summary="hiro_local_core wheel 构建失败",
                details={"build_log": build_log},
            )
        vpy, inst_log = _install_into_blank_venv(python_exe, tdp / "venv", wheel, no_deps=True)
        if vpy is None:
            return CheckResult(
                id="core_standalone_tests",
                title="hiro_local_core 脱离 Hiro 独立单测",
                status="failed",
                summary="hiro_local_core wheel 安装失败",
                details={"install_log": inst_log},
            )
        env = _clean_import_env()
        no_hiro = subprocess.run(
            [str(vpy), "-c", "import hiro"],
            cwd=tdp,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        hiro_absent = no_hiro.returncode != 0 and "ModuleNotFoundError" in no_hiro.stderr
        proc = subprocess.run(
            [str(vpy), "-B", "-m", "unittest", "discover", "-s", str(core_tests), "-v"],
            cwd=tdp,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        ut_out = proc.stdout + "\n" + proc.stderr
        m_ran = re.search(r"Ran\s+(\d+)\s+tests?", ut_out)
        ran_count = int(m_ran.group(1)) if m_ran else 0
        m_skip = re.search(r"skipped=(\d+)", ut_out)
        skip_count = int(m_skip.group(1)) if m_skip else 0
        ok = hiro_absent and proc.returncode == 0 and ran_count > 0 and skip_count == 0
        return CheckResult(
            id="core_standalone_tests",
            title="hiro_local_core 脱离 Hiro 独立单测",
            status="verified" if ok else "failed",
            summary=(
                f"hiro_local_core 独立 wheel 脱离 Hiro 运行通过（{ran_count} 例，跳过 0）"
                if ok
                else f"hiro_local_core 独立 wheel 单测未通过（ran={ran_count}, skipped={skip_count}, rc={proc.returncode}）"
            ),
            details={
                "wheel": wheel.name,
                "hiro_absent": hiro_absent,
                "ran": ran_count,
                "skipped": skip_count,
                "returncode": proc.returncode,
                "tail": ut_out[-1500:],
            },
        )


def check_packaging_wheel_install(repo_root: Path, python_exe: Path) -> CheckResult:
    """构建根包 wheel 并在干净环境（无 PYTHONPATH、非源码 cwd）验证真实入口导入且位于 site-packages。"""
    repo_root = repo_root.resolve()
    with tempfile.TemporaryDirectory(prefix="hiro-wheel-") as td:
        tdp = Path(td)
        wheel, build_log = _build_wheel(repo_root, python_exe, tdp / "dist")
        if wheel is None:
            return CheckResult(
                id="packaging_wheel_install",
                title="正式 wheel 打包与干净环境入口导入",
                status="failed",
                summary="hiro-gakumas-hero wheel 构建失败",
                details={"build_log": build_log},
            )
        vpy, inst_log = _install_into_blank_venv(python_exe, tdp / "venv", wheel, no_deps=False)
        if vpy is None:
            return CheckResult(
                id="packaging_wheel_install",
                title="正式 wheel 打包与干净环境入口导入",
                status="failed",
                summary="hiro-gakumas-hero wheel 安装失败",
                details={"install_log": inst_log},
            )
        probe = (
            "import json, pathlib\n"
            "import hiro_local_core, hiro_local, hiro.devices.gaku_autotools, "
            "hiro.devices.dmm_components, hiro.devices.exam_direct, hiro.cli.main\n"
            "mods = [hiro_local_core, hiro_local, hiro.devices.gaku_autotools, "
            "hiro.devices.dmm_components, hiro.devices.exam_direct, hiro.cli.main]\n"
            "print(json.dumps({m.__name__: str(pathlib.Path(m.__file__).resolve()) for m in mods}))\n"
        )
        proc = subprocess.run(
            [str(vpy), "-c", probe],
            cwd=tdp,
            env=_clean_import_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if proc.returncode != 0:
            return CheckResult(
                id="packaging_wheel_install",
                title="正式 wheel 打包与干净环境入口导入",
                status="failed",
                summary="正式 wheel 安装后真实入口导入失败",
                details={"returncode": proc.returncode, "stderr": proc.stderr[-1500:]},
            )
        paths = json.loads(proc.stdout)
        repo_res = str(repo_root.resolve())
        leaked = {k: v for k, v in paths.items() if v.startswith(repo_res) or "site-packages" not in v}
        ok = not leaked
        return CheckResult(
            id="packaging_wheel_install",
            title="正式 wheel 打包与干净环境入口导入",
            status="verified" if ok else "failed",
            summary="正式 wheel 安装在干净环境导入全部真实入口且均位于 site-packages"
            if ok
            else f"存在非 site-packages 路径泄漏：{leaked}",
            details={"wheel": wheel.name, "paths": paths, "leaked": leaked},
        )


def check_go_desktop_contract(repo_root: Path) -> CheckResult:
    """运行 Go 桌面端 DMM 契约、升级恢复与设置界面测试。"""
    go_bin = shutil.which("go")
    app_dir = repo_root / "app"
    if not go_bin or not app_dir.is_dir():
        return CheckResult(
            id="go_desktop_contract",
            title="Go 桌面端组件契约与设置界面测试",
            status="unverified",
            summary="缺少 go 工具链或 app 目录，跳过桌面端契约测试",
        )
    p1 = subprocess.run(
        [go_bin, "test", "-v", "-run", "Dmm|DMM|Decode|Recover|SettingsCache|TestPlanWindows", "."],
        cwd=app_dir,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    p2 = subprocess.run(
        [go_bin, "test", "-v", "./plugins/settings"],
        cwd=app_dir,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    go_out1 = p1.stdout + p1.stderr
    go_out2 = p2.stdout + p2.stderr
    p1_pass = len(re.findall(r"^--- PASS:", go_out1, re.MULTILINE))
    p2_pass = len(re.findall(r"^--- PASS:", go_out2, re.MULTILINE))
    p1_skips = re.findall(r"^--- SKIP:\s*(\S+)", go_out1, re.MULTILINE)
    p2_skips = re.findall(r"^--- SKIP:\s*(\S+)", go_out2, re.MULTILINE)
    # Only explicit HIRO_PREVIEW_OUT screenshot-generation tests may skip in headless verification.
    allowed_preview_skips = frozenset(
        {
            "TestPreviewDataBlock",
            "TestPreviewAIModes",
            "TestPreviewErrorShots",
            "TestPreviewDataDir",
            "TestPreviewScanSection",
        }
    )
    unexpected_p1_skips = list(p1_skips)
    unexpected_p2_skips = [name for name in p2_skips if name not in allowed_preview_skips]
    no_tests = "[no tests to run]" in go_out1 or "[no tests to run]" in go_out2
    ok = (
        p1.returncode == 0
        and p2.returncode == 0
        and not no_tests
        and p1_pass > 0
        and p2_pass > 0
        and not unexpected_p1_skips
        and not unexpected_p2_skips
    )
    preview_skip_note = f"，仅允许的预览图跳过 {len(p2_skips)} 项" if p2_skips and not unexpected_p2_skips else ""
    return CheckResult(
        id="go_desktop_contract",
        title="Go 桌面端组件契约与设置界面测试",
        status="verified" if ok else "failed",
        summary=(
            f"Go 桌面端 app({p1_pass}) 与 plugins/settings({p2_pass}) 契约测试全过{preview_skip_note}"
            if ok
            else (
                f"Go 桌面端契约测试未通过（app={p1_pass}/skip={unexpected_p1_skips}/rc={p1.returncode}, "
                f"settings={p2_pass}/unexpected_skip={unexpected_p2_skips}/rc={p2.returncode}, no_tests={no_tests}）"
            )
        ),
        details={
            "app_rc": p1.returncode,
            "settings_rc": p2.returncode,
            "app_pass": p1_pass,
            "settings_pass": p2_pass,
            "app_skip": p1_skips,
            "settings_preview_skip": [n for n in p2_skips if n in allowed_preview_skips],
            "settings_unexpected_skip": unexpected_p2_skips,
            "no_tests": no_tests,
            "tail": (go_out1 + "\n" + go_out2)[-1200:],
        },
    )


def check_upstream_and_impact(
    repo_root: Path,
    upstream_state: dict[str, Any],
    patches_path: Path,
    *,
    mode: str = "manual",
    candidate_override: str | None = None,
) -> tuple[list[CheckResult], dict[str, Any]]:
    """执行 M4 上游自动检测与依赖映射影响分析。"""
    from tools.upstream_triage import triage

    up_cfg = upstream_state["upstream"]
    fork_sha = str(upstream_state["fork"]["sha"])
    cand_ref = candidate_override or str(up_cfg["candidate_sha"])
    missing_refs = [
        ref
        for ref in (fork_sha, cand_ref, str(up_cfg["last_checked_sha"]), str(up_cfg["last_adopted_sha"]))
        if _rev_parse(repo_root, ref) is None
    ]
    if missing_refs:
        det_res = CheckResult(
            id="upstream_detection",
            title="上游自动检测与指针跟踪",
            status="unverified",
            summary=f"当前克隆缺少上游或基线提交（{len(missing_refs)} 项），标为 unverified",
            details={"missing_refs": missing_refs},
        )
        imp_res = CheckResult(
            id="impact_analysis",
            title="依赖映射与自动影响分析",
            status="unverified",
            summary="缺少上游提交对象，无法执行自动影响分析，已阻断自动升级",
            details={"overall_category": "indeterminate", "upgrade_blocked": True, "missing_refs": missing_refs},
        )
        return [det_res, imp_res], {
            "tracking_state": {"missing_refs": missing_refs},
            "benefit_level": "未知",
            "conflict_risk": "高风险",
            "candidate_commit_count": 0,
            "impact_analysis": {
                "overall_category": "indeterminate",
                "upgrade_blocked": True,
                "items": [],
                "block_reasons": ["missing_upstream_refs"],
                "safety_signals": [],
            },
        }

    rep = triage(
        repo_root,
        fork_ref=fork_sha,
        upstream_ref=cand_ref,
        last_checked_ref=str(up_cfg["last_checked_sha"]),
        last_adopted_ref=str(up_cfg["last_adopted_sha"]),
        previous_merge_base_sha=str(up_cfg["previous_merge_base_sha"]),
        check_mode="scheduled" if mode == "scheduled" else "manual",
        patches_path=patches_path,
    )
    ts = rep["tracking_state"]
    imp = rep["impact_analysis"]
    det_res = CheckResult(
        id="upstream_detection",
        title="上游自动检测与指针跟踪",
        status="verified",
        summary=(
            f"模式={mode}，候选 {rep['upstream_sha'][:8]}（相对上次检查 +{rep['candidate_commit_count']} 提交），"
            f"收益={rep['benefit_level']}，历史重写={ts['history_rewritten']}，共同祖先变化={ts['merge_base_changed']}"
        ),
        details={
            "tracking_state": ts,
            "benefit_level": rep["benefit_level"],
            "conflict_risk": rep["conflict_risk"],
            "candidate_commit_count": rep["candidate_commit_count"],
            "file_migrations": rep["file_migrations"],
            "symbol_change_count": len(rep["symbol_changes"]),
        },
    )
    blocked = bool(imp["upgrade_blocked"])
    imp_res = CheckResult(
        id="impact_analysis",
        title="依赖映射与自动影响分析",
        status="failed" if blocked else "verified",
        summary=(
            f"影响类别={imp['overall_category']}，适配风险={imp['adaptation_risk']}，"
            f"命中项={len(imp['items'])}，阻断升级={blocked}"
        ),
        details=imp,
    )
    return [det_res, imp_res], rep


def run_all_checks(
    *,
    repo_root: Path = ROOT,
    gaku_repo: Path | None = DEFAULT_GAKU_REPO,
    tla_jar: Path | None = DEFAULT_TLA_JAR,
    python_exe: Path | None = None,
    base_ref: str | None = "main",
    skip_pstack_gate: bool = False,
    skip_tlc: bool = False,
    mode: str = "manual",
    upstream_state_path: Path | None = None,
    matrix_config_path: Path | None = None,
    candidate_upstream: str | None = None,
) -> dict[str, Any]:
    from tools.compat_matrix import run_regression_drills
    from tools.compat_wheels import run_wheel_matrix

    py = (python_exe or Path(sys.executable)).resolve()
    baseline = load_toml(repo_root / "compat" / "baseline.toml")
    patches_path = repo_root / "compat" / "patches.toml"
    registry = load_toml(patches_path)
    vectors_path = repo_root / "compat" / "fixtures" / "gaku_protocol_vectors.json"
    up_state_path = upstream_state_path or (repo_root / "compat" / "upstream_state.toml")
    mat_path = matrix_config_path or (repo_root / "compat" / "matrix.toml")
    up_state = load_toml(up_state_path)
    mat_cfg = load_toml(mat_path)

    checks: list[CheckResult] = [
        check_baselines(repo_root, gaku_repo, baseline),
        check_coupling_registry(repo_root, registry),
        check_core_isolation(repo_root),
        check_core_standalone_tests(repo_root, py),
        check_packaging_wheel_install(repo_root, py),
        check_go_desktop_contract(repo_root),
        check_historical_patch_drift(repo_root, baseline),
        check_historical_behaviors(repo_root, baseline),
        check_protocol_vectors(vectors_path, gaku_repo),
        *check_pytest_compat_suite(repo_root, py, gaku_repo),
    ]
    if not skip_pstack_gate:
        checks.extend(check_pstack_gate(repo_root, py, base_ref, fallback_sha=baseline["hiro"]["main_sha"]))
    else:
        checks.extend(
            [
                CheckResult(
                    id="pstack_offline_guards_and_lint",
                    title="pstack 守卫回放、ruff 与基线棘轮（必验）",
                    status="unverified",
                    summary="已通过 --skip-pstack-gate 跳过，必验项未执行",
                    details={"skipped_by_flag": "--skip-pstack-gate"},
                ),
                CheckResult(
                    id="pstack_basedpyright_ci_dev",
                    title="pstack 全仓 basedpyright 类型门禁（ci-dev 口径）",
                    status="unverified",
                    summary="已通过 --skip-pstack-gate 跳过，必验项未执行",
                    details={"skipped_by_flag": "--skip-pstack-gate"},
                ),
            ]
        )
    if not skip_tlc:
        checks.extend(check_formal_tlc(repo_root, tla_jar))
    else:
        checks.append(
            CheckResult(
                id="formal_main_branch",
                title="工作树形式化规约正/负向 TLC 验证",
                status="unverified",
                summary="已通过 --skip-tlc 跳过，必验项未执行",
                details={"skipped_by_flag": "--skip-tlc"},
            )
        )

    up_checks, triage_rep = check_upstream_and_impact(
        repo_root,
        up_state,
        patches_path,
        mode=mode,
        candidate_override=candidate_upstream,
    )
    checks.extend(up_checks)

    matrix_res = run_wheel_matrix(repo_root, mat_cfg, vectors_path, gaku_repo, py)
    matrix_entries: list[CombinationMatrixEntry] = matrix_res.pop("entries")
    checks.append(
        CheckResult(
            id="cross_version_matrix",
            title="双版本 2x2 模拟契约矩阵与不兼容候选隔离",
            status="verified" if matrix_res["ok"] else "failed",
            summary=(
                f"两个独立 Hiro wheel，{len(matrix_entries)} 格离线测试通过，拒绝格零写入，隔离回滚通过"
                if matrix_res["ok"]
                else f"矩阵验证失败，{matrix_res['error']}"
            ),
            details=matrix_res,
        )
    )

    admissions = {key: row["exported_admission"] for key, row in matrix_res["builds"].items()}
    cur_adm = admissions.get("current_h")
    cand_adm = admissions.get("candidate_h")
    cur_rejected_ok = (
        cur_adm is not None
        and cur_adm["ok"]
        and cur_adm["actual"] == "blocked"
        and "missing_capabilities:formation_rename_text" in cur_adm["reasons"]
        and cur_adm["observations"]["reject_write_requests"] == 0
    )
    cand_admitted_ok = (
        cand_adm is not None
        and cand_adm["ok"]
        and cand_adm["actual"] == "compatible_full"
        and cand_adm["observations"]["allowed_write_requests"] == 1
        and cand_adm["observations"]["reject_write_requests"] == 0
    )
    admitted = matrix_res["ok"] and len(admissions) == 2 and cur_rejected_ok and cand_admitted_ok
    checks.append(
        CheckResult(
            id="exported_candidate_admission",
            title="按 G 实际导出的版本和能力检查准入",
            status="verified" if admitted else "failed",
            summary=" | ".join(
                f"{key} × {row['version']} → {row['actual']} {','.join(row['reasons'])}"
                for key, row in admissions.items()
            )
            if matrix_res["ok"]
            else "双构建矩阵证据不完整",
            details=admissions,
        )
    )

    up_missing = [
        ref
        for ref in (
            str(up_state["fork"]["sha"]),
            str(up_state["upstream"]["candidate_sha"]),
            str(up_state["upstream"]["last_checked_sha"]),
            str(up_state["upstream"]["last_adopted_sha"]),
        )
        if _rev_parse(repo_root, ref) is None
    ]
    if up_missing:
        drills_res = {
            "ok": False,
            "missing_refs": up_missing,
            "real_successor": {"ok": False, "from_sha": "-", "to_sha": "-", "candidate_commit_count": 0},
            "real_history_rewrite": {"ok": False},
            "simulated_drills": [],
        }
        checks.append(
            CheckResult(
                id="regression_drills",
                title="真实后继上游与 6 类模拟破坏性回归演练",
                status="unverified",
                summary=f"当前克隆缺少上游提交对象（{len(up_missing)} 项），回归演练标为 unverified",
                details=drills_res,
            )
        )
    else:
        drills_res = run_regression_drills(repo_root, baseline, up_state, patches_path)
        checks.append(
            CheckResult(
                id="regression_drills",
                title="真实后继上游与 6 类模拟破坏性回归演练",
                status="verified" if drills_res["ok"] else "failed",
                summary=(
                    f"真实后继 {drills_res['real_successor']['from_sha']}->{drills_res['real_successor']['to_sha']}"
                    f"(+{drills_res['real_successor']['candidate_commit_count']}提交, 核心/G改动=0/0)、"
                    f"历史重写演练={drills_res['real_history_rewrite']['ok']}、"
                    f"模拟破坏性演练 {sum(1 for d in drills_res['simulated_drills'] if d['ok'])}/{len(drills_res['simulated_drills'])} 通过"
                ),
                details=drills_res,
            )
        )

    checks.append(
        CheckResult(
            id="live_windows_acceptance",
            title="Windows DMM 实机组合验收（ADR-0001 / 离线门禁不启动游戏）",
            status="unverified",
            summary="离线门禁阶段不启动游戏，实机静默后台/R2 切回/安装升级/整套回滚待受控窗口验收",
            details={"required_for": "live_release"},
        )
    )

    required_ids: list[str] = list(REQUIRED_CHECK_IDS)

    check_dicts = [
        {"id": c.id, "title": c.title, "status": c.status, "summary": c.summary, "details": c.details} for c in checks
    ]
    safety_blocked = bool(triage_rep["impact_analysis"]["upgrade_blocked"])
    ok, gate_verdict, block_reasons = evaluate_gate_verdict(
        check_dicts,
        required_ids,
        safety_blocked=safety_blocked,
        matrix_entries=matrix_entries,
    )
    counts = {
        "verified": sum(1 for c in checks if c.status == "verified"),
        "unverified": sum(1 for c in checks if c.status == "unverified"),
        "failed": sum(1 for c in checks if c.status == "failed"),
    }

    report = build_machine_compat_report(
        milestone="M4",
        ok=ok,
        counts=counts,
        baselines={
            "hiro_main": baseline["hiro"]["main_sha"],
            "upstream": baseline["upstream"]["sha"],
            "gaku_main": baseline["gaku_autotools"]["main_sha"],
        },
        checks=check_dicts,
        combination_matrix=matrix_entries,
        gate_verdict=gate_verdict,
        upstream_detection={
            "mode": mode,
            "tracking_state": triage_rep["tracking_state"],
            "benefit_level": triage_rep["benefit_level"],
            "conflict_risk": triage_rep["conflict_risk"],
            "candidate_commit_count": triage_rep["candidate_commit_count"],
        },
        impact_analysis=triage_rep["impact_analysis"],
        regression_drills=drills_res,
        required_check_ids=required_ids,
        block_reasons=block_reasons,
        approved_live_combination=False,
    )
    report["repo_root"] = str(repo_root)
    report["python"] = str(py)
    return report


def compute_replay_envelope(report: dict[str, Any]) -> dict[str, Any]:
    """Build deterministic self-contained offline replay envelope with SHA-256 integrity seal."""
    payload = {k: v for k, v in report.items() if k != "replay_integrity"}
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return {**payload, "replay_integrity": {"algorithm": "sha256", "digest": digest}}


def verify_offline_replay(
    replay_path: Path,
    *,
    enforce_canonical_required: bool = False,
) -> dict[str, Any]:
    """Re-verify saved replay report deterministically without live repo/network calls."""
    raw = json.loads(replay_path.read_text(encoding="utf-8"))
    integrity = raw.get("replay_integrity") or {}
    expected_digest = str(integrity.get("digest") or "")
    body = {k: v for k, v in raw.items() if k != "replay_integrity"}
    actual_digest = hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    if not expected_digest or expected_digest != actual_digest:
        raise ValueError(f"离线重放完整性校验失败：expected={expected_digest}, actual={actual_digest}")

    checks = body.get("checks") or []
    expected_counts = {
        "verified": sum(1 for c in checks if c.get("status") == "verified"),
        "unverified": sum(1 for c in checks if c.get("status") == "unverified"),
        "failed": sum(1 for c in checks if c.get("status") == "failed"),
    }
    if dict(body.get("counts") or {}) != expected_counts:
        raise ValueError(f"离线重放 counts 不一致：saved={body.get('counts')}, actual={expected_counts}")

    req_ids = tuple(str(x) for x in (body.get("required_check_ids") or ()))
    if enforce_canonical_required:
        missing_req = [rid for rid in REQUIRED_CHECK_IDS if rid not in req_ids]
        if missing_req:
            raise ValueError(f"离线重放必验项集合被缩减：missing={missing_req}")

    matrix_entries = [
        CombinationMatrixEntry(
            cell_id=str(m.get("cell_id") or ""),
            hiro_ref=str(m["hiro_ref"]),
            hiro_label=str(m.get("hiro_label") or ""),
            core_version=str(m["core_version"]),
            gaku_ref=str(m["gaku_ref"]),
            gaku_label=str(m.get("gaku_label") or ""),
            loader_version=str(m["loader_version"]),
            baseline_kind=str(m.get("baseline_kind") or "test_baseline"),
            expected=str(m["expected"]),
            actual=str(m["actual"]),
            compatible=bool(m["compatible"]),
            status=str(m.get("status") or "unverified"),
            write_requests_on_reject=int(m.get("write_requests_on_reject") or 0),
            artifact_digests=dict(m.get("artifact_digests") or {}),
            reasons=tuple(m.get("reasons") or ()),
        )
        for m in body.get("combination_matrix") or []
    ]
    safety_blocked = bool((body.get("impact_analysis") or {}).get("upgrade_blocked"))
    ok, verdict, reasons = evaluate_gate_verdict(
        checks,
        req_ids,
        safety_blocked=safety_blocked,
        matrix_entries=matrix_entries,
    )
    saved_reasons = tuple(str(x) for x in (body.get("block_reasons") or ()))
    if ok != bool(body.get("ok")) or verdict != body.get("gate_verdict") or reasons != saved_reasons:
        raise ValueError(
            f"离线重放门禁裁决不一致：saved=({body.get('ok')}, {body.get('gate_verdict')}, {saved_reasons}), "
            f"replayed=({ok}, {verdict}, {reasons})"
        )
    return raw


def build_markdown_report(report: dict[str, Any]) -> str:
    c = report["counts"]
    lines = [
        f"# ADR-0003 {report.get('milestone', 'M4')} 兼容性验证报告（{'PASS' if report['ok'] else 'FAIL'}）",
        "",
        f"- 仓库工作树：`{report.get('repo_root', '-')}`",
        f"- Python：`{report.get('python', '-')}`",
        f"- 门禁裁决：`{report.get('gate_verdict')}` | 已批准实机组合：`{report.get('approved_live_combination', False)}`",
        f"- 统计：`verified={c['verified']}` | `unverified={c['unverified']}` | `failed={c['failed']}`",
        "",
        "## 检查总览",
        "| ID | 检查项 | 状态 | 摘要 |",
        "|---|---|---|---|",
    ]
    for item in report["checks"]:
        lines.append(f"| `{item['id']}` | {item['title']} | `{item['status']}` | {item['summary']} |")

    matrix = report.get("combination_matrix") or []
    if matrix:
        lines.extend(
            [
                "",
                "## 跨版本 2x2 模拟契约矩阵（test_baseline，实际能力准入另列）",
                "| 组合 | Hiro | GakuAutoTools | 基线类型 | 预期 | 实测 | 拒绝格写请求 | 状态 |",
                "|---|---|---|---|---|---|---:|---|",
            ]
        )
        for m in matrix:
            lines.append(
                f"| `{m['cell_id']}` | `{m['hiro_ref']}` | `{m['gaku_ref']}` | `{m['baseline_kind']}` | `{m['expected']}` | `{m['actual']}` | {m['write_requests_on_reject']} | `{m['status']}` |"
            )

    drills = report.get("regression_drills") or {}
    sim_drills = drills.get("simulated_drills") or []
    if sim_drills:
        lines.extend(
            [
                "",
                "## 模拟破坏性变更回归演练",
                "| 演练 | 影响类别 | 核心改动数 | G改动数 | 阻断升级 | 结果 |",
                "|---|---|---:|---:|---|---|",
            ]
        )
        for d in sim_drills:
            lines.append(
                f"| {d['title']} | `{d['impact_category']}` | {d['core_prod_files_modified']} | {d['gaku_prod_files_modified']} | `{d['upgrade_blocked']}` | `{'PASS' if d['ok'] else 'FAIL'}` |"
            )

    drift = next((x for x in report["checks"] if x["id"] == "historical_patch_drift"), None)
    if drift and drift["details"].get("rows"):
        lines.extend(
            [
                "",
                "## 七组历史变更补丁漂移",
                "| PR | 提交 | 场景 | 涉及文件 | 旧基线失败 | H main 失败 |",
                "|---:|---|---|---:|---:|---:|",
            ]
        )
        for r in drift["details"]["rows"]:
            lines.append(
                f"| #{r['pr']} | `{r['sha']}` | {r['title']} | {r['files']} | {r['old_baseline_fails']} | {r['h_main_fails']} |"
            )

    if report.get("block_reasons"):
        lines.extend(["", "## 阻断原因"])
        for br in report["block_reasons"]:
            lines.append(f"- `{br}`")

    unverified_ids = [x["id"] for x in report["checks"] if x.get("status") == "unverified"]
    failed_ids = [x["id"] for x in report["checks"] if x.get("status") == "failed"]
    lines.extend(
        [
            "",
            "## 准入与未验项说明",
            f"- 必验项集合（{len(report.get('required_check_ids') or [])} 项）中任意缺失、`unverified` 或 `failed` 均阻断放行；`approved_live_combination` 保持 `{report.get('approved_live_combination', False)}`。",
            f"- 实际 `failed` 项：{', '.join(f'`{i}`' for i in failed_ids) if failed_ids else '无'}。",
            f"- 实际 `unverified` 项：{', '.join(f'`{i}`' for i in unverified_ids) if unverified_ids else '无'}。",
        ]
    )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", type=Path, default=ROOT, help="Hiro 仓库根目录")
    ap.add_argument("--gaku-repo", type=Path, default=DEFAULT_GAKU_REPO, help="本地 GakuAutoTools 仓库路径")
    ap.add_argument("--tla-jar", type=Path, default=None, help="tla2tools.jar 路径（默认读取 TLA2TOOLS 或本地缓存）")
    ap.add_argument("--python", type=Path, default=None, help="显式指定 Python 解释器")
    ap.add_argument("--base-ref", default="main", help="透传给 pstack_gate 的基线 Git 引用")
    ap.add_argument("--mode", choices=("manual", "scheduled"), default="manual", help="上游检测模式")
    ap.add_argument("--upstream-state", type=Path, default=None, help="upstream_state.toml 路径")
    ap.add_argument("--matrix-config", type=Path, default=None, help="matrix.toml 路径")
    ap.add_argument("--candidate-upstream", default=None, help="覆盖候选上游 SHA/引用")
    ap.add_argument("--out-md", type=Path, default=None, help="输出 Markdown 报告路径")
    ap.add_argument("--out-json", type=Path, default=None, help="输出 JSON 报告路径")
    ap.add_argument("--save-replay", type=Path, default=None, help="保存离线重放快照 JSON")
    ap.add_argument("--offline-replay", type=Path, default=None, help="从离线重放快照确定性复验")
    ap.add_argument("--skip-pstack-gate", action="store_true", help="跳过 pstack_gate（仅快速自测用）")
    ap.add_argument("--skip-tlc", action="store_true", help="跳过 TLC 形式化检验")
    ap.add_argument("--strict-unverified", action="store_true", help="将任何 unverified 也视为非零退出码")
    args = ap.parse_args(argv)

    if args.offline_replay is not None:
        rep = verify_offline_replay(args.offline_replay.resolve(), enforce_canonical_required=True)
        md = build_markdown_report(rep)
        if args.out_md:
            args.out_md.parent.mkdir(parents=True, exist_ok=True)
            args.out_md.write_text(md, encoding="utf-8")
        if args.out_json:
            args.out_json.parent.mkdir(parents=True, exist_ok=True)
            args.out_json.write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
        print(md)
        if not rep["ok"]:
            return 1
        if args.strict_unverified and rep["counts"]["unverified"] > 0:
            return 2
        return 0

    env_jar = (os.environ.get("TLA2TOOLS") or "").strip()
    tla_jar = (args.tla_jar or (Path(env_jar) if env_jar else DEFAULT_TLA_JAR)).resolve()
    env_gaku = (os.environ.get("HIRO_GAKU_REPO") or "").strip()
    cand_gaku = args.gaku_repo or (Path(env_gaku) if env_gaku else None)
    gaku_repo = cand_gaku if cand_gaku and cand_gaku.exists() else None

    rep = run_all_checks(
        repo_root=args.repo.resolve(),
        gaku_repo=gaku_repo,
        tla_jar=tla_jar,
        python_exe=args.python,
        base_ref=args.base_ref,
        skip_pstack_gate=args.skip_pstack_gate,
        skip_tlc=args.skip_tlc,
        mode=args.mode,
        upstream_state_path=args.upstream_state.resolve() if args.upstream_state else None,
        matrix_config_path=args.matrix_config.resolve() if args.matrix_config else None,
        candidate_upstream=args.candidate_upstream,
    )
    md = build_markdown_report(rep)
    if args.out_md:
        args.out_md.parent.mkdir(parents=True, exist_ok=True)
        args.out_md.write_text(md, encoding="utf-8")
    if args.out_json:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.save_replay:
        replay_env = compute_replay_envelope(rep)
        args.save_replay.parent.mkdir(parents=True, exist_ok=True)
        args.save_replay.write_text(json.dumps(replay_env, ensure_ascii=False, indent=2), encoding="utf-8")

    print(md)
    if not rep["ok"]:
        return 1
    if args.strict_unverified and rep["counts"]["unverified"] > 0:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
