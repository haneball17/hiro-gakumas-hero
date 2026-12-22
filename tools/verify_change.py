"""项目级 diff 路由验证杠杆：按改动路径自动选择离线真实产物验证并生成结构化报告。"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

ROUTE_STATE_CORE = "state_core"
ROUTE_BRAIN_SIM = "brain_sim"
ROUTE_RUNTIME_DEVICE = "runtime_device"
ROUTE_APP_GO = "app_go"
ROUTE_TESTS_EXAMPLES = "tests_examples"
ROUTE_TOOLS_DOCS = "tools_docs"
ROUTE_FULL_FALLBACK = "full_fallback"

DMM_PATH_HINTS = (
    "gaku_autotools",
    "dmm_lifecycle",
    "unity_menu",
    "exam_direct",
    "dmm_components",
    "dmm_win32",
    "win_window",
    "desktop",
    "close_game",
    "cmd_doctor",
    "play.py",
    "play_game.py",
    "play.ps1",
)

DMM_ACCEPTANCE_SCENARIOS: tuple[str, ...] = (
    "Windows DMM 会话就绪与后台静默截图/输入（ADR-0001，需开发者在 Windows 显式触发）",
    "Windows DMM 编成改名与绑定实例正常退出（不误关其他实例或 DMM Game Player）",
    "H.I.F 本战 R2 三项数值（剩余回合/体力/分数）直接读数、整组回退及主来源恢复后切回",
)


@dataclass
class ChangedPath:
    status: str
    path: str
    old_path: str | None = None

    def match_paths(self) -> tuple[str, ...]:
        return (self.old_path, self.path) if self.old_path else (self.path,)


@dataclass
class VerificationStep:
    id: str
    title: str
    cmd: list[str]
    cwd: Path = ROOT
    kind: str = "command"  # command | pytest | pstack_gate | replay | golden_cases


@dataclass
class StepResult:
    id: str
    title: str
    cmd: list[str]
    cwd: str
    returncode: int
    ok: bool
    seconds: float
    cases: int | None = None
    skipped: int | None = None
    summary: dict = field(default_factory=dict)
    output_tail: str = ""


def _norm(p: str) -> str:
    return p.strip().replace("\\", "/")


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _resolve_sha(ref: str) -> str:
    res = _git("rev-parse", ref)
    if res.returncode != 0:
        raise ValueError(f"无法解析 Git 引用 {ref!r}: {res.stderr.strip()}")
    return res.stdout.strip()


def _parse_name_status(text: str) -> list[ChangedPath]:
    out: list[ChangedPath] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        status = parts[0].strip()
        if status.startswith(("R", "C")) and len(parts) >= 3:
            out.append(ChangedPath(status=status, old_path=_norm(parts[1]), path=_norm(parts[2])))
        elif len(parts) >= 2:
            out.append(ChangedPath(status=status, path=_norm(parts[1])))
    return out


def collect_changes(
    *,
    base: str | None = None,
    head: str | None = None,
    range_mode: str = "merge-base",
    files: list[str] | None = None,
) -> dict:
    """收集改动路径并记录输入模式与解析后的 SHA。"""
    if files is not None:
        changes = [ChangedPath(status="M", path=_norm(f)) for f in files if f.strip()]
        return {
            "mode": "explicit_files",
            "base_sha": None,
            "head_sha": None,
            "merge_base_sha": None,
            "changes": changes,
        }

    if base or head:
        if not (base and head):
            raise ValueError("--base 与 --head 必须同时提供")
        head_sha = _resolve_sha(head)
        is_zero_base = set(base) == {"0"}
        if is_zero_base:
            prev = _git("rev-parse", f"{head_sha}~1")
            if prev.returncode != 0:
                ls = _git("ls-files")
                changes = [ChangedPath(status="A", path=_norm(p)) for p in ls.stdout.splitlines() if p.strip()]
                return {
                    "mode": "initial_commit",
                    "base_sha": None,
                    "head_sha": head_sha,
                    "merge_base_sha": None,
                    "changes": changes,
                }
            base_sha = prev.stdout.strip()
        else:
            base_sha = _resolve_sha(base)

        merge_base_sha = None
        if range_mode == "merge-base":
            mb = _git("merge-base", base_sha, head_sha)
            if mb.returncode == 0 and mb.stdout.strip():
                merge_base_sha = mb.stdout.strip()
                diff_left = merge_base_sha
            else:
                diff_left = base_sha
        elif range_mode == "direct":
            diff_left = base_sha
        else:
            raise ValueError(f"不支持的 range_mode: {range_mode}")

        diff_res = _git("diff", "--name-status", "-M", diff_left, head_sha)
        if diff_res.returncode != 0:
            raise RuntimeError(f"git diff 失败: {diff_res.stderr.strip()}")
        return {
            "mode": f"git_{range_mode}",
            "base_sha": base_sha,
            "head_sha": head_sha,
            "merge_base_sha": merge_base_sha,
            "changes": _parse_name_status(diff_res.stdout),
        }

    # 本地模式：以 HEAD 为基准收集已暂存、未暂存和未忽略新文件
    head_sha = _resolve_sha("HEAD") if _git("rev-parse", "--verify", "HEAD").returncode == 0 else None
    staged = _parse_name_status(_git("diff", "--cached", "--name-status", "-M").stdout)
    unstaged = _parse_name_status(_git("diff", "--name-status", "-M").stdout)
    untracked = [
        ChangedPath(status="??", path=_norm(p))
        for p in _git("ls-files", "--others", "--exclude-standard").stdout.splitlines()
        if p.strip()
    ]
    seen: dict[tuple[str | None, str], ChangedPath] = {}
    for ch in [*staged, *unstaged, *untracked]:
        seen[(ch.old_path, ch.path)] = ch
    return {
        "mode": "local_worktree",
        "base_sha": head_sha,
        "head_sha": head_sha,
        "merge_base_sha": None,
        "changes": list(seen.values()),
    }


def classify_path(path: str) -> set[str]:
    """按 §3.2 路由表将单个路径归类到路由集合。"""
    p = _norm(path)
    if p.startswith(("src/hiro/state/", "src/hiro/loop/", "src/hiro/contracts/")):
        return {ROUTE_STATE_CORE}
    if p.startswith(("src/hiro/brain/", "src/hiro/defaults/", "src/hiro/search/", "src/hiro/sim/")):
        return {ROUTE_BRAIN_SIM}
    if p.startswith(
        (
            "src/hiro/devices/",
            "src/hiro/runtime/",
            "src/hiro/vision/",
            "src/hiro/perception/",
            "src/hiro/exec/",
            "src/hiro/produce/",
            "src/hiro/daily/",
        )
    ):
        return {ROUTE_RUNTIME_DEVICE}
    if p.startswith("app/"):
        return {ROUTE_APP_GO}
    if p.startswith(("tests/", "examples/", "data/brain_cases/")):
        return {ROUTE_TESTS_EXAMPLES}
    if p.startswith(("tools/", "skills/", ".github/", "docs/")) or p in {"AGENTS.md", "GLOSSARY.md", "README.md"}:
        return {ROUTE_TOOLS_DOCS}
    if p in {"pyproject.toml", ".basedpyright/baseline.json"}:
        return {ROUTE_FULL_FALLBACK}
    return {ROUTE_FULL_FALLBACK}


def _existing_tests(*candidates: str) -> list[str]:
    return [c for c in candidates if (ROOT / c).is_file()]


def _is_dmm_related(paths: list[str]) -> bool:
    return any(any(hint in p for hint in DMM_PATH_HINTS) for p in paths)


def build_plan(
    changes: list[ChangedPath],
    *,
    python_exe: Path,
    base_ref: str | None = None,
    allow_baseline_growth: bool = False,
) -> dict:
    """根据改动路径集合（含重命名新旧路径）生成去重并集验证计划。"""
    routes: set[str] = set()
    all_match_paths: list[str] = []
    for ch in changes:
        for mp in ch.match_paths():
            all_match_paths.append(mp)
            routes.update(classify_path(mp))

    if not changes:
        routes.add(ROUTE_TOOLS_DOCS)

    run_all = ROUTE_FULL_FALLBACK in routes
    steps: dict[str, VerificationStep] = {}

    def add(step: VerificationStep) -> None:
        if step.id not in steps:
            steps[step.id] = step

    # 必跑：pstack 统一离线门禁（守卫与回放必验零跳过 + ruff + basedpyright + baseline ratchet）
    gate_cmd = [str(python_exe), "tools/pstack_gate.py", "--python", str(python_exe)]
    if base_ref:
        gate_cmd.extend(["--base-ref", base_ref])
    if allow_baseline_growth:
        gate_cmd.append("--allow-baseline-growth")
    add(
        VerificationStep(
            id="pstack_gate", title="pstack 统一离线门禁（守卫/回放/静态检查/基线）", cmd=gate_cmd, kind="pstack_gate"
        )
    )

    if run_all or ROUTE_STATE_CORE in routes:
        state_tests = _existing_tests(
            "tests/test_contracts.py",
            "tests/test_reduce.py",
            "tests/test_state_events.py",
            "tests/test_pstack_state_loop_behavior.py",
        )
        if state_tests:
            add(
                VerificationStep(
                    id="pytest_state_core",
                    title="状态机/契约/不变量离线单测",
                    cmd=[str(python_exe), "-m", "pytest", "-q", *state_tests],
                    kind="pytest",
                )
            )
        add(
            VerificationStep(
                id="synthetic_trace_loop",
                title="合成 trace 生成 → 不变量严格回放 → 复盘 HTML 闭环",
                cmd=[str(python_exe), "-m", "pytest", "-v", "tests/test_pstack_replay.py"],
                kind="replay",
            )
        )

    if run_all or ROUTE_BRAIN_SIM in routes:
        brain_tests = _existing_tests(
            "tests/test_produce_cases.py",
            "tests/test_hif_rules.py",
            "tests/test_defaults_exam.py",
            "tests/test_pstack_replay.py",
        )
        if brain_tests:
            add(
                VerificationStep(
                    id="pytest_brain_sim",
                    title="策略/默认源/模拟器离线单测",
                    cmd=[str(python_exe), "-m", "pytest", "-q", *brain_tests],
                    kind="pytest",
                )
            )
        add(
            VerificationStep(
                id="golden_cases_replay",
                title="黄金用例离线规则回放（hiro.brain.cases）",
                cmd=[str(python_exe), "-m", "hiro.brain.cases"],
                kind="golden_cases",
            )
        )

    if run_all or ROUTE_RUNTIME_DEVICE in routes:
        rt_tests = _existing_tests(
            "tests/test_runtime.py",
            "tests/test_comm_error.py",
            "tests/test_opening.py",
            "tests/test_ap_refill.py",
            "tests/test_dmm_boundary_acceptance.py",
            "tests/test_pstack_runtime_behavior.py",
            "tests/test_adr0003_r2_runtime_safety.py",
            "tests/test_guard_typing.py",
            "tests/test_prepare_start.py",
            "tests/test_discard_confirm_retap.py",
            "tests/test_idol_select_by_name.py",
        )
        if rt_tests:
            add(
                VerificationStep(
                    id="pytest_runtime_device",
                    title="设备/运行时/安全拦截离线回归单测",
                    cmd=[str(python_exe), "-m", "pytest", "-q", *rt_tests],
                    kind="pytest",
                )
            )

    if ROUTE_APP_GO in routes and (ROOT / "app/go.mod").is_file():
        add(VerificationStep(id="app_go_vet", title="Go 桌面端 go vet", cmd=["go", "vet", "./..."], cwd=ROOT / "app"))
        add(
            VerificationStep(id="app_go_test", title="Go 桌面端 go test", cmd=["go", "test", "./..."], cwd=ROOT / "app")
        )

    if ROUTE_TESTS_EXAMPLES in routes:
        changed_tests = [
            p
            for p in all_match_paths
            if p.startswith("tests/") and Path(p).name.startswith("test_") and (ROOT / p).is_file()
        ]
        if changed_tests:
            add(
                VerificationStep(
                    id="pytest_changed_tests",
                    title="受影响测试文件",
                    cmd=[str(python_exe), "-m", "pytest", "-q", *sorted(set(changed_tests))],
                    kind="pytest",
                )
            )
        if any(p.startswith("examples/") for p in all_match_paths):
            add(
                VerificationStep(
                    id="synthetic_trace_loop",
                    title="合成 trace 生成 → 不变量严格回放 → 复盘 HTML 闭环",
                    cmd=[str(python_exe), "-m", "pytest", "-v", "tests/test_pstack_replay.py"],
                    kind="replay",
                )
            )
        if any(p.startswith("data/brain_cases/") for p in all_match_paths):
            add(
                VerificationStep(
                    id="golden_cases_replay",
                    title="黄金用例离线规则回放（hiro.brain.cases）",
                    cmd=[str(python_exe), "-m", "hiro.brain.cases"],
                    kind="golden_cases",
                )
            )

    if ROUTE_TOOLS_DOCS in routes:
        tool_tests = [
            cand
            for p in all_match_paths
            if p.startswith("tools/") and p.endswith(".py")
            for cand in (f"tests/test_{Path(p).stem}.py",)
            if (ROOT / cand).is_file()
        ]
        if any(p in {"tools/compat_wheels.py", "tools/compat_matrix.py"} for p in all_match_paths):
            extra = _existing_tests("tests/test_adr0003_v1_wheels.py")
            tool_tests.extend(extra)
        if tool_tests:
            add(
                VerificationStep(
                    id="pytest_changed_tools",
                    title="对应工具单测",
                    cmd=[str(python_exe), "-m", "pytest", "-q", *sorted(set(tool_tests))],
                    kind="pytest",
                )
            )

    dmm_pending = list(DMM_ACCEPTANCE_SCENARIOS) if (run_all or _is_dmm_related(all_match_paths)) else []
    return {
        "routes": sorted(routes),
        "run_all_fallback": run_all,
        "steps": list(steps.values()),
        "dmm_pending_acceptance": dmm_pending,
    }


def _parse_junit_counts(xml_path: Path) -> tuple[int, int, int]:
    root = ET.parse(xml_path).getroot()
    cases = root.findall(".//testcase")
    skipped = sum(1 for c in cases if c.find("skipped") is not None)
    failed = sum(1 for c in cases if c.find("failure") is not None or c.find("error") is not None)
    return len(cases), skipped, failed


def execute_plan(plan: dict, *, python_exe: Path) -> tuple[bool, list[StepResult], dict]:
    """执行验证计划中的全部命令并收集真实产物摘要。"""
    results: list[StepResult] = []
    artifacts: dict = {}
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONPATH": str(ROOT / "src")}

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        for step in plan["steps"]:
            cmd = list(step.cmd)
            xml_path: Path | None = None
            gate_json: Path | None = None
            if step.kind in ("pytest", "replay"):
                xml_path = tmp / f"{step.id}.xml"
                cmd.append(f"--junitxml={xml_path}")
            elif step.kind == "pstack_gate":
                gate_json = tmp / "pstack-gate.json"
                cmd.extend(["--json", str(gate_json)])

            t0 = time.monotonic()
            proc = subprocess.run(
                cmd,
                cwd=step.cwd,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            dt = round(time.monotonic() - t0, 2)
            combined = (proc.stdout + "\n" + proc.stderr).strip()
            cases = skipped = None
            summary: dict = {}
            ok = proc.returncode == 0

            if xml_path is not None and xml_path.is_file():
                cases, skipped, failed = _parse_junit_counts(xml_path)
                summary["failed"] = failed
                if cases == 0 or (step.kind == "replay" and skipped > 0):
                    ok = False
            if gate_json is not None and gate_json.is_file():
                gdata = json.loads(gate_json.read_text(encoding="utf-8"))
                junit = ((gdata.get("steps") or {}).get("pytest_guards") or {}).get("junit") or {}
                cases = junit.get("total")
                skipped = junit.get("skipped")
                summary = {
                    "env_profile": gdata.get("env_profile"),
                    "baseline": (gdata.get("steps") or {}).get("baseline_ratchet"),
                }
                if not gdata.get("ok") or (skipped or 0) > 0:
                    ok = False

            if step.kind == "golden_cases":
                artifacts["golden_cases_output_tail"] = "\n".join(combined.splitlines()[-6:])

            results.append(
                StepResult(
                    id=step.id,
                    title=step.title,
                    cmd=cmd,
                    cwd=str(step.cwd.relative_to(ROOT)) if step.cwd != ROOT else ".",
                    returncode=proc.returncode,
                    ok=ok,
                    seconds=dt,
                    cases=cases,
                    skipped=skipped,
                    summary=summary,
                    output_tail="\n".join(combined.splitlines()[-25:]),
                )
            )

        # 若触发合成 trace 闭环，再额外在临时目录运行一次 CLI 产物并记录真实产物摘要
        if any(s.id == "synthetic_trace_loop" for s in plan["steps"]):
            demo_dir = tmp / "demo-run"
            replay_json = tmp / "replay.json"
            view_dir = tmp / "view"
            g = subprocess.run(
                [str(python_exe), "examples/make_demo_trace.py", "--out", str(demo_dir)],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            r = subprocess.run(
                [
                    str(python_exe),
                    "tools/invariants_replay.py",
                    str(demo_dir),
                    "--fail-on-read-error",
                    "--json",
                    str(replay_json),
                ],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            v = subprocess.run(
                [
                    str(python_exe),
                    "tools/viewer/build_exam_view.py",
                    "demo-run",
                    "--traces",
                    str(tmp),
                    "--out",
                    str(view_dir),
                ],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            html_file = view_dir / "demo-run.html"
            if (
                g.returncode == 0
                and r.returncode == 0
                and v.returncode == 0
                and replay_json.is_file()
                and html_file.is_file()
            ):
                rep = json.loads(replay_json.read_text(encoding="utf-8"))[0]
                artifacts["synthetic_replay"] = {
                    "steps": rep.get("step_count"),
                    "observations": rep.get("observation_count"),
                    "decisions": len(rep.get("decisions") or []),
                    "html_bytes": html_file.stat().st_size,
                }
            else:
                artifacts["synthetic_replay_error"] = "合成产物生成失败"

    overall_ok = bool(results) and all(r.ok for r in results)
    return overall_ok, results, artifacts


def format_markdown(report: dict) -> str:
    lines = [
        f"## pstack 变更验证报告（{'PASS' if report['ok'] else 'FAIL'}）",
        "",
        f"- 输入模式：`{report['input']['mode']}`",
        f"- Base SHA：`{report['input'].get('base_sha') or '-'}` | Head SHA：`{report['input'].get('head_sha') or '-'}` | Merge-Base：`{report['input'].get('merge_base_sha') or '-'}`",
        f"- 命中路由：`{', '.join(report['routes'])}`（未分类全量兜底：`{report['run_all_fallback']}`）",
        "",
        "### 执行命令与结果",
        "| 步骤 | 退出码 | 用例 / 跳过 | 耗时(s) | 结果 |",
        "|---|---:|---:|---:|---|",
    ]
    for r in report["results"]:
        cs = f"{r['cases']} / {r['skipped']}" if r["cases"] is not None else "-"
        lines.append(f"| {r['title']} | {r['returncode']} | {cs} | {r['seconds']} | {'PASS' if r['ok'] else 'FAIL'} |")

    if report["artifacts"]:
        lines.extend(
            ["", "### 产物摘要", "```json", json.dumps(report["artifacts"], ensure_ascii=False, indent=2), "```"]
        )

    if report["dmm_pending_acceptance"]:
        lines.extend(["", "### 待实机验收场景（需开发者在 Windows 显式触发）"])
        for item in report["dmm_pending_acceptance"]:
            lines.append(f"- [ ] {item}")

    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--base", default=None, help="基准提交 / 分支")
    ap.add_argument("--head", default=None, help="目标提交 / 分支")
    ap.add_argument(
        "--range-mode",
        choices=("merge-base", "direct"),
        default="merge-base",
        help="PR 用 merge-base，上游同步用 direct",
    )
    ap.add_argument("--files", nargs="*", default=None, help="显式指定改动文件列表（跳过 git diff）")
    ap.add_argument("--base-ref", default=None, help="透传给 tools/pstack_gate.py 的基线对照引用")
    ap.add_argument("--allow-baseline-growth", action="store_true", help="透传给 tools/pstack_gate.py")
    ap.add_argument("--python", type=Path, default=None, help="指定 Python 解释器（用于复现 CI .[dev] 口径）")
    ap.add_argument("--dry-run", action="store_true", help="只输出路由计划，不执行命令")
    ap.add_argument("--json", type=Path, default=None, help="写入 JSON 验证报告")
    ap.add_argument(
        "--summary-file", type=Path, default=None, help="追加写入 Markdown 验证摘要（如 GITHUB_STEP_SUMMARY）"
    )
    args = ap.parse_args(argv)

    py = (args.python or Path(sys.executable)).resolve()
    info = collect_changes(base=args.base, head=args.head, range_mode=args.range_mode, files=args.files)
    plan = build_plan(
        info["changes"],
        python_exe=py,
        base_ref=args.base_ref,
        allow_baseline_growth=args.allow_baseline_growth,
    )

    if args.dry_run:
        report = {
            "ok": True,
            "dry_run": True,
            "input": {k: v for k, v in info.items() if k != "changes"},
            "changes": [{"status": c.status, "old_path": c.old_path, "path": c.path} for c in info["changes"]],
            "routes": plan["routes"],
            "run_all_fallback": plan["run_all_fallback"],
            "planned_steps": [{"id": s.id, "title": s.title, "cmd": s.cmd, "cwd": str(s.cwd)} for s in plan["steps"]],
            "dmm_pending_acceptance": plan["dmm_pending_acceptance"],
        }
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    ok, results, artifacts = execute_plan(plan, python_exe=py)
    report = {
        "ok": ok,
        "dry_run": False,
        "input": {k: v for k, v in info.items() if k != "changes"},
        "changes": [{"status": c.status, "old_path": c.old_path, "path": c.path} for c in info["changes"]],
        "routes": plan["routes"],
        "run_all_fallback": plan["run_all_fallback"],
        "results": [
            {
                "id": r.id,
                "title": r.title,
                "cmd": r.cmd,
                "cwd": r.cwd,
                "returncode": r.returncode,
                "ok": r.ok,
                "seconds": r.seconds,
                "cases": r.cases,
                "skipped": r.skipped,
                "summary": r.summary,
            }
            for r in results
        ],
        "artifacts": artifacts,
        "dmm_pending_acceptance": plan["dmm_pending_acceptance"],
    }
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    md = format_markdown(report)
    print(md)
    if not ok:
        for r in results:
            if not r.ok and r.output_tail:
                print(f"--- FAIL OUTPUT [{r.id}] ---\n{r.output_tail}")
    if args.summary_file:
        args.summary_file.parent.mkdir(parents=True, exist_ok=True)
        with args.summary_file.open("a", encoding="utf-8") as f:
            f.write(md)

    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
