# 示例外部策略插件

演示怎么写一个给初星助手用的**外部策略插件**：考试总选第一个合法动作，「初」的授業页总选第一项。只为演示接口，别拿来实战。
完整说明见 [docs/plugins.md](../../docs/plugins.md)「6. 外部策略插件与插件市场」。

| 文件 | 内容 |
|---|---|
| `plugin.json` | 清单：`contributes.advisors` 声明能接管的决策点，`command` 用 `${HIRO_PYTHON}`（初星助手自带的 Python） |
| `advisor.py` | 插件本体：stdin / stdout 一行一条 JSON-RPC 2.0，只用标准库 |
| `release.yml` | 推 `v*` 标签就打包、上传到 gakumas.wiki 插件市场的 GitHub Actions 工作流示例 |

## 本地试

1. 初星助手 →「插件」页 →「已安装」栏 →「从文件夹安装」，填这个目录的路径，装好后点「同意并启用」。
2. 卡片上「接管」那一栏打开「考试出牌 · H.I.F」（或别的模式）。开关写进 `HIRO_HOME/strategy.json`（第一次写之前备份成 `strategy.json.bak`）。
3. 开一局。这一局的 trace 目录里有 `plugin-example-advisor.log`（插件的 stderr）和 `plugins.json`（插件定了几步、出错几次）。

从文件夹安装会把插件复制到 `HIRO_HOME/plugins/<id>`。改了这个目录里的 `advisor.py`，要从同一个文件夹重装、再同意一次才生效（临时调试可以直接改 `HIRO_HOME/plugins/<id>/advisor.py`，下一局起进程就用新的）。改了 `plugin.json` 一律要重装。
