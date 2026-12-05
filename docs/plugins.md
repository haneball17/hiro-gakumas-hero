# 写 hiro 插件

hiro 的运行时有五个地方可以换成你自己的实现，主循环不用改。设计见 `docs/ryugi/specs/2026-11-25-strategy-plugins-design.md`，能跑的例子在 `examples/plugins/hiro_example_plugins/`。

| 种类 | 回答什么 | 接口（`hiro.plugins`） | 怎么选用 |
|---|---|---|---|
| `observation_source` | 不看画面也能拿到的游戏数据（hook、存档…） | `ObservationSource` | `strategy.json` 的 `sources`（只能按 id 取用，没有环境变量） |
| `produce_advisor` | 育成某几页怎么选 | `ProduceAdvisor` | `strategy.json` 的 `produce.<页面>`（只能按 id 取用，没有环境变量） |
| `exam_advisor` | 考试每一步怎么出牌 | `ExamAdvisor` | `strategy.json` 的 `exam` / `exam.<模式>`；没配时照旧 `HIRO_EXAM_ADVISOR` |
| `exam_state_source` | 考试局面从哪来 | `ExamStateSource` | `HIRO_EXAM_STATE_SOURCE`；配了数据来源时自动包一层转接 |
| `asset_source` | 素材和主数据从哪来 | `AssetSource` | `HIRO_ASSET_SOURCE` |

插件只能**交数据**（数据来源）和**出主意**（`Decision`）。点击、页面判断、安全拦截（不花ジュエル、不按破棄、不点タイトルへ）都在 hiro 里，插件碰不到也绕不过。

## 1. 写一个类

每个插件类带三个属性：`id`（不能叫 `builtin`）、`version`、`contracts`（认的契约主版本，现在是 `"1"`；和 `hiro.contracts.VERSION` 的第一段对不上就不加载）。

**育成插件**：

```python
class MyAdvisor:
    id = "uinet_produce"
    version = "0.1"
    contracts = "1"
    pages = frozenset({"ACTION_SELECT", "SELECT_CARD"})  # 只接这几页

    def begin(self, context): ...  # 每段第一次用到时调，内容见下
    def decide(self, page, state, *, n_options, kw):
        return None  # 不管 → 交回内置决策器；否则返回 hiro.contracts.Decision

    def end(self, result): ...  # 进程结束时调，result 见下
```

- `begin(context)` 拿到：`mode`（培育 id）、`family`（hif / hajime / nia）、`difficulty`（regular / pro / master / legend，H.I.F 是 selection / finals）、`idol`、`profile`、`main_attr`、`formation_plan`（开局编成方案的副本，没用方案时 `None`）、`guides`（偶像卡攻略包概况：`enabled`、`dir`、`packs`（模式 → 包名）、`pack`（这一局模式的包名）；条目本身用 `hiro.brain.guides.entries(模式)` / `lookup()` 取）、`trace_dir`、`options`（`strategy.json` 里按「全局 → 模式 → 角色 → 精确偶像卡」合并后的该插件参数字典副本，没配时为 `{}`）。认不出的培育 id，`family` / `difficulty` 是 `None`。
- `begin` 抛异常：记一次错，这个插件之后的页面都交回内置，不再调它的 `decide` / `end`。
- `end(result)` 的 `result` 是本进程这一段攒下的结果：`trace_dir`、`final_page`（最后停在哪一页）、`results`（每次看到的结算页读数，按先后排，画面读到的和数据来源插件补读 / 覆盖的字段并在同一条里，和游戏状态里采用的一致：每个键是最后采用的值；`page` 是 `HIF_EXAM_RESULT` / `HIF_FINALS_RANKING`，其余是读到的字段，如 `exam_no`、`score`、`rank`、`passed`；整张排行榜 `entries` 不放）、`last_result`（`results` 的最后一条，没有为 `None`）。续跑的上一段不在里面，要的话去那一段的 trace。

- `state` 是 `hiro.contracts.GameState` 的**副本**（改它不影响主循环）；`state.hidden` 里是数据来源给的、画面上看不到的信息，和页面字段一样只管当前页，换页就清空（要跨页留着自己存）。
- 返回的 `Decision` 要过三道检查，任何一道不过都交回内置决策器，并在这一步的 `warnings` 里写明原因：
  1. 动作类型在这一页的白名单里（`hiro.brain.plugin_gate.ALLOWED_KINDS`）；
  2. 序号不越界等（`ProduceDeciders` 的 `_invalid_decision`）；
  3. 单步超时（默认 60 秒，`strategy.json` 的 `timeouts` 按插件改）；上一步还没返回时这一步直接算超时，不会叠线程。
  格式不对（`action` 不是 `Action`、参数类型错）也算不合法。
- `Decision.source` 不在 `hiro.contracts.decision.SOURCES` 里时记成 `plugin`。
- 内置决策器自己的本局状态（已拿的必拿卡、相談次数…）不会因为你接管了某页而更新，插件要自己管。

**数据来源插件**：

```python
from hiro.plugins import SourceRead


class Hook:
    id = "gkms_hook"
    version = "0.1"
    contracts = "1"
    trust = "save"  # save / screen / infer：和画面冲突时谁赢
    pages = frozenset({"ACTION_SELECT", "HIF_EXAM"})  # None = 全部页面

    def start(self, context): ...
    def read(self, page, frame_t, state):
        return SourceRead(t=..., fields={...}, hidden={...})  # 或 None

    def stop(self): ...
```

- `t` 是跑 hiro 那台机器的本机时间（epoch 秒）；和截图时间差超过 0.5 秒（不管早晚）就不用。
- `fields` 的键必须登记在 `hiro.contracts.FIELD_CATALOG[页面]`，其余的丢掉；画面看不到的东西放 `hidden`。
- `trust` 高于 `screen` 时以插件为准；不高于时，画面这一帧读到的字段保留，插件只补没读到的。值不同会在 trace 里记一条冲突。
- `trust` 是 `screen` / `infer` 的观测和画面读数一样过互验、读错拦截；`save` 档和存档一样当真值。获得弹窗之类的事件只由画面那份发，插件观测不重复发。
- `read` 每帧同步调用，默认超时 1 秒（`timeouts` 里按插件改）；`state` 同样是副本。`start` 抛异常：记一次错，之后不再问这个来源，也不调它的 `stop`。
- 页面始终由画面判断：插件说在 A 页、画面在 B 页时，插件这次的数据不用。
- **只要收过非空的 `hidden`，这一段对局就会打上 `uses_hidden`**：报告标题写明「用了隐藏信息」，战绩要单独统计，不要和只看画面的对局放在一起比。
- 考试循环通过转接层（`hiro.defaults.exam_bridge.ObservationExamStateSource`）用同样的规则问你的插件，`hidden` 进 `BattleState.hidden`。手牌、饮料可以给完整的 `CardView` / `DrinkView` 字典，也可以只给 `{card_id, upgrade, available, slot}` / `{drink_id}`，框架按主数据补全（和画面识别同一条路）。
  手牌来自插件时，出牌按卡 id 对到屏幕位置，插件的手牌顺序和屏幕不同也不会点错；某格认不出就留占位，一张都认不出就不用插件的手牌。只有体力、分数这类数值来自存档级插件、手牌还是画面的，出牌照画面顺序点，不按卡 id 找位置（局面可信度仍记「存档」）。原来的局面来源（私有存档插件）按存档顺序给手牌的，这个规则照旧保留，数据来源插件只补数值也不会改掉它。

## 2. 注册

在你的包的 `pyproject.toml` 里写入口点，名字是 `<种类>.<id>`，然后装进 hiro 用的 venv（`pip install -e <你的包>`）：

```toml
[project.entry-points."hiro_gakumas.plugins"]
"produce_advisor.uinet_produce" = "my_pkg.produce:MyAdvisor"
"observation_source.gkms_hook" = "my_pkg.hook:Hook"
```

`hiro plugins list` 能看到装了什么、能不能用、为什么不能用。注意：`plugins list`、`hiro doctor` 和每局开局的资源清单，都要把已装的插件实例化一次才知道能不能用，所以插件的 `__init__` 要尽量轻（别在里面连设备、读大文件、起线程）。

## 3. 选用：strategy.json

放在 `HIRO_HOME/strategy.json`（初星助手开局时会把它和本局参数合成一份放进任务目录，设 `HIRO_STRATEGY_FILE`）；直接跑 `run_hif` / `play_game` 时自己设 `HIRO_STRATEGY_FILE`。

```json
{
  "version": 1,
  "sources": ["gkms_hook"],
  "exam": "gnrpa_pro",
  "exam.tower": "builtin",
  "produce": {"ACTION_SELECT": "uinet_produce", "SELECT_CARD": "uinet_produce"},
  "produce.hif": {"SELECT_CARD": "hif_card_picker", "CONSULT": "builtin"},
  "options": {
    "gnrpa_pro": {"budget_ms": 1200},
    "hif_card_picker": {"style": "aggressive", "ban_cards": ["p_card-00-men-0_012"]}
  },
  "options.hif": {
    "gnrpa_pro": {"budget_ms": 1800}
  },
  "idols": {
    "shro": {
      "produce.hif": {"SELECT_CARD": "hiro_picker"},
      "options": {"hiro_picker": {"prefer_review": true}}
    },
    "i_card-shro-3-007": {
      "exam.hif": "gakumas_engine",
      "options": {"gakumas_engine": {"budget_ms": 2000}}
    }
  },
  "timeouts": {"uinet_produce": 30}
}
```

- **按模式与按偶像分流**：
  - `exam.<模式>`、`produce.<模式>`、`options.<模式>` 按模式覆盖（`hif` / `hajime` / `nia` / `tower`）。
  - `idols.<偶像>` 按偶像覆盖，既支持精确偶像卡 id（如 `i_card-shro-3-007`，写皮肤 id `i_card-skin-…` 也会自动规范化），也支持角色短码（如 `shro`、`fktn`）。
  - 查找优先级由细到粗：**精确偶像卡 + 模式 > 精确偶像卡 > 角色短码 + 模式 > 角色短码 > 全局 + 模式 > 全局**；任意一层写 `"builtin"` 都能盖掉外层并退回内置逻辑。
- **插件参数透传（`options`）**：按「全局 → 模式 → 角色 → 精确偶像卡」由粗到细逐层合并，以 `context["options"]` 传进育成插件 `begin(context)`、考试插件 `on_round_start(round_no, context)` 和数据来源 `start(context)`（均为副本，没配时 `{}`）。例如内置外部插件 `gakumas_engine` 支持通过 `options.gakumas_engine` 覆盖 `budget_ms` / `threads` / `mode`。
- 没写的决策点、写 `builtin` 的、配了但没装 / 不能用的，都用内置逻辑，开局照常；配置问题在开局时写进任务事件。
- 出招插件出错、返回的动作不在合法动作里时，这一步交给原来的出招，计入出错。`on_round_start` 抛异常时，这一场剩下的步骤都交给原来的出招，下一场开局再试。
- 「定几步」按动作真的在游戏里生效来计：决策帧过时没点、画面对不上、牌没打出去、点了画面没变的步骤作废，不算插件定的；只是补点了停在选中态的 SELECT、或再点超限被取消选中（本回合禁用）的也不算。
- 单局覆盖：`hiro run start hif … --plugins produce.ACTION_SELECT=uinet_produce,produce.hif.SELECT_CARD=hif_card_picker,exam.hif=gakumas_engine,options.gakumas_engine.budget_ms=1500,idols.shro.exam=gnrpa_pro --sources gkms_hook`。
- 育成决策点就是 `ProduceDeciders.decide` 分派表里的页面名，清单在 `hiro.strategy.PRODUCE_PAGES`。

## 4. 看效果

- 每一步：trace 里 `decision.plugin` 是「插件 id@版本」；初星助手对局卡上的来源标签显示「插件 id」。
- 没装插件、没配 `strategy.json` 时，trace 和每局报告里不会多出 `by` / `trust` / `hidden` / `plugin` / `plugins` / `uses_hidden` 这些字段，和插件架构之前一样。
- 每一段：trace 目录的 `plugins.json`（对应表、每个决策点定了几步 / 交回几步 / 出错几步、加载警告、`uses_hidden`）；`python -m hiro.loop.report <trace>` 的报告里有插件一节。
- 自检：`hiro doctor` 在配了 `strategy.json` 时核对里面的插件都能用。

## 5. 发布插件（初星助手的外部插件）

上面四节说的是 Python 插件（跟着 `.venv` 走）。初星助手还有一种**外部插件**：一个目录，根上一份 `plugin.json`，
程序用任何语言写，初星助手按 `command` 起它，走 stdin / stdout 的 JSON-RPC（协议见 `docs/ryugi/specs/2026-11-24-hiro-console-native-chat-first-design.md` §5.4）。
用户在设置 →「管理插件」里装：填本机文件夹，或者填 GitHub 仓库 `owner/repo`。从 GitHub 装的插件，初星助手每天查一次有没有新版本，
有就在管理插件页提示，用户点了才更新（不自动装）。

### 清单里和发布有关的字段

```json
{
  "id": "hello",
  "name": "你好插件",
  "version": "0.2.0",
  "command": ["python3", "main.py"],
  "requires": {"hiro": ">=0.1.1"},
  "acts": ["run start daily"],
  "contributes": {"panels": [{"route": "", "title": "你好", "kind": "native"}]}
}
```

- `version` 用语义化版本（`1.2.3`、`1.2.3-rc.1`），和 Release 标签一致（标签写 `v1.2.3`）。
- `requires.hiro`（可选）是要求的初星助手版本，写法 `>=0.1.1`，几条用空格或逗号连起来都要满足（`>=0.1.0 <0.3.0`）。
  本机不满足时装不上、不提示更新，已经装着的不启用，管理插件页写「需要初星助手 ≥ 0.1.1，现在是 0.1.0」。预发布版本比正式版小：`0.1.1-rc.14` 不满足 `>=0.1.1`。
- 用户同意的范围是 `acts`、给不给 AI 工具、给不给对话上下文、`command`、网页面板（`kind: web` 的 `route` 和 `file`）。
  新版本这几样有变化，更新后先不启用，等用户重新同意；没变就直接启用。

### 插件自己的数据

插件进程的环境里有 `HIRO_PLUGIN_DATA`（`HIRO_HOME/plugin-data/<id>`，启动前建好）。设置、缓存、下载的东西都写这里：
更新、退回上一版都不动它，卸载时会问用户要不要一起删。

插件进程的工作目录是插件目录本身。以前用相对路径把设置写在自己目录里的插件，更新时初星助手会把旧目录里「不是旧包带来的、新包里也没有」的文件搬到新目录
（新包里有的同名文件以新包为准），退回上一版时反过来搬；新写的插件请直接用 `HIRO_PLUGIN_DATA`。

### Release 里放什么

| 资源 | 内容 |
|---|---|
| `plugin.json` | 和包里那份一模一样；检查新版本时只下这一份 |
| `plugin.zip` | 插件目录打成的 zip，`plugin.json` 在 zip 的根上 |
| `plugin-<系统>-<架构>.zip`（可选） | 带编译好的程序、各平台不同时用：`plugin-darwin-arm64.zip`、`plugin-windows-amd64.zip`……（Go 的 `GOOS-GOARCH` 写法）。有本机对应的就用它，没有用 `plugin.zip` |
| `SHA256SUMS.txt`（可选） | `sha256sum` 的格式；资源没有 `digest` 时用它校验 |

- 只用脚本写的插件（用户机器上要有对应的运行环境，比如 Python）只发 `plugin.zip` 就行。带二进制的按平台各发一个包；
  各平台包里的 `plugin.json` 除了 `command` 以外必须和单独那份一样，不一样就装不上。
- 下载的包按 GitHub 给资源算的 `digest`（SHA256）校验，没有 `digest` 就看 `SHA256SUMS.txt`，两样都没有就拒绝安装。
  这只防下载损坏，不防仓库被别人拿走；装之前界面照样提醒「外部插件以你本人的权限在本地运行」。
  只按 `SHA256SUMS.txt` 核对的（校验值和包从同一处下载），装好、更新好的提示里会说一声。
- 下载只走 GitHub 的 https 地址（`github.com`、`api.github.com`、`*.githubusercontent.com`），跳转跳去别的网站或降成 http 就不下载。
- `plugin.json` 的 `version` 只能用字母、数字和 `.` `-` `+`（会拼进目录名），带 `/`、`\`、`:`、`..` 的装不上。
- zip 里不能有绝对路径、`..`、符号链接；可执行位会保留。
- 预发布版本在 GitHub 上标成预发布（Pre-release）。用户装的时候勾了「包含预发布版本」，或者在卡片上点了「接收预发布版本」，才会装到 / 提示预发布。
  草稿（Draft）不会被装。

### 用 GitHub Actions 自动发

推一个 `v*` 标签就打包、上传。下面这份假设插件文件在仓库的 `plugin/` 目录里，只用脚本、不分平台：

```yaml
# .github/workflows/release.yml
name: 发布插件
on:
  push:
    tags: ["v*"]
permissions:
  contents: write
jobs:
  release:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - name: 核对版本号和标签
        run: |
          want="${GITHUB_REF_NAME#v}"
          got="$(jq -r .version plugin/plugin.json)"
          if [ "$want" != "$got" ]; then
            echo "plugin.json 的 version 是 $got，标签是 $GITHUB_REF_NAME"
            exit 1
          fi
      - name: 打包
        run: |
          mkdir -p dist
          cp plugin/plugin.json dist/plugin.json
          (cd plugin && zip -r -X ../dist/plugin.zip .)
          (cd dist && sha256sum plugin.json plugin.zip > SHA256SUMS.txt)
      - name: 发布
        env:
          GH_TOKEN: ${{ github.token }}
        run: |
          flags=()
          case "$GITHUB_REF_NAME" in *-*) flags+=(--prerelease) ;; esac
          gh release create "$GITHUB_REF_NAME" dist/plugin.json dist/plugin.zip dist/SHA256SUMS.txt \
            --title "$GITHUB_REF_NAME" --generate-notes "${flags[@]}"
```

带编译好的程序时，在「打包」这一步按平台各编一次、各打一个 `plugin-<系统>-<架构>.zip`（每个包里的 `plugin.json` 只改 `command`，比如 `["bin/hello"]` / `["bin/hello.exe"]`），
一起传上去；单独那份 `plugin.json` 的 `command` 写哪个都行，检查更新时不看它。Release 正文就是管理插件页上显示的更新说明（当纯文字显示，太长会截断）。

### 用户那边看到什么

- 管理插件页每张卡写来源（「GitHub owner/repo」或「本机文件夹」）。有新版本时写「有新版本 x」、更新说明和权限变化，按钮有「更新到 x」「跳过这个版本」「固定在当前版本」。
- 更新前留一份旧版本（`HIRO_HOME/plugins/.backup/<id>-<旧版本>`，只留最近一个：新版本换进来以后才删更早的那份），卡片上给「退回 x」；退回以后那个新版本记成跳过，不再提示。
  换目录到一半程序被关掉、插件目录不见了的，下次启动时自动把备份放回去，管理插件页上会提示。
- 有局在跑（或点了开始、局还没起来）时不能安装、更新、退回、卸载插件。
- 从 GitHub 或别的文件夹装的插件 id 和已装的一样时，先问要不要覆盖（写出被覆盖的版本和来源），`plugin-data/<id>` 里的数据留不留由用户选。
  从同一个文件夹重装不问。
- 每天自动查一次更新；有插件没查到（断网、GitHub 限流）时，上次查到的新版本提示留着，过半小时到一小时再查。
- 来源记录在 `HIRO_HOME/plugins/sources.json`，检查结果和上次检查时间在 `HIRO_HOME/plugins/updates.json`。
- 本地测试发布流程时，可以把环境变量 `HIRO_GITHUB_API` 指到自己起的假服务（缺省 `https://api.github.com`），下载地址用 Release 资源里给的 `browser_download_url`。
- 官方插件清单在仓库的 `plugins/official.json`（现在是空的，空的时候管理插件页不出「官方」一组）。
