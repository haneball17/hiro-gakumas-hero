package kit

import (
	"fmt"

	"github.com/egoist/mygo/ui"
)

// 空状态、出错、加载中、折叠这几种件（11-30 界面美化第 2 步；各页的改前 critique：空和错分不开、
// 错误只给原文没有下一步、点了没反应看不出在加载、一页摊开太多选项）。

// Act 是一个能点的下一步。
type Act struct {
	Label string
	Do    func()
}

// acts 画一排下一步：primary 为真时第一个是主按钮，其余描边按钮。
func acts(c *ui.Context, key string, xs []Act, primary bool) {
	if len(xs) == 0 {
		return
	}
	ui.Row(c).Gap(S3).Wrap().Children(func() {
		for i, x := range xs {
			var b ui.Element
			if i == 0 && primary {
				b = Primary(c, x.Label)
			} else {
				b = Secondary(c, x.Label)
			}
			if b.Key(fmt.Sprintf("%s-act-%d", key, i)).Clicked() && x.Do != nil {
				x.Do()
			}
		}
	})
}

// EmptyState 是「这里还没有东西」：标题说是什么空了，reason 说为什么空，下面给能补上的下一步（第一个是主按钮）。
// 列表 / 页面没有数据时用它，不要只写一行灰字。
func EmptyState(c *ui.Context, key, title, reason string, next ...Act) {
	ui.Column(c).Key(key).Gap(S3).Padding(S6).Radius(R12).Background(CardBg).Border(Hair, Line).AlignItems(ui.Start).Children(func() {
		ui.Text(c, title).FontSize(FHead).FontWeight(650).TextColor(Ink) // 标题 17 / 说明 13：差 ≥ 1.25 倍（scale.go，#264 CodeRabbit）
		if reason != "" {
			ui.Text(c, reason).FontSize(FSmall).TextColor(Ink2).Wrap()
		}
		acts(c, key, next, true)
	})
}

// 提示块的种类。
const (
	CalloutInfo = "info" // 中性说明（浅底）
	CalloutWarn = "warn" // 要注意的事（风险提示、待确认）
	CalloutBad  = "bad"  // 出错
	CalloutGood = "good" // 做完了
)

// Callout 是一块提示：标题 + 原因 + 下一步。出错时写原因和能点的下一步（重试、去设置），不要只放程序原话。
// 第一个下一步是主按钮的条件是 primary（一屏只一个橙色主按钮：页面上已有主按钮时给 false）。
func Callout(c *ui.Context, key, kind, title, body string, primary bool, next ...Act) {
	bg, line, ic, icc := calloutStyle(kind)
	ui.Row(c).Key(key).Gap(S4).AlignItems(ui.Start).Padding(S4, S5).Radius(R12).Background(bg).Border(Hair, line).Children(func() {
		ui.Icon(c, ic).FontSize(IconM).TextColor(icc).Shrink(0).Margin(S0, 0, 0, 0)
		ui.Column(c).Gap(S2).Grow(1).Shrink(1).Children(func() {
			if title != "" {
				ui.Text(c, title).FontSize(FLead).FontWeight(650).TextColor(Ink).Wrap() // 标题 15 / 正文 12：差 1.25 倍（scale.go，#264 CodeRabbit）；提示块常在卡里，标题不比卡标题大
			}
			if body != "" {
				ui.Text(c, body).FontSize(FNote).TextColor(Ink).Wrap().Selectable() // 出错原因要能选中复制（#266 审查）
			}
			acts(c, key, next, primary)
		})
	})
}

// calloutStyle 是各种提示块的底色、描边、图标和图标色。信息（含不认识的 kind）不用叹号，叹号留给注意 / 出错。
func calloutStyle(kind string) (bg, line ui.Color, ic *ui.SVG, icc ui.Color) {
	switch kind {
	case CalloutWarn:
		return WarnT, LineStr, IcAlert, WarnInk
	case CalloutBad:
		return BadT, BadLine, IcAlert, BadInk
	case CalloutGood:
		return GoodT, Line, IcCheck, GoodInk
	}
	return Surface2, Line, IcSparkles, Ink2
}

// Loading 是「正在读…」：转圈 + 一句在做什么。点了以后要等的地方都放它，别让界面看起来没反应。
// 系统开了「减少动态效果」时画静止的图标（ui.Spinner 自己不读这个设置，#264 审查）。
func Loading(c *ui.Context, text string) ui.Element {
	return ui.Row(c).Gap(S3).AlignItems(ui.Center).Padding(S3, 0).Children(func() {
		if c.Preferences().ReduceMotion {
			ui.Icon(c, IcRefresh).FontSize(IconM).TextColor(Ink2)
		} else {
			ui.Spinner(c).Size(IconM, IconM)
		}
		ui.Text(c, text).FontSize(FSmall).TextColor(Ink2)
	})
}

// Disclosure 是折叠的一组设置：收起时标题后面写当前摘要（「考试出牌 · 全部搜索」），点开才摊开选项。
// 一页选项太多时把不常改的收进来。自己画（不用 ui.Collapsible）：展开不做动画，里面的按钮点了立刻生效；摘要太长省略。
func Disclosure(c *ui.Context, key, title, summary string, open *bool, body func()) ui.Element {
	label := title
	if !*open && summary != "" {
		label += " · " + summary
	}
	return ui.Column(c).Key(key).Gap(S2).Children(func() {
		b := RowButton(c, key+"-head", label, false).Padding(S2, S1)
		if b.Children(func() {
			ic := IcChevronRight
			if *open {
				ic = IcChevronDown
			}
			ui.Icon(c, ic).FontSize(IconS).TextColor(Ink2).Shrink(0)
			ui.Text(c, label).FontSize(FSmall).FontWeight(600).TextColor(Ink).MaxLines(2).Ellipsis("…").Shrink(1)
		}).Clicked() {
			*open = !*open
		}
		if *open {
			ui.Column(c).Padding(0, 0, 0, S5).Children(body)
		}
	})
}
