# 初星助手的两种更新：应用内更新（发版）和本机换代码（2026-11-29）

用户 11-29：「以后更新 desktop 能不能在应用里完成」，两样都要：对外发版后应用里点一下就更新；不发版时本机直接换成新代码试。
版本体系设计（`2026-11-26-version-system-design.md`）把应用内更新排在 P3，这里是它的最小版。

## 一、应用内更新（发版）

- **签名**：mygo 自带的签名自动更新。私钥只在两处：Bitwarden「hiro-gakumas-hero mygo update key」、GitHub 仓库 Actions 密钥
  `MYGO_UPDATER_PRIVATE_KEY`（本机生成后已删）。公钥在 `app/mygo.json` 的 `updates.publicKey`，`github` 是本仓库，`tagPrefix` 是 `desktop-v`。
  私钥丢了，装出去的应用就再也收不到更新；换钥匙要所有人手动装一次新包。
- **CI**（`.github/workflows/desktop.yml`）：推 `desktop-v*` 标签时构建步骤带私钥签名（缺密钥直接失败），多出
  `chu-xing-zhu-shou-<版本>-<平台>.tar.gz`、`update-<平台>.json`（以后还有 `.delta`），跟安装包一起传到同名 Release。PR / 手动触发不签。
- **应用里**（设置 →「版本与更新」，`app/plugins/settings/update.go`）：
  - 写「界面 x · 程序 y」；程序是本机代码时写分支和提交。
  - 「接收测试版（rc）」：缺省只收正式版；勾上也收预发布（rc 都标成预发布）。
  - 「检查更新」；打开 8 秒后自动查一次，查到了侧栏底部出「有新版本 x · 去更新」。
  - 「下载并重启」：有任务在跑或有确认卡在等时不能点（关掉初星助手会停掉任务）。下载、验签名、换掉自己，记一个标记
    （`HIRO_HOME/upgrade-runtime-after-relaunch`）再重启；重启后读到标记，自动「更新运行环境」，把 Python 程序换成同版本的发布版。
  - 本机构建的开发包、装在写不进去的位置时（mygo `Updater.Enabled()` 为 false）不出按钮，写去 Release 页下载。
- **第一次**：rc.14 及以前的包没有更新功能，要手动装一次带更新功能的包；之后都在应用里更新。

## 二、本机换代码（不发版）

`tools/desktop/local-update.sh --app <初星助手.app> --home <HIRO_HOME> [--launch <脚本>]`（Mac）：

1. 有任务在跑就拒绝（`--force` 才换）。
2. 在当前仓库打包界面（`go tool mygo build -platform darwin/<arch>`）。
3. 只关 `--app` 这一份初星助手（按可执行文件路径认），后台服务一起停。
4. 旧 `.app` 改名 `.bak-<时间>`（留最近 2 份），换上新包。
5. 仓库跟踪的文件 + 没被忽略的新文件拷进 `HIRO_HOME/src`（`.venv`、游戏数据、缓存不动；运行环境是可编辑安装，拷过去就生效）。
   `pyproject.toml` 变了会提示去「重装运行环境」。
6. `.hiro-source.json` 写 `source=local`、分支、提交（有未提交改动带 `-dirty`），原来的记在 `before_local`。
7. 用 `--launch` 的脚本（验收环境自己的 `launch.sh`）或 `open --env HIRO_HOME=…` 打开。

本机代码平时不提示「版本不一致」。以后应用内更新到发布版时，重启后的自动「更新运行环境」会把程序换回同版本的发布版（`app/upgrade.go` 的 `sourceIsLocal`）。

## 三、发一个版本的步骤

1. 改 `app/mygo.json` 的 `version`，合入 main。
2. 推标签 `desktop-v<版本>`（带「-」的是测试版：预发布、不占 Latest）。
3. 等 CI 的 release 任务传完；装着的应用（正式版 / 勾了测试版的）就能在设置里看到新版。

## 评审后补的（#224，11-29）

- 主包 `Settings` 补 `beta_updates`（设置经 JSON 往返，少了字段「接收测试版」存不住）。
- 下载期间开了任务：装好后不重启，显示「新版已下载好，重启后生效」+「现在重启」（任务结束后才能点）。
- 「重启后接着更新运行环境」的标记一律取走，用不上也清；`local-update.sh` 换完也清，免得以后把本机代码换回发布版。
- 程序是本机代码时，「运行环境」给「更新运行环境」按钮（自动换回失败后能手动再试）。
- 检查途中改了「接收测试版」：旧结果丢掉，按新设置再查。侧栏「有新版本」跳到「运行环境」标签页。
- 自定义 `HIRO_HOME` 时重启带 `--hiro-home=…`（mac 经 open 重开不带环境变量），启动时认这个参数。
- `desktop.yml`：标签和 `app/mygo.json` 的版本不一致就失败。
- `local-update.sh`：查不到任务状态就拒绝（`--force` 才换）；参数转绝对路径；工作区删了没暂存的文件不拷。

## 没做的

- Windows 的本机换代码脚本。
- 更新说明：mygo 从 `CHANGELOG.md` 读，仓库没有这个文件，应用里只写版本号（要加就每个版本都得写一节，否则构建失败）。
- macOS 公证、Windows 代码签名：和这里的更新签名无关，见 `docs/code-signing-policy.md`。
