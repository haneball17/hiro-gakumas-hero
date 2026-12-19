# ADR-0003 V1 收尾验收报告（离线）

- 验证日期：2026-12-19
- Hiro 代码候选：`codex/adr0003-v1-closeout`，`80378b2b`（含方案 1 能力契约对齐与改名契约回归测试）。其父链包含 R3、R4-A/B/C/D、H01、CI 与上轮收尾提交 `d3affa53`
- GakuAutoTools 候选：`codex/adr0003-v1-headers`，`ecfd519bce91f8389a7bc07073094d4b3d0202fa`
- 干净克隆：H `80378b2b` 的独立检出 `D:\code\adr3-v1\final6\hiro`，Python 3.10 的 `ci-dev` 环境，G 使用 `ecfd519` 的独立检出
- 范围：离线整改与独立复验。未推送、未合并 `main`、未合并上游、未启动游戏

## 一、最终裁决

| 对象 | 裁决 | 依据 |
|---|---|---|
| 离线代码质量与验证工程收尾 | **完成** | 干净克隆的 `tools/verify_change.py` 全部步骤通过，合成回放没有解码异常 |
| 模拟/真实双构建 2×2 矩阵 | **通过** | 两份独立 Hiro wheel 内容摘要不同，6 格契约符合预期（旧 H × 真实 G 拒绝且 0 写入，新 H × 真实 G 通过），隔离回滚通过 |
| G `0.2.0-candidate` 与 H 的真实准入 | **新版通过 / 旧版拒绝** | 选择方案 1（Hiro 组合 `input_text` + `input_backspace` 实现改名）。旧 H `bd94080a` 因缺 `formation_rename_text` 被阻断（0 写入）；新 H `80378b2b` 与真实导出 9 项能力完全匹配，允许 1 次受控写入 |
| 上游 `15ecc6ba` | **禁止合并** | 新增了登录失效时自动点击「タイトルへ」的安全冲突，自动检测正确阻断 |
| Hiro 分支合入 `main` | **当前 NO-GO** | 完整兼容门禁仍因上游安全冲突为 `blocked_safety_conflict`，且 D-03 原始台账未找到、远端 CI 未推送触发 |
| 实机默认启用与发布 | **NO-GO** | L1 实机与 L2 发布验收未获授权，`approved_live_combination=false` |

`formation_rename_text` 真实能力缺口已按方案 1 关闭，未伪造任何能力声明、未放宽安全门禁。剩余阻断来自上游安全冲突、D-03 台账缺失、远端 CI 未推送及实机证据未授权。

## 二、最终验证结果

### 1. 干净克隆变更验证

`tools/verify_change.py` 的最终结果为 **PASS**，全部步骤退出码为 0。

| 步骤 | 结果 |
|---|---|
| pstack 统一离线门禁 | 17 个守卫，0 跳过，ruff 与基线棘轮通过 |
| 状态机、契约、不变量 | 51 个通过，1 个环境跳过 |
| 合成 trace 生成、严格回放与 HTML 复盘 | 5 个通过，共 12 个步骤、11 个决策 |
| 策略、默认源与模拟器 | 39 个通过 |
| 黄金用例 | 11/11 通过 |
| 运行时与安全拦截 | 139 个通过，环境跳过 116 个 |
| Go `go vet`、`go test ./...` | 均通过 |
| 受影响测试文件与工具单测 | 248 个与 10 个通过，0 跳过 |

Windows 上依赖 POSIX `sh` 假 CLI 的四个用例保持平台跳过。Darwin 路径语义测试只在 POSIX 主机执行。其余假 Hiro 脚本通过本机固定的 Git Bash `sh` 运行。远端 Ubuntu CI 仍未触发。

### 2. 兼容门禁与回放

`tools/compat_verify.py` 与 `--offline-replay` 的统计和裁决一致：

- `gate_verdict=blocked_safety_conflict`
- `verified=18`、`unverified=1`、`failed=2`
- `approved_live_combination=false`

| 检查项 | 实测结果 |
|---|---|
| `exported_candidate_admission` | **`verified`**：`current_h` (`bd94080a`) × `0.2.0-candidate` → `blocked missing_capabilities:formation_rename_text`（0 写入）；`candidate_h` (`80378b2b`) × `0.2.0-candidate` → `compatible_full`（1 次受控写入，0 次拒绝写入） |
| `impact_analysis` | **`failed`（预期阻断）**：上游候选 `15ecc6ba` 命中安全红线，升级被阻断 |
| `regression_drills` | **`failed`（预期阻断）**：真实后继包含 13 个提交。历史重写与 6 类模拟演练通过，真实后继因安全冲突保持阻断 |
| `live_windows_acceptance` | **`unverified`**：未启动游戏，保持 `unverified` |

已通过的检查包括：

- 核心 231/231、R2 直读 21/21、H01 报告 1/1，均 0 跳过
- `hiro_local_core` 脱离 Hiro 的独立 wheel 与正式安装 wheel 验证通过
- Go 桌面契约与设置测试通过
- 依赖边界：core 9 文件、客户端 3 文件、store 4 文件，越界导入 0
- 形式化：TLC 1.7.4 正向 3 套通过，负向 12 套命中预期反例
- 形式化新鲜度：10 个受检源码摘要（含更新后的 `components.py`）与工作树 LF 字节一致，`run_tlc.py --check-freshness` 返回 `fresh=true`
- 四类输入各注入写入前中断：`tap`、`swipe`、`type_text`、`backspace` 恢复后保持原 `action_id`，重启后维持冻结且新增写入为 0

### 3. 两种矩阵结果的区别

模拟契约矩阵使用明确标注的测试能力配置。两份独立 Hiro wheel 的程序内容摘要不同，避免了用同一构建冒充旧版与新版。

- 旧 H × 当前 G：整组退回视觉读取，写入 0
- 旧 H × 候选模拟契约：符合模拟契约，允许 1 次预期写入
- 新 H × 当前 G：整组退回视觉读取，写入 0
- 新 H × 候选模拟契约：符合模拟契约，允许 1 次预期写入
- 缺能力的旧版与不兼容协议版本：整组阻断，写入 0
- 摘要不符、预检失败和回滚演练：通过，旧组合文件保持

真实 G 导出另做一次准入。G `0.2.0-candidate` 实际导出 9 项能力，包含 `input_text`、`input_backspace` 与 `r2_exam_direct`，没有声明 `formation_rename_text`。H 的改名流程还要求打开改名框、回读校验、失败取消和保留玩家已有名称。仅证明两个输入接口能响应，不足以把派生能力写入声明。

### 4. G 独立产物与头文件

G 候选提交位于独立分支。生产序列化器连续导出两次，均为 23 个脱敏协议样例：

- bundle SHA-256：`ce7a20942a83ad9b16898000688bff1a95d0b8d50ef893888f0777c94b17ede9`
- canonical bundle SHA-256：`d1caff1ee29830d361830a94372567df1f69601ee380218b7bebbcf9cebb8cdc`
- 重建 DLL SHA-256：`ddbec63e0d859b6265c08b0835f1f3162df49d1c06165b64a092cc3165372774`

原生 GakuAutoTools 测试通过，Python 契约测试 12/12 通过。固定的 Loader 1.1.0、GakuMotion 与 ScreenshotManager 来源共 12 个头文件全部匹配，0 跳过。另以 Loader 1.2.0 做漂移对照，严格检查正确报告 1 项失败。

## 三、本轮收尾改动

- `tools/compat_wheels.py`：从两个明确的 H 提交构建并安装隔离 wheel，核对实际导入路径与包内容摘要，并用真实 G 导出执行实际能力准入
- `compat/fixtures/gaku_protocol_manifest.json`、`compat/matrix.toml`：绑定 G 的真实导出摘要、版本和固定提交
- `tools/formal/run_tlc.py`：受检源码按 LF 比较，TLC 工具本身仍按原始二进制摘要校验
- `tools/verify_change.py`：合成回放的三次子进程统一使用 UTF-8 与替换解码，避免 Windows GBK 线程异常
- Go 与 Python 测试夹具：Windows 上通过 `sh` 运行假 Hiro 脚本，按平台处理权限位、路径分隔符与 Darwin 计划，验证站内设置时进入真实「游戏与账号」页
- G `ecfd519`：固定三组头文件的来源并在验收中要求全部存在，缺一个就失败

## 四、仍未关闭的事项

1. **真实 G 能力缺口（已关闭）**：已采用方案 1（Hiro 组合 `input_text` + `input_backspace` 实现改名），移除虚假能力声明，保留旧 H 拒绝能力与新 H 改名保护/回读/取消/恢复/冻结零写入验证（`tests/test_formation_rename_contract.py` 7/7 通过）。
2. **上游 `15ecc6ba` 安全冲突（预期阻断）**：保持禁止合并。
3. **D-03 原始台账（未核实）**：双仓及主工作区历史中同名 D3 项均指其他事项（如 D34/D38），`docs/adr/0003-remaining-work-plan.md` 亦记录“原裁决未列 D-03”。继续保持未核实，不推定关闭。
4. **远端 CI 就绪情况（未推送不可运行）**：Hiro 的 `adr0003-compat-watch.yml` 已锁定所有 Action commit SHA、TLC 摘要与 `schedule` 关闭，但其拉取的 G 提交 `ecfd519` 仅在本地分支、尚未推送；G 的 `windows-validation.yml` 锁定了 3 组 SDK 头文件 SHA，但 `actions/checkout@v4`、`actions/setup-python@v5` 仍为可变 tag，且未推送触发。
5. **L1 实机与 L2 发布（未授权）**：包括静默后台、改名实机回读、绑定退出、R2 三项数值整组回退、安装升级与整套回滚，均未执行，`approved_live_combination=false`。
6. **性能**：本轮改动仅涉及能力契约、测试与验证工具，未重测运行时 p90。

## 五、复现入口

在干净 Hiro 克隆中运行，外部路径指向独立 G 检出、固定 TLA jar 和获准使用的主数据库：

```powershell
python -B tools/verify_change.py --base 6ce3d7ce --head HEAD --base-ref 6ce3d7ce --range-mode merge-base
python -B tools/compat_verify.py --gaku-repo <G检出> --tla-jar <tla2tools-1.7.4.jar> --out-md verify.md --out-json verify.json --save-replay replay.json
python -B tools/compat_verify.py --offline-replay replay.json
```

最终动作保持为：保留固定产物与阻断证据，不推送，不合并 `main` 或上游，不启用默认实机组合。
