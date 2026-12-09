"""tools/upstream_triage.py 单元测试：双 SHA 固定、独立收益/风险评估、高收益高风险优先、已吸收判定与只读性。"""

from __future__ import annotations

import subprocess
from pathlib import Path

from tools.upstream_triage import triage

import pytest

pytestmark = [pytest.mark.synthetic, pytest.mark.play_free]


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return res.stdout.strip()


def _commit_file(repo: Path, rel: str, content: str, msg: str) -> str:
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    _git(repo, "add", rel)
    _git(repo, "commit", "-m", msg)
    return _git(repo, "rev-parse", "HEAD")


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Tester")
    _commit_file(repo, "README.md", "base\n", "chore: init")
    return repo


def test_triage_evaluates_high_benefit_and_high_risk_independently(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    base_sha = _git(repo, "rev-parse", "HEAD")

    # fork 侧改了 3 个核心文件
    _commit_file(repo, "src/hiro/devices/gaku_autotools.py", "fork1\n", "feat(dmm): fork1")
    _commit_file(repo, "src/hiro/runtime/loop.py", "fork2\n", "feat(rt): fork2")
    fork_sha = _commit_file(repo, "src/hiro/state/invariants.py", "fork3\n", "feat(state): fork3")

    # upstream 侧从共同祖先也改了这 3 个核心文件 + vision OCR 修复
    _git(repo, "checkout", "-b", "upstream_cand", base_sha)
    _commit_file(repo, "src/hiro/devices/gaku_autotools.py", "up1\n", "fix(dmm): win compat")
    _commit_file(repo, "src/hiro/runtime/loop.py", "up2\n", "fix(runtime): crash guard")
    _commit_file(repo, "src/hiro/state/invariants.py", "up3\n", "fix(state): ocr master sync")
    up_sha = _commit_file(repo, "src/hiro/vision/hif.py", "up4\n", "fix(vision): ocr accuracy")

    _git(repo, "checkout", "main")
    before_head = _git(repo, "rev-parse", "HEAD")

    rep = triage(repo, fork_ref="main", upstream_ref="upstream_cand")
    assert rep["fork_sha"] == fork_sha
    assert rep["upstream_sha"] == up_sha
    assert rep["merge_base_sha"] == base_sha
    assert rep["already_absorbed"] is False
    assert rep["benefit_level"] == "高收益"
    assert rep["conflict_risk"] == "高风险"
    assert "优先评估" in rep["recommended_action"]
    assert len(rep["overlap_hotspots"]) == 3
    assert fork_sha in rep["commands"]["create_sync_branch"]
    assert up_sha in rep["commands"]["merge_upstream"]
    # 纯只读验证：分支与 HEAD 均未改变
    assert _git(repo, "rev-parse", "HEAD") == before_head
    assert _git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "main"


def test_triage_detects_already_absorbed_upstream(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    up_sha = _commit_file(repo, "docs/a.md", "v1\n", "docs: add a")
    _commit_file(repo, "docs/b.md", "v2\n", "docs: add b")
    rep = triage(repo, fork_ref="main", upstream_ref=up_sha)
    assert rep["already_absorbed"] is True
    assert rep["candidate_commit_count"] == 0
    assert "无需同步" in rep["recommended_action"]
