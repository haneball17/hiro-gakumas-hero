# 初星助手插件市场：设计稿

> 12-07 用户批准（Ryugi `document/plugin-market`），并在批准时改了两处：**自建服务器、做完整市场**（挂在 gakumas.wiki 后端），
> **社区插件也可以拿 save 档**。本稿按这两处改写；服务器一节（第 5 节）是按 gakumas-bench 现有后端补的设计，
> 新定的点列在第 14 节「12-07 第 2 轮替你定的」。

## 1. 要做什么、为什么

在初星助手里加一个单独的「插件」tab，用法像 VS Code 的扩展页：搜索、看详情（评分、下载量）、一键安装、管理已装的。
插件由 gakumas.wiki 上的**插件市场**提供：作者用 GitHub 登录 gakumas.wiki、建插件、上传版本包，我们（管理员）审核通过才上架；
用户可以评分，服务器统计下载量。分两档：**官方**（管理员标的）和**社区**（第三方、审核过）。

真正想解决的是：出牌、育成、数据来源这类策略插件现在只能 pip install 进 .venv，普通用户装不了、换不了、也退不回。
这次把它们做成外部插件：任何语言写，作为独立进程运行，hiro 打局时按 JSON-RPC 问它要主意。
安装后的同意、更新、退回沿用现有外部插件那套（`app/extplugin`），只是包从市场下载、按 sha256 核对。

### 目标

- 用户不离开初星助手就能发现、安装、更新、卸载插件，包括策略插件；看得到评分和下载量。
- 作者在 gakumas.wiki 上自助建插件、上传新版本；审核通过自动上架、客户端能更新到。
- 策略插件装上后默认不接管任何决策点，用户在卡上按决策点手动打开。例外：随包的内置插件（GKMS 育成、独立考试引擎）不走这条：它们随初星助手发布，插件 tab 里显示成「内置」卡，开关在设置页；GKMS 装了就默认启用（用户 12-07 定方案 A）。
- 点击、页面判断、不花ジュエル / 不按破棄 / 不点タイトルへ 这些拦截仍然只在 hiro 里，插件绕不过。

### 不做

- 不做付费、评论区（只有 1–5 星评分）。
- 不往 .venv 里 pip 装任何东西；Python 入口点插件继续留给开发者本地用。
- 不做沙箱：插件以用户本人权限在本机运行，靠审核、提示和屏蔽名单防坑。
- 这次不把内置的 gakumas_engine 搬成市场插件（市场里标「内置」）。
- 不再按 GitHub topic 搜社区插件（被市场取代）；手填 owner/repo、从本机文件夹安装照旧保留，算「未上架」。

## 2. 已定的决策

- 做插件市场，分「官方」和「社区」两档（你定）。
- 每个插件一张卡：简介、作者、分类、最新版本、需要的初星助手版本、要申请的权限、评分、下载量；能搜索、按分类筛。
- 出牌、育成这类策略插件也进市场（你定）。
- 策略插件走外部进程 + JSON-RPC，不 pip 进 .venv（12-07 第 1 轮，你定）。
- 策略插件装上默认不接管，卡上按决策点手动打开（你定）。随包的内置插件（GKMS 育成、独立考试引擎）不走这条：它们随初星助手发布，插件 tab 里显示成「内置」卡，开关在设置页；GKMS 装了就默认启用（用户 12-07 定方案 A）。
- gakumas_engine 先不搬，市场里标「内置」（你定）。
- 形态像 VS Code 的扩展页：系统里单独的「插件」tab，顶部搜索框，下面分「市场 / 已安装」，点进插件看详情再安装（你定）。
- **自建服务器，做完整市场：作者注册（GitHub 登录）、上传插件包、我们审核后上架，用户评分、统计下载量，服务器存包（12-07 批准时，你定）。**
- **服务器放在 gakumas.wiki 后端（gakumas-bench server），复用它的 GitHub 登录和管理员（12-07，你定）。**
- **社区插件也可以拿 save 档（12-07 批准时，你定）。** save 档对所有来源一视同仁，由清单里的 trust 决定。
- 插件只出主意、交数据，拦截仍然只在 hiro 里（沿用 11-25 插件架构）。
- 第一批插件不预设：官方一开始只有内置 gakumas_engine；示例插件放仓库 examples/，可「从文件夹安装」。

## 3. 整体怎么串起来

```mermaid
flowchart LR
  subgraph WIKI[gakumas.wiki 后端]
    API[/api/plugins 目录 / 详情 / 下载/]
    UP[作者上传 / 管理员审核]
    ST[($DATA/plugins 包 + 元数据 + 评分 + 下载数)]
  end
  subgraph APP[初星助手 Go]
    MK[插件 tab：市场 / 已安装]
    MG[extplugin.Manager：安装 / 同意 / 更新 / 退回]
    SJ[(HIRO_HOME/strategy.json)]
    AJ[(HIRO_HOME/plugins/advisors.json)]
  end
  subgraph PY[hiro 运行时 Python]
    DS[plugins.get_by_id：新增 external 来源]
    PX[外部策略代理：考试 / 育成 / 数据来源]
    GT[GuardedAdvisor / plugin_gate 安全检查]
  end
  P[(插件进程)]
  UP --> ST --> API --> MK
  MK --> MG
  API -->|zip + sha256| MG
  MG -->|同意且启用的策略插件| AJ
  MK -->|决策点开关| SJ
  SJ --> DS
  AJ --> DS --> PX
  PX <-->|JSON-RPC stdin/stdout| P
  PX --> GT
```

同意、屏蔽、启用这些判断只在 Go 里做。Go 把「已同意、已启用、没被屏蔽、版本够」的策略插件写成 advisors.json，
Python 只读这一份。决策点开关写进现有的 strategy.json，按模式、按偶像覆盖那套规则不变。

## 4. 插件 tab（Go 界面）

草图 `html/plugin-market-tab`（方向稿）。布局、颜色、字号照 app/DESIGN.md，用现有 kit 件。

- 入口：新建内置插件（放在 app/extplugin 包内，直接用 Manager 的安装状态），ID 加进 builtinIDs。侧栏「页面」组一项「插件」，图标 kit.IcPuzzle，用 Page 拿 1180 宽布局。设置里原来的「插件」Nav 删掉，`OpenPanel("settings","plugins")` 的调用和测试改指新 tab。
- 标题栏：标题「插件」+ 两段切换「市场 / 已安装 · N」+ 右侧「x 点 x 分查过 · 刷新」。顺手抽一个 kit.Tabs。
- 左栏列表（约 440 宽）：搜索框（按名称、作者、简介、id 本地过滤）→ 分类小标签「全部 / 考试出牌 / 育成 / 数据来源 / 面板与工具」→ 列表，分「官方」「社区」两组。
- 每张卡：图标（没有用分类色块 + 名字首字）、名称、版本、标签（内置 / 官方 / 社区）、一行简介、作者、分类、★ 平均分（评分人数）、下载量；右侧按钮：安装 / 更新到 x / 已安装。
- 右栏详情：大图标、名称、标签、「作者 · ★ 4.6（23）· 下载 1.2k · 更新日期」、主按钮（安装 / 更新到 x / 已安装 + 停用 + 卸载）、「去 gakumas.wiki 评分」链接（评分要网页登录，桌面端不登录）；键值行：版本、分类、需要初星助手、插件 id；三栏「说明 / 权限与接管 / 版本」。
  - 说明：市场返回的 README（作者上传时附带，或从包里取），用 mygo 的 ui/markdown 渲染；图片只认绝对 https 地址。
  - 权限与接管：要申请的权限（acts、AI 工具、对话上下文、要运行的命令、网页面板、策略决策点、用隐藏信息）；策略插件再列「能接管的决策点」，每项一个开关（见第 7 节），没装时禁用。
  - 版本：审核通过的版本列表（版本号、日期、更新说明），以及现有的「跳过这个版本」「固定在当前版本」「退回 x」。
- 已安装栏：只列已装的（含 broken 的出错行），卡片沿用现在的 pluginCard；底部保留「从 GitHub 或文件夹安装」输入框，这样装的标「未上架」。
- 正在打局：沿用现有规则，安装、更新、退回、卸载、改开关都禁用，页首写「正在打局，打完再改」。
- 内置 gakumas_engine：官方组一张卡，标「内置」，没有安装 / 卸载；「权限与接管」写它接管考试出牌、开关在「设置 → 对局」并给「去设置」。不参与第 7 节开关和接管确认；strategy.json 里某模式明确配了插件，那个模式就用配的，卡上写出被盖掉的模式。
- 市场连不上时：显示上次缓存（HIRO_HOME/plugins/market.json），标题栏写「市场暂时连不上，显示的是 x 点的结果」；完全没缓存时只显示内置和已安装。

## 5. 市场服务器（gakumas.wiki 后端）

新代码放 gakumas-bench `server/plugins*.go`，复用 `auth.go` 的 GitHub 登录 / 网页会话 / 命令行令牌和 `isAdmin`。

### 5.1 存储（全是文件，同 store.go 的风格）

```
$DATA/plugins/<id>/plugin.json                 上架信息：{id, owner(用户名), name, description, category, homepage?, repo?,
                                                tier(official|community), created, blocked?: {reason, at}}
$DATA/plugins/<id>/versions/<ver>/plugin.json  作者上传的清单（同客户端 manifest，含 contributes / acts / uses_hidden）
$DATA/plugins/<id>/versions/<ver>/plugin.zip   包
$DATA/plugins/<id>/versions/<ver>/meta.json    {sha256, size, uploaded, notes(更新说明), readme, status(pending|approved|rejected),
                                                reviewer?, reviewed?, review_note?}
$DATA/plugins/<id>/ratings.json                {用户名: 1–5}
$DATA/plugins/<id>/downloads.json              {<ver>: 次数}（按下载请求计，同一 IP 同一版本 10 分钟内只算一次）
```

### 5.2 接口

| 方法 | 路径 | 谁 | 说明 |
|---|---|---|---|
| GET | /api/plugins | 公开 | 目录：已上架（至少一个 approved 版本、没被屏蔽）的插件，每项带最新 approved 版本的清单摘要（版本、需要的初星助手版本、权限、advisors、uses_hidden）、sha256、size、评分均值和人数、下载总数、tier；另附 `blocked: [{id, reason}]`。支持 ETag。 |
| GET | /api/plugins/{id} | 公开 | 详情：上面那些 + README + approved 版本列表（版本、日期、更新说明）。 |
| GET | /api/plugins/{id}/versions/{ver}/plugin.zip | 公开 | 下载（只给 approved），响应头带 `X-Plugin-SHA256`；计数。 |
| POST | /api/plugins | 登录 | 建插件 {id, name, description, category, homepage?, repo?}；id 规则同客户端（小写字母数字和 -，3–40），先到先得；owner = 当前用户。 |
| POST | /api/plugins/{id}/versions | owner | multipart：plugin.json + plugin.zip + notes + readme?；校验（5.3）后存成 pending。同一版本号已 approved 的不能覆盖。 |
| GET | /api/me/plugins | 登录 | 我的插件和各版本审核状态。 |
| POST | /api/plugins/{id}/rating | 登录 | {stars: 1–5}，一人一票可改；作者不能给自己评。 |
| GET | /api/admin/plugins/pending | 管理员 | 待审版本队列。 |
| POST | /api/admin/plugins/{id}/versions/{ver}/review | 管理员 | {approve: bool, note}。 |
| POST | /api/admin/plugins/{id} | 管理员 | {tier?, blocked?: {reason} \| null}：标官方 / 屏蔽 / 解除。 |

命令行令牌（kind=cli）也能调作者接口，作者可以在自己的 Release 工作流里自动上传。

### 5.3 上传校验

- 包 ≤ 50 MB；zip 里不能有绝对路径、`..`、符号链接；必须有 plugin.json 且与上传的那份一致（id、version）。
- 清单：id 等于 URL 里的 id；version 是 semver；`min_app` 合法；category 在四类里；`contributes.advisors` 的 kind / modes / pages 用和客户端同一份允许列表（服务器带一份 JSON，和 hiro 的 PRODUCE_PAGES / FIELD_CATALOG 对齐；不对的直接拒）。
- 服务器算 sha256 存进 meta；审核员在审核页能看清单 diff（和上一 approved 版本比：权限、advisors、uses_hidden 变化）和下载包。

### 5.4 网页（gakumas.wiki 前端）

- `/plugins` 市场列表、`/plugins/<id>` 详情（评分在这里打）。
- `/me/plugins` 作者页：建插件、上传版本、看审核状态和退回原因。
- `/admin/plugins` 审核页（管理员）：待审队列、清单 diff、通过 / 退回 + 备注、标官方、屏蔽。

### 5.5 上线

服务器代码合进 gakumas-bench develop 后，**部署到 gakumas.wiki 前先问用户**（上线是对外可见的变化）。客户端的市场地址缺省 `https://gakumas.wiki/api/plugins`，`HIRO_MARKET_API` 可改（测试用假服务器）。

## 6. plugin.json 新增的字段

| 字段 | 说明 | 变了要不要重新同意 |
|---|---|---|
| description | 一句话简介；没写用市场里的 | 不用 |
| author | 作者显示名；没写用市场 owner | 不用 |
| category | exam / produce / source / tools | 不用 |
| contributes.advisors | 策略插件声明能接管的决策点 | 要：新增种类或决策点时重新同意 |
| uses_hidden | 会用画面上看不到的信息（存档、种子等） | 要 |

```json
"contributes": {
  "advisors": [
    {"kind": "exam_advisor", "modes": ["hif", "hajime", "nia"]},
    {"kind": "produce_advisor", "modes": ["hif"], "pages": ["ACTION_SELECT", "SELECT_CARD"]},
    {"kind": "observation_source", "trust": "save", "pages": ["HIF_EXAM"]}
  ]
}
```

- 每种 kind 一个插件最多一项；hiro 里的插件 id 就是插件自己的 id，strategy.json 里直接写它。
- uses_hidden：市场卡和权限里写「用隐藏信息：这类对局会单独标记、战绩单列」；用它打的对局一律打 uses_hidden（8.2）。
- modes 取 hif / hajime / nia / tower；pages 必须在 hiro.strategy.PRODUCE_PAGES / FIELD_CATALOG 里，装的时候校验（服务器上传时也校验）。
- trust 可以写 save / screen / infer，**所有来源都照写的用**（12-07 你定，取代原稿「社区不能拿 save」）；卡上照写「这个插件的读数当真值、压过画面」。
- command 里可以写 `${HIRO_PYTHON}`，指 hiro 自己的 Python（HIRO_HOME/src/.venv 那个）；插件不能往这个环境里装东西。Go 和 Python 起进程用同一套展开；同意里记展开前的原文。
- Approval 加 Advisors / UsesHidden，Covers 和 UpdateInfo 加对应比较；权限变化列表写「新增接管：育成 · 相談」。

## 7. 决策点开关

- 粒度「种类 × 模式」，育成再细到页面：如「考试出牌 · H.I.F」「育成 · 选行动 · H.I.F」「数据来源」。
- 打开时写 HIRO_HOME/strategy.json：考试写 `exam.<模式>`，育成写 `produce.<模式>` 里的页面，数据来源加进 `sources`。关闭时只删值等于这个插件 id 的键。Go 第一次写这个文件前备份成 strategy.json.bak；读不出来的文件不覆盖、开关禁用并说明原因；其余键原样保留。
- 已被别的插件接管时，打开前确认「现在由 X 接管，打开会换成 Y」。
- 按偶像覆盖（idols.*）不进界面；读到偶像层有覆盖时开关旁写「部分偶像另有设置」。
- 卸载、停用、被屏蔽的插件，开关写进去的键保留但不生效：hiro 开局检查，用不了回内置并在任务事件里写原因。卸载时问「要不要一起去掉它在 strategy.json 里的设置」。

## 8. hiro 运行时怎么接

### 8.1 发现

- Go 在安装、同意、停用、屏蔽、更新、启动时重写 HIRO_HOME/plugins/advisors.json：每个能用的策略插件一项，含 id、version、dir、command、advisors、trust、uses_hidden、source（market-official / market-community / local / github）。
- `hiro.plugins.get_by_id / available` 在入口点之后加第三个来源 external，读这份文件生成代理；代理 `__init__` 只记配置不起进程。同 id 冲突时入口点优先，plugins list 写警告。
- plugins.json 记录加 `origin: external` 和来源。

### 8.2 进程与协议

stdin / stdout 一行一条 JSON-RPC 2.0，带请求 id；`HIRO_PLUGIN_ROLE=advisor`。

| 方法 | 参数 | 返回 |
|---|---|---|
| initialize | {role, contracts: "1.3", hiro_version} | {ok: true, notify?: [...]}；10 秒内不回算启动失败 |
| exam.round_start / exam.decide / exam.round_end | {round_no, context} / {state, memory, previews, legal} / {result} | exam.decide 回 {pick, reason?, hidden?}（pick 是 legal 的下标）或 null |
| exam.executed / exam.not_executed（通知） | {pick} / {pick, reason} | 不回；插件在 initialize 里声明 notify 才发 |
| produce.begin / produce.decide / produce.end | {context} / {page, state, n_options, kw} / {result} | produce.decide 回 Decision 字典（可带 hidden）或 null |
| source.start / source.read / source.stop | {context} / {page, frame_t, state} / 无 | source.read 回 {t, fields, meta, hidden} 或 null |
| shutdown | 无 | 之后 2 秒不退就杀 |

- 考试出牌回 legal 下标（JSON 往返后动作参数类型会变）；越界算非法。
- 隐藏信息：声明了 uses_hidden 的插件只要这段定过一步就打 uses_hidden；回复带 hidden 的记进 plugins.json 的 hidden_fields；没声明却回了 hidden 照样打标记并在任务事件里写明。
- 序列化：GameState、Action、Decision、Preview 已有 to_dict；考试局面 BattleState 补一个只含公开字段的 to_dict，写进 docs/contracts.md。context 只传可序列化部分。
- 启动：第一次真用到时才起；工作目录是插件目录；环境只带 HIRO_HOME、HIRO_PLUGIN_ID、HIRO_PLUGIN_DATA、HIRO_PLUGIN_ROLE，去掉名字含 KEY / SECRET / TOKEN / PASSWORD 的变量；stderr 写到 trace 目录 `plugin-<id>.log`；Windows 用 CREATE_NO_WINDOW 并能杀整个进程树。
- 超时：exam.decide 30 秒、produce.decide 60 秒、source.read 1 秒，strategy.json 的 timeouts 能改；顺带修掉考试路径不看 timeouts 的缺口。超时杀进程、这一步交回内置。
- 重启：一段对局里最多起两次，再挂就不用它，全交回内置并记错。
- 安全检查不变：GuardedAdvisor、plugin_gate.ALLOWED_KINDS、_invalid_decision；数据来源过 0.5 秒新鲜度、FIELD_CATALOG 过滤和画面互验。

## 9. 给插件作者的东西

- docs/plugins.md 加「上架到插件市场」：在 gakumas.wiki 建插件、上传版本（网页或命令行令牌）、审核规则、category / advisors 写法、JSON-RPC 方法、超时和重启、本地从文件夹装来测。
- examples/ 加一个 Python 外部策略插件示例（考试出牌：总是选第一个合法动作 + 育成某一页），可「从文件夹安装」跑通；附一个上传到市场的 Release 工作流示例。

## 10. 分几次合

1. **服务器 API**（gakumas-bench）：5.1 存储、5.2 全部接口、5.3 校验、评分、下载计数；Go 单测。
2. **服务器网页**（gakumas-bench）：/plugins、/plugins/<id>、/me/plugins、/admin/plugins。合进 develop，**部署上线前问用户**。
3. **客户端插件 tab**（hiro-gakumas-hero）：新 tab、kit.Tabs、市场目录（HIRO_MARKET_API、缓存、ETag、连不上的降级）、从市场安装（下载 + sha256 核对 + 现有安装流程）、市场插件的更新检查、详情（README、评分、下载量、权限、版本）、搬走旧入口。面板类插件已能从市场装。
4. **客户端策略插件管理**：plugin.json 新字段与校验、Approval.Advisors / UsesHidden、权限变化提示、advisors.json、决策点开关写 strategy.json。
5. **hiro 运行时**：external 来源、三种代理、进程管理、BattleState.to_dict、考试超时、示例插件、文档。
6. **端到端**：假市场服务器（HIRO_MARKET_API）装示例插件 → 同意 → 打开「考试出牌 · H.I.F」→ trace 回放跑一段考试，确认决策来自插件、超时 / 杀进程能回退；服务器上线后在真机上打一局只开示例插件的考试（占用游戏前先问）。

## 11. 怎么验

- 服务器：Go 单测覆盖建插件 / 上传 / 校验拒收（路径穿越、超大、清单不一致、错页面）/ 审核 / 屏蔽 / 目录只含 approved / 下载计数去重 / 评分（作者不能自评）/ 权限（非 owner 不能传、非管理员不能审）。
- 客户端 Go：ui.NewTester 测市场页列表、搜索、分类、详情、安装中 / 打局中禁用、屏蔽、连不上降级；假市场服务测目录、ETag、sha256 不符拒装；strategy.json 写入只动目标键；advisors.json 只含同意且启用的。
- Python：假插件脚本测三种代理的正常、null、越界、超时、崩溃后重启一次、第二次放弃；plugins list 不起进程；BattleState.to_dict 往返。
- 界面交付时按 ryugi:verifying-ui 出验证页，挂到 ycy。

## 12. 留给实现者的

- README 相对路径图片：只渲染绝对 https 地址，其余只显示 alt 文字。
- 侧栏「插件」角标：Nav 不支持就只在「已安装 · N」旁提示。
- 进程树的杀法（Windows Job Object 还是 taskkill /T）。
- 网页的具体排版照 gakumas-bench DESIGN.md。

## 13. 用到的草图和文档

- Ryugi `document/plugin-market`（digital-hiro-oss 主目录 .artideck）：第 1 轮 7 题和 12-07 批准时的两条批注。
- 草图 `html/plugin-market-tab`：插件 tab 布局方向。
- 调研笔记：digital-hiro/.temp/plugin-market-20261207/go-app.md、python-runtime.md。

## 14. 替你定的

第 1 轮（已批准）：被屏蔽的已装插件直接停用（不自动删）；按偶像的开关不进界面；每个插件每种策略最多一项、hiro 里的 id 就是插件 id；
考试出牌插件回 legal 下标；示例插件放 examples/；提供 `${HIRO_PYTHON}`；考试协议现在就带执行通知和隐藏信息申报；
内置独立考试引擎不进决策点开关。（原「社区不能拿 save」已按你的批注取消。）

12-07 第 2 轮（完整市场，新定，看着不对直接说）：

- 作者账号复用 gakumas.wiki 的 GitHub 登录；插件 id 先到先得，owner 是建它的人；命令行令牌也能上传。
- **所有版本都要管理员审核通过才上架**；已上架插件的新版本同样要审，审核页看清单 diff。
- 去掉 GitHub topic 搜索；「从 GitHub / 文件夹安装」保留，标「未上架」。
- 评分 1–5 星、一人一票可改、作者不能自评，只在网页上打（桌面端不登录）；下载量按下载请求计，同 IP 同版本 10 分钟内只算一次。
- 包 ≤ 50 MB，存 ycy 的 $DATA/plugins（R2 迁移另说）；客户端按目录里的 sha256 核对。
- 官方 / 社区由管理员标；屏蔽由管理员在服务器上做（不再靠本仓库 official.json；本仓库那份只留内置项，作离线兜底）。
- 拆 6 步合（第 10 节），服务器部署上线前问你。
