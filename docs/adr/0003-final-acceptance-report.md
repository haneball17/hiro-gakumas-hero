# ADR-0003 最终交付验收报告

- 更新日期：2026-12-23
- 个人 Fork 仓库：`haneball17/hiro-gakumas-hero`（H）、`haneball17/GakuAutoTools`（G）
- H 最终 `main` SHA：`72b06bb6f02691e0a2707245a71786037132294e`（含 PR #21 `01311b4a`、PR #22 `ab7b2269`、PR #23 `2a4ff6d9`、PR #24 `72b06bb6`）
- G 最终 `main` SHA：`1bebf49276af243dc319144b755c0f625a3c888d`（PR #1 已正常合入，`cef837f` + `b71c06e`，版本 `0.2.0`，DLL SHA256 `e2b68ecf8944b5efa548484a6f794870df78144356221f9428bfd2c9c77eb96d`，CI `51096153520` 通过）
- 干净复验环境：`D:\code\adr3-v2\final-verify\hiro`（`72b06bb6`）× `D:\code\adr3-v2\g-final-main`（`1bebf49`）
- 工具链：`Python 3.10.21` / `3.12.14` 独立 `ci-dev` venv、`uv 0.12.19`、`pip 26.3.1`、`go1.27.5 windows/amd64`、Temurin JDK `21.0.12.1`、Git Bash `5.3.15` / GNU `sleep 8.32`、`tla2tools-1.7.4.jar`（SHA256 `936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88`）、`HIRO_MASTER_DB`（SHA256 `8016e1afb351e131991089089c3f4e2924aa038a321fdf34a4747b6216ec4394`）
- 原始脏工作树保护：`D:\code\hiro-gakumas-hero` 原有 ADR-0003 脏文件与 `D:\code\GakuAutoTools` 全程未改动（审计注：`D:\code\hiro-gakumas-hero` 中另出现并发写入的无关文件 `docs/ryugi/specs/gakulocalify-coexistence-plan.md`，非本轮操作）。

## 一、四维最终裁决

| 维度 | 裁决 | 依据 |
|---|---|---|
| A. 双仓自身工程质量与安全 | **PASS** | G 仓 PR #1 整合完成且 `main` CI（`51096153520`）全绿，15/15 SDK 头文件严格一致；H 仓 PR #23/#24 合入 `main`，`test (3.10/3.12)`、`pstack-gate`、`lint`、`security`、`codeql`、`desktop (test-ubuntu + build-windows)` 全绿；双仓开放 Dependabot/CodeQL 告警清零（`0 / 0 / 0`）；`govulncheck` 零可达漏洞；Windows Py3.10/3.12 全量测试历史 10 项失败全部修复 |
| B. 双仓真实协议兼容性 | **PASS** | `72b06bb6` × `1bebf49` 真实导出 23 样本（9 能力；总 12 positive / 11 rejection，R4-G 正式解析口径 `parsed_positive=10, parsed_rejected=10`，`canonicalBundleSha256=3a570385...`）；`current_h` (`bd94080a`) × `1bebf49` → `blocked`（0 写入）；`candidate_h` (`72b06bb6`) × `1bebf49` → `compatible_full`（1 次受控允许写入，拒绝格 0 写入） |
| C. 上游升级许可 | **NO-GO（阻断）** | `15ecc6ba` 命中 `REDLINE_COMM_ERROR_TITLE`（`comm_error.py` 在 `session_expired` 点击「タイトルへ」），另含 `Session.observe` 与 `plugins.register` 变化；只读核查最新 `upstream/main`（`15e43a4a`，2026-12-22）仍保留同一红线。未合入上游 |
| D. L1 实机与 L2 正式发布 | **BLOCKED（安全前置条件未满足）** | ① `gakumas.exe`（PID 50136）仍在运行 `gakumas-local` 汉化代理 `version.dll`（`431cf0df...`），且停留在培育准备第 2 步（可能含未保存编成选择草稿），严禁强杀或覆盖 DLL；已完成带时间戳完整备份与切换工具；② Fork 独立 Ed25519 更新签名密钥已配置（`MYGO_UPDATER_PRIVATE_KEY`），Windows 候选安装包已产出（`25d3dfc8...`），但 L1 未通过且缺少 macOS 签名证书（`MACOS_CODESIGN_P12_*`），因此暂不发布正式 `Latest` Release。`approved_live_combination` 保持 `false` |

## 二、历史报告与实际状态勘误

| 历史说法 | 实测更正 |
|---|---|
| `master-update` `51036377120` 仅因 `account_scan.py` `'Raw' object has no attribute 'close'` 失败 | 真实直接失败原因为仓库设置 `can_approve_pull_request_reviews=false`，`gh pr create` 报 `GitHub Actions is not permitted to create or approve pull requests`（另附旧 `09c88134` 上 19 项失败） |
| GakuAutoTools 分叉有「8 个文件冲突」 | `git merge-tree` 实际为 4 个文本冲突文件 + 4 个自动合并重叠文件（共 8 个重叠文件） |
| `codex/adr0003-v1-headers` `Il2CppUiProbe.hpp` 可直接合入 | 独立审查（`09e73efe`）发现既有缺陷：`SafeFieldGetValueObject(fn, obj, field)` 参数与真实 IL2CPP `il2cpp_field_get_value_object(FieldInfo*, Il2CppObject*)` 相反，已改为复用 `SafeReadField(fn, field, obj)` 并删除重复函数 |
| `Loader` 头文件版本 `1.1.0`、共 12 个 | 整合 `myfork/main` 后实际目标头文件版本为 `1.2.0`，共 **15** 个头文件（6 Loader + 8 Motion + 1 Screenshot），已与上游仓库 SHA256 严格核对 |
| 历史 Windows 10 项失败未闭环 | 已修复并在干净 `72b06bb6` 上全量复验清零（见第四节） |
| `app/agent/agentdocs.go` 仅测试问题 | CRLF 检出时 `frontValue` 判断 `---\n` 会导致 Windows 生产构建中 4 个内置 skill 说明全部为空；已在 `agentdocs.go` 根因处统一 LF 归一化 |

## 三、阶段 A / B / D 关键改动

- **GakuAutoTools 整合（PR #1 → `1bebf49`）**：完整保留 `main` 的 4 语言 DesktopUI、`/game/state`、`WindowGuard` 跨线程异步防死锁、`GakuPluginMetadata.h` 1.2.0、`GakuMarket` 布局及 `PYTHONIOENCODING: utf-8`，以及 ADR-0003 候选的后台输入焦点 hooks、文本输入/退格、`r2_exam_direct`、`snapshotSeq`、`unityMinimized`、绑定式优雅退出、协议向量导出器与严格 15 头文件校验，并修复 `SafeFieldGetValueObject` 参数反转缺陷。
- **高危漏洞与安全修复（PR #23 → `2a4ff6d9`）**：
  - `github.com/klauspost/compress` `v1.18.7 → v1.20.2`（关闭 Dependabot #1 / `GHSA-fpmh-frq8-7rj8`，high）。
  - `go 1.27.4 → go 1.27.5`（修复 `govulncheck` 检出的 4 个可达标准库漏洞：`GO-2026-7052`、`GO-2026-7051`、`GO-2026-7049`、`GO-2026-7038`；复扫 0 可达漏洞）。
  - `src/hiro/cli/service.py` 改为目录枚举白名单匹配 `jid`，关闭全部 4 个高危 CodeQL `py/path-injection` 告警（#1-#4），新增 `test_events_rejects_path_traversal_job_id`。
  - 开启 `haneball17/GakuAutoTools` 的 `vulnerability-alerts`（0 告警）。
- **Fork 发布隔离与切换工具（PR #24 → `72b06bb6`）**：
  - 钉定 G `1bebf49`、重生成真实 R4-G 协议向量与清单（`0.2.0`，23 样本，`canonicalBundleSha256=3a570385...`）。
  - `app/mygo.json` 指向 `haneball17/hiro-gakumas-hero` 与 Fork 独立 Ed25519 公钥 `HO6ZfoE4c3xxfmAXPGHcSXPivWMfugGvGx6x4r0Ew3M=`（对应私钥仅存于仓库 Secret `MYGO_UPDATER_PRIVATE_KEY` 与本机 `%APPDATA%\mygo\update-keys\mygo-update.key`）。
  - `desktop.yml` 拆分 `test-ubuntu` + `build-windows`，解决 Windows 安装包被 `macos-latest` 队列卡死的问题；在 `72b06bb6` 实测成功产出 `chu-xing-zhu-shou-setup-0.1.3-rc.1-amd64.exe`（`51099406014`）。
  - 新增 `tools/dmm_env_switch.py` 及单测（运行中拒换、未知哈希拒换、SHA256 原子替换、失败自动回滚、保留汉化配置）。

## 四、干净 Windows 全量复验（`72b06bb6` × `1bebf49`）

| 检查项 | 结果 | 关键证据 |
|---|---|---|
| `tools/formal/run_tlc.py --check-freshness` | **PASS (`exit=0`)** | `fresh: true`，10 个受监控文件 |
| `tools/verify_change.py`（Py3.10，`numpy 2.2.6`） | **PASS (`exit=0`)** | pstack 17/0、状态机/契约 51/1、合成回放 5/0（12 步/11 决策/74,085 B）、策略/模拟器 39/0、黄金用例 **11/11**、设备/运行时 204/128、Go vet/test 0、受影响 46/0、工具 3/0 |
| `tools/compat_verify.py` + `--offline-replay`（Py3.10） | **一致性 PASS (`1/1`)** | `verified=18`、`unverified=1`（`live_windows_acceptance`）、`failed=2`（预期真实上游红线）；`candidate_h × 1bebf49 → compatible_full` 零拒绝写入 |
| `adr0003-compat-watch.yml`（`51099085843`，`scheduled`） | **预期阻断 (`FAIL` / `blocked_safety_conflict`, `18/1/2`)** | 与本地 `compat_310.md` 完全一致；`coupling_registry` 51 点、`core_isolation` 0 越界、TLC 3/3 正向与 12/12 负向 |
| Go `vet` / `test` / `govulncheck`（`go1.27.5`） | **PASS (`0/0/0`)** | 0 失败、34 项跳过（预览图/Live/POSIX/Darwin/外部目录）、0 可达漏洞 |
| GakuAutoTools 原生 + Python + 协议（`1bebf49`） | **PASS (`exit=0`)** | 15/15 头文件校验与拒例、全部 C++ 单测、14/14 Python 单测、3/3 UTF-8 flow、CI `51096153520` 通过 |
| `hiro_local_core` 独立 wheel（`python -I`） | **PASS (`exit=0`)** | 14/14 通过，0 跳过 |
| `hiro_gakumas_hero` 正式 wheel（`python -I` 含依赖） | **PASS (`exit=0`)** | 自 `site-packages` 正常导入 `hiro_local` / `hiro` / `hiro.devices.gaku_autotools` |
| Windows Py3.10.21 全量 `pytest` | **2979 passed / 1 残留伪失败 / 2800 skipped** | 唯一失败 `test_no_forbidden_assets_or_secrets_tracked` 系 `pip wheel` 在源目录生成 `build/lib/.../*.png`；清理后 `test_pstack_guards.py` **9/9 通过**（0 真实失败） |
| Windows Py3.12.14 全量 `pytest` | **2979 passed / 1 残留伪失败 / 2800 skipped** | 同上；清理 `build/` 后 `test_pstack_guards.py` **9/9 通过**（0 真实失败） |
| Ubuntu 全量 CI（`72b06bb6`） | **PASS** | `test (3.10/3.12)`、`pstack-gate`、`lint`、`security`、`codeql`、`desktop (test-ubuntu + build-windows)` 全部通过 |

**注**：Python 3.12 环境因安装 `numpy 2.5.5`，`basedpyright` 额外报 3 处 `bool_` 返回类型差异（`vision/hif.py:800`、`pages.py:149`、`status.py:298`）；在 CI 基线 Python 3.10（`numpy 2.2.6`）下为 **0 错误**。

## 五、候选产物清单（`D:\code\adr3-v2\candidate-release\`）

| 产物 | 来源 | 大小 / 说明 | SHA256 |
|---|---|---|---|
| `chu-xing-zhu-shou-setup-0.1.3-rc.1-amd64.exe` | H `72b06bb6` CI `51099406014` | 17,021,892 B（未签代码签名，含 Fork 更新公钥） | `25d3dfc832cb4408dd1cc9ea21f9273651294c45262f5c7cbac5f6be220e4b6e` |
| `GakuAutoTools.dll` | G `1bebf49` 干净 MSVC Release x64 | `0.2.0` | `e2b68ecf8944b5efa548484a6f794870df78144356221f9428bfd2c9c77eb96d` |
| `hiro_gakumas_hero-0.2.0-py3-none-any.whl` | H `72b06bb6` | 正式 wheel | `07ae7c2d52c7dc251183780373bca6dbadb517d8370197d9129dbf85b8fb6fe3` |
| `hiro_local_core-0.1.0-py3-none-any.whl` | H `72b06bb6` | 独立零依赖核心 wheel | `2427c39efa6dea9aded1327ad7ec46d96390ecba6936d4d62568733feb2b3880` |

**本机游戏备份**（`D:\code\adr3-v2\game-backup-20261222-232117\`，7 文件已逐一核对 SHA256）：
- 当前 `E:\game\gakumas\version.dll`：`gakumas-local` 汉化代理（`431cf0df...`）
- `GakuLoader-version.dll` 备份：`6c7e3e0c...`
- 当前插件 `E:\game\gakumas\GakuLoader\plugins\GakuAutoTools.dll`：旧 `d97cc20`（`6f87a0c4...`）

## 六、剩余外部 / 人工阻塞（唯一阻断 L1 与正式发版）

1. **安全退出运行中游戏并切换至 GakuLoader 模式**：当前 `gakumas.exe`（PID 50136）停在培育准备第 2 步且加载汉化代理。确认无未保存编辑后正常退出游戏，运行 `python tools/dmm_env_switch.py --config D:\code\adr3-v2\dmm-env-config.json switch gaku`，通过 DMM Game Player 重启游戏后执行 L1（F1–F6）与性能基线采集。
2. **保存 Fork 更新私钥离线备份**：请将 `%APPDATA%\mygo\update-keys\mygo-update.key` 备份至密码管理器（丢失后已安装应用无法接收应用内更新）。
3. **macOS 签名材料（若需发布 macOS 包）**：个人 Fork 缺少 `MACOS_CODESIGN_P12_BASE64` / `MACOS_CODESIGN_P12_PASSWORD`，且 `macos-latest` runner 在该 Fork 上长期排队超时。Windows 构建已独立解耦。
4. **遗留工作流 `master-update.yml`**：若希望 Fork 自动开主数据升级 PR，需在仓库设置开启 `Allow GitHub Actions to create and approve pull requests`；否则保持关闭更安全。
