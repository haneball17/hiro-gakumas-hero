# ADR-0003（M0–M4）最终验收与合并准入报告

- 验证日期：2026-12-15
- 验证分支：`feat/adr0003-m4-compat-matrix`（独立工作树 `adr0003-m4-compat-matrix`）
- 统一门禁裁决：`ready_for_review`（`verified=17 | unverified=3 | failed=0`，`approved_live_combination=False`）

## 1. M0–M4 分阶段验收汇总

| 阶段 | 交付范围 | 关键验证项 | 实测结果 | 状态 |
|---|---|---|---|---|
| M0 | 基线锁定、耦合点清单、脱敏协议向量、历史行为探针 | `baselines`、`coupling_registry`（49 处，0 缺失/0 未登记）、`protocol_vectors`（3 画像 13 用例）、`historical_patch_drift`（7 组 29 文件次）、`historical_behaviors` | 全部 `verified`，0 失败 | 通过 |
| M1 | 独立核心 `hiro_local_core.r2`、R2 协议客户端与 `R2ExamBridge` | `core_isolation`（core 9 + client 3 + store 4，0 越界）、`pytest_r2_direct`（20/20，0 跳过） | 全部 `verified`，0 失败 | 通过 |
| M2 | 会话绑定、重入租约、单次输入许可、写前落盘与人工解冻 | `tests/test_adr0003_m2_input_core.py`、`tests/test_gaku_autotools_device.py`、`tests/test_dmm_lifecycle.py`、TLA+ 输入/生命周期模型 | 全部 `verified`，0 失败 | 通过 |
| M3 | 组件安装/回滚事务、版本组合兼容性、Go 桌面契约与机器可读报告 | `tests/test_adr0003_m3_components.py`、`go_desktop_contract`（`app` 与 `plugins/settings` 全过）、TLA+ 组件模型 | 全部 `verified`，0 失败 | 通过 |
| M4 | 上游自动检测、五类影响分析、2×2 兼容矩阵、回归演练、离线重放与只读工作流 | `upstream_detection`、`impact_analysis`、`cross_version_matrix`（6/6）、`regression_drills`、`core_standalone_tests`（14/14）、`pytest_compat_core`（137/137） | 全部 `verified`，0 失败 | 通过 |

## 2. TLA+ 形式化验证复核（TLC v1.7.4）

| 类型 | 规约与配置 | 实测不同状态数 | 预期不变量 / 结果 | 实测判定 |
|---|---|---:|---|---|
| 正向 | `formal/dmm_input_freeze/GakuInputFreeze.cfg` | 304 | 0 违反 | `verified` |
| 正向 | `formal/dmm_lifecycle/DmmLifecycle.cfg` | 20 | 0 违反 | `verified` |
| 正向 | `formal/dmm_components/DmmComponents.cfg` | 36 | 0 违反 | `verified` |
| 负向反例 | `formal/dmm_input_freeze/LegacyProvider.cfg` | 130 | 命中 `VerifyRequiresFreshFrame` | `verified` |
| 负向反例 | `formal/dmm_input_freeze/LegacyPresent.cfg` | 58 | 命中 `VerifyRequiresFreshFrame` | `verified` |
| 负向反例 | `formal/dmm_input_freeze/LegacyMemoryOnly.cfg` | 9 | 命中 `UnknownRemainsFrozen` | `verified` |
| 负向反例 | `formal/dmm_components/LegacyAllowTaskWhilePending.cfg` | 11 | 命中 `NormalTasksBlockedWhilePending` | `verified` |
| 负向反例 | `formal/dmm_components/LegacyOverwriteUserMod.cfg` | 21 | 命中 `NoPartialRollbackCorruption` | `verified` |
| 负向反例 | `formal/dmm_components/LegacyUnverifiedRollback.cfg` | 21 | 命中 `NoPartialRollbackCorruption` | `verified` |
| 候选快照 | `8bc62e42` / `31aeb67f`（3 套正向） | 59 / 20 / 13 | 0 违反 | `verified` |

## 3. 历史、真实后继与模拟破坏性回归演练

### 3.1 真实后继与历史重写演练

- **真实后继演进**（`45bfabc2 -> 15ecc6ba`，13 条真实提交）：自动识别为 `高收益`，影响类别 `adapter_only`，`upgrade_blocked = False`，`hiro_local_core` 改动文件数 `0`，`GakuAutoTools` 改动文件数 `0`。
- **真实历史重写**（`b9cadb10 -> 15ecc6ba`）：正确触发 `history_rewritten = True`、`incremental_stats_paused = True`，按树差异与 `patch-id` 完成重建映射（树差异 370 文件，非等价提交采样 40 条）。
- **七组历史提交**：`#395`（9 文件/H 失败 4）、`#573`（6 文件/H 失败 3，触发安全红线阻断）、`#339`（2 文件/0 失败）、`#609`（3 文件/2 失败）、`#633`（6 文件/2 失败）、`#635`（2 文件/2 失败）、`#634`（1 文件/1 失败），与 ADR-0003 §4.1 完全吻合。

### 3.2 六类模拟破坏性变更隔离演练

| 演练场景 | 影响类别 | 核心改动数 | G 改动数 | 阻断升级 | 结果 |
|---|---|---:|---:|---|---|
| 模拟 1：函数与属性改名（`tap` / `remaining`） | `adapter_only` | 0 | 0 | `False` | `PASS` |
| 模拟 2：参数签名变化（`duration_ms` / `hold_ms`） | `adapter_only` | 0 | 0 | `False` | `PASS` |
| 模拟 3：数据结构嵌套变化（`frame.hud.*`） | `adapter_only` | 0 | 0 | `False` | `PASS` |
| 模拟 4：插件接口删除（移除 `observation_source`） | `safety_conflict` | 0 | 0 | `True` | `PASS` |
| 模拟 5：执行顺序变化（同帧重复读防混源与幂等） | `adapter_only` | 0 | 0 | `False` | `PASS` |
| 模拟 6：安全规则冲突（移除危险词 + 点击タイトルへ） | `safety_conflict` | 0 | 0 | `True` | `PASS` |

## 4. 跨版本矩阵与不兼容候选隔离

- 2×2 主矩阵 4 格与 2 格负对照共 6 格全部 `verified`，均标注为 `baseline_kind = "test_baseline"`，`approved_live_combination = False`，所有拒绝格写请求数为 `0`。
- 不兼容候选隔离验证通过：缺失能力预检拦截（`preflight_blocked = True`）、摘要篡改拦截（`AssetChecksumError`）、验收失败自动回滚（`status = "rolled_back"`），当前可用组合文件哈希与 `tasks_allowed = True` 全程不受破坏。
- 静态与工程门禁：`ruff check .` 0 错误、`ruff format --check .` 全通过、`basedpyright` 扫描 `packages/hiro_local_core/src` 与 `src/hiro_local` 为 0 错误、`pstack_offline_guards_and_lint`（守卫回放 17/17 0 跳过 + 基线棘轮新增 0）通过、离线重放 `--offline-replay` 确定性校验通过。

## 5. 剩余风险与未验证项

1. `known_h01_report_defect`（`unverified`）：存量 `src/hiro/loop/report.py` 空决策报告缺陷（属于 ROADMAP M0 H01 范围，不在 ADR-0003 边界改造范围内）。
2. `pstack_basedpyright_ci_dev`（`unverified`）：本地虚拟环境为 `local-play`，存在 99 处环境差异，合入前需在 CI Linux `.[dev]`（`ci-dev`）口径下复核全仓 `basedpyright`。
3. `live_windows_acceptance`（`unverified`）：本轮严格遵守不启动游戏与不修改真实游戏目录约束，ADR-0001 要求的 Windows DMM 静默后台、R2 三项读取/回退/切回及整套安装回滚仍待受控窗口实机验收。

## 6. 后续整体验收与合并 main 准入结论

- **离线工程与架构准入（可放行审阅）**：ADR-0003 M0–M4 全部必验离线门禁（17/17 必验项通过、0 失败、TLA+ 3 正 6 负全过、核心与 G 零修改演练通过、Go 契约全过）已完备，可在人工审阅通过后作为集成分支合入目标分支。
- **合并 `main` 前必补条件**：合入 `main` 时须先通过 `pstack-gate / offline-verification`（`ci-dev` 环境下 `basedpyright` 0 新增错误）。
- **面向玩家激活默认组合前必补条件**：必须完成一次受控窗口下的 Windows DMM 实机组合验收（ADR-0001 与 ROADMAP K1–K8），在此之前 `compat/matrix.toml` 与报告中的 `approved_live_combination` 必须保持 `false`。
