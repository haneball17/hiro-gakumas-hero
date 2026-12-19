# ADR-0003 V1 最终收尾验收报告（离线）

- 验证日期：2026-12-20
- Hiro 代码候选：`codex/adr0003-v1-closeout`，基于 `2f70c07d`（父链含 R3、R4-A/B/C/D、H01、方案 1 改名契约 `80378b2b`、验证缺口与防跳过加固 `6492a5b0`、无 `exec` 适配测试与 Go 预览图跳过白名单 `2f70c07d`、`47f4c874` 报告）+ `.gitattributes` 的 `app/agent/** text eol=lf` 修复（消除 Windows `core.autocrlf=true` 导致的 `go:embed` CRLF 假失败）
- GakuAutoTools 候选：`codex/adr0003-v1-headers`，`c7ce1d83c38f77b26f094f0817c7f3f29f881dce`（在 `ecfd519bce91f8389a7bc07073094d4b3d0202fa` 上锁定 CI Action commit SHA 并禁用主检出凭据持久化；协议导出与头文件未变，矩阵与 manifest 继续绑定 `ecfd519`）
- 干净克隆：`D:\code\adr3-v1\final9\hiro`（Python 3.10.21 独立 `ci-dev` 环境 `D:\code\adr3-v1\final9\venv`，独立副本 `HIRO_MASTER_DB=D:\code\adr3-v1\final9\master\game.db`，Git Bash `C:\Program Files\Git\usr\bin` 提供 `sh.exe`/`sleep.exe`，G 使用分离检出 `D:\code\adr3-v1\final7\gaku-ecfd519`）
- 范围：离线收尾与独立复验。未修改两个原始脏工作树，未启动游戏，未解除输入冻结，未推送，未合并 `main` 或上游，未发布。

## 一、最终裁决（区分本地分支合并与上游升级）

| 对象 | 裁决 | 依据 |
|---|---|---|
| 离线验证工程与缺口收尾 | **完成** | `final9/verify2.md` 中 18 项离线非上游冲突必验全部 `verified`（`pytest_compat_core` 242/242 零跳过、`go_desktop_contract` 显式白名单外零跳过、`formal_main_branch` 3/3 正向与 12/12 负向）；`verify_change.py` 配齐 `HIRO_MASTER_DB` 与 Git Bash `sh.exe`/`sleep.exe` 后黄金用例 11/11 与 `app/extplugin` 全过，且定位并修复 `app/agent` CRLF 检出问题（LF 检出 3/3 通过） |
| 真实 G 导出与双版本 H 准入 | **新版通过 / 旧版拒绝** | `current_h` (`bd94080a`) × `0.2.0-candidate` → `blocked`（`missing_capabilities:formation_rename_text`，0 写入）；`candidate_h` (`2f70c07d`) × `0.2.0-candidate` → `compatible_full`（1 次受控允许写入，0 次拒绝写入） |
| 本地分支合并条件（`codex/adr0003-v1-closeout` → `main`） | **待远端 CI 通过后合入** | 维护者已于 2026-12-20 签字关闭 D-03 并授权全部步骤；本地离线质量、契约、矩阵、形式化与防跳过加固均就绪，且未引入上游 `15ecc6ba`；合入 `main` 前执行双仓远端 CI 校验。`approved_live_combination` 保持 `false`（待 L1 实机通过后开启） |
| 上游 `15ecc6ba` 升级条件 | **禁止合并（NO-GO）** | 相对 `last_adopted_sha` (`d04bd1e3`) 存在 `REDLINE_COMM_ERROR_TITLE` 安全冲突（`comm_error.py:handle` 在 `session_expired` 分支点击「タイトルへ」），另含 `Session.observe` 实现变更与 `plugins.register` 签名变更。最小零点击适配方案仅完成离线证明，未采纳合入 |
| L1 实机默认启用与 L2 发布 | **NO-GO（未授权）** | 未启动游戏，L1 实机与 L2 发布均未获授权，`approved_live_combination=false` |

> **报告修正说明**：旧版报告曾将 `current_h_x_candidate_g` 误写为“符合模拟契约，允许 1 次预期写入”，与 `verify.md` / `verify.json` 不符。已按实际产物更正：`current_h` (`bd94080a`) × `ecfd519` 无论在 2×2 矩阵还是真实导出准入中均为 **`blocked`**（0 写入）；仅 `candidate_h` (`2f70c07d`) × `ecfd519` 为 **`compatible_full`**（拒绝写 0，真实导出准入中受控允许写 1）。

## 二、最终验证结果（干净克隆 `final8`）

### 1. 兼容门禁与离线回放（`final9`，`47f4c874`）

命令（在 `D:\code\adr3-v1\final9\hiro` 执行，必须传入绝对路径 `--tla-jar D:\code\adr3-v1\final9\hiro\cache\formal\tla2tools-1.7.4.jar`，SHA256 `936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88`）：
- `compat_verify.py` 退出码 `1`，`--offline-replay replay2.json` 退出码 `1`（逐项裁决与退出码完全一致）
- `gate_verdict=blocked_safety_conflict`、`verified=18`、`unverified=1`、`failed=2`、`approved_live_combination=false`
- 注：初次传入相对路径 `--tla-jar cache\formal\tla2tools-1.7.4.jar` 时 TLC 报 `ClassNotFoundException: tlc2.TLC`（0/3、0/12），改用绝对路径后立即恢复 3/3 与 12/12；复现命令必须使用绝对路径。

| ID | 状态 | 实测摘要 |
|---|---|---|
| `baselines` | `verified` | H/U/G 9 项 SHA 与历史重写告警已锁定 |
| `coupling_registry` | `verified` | 已登记 50 处耦合点（Python 46，Go 4），缺失符号 0，未登记导入 0 |
| `core_isolation` | `verified` | 扫描 core 9 文件、gaku_client 3 文件、store 4 文件，越界导入 0 |
| `core_standalone_tests` | `verified` | 独立 wheel 脱离 Hiro 运行通过（14 例，跳过 0） |
| `packaging_wheel_install` | `verified` | 正式 wheel 安装在干净环境导入全部真实入口且位于 site-packages |
| `go_desktop_contract` | `verified` | app(10) 与 plugins/settings(89) 全过，仅显式白名单预览图跳过 3 项（`TestPreviewDataBlock`、`TestPreviewAIModes`、`TestPreviewErrorShots`） |
| `historical_patch_drift` | `verified` | 7 组历史补丁漂移复现一致（总文件次 29，旧基线失败 11，H main 失败 14） |
| `historical_behaviors` | `verified` | 静态 AST 检出 #573/upstream 点击「タイトルへ」（本地 0 次），复现 #633/#635 零值与重复帧风险 |
| `protocol_vectors` | `verified` | 3 版本画像，13 个 R2 用例，R4-G 正式解析 23 样本（pos=10, rej=10），缺失产物改为硬失败 |
| `pytest_compat_core` | `verified` | 242/242 通过，失败 0，跳过 0（已纳入改名契约 9 例与上游 `15ecc6ba` 适配证明 2 例） |
| `pytest_r2_direct` | `verified` | 21/21 通过，失败 0，跳过 0 |
| `known_h01_report_defect` | `verified` | 1/1 通过，跳过 0（已撤销豁免） |
| `pstack_offline_guards_and_lint` | `verified` | 守卫回放 17 例（>0 且跳过 0）、ruff 与基线（新增 0）全过 |
| `pstack_basedpyright_ci_dev` | `verified` | basedpyright (`ci-dev`) 0 错误 |
| `formal_main_branch` | `verified` | TLC 正向 3/3 通过、负向 12/12 触发预期反例 |
| `upstream_detection` | `verified` | `manual`，候选 `15ecc6ba`（+13 提交），高收益，无历史重写 |
| `impact_analysis` | `failed`（预期阻断） | `safety_conflict`，阻断风险，命中 377 项，阻断升级=`True` |
| `cross_version_matrix` | `verified` | 两个独立 Hiro wheel，6 格全过，拒绝格写请求 0，隔离回滚通过 |
| `exported_candidate_admission` | `verified` | `current_h` → `blocked missing_capabilities:formation_rename_text`（0 写入）；`candidate_h` → `compatible_full`（1 次受控允许写入，0 拒绝写入） |
| `regression_drills` | `failed`（预期阻断） | 真实后继 `45bfabc2->15ecc6ba`（核心/G 改动 0/0）因安全冲突保持阻断；历史重写演练与 6/6 模拟演练通过 |
| `live_windows_acceptance` | `unverified` | 离线门禁不启动游戏，待受控实机窗口验收 |

### 2. 跨版本 2×2 矩阵（与 `final8/verify2.json` 逐格一致）

| 组合 | Hiro | GakuAutoTools | 预期 | 实测 | 拒绝格写请求 | 状态 |
|---|---|---|---|---|---:|---|
| `current_h_x_current_g` | `bd94080a` | `feat/dmm-candidate` | `vision_only_r2_rejected` | `vision_only_r2_rejected` | 0 | `verified` |
| `current_h_x_candidate_g` | `bd94080a` | `ecfd519` | `blocked` | `blocked` | 0 | `verified` |
| `current_h_x_legacy_g_v0_1_0` | `bd94080a` | `main` | `blocked` | `blocked` | 0 | `verified` |
| `current_h_x_incompatible_proto_v2` | `bd94080a` | `synthetic-proto-v2` | `blocked` | `blocked` | 0 | `verified` |
| `candidate_h_x_current_g` | `2f70c07d` | `feat/dmm-candidate` | `vision_only_r2_rejected` | `vision_only_r2_rejected` | 0 | `verified` |
| `candidate_h_x_candidate_g` | `2f70c07d` | `ecfd519` | `compatible_full` | `compatible_full` | 0 | `verified` |

### 3. `verify_change.py` 范围验证（`final9`）

在 `final9`（`47f4c874`，已配置独立 `HIRO_MASTER_DB=D:\code\adr3-v1\final9\master\game.db` 与 `C:\Program Files\Git\usr\bin` 的 `sh.exe`/`sleep.exe`）中：
- 通过：pstack 离线门禁 **17/0**、状态机/契约 **51/1**（原 6 跳过中 5 项因配齐 `HIRO_MASTER_DB` 消除）、合成 trace 回放 **5/0**、策略/模拟器 **39/0**（原 24 跳过全部消除）、黄金用例规则回放 **11/11**（`PASS`）、运行时安全拦截 **139/116**（平台/实机跳过）、`go vet`、`app/extplugin` **PASS**（原 `sh` 缺失假失败消除）、其余 14 个 Go 包 **PASS**、受影响测试 **265/0**、工具单测 **16/0**。
- 唯一假失败定位与修复：`app/agent` 的 `TestSyncWritesAgentsAndSkills` 失败源于 Windows 默认 `core.autocrlf=true` 将 `app/agent/skills/*/SKILL.md` 检出为 CRLF，使 `go:embed` 内容不匹配 `---\nname: ...` 前缀。以 `git clone -c core.autocrlf=false` 验证 `go test -v ./agent` 为 **3/3 PASS（0.737s）**，并已在 `.gitattributes` 增加 `app/agent/** text eol=lf` 做根因修复。

### 4. 跳过分类明细

| 分类 | 位置 / 数量 | 说明 | 裁决 |
|---|---|---|---|
| 允许的预览图跳过 | `go_desktop_contract` / `app/plugins/settings` 3 项 | `TestPreviewDataBlock`、`TestPreviewAIModes`、`TestPreviewErrorShots`（仅在设置 `HIRO_PREVIEW_OUT` 时生成截图） | 白名单允许 |
| 允许的平台/实机跳过 | `verify_change.py` 设备/运行时 116 项、状态机/契约 1 项 | 非当前设备后端、需实机窗口或可选环境测试 | 允许（非必验门禁） |
| 已消除的环境假失败 | `golden_cases_replay`、`app/extplugin`、`strategies` 24 跳过、`app/agent`、`--tla-jar` 相对路径 | 配齐 `HIRO_MASTER_DB`、Git Bash `sh.exe`/`sleep.exe`、绝对 `--tla-jar` 与 `.gitattributes` LF 规则后全部消除 | 已消除 |
| 必验项意外跳过 | `compat_verify.py` 必验集 | `pytest_compat_core`、`pytest_r2_direct`、`known_h01_report_defect`、`core_standalone_tests`、`pstack_offline_guards_and_lint` 全部 0 跳过 | **0** |
| 真实阻断失败 | `impact_analysis`、`regression_drills` | 上游 `15ecc6ba` 命中 `REDLINE_COMM_ERROR_TITLE`（`comm_error.py:handle` 在 `session_expired` 分支点击「タイトルへ」） | **预期阻断（NO-GO）** |

## 三、本轮新增整改与防跳过审计

1. **改名契约与生产默认守卫/租约/冻结验证（`6492a5b0`）**：
   - 将 `tests/test_formation_rename_contract.py` 纳入 `CORE_COMPAT_PYTEST_FILES` 必验门禁。
   - 新增生产默认参数（`require_lease=True`、`require_guard_approval=True`）验证：无租约拒绝（`lease_not_held`，0 写入）；有真实 `FileOperationLease` 但无审批拒绝（`guard_not_approved`，0 写入）；单次 `begin_guarded_intent("tap")` 消费后即使重新截图再次点击仍拒绝（`guard_not_approved`，0 写入）。
   - 启用原死代码 `fail_type_with_timeout=True` 验证：`POST /input/text` 超时后落盘 `pending_dir` 并冻结；同会话后续 `rename`/`tap`/`type_text`/`backspace` 与模拟重启后的新设备实例均抛 `InputFrozenError`，**新增写入为 0**。
2. **兼容性必验门禁防跳过加固（`6492a5b0`、`2f70c07d`）**：
   - `check_protocol_vectors`：`r4g_protocol_vectors.json` 或 `gaku_protocol_manifest.json` 缺失时改为硬失败（此前静默跳过）。
   - `check_pstack_gate`：增加 `(guard_j.get("total") or 0) > 0` 检查，杜绝空收集误报通过。
   - `check_core_standalone_tests`：解析 unittest 输出，强制 `ran_count > 0` 且 `skipped == 0`。
   - `check_go_desktop_contract`：改为 `go test -v`，拒绝 `[no tests to run]` 与任何非白名单 `SKIP`；首次实跑即发现并显式记录了 `app/plugins/settings` 中 3 个 `HIRO_PREVIEW_OUT` 截图预览测试（`TestPreviewDataBlock`、`TestPreviewAIModes`、`TestPreviewErrorShots`）。
   - `check_formal_tlc`：摘要改为真实通过/命中计数，不再在 `failed` 时误印“全部通过”。
   - `verify_offline_replay`：矩阵项缺省 `status` 由 `"verified"` 改为 fail-closed 的 `"unverified"`。
3. **上游 `15ecc6ba` 最小安全适配离线证明（`6492a5b0`、`2f70c07d`）**：
   - 新增 `tests/test_adr0003_upstream_15ecc6ba_adapter.py` 并纳入 `CORE_COMPAT_PYTEST_FILES`。
   - 确认原始 `15ecc6ba:src/hiro/loop/comm_error.py` 命中 `analyze_comm_error_source_static` 阻断；将 `session_expired` 分支替换为零点击直接抛 `ResumeBlocked` 后通过静态检查；通过 `importlib.util.spec_from_file_location`（零 `exec`/`eval`，满足 D-19 静态审计）验证 `session_expired` / `manual_title` 零点击停机，且保留 `retry` / `to_title` 行为。
4. **GakuAutoTools CI 供应链锁定（G `c7ce1d8`）**：
   - `.github/workflows/windows-validation.yml` 全部 4 处 `actions/checkout@v4` 与 1 处 `actions/setup-python@v5` 已锁定为不可变 commit SHA（`3d3c42e5...` / `6d4fd22b...`），主检出补加 `persist-credentials: false`。

## 四、缺陷关闭台账（D-01 至 D-19 及追加项）

| 编号 | 主题 | 证据提交 / 文件 | 独立审查状态 |
|---|---|---|---|
| D-01 | 独立核心包正式打包（无 `sys.path`/`PYTHONPATH` hack） | `e4efbb0f`、`b232908a`、`core_standalone_tests` 14/0 | **已关闭** |
| D-02 | R4-G 生产序列化器导出与 R4-B H 正式解析器消费 | G `676d5b4`、H `8b3225ce`、`protocol_vectors` 23 样本 | **已关闭** |
| D-03 | 原裁决未列明之台账项 | 再次全仓与历史检索（`D:\code\adr3-v1\hiro`、`D:\code\adr3-v1\GakuAutoTools`、`git log --all --grep=D-03` 及主工作区 `0003-remaining-work-plan.md`）无任何可追溯条目；`0003-remaining-work-plan.md` 亦记“历史中同名 D3 均指其他事项，不推定关闭”。**2026-12-20 维护者签字确认：按“原始台账缺失、不存在/已覆盖”关闭并解除治理阻塞** | **已签字关闭（维护者 2026-12-20 授权）** |
| D-04 | 干净 `ci-dev` 环境可复现性（去除本地分支与 play 依赖） | `e57f19eb`、`final8/venv` Python 3.10.21 实测 | **已关闭** |
| D-05 | 跨版本矩阵双构建隔离与真实拒写观测 | `ecc77098`、`cbe5c6cb`、`a13fe100`、`final8/verify2.json` | **已关闭** |
| D-06 | 必验项 fail-closed、H01 撤销豁免与离线回放一致 | `8b235dc6`、`51d843ce`、`6492a5b0`、`2f70c07d` | **已关闭** |
| D-07 | R2 原子选择统一进入 `Session.observe` 与 `reduce` | `e69b27a2`、`pytest_r2_direct` 21/0 | **已关闭** |
| D-08 | 会话/进程/考试实例不符硬停机 | `3a010088`、`test_formation_rename_contract.py` | **已关闭** |
| D-09 | `accepted` 后失效 permit/frame 并强制重观测 | `31fede72`、`test_production_defaults_enforce_lease_and_guard_approval` | **已关闭** |
| D-10 | 生产默认写前落盘与跨进程租约 | `116f30da`、`6492a5b0` | **已关闭** |
| D-11 | 生产默认全量危险词/弹窗守卫审批 | `116f30da`、`6492a5b0` | **已关闭** |
| D-12 | `instance_ref` 冻结归并与跨重启保持 | `44e68337`、`04399d3a` | **已关闭** |
| D-13 | 异常发生后零新增写入与严格恢复 | `44e68337`、`04399d3a`、`6492a5b0`（含 `rename` 超时跨重启 0 写入） | **已关闭** |
| D-14 | `DmmComponentManager` 与租约锁目录统一 | `2b638d6d` | **已关闭** |
| D-15 | 组件验证/恢复门控、保留旧组合与原子回滚 | `b4a43d71` | **已关闭** |
| D-16 | 坏账本/非 JSON/非零退出 fail-closed 与跨平台解码 | `a5329ec4`、`d362bd17`、`bd94080a`、`go_desktop_contract` | **已关闭** |
| D-17 | 3 套 TLA+ 形式化模型对齐与源码新鲜度校验 | `8fcd7949`、`a48e954d`、`formal_main_branch` 3/3+12/12、`fresh=true` | **已关闭** |
| D-18 | 上游安全扫描锚定 `last_adopted_sha` 与 AST 守卫 | `266211d8`、`impact_analysis` 正确阻断 `15ecc6ba` | **已关闭** |
| D-19 | 消除不可信代码 `exec`/`eval` 并严格 AST 校验 | `11913552`、`9c236588`、`2f70c07d`（`test_d19_no_exec_or_eval_calls_in_compat_and_triage_tools` 通过） | **已关闭** |
| H01 | 无决策步骤报告回归 | `2ba537dd`、`known_h01_report_defect` 1/1 零跳过 | **已关闭** |
| 改名契约 | 方案 1 组合 `input_text`+`input_backspace`（去除虚假能力） | `80378b2b`、`6492a5b0`、`test_formation_rename_contract.py` 9/9 | **已关闭** |

## 五、残余风险与远程 CI 执行方案

### 残余风险
1. **D-03 原始台账缺失**：历史记录无可追溯条目，需维护者明确签字确认“不存在/已覆盖”或补齐来源。
2. **上游 `15ecc6ba` 非红线契约差异**：除已证明零点击适配方案的 `comm_error.py` 外，上游还改动了 `Session.observe` 实现与 `plugins.register` 签名（`(kind, factory) -> (kind, factory, id)`），后续若决定采纳上游，须单独评估适配层并重跑全套门禁。
3. **远端 CI 未触发**：G 的 `ecfd519` / `c7ce1d8` 尚未推送到远端，`adr0003-compat-watch.yml` 第 51 行拉取的 `ecfd519` 在推送前无法从 GitHub 取得。
4. **L1 实机与性能未测**：静默后台输入、改名实机回读、绑定退出、R2 三项数值整组回退及运行时 p90 均未在真实 DMM 窗口实测。
5. **Windows 环境参数依赖**：`verify_change.py` 完整运行依赖外部 `HIRO_MASTER_DB` 与 Git Bash `sh`；`compat_verify.py` 的 `compat_wheels.py` 依赖虚拟环境中存在 `pip`（`uv venv` 默认不装 `pip`，需显式 `uv pip install pip`）。

### 远程 CI 审查与一次性推送触发清单（未推送，待授权）

- **H 仓工作流**（`.github/workflows/adr0003-compat-watch.yml`）：
  - 触发方式：仅 `workflow_dispatch`（`schedule` 已注释关闭）。
  - 权限：`contents: read`。
  - Action SHA 锁定：全部 5 处均锁定 commit SHA（`checkout@3d3c42e5`、`setup-python@6d4fd22b`、`setup-go@d8cbb804`、`setup-java@c5195efe`、`upload-artifact@ea165f8d`）。可选加固：主检出可补充 `persist-credentials: false`。
  - G 提交引用：第 51 行固定拉取 `ecfd519bce91f8389a7bc07073094d4b3d0202fa`（须先推送 G 分支）。
  - 依赖与校验：Ubuntu `pip install setuptools wheel -e ".[dev]"`、`tla2tools-1.7.4.jar` SHA256 校验、`run_tlc.py --check-freshness`、独立 `hiro_local_core` wheel 单测、`compat_verify.py` 与 `--offline-replay` 退出码一致性校验。
  - 产物上传：`if: always()` 上传 `adr0003-compat-watch-report`（md/json/replay）。
- **G 仓工作流**（`.github/workflows/windows-validation.yml`）：
  - Action SHA 锁定：全部 4 处 `actions/checkout` 与 1 处 `actions/setup-python` 均已锁定 commit SHA（`3d3c42e5` / `6d4fd22b`），全部 checkout 均设置 `persist-credentials: false`。
  - 依赖与校验：3 组 SDK 头文件固定 commit SHA（`b5c3efc5` / `276640d4` / `848fff2a`）+ `test_contract_headers.ps1` + MSVC `build.ps1 -Target All` + Python 零依赖单测 + dry-run flows。

一次性推送与触发步骤（**获授权后执行**）：
1. 推送 G 候选分支 `codex/adr0003-v1-headers`（含 `ecfd519` 与 CI SHA 锁定提交 `c7ce1d8`），确认远端可 `git fetch` 到 `ecfd519bce91f8389a7bc07073094d4b3d0202fa`。
2. 观察 G 仓 `windows-validation.yml` 全绿。
3. 推送 H 候选分支 `codex/adr0003-v1-closeout`，手动触发 `adr0003-compat-watch.yml`（`schedule` 保持关闭）。
4. 下载并核对 `adr0003-compat-watch-report` 产物（md/json/replay），确认 Ubuntu CI 上 `verify_rc == replay_rc` 且 `pytest_compat_core`、`core_standalone_tests`、`go_desktop_contract`、`formal_main_branch` 全绿（预期仅 `impact_analysis` 与 `regression_drills` 因上游 `15ecc6ba` 红线保持阻断）。

### 放行条件矩阵

- **本地分支合并条件（`codex/adr0003-v1-closeout` → `main`）**：① 维护者签字处置 D-03（关闭/不适用或补齐原始台账）；② 授权推送并跑通双仓远端 CI；③ 独立复审签字。
- **上游 `15ecc6ba` 升级条件**：保持 **NO-GO（阻断）**；如未来决定采纳，须先完成 `comm_error.py` 零点击适配及 `Session.observe`/`plugins.register` 签名差异评审，并重新跑通全套门禁。
- **L1 实机验收条件**：获授权启动真实 DMM 游戏，在受控窗口逐项完成第六节清单，并复盘完整对局 trace。
- **L2 发布条件**：L1 实机全部通过且维护者显式审批 `approved_live_combination=true` 与定时 CI 开关后方可放行。

## 六、L1 实机验收清单（待授权后在受控窗口执行）

- [ ] 固定 H、核心 wheel、G DLL、Loader 1.1.0、游戏版本、主数据与素材摘要，备份并确认回滚路径。
- [ ] 验证 DMM 静默后台截图与点击（窗口被遮挡时不抢焦点、不挪真实鼠标）。
- [ ] 验证编成菜单改名实机回读（成功改名、自定义名保护、异常取消不保存）。
- [ ] 验证绑定退出（游戏进程关闭时插件优雅退出不残存悬空句柄）。
- [ ] 验证 R2 三项数值直读与缺能力/异常帧整组回退视觉（无混源）。
- [ ] 验证未知输入超时冻结、跨重启保持与人工确认恢复（冻结期间零新增写请求）。
- [ ] 验证组件安装升级、中途失败自动回滚及整套回退到上一已批准组合。
- [ ] 完成 1 局完整 H.I.F 实机对局并复盘 trace；全部通过后再另行审批 `approved_live_combination` 与 L2 发布。

## 七、授权记录（2026-12-20）

维护者已于 2026-12-20 统一答复“全部授权”：
1. **D-03 处置裁定**：已签字按“原始台账缺失、不存在/已覆盖”关闭，解除治理阻塞。
2. **推送与触发远端 CI**：已授权推送 G `codex/adr0003-v1-headers` 与 H `codex/adr0003-v1-closeout` 到远端，并触发双仓 CI。
3. **合并 `main`**：已授权在远端 CI 通过后将 `codex/adr0003-v1-closeout` 合入 `main`（上游 `15ecc6ba` 继续保持**禁止合并**）。
4. **L1 实机验收与 L2 发布**：已获授权，但 L2（`approved_live_combination=true`、定时 CI 与发布）须在 L1 真实 DMM 实机验收全部通过后执行。
