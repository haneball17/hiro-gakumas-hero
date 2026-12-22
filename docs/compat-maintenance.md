# ADR-0003 跨仓库兼容架构与日常维护手册

本文档面向 `hiro-gakumas-hero`（H）与 `GakuAutoTools`（G）维护者，固定 M0–M4 落地后的分层架构、日常上游跟踪流程、常用命令、2×2 测试基线矩阵及回滚处置规范。

## 1. 最终架构图

```mermaid
flowchart TB
    UI["桌面端 (Go app/wire.go & settings)"] -->|版本化 JSON Schema v1| Entry["H 任务与组件入口 (dmm_components / cli)"]
    Host["Hiro 宿主 (vision / reduce / deciders / guard)"] --> Bridge["hiro_local.bridge (device_bridge / exam_r2 / components_bridge)"]
    Entry --> Bridge
    Bridge --> Core["hiro_local_core (零 I/O 独立核心: r2 / session / lease / input_safety / components / upstream_model / compat_report)"]
    Bridge --> Client["hiro_local.gaku_client (r2 / transport 协议编解码)"]
    Bridge --> Store["hiro_local.store (file_lease / pending_store / component_store)"]
    Client -->|127.0.0.1 已绑定会话| G["GakuAutoTools 原生组件与协议向量"]
    Watch["M4 自动化门禁 (upstream_triage + compat_matrix + compat_verify + adr0003-compat-watch.yml)"] --> Core
    Watch --> Bridge
    Watch --> G
```

核心边界约束如下。

1. `packages/hiro_local_core/` 不导入 `hiro`、`hiro_local`、`os`、`pathlib`、`subprocess`、`socket`、`urllib` 或第三方网络库。
2. `src/hiro_local/gaku_client/` 与 `src/hiro_local/store/` 不导入 `hiro`。
3. 宿主中所有与本地 DMM 栈耦合的模块必须在 `compat/patches.toml` 登记（当前 51 处，Python 47、Go 4），由 `compat_verify.py` 的 AST 审计守卫。

## 2. 日常维护手册

### 2.1 上游演进检查（手动与定时）

1. 配置位于 `compat/upstream_state.toml`，分别锁定 `last_adopted_sha`、`last_checked_sha`、`candidate_sha` 与 `previous_merge_base_sha`。
2. 常规增量演进时，运行 `tools/upstream_triage.py` 或 `tools/compat_verify.py` 获取更新收益、适配风险与五类影响结论（`no_adaptation`、`adapter_only`、`core_contract_change`、`safety_conflict`、`indeterminate`）。
3. 触发 `safety_conflict`、`core_contract_change` 或 `indeterminate` 时，升级自动阻断，按影响明细定位受影响文件、符号、适配器和安全规则。
4. `.github/workflows/adr0003-compat-watch.yml` 已于 2026-12-22 获维护者授权启用每日只读定时检测（`schedule: "0 2 * * *"`，`permissions: contents: read`，`persist-credentials: false`），仅生成兼容性报告产物；禁止自动合并、部署或启动真实游戏。

### 2.2 强制推送与历史重写处置

1. `tools/upstream_triage.py` 在统计提交前先检测 `last_checked_sha` 与 `last_adopted_sha` 是否仍为 `candidate_sha` 的祖先。
2. 若检测到历史重写（`history_rewritten = true`），自动暂停简单线性提交计数（`incremental_stats_paused = true`），保留旧引用，改用 `git diff --name-status -M` 与 `git patch-id --stable` 重建树差异和补丁等价集合。
3. 存在非等价重写路径时归类为 `indeterminate` 并阻断自动升级，必须人工核对后在隔离同步分支按 ADR-0002 全量合并并保留上游祖先关系。

### 2.3 适配层修改边界与红线

1. 上游函数改名、参数签名变更或数据结构嵌套变化时，仅修改 `src/hiro_local/bridge/`（如 `HostDeviceMethodMap`、`HostFrameAdapter`）或宿主接线，保持 `hiro_local_core` 与 `GakuAutoTools` 生产代码零改动。
2. 任何上游同步均不得削弱仓库红线（不用ジュエル、不点破棄/リタイア、不跨设备强开、通信弹窗不点タイトルへ、结果不明立即冻结并仅人工核对恢复）。

### 2.4 组件发布与回滚

1. `compat/matrix.toml` 当前全部组合均标记为 `baseline_kind = "test_baseline"` 且 `approved_live_combination = false`。
2. 不兼容候选在组合预检或摘要校验阶段即被拒绝，已提交组合与游戏目录保持不变。
3. 候选安装后若就绪验收失败，`DmmComponentManager.verify_and_commit` 自动回滚至上一完整备份并恢复任务准入。

## 3. 常用命令速查

| 用途 | 命令 |
|---|---|
| 上游只读分诊与影响分析 | `python tools/upstream_triage.py --state compat/upstream_state.toml --patches compat/patches.toml` |
| 保存分诊离线重放快照 | `python tools/upstream_triage.py --state compat/upstream_state.toml --save-replay %TEMP%/triage-replay.json` |
| 全量 M0–M4 兼容验证 | `python tools/compat_verify.py --gaku-repo D:/code/GakuAutoTools --base-ref main --out-md %TEMP%/compat.md --out-json %TEMP%/compat.json --save-replay %TEMP%/compat-replay.json` |
| 离线确定性重放复验 | `python tools/compat_verify.py --offline-replay %TEMP%/compat-replay.json` |
| 独立核心脱离 Hiro 单测 | `python -m pip wheel --no-deps --no-build-isolation packages/hiro_local_core -w <dist>` 后在干净 venv 安装运行 `python -B -m unittest discover -s packages/hiro_local_core/tests -v` |
| TLA+ 形式化模型检验 | `python tools/formal/run_tlc.py --check-freshness && python tools/formal/run_tlc.py --suite` |
| Go 桌面端契约测试 | `go -C app test ./...` |
| pstack 统一离线门禁 | `python tools/pstack_gate.py --base-ref main` |

## 4. 当前 2×2 双版本兼容矩阵（测试基线）

下表仅记录离线测试基线结果，不代表已批准的实机默认组合。

| 组合 ID | Hiro 基线 | GakuAutoTools 基线 | 基线类型 | 预期行为 | 实测行为 | 拒绝格写请求 |
|---|---|---|---|---|---|---:|
| `current_h_x_current_g` | `bd94080a` (`0.2.0`) | `feat/dmm-candidate` (`d97cc20`) | `test_baseline` | 视觉可用，R2 直读拒绝 | `vision_only_r2_rejected` | 0 |
| `current_h_x_candidate_g` | `bd94080a` (`0.2.0`) | `codex/adr0003-v1-headers` (`ecfd519`) | `test_baseline` | 缺失改名能力阻断 | `blocked` | 0 |
| `candidate_h_x_current_g` | `codex/adr0003-v1-closeout` (`72122e78` / merge `01311b4a`) | `feat/dmm-candidate` (`d97cc20`) | `test_baseline` | 视觉可用，R2 直读拒绝 | `vision_only_r2_rejected` | 0 |
| `candidate_h_x_candidate_g` | `codex/adr0003-v1-closeout` (`72122e78` / merge `01311b4a`) | `codex/adr0003-v1-headers` (`ecfd519` / CI `b71c06e`) | `test_baseline` | 全能力兼容，R2 直读可用 | `compatible_full` | 0 |
| `current_h_x_legacy_g_v0_1_0` | `bd94080a` (`0.2.0`) | `main` (`25ffe01`) | `test_baseline` | 负对照阻断 | `blocked` | 0 |
| `current_h_x_incompatible_proto_v2` | `bd94080a` (`0.2.0`) | `synthetic-proto-v2` | `test_baseline` | 负对照阻断 | `blocked` | 0 |
