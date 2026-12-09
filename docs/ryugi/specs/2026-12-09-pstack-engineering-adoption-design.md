# pstack 工程化改造与上游同步方案（设计）

修订日期为 2026-12-10。本文档将 pstack 工程准则落地到 `hiro-gakumas-hero` 的 fork 仓库。关联决策见 [ADR-0001](../../adr/0001-use-gakuautotools-for-dmm.md) 和 [ADR-0002](../../adr/0002-pstack-isolated-gates-and-upstream-sync.md)。

## 一、目标、范围与约束边界

采用**双轨分阶段**推进：**Phase 1** 先建结构化门禁、项目级验证杠杆、上游收益分诊与精简技能；Phase 1 验收通过后，再启动 **Phase 2**，基于这些杠杆分批对存量 Python 核心代码做小步可验证改造。

| 子系统 / 资产 | 纳入程度 | 说明 |
|---|---|---|
| `src/hiro/`、`tests/` | 深度纳入 | Phase 1 加架构/安全守卫；Phase 2 分批整治边界、类型基线与行为测试 |
| `tools/`、`skills/`、`.github/workflows/` | 深度纳入 | 新增独立门禁、diff 验证路由、上游收益分诊及精简 `pstack-*` 技能 |
| `app/`（Go 桌面端） | 仅接统一门禁与验证入口 | 复用 `desktop.yml` 的 `go vet ./...` 与 `go test ./...`，暂不深度重构 |
| `vendor/` | 只读 | 跟随上游同步，不纳入改造与静态门禁 |

- **工具链适配**：以工具无关的结构化脚本与 CI 为主，搭配精简通用的 `SKILL.md`（优先适配 Antigravity 与 Codex，兼顾 Claude Code 风格），不引入 Cursor 专有机制（如 bugbot、Cursor automations 或双份生成树）。
- **术语与现有 ADR 对齐**：
  - 根目录 [GLOSSARY.md](../../../GLOSSARY.md) 保持只记录游戏自动化领域术语，不混入通用工程流程词。本文明确区分：**受控实机验收**指改动/发布阶段由开发者显式触发的 Windows DMM 实机验证；`GLOSSARY.md` 中的**人工接管**指自动任务运行中玩家临时介入游戏交互。
  - 对齐 [ADR-0001](../../adr/0001-use-gakuautotools-for-dmm.md)，Phase 2 的 DMM 整治聚焦 GakuAutoTools 栈（`src/hiro/devices/{gaku_autotools,dmm_lifecycle,unity_menu,exam_direct,dmm_components}.py`）；`dmm_win32.py` 视为待退场旧后端，不再投入重构。

## 二、上游收益驱动同步机制（`upstream-triage`）

只读脚本 `tools/upstream_triage.py` 接收显式的 fork 基准和上游候选。协作者同步前更新远端引用，再选定预期接收合并的 fork `main` 和上游候选。脚本记录解析出的两个 SHA 和共同祖先，按 `fork..upstream` 枚举上游提交，并分别比较两侧相对共同祖先的改动路径。报告独立列出收益等级和冲突风险，路径重叠供检查冲突热点，高收益且高风险的更新仍进入优先评估。

| 收益等级 | 判定信号 | 建议动作 |
|---|---|---|
| **高收益** | 游戏版本/协议/主数据适配、OCR/识别精度修复、安全红线或崩溃修复、Windows/DMM 兼容改进、考试搜索/策略显著提分 | 建议尽快开启同步 |
| **中收益** | 一般功能增强、界面/文案优化、常规结构重构 | 攒批定期同步 |
| **低收益** | 与 fork 维护目标无关的平台变更、纯格式化 | 暂缓同步 |

同步分支从报告中的 fork SHA 创建，全量合并报告中的上游 SHA。验证使用合并前 fork SHA 到最终分支提交的净变更，覆盖上游改动和冲突处理结果。合回 `main` 时使用保留祖先关系的合并方式，完成后用 `git merge-base --is-ancestor <上游 SHA> main` 核对。

## 三、Phase 1：工程防线、验证杠杆与精简工作流

### 3.1 结构化架构与安全门禁

新增独立守卫测试 `tests/test_pstack_guards.py`、统一门禁脚本 `tools/pstack_gate.py` 与独立工作流 `.github/workflows/pstack-gate.yml`，**不修改上游的 [lint.yml](../../../.github/workflows/lint.yml) 与 [test.yml](../../../.github/workflows/test.yml)**。门禁强制校验以下 5 项：

1. **禁止 KAA 回流**：源码、工具、脚本与 `app/` 中不得出现 `kaa` / `kotonebot` 导入。
2. **分层依赖边界**：`hiro.contracts` 不能依赖 `devices`、`runtime`、`loop`、`vision`。从 `hiro.loop.reduce`、`hiro.state.invariants` 和它们使用的纯状态模块建立受检模块清单，验证它们不调用设备、网络或文件 I/O。主数据下载、SQLite 目录和配置读写由 `master_update`、`catalog`、`schedule_templates` 等现有入口负责。
3. **素材与敏感物隔离**：禁止在 `assets/pack/` 之外向仓库新增游戏截图、未忽略的大体积二进制素材或密钥/账号配置文件。
4. **安全红线契约守护**：从运行时、开局和通信异常的实际入口运行必验回归，用替身记录发出的设备输入。覆盖ジュエル、破棄/リタイア、别设备培育的「開始する」以及通信错误的「タイトルへ」。显式列出必验用例，检查执行结果和跳过状态。
5. **静态检查与基线棘轮**：聚合执行 `ruff check`、`ruff format --check` 与 `basedpyright`。
   - **CI 口径**采用 Linux、Python 3.10 和 `.[dev]`，与 [development.md](../../development.md) 一致。检查未豁免的诊断，并按文件、规则和范围比较 PR 基准中的豁免条目，保留重复项计数。上游同步带来的新增豁免须在同步 PR 中逐项说明并审查。
   - 本地类型检查需要复现 CI 时使用同口径的环境。`.[play]` 环境的结果单独报告，合并以 CI 结果为准。

### 3.2 项目级 diff 路由验证杠杆

Phase 1 首批先验证固定的合成 trace。生成的 `Observation` 带有 `seq`、`t` 和实际回放所需的字段，同一份输入用于不变量回放和复盘页构建。正常输入须处理非零观测并产出 HTML。刻意注入的分数回退须命中 `score_monotonic`、将错误读数挡在决策状态之外，并让严格回放失败。缺失或空 trace、零匹配黄金用例均须返回非零退出码。

后续由 `tools/verify_change.py` 和 `skills/pstack-verify/SKILL.md` 扩展路径路由。PR 比较目标分支与待合入提交的共同祖先和 PR 提交，上游同步比较已记录的合并前 fork SHA 和同步结果，本地以 `HEAD` 为基准收集已暂存、未暂存和未忽略的新文件。重命名按新旧路径都匹配，多路线取验证项并集。未分类的代码或共享配置改动运行完整的适用离线验证。验证报告记录输入 SHA、执行命令、退出码、用例与跳过数量以及产物摘要。

| 改动路径前缀 | 必跑离线真实产物验证 | 实机 / 人工边界 |
|---|---|---|
| `src/hiro/{state,loop,contracts}/` | 对应 `pytest` + `examples/make_demo_trace.py` + `tools/invariants_replay.py` + `tools/viewer/build_exam_view.py` | 离线闭环即充分证据 |
| `src/hiro/{brain,defaults,search,sim}/` | 对应 `pytest` + 离线规则/黄金案例回放 | 不自动连实机 |
| `src/hiro/{devices,runtime,vision,perception,exec,produce,daily}/` | 离线合成/回归 `pytest` + `tools/pstack_gate.py` | 涉及 DMM 行为时输出待实机验收场景，实机由开发者显式触发 |
| `app/` | `go vet ./...` + `go test ./...`（`working-directory: app`） | UI 变更按需附离线截图/tester 结果 |
| `tests/`、`examples/`、`data/brain_cases/` | 跑受影响测试或回放 | — |
| `tools/`、`skills/`、`.github/`、文档 | `tools/pstack_gate.py` + 对应工具单测 | — |
| `pyproject.toml`、未分类代码或共享配置 | 所有适用的离线验证 | 按实际影响列出 DMM 待验场景 |

### 3.3 精简 pstack 技能与零散文纪律

- 在独立目录 `skills/pstack-mode/SKILL.md`、`skills/pstack-verify/SKILL.md`、`skills/pstack-upstream/SKILL.md` 落地精简体系：`pstack-mode` 内联 24 条工程原则速查索引，并精选适配本项目的 6 套高频剧本（`bug-fix`、`feature`、`refactoring`、`trace-forensics`、`upstream-sync`、`shipping`）。
- 保留上游 `AGENTS.md` 正文与原有 5 个技能不变，仅在 `AGENTS.md` 末尾 `## Agent skills` 追加 3–5 行指向 `skills/pstack-*` 的最小指针。
- 贯彻 `/no-prose`：本 fork 新增的工程约束凡能写进 `tests/test_pstack_guards.py` 或 `tools/pstack_gate.py` 的，一律代码化而不堆砌散文规范。

## 四、Phase 2：存量 Python 代码渐进改造路线

2026-12-09 的[基线快照](../../../.basedpyright/baseline.json)共有 **119 个文件、935 条诊断**。在 CI 同口径环境中用 `basedpyright --writebaseline` 更新修复过的条目，并按 §3.1 核对变动。

| 批次 | 目标范围 | 现状基线 | 改造重点 |
|---|---|---|---|
| **Batch 1** | GakuAutoTools DMM 栈（`src/hiro/devices/{gaku_autotools,dmm_lifecycle,unity_menu,exam_direct,dmm_components}.py`） | 目标文件合计 0 条 | 保持目标文件零新增，按会话归属、错误分类、输入拦截和 R2 读数整组回退等可观察行为验收 |
| **Batch 2** | `src/hiro/state/`、`src/hiro/loop/` | 43 + 29 条 | 将 `Observation` / `GameState` 可空字段判空收拢到边界，强化 `reduce` 与不变量的行为测试 |
| **Batch 3** | `src/hiro/runtime/` | 65 条 | 按 `fix-root-causes` 梳理状态恢复与防御补丁，按 `test-behavior-not-implementation` 完善可观测行为断言 |
| **触碰即收紧** | `produce/`（331）、`vision/`（134）、`brain/`（114）、`search/`（57）、`sim/`（56）等上游大模块 | 其余基线 | 不主动跨文件翻修；后续真实需求或 bug 触及哪个文件，即顺手清零该文件类型错误并补行为测试 |

## 五、交付纪律、分支策略与验收标准

- **分支与提交**：按独立主题创建特性分支（如 `chore/pstack-phase1-guards`、`feat/pstack-phase1-verify`、`feat/pstack-upstream-triage`、`refactor/pstack-dmm-boundary`），拆分为可独立验证的小步 Conventional Commits。
- **合并与发布**。将 `pstack-gate / offline-verification` 设为 fork `main` 的必过检查。首批执行固定回放验收，后续由同一检查名运行 `tools/verify_change.py`。必验用例一旦跳过，检查即失败。DMM 行为改动合并时可记录「待实机验收」。涉及 [ADR-0001](../../adr/0001-use-gakuautotools-for-dmm.md) 的发布必须留存应用、游戏和组件版本，以及 R2 三项读数、整组回退和主来源恢复后切回的实机结果。实机交互由开发者显式触发。
- **Phase 1 完成定义（DoD）**：
  - `tests/test_pstack_guards.py`、`tools/pstack_gate.py`、`.github/workflows/pstack-gate.yml` 落地且全绿；
  - `tools/verify_change.py` 覆盖表内路径与未分类改动，报告确实执行的用例与产物；
  - `tools/upstream_triage.py` 可根据一对固定 SHA 分别生成收益和冲突风险报告；
  - `skills/pstack-{mode,verify,upstream}/SKILL.md` 落地且 `AGENTS.md` 仅做末尾指针追加，上游已有技能与 CI 工作流零冲突。
- **Phase 2 完成定义（DoD）**：
  - Batch 1–3 各自在独立特性分支通过离线行为验收，涉及 DMM 发布的改动按本节提交相应的实机结果；
  - Batch 1 目标文件保持零新增，Batch 2–3 按实际修复减少基线，CI 核对新增豁免。
