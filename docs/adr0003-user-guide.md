# 初星助手 DMM 版使用与维护说明（通俗版）

本说明适用于 `haneball17/hiro-gakumas-hero`（`72b06bb6`）与 `haneball17/GakuAutoTools`（`1bebf49`）整合版本。

## 1. 如何启动

- **日常玩游戏（看汉化）**：保持「汉化模式」，正常从 DMM Game Player 启动游戏即可。
- **使用自动化助手**：先切换到「自动化模式」（见第 2 节），从 DMM Game Player 启动游戏，再启动桌面程序「初星助手」（候选安装包 `chu-xing-zhu-shou-setup-0.1.3-rc.1-amd64.exe`）。

## 2. 如何切换「汉化模式」与「自动化模式」

先**正常退出游戏**（工具在游戏运行时会拒绝改文件，防止损坏进度），再运行：

```powershell
# 查看当前模式（只读，随时可跑）
python tools\dmm_env_switch.py --config D:\code\adr3-v2\dmm-env-config.json status

# 切换到自动化模式（GakuLoader + GakuAutoTools）
python tools\dmm_env_switch.py --config D:\code\adr3-v2\dmm-env-config.json switch gaku

# 切回汉化模式（gakumas-local）
python tools\dmm_env_switch.py --config D:\code\adr3-v2\dmm-env-config.json switch localify

# 恢复上一个有效模式
python tools\dmm_env_switch.py --config D:\code\adr3-v2\dmm-env-config.json rollback
```

- 切换只会替换 `E:\game\gakumas\version.dll` 和 `GakuLoader\plugins\GakuAutoTools.dll`，**不会删除或修改**你的汉化配置与翻译缓存（`gakumas-local\`）。
- 遇到未知 DLL 或校验不符时会自动拒绝覆盖，失败时会自动回滚。

## 3. 如何确认两个模块正常工作

1. 运行上面的 `status` 命令，确认 `mode` 是 `"gaku"`、`plugin_matches_target` 是 `true`、`port_17170_listening` 是 `true`。
2. 游戏启动后，只读检查接口：`http://127.0.0.1:17170/status` 应返回 JSON 且包含 `version: "0.2.0"` 与 `r2_exam_direct` 能力。
3. 在初星助手里确认能看到当前游戏画面、且操作不会抢占你的真实鼠标。

## 4. 如何更新

- 本 Fork 已使用独立的 Ed25519 更新公钥（`app/mygo.json`），更新源指向 `haneball17/hiro-gakumas-hero`，不再连回原作者仓库。
- **重要备份**：请把 `%APPDATA%\mygo\update-keys\mygo-update.key` 备份到你的密码管理器。若私钥丢失，已安装的应用将无法接收后续应用内更新。
- 只有通过 L1 实机验收并打了正式 `desktop-v*` 标签后，正式版本才会出现在 Release 的 Latest；在那之前不要用未经验证的测试包覆盖正式环境。

## 5. 如何恢复旧版本

- **恢复游戏插件**：按第 2 节执行 `switch localify` 或 `rollback`。
- **完整原始备份**：`D:\code\adr3-v2\game-backup-20261222-232117\` 保存了 `version.dll.localify`（`431cf0df...`）、`GakuLoader-version.dll`（`6c7e3e0c...`）、旧版 `GakuAutoTools.dll.old`（`6f87a0c4...`）及配置文件，并附带 `manifest.json` 校验清单。
- **恢复 Python 包**：使用旧版本 wheel 覆盖安装即可。

## 6. 出现「输入冻结」时如何安全处理

出现冻结意味着助手发出了一次输入但**无法确认游戏是否已经执行成功**。此时为了防止重复点击或花错资源，助手会**拒绝一切后续自动写入**。

正确处理步骤：
1. 不要强行重跑或绕过冻结。
2. 亲自看一眼游戏当前画面，确认上一步是否真的生效、有没有弹窗或错误。
3. 如果需要继续，先正常停掉当前任务、在核对游戏状态安全后再按规范流程解除冻结并重新观测。

## 7. 以后上游更新时你需要做什么

- 个人 Fork 已开启每日只读定时检查（`.github/workflows/adr0003-compat-watch.yml`，每天 UTC 02:00 / 北京时间 10:00）。
- 它**只生成报告，绝不会自动合并上游代码、不会部署、也不会启动游戏**。
- 当上游（`matto49/hiro-gakumas-hero`）仍有安全冲突（例如当前 `15ecc6ba` 与 `15e43a4a` 仍在 `session_expired` 点击「タイトルへ」）时，检查会保持红灯阻断，这是**正常的保护行为**。
- 你平时不需要每天手动操作；只有在想同步上游新功能时，再查看 Actions 里的 `adr0003-compat-watch-report` 报告，确认没有新的红线冲突后再人工评估。
