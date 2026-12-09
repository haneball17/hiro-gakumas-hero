# 采用隔离式 pstack 工程门禁与收益驱动的上游同步边界

在 fork 自 `matto49/hiro-gakumas-hero` 的本仓库落地 pstack 工程准则时，决定将工程门禁、验证路由与精简 Agent 技能全部放在隔离的独立文件与命名空间中，保持与 `upstream/main` 的收益驱动全量合并同步，并将离线真实产物闭环设为默认强制门禁、实机操作保留为显式人工触发的受控验收。这样既能用机器可执行防线约束日常研发质量，又不会在后续合入上游更新时制造大面积机械冲突或触碰实机不可逆红线。

## 取舍

- **隔离增量而非改写上游基建**：新增独立守卫测试（`tests/test_pstack_guards.py`）、门禁与验证脚本（`tools/pstack_gate.py`、`tools/verify_change.py`、`tools/upstream_triage.py`）、独立工作流（`.github/workflows/pstack-gate.yml`）以及独立技能目录（`skills/pstack-*`）；不改写上游 `lint.yml` / `test.yml`，不重排上游 `AGENTS.md` 正文与原有 5 个技能，仅在 `AGENTS.md` 末尾 `## Agent skills` 追加最小入口指针。放弃直接修改上游 CI 与全文重构 `AGENTS.md`，以避免每次同步上游都产生高成本人工解冲突。
- **按收益安排全量上游同步**。分诊以计划接收合并的 fork `main` 提交和上游候选提交为显式输入，报告记录两个 SHA，独立评估收益和冲突风险。同步分支全量合并固定的上游提交。合回 fork `main` 时保留上游祖先关系，使用合并提交或快进，以便下次分诊准确识别已吸收的更新。
- **离线检查约束合并，受控实机验收约束 DMM 发布**。fork 的 `main` 将 `pstack-gate / offline-verification` 配为必过检查。离线检查通过后，涉及 DMM 行为的改动可带着「待实机验收」状态合并。[ADR-0001](0001-use-gakuautotools-for-dmm.md) 要求的 DMM 切换与 R2 直接读数发布，仍须在 Windows 上显式触发验收并留存结果。受控实机验收受仓库安全红线约束。「人工接管」沿用 `GLOSSARY.md` 中的运行期含义。
- **渐进收紧存量代码**。Phase 2 聚焦 GakuAutoTools DMM 栈、`state/`、`loop/` 和 `runtime/`，DMM 批次按边界行为验收。CI 使用 Linux、Python 3.10 和 `.[dev]`，结合类型检查和逐条基线比较约束新增豁免。常规改动保持基线收紧，上游同步确需增加豁免时在同步 PR 中逐项审查。上游热点随具体需求收紧，控制跨文件改动规模。

详见 [pstack 工程化改造与上游同步方案](../ryugi/specs/2026-12-09-pstack-engineering-adoption-design.md)。
