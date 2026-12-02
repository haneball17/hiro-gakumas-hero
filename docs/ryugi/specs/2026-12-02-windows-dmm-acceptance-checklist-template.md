# Windows DMM 最小验收清单与跨版本证据模板

> 基于 2026-12-02 Windows DMM 首稳版最终候选（`hiro` `807071cb`，延续自 `41963a57` / `195fee58` + `GakuAutoTools` `0.2.0-candidate`）与历史分段基线（`hiro` `0061eb64` / `4261f2ce` / `acfab9ad` / `e86ac3fb`）沉淀。原始截图、trace、安装账本与账号信息均留在本机，本模板仅记录脱敏结果与本机定位方式。本轮（`807071cb`）仅完成离线修复、回归与只读资产核对，未执行实机操作。

---

## 1. 固定版本清单模板

每次发布或跨版本复验前，必须锁定并核对以下资产与哈希：

| 组件 | 路径 / 标识 | 版本 / 提交 | SHA256 / 核对方式 |
|---|---|---|---|
| 游戏本体 | `E:\game\gakumas\gakumas.exe` | 例：`6000.0.77.8976541`（Ver. 3.6.1） | `Get-FileHash ... -Algorithm SHA256` |
| Loader | `E:\game\gakumas\version.dll` | 例：GakuLoader `1.1.0` | `Get-FileHash ... -Algorithm SHA256` |
| 插件 | `E:\game\gakumas\GakuLoader\plugins\GakuAutoTools.dll` | 例：`0.2.0-candidate` | `Get-FileHash ... -Algorithm SHA256` |
| 回滚备份 | `%USERPROFILE%\.hiro\dmm-backup\<tag>\GakuAutoTools.dll` | 例：`v0.1.0` | 与账本 `dmm-install-ledger.json` 一致 |
| `hiro` 代码 | 仓库分支与 commit SHA | 首稳：`0061eb64` / 后继：`4261f2ce` | `git rev-parse HEAD` |
| 主数据 | `vendor/gakumas-player/data/master` & `cache/master/game.db` | 例：`928da0d` | `hiro data status` + `game.db` SHA256 |
| 能力集 | `GakuAutoToolsDevice.probe_capabilities()` | 含 `r2_exam_direct`、`bound_graceful_exit` 等 | 实机 `/status` 核对 |
| 关键策略/样本 | 偶像、主属性、支援/回忆编成号、状态来源、R2 对照开关 | 例：`i_card-skin-hrnm-3-017` / `Da` / `4,5` / `SimScreenExamStateSource` / `HIRO_DMM_R2_DUAL_COMPARE=0` | 本机运行日志与 `run.json` |

---

## 2. 变更分级与复验范围矩阵

| 变更类型 | 离线回归 | 实机短场景 | 完整 H.I.F 实机（选拔→本战→LIVE→回忆保存） | 安装门禁 / 回滚与旧版复启 |
|---|---|---|---|---|
| **仅文档 / 离线工具 / 单测** | 必跑（定向 + 受影响模块） | 不必 | 不必 | 不必 |
| **`hiro` 非主循环小改（如报告/诊断）** | 必跑（定向 + 新增单测） | 必跑受影响入口（`doctor`、`game screen`） | 跨版本对照时跑 1 局 | 切回首稳版 commit 验证官方复启 |
| **`hiro` 主循环 / 育成 / 考试 / 设备层改动** | 必跑（定向 + Python/Go 全量对照基线） | 必跑受影响短场景（点击滑动、改名取消、冻结、最小化、`keepBottom` 等） | 必跑（含 R2 单次缺字段故障注入） | 切回首稳版 commit 验证官方复启 |
| **GakuAutoTools 插件 / GakuLoader / 游戏本体升级** | 必跑（Python + Go + 插件单测） | 全部短场景 + 四入口全覆盖 | 必跑（含 R2 单次缺字段故障注入） | **必跑**：`pending_verify` 门禁 → 回滚旧版复启 → 重装提交 |

---

## 3. 执行过的最小验收清单（首发 & 跨版本通用）

### 3.1 离线与发布回归门槛
- [x] **离线（`807071cb`）** R2 默认（`SimScreenExamStateSource`）与备用（`DmmR2ExamStateSource`）路径单测及整局单次注入、正常 `new`/`resume` 入口持久化续用（含 `new → resume → 同名 new → 续跑新局` 独立身份分配与 `segments` 解析）单测通过（`tests/test_dmm_r2_direct.py` + `test_play_game.py` + `test_runtime_play.py` + `test_exam_max_hp.py`：`58 passed, 2 skipped`，不稳定/过期/遮挡/已缺字段不消耗注入，同局再挑战、不带手工环境变量的独立进程 `resume` 均不重复注入，同名 `--trace` 新开局独立分配身份并正确续跑）。
- [x] **离线（复用 `41963a57` 并经 `807071cb` 定向复核）** 满格换饮料滑入稳态、名称核对、单次确认提交（漏读后弹窗仍在不重发、延迟成功、未知结果安全停机）与溢出页滚出页头恢复（`src/hiro/produce/drink_swap.py`、`tests/test_drink_swap.py` + `tests/test_drink_overflow_scroll.py`）；AP 补药弹窗滑入稳态与确认后正向可对账证据校验（阻断堆叠弹窗背景误认与模糊页面词，覆盖延迟 toast 与 AP 对账，`src/hiro/loop/ap_refill.py`、`tests/test_ap_refill.py` + `test_ap_open_hif.py` + `test_opening.py`）。
- [x] **离线（`807071cb`）** 定向 DMM 回归全绿（18 文件：`227 passed, 60 skipped`，含 `test_exam_max_hp.py` 及 `deciders.py` `target_hp` 回归）。
- [x] **离线（`807071cb`）** 最终候选 `807071cb` 统一 Windows UTF-8（`PYTHONUTF8=1 PYTHONIOENCODING=utf-8 PYTHONPATH=src`）Python 全量回归：`3439 passed, 1079 skipped, 28 failed`（较 `41963a57` 新增 1 passed、零新增失败，28 失败与既有 Windows 基线一致）；`app/` Go 检查：`go vet ./...` / `go build ./...` 退出码 `0`，`go test ./hiroapi ./plugins/start ./plugins/settings` `107 passed`，`go test ./...` `526 passed, 18 failed, 20 skipped`（18 失败同基线）。
- [x] **历史复用** 插件如有改动，插件本地构建与单测通过（本轮插件未改动，沿用 `6F87A0C4D9E449C6DCCB56E6BBD04BB8A79DCC442F42C7BB34705F2F2D46C02A` / `0.2.0-candidate`）。

### 3.2 实机入口与短场景门槛
- [x] **历史复用（`e86ac3fb` / `0.2.0-candidate`）** **三入口核对（CLI / auto / play_game）**：Windows `auto`（`open_device('auto')` → `GakuAutoToolsDevice`）、DMM CLI（`python -m hiro.cli.main doctor` / `game screen` 出图 `720×1280`）、正常入口 `tools/play_game.py`（走 `GakuAutoToolsDevice`）。
- [x] **实机补齐（`807071cb` + `0.2.0-candidate`）** **初星助手 `app` 正常入口**：`app/` Go 后端 `107 passed`，且通过 `Hiro.Call` 实测 `game screen`（exit=0, `720×1280`）与 `doctor`（exit=0）连通实机 DMM 会话。
- [x] **历史复用（`0.2.0-candidate` / `e86ac3fb`）** **后台点击与滑动 / 编成改名取消 / 最小化与还原**：历史版本一致实机证据可用；`807071cb` 整局实机随局复验通过。
- [x] **历史复用（`0.2.0-candidate`）** **`keepBottom`**：`set_keep_bottom(True)` 置底后 `preview_screenshot()` 正常（`1280×720`, `frame_source='present'`），`/status` 核对 `keepBottom=true`。
- [x] **历史复用（`0.2.0-candidate`）** **并行只读预览与人工接管**：`DmmOperationLease` 占位阻断竞争自动任务（`OperationLeaseBusyError`），只读预览不受阻塞。
- [x] **实机补齐（`807071cb` + `0.2.0-candidate`）** **未知输入冻结与确认恢复**：在 `PID=42024` 实机会话注入 1 次 `_PostSendTransportError`，仅发 1 次请求（`calls=1`）触发 `InputFrozenError`（`is_input_frozen=True`），二次 `tap` 阻断仍为 `calls=1`，经 `confirm_manual_recovery()` 恢复抓帧 `(1280, 720, 3)`。
- [x] **实机补齐（`807071cb` + `0.2.0-candidate`）** **LIVE 两类异常与持续抓帧异常**：实机验证 `FrameValidationError` 安全停机与抓帧恢复，且选拔第 16 天实机遇到非 LIVE 过渡黑帧触发 `FrameValidationError` 安全停机；选拔 `qualify-3` 后自然进入 LIVE，由 `HIRO_LIVE=auto` 正常点击右上角 `SKIP` 跳过完成。
- [x] **实机补齐（`807071cb` + `0.2.0-candidate`）** **绑定正常退出**：`close_at_exit()` 正常退出绑定 `PID=42024` 与 `PID=21728` 且保持 `DMMGamePlayer` 运行，官方 `C:\Users\haneball\Desktop\gakumas.lnk` 拉起就绪。

### 3.3 整局 H.I.F、自动补 AP 与 R2 故障注入门槛
- [x] **历史复用（`e86ac3fb` / `0.2.0-candidate`）** 开局前 `tools/check_settings.py` 5 项快进/跳过全 `ON`，游戏处于干净首页（`AP 11/100`）且无遗留未完成培育。
- [x] **实机补齐（`abfb0e99` + `0.2.0-candidate`）** 选拔开局自然触发 AP 不足（`7/100`，缺口 13，预留 20）：`dmm-stable-v5` 开局 `ap_refill.refill()` 实测使用 2 瓶 AP ドリンク凭 `toast_used` 进入选拔（0 ジュエル；`AP 补充：缺 13（预留 20，预期 2 瓶），实测使用数 2 瓶`）。
- [x] **实机补齐（`abfb0e99` + `0.2.0-candidate`）** `SELECT_DRINK` 满格换饮料与 `PDRINK_MAX` 离开均一次自动完成：`dmm-stable-v5` 选拔 `丢第 0 瓶「センブリソーダ」，收第 1 个候选（3.6s）` 及两次 `PDRINK_MAX` 离开均无停机通过。
- [x] **实机补齐（`abfb0e99` + `0.2.0-candidate`）** 选拔结束后 `tools/play_game.py --probe memory` 自动读出 3 项选拔回忆 `(1040, 2182, 1344)` 交接本战。
- [x] **实机补齐（`abfb0e99` + `0.2.0-candidate`）** 关闭双路对照（`HIRO_DMM_R2_DUAL_COMPARE=0`），`reports/runs/20261203-013809/events.jsonl`（`seq=82` 回退 / `seq=83` 恢复）与 `~/.hiro/dmm-r2-fault-state.json` 证实自动分配 ID `play-dmm-stable-v5-20261203-011352-34844`（`dp=4, field="score", snapshot_seq=177`）精确注入 **1 次**（`missing_or_invalid_field:score: 1`, `snapshot_unstable: 5`, `stale_snapshot_after_action: 1`, `direct: 36`, `vision: 7`）。
- [x] **实机补齐（`abfb0e99` + `0.2.0-candidate`）** **本战回忆保存完成验收**：`dmm-stable-v5` 本战观测到回忆生成结果页并留存 `traces/maindmm-stable-v5-20261203-013807/frames/memory_generated_result.jpg`（`75,395` B），随后 `finish.py` 回到干净首页 `home` 并经 `close_at_exit()` 正常退出绑定进程 `PID=34120`。
- [x] **全自动零人工操作整局口径（`1/1` 达标）**：`abfb0e99` + `0.2.0-candidate` 运行 `tools/play_game.py --idol i_card-skin-hrnm-3-017 --main-attr Da --tag dmm-stable-v5 -- --no-llm` 全程 **0 次中断、0 次续跑、0 次人工接管** 一次通关（`exit=0`，总耗时 `36.8 min`：选拔 `qualify-1` `26,354` / `qualify-2` `121,647` / `qualify-3` `147,164` + 自然进 LIVE 跳过 + 回忆 `(1040, 2182, 1344)` 交接 + 本战 R1 `134,809` / R2 `88,743` 总分 `223,552` 第 3 名；另 `dmm-stable-v4` 选拔亦零中断跑完 209 步 `exit=0`）。**离线回归**：22 文件 DMM `185 passed, 141 skipped`、Python 全量 `3451 passed, 1080 skipped, 28 baseline failed (0 new)`、Go `vet/build/107 passed` + 18 baseline failed (0 new)。**放行结论：本地验收全部达标（按约束暂不 `git push` 或创建远程 GitHub Release）**（详细评审见 `reports/roadmap-planner/dmm-first-stable/RELEASE_REVIEW.md`）。

### 3.4 正常入口门禁与回滚复启门槛
- [x] **实机补齐（`807071cb` / `0.2.0-candidate`）** `rollback_to_previous()` 恢复旧版 `v0.1.0` DLL（SHA256 `C5B4F123...`），官方 `gakumas.lnk` 拉起 `/health`（`version='0.1.0'`）与基本抓帧 `(1280, 720, 3)` 正常。
- [x] **实机补齐（`807071cb`）** `stage_and_install` 重装 `0.2.0-candidate` 后处于 `pending_verify`（`tx-1796213879857`）：实机验证 `assert_normal_tasks_allowed()` 抛 `PendingVerificationBlockedError`，且正常入口 `python -m hiro.run_hif new --mode qualify ...` 被实际拦截并返回退出码 `3`。
- [x] **实机补齐（`tx-1796213879857`）** 官方拉起并经 `verify_and_commit()` 原子提交 `committed`（`0.2.0-candidate`、`frame_source='present'`、SHA256 `6F87A0C4...`、`configs=[]`）；前后快照核对游戏目录 `GakuLoader/` 未托管文件（`Logs/gakuloader.log` `356,736` → `381,478` B）完整保留。

---

## 4. 可复用跨版本逐局证据模板

| 对比维度 | 历史首稳基线（不可比旧分段） | 上轮收尾候选（`acfab9ad`） | 本轮首稳最终候选（`e86ac3fb` 实测） |
|---|---|---|---|
| `hiro` 提交 / 插件版本 | `0061eb64` / `0.2.0-candidate` | `acfab9ad`（含 `b0b6bc7b`）/ `0.2.0-candidate` | `e86ac3fb` / `0.2.0-candidate` |
| 样本配置（偶像/主属性/编成/策略） | `i_card-skin-hrnm-3-017` / `Da` / `4,5` / `SimScreen` | 同左（`--no-llm`） | 同左（`--no-llm`） |
| 全自动整局口径 & 启动/续跑 | `0/1`（选拔 2 次启动+1 最小化续跑+1 人工接管；本战 1 启动+2 续跑+1 人工接管） | `0/1`（选拔 1 启动 + 1 `SELECT_DRINK` 接管 + 2 续跑完赛；回忆自动交接；本战 1 启动自然补 AP + 1 `SELECT_DRINK` 接管 + 1 续跑完赛） | `0/1`（选拔 1 首次开局失败 + 1 正常开局 + 1 溢出页下划复位 + 2 续跑完赛，自然补 AP 2 瓶 & `SELECT_DRINK` 自动换；本战 1 启动 + 1 轮间修复续跑完赛） |
| R1 / R2 分数与总分（样本观测） | R1 `190,651` / R2 `117,734` / 总分 `308,385`（第 3 名） | R1 `219,541` / R2 `80,569` / 总分 `300,110`（第 3 名） | R1 `210,916` / R2 `102,709` / 总分 `313,625`（第 3 名） |
| R2 直读与故障注入（`3:score`） | `direct 88` / `vision 105`（3 次注入回退切回） | `direct 95` / `vision 28`（含 3 次注入 `score` 回退并切回：`missing=3, unstable=20, stale=5`） | `direct 26` / `vision 26`（整局精确 **1 次** `missing_or_invalid_field:score`，`snapshot_unstable: 25`） |
| 考试内 `shot_to_tap` 耗时（分开采样） | 全场合计 `n=121`，中位 `328.0 ms`，p90 `781.0 ms`（uinet） | **R1**（uinet）：`n=28`，中位 `297.0 ms`，p90 `344.0 ms`，最大 `3203.0 ms`；**R2**（uinet）：`n=97`，中位 `250.0 ms`，p90 `703.0 ms`，最大 `782.0 ms` | **R1**（uinet）：`n=29`，中位 `282.0 ms`，p90 `344.0 ms`，最大 `2281.0 ms`；**R2**（uinet）：`n=27`，中位 `281.0 ms`，p90 `671.0 ms`，最大 `2860.0 ms` |
| 回滚 / 切回复启验证 | 回滚 `v0.1.0` 官方拉起通过，重装 `0.2.0-candidate` 提交通过 | 回滚 `v0.1.0` 官方拉起通过 → 重装 `pending_verify` 正常入口拦截（exit 3）→ `verify_and_commit` 提交通过 | 回滚 `v0.1.0` 官方拉起通过 → 重装 `pending_verify`（`tx-1796202789460`）正常入口拦截（exit 3）→ `verify_and_commit` 提交通过 |

---

## 5. 假设后续变更走查示例

- **假设变更 X**：升级 `GakuAutoTools.dll` 至 `0.2.1`（新增某界面直读字段）并更新 `hiro` 适配层。
- **按本模板第 2 节判定**：命中「插件 + `hiro` 设备/策略改动」最高级别，必须执行：
  1. 离线：Python 全量回归 + Go 回归 + 插件构建与单测；
  2. 实机短场景：四入口全覆盖 + 后台点击滑动 + 改名取消 + 最小化/还原 + `keepBottom` + 只读预览/接管 + 未知输入冻结 + 绑定退出；
  3. 实机整局：1 局完整 H.I.F（关闭双路对照、单次注入 `3:score`、核对 `r2_direct` 与回忆保存）；
  4. 安装与回滚：`pending_verify` 门禁 → 回滚至 `0.2.0-candidate` 官方拉起验证 → 重新提交 `0.2.1` 账本。
