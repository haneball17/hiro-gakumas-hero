# Windows DMM Unity 菜单迁移清单（任务 3）

本文档记录 DMM 菜单目标定位迁移至 GakuAutoTools `/ui/snapshot` 的逐页入口、对应处理器、定位依据、点击前后条件、安全守卫与脱敏回放状态。

> [!NOTE]
> 所有节点路径在候选发布包于实机完成脱敏录制核对前均标记为 `待实机核对`；真实节点路径仅在实机录制并确认无版本漂移后锁定。卡面识别、图标识别及点击前危险操作检查（`hiro.runtime.guard.check_tap`）继续读取同一会话的新截图。

## 逐页迁移清单

| 入口 ID | 所属页面 | 对应处理器 | 定位依据（路径前缀 + 文案） | 点击前条件 | 点击后预期转移 | 脱敏回放状态 |
|---|---|---|---|---|---|---|
| `title.tap_to_start` | 标题页 → 首页 | `hiro.runtime.nav` / `hiro.runtime.finish.leave_title` | `Canvas/Title/` + `TAP TO START` | `activeScene=Title`、`modalOpen=false`、非「データ連携」 | `HomeScreen` / `LoginBonusModal` / `NoticeModal` | 离线合成回放已通过；真实路径待实机核对 |
| `home.nav.idol` | 首页底部导航 | `hiro.produce.formation_menu` / `hiro.produce.idol_scan` | `Canvas/Home/Footer/` + `アイドル` | `topScreen=HomeScreen`、`modalOpen=false` | `IdolMenuScreen` | 离线合成回放已通过；真实路径待实机核对 |
| `home.nav.produce` | 首页底部导航 | `hiro.runtime.opening` / `hiro.runtime.hajime` / `hiro.runtime.nia_sample` | `Canvas/Home/Footer/` + `プロデュース` | `topScreen=HomeScreen`、`modalOpen=false` | `ProduceModeSelectScreen` | 离线合成回放已通过；真实路径待实机核对 |
| `home.nav.contest` | 首页底部导航（日常/偶像之路） | `hiro.daily.*` / `hiro.runtime.tower` | `Canvas/Home/Footer/` + `コンテスト` | `topScreen=HomeScreen`、`modalOpen=false` | `ContestTopScreen` | 离线合成回放已通过；真实路径待实机核对 |
| `modal.cancel` | 模态弹窗与确认框 | `hiro.runtime.guard` / `hiro.runtime.opening` / `hiro.produce.formation_menu` | `Canvas/Modal/` + `キャンセル` | `modalOpen=true`、`allow_modal=true` | 目标弹窗文本消失 | 离线合成回放已通过；真实路径待实机核对 |
| `modal.close` | 公告/提示模态弹窗 | `hiro.runtime.finish` / `hiro.runtime.nav` | `Canvas/Modal/` + `閉じる` | `modalOpen=true`、`allow_modal=true` | 目标弹窗文本消失 | 离线合成回放已通过；真实路径待实机核对 |
| `formation.open` | 偶像菜单 → 编成菜单 | `hiro.produce.formation_menu` | `Canvas/IdolMenu/` + `プロデュース編成` | `topScreen=IdolMenuScreen`、`modalOpen=false` | `ProduceFormationScreen` | 离线合成回放已通过；真实路径待实机核对 |
| `formation.tab.support` | 编成页签切换 | `hiro.produce.formation_menu` | `Canvas/Formation/Tabs/` + `サポート編成` | `topScreen=ProduceFormationScreen` | 支援卡页签高亮 | 离线合成回放已通过；真实路径待实机核对 |
| `formation.tab.memory` | 编成页签切换 | `hiro.produce.formation_menu` | `Canvas/Formation/Tabs/` + `メモリー編成` | `topScreen=ProduceFormationScreen` | 回忆页签高亮 | 离线合成回放已通过；真实路径待实机核对 |

## 异常与安全守卫核对矩阵

- **同名控件**：限时重读，仍不唯一抛 `AmbiguousTargetError` 并报告当前页与候选路径。
- **缺失控件**：抛 `MissingTargetError`；若同文案出现在未知路径则抛 `UnknownMenuPathError` 并保留脱敏诊断停机。
- **禁用 / 遮挡控件**：`interactable=false` 抛 `DisabledTargetError`；`occluded=true` 或顶层非允许模态框抛 `OccludedTargetError`。
- **定位后出现弹窗**：发送前重核 `/ui/snapshot` 发现新弹窗或节点变化，立即作废目标并停在安全点。
- **点击前危险守卫**：同一会话新截图执行 `hiro.runtime.guard.check_tap`，继续拦截 `ジュエル`、`購入`、`課金`、`有償`、`破棄`、`リタイア` 及跨设备培育覆盖确认。
- **人工接管与只读预览**：`HandoffController` 暂停自动输入并保留会话操作权；只读预览可并行且保持窗口最小化；交回后强制重核会话并重抓画面定位。
