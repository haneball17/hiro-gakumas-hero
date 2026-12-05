---
name: report-issue
description: 修不好时整理错误信息交给开发者：用 report_bundle 打包，按固定格式写 issue / 群消息，玩家自己提交
---

# 整理错误信息

查不出原因、或者看起来是程序本身的 bug 时，帮玩家把材料整理好，交给开发者（GitHub issue 或初星攻略站交流群）。

## 怎么做

1. 调 `report_bundle <任务编号>`。它会：
   - 把任务信息、事件日志、最后几张画面、自检结果打成 zip，放在 `HIRO_HOME/reports/issue-<任务编号>.zip`；
   - 写好固定格式的 issue 标题和正文（现象 / 复现 / 环境 / 附件）、一段群消息，和预填好的 GitHub 新建 issue 链接。
   用接口类模型（DeepSeek、OpenAI 兼容等）时，界面会出一张「错误信息已整理好」的卡，上面有「去 GitHub 提交」「复制 issue 正文」「复制为群消息」。
   用 Claude / Codex 命令行模型时**没有这张卡**：命令行返回的 JSON 里有 `zip`、`issue_url`、`issue_title`、`issue_body`、`group_message`，要把它们写进回复。
2. 回复玩家：
   - 有卡时一两句就够：材料包在哪、点卡上的按钮提交；
   - 没卡时写出材料包路径、新建 issue 的链接，再把 issue 标题 / 正文和群消息原样贴出来，方便玩家复制；
   - 都请玩家补上「复现」那一行（第几次出现、之前做了什么）。
3. 提醒玩家：截图里可能有游戏昵称和 ID，介意的话提交前自己打码。

## 不要做的

- 不要替玩家提交、不要说「已经提交了」：程序不上传任何东西。
- 不要去读或贴 API Key、账号密码；zip 里的密钥已经打码，`settings_show` 也是打码的。
