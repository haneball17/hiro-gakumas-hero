---
name: pstack-verify
description: Use when verifying local changes, pull requests, or upstream sync branches with diff-routed offline checks and DMM pending-acceptance reporting.
---

# pstack-verify

使用 [tools/verify_change.py](../../tools/verify_change.py) 按改动路径自动路由离线真实产物验证，并运行 [tools/pstack_gate.py](../../tools/pstack_gate.py) 执行硬门禁。

## 三种调用口径

1. **本地开发**：`python tools/verify_change.py --python <dev-python> --base-ref main`（收集 `HEAD` 相对的已暂存、未暂存与未忽略新文件）。
2. **PR 检查**：`python tools/verify_change.py --base <base-sha> --head <head-sha> --range-mode merge-base --base-ref <base-sha>`。
3. **上游同步**：`python tools/verify_change.py --base <fork-sha> --head HEAD --range-mode direct --base-ref <fork-sha>`。

## 核查要点

- 报告必须列出输入模式、解析后的 SHA、命中路由、命令退出码、pytest 用例数与跳过数及真实产物摘要。
- **零跳过红线**：`tests/test_pstack_guards.py` 与 `tests/test_pstack_replay.py` 必验用例必须全部执行且 `skipped == 0`。
- **CI 类型口径**：复现 CI `basedpyright` 时，务必使用仅装 `.[dev]` 的 Python 3.10 环境并显式传 `--python <dev-python>`。
- **实机与人工边界**：
  - 涉及 DMM 行为改动时，离线通过后报告会输出「待实机验收场景」，合并可带「待实机验收」状态，实机验证须由开发者在 Windows 显式触发。
  - 「人工接管」沿用 [GLOSSARY.md](../../GLOSSARY.md) 的运行期含义，不与发布前的「受控实机验收」混用。
