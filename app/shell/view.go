package shell

import (
	"github.com/egoist/mygo/ui"
	"github.com/egoist/mygo/ui/markdown"

	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/labels"
)

// viewState 是界面上的临时状态（不存盘）。
type viewState struct {
	panelOpen    bool
	panelPlugin  string
	panelRoute   string
	panelFrac    float32 // 面板占窗口宽的比例，0 = 默认 45%
	list         ui.ListState
	md           markdown.Options
	resolving    map[string]bool   // 正在确认 / 取消的待确认编号（防重复）
	resolvingAct map[string]string // 那一下是确认还是取消（按钮上写「正在开始…」还是「正在取消…」，#277 审查）
	inModal      bool              // 正在画页面确认框里的那张卡（不显示「↵」：确认框不接回车）
	starting     int               // 合并确认里排着的下一项正在发起 / 确认的个数
	autoOpened   map[string]bool   // 已自动打开过游戏运行现状的任务
	chatPct      float32
	// 页面模式当前那页（插件 id + route；插件 id 为空 = 首页）
	pagePlugin string
	pageRoute  string
}

// SidebarWidth 是左侧栏宽度（§4）。
const SidebarWidth float32 = 232

// View 是整个窗口。
func (a *App) View(c *ui.Context) {
	t := kit.Theme(*c.Theme())
	c.SetTheme(&t)
	if a.d.Gate != nil && a.d.Gate(c, a) {
		return
	}
	if c.Shortcut(ui.Cmd, ui.KeyN) {
		a.SetMode(ModeChat) // 页面模式下按 ⌘N 也进对话（CodeRabbit #197）
		a.NewThread()
	}
	if c.Shortcut(ui.Cmd, ui.KeyBackslash) {
		a.TogglePanel()
	}
	a.hidden.Store(c.WindowHidden())
	a.drainToasts(c)
	if a.mode != ModeChat {
		a.pagesView(c)
		return
	}
	w, _ := c.Size()
	ui.Row(c).Fill().Background(kit.Bg).AlignItems(ui.Stretch).Children(func() {
		a.sidebar(c)
		chat := func() {
			ui.Column(c).Fill().Children(func() {
				a.header(c)
				a.pinned(c)
				if a.welcomeMode() {
					a.welcome(c)
					return
				}
				a.transcript(c)
				a.composer(c)
			})
		}
		if !a.ui.panelOpen {
			ui.Column(c).Grow(1).FillHeight().Children(chat)
			return
		}
		main := w - SidebarWidth
		if a.ui.chatPct == 0 {
			a.ui.chatPct = DefaultChatPercent(main)
		}
		a.ui.chatPct = ClampChatPercent(a.ui.chatPct, main)
		ui.SplitPercent(c, &a.ui.chatPct, chat, func() { a.panel(c) }).SplitReset(DefaultChatPercent(main)).Grow(1).FillHeight()
	})
	a.reg.Overlays(c, a) // 插件自己的弹窗（首页「开始培育」「领日常奖励」），在确认框下面
	a.pageConfirm(c)     // 页面上发起、还没确认的那一项：切到问 AI 也照样弹出来（CodeRabbit #198）
	a.pageAsk(c)         // 页面上开局时问的升不升级支援卡（N278）：同上
}

func (a *App) header(c *ui.Context) {
	title := "新对话"
	if a.cur != nil {
		title = a.cur.Title
	}
	ui.Row(c).Height(48).Shrink(0).AlignItems(ui.Center).Padding(0, kit.S6).Gap(kit.S3).BorderColor(kit.Line).BorderWidth(0, 0, kit.Hair, 0).Children(func() {
		ui.Text(c, title).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink).MaxLines(1).Ellipsis("…").Shrink(1)
		ui.Spacer(c)
		a.headerStatus(c)
	})
}

// headerStatus 是对话页标题栏右边的状态：游戏连没连（没连上点了去检测），有任务在跑时写跑到哪（点了去运行状态页）。
// 11-30 critique P1-1：原来对话页首屏答不出「连上没有 / 跑到哪」，只有侧栏最底一行小字。状态和首页同一份（插件的 Checks、homeLive）。
func (a *App) headerStatus(c *ui.Context) {
	if a.live != "" {
		l := a.homeLive(a.d.Now())
		text := "运行中"
		if l != nil {
			if l.State != "" {
				text = labels.State(l.State)
			}
			if l.Phase != "" {
				text += " · " + l.Phase
			}
		}
		if kit.RowButton(c, "hdr-live", text+"（查看运行状态）", false).Padding(kit.S1, kit.S2).Children(func() {
			ui.Box(c).Size(7, 7).Radius(4).Background(kit.Brand).Shrink(0)
			ui.Text(c, text).FontSize(kit.FNote).FontWeight(600).TextColor(kit.BrandInk).MaxLines(1).Ellipsis("…")
		}).Clicked() {
			a.OpenPanel("cockpit", "job:"+a.live)
		}
		return
	}
	for _, ch := range a.reg.Checks(a) {
		if ch.Name != "游戏" {
			continue
		}
		run := ch.Run
		switch {
		case !ch.OK && !ch.Busy && ch.Fix != "" && run != nil: // 真没连上：红色、点了去检测
			text := ch.Value + "，点此" + ch.Fix
			if kit.RowButton(c, "hdr-game", text, false).Padding(kit.S1, kit.S2).Children(func() {
				ui.Box(c).Size(7, 7).Radius(4).Background(kit.Bad).Shrink(0)
				ui.Text(c, text).FontSize(kit.FNote).TextColor(kit.BadInk).MaxLines(1).Ellipsis("…")
			}).Clicked() {
				run(a)
			}
		default: // 连着（绿）、检测中 / 还不知道（灰）：纯文字，不是点了没反应的按钮（#276 审查）
			dot := kit.Good
			if !ch.OK {
				dot = kit.Ink3
			}
			ui.Row(c).Key("hdr-game").Gap(kit.S3).AlignItems(ui.Center).Padding(kit.S1, kit.S2).Children(func() {
				ui.Box(c).Size(7, 7).Radius(4).Background(dot).Shrink(0)
				ui.Text(c, ch.Value).FontSize(kit.FNote).TextColor(kit.Ink2).MaxLines(1).Ellipsis("…")
			})
		}
		return
	}
}
