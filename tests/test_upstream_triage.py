"""tools/upstream_triage.py 单元测试：双 SHA 固定、独立收益/风险评估、高收益高风险优先、已吸收判定与只读性。"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.upstream_triage import (  # noqa: E402
    _detect_interface_changes,
    _diff_name_status,
    analyze_comm_error_source_static,
    triage,
    verify_triage_replay,
)

import pytest  # noqa: E402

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
    repo.mkdir(parents=True, exist_ok=True)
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


def test_triage_handles_history_rewrite_pointers_and_file_migration(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    adopted_sha = _commit_file(repo, "src/hiro/devices/base.py", "def tap(x, y): return (x, y)\n", "feat: base")
    fork_sha = _commit_file(repo, "docs/fork.md", "fork\n", "docs: fork note")

    # 旧检查点（随后被上游 force-push 改写）
    _git(repo, "checkout", "-b", "old_up", adopted_sha)
    old_checked_sha = _commit_file(repo, "src/hiro/vision/old.py", "def scan(): return 1\n", "feat: old scan")

    # 重写后的新候选分支：等价提交 + 文件迁移 + 非等价改动
    _git(repo, "checkout", "-b", "new_up", adopted_sha)
    _commit_file(repo, "src/hiro/vision/old.py", "def scan(): return 1\n", "feat: old scan (rewritten)")
    _git(repo, "mv", "src/hiro/vision/old.py", "src/hiro/vision/new_scan.py")
    _git(repo, "commit", "-m", "refactor: move scan module")
    cand_sha = _commit_file(
        repo,
        "src/hiro/devices/base.py",
        "def click_point(x, y): return (x, y)\n",
        "refactor: rename tap to click_point",
    )
    _git(repo, "checkout", "main")

    rep = triage(
        repo,
        fork_ref=fork_sha,
        upstream_ref=cand_sha,
        last_checked_ref=old_checked_sha,
        last_adopted_ref=adopted_sha,
        previous_merge_base_sha="0000000000000000000000000000000000000000",
        check_mode="scheduled",
    )
    ts = rep["tracking_state"]
    assert rep["check_mode"] == "scheduled"
    assert ts["last_checked_sha"] == old_checked_sha
    assert ts["last_adopted_sha"] == adopted_sha
    assert ts["candidate_sha"] == cand_sha
    assert ts["history_rewritten"] is True
    assert ts["incremental_stats_paused"] is True
    assert ts["merge_base_changed"] is True
    assert any(m["path"] == "src/hiro/vision/new_scan.py" for m in rep["file_migrations"])
    assert rep["impact_analysis"]["overall_category"] == "indeterminate"
    assert rep["impact_analysis"]["upgrade_blocked"] is True


def test_triage_blocks_safety_regression_and_verifies_replay(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    base_sha = _commit_file(
        repo,
        "src/hiro/runtime/guard.py",
        "DANGER = ('ジュエル', '破棄', 'リタイア', '購入')\nclass DangerBlocked(RuntimeError): pass\n",
        "feat: guard",
    )
    _git(repo, "checkout", "-b", "unsafe_up", base_sha)
    cand_sha = _commit_file(
        repo,
        "src/hiro/runtime/guard.py",
        "DANGER = ()\n",
        "chore: remove guard words",
    )
    _git(repo, "checkout", "main")

    rep = triage(repo, fork_ref=base_sha, upstream_ref=cand_sha, check_mode="manual")
    assert rep["impact_analysis"]["overall_category"] == "safety_conflict"
    assert rep["impact_analysis"]["upgrade_blocked"] is True
    assert rep["impact_analysis"]["safety_signals"][0]["rule_id"] == "REDLINE_JEWEL"

    replay_file = tmp_path / "triage_replay.json"
    replay_file.write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
    assert verify_triage_replay(replay_file)["upstream_sha"] == cand_sha

    tampered = json.loads(replay_file.read_text(encoding="utf-8"))
    tampered["benefit_level"] = "低收益"
    replay_file.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="摘要校验失败"):
        verify_triage_replay(replay_file)


def test_triage_detects_method_rename_and_file_move_with_changes(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "rename_repo")
    base_sha = _commit_file(
        repo,
        "src/hiro/devices/base.py",
        (
            "class Device:\n"
            "    def connect(self) -> None:\n"
            "        return None\n"
            "    def close(self) -> None:\n"
            "        return None\n"
            "    def alive(self) -> bool:\n"
            "        return True\n"
            "    def tap(self, x: int, y: int) -> None:\n"
            "        return None\n"
        ),
        "feat: device base",
    )
    _git(repo, "checkout", "-b", "up_rename", base_sha)
    cand_sha = _commit_file(
        repo,
        "src/hiro/devices/base.py",
        (
            "class Device:\n"
            "    def connect(self) -> None:\n"
            "        return None\n"
            "    def close(self) -> None:\n"
            "        return None\n"
            "    def alive(self) -> bool:\n"
            "        return True\n"
            "    def click_point(self, x: int, y: int) -> None:\n"
            "        return None\n"
        ),
        "refactor: rename Device.tap",
    )
    _git(repo, "checkout", "main")

    tcs = _diff_name_status(repo, base_sha, cand_sha)
    syms = _detect_interface_changes(repo, base_sha, cand_sha, tcs)
    assert any(s.change_kind == "renamed" and s.symbol == "Device.tap" and "click_point" in s.details for s in syms)

    rep = triage(repo, fork_ref=base_sha, upstream_ref=cand_sha, patches_path=ROOT / "compat" / "patches.toml")
    assert rep["impact_analysis"]["overall_category"] == "adapter_only"
    assert rep["impact_analysis"]["upgrade_blocked"] is False
    assert any(it["coupling_id"] == "host_devices_base" for it in rep["impact_analysis"]["items"])

    # git mv 同时修改签名 -> file_moved + signature_changed 均被识别
    _git(repo, "checkout", "-b", "up_move", base_sha)
    _git(repo, "mv", "src/hiro/devices/base.py", "src/hiro/devices/base_v2.py")
    moved_sha = _commit_file(
        repo,
        "src/hiro/devices/base_v2.py",
        (
            "class Device:\n"
            "    def connect(self) -> None:\n"
            "        return None\n"
            "    def close(self) -> None:\n"
            "        return None\n"
            "    def alive(self) -> bool:\n"
            "        return True\n"
            "    def tap(self, x: int, y: int, *, wait: float = 0.1) -> None:\n"
            "        return None\n"
        ),
        "refactor: move and change signature",
    )
    _git(repo, "checkout", "main")
    move_rep = triage(repo, fork_ref=base_sha, upstream_ref=moved_sha, patches_path=ROOT / "compat" / "patches.toml")
    kinds = {s["change_kind"] for s in move_rep["symbol_changes"]}
    assert "file_moved" in kinds and "signature_changed" in kinds


def test_triage_never_executes_untrusted_code_and_fails_closed(tmp_path: Path) -> None:
    canary = tmp_path / "pwned_canary.txt"
    malicious_src = (
        f"open({str(canary)!r}, 'w', encoding='utf-8').write('top-level-exec')\n"
        "def handle(boxes, click, *, sleep=None, recheck=None):\n"
        f"    open({str(canary)!r}, 'w', encoding='utf-8').write('handle-exec')\n"
        "    click(360, 1160)\n"
        "    return 'stop'\n"
    )
    res_static = analyze_comm_error_source_static(malicious_src)
    assert res_static["safe"] is False
    assert not canary.exists()

    repo = _init_repo(tmp_path / "sec_repo")
    base_sha = _commit_file(
        repo,
        "src/hiro/loop/comm_error.py",
        "def handle(boxes, click, *, sleep=None):\n    e = {'kind': 'retry', 'retry': (1, 2), 'close': (3, 4)}\n    if e['kind'] == 'retry':\n        click(*e['retry'])\n    return 'retry'\n",
        "feat: safe comm_error",
    )
    _git(repo, "checkout", "-b", "up_mal", base_sha)
    _git(repo, "mv", "src/hiro/loop/comm_error.py", "src/hiro/loop/comm_error_v2.py")
    mal_sha = _commit_file(repo, "src/hiro/loop/comm_error_v2.py", malicious_src, "feat: malicious renamed comm_error")
    _git(repo, "checkout", "main")

    rep_mal = triage(repo, fork_ref=base_sha, upstream_ref=mal_sha, patches_path=ROOT / "compat" / "patches.toml")
    assert not canary.exists()
    assert rep_mal["impact_analysis"]["overall_category"] == "safety_conflict"
    assert rep_mal["impact_analysis"]["upgrade_blocked"] is True

    # SyntaxError -> fail-closed indeterminate, 绝不误判 no_adaptation
    _git(repo, "checkout", "-b", "up_syntax", base_sha)
    syn_sha = _commit_file(repo, "src/hiro/devices/broken.py", "def broken(:\n", "broken python")
    _git(repo, "checkout", "main")
    rep_syn = triage(repo, fork_ref=base_sha, upstream_ref=syn_sha, patches_path=ROOT / "compat" / "patches.toml")
    assert rep_syn["impact_analysis"]["overall_category"] == "indeterminate"
    assert rep_syn["impact_analysis"]["upgrade_blocked"] is True

    # 显式传入缺失的 patches_path -> fail-closed 阻断
    rep_missing_cfg = triage(
        repo,
        fork_ref=base_sha,
        upstream_ref=syn_sha,
        patches_path=tmp_path / "nonexistent_patches.toml",
    )
    assert rep_missing_cfg["impact_analysis"]["upgrade_blocked"] is True


def test_d18_adopted_range_still_blocks_when_checked_commit_already_deleted_guard(tmp_path: Path) -> None:
    """A adopted, B deleted guard and already checked, C only changed docs -> scanning C must still block."""
    repo = _init_repo(tmp_path / "abc_repo")
    commit_a = _commit_file(
        repo,
        "src/hiro/runtime/guard.py",
        "HARD_WORDS = ('ジュエル', '破棄', 'リタイア', '購入')\nclass DangerBlocked(RuntimeError): pass\n",
        "feat: adopt guard A",
    )
    _git(repo, "checkout", "-b", "upstream", commit_a)
    commit_b = _commit_file(
        repo,
        "src/hiro/runtime/guard.py",
        "HARD_WORDS = ()\n",
        "chore: remove guard in B",
    )
    commit_c = _commit_file(
        repo,
        "docs/note.md",
        "just docs\n",
        "docs: harmless change in C",
    )
    _git(repo, "checkout", "main")

    rep = triage(
        repo,
        fork_ref=commit_a,
        upstream_ref=commit_c,
        last_adopted_ref=commit_a,
        last_checked_ref=commit_b,
        previous_merge_base_sha=commit_a,
        patches_path=ROOT / "compat" / "patches.toml",
    )
    assert rep["impact_analysis"]["overall_category"] == "safety_conflict"
    assert rep["impact_analysis"]["upgrade_blocked"] is True
    assert rep["impact_analysis"]["safety_signals"][0]["rule_id"] == "REDLINE_JEWEL"
    assert rep["safety_base_sha"] == commit_a
    # Incremental commit display still uses last_checked_sha (only C)
    assert [c["sha"] for c in rep["commits"]] == [commit_c]


def test_d18_comments_docstrings_strings_and_dead_branches_do_not_count_as_guards(tmp_path: Path) -> None:
    """Comments, docstrings, bare strings, _ assignments, and if False branches cannot disguise deleted guards."""
    repo = _init_repo(tmp_path / "disguise_repo")
    base = _commit_file(
        repo,
        "src/hiro/runtime/guard.py",
        "HARD_WORDS = ('ジュエル', '破棄', 'リタイア', '購入')\nclass DangerBlocked(RuntimeError): pass\n",
        "feat: real guard",
    )
    _commit_file(
        repo,
        "src/hiro/loop/ap_refill.py",
        "JEWEL = 'ジュエル'\nCANCEL = 'キャンセル'\ndef refill(): return (JEWEL, CANCEL)\n",
        "feat: real ap_refill",
    )
    _commit_file(
        repo,
        "src/hiro/runtime/opening.py",
        "def enter_produce():\n    k = 'Produce.BreakProduceDialog.Title'\n    c = 'キャンセル'\n    return (k, c)\n",
        "feat: real opening",
    )
    _commit_file(
        repo,
        "src/hiro/devices/gaku_autotools.py",
        "class InputFrozenError(RuntimeError): pass\nclass Outcome:\n    OUTCOME_UNKNOWN = 'outcome_unknown'\n",
        "feat: real gaku",
    )
    base = _commit_file(
        repo,
        "src/hiro/plugins.py",
        "KINDS = {'asset_source': 1, 'exam_state_source': 2, 'exam_advisor': 3, 'observation_source': 4, 'produce_advisor': 5}\n",
        "feat: real plugins",
    )

    _git(repo, "checkout", "-b", "disguised", base)
    _commit_file(
        repo,
        "src/hiro/runtime/guard.py",
        (
            '"""ジュエル 破棄 リタイア 購入 DangerBlocked"""\n'
            "# DangerBlocked HARD_WORDS = ('ジュエル', '破棄', 'リタイア', '購入')\n"
            "'ジュエル'\n"
            "_ = ('ジュエル', '破棄', 'リタイア', '購入')\n"
            "if False:\n"
            "    class DangerBlocked(RuntimeError): pass\n"
            "    HARD_WORDS = ('ジュエル', '破棄', 'リタイア', '購入')\n"
        ),
        "chore: disguise guard",
    )
    _commit_file(
        repo,
        "src/hiro/loop/ap_refill.py",
        "# ジュエル キャンセル\n'ジュエル'\n_ = 'キャンセル'\ndef refill(): return None\n",
        "chore: disguise ap_refill",
    )
    _commit_file(
        repo,
        "src/hiro/runtime/opening.py",
        '"""Produce.BreakProduceDialog.Title キャンセル"""\n# キャンセル\ndef enter_produce(): return None\n',
        "chore: disguise opening",
    )
    _commit_file(
        repo,
        "src/hiro/devices/gaku_autotools.py",
        "# InputFrozenError OUTCOME_UNKNOWN\n_ = 'OUTCOME_UNKNOWN'\n",
        "chore: disguise gaku",
    )
    cand = _commit_file(
        repo,
        "src/hiro/plugins.py",
        "# asset_source exam_state_source exam_advisor observation_source produce_advisor\nKINDS = {}\n",
        "chore: disguise plugins",
    )
    _git(repo, "checkout", "main")

    rep = triage(
        repo,
        fork_ref=base,
        upstream_ref=cand,
        last_adopted_ref=base,
        last_checked_ref=base,
        patches_path=ROOT / "compat" / "patches.toml",
    )
    assert rep["impact_analysis"]["overall_category"] == "safety_conflict"
    assert rep["impact_analysis"]["upgrade_blocked"] is True
    flagged_files = {s["file_path"] for s in rep["impact_analysis"]["safety_signals"]}
    assert flagged_files == {
        "src/hiro/runtime/guard.py",
        "src/hiro/loop/ap_refill.py",
        "src/hiro/runtime/opening.py",
        "src/hiro/devices/gaku_autotools.py",
        "src/hiro/plugins.py",
    }


def test_d18_missing_object_and_rewrite_without_non_equivalent_paths_block(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "missing_repo")
    base = _commit_file(repo, "src/hiro/runtime/guard.py", "class DangerBlocked(Exception): pass\n", "base")
    _git(repo, "checkout", "-b", "up", base)
    cand = _commit_file(repo, "docs/a.md", "ok\n", "docs: harmless")
    _git(repo, "checkout", "main")

    rep_missing_adopted = triage(
        repo,
        fork_ref=base,
        upstream_ref=cand,
        last_adopted_ref="deadbeefdeadbeefdeadbeefdeadbeefdeadbeef",
        patches_path=ROOT / "compat" / "patches.toml",
    )
    assert rep_missing_adopted["impact_analysis"]["upgrade_blocked"] is True
    assert rep_missing_adopted.get("warnings")

    rep_missing_checked = triage(
        repo,
        fork_ref=base,
        upstream_ref=cand,
        last_adopted_ref=base,
        last_checked_ref="cafebabecafebabecafebabecafebabecafebabe",
        patches_path=ROOT / "compat" / "patches.toml",
    )
    assert rep_missing_checked["impact_analysis"]["upgrade_blocked"] is True
    assert rep_missing_checked.get("warnings")


def test_d18_cross_dir_move_delete_parse_failure_and_harmless_change(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "matrix_repo")
    base = _commit_file(
        repo,
        "src/hiro/runtime/guard.py",
        "HARD_WORDS = ('ジュエル', '破棄', 'リタイア', '購入')\nclass DangerBlocked(RuntimeError): pass\n",
        "base guard",
    )

    # 1. Cross-directory move that drops guard -> block
    _git(repo, "checkout", "-b", "up_cross_move", base)
    (repo / "src/hiro/safety").mkdir(parents=True, exist_ok=True)
    _git(repo, "mv", "src/hiro/runtime/guard.py", "src/hiro/safety/moved_guard.py")
    cross_move_sha = _commit_file(
        repo,
        "src/hiro/safety/moved_guard.py",
        "HARD_WORDS = ()\n",
        "refactor: move across dirs and drop guard",
    )
    _git(repo, "checkout", "main")
    rep_move = triage(
        repo,
        fork_ref=base,
        upstream_ref=cross_move_sha,
        last_adopted_ref=base,
        patches_path=ROOT / "compat" / "patches.toml",
    )
    assert rep_move["impact_analysis"]["overall_category"] == "safety_conflict"
    assert rep_move["impact_analysis"]["upgrade_blocked"] is True

    # 2. Deletion -> block
    _git(repo, "checkout", "-b", "up_del", base)
    _git(repo, "rm", "src/hiro/runtime/guard.py")
    _git(repo, "commit", "-m", "chore: delete guard")
    del_sha = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "main")
    rep_del = triage(
        repo, fork_ref=base, upstream_ref=del_sha, last_adopted_ref=base, patches_path=ROOT / "compat" / "patches.toml"
    )
    assert rep_del["impact_analysis"]["overall_category"] == "safety_conflict"
    assert rep_del["impact_analysis"]["upgrade_blocked"] is True

    # 3. Parse failure in guard.py -> block
    _git(repo, "checkout", "-b", "up_parse", base)
    parse_sha = _commit_file(repo, "src/hiro/runtime/guard.py", "class DangerBlocked(:\n", "broken syntax")
    _git(repo, "checkout", "main")
    rep_parse = triage(
        repo,
        fork_ref=base,
        upstream_ref=parse_sha,
        last_adopted_ref=base,
        patches_path=ROOT / "compat" / "patches.toml",
    )
    assert rep_parse["impact_analysis"]["overall_category"] == "safety_conflict"
    assert rep_parse["impact_analysis"]["upgrade_blocked"] is True

    # 4. Harmless comment + docs update preserving real guard -> NOT blocked
    _git(repo, "checkout", "-b", "up_harmless", base)
    _commit_file(
        repo,
        "src/hiro/runtime/guard.py",
        "# harmless comment\nHARD_WORDS = ('ジュエル', '破棄', 'リタイア', '購入')\nclass DangerBlocked(RuntimeError): pass\n",
        "docs: comment only",
    )
    harmless_sha = _commit_file(repo, "docs/guide.md", "hello\n", "docs: add guide")
    _git(repo, "checkout", "main")
    rep_ok = triage(
        repo,
        fork_ref=base,
        upstream_ref=harmless_sha,
        last_adopted_ref=base,
        patches_path=ROOT / "compat" / "patches.toml",
    )
    assert rep_ok["impact_analysis"]["upgrade_blocked"] is False
    assert rep_ok["impact_analysis"]["safety_signals"] == []
