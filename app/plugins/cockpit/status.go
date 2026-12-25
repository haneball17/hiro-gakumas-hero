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
	"github.com/matto49/hiro-gakumas-hero/app/plugins/common"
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
	frameDark = kit.FrameBg // 横屏画面上下留的边
	white     = kit.OnPrim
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
		Shadow(0, 6, 24, 0, kit.ShadowWarm).Clip()
}

func (s *state) jobWide(c *ui.Context, h plugin.Host, id string) {
	v := h.Job(id)
	if v == nil { // 宿主还没开始盯这个任务（CodeRabbit #221）：先占个位，下一轮轮询就有了
		kit.Note(c, "正在读取任务…")
		return
	}
	bigCard(c).Children(func() {
		ui.Row(c).Gap(kit.S5).AlignItems(ui.Center).Padding(kit.S5, kit.S6).BorderColor(kit.Line).BorderWidth(0, 0, kit.Hair, 0).Children(func() {
			titleBlock(c, v, id, 18)
			s.controls(c, h, v, id, false)
		})
		ui.Row(c).Gap(kit.S7).AlignItems(ui.Start).Padding(kit.S6).Children(func() {
			ui.Column(c).Width(PageFrameWidth).Shrink(0).Children(func() { s.jobFrame(c, h, v, PageFrameWidth) })
			ui.Column(c).Grow(1).Shrink(1).Basis(0).Gap(kit.S5).Children(func() { s.details(c, h, v, id, true) })
		})
	})
}

func (s *state) jobNarrow(c *ui.Context, h plugin.Host, id string) {
	v := h.Job(id)
	if v == nil { // 宿主还没开始盯这个任务（CodeRabbit #221）：先占个位，下一轮轮询就有了
		kit.Note(c, "正在读取任务…")
		return
	}
	ui.Column(c).Gap(kit.S4).Children(func() {
		titleBlock(c, v, id, 15)
		ui.Column(c).AlignItems(ui.Center).Children(func() { s.jobFrame(c, h, v, PanelFrameWidth) })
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
	ui.Column(c).Gap(kit.S1).Grow(1).Shrink(1).Children(func() {
		ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Children(func() {
			ui.Text(c, name).FontSize(size).FontWeight(700).TextColor(kit.Ink).Shrink(1).MaxLines(2).Ellipsis("…")
			kit.StatePillOf(c, kindOf(v), stateOf(v))
		})
		if detail != "" {
			ui.Text(c, detail).FontSize(kit.FNote).TextColor(kit.Ink3).MaxLines(2).Ellipsis("…")
		}
	})
}

func stateOf(v *plugin.JobView) string {
	if v == nil {
		return ""
	}
	return v.DisplayState()
}

// details 是画面右边（窄版在画面下面）那一列：阶段条、现在 / 结果、几个数、成绩、过程。
func (s *state) details(c *ui.Context, h plugin.Host, v *plugin.JobView, id string, wide bool) {
	if v == nil {
		return
	}
	segs := gameSegments(v)
	if segs != nil { // N126：一局分了几段：整局成绩、复盘和每一段放最上面
		s.gameBlock(c, h, id, segs)
	}
	_, detail := splitTitle(title(v, id))
	if st, _ := stagePlan(detail); st != nil {
		stageBar(c, v, st, wide)
	}
	current := activeUpdate(v)
	if !v.Live() {
		resultBlock(c, h, v)
		current = v.LatestEvent(func(e plugin.JobEvent) bool { return e.Type == "step" })
	}
	if v.Live() || current.Type == "step" {
		nowBlock(c, v, current, wide)
	}
	tileLine(c, jobTiles(h, v))
	if v.DisplayState() == "pausing" {
		kit.Note(c, "正在完成当前操作，停稳后再操作游戏。")
	} else if v.State == "takeover" {
		hint := "已暂停自动操作。在游戏内处理完成后点击「继续」恢复运行。"
		if s.preview != nil && s.preview.interactive() {
			hint = "已暂停自动操作。可直接点击或拖动预览画面，处理完成后点击「继续」。"
		}
		kit.Note(c, hint)
	}
	if exams := v.Report(); len(exams) > 0 && segs == nil { // 分了段的局：成绩在上面按整局给
		block(c, "成绩", func() {
			scoreStrip(c, exams)
			if note := v.ReportHiddenNote(); note != "" { // 用了种子还原等隐藏信息：战绩单独统计，别和正常战绩混着看
				kit.Note(c, note)
			}
			s.reviewButton(c, h, id)
		})
	}
	switch {
	case plays(v) && wide:
		dropLast := current.Type == "step"
		if len(pageRows(v, dropLast)) > 0 {
			block(c, "步骤记录", func() {
				ui.Column(c).Margin(0, -kit.S2).Children(func() { s.streamBefore(c, id, v, PageStreamSteps, dropLast) })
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
		if v.Live() && len(rows) > 0 && rows[len(rows)-1].Seq == current.Seq {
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
	ui.Column(c).Gap(kit.S3).Children(func() {
		ui.Text(c, label).FontSize(kit.FLabel).FontWeight(600).TextColor(kit.Ink3)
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

func (s *state) jobFrame(c *ui.Context, h plugin.Host, v *plugin.JobView, w float32) {
	if s.scrcpyFrame(c, h, v, w) {
		return
	}
	path, t := latestFrame(v)
	badge, live := frameBadge(h, v, t)
	empty := "暂无画面"
	if v.Live() {
		empty = "等待游戏画面…"
	}
	ui.Column(c).Gap(kit.S3).Width(w).Shrink(0).Children(func() {
		// 新鲜度写在画面上面：画面高，窗口矮时写在下面会落到折线以下（11-30 critique）
		if badge != "" {
			ui.Row(c).Gap(kit.S2).AlignItems(ui.Center).Children(func() { frameCaption(c, badge, live) })
		}
		frameBox(c, path, w, empty, false)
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
	ui.Text(c, text).FontSize(kit.FLabel).FontWeight(600).TextColor(kit.InkOf(col)).SingleLine().Shrink(1)
}

// frameBadge 是画面左上角的小标签：实时 / 多久没更新 / 最后一帧的时间。
func frameBadge(h plugin.Host, v *plugin.JobView, t float64) (string, bool) {
	if t == 0 {
		return "", false
	}
	at := time.Unix(int64(t), int64((t-float64(int64(t)))*1e9))
	age := h.Now().Sub(at)
	switch {
	case v.DisplayState() == "paused" || v.DisplayState() == "takeover":
		return "已暂停 · 画面停在 " + labels.Clock(t), false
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

// blankFrameText 是截到黑屏时画面框里写的原因（游戏没连上 / 窗口被挡住 / 锁屏时截图是整张黑的）。
const blankFrameText = "截到的画面是黑的：游戏没连上，或窗口被挡住、屏幕锁着"

// frameBox 画 9:16 的画面框：有图画图（横屏 LIVE 整张放下、上下留深色边）；没图或截到黑屏画预设图（淡化的标志），
// 下面写一句为什么（12-03 用户：没连上时不要一大块黑）。
func frameBox(c *ui.Context, path string, w float32, empty string, emptyBad bool) {
	hgt := w * 16 / 9
	b, blank := kit.GameFrame(path)
	if blank {
		empty = blankFrameText
	}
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
			ui.Column(c).Size(w, hgt).Center().Gap(kit.S4).Padding(0, kit.S7).Children(func() {
				// 预设图：淡化的初星助手标志，不抢页面上唯一的橙色主按钮（DESIGN.md）
				kit.Logo(c, 56).Opacity(0.35)
				ui.Text(c, empty).FontSize(kit.FNote).TextColor(kit.InkOf(col)).TextAlign(ui.Center).Wrap()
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
	ui.Row(c).Wrap().Gap(kit.S2).AlignItems(ui.Center).Children(func() {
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
	r := ui.Row(c).Gap(kit.S2).AlignItems(ui.Center).Padding(kit.S1, kit.S3, kit.S1, kit.S1).Radius(99).Background(chip).Shrink(0)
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
				ui.Icon(c, kit.IcCheck).FontSize(kit.IconS).TextColor(white)
				return
			}
			col := white
			if dot == ui.Color(kit.CardBg) {
				col = kit.Ink3
			}
			ui.Text(c, mark).FontSize(kit.FMicro).FontWeight(700).TextColor(col)
		})
		ui.Text(c, x.label).FontSize(kit.FNote).FontWeight(weight).TextColor(kit.InkOf(ink)).SingleLine()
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

// sliceRe 是回忆按片扫描的进度行（hiro.memory_scan / memory_picker）：「回忆扫描 第 3 / 12 片（ロジック · 初）：第 5 页，这片已读 33 张」。
var sliceRe = regexp.MustCompile(`^回忆扫描 第 (\d+) / (\d+) 片（([^（）]+)）：(.*)$`)

// sliceLine 把按片扫描的进度行拆成「回忆扫描 · 片名」、第几片 / 共几片、这片读到哪（#454）；不是这种行或片数不对返回 ok=false。
func sliceLine(t string) (title string, n, m int, rest string, ok bool) {
	g := sliceRe.FindStringSubmatch(t)
	if g == nil {
		return "", 0, 0, "", false
	}
	n, _ = strconv.Atoi(g[1])
	m, _ = strconv.Atoi(g[2])
	if n < 1 || n > m {
		return "", 0, 0, "", false
	}
	return "回忆扫描 · " + g[3], n, m, g[4], true
}

func nowBlock(c *ui.Context, v *plugin.JobView, e plugin.JobEvent, wide bool) {
	heading := "当前进度"
	if e.Type == "step" {
		heading = "最近完成的步骤"
	}
	block(c, heading, func() {
		if e.Type != "step" {
			text := "正在连接游戏…"
			if e.Type != "" {
				text = activityText(e)
			} else if v.State != "running" {
				text = "尚无步骤记录"
			}
			main, note := progressParts(text)
			if title, n, m, rest, ok := sliceLine(main); ok {
				ui.Text(c, title).FontSize(kit.FLead).FontWeight(600).TextColor(kit.Ink).Wrap()
				ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Children(func() {
					ui.Text(c, fmt.Sprintf("第 %d / %d 片", n, m)).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink).Shrink(0)
					ui.Progress(c, float64(n)/float64(m)).Height(6).Grow(1)
				})
				ui.Text(c, rest).FontSize(kit.FSmall).TextColor(kit.Ink2).Wrap()
			} else {
				ui.Text(c, main).FontSize(kit.FLead).FontWeight(600).TextColor(kit.Ink).Wrap()
			}
			if note != "" {
				ui.Text(c, note).FontSize(kit.FNote).TextColor(kit.Ink3).Wrap()
			}
			if stamp := activityClock(e); stamp != "" {
				ui.Text(c, "更新于 "+stamp).FontSize(kit.FLabel).TextColor(kit.Ink3)
			}
			return
		}
		ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Wrap().Children(func() {
			ui.Text(c, labels.Page(e.Page)).FontSize(kit.FLead).FontWeight(650).TextColor(kit.Ink)
			if a := labels.Action(e.Action); a != "" && a != labels.Page(e.Page) {
				ui.Text(c, a).FontSize(kit.FSmall).TextColor(kit.Ink2)
			}
			kit.SourceTag(c, e.Source)
		})
		// 培育日程进度（CLI #263 的 turn / turns）：「第 9 / 13 步」+ 进度条，答「跑到哪了」（11-30 critique）
		// 1 ≤ turn ≤ turns 才写（和首页 stepPhase 同一条边界；旧 CLI 没有、总数未知、数不对都不写，页面名上面已经有了）
		if e.Turn != nil && e.Turns != nil && *e.Turn >= 1 && *e.Turn <= *e.Turns {
			ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Children(func() {
				ui.Text(c, fmt.Sprintf("第 %d / %d 步", *e.Turn, *e.Turns)).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink).Shrink(0)
				ui.Progress(c, float64(*e.Turn)/float64(*e.Turns)).Height(6).Grow(1)
			})
		}
		// 窄版（对话右侧面板）不写理由：每一步的理由流进左边对话（DESIGN.md「右侧不放步骤」）
		if text := labels.Reason(e.Text); wide && text != "" {
			ui.Text(c, text).FontSize(kit.FSmall).TextColor(kit.Ink2).Wrap()
		}
		if stamp := activityClock(e); stamp != "" {
			ui.Text(c, "完成于 "+stamp).FontSize(kit.FLabel).TextColor(kit.Ink3)
		}
	})
}

// resultParts 把完成结果按「；」拆成一项一行，括号（（）「」）里的「；」不拆（复审 2 #3：一键全收集
// 「跳过 2 项（H.I.F 编成：未解锁；回忆：未解锁）」原来从括号中间断开）。
func resultParts(done string) []string {
	var parts []string
	depth, start := 0, 0
	for i, r := range done {
		switch r {
		case '（', '「':
			depth++
		case '）', '」':
			depth = max(0, depth-1)
		case '；':
			if depth == 0 {
				parts = append(parts, done[start:i])
				start = i + len("；")
			}
		}
	}
	return append(parts, done[start:])
}

// resultBlock 是结束后的结果：做完的每项一行、出错的红底原因、停下的一句话。
func resultBlock(c *ui.Context, h plugin.Host, v *plugin.JobView) {
	switch {
	case v == nil:
	case v.State == "failed" || v.State == "lost":
		title, why := "出错原因", cleanReason(v.FailReason())
		if v.State == "lost" { // 初星助手重启时还在跑的任务（CLI 标成 lost）：同样红框写清楚，不让标签写出错、卡里空着（#266 审查）
			title = "中断原因"
			if why == "" {
				why = "初星助手关掉或重启时这个任务还在跑，没做完"
			}
		}
		if why == "" {
			why = "没留下原因，看复盘或日志"
		}
		var next []kit.Act
		if args := retryArgs(v); len(args) > 0 { // 12-07 用户：报错后要能直接人工重试，不靠后台分析的修复卡、也不用先去别的页
			next = append(next, kit.Act{Label: "重试", Do: func() {
				if h != nil {
					h.RunArgs("重试「"+labels.Kind(kindOf(v))+"」", args)
				}
			}})
		}
		if panel, route, label := againAt(kindOf(v)); label != "" { // 只切页，不直接发命令
			next = append(next, kit.Act{Label: label, Do: func() {
				if h != nil {
					h.OpenPanel(panel, route)
				}
			}})
		}
		kit.Callout(c, "job-failed", kit.CalloutBad, title, why, false, next...)
	case v.State == "done":
		block(c, "结果", func() {
			done := v.DoneText()
			if done == "" {
				done = "做完了"
			}
			for _, part := range resultParts(done) {
				ui.Row(c).Gap(kit.S3).AlignItems(ui.Start).Children(func() {
					ui.Icon(c, kit.IcCheck).FontSize(kit.IconS).TextColor(kit.GoodInk).Shrink(0).Margin(kit.S0, 0, 0, 0)
					ui.Text(c, part).FontSize(kit.FSmall).TextColor(kit.Ink).Wrap().Shrink(1)
				})
			}
		})
	case v.State == "stopped":
		block(c, "结果", func() {
			ui.Text(c, "已手动停止。").FontSize(kit.FSmall).TextColor(kit.Ink2)
		})
	}
	degradedBlock(c, v)
}

// degradedBlock 是这个任务里没用上、换了做法的功能（出牌搜索退回 uinet、LLM 兜底、Vision 改用 RapidOCR…），一项一行、黄色提示。
// 单独一块，不混进结果（结果每项打绿勾）和出错原因（12-09：偶像之路整场退回 uinet，任务结果里一个字都没有）。
func degradedBlock(c *ui.Context, v *plugin.JobView) {
	lines := v.DegradedLines()
	if len(lines) == 0 || plugin.LiveStates[v.State] { // 没有降级（含 v == nil）
		return
	}
	block(c, "没用上的功能", func() {
		for _, line := range lines {
			ui.Row(c).Gap(kit.S3).AlignItems(ui.Start).Children(func() {
				ui.Icon(c, kit.IcAlert).FontSize(kit.IconS).TextColor(kit.WarnInk).Shrink(0).Margin(kit.S0, 0, 0, 0)
				ui.Text(c, line).FontSize(kit.FSmall).TextColor(kit.Ink).Wrap().Shrink(1)
			})
		}
	})
}

// retryArgs 是出错卡上「重试」要发的命令（照样走确认 / 权限档）：只给出错（不是中断）、不是培育类的任务——
// 培育类重试可能多用一次培育，照旧去开局页（同对话里「重试」卡的规则）；一键全收集只重做失败的那几步。
func retryArgs(v *plugin.JobView) []string {
	if v == nil || v.Job == nil || v.State != "failed" {
		return nil
	}
	kind := kindOf(v)
	switch kind {
	case "", "hajime", "nia", "tower", "tops", "hif":
		return nil
	}
	params := v.Job.Params
	if kind == "collect-all" {
		if !v.Final {
			return nil // 事件还没读完：算不出失败的是哪几步，重试会把整个全收集重跑一遍（#424 CodeRabbit）；先只给切页
		}
		params = common.ResumeCollectAll(params, v.Events)
	}
	return common.StartArgv(kind, params)
}

// againAt 是出错后去哪重新做（#266 审查：原来除了日常都写「去开局页」，扫描、检查设置点过去做不了）：
// 日常 → 日常页；开局页有的四种模式 → 开局页；编成的读取 / 写入 → 编成方案页；资料库里发起的扫描 / 检查设置 / 一键全收集 → 资料库的扫描页；
// 别的（主线、剧情、自检…）不给按钮，下面「查看出错经过」照样有。
func againAt(kind string) (panel, route, label string) {
	switch kind {
	case "daily":
		return "start", "daily", "去日常页重新开始"
	case "hif", "hajime", "nia", "tower", "tops":
		return "start", "", "去开局页重新开始"
	case "scan-formations", "write-formation":
		return "plan", "", "去编成方案页重新做"
	case "check-settings", "collect-all":
		return "library", "scan", "去资料库重新扫描"
	}
	if strings.HasPrefix(kind, "scan-") {
		return "library", "scan", "去资料库重新扫描"
	}
	return "", "", ""
}

// cleanReason 去掉原因里夹着的程序原话（「礼物出错（ResumeBlocked: 回首页没完成）」→「礼物出错（回首页没完成）」）：
// 新 CLI 已经去掉了，老任务走 FailReason 的兜底还会带（#266 审查）。
func cleanReason(s string) string {
	return errKindIn.ReplaceAllString(s, "$1")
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
		out = append(out, [2]string{"决策", fmt.Sprintf("%d 次", len(v.Steps()))}) // 不叫「步数」：和上面「第 9 / 13 步」（培育日程）不是一个数（#266 审查）
	}
	if v != nil && v.Job != nil && v.Job.EndedAt != nil && !v.Live() {
		out = append(out, [2]string{"结束", labels.Clock(*v.Job.EndedAt)})
	}
	return out
}

// tileLine 把几个数写成一行（「已用时 12 分钟 · 开始 14:29 · 决策 5 次」）：原来四个格子在 960 宽下截成「12…」、
// 空闲时 3 列 4 格掉一格到第二行（11-30 critique）。窄了按项换行，一项的名字和值不拆开（#266 审查：「结束」和时间被拆到两行）。
func tileLine(c *ui.Context, items [][2]string) {
	if len(items) == 0 {
		return
	}
	ui.Row(c).Wrap().Gap(kit.S2).Children(func() {
		for i, it := range items {
			s := it[0] + " " + it[1]
			if i > 0 { // 「·」放在后一项前面：换行时留在新一行开头，不吊在行尾（#266 复审）
				s = "· " + s
			}
			ui.Text(c, s).FontSize(kit.FSmall).TextColor(kit.Ink2).SingleLine().Shrink(0)
		}
	})
}

// ---- 进度记录（扫描、日常这类任务） ----

// logRows 是最近 n 条进度日志（去掉前缀、路径，连着重复的只留一条），最新在下。
func logRows(v *plugin.JobView, n int) []plugin.JobEvent {
	if v == nil {
		return nil
	}
	hidden := tracebackLogs(v.Events)
	var out []plugin.JobEvent
	last := ""
	for i := len(v.Events) - 1; i >= 0 && len(out) < n; i-- {
		e := v.Events[i]
		if hidden[e.Seq] || e.Type != "log" && e.Type != "progress" {
			continue
		}
		t := activityText(e)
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
	ui.Column(c).Gap(kit.S0).Margin(0, -kit.S2).Children(func() { // 负边距抵掉行内 S2 内边距，字和标题对齐
		for _, e := range rows {
			ui.Row(c).Gap(kit.S3).Padding(kit.S2, kit.S2).Radius(kit.R8).AlignItems(ui.Start).Children(func() {
				ui.Text(c, activityClock(e)).FontSize(kit.FLabel).TextColor(kit.Ink3).Width(58).Shrink(0)
				ui.Text(c, e.Text).FontSize(kit.FNote).TextColor(kit.Ink2).Wrap().Shrink(1)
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
	if s.scrcpyFrame(c, h, nil, w) {
		return
	}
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
	ui.Column(c).Gap(kit.S3).Width(w).Shrink(0).Children(func() {
		frameBox(c, path, w, empty, bad)
		ui.Row(c).Gap(kit.S2).AlignItems(ui.Center).Children(func() {
			if badge != "" {
				frameCaption(c, badge, false)
			}
			ui.Spacer(c)
			label := "刷新画面"
			if s.shotGet {
				label = "正在截…"
			}
			b := ui.ButtonBase(c).Key("shot-refresh").Label(label).Disabled(s.shotGet || shotBlocked(h)).Gap(kit.S1).AlignItems(ui.Center).Padding(kit.S1, kit.S3).Radius(kit.R8).Shrink(0)
			if b.Hovered() {
				b = b.Background(kit.Surface2)
			}
			if b.Children(func() {
				ui.Icon(c, kit.IcRefresh).FontSize(kit.IconS).TextColor(kit.WarnInk)
				ui.Text(c, label).FontSize(kit.FNote).FontWeight(600).TextColor(kit.WarnInk).SingleLine()
			}).Clicked() {
				s.refreshShotNow(h, true)
			}
		})
		switch {
		case s.shotErr != "" && path != "":
			ui.Text(c, s.shotErr).FontSize(kit.FLabel).TextColor(kit.BadInk).Wrap()
		case s.shot != "" && s.shotW > 0 && path == s.shot:
			ui.Text(c, fmt.Sprintf("已连上游戏 · 画面 %d×%d", s.shotW, s.shotH)).FontSize(kit.FLabel).TextColor(kit.Ink3)
		}
	})
}

func idleTitle(c *ui.Context, size float32, last *plugin.Job) {
	ui.Column(c).Gap(kit.S1).Grow(1).Shrink(1).Children(func() {
		ui.Row(c).Gap(kit.S4).AlignItems(ui.Center).Children(func() {
			ui.Text(c, "当前无运行中的任务").FontSize(size).FontWeight(700).TextColor(kit.Ink)
			if last != nil && (last.State == "failed" || last.State == "lost") { // 上一个任务出错：不写「空闲」（11-30 critique）
				kit.Tag(c, "上一个任务出错停下了", kit.Bad, kit.BadT).Shrink(0)
			} else {
				kit.Tag(c, "空闲", kit.Ink3, kit.Surface2).Shrink(0)
			}
		})
		ui.Text(c, "可在「开局」或「日常」发起，这里会显示游戏实时画面和进度。").FontSize(kit.FNote).TextColor(kit.Ink3).Wrap()
	})
}

func (s *state) idleWide(c *ui.Context, h plugin.Host) {
	s.refreshRecent(h)
	s.refreshShot(h)
	bigCard(c).Children(func() {
		ui.Row(c).Gap(kit.S5).AlignItems(ui.Center).Padding(kit.S5, kit.S6).BorderColor(kit.Line).BorderWidth(0, 0, kit.Hair, 0).Children(func() {
			idleTitle(c, kit.FHead, s.lastJob())
		})
		ui.Row(c).Gap(kit.S7).AlignItems(ui.Start).Padding(kit.S6).Children(func() {
			s.idleFrame(c, h, PageFrameWidth)
			ui.Column(c).Grow(1).Shrink(1).Basis(0).Gap(kit.S5).Children(func() { s.lastCard(c, h, true) })
		})
	})
}

func (s *state) idleNarrow(c *ui.Context, h plugin.Host) {
	s.refreshRecent(h)
	s.refreshShot(h)
	ui.Column(c).Gap(kit.S4).Children(func() {
		idleTitle(c, kit.FLead, s.lastJob())
		ui.Column(c).AlignItems(ui.Center).Children(func() { s.idleFrame(c, h, PanelFrameWidth) })
		s.lastCard(c, h, false)
	})
}

// lastCard 是「上一个任务」：名字、状态、什么时候、结果或出错原因、看详情 / 复盘。只一个，不是列表。
func (s *state) lastCard(c *ui.Context, h plugin.Host, wide bool) {
	j := s.lastJob()
	if j == nil {
		if s.recentErr != "" {
			ui.Text(c, "读不到最近的任务："+s.recentErr).FontSize(kit.FNote).TextColor(kit.BadInk).Wrap()
		}
		return
	}
	v := h.Job(j.ID)
	if v == nil || v.Job == nil { // 宿主还没读到这一个：先用 run status 里的
		v = &plugin.JobView{Job: j, State: j.State}
	}
	block(c, "最近一次任务", func() {
		if s.recentErr != "" {
			ui.Text(c, "刷新失败："+s.recentErr+"（显示缓存记录，稍后自动重试）").FontSize(kit.FNote).TextColor(kit.BadInk).Wrap()
		}
		ui.Column(c).Gap(kit.S4).Padding(kit.S4, kit.S5).Radius(kit.R12).Border(kit.Hair, kit.Line).Children(func() {
			name, _ := splitTitle(title(v, j.ID))
			ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Children(func() {
				ui.Text(c, name).FontSize(kit.FBody).FontWeight(650).TextColor(kit.Ink).Shrink(1).MaxLines(1).Ellipsis("…")
				kit.StatePillOf(c, j.Kind, v.DisplayState())
			})
			resultBlock(c, h, v)
			tileLine(c, jobTiles(h, v))
			ui.Row(c).Gap(kit.S3).Wrap().Children(func() {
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
