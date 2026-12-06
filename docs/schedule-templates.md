# 日程模板：自己定每一天 / 每一周做什么

选行动页（课程、授業、外出、差し入れ、相談、特別指導、休息、活動支給、営業）选哪一项，程序原来是这样定的：

- H.I.F：内置もりし的选拔 / 本战模板（差し入れ / 外出 / 相談 / 特別指導 直接按模板，课程 / 授業交给 LLM 挑属性），其余按规则和 LLM；
- 初 / N.I.A：按 `hiro/brain/hajime_nia.py` 的社区规则策略表，不调 LLM。

日程模板让你用一份 JSON 改掉其中任意几步，可以按模式、难度、培育方针、角色、具体偶像卡分别写，也可以发给别人用。
**不写模板时行为和原来完全一样**（内置模板只是从代码搬进了 `src/hiro/defaults/schedule_templates.json`）。

## 放在哪里

| 位置 | 说明 |
|---|---|
| `src/hiro/defaults/schedule_templates.json` | 内置模板（H.I.F もりし模板 + 外出线 `outing_hp_line` = 21）。不要改它，用下面两种方式覆盖 |
| `HIRO_HOME/schedule-templates.json` | 你的模板，有就用。初星助手开的局自动读（任务带着 `HIRO_HOME`）。`hiro schedule init` 建一份空的 |
| 环境变量 `HIRO_SCHEDULE_TEMPLATES` | 指定模板文件，设了就不读上一行的文件。多个文件用系统路径分隔符连起来（macOS `:`、Windows `;`），后面的盖前面的，方便「别人分享的 + 自己的微调」叠着用。写 `off` = 只用内置 |

`HIRO_HOME` 缺省是 macOS `~/Library/Application Support/hiro-console`、Windows `%APPDATA%\hiro-console`。

## 一份最小的模板

```json
{
  "version": 1,
  "name": "广：H.I.F 选拔第 3 天上 Da 课",
  "author": "你的名字",
  "modes": {
    "hif.qualify": {"steps": {"3": "training:Da:sp"}}
  }
}
```

完整例子（各种写法都有）：[examples/schedule-templates/example.json](../examples/schedule-templates/example.json)。

## 结构

```text
{
  "version": 1,                       必须是 1
  "name" / "author" / "description",  给人看的
  "params": {"outing_hp_line": 21},   条件里可以用 "$outing_hp_line" 引用
  "modes":  {模式: 模式块},            对所有偶像生效
  "plans":  {"sense|logic|anomaly": {"modes": {模式: 模式块}}},   按培育方针
  "idols":  {"shro" 或 "i_card-shro-3-007": {"modes": {模式: 模式块}}}   按角色 / 偶像卡（skin id 也认）
}
```

**模式**写家族，或家族加难度：

| 家族 | 难度 |
|---|---|
| `hif` | `hif.qualify`（选拔）、`hif.main`（本战） |
| `hajime`（初） | `hajime.regular` / `hajime.pro` / `hajime.master` / `hajime.legend` |
| `nia`（N.I.A） | `nia.pro` / `nia.master` |

**模式块**：

```text
{
  "exec": "auto",          这一块条目的缺省执行方式（见下），可省
  "params": {...},         只在这一块生效的参数，可省
  "note": "...",           说明，可省
  "steps": {
    "8":   条目,            第 8 步（H.I.F 是第几天，初 / N.I.A 是第几周，就是页头倒数换算出的 step）
    "3-6": 条目,            第 3 到 6 步
    "*":   条目             其余每一步
  }
}
```

## 条目

| 写法 | 意思 |
|---|---|
| `"gift"` | 单个动作 |
| `["training:main:sp", "class:main", "rest"]` | 优先级列表：从前往后，取第一个今天画面上有、而且合法的 |
| `{"do": 动作或列表, "exec": "rule", "note": "说明"}` | 带执行方式 / 说明 |
| `{"if": {"stamina_lt": 21}, "then": 条目, "else": 条目}` | 条件分支，then / else 里还能再写 if。没写 else 时，条件不成立就交回内置 |
| `null` 或 `"builtin"` | 这一步不用模板，交回内置规则。`"*": null` 可以把下层（包括内置的もりし模板）整个挡掉 |

**动作**写 `动作[:属性][:sp]`：

- 动作：`training`（课程 / 自主レッスン / 追い込み）、`class`（授業）、`outing`、`gift`（差し入れ）、`shop`（相談）、
  `special_guidance`（特別指導）、`rest`、`allowance`（初的活動支給）、`sales`（N.I.A 的営業）；
- 属性（只有 `training` / `class` 能写）：`Vo` / `Da` / `Vi`，或 `main` = 这一局的主属性（主属性不知道时不匹配）；
- `sp`（只有 `training` 能写）：只要 SP 课。不写属性、不写 sp 时，对得上的有几项就按内置规则在里面挑（课程 SP 优先、主属性优先）。

**条件**（同一个 `if` 里写几项 = 都要成立）：

| 键 | 意思 |
|---|---|
| `stamina_lt` / `stamina_gte` | 体力 < / ≥ |
| `stamina_pct_lt` / `stamina_pct_gte` | 体力占上限的百分比 < / ≥ |
| `p_lt` / `p_gte` | P 点 < / ≥ |

值写数字，或 `"$参数名"`（引用 `params`）。条件要的局面数（体力 / P 点）没读到时，这一步不用模板（不猜）；一个 `if` 里写了多个条件时，任何一个要的读数没读到都算判断不了；`$参数名` 在任何文件里都没定义时，这一层跳过、往下找（`hiro schedule check` 会报出来）。

## 执行方式（exec）

| 值 | 意思 |
|---|---|
| `rule` | 规则直接执行，不调 LLM、不花 token |
| `hint` | 作为建议交给 LLM：H.I.F 选行动的提示里多一段「玩家日程模板」，LLM 仍在合法候选里自己判断，输出不合法时兜底规则优先选模板里的动作。初 / N.I.A 选行动本来就不调 LLM，`hint` 只写进决策的 warnings，实际按内置规则 |
| `auto`（缺省） | H.I.F：不是课程 / 授業的动作、或写明了属性的课程 / 授業直接执行；只写了 `training` / `class`（没写属性）的交给 LLM（和原来的内置模板一样）。**优先级列表里只要有一个没写属性的 `training` / `class`，整条列表都按 `hint` 交给 LLM 参考，即使它前面有能直接执行的动作**；想让列表按顺序直接执行，写 `"exec": "rule"`。初 / N.I.A：一律直接执行 |

## 优先级（谁盖谁）

找某一步用哪条，从最细的层往下找，**找到写了这一步的第一层就用它**（条目不跨层合并）：

1. 你的文件（多个时后面的先找）在内置文件之上；
2. 同一个文件里：偶像卡 id > 角色短码 > 培育方针 plan > 不分偶像的 `modes`；
3. 同一层里：模式+难度（`hif.qualify`）> 家族（`hif`）；
4. 同一个模式块里：具体某一步 > 步数范围（窄的优先）> `"*"`。

`params` 反过来合并：文件从低到高（内置最低、后面的文件盖前面的），每个文件先合文件顶层的 `params`，再合它适用的块（粗到细，细的盖粗的）。例如只想把内置第 8、14 天的外出线从 21 改成 23，写 `{"version": 1, "params": {"outing_hp_line": 23}}` 就够了。

按培育方针（`plans`）要查偶像卡的主数据；查不到这一层就跳过。

## 安全底线

模板只是在「本来就能选的合法选项」里替你挑，不会绕过任何拦截：

- 先过一遍和内置规则同样的合法性检查，过不了的动作跳到列表下一个；全都不行就交回内置规则 / LLM（H.I.F 里内置的もりし模板照常参与规则选择和兜底评分；你写的 `null` 才会挡住内置模板），并在决策的 warnings 里写明哪一步要什么、为什么没选。
  - H.I.F：体力不够的选项、被拦下的休息（明天开考零收益、模板花钱日等）不选；只剩一个合法选项时直接选它，不看模板；
  - 初 / N.I.A：体力不够上的课、属性到上限的课、被拦的休息（体力满、N.I.A 休息次数用完、初 MASTER 第 6 周前）、P 点不够做成一件事的相談，都算不合法；
    这一周游戏弹过警告、已经取消掉的选项不再选。
  - H.I.F 的合法性检查不看 P 点（模板写 `shop` 而 P 点不够时仍会选相談），和内置规则一致。
- 模板文件写错的部分（动作名、属性、条件、步数、模式键……）在加载时跳过，那几步按内置规则；整个文件读不了时整份不用。日志里有写，`hiro schedule check` 能全部列出来。
- 模板解析或选择出了任何异常，这一步当作没有模板，照内置规则走，不会卡住。
- 刷回忆（`HIRO_FARM=bad`）时不用模板，按刷回忆自己的固定日程。
- 不涉及ジュエル、破棄、再挑戦这些：模板只管选行动页。

## 命令

```bash
hiro schedule init                                   # 在 HIRO_HOME 建一份空模板（什么都不改）
hiro schedule check                                  # 核对当前生效的模板；--file 核对指定文件（分享前先跑一遍）
hiro schedule show --mode hif.qualify --stamina 18   # 每一天用哪一层的哪条，规则直接执行还是交给 LLM
hiro schedule show --mode hajime.pro --idol i_card-skin-shro-3-007
hiro doctor                                          # 有使用者模板时多一项「日程模板」，写错了会提示
```

没装初星助手命令行时：`PYTHONPATH=src python -m hiro.cli.main schedule check`。

## 每一步记了什么

决策的 `reason` 写明是哪个文件哪一层定的，例如
`日程模板（idols.shro · hif（schedule-templates.json））：第 3 天 授業 Vi（规则直接定，不调 LLM）`；
内置模板定的照旧是 `社区模板：第 1 天 差し入れ（规则直接定，不调 LLM）`。复盘页里按这个就能分清。
