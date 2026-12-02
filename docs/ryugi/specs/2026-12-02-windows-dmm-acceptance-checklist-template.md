# Windows DMM 最小验收清单与跨版本证据模板

> 基于 2026-12-02 Windows DMM 首稳版（`hiro` `0061eb64` + `GakuAutoTools` `0.2.0-candidate`）与首次跨版本实机复验（`hiro` `4261f2ce`）沉淀。原始截图、trace、安装账本与账号信息均留在本机，本模板仅记录脱敏结果与本机定位方式。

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
- [ ] R2 默认（`SimScreenExamStateSource`）与备用（`DmmR2ExamStateSource`）路径单测通过（视觉缺项不推进记忆与模拟、不稳定快照不消耗单次注入、健康帧只记账一次）。
- [ ] 定向 DMM 回归全绿（`test_dmm_r2_direct.py`、`test_photo_page_home.py`、`test_finish.py`、`test_game_screen.py`、`test_gaku_autotools_device.py`、`test_runtime_play.py`、`test_dmm_lifecycle.py`、`test_dmm_components.py` 等）。
- [ ] Python 全量回归 & `app/` Go 检查（`go vet` / `go build` / `go test`）逐用例对照同环境基线，**零新增失败**。
- [ ] 插件如有改动，插件本地构建与单测通过。

### 3.2 实机入口与短场景门槛
- [ ] **四入口核对**：Windows `auto`（`open_device('auto')`）、DMM CLI（`hiro doctor` / `hiro game screen`）、初星助手 `app` 后端对接、`scripts/play.ps1 -Device dmm`（确认不触发 UAC、走 `gaku-autotools`）。
- [ ] **后台点击与滑动**：编成页 `tap` / `swipe` 画面变化可验证。
- [ ] **编成改名与取消**：`type_text` / `backspace` 后点「キャンセル」不破坏原编成名。
- [ ] **最小化与还原**：`windowMinimized=True` 时安全拒连/报错（`PluginNotReadyError` / `FrameValidationError`），不盲点；还原后恢复抓帧。
- [ ] **`keepBottom`**：`set_keep_bottom(True)` 置底后后台抓帧与 `preview_screenshot()` 正常。
- [ ] **并行只读预览与人工接管**：`DmmOperationLease` 占位阻断竞争自动任务（`OperationLeaseBusyError`），只读预览不受阻塞。
- [ ] **未知输入冻结**：遇不确定返回触发 `InputFrozenError` 冻结自动输入，确认恢复后解除。
- [ ] **绑定正常退出**：`hiro.runtime.close_game.close("game")` 正常退出绑定 PID 且保持 `DMMGamePlayer.exe` 运行，随后 `launch_official_dmm()` 官方拉起就绪。

### 3.3 整局 H.I.F 与 R2 故障注入门槛
- [ ] 开局前 `tools/check_settings.py` 5 项快进/跳过全 `ON`，游戏处于干净首页且无遗留未完成培育（严禁破棄/リタイア）。
- [ ] 同一候选配置跑完整 H.I.F（选拔 → 本战 → LIVE → 回忆实际保存），关闭双路对照（`HIRO_DMM_R2_DUAL_COMPARE=0`），设置 `HIRO_DMM_R2_FAULT_INJECT_DP=3:score`。
- [ ] 核对 `steps.jsonl`：正常决策 `direct` → 第 3 健康决策点单次注入退回 `vision`（`missing_or_invalid_field:score`）→ 下一健康决策切回 `direct`；不稳定快照（`snapshot_unstable`）未提前消耗注入。
- [ ] 核对回忆保存证据（选拔/本战结算 `finish.py` 日志或结果页）。

### 3.4 安装门禁与回滚复启门槛
- [ ] `stage_and_install` 后处于 `pending_verify`，`assert_normal_tasks_allowed()` 抛出 `PendingVerificationBlockedError`。
- [ ] `rollback_to_previous()` 恢复旧版 DLL（SHA256 核对），官方拉起 `/status` 与基本抓帧正常。
- [ ] 重新安装候选版并经 `verify_and_commit()` 原子提交 `committed`，核对账本与游戏目录未托管文件完整。

---

## 4. 可复用跨版本逐局证据模板

| 对比维度 | 首稳版基线 | 后继候选 | 差异 / 说明 |
|---|---|---|---|
| `hiro` 提交 / 插件版本 | `0061eb64` / `0.2.0-candidate` | `4261f2ce` / `0.2.0-candidate` | 仅 `hiro` 变化，其余组件固定 |
| 样本配置（偶像/主属性/编成/策略） | `i_card-skin-hrnm-3-017` / `Da` / `4,5` / `SimScreen` | 同左 | 完全可比 |
| 选拔实际启动次数 & 结果 | 2 次启动（1 次筛选停机、1 次最小化续跑+1 次人工接管），最终 3 场过线保存回忆 | 5 次启动（前 4 次定位并修复租借 `name=None` 与 `サポート重複`，第 5 次 `4261f2ce` 1/1 全自动一次完赛） | 失败照实保留，修复后单测+实机闭环 |
| 本战实际启动次数 & 结果 | 1 次启动 + 2 次续跑（1 次最小化、1 次轮间阈值人工接管），第 3 名完赛 | 1 次启动 + 1 次弹窗人工接管（`サポートイベント効果 OK`），第 3 名完赛 | 续跑/人工接管单列，不混入全自动完赛分母 |
| R1 / R2 分数与总分（样本观测） | R1 `190,651` / R2 `117,734` / 总分 `308,385`（第 3 名） | R1 `313,933` / R2 `146,394` / 总分 `460,327`（第 3 名） | 仅作工程样本观测，不作长期胜率推断 |
| R2 直读与故障注入（`3:score`） | `direct 88` / `vision 105`（含 3 次注入 `score` 回退并切回） | `direct 18` / `vision 22`（含 1 次注入 `score` 回退并切回） | 两版均实证正常→注入回退→切回 |
| 考试内 `shot_to_tap` 耗时（R2） | `n=121`，中位 `328.0 ms`，p90 `781.0 ms`（uinet） | `n=51`，中位 `15,266.0 ms`，p90 `15,687.0 ms`（含 15s GNRPA 搜索） | T6 牌组记账完整触发了 15s GNRPA 搜索 |
| 回滚 / 切回复启验证 | 回滚 `v0.1.0` 官方拉起通过，重装 `0.2.0-candidate` 提交通过 | 临时 worktree 切回 `0061eb64` 官方拉起通过 | 双向可回退 |

---

## 5. 假设后续变更走查示例

- **假设变更 X**：升级 `GakuAutoTools.dll` 至 `0.2.1`（新增某界面直读字段）并更新 `hiro` 适配层。
- **按本模板第 2 节判定**：命中「插件 + `hiro` 设备/策略改动」最高级别，必须执行：
  1. 离线：Python 全量回归 + Go 回归 + 插件构建与单测；
  2. 实机短场景：四入口全覆盖 + 后台点击滑动 + 改名取消 + 最小化/还原 + `keepBottom` + 只读预览/接管 + 未知输入冻结 + 绑定退出；
  3. 实机整局：1 局完整 H.I.F（关闭双路对照、单次注入 `3:score`、核对 `r2_direct` 与回忆保存）；
  4. 安装与回滚：`pending_verify` 门禁 → 回滚至 `0.2.0-candidate` 官方拉起验证 → 重新提交 `0.2.1` 账本。
