# P0 差异清单与安全基线（2026-12-25）

## 1. 核定版本

| 仓库/引用 | 计划参考 SHA | 实测最新 SHA | 备注 |
|---|---|---|---|
| Hiro `upstream/main` | `15e43a4a` | `7451f1c74f23562e1ea4796bd17c2a0318a6eb90` | **前进 2 提交**：`62f1585b`（TOPS #660）+ `7451f1c7`（desktop 0.1.5 #674），72 文件 +14,001/-72 |
| Hiro `origin/main` | `e753b428` | `e753b428656059c0f91423eee8713dc9d7c31043` | 未变动 |
| Hiro `integrate/zh-coexist-main` | `944bd593` | `944bd593735102f7926bf426bb12ef33b1d6b78e` | 未变动（干净工作树 `D:\code\zh-coexist\hiro`） |
| GakuAutoTools `myfork/main` | `1bebf49` | `1bebf49276af243dc319144b755c0f625a3c888d` | 未变动（已含 `origin/main@cef837f`） |
| GakuAutoTools `integrate/zh-coexist-main` | `42215ea` | `42215ea9a657ed3112716ecd05d3ac6588e7cae9` | 未变动（`f08dc05` + `42215ea`） |
| 上游 PR #559 | 草稿 | `c104ae65811285b8c50563507565a9b19ac307f3` | OPEN 草稿（2026-12-18 更新），不等待、不同时启用两套翻译 |

## 2. 原始上游分诊基线（只读）

报告独立保存在 `D:\code\hiro-migration\artifacts\p0\`（不混入适配后结论）：

| 上游目标 | 退出码 | 耗时 | 结论 |
|---|---:|---:|---|
| `15e43a4a` | 1 | 7.59 s | `safety_conflict`: `REDLINE_COMM_ERROR_TITLE@src/hiro/loop/comm_error.py:handle` + `Session.observe` body_changed |
| `7451f1c7` | 1 | 7.69 s | `safety_conflict`: `REDLINE_COMM_ERROR_TITLE@src/hiro/loop/comm_error.py:handle` + `Session.observe` body_changed |

`7451f1c7` 仍保留 `session_expired` 点击「タイトルへ」例外。H1 合并时必须恢复本地禁止策略并保留日切/数据更新恢复。

## 3. 历史重写与隐私清理核对（`9ca980a8..2b4d062d`）

13 个文件、29 插入 / 29 删除，上游已做账号标识脱敏（如 `<redacted-pre-rewrite-id>` → `ZXCV9012`）：

- `app/plugins/start/start.go`、`app/plugins/start/start_test.go`
- `docs/ryugi/specs/2026-12-03-low-level-account-fallback-design.md`
- `src/hiro/produce/hif.py`、`src/hiro/runtime/play.py`、`src/hiro/state/modes.py`
- `tests/cli/test_account_unlocks.py`、`tests/test_account_scan.py`、`tests/test_account_scope.py`
- `tests/test_hajime_legend.py`、`tests/test_hif_resume_finals_mode.py`、`tests/test_resume_account_n205.py`、`tests/test_runtime_play.py`

H1 合并时一律保留上游脱敏版本，严禁恢复重写前标识。

## 4. Merge-tree 只读预演（针对 `7451f1c7`）

自然共同祖先：`d04bd1e3fdf09abb675aff13daae1d52f2e88dad`。

| 口径 | 冲突路径数 |
|---|---:|
| 自然 `7451f1c7` vs `e753b428` | 398 |
| 自然 `7451f1c7` vs `944bd593` | 405 |
| `--merge-base=9ca980a8` `7451f1c7` vs `944bd593` | 39 |
| `--merge-base=2b4d062d` `7451f1c7` vs `944bd593` | 45 |

注：实际合并必须使用自然 merge-base `d04bd1e3`，保留双边完整祖先关系，禁止伪造 merge-base。

## 5. Fork 差异处置清单（`e753b428` vs `d04bd1e3`）

| 类别 | 处置 |
|---|---|
| `packages/hiro_local_core/`、`src/hiro_local/` | **保留**（上游不存在，零冲突） |
| `compat/`、`formal/`、`skills/pstack-*`、`skills/verify-dmm-*`、`tests/test_pstack_guards.py` | **保留**（上游不存在，零冲突） |
| `src/hiro/devices/{gaku_autotools,dmm_lifecycle,dmm_components,exam_direct,unity_menu}.py` | **保留并适配**（DMM 唯一输入后端） |
| `src/hiro/devices/{selection,scrcpy,mumu,dmm_win32,wgc_capture,adb,maatools}.py` | **取上游最新**（保留全部其他平台能力与对比源码） |
| `app/mygo.json`、`app/bootstrap.go:defaultRepoURL`、`app/upgrade.go` | **保留 Fork 更新身份与组件恢复钩子**（`haneball17/hiro-gakumas-hero` 与 Fork Ed25519 公钥），其余桌面功能取上游 0.1.5 |
| `src/hiro/loop/comm_error.py`、`src/hiro/runtime/interrupts.py` | **恢复本地禁止「タイトルへ」红线** |
| `src/hiro/loop/report.py` | **保留 Fork `r2_direct_summary` + 上游 `tops`/报告更新** |
| `src/hiro/cli/jobs.py` (`CHAIN_MAIN_KEEP`) | **保留上游全部字段**，Z2 补入语言/设备/后端继承与重新核验 |

## 6. 已核实的汉化风险（待 Z1/Z2 处理）

- **`LocalifyDictionary.load_hosted` 未进入 `src/`**：在 `944bd593` 中仅见于 `tests/` 与 `tools/audit/localify_coverage.py`，运行时页面仅调用 `normalize_display_text`。Z1 必须将 `LocalifyDictionary` 真实接入运行时识别链路并用测试词典独有词条实证。
- **待登记的汉化耦合点**（随 Z1/Z2 落地时补入 `compat/patches.toml`）：
  `src/hiro/contracts/localization.py`、`src/hiro/vision/localify_dict.py`、`src/hiro/devices/dmm_locale.py`、
  `src/hiro/devices/localify_migration.py`、`src/hiro/vision/ocr.py`、`src/hiro/vision/simd_ocr.py`、
  `src/hiro/vision/region_cache.py`、`tools/audit/localify_coverage.py`、`src/hiro/cli/jobs.py`（`chain_main_params`）。
