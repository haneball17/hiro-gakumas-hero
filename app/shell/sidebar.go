package shell

import (
	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

func (a *App) sidebar(c *ui.Context) {
	ui.Column(c).Width(SidebarWidth).Shrink(0).FillHeight().Background(kit.Side).BorderColor(kit.Line).BorderWidth(0, kit.Hair, 0, 0).Padding(kit.S4, kit.S4).Gap(kit.S0).Children(func() {
		ui.Row(c).AlignItems(ui.Center).Gap(kit.S3).Padding(kit.S1, kit.S2, kit.S4, kit.S2).Children(func() {
			kit.Logo(c, 24)
			ui.Text(c, "初星助手").FontSize(kit.FBody).FontWeight(650).TextColor(kit.Ink)
		})
		a.backToPages(c)
		if kit.RowButton(c, "new-thread", "新对话", false).Padding(kit.S3, kit.S3).Radius(10).Background(kit.CardBg).Border(kit.Hair, kit.Line).TextColor(kit.Ink).Children(func() {
			ui.Icon(c, kit.IcPlus).FontSize(kit.IconM).TextColor(kit.Ink2)
			ui.Text(c, "新对话").FontSize(kit.FSmall).SingleLine()
			ui.Spacer(c)
			ui.Text(c, "⌘N").FontSize(kit.FTag).TextColor(kit.Ink3)
		}).Clicked() {
			a.NewThread()
		}
		sideHead(c, "对话")
		ui.Scroll(c).Grow(1).Shrink(1).Gap(kit.S0).Children(func() {
			for _, t := range a.threads {
				if len(t.Messages) == 0 && t != a.cur {
					continue
				}
				a.threadItem(c, t)
			}
		})
		ui.Column(c).Shrink(0).Gap(kit.S0).Children(func() {
			sideHead(c, "插件")
			for _, p := range a.reg.All() {
				for _, n := range p.Navs() {
					a.navItem(c, p, n)
				}
			}
		})
		ui.Column(c).Shrink(0).Gap(kit.S2).Padding(kit.S3, kit.S3, kit.S0, kit.S3).BorderColor(kit.Line).BorderWidth(kit.Hair, 0, 0, 0).Children(func() {
			for _, p := range a.reg.All() {
				if p.Footer != nil {
					p.Footer(c, a)
				}
			}
		})
	})
}

func sideHead(c *ui.Context, label string) {
	ui.Text(c, label).FontSize(kit.FTag).FontWeight(550).TextColor(kit.Ink3).Padding(kit.S4, kit.S3, kit.S1, kit.S3)
}

func (a *App) threadItem(c *ui.Context, t *Thread) {
	on := t == a.cur
	fg := kit.Ink2
	if on {
		fg = kit.Ink
	}
	b := kit.RowButton(c, "thread-"+t.ID, t.Title, on).Children(func() {
		ui.Text(c, t.Title).FontSize(kit.FSmall).TextColor(kit.InkOf(fg)).MaxLines(1).Ellipsis("…")
		ui.Spacer(c)
	})
	if b.Clicked() {
		a.Select(t.ID)
	}
}

func (a *App) navItem(c *ui.Context, p *plugin.Plugin, n plugin.NavItem) {
	on := a.ui.panelOpen && a.ui.panelPlugin == p.ID && a.ui.panelRoute == n.Route
	b := kit.RowButton(c, "nav-"+p.ID+"-"+n.Route, n.Label, on).TextColor(kit.Ink2).Children(func() {
		if n.Icon != nil {
			ui.Icon(c, n.Icon).FontSize(kit.IconM)
		}
		ui.Text(c, n.Label).FontSize(kit.FSmall).SingleLine()
		ui.Spacer(c)
		if p.ID == "cockpit" && a.jobLive() {
			ui.Box(c).Size(6, 6).Radius(3).Background(kit.Brand)
			ui.Text(c, "运行中").FontSize(kit.FTag).TextColor(kit.BrandInk)
		}
	})
	if b.Clicked() {
		if on {
			a.ClosePanel()
		} else {
			a.OpenPanel(p.ID, n.Route)
		}
	}
}
