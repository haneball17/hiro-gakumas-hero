package shell

import (
	"strings"
	"time"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

// 页面模式（11-26 用户定）：缺省打开就是它。左边导航点各页、按按钮做事，不用配对话模型；
// 侧栏最下面「问 AI」进原来的对话界面（原样保留）。
//
// 页面上按「发起」走的还是同一套：工具层返回待确认 → 确认卡（这里画在弹出的确认框里）→ resolve；
// 权限档允许的照旧自动开始。这些记录挂在一条不显示、不存盘的「页面记录」（a.pages）上，
// 所以自动开始、全部开始、出错重试、任务结束通知都和对话里一样，只是消息变成右下角的提示条。

// PageMaxWidth 是页面主区内容最宽多少（再宽表单就散了）。
const PageMaxWidth float32 = 880

// PageWideMaxWidth 是插件给了宽版 Page 时的最宽（游戏运行现状左右分栏）。
const PageWideMaxWidth float32 = 1180

// Mode 是现在的界面模式（ModePages / ModeChat）。
func (a *App) Mode() string { return a.mode }

// SetMode 切界面：页面 ↔ 问 AI。任务、确认、设置都不受影响。
func (a *App) SetMode(m string) {
	if m != ModeChat {
		m = ModePages
	}
	a.mode = m
}

// actionThread 是「发起」这类动作的记录写到哪：页面模式写页面记录，对话模式写当前对话。
func (a *App) actionThread() *Thread {
	if a.mode != ModeChat {
		return a.pages
	}
	return a.ensureThread()
}

// allThreads 是全部对话加上页面记录（找对局卡、排队项时用）。
func (a *App) allThreads() []*Thread {
	if a.pages == nil {
		return a.threads
	}
	return append(append(make([]*Thread, 0, len(a.threads)+1), a.threads...), a.pages)
}

// threadOf 是消息所在的记录；找不到时退回当前对话。
func (a *App) threadOf(m *Message) *Thread {
	if m != nil {
		for _, t := range a.allThreads() {
			for _, x := range t.Messages {
				if x == m {
					return t
				}
			}
		}
	}
	return a.cur
}

// toastFor 把一条消息变成右下角的提示条（下一帧画出来）：出错卡写原因，重试卡变成「再试一次」按钮。
func (a *App) toastFor(text string, cards []plugin.Card) {
	t := ui.Toast{Title: strings.TrimSpace(text), Timeout: 10 * time.Second}
	for _, c := range cards {
		switch c["type"] {
		case "error":
			e, _ := c["error"].(map[string]any)
			msg, _ := e["message"].(string)
			hint, _ := e["hint"].(string)
			if msg == "" {
				msg = "运行出错"
			}
			if t.Title == "" {
				t.Title = msg
			} else {
				t.Description = msg
			}
			if hint != "" {
				t.Description = strings.TrimSpace(t.Description + " " + hint)
			}
			t.Type = "error"
		case "retry":
			summary, _ := c["summary"].(string)
			args := retryArgs(c)
			if len(args) > 0 {
				t.Action = "重试"
				t.OnAction = func() { a.runArgs("重试「"+summary+"」", args, nil) }
			}
		case "next":
			// 「下一步」按钮（扫描做完：打一把初…）：提示条上只放一个，点了去问 AI 说这句
			label, _ := c["label"].(string)
			say, _ := c["say"].(string)
			if say != "" && t.Action == "" {
				t.Action = label
				t.OnAction = func() { a.Ask(say) }
			}
		}
	}
	if t.Title == "" {
		return
	}
	if t.Type == "" && strings.Contains(t.Title, "出错") {
		t.Type = "error"
	}
	if t.Action != "" {
		t.Timeout = 20 * time.Second
	}
	a.toasts = append(a.toasts, t)
}

func retryArgs(card plugin.Card) []string {
	var args []string
	switch x := card["args"].(type) {
	case []string:
		args = x
	case []any:
		for _, v := range x {
			if s, ok := v.(string); ok {
				args = append(args, s)
			}
		}
	}
	return args
}

// drainToasts 把排着的提示条交给窗口（两种界面都出）。
func (a *App) drainToasts(c *ui.Context) {
	for _, t := range a.toasts {
		c.AddToast(t)
	}
	a.toasts = nil
}

// pagesView 是页面模式的整个窗口。
func (a *App) pagesView(c *ui.Context) {
	ui.Row(c).Fill().Background(kit.Bg).AlignItems(ui.Stretch).Children(func() {
		a.pagesSidebar(c)
		ui.Column(c).Grow(1).FillHeight().Children(func() {
			a.pageLiveBar(c)
			a.pageBody(c)
		})
	})
	a.reg.Overlays(c, a) // 插件自己的弹窗（首页「开始培育」「领日常奖励」），在确认框下面
	a.pageConfirm(c)
	a.pageAsk(c)
	a.PanelSession() // 每帧记下现在显示的是哪一页：离开再回来（插件页 → 首页 → 同一页）时编号会变
}

func (a *App) pagesSidebar(c *ui.Context) {
	ui.Column(c).Width(SidebarWidth).Shrink(0).FillHeight().Background(kit.Side).BorderColor(kit.Line).BorderWidth(0, kit.Hair, 0, 0).Padding(kit.S4, kit.S4).Gap(kit.S0).Children(func() {
		ui.Row(c).AlignItems(ui.Center).Gap(kit.S3).Padding(kit.S1, kit.S2, kit.S4, kit.S2).Children(func() {
			kit.Logo(c, 24)
			ui.Text(c, "初星助手").FontSize(kit.FBody).FontWeight(650).TextColor(kit.Ink)
		})
		ui.Scroll(c).Grow(1).Shrink(1).Gap(kit.S0).Children(func() {
			a.pageNav(c, "page-home", kit.IcHome, "首页", a.ui.pagePlugin == "", false, func() { a.ui.pagePlugin, a.ui.pageRoute = "", "" })
			for _, p := range a.reg.All() {
				for _, n := range p.Navs() {
					p, n := p, n
					a.pageNav(c, "page-"+p.ID+"-"+n.Route, n.Icon, n.Label, a.pageOn(p, n), p.ID == "cockpit" && a.jobLive(), func() {
						a.ui.pagePlugin, a.ui.pageRoute = p.ID, n.Route
					})
				}
			}
			ui.Box(c).Height(kit.Hair).Background(kit.Line).Margin(kit.S3, kit.S2)
			a.pageNav(c, "page-ai", kit.IcChat, "AI 助手", false, false, func() { a.SetMode(ModeChat) })
		})
		ui.Column(c).Shrink(0).Gap(kit.S2).Padding(kit.S3, kit.S3, kit.S0, kit.S3).BorderColor(kit.Line).BorderWidth(kit.Hair, 0, 0, 0).Children(func() {
			for _, p := range a.reg.All() {
				if p.Footer != nil {
					p.Footer(c, a)
				}
			}
			// 操作权限：对话界面里在输入框左下角，页面模式没有输入框，放这里
			ui.Row(c).Key("page-perm").Gap(kit.S1).AlignItems(ui.Center).Children(func() {
				ui.Icon(c, kit.IcShield).FontSize(kit.IconS).TextColor(kit.Ink3)
				a.permMenu(c)
			})
		})
	})
}

// pageOn：这一项是不是当前页（游戏运行现状点进某一局时 route 是 job:…，仍然亮「游戏运行现状」）。
func (a *App) pageOn(p *plugin.Plugin, n plugin.NavItem) bool {
	if a.ui.pagePlugin != p.ID {
		return false
	}
	if a.ui.pageRoute == n.Route {
		return true
	}
	if n.Route != "" {
		return false
	}
	for _, x := range p.Navs() {
		if x.Route == a.ui.pageRoute {
			return false
		}
	}
	return true
}

func (a *App) pageNav(c *ui.Context, key string, icon *ui.SVG, label string, on, live bool, click func()) {
	b := kit.RowButton(c, key, label, on).TextColor(kit.Ink2).Children(func() {
		if icon != nil {
			ui.Icon(c, icon).FontSize(kit.IconM)
		}
		ui.Text(c, label).FontSize(kit.FSmall).SingleLine()
		ui.Spacer(c)
		if live {
			ui.Box(c).Size(6, 6).Radius(3).Background(kit.Brand)
			ui.Text(c, "运行中").FontSize(kit.FTag).TextColor(kit.BrandInk)
		}
	})
	if b.Clicked() {
		click()
	}
}

// pageLiveBar 是有任务在跑时主区顶上那条（不在游戏运行现状页时）：点它去看这一局。
func (a *App) pageLiveBar(c *ui.Context) {
	if a.live == "" || a.ui.pagePlugin == "cockpit" || a.ui.pagePlugin == "" { // 首页自己画在跑的那局（11-30），不再画第二遍
		return
	}
	ui.Column(c).Shrink(0).Padding(kit.S3, kit.S7).BorderColor(kit.Line).BorderWidth(0, 0, kit.Hair, 0).Children(func() {
		ui.Column(c).MaxWidth(PageWideMaxWidth).Children(func() {
			if _, v := a.reg.CardView("run-pinned"); v != nil {
				v(c, a, plugin.Card{"type": "run-pinned", "jobId": a.live})
				return
			}
			if kit.Secondary(c, "任务运行中 · 查看").Key("page-live").Clicked() {
				a.OpenPanel("cockpit", "job:"+a.live)
			}
		})
	})
}

// pageBody 是当前那页：插件有宽版 Page 用 Page，没有用 Panel（和对话界面右侧面板同一份）。
func (a *App) pageBody(c *ui.Context) {
	p := a.reg.ByID(a.ui.pagePlugin)
	if p != nil && p.Page == nil && p.Panel == nil {
		p = nil
	}
	title, icon := "首页", kit.IcHome
	width := PageMaxWidth
	if p != nil {
		title, icon = p.Name, p.Icon
		for _, n := range p.Navs() {
			if a.pageOn(p, n) {
				title = n.Label
				if n.Icon != nil {
					icon = n.Icon
				}
			}
		}
		if p.Page != nil {
			width = PageWideMaxWidth
		}
	}
	// N69：整页网页（复盘、插件网页面板）自己占满高度：不套滚动容器，外面两层跟着撑开（滚动容器里 Grow(1) 撑不开，网页只有 480 高）
	fill := p != nil && p.FullHeight != nil && p.FullHeight(a.ui.pageRoute)
	grow := func(e ui.Element) ui.Element {
		if fill {
			return e.Grow(1)
		}
		return e
	}
	body := func() {
		grow(ui.Column(c).FillWidth().AlignItems(ui.Center).Padding(kit.S6, kit.S7, kit.S8, kit.S7)).Children(func() {
			grow(ui.Column(c).FillWidth().MaxWidth(width).Gap(kit.S4)).Children(func() {
				ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Padding(0, 0, kit.S2, 0).Children(func() {
					if icon != nil {
						ui.Icon(c, icon).FontSize(kit.IconM).TextColor(kit.Ink2)
					}
					ui.Text(c, title).FontSize(kit.FHead).FontWeight(700).TextColor(kit.Ink)
				})
				switch {
				case p == nil:
					a.pageHome(c)
				case p.Page != nil:
					p.Page(c, a, a.ui.pageRoute)
				default:
					p.Panel(c, a, a.ui.pageRoute)
				}
			})
		})
	}
	if fill {
		ui.Column(c).Grow(1).Children(body)
	} else {
		ui.Scroll(c).Grow(1).Children(body)
	}
	if p != nil && p.ActionBar != nil {
		ui.Column(c).Shrink(0).FillWidth().AlignItems(ui.Center).Padding(kit.S3, kit.S7).Background(kit.Bg).
			BorderColor(kit.Line).BorderWidth(kit.Hair, 0, 0, 0).Children(func() {
			ui.Column(c).FillWidth().MaxWidth(width).Children(func() { p.ActionBar(c, a, a.ui.pageRoute) })
		})
	}
}

// HomeAction 是首页「常用」里的一个按钮。
type HomeAction struct {
	Label, Sub string
	Art        string
	Icon       *ui.SVG
	Attr       string
	Action     string // 卡右下角「点了会怎样」（选择并开始 ›）
	Run        func(h plugin.Host)
}

// HomeActions 是首页的常用按钮：插件的引导卡里能直接做的（再来一局、领日常…），加上快捷按钮里直接执行的（接着打…），按名字去重。
func (a *App) HomeActions() []HomeAction {
	var out []HomeAction
	seen := map[string]bool{}
	for _, s := range a.reg.Starters(a) {
		run := s.Page
		if run == nil {
			run = s.Run
		}
		if run == nil || seen[s.Label] {
			continue
		}
		seen[s.Label] = true
		out = append(out, HomeAction{Label: s.Label, Sub: s.Sub, Art: s.Art, Icon: s.Icon, Attr: s.Attr, Action: s.Action, Run: run})
	}
	for _, ch := range a.reg.Chips() {
		if ch.Run == nil || seen[ch.Label] {
			continue
		}
		seen[ch.Label] = true
		out = append(out, HomeAction{Label: ch.Label, Icon: kit.IcPlay, Run: ch.Run})
	}
	return out
}

// pageHome 是首页（11-30 界面美化，方案 A，见 home.go）。
func (a *App) pageHome(c *ui.Context) {
	if a.d.Notice != nil {
		if t := a.d.Notice(); t != "" {
			ui.Column(c).Gap(kit.S3).Padding(kit.S4, kit.S5).Radius(kit.R16).Background(kit.WarnT).Border(kit.Hair, kit.LineStr).Children(func() {
				ui.Text(c, t).FontSize(kit.FSmall).TextColor(kit.Ink).Wrap()
				if kit.Secondary(c, "去设置更新").Key("home-notice-go").Clicked() { // 首页每屏只一个橙色主按钮
					a.ui.pagePlugin, a.ui.pageRoute = "settings", "env"
				}
			})
		}
	}
	drawHome(c, a.homeModel())
}

// pageWaiting 是页面记录里最新一张在等确认的卡（自动开始了、正在发的不算）。
func (a *App) pageWaiting() (*Message, plugin.Card) {
	if a.pages == nil {
		return nil, nil
	}
	for i := len(a.pages.Messages) - 1; i >= 0; i-- {
		m := a.pages.Messages[i]
		for j := len(m.Cards) - 1; j >= 0; j-- {
			card := m.Cards[j]
			if !a.waiting(card) {
				continue
			}
			if auto, _ := card["auto"].(string); auto != "" {
				continue // 按权限档自动开始了，结果还没回来
			}
			return m, card
		}
	}
	return nil, nil
}

// pageConfirm 弹出确认框：同一张确认卡（对话里那张），点「开始」才动游戏；点外面 / Esc = 先不。
// 不接回车（#138 review：缺省焦点在「先不」上，回车其实是取消，和「↵」提示相反；焦点不在按钮上时回车又会确认，
// 而这里没有对话里「卡出现满 1 秒、不是插件塞来的」两道保护，插件刚塞来的卡会被正在打字的回车确认掉）。
func (a *App) pageConfirm(c *ui.Context) {
	m, card := a.pageWaiting()
	if card == nil {
		return
	}
	p, _ := pendingOf(card)
	open := true
	ui.Modal(c, &open, func() {
		ui.Column(c).Width(560).MaxHeight(720).Children(func() { // 和确认卡同宽（卡最大 560），不留偏左的空
			a.ui.inModal = true
			ui.Scroll(c).Children(func() { a.confirmCard(c, m, card) })
			a.ui.inModal = false
		})
	})
	if !open && !a.ui.resolving[p.ID] {
		a.resolve(m, card, "cancel")
	}
	if a.ui.resolving[p.ID] {
		a.cancelStalePages(card)
	}
}

// askWaiting 是这张卡是不是还在等玩家选的支援卡升级问卡（N278；不是待确认，没有过期时间）。
func askWaiting(card plugin.Card) bool {
	return card["type"] == "support_upgrade" && card["status"] == "waiting"
}

// pageAskWaiting 是页面记录里最新一张还在等玩家选的支援卡升级问卡。
func (a *App) pageAskWaiting() (*Message, plugin.Card) {
	if a.pages == nil {
		return nil, nil
	}
	for i := len(a.pages.Messages) - 1; i >= 0; i-- {
		m := a.pages.Messages[i]
		for j := len(m.Cards) - 1; j >= 0; j-- {
			if askWaiting(m.Cards[j]) {
				return m, m.Cards[j]
			}
		}
	}
	return nil, nil
}

// pageAsk 把页面上开局时 CLI 问的「要不要升级支援卡」弹成框（N278，同确认框）：框里画的就是开局插件的问卡，
// 「升级」「不升级」由卡自己带 --support-upgrade 重新发起开局；点外面 / Esc = 取消（不当成「不升级」，不重发）。
// 有确认框在等时先不弹（一次只弹一个）；只弹最新那张，更早还在等的问卡一并取消，不再一张张弹出来。
func (a *App) pageAsk(c *ui.Context) {
	if _, waiting := a.pageWaiting(); waiting != nil {
		return
	}
	_, card := a.pageAskWaiting()
	if card == nil {
		return
	}
	_, view := a.reg.CardView("support_upgrade")
	if view == nil {
		return
	}
	a.cancelStaleAsks()
	open := true
	ui.Modal(c, &open, func() {
		ui.Column(c).Width(560).MaxHeight(720).Children(func() { // 和确认框同宽
			card["inModal"] = true // 卡自己不再描边、加阴影（弹窗本身就是框，同确认框）
			ui.Scroll(c).Children(func() { view(c, pagesHost{a}, card) })
			delete(card, "inModal")
		})
	})
	if !open && askWaiting(card) {
		card["status"] = "cancelled"
	}
}

// pagesHost 是页面弹框里画插件卡用的宿主：卡里的 RunArgs 写回页面记录（走页面开局的预览确认），
// 不随当前界面写进对话（切到「AI 助手」时问卡照样弹出来，review #1）。
type pagesHost struct{ *App }

func (h pagesHost) RunArgs(label string, args []string) { h.runArgsIn(h.pages, label, args, nil) }

// cancelStaleAsks 取消页面记录里除最新那张以外还在等的问卡（连点了两次开局）。
func (a *App) cancelStaleAsks() {
	latest := true
	for i := len(a.pages.Messages) - 1; i >= 0; i-- {
		cards := a.pages.Messages[i].Cards
		for j := len(cards) - 1; j >= 0; j-- {
			if !askWaiting(cards[j]) {
				continue
			}
			if latest {
				latest = false
				continue
			}
			cards[j]["status"] = "cancelled"
		}
	}
}

// cancelStalePages：页面上一次只弹最新那张确认卡；它点了「开始」/「先不」后，更早还在等的页面卡（弹框出来前连点了几下）一并取消，
// 不再一张张重新弹出来、同一件事问两遍（#138 review）。自动开始了的不动。
func (a *App) cancelStalePages(keep plugin.Card) {
	if a.pages == nil {
		return
	}
	kp, _ := pendingOf(keep)
	for _, m := range a.pages.Messages {
		for _, card := range m.Cards {
			p, ok := pendingOf(card)
			if !ok || p.ID == kp.ID || !a.waiting(card) || a.ui.resolving[p.ID] {
				continue
			}
			if auto, _ := card["auto"].(string); auto != "" {
				continue
			}
			a.resolve(m, card, "cancel")
		}
	}
}

// backToPages 是对话界面侧栏顶上回页面的那一项。
func (a *App) backToPages(c *ui.Context) {
	if kit.RowButton(c, "back-pages", "返回面板", false).Padding(kit.S2, kit.S3).TextColor(kit.Ink2).Children(func() {
		ui.Icon(c, kit.IcBack).FontSize(kit.IconM)
		ui.Text(c, "返回面板").FontSize(kit.FSmall).SingleLine()
	}).Clicked() {
		a.SetMode(ModePages)
	}
}
