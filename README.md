<div align="center">

<img alt="初星助手" src="app/kit/logo.png" width="128" height="128" />

# 初星助手 · hiro-gakumas-hero

<br>

<div>
  <img alt="Go" src="https://img.shields.io/badge/Go-mygo-00ADD8?logo=go&logoColor=white" />
  <img alt="Python" src="https://img.shields.io/badge/Python-3.10+-3776AB?logo=python&logoColor=white" />
  <img alt="Rust" src="https://img.shields.io/badge/Rust-Exam%20Engine-000000?logo=rust&logoColor=white" />
</div>
<div>
  <img alt="platform" src="https://img.shields.io/badge/platform-macOS%20%7C%20Windows-blueviolet" />
  <a href="https://github.com/matto49/hiro-gakumas-hero/releases"><img alt="release" src="https://img.shields.io/github/v/release/matto49/hiro-gakumas-hero?color=EE6A1F" /></a>
  <img alt="license" src="https://img.shields.io/badge/license-AGPL--3.0-blue" />
</div>
<div>
  <img alt="stars" src="https://img.shields.io/github/stars/matto49/hiro-gakumas-hero?style=social" />
  <a href="https://gakumas.wiki/"><img alt="初星攻略站" src="https://img.shields.io/badge/%E5%88%9D%E6%98%9F%E6%94%BB%E7%95%A5%E7%AB%99-gakumas.wiki-F59E0B" /></a>
</div>

<br>

一款《学园偶像大师》（学マス）的桌面小助手。

基于画面识别、模拟搜索与大模型，替你完成自动培育、领日常奖励、生成编成方案和逐回合复盘。

和 [初星攻略站](https://gakumas.wiki/) 是同一个牌子：网站查资料，助手替你打。

[下载与安装](#下载与安装) · [功能演示](#功能演示) · [支持平台](#支持模式与平台) · [评测](#评测) · [CLI 与开发](#cli-与开发)

</div>

<br>

<div align="center">

![初星助手 — 首页开局与运行状态][hero-gif]

<sub>首页点「开始」选好偶像就能开打；运行状态页左边看游戏实时画面，右边看每一步是谁定的（规则 / 算法 / LLM）和理由。<br>（演示录自 <code>main</code> 界面美化版，将在下一版随安装包发布；当前 Latest Release 为 <code>desktop-v0.1.1</code>）</sub>

</div>

> 非官方的个人研究项目，与游戏的开发商和运营方无关。实战缺省只用画面上看得到的信息，不读考试存档里的牌堆顺序和随机数（2026-11-12 起）；唯一例外是可选独立考试引擎里默认关的「种子还原」，用了的对局单独标记、战绩不混算。  
> 仓库 `assets/pack/` 附带了一套识别用的游戏素材（卡面、图标、字体、界面图、布局），**权利属于游戏的权利人，不属于本仓库的开源许可**，仅供画面识别研究用途，详见 [assets/pack/README.md](assets/pack/README.md)。

## 下载与安装

前往 [Releases](https://github.com/matto49/hiro-gakumas-hero/releases) 下载最新 `desktop-v*` 安装包（由 GitHub Actions 从源码构建，附 `SHA256SUMS.txt`）：

- **macOS**（安装包 Apple 芯片和 Intel 通用；玩游戏要 Apple 芯片，PlayCover 只支持 Apple 芯片）：`chu-xing-zhu-shou-*.dmg`
- **Windows**（64 位）：`chu-xing-zhu-shou-setup-*-amd64.exe`

第一次打开时，向导会带你走完装运行环境、连接游戏、静音、配置模型（如 DeepSeek API Key，也可以选「不使用模型」）和首次扫描库存，不需要敲命令。之后版本更新和游戏主数据更新都可以在设置页直接完成，不用重装。

<details>
<summary>第一次打开被系统拦住怎么办？（安装包没有受信任的代码签名）</summary>

放行一次以后就不再问。签名打算、隐私说明和卸载方法见 [docs/code-signing-policy.md](docs/code-signing-policy.md)。

- **macOS**（15 起「右键 → 打开」已经不管用）：
  1. 把「初星助手」拖进「应用程序」后双击，弹「无法打开」时点「完成」。
  2. 打开「系统设置 → 隐私与安全性」，往下翻到「安全性」，在「"初星助手" 已被阻止使用」旁边点「仍要打开」，输入开机密码，再在确认框里点「打开」。
  3. 向导到「连接游戏」一步会提示开启「辅助功能」，点「打开系统设置」勾上即可（横屏 LIVE 进全屏需要它）。
- **Windows**：
  1. Edge 下载提示「通常不会下载…」时：点 `…` →「保留」→「查看更多」→「仍然保留」。
  2. 安装程序弹出蓝色的「Windows 已保护你的电脑」时：点「更多信息」，再点「仍要运行」。
  3. 连接 DMM 版游戏时，按向导提示点「以管理员身份重新打开」（DMM 客户端以管理员权限运行）。

</details>

## 亮点功能

- **自动培育**：支持 H.I.F、初（REGULAR / PRO / MASTER / LEGEND）、N.I.A（PRO / MASTER）和偶像之路。考试出牌用 Rust 引擎跑 GNRPA 世界采样搜索（退路 UINet / 社区规则），培育决策结合规则、模拟和大模型。
- **培育策略可定制**：「开局」页可以按场次选快速出牌或搜索出牌；设置页能开全偶像攻略包、调考试未达标时的再挑战次数（只用免费次数和再挑战券）、决定未读剧情和培育结束 LIVE 怎么处理，也可以换成实验性的独立考试引擎。选行动页每天 / 每周做什么可以写成日程模板（JSON，按模式、偶像分层覆盖，能分享，见 [docs/schedule-templates.md](docs/schedule-templates.md)）。想换掉内置决策的话，育成选择、考试出牌和数据来源都能写成插件，在 `strategy.json` 里按页面、按模式指定（见 [docs/plugins.md](docs/plugins.md)）。插件只能出主意，点击和安全拦截仍由程序把关。
- **页面模式 + AI 助手**：默认是点按钮就能用的页面界面；切到侧栏「AI 助手」也可以直接打字发任务（比如「帮我领日常奖励」「用广打一把 N.I.A」）。动游戏前会出确认卡写清要做什么，不花ジュエル（钻石）、不点破棄（放弃培育）。
- **本地资料库、用量与扩展**：扫描并检索账号里的支援卡、回忆和偶像卡；按月/日/局统计 Token 用量与预估人民币花费；支持应用内自更新、游戏主数据按表更新，以及从 GitHub 安装外部插件（见 [docs/plugins.md](docs/plugins.md)）。
- **一键领日常**：支持活动费、礼物、工作派遣、竞赛（可选综合力最低或第 1/2/3 位对手）、金币/体力商店、硬币扭蛋、任务奖励和社团，勾过的选项会记住，默认不花钻石。
- **自动出编成并写入游戏**：按初星攻略站的排行榜推荐率，从已扫库存里挑 5 张支援卡 + 租借卡 + 4 张回忆，生成对应模式的编成方案，一键写进游戏里的编成位（缺省用 18–20 号位，不碰常用编成）。
- **运行状态与复盘**：运行中左侧实时显示游戏画面，右侧列出当前步骤、决策来源（规则 / 算法 / LLM / 兜底）和理由，随时能暂停、手动接管或停止。换日（日本时间 5 点）、登录奖励、照片保存确认框等弹窗会自动点过；打完可以看逐回合复盘页和本局花费。

## 功能演示

### AI 助手与确认卡

在对话页输入想做的事，程序先给出确认卡列明具体项目和资源消耗，点「确认开始」后在同对话里直接看执行进度。

<div align="center">

![AI 助手与确认卡][ai-gif]

</div>

### 自动日常与编成方案

首页弹窗勾选今天要领的日常项（展开商店可细选金币/体力项），编成方案页按模式展示推荐卡组和选卡理由，支持一键写入游戏。

<div align="center">

![自动日常清单与编成方案][daily-plan-gif]

</div>

### 更多界面

<div align="center">

![向导、资料库、用量与运行环境][overview-img]

</div>

## 支持模式与平台

### 游戏模式

| 模式 / 任务 | 状态 | 说明 |
|---|---|---|
| H.I.F | 稳定 | 选拔和本战完整支持；Rust GNRPA 搜索 + 社区攻略 + LLM |
| 初（REGULAR / PRO / MASTER / LEGEND） | 已验收 | macOS 和 Windows 均跑通过 0 人工介入整局 |
| N.I.A（PRO / MASTER） | 已验收 | 支持三场试镜和营业/外出；碰到未覆盖的页面会存帧停下等人接手 |
| 领日常奖励 | 可用 | 8 项自由勾选，不消耗钻石 |
| 偶像之路（アイドルへの道） | 可用 | 按层冲三星，自动评估回忆组合，确认框出现消耗字样即停 |
| TOPS 等级考试 | 实验中 | 沿用游戏里选好的偶像和回忆编成。当前只在 Sense 上做过实机研究，桌面端全流程还在验证。 |

### TOPS 等级考试

在游戏中选好偶像和回忆编成，回到首页。打开助手的「开局」页，选择 TOPS 和挑战局数。如果有多条路线可选，选择与偶像匹配的路线，核对确认卡后开始。助手会读取开局画面，不会改写编成。默认打 1 局，不再挑战。勾选再挑战后，助手可以使用免费次数和再挑战券。

想改选课、奖励、商店消费、强化、定制或突破偏好，可以使用 [TOPS 策略示例](examples/tops-advisor/README.md)。只勾选要改的步骤，其余沿用内置策略。

考试没通过也算完成一局。还有剩余局数时，助手会继续开局，达到 1 级会提前结束。

任务中断后，先确认游戏账号没变，仍在同一局，再选「继续上局」。助手会读取当前账号和设备上次中断的记录。

如果这局是自己开的，或者找不到中断记录，把游戏停在奖励、选课、商店或突破页，关掉弹窗，核对游戏账号和路线后选「接管当前局」。助手不会返回首页核对账号，也不会读取旧牌组。这一局按可见手牌出牌，商店只处理体力恢复。续打和接管都把当前局计入局数。

### 运行平台

| 平台 | 连接方式 | 注意事项 |
|---|---|---|
| macOS（Apple Silicon） | [PlayCover（MaaTools 分支）](https://github.com/hguandl/PlayCover) | 进程内截图和注入触摸，不要求游戏在前台，也不动鼠标。需要在 PlayCover 游戏设置里打开 `maaTools`，**不支持原版 PlayCover** |
| Windows · DMM 版 | Win32 窗口（需管理员权限） | 需使用日文原版客户端（不支持汉化补丁）。DMM 版只认真实光标位置，运行期间请不要移动鼠标 |
| Windows · MuMu 12 | ADB | 后台运行，不占鼠标；hiro 进程约占 3 GB 内存，建议留足空间 |

> **MuMu 用户先设环境变量**：桌面程序在 Windows 上缺省连 DMM 版，界面里还不能选 MuMu（设备选择在做，见 #414）。
> 在 PowerShell 里执行 `[Environment]::SetEnvironmentVariable('HIRO_DEVICE', 'mumu', 'User')`；MuMu 多开时再设
> `HIRO_EMULATOR_INSTANCE`（MuMu 多开器里的实例编号，缺省 `0`），然后完全退出初星助手再打开。MuMu 自带的 adb 和实例端口程序会自己找。
> MuMu 不要用 `HIRO_DEVICE=scrcpy`：scrcpy 虚拟屏在 MuMu 上是白屏，还会把游戏关掉（程序认出模拟器会直接拒绝，见 [docs/android-scrcpy.md](docs/android-scrcpy.md)）。

> 安卓设备 / 其他模拟器（ADB）代码和离线测试已有，但尚未实机打过整局，详情见 [AGENTS.md](AGENTS.md)。

## 评测

### 内置考试策略评测（[gakumas.wiki](https://gakumas.wiki/sets/hif)）

同题同牌序公平评测，指标为**相对全知上限（几何均值）**（`best-known` 为已知牌序搜索参照上限 = 100%，括号内为平均分与局数 `n`）。除标了「看牌序」的行，都只用画面上看得到的信息：

| 策略 | H.I.F | 初 | N.I.A | 偶像之路 | 中位步耗时 |
|---|---:|---:|---:|---:|---:|
| **初星助手内置（`hiro-live-chain`）** | **37.1%**（490,484 · n=239） | **73.4%**（36,439 · n=94） | **37.3%**（195,318 · n=77） | **56.9%**（743,729 · n=161） | 15–701 ms |
| UINet（内置退路模型） | 36.0%（469,897 · n=960） | 51.6%（24,994 · n=1,536） | 36.6%（202,935 · n=1,248） | 34.6%（510,687 · n=5,216） | 9–13 ms |
| 可选：种子还原（[gakumas-engine](https://github.com/huochai67/gakumas-engine) `seedlock-v9`，默认关，看牌序） | 86.1%（1,447,706 · n=240） | — | — | — | 425 ms |
| 游戏官方 AI（`asahi老师策略`，看牌序） | 23.2%（284,750 · n=957） | — | 32.0%（234,919 · n=416） | — | < 1 ms |
| 全知上限参照（`best-known`） | 100.0%（1,557,460 · n=960） | 100.0%（143,236 · n=1,536） | 100.0%（577,922 · n=1,248） | 100.0%（1,293,679 · n=5,216） | — |

<sub>注：上表取自初星攻略站公开排行（`template` 题集，v67 规则）；种子还原从画面反推随机种子，锁定后等于知道之后的抽牌，攻略站排行页不再列出看牌序的算法，成绩见[运行页](https://gakumas.wiki/runs/template-hif-gakumas-engine-seedlock-v9-huochai67-360c46609557)，初星助手里用了它的对局单独统计；H.I.F 在 70 题实机固定集上 `pimc-vote-16w-2s` 为 51.0%（均分 302,202），最新版 `UINet-Ver2.1` 在核心 960 局上为 43.8%（均分 578,727）。</sub>

## CLI 与开发

桌面程序（`app/`）底层调用同一套 `hiro` 命令行和事件流。熟手和开发者可以直接跑 CLI、替换策略插件，或者让自己的 Claude Code / Codex 读 [AGENTS.md](AGENTS.md) 和 `skills/` 来操作。

### 工作原理

![工作原理：看 → 记 → 想 → 动，每一步留 trace][how-it-works-img]

- 识别层（看）、策略层（想）、操作层（动）之间只交换数据契约（`hiro.contracts`），读不到的字段保持 `None`，不猜；状态只由纯函数 `reduce` 修改，每一局都能离线重放。
- 考试出牌（`hiro/search`）在 Rust 引擎里抽若干确定化世界（只打乱未知的牌堆顺序和未公开回合属性），并行跑 GNRPA 搜索按第一手投票；搜不了或和画面对不上时退回 [gakumas-bench](https://github.com/matto49/gakumas-bench)（缺省 [UINet](https://github.com/yuzeis/GKMSUINet)）或社区规则。
- 可选的独立考试引擎（默认关，实验功能）：设置页「考试出牌（实验）」勾选或设 `HIRO_GAKUMAS_ENGINE=1`，考试出牌换成 [huochai67/gakumas-engine](https://github.com/huochai67/gakumas-engine)（`hiro/search/gakumas_engine.py`，约 4 MB 预编译包，随运行环境一起下载好，没装好退回内置搜索）。缺省 `public-tree`，同样只用画面信息；「种子还原」（`seedlock-fast`，或 `HIRO_GAKUMAS_ENGINE_MODE=auto`）是另一个显式开关，会反推随机种子、提前知道抽牌，锁到种子的对局写进 `plugins.json` 的 `uses_hidden`，报告里单独统计。课程和偶像之路不走它。
- 五个插件接口（`hiro/plugins.py`）：`asset_source`、`observation_source`、`exam_state_source`、`exam_advisor`、`produce_advisor`，可以用环境变量、`pyproject.toml` 入口点或 `strategy.json` 换实现，不用改主循环（见 [docs/plugins.md](docs/plugins.md)）。

<details>
<summary>展开查看命令行安装、开局命令、复盘演示和目录结构</summary>

### 安装与运行

```bash
git clone https://github.com/matto49/hiro-gakumas-hero
cd hiro-gakumas-hero
scripts/setup.sh                                        # 装依赖、下 OCR 模型和主数据、自检（约 4 分钟）
PYTHONPATH=src .venv/bin/python -m pytest -q            # 跑离线测试
```

Windows：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\setup.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\play.ps1 -Idol <偶像卡 skin id> -MainAttr Da -Tag 1
# DMM 版加 -Device dmm；内存吃紧加 -NoSim
```

各模式 CLI 入口：

```bash
# H.I.F
HIRO_SUPPORT_SET=<支援卡编成号> HIRO_MEMORY_SET=<回忆编成号> \
  python tools/play_game.py --idol <偶像卡 skin id> --main-attr <Vo|Da|Vi>

# 初 / N.I.A / 偶像之路
PYTHONPATH=src python -m hiro.runtime.hajime     new --idol <偶像卡 skin id> [--difficulty regular|pro|master|legend]
PYTHONPATH=src python -m hiro.runtime.nia_sample new --idol <偶像卡 skin id> [--difficulty pro|master]
PYTHONPATH=src python -m hiro.runtime.tower_play --idol-name <偶像名> [--layers N]
```

没有游戏也可以先看复盘页：

```bash
python examples/make_demo_trace.py
python tools/viewer/build_exam_view.py demo-run --traces examples/traces --out /tmp/hiro-view
open /tmp/hiro-view/demo-run.html
```

开发检查、素材说明与编成方案见 [docs/development.md](docs/development.md)、[docs/assets.md](docs/assets.md)、[docs/formation-plan.md](docs/formation-plan.md)、[docs/schedule-templates.md](docs/schedule-templates.md) 和 [AGENTS.md](AGENTS.md)。

### 目录结构

| 路径 | 内容 |
|---|---|
| `app/` | 桌面程序「初星助手」（Go + `mygo` 原生界面、向导、AI 助手、插件管理、签名自动更新） |
| `src/hiro/contracts/` | 数据契约（dataclass + JSON schema） |
| `src/hiro/vision/`、`perception/` | 识别层（macOS Vision / Windows SIMD PaddleOCR / RapidOCR） |
| `src/hiro/state/`、`loop/reduce.py` | 状态、记账、不变量 |
| `src/hiro/brain/`、`defaults/advisor.py` | 策略层：培育决策（规则、社区先验、LLM 补位）与模型适配 |
| `src/hiro/search/` | 考试出牌：Rust GNRPA 搜索插件与初 / N.I.A / 偶像之路算法 |
| `src/hiro/runtime/`、`exec/`、`produce/` | 自建主循环、判页、中断处理、执行器与安全拦截 |
| `src/hiro/devices/` | 设备层：MaaTools（macOS）、ADB、Win32 DMM 窗口 |
| `src/hiro/sim/`、`bench_bridge/` | 模拟器预演、画面局面跟踪与 gakumas-bench 中转层 |
| `vendor/gakumas-player` | 考试引擎 `gakumas_exam` / Rust 版 `gakumas_exam_rs`、培育公式 `gakumas_produce` |
| `tools/viewer/`、`tools/audit/`、`tools/assets/` | 复盘页、低级失误审计、图标采集工具 |
| `docs/` | 契约、状态机、社区打法、插件文档与签名政策 |

</details>

## 相关项目

- [初星攻略站（gakumas-bench）](https://github.com/matto49/gakumas-bench)：[gakumas.wiki](https://gakumas.wiki/)，学マス中文攻略站、配置统计与考试出牌算法评测。
- [GKMSUINet](https://github.com/yuzeis/GKMSUINet)（yuzeis）：H.I.F 出牌网络（ONNX），本项目考试出牌的退路模型。
- [GKMSMainWheel](https://github.com/exysakuya/GKMSMainWheel)：考试引擎与原生核心、培育模拟器、出牌网络合在一起的仓库，本项目的搜索算法改进也提交到这里。
- [gakumas-engine](https://github.com/huochai67/gakumas-engine)（huochai67）：独立的考试引擎，本项目把它接成可选的考试出牌插件。
- [gakumasu-diff](https://github.com/vertesan/gakumasu-diff)（vertesan）：追踪游戏主数据变化，本项目的主数据来源。
- [PlayCover 社区分支](https://github.com/hguandl/PlayCover)（hguandl）：在 Apple 芯片的 Mac 上运行 iOS 版游戏，内置 MaaTools 服务。
- [Gakumas-Player](https://github.com/a1415102876-alt/Gakumas-Player)（沢田羽）：学マス 3D 剧情播放器。

## 致谢与许可

- 主数据来自社区公开的 [gakumasu-diff](https://github.com/vertesan/gakumasu-diff)。
- **许可**：本仓库自己的代码以 **AGPL-3.0-or-later** 发布（[LICENSE](LICENSE)）。从 KAA 派生的文件保留 GPL-3.0（文件头注明，全文见 [LICENSE.GPL-3.0](LICENSE.GPL-3.0)），按第 13 条合并发布。改过的版本分发出去，或放到网上给别人用，需同样公开源码。
- macOS 的截图和点击通过 [hguandl 的 PlayCover 分支](https://github.com/hguandl/PlayCover) 中 [PlayTools](https://github.com/hguandl/PlayTools) 内置的 MaaTools 服务完成，本仓库只实现客户端协议，不包含其代码。致谢 MaaTools 的作者们。
- 考试出牌用到 yuzeis 的 [GKMSUINet](https://github.com/yuzeis/GKMSUINet)（UINet），GNRPA 搜索思路受 yuzeis 的 GKMS 项目启发，本仓库按 Cazenave（2020）论文在 Rust 引擎里自行实现。
- H.I.F 打法整理自社区攻略（seesaawiki、wikiwiki 等），出处见 `docs/hif-playbook.md` 和 `hiro/brain/hif_rules.py`。
- 《学園アイドルマスター》及相关名称、图像的权利属于其权利人。请遵守游戏的用户协议，不要把相关技术用于破坏公平性或损害他人利益的用途。

[hero-gif]: https://github.com/user-attachments/assets/294f89fa-0637-4f4a-98c7-075bfa70a44e
[ai-gif]: https://github.com/user-attachments/assets/d8f2fb8b-f9fd-4fe0-93e2-a2a696752ff9
[daily-plan-gif]: https://github.com/user-attachments/assets/45b53e2f-0b10-4b5c-a8f0-b75b35d54cf7
[overview-img]: https://github.com/user-attachments/assets/0e3cd2e8-0a59-43e2-a2ad-5c853b61a45a
[how-it-works-img]: https://github.com/user-attachments/assets/abdef989-61e2-41e0-aec2-602d8c3b5970
