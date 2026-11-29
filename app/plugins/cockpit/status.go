package cockpit

// 游戏运行现状：页面（宽版）和右侧面板（窄版）。设计 docs/ryugi/specs/2026-11-29-run-status-page-design.md。
//
// 一张大卡：卡头是任务名 + 状态 + 控制（说明在下一行）；卡身左边游戏实时画面，右边阶段条、现在、几个数、结果、过程。
// 没任务时：画面是 game screen 截的现在的画面，右边一张「上一个任务」小结卡（不列最近任务，11-29 用户定）。

import (
	"context"
	"fmt"
	"regexp"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/labels"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

const (
	// PageFrameWidth 是页面上实时画面的宽（9:16，高 533：1280×800 窗口里不用滚就看全）。
	PageFrameWidth float32 = 300
	// PanelFrameWidth 是右侧面板里实时画面的宽（面板缺省 340 宽，去掉边距 308）。
	PanelFrameWidth float32 = 260
	// PageStreamSteps 是页面上「每一步」最多列几条（完整的在复盘里）。
	PageStreamSteps = 12
	// LogRows 是扫描、日常这类任务的「进度记录」列几条。
	LogRows = 8
	// FreshFrame 内的画面算「实时」，再旧写「N 秒没更新」。
	FreshFrame = 8 * time.Second
	// ShotEvery 是没任务时多久重截一次游戏画面（页面开着时）。
	ShotEvery = 30 * time.Second
)

var (
	frameDark = ui.Hex("#1E1510") // 横屏画面上下留的边
	white     = ui.Hex("#FFFFFF")
)

// ---- 入口 ----

func (s *state) panel(c *ui.Context, h plugin.Host, route string) {
	if strings.HasPrefix(route, "review:") {
		s.reviewPanel(c, h, strings.TrimPrefix(route, "review:"))
		return
	}
	if id := routeJob(h, route); id != "" {
		s.jobNarrow(c, h, id)
		return
	}
	s.idleNarrow(c, h)
}

func (s *state) page(c *ui.Context, h plugin.Host, route string) {
	if strings.HasPrefix(route, "review:") {
		s.reviewPanel(c, h, strings.TrimPrefix(route, "review:"))
		return
	}
	if id := routeJob(h, route); id != "" {
		s.jobWide(c, h, id)
		return
	}
	s.idleWide(c, h)
}

// routeJob 是这一页看哪个任务：点进来的那个（结束了也能看结果和复盘），没指定就是现在在跑的。
func routeJob(h plugin.Host, route string) string {
	if strings.HasPrefix(route, "job:") {
		return strings.TrimPrefix(route, "job:")
	}
	return h.LiveJob()
}

// ---- 有任务：宽版 / 窄版 ----

func bigCard(c *ui.Context) ui.Element {
	return ui.Column(c).Radius(kit.R16).Background(kit.CardBg).Border(kit.Hair, kit.Line).
		Shadow(0, 6, 24, 0, ui.RGBA(120, 60, 10, 0.06)).Clip()
}

func (s *state) jobWide(c *ui.Context, h plugin.Host, id string) {
	v := h.Job(id)
	if v == nil { // 宿主还没开始盯这个任务（CodeRabbit #221）：先占个位，下一轮轮询就有了
		kit.Note(c, "正在读取任务…")
		return
	}
	bigCard(c).Children(func() {
		ui.Row(c).Gap(16).AlignItems(ui.Center).Padding(16, 20).BorderColor(kit.Line).BorderWidth(0, 0, kit.Hair, 0).Children(func() {
			titleBlock(c, v, id, 18)
			s.controls(c, h, v, id, false)
		})
		ui.Row(c).Gap(28).AlignItems(ui.Start).Padding(20).Children(func() {
			ui.Column(c).Width(PageFrameWidth).Shrink(0).Children(func() { jobFrame(c, h, v, PageFrameWidth) })
			ui.Column(c).Grow(1).Shrink(1).Basis(0).Gap(18).Children(func() { s.details(c, h, v, id, true) })
		})
	})
}

func (s *state) jobNarrow(c *ui.Context, h plugin.Host, id string) {
	v := h.Job(id)
	if v == nil { // 宿主还没开始盯这个任务（CodeRabbit #221）：先占个位，下一轮轮询就有了
		kit.Note(c, "正在读取任务…")
		return
	}
	ui.Column(c).Gap(14).Children(func() {
		titleBlock(c, v, id, 15)
		ui.Column(c).AlignItems(ui.Center).Children(func() { jobFrame(c, h, v, PanelFrameWidth) })
		s.controls(c, h, v, id, false)
		s.details(c, h, v, id, false)
	})
}

// titleBlock 是任务名 + 状态，说明（摘要冒号后面那段，有阶段条时只剩括号里的说明）在下一行。
func titleBlock(c *ui.Context, v *plugin.JobView, id string, size float32) {
	name, detail := splitTitle(title(v, id))
	if st, note := stagePlan(detail); st != nil {
		detail = note
	}
	ui.Column(c).Gap(4).Grow(1).Shrink(1).Children(func() {
		ui.Row(c).Gap(10).AlignItems(ui.Center).Children(func() {
			ui.Text(c, name).FontSize(size).FontWeight(700).TextColor(kit.Ink).Shrink(1).MaxLines(2).Ellipsis("…")
			kit.StatePillOf(c, kindOf(v), stateOf(v))
		})
		if detail != "" {
			ui.Text(c, detail).FontSize(12.5).TextColor(kit.Ink3).MaxLines(2).Ellipsis("…")
		}
	})
}

func stateOf(v *plugin.JobView) string {
	if v == nil {
		return ""
	}
	return v.State
}

// details 是画面右边（窄版在画面下面）那一列：阶段条、现在 / 结果、几个数、成绩、过程。
func (s *state) details(c *ui.Context, h plugin.Host, v *plugin.JobView, id string, wide bool) {
	if v == nil {
		return
	}
	_, detail := splitTitle(title(v, id))
	if st, _ := stagePlan(detail); st != nil {
		stageBar(c, v, st, wide)
	}
	if v.Live() {
		nowBlock(c, v, wide)
	} else {
		resultBlock(c, v)
	}
	cols := 4
	if !wide {
		cols = 2
	}
	tiles(c, jobTiles(h, v), cols)
	if v.State == "takeover" {
		kit.Note(c, "已暂停自动操作。在游戏内处理完成后点击「继续」恢复运行。")
	}
	if exams := v.Report(); len(exams) > 0 {
		block(c, "成绩", func() {
			scoreStrip(c, exams)
			s.reviewButton(c, h, id)
		})
	}
	switch {
	case plays(v) && wide:
		if len(pageRows(v, v.Live())) > 0 {
			block(c, "步骤记录", func() {
				ui.Column(c).Margin(0, -6).Children(func() { s.streamBefore(c, id, v, PageStreamSteps, v.Live()) })
			})
		}
	case plays(v):
		kit.Note(c, "详细步骤与决策理由见左侧对局卡。")
	default:
		n := LogRows
		if !wide {
			n = 4
		}
		rows := logRows(v, n+1)
		if v.Live() && len(rows) > 0 {
			rows = rows[:len(rows)-1] // 最新那条就是上面的「现在」
		}
		if len(rows) > n {
			rows = rows[len(rows)-n:]
		}
		if len(rows) > 0 {
			block(c, "进度记录", func() { logList(c, rows) })
		}
	}
}

// block 是右栏的一节：小标题 + 内容。
func block(c *ui.Context, label string, body func()) {
	ui.Column(c).Gap(8).Children(func() {
		ui.Text(c, label).FontSize(11.5).FontWeight(600).TextColor(kit.Ink3)
		body()
	})
}

// ---- 实时画面 ----

// latestFrame 是最新一张还在磁盘上的画面和它的时间（实时画面轮换着删旧图，最新那张刚被删时往前找）。
func latestFrame(v *plugin.JobView) (string, float64) {
	if v == nil {
		return "", 0
	}
	tried := 0
	for i := len(v.Events) - 1; i >= 0 && tried < 12; i-- {
		e := v.Events[i]
		if e.Frame == "" {
			continue
		}
		tried++
		if kit.Bitmap(e.Frame) != nil {
			return e.Frame, e.T
		}
	}
	return "", 0
}

func jobFrame(c *ui.Context, h plugin.Host, v *plugin.JobView, w float32) {
	path, t := latestFrame(v)
	badge, live := frameBadge(h, v, t)
	empty := "暂无画面"
	if v.Live() {
		empty = "等待游戏画面…"
	}
	ui.Column(c).Gap(8).Width(w).Shrink(0).Children(func() {
		frameBox(c, path, w, empty, false)
		if badge != "" {
			ui.Row(c).Gap(6).AlignItems(ui.Center).Children(func() { frameCaption(c, badge, live) })
		}
	})
}

// frameCaption 是画面下面那行小字：实时（橙点）/ 多久没更新 / 最后一帧的时间。放在画面外面，不压游戏界面。
func frameCaption(c *ui.Context, text string, live bool) {
	if live {
		ui.Box(c).Size(7, 7).Radius(4).Background(kit.Brand).Shrink(0)
	}
	col := kit.Ink3
	if live {
		col = kit.WarnInk
	}
	ui.Text(c, text).FontSize(11.5).FontWeight(600).TextColor(col).SingleLine().Shrink(1)
}

// frameBadge 是画面左上角的小标签：实时 / 多久没更新 / 最后一帧的时间。
func frameBadge(h plugin.Host, v *plugin.JobView, t float64) (string, bool) {
	if t == 0 {
		return "", false
	}
	at := time.Unix(int64(t), int64((t-float64(int64(t)))*1e9))
	age := h.Now().Sub(at)
	switch {
	case v.State == "paused" || v.State == "takeover":
		return "暂停中 · 画面停在 " + labels.Clock(t), false
	case v.Live() && age < FreshFrame:
		return "实时画面 · " + ago(age) + "前", true
	case v.Live():
		return "画面 " + ago(age) + "没更新", false
	}
	return "最后一帧 · " + labels.Clock(t), false
}

func ago(d time.Duration) string {
	switch {
	case d < time.Minute:
		return fmt.Sprintf("%d 秒", int(d.Seconds()))
	case d < time.Hour:
		return fmt.Sprintf("%d 分钟", int(d.Minutes()))
	}
	return fmt.Sprintf("%d 小时", int(d.Hours()))
}

// frameBox 画 9:16 的画面框：有图画图（横屏 LIVE 整张放下、上下留深色边），没图写一句为什么。
func frameBox(c *ui.Context, path string, w float32, empty string, emptyBad bool) {
	hgt := w * 16 / 9
	b := kit.Bitmap(path)
	box := ui.Box(c).Size(w, hgt).Radius(kit.R12).Clip().Shrink(0)
	if b == nil {
		box = box.Background(kit.Surface2).Border(kit.Hair, kit.Line)
	} else {
		box = box.Background(frameDark)
	}
	box.Children(func() {
		if b != nil {
			fit := ui.Cover
			if bw, bh := b.Size(); bw > bh {
				fit = ui.Contain
			}
			ui.Image(c, b).Size(w, hgt).Fit(fit)
		} else {
			col := kit.Ink3
			if emptyBad {
				col = kit.Bad
			}
			ui.Column(c).Size(w, hgt).Center().Gap(10).Padding(0, 24).Children(func() {
				ui.Icon(c, kit.IcGauge).FontSize(24).TextColor(kit.LineStr)
				ui.Text(c, empty).FontSize(kit.FNote).TextColor(col).TextAlign(ui.Center).Wrap()
			})
		}
	})
}

// ---- 阶段条 ----

type stage struct{ label, note string }

var (
	parenGroup = regexp.MustCompile(`[（(]([^（）()]*)[）)]`)
	stageMark  = regexp.MustCompile(`第\s*(\d+)\s*/\s*(\d+)\s*步\s*([^\s（(，,；;]*)`)
)

// splitTitle 把摘要分成任务名和说明：「一键全收集：首页数值 → …」→「一键全收集」「首页数值 → …」。
func splitTitle(t string) (string, string) {
	if i := strings.Index(t, "："); i > 0 {
		return strings.TrimSpace(t[:i]), strings.TrimSpace(t[i+len("："):])
	}
	return t, ""
}

// stagePlan 从说明里认出多步任务的各步（至少 3 步、用 → 连着）。最后一步后面的最后一个括号是整件事的说明
// （「回忆（12 片全读）（只读，不改编成）」「支援卡（只读，不改编成）」），作为第二个返回值；不是多步任务时原样返回说明。
func stagePlan(detail string) ([]stage, string) {
	parts := strings.Split(detail, "→")
	if len(parts) < 3 {
		return nil, detail
	}
	var out []stage
	note := ""
	for i, p := range parts {
		var notes []string
		for _, g := range parenGroup.FindAllStringSubmatch(p, -1) {
			notes = append(notes, strings.TrimSpace(g[1]))
		}
		label := strings.TrimSpace(parenGroup.ReplaceAllString(p, ""))
		if label == "" || utf8.RuneCountInString(label) > 12 {
			return nil, detail // 不像一步的名字：不当阶段条
		}
		if i == len(parts)-1 && len(notes) >= 1 {
			note, notes = notes[len(notes)-1], notes[:len(notes)-1]
		}
		out = append(out, stage{label, strings.Join(notes, "，")})
	}
	return out, note
}

// stageAt 是现在做到第几步（0 起）：日志里最近一条「第 i/N 步 名字」，按名字对上阶段条里的那一步
// （一键全收集 --only 只做几步时，编号还是按完整 5 步打的，11-29 复审）；名字对不上、N 又等于步数时用编号。
// 做完了是 len(st)；还没看到是 -1。
func stageAt(v *plugin.JobView, st []stage) int {
	if v == nil {
		return -1
	}
	n := len(st)
	if v.State == "done" {
		return n
	}
	for i := len(v.Events) - 1; i >= 0; i-- {
		e := v.Events[i]
		if e.Type != "log" {
			continue
		}
		m := stageMark.FindStringSubmatch(e.Text)
		if m == nil {
			continue
		}
		if name := strings.TrimSpace(m[3]); name != "" {
			for j, x := range st {
				if x.label == name {
					return j
				}
			}
		}
		k, _ := strconv.Atoi(m[1])
		total, _ := strconv.Atoi(m[2])
		if total == n && k >= 1 && k <= n {
			return k - 1
		}
	}
	return -1
}

func stageBar(c *ui.Context, v *plugin.JobView, st []stage, wide bool) {
	cur := stageAt(v, st)
	if cur < 0 && v.Live() {
		cur = 0 // 还没打出「第 1/N 步」：就在第一步
	}
	ui.Row(c).Wrap().Gap(6).AlignItems(ui.Center).Children(func() {
		for i, x := range st {
			if i > 0 && wide {
				ui.Box(c).Width(14).Height(1).Background(kit.LineStr).Shrink(0)
			}
			stageChip(c, i, x, cur, v.State)
		}
	})
}

func stageChip(c *ui.Context, i int, x stage, cur int, state string) {
	done, now := i < cur, i == cur && state != "done"
	bad := now && state == "failed"
	dot, mark, chip, ink, weight := ui.Color(kit.CardBg), fmt.Sprint(i+1), ui.Color(kit.CardBg), kit.Ink3, 500
	switch {
	case bad:
		dot, mark, chip, ink, weight = kit.Bad, "!", kit.BadT, kit.Bad, 650
	case now && plugin.LiveStates[state]:
		dot, chip, ink, weight = kit.Brand, kit.BrandT, kit.WarnInk, 650
	case done:
		dot, mark, ink = kit.Good, "", kit.Ink2
	}
	r := ui.Row(c).Gap(6).AlignItems(ui.Center).Padding(4, 10, 4, 5).Radius(99).Background(chip).Shrink(0)
	if x.note != "" {
		r = r.Tooltip(x.label + "（" + x.note + "）")
	}
	r.Children(func() {
		d := ui.Row(c).Size(18, 18).Radius(9).Center().Background(dot).Shrink(0)
		if dot == ui.Color(kit.CardBg) {
			d = d.Border(1, kit.LineStr)
		}
		d.Children(func() {
			if done {
				ui.Icon(c, kit.IcCheck).FontSize(11).TextColor(white)
				return
			}
			col := white
			if dot == ui.Color(kit.CardBg) {
				col = kit.Ink3
			}
			ui.Text(c, mark).FontSize(10.5).FontWeight(700).TextColor(col)
		})
		ui.Text(c, x.label).FontSize(12.5).FontWeight(weight).TextColor(ink).SingleLine()
	})
}

// ---- 现在 / 结果 ----

// progressParts 把进度那句话拆成正文和括号里的长说明（「回忆扫描：第 5 页，已读 33 格（第一次要把回忆全读一遍…）」）。
func progressParts(t string) (string, string) {
	loc := parenGroup.FindAllStringSubmatchIndex(t, -1)
	if len(loc) == 0 {
		return t, ""
	}
	last := loc[len(loc)-1]
	if last[1] != len(t) {
		return t, ""
	}
	inner := t[last[2]:last[3]]
	if utf8.RuneCountInString(inner) < 10 {
		return t, ""
	}
	return strings.TrimSpace(t[:last[0]]), inner
}

func nowBlock(c *ui.Context, v *plugin.JobView, wide bool) {
	block(c, "当前进度", func() {
		if !plays(v) {
			main, note := progressParts(progress(v))
			ui.Text(c, main).FontSize(15).FontWeight(600).TextColor(kit.Ink).Wrap()
			if note != "" {
				ui.Text(c, note).FontSize(kit.FNote).TextColor(kit.Ink3).Wrap()
			}
			return
		}
		steps := v.Steps()
		if len(steps) == 0 { // 开局前准备（读编成位、写编成）：写最近一条进度，没有日志时才是「正在连接游戏…」（N78）
			main, note := progressParts(progress(v))
			ui.Text(c, main).FontSize(15).FontWeight(600).TextColor(kit.Ink).Wrap()
			if note != "" {
				ui.Text(c, note).FontSize(kit.FNote).TextColor(kit.Ink3).Wrap()
			}
			return
		}
		e := steps[len(steps)-1]
		ui.Row(c).Gap(8).AlignItems(ui.Center).Wrap().Children(func() {
			ui.Text(c, labels.Page(e.Page)).FontSize(15).FontWeight(650).TextColor(kit.Ink)
			if a := labels.Action(e.Action); a != "" && a != labels.Page(e.Page) {
				ui.Text(c, a).FontSize(kit.FSmall).TextColor(kit.Ink2)
			}
			kit.SourceTag(c, e.Source)
		})
		// 窄版（对话右侧面板）不写理由：每一步的理由流进左边对话（DESIGN.md「右侧不放步骤」）
		if text := labels.Reason(e.Text); wide && text != "" {
			ui.Text(c, text).FontSize(kit.FSmall).TextColor(kit.Ink2).Wrap()
		}
	})
}

// resultBlock 是结束后的结果：做完的每项一行、出错的红底原因、停下的一句话。
func resultBlock(c *ui.Context, v *plugin.JobView) {
	switch {
	case v == nil:
	case v.State == "failed":
		why := v.FailReason()
		if why == "" {
			why = "没留下原因，看复盘或日志"
		}
		ui.Row(c).Gap(10).Padding(12, 14).Radius(kit.R12).Background(kit.BadT).AlignItems(ui.Start).Children(func() {
			ui.Icon(c, kit.IcAlert).FontSize(16).TextColor(kit.Bad).Shrink(0)
			ui.Column(c).Gap(4).Shrink(1).Children(func() {
				ui.Text(c, "出错原因").FontSize(kit.FSmall).FontWeight(650).TextColor(kit.Bad)
				ui.Text(c, why).FontSize(kit.FSmall).TextColor(kit.Ink).Wrap().Selectable()
			})
		})
	case v.State == "done":
		block(c, "结果", func() {
			done := v.DoneText()
			if done == "" {
				done = "做完了"
			}
			for _, part := range strings.Split(done, "；") {
				ui.Row(c).Gap(8).AlignItems(ui.Start).Children(func() {
					ui.Icon(c, kit.IcCheck).FontSize(13).TextColor(kit.Good).Shrink(0).Margin(2, 0, 0, 0)
					ui.Text(c, part).FontSize(kit.FSmall).TextColor(kit.Ink).Wrap().Shrink(1)
				})
			}
		})
	case v.State == "stopped":
		block(c, "结果", func() {
			ui.Text(c, "已手动停止。").FontSize(kit.FSmall).TextColor(kit.Ink2)
		})
	}
}

// ---- 几个数 ----

func jobTiles(h plugin.Host, v *plugin.JobView) [][2]string {
	var out [][2]string
	if e := elapsed(h, v); e != "" {
		k := "已用时"
		if !v.Live() {
			k = "用时"
		}
		out = append(out, [2]string{k, e})
	}
	if v != nil && v.Job != nil && v.Job.StartedAt > 0 {
		out = append(out, [2]string{"开始", labels.Clock(v.Job.StartedAt)})
	}
	if plays(v) {
		out = append(out, [2]string{"步数", fmt.Sprint(len(v.Steps()))})
	}
	if v != nil && v.Job != nil && v.Job.EndedAt != nil && !v.Live() {
		out = append(out, [2]string{"结束", labels.Clock(*v.Job.EndedAt)})
	}
	return out
}

func tiles(c *ui.Context, items [][2]string, cols int) {
	if len(items) == 0 {
		return
	}
	ui.Grid(c).Columns(cols).Gap(8).Children(func() {
		for _, it := range items {
			ui.Column(c).Gap(3).Padding(10, 12).Radius(10).Background(kit.Surface2).Children(func() {
				ui.Text(c, it[0]).FontSize(11).TextColor(kit.Ink3).SingleLine()
				ui.Text(c, it[1]).FontSize(15).FontWeight(650).TextColor(kit.Ink).SingleLine()
			})
		}
	})
}

// ---- 进度记录（扫描、日常这类任务） ----

// logRows 是最近 n 条进度日志（去掉前缀、路径，连着重复的只留一条），最新在下。
func logRows(v *plugin.JobView, n int) []plugin.JobEvent {
	if v == nil {
		return nil
	}
	var out []plugin.JobEvent
	last := ""
	for i := len(v.Events) - 1; i >= 0 && len(out) < n; i-- {
		e := v.Events[i]
		if e.Type != "log" {
			continue
		}
		t := tidyProgress(e.Text)
		if t == "" || t == last {
			continue
		}
		last = t
		e.Text = t
		out = append(out, e)
	}
	for i, j := 0, len(out)-1; i < j; i, j = i+1, j-1 {
		out[i], out[j] = out[j], out[i]
	}
	return out
}

func logList(c *ui.Context, rows []plugin.JobEvent) {
	ui.Column(c).Gap(2).Margin(0, -6).Children(func() {
		for _, e := range rows {
			ui.Row(c).Gap(10).Padding(6, 6).Radius(kit.R8).AlignItems(ui.Start).Children(func() {
				ui.Text(c, labels.Clock(e.T)).FontSize(11.5).TextColor(kit.Ink3).Width(36).Shrink(0)
				ui.Text(c, e.Text).FontSize(12.5).TextColor(kit.Ink2).Wrap().Shrink(1)
			})
		}
	})
}

// ---- 没任务 ----

// refreshShot 没任务时隔 ShotEvery 截一次游戏画面（game screen，只读）；有任务、有确认卡在等时不截（设备要给任务用）。
func (s *state) refreshShot(h plugin.Host) {
	s.refreshShotNow(h, false)
}

// shotBlocked 是现在不能截：有任务（设备归任务）或有确认卡在等 / 刚点了开始。
func shotBlocked(h plugin.Host) bool { return h.LiveJob() != "" || h.Pending() }

// refreshShotNow 同 refreshShot；force 时不管 ShotEvery（「刷新画面」按钮）。
func (s *state) refreshShotNow(h plugin.Host, force bool) {
	if s.shotGet || shotBlocked(h) {
		return
	}
	if !force && !s.shotAt.IsZero() && h.Now().Sub(s.shotAt) < ShotEvery {
		return
	}
	s.shotGet, s.shotAt = true, h.Now()
	h.Go(func() func() {
		var d struct {
			Path   string `json:"path"`
			Width  int    `json:"width"`
			Height int    `json:"height"`
		}
		err := h.Call(context.Background(), []string{"game", "screen"}).Decode(&d)
		return func() {
			s.shotGet = false
			switch {
			case err != nil:
				s.shotErr = err.Error()
			case d.Path == "":
				s.shotErr = "没截到画面"
			default:
				s.shot, s.shotW, s.shotH, s.shotErr, s.shotOK = d.Path, d.Width, d.Height, "", h.Now()
			}
		}
	})
}

// lastJob 是最近结束的那个任务（没有为 nil）。
func (s *state) lastJob() *plugin.Job {
	for i := range s.recent {
		if !plugin.LiveStates[s.recent[i].State] {
			return &s.recent[i]
		}
	}
	return nil
}

// idleFrame 是没任务时的画面：现在截的那张；截不到时用上一个任务的最后一帧，画面下面写为什么。
func (s *state) idleFrame(c *ui.Context, h plugin.Host, w float32) {
	last := s.lastJob()
	path, badge, empty, bad := s.shot, "", "", false
	if path != "" && kit.Bitmap(path) != nil {
		badge = labels.Clock(float64(s.shotOK.Unix())) + " 截的游戏画面"
		if s.shotErr == "" && h.Now().Sub(s.shotOK) < time.Minute {
			badge = "刚截的游戏画面"
		}
	} else {
		path = ""
		if last != nil {
			if p, t := latestFrame(h.Job(last.ID)); p != "" {
				path, badge = p, "上一个任务的最后一帧 · "+labels.Clock(t)
			}
		}
		switch {
		case s.shotGet:
			empty = "正在截游戏画面…"
		case s.shotErr != "":
			empty, bad = s.shotErr, true
		default:
			empty = "暂无画面"
		}
	}
	ui.Column(c).Gap(8).Width(w).Shrink(0).Children(func() {
		frameBox(c, path, w, empty, bad)
		ui.Row(c).Gap(6).AlignItems(ui.Center).Children(func() {
			if badge != "" {
				frameCaption(c, badge, false)
			}
			ui.Spacer(c)
			label := "刷新画面"
			if s.shotGet {
				label = "正在截…"
			}
			b := ui.ButtonBase(c).Key("shot-refresh").Label(label).Disabled(s.shotGet || shotBlocked(h)).Gap(5).AlignItems(ui.Center).Padding(4, 8).Radius(kit.R8).Shrink(0)
			if b.Hovered() {
				b = b.Background(kit.Surface2)
			}
			if b.Children(func() {
				ui.Icon(c, kit.IcRefresh).FontSize(12).TextColor(kit.WarnInk)
				ui.Text(c, label).FontSize(kit.FNote).FontWeight(600).TextColor(kit.WarnInk).SingleLine()
			}).Clicked() {
				s.refreshShotNow(h, true)
			}
		})
		switch {
		case s.shotErr != "" && path != "":
			ui.Text(c, s.shotErr).FontSize(11.5).TextColor(kit.Bad).Wrap()
		case s.shot != "" && s.shotW > 0 && path == s.shot:
			ui.Text(c, fmt.Sprintf("已连上游戏 · 画面 %d×%d", s.shotW, s.shotH)).FontSize(11.5).TextColor(kit.Ink3)
		}
	})
}

func idleTitle(c *ui.Context, size float32) {
	ui.Column(c).Gap(4).Grow(1).Shrink(1).Children(func() {
		ui.Row(c).Gap(10).AlignItems(ui.Center).Children(func() {
			ui.Text(c, "当前无运行中的任务").FontSize(size).FontWeight(700).TextColor(kit.Ink)
			kit.Tag(c, "空闲", kit.Ink3, kit.Surface2).Shrink(0)
		})
		ui.Text(c, "可在「开局」或「日常」发起，这里会显示游戏实时画面和进度。").FontSize(12.5).TextColor(kit.Ink3).Wrap()
	})
}

func (s *state) idleWide(c *ui.Context, h plugin.Host) {
	s.refreshRecent(h)
	s.refreshShot(h)
	bigCard(c).Children(func() {
		ui.Row(c).Gap(16).AlignItems(ui.Center).Padding(16, 20).BorderColor(kit.Line).BorderWidth(0, 0, kit.Hair, 0).Children(func() {
			idleTitle(c, 18)
		})
		ui.Row(c).Gap(28).AlignItems(ui.Start).Padding(20).Children(func() {
			s.idleFrame(c, h, PageFrameWidth)
			ui.Column(c).Grow(1).Shrink(1).Basis(0).Gap(18).Children(func() { s.lastCard(c, h, true) })
		})
	})
}

func (s *state) idleNarrow(c *ui.Context, h plugin.Host) {
	s.refreshRecent(h)
	s.refreshShot(h)
	ui.Column(c).Gap(14).Children(func() {
		idleTitle(c, 15)
		ui.Column(c).AlignItems(ui.Center).Children(func() { s.idleFrame(c, h, PanelFrameWidth) })
		s.lastCard(c, h, false)
	})
}

// lastCard 是「上一个任务」：名字、状态、什么时候、结果或出错原因、看详情 / 复盘。只一个，不是列表。
func (s *state) lastCard(c *ui.Context, h plugin.Host, wide bool) {
	j := s.lastJob()
	if j == nil {
		if s.recentErr != "" {
			ui.Text(c, "读不到最近的任务："+s.recentErr).FontSize(kit.FNote).TextColor(kit.Bad).Wrap()
		}
		return
	}
	v := h.Job(j.ID)
	if v == nil || v.Job == nil { // 宿主还没读到这一个：先用 run status 里的
		v = &plugin.JobView{Job: j, State: j.State}
	}
	block(c, "最近一次任务", func() {
		if s.recentErr != "" {
			ui.Text(c, "刷新失败："+s.recentErr+"（显示缓存记录，稍后自动重试）").FontSize(kit.FNote).TextColor(kit.Bad).Wrap()
		}
		ui.Column(c).Gap(12).Padding(14, 16).Radius(kit.R12).Border(kit.Hair, kit.Line).Children(func() {
			name, _ := splitTitle(title(v, j.ID))
			ui.Row(c).Gap(10).AlignItems(ui.Center).Children(func() {
				ui.Text(c, name).FontSize(14).FontWeight(650).TextColor(kit.Ink).Shrink(1).MaxLines(1).Ellipsis("…")
				kit.StatePillOf(c, j.Kind, v.State)
			})
			resultBlock(c, v)
			cols := 3
			if !wide {
				cols = 2
			}
			tiles(c, jobTiles(h, v), cols)
			ui.Row(c).Gap(8).Wrap().Children(func() {
				if kit.Secondary(c, "查看详情").Key("last-" + j.ID).Clicked() {
					h.OpenPanel("cockpit", "job:"+j.ID)
				}
				if len(v.Report()) > 0 {
					s.reviewButton(c, h, j.ID)
				}
			})
		})
	})
}

// refreshRecent 每 10 秒在后台刷一次最近的任务（run status）；刷新失败保留旧的、记下原因（CodeRabbit #79）。
func (s *state) refreshRecent(h plugin.Host) {
	if s.recentGet || (!s.recentAt.IsZero() && h.Now().Sub(s.recentAt) <= 10*time.Second) {
		return
	}
	s.recentGet, s.recentAt = true, h.Now()
	h.Go(func() func() {
		var st struct {
			Current *plugin.Job  `json:"current"`
			Recent  []plugin.Job `json:"recent"`
		}
		err := h.Call(context.Background(), []string{"run", "status"}).Decode(&st)
		return func() {
			s.recentGet = false
			if err != nil {
				s.recentErr = err.Error()
				return
			}
			s.recentErr = ""
			s.recent = st.Recent
			if st.Current != nil {
				s.recent = append([]plugin.Job{*st.Current}, st.Recent...)
			}
		}
	})
}
