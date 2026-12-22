# ADR-0003 最终交付验收报告

- 更新日期：2026-12-22
- 个人 Fork 仓库：`haneball17/hiro-gakumas-hero`（H）、`haneball17/GakuAutoTools`（G）
- PR #21 已合并：`72122e78d0f91edb7c7d4d158ab1113388ff3b79` → `main`（合并 SHA：`01311b4abdf79e8209ddfeb2dc83e3f39f7fa9d2`，合并时间 `2026-12-22T13:51:51Z`）
- GakuAutoTools 候选分支：`codex/adr0003-v1-headers`，HEAD `b71c06ea5ce9d8ba8320e3147ec1cdc4b5fb3b7d`（矩阵与导出绑定 `ecfd519bce91f8389a7bc07073094d4b3d0202fa`，DLL SHA256 `ddbec63e0d859b6265c08b0835f1f3162df49d1c06165b64a092cc3165372774`；CI `windows-validation.yml` 运行 `50517798747` 通过）
- GakuAutoTools 分支状态：`haneball17/GakuAutoTools` 的 `main`（`cef837f`）已领先合并基点 `25ffe01` 共 16 个提交，与 `codex/adr0003-v1-headers` 存在 8 个文件分叉冲突；本轮保持 ADR-0003 钉定候选分支不动，后续单独安排整合。
- 干净复验环境：`D:\code\adr3-v1\final10\hiro`（`72122e78`，Python 3.10.21 / 3.12.14 独立 `ci-dev` venv，`uv 0.12.19`，`pip 26.3.1`，`setuptools 84.2.1`，`wheel 0.48.0`，`go1.27.4 windows/amd64`，Temurin JDK `21.0.12.1`，Git Bash `5.3.15` / GNU `sleep 8.32`，`tla2tools-1.7.4.jar` SHA256 `936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88`，`HIRO_MASTER_DB=D:\code\adr3-v1\final10\master\game.db`）。
- 原始脏工作树保护：`D:\code\hiro-gakumas-hero` 与 `D:\code\GakuAutoTools` 未修改。

## 一、四维最终裁决

| 维度 | 裁决 | 依据 |
|---|---|---|
| A. 本地项目自身质量 | **PASS+NOTES** | PR #21（`72122e78`）16 项活跃 CI 全绿并已合入 `main`（`01311b4a`）；独立安全审查总评 `PASS+NOTES`，无严重缺陷、无自证测试、无安全绕过；跟进修复 10 项历史 Windows 路径/锁/编码/句柄问题 |
| B. 双仓兼容性 | **PASS** | `final10` 双版本矩阵 6/6 全过、拒绝写请求 0；`current_h` (`bd94080a`) × `ecfd519` → `blocked`（`missing_capabilities:formation_rename_text`，0 写入）；`candidate_h` (`72122e78`) × `ecfd519` → `compatible_full`（1 次受控允许写入，0 拒绝写入）；G 导出 23 样本（pos=10, rej=10） |
| C. 上游 `15ecc6ba` 升级许可 | **NO-GO（阻断）** | 相对 `last_adopted_sha` (`d04bd1e3`) 命中 `REDLINE_COMM_ERROR_TITLE`（`comm_error.py:handle` 在 `session_expired` 分支点击「タイトルへ」），另含 `Session.observe` 实现变更与 `plugins.register` 签名变更；未引入上游 `15ecc6ba` |
| D. L1 实机与 L2 正式发布 | **BLOCKED（人工前置条件）** | ① 运行中的 `gakumas.exe`（PID 50136）加载的是 `gakumas-local` 汉化代理 `version.dll`（SHA256 `431cf0df...`），端口 17170 未监听，GakuLoader 备份在 `D:\code\progress-20261222-201529\GakuLoader-version.dll`（SHA256 `6c7e3e0c...`）；② `haneball17/hiro-gakumas-hero` 缺少仓库签名 secrets（`MYGO_UPDATER_PRIVATE_KEY`、`MACOS_CODESIGN_P12_BASE64`、`MACOS_CODESIGN_P12_PASSWORD`），且 `app/mygo.json` 的 `updates.github` 仍指向 `matto49/hiro-gakumas-hero`。`approved_live_combination` 保持 `false` |

## 二、GitHub 权限与安全检查修复

- **根因**：`haneball17/hiro-gakumas-hero` 作为公开 Fork，`vulnerability-alerts` 与 `dependency-graph/sbom` 均返回 HTTP 404，导致 `security/dependency-review` 报 HTTP 403（`Forbidden - get-a-diff-of-the-dependencies-between-commits`）。
- **修复**：调用 `PUT /repos/haneball17/hiro-gakumas-hero/vulnerability-alerts` 返回 204（激活 Dependency Graph，`dependency-graph/sbom` 返回 200），未删除或弱化任何检查。
- **验证**：重跑 `security` 工作流 `51057402104`，`dependency-review` 9 秒通过；PR #21 全部 16 项活跃检查通过（仅 `push` 事件按设计跳过 `dependency-review`）。
- **`master-update` 历史失败**：`51036377120` 在旧 `main`（`09c88134`）上因 `account_scan.py` `'Raw' object has no attribute 'close'` 及旧打包测试失败，均已在 `72122e78` 修复并合入 `main`。
- **跟进加固**：为只读工作流（`adr0003-compat-watch.yml`、`pstack-gate.yml`、`test.yml`、`lint.yml`、`security.yml`、`codeql.yml`）的 `actions/checkout` 补充 `persist-credentials: false`；`adr0003-compat-watch.yml` 启用每日只读 `schedule: "0 2 * * *"`（`permissions: contents: read`，自动传入 `check_mode=scheduled`，绝不自动合并、部署或启动游戏）。

## 三、Windows 与跨平台复验结果（`final10`，`72122e78` × `ecfd519`）

### 1. 兼容门禁与离线回放
- `tools/formal/run_tlc.py --check-freshness`：`fresh: true`（`10` 个受监控文件，退出码 `0`）。
- `tools/compat_verify.py` 退出码 `1`，`--offline-replay replay.json` 退出码 `1`（一致）。
- `gate_verdict=blocked_safety_conflict`、`verified=18`、`unverified=1`、`failed=2`、`approved_live_combination=false`。
- 关键单项结果：
  - `coupling_registry`：51 处耦合点（Python 47，Go 4），缺失符号 0，未登记导入 0。
  - `core_isolation`：越界导入 0（core 9，gaku_client 3，store 4）。
  - `core_standalone_tests`：14/14 通过，0 跳过。
  - `packaging_wheel_install`：通过（`site-packages` 干净导入）。
  - `go_desktop_contract`：app(10) 与 plugins/settings(89) 全过，仅 3 项白名单 `HIRO_PREVIEW_OUT` 预览图跳过。
  - `protocol_vectors`：23 个 R4-G 正式解析样本（pos=10, rej=10）。
  - `pytest_compat_core`：242/242 通过，0 失败，0 跳过。
  - `pytest_r2_direct`：21/21 通过，0 失败，0 跳过。
  - `known_h01_report_defect`：1/1 通过，0 跳过。
  - `pstack_offline_guards_and_lint`：17/17 通过，0 跳过；ruff 与基线新增 0。
  - `pstack_basedpyright_ci_dev`：0 错误。
  - `formal_main_branch`：TLC 正向 3/3 通过，负向 12/12 触发预期反例。
  - `cross_version_matrix`：6/6 格通过，拒绝格写请求 0，隔离回滚通过。
  - `exported_candidate_admission`：`current_h` 阻断（0 写入），`candidate_h` `compatible_full`（受控允许 1 写入，拒绝 0）。
  - `impact_analysis` / `regression_drills`：均因真实上游 `15ecc6ba` 的 `REDLINE_COMM_ERROR_TITLE`、`Session.observe`、`plugins.register` 保持预期阻断；历史重写演练与 6/6 模拟演练通过。
  - `live_windows_acceptance`：`unverified`（见第四节）。

### 2. `verify_change.py` 与 Go 全量测试
- `verify_change.py`（`09c88134..72122e78`）：退出码 `0`（PASS），pstack 17/0、状态机/契约 51/1、合成回放 5/0（12 步 / 11 决策 / 74,085 字节）、策略/模拟器 39/0、黄金用例 11/11、设备/运行时 204/128、受影响测试 149/12、工具单测 9/0。
- `app/`：`go vet ./...` 退出码 `0`，`go test -v -count=1 ./...` 退出码 `0`（0 失败，34 项跳过已全部归类：11 项 `HIRO_PREVIEW_OUT`、6 项 `HIRO_LIVE`、14 项 POSIX sh/Darwin、2 项 Windows `chmod`、1 项 `HIRO_TEST_STATION_PYTHON_DIR`）。

### 3. 全量 `pytest` 与跳过审计（`final10`）
- Python 3.10.21：2968 passed、9 failed、2799 skipped（405.27s）。
- Python 3.12.14：2967 passed、10 failed、2799 skipped（366.55s）。
- 10 项失败均为 ADR-0003 范围外的历史 Windows 兼容性问题（路径分隔符、`service.lock` 字节锁、`taskkill` 同步退出日志顺序、`os.kill(pid, 0)` WinError 87、子进程 cp1252、`Catalog.__init__` 与测试漏关 SQLite 句柄、`test_customize_ledger` 误标 `master` 而非 `sim_master`），已在跟进分支 `fix/adr0003-win-ci-and-docs` 全部修复并双版本定向复测通过。
- 2,799 项跳过精确分类：
  - `2,296`（82.0%）：可选组 `play`（OCR/OpenCV/实机依赖）
  - `357`（12.8%）：本地私有截图 / `tests/fixtures/` / trace 资源缺失
  - `104`（3.7%）：模拟器主数据 `vendor/gakumas-player/data/master/`（仅设了 `HIRO_MASTER_DB=game.db`）
  - `16`：旧 `kaa` / `kotonebot` 依赖跳过
  - `10`：`rapidocr_onnxruntime` / `PIL`（属 `play` 组）
  - `5`：`HIRO_KAA_GAME_DATA` 公开游戏原图未下载
  - `4`：需要 `bash`（仅加了 `Git\usr\bin`）
  - `7`：其他（数据集、DMM 元気样例、攻略原文目录、空参数集）
- 核心 ADR-0003 必验项跳过数：**0**。

## 四、候选产物摘要与回滚清单

已在 `D:\code\adr3-v1\final10\dist` 构建并校验（`python -I` 无 `PYTHONPATH` 从 `site-packages` 导入通过）：

| 产物 | 版本 / 来源 | SHA256 |
|---|---|---|
| `hiro_local_core-0.1.0-py3-none-any.whl` | `72122e78`（28,536 B） | `a486e688b8f4da88ec69d5024a44af9d98ac6f9bbc2485ce8181e818cdb4d43b` |
| `hiro_gakumas_hero-0.2.0-py3-none-any.whl` | `72122e78`（2,453,551 B） | `c43e5ecbbf03105b9a268b2dbb37717518b29591516075b3e49bf64a6d1e0dd6` |
| `GakuAutoTools.dll` | G `ecfd519` | `ddbec63e0d859b6265c08b0835f1f3162df49d1c06165b64a092cc3165372774` |

本机游戏目录现状与备份（未改动用户运行中的游戏进程 PID 50136）：
- 当前 `E:\game\gakumas\version.dll`：`gakumas-local` 汉化代理（6,075,904 B，SHA256 `431cf0df0aabc2b207a14e47e60e97828a15b09cf520585fb21a9b34a4ee7a84`）。
- 已有 GakuLoader 备份：`D:\code\progress-20261222-201529\GakuLoader-version.dll`（1,306,624 B，SHA256 `6c7e3e0c445067137321e6584b84744d21164230e31ff519c1008338142fda5a`）。
- 当前 `E:\game\gakumas\GakuLoader\plugins\GakuAutoTools.dll`：旧 `d97cc20` 构建（769,536 B，SHA256 `6f87a0c4d9e449c6dccb56e6bbd04bb8a79dcc442f42c7bb34705f2f2d46c02a`）。

## 五、缺陷关闭台账（D-01 至 D-19、H01）

| 编号 | 主题 | 状态 |
|---|---|---|
| D-01..D-19 | 独立核心打包、R4-G 协议、D-03（维护者 2026-12-20 签字关闭）、干净 `ci-dev`、双构建矩阵、fail-closed 回放、R2 原子选择、会话/进程校验、`accepted` 重观测、默认租约/守卫、冻结归并/零写入、组件账本/回滚、TLA+ 3 套模型新鲜度、上游安全锚定、无 `exec`/`eval` | **全部已关闭**（经独立安全审查 `PASS+NOTES` 复核） |
| H01 | 无决策步骤报告回归 | **已关闭**（1/1 零跳过） |
| 改名契约 | `input_text` + `input_backspace` 组合 | **已关闭**（9/9） |
| Windows 跨平台全量缺陷 | 10 项历史路径/锁/编码/句柄/`taskkill` 顺序/marker 问题 | **已修复**（`fix/adr0003-win-ci-and-docs`） |

## 六、进入 L1 实机与 L2 正式发布所需的人工操作

1. **L1 实机前置（本机游戏切换）**：确认没有正在进行的培育且无其他设备占用后，正常关闭当前 `gakumas.exe`（PID 50136）；将当前 `E:\game\gakumas\version.dll`（localify）备份后替换为 `D:\code\progress-20261222-201529\GakuLoader-version.dll`，并将 `GakuAutoTools.dll`（`ddbec63e...`）部署到 `E:\game\gakumas\GakuLoader\plugins\GakuAutoTools.dll`（保留旧 DLL `6f87a0c4...` 备份）；通过 DMM Game Player 启动游戏并确认 `http://127.0.0.1:17170/status` 可达。之后按 L1-A（只读）→ L1-B（受控点击）→ L1-C（安全测试槽改名）→ L1-D（R2 直读与回退）→ L1-E（完整 H.I.F 对局）→ L1-F（退出与回滚）逐级验收并采集 p50/p90/p99 性能基线。
2. **L2 正式发布前置（签名材料）**：如要在 `haneball17/hiro-gakumas-hero` 发布带应用内更新与 macOS 稳定身份的正式 `desktop-v*` Release，需由维护者配置仓库 Secrets（`MYGO_UPDATER_PRIVATE_KEY`、`MACOS_CODESIGN_P12_BASE64`、`MACOS_CODESIGN_P12_PASSWORD`），并确认 `app/mygo.json` 的 `updates.github` 目标仓库与版本策略。在此之前仅提供无签名候选构建验证（`workflow_dispatch`），不创建伪造签名的正式 Release。
3. **GakuAutoTools 整合**：后续单独评审并合并 `codex/adr0003-v1-headers`（`b71c06e`）与 `haneball17/GakuAutoTools` `main`（`cef837f`）的 8 个冲突文件，在 Windows CI 上重编并更新钉定 SHA。
