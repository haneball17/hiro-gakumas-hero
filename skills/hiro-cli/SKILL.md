---
name: hiro-cli
description: 用 hiro 命令行查学マス账号信息和游戏资料库、开局（H.I.F / 偶像之路 / 日常）、扫描库存、看对局进度、暂停或接手。使用者说「查我的支援卡」「这张卡是什么效果」「帮我打一局」「领日常」「扫描回忆」「现在打到哪了」时用。
---

# hiro 命令行

初星助手（桌面程序，原名数字小广控制台）的全部能力都从 `hiro` 命令出来；桌面程序和你用的是同一套命令。
在仓库里没装成命令时用 `PYTHONPATH=src python -m hiro.cli.main <命令>`。

## 输出

每条命令打印一行 JSON：

```json
{"ok": true, "data": {...}}
{"ok": false, "error": {"code": "busy", "message": "已经有任务在跑：…", "hint": "等它结束，或 hiro run stop"}}
```

退出码：0 成功；1 失败；2 用法错误；3 待确认（见下）。出错时把 `message` 和 `hint` 用白话转告使用者，照 `hint` 做下一步。
`hiro tools` 列出全部命令、风险等级和参数（参数以它为准）。

## 待确认：会动游戏的命令要先问用户

风险等级 `act` 的命令（`hiro run start`）第一次执行不会真的做，返回待确认，退出码 3：

```json
{"ok": true, "data": {"pending": {"id": "3f9a1c2b7d10", "command": "run start", "summary": "开一局 H.I.F 选拔", "expires_at": 1763380000}, "message": "…"}}
```

1. 把 `summary` 原样告诉使用者，**先问用户**同不同意。
2. 使用者同意后才运行 `hiro confirm <id>`；不同意就 `hiro cancel <id>`。不要替使用者确认，也不要为了省事连着确认。
3. 编号只能用一次，10 分钟过期；过期了重新发起。`hiro pending list` 看还有哪些没确认。

## 绝不做

- 花ジュエル、放弃培育（破棄 / リタイア）：没有这样的命令，也不要在游戏里手动点。
- 读种子或存档里的隐藏信息。
- 让账号密码明文出现：密码只由使用者在设置页填写；你只能 `hiro secret copy`，它不显示值。

## 桌面设备选择

育成设备在「设置 → 游戏与账号」设置，说明见 `docs/device-selection.md`。`hiro device list` / `hiro device select` / `hiro device prepare` 为桌面内部接口，agent 不调用。

## 查信息（只读，直接执行）

| 命令 | 用途 |
|---|---|
| `hiro info summary` | 账号概况：PLv / AP / ジュエル，每类信息的数量和上次扫描时间 |
| `hiro info idols [--idol 名字] [--rarity SSR]` | 偶像卡（突破、潜力） |
| `hiro info supports [--rarity SSR] [--attr Vo\|Da\|Vi\|Assist] [--name 字]` | 支援卡（等级、突破） |
| `hiro info memories [--timing start\|mid\|final] [--card 字]` | 回忆（技能卡、获得时机、参数、能力） |
| `hiro info affection` | 每位偶像的好感度 |
| `hiro info formations` | 编成位现状（最近一次读的那个模式）：每个编成号几格有东西，0 是空的 |
| `hiro info game-settings` | 游戏设置里快进 / 跳过演出那 5 项开没开（最近一次检查；`verdict` 是一句话结论） |
| `hiro info import --kind supports\|memories\|game_settings <json>` | 把扫描工具的输出导入信息库（扫描任务结束时会自动做，一般不用手动） |

返回里 `scanned_at` 是上次扫描时间；是 `null` 时说明还没扫描过，`hint` 写了怎么扫。回答使用者时说清楚是哪次扫描的数据。

## 游戏资料库（只读）

| 命令 | 用途 |
|---|---|
| `hiro catalog sync` | 下载 / 更新资料库，含支援卡资料（第一次用前运行；报 `catalog_missing` 时也是它） |
| `hiro catalog search <词> [--kind cards\|items\|drinks\|idols\|memories] [--lang ja\|zh]` | 按名字或效果文字搜，最多 50 条 |
| `hiro catalog get <编号> [--lang zh]` | 一条完整记录（强化后的效果在 `up` 里） |
| `hiro catalog supports` | 本机的支援卡资料：中日文名、SP 发生率、各凸等级上限、按等级的能力、事件（界面用） |
| `hiro catalog lookup [--ids <编号,…>] [--texts <回忆能力日文原文，一行一条>] [--lang zh]` | 按编号一次取多条记录的名字、效果文字和图名，回忆能力原文换成中文（界面用） |
| `hiro catalog sprite <asset>` | 小图的本机路径（界面用） |

## 开局编成方案（只计算，直接执行）

| 命令 | 用途 |
|---|---|
| `hiro plan formation --idol <偶像卡编号> [--mode hajime\|nia\|hif] [--support-set N] [--memory-set N] [--main-attr Vo\|Da\|Vi] [--fixed-main] [--sp-main N] [--sp-sub N]` | 按社区规则，用最新的支援卡 / 回忆库存出编成方案：支援卡 5 张 + 租借 1 张、回忆 4 份，每张带理由。给了 `--mode` 且这个模式有排行榜统计时，支援卡按推荐率排、再保证 SP 卡数量（主属性至少 `--sp-main` 张，缺省 2；副属性 `--sp-sub`，缺省 1；全属性 SP 两边都算），并列出「缺的卡」。返回 `report`（给人看的全文）。报 `no_inventory` 时先扫描 |
| `hiro plan show` | 看现在的方案 |
| `hiro plan slots --mode hif` | 编成登记：这个模式每个登记过的编成号放的是谁的什么卡、游戏里叫什么、是不是程序写的 |
| `hiro plan set-slots --mode hif [--support-set N] [--memory-set N]` | 只改当前方案写进第几号编成（1–20），不重新选卡；改了的那样记成「还没写进游戏」。方案不是这个模式的报 `wrong_mode`，没有方案报 `no_plan`。初星助手编成页「写入游戏」前用它 |

方案只存在本机；要写进游戏用下面的 `write-formation` 任务（先 `--dry-run` 看差在哪几格）。开局时程序按方案核对编成，对不上就停。

## 模型用量与花费（只读，直接执行）

对局里的决策、认不出画面时的兜底、对话助手，每次调用模型都记一笔（`HIRO_HOME/usage/`）。花费按 `prices.json` 估算（DeepSeek 分高峰 / 空闲时段），以服务商账单为准；Claude / Codex 订阅的调用不另收费，单列「折合 API 价」。

| 命令 | 作用 |
|---|---|
| `hiro usage daily [--since YYYY-MM-DD] [--until YYYY-MM-DD] [--breakdown]` | 按天汇总：次数、token（输入 / 输出 / 缓存读 / 缓存写）、花费（按币种）；`--breakdown` 再按模型拆 |
| `hiro usage monthly [同上]` | 按月汇总 |
| `hiro usage job <任务编号>` | 一局的用量：合计、按来源（决策 / 兜底）和模型拆、每次调用一行 |
| `hiro usage chat [--thread <对话编号>]` | 对话助手的用量，按对话分组 |
| `hiro usage recent [--limit N]` | 最近几局各花了多少（每局一行） |
| `hiro storage usage` | 本机占用：截图 / 日志 / 缓存 / 复盘页 / 对局记录各多少，每个任务的截图和记录多大（删除、清缓存只在初星助手的「存储空间」页做） |
| `hiro storage delete --jobs <任务号,…> --what shots\|all` / `hiro storage clear-cache` / `hiro storage prune` | 初星助手「存储空间」页调的：删任务的截图（或整局）、清识别缓存、按设置清理。会删文件，agent 不调（对话里不给） |

## 开局和扫描（会动游戏：待确认）

`hiro run start <种类> [参数]`，同一时间只能跑一个任务，已经有任务在跑会返回 `busy`。

| 种类 | 参数 | 做什么 |
|---|---|---|
| `hif` | `--command new\|resume`、`--mode qualify\|main`、`--idol <偶像卡编号>`、`--main-attr Vo\|Da\|Vi`、`--support-set N`、`--memory-set N`、`--no-llm`、`--exam-search q1,q2,q3,r1,r2\|none`（哪几场考试用搜索出牌，其余快速；不给按缺省：选拔不搜、本战都搜） | H.I.F 培育。`--mode main` 会用掉一份选拔回忆；`resume` 接着打进行中的培育。编成号不给时按编成方案 |
| `hajime` | 同上（没有 `--mode`），另有 `--difficulty regular\|pro\|master\|legend`；`--exam-search` 场次是 `mid1,final,lesson`（缺省全搜） | 「初」培育。`new` 必须给 `--idol`；`resume` 不给难度就接上一段 |
| `nia` | 同 `hajime`，`--difficulty pro\|master`；`--exam-search` 场次是 `mid1,mid2,final`（缺省都不搜） | N.I.A 培育。认不出的页面会停下：请用户手动处理后 `--command resume` |
| `tower` | `--idol <路线的偶像名>`、`--layers N`、`--no-llm` | 偶像之路 |
| `tops` | `--max-runs N`（1 至 10，默认 1）、`--tops-route Sense\|Logic\|Anomaly`（新局或接管）、`--command resume`、`--tops-takeover`、`--tops-retry` | TOPS 等级考试。新局从首页开始，沿用游戏内偶像和回忆编成。续打沿用当前账号和设备的中断记录。无记录时可在奖励、选课、商店或突破页接管，需自行确认账号和路线，按可见手牌出牌，不能同时要求续打。考试没通过也正常结算。仅在玩家明确同意使用免费次数和再挑战券后加 `--tops-retry` |
| `daily` | `--items activity_funds,presents,assignment,contest,shop,coin_gacha,mission_reward,club_reward`（可选，缺省全部）；`--contest-pick lowest\|1\|2\|3`；`--shop off\|recommended\|all`（缺省 off）、`--shop-items 名字,…`；`--shop-ap pt,note,retry,regen`（体力商店，缺省不买）；`--shop-refresh on\|off`（买完用每日免费刷新再买一轮，缺省 off）；`--coin-gacha off\|auto\|friend:1,sense:2`（缺省 off） | 日常：活动费、礼物、工作派遣、竞赛、商店（金币）、体力商店（可选）、硬币扭蛋、任务奖励、社团。结束事件 `done` 的文字是每项结果 |
| `scan-account` | — | 读首页顶栏的 PLv / AP / ジュエル（只截一张图，不点；游戏要停在首页、没有弹窗） |
| `scan-supports` | — | 扫描支援卡（只读，不改编成） |
| `scan-idols` | — | 扫描偶像卡（只读：偶像一览里逐张点开读卡名，最后点「<<」退出，不点決定），结果进 `hiro info idols` |
| `scan-memories` | — | 扫描回忆（只读，不改编成） |
| `scan-formations` | `--scenario hif\|hajime\|nia\|open`（缺省 open） | 读编成位现状（只读：翻 1–20 号、读图，不点格子），结果进 `hiro info formations`。一键全收集读编成位时 18–20 号每次读、1–17 号距上次读超过 7 天才读（`--refresh-days 7`，N345）：没刷新的行 `carried=true`、带 `read_at`，不算进 `empty`，列在 `not_refreshed`；要判断它们现在空不空，单独跑一次 scan-formations（全读）。缺省一次读完所有已开放的模式（没开放的跳过），玩家点名某个模式时才传 |
| `write-formation` | `--scenario hif\|hajime\|nia`、`--what support,memory`、`--dry-run` | 把编成方案写进游戏的编成位，写完回读核对。**先用 `--dry-run`** 看差在哪几格（不改），再正式写；没有方案时直接报 `no_plan`；方案文件在但读不出来报 `plan_unreadable`（别当成没方案去重新生成，那会覆盖它，先让玩家看错误里的路径） |
| `check-settings` | — | 检查游戏设置的快进 / 跳过演出（只读：打开菜单看完回首页，不点开关），结果进 `hiro info game-settings` |
| `fit-window` | — | 只在 Windows DMM 版：把游戏窗口调成适合识别的大小 |
| `selftest` | `--seconds N` | 自检，只打印几行，不碰游戏 |

对局里用哪个模型，跟着发起开局（`hiro confirm`）那个进程的环境变量走：`HIRO_LLM`（如 `openai:deepseek-flash`、`claude:sonnet`、`codex`）、`OPENAI_BASE_URL`、`OPENAI_API_KEY`；`HIRO_LLM=off` 只用规则和算法。桌面程序按设置里的模型自动传，缺省是 DeepSeek，没填 Key 时是 off。

培育 / 偶像之路的任务都可以加 `--plugins` 和 `--sources` 换用插件（只对这一局生效，覆盖 `HIRO_HOME/strategy.json`）：
`--plugins produce.ACTION_SELECT=uinet,exam=gnrpa`（决策点=插件 id，`exam.<hif|hajime|nia|tower>` 按模式），`--sources hook`（数据来源插件）。
配了却没装 / 不能用的插件，对应决策点用内置逻辑，任务照常开。

## 插件（只读，直接执行）

| 命令 | 返回 |
|---|---|
| `hiro plugins list` | 已装的插件（数据来源 / 育成 / 考试出牌）：id、版本、能接的页面、能不能用和原因；`HIRO_HOME/strategy.json` 每个决策点配了哪个插件、配置里的错误 |

插件只能交数据和出主意：不能直接点击、不能绕过安全拦截。每一步记录是哪个插件定的（事件 `source` 是 `plugin:<id@版本>`），每局报告里有插件一节；用过插件给的隐藏信息（画面上看不到的）的对局会单独标出来。写插件见 `docs/plugins.md`。

开局前先确认：游戏停在首页；没有别的设备上进行中的培育（那种情况开局确认页绝不按「開始する」，程序会停下来）。

## 日程模板（只读文件，直接执行）

| 命令 | 返回 |
|---|---|
| `hiro schedule show --mode <hif.qualify / hajime.pro / nia.master …> [--idol …] [--stamina N --p N]` | 这个模式（和这位偶像）每一天 / 每一周用哪个文件哪一层的哪条模板，规则直接执行还是交给 LLM 参考 |
| `hiro schedule check [--file …]` | 核对日程模板写得对不对；有问题返回失败并列出每一条 |
| `hiro schedule init` | 在 `HIRO_HOME` 建一份空的 `schedule-templates.json`（什么都不改）；已有就不动 |

日程模板只在选行动页的合法选项里挑，不合法交回内置规则，不能绕过安全拦截。写法见 `docs/schedule-templates.md`；用户想改日程时帮他写进 `HIRO_HOME/schedule-templates.json`，写完跑 `hiro schedule check`。

## 看进度、暂停、接手（直接执行）

| 命令 | 用途 |
|---|---|
| `hiro run tops-routes` | 本机主数据中有完整十关考试配置的 TOPS 路线。实际开放情况以游戏内入口为准 |
| `hiro run status` | 当前任务（`running` / `paused` / `takeover` / `stopping`）和最近 10 个任务；暂停或接管时须等 `pause_ready: true` 才已停稳 |
| `hiro run events [--job 编号] [--since N] [--follow]` | 任务事件：每一步的日志和结果。轮询时把上次最后一条的 `seq + 1` 作为 `--since`；`--follow` 一直跟到结束（每条事件一行） |
| `hiro run pause` | 暂停：主循环停在下一个检查点，不再点击 |
| `hiro job list [--limit N]` | 最近的任务（新的在前）：编号、种类、状态、出错原因。直接读 `HIRO_HOME/jobs`，服务没开也能用 |
| `hiro job show <编号> [--events N]` | 一个任务的详情：参数、状态、出错原因、最后 N 条事件、存了几张画面。排查出错先看它 |
| `hiro job frame <编号> [--which last\|文件名]` | 取一张画面（缺省最后一帧，没有就用实时画面），压成 ≤720 宽的 JPEG 存到 `HIRO_HOME/work/agent-frames/`，返回 `path`，直接打开看图 |
| `hiro job advise <编号>` / `hiro job fixes` | 常见失败对照表：按一个任务的出错原因和最后的事件查修复建议；`fixes` 列出整张表（`src/hiro/agent_fixes.py`） |
| `hiro report bundle <编号>` | 整理出错任务的材料给开发者：zip（密钥打码）写到 `HIRO_HOME/reports/`，返回固定格式的 issue 正文、群消息和预填的新建 issue 链接；不上传 |
| `hiro settings show` | 初星助手现在的设置（`settings.json`），密钥一律打码；`model_keys` 只说每家服务商有没有存 Key |
| `hiro skill list` / `hiro skill read <名字>` | 初星助手内置 agent 的 skill（`HIRO_HOME/agent/skills/`）：列名字和说明、读全文 |
| `hiro run takeover` | 请求接管；等任务确认检查点后再操作游戏 |
| `hiro run resume` | 继续：从当前画面重新判断在哪一页，接着打 |
| `hiro run report --job <编号>` | 一局的成绩摘要：每场考试分数、决策来源（规则 / 算法 / LLM）、LLM 次数、故障恢复次数。对局结束时事件流里也有一条 `report` |
| `hiro run review --job <编号>` | 生成复盘页（逐回合出牌和理由，带截图），返回本机 html 路径 |
| `hiro run stop` | 停止任务（不放弃培育，游戏停在原地，之后可以 `hif --command resume` 续跑） |
| `hiro game close [--what game\|emulator]` | 关游戏（缺省只关游戏）；有任务在跑时不关。桌面程序「跑完关游戏」开着时任务结束自动调用 |
| `hiro game preview` | 连接 scrcpy 实时预览（只读，桌面程序界面用；返回实时流地址与接管状态） |
| `hiro game screen` | 截一张游戏现在的画面（只读，不点），存到 `HIRO_HOME/work/screen/`，返回 `path` / `width` / `height`；有任务在跑时不截（任务自己会发实时画面）。桌面程序「游戏运行现状」页没任务时用 |
| `hiro service stop` | 关掉后台服务（正在跑的任务先停）；桌面程序关窗口时调用，平时不用 |

任务结束的事件是 `done`、`failed`（看前面几条 `log` 判断原因，转告使用者）或 `stopped`。

## 账号密码

| 命令 | 用途 |
|---|---|
| `hiro secret list` | 保存了哪些（只有名字，不显示值） |
| `hiro secret copy <名字>` | 复制到剪贴板（带敏感标记，45 秒后清空），用来粘贴进游戏登录框 |
| `hiro secret set <名字>` | 只给使用者用：值从标准输入读。不要替使用者填写 |
| `hiro secret delete <名字>` | 只给使用者用 |

游戏掉登录时：先 `hiro secret copy game-account` 粘贴进账号框，再 `hiro secret copy game-password` 粘贴进密码框。
报 `secret_missing` 时请使用者到设置 → 账号密码里填写。

## 游戏数据（模拟器主数据）

| 命令 | 用途 |
|---|---|
| `hiro data status` | 当前游戏数据版本（`commit`、`committed_at`）、数据目录、`game_db_ready`（主数据库是否就绪）、`mode`（`install` 安装版 / `repo` 开发环境 / `env` 自己设的目录） |
| `hiro data check [--cached]` | 有没有新版本：`update_available`、`plan`（`mode` 按表 / 整库、`changed_count` 变了几张表、`download_bytes`）、`can_update`、`blocked`（不能更新的原因）。不下载表数据 |
| `hiro data update [--commit <提交>] [--full]` | 只给使用者用（在设置页点「更新」）：只下载变了的表，校验后切换，失败时当前数据照常可用；每行一个进度 JSON，最后一行是信封 |

`blocked.code`：`job_running`（正在打局，打完再更新）、`needs_app`（这次数据要新版初星助手，先到设置 →「版本与更新」更新程序）、`dev_mode`（开发环境用 `fetch_master.py`）。
考试模拟报「日程依赖的主数据表变了」时，请使用者到设置 → 运行环境更新游戏数据。

## 其他

| 命令 | 用途 |
|---|---|
| `hiro tools` | 全部命令和参数 |
| `hiro doctor [--probe]` | 自检：每项 `ok`（true / false / null = 要用户自己确认）、`detail`、`next`。出问题先跑它；`--probe` 真的连一次游戏截图（只读） |
| `hiro confirm <id>` / `hiro cancel <id>` / `hiro pending list` | 待确认（见上） |
