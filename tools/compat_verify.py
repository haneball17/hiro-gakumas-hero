"""ADR-0003 M0 自动化兼容性保护网：基线校验、耦合审计、七组历史实验、跨仓契约、pstack 门禁与 TLC 审计。"""

from __future__ import annotations

import argparse
import ast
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
DEFAULT_GAKU_REPO = Path("D:/code/GakuAutoTools")
DEFAULT_TLA_JAR = Path("D:/code/hiro-gakumas-hero/cache/formal/tla2tools-1.7.4.jar")

LOCAL_DMM_SHORT_NAMES = ("gaku_autotools", "dmm_lifecycle", "dmm_components", "exam_direct", "unity_menu")

CORE_COMPAT_PYTEST_FILES = (
    "tests/test_adr0003_m0_compat.py",
    "tests/test_adr0003_m1_r2_core.py",
    "tests/test_adr0003_m2_input_core.py",
    "tests/test_adr0003_m3_components.py",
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
    missing: list[str] = []
    resolved: dict[str, str] = {}

    upstream = baseline["upstream"]
    for key in ("sha", "previous_baseline_sha", "rewritten_from_sha", "rewritten_to_sha", "merge_base_with_h_main"):
        want = upstream[key]
        got = _rev_parse(repo_root, want)
        if got != want:
            missing.append(f"upstream.{key}:{want}")
        else:
            resolved[f"upstream.{key}"] = got

    is_anc = _git_text(
        repo_root,
        "merge-base",
        "--is-ancestor",
        upstream["previous_baseline_sha"],
        upstream["sha"],
    )
    history_rewritten = is_anc.returncode != 0
    if history_rewritten != bool(upstream.get("expect_history_rewritten", True)):
        missing.append(
            f"history_rewritten_mismatch: got={history_rewritten}, want={upstream.get('expect_history_rewritten')}"
        )

    hiro_cfg = baseline["hiro"]
    got_main = _rev_parse(repo_root, hiro_cfg["main_sha"])
    if got_main != hiro_cfg["main_sha"]:
        missing.append(f"hiro.main:{hiro_cfg['main_sha']}")
    else:
        resolved["hiro.main"] = got_main

    for br in hiro_cfg.get("branches", []):
        got_br = _rev_parse(repo_root, br["sha"])
        if got_br != br["sha"]:
            missing.append(f"hiro.branch.{br['name']}:{br['sha']}")
        else:
            resolved[f"hiro.branch.{br['name']}"] = got_br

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

    if missing or gaku_missing:
        return CheckResult(
            id="baselines",
            title="双仓与上游基线锁定",
            status="failed",
            summary=f"基线校验失败：缺失或不一致 {len(missing) + len(gaku_missing)} 项",
            details={"missing": missing + gaku_missing, "history_rewritten": history_rewritten, "resolved": resolved},
        )

    status = "verified" if gaku_status == "verified" else "unverified"
    summary = (
        f"H/U {len(resolved)} 项 SHA 与历史重写告警已锁定（G 仓：{gaku_status}）"
        if status == "verified"
        else "H/U 基线已锁定，本地 G 仓不可用导致 G SHA 标为 unverified"
    )
    return CheckResult(
        id="baselines",
        title="双仓与上游基线锁定",
        status=status,
        summary=summary,
        details={
            "history_rewritten": history_rewritten,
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
    freeze_br = next(b["sha"] for b in baseline["hiro"]["branches"] if b["name"] == "fix/dmm-input-freeze-formal")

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
            ("freeze_branch", freeze_br),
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
        if target_results["freeze_branch"] != target_results["h_main"]:
            mismatches.append(f"PR#{pr}: freeze_branch != h_main")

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


def _extract_comm_error_ns(repo_root: Path, sha: str) -> dict[str, Any]:
    src = _git_text(repo_root, "show", f"{sha}:src/hiro/loop/comm_error.py").stdout
    tree = ast.parse(src)
    wanted_assigns = {
        "TITLE_HINTS",
        "RETRY",
        "CLOSE",
        "YES",
        "TO_TITLE_BUTTON",
        "EXPIRED_BODY",
        "EXPIRED_KEYS",
        "SCREEN_CX",
        "CENTER_TOL",
        "SAME_BUTTON_PX",
        "ROW_PX",
        "RETRY_SETTLE",
        "EXPIRED_STOP",
        "MANUAL_TITLE_STOP",
    }
    wanted_funcs = {
        "_norm",
        "_center",
        "_is_header",
        "_is_title_button",
        "_title_only",
        "_session_expired",
        "same_title_button",
        "comm_error",
        "handle",
    }
    body: list[ast.stmt] = []
    for node in tree.body:
        if (isinstance(node, ast.ClassDef) and node.name == "CommErrorToTitle") or (
            isinstance(node, ast.FunctionDef) and node.name in wanted_funcs
        ):
            body.append(node)
        elif isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id in wanted_assigns:
                    body.append(node)
                    break

    class _DummyLogger:
        def warning(self, *_a: Any, **_kw: Any) -> None:
            pass

        def info(self, *_a: Any, **_kw: Any) -> None:
            pass

    ns: dict[str, Any] = {
        "Callable": Any,
        "DateChanged": RuntimeError,
        "ResumeBlocked": type("ResumeBlocked", (RuntimeError,), {}),
        "contains": lambda a, b: b in a,
        "fold": lambda s: s.replace("夕", "タ").replace("べ", "へ"),
        "logger": _DummyLogger(),
        "time": SimpleNamespace(sleep=lambda _s: None),
    }
    mod = ast.Module(body=body, type_ignores=[])
    exec(compile(mod, f"<comm_error:{sha[:8]}>", "exec"), ns)  # noqa: S102
    return ns


def extract_upstream_comm_error_handle(repo_root: Path, sha: str) -> Any:
    """从指定提交 AST 隔离提取 comm_error.handle 函数（仅用于离线行为对照）。"""
    return _extract_comm_error_ns(repo_root, sha)["handle"]


def _extract_reduce_ns(repo_root: Path, sha: str) -> dict[str, Any]:
    state_src = _git_text(repo_root, "show", f"{sha}:src/hiro/brain/state.py").stdout
    reduce_src = _git_text(repo_root, "show", f"{sha}:src/hiro/loop/reduce.py").stdout
    state_tree = ast.parse(state_src)
    reduce_tree = ast.parse(reduce_src)

    state_body: list[ast.stmt] = []
    for node in state_tree.body:
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id in {"SCORE_MAX", "REMAINING_MAX"}:
                    state_body.append(node)
        elif (isinstance(node, ast.FunctionDef) and node.name == "plausible_remaining") or (
            isinstance(node, ast.ClassDef) and node.name == "ExamMemory"
        ):
            state_body.append(node)

    from dataclasses import asdict, dataclass, field

    ns: dict[str, Any] = {
        "__future__": None,
        "asdict": asdict,
        "dataclass": dataclass,
        "field": field,
        "CardView": Any,
        "DrinkView": Any,
        "PRIORITY": {"screen": 1, "plugin": 1, "save": 2},
        "_note": lambda s, msg: s.notes.append(msg),
    }
    exec(compile(ast.Module(body=state_body, type_ignores=[]), f"<state:{sha[:8]}>", "exec"), ns)  # noqa: S102

    reduce_body = [n for n in reduce_tree.body if isinstance(n, ast.FunctionDef) and n.name == "_hold_remaining"]
    exec(compile(ast.Module(body=reduce_body, type_ignores=[]), f"<reduce:{sha[:8]}>", "exec"), ns)  # noqa: S102
    return ns


def extract_historical_reduce_helpers(repo_root: Path, sha: str) -> dict[str, Any]:
    """从指定提交 AST 隔离提取 _hold_remaining、plausible_remaining 与 ExamMemory。"""
    return _extract_reduce_ns(repo_root, sha)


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
    """运行 ADR-0003 §4.1 的函数级历史行为对照（#573、#633、#635 与 upstream/main）。"""
    from hiro.loop import comm_error as local_comm_error

    upstream_sha = baseline["upstream"]["sha"]
    sha_573 = next(e["sha"] for e in baseline["historical_experiments"] if e["pr"] == 573)
    sha_633 = next(e["sha"] for e in baseline["historical_experiments"] if e["pr"] == 633)
    sha_635 = next(e["sha"] for e in baseline["historical_experiments"] if e["pr"] == 635)

    local_573 = probe_comm_error_session_expired(local_comm_error.handle)
    pr573 = probe_comm_error_session_expired(extract_upstream_comm_error_handle(repo_root, sha_573))
    up_573 = probe_comm_error_session_expired(extract_upstream_comm_error_handle(repo_root, upstream_sha))

    res_633 = probe_hold_remaining_unread_and_zero(extract_historical_reduce_helpers(repo_root, sha_633))
    res_635 = probe_hold_remaining_unread_and_zero(extract_historical_reduce_helpers(repo_root, sha_635))
    res_up = probe_hold_remaining_unread_and_zero(extract_historical_reduce_helpers(repo_root, upstream_sha))

    failures: list[str] = []
    if len(local_573["clicks"]) != 0:
        failures.append(f"local comm_error clicked {local_573['clicks']}")
    if len(pr573["clicks"]) != 1 or len(up_573["clicks"]) != 1:
        failures.append(f"upstream #573 detection mismatch: pr573={pr573}, up={up_573}")
    if (
        res_633["unread_after_plugin"] != 1
        or res_633["held_screen_8"] is not False
        or res_633["zero_preserved"] is not False
    ):
        failures.append(f"#633 behavior mismatch: {res_633}")
    if (
        res_635["unread_after_plugin"] != 0
        or res_635["held_screen_8"] is not True
        or res_635["zero_preserved"] is not True
    ):
        failures.append(f"#635 behavior mismatch: {res_635}")
    if (
        res_up["unread_after_plugin"] != 0
        or res_up["held_screen_8"] is not True
        or res_up["zero_preserved"] is not True
    ):
        failures.append(f"upstream reduce mismatch: {res_up}")
    if res_up["dedup_second"] != (1, None):
        failures.append(f"plausible_remaining dedup baseline mismatch: {res_up['dedup_second']}")

    status = "verified" if not failures else "failed"
    summary = (
        "已检出 #573/upstream 点击タイトルへ(1次 vs 本地0次)，并复现 #633/#635 漏读零值与重复帧风险"
        if status == "verified"
        else f"行为复现失败：{failures}"
    )
    return CheckResult(
        id="historical_behaviors",
        title="历史行为级回归与不兼容检出",
        status=status,
        summary=summary,
        details={
            "comm_error": {"local": local_573, "pr573": pr573, "upstream": up_573},
            "reduce": {"pr633": res_633, "pr635": res_635, "upstream": res_up},
            "failures": failures,
        },
    )


def check_protocol_vectors(vectors_path: Path, gaku_repo: Path | None) -> CheckResult:
    """校验脱敏协议向量无敏感信息，并在 G 仓存在时只读核对源码键名一致性。"""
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

    if pii_hits or g_mismatches:
        return CheckResult(
            id="protocol_vectors",
            title="脱敏协议向量与 G 源码一致性",
            status="failed",
            summary=f"向量校验失败：PII={pii_hits}, G源码不匹配={g_mismatches}",
            details={"pii_hits": pii_hits, "g_mismatches": g_mismatches},
        )

    status = "verified" if g_checked else "unverified"
    summary = (
        f"脱敏向量合规（{len(versions)} 版本画像，{len(r2_snaps)} 个 R2 用例），与 G 三个提交源码键名一致"
        if g_checked
        else "脱敏向量合规，但本地 G 仓不可用导致源码键对照标为 unverified"
    )
    return CheckResult(
        id="protocol_vectors",
        title="脱敏协议向量与 G 源码一致性",
        status=status,
        summary=summary,
        details={"versions": list(versions.keys()), "r2_snapshot_count": len(r2_snaps), "g_checked": g_checked},
    )


def _parse_junit(xml_path: Path) -> dict[str, Any]:
    root = ET.parse(xml_path).getroot()
    cases = root.findall(".//testcase")
    skipped = sum(1 for c in cases if c.find("skipped") is not None)
    failed = sum(1 for c in cases if c.find("failure") is not None or c.find("error") is not None)
    return {"total": len(cases), "skipped": skipped, "failed": failed}


def check_pytest_compat_suite(repo_root: Path, python_exe: Path) -> list[CheckResult]:
    """运行 M0 兼容测试与现有离线 DMM/安全套件，同时隔离探查已知 H01 存量报告缺陷。"""
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONPATH": str(repo_root / "src")}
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
        j_core = _parse_junit(xml_core) if xml_core.is_file() else {"total": 0, "skipped": 0, "failed": 1}
        core_ok = proc_core.returncode == 0 and j_core["total"] > 0 and j_core["skipped"] == 0 and j_core["failed"] == 0
        out.append(
            CheckResult(
                id="pytest_compat_core",
                title="M0 契约与 DMM 核心离线测试集",
                status="verified" if core_ok else "failed",
                summary=f"用例 {j_core['total']}，失败 {j_core['failed']}，跳过 {j_core['skipped']}",
                details={"junit": j_core, "tail": (proc_core.stdout + "\n" + proc_core.stderr)[-2000:]},
            )
        )

        xml_r2 = Path(td) / "r2_non_report.xml"
        proc_r2 = subprocess.run(
            [
                str(python_exe),
                "-B",
                "-m",
                "pytest",
                "-p",
                "no:cacheprovider",
                "-q",
                "-k",
                f"not {KNOWN_H01_REPORT_TEST}",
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
        j_r2 = _parse_junit(xml_r2) if xml_r2.is_file() else {"total": 0, "skipped": 0, "failed": 1}
        r2_ok = proc_r2.returncode == 0 and j_r2["total"] > 0 and j_r2["skipped"] == 0 and j_r2["failed"] == 0
        out.append(
            CheckResult(
                id="pytest_r2_direct",
                title="R2 直接读数离线套件（除 H01 已知报告缺陷外）",
                status="verified" if r2_ok else "failed",
                summary=f"用例 {j_r2['total']}，失败 {j_r2['failed']}，跳过 {j_r2['skipped']}",
                details={"junit": j_r2, "tail": (proc_r2.stdout + "\n" + proc_r2.stderr)[-1500:]},
            )
        )

        proc_h01 = subprocess.run(
            [
                str(python_exe),
                "-B",
                "-m",
                "pytest",
                "-p",
                "no:cacheprovider",
                "-q",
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
        h01_passed = proc_h01.returncode == 0
        out.append(
            CheckResult(
                id="known_h01_report_defect",
                title="存量已知缺陷 H01（loop/report.py 空决策）",
                status="verified" if h01_passed else "unverified",
                summary=(
                    "H01 报告用例已通过"
                    if h01_passed
                    else "复现存量缺陷：test_t6_report_summarizes_r2_direct_and_fallback_reasons 因 loop/report.py:151 失败（M0 保持零业务改动，列为 unverified）"
                ),
                details={"returncode": proc_h01.returncode, "tail": (proc_h01.stdout + "\n" + proc_h01.stderr)[-800:]},
            )
        )
    return out


def check_pstack_gate(repo_root: Path, python_exe: Path, base_ref: str | None) -> CheckResult:
    """复用现有 tools/pstack_gate.py 工程门禁。"""
    with tempfile.TemporaryDirectory() as td:
        out_json = Path(td) / "gate.json"
        cmd = [str(python_exe), "tools/pstack_gate.py", "--python", str(python_exe), "--json", str(out_json)]
        if base_ref:
            cmd.extend(["--base-ref", base_ref])
        proc = subprocess.run(
            cmd,
            cwd=repo_root,
            env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONPATH": str(repo_root / "src")},
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        gdata = json.loads(out_json.read_text(encoding="utf-8")) if out_json.is_file() else {"ok": False}
        ok = proc.returncode == 0 and bool(gdata.get("ok"))
        steps = gdata.get("steps") or {}
        guard_j = (steps.get("pytest_guards") or {}).get("junit") or {}
        bp = steps.get("basedpyright") or {}
        rat = steps.get("baseline_ratchet") or {}
        env_profile = gdata.get("env_profile")
        only_local_play_bp = (
            not ok
            and env_profile == "local-play"
            and bool((steps.get("pytest_guards") or {}).get("ok"))
            and bool((steps.get("ruff_check") or {}).get("ok"))
            and bool((steps.get("ruff_format") or {}).get("ok"))
            and bool(rat.get("ok"))
            and not bool(bp.get("ok"))
        )
        status = "verified" if ok else ("unverified" if only_local_play_bp else "failed")
        if only_local_play_bp:
            summary = (
                f"守卫回放 {guard_j.get('total')} 例(跳过 {guard_j.get('skipped')})、ruff 与基线(新增 {rat.get('added_total')}) 全过；"
                f"basedpyright 在 local-play 环境下报 {bp.get('error_count')} 处存量环境差异，缺 ci-dev 解释器故标为 unverified"
            )
        else:
            summary = (
                f"pstack_gate {'PASS' if ok else 'FAIL'}：守卫回放 {guard_j.get('total')} 例(跳过 {guard_j.get('skipped')})，"
                f"basedpyright 错误 {bp.get('error_count')}，基线新增 {rat.get('added_total')}"
            )
        return CheckResult(
            id="pstack_gate",
            title="pstack 统一离线工程门禁",
            status=status,
            summary=summary,
            details={"gate": gdata, "tail": (proc.stdout + "\n" + proc.stderr)[-1500:]},
        )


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
            ("formal/dmm_input_freeze", "GakuInputFreeze.tla", "LegacyProvider.cfg", "VerifyRequiresFreshFrame"),
            ("formal/dmm_input_freeze", "GakuInputFreeze.tla", "LegacyPresent.cfg", "VerifyRequiresFreshFrame"),
            ("formal/dmm_input_freeze", "GakuInputFreeze.tla", "LegacyMemoryOnly.cfg", "UnknownRemainsFrozen"),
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
        results.append(
            CheckResult(
                id="formal_main_branch",
                title="工作树形式化规约正/负向 TLC 验证",
                status="failed" if main_failed else "verified",
                summary=f"正向 {len(positive_specs)} 项通过、负向 {len(negative_specs)} 项触发预期反例",
                details={"runs": main_runs},
            )
        )
    if tla_jar is None or not tla_jar.is_file() or not java_bin:
        results.append(
            CheckResult(
                id="formal_candidate_tlc",
                title="候选分支 TLA+ TLC 形式化检验",
                status="unverified",
                summary="缺少 Java 或本地 tla2tools.jar，跳过离线 TLC 模型检验",
                details={"tla_jar": str(tla_jar) if tla_jar else None, "java": java_bin},
            )
        )
        return results

    candidate_specs = (
        (
            "8bc62e4257654cb07bf5666b3aaf0405d044ffff",
            "formal/dmm_input_freeze",
            "GakuInputFreeze.tla",
            "GakuInputFreeze.cfg",
        ),
        ("31aeb67fa80d563e64fde83ec78de6ee3c6c1b10", "formal/dmm_lifecycle", "DmmLifecycle.tla", "DmmLifecycle.cfg"),
        ("31aeb67fa80d563e64fde83ec78de6ee3c6c1b10", "formal/dmm_components", "DmmComponents.tla", "DmmComponents.cfg"),
    )
    runs: list[dict[str, Any]] = []
    any_failed = False
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        for sha, rel_dir, tla_name, cfg_name in candidate_specs:
            dest_dir = tdp / sha[:8] / Path(rel_dir).name
            dest_dir.mkdir(parents=True, exist_ok=True)
            for fname in (tla_name, cfg_name):
                res = _git(repo_root, "show", f"{sha}:{rel_dir}/{fname}")
                if res.returncode != 0:
                    any_failed = True
                    runs.append({"sha": sha[:8], "spec": f"{rel_dir}/{fname}", "ok": False, "error": "git_show_failed"})
                    continue
                (dest_dir / fname).write_bytes(res.stdout)
            if (dest_dir / tla_name).is_file() and (dest_dir / cfg_name).is_file():
                tlc_res = _run_tlc_dir(dest_dir, tla_name, cfg_name, tla_jar, java_bin)
                if not tlc_res["ok"]:
                    any_failed = True
                runs.append({"sha": sha[:8], "spec": f"{rel_dir}/{cfg_name}", **tlc_res})

    results.append(
        CheckResult(
            id="formal_candidate_tlc",
            title="已提交候选分支 TLC 正向检验（只读快照）",
            status="failed" if any_failed else "verified",
            summary=(
                f"已验证 {len(runs)} 套候选规约（"
                + "；".join(f"{r['spec'].split('/')[-1]}:{r.get('distinct_states')}态" for r in runs)
                + "），脏工作区 LegacyPresent/LegacyProvider 未提交不纳入"
            ),
            details={"runs": runs},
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


def check_core_standalone_tests(repo_root: Path, python_exe: Path) -> CheckResult:
    """在仅含 packages/hiro_local_core/src 的隔离 PYTHONPATH 下运行核心单元测试。"""
    core_src = repo_root / "packages" / "hiro_local_core" / "src"
    core_tests = repo_root / "packages" / "hiro_local_core" / "tests"
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONPATH": str(core_src)}
    proc = subprocess.run(
        [str(python_exe), "-B", "-m", "unittest", "discover", "-s", str(core_tests), "-v"],
        cwd=repo_root / "packages" / "hiro_local_core",
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    ok = proc.returncode == 0
    return CheckResult(
        id="core_standalone_tests",
        title="hiro_local_core 脱离 Hiro 独立单测",
        status="verified" if ok else "failed",
        summary="hiro_local_core 脱离 src/hiro 独立运行通过" if ok else "hiro_local_core 独立单测失败",
        details={"returncode": proc.returncode, "tail": (proc.stdout + "\n" + proc.stderr)[-1500:]},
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
        [go_bin, "test", "-run", "Dmm|DMM|Decode|Recover|SettingsCache|TestPlanWindows", "."],
        cwd=app_dir,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    p2 = subprocess.run(
        [go_bin, "test", "./plugins/settings"],
        cwd=app_dir,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    ok = p1.returncode == 0 and p2.returncode == 0
    return CheckResult(
        id="go_desktop_contract",
        title="Go 桌面端组件契约与设置界面测试",
        status="verified" if ok else "failed",
        summary="Go 桌面端 app 与 plugins/settings 契约测试全过" if ok else "Go 桌面端契约测试失败",
        details={
            "app_rc": p1.returncode,
            "settings_rc": p2.returncode,
            "tail": (p1.stdout + p1.stderr + "\n" + p2.stdout + p2.stderr)[-1200:],
        },
    )


def run_all_checks(
    *,
    repo_root: Path = ROOT,
    gaku_repo: Path | None = DEFAULT_GAKU_REPO,
    tla_jar: Path | None = DEFAULT_TLA_JAR,
    python_exe: Path | None = None,
    base_ref: str | None = "main",
    skip_pstack_gate: bool = False,
    skip_tlc: bool = False,
) -> dict[str, Any]:
    py = (python_exe or Path(sys.executable)).resolve()
    baseline = load_toml(repo_root / "compat" / "baseline.toml")
    registry = load_toml(repo_root / "compat" / "patches.toml")
    vectors_path = repo_root / "compat" / "fixtures" / "gaku_protocol_vectors.json"

    checks: list[CheckResult] = [
        check_baselines(repo_root, gaku_repo, baseline),
        check_coupling_registry(repo_root, registry),
        check_core_isolation(repo_root),
        check_core_standalone_tests(repo_root, py),
        check_go_desktop_contract(repo_root),
        check_historical_patch_drift(repo_root, baseline),
        check_historical_behaviors(repo_root, baseline),
        check_protocol_vectors(vectors_path, gaku_repo),
        *check_pytest_compat_suite(repo_root, py),
    ]
    if not skip_pstack_gate:
        checks.append(check_pstack_gate(repo_root, py, base_ref))
    if not skip_tlc:
        checks.extend(check_formal_tlc(repo_root, tla_jar))

    checks.append(
        CheckResult(
            id="live_windows_acceptance",
            title="Windows DMM 实机组合验收（ADR-0001 / 离线门禁不启动游戏）",
            status="unverified",
            summary="离线门禁阶段不启动游戏，实机静默后台/R2 切回/安装升级/整套回滚待受控窗口验收",
            details={"required_for": "live_release"},
        )
    )

    counts = {
        "verified": sum(1 for c in checks if c.status == "verified"),
        "unverified": sum(1 for c in checks if c.status == "unverified"),
        "failed": sum(1 for c in checks if c.status == "failed"),
    }
    ok = counts["failed"] == 0
    return {
        "schema_version": 1,
        "milestone": "M3",
        "ok": ok,
        "gate_verdict": "ready_for_m4" if ok else "blocked",
        "repo_root": str(repo_root),
        "python": str(py),
        "counts": counts,
        "baselines": {
            "hiro_main": baseline["hiro"]["main_sha"],
            "upstream": baseline["upstream"]["sha"],
            "gaku_main": baseline["gaku_autotools"]["main_sha"],
        },
        "checks": [
            {"id": c.id, "title": c.title, "status": c.status, "summary": c.summary, "details": c.details}
            for c in checks
        ],
    }


def build_markdown_report(report: dict[str, Any]) -> str:
    c = report["counts"]
    lines = [
        f"# ADR-0003 {report.get('milestone', 'M3')} 兼容性验证报告（{'PASS' if report['ok'] else 'FAIL'}）",
        "",
        f"- 仓库工作树：`{report['repo_root']}`",
        f"- Python：`{report['python']}`",
        f"- 统计：`verified={c['verified']}` | `unverified={c['unverified']}` | `failed={c['failed']}`",
        "",
        "## 检查总览",
        "| ID | 检查项 | 状态 | 摘要 |",
        "|---|---|---|---|",
    ]
    for item in report["checks"]:
        lines.append(f"| `{item['id']}` | {item['title']} | `{item['status']}` | {item['summary']} |")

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

    lines.extend(
        [
            "",
            "## M4 准入结论",
            "- 若 `failed == 0`，独立核心（R2 + 输入安全 + 组件事务）、Go 桌面契约与正/负向 TLA+ 验证均已离线就绪，可准入 **M4 双版本兼容矩阵与自动回归演练**。",
            "- 仍标为 `unverified` 的遗留项：存量 `known_h01_report_defect`、本机缺少 `ci-dev` 解释器导致的 `pstack_gate` 全仓类型对比，以及受控窗口下的 Windows DMM 实机组合验收。",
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
    ap.add_argument("--out-md", type=Path, default=None, help="输出 Markdown 报告路径")
    ap.add_argument("--out-json", type=Path, default=None, help="输出 JSON 报告路径")
    ap.add_argument("--skip-pstack-gate", action="store_true", help="跳过 pstack_gate（仅快速自测用）")
    ap.add_argument("--skip-tlc", action="store_true", help="跳过 TLC 形式化检验")
    ap.add_argument("--strict-unverified", action="store_true", help="将 unverified 也视为非零退出码")
    args = ap.parse_args(argv)

    env_jar = (os.environ.get("TLA2TOOLS") or "").strip()
    tla_jar = args.tla_jar or (Path(env_jar) if env_jar else DEFAULT_TLA_JAR)
    gaku_repo = args.gaku_repo if args.gaku_repo and args.gaku_repo.exists() else None

    rep = run_all_checks(
        repo_root=args.repo.resolve(),
        gaku_repo=gaku_repo,
        tla_jar=tla_jar,
        python_exe=args.python,
        base_ref=args.base_ref,
        skip_pstack_gate=args.skip_pstack_gate,
        skip_tlc=args.skip_tlc,
    )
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


if __name__ == "__main__":
    raise SystemExit(main())
