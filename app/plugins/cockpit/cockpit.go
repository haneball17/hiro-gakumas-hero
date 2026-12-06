// Package cockpit 是内置的「游戏运行现状」插件（原驾驶舱）：对话里的对局卡和流式步骤、钉顶对局卡（本文件），
// 页面 / 右侧面板的运行状态（status.go，设计 docs/ryugi/specs/2026-11-29-run-status-page-design.md）。
package cockpit

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"regexp"
	"strings"
	"time"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/labels"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

// MaxStreamSteps 是对话里对局卡最多列多少步（更早的折叠成一行）。
const MaxStreamSteps = 30

type state struct {
	busy map[string]bool // 正在发控制命令的任务
	// stopArm 是点过一次「停止」、在等第二下的任务和点的时间（用户 12-01 定：停止要二次确认，误点会停掉一局 40 分钟的培育）
	stopArm map[string]time.Time
	review  map[string]string
	reviewE map[string]string
	// openExam 是对局卡里点开了逐回合的那几场考试
	openExam map[string]bool
	// 最近的任务（run status），隔一会儿重查：没任务时显示「上一个任务」
	recent    []plugin.Job
	recentAt  time.Time
	recentGet bool
	recentErr string // 上次刷新失败的原因（保留上次成功的）
	// 没任务时的游戏画面（game screen），隔一会儿重截
	shot    string
	shotW   int
	shotH   int
	shotAt  time.Time // 上次发起截图（节流用）
	shotOK  time.Time // 上次截成功（画面下面写的时间）
	shotGet bool
	shotErr string
	copied  string // 「错误信息已整理好」卡上刚复制了哪一项（按钮显示「已复制」）
}

// New 建游戏运行现状插件。
func New() *plugin.Plugin {
	s := &state{busy: map[string]bool{}, review: map[string]string{}, reviewE: map[string]string{}}
	return &plugin.Plugin{
		ID:    "cockpit",
		Name:  "运行状态",
		Icon:  kit.IcGauge,
		Tools: []string{"run events", "run review", "run pause", "run resume", "run stop", "run takeover", "game screen"},
		Cards: map[string]plugin.CardView{
			"run":          func(c *ui.Context, h plugin.Host, card plugin.Card) { s.runCard(c, h, jobID(card)) },
			"run-pinned":   func(c *ui.Context, h plugin.Host, card plugin.Card) { s.pinned(c, h, jobID(card)) },
			"issue-report": s.issueCard, // 设计 2026-12-04「整理错误信息」
		},
		Panel:        func(c *ui.Context, h plugin.Host, route string) { s.panel(c, h, route) },
		Page:         func(c *ui.Context, h plugin.Host, route string) { s.page(c, h, route) },
		ContextTitle: "运行状态",
		Context:      func(ctx context.Context, h plugin.Host) string { return s.context(ctx, h) },
	}
}

func jobID(card plugin.Card) string {
	id, _ := card["jobId"].(string)
	return id
}

func title(v *plugin.JobView, id string) string {
	if v != nil && v.Job != nil {
		if v.Job.Summary != "" {
			return labels.Title(v.Job.Summary)
		}
		return labels.Kind(v.Job.Kind)
	}
	return "对局 " + id
}

func elapsed(h plugin.Host, v *plugin.JobView) string {
	if v == nil || v.Job == nil || v.Job.StartedAt == 0 {
		return ""
	}
	end := float64(h.Now().Unix())
	if v.Job.EndedAt != nil {
		end = *v.Job.EndedAt
	}
	return labels.Elapsed(v.Job.StartedAt, end)
}

func stats(h plugin.Host, v *plugin.JobView) string {
	var parts []string
	if plays(v) {
		parts = append(parts, fmt.Sprintf("%d 步", len(v.Steps())))
	}
	if e := elapsed(h, v); e != "" {
		switch {
		case !v.Live():
			parts = append(parts, "用时 "+e)
		default:
			parts = append(parts, "已用时 "+e)
		}
	}
	return strings.Join(parts, " · ")
}

// plays：一步步打牌 / 培育的任务（有步骤、有画面）。扫描、检查设置、日常这些不是：不写「0 步」「已打」「开局」（N6，11-26 G1）。
func plays(v *plugin.JobView) bool {
	if v == nil || v.Job == nil {
		return true
	}
	return labels.Plays(v.Job.Kind) || len(v.Steps()) > 0
}

func kindOf(v *plugin.JobView) string {
	if v == nil || v.Job == nil {
		return ""
	}
	return v.Job.Kind
}

// 进度行给玩家看：去掉工具日志里的本机路径（「→ /Users/…/out.json」）和「(complete=True)」这类内部字段（N8，11-26 G1 第 2 轮）。
var (
	// 「→ 路径」：工具日志里箭头后面是输出文件和内部字段，整段删到行尾（路径里可能有空格、括号：C:\Program Files (x86)\…）
	progressArrowPath = regexp.MustCompile(`\s*(?:→|->)\s*(?:/|[A-Za-z]:\\).*$`)
	// 不带箭头的 Windows 路径（可能有空格）：从盘符删到行尾
	progressWinPath = regexp.MustCompile(`(^|\s)[A-Za-z]:\\.*$`)
	// 行首或空白后面的类 Unix 绝对路径（不碰「总 36/60」这种数字中间的斜杠）
	progressPath  = regexp.MustCompile(`(^|\s)/[^\s/]+/\S*`)
	progressField = regexp.MustCompile(`\s*[（(]\s*\w+=\w+\s*[)）]`)
)

// dailyLabel 是日常任务各项的中文名（同 tools/daily/run_daily.py 的 LABEL）。
var dailyLabel = map[string]string{
	"activity_funds": "活动费", "presents": "礼物", "assignment": "工作派遣", "contest": "竞赛",
	"shop": "商店", "coin_gacha": "硬币扭蛋", "mission_reward": "任务奖励", "club_reward": "社团",
}

// errKind 是报错前面的异常类名（「ResumeBlocked: 」这种），给人看时去掉。
var errKind = regexp.MustCompile(`^[A-Za-z_.]+(Error|Blocked|Timeout|Exception|Stop): *`)

// errKindIn 是句中（开头、括号或空格后）夹着的异常类名。
var errKindIn = regexp.MustCompile(`(^|[（(\s])[A-Za-z_.]+(Error|Blocked|Timeout|Exception|Stop): *`)

// jsonProgress：日志行是 JSON（日常任务每做完一项写一行）时翻成白话；第二个返回值 = 是不是 JSON 行（是但认不出时返回 ""，不显示原文）。
func jsonProgress(text string) (string, bool) {
	if strings.HasPrefix(text, "[") && json.Valid([]byte(text)) {
		return "", true // 整行是 JSON 数组：认不出、也不露原文（CodeRabbit #229）。普通日志「[时间] [INFO] …」不是合法 JSON，照常显示
	}
	if !strings.HasPrefix(text, "{") {
		return "", false
	}
	var r struct {
		Task   string `json:"task"`
		Result string `json:"result"`
		Error  string `json:"error"`
		OK     *bool  `json:"ok"`
	}
	if err := json.Unmarshal([]byte(text), &r); err != nil {
		// 语法上就不是 JSON：当普通日志；是 JSON 但字段类型对不上（{"result":{...}}）：不露原文（#226 CodeRabbit）
		var syn *json.SyntaxError
		return "", !errors.As(err, &syn)
	}
	what := r.Result
	if r.Error != "" && (r.OK == nil || !*r.OK) {
		why := errKind.ReplaceAllString(r.Error, "")
		if r.Result != "" { // 做到一半停下（PartialStop）：已经做了的照样说（#226 CodeRabbit）
			what = r.Result + "；后面没做完（" + why + "）"
		} else {
			what = "没做成（" + why + "）"
		}
	}
	if what == "" {
		return "", true
	}
	if label := dailyLabel[r.Task]; label != "" {
		return label + "：" + what, true
	}
	return what, true
}

func tidyProgress(text string) string {
	t := logPrefix.ReplaceAllString(text, "")
	if s, ok := jsonProgress(strings.TrimSpace(t)); ok { // 先去掉「[时间] [INFO] [模块]」再认 JSON（日志行可能带前缀）
		return s
	}
	t = progressArrowPath.ReplaceAllString(t, "")
	t = progressWinPath.ReplaceAllString(t, "$1")
	t = progressPath.ReplaceAllString(t, "$1")
	t = progressField.ReplaceAllString(t, "")
	return strings.TrimSpace(t)
}

var logPrefix = regexp.MustCompile(`^\[[^\]]*\]\s*\[[A-Z]+\]\s*\[[^\]]*\]\s*`)

// progress 是不打牌的任务现在做到哪：最近一条日志（去掉时间 / 级别 / 模块前缀），如「回忆扫描：第 70 页，已读 204 格」；
// 没有日志时按状态给一句。
func progress(v *plugin.JobView) string {
	if v != nil {
		for i := len(v.Events) - 1; i >= 0; i-- {
			if e := v.Events[i]; e.Type == "log" {
				if t := tidyProgress(e.Text); t != "" {
					return t
				}
			}
		}
	}
	switch {
	case v == nil || v.State == "running": // 暂停 / 等接手 / 停止中不是在连游戏，交给下面按状态说（#109 review）
		return "正在连接游戏…"
	case v.State == "done":
		return "已完成"
	case v.State == "failed":
		if why := v.FailReason(); why != "" {
			return "运行出错：" + why
		}
		return "运行出错"
	}
	return labels.State(v.State)
}

// ---- 对话里的对局卡：摘要 + 流式步骤 ----

func (s *state) runCard(c *ui.Context, h plugin.Host, id string) {
	v := h.Job(id)
	if v == nil { // 宿主还没开始盯这个任务：当空任务画（CodeRabbit #221）
		v = &plugin.JobView{}
	}
	steps := v.Steps()
	ui.Column(c).MaxWidth(640).Radius(kit.R16).Background(kit.CardBg).Border(kit.Hair, kit.LineStr).Clip().Children(func() {
		head := ui.ButtonBase(c).Key("run-head-"+id).Label(title(v, id)).Justify(ui.Start).AlignItems(ui.Center).Gap(kit.S3).Padding(kit.S3, kit.S4).
			BorderColor(kit.Line).BorderWidth(0, 0, kit.Hair, 0)
		if head.Hovered() {
			head = head.Background(kit.Surface2)
		}
		if head.Children(func() {
			if plays(v) || v.LastFrame() != "" {
				kit.FrameThumb(c, v.LastFrame(), 27, 48, 5)
			}
			ui.Column(c).Gap(kit.S0).Shrink(1).Children(func() {
				ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Children(func() {
					ui.Text(c, title(v, id)).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink)
					kit.StatePillOf(c, kindOf(v), v.State)
				})
				ui.Text(c, stats(h, v)).FontSize(kit.FNote).TextColor(kit.Ink3)
			})
			ui.Spacer(c)
			ui.Text(c, "详情 ›").FontSize(kit.FNote).TextColor(kit.Ink3)
		}).Clicked() {
			h.OpenPanel("cockpit", "job:"+id)
		}
		ui.Column(c).Padding(kit.S1, kit.S3, kit.S3, kit.S3).Children(func() {
			if len(streamRows(steps)) == 0 {
				msg := "暂无步骤记录"
				switch {
				case !plays(v):
					msg = progress(v)
				case v.Live(): // 开局前准备（读编成位、写编成）这段也有进度日志：显示最近一条，没有才说在连游戏（N78）
					msg = progress(v)
				}
				ui.Text(c, msg).FontSize(kit.FNote).TextColor(kit.Ink3).Padding(kit.S3, kit.S2)
				return
			}
			s.stream(c, id, v, MaxStreamSteps)
		})
		failLine(c, v)
	})
}

// stream 是一局的步骤流（最新在下）：对话里的对局卡和页面上的「每一步」共用；超过 limit 条的折叠成一行。
func (s *state) stream(c *ui.Context, id string, v *plugin.JobView, limit int) {
	s.streamBefore(c, id, v, limit, false)
}

// pageRows 是要列的步骤行；dropLast 时最后一行如果就是最新那一步（页面上它已经在「现在」里了）就不列。
// 正在打的考试（合成一组的行）不去掉：「现在」只写最后一步，整场出牌要在这里展开看（11-29 复审）。
func pageRows(v *plugin.JobView, dropLast bool) []streamRow {
	steps := v.Steps()
	rows := streamRows(steps)
	if n := len(rows); dropLast && n > 0 && len(rows[n-1].exam) == 0 && rows[n-1].step.Seq == steps[len(steps)-1].Seq {
		rows = rows[:n-1]
	}
	return rows
}

// streamBefore 同 stream；dropLast 见 pageRows。
func (s *state) streamBefore(c *ui.Context, id string, v *plugin.JobView, limit int, dropLast bool) {
	rows := pageRows(v, dropLast)
	if n := len(rows) - limit; n > 0 {
		ui.Text(c, fmt.Sprintf("已折叠较早 %d 条（完整记录见复盘）", n)).FontSize(kit.FNote).TextColor(kit.Ink3).Padding(kit.S2, kit.S2)
		rows = rows[n:]
	}
	for i, r := range rows {
		now := i == len(rows)-1 && v.Live() && (!dropLast || len(r.exam) > 0)
		if len(r.exam) > 0 {
			s.examRow(c, id, r.exam, now)
		} else {
			stepRow(c, r.step, now)
		}
	}
}

// failLine 是出错停下的对局卡底部那行红字原因（11-25 review：原因原来只在日志里，对局卡看不到）。
func failLine(c *ui.Context, v *plugin.JobView) {
	if done := v.DoneText(); done != "" {
		// 做完的结果（日常每项做了什么），一项一行
		ui.Column(c).Gap(kit.S1).Padding(kit.S3, kit.S4).Background(kit.Surface2).Children(func() {
			ui.Text(c, "结果").FontSize(kit.FNote).FontWeight(600).TextColor(kit.Ink2)
			for _, part := range strings.Split(done, "；") {
				ui.Text(c, part).FontSize(kit.FNote).TextColor(kit.Ink).Wrap()
			}
		})
		return
	}
	why := v.FailReason()
	if why == "" {
		return
	}
	ui.Row(c).Gap(kit.S3).Padding(kit.S3, kit.S4).Background(kit.BadT).AlignItems(ui.Start).Children(func() {
		ui.Text(c, "出错原因").FontSize(kit.FNote).FontWeight(600).TextColor(kit.BadInk).Shrink(0)
		ui.Text(c, why).FontSize(kit.FNote).TextColor(kit.Ink).Wrap().Shrink(1)
	})
}

// streamRow 是对话里对局卡的一行：一步，或者连着的一场考试（合成一行，点开看逐回合）。
type streamRow struct {
	step plugin.JobEvent
	exam []plugin.JobEvent
}

// examPages 是考试中的页面（连着的这些步合成一行）。
var examPages = map[string]bool{"HIF_EXAM": true}

// streamRows（11-25 review）：没有动作、也没写理由的步（ALLOWANCE 等，一局 143 步里有 36 步）不进流；连着的考试步合成一行。
func streamRows(steps []plugin.JobEvent) []streamRow {
	var out []streamRow
	inExam := false // 上一条是考试步（空步也会结束一场考试：两场之间只隔着 ALLOWANCE 时不能合成一场）
	for _, e := range steps {
		if e.Action == "" && strings.TrimSpace(e.Text) == "" && !examPages[e.Page] {
			inExam = false
			continue
		}
		if examPages[e.Page] {
			was := inExam
			inExam = true
			if n := len(out); n > 0 && len(out[n-1].exam) > 0 && was {
				out[n-1].exam = append(out[n-1].exam, e)
				continue
			}
			out = append(out, streamRow{exam: []plugin.JobEvent{e}})
			continue
		}
		inExam = false
		out = append(out, streamRow{step: e})
	}
	return out
}

// examSummary 是一场考试那一行的话：出了几张牌、几瓶饮料，最后一次预测的终局分。
func examSummary(steps []plugin.JobEvent) string {
	cards, drinks := 0, 0
	predict := ""
	for _, e := range steps {
		switch e.Action {
		case "PlayCard":
			cards++
		case "UseDrink":
			drinks++
		}
		if p := labels.Predict(e.Text); p != "" {
			predict = p
		}
	}
	if cards+drinks == 0 { // 步里没写动作（旧记录 / 别的出招插件）：用最后一步自己的话
		return labels.Reason(steps[len(steps)-1].Text)
	}
	parts := []string{fmt.Sprintf("出了 %d 张牌", cards)}
	if drinks > 0 {
		parts[0] += fmt.Sprintf("、%d 瓶饮料", drinks)
	}
	if predict != "" {
		parts = append(parts, "预计终局 "+predict+" 分")
	}
	return strings.Join(parts, " · ")
}

func (s *state) examRow(c *ui.Context, jobID string, steps []plugin.JobEvent, now bool) {
	key := fmt.Sprintf("%s-exam-%d", jobID, steps[0].Seq)
	if s.openExam == nil {
		s.openExam = map[string]bool{}
	}
	open := s.openExam[key]
	b := ui.ButtonBase(c).Key(key).Label("展开这场考试").Justify(ui.Start).Gap(kit.S3).Padding(kit.S3, kit.S2).Radius(kit.R8)
	if open {
		b = b.Label("收起这场考试")
	}
	if now {
		b = b.Background(kit.BrandT)
	} else if b.Hovered() {
		b = b.Background(kit.Surface2)
	}
	if b.Children(func() {
		t := labels.Clock(steps[0].T)
		if now {
			t = "现在"
		}
		ui.Text(c, t).FontSize(kit.FLabel).TextColor(kit.Ink3).Width(36).Shrink(0)
		ui.Column(c).Gap(kit.S0).Shrink(1).Children(func() {
			ui.Row(c).Gap(kit.S2).AlignItems(ui.Center).Children(func() {
				ui.Text(c, labels.Page(steps[0].Page)).FontSize(kit.FNote).FontWeight(600).TextColor(kit.Ink)
				kit.SourceTag(c, steps[len(steps)-1].Source)
			})
			ui.Text(c, examSummary(steps)).FontSize(kit.FNote).TextColor(kit.Ink2).Wrap()
		})
		ui.Spacer(c)
		arrow := "›"
		if open {
			arrow = "⌄"
		}
		ui.Text(c, arrow).FontSize(kit.FNote).TextColor(kit.Ink3)
	}).Clicked() {
		s.openExam[key] = !open
	}
	if open {
		ui.Column(c).Padding(0, 0, 0, kit.S7).Children(func() {
			for _, e := range steps {
				stepRow(c, e, false)
			}
		})
	}
}

func stepRow(c *ui.Context, e plugin.JobEvent, now bool) {
	r := ui.Row(c).Key(fmt.Sprintf("step-%d", e.Seq)).Gap(kit.S3).Padding(kit.S3, kit.S2).Radius(kit.R8)
	if now {
		r = r.Background(kit.BrandT)
	}
	r.Children(func() {
		t := labels.Clock(e.T)
		if now {
			t = "现在"
		}
		ui.Text(c, t).FontSize(kit.FLabel).TextColor(kit.Ink3).Width(36).Shrink(0)
		ui.Column(c).Gap(kit.S0).Shrink(1).Children(func() {
			ui.Row(c).Gap(kit.S2).AlignItems(ui.Center).Children(func() {
				ui.Text(c, labels.Page(e.Page)).FontSize(kit.FNote).FontWeight(600).TextColor(kit.Ink)
				if a := labels.Action(e.Action); a != "" && a != labels.Page(e.Page) {
					ui.Text(c, "· "+a).FontSize(kit.FNote).TextColor(kit.Ink3)
				}
				kit.SourceTag(c, e.Source)
			})
			if text := labels.Reason(e.Text); text != "" {
				ui.Text(c, text).FontSize(kit.FNote).TextColor(kit.Ink2).Wrap()
			}
		})
	})
}

// ---- 钉顶对局卡 ----

func (s *state) pinned(c *ui.Context, h plugin.Host, id string) {
	v := h.Job(id)
	if v == nil { // 宿主还没开始盯这个任务：当空任务画（CodeRabbit #221）
		v = &plugin.JobView{}
	}
	steps := v.Steps()
	b := ui.ButtonBase(c).Key("pinned-"+id).Label(title(v, id)).Justify(ui.Start).AlignItems(ui.Center).Gap(kit.S4).Padding(kit.S3, kit.S4).
		Radius(kit.R16-2).Background(kit.CardBg).Border(kit.Hair, kit.LineStr).Shadow(0, 4, 16, 0, kit.ShadowWarm)
	if b.Children(func() {
		kit.FrameThumb(c, v.LastFrame(), 30, 54, 5)
		ui.Column(c).Gap(kit.S1).Grow(1).Shrink(1).Children(func() {
			ui.Row(c).AlignItems(ui.Center).Gap(kit.S3).Children(func() {
				ui.Box(c).Size(7, 7).Radius(4).Background(kit.Brand).Shrink(0)
				name, _ := splitTitle(title(v, id)) // 只写任务名：说明很长时原来会折成两行把用时挤歪（11-29）
				ui.Text(c, name).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink).SingleLine().Shrink(1)
				ui.Text(c, stats(h, v)).FontSize(kit.FNote).TextColor(kit.Ink3).SingleLine().Shrink(0)
			})
			last := progress(v) // 对局还没有步骤时（开局前准备）也显示最近一条进度，不固定写「正在连接游戏」（N78）
			if n := len(steps); n > 0 {
				last = labels.Page(steps[n-1].Page) + " · " + labels.Reason(steps[n-1].Text)
			}
			ui.Text(c, last).FontSize(kit.FNote).TextColor(kit.Ink2).MaxLines(1).Ellipsis("…")
		})
		s.controls(c, h, v, id, true)
	}).Clicked() {
		h.OpenPanel("cockpit", "job:"+id)
	}
}

// controls 是暂停 / 接手 / 继续 / 停止；compact 时只有图标。
func (s *state) controls(c *ui.Context, h plugin.Host, v *plugin.JobView, id string, compact bool) {
	if !v.Live() {
		return
	}
	pausable := v.Job == nil || v.Job.Pausable == nil || *v.Job.Pausable
	type btn struct {
		action, label string
		icon          *ui.SVG
	}
	var bs []btn
	switch v.State {
	case "running":
		if pausable {
			bs = append(bs, btn{"pause", "暂停", kit.IcPause})
			if !compact {
				bs = append(bs, btn{"takeover", "手动接管", nil})
			}
		}
	case "paused", "takeover":
		bs = append(bs, btn{"resume", "继续", kit.IcPlay})
	}
	armed := s.stopArmed(h, id)
	ui.Row(c).Gap(kit.S2).Wrap().AlignItems(ui.Center).Children(func() {
		for _, b := range bs {
			var el ui.Element
			if compact && b.icon != nil {
				el = kit.IconButton(c, b.icon, b.label)
			} else if b.action == "resume" {
				el = kit.Primary(c, b.label)
			} else {
				el = kit.Secondary(c, b.label)
			}
			if el.Key("ctl-" + id + "-" + b.action).Disabled(s.busy[id]).Clicked() {
				delete(s.stopArm, id) // 点了别的就不算在等第二下（#279 复核）
				s.control(h, id, b.action)
			}
		}
		// 停止和暂停拉开一点、红字；点一下先变成「再点一次停止」，几秒内再点才停
		ui.Box(c).Width(kit.S3)
		label := "停止"
		if armed {
			label = "再点一次停止"
			if compact { // 置顶卡窄，长了会把任务名挤没（#279 复核）
				label = "确认停止"
			}
		}
		var stop ui.Element
		if compact && !armed {
			stop = kit.IconButton(c, kit.IcStop, "停止").Border(kit.Hair, kit.BadLine)
		} else {
			stop = kit.Secondary(c, label).TextColor(kit.BadInk).Border(kit.Hair, kit.BadLine)
			if armed {
				stop = stop.Background(kit.BadT)
			}
		}
		if stop.Key("ctl-" + id + "-stop").Label(label).Disabled(s.busy[id]).Clicked() {
			if at, ok := s.stopArm[id]; ok && h.Now().Sub(at) < stopDoubleClick {
				// 双击（手抖）不算两下：第二下离第一下太近就不理
			} else if s.stopArmed(h, id) {
				delete(s.stopArm, id)
				s.control(h, id, "stop")
			} else {
				if s.stopArm == nil {
					s.stopArm = map[string]time.Time{}
				}
				s.stopArm[id] = h.Now()
			}
		}
		// N194（12-03）：待确认的 5 秒里写明还剩几秒、要再点一次才会停；过了时间按钮复原、这行消失（之前只有按钮字变了，
		// 慢一点点第二下就过期，看起来像点了没反应）
		if left, ok := s.stopLeft(h, id); ok && !compact {
			ui.Text(c, fmt.Sprintf("%d 秒内再点一次才会停止", left)).FontSize(kit.FNote).TextColor(kit.BadInk).Shrink(0)
		}
	})
}

// stopLeft：「停止」点过第一下、还在等第二下时，剩几秒（向上取整，至少 1）。
func (s *state) stopLeft(h plugin.Host, id string) (int, bool) {
	if !s.stopArmed(h, id) {
		return 0, false
	}
	left := stopConfirmWindow - h.Now().Sub(s.stopArm[id])
	n := int((left + time.Second - 1) / time.Second)
	if n < 1 {
		n = 1
	}
	return n, true
}

// stopConfirmWindow 是点了第一下「停止」后，第二下在多久之内算数；
// stopDoubleClick 以内的第二下当成双击、不算（#279 复核）。
const (
	stopConfirmWindow = 5 * time.Second
	stopDoubleClick   = 300 * time.Millisecond
)

// stopArmed：这个任务的「停止」点过第一下、还在等第二下（过了时间就作废）。
func (s *state) stopArmed(h plugin.Host, id string) bool {
	at, ok := s.stopArm[id]
	if !ok {
		return false
	}
	if h.Now().Sub(at) > stopConfirmWindow {
		delete(s.stopArm, id)
		return false
	}
	return true
}

func (s *state) control(h plugin.Host, id, action string) {
	s.busy[id] = true
	h.Go(func() func() {
		_ = h.Call(context.Background(), []string{"run", action, "--job", id})
		return func() { delete(s.busy, id) }
	})
}

func scoreStrip(c *ui.Context, exams []plugin.ExamScore) {
	ui.Row(c).Gap(kit.S7).Wrap().AlignItems(ui.End).Children(func() {
		for i, e := range exams {
			if e.Score == nil {
				continue
			}
			label := e.Label
			if j := strings.Index(label, "#"); j >= 0 {
				label = label[:j]
			}
			label = labels.Exam(label)
			if label == "" {
				label = fmt.Sprintf("第 %d 场", i+1)
			}
			ui.Column(c).Gap(kit.S0).Children(func() {
				ui.Text(c, label).FontSize(kit.FTag).TextColor(kit.Ink3)
				size, col := float32(20), kit.Ink
				if i == len(exams)-1 {
					size, col = 28, kit.WarnInk
				}
				ui.Text(c, thousands(int64(*e.Score))).FontSize(size).FontWeight(700).Italic().TextColor(kit.InkOf(col))
			})
		}
	})
}

func thousands(n int64) string {
	s := fmt.Sprint(n)
	var b strings.Builder
	for i, r := range s {
		if i > 0 && (len(s)-i)%3 == 0 && r != '-' {
			b.WriteByte(',')
		}
		b.WriteRune(r)
	}
	return b.String()
}

func (s *state) reviewButton(c *ui.Context, h plugin.Host, id string) {
	label := "查看复盘"
	if s.busy["review-"+id] {
		label = "生成中…"
	}
	if kit.Secondary(c, label).Key("review-" + id).Disabled(s.busy["review-"+id]).Clicked() {
		s.busy["review-"+id] = true
		h.Go(func() func() {
			var d struct {
				Path string `json:"path"`
			}
			err := h.Call(context.Background(), []string{"run", "review", "--job", id}).Decode(&d)
			return func() {
				delete(s.busy, "review-"+id)
				if err != nil {
					s.reviewE[id] = err.Error()
					return
				}
				s.review[id] = d.Path
				h.OpenPanel("cockpit", "review:"+id)
			}
		})
	}
	if e := s.reviewE[id]; e != "" {
		ui.Text(c, e).FontSize(kit.FNote).TextColor(kit.BadInk)
	}
}

// reviewPanel 是复盘页；网页视图见 kit.WebPanel（任务 16），这里先给本机路径。
func (s *state) reviewPanel(c *ui.Context, h plugin.Host, id string) {
	if ReviewView != nil {
		ReviewView(c, h, id)
		return
	}
	kit.Note(c, "复盘页在："+s.review[id])
}

// ReviewView 画某局的复盘页（main 里接上网页视图）。
var ReviewView func(c *ui.Context, h plugin.Host, jobID string)

// ---- 上下文 ----

func (s *state) context(ctx context.Context, h plugin.Host) string {
	var b strings.Builder
	if id := h.LiveJob(); id != "" {
		v := h.Job(id)
		if v == nil { // 宿主还没开始盯这个任务：当空任务画（CodeRabbit #221）
			v = &plugin.JobView{}
		}
		b.WriteString("正在跑：" + title(v, id) + "（" + labels.StateOf(kindOf(v), v.State) + "，" + stats(h, v) + "）\n")
		st := v.Steps()
		if n := len(st); n > 0 {
			b.WriteString("最近几步：\n")
			for _, e := range st[max(0, n-5):] {
				b.WriteString("- " + labels.Page(e.Page) + "（" + labels.Source(e.Source) + "）：" + e.Text + "\n")
			}
		}
	} else {
		b.WriteString("当前无运行中的任务。\n")
	}
	var stt struct {
		Recent []plugin.Job `json:"recent"`
	}
	if h.Call(ctx, []string{"run", "status"}).Decode(&stt) == nil && len(stt.Recent) > 0 {
		b.WriteString("最近几局：\n")
		for i, j := range stt.Recent {
			if i >= 3 {
				break
			}
			name := labels.Title(j.Summary)
			if name == "" {
				name = labels.Kind(j.Kind)
			}
			b.WriteString("- " + time.Unix(int64(j.StartedAt), 0).Format("01-02 15:04") + " " + name + " · " + labels.State(j.State) + "\n")
		}
	}
	return b.String()
}
