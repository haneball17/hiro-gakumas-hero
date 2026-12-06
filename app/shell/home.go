package shell

import (
	"fmt"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/kit"
)

// 首页（11-30 界面美化，规程 digital-hiro/.temp/console-polish-20261130/GOAL.md）：打开 3 秒内看出三件事——
// 游戏连上没有；有没有任务在跑、跑到哪了；下一步该点哪。四种状态各自设计过：第一次用（没连游戏 / 没填 Key）、
// 空闲、有任务在跑、上一局出错或有待确认。HomeModel 是画首页要的全部数据（home_data.go 从 App 状态算），drawHome 只管画。

// 首页状态。
const (
	HomeSetup   = "setup"   // 第一次用：还没连游戏，或者还没填 Key
	HomeIdle    = "idle"    // 空闲
	HomeRunning = "running" // 有任务在跑
	HomeFailed  = "failed"  // 上一局出错
	HomePending = "pending" // 有待确认的事
)

// HomeCheck 是首页的一项准备状态（游戏连接、AI 模型）。
type HomeCheck struct {
	Name   string // 游戏 / AI 模型
	Value  string // 学マス（PlayCover）已连接 / 没找到游戏窗口
	OK     bool
	Fix    string // 没好时能点的下一步（检测连接 / 去填 Key）
	DoFix  func()
	Option bool     // 可以先不弄（AI 模型：不填也能按规则打）
	Busy   bool     // 正在检测：下一步灰掉写「检测中…」
	Dot    ui.Color // 色点（不给时按 OK / Option 定：绿 / 灰 / 红）
}

// HomeIdol 是首页的主角偶像：在跑的那局，或者上一局。
type HomeIdol struct {
	Art   string // 卡面
	Frame string // 在跑时的游戏画面（9:16）
}

// HomeLive 是在跑的任务。
type HomeLive struct {
	Title    string  // 初 · 月村手毬
	Phase    string  // 第 5 步 · 商店
	Detail   string  // P 点数 241：买「青汁」……
	Source   string  // 谁定的（rule / gnrpa / deepseek…）
	Elapsed  string  // 12 分钟
	Progress float64 // 0..1；<0 不知道
	Open     func()
	State    string // running / paused / takeover / stopping
	frame    string // 最新的游戏画面（首页主角图）
}

// HomeAlert 是要你处理的事：上一局出错，或者有待确认。
type HomeAlert struct {
	Title, Reason, When string
	Next                []HomeAct // 第一个是主按钮
}

// HomeAct 是一个能点的下一步。
type HomeAct struct {
	Label string
	Do    func()
}

// HomeEntry 是一个入口（开始培育 / 领日常奖励）。
type HomeEntry struct {
	Label, Sub string
	Art        string
	Icon       *ui.SVG
	Hint       string // 现在还开始不了的原因（写在说明的位置、卡片变淡）；照样能点开弹窗看，弹窗里也写着原因
	Do         func()
}

// HomeRecent 是最近一局的一行。
type HomeRecent struct {
	Label, Kind, State, When string
	Open                     func() // 点了看这一局（运行状态页的详情、成绩、复盘）
}

// HomeModel 是首页要画的全部东西。
type HomeModel struct {
	State  string
	Title  string   // 制作人，今天也来培育吧
	Chips  []string // PLv 65 / AP 87/100 / 本月 约 ¥3.24
	Checks []HomeCheck
	Task   HomeCheck // 第三项：有没有任务在跑（空闲 / 运行中 · N 分钟 / 上一局出错 / 等你确认）
	Idol   HomeIdol
	Live   *HomeLive
	Alert  *HomeAlert
	Start  HomeEntry
	Daily  HomeEntry
	Recent []HomeRecent
}

func call(f func()) {
	if f != nil {
		f()
	}
}

// ---- 共用件 ----

// homeCheckRow 是一行准备状态：色点 + 名字 + 值 +（没好时）下一步。
func homeCheckRow(c *ui.Context, key string, ch HomeCheck) {
	// 名字小、值大（11-30 critique 第 4 轮：名字和值同款，像一句话；游戏连上没有是首页第一问）
	dot, val := kit.Good, kit.Ink
	switch {
	case !ch.OK && ch.Option:
		dot, val = kit.Ink3, kit.Ink2
	case !ch.OK:
		dot, val = kit.Bad, kit.Ink
	}
	if ch.Dot != (ui.Color{}) {
		dot = ch.Dot
	}
	ui.Row(c).Key(key).Gap(kit.S3).AlignItems(ui.Center).Children(func() {
		ui.Box(c).Size(8, 8).Radius(4).Background(dot).Shrink(0)
		ui.Text(c, ch.Name).FontSize(kit.FNote).TextColor(kit.Ink3).Shrink(0)
		ui.Text(c, ch.Value).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.InkOf(val)).SingleLine().Ellipsis("…").Shrink(1)
		switch {
		case ch.Busy:
			ui.Text(c, "检测中…").FontSize(kit.FNote).TextColor(kit.Ink3).SingleLine()
		case !ch.OK && ch.Fix != "":
			if kit.Ghost(c, ch.Fix+" ›").Key(key + "-fix").Clicked() {
				call(ch.DoFix)
			}
		}
	})
}

// homeChips 是账号数值的小标签。
func homeChips(c *ui.Context, chips []string) {
	if len(chips) == 0 {
		return
	}
	ui.Row(c).Gap(kit.S3).Wrap().Children(func() {
		for _, s := range chips {
			ui.Text(c, s).FontSize(kit.FNote).TextColor(kit.Ink2).Padding(kit.S1, kit.S4).Radius(99).Background(kit.Surface2).Border(kit.Hair, kit.Line).SingleLine()
		}
	})
}

// homeEntryCard 是一个入口大卡；有 Hint 时字变淡、说明换成原因（照样能点）。
// lead：这张是现在的主操作（空闲时的开始培育）：橙描边，右边画主按钮的样子（整张卡就是按钮）。
func homeEntryCard(c *ui.Context, key string, e HomeEntry, compact, lead bool) {
	b := ui.ButtonBase(c).Key(key).Label(e.Label).Justify(ui.Start).AlignItems(ui.Center).Gap(kit.S4).
		Padding(kit.S5).Radius(kit.R16).Background(kit.CardBg).Border(kit.Hair, kit.LineStr)
	switch {
	case lead:
		b = b.Border(1, kit.Brand)
	case e.Hint == "" && b.Hovered(): // 现在开始不了的不亮橙边（点开弹窗照样写着原因）
		b = b.Border(1, kit.Brand)
	}
	size := float32(56)
	if compact {
		size = 44
	}
	if b.Children(func() {
		switch {
		case e.Art != "":
			kit.Thumb(c, e.Art, size, size, kit.R12)
		case e.Icon != nil:
			ui.Column(c).Size(size, size).Radius(kit.R12).Background(kit.BrandT).Center().Shrink(0).Children(func() {
				ui.Icon(c, e.Icon).FontSize(size * 0.42).TextColor(kit.WarnInk)
			})
		}
		ui.Column(c).Gap(kit.S1).Grow(1).Shrink(1).Children(func() {
			ui.Text(c, e.Label).FontSize(kit.FLead).FontWeight(700).TextColor(kit.InkOf(homeEntryInk(e))).SingleLine()
			sub := e.Sub
			if e.Hint != "" {
				sub = e.Hint
			}
			ui.Text(c, sub).FontSize(kit.FNote).TextColor(kit.Ink2).SingleLine().Ellipsis("…")
		})
		if lead {
			kit.PrimaryLook(c, "开始")
		} else {
			ui.Text(c, "›").FontSize(kit.FHead).TextColor(kit.Ink3).Shrink(0)
		}
	}).Clicked() {
		call(e.Do)
	}
}

// homeLiveBody 是在跑任务的进度：标题、阶段、细节、进度条。
func homeLiveBody(c *ui.Context, l *HomeLive) {
	ui.Column(c).Gap(kit.S2).Grow(1).Shrink(1).Children(func() {
		ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Children(func() {
			state := l.State
			if state == "" {
				state = "running"
			}
			kit.StatePill(c, state) // 暂停 / 接手 / 停止中照实写（#262 审查：原来写死运行中）
			if l.Elapsed != "" {
				ui.Text(c, "已用时 "+l.Elapsed).FontSize(kit.FNote).TextColor(kit.Ink2).SingleLine()
			}
		})
		if l.Title != "" { // 首页标题已经写了任务名时不再重复
			ui.Text(c, l.Title).FontSize(kit.FHead).FontWeight(700).TextColor(kit.Ink).MaxLines(1).Ellipsis("…")
		}
		ui.Row(c).Gap(kit.S2).AlignItems(ui.Center).Children(func() {
			ui.Text(c, l.Phase).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink).SingleLine()
			if l.Source != "" {
				kit.SourceTag(c, l.Source)
			}
		})
		if l.Detail != "" {
			ui.Text(c, l.Detail).FontSize(kit.FSmall).TextColor(kit.Ink2).MaxLines(2).Ellipsis("…")
		}
		if l.Progress >= 0 {
			ui.Progress(c, l.Progress).Height(6)
		}
	})
}

// homeAlertCard 是出错 / 待确认的卡：原因 + 下一步按钮（第一个是主按钮）。
func homeAlertCard(c *ui.Context, key string, a *HomeAlert, failed bool) {
	bg, line, ic, icc := kit.WarnT, kit.LineStr, kit.IcAlert, kit.WarnInk
	if failed {
		bg, line, icc = kit.BadT, kit.BadLine, kit.Bad
	}
	ui.Row(c).Key(key).Gap(kit.S4).AlignItems(ui.Start).Padding(kit.S5).Radius(kit.R16).Background(bg).Border(kit.Hair, line).Children(func() {
		ui.Icon(c, ic).FontSize(kit.IconL).TextColor(icc).Shrink(0)
		ui.Column(c).Gap(kit.S2).Grow(1).Shrink(1).Children(func() {
			if a.Title != "" {
				ui.Text(c, a.Title).FontSize(kit.FLead).FontWeight(700).TextColor(kit.Ink).Wrap()
			}
			if a.Reason != "" {
				ui.Text(c, a.Reason).FontSize(kit.FSmall).TextColor(kit.Ink).Wrap()
			}
			if a.When != "" {
				ui.Text(c, a.When).FontSize(kit.FNote).TextColor(kit.Ink2)
			}
			homeActs(c, key, a.Next)
		})
	})
}

// homeActs 是一排下一步：第一个主按钮，后面描边按钮。
func homeActs(c *ui.Context, key string, acts []HomeAct) {
	if len(acts) == 0 {
		return
	}
	ui.Row(c).Gap(kit.S3).Wrap().Padding(kit.S1, 0, 0, 0).Children(func() {
		for i, x := range acts {
			var b ui.Element
			if i == 0 {
				b = kit.Primary(c, x.Label)
			} else {
				b = kit.Secondary(c, x.Label)
			}
			if b.Key(fmt.Sprintf("%s-act-%d", key, i)).Clicked() {
				call(x.Do)
			}
		}
	})
}

// homeRecentList 是最近几局（一行一局：状态点 + 名字 + 时间）。
func homeRecentList(c *ui.Context, rs []HomeRecent) {
	if len(rs) == 0 {
		return
	}
	ui.Column(c).Gap(kit.S1).Children(func() {
		kit.Section(c, "最近")
		for i, r := range rs {
			// 整行能点：看这一局的详情、成绩、复盘（11-30 critique：局后没有入口）
			if kit.RowButton(c, fmt.Sprintf("home-recent-%d", i), r.Label, false).Children(func() {
				kit.StatePillOf(c, r.Kind, r.State)
				ui.Text(c, r.Label).FontSize(kit.FSmall).TextColor(kit.Ink).SingleLine().Ellipsis("…").Grow(1).Shrink(1)
				ui.Text(c, r.When).FontSize(kit.FNote).TextColor(kit.Ink2).Shrink(0)
				ui.Text(c, "›").FontSize(kit.FLead).TextColor(kit.Ink3).Shrink(0)
			}).Clicked() {
				call(r.Open)
			}
		}
	})
}

// homeSetupList 是第一次用的准备清单：每项一行，没好的给下一步；第一项没好的用主按钮。
func homeSetupList(c *ui.Context, m *HomeModel) {
	primary := true
	ui.Column(c).Radius(kit.R16).Background(kit.CardBg).Border(kit.Hair, kit.LineStr).Children(func() {
		for i, ch := range m.Checks {
			ui.Row(c).Key(fmt.Sprintf("home-setup-%d", i)).Gap(kit.S4).AlignItems(ui.Center).Padding(kit.S4, kit.S5).
				BorderColor(kit.Line).BorderWidth(map[bool]float32{true: 0, false: kit.Hair}[i == 0], 0, 0, 0).Children(func() {
				bg, fg, mark := kit.Surface2, kit.Ink2, fmt.Sprint(i+1)
				switch {
				case ch.OK:
					bg, fg, mark = kit.GoodT, kit.Good, "✓"
				case !ch.Option: // 必须先弄好的：红圈
					bg, fg = kit.BadT, kit.Bad
				}
				ui.Column(c).Size(28, 28).Radius(14).Background(bg).Center().Shrink(0).Children(func() {
					ui.Text(c, mark).FontSize(kit.FSmall).FontWeight(700).TextColor(kit.InkOf(fg))
				})
				ui.Column(c).Gap(kit.S0).Grow(1).Shrink(1).Children(func() {
					name := ch.Name
					if ch.Option && !ch.OK {
						name += "（可以先跳过）"
					}
					ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Children(func() {
						ui.Text(c, name).FontSize(kit.FBody).FontWeight(650).TextColor(kit.Ink)
						if !ch.OK && !ch.Option && !ch.Busy {
							kit.Tag(c, "未连接", kit.Bad, kit.BadT)
						}
					})
					ui.Text(c, ch.Value).FontSize(kit.FNote).TextColor(kit.Ink2).MaxLines(2).Ellipsis("…")
				})
				if !ch.OK && ch.Fix != "" {
					var b ui.Element
					switch {
					case ch.Busy && primary: // 正在检测：主按钮灰掉写「检测中…」，点了有反应
						b, primary = kit.PrimaryOff(c, "检测中…", true), false
					case primary:
						b, primary = kit.Primary(c, ch.Fix), false
					default:
						b = kit.Secondary(c, ch.Fix).Disabled(ch.Busy)
					}
					if b.Key(fmt.Sprintf("home-setup-%d-fix", i)).Clicked() {
						call(ch.DoFix)
					}
				}
			})
		}
	})
}

// drawHome 画首页（11-30 用户选定方案 A）：问候 + 账号数值 → 一行准备状态 → 随状态变的一张主卡 → 两个入口 → 最近。

func drawHome(c *ui.Context, m *HomeModel) {
	ui.Column(c).Gap(kit.S5).Children(func() {
		ui.Column(c).Gap(kit.S3).Children(func() {
			ui.Text(c, m.Title).FontSize(kit.FTitle).FontWeight(700).TextColor(kit.Ink)
			homeChips(c, m.Chips)
		})
		// 准备状态一行排开：游戏、AI 模型、任务（第一次用时游戏和模型在下面的清单里逐项写，这里只写任务）
		checks := append(append([]HomeCheck{}, m.Checks...), m.Task)
		if m.State != HomeSetup { // 第一次用时游戏和模型在下面的清单里写
			ui.Row(c).Gap(kit.S6).Wrap().Padding(kit.S3, kit.S5).Radius(kit.R12).Background(kit.CardBg).Border(kit.Hair, kit.Line).Children(func() {
				for i, ch := range checks {
					if ch.Name != "" {
						homeCheckRow(c, fmt.Sprintf("home-check-%d", i), ch)
					}
				}
			})
		}
		switch m.State {
		case HomeSetup:
			if len(m.Recent) == 0 { // 老用户只是游戏没开：标题已经写了「游戏没连上」，不再像新手引导
				kit.Section(c, "开始前还差这几步")
			}
			homeSetupList(c, m)
		case HomeRunning:
			if m.Live != nil {
				ui.Row(c).Gap(kit.S5).Padding(kit.S5).Radius(kit.R16).Background(kit.CardBg).Border(1, kit.Brand).AlignItems(ui.Center).Children(func() {
					homeIdolArt(c, m.Idol, 72, 128)
					homeLiveBody(c, m.Live)
					if kit.Primary(c, "查看运行状态").Key("home-live-open").Clicked() {
						call(m.Live.Open)
					}
				})
			}
		case HomeFailed, HomePending:
			if m.Alert != nil {
				homeAlertCard(c, "home-alert", m.Alert, m.State == HomeFailed)
			}
		}
		var entries []HomeEntry // 没有入口（没有插件给 Starters）时不画空卡
		for _, e := range []HomeEntry{m.Start, m.Daily} {
			if e.Label != "" {
				entries = append(entries, e)
			}
		}
		if len(entries) > 0 {
			ui.Grid(c).Columns(2).Gap(kit.S4).Children(func() {
				for i, e := range entries {
					homeEntryCard(c, fmt.Sprintf("home-entry-%d", i), e, m.State != HomeIdle, m.State == HomeIdle && i == 0 && e.Label == m.Start.Label)
				}
			})
		}
		homeRecentList(c, m.Recent)
	})
}

// homeIdolArt 是主角偶像图：在跑时放游戏画面（9:16），否则放卡面；都没有时浅色占位。
// 游戏画面截到的是黑屏（没连上 / 窗口被挡住）时当没有画面，退回卡面（12-03 用户：不要一大块黑）。
func homeIdolArt(c *ui.Context, idol HomeIdol, w, h float32) {
	frame := ""
	if b, _ := kit.GameFrame(idol.Frame); b != nil {
		frame = idol.Frame
	}
	switch {
	case frame != "":
		kit.FrameThumb(c, frame, w, h, kit.R12)
	case idol.Art != "":
		kit.Thumb(c, idol.Art, w, w, kit.R12)
	default:
		ui.Column(c).Size(w, w).Radius(kit.R12).Background(kit.Surface2).Center().Shrink(0).Children(func() {
			kit.Logo(c, w*0.4)
		})
	}
}

// homeEntryInk：有 Hint（现在还开始不了）时入口名字变淡。
func homeEntryInk(e HomeEntry) ui.Color {
	if e.Hint != "" {
		return kit.Ink2
	}
	return kit.Ink
}
