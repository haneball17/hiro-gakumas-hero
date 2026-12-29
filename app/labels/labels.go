// Package labels 是界面上的叫法：页面名、动作名、任务种类、状态、谁定的、属性（原 src/lib/labels.ts）。
package labels

import (
	"fmt"
	"regexp"
	"strings"
	"time"
)

var states = map[string]string{
	"running":  "运行中",
	"pausing":  "等待暂停",
	"paused":   "已暂停",
	"takeover": "接管中",
	"stopping": "停止中",
	"done":     "已完成",
	"failed":   "已出错",
	"stopped":  "已停止",
	"lost":     "已中断",
}

var kinds = map[string]string{
	"tops":            "TOPS 等级考试",
	"hif":             "H.I.F",
	"hajime":          "初",
	"nia":             "N.I.A",
	"tower":           "偶像之路",
	"daily":           "日常",
	"main-task":       "初星课题",
	"story":           "初星剧情",
	"contest-unit":    "竞赛编队",
	"scan-idols":      "扫描偶像卡",
	"scan-supports":   "扫描支援卡",
	"scan-memories":   "扫描回忆",
	"scan-account":    "读取首页数值",
	"check-settings":  "检查游戏设置",
	"write-formation": "写入编成",
	"fit-window":      "调整窗口大小",
	"selftest":        "自检",
}

var pages = map[string]string{
	"TOPS_CONTEST":                     "竞赛",
	"TOPS_DATA_DISCARD":                "存档冲突",
	"TOPS_RESUME":                      "中断存档",
	"TOPS_TOP":                         "TOPS首页",
	"TOPS_PREP_1":                      "核对偶像",
	"TOPS_PREP_2":                      "核对回忆编成",
	"TOPS_PREP_3":                      "确认开局",
	"TOPS_REROLL_CONFIRM":              "确认重抽",
	"TOPS_CARD_SELECT_CONFIRM":         "确认选卡",
	"TOPS_REWARD":                      "领取奖励",
	"TOPS_LESSON_SELECT":               "选择课程",
	"TOPS_LESSON":                      "上课中",
	"TOPS_LESSON_RESULT":               "课程结果",
	"TOPS_SETUP":                       "考前准备",
	"TOPS_SETUP_HEAL_CONFIRM":          "确认恢复体力",
	"TOPS_SETUP_ENHANCE":               "强化技能卡",
	"TOPS_SETUP_CUSTOMIZE":             "定制技能卡",
	"TOPS_SETUP_CUSTOMIZE_MENU":        "选择定制效果",
	"TOPS_SETUP_CUSTOMIZE_CONFIRM":     "确认定制",
	"TOPS_SETUP_ACTION_CONFIRM":        "确认操作",
	"TOPS_EXAM_BRIEFING":               "考试说明",
	"TOPS_SPLASH":                      "等级考试",
	"TOPS_EXAM":                        "考试中",
	"TOPS_EXAM_RESULT":                 "考试结果",
	"TOPS_RETRY_CONFIRM":               "确认再挑战",
	"TOPS_RETRY_TICKET_CONFIRM":        "确认再挑战券",
	"TOPS_BREAKTHROUGH":                "选择突破奖励",
	"TOPS_FREE_CUSTOMIZE":              "免费定制",
	"TOPS_FREE_CUSTOMIZE_SKIP_CONFIRM": "确认跳过定制",
	"TOPS_CARD_SWAP":                   "换卡",
	"TOPS_CARD_SWAP_CONFIRM":           "确认换卡",
	"TOPS_CARD_SWAP_SKIP_CONFIRM":      "确认跳过换卡",
	"TOPS_FINAL_RESULT":                "等级结算",

	"HOME":                  "首页",
	"SELFTEST":              "自检",
	"ACTION_SELECT":         "选行动",
	"HIF_EXAM":              "考试中",
	"HIF_EXAM_BRIEFING":     "考试说明",
	"HIF_EXAM_RESULT":       "考试结果",
	"HIF_FINALS_START":      "本战开始",
	"HIF_FINALS_RANKING":    "本战排名",
	"HIF_ROUND_INTERVAL":    "轮间",
	"SELECT_CARD":           "选技能卡",
	"SELECT_DRINK":          "选饮料",
	"SELECT_PITEM":          "选 P 道具",
	"PRODUCE_START_CONFIRM": "开局确认",
	"PRODUCE_END":           "培育结束",
	"PRODUCE_LOG":           "培育记录",
	"CONSULT":               "相谈",
	"STUDY":                 "授业",
	"OUTING":                "外出",
	"EVENT_CHOICE":          "事件选项",
	"DECK_LIST":             "牌组",
	"SKILL_CARD_REMOVAL":    "删卡",
	"SKILL_CARD_ENHANCE":    "强化卡",
	"SKILL_CARD_CHANGE_1":   "换卡",
	"SKILL_CARD_CHANGE_2":   "换卡",
	"PDRINK_MAX":            "饮料已满",
	"PDRINK_MAX_CONFIRM":    "饮料已满",
	"SPECIAL_GUIDANCE":      "特别指导",
	"PITEM_CUSTOMIZE":       "P 道具定制",
	"PITEM_CUSTOMIZE_DONE":  "P 道具定制",
	"CUSTOMIZE_RESULT":      "定制结果",
	"UPGRADE_RESULT":        "强化结果",
	"DELETE_RESULT":         "删卡结果",
	"DIALOG":                "弹窗",
	"ACQUIRE":               "获得",
	"STAR_GAIN":             "获得星",
	"MENU":                  "菜单",
	"TRANSITION":            "切换中",
	"LOADING":               "加载中",
	"GIFT":                  "礼物",
	"ALLOWANCE":             "活动支给",
	"commu":                 "剧情",
	"unknown":               "未知页面",
	"TOWER_LAYERS":          "偶像之路 · 选层",
	"TOWER_FORMATION":       "偶像之路 · 编成",
}

var actions = map[string]string{
	"ProduceNext":         "选行动",
	"ActivateEffect":      "选取",
	"ExcludeCard":         "跳过",
	"Reroll":              "刷新候选",
	"ShopBuy":             "购买",
	"ShopUpgradeCard":     "强化",
	"ShopEnd":             "离开商店",
	"EventSelect":         "选选项",
	"PresentReceive":      "领取",
	"IntervalBuy":         "轮间购买",
	"IntervalUpgradeCard": "轮间强化",
	"IntervalChangeCard":  "轮间换卡",
	"IntervalEnd":         "结束轮间",
	"CustomizeCard":       "定制",
	"CustomizeEnd":        "结束定制",
	"SelectFormation":     "选编成",
	"ChangeCard":          "换卡",
	"RemoveCard":          "删卡",
	"EnhanceCard":         "强化卡",
	"Dialog":              "处理弹窗",
	"SelectQualifyMemory": "选回忆",
	"DiscardDrink":        "丢弃饮料",
	"PlayCard":            "出牌",
	"UseDrink":            "喝饮料",
	"Skip":                "跳过",
	"Continue":            "继续",
	"Wait":                "等待",
	"Recover":             "恢复",
	"Noop":                "无操作",
	"Lesson":              "上课",
	"Pick":                "选择",
}

var timings = map[string]string{
	"start":                 "开局",
	"mid":                   "中间",
	"final":                 "最终",
	"HOME":                  "首页",
	"SELFTEST":              "自检",
	"ACTION_SELECT":         "选行动",
	"HIF_EXAM":              "考试中",
	"HIF_EXAM_BRIEFING":     "考试说明",
	"HIF_EXAM_RESULT":       "考试结果",
	"HIF_FINALS_START":      "本战开始",
	"HIF_FINALS_RANKING":    "本战排名",
	"HIF_ROUND_INTERVAL":    "轮间",
	"SELECT_CARD":           "选技能卡",
	"SELECT_DRINK":          "选饮料",
	"SELECT_PITEM":          "选 P 道具",
	"PRODUCE_START_CONFIRM": "开局确认",
	"PRODUCE_END":           "培育结束",
	"PRODUCE_LOG":           "培育记录",
	"CONSULT":               "相谈",
	"STUDY":                 "授业",
	"OUTING":                "外出",
	"EVENT_CHOICE":          "事件选项",
	"DECK_LIST":             "牌组",
	"SKILL_CARD_REMOVAL":    "删卡",
	"SKILL_CARD_ENHANCE":    "强化卡",
	"SKILL_CARD_CHANGE_1":   "换卡",
	"SKILL_CARD_CHANGE_2":   "换卡",
	"PDRINK_MAX":            "饮料已满",
	"PDRINK_MAX_CONFIRM":    "饮料已满",
	"SPECIAL_GUIDANCE":      "特别指导",
	"PITEM_CUSTOMIZE":       "P 道具定制",
	"PITEM_CUSTOMIZE_DONE":  "P 道具定制",
	"CUSTOMIZE_RESULT":      "定制结果",
	"UPGRADE_RESULT":        "强化结果",
	"DELETE_RESULT":         "删卡结果",
	"DIALOG":                "弹窗",
	"ACQUIRE":               "获得",
	"STAR_GAIN":             "获得星",
	"MENU":                  "菜单",
	"TRANSITION":            "切换中",
	"GIFT":                  "礼物",
	"commu":                 "剧情",
	"unknown":               "未知页面",
	"TOWER_LAYERS":          "偶像之路 · 选层",
	"TOWER_FORMATION":       "偶像之路 · 编成",
}

var attrs = map[string]string{
	"Vo": "声乐", "Da": "舞蹈", "Vi": "视觉",
	"vocal": "声乐", "dance": "舞蹈", "visual": "视觉", "assist": "辅助",
}

func pick(m map[string]string, k, empty string) string {
	if k == "" {
		return empty
	}
	if v, ok := m[k]; ok {
		return v
	}
	return k
}

// Page 是页面名（trace 的场景名）的中文；没收录的原样返回，空的是「—」。
func Page(p string) string { return pick(pages, p, "—") }

// ProgressPage 只返回可显示的页面名；不明确时让进度文案说明正在做什么。
func ProgressPage(p string) string {
	if p == "unknown" {
		return ""
	}
	return pages[p]
}

// Action 是动作名的中文。
func Action(a string) string { return pick(actions, a, "") }

// Kind 是任务种类（hajime、hif、scan-supports…）的中文。
func Kind(k string) string { return pick(kinds, k, "") }

// Title 是任务摘要当标题用的那一行：只取第一行（摘要后面可能跟着「开局前：…」说明，N9，11-26 G1）。
func Title(summary string) string {
	if i := strings.IndexByte(summary, '\n'); i >= 0 {
		summary = summary[:i]
	}
	return strings.TrimSpace(summary)
}

// State 是任务状态的中文。
func State(s string) string { return pick(states, s, "") }

// Plays 是一步步打牌 / 培育的任务（有步骤、有画面、说「游玩中」「已打」）；扫描、检查设置、日常这些不是（N6，11-26 G1）。
func Plays(kind string) bool {
	switch kind {
	case "hajime", "nia", "tower", "tops", "hif", "main-task", "story", "selftest":
		return true
	}
	return false
}

// StateOf 是带上任务种类的状态中文：不是打牌 / 培育的任务在跑时说「进行中」，不说「游玩中」。
func StateOf(kind, s string) string {
	if s == "running" && kind != "" && !Plays(kind) {
		return "进行中"
	}
	return State(s)
}

// Timing 是回忆时机的中文。
func Timing(s string) string { return pick(timings, s, "") }

// Attr 是属性（Vo / vocal…）的中文。
func Attr(a string) string { return pick(attrs, a, "") }

var (
	reLLM    = regexp.MustCompile(`llm|claude|codex|openai|deepseek`)
	reRescue = regexp.MustCompile(`rescue|fallback|兜底`)
	reAlgo   = regexp.MustCompile(`bench|search|gnrpa|uinet|sim|algo|engine`)
	reRule   = regexp.MustCompile(`rule|community|default|plan`)
)

// IsPluginSource 是这一步是不是插件定的（事件 source 为 plugin:<id@版本>，见 hiro.cli.jobs.step_event）。
func IsPluginSource(s string) bool { return strings.HasPrefix(s, "plugin:") }

// Source 是每一步谁定的：规则、算法、LLM、兜底、插件 <id>；空的是「自动」。
func Source(s string) string {
	if IsPluginSource(s) {
		id, _, _ := strings.Cut(strings.TrimPrefix(s, "plugin:"), "@")
		return strings.TrimSpace("插件 " + id)
	}
	l := strings.ToLower(s)
	switch {
	case l == "":
		return "自动"
	case reLLM.MatchString(l):
		return "LLM"
	case reRescue.MatchString(l):
		return "兜底"
	case reAlgo.MatchString(l):
		return "算法"
	case reRule.MatchString(l):
		return "规则"
	}
	return s
}

var logPrefix = regexp.MustCompile(`^\[\d{4}-\d\d-\d\d [\d:,.]+\]\s*\[[A-Z]+\]\s*\[[^\]]+\]\s*`)

// LogText 去掉日志行的「[时间] [级别] [模块]」前缀。
func LogText(s string) string { return logPrefix.ReplaceAllString(s, "") }

// Elapsed 是 start 到 now（秒）过了多久。
func Elapsed(start, now float64) string {
	m := int(max(0, now-start) / 60)
	switch {
	case m < 1:
		return "不到 1 分钟"
	case m < 60:
		return fmt.Sprintf("%d 分钟", m)
	}
	return fmt.Sprintf("%d 小时 %d 分", m/60, m%60)
}

// Clock 是秒级时间戳的「时:分」（本地时区）。
func Clock(t float64) string { return time.Unix(int64(t), 0).Format("15:04") }

var tools = map[string]string{
	"info_summary": "读取账号概况", "info_supports": "查询支援卡", "info_memories": "查询回忆", "info_idols": "查询偶像卡",
	"info_affection": "查询好感度", "info_formations": "查询编成位", "info_game_settings": "检查游戏设置",
	"catalog_search": "搜索资料库", "catalog_get": "查询资料库", "catalog_supports": "查询支援卡资料", "catalog_sync": "同步资料库",
	"plan_formation": "生成编成方案", "plan_show": "查看编成方案", "plan_slots": "查看我的编成", "plan_set_slots": "修改方案编成号", "storage_usage": "查看存储空间", "write_formation": "准备写入编成", "scan_formations": "准备读取编成位",
	"run_start": "发起任务", "run_status": "查询任务状态", "run_events": "读取对局步骤", "doctor": "检测运行环境", "tools": "查询可用工具",
	// 设计 2026-12-04「查询工具」
	"job_list": "查询最近任务", "job_show": "查看任务详情", "job_frame": "查看任务画面", "job_advise": "查询修复建议", "job_fixes": "查看常见失败表", "report_bundle": "整理错误信息", "settings_show": "查看设置", "skill_list": "查询排查指引", "skill_read": "阅读排查指引",
	// G1 第 3 轮（N32）：对话里露出了「choose_idol 等你选」。注册表里给 agent 的工具都要在这里有说法（tests/test_tool_labels.py 查）
	"choose_idol": "选择偶像卡", "cancel": "取消待确认任务", "pending_list": "查询待确认任务", "plugins_list": "查询已装插件", "data_status": "查询游戏数据版本", "data_check": "检查游戏数据更新",
	"schedule_show": "查看日程模板", "schedule_check": "检查日程模板", "schedule_init": "新建日程模板",
	"run_pause": "暂停任务", "run_resume": "继续任务", "run_stop": "停止任务", "run_takeover": "接管任务", "run_report": "查看对局报告",
	"run_review": "查看对局复盘", "secret_copy": "复制账号信息", "secret_list": "查询已存账号",
	"usage_chat": "查询对话用量", "usage_daily": "查询每日用量", "usage_job": "查询任务用量", "usage_monthly": "查询每月用量", "usage_recent": "查询近期用量",
}

// Tool 是 agent 工具名（info_idols…）给玩家看的说法；插件的工具统称「调用插件工具」。
func Tool(name string) string {
	if v, ok := tools[name]; ok {
		return v
	}
	if strings.HasPrefix(name, "plugin_") {
		return "调用插件工具"
	}
	return name
}

var (
	reTag      = regexp.MustCompile(`\s*\[[^\[\]]*\]`)
	reGuideKey = regexp.MustCompile(`攻略 [A-Za-z0-9_.\-]+、?`)
	reAlgoHead = regexp.MustCompile(`^[A-Za-z]+（[^）]*）：`)
	rePredict  = regexp.MustCompile(`；?\s*终局分预测中位\s*([\d,]+)`)
)

// Reason 把每一步的理由改成玩家看得懂的话（11-25 review）：去掉规则标签 [g8-PRO]、攻略键名、
// 算法内部名「ExamGnrpa（画面读数）：」，「终局分预测中位 N」写成「预计终局 N 分」。
func Reason(s string) string {
	s = reTag.ReplaceAllString(s, "")
	s = reGuideKey.ReplaceAllString(s, "")
	algo := reAlgoHead.MatchString(s)
	s = reAlgoHead.ReplaceAllString(s, "")
	s = rePredict.ReplaceAllString(s, " · 预计终局 $1 分")
	if algo && s != "" && !strings.HasPrefix(s, " · ") {
		s = "出 " + s
	}
	s = strings.NewReplacer("（、", "（", "、）", "）", "（）", "", "；）", "）").Replace(s)
	return strings.TrimSpace(s)
}

// Predict 是理由里的「终局分预测中位 N」（没有为空）。
func Predict(s string) string {
	if m := rePredict.FindStringSubmatch(s); m != nil {
		return m[1]
	}
	return ""
}

// Exam 是考试 / 课程标签（hajime-final、hajime-lesson-vo-hard、nia-mid2、r1、tower-12…）给玩家看的说法；认不出原样返回。
// N38（G1 第 3 轮 11-26）：游戏运行现状的成绩区直接露出 hajime-lesson-vo-hard / hajime-mid1 / hajime-final。
func Exam(label string) string {
	l := strings.ToLower(strings.TrimSpace(label))
	if i := strings.IndexByte(l, '#'); i >= 0 {
		l = l[:i]
	}
	stage := map[string]string{"mid": "中间考试", "mid1": "中间考试", "mid2": "第 2 次中间考试", "final": "最终考试"}
	for _, mode := range []string{"hajime-", "nia-"} {
		if rest, ok := strings.CutPrefix(l, mode); ok {
			if v, ok := stage[rest]; ok {
				return v
			}
			if lesson, ok := strings.CutPrefix(rest, "lesson"); ok {
				if lesson == "" {
					return "课程"
				}
				parts := strings.Split(strings.TrimPrefix(lesson, "-"), "-")
				attr, ok := map[string]string{"vo": "Vo", "da": "Da", "vi": "Vi"}[parts[0]]
				if !ok || len(parts) > 2 || !strings.HasPrefix(lesson, "-") {
					return label // 认不出的格式原样给（#165 review）
				}
				out := attr + " 课程"
				if len(parts) == 2 {
					switch parts[1] {
					case "hard":
						out = "冲刺 " + out
					case "sp":
						out = "SP " + out
					default:
						return label
					}
				}
				return out
			}
		}
	}
	switch {
	case l == "r1":
		return "本战 R1" // H.I.F 本战两轮（选拔是 qualify-N）
	case l == "r2":
		return "本战 R2"
	case strings.HasPrefix(l, "tops-s"):
		n, stage, _ := strings.Cut(strings.TrimPrefix(l, "tops-s"), "-")
		if stage == "lesson" {
			return "第 " + n + " 关课程"
		}
		if stage == "exam" {
			return "第 " + n + " 关考试"
		}
	case strings.HasPrefix(l, "tower-"):
		if n := strings.TrimPrefix(l, "tower-"); n != "" && n != "x" {
			return "第 " + n + " 层"
		}
		return "偶像之路"
	}
	return label
}
