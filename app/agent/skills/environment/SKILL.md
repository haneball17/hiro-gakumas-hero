---
name: environment
description: 运行环境和平台问题：自检各项怎么看、缺了怎么重装、DMM / MuMu / PlayCover 的常见坑
---

# 运行环境

## 先跑 doctor

`doctor` 每项给 ok（true 没问题 / false 要处理 / null 程序判断不了）、detail（现状）、next（下一步）。按 next 告诉玩家怎么做，不要自己编步骤。重点几项：

| id | 看什么 |
|---|---|
| python | 运行环境装好没有。坏了：「设置 → 运行环境 → 重装运行环境」 |
| game_images | 识别用的游戏原图（技能卡 / 偶像卡 / 饮料）的张数。正常约 1916 / 504 / 29；某一类是 0 或少一大截 = 下载没成功，选卡、选饮料会全部认不出 → 重装运行环境（约 125 MB，网络差时开代理） |
| ocr | 文字识别用哪个后端。SIMD 没装好会退回 RapidOCR，能用但慢 |
| catalog | 游戏资料库（中文卡名）。没有就「设置 → 运行环境 → 更新资料库」 |
| platform | 游戏连没连上、平台对不对 |
| model | 模型配好没有 |

## 平台常见坑

**Windows · DMM 版**
- DMM 客户端以管理员身份运行，初星助手也要以管理员身份运行，否则截不到画面、点不到。向导里有「以管理员身份重新打开」。
- 只认真实鼠标：运行期间不要动鼠标，游戏窗口不要切到前台（前台时点击会变成长按）。
- 缺省必须是日文原版客户端（`HIRO_DMM_LOCALE=ja`），未验收的汉化补丁会让文字识别失效并被拦截。
- 仅已核定的 Hosted 简体中文组合（`GakuLoader v1.2.2` + `GakuAutoTools f08dc05` + `GakuLocalify Hosted v3.6.2+gaku.2`）可在显式设置 `HIRO_DMM_LOCALE=zh-CN`（或在设置页选「简体中文（GakuLocalify）」）后使用；关闭该开关不会卸载玩家的汉化插件。详情与回滚见 `docs/dmm-zh-coexistence.md`。
- 诊断 DMM 状态时先跑 `doctor`（或 `doctor --probe`）看 `dmm_diagnosis`（安装 / 会话 / 任务三级结论与脱敏阶段标签：`未安装` / `插件未激活` / `翻译资源未就绪` / `画面未核对` / `可以运行` / `需要人工接管`）。

**Windows · MuMu 12**
- 走 ADB，后台运行不占鼠标；hiro 进程约占 3 GB 内存，内存紧时会卡。

**macOS · PlayCover**
- 必须用 hguandl 的 PlayCover 分支，并在游戏设置里打开 `maaTools`；原版 PlayCover 不行。
- 横屏 LIVE 进全屏需要「辅助功能」权限（系统设置 → 隐私与安全性 → 辅助功能，勾上初星助手）。
- 电脑锁屏时截图是空帧，任务会报读不到画面。

## 游戏本身

- 游戏内声音建议全关（设置 → 声音），程序不动电脑音量。
- 换日（日本时间 5 点）、登录奖励等弹窗程序会自动点过；碰到没见过的弹窗会停下等人。
