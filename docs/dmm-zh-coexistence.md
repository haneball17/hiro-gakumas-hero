# Windows DMM 简体中文（GakuLocalify Hosted）共存与回滚说明

本文档说明如何让 Hiro 在全程加载 GakuLocalify Hosted 的 Windows DMM 客户端上安全运行、如何诊断问题、以及如何完整回滚并保留玩家原始数据。

## 1. 支持矩阵

| 项 | 是否支持 | 说明 |
|---|---|---|
| Windows DMM + `GakuAutoTools`（默认 / `dmm-gaku`）+ 日文原版（`HIRO_DMM_LOCALE=ja`） | 支持（缺省） | 与既有行为完全一致，不依赖中文资源包 |
| Windows DMM + `GakuAutoTools` + 已核定 Hosted 组合 + 简体中文（`HIRO_DMM_LOCALE=zh-CN`） | 候选验收组合 | 需显式开启；仅限下表固定摘要的二进制组合 |
| 其他语言包、独立 `version.dll` 代理并存、RE 宿主、旧 Win32 后端 | 不支持 | 预检与运行期直接拦截，禁止用 `--takeover-conflicts` 跳过 |
| macOS（PlayCover）/ Android / MuMu / 雷电 | 不进入中文矩阵 | 沿用原日文流程 |

## 2. 已核定的 Hosted 候选组件清单

| 组件 | 版本 | 目标路径 | 大小 / SHA256 |
|---|---|---|---|
| `GakuLoader` | `v1.2.2` | `version.dll`（根目录唯一代理） | `e8cc49ee6b5566b6df8518929dda5fd955a0d5ae9bc56b1e54fc4467b06ab3e1` |
| `GakuAutoTools` | `3d888fa`（G1 本地验证构建，13/13 原生测试通过） | `GakuLoader/plugins/GakuAutoTools.dll` | `799232` bytes / `3d9a96259feb0bc18ef267c3243d812916b00601de2930c63a2f2c80ec207094` |
| `GakuLocalify`（Hosted） | `v3.6.2+gaku.2` | `GakuLoader/plugins/GakuLocalify.dll` | `bbc2e9d61ee820d28d3fc23ed741c8aa8a49c4ed0e844629957b60702cfdcc44` |
| `LocalifyDataTool` | Hosted 配套工具 | 仅迁移时在数据根外运行 | `22ef847ef66e457e73363905e1c4cac37e6c2dfab5f2e70f8ae58283abef447f` |

说明：`GakuAutoTools` 当前使用 G1 本地验证构建（`download_url` 留空，待正式 Release 发布后回填）。根目录 `version.dll` 只允许由 `GakuLoader` 提供，禁止把旧版独立代理改名放入 `GakuLoader/plugins/`。

## 3. 配置优先级与任务隔离

变量名：`HIRO_DMM_LOCALE`（仅允许 `ja` 或 `zh-CN`，缺省 `ja`，非法值直接报错拒绝）。

1. **显式环境变量优先于桌面设置**：命令行、队列或 `scripts/play.ps1` 显式传入的 `HIRO_DMM_LOCALE`（或 `-DmmLocale`）会覆盖 `settings.json` 中的 `dmm_locale`。
2. **每个任务固定自己的语言配置**：任务创建时把 `dmm_locale` 快照写入 `job.json`，之后修改 `settings.json` 不会影响已排队或运行中的任务。
3. **续跑（`resume`）继承**：未显式指定环境变量或参数时，续跑任务自动继承上一局 `job.json` 中固定的 `dmm_locale`。
4. **关闭中文开关不会卸载汉化**：在桌面设置切回「日文原版」只修改助手配置，绝不会卸载或停用玩家的汉化插件；若屏幕仍显示中文或检测到汉化插件，助手会继续拦截操作。

### 启动方式

- **桌面端**：「设置 → 游戏与账号 → Windows DMM 目录与组件 → 游戏界面语言」，选择「日文原版」或「简体中文（GakuLocalify）」。
- **PowerShell 脚本**：
  ```powershell
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\play.ps1 -Idol <偶像卡ID> -Device dmm -DmmLocale zh-CN -Tag 1
  ```
- **组件只读预检**：
  ```powershell
  python -m hiro.devices.dmm_components preflight --game-dir "<游戏目录>" --locale zh-CN --json
  ```

## 4. 从旧版独立汉化迁移（先副本、后备份、保留原数据）

1. 完全退出游戏与所有 Hiro 任务，确认无 `pending_input` 未决输入。
2. 先运行只读预检查看当前形态（`fresh_install` / `legacy_standalone` / `hosted_ready` / `coexisting_both` / `interrupted_migration`）与冲突明细。
3. 备份原游戏根目录待变更文件、旧版 `gakumas-local/`、`GakuLoader/Configs/gakuloader.ini` 到 `HIRO_HOME/dmm-ledger/dmm-backups/<tx_id>/`（或独立时间戳目录）。
4. 使用配套 `LocalifyDataTool` 依次执行 `status` →（如有未完成更新先按工具提示恢复）→ `plan`（计划文件留在数据根外）→ 人工核对差异 → `apply` → `status`。
5. 确认 `GakuLoader/Configs/gakuloader.ini` 中仅启用 `plugins.GakuAutoTools.dll=true` 与 `plugins.GakuLocalify.dll=true`，保留原有 BOM、注释、未知节及用户热键。
6. 通过官方 DMM Game Player 启动游戏，确认插件面板中双插件同时激活且中文显示正常；关闭面板后运行 `hiro doctor --probe` 与组件 `verify` 完成验收。

迁移过程中**绝不删除**原始旧版目录、个人字体或 `UserData/gakumas.localify/overrides/`。

## 5. 诊断与阶段状态

运行 `hiro doctor`（离线）或 `hiro doctor --probe`（只读探测），查看 `dmm_diagnosis` 字段（包含安装级 `install`、会话级 `session`、任务级 `task` 三层结论、失败环节、版本变化、阻断原因与恢复步骤）：

| 阶段代码 | 中文标签 | 含义与下一步 |
|---|---|---|
| `not_installed` | 未安装 | 中文模式尚未部署已核定的 Hosted 组合；先运行只读 `preflight` |
| `plugin_not_active` | 插件未激活 | 运行中会话未检测到双插件激活证据；通过 DMM Game Player 重启并核对面板 |
| `resources_not_ready` | 翻译资源未就绪 | 首次资源准备或翻译更新尚未完成；等待完成后再 `doctor --probe` |
| `screen_unverified` | 画面未核对 | 尚未完成实机画面核对（如 `pending_verify`）；普通任务保持阻断，先做 `verify` / `--probe` |
| `ready` | 可以运行 | 安装、会话与画面核对通过 |
| `manual_required` | 需要人工接管 | 存在未收口事务、冲突文件、用户改动、非法配置或未知状态；禁止强行放行 |

### 脱敏规则

`dmm_diagnosis` 与组件诊断输出默认脱敏（`redacted: true`）：只记录标准键、来源、Schema 版本、故障码、版本变化与计数；不输出、不上报、不提交截图、账号 ID、原始快照、翻译包内容、主数据库、令牌/密钥或完整用户路径。

## 6. 完整回滚步骤（安全恢复，保留用户数据）

任一安全误放、组件损坏或需要退回原状时，严格按以下步骤执行：

1. **立即停止输入**：停止当前任务，保留游戏内培育进度；**禁止**自动清理或重开。
2. **退出游戏与助手任务**：确保 `gakumas.exe` 和相关后台任务完全退出，持有组件操作租约。
3. **检查未决输入与账本状态**：
   ```powershell
   python -m hiro.devices.dmm_components status --game-dir "<游戏目录>" --ledger-dir "$env:HIRO_HOME\dmm-ledger" --json
   ```
   若账本处于 `staged` / `backed_up` / `applying` / `rolling_back`：先运行 `recover`：
   ```powershell
   python -m hiro.devices.dmm_components recover --game-dir "<游戏目录>" --ledger-dir "$env:HIRO_HOME\dmm-ledger" --json
   ```
4. **回滚本次改动的二进制与配置键**：
   ```powershell
   python -m hiro.devices.dmm_components rollback --game-dir "<游戏目录>" --ledger-dir "$env:HIRO_HOME\dmm-ledger" --json
   ```
   - 若提示检测到**用户事后改动的文件或配置键**（`UserModifiedConflictError`），程序会立即停下并原样保留玩家改动；请先人工核对差异并单独备份后再决定是否手动还原。
   - 回滚仅还原本次账本记录且未被外部改动的文件与 INI 键，不会覆盖玩家的个人配置。
5. **保留玩家原始数据**：回滚过程不会删除迁移前的旧版 `gakumas-local/`、`UserData/gakumas.localify/overrides/`、个人字体或新增存档。
6. **重新只读检查**：
   ```powershell
   python -m hiro.devices.dmm_components status --game-dir "<游戏目录>" --ledger-dir "$env:HIRO_HOME\dmm-ledger" --json
   hiro doctor
   ```
   确认状态回到 `rolled_back` 或 `unmanaged` 且无阻断错误；如仅想停止中文自动化，可在设置页切回「日文原版」，玩家仍可保留中文手动游玩。
