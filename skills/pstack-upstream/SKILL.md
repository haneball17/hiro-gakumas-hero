---
name: pstack-upstream
description: Use when triaging upstream commits from matto49/hiro-gakumas-hero, syncing upstream updates into the fork, or verifying net-diff and ancestry after merge.
---

# pstack-upstream

使用只读工具 [tools/upstream_triage.py](../../tools/upstream_triage.py) 按收益安排全量上游同步。

## 标准同步流程

1. **刷新远端引用**：`git fetch upstream`（不自动改动本地分支）。
2. **固定双 SHA 分诊**：
   ```bash
   python tools/upstream_triage.py --fork main --upstream upstream/main
   ```
   记录报告中的 `fork_sha`、`upstream_sha` 与 `merge_base_sha`。收益等级与冲突风险独立评估，高收益且高风险仍进入优先评估。
3. **建分支并全量合并**：
   ```bash
   git checkout -b upstream-sync-<short> <fork_sha>
   git merge --no-ff <upstream_sha>
   ```
4. **净变更验证与基线审查**：
   ```bash
   python tools/verify_change.py --base <fork_sha> --head HEAD --range-mode direct --base-ref <fork_sha> --python <dev-python>
   ```
   若上游同步确需新增 `basedpyright` 基线豁免，必须在同步 PR 中逐项审查后方可使用 `--allow-baseline-growth`。
5. **保留祖先关系合回 `main` 并核对**：
   ```bash
   git checkout main && git merge --no-ff upstream-sync-<short>
   git merge-base --is-ancestor <upstream_sha> main
   ```
