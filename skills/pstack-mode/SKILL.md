---
name: pstack-mode
description: Use when executing engineering work in this fork across bug-fix, feature, refactoring, trace-forensics, upstream-sync, or shipping workflows under pstack guardrails.
---

# pstack-mode

遵循 `/no-prose` 纪律：可执行约束的唯一真源在 [tests/test_pstack_guards.py](../../tests/test_pstack_guards.py) 与 [tools/pstack_gate.py](../../tools/pstack_gate.py)。

## 24 条工程原则速查索引

1. **边界优先**：层间只通过 `hiro/contracts` 交互，未知字段保持 `None`。
2. **纯函数核心**：`reduce` 与 `invariants` 零设备/网络/文件 I/O。
3. **安全红线代码化**：ジュエル / 破棄 / リタイア / タイトルへ 由 `GuardedDevice` 与入口守卫测试守护。
4. **禁止 KAA 回流**：`src/`、`tools/`、`scripts/`、`app/` 零 `kaa`/`kotonebot` 导入。
5. **素材与敏感物隔离**：游戏截图与大体积二进制只进 `assets/pack/`，秘钥零入库。
6. **最小差异**：不改写上游 `lint.yml`、`test.yml`、`vendor/` 与无关热点。
7. **根因修复 (`fix-root-causes`)**：修复状态与边界根因，不堆防御性补丁掩盖症状。
8. **行为测试 (`test-behavior-not-implementation`)**：断言外部可观察行为，不绑定私有方法。
9. **真实产物闭环**：合成 trace → 严格回放 → 复盘 HTML 必须端到端产出真实文件。
10. **零跳过红线**：必验守卫与回放用例被跳过即判失败。
11. **错误路径必测**：缺失/空 trace、无匹配黄金用例、分数回退必须显式报错。
12. **CI 同口径环境**：类型检查与基线更新统一在 `Python 3.10 + .[dev]`（`--pythonpath` 显式指定）执行。
13. **基线棘轮**：`basedpyright` 多重集计数只减不增；Batch 1 DMM 目标文件保持 0。
14. **类型收窄到边界**：可空字段在模块边界判空收窄，禁止滥用 `Any` 或 `# type: ignore`。
15. **整组回退**：DMM R2 直接读数任一异常即整组回退同一会话视觉，绝不混拼。
16. **单一会话归属**：操作权租约与 `graceful_exit` 严格绑定目标实例，禁止全局强杀。
17. **输入冻结保护**：输入结果不明时冻结自动点击，只读核验或人工确认后解冻。
18. **差异路由验证**：按改动路径执行最小充分集，跨层/共享配置触发全量适用离线验证。
19. **重命名双匹配**：diff 路由同时匹配重命名前后路径。
20. **实机边界清晰**：离线闭环约束合并；Windows DMM 实机验收显式触发并留存版本与 R2 结果。
21. **术语一致**：遵循 [GLOSSARY.md](../../GLOSSARY.md)、「人工接管」与「待实机验收」分离。
22. **上游分诊双轴独立**：收益等级与冲突风险独立评估，高收益高风险仍优先评估。
23. **保留祖先关系**：合回 `main` 使用合并提交或快进，确保 `merge-base --is-ancestor` 可核验。
24. **小步可验证提交**：独立主题分支，Conventional Commits，每步先验后合。

## 6 套高频剧本

1. **`bug-fix`**：复现为失败行为用例（含 trace/黄金用例/边界单测）→ 根因修复 → `tools/verify_change.py` → 确认基线零新增。
2. **`feature`**：先定 `contracts` / 边界语义 → 特性分支小步实现 → 行为测试覆盖正常与失败路径 → `tools/verify_change.py`。
3. **`refactoring`**：先跑现有行为测试锁定基线 → 收拢边界/消除类型债务 → `basedpyright --pythonpath <dev-py> --writebaseline` → `tools/pstack_gate.py --base-ref main`。
4. **`trace-forensics`**：`tools/invariants_replay.py --fail-on-read-error` + `tools/viewer/build_exam_view.py` → 将根因沉淀为 `examples/` 或合成用例 → `tests/test_pstack_replay.py`。
5. **`upstream-sync`**：调用 `pstack-upstream` 技能执行双 SHA 分诊、全量合并与净变更验证。
6. **`shipping`**：`tools/verify_change.py` 全绿 + `pstack-gate / offline-verification` 通过；若含 DMM 行为改动，按 [ADR-0001](../../docs/adr/0001-use-gakuautotools-for-dmm.md) 完成 Windows 显式实机验收并记录版本与 R2 实测结果。
