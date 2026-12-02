# Windows DMM 最小验收清单与跨版本证据模板

> 基于 2026-12-02 Windows DMM 首稳版收尾候选（`hiro` `acfab9ad`，含 `b0b6bc7b` + `GakuAutoTools` `0.2.0-candidate`）与历史分段基线（`hiro` `0061eb64` / `4261f2ce`）沉淀。原始截图、trace、安装账本与账号信息均留在本机，本模板仅记录脱敏结果与本机定位方式。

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
- [x] R2 默认（`SimScreenExamStateSource`）与备用（`DmmR2ExamStateSource`）路径单测通过（视觉缺项不推进记忆与模拟、不稳定快照不消耗单次注入、健康帧只记账一次）。
- [x] 选拔回忆多图标宽框拆分（`tools/play_game.py`）、`サポートイベント効果 OK` 中断（`src/hiro/runtime/interrupts.py`）、AP 补药瓶数严格确认与防重提（`src/hiro/loop/ap_refill.py`）及「開始確認」页 AP 不足衔接（`src/hiro/runtime/opening.py`）离线单测通过。
- [x] 定向 DMM 回归全绿（`test_dmm_r2_direct.py`、`test_photo_page_home.py`、`test_finish.py`、`test_gaku_autotools_device.py`、`test_runtime_play.py`、`test_dmm_lifecycle.py`、`test_dmm_components.py`、`test_play_game.py`、`test_ap_open_hif.py`、`test_ap_refill.py`、`test_opening.py`、`test_support_event_interrupt.py`、`test_runtime.py`：`175 passed, 36 skipped`；`acfab9ad` 复测 `76 passed, 13 skipped`）。
- [x] Python 全量回归（`3413 passed, 1079 skipped, 28 failed`，零新增失败）& `app/` Go 检查（`go vet` / `go build` 退出码 `0`；`go test ./...` `526 passed, 18 failed, 20 skipped`，基线一致）。
- [x] 插件如有改动，插件本地构建与单测通过（本轮插件未改动，沿用 `6F87A0C4...`）。

### 3.2 实机入口与短场景门槛
- [x] **四入口核对**：Windows `auto`（`open_device('auto')` → `GakuAutoToolsDevice`）、DMM CLI（`python -m hiro.cli.main doctor` / `game screen` 出图 720×1280）、初星助手 `app` 后端对齐、`scripts/play.ps1 -Device dmm`（不触发 UAC、走 `gaku-autotools`）。
- [x] **后台点击与滑动 / 编成改名取消 / 最小化与还原**：版本一致可复用实机证据（`0.2.0-candidate`），且本轮整局开局与选拔/本战均完成后台点击与滑动。
- [x] **`keepBottom`**：`set_keep_bottom(True)` 置底后 `preview_screenshot()` 正常（`1280×720`, `frame_source='present'`）。
- [x] **并行只读预览与人工接管**：`DmmOperationLease` 占位阻断竞争自动任务（`OperationLeaseBusyError`），只读预览不受阻塞。
- [x] **未知输入冻结**：遇 `_PostSendTransportError` 仅发 1 次请求（`posts=1`）即触发 `InputFrozenError` 冻结后续输入，`confirm_manual_recovery()` 后恢复抓帧。
- [x] **LIVE 两类异常与持续抓帧异常**：LIVE 短黑自动恢复与持续黑帧区分（`black_frame_live_timeout` vs `black_frame_outside_live`）由 `test_gaku_autotools_device.py` 离线覆盖；持续抓帧异常在实机 `GakuAutoToolsDevice` 触发 `FrameValidationError` 安全停机且恢复后可抓帧。
- [x] **绑定正常退出**：`hiro.runtime.close_game.close_at_exit` 正常退出绑定 PID=75648 且保持 `DMMGamePlayer` 运行，随后官方 `schtasks` 拉起就绪。

### 3.3 整局 H.I.F、自动补 AP 与 R2 故障注入门槛
- [x] 开局前 `tools/check_settings.py` 5 项快进/跳过全 `ON`，游戏处于干净首页（`AP 23/100`）且无遗留未完成培育。
- [x] 选拔结束后 `tools/play_game.py --probe memory` 自动读出 3 项选拔回忆 `[1186, 2413, 1358]` 交接本战。
- [x] 本战「開始確認」页自然触发 AP 不足（`5 -> -15`，缺口 15）：`ap_refill.refill()` 识别缺口 15、预留 0、预期 1 瓶、核对使用数 1 瓶后提交，随后重进本战开局成功；赛后首页 `AP 7/100`（`23 - 20 + 20 - 20 + ~4` 自然恢复）。
- [x] 关闭双路对照（`HIRO_DMM_R2_DUAL_COMPARE=0`），设置 `HIRO_DMM_R2_FAULT_INJECT_DP=3:score`，核对 `events.jsonl`：正常决策 `direct` → 第 3 健康决策点单次注入退回 `vision`（`missing_or_invalid_field:score`）→ 下一健康决策切回 `direct`；不稳定快照（`snapshot_unstable`）未提前消耗注入。
- [x] 核对回忆保存证据：选拔结算 `finish.py` 确认保存选拔回忆照片；本战结算 `finish.py` 确认「结算画面已点完，回到首页」（`PRODUCE_END`），赛后首页干净无遗留培育。
- [ ] **全自动零接管门槛（已知项）**：选拔与本战各在 `SELECT_DRINK`（「点『捨てる』后 3s 没出『廃棄確認』」）人工接管 1 次后 `resume` 完赛，按全自动整局口径本轮分母为 `0/1`（`SELECT_DRINK` 饮料满替换留作后续修复）。

### 3.4 正常入口门禁与回滚复启门槛
- [x] `stage_and_install` 后处于 `pending_verify`（`tx-1796192199815`）：`assert_normal_tasks_allowed()` 抛出 `PendingVerificationBlockedError`，且正常入口 `python -m hiro.run_hif new ...` 实际被拦截（退出码 `3`）。
- [x] `rollback_to_previous()` 恢复旧版 `v0.1.0` DLL（SHA256 `c5b4f123...`），官方拉起 `/health`（`version='0.1.0'`）与基本抓帧 `(1280, 720, 3)` 正常。
- [x] 重新安装候选版并经 `verify_and_commit()` 原子提交 `committed`（`0.2.0-candidate`、`frame_source='present'`、SHA256 `6f87a0c4...`），账本与游戏目录未托管文件完整。

---

## 4. 可复用跨版本逐局证据模板

| 对比维度 | 历史首稳基线（不可比旧分段） | 历史后继样本（不可比旧分段） | 本轮首稳收尾候选（实测） |
|---|---|---|---|
| `hiro` 提交 / 插件版本 | `0061eb64` / `0.2.0-candidate` | `4261f2ce` / `0.2.0-candidate` | `acfab9ad`（含 `b0b6bc7b`）/ `0.2.0-candidate` |
| 样本配置（偶像/主属性/编成/策略） | `i_card-skin-hrnm-3-017` / `Da` / `4,5` / `SimScreen` | 同左 | 同左（`--no-llm`） |
| 全自动整局口径 & 启动/续跑 | `0/1`（选拔 2 次启动+1 最小化续跑+1 人工接管；本战 1 启动+2 续跑+1 人工接管） | `0/1`（第 5 次选拔 `144` 步全自动过线，交接退出码 `3`；另开本战 `1` 次弹窗人工接管） | `0/1`（选拔 1 启动 + 1 `SELECT_DRINK` 接管 + 2 续跑完赛；回忆自动交接；本战 1 启动自然补 AP + 1 `SELECT_DRINK` 接管 + 1 续跑完赛） |
| R1 / R2 分数与总分（样本观测） | R1 `190,651` / R2 `117,734` / 总分 `308,385`（第 3 名） | R1 `313,933` / R2 `146,394` / 总分 `460,327`（第 3 名） | R1 `219,541` / R2 `80,569` / 总分 `300,110`（第 3 名） |
| R2 直读与故障注入（`3:score`） | `direct 88` / `vision 105`（3 次注入回退切回） | `direct 18` / `vision 22`（1 次注入回退切回） | `direct 95` / `vision 28`（含 3 次注入 `score` 回退并切回：`missing=3, unstable=20, stale=5`） |
| 考试内 `shot_to_tap` 耗时（分开采样） | 全场合计 `n=121`，中位 `328.0 ms`，p90 `781.0 ms`（uinet） | R1+R2 合计 `n=51`，中位 `15,266.0 ms`，p90 `15,687.0 ms`（含 15s GNRPA；R2 单独 24 条） | **R1**（`seq<295`，uinet）：`n=28`，中位 `297.0 ms`，p90 `344.0 ms`，最大 `3203.0 ms`；**R2**（`seq>=295`，uinet）：`n=97`，中位 `250.0 ms`，p90 `703.0 ms`，最大 `782.0 ms` |
| 回滚 / 切回复启验证 | 回滚 `v0.1.0` 官方拉起通过，重装 `0.2.0-candidate` 提交通过 | 临时 worktree 切回 `0061eb64` 官方拉起通过 | 回滚 `v0.1.0` 官方拉起通过 → 重装 `pending_verify` 正常入口拦截（exit 3）→ `verify_and_commit` 提交通过 |

---

## 5. 假设后续变更走查示例

- **假设变更 X**：升级 `GakuAutoTools.dll` 至 `0.2.1`（新增某界面直读字段）并更新 `hiro` 适配层。
- **按本模板第 2 节判定**：命中「插件 + `hiro` 设备/策略改动」最高级别，必须执行：
  1. 离线：Python 全量回归 + Go 回归 + 插件构建与单测；
  2. 实机短场景：四入口全覆盖 + 后台点击滑动 + 改名取消 + 最小化/还原 + `keepBottom` + 只读预览/接管 + 未知输入冻结 + 绑定退出；
  3. 实机整局：1 局完整 H.I.F（关闭双路对照、单次注入 `3:score`、核对 `r2_direct` 与回忆保存）；
  4. 安装与回滚：`pending_verify` 门禁 → 回滚至 `0.2.0-candidate` 官方拉起验证 → 重新提交 `0.2.1` 账本。
