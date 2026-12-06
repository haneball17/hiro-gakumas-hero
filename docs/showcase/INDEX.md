# 项目展示

| file | topic | one-line summary | fact sources | updated |
| --- | --- | --- | --- | --- |
| [project-overview.html](project-overview.html) | 数字小广项目介绍 | 用途、H.I.F 赛程、自动化流程、实机验证与上手入口。详见 [DMM 窗口操控](dmm-control.html)、[游戏状态获取](game-state.html) 和 [DMM 路线图](dmm-hif-roadmap.html) | README.md、AGENTS.md、docs/assets.md、docs/hif-playbook.md、docs/plugins.md、src/hiro/plugins.py | 2026-11-29 |
| [dmm-control.html](dmm-control.html) | DMM 窗口操控 | 后台截图、坐标换算、窗口对齐光标、滑动与故障处理。参见 [项目介绍](project-overview.html) 和 [截图之后的状态获取](game-state.html) | src/hiro/devices/dmm_win32.py、base.py、desktop.py、win_window.py、src/hiro/runtime/play.py、guard.py、scripts/play.ps1 | 2026-12-01 |
| [game-state.html](game-state.html) | 游戏状态获取 | 截图判页、按页提取、跨帧记账和考试局面。参见 [项目介绍](project-overview.html)、[DMM 截图来源](dmm-control.html) 和 [游戏决策](decision-system.html) | src/hiro/runtime/loop.py、src/hiro/vision/observe.py、src/hiro/loop/session.py、reduce.py、events.py、src/hiro/defaults/exam_state.py、src/hiro/sim/screen_source.py、docs/plugins.md | 2026-12-01 |
| [decision-system.html](decision-system.html) | 游戏决策模块 | 对比六种流派效果与四套优先表，说明 H.I.F 开关、培育资源取舍、考试出牌和 Decision 交接。衔接 [游戏状态获取](game-state.html) | docs/hif-playbook.md、src/hiro/brain/deciders.py、flows.py、guides.py、idol_know.py、src/hiro/state/memory_priority.py、src/hiro/defaults/advisor.py、src/hiro/search/advisor.py、src/hiro/produce/hif.py、src/hiro/exec/exam.py、src/hiro/contracts/decision.py、action.py、app/plugins/settings/settings.go | 2026-12-01 |
| [dmm-hif-roadmap.html](dmm-hif-roadmap.html) | 用 H.I.F 游戏机制看 Windows DMM 路线图 | 开局编成、选拔到本战、R2 读数演练与两条工程路线。另见 [项目总览](project-overview.html) | docs/hif-playbook.md、GitHub 路线图及子工单、两仓账号直读报告 | 2026-12-01 |
