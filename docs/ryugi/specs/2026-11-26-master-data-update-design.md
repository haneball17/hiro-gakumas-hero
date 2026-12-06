# 主数据和安装包解耦：CI 发数据包，初星助手里按表更新

2026-11-26 · 状态：待用户确认（第 2 版：按 P1 版本体系改，兼容号换成系统版本要求；「要新程序」交给 P3）· 版本管控四个项目里的第 2 个（P2），依赖 P1 `docs/ryugi/specs/2026-11-26-version-system-design.md`

## 为什么做

11-25 发现初星助手里有两张花海咲季的偶像卡没卡面，查下来是模拟器主数据钉在 11-06 的 gakumasu-diff `d31baf6`，落后上游 10 天；扫描比对卡名的毛病也在主数据旧的时候更容易暴露。11-26 PR #86 加了每天检查上游、自动开升级 PR 的 CI，但合入以后，每台机器还得自己跑 `fetch_master.py`：

- 下载约 250 MB 的 YAML，再用 pyyaml 本地构建 `catalog.sqlite`（约 1 分钟），然后重建 `game.db`。普通用户没有这一步的入口，只能「重装运行环境」。
- 主数据版本钉在代码里（`fetch_master.py` 的 `DEFAULT_COMMIT`），日程文件按提交号严格比对（`schedule.py`、`hajime_nia.py`：`master_commit` 不等就 `Unsupported`）。数据一换版本，旧代码的引擎就不认，数据没法单独更新。

用户 11-26 定的方向：主数据和安装包解耦，「额外进来了再下载」，并且能在初星助手里单独更新（原话「也支持在 desktop 内局部更新」「局部更新也要做」）。

## 目标

1. **CI 发构建好的数据包**：主数据版本一变（自动升级 PR 合入 main），从 main 手动触发 CI 构建并发布到 GitHub Release，同时更新一个「最新版本」指针（只能手动触发，见第 8 条决定）。使用者不再下载 YAML、不用装 pyyaml。
2. **日程按依赖表的内容校验**：日程不再要求主数据提交号相等，只要求它依赖的几张表内容没变。数据单独更新不会让引擎报版本不一致；只有这几张表真变了，才需要发新版程序。
3. **初星助手里检查和更新**：设置页「运行环境」显示当前数据版本；有新版本时提示，点一下就更新。不用重装，不用开终端。
4. **按表局部更新**：只下载内容变了的表；本机没有数据或者变得太多时，下载整包。
5. **安装脚本改用数据包**：新装的机器直接下载构建好的数据，下载失败才退回原来的 `fetch_master.py` 本地构建。

## 非目标

- 不做程序本身的自动更新（`HIRO_HOME/src` 的代码怎么升级是另一件事）。
- 不做按行的差异补丁（见「我替你做的决定」第 1 条的数据）。
- 不做国内镜像；下载地址留一个环境变量，以后要镜像再接。
- 不管攻略站（gakumas.wiki）资料库怎么生成和发布；这里只在更新完以后让客户端重新同步一次。
- 开发者的工作方式不变：仓库里 `fetch_master.py` 照常能用。

## 反目标（做了就是失败）

- 更新到一半失败，留下一份坏数据或者指针指向不存在的库，下次启动引擎打不开。任何一步失败，当前版本必须原样可用。
- 正在打局的时候换数据，或者更新把正在跑的局打断。
- 下载的东西没校验就用上。
- 数据更新后，日程用到的表其实变了，引擎却照样按旧日程算（悄悄算错比报错更糟）。

## 现状（实现前要知道的）

- **读主数据的地方都经过同一个目录**：`gakumas_exam/catalog.py` 的 `Catalog` 读 `ROOT/data/master/current.json`（`ROOT` 是 `vendor/gakumas-player`），再打开 `<提交>/catalog.sqlite`；`GAKUMAS_MASTER_COMMIT` 可以临时换版本。Rust 后端的路径也是 Python 传进去的。另外两处自己拼了这个路径：`src/hiro/sim/__init__.py` 的 `master_ready()`、`src/hiro/state/master_db.py` 的 `sim_catalog_path()`。
- **`catalog.sqlite` 的结构**：`records(table_name, row_id, variant, ordinal, payload)`，`payload` 是 zlib 压缩的 JSON；`cards` 表从 `ProduceCard` 派生（`scripts/build-master.py` 第 71 行）；`metadata` 里 `snapshot` 一条记提交号、各表行数等。
- **`game.db`** 由 `hiro.state.master_db` 从 `catalog.sqlite` 展开成「一表一列一字段」，默认在仓库 `cache/master/game.db`，记来源提交，提交变了就重建；`HIRO_MASTER_DB` 指向已有文件时原样用。
- **桌面版的安装**：`app/bootstrap.go` 把仓库 clone 到 `HIRO_HOME/src`，再跑 `scripts/setup.sh` / `setup.ps1`；第 4 步跑 `fetch_master.py` 和 `hiro.state.master_db`。所以使用者的数据现在在 `HIRO_HOME/src/vendor/gakumas-player/data/master` 和 `HIRO_HOME/src/cache/master/game.db`。
- **后台服务**：`hiro.cli.service` 常驻，`HIRO_HOME/service.json` 记端口和 pid；命令行发现服务没在跑会自己拉起（`hiro/cli/client.py`）。服务进程里的引擎会缓存主数据（`engine.master_commit()`、`gakumas_exam.master.shared`）。
- **打局任务**：每局一个子进程，状态在 `HIRO_HOME/jobs/<id>/job.json`；界面上 `App.LiveJob()` 不为空表示有局在跑。
- **体积**（2026-11-26 用 d31baf6 和 edc305a 实测）：把每张表导出成 JSON 行再 gzip，全量 5.7 MB；直接 gzip `catalog.sqlite` 是 38 MB（里面的数据已经压过一遍）。这两版之间 279 张表变了 153 张，变了的表 gzip 后 5.4 MB；按行算，新增或改过的行 gzip 后 3.5 MB。

## 设计

### 1. 数据包格式

一个主数据版本发布成一组文件：

| 文件 | 内容 |
|---|---|
| `manifest.json` | 版本说明（见下） |
| `tables/<表名>.<sha256 前 16 位>.jsonl.gz` 对应的 Release 资源名 `t.<表名>.<sha16>.jsonl.gz` | 一张表的全部记录 |
| `all.jsonl.gz` | 所有表拼在一起，整包下载用 |

**表文件**：按 `ordinal` 排序，每行一条记录 `["<row_id>", <variant>, <ordinal>, <payload JSON 原文>]`，换行结尾。payload 原文就是 `catalog.sqlite` 里 `zlib.decompress(payload)` 的字节，不重新序列化。**表的哈希**是这份未压缩文本的 SHA256。

**整包**：每张表前面一行 `#table <表名> <sha256>`，后面跟这张表的行。

**manifest.json**：

```json
{
  "schema": "hiro.master.v1",
  "commit": "<gakumasu-diff 40 位提交>",
  "committed_at": "2026-11-16T15:04:58Z",
  "snapshot": { "...": "catalog.sqlite metadata 里 snapshot 那条，原样" },
  "tables": { "<表名>": { "sha256": "...", "rows": 1432, "bytes": 123456, "gz_bytes": 23456, "asset": "t.<表名>.<sha16>.jsonl.gz" } },
  "all": { "asset": "all.jsonl.gz", "sha256": "<gz 文件的 sha256>", "bytes": 5700000 },
  "requires": { "hiro": ">=0.2.0" }
}
```

`tables[*].sha256` 是表文本的哈希，`all.sha256` 是整包压缩文件的哈希。

### 2. 发布（CI）

新工作流 `.github/workflows/master-publish.yml`：

- 触发：push 到 main 且改了 `vendor/gakumas-player/scripts/fetch_master.py`、`build-master.py` 或 `pack_master.py`（格式或哈希方式变了也要重发）；也能手动触发（可指定提交）。手动指定的提交不是 main 上钉的那个时，只发 Release、不更新 `master-latest`。
- 步骤：`fetch_master.py` 下载并构建 → 复算日程表哈希（见第 3 节）→ 新脚本 `vendor/gakumas-player/scripts/pack_master.py` 从 `catalog.sqlite` 导出上面那组文件 → 建 Release `master-v1-<提交前 12 位>`（`v1` 是数据包格式版本，和 manifest 的 `schema` 对应），上传全部文件（约 280 个表文件 + 整包 + manifest），不标 Latest → 全部传完后，更新固定的 Release `master-latest` 里的 `master-latest.json`（`{"commit", "manifest_url", "published_at"}`，`--clobber` 覆盖）。
- 已经有同名 Release 且各表哈希都一致就跳过（重跑不重复上传；`snapshot` 里的构建耗时等字段每次都不同，不比）。
- 权限只要 `contents: write`，GITHUB_TOKEN 建 Release 不需要额外的仓库设置。

已有的 `master-update.yml`（每天开升级 PR）不变；升级 PR 合入 main 后，在 Actions 页从 main 手动触发一次发布（不设 push 触发，见第 8 条决定）。

### 3. 日程按依赖表校验，数据声明需要的系统版本

- 两份日程文件（`data/schedules/hif.json`、`hajime_nia.json`）新增 `master_tables`：`{"Produce": "<表 sha256>", "ProduceSetting": "...", "ProduceStepOpenLesson": "..."}`，值是用 edc305a 算出来的表哈希。`master_commit` 保留，只作「当时按哪一版核对的」说明，不再参与校验。
- 校验改成：当前主数据里这几张表的哈希都等于 `master_tables` 里记的，才认这份日程；有一张不等就 `Unsupported`（和现在一样的报错路径）。
- 表哈希的来源：`catalog.sqlite` 的 metadata 新增一条 `table_sha256`（`{表名: sha256}`），新构建 / 新组装的库都写；旧库没有这条时，当场从 records 算这几张表（都是小表）。
- `bump_master.py` 不再改日程的 `master_commit`；它照旧比较上游这三张表的 YAML 有没有变，变了就让自动升级 PR 开成草稿、写明要人核对（这时还要人重算 `master_tables`）。
- 实现时先核对 `hajime_nia.py` 实际依赖哪几张表；如果和 hif 不同，各自记各自的。
- **哈希以 CI 构建的为准**：表哈希取决于 PyYAML 解析后的 JSON 文本，PyYAML 版本不同可能差一个字节。所以：构建主数据的地方都钉 `pyyaml==6.0.4`（`pyproject.toml` 的 play 组、`master-update.yml`、`master-publish.yml`）；一个共用函数算表哈希（日程校验、`pack_master.py`、`bump_master.py` 都调它）；`master-update.yml` 和 `master-publish.yml` 在构建完以后复算日程依赖的那几张表，和代码里的 `master_tables` 对不上就失败、不发布（升级 PR 里会直接看到）。
- 日程对不上时的报错信息补一句怎么办：安装模式提示「到设置页更新游戏数据」，开发者模式提示跑 `fetch_master.py`。
- **数据需要的系统版本**：日程表之外，引擎读的其余几百张表如果改了结构，旧程序也可能出错。用 P1 的版本要求写法：代码里一个常量 `MASTER_REQUIRES_HIRO`（初值 `">=0.2.0"`，只在「旧程序读新数据会出问题」时手动改成新的下限），`pack_master.py` 把发布时 main 上的值写进 manifest 的 `requires.hiro`；客户端用 P1 的版本比较函数判断本机系统版本满不满足，不满足就拒绝更新，原因同「需要新程序」。平时不改它，新数据照常能更新。

### 4. 数据放在哪：`HIRO_HOME/master`

```
HIRO_HOME/master/
  current.json                 指针：{"commit", "database": "<提交>/catalog.sqlite", "game_db": "<提交>/game.db", "manifest_sha256"}
  <提交>/catalog.sqlite
  <提交>/game.db
  <提交>/manifest.json
```

- `Catalog`、`master_ready()`、`sim_catalog_path()` 改成从一个「主数据目录」读，规则：
  1. 设了环境变量 `GAKUMAS_MASTER_DIR` 就用它；
  2. 否则看是不是**安装模式**：代码目录（仓库根）就是 `HIRO_HOME/src`（桌面版装出来的那份），是就用 `HIRO_HOME/master`；
  3. 其余情况（开发者的仓库和各个 worktree）用仓库自己的 `vendor/gakumas-player/data/master`，和现在完全一样。即使默认 `HIRO_HOME` 下有 `master/`，开发者的 worktree 也不读它，各 worktree 钉的版本互不干扰，`master-update.yml` 的新旧对照测试也照旧读当前 checkout 的数据。
- `gakumas_exam` 是引擎目录，不认识 `HIRO_HOME`，所以由 hiro 在启动时按上面的规则算出目录、写进 `GAKUMAS_MASTER_DIR`，引擎只认这个环境变量。
- `hiro data update` 只在安装模式（或设了 `GAKUMAS_MASTER_DIR`）下写数据；开发者模式下运行它直接提示「开发环境用 fetch_master.py」。
- `game.db`：指针里有 `game_db` 时用它；`HIRO_MASTER_DB` 仍然最优先。仓库里的 `cache/master/game.db` 只在开发者模式（数据在仓库目录）时用。
- 每个版本一个目录：切换只改 `current.json`（先写临时文件再替换），上一版留着可以回退。保留当前版和上一版，更早的删掉。

### 5. 更新命令：`hiro data`

新命令组（Python，`src/hiro/cli/` 下新文件），界面和安装脚本都调它：

- `hiro data status`：当前版本（提交、日期）、数据目录、`game.db` 是否就绪。
- `hiro data check`：读 `master-latest.json` 和新版 manifest，回答：有没有新版本；要变的表几张、要下载多少字节；能不能更新（见下面的「拒绝条件」）。不下载表数据。
- `hiro data update [--commit <提交>] [--full]`：更新到最新（或指定）版本。逐行输出 JSON 进度，给界面显示。

**更新步骤**：

1. 读指针和 manifest，校验 `schema`。和当前版本相同就结束。
2. **拒绝条件**（任何一条都不更新，返回白话原因）：
   - 有局在跑（`HIRO_HOME/jobs` 里有没结束的任务）：「正在打局，打完再更新」。
   - 新版本里日程依赖的表和本机程序的 `master_tables` 对不上，或者本机系统版本不满足 manifest 的 `requires.hiro`：「这次数据要新版初星助手程序」，界面上给 P3 的「更新程序」入口（P3 做完之前只写原因）。
3. **算要下载什么**：本机当前库的 `table_sha256`（没有就当场算）对比 manifest。本机没有数据、加了 `--full`、或者要下载的表合计超过整包的一半，就下整包；否则只下变了的表。
4. **下载并校验**：每个文件下载到临时位置，按 manifest 的 SHA256 校验，不对就重试一次，再不对就失败。
5. **组装** `HIRO_HOME/master/<新提交>/catalog.sqlite.building`：按 `build-master.py` 的结构建表；没变的表从当前库整表拷过来，变了的表从下载的文件写入（payload 用 zlib 重新压缩）；按 `build-master.py` 的规则重建 `cards`；`metadata` 写 manifest 的 `snapshot` 和 `table_sha256`。最后逐表重算哈希，必须和 manifest 全部一致，再改名成 `catalog.sqlite`。
6. 生成同目录的 `game.db`（`hiro.state.master_db.build`）。
7. 原子替换 `current.json`。
8. 收尾：重新同步攻略站资料库（`catalog sync`）；让后台服务退出，下次调用时用新数据拉起（服务里缓存着旧的主数据）；删掉更早的版本目录。

第 1–6 步任何一步失败：删掉新版本目录里的半成品，`current.json` 不动，返回失败原因。

**迁移**：已经装好的机器，`HIRO_HOME/master` 还不存在。第一次 `hiro data update` 时把仓库里的现有数据当作「当前库」来算差异（能少下一点），新数据写进 `HIRO_HOME/master`；之后就都从 `HIRO_HOME/master` 读。仓库里的旧数据不删（开发者可能在用）。

### 6. 初星助手界面

设置页「运行环境」一节里加「游戏数据」一块（设置插件 `app/plugins/settings`，不新建插件）：

- 平时一行：「游戏数据：edc305a（2026-11-16）」，旁边「检查数据更新」按钮（和「版本与更新」的「检查更新」分开）。
- 有新版本：「有新数据：xxxxxxx（日期）· 改了 N 张表，约 X MB」，主按钮「更新」。
- 更新中：显示 `hiro data update` 的进度行（下载 3/12 张表、组装、重建主数据库），按钮禁用。
- 有局在跑：「更新」禁用，旁边写「正在打局，打完再更新」。
- 需要新程序：不给「更新」按钮，写原因。
- 完成：「已更新到 xxxxxxx」；界面的资料库缓存清掉重读（`common.Shared.Reset()`）。
- 失败：写原因，当前数据照常可用。
- 检查时机：初星助手启动后在后台查一次（一天最多一次），打开设置页时也查；只提示，不自动下载。

### 7. 安装脚本

`setup.sh` / `setup.ps1` 第 4 步改成：先 `python -m hiro.cli.main data update`（下载数据包，约 6 MB）；失败再退回现在的 `fetch_master.py` + `hiro.state.master_db`。步骤标题和提示文字跟着改。

## 测试与验收

- `pack_master.py`：从一个小的假 `catalog.sqlite` 导出，再用 `hiro data update` 的组装逻辑装回来，`records`、`cards`、`metadata` 与原库一致；表哈希稳定（同一份库导两次逐字节相同）。
- 组装：只给变了的表、其余从旧库拷，结果和从整包装出来的逐表一致；某张表哈希不对时整次失败、`current.json` 不动。
- 拒绝条件：有活任务、日程表对不上，各自返回对应原因，不下载。
- 日程校验：表哈希一致时认、不一致时 `Unsupported`；旧库没有 `table_sha256` 时当场算。
- 目录选择：`GAKUMAS_MASTER_DIR` / `HIRO_HOME/master` / 仓库目录三种情况都能读到；开发者不设任何东西时行为和现在一样。
- 端到端（本机）：用 d31baf6 和 edc305a 两版各打一个数据包放在本地 HTTP 服务上，从 d31baf6 更新到 edc305a，只下载变了的表；更新后引擎、`game.db`、偶像卡编号比对都能用；中途杀掉进程后当前版本仍可用。
- 工作流：`actionlint` 通过；合入后手动触发 `master-publish` 发一次 edc305a，再在一台干净的 `HIRO_HOME` 上跑安装脚本，确认走的是下载数据包。
- 界面：设置页的几种状态（平时、有新版本、更新中、打局中禁用、需要新程序、失败）用 mygo 的离屏测试各画一次。

## 留给实现者的

- `hiro data` 各子命令的输出字段和进度行的具体格式（只要界面能逐行显示）。
- 「要下载的超过整包一半就下整包」的阈值可以按实测调。
- Release 里旧版本数据保留多少个（建议保留最近 10 个版本，更早的删掉）。
- 让后台服务退出的方式（已有接口能用就用；没有就加一个只认本机令牌的退出请求）。
- 一天一次的检查时间记在哪（`HIRO_HOME` 下的小文件就行）。

## 我替你做的决定（请过目）

1. **按表更新，不按行。** 实测 d31baf6 → edc305a（隔 10 天）：整包 5.7 MB，按表要下 5.4 MB，按行也要 3.5 MB。数据本来就要按表拆开校验，按表下载几乎不增加复杂度；每天跟着上游更新时，每次变的表少，按表就能省下大部分。按行需要另一套补丁格式，这次不做。
2. **数据包用「每张表一个 JSON 行文件」，不直接发 `catalog.sqlite`。** 整包 5.7 MB 对 38 MB，而且按表校验、按表下载都靠这个格式。
3. **数据放 `HIRO_HOME/master`**，按版本分目录，`current.json` 切换，保留上一版可回退。
4. **托管在 GitHub Release**，下载地址可以用环境变量 `HIRO_MASTER_URL` 换；国内镜像以后再说。
5. **只提示、不自动下载**：启动后一天查一次，更新要使用者点。
6. **日程依赖的表变了就拒绝更新**，提示等程序更新；不做「数据新、日程旧」时的部分可用。
7. **界面放在设置页「运行环境」里**，不新建插件。
8. **更新完让后台服务退出重启**，不在服务进程里热替换主数据。
9. **安装模式才用 `HIRO_HOME/master`**：判定规则是代码目录就是 `HIRO_HOME/src`；开发者的仓库和 worktree 一律读仓库里的数据，行为不变。
10. **钉 `pyyaml==6.0.4`，表哈希以 CI 构建为准**，CI 复算日程表哈希，对不上就不发布。
11. **数据用 P1 的版本要求写法声明需要的系统版本**（`requires.hiro`，代码常量 `MASTER_REQUIRES_HIRO` 手动维护），挡住「旧程序配新数据」；日程表之外的改动平时不拦。
12. **发布细节**：Release 名带格式版本（`master-v1-<提交>`）；构建或打包脚本变了也重发；手动发非主线提交时不动 `master-latest`。

## 和其他项目的关系

- **P1 版本体系**：用它的版本要求写法和比较函数；版本页「游戏数据」一行就是这里的版本，旁边加「检查更新」。P1 让桌面版安装出来的 `HIRO_HOME/src` 带 `.hiro-release.json`，本文「安装模式」的判定（代码目录就是 `HIRO_HOME/src`）不变。
- **P3 程序更新**：用户 11-26 选了「要管程序更新」（原「待定」的方案 B），由 P3 做。本项目碰到「这次数据要新版程序」时只拒绝更新、写原因，并在 P3 做完后接上它的「更新程序」入口。
- **监督会话总账 A18（Release 的 Latest 不再被抢）**：数据包 Release 一律 `--latest=false`，和它的修法一致。

## 工作量

一个中等项目，涉及三块：Python（打包脚本、`hiro data` 命令、主数据目录、日程校验改法、安装脚本）、CI（发布工作流）、Go（设置页一块）。按现在的节奏，实现加测试大约 1 天，合入后还要在 GitHub 上实际发一次数据包、在干净环境里装一次来验收。

## 第 3 版：11-29 按现状调整（用户 11-29「这两个我们也做一下吧」，开始实现）

11-26 以后 main 变了：#209 已经发预构建整库（Release `master-<提交 12 位>` 里的 `master-<提交 12 位>.sqlite.gz`，解压出来就是 `catalog.sqlite`，约 38 MB，`fetch_master.py` 先下它、失败退回 YAML）；
P1 版本体系还没做；P3 程序更新换成了 PR #224 的最小版（mygo 应用内更新 + 重启后自动「更新运行环境」）。以下几条盖过上文：

1. **整包就用 #209 的 `master-<提交 12 位>.sqlite.gz`**，不再另做 `all.jsonl.gz`。按表文件（`t.<表名>.<sha16>.jsonl.gz`）和 `manifest.json` 加到同一个 Release `master-<提交 12 位>` 里（不改名成 `master-v1-…`；manifest 的 `schema` 管格式版本）。manifest 的 `all` 换成 `full: {"asset": "master-<提交 12 位>.sqlite.gz", "sha256", "bytes"}`，指向 #209 的那个文件（客户端只认这个名字，别的整份清单拒绝；打包脚本 `pack_master.py` 也按这个名字打）。已发过整库、没有 manifest 的 Release（比如现在的 `master-928da0de7285`）由工作流补传按表文件和 manifest。
2. **发布放在现有 `master-update.yml` 的 `publish-prebuilt` 任务里**扩展，不新建工作流；它同时更新固定 Release `master-latest` 里的 `master-latest.json`（`--latest=false`）。
3. **系统版本和版本要求（P1 没做之前的最小版）**：Python 新增 `hiro.version`：`system_version()` 先读环境变量 `HIRO_APP_VERSION`（初星助手调命令时传，见第 6 条），再读 `HIRO_HOME/src/.hiro-source.json` 里 `source=tag` 的 `desktop-v<版本>`；都没有（开发环境）返回 None，视为满足。`satisfies(version, spec)` 支持 `>=x.y.z[-pre]`，按语义化版本比较（预发布小于正式版、`rc.10` 大于 `rc.9`）。`MASTER_REQUIRES_HIRO` 初值 `">=0.1.1-rc.15"`（能读数据包的第一个版本）。P1 做的时候换成它的实现。
4. **「需要新程序」**：拒绝更新的原因写「这次游戏数据要新版初星助手：到设置 →「版本与更新」先更新程序」（#224 合入后那里就有入口；没合入时也只是一句话）。
5. **界面**：设置页「运行环境」里加「游戏数据」一块（上文第 6 节）；启动后台查一次、一天最多一次，时间记在 `HIRO_HOME/master/last-check.json`。
6. **初星助手调 `hiro` 命令时带 `HIRO_APP_VERSION=<mygo.App.Version()>`**（`app/hiro.go` 组环境的地方），给第 3 条用。
7. **第一次在 GitHub 上真的发数据包**（手动触发工作流给 928da0d 补传按表文件）算「第一次对外发布新种类的东西」，合入后请示再做。实现阶段的端到端用本机 HTTP 服务。
8. **发布只能手动触发**（11-29 评审 blocker）：`master-update.yml` 去掉 push 触发，`publish-prebuilt` 只在 `workflow_dispatch` 时跑，合入本 PR（以及以后的主数据升级 PR）都不会自动写任何 Release。第一次发布要等使用者点头后，在 Actions 页从 main 手动触发；以后每次升级 PR 合入后也是手动触发一次。写 `master-latest` 指针前取 main 当前 `fetch_master.py` 的 `DEFAULT_COMMIT`，和本次发布的提交不同（重跑旧提交的任务）就只补 Release、不动指针，免得把指针指回旧版本。
