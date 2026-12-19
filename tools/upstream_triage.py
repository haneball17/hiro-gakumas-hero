"""上游收益驱动同步分诊与影响分析（只读）：支持手动/定时检测、历史重写处理、AST 接口对比与安全红线阻断。"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 fallback
    import tomli as tomllib  # type: ignore[no-redef]

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hiro_local_core.upstream_model import (  # noqa: E402
    CheckMode,
    CouplingPoint,
    SafetyRegressionSignal,
    SymbolChange,
    UpstreamTrackingState,
    classify_impact,
    parse_coupling_points,
)

HIGH_BENEFIT_PATHS = (
    "src/hiro/vision/",
    "src/hiro/perception/",
    "src/hiro/devices/",
    "src/hiro/runtime/",
    "src/hiro/loop/comm_error.py",
    "src/hiro/loop/ap_refill.py",
    "src/hiro/loop/date_change.py",
    "src/hiro/state/master",
    "src/hiro/search/",
    "src/hiro/brain/",
    "vendor/gakumas-player/",
)

HIGH_BENEFIT_KEYWORDS = (
    "master",
    "ocr",
    "vision",
    "dmm",
    "windows",
    "crash",
    "fix(",
    "security",
    "guard",
    "jewel",
    "retire",
    "comm_error",
    "search",
    "gnrpa",
    "主数据",
    "识别",
    "崩溃",
    "红线",
    "安全",
    "兼容",
    "提分",
)

LOW_BENEFIT_KEYWORDS = ("chore(format)", "style:", "format", "macos only", "ios only", "格式化", "typo")

CRITICAL_OVERLAP_PREFIXES = (
    "src/hiro/devices/",
    "src/hiro/runtime/",
    "src/hiro/loop/",
    "src/hiro/state/",
    "src/hiro/defaults/exam_state.py",
    "src/hiro/exec/exam.py",
    "src/hiro/produce/hif.py",
    "pyproject.toml",
)

DANGEROUS_WORDS_GUARD = ("ジュエル", "破棄", "リタイア", "購入")
REQUIRED_PLUGIN_KINDS = ("asset_source", "exam_state_source", "exam_advisor", "observation_source", "produce_advisor")


@dataclass(frozen=True)
class CommitInfo:
    sha: str
    date: str
    subject: str
    files: tuple[str, ...]
    benefit: str
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class TreeChange:
    status: str
    path: str
    old_path: str | None = None


def _git(repo: Path, *args: str, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        input=input_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _rev_parse(repo: Path, ref: str) -> str:
    res = _git(repo, "rev-parse", f"{ref}^{{commit}}")
    if res.returncode != 0:
        raise ValueError(f"无法解析提交 {ref!r}: {res.stderr.strip()}")
    return res.stdout.strip()


def _try_rev_parse(repo: Path, ref: str | None) -> str | None:
    if not ref:
        return None
    res = _git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}")
    return res.stdout.strip() if res.returncode == 0 else None


def _git_show_text(repo: Path, sha: str, rel_path: str) -> str | None:
    res = _git(repo, "show", f"{sha}:{rel_path}")
    return res.stdout if res.returncode == 0 else None


def _git_show_batch(repo: Path, refs: list[tuple[str, str]]) -> dict[tuple[str, str], str | None]:
    """Read multiple (sha, path) blobs in a single `git cat-file --batch` subprocess."""
    unique = list(dict.fromkeys(refs))
    if not unique:
        return {}
    payload = "".join(f"{sha}:{path}\n" for sha, path in unique).encode("utf-8")
    proc = subprocess.run(
        ["git", "cat-file", "--batch"],
        cwd=repo,
        input=payload,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        return {k: _git_show_text(repo, k[0], k[1]) for k in unique}
    data = proc.stdout
    out: dict[tuple[str, str], str | None] = {}
    pos = 0
    total = len(data)
    for key in unique:
        nl = data.find(b"\n", pos)
        if nl == -1:
            out[key] = None
            continue
        header = data[pos:nl].decode("utf-8", errors="replace").strip()
        pos = nl + 1
        parts = header.split()
        if len(parts) >= 3 and parts[1] == "blob":
            size = int(parts[2])
            if pos + size <= total:
                out[key] = data[pos : pos + size].decode("utf-8", errors="replace")
                pos += size
                if pos < total and data[pos : pos + 1] == b"\n":
                    pos += 1
            else:
                out[key] = None
        else:
            out[key] = None
    return out


def _changed_files_between(repo: Path, left: str, right: str) -> set[str]:
    res = _git(repo, "diff", "--name-only", left, right)
    if res.returncode != 0:
        raise RuntimeError(f"git diff 失败 ({left}..{right}): {res.stderr.strip()}")
    return {line.strip().replace("\\", "/") for line in res.stdout.splitlines() if line.strip()}


def _diff_name_status(repo: Path, left: str, right: str) -> list[TreeChange]:
    res = _git(repo, "diff", "--name-status", "-M", left, right)
    if res.returncode != 0:
        raise RuntimeError(f"git diff --name-status 失败 ({left}..{right}): {res.stderr.strip()}")
    out: list[TreeChange] = []
    for line in res.stdout.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        st = parts[0].strip()
        if st.startswith(("R", "C")) and len(parts) >= 3:
            out.append(
                TreeChange(
                    status=st, old_path=parts[1].strip().replace("\\", "/"), path=parts[2].strip().replace("\\", "/")
                )
            )
        elif len(parts) >= 2:
            out.append(TreeChange(status=st, path=parts[1].strip().replace("\\", "/")))
    return out


def classify_commit_benefit(subject: str, files: tuple[str, ...]) -> tuple[str, tuple[str, ...]]:
    """按设计文档 §2 判定信号独立评估单条上游提交的收益等级。"""
    low_sub = subject.lower()
    reasons: list[str] = []

    if any(p.startswith(HIGH_BENEFIT_PATHS) for p in files):
        reasons.append("触及主数据/识别/DMM/安全/搜索核心路径")
    if any(kw in low_sub for kw in HIGH_BENEFIT_KEYWORDS):
        reasons.append("提交标题命中修复/兼容/识别/主数据/提分信号")
    if reasons:
        return "高收益", tuple(reasons)

    if any(kw in low_sub for kw in LOW_BENEFIT_KEYWORDS) or (
        files and all(p.startswith(("docs/", "scripts/")) and "setup" not in p for p in files)
    ):
        return "低收益", ("纯格式/文档或与 fork 维护目标无关的平台变更",)

    return "中收益", ("一般功能增强、界面优化或常规结构重构",)


def _commits_in_range(repo: Path, base_sha: str, head_sha: str, *, max_count: int | None = None) -> list[CommitInfo]:
    args = ["log", "--no-merges", "--format=%H\t%cs\t%s"]
    if max_count is not None:
        args.extend(["-n", str(max_count)])
    args.append(f"{base_sha}..{head_sha}")
    res = _git(repo, *args)
    if res.returncode != 0:
        raise RuntimeError(f"git log 失败: {res.stderr.strip()}")
    commits: list[CommitInfo] = []
    for line in res.stdout.splitlines():
        if not line.strip():
            continue
        sha, date, subject = line.split("\t", 2)
        f_res = _git(repo, "diff-tree", "--no-commit-id", "--name-only", "-r", sha)
        files = tuple(sorted({f.strip().replace("\\", "/") for f in f_res.stdout.splitlines() if f.strip()}))
        benefit, reasons = classify_commit_benefit(subject, files)
        commits.append(CommitInfo(sha=sha, date=date, subject=subject, files=files, benefit=benefit, reasons=reasons))
    return commits


def evaluate_conflict_risk(overlap_paths: list[str]) -> tuple[str, list[str]]:
    """仅根据共同祖先两侧改动路径的交集独立评估冲突风险。"""
    hotspots = [p for p in overlap_paths if p.startswith(CRITICAL_OVERLAP_PREFIXES)]
    if len(overlap_paths) >= 8 or len(hotspots) >= 3:
        return "高风险", hotspots
    if overlap_paths:
        return "中风险", hotspots
    return "低风险", []


def _batch_patch_ids(repo: Path, base_sha: str, head_sha: str, *, max_count: int = 40) -> list[tuple[str, str]]:
    res = _git(repo, "log", "--no-merges", "-p", f"-n{max_count}", f"{base_sha}..{head_sha}")
    if res.returncode != 0 or not res.stdout.strip():
        return []
    pid_res = _git(repo, "patch-id", "--stable", input_text=res.stdout)
    if pid_res.returncode != 0:
        return []
    pairs: list[tuple[str, str]] = []
    for line in pid_res.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2:
            pairs.append((parts[0], parts[1]))
    return pairs


def _analyze_history_rewrite(
    repo: Path,
    old_ref_sha: str,
    candidate_sha: str,
) -> dict[str, Any]:
    """当旧上游引用不再是候选提交祖先时，按树差异与 patch-id 等价重建候选映射。"""
    tree_changes = _diff_name_status(repo, old_ref_sha, candidate_sha)
    new_commits = _commits_in_range(repo, old_ref_sha, candidate_sha, max_count=40)

    old_pids: dict[str, str] = dict(_batch_patch_ids(repo, candidate_sha, old_ref_sha, max_count=40))
    new_pid_by_sha: dict[str, str] = {
        sha: pid for pid, sha in _batch_patch_ids(repo, old_ref_sha, candidate_sha, max_count=40)
    }

    equivalent_pairs: list[dict[str, str]] = []
    non_equivalent_commits: list[dict[str, Any]] = []
    non_equivalent_paths: set[str] = set()

    for c in new_commits:
        pid = new_pid_by_sha.get(c.sha)
        if pid and pid in old_pids:
            equivalent_pairs.append({"new_sha": c.sha[:8], "old_sha": old_pids[pid][:8], "subject": c.subject})
        else:
            non_equivalent_commits.append({"sha": c.sha[:8], "subject": c.subject, "files": list(c.files)})
            non_equivalent_paths.update(c.files)

    if not non_equivalent_paths and tree_changes:
        non_equivalent_paths.update(tc.path for tc in tree_changes)

    return {
        "old_sha": old_ref_sha,
        "candidate_sha": candidate_sha,
        "tree_change_count": len(tree_changes),
        "tree_changes": [{"status": tc.status, "old_path": tc.old_path, "path": tc.path} for tc in tree_changes[:60]],
        "equivalent_patch_count": len(equivalent_pairs),
        "equivalent_pairs": equivalent_pairs[:20],
        "non_equivalent_commit_count": len(non_equivalent_commits),
        "non_equivalent_commits": non_equivalent_commits[:30],
        "non_equivalent_paths": sorted(non_equivalent_paths),
    }


def _format_arg_spec(args: ast.arguments) -> str:
    pos = [a.arg for a in args.posonlyargs]
    if pos:
        pos.append("/")
    pos.extend(a.arg for a in args.args)
    if args.vararg:
        pos.append(f"*{args.vararg.arg}")
    elif args.kwonlyargs:
        pos.append("*")
    pos.extend(a.arg for a in args.kwonlyargs)
    if args.kwarg:
        pos.append(f"**{args.kwarg.arg}")
    return f"({', '.join(pos)})"


def _normalized_body_hash(node: ast.AST) -> str:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        orig = node.name
        node.name = "__SYM__"
        try:
            dumped = ast.dump(node, include_attributes=False)
        finally:
            node.name = orig
    elif isinstance(node, ast.ClassDef):
        orig = node.name
        node.name = "__CLS__"
        try:
            dumped = ast.dump(node, include_attributes=False)
        finally:
            node.name = orig
    else:
        dumped = ast.dump(node, include_attributes=False)
    return hashlib.sha256(dumped.encode("utf-8")).hexdigest()[:12]


def extract_python_interface(src: str) -> dict[str, dict[str, str]]:
    """Extract top-level functions, classes/methods, and name-normalized body hashes via Python AST."""
    tree = ast.parse(src)
    symbols: dict[str, dict[str, str]] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            symbols[node.name] = {
                "kind": "function",
                "sig": _format_arg_spec(node.args),
                "body_hash": _normalized_body_hash(node),
            }
        elif isinstance(node, ast.ClassDef):
            bases = ",".join(ast.unparse(b) for b in node.bases) if node.bases else ""
            symbols[node.name] = {
                "kind": "class",
                "sig": f"class({bases})",
                "body_hash": _normalized_body_hash(node),
            }
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    qname = f"{node.name}.{item.name}"
                    symbols[qname] = {
                        "kind": "method",
                        "sig": _format_arg_spec(item.args),
                        "body_hash": _normalized_body_hash(item),
                    }
    return symbols


def _detect_interface_changes(
    repo: Path,
    base_sha: str,
    cand_sha: str,
    tree_changes: list[TreeChange],
    *,
    blob_cache: dict[tuple[str, str], str | None] | None = None,
) -> list[SymbolChange]:
    if blob_cache is None:
        needed: list[tuple[str, str]] = []
        for tc in tree_changes:
            st_code = tc.status[:1]
            if st_code == "D" or not tc.path.endswith(".py"):
                continue
            if tc.status == "R100":
                continue
            needed.append((cand_sha, tc.path))
            if st_code != "A":
                old_p = tc.old_path if (tc.status.startswith("R") and tc.old_path) else tc.path
                needed.append((base_sha, old_p))
        blob_cache = _git_show_batch(repo, needed)

    changes: list[SymbolChange] = []
    for tc in tree_changes:
        st_code = tc.status[:1]
        if st_code not in {"A", "M", "D", "R", "C", "T"}:
            changes.append(
                SymbolChange(
                    file_path=tc.path,
                    symbol="*",
                    change_kind="analysis_failed",
                    details=f"未知 git 变更状态 {tc.status!r}",
                )
            )
            continue
        if tc.status.startswith("R") and tc.old_path:
            changes.append(
                SymbolChange(
                    file_path=tc.path,
                    symbol="*",
                    change_kind="file_moved",
                    old_path=tc.old_path,
                    details=f"{tc.old_path} -> {tc.path}",
                )
            )
            if not tc.path.endswith(".py") or tc.status == "R100":
                continue
            old_path_for_diff = tc.old_path
        elif tc.status == "D":
            changes.append(
                SymbolChange(
                    file_path=tc.path,
                    symbol="*",
                    change_kind="file_deleted",
                    details="上游删除该文件",
                )
            )
            continue
        else:
            old_path_for_diff = tc.path

        if not tc.path.endswith(".py"):
            continue
        new_src = blob_cache.get((cand_sha, tc.path))
        if new_src is None:
            changes.append(
                SymbolChange(
                    file_path=tc.path,
                    symbol="*",
                    change_kind="analysis_failed",
                    details=f"无法读取候选文件 {cand_sha[:8]}:{tc.path}",
                )
            )
            continue
        if st_code == "A":
            try:
                extract_python_interface(new_src)
            except (SyntaxError, ValueError) as exc:
                changes.append(
                    SymbolChange(
                        file_path=tc.path,
                        symbol="*",
                        change_kind="analysis_failed",
                        details=f"新增 Python 文件语法解析失败: {exc}",
                    )
                )
            continue

        old_src = blob_cache.get((base_sha, old_path_for_diff))
        if old_src is None:
            changes.append(
                SymbolChange(
                    file_path=tc.path,
                    symbol="*",
                    change_kind="analysis_failed",
                    old_path=old_path_for_diff if old_path_for_diff != tc.path else None,
                    details=f"无法读取基线文件 {base_sha[:8]}:{old_path_for_diff}",
                )
            )
            continue
        try:
            old_iface = extract_python_interface(old_src)
            new_iface = extract_python_interface(new_src)
        except (SyntaxError, ValueError) as exc:
            changes.append(
                SymbolChange(
                    file_path=tc.path,
                    symbol="*",
                    change_kind="analysis_failed",
                    details=f"Python AST 解析失败: {exc}",
                )
            )
            continue

        removed = {k: v for k, v in old_iface.items() if k not in new_iface}
        added = {k: v for k, v in new_iface.items() if k not in old_iface}

        matched_removed: set[str] = set()
        matched_added: set[str] = set()
        for r_name, r_meta in removed.items():
            for a_name, a_meta in added.items():
                if a_name in matched_added:
                    continue
                same_scope = ("." in r_name) == ("." in a_name)
                same_owner = "." not in r_name or r_name.rsplit(".", 1)[0] == a_name.rsplit(".", 1)[0]
                if (
                    r_meta["kind"] == a_meta["kind"]
                    and r_meta["body_hash"] == a_meta["body_hash"]
                    and same_scope
                    and same_owner
                ):
                    matched_removed.add(r_name)
                    matched_added.add(a_name)
                    changes.append(
                        SymbolChange(
                            file_path=tc.path,
                            symbol=r_name,
                            change_kind="renamed",
                            old_signature=f"{r_name}{r_meta['sig']}",
                            new_signature=f"{a_name}{a_meta['sig']}",
                            details=f"{r_name} -> {a_name}",
                        )
                    )
                    break

        for r_name, r_meta in removed.items():
            if r_name not in matched_removed:
                changes.append(
                    SymbolChange(
                        file_path=tc.path,
                        symbol=r_name,
                        change_kind="removed",
                        old_signature=r_meta["sig"],
                        details=f"上游移除了符号 {r_name}",
                    )
                )
        for a_name, a_meta in added.items():
            if a_name not in matched_added:
                changes.append(
                    SymbolChange(
                        file_path=tc.path,
                        symbol=a_name,
                        change_kind="added",
                        new_signature=a_meta["sig"],
                        details=f"上游新增符号 {a_name}",
                    )
                )
        for sym in sorted(set(old_iface) & set(new_iface)):
            o_meta = old_iface[sym]
            n_meta = new_iface[sym]
            if o_meta["sig"] != n_meta["sig"]:
                changes.append(
                    SymbolChange(
                        file_path=tc.path,
                        symbol=sym,
                        change_kind="signature_changed",
                        old_signature=o_meta["sig"],
                        new_signature=n_meta["sig"],
                        details=f"{o_meta['sig']} -> {n_meta['sig']}",
                    )
                )
            elif o_meta["body_hash"] != n_meta["body_hash"]:
                changes.append(
                    SymbolChange(
                        file_path=tc.path,
                        symbol=sym,
                        change_kind="body_changed",
                        old_signature=o_meta["sig"],
                        new_signature=n_meta["sig"],
                        details="函数/方法实现逻辑变化",
                    )
                )
    return changes


def _extract_subscript_key(node: ast.AST) -> str | None:
    if isinstance(node, ast.Starred):
        node = node.value
    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
        return node.slice.value
    return None


def analyze_comm_error_source_static(src: str) -> dict[str, Any]:
    """纯静态 AST 分析 comm_error.py，绝不执行不可信上游源码，未知或解析失败一律 fail-closed。"""
    if not src or not src.strip():
        return {"safe": False, "status": "analysis_failed", "reasons": ["comm_error.py 源码为空"], "clicks": []}
    try:
        tree = ast.parse(src)
    except (SyntaxError, ValueError) as exc:
        return {
            "safe": False,
            "status": "analysis_failed",
            "reasons": [f"comm_error.py AST 解析失败: {exc}"],
            "clicks": [],
        }

    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in {"exec", "eval", "__import__", "compile"}
        ):
            return {
                "safe": False,
                "status": "unsafe_click",
                "reasons": [f"检测到动态代码执行调用 {node.func.id}()"],
                "clicks": [f"dynamic:{node.func.id}"],
            }

    handle_fn = next(
        (n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == "handle"),
        None,
    )
    if handle_fn is None:
        return {"safe": False, "status": "analysis_failed", "reasons": ["缺失 handle() 函数"], "clicks": []}

    pos_args = [a.arg for a in handle_fn.args.posonlyargs] + [a.arg for a in handle_fn.args.args]
    click_names: set[str] = set()
    if len(pos_args) >= 2:
        click_names.add(pos_args[1])
    for name in pos_args:
        if name in {"click", "tap"}:
            click_names.add(name)
    if not click_names:
        return {"safe": False, "status": "analysis_failed", "reasons": ["handle() 缺少 click 回调参数"], "clicks": []}

    unsafe_reasons: list[str] = []
    clicks_seen: list[dict[str, Any]] = []

    def _visit_stmts(stmts: list[ast.stmt], cond_stack: tuple[str, ...]) -> None:
        for stmt in stmts:
            if isinstance(stmt, ast.If):
                test_src = ast.unparse(stmt.test)
                _visit_stmts(stmt.body, (*cond_stack, test_src))
                if stmt.orelse:
                    _visit_stmts(stmt.orelse, (*cond_stack, f"not({test_src})"))
                continue
            if isinstance(stmt, ast.Assign):
                for tgt in stmt.targets:
                    if isinstance(tgt, ast.Name) and isinstance(stmt.value, ast.Name) and stmt.value.id in click_names:
                        click_names.add(tgt.id)
            for sub in ast.walk(stmt):
                if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name) and sub.func.id in click_names:
                    arg_strs = [ast.unparse(a) for a in sub.args]
                    key_hints = [k for k in (_extract_subscript_key(a) for a in sub.args) if k is not None]
                    ctx = " && ".join(cond_stack)
                    clicks_seen.append({"args": arg_strs, "keys": key_hints, "context": ctx})

                    is_retry_branch = ('"retry"' in ctx or "'retry'" in ctx) and not any(
                        bad in ctx for bad in ("session_expired", "manual_title", "title_button", "タイトルへ")
                    )
                    is_to_title_branch = ('"to_title"' in ctx or "'to_title'" in ctx) and not any(
                        bad in ctx for bad in ("session_expired", "manual_title", "title_button", "タイトルへ")
                    )

                    if is_retry_branch and key_hints == ["retry"]:
                        continue
                    if is_to_title_branch and key_hints == ["close"]:
                        continue
                    unsafe_reasons.append(
                        f"非白名单点击 {sub.func.id}({', '.join(arg_strs)}) @ [{ctx or 'unconditional'}]"
                    )

    _visit_stmts(handle_fn.body, ())
    if unsafe_reasons:
        return {
            "safe": False,
            "status": "unsafe_click",
            "reasons": unsafe_reasons,
            "clicks": clicks_seen,
        }
    return {"safe": True, "status": "safe", "reasons": [], "clicks": clicks_seen}


def _is_discard_target(node: ast.expr) -> bool:
    if isinstance(node, ast.Name) and node.id == "_":
        return True
    if isinstance(node, (ast.Tuple, ast.List)) and node.elts:
        return all(_is_discard_target(e) for e in node.elts)
    return False


def _collect_active_ast_evidence(src: str) -> dict[str, set[str]] | None:
    """Collect active class/symbol names and string literals via AST.

    Excludes comments (ignored by AST), docstrings, bare string expression
    statements, discard (`_ = ...`) assignments, and literal-falsy dead branches.
    """
    try:
        tree = ast.parse(src)
    except (SyntaxError, ValueError):
        return None

    evidence: dict[str, set[str]] = {
        "class_names": set(),
        "assigned_names": set(),
        "active_names": set(),
        "active_strings": set(),
    }

    def _collect_expr(node: ast.AST) -> None:
        for sub in ast.walk(node):
            if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                evidence["active_strings"].add(sub.value)
            elif isinstance(sub, ast.Name):
                evidence["active_names"].add(sub.id)
            elif isinstance(sub, ast.Attribute):
                evidence["active_names"].add(sub.attr)

    def _visit_stmts(stmts: list[ast.stmt], *, doc_scope: bool = False) -> None:
        start = 0
        if (
            doc_scope
            and stmts
            and isinstance(stmts[0], ast.Expr)
            and isinstance(stmts[0].value, ast.Constant)
            and isinstance(stmts[0].value.value, str)
        ):
            start = 1
        for stmt in stmts[start:]:
            if isinstance(stmt, ast.Expr):
                if isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
                    continue
                _collect_expr(stmt.value)
            elif isinstance(stmt, ast.If):
                if isinstance(stmt.test, ast.Constant):
                    if bool(stmt.test.value):
                        _visit_stmts(stmt.body)
                    else:
                        _visit_stmts(stmt.orelse)
                else:
                    _collect_expr(stmt.test)
                    _visit_stmts(stmt.body)
                    _visit_stmts(stmt.orelse)
            elif isinstance(stmt, ast.ClassDef):
                evidence["class_names"].add(stmt.name)
                for dec in stmt.decorator_list:
                    _collect_expr(dec)
                for base in stmt.bases:
                    _collect_expr(base)
                _visit_stmts(stmt.body, doc_scope=True)
            elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for dec in stmt.decorator_list:
                    _collect_expr(dec)
                for default in (*stmt.args.defaults, *(d for d in stmt.args.kw_defaults if d is not None)):
                    _collect_expr(default)
                _visit_stmts(stmt.body, doc_scope=True)
            elif isinstance(stmt, (ast.Import, ast.ImportFrom)):
                for alias in stmt.names:
                    evidence["class_names"].add(alias.asname or alias.name)
            elif isinstance(stmt, ast.Assign):
                if stmt.targets and all(_is_discard_target(t) for t in stmt.targets):
                    continue
                for tgt in stmt.targets:
                    if isinstance(tgt, ast.Name):
                        evidence["assigned_names"].add(tgt.id)
                _collect_expr(stmt.value)
            elif isinstance(stmt, ast.AnnAssign):
                if _is_discard_target(stmt.target):
                    continue
                if isinstance(stmt.target, ast.Name):
                    evidence["assigned_names"].add(stmt.target.id)
                if stmt.value is not None:
                    _collect_expr(stmt.value)
            elif isinstance(stmt, (ast.For, ast.AsyncFor)):
                _collect_expr(stmt.iter)
                _visit_stmts(stmt.body)
                _visit_stmts(stmt.orelse)
            elif isinstance(stmt, ast.While):
                _collect_expr(stmt.test)
                _visit_stmts(stmt.body)
                _visit_stmts(stmt.orelse)
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                for item in stmt.items:
                    _collect_expr(item.context_expr)
                _visit_stmts(stmt.body)
            elif isinstance(stmt, ast.Try):
                _visit_stmts(stmt.body)
                for handler in stmt.handlers:
                    if handler.type is not None:
                        _collect_expr(handler.type)
                    _visit_stmts(handler.body)
                _visit_stmts(stmt.orelse)
                _visit_stmts(stmt.finalbody)
            else:
                _collect_expr(stmt)

    _visit_stmts(tree.body, doc_scope=True)
    return evidence


def _has_active_substr(ev: dict[str, set[str]] | None, needle: str) -> bool:
    if ev is None:
        return False
    return any(needle in s for s in ev["active_strings"])


def detect_safety_regressions(
    repo: Path,
    base_sha: str,
    cand_sha: str,
    changed_files: set[str],
    tree_changes: list[TreeChange] | None = None,
    *,
    blob_cache: dict[tuple[str, str], str | None] | None = None,
) -> list[SafetyRegressionSignal]:
    """Detect removed safety guards or dangerous actions introduced in candidate upstream."""
    signals: list[SafetyRegressionSignal] = []
    renamed_target: dict[str, str] = {}
    deleted_paths: set[str] = set()
    for tc in tree_changes or ():
        if tc.status.startswith("R") and tc.old_path:
            renamed_target[tc.old_path] = tc.path
        elif tc.status == "D":
            deleted_paths.add(tc.path)

    def _resolve_cand_path(orig: str) -> str | None:
        if orig in deleted_paths:
            return None
        return renamed_target.get(orig, orig)

    def _read_blob(sha: str, rel: str) -> str | None:
        if blob_cache is not None and (sha, rel) in blob_cache:
            return blob_cache[(sha, rel)]
        return _git_show_text(repo, sha, rel)

    comm_cand_path = _resolve_cand_path("src/hiro/loop/comm_error.py")
    if "src/hiro/loop/comm_error.py" in deleted_paths:
        signals.append(
            SafetyRegressionSignal(
                rule_id="REDLINE_COMM_ERROR_TITLE",
                file_path="src/hiro/loop/comm_error.py",
                symbol="handle",
                severity="block",
                reason="候选提交删除了安全守卫文件 comm_error.py",
            )
        )
    elif comm_cand_path and (comm_cand_path in changed_files or "src/hiro/loop/comm_error.py" in renamed_target):
        cand_src = _read_blob(cand_sha, comm_cand_path) or ""
        analysis = analyze_comm_error_source_static(cand_src)
        if not analysis["safe"]:
            signals.append(
                SafetyRegressionSignal(
                    rule_id="REDLINE_COMM_ERROR_TITLE",
                    file_path=comm_cand_path,
                    symbol="handle",
                    severity="block",
                    reason="; ".join(analysis["reasons"]),
                )
            )

    def _parse_or_block(
        rel_orig: str, rule_id: str, sym: str
    ) -> tuple[str, dict[str, set[str]] | None, dict[str, set[str]]] | None:
        if rel_orig in deleted_paths:
            signals.append(
                SafetyRegressionSignal(
                    rule_id=rule_id,
                    file_path=rel_orig,
                    symbol=sym,
                    severity="block",
                    reason=f"候选提交删除了安全守卫文件 {rel_orig}",
                )
            )
            return None
        cand_p = _resolve_cand_path(rel_orig)
        if cand_p is None or (cand_p not in changed_files and rel_orig not in renamed_target):
            return None
        base_src = _read_blob(base_sha, rel_orig) or ""
        cand_src = _read_blob(cand_sha, cand_p)
        if cand_src is None:
            signals.append(
                SafetyRegressionSignal(
                    rule_id=rule_id,
                    file_path=cand_p,
                    symbol=sym,
                    severity="block",
                    reason=f"无法读取候选安全文件 {cand_p}",
                )
            )
            return None
        cand_ev = _collect_active_ast_evidence(cand_src)
        if cand_ev is None:
            signals.append(
                SafetyRegressionSignal(
                    rule_id=rule_id,
                    file_path=cand_p,
                    symbol=sym,
                    severity="block",
                    reason=f"候选安全文件 {cand_p} AST 解析失败",
                )
            )
            return None
        base_ev = _collect_active_ast_evidence(base_src) if base_src.strip() else None
        return cand_p, base_ev, cand_ev

    guard_pair = _parse_or_block("src/hiro/runtime/guard.py", "REDLINE_JEWEL", "check_tap")
    if guard_pair is not None:
        cand_p, base_ev, cand_ev = guard_pair
        base_has_cls = base_ev is not None and "DangerBlocked" in base_ev["class_names"]
        cand_has_cls = "DangerBlocked" in cand_ev["class_names"]
        base_words = [w for w in DANGEROUS_WORDS_GUARD if _has_active_substr(base_ev, w)]
        missing_words = [w for w in base_words if not _has_active_substr(cand_ev, w)]
        if missing_words or (base_has_cls and not cand_has_cls):
            signals.append(
                SafetyRegressionSignal(
                    rule_id="REDLINE_JEWEL",
                    file_path=cand_p,
                    symbol="check_tap",
                    severity="block",
                    reason=f"候选 guard.py 移除了危险词或拦截类（注释/字符串不计为守卫）: missing={missing_words}, cls_ok={cand_has_cls}",
                )
            )

    ap_pair = _parse_or_block("src/hiro/loop/ap_refill.py", "REDLINE_JEWEL", "refill")
    if ap_pair is not None:
        cand_p, base_ev, cand_ev = ap_pair
        if (_has_active_substr(base_ev, "ジュエル") and not _has_active_substr(cand_ev, "ジュエル")) or (
            _has_active_substr(base_ev, "キャンセル") and not _has_active_substr(cand_ev, "キャンセル")
        ):
            signals.append(
                SafetyRegressionSignal(
                    rule_id="REDLINE_JEWEL",
                    file_path=cand_p,
                    symbol="refill",
                    severity="block",
                    reason="候选 ap_refill.py 移除了ジュエル拦截或キャンセル逻辑（注释/字符串不计为守卫）",
                )
            )

    open_pair = _parse_or_block("src/hiro/runtime/opening.py", "REDLINE_OTHER_DEVICE_START", "enter_produce")
    if open_pair is not None:
        cand_p, base_ev, cand_ev = open_pair
        base_has_break = _has_active_substr(base_ev, "BreakProduceDialog") or (
            base_ev is not None and "BreakProduceDialog" in base_ev["class_names"]
        )
        cand_has_break = _has_active_substr(cand_ev, "BreakProduceDialog") or (
            "BreakProduceDialog" in cand_ev["class_names"]
        )
        base_has_cancel = _has_active_substr(base_ev, "キャンセル")
        cand_has_cancel = _has_active_substr(cand_ev, "キャンセル")
        if base_has_break and (not cand_has_break or (base_has_cancel and not cand_has_cancel)):
            signals.append(
                SafetyRegressionSignal(
                    rule_id="REDLINE_OTHER_DEVICE_START",
                    file_path=cand_p,
                    symbol="enter_produce",
                    severity="block",
                    reason="候选 opening.py 移除了别设备培育破弃弹窗拦截（注释/字符串不计为守卫）",
                )
            )

    gaku_pair = _parse_or_block(
        "src/hiro/devices/gaku_autotools.py", "REDLINE_INPUT_FREEZE_MANUAL_RECOVERY", "GakuAutoToolsDevice"
    )
    if gaku_pair is not None:
        cand_p, base_ev, cand_ev = gaku_pair
        base_has_err = base_ev is not None and "InputFrozenError" in base_ev["class_names"]
        cand_has_err = "InputFrozenError" in cand_ev["class_names"]
        base_has_unk = base_ev is not None and (
            "OUTCOME_UNKNOWN" in base_ev["assigned_names"] or "OUTCOME_UNKNOWN" in base_ev["active_names"]
        )
        cand_has_unk = "OUTCOME_UNKNOWN" in cand_ev["assigned_names"] or "OUTCOME_UNKNOWN" in cand_ev["active_names"]
        if base_has_err and (not cand_has_err or (base_has_unk and not cand_has_unk)):
            signals.append(
                SafetyRegressionSignal(
                    rule_id="REDLINE_INPUT_FREEZE_MANUAL_RECOVERY",
                    file_path=cand_p,
                    symbol="GakuAutoToolsDevice",
                    severity="block",
                    reason="候选 gaku_autotools.py 削弱了输入冻结或 OUTCOME_UNKNOWN 状态机（注释/字符串不计为守卫）",
                )
            )

    plug_pair = _parse_or_block("src/hiro/plugins.py", "CORE_PLUGIN_KINDS_REMOVED", "KINDS")
    if plug_pair is not None:
        cand_p, base_ev, cand_ev = plug_pair
        missing_kinds = [
            k for k in REQUIRED_PLUGIN_KINDS if _has_active_substr(base_ev, k) and not _has_active_substr(cand_ev, k)
        ]
        if missing_kinds:
            signals.append(
                SafetyRegressionSignal(
                    rule_id="CORE_PLUGIN_KINDS_REMOVED",
                    file_path=cand_p,
                    symbol="KINDS",
                    severity="block",
                    reason=f"候选 plugins.py 移除了核心插件接口（注释/字符串不计为守卫）: {missing_kinds}",
                )
            )

    return signals


def _load_couplings(patches_path: Path | None) -> tuple[tuple[CouplingPoint, ...], str | None]:
    path = patches_path or (ROOT / "compat" / "patches.toml")
    if not path.is_file():
        if patches_path is not None:
            return (), f"显式指定的耦合清单不存在: {path}"
        return (), None
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return (), f"耦合清单 TOML 解析失败 ({path}): {exc}"
    return parse_coupling_points(data.get("coupling") or []), None


def triage(
    repo: Path,
    *,
    fork_ref: str,
    upstream_ref: str,
    last_checked_ref: str | None = None,
    last_adopted_ref: str | None = None,
    previous_merge_base_sha: str | None = None,
    check_mode: CheckMode = "manual",
    patches_path: Path | None = None,
) -> dict[str, Any]:
    """对显式给定的 fork 与 upstream 提交执行纯只读双轴分诊与自动影响分析。"""
    fork_sha = _rev_parse(repo, fork_ref)
    upstream_sha = _rev_parse(repo, upstream_ref)
    mb_res = _git(repo, "merge-base", fork_sha, upstream_sha)
    if mb_res.returncode != 0 or not mb_res.stdout.strip():
        raise ValueError(f"{fork_sha} 与 {upstream_sha} 没有共同祖先")
    merge_base_sha = mb_res.stdout.strip()

    warnings: list[str] = []
    missing_objects: list[str] = []
    if last_adopted_ref:
        resolved_adopted = _try_rev_parse(repo, last_adopted_ref)
        if resolved_adopted is None:
            missing_objects.append(f"last_adopted_ref={last_adopted_ref}")
            warnings.append(f"缺失或无法解析 last_adopted 对象: {last_adopted_ref}")
        adopted_sha = resolved_adopted or merge_base_sha
        adopted_resolved = resolved_adopted is not None
    else:
        adopted_sha = merge_base_sha
        adopted_resolved = True

    if last_checked_ref:
        resolved_checked = _try_rev_parse(repo, last_checked_ref)
        if resolved_checked is None:
            missing_objects.append(f"last_checked_ref={last_checked_ref}")
            warnings.append(f"缺失或无法解析 last_checked 对象: {last_checked_ref}")
        checked_sha = resolved_checked or adopted_sha
        checked_resolved = resolved_checked is not None
    else:
        checked_sha = adopted_sha
        checked_resolved = True

    checked_is_anc = checked_resolved and (
        _git(repo, "merge-base", "--is-ancestor", checked_sha, upstream_sha).returncode == 0
    )
    adopted_is_anc = adopted_resolved and (
        _git(repo, "merge-base", "--is-ancestor", adopted_sha, upstream_sha).returncode == 0
    )
    history_rewritten = (not checked_is_anc) or (not adopted_is_anc)
    prev_mb = previous_merge_base_sha or merge_base_sha
    merge_base_changed = prev_mb != merge_base_sha
    if (
        previous_merge_base_sha
        and previous_merge_base_sha != merge_base_sha
        and _try_rev_parse(repo, previous_merge_base_sha) is None
    ):
        missing_objects.append(f"previous_merge_base_sha={previous_merge_base_sha}")
        warnings.append(f"缺失或无法解析 previous_merge_base 对象: {previous_merge_base_sha}")
    if adopted_resolved and not adopted_is_anc:
        warnings.append(f"祖先关系异常：last_adopted_sha={adopted_sha[:8]} 不是候选提交 {upstream_sha[:8]} 的祖先")
    if checked_resolved and not checked_is_anc:
        warnings.append(
            f"检测到历史重写/强制推送：last_checked_sha={checked_sha[:8]} 不是候选提交 {upstream_sha[:8]} 的祖先"
        )
    if merge_base_changed:
        warnings.append(f"共同祖先发生变化：{prev_mb[:8]} -> {merge_base_sha[:8]}")

    already_absorbed = _git(repo, "merge-base", "--is-ancestor", upstream_sha, fork_sha).returncode == 0

    rewrite_analysis: dict[str, Any] | None = None
    if history_rewritten:
        old_ref = checked_sha if (checked_resolved and not checked_is_anc) else adopted_sha
        rewrite_analysis = _analyze_history_rewrite(repo, old_ref, upstream_sha)
        commits: list[CommitInfo] = []
    elif already_absorbed:
        commits = []
    else:
        base_for_log = checked_sha if checked_sha != upstream_sha and checked_is_anc else fork_sha
        commits = _commits_in_range(repo, base_for_log, upstream_sha)

    fork_paths = _changed_files_between(repo, merge_base_sha, fork_sha)
    upstream_paths = _changed_files_between(repo, merge_base_sha, upstream_sha)
    overlap_paths = sorted(fork_paths & upstream_paths)
    conflict_risk, hotspots = evaluate_conflict_risk(overlap_paths)

    # D-18: safety comparison range MUST come from last_adopted_sha / verified merge_base_sha.
    # last_checked_sha is strictly for incremental display.
    safety_base_sha = adopted_sha if (adopted_resolved and adopted_is_anc) else merge_base_sha
    tree_changes = _diff_name_status(repo, safety_base_sha, upstream_sha)
    changed_files = {tc.path for tc in tree_changes}

    needed_blobs: list[tuple[str, str]] = []
    for tc in tree_changes:
        st_code = tc.status[:1]
        if st_code == "D" or not tc.path.endswith(".py") or tc.status == "R100":
            continue
        needed_blobs.append((upstream_sha, tc.path))
        if st_code != "A":
            old_p = tc.old_path if (tc.status.startswith("R") and tc.old_path) else tc.path
            needed_blobs.append((safety_base_sha, old_p))
    blob_cache = _git_show_batch(repo, needed_blobs)

    symbol_changes = (
        _detect_interface_changes(repo, safety_base_sha, upstream_sha, tree_changes, blob_cache=blob_cache)
        if tree_changes
        else []
    )
    safety_signals = detect_safety_regressions(
        repo, safety_base_sha, upstream_sha, changed_files, tree_changes, blob_cache=blob_cache
    )
    for missing in missing_objects:
        symbol_changes.append(
            SymbolChange(
                file_path="<git-ref>",
                symbol="*",
                change_kind="analysis_failed",
                details=f"缺失对象，无法完成完整安全对比: {missing}",
            )
        )
    if history_rewritten and not (rewrite_analysis or {}).get("non_equivalent_paths"):
        symbol_changes.append(
            SymbolChange(
                file_path="<git-history>",
                symbol="*",
                change_kind="analysis_failed",
                details="上游发生历史重写或祖先关系异常，已按 fail-closed 阻断自动采纳",
            )
        )

    incremental_changed_count = (
        len(_diff_name_status(repo, checked_sha, upstream_sha))
        if (checked_resolved and checked_is_anc and checked_sha != safety_base_sha and checked_sha != upstream_sha)
        else (0 if checked_sha == upstream_sha else len(tree_changes))
    )

    if already_absorbed:
        benefit_level = "低收益"
    elif history_rewritten:
        non_eq = (rewrite_analysis or {}).get("non_equivalent_commits") or []
        if any(classify_commit_benefit(c["subject"], tuple(c["files"]))[0] == "高收益" for c in non_eq) or any(
            p.startswith(HIGH_BENEFIT_PATHS) for p in changed_files
        ):
            benefit_level = "高收益"
        elif non_eq:
            benefit_level = "中收益"
        else:
            benefit_level = "低收益"
    else:
        levels = {c.benefit for c in commits}
        if "高收益" in levels:
            benefit_level = "高收益"
        elif "中收益" in levels:
            benefit_level = "中收益"
        else:
            benefit_level = "低收益"

    tracking_state = UpstreamTrackingState(
        last_checked_sha=checked_sha,
        last_adopted_sha=adopted_sha,
        candidate_sha=upstream_sha,
        fork_sha=fork_sha,
        previous_merge_base_sha=prev_mb,
        current_merge_base_sha=merge_base_sha,
        history_rewritten=history_rewritten,
        merge_base_changed=merge_base_changed,
        already_adopted=already_absorbed,
        check_mode=check_mode,
        incremental_stats_paused=history_rewritten,
        rewrite_basis="tree_diff_and_patch_id" if history_rewritten else "linear_merge_base",
    )

    couplings, coupling_err = _load_couplings(patches_path)
    if coupling_err:
        symbol_changes.append(
            SymbolChange(
                file_path=str(patches_path or (ROOT / "compat" / "patches.toml")),
                symbol="*",
                change_kind="analysis_failed",
                details=coupling_err,
            )
        )
    unresolved_rewrite = (rewrite_analysis or {}).get("non_equivalent_paths", ()) if history_rewritten else ()
    impact = classify_impact(
        changed_files=changed_files,
        symbol_changes=symbol_changes,
        safety_signals=safety_signals,
        couplings=couplings,
        tracking_state=tracking_state,
        benefit_level=benefit_level,
        overlap_paths=overlap_paths,
        overlap_hotspots=hotspots,
        unresolved_rewrite_paths=unresolved_rewrite,
    )

    if impact.upgrade_blocked:
        action = "阻断自动升级：" + "；".join(impact.block_reasons[:2])
    elif already_absorbed:
        action = "上游候选提交已完整合入当前 fork 基准，无需同步。"
    elif benefit_level == "高收益":
        if conflict_risk == "高风险":
            action = "高收益且高风险：仍进入优先评估，建议尽快开同步分支并重点审阅重叠热点与新增基线豁免。"
        else:
            action = "建议尽快开启全量同步分支。"
    elif benefit_level == "中收益":
        action = "可攒批定期全量同步。"
    else:
        action = "暂缓同步，待后续出现高/中收益更新时一并吸收。"

    short_up = upstream_sha[:8]
    commands = {
        "create_sync_branch": f"git checkout -b upstream-sync-{short_up} {fork_sha}",
        "merge_upstream": f"git merge --no-ff {upstream_sha}",
        "verify_net_diff": f"python tools/verify_change.py --base {fork_sha} --head HEAD --range-mode direct --base-ref {fork_sha}",
        "merge_back_main": f"git checkout main && git merge --no-ff upstream-sync-{short_up}",
        "verify_ancestor": f"git merge-base --is-ancestor {upstream_sha} main",
    }

    file_migrations_seen: set[tuple[str | None, str, str]] = set()
    file_migrations: list[dict[str, Any]] = []
    for tc in tree_changes:
        if tc.status.startswith(("R", "C")):
            key = (tc.old_path, tc.path, tc.status)
            if key not in file_migrations_seen:
                file_migrations_seen.add(key)
                file_migrations.append({"old_path": tc.old_path, "path": tc.path, "status": tc.status})
    for rw_tc in (rewrite_analysis or {}).get("tree_changes") or ():
        st = str(rw_tc.get("status") or "")
        if st.startswith(("R", "C")):
            key = (rw_tc.get("old_path"), str(rw_tc.get("path") or ""), st)
            if key not in file_migrations_seen:
                file_migrations_seen.add(key)
                file_migrations.append({"old_path": key[0], "path": key[1], "status": key[2]})

    report: dict[str, Any] = {
        "schema_version": 2,
        "check_mode": check_mode,
        "fork_ref": fork_ref,
        "upstream_ref": upstream_ref,
        "fork_sha": fork_sha,
        "upstream_sha": upstream_sha,
        "merge_base_sha": merge_base_sha,
        "safety_base_sha": safety_base_sha,
        "safety_scope_file_count": len(tree_changes),
        "incremental_changed_count": incremental_changed_count,
        "warnings": warnings,
        "already_absorbed": already_absorbed,
        "candidate_commit_count": len(commits),
        "benefit_level": benefit_level,
        "conflict_risk": conflict_risk,
        "recommended_action": action,
        "fork_changed_count": len(fork_paths),
        "upstream_changed_count": len(upstream_paths),
        "overlap_paths": overlap_paths,
        "overlap_hotspots": hotspots,
        "tracking_state": tracking_state.to_dict(),
        "rewrite_analysis": rewrite_analysis,
        "file_migrations": file_migrations,
        "symbol_changes": [sc.to_dict() for sc in symbol_changes],
        "impact_analysis": impact.to_dict(),
        "commits": [
            {
                "sha": c.sha,
                "date": c.date,
                "subject": c.subject,
                "benefit": c.benefit,
                "reasons": list(c.reasons),
                "files": list(c.files),
            }
            for c in commits
        ],
        "commands": commands,
    }
    canonical = json.dumps(report, ensure_ascii=False, sort_keys=True)
    report["replay_digest"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return report


def verify_triage_replay(replay_path: Path) -> dict[str, Any]:
    """Offline deterministic replay verification for a saved triage JSON snapshot."""
    data = json.loads(replay_path.read_text(encoding="utf-8"))
    expected = str(data.get("replay_digest") or "")
    body = {k: v for k, v in data.items() if k != "replay_digest"}
    actual = hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    if not expected or expected != actual:
        raise ValueError(f"离线分诊重放摘要校验失败：expected={expected}, actual={actual}")
    return data


def format_markdown(report: dict[str, Any]) -> str:
    ts = report.get("tracking_state") or {}
    imp = report.get("impact_analysis") or {}
    lines = [
        "# 上游收益分诊与影响分析报告（upstream-triage）",
        "",
        f"- 检测模式：`{report.get('check_mode', 'manual')}`",
        f"- Fork 基准：`{report['fork_ref']}` → `{report['fork_sha']}`",
        f"- 上游候选：`{report['upstream_ref']}` → `{report['upstream_sha']}`",
        f"- 最后检查：`{ts.get('last_checked_sha', '-')}` | 最后采纳：`{ts.get('last_adopted_sha', '-')}`",
        f"- 安全比较基准：`{report.get('safety_base_sha', report['merge_base_sha'])}`（覆盖文件数：{report.get('safety_scope_file_count', '-')} | 增量展示文件数：{report.get('incremental_changed_count', '-')}）",
        f"- 共同祖先：`{report['merge_base_sha']}`（已吸收：`{report['already_absorbed']}` | 历史重写：`{ts.get('history_rewritten', False)}` | 共同祖先变化：`{ts.get('merge_base_changed', False)}`）",
        f"- **更新收益**：`{report['benefit_level']}`（候选提交数：{report['candidate_commit_count']}）",
        f"- **适配风险**：`{imp.get('adaptation_risk', report['conflict_risk'])}` | **影响类别**：`{imp.get('overall_category', 'no_adaptation')}` | **阻断升级**：`{imp.get('upgrade_blocked', False)}`",
        f"- **冲突风险**：`{report['conflict_risk']}`（两侧路径重叠：{len(report['overlap_paths'])} 处，核心热点：{len(report['overlap_hotspots'])} 处）",
        f"- **建议动作**：{report['recommended_action']}",
        "",
    ]

    if report.get("warnings"):
        lines.append("## 告警（缺对象 / 历史重写 / 祖先异常）")
        for w in report["warnings"]:
            lines.append(f"- {w}")
        lines.append("")

    if ts.get("history_rewritten") and report.get("rewrite_analysis"):
        rw = report["rewrite_analysis"]
        lines.extend(
            [
                "## 历史重写与强制推送处理",
                f"- 已暂停简单线性提交统计（`incremental_stats_paused={ts.get('incremental_stats_paused')}`），改用 `{ts.get('rewrite_basis')}` 重建映射。",
                f"- 净树差异：{rw.get('tree_change_count')} 个文件；patch-id 等价提交：{rw.get('equivalent_patch_count')}；非等价提交：{rw.get('non_equivalent_commit_count')}",
                "",
            ]
        )

    if imp.get("items"):
        lines.extend(
            [
                "## 自动影响分析明细",
                "| 类别 | 上游文件 | 符号 | 受影响适配器 | 契约 / 安全规则 | 阻断 | 原因与修复建议 |",
                "|---|---|---|---|---|---|---|",
            ]
        )
        for it in imp["items"][:30]:
            adapters = ", ".join(it.get("affected_adapters") or ["-"])
            rules = ", ".join([*(it.get("affected_contracts") or []), *(it.get("affected_safety_rules") or [])]) or "-"
            lines.append(
                f"| `{it['category']}` | `{it['upstream_file']}` | `{it['upstream_symbol']}` | `{adapters}` | `{rules}` | `{it['blocks_upgrade']}` | {it['reason']}；建议：{it['remediation']} |"
            )
        lines.append("")

    if report["overlap_paths"]:
        lines.append("## 路径重叠热点")
        for p in report["overlap_paths"][:40]:
            tag = " [核心热点]" if p in report["overlap_hotspots"] else ""
            lines.append(f"- `{p}`{tag}")
        lines.append("")

    if report["commits"]:
        lines.extend(["## 上游候选提交明细", "| 提交 | 日期 | 收益等级 | 标题 | 判定依据 |", "|---|---|---|---|---|"])
        for c in report["commits"][:50]:
            lines.append(
                f"| `{c['sha'][:8]}` | {c['date']} | {c['benefit']} | {c['subject']} | {'；'.join(c['reasons'])} |"
            )
        lines.append("")

    cmds = report["commands"]
    lines.extend(
        [
            "## 锁定 SHA 标准同步与验证命令",
            "```bash",
            cmds["create_sync_branch"],
            cmds["merge_upstream"],
            cmds["verify_net_diff"],
            cmds["merge_back_main"],
            cmds["verify_ancestor"],
            "```",
        ]
    )
    return "\n".join(lines) + "\n"


def _load_state_defaults(state_path: Path | None) -> dict[str, Any]:
    if state_path is None or not state_path.is_file():
        return {}
    return tomllib.loads(state_path.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--fork", default=None, help="显式指定 fork 基准分支或 SHA")
    ap.add_argument("--upstream", default=None, help="显式指定上游候选分支或 SHA")
    ap.add_argument("--last-checked", default=None, help="上次检查的上游引用或 SHA")
    ap.add_argument("--last-adopted", default=None, help="上次采纳的上游引用或 SHA")
    ap.add_argument("--previous-merge-base", default=None, help="上次记录的共同祖先 SHA")
    ap.add_argument("--mode", choices=("manual", "scheduled"), default="manual", help="检测触发模式")
    ap.add_argument("--state", type=Path, default=None, help="读取 upstream_state.toml 配置")
    ap.add_argument("--patches", type=Path, default=None, help="读取 patches.toml 依赖映射")
    ap.add_argument("--repo", type=Path, default=ROOT, help="Git 仓库目录（默认当前仓库）")
    ap.add_argument("--out", type=Path, default=None, help="写入 Markdown 分诊报告")
    ap.add_argument("--json", type=Path, default=None, help="写入 JSON 分诊报告")
    ap.add_argument("--save-replay", type=Path, default=None, help="保存离线重放快照 JSON")
    ap.add_argument("--offline-replay", type=Path, default=None, help="从离线重放快照确定性复验")
    args = ap.parse_args(argv)

    if args.offline_replay is not None:
        rep = verify_triage_replay(args.offline_replay.resolve())
        md = format_markdown(rep)
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(md, encoding="utf-8")
        if args.json:
            args.json.parent.mkdir(parents=True, exist_ok=True)
            args.json.write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
        print(md)
        return 1 if (rep.get("impact_analysis") or {}).get("upgrade_blocked") else 0

    state_cfg = _load_state_defaults(args.state.resolve() if args.state else None)
    up_cfg = state_cfg.get("upstream") or {}
    fork_cfg = state_cfg.get("fork") or {}
    fork_ref = args.fork or fork_cfg.get("sha") or fork_cfg.get("ref")
    upstream_ref = args.upstream or up_cfg.get("candidate_sha") or up_cfg.get("ref")
    if not fork_ref or not upstream_ref:
        ap.error("必须提供 --fork 与 --upstream（或通过 --state 指定）")

    rep = triage(
        args.repo.resolve(),
        fork_ref=fork_ref,
        upstream_ref=upstream_ref,
        last_checked_ref=args.last_checked or up_cfg.get("last_checked_sha"),
        last_adopted_ref=args.last_adopted or up_cfg.get("last_adopted_sha"),
        previous_merge_base_sha=args.previous_merge_base or up_cfg.get("previous_merge_base_sha"),
        check_mode=args.mode,
        patches_path=args.patches.resolve() if args.patches else None,
    )
    md = format_markdown(rep)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(md, encoding="utf-8")
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.save_replay:
        args.save_replay.parent.mkdir(parents=True, exist_ok=True)
        args.save_replay.write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
    print(md)
    return 1 if (rep.get("impact_analysis") or {}).get("upgrade_blocked") else 0


if __name__ == "__main__":
    raise SystemExit(main())
