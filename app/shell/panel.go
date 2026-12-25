package shell

import (
	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/labels"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

// MinChatWidth 是中间对话最少留多宽（§4）。
const MinChatWidth float32 = 400

// DefaultPanelWidth 是面板打开时的宽度（用户 11-24：一半太宽了，收窄；11-25 review：再小一点点。仍可拖宽）。
const DefaultPanelWidth float32 = 340

// MinPanelWidth 是面板最窄多少。
const MinPanelWidth float32 = 300

// DefaultChatPercent 是主区宽 mainWidth 时，面板为 DefaultPanelWidth 的对话占比。
func DefaultChatPercent(mainWidth float32) float32 {
	if mainWidth <= 0 {
		return 65
	}
	return ClampChatPercent(100-DefaultPanelWidth/mainWidth*100, mainWidth)
}

// ClampChatPercent 把对话占比夹在：面板最多 70%（对话 ≥30%）、对话至少 400 px、面板至少 300 px。
func ClampChatPercent(p, mainWidth float32) float32 {
	lo := float32(30)
	hi := float32(80)
	if mainWidth > 0 {
		lo = max(lo, MinChatWidth/mainWidth*100)
		hi = 100 - MinPanelWidth/mainWidth*100
	}
	if p > hi {
		p = hi
	}
	if p < lo {
		p = lo
	}
	return p
}

// ClosePanel 关掉侧边面板。
func (a *App) ClosePanel() { a.ui.panelOpen = false }

// TogglePanel 开关侧边面板（⌘\）：关着时打开上次那页，没有上次就打开游戏运行现状或第一个有面板的插件。
func (a *App) TogglePanel() {
	if a.ui.panelOpen {
		a.ClosePanel()
		return
	}
	if a.ui.panelPlugin == "" {
		for _, p := range a.reg.All() {
			if p.Panel != nil {
				a.ui.panelPlugin = p.ID
				break
			}
		}
	}
	if a.ui.panelPlugin != "" {
		a.OpenPanel(a.ui.panelPlugin, a.ui.panelRoute)
	}
}

func (a *App) panel(c *ui.Context) {
	p := a.reg.ByID(a.ui.panelPlugin)
	if p == nil || p.Panel == nil {
		a.ui.panelOpen = false
		return
	}
	ui.Column(c).Fill().Background(kit.Side).BorderColor(kit.Line).BorderWidth(0, 0, 0, kit.Hair).Children(func() {
		ui.Row(c).Height(48).Shrink(0).AlignItems(ui.Center).Padding(0, kit.S4, 0, kit.S5).Gap(kit.S3).BorderColor(kit.Line).BorderWidth(0, 0, kit.Hair, 0).Children(func() {
			if p.Icon != nil {
				ui.Icon(c, p.Icon).FontSize(kit.IconM).TextColor(kit.Ink2)
			}
			ui.Text(c, p.Name).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink)
			ui.Spacer(c)
			if kit.IconButton(c, kit.IcX, "关闭面板").Border(0, kit.Line).Background(ui.Transparent).Clicked() {
				a.ClosePanel()
			}
		})
		a.panelLiveStrip(c)
		draw := p.Panel
		if p.SidePanel != nil { // 窄面板有专用画法（资料库：网格设置下仍是列表）
			draw = p.SidePanel
		}
		// N69：整页网页不套滚动，Grow(1) 才撑得开。先判断再建：ui.Scroll(c) 一调用就挂到父节点上，建了再换会多一个空滚动框（#639 审查）
		var box ui.Element
		if p.FullHeight != nil && p.FullHeight(a.ui.panelRoute) {
			box = ui.Column(c)
		} else {
			box = ui.Scroll(c)
		}
		box.Grow(1).Padding(kit.S4, kit.S5).Gap(kit.S4).Children(func() { draw(c, a, a.ui.panelRoute) })
		if p.ActionBar != nil { // 钉在面板底部
			ui.Column(c).Shrink(0).Padding(kit.S3, kit.S5).BorderColor(kit.Line).BorderWidth(kit.Hair, 0, 0, 0).Children(func() {
				p.ActionBar(c, a, a.ui.panelRoute)
			})
		}
	})
}

// panelLiveStrip：面板只有一个位置，开了资料库 / 编成方案等别的页时，正在跑的任务还钉在面板顶上（点它回到这局）。
// 11-25 Windows 实测：切到别的页就看不到任务还在不在跑、什么时候结束。
func (a *App) panelLiveStrip(c *ui.Context) {
	if a.live == "" || a.ui.panelPlugin == "cockpit" {
		return
	}
	ui.Column(c).Shrink(0).Padding(kit.S3, kit.S4, kit.S3, kit.S4).BorderColor(kit.Line).BorderWidth(0, 0, kit.Hair, 0).Children(func() {
		if _, v := a.reg.CardView("run-pinned"); v != nil {
			v(c, a, plugin.Card{"type": "run-pinned", "jobId": a.live})
			return
		}
		v := a.Job(a.live)
		title := a.live
		if v.Job != nil && v.Job.Summary != "" {
			title = v.Job.Summary
		}
		if kit.RowButton(c, "panel-live-"+a.live, title, false).Padding(kit.S3, kit.S3).Radius(kit.R16-2).Background(kit.CardBg).Border(kit.Hair, kit.LineStr).Children(func() {
			ui.Box(c).Size(7, 7).Radius(4).Background(kit.Brand)
			ui.Text(c, title).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink).MaxLines(1).Ellipsis("…")
			ui.Spacer(c)
			ui.Text(c, labels.State(v.DisplayState())).FontSize(kit.FNote).TextColor(kit.Ink3)
		}).Clicked() {
			a.OpenPanel("cockpit", "job:"+a.live)
		}
	})
}
