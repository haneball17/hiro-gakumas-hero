"""上游收益驱动同步分诊（只读）：接收显式 fork 与 upstream 引用，独立输出收益等级与冲突风险。"""

from __future__ import annotations

import argparse
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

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


@dataclass(frozen=True)
class CommitInfo:
    sha: str
    date: str
    subject: str
    files: tuple[str, ...]
    benefit: str
    reasons: tuple[str, ...]


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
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


def _changed_files_between(repo: Path, left: str, right: str) -> set[str]:
    res = _git(repo, "diff", "--name-only", left, right)
    if res.returncode != 0:
        raise RuntimeError(f"git diff 失败 ({left}..{right}): {res.stderr.strip()}")
    return {line.strip().replace("\\", "/") for line in res.stdout.splitlines() if line.strip()}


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


def _commits_in_range(repo: Path, fork_sha: str, upstream_sha: str) -> list[CommitInfo]:
    res = _git(repo, "log", "--no-merges", "--format=%H\t%cs\t%s", f"{fork_sha}..{upstream_sha}")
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


def triage(repo: Path, *, fork_ref: str, upstream_ref: str) -> dict:
    """对显式给定的 fork 与 upstream 提交执行纯只读双轴分诊。"""
    fork_sha = _rev_parse(repo, fork_ref)
    upstream_sha = _rev_parse(repo, upstream_ref)
    mb_res = _git(repo, "merge-base", fork_sha, upstream_sha)
    if mb_res.returncode != 0 or not mb_res.stdout.strip():
        raise ValueError(f"{fork_sha} 与 {upstream_sha} 没有共同祖先")
    merge_base_sha = mb_res.stdout.strip()

    already_absorbed = _git(repo, "merge-base", "--is-ancestor", upstream_sha, fork_sha).returncode == 0
    commits = [] if already_absorbed else _commits_in_range(repo, fork_sha, upstream_sha)

    fork_paths = _changed_files_between(repo, merge_base_sha, fork_sha)
    upstream_paths = _changed_files_between(repo, merge_base_sha, upstream_sha)
    overlap_paths = sorted(fork_paths & upstream_paths)
    conflict_risk, hotspots = evaluate_conflict_risk(overlap_paths)

    if already_absorbed:
        benefit_level = "低收益"
        action = "上游候选提交已完整合入当前 fork 基准，无需同步。"
    else:
        levels = {c.benefit for c in commits}
        if "高收益" in levels:
            benefit_level = "高收益"
            if conflict_risk == "高风险":
                action = "高收益且高风险：仍进入优先评估，建议尽快开同步分支并重点审阅重叠热点与新增基线豁免。"
            else:
                action = "建议尽快开启全量同步分支。"
        elif "中收益" in levels:
            benefit_level = "中收益"
            action = "可攒批定期全量同步。"
        else:
            benefit_level = "低收益"
            action = "暂缓同步，待后续出现高/中收益更新时一并吸收。"

    short_up = upstream_sha[:8]
    commands = {
        "create_sync_branch": f"git checkout -b upstream-sync-{short_up} {fork_sha}",
        "merge_upstream": f"git merge --no-ff {upstream_sha}",
        "verify_net_diff": f"python tools/verify_change.py --base {fork_sha} --head HEAD --range-mode direct --base-ref {fork_sha}",
        "merge_back_main": f"git checkout main && git merge --no-ff upstream-sync-{short_up}",
        "verify_ancestor": f"git merge-base --is-ancestor {upstream_sha} main",
    }

    return {
        "fork_ref": fork_ref,
        "upstream_ref": upstream_ref,
        "fork_sha": fork_sha,
        "upstream_sha": upstream_sha,
        "merge_base_sha": merge_base_sha,
        "already_absorbed": already_absorbed,
        "candidate_commit_count": len(commits),
        "benefit_level": benefit_level,
        "conflict_risk": conflict_risk,
        "recommended_action": action,
        "fork_changed_count": len(fork_paths),
        "upstream_changed_count": len(upstream_paths),
        "overlap_paths": overlap_paths,
        "overlap_hotspots": hotspots,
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


def format_markdown(report: dict) -> str:
    lines = [
        "# 上游收益分诊报告（upstream-triage）",
        "",
        f"- Fork 基准：`{report['fork_ref']}` → `{report['fork_sha']}`",
        f"- 上游候选：`{report['upstream_ref']}` → `{report['upstream_sha']}`",
        f"- 共同祖先：`{report['merge_base_sha']}`（已吸收：`{report['already_absorbed']}`）",
        f"- **收益等级**：`{report['benefit_level']}`（候选提交数：{report['candidate_commit_count']}）",
        f"- **冲突风险**：`{report['conflict_risk']}`（两侧路径重叠：{len(report['overlap_paths'])} 处，核心热点：{len(report['overlap_hotspots'])} 处）",
        f"- **建议动作**：{report['recommended_action']}",
        "",
    ]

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


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--fork", required=True, help="显式指定 fork 基准分支或 SHA")
    ap.add_argument("--upstream", required=True, help="显式指定上游候选分支或 SHA")
    ap.add_argument("--repo", type=Path, default=ROOT, help="Git 仓库目录（默认当前仓库）")
    ap.add_argument("--out", type=Path, default=None, help="写入 Markdown 分诊报告")
    ap.add_argument("--json", type=Path, default=None, help="写入 JSON 分诊报告")
    args = ap.parse_args(argv)

    rep = triage(args.repo.resolve(), fork_ref=args.fork, upstream_ref=args.upstream)
    md = format_markdown(rep)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(md, encoding="utf-8")
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
