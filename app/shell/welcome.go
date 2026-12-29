package shell

import (
	"fmt"
	"strings"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/labels"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

// 新对话页：问候、偶像卡面、Vo / Da / Vi 点缀、居中的输入框和几张引导卡。发出第一句后变回普通对话。

func (a *App) welcomeMode() bool {
	return !a.busy && (a.cur == nil || len(a.cur.Messages) == 0)
}

// WelcomeTitle 是新对话页的问候语（制作人口吻）。
const WelcomeTitle = "制作人，今天也来培育吧"

func (a *App) welcome(c *ui.Context) {
	starters := a.reg.Starters(a)
	greet := a.reg.Greeting(a)
	lead := 0 // 「开始培育」那张整行宽、当主操作（按名字认，不靠顺序）
	for i, s := range starters {
		if s.Label == "开始培育" {
			lead = i
		}
	}
	ui.Scroll(c).Grow(1).Children(func() {
		ui.Column(c).Fill().MinHeight(560).Justify(ui.Center).AlignItems(ui.Center).Padding(kit.S8, a.chatPad()).Gap(kit.S5).Children(func() {
			hero(c) // 卡面只在「开始培育」那张卡上出现一次（11-30 critique P1-2：原来 hero 和卡上各一张）
			ui.Column(c).Gap(kit.S2).AlignItems(ui.Center).Children(func() {
				ui.Text(c, WelcomeTitle).FontSize(kit.FTitle).FontWeight(700).TextColor(kit.Ink)
				sub := "点下面的卡开始，或者在输入框里说要做什么（/ 调用命令）"
				if greet != "" {
					sub = greet
				}
				ui.Text(c, sub).FontSize(kit.FSmall).TextColor(kit.Ink2)
			})
			// 新手不用打字也能用（PRODUCT.md 原则 4）：引导卡在输入框上面；第一张（开始培育）整行宽、带「开始」，另两张并排（1 + 2）
			// 宽度跟着对话栏走、最多 welcomeWidth：右边面板开着时对话栏只剩约 400 宽，固定 680 会两边溢出被裁、输入框被面板挡住（N340）
			if len(starters) > 0 {
				rest := make([]int, 0, len(starters))
				for i := range starters {
					if i != lead {
						rest = append(rest, i)
					}
				}
				ui.Column(c).FillWidth().MaxWidth(welcomeWidth).Gap(kit.S3).Children(func() {
					a.starterCard(c, lead, starters[lead], true)
					for k := 0; k < len(rest); k += 2 {
						pair := rest[k:min(k+2, len(rest))]
						// 每行两个一样的等宽格子，卡片在格子里撑满；落单时第二格留空，只占半行、和成对时一样宽。
						// 不能让卡片自己 Grow 平分：卡片的基础宽度会先抬到内边距 + 边框，和空占位分不均（#600 审，CodeRabbit）
						ui.Row(c).FillWidth().Gap(kit.S3).Children(func() {
							for k := range 2 {
								ui.Column(c).Width(0).Grow(1).Shrink(1).Children(func() {
									if k < len(pair) {
										a.starterCard(c, pair[k], starters[pair[k]], false)
									}
								})
							}
						})
					}
				})
			}
			ui.Column(c).FillWidth().MaxWidth(welcomeWidth).Gap(kit.S3).Children(func() {
				if !a.hasModel() { // 没配模型：说清楚能做什么、怎么配（改后 critique P1：原来只有一句灰色占位符）
					kit.Callout(c, "welcome-no-model", kit.CalloutInfo, "还没配 AI 模型",
						"上面的卡和 / 命令照样能用；想直接跟助手说话，先在设置里配一个模型（DeepSeek 等，或用本机的 Codex / Claude）。", false,
						kit.Act{Label: "去配模型", Do: func() { a.OpenPanel("settings", "model") }})
				}
				if strings.HasPrefix(a.input, "/") {
					a.palette(c)
				}
				a.inputBox(c)
			})
			ui.Text(c, "/ 命令列表 · ⌘N 新对话").FontSize(kit.FNote).TextColor(kit.Ink3)
		})
	})
}

// welcomeWidth 是新对话页内容最宽多宽（引导卡一行、输入框）；对话栏窄时跟着缩（N340）。
const welcomeWidth = 680

// hero 是标题上方那块：初星助手的标志（探头的广），下面一条 Vo / Da / Vi 三色。
func hero(c *ui.Context) {
	ui.Column(c).Gap(kit.S3).AlignItems(ui.Center).Children(func() {
		ui.Box(c).Padding(kit.S0).Radius(26).Background(kit.CardBg).Border(1.5, kit.Brand).Shadow(0, 8, 24, 0, kit.ShadowWarm).Children(func() {
			kit.Logo(c, 84)
		})
		ui.Row(c).Gap(kit.S1).Children(func() {
			for _, col := range []ui.Color{kit.Vo, kit.Da, kit.Vi} {
				ui.Box(c).Size(22, 4).Radius(2).Background(col)
			}
		})
	})
}

// starterCard 是一张引导卡；top 是「开始培育」那张（整行宽；任务没在跑时橙描边、右边「开始」：这一屏唯一的主操作）。
func (a *App) starterCard(c *ui.Context, i int, s plugin.Starter, top bool) {
	lead := top && a.live == "" // 任务在跑时开始不了：不给「开始」、不亮橙边
	if top && a.live != "" {
		s.Sub = "任务进行中，跑完再开始" // 灰掉的卡写原因（#276 审查）
	}
	b := ui.ButtonBase(c).Key(fmt.Sprintf("starter-%d", i)).Label(s.Label).Justify(ui.Start).AlignItems(ui.Center).Gap(kit.S3).
		Padding(kit.S3, kit.S4).Radius(kit.R16).Background(kit.CardBg).Border(kit.Hair, kit.LineStr)
	b = b.FillWidth() // 「开始培育」撑满整行；其余的撑满自己那一格（格子在 welcome 里平分一行）
	switch {
	case lead:
		b = b.Border(1, kit.Brand)
	case b.Hovered():
		b = b.Border(1, kit.Brand).Background(kit.Surface2)
	}
	size := float32(40)
	if top {
		size = 56
	}
	if b.Children(func() {
		switch {
		case s.Art != "":
			kit.Thumb(c, s.Art, size, size, kit.R12)
		case s.Icon != nil:
			ui.Column(c).Size(size, size).Radius(kit.R12).Background(kit.BrandT).Center().Shrink(0).Children(func() {
				ui.Icon(c, s.Icon).FontSize(kit.IconL).TextColor(kit.BrandInk)
			})
		default:
			ui.Column(c).Size(size, size).Radius(kit.R12).Background(kit.BrandT).Shrink(0)
		}
		ui.Column(c).Gap(kit.S1).Grow(1).Shrink(1).Children(func() {
			ui.Row(c).Gap(kit.S2).AlignItems(ui.Center).Children(func() {
				ui.Text(c, s.Label).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink).MaxLines(1).Ellipsis("…").Shrink(1)
				if s.Attr != "" { // 属性写字（「舞蹈」），不只靠颜色（11-30 critique P1-2）
					ui.Row(c).Gap(kit.S1).AlignItems(ui.Center).Shrink(0).Children(func() {
						ui.Box(c).Size(7, 7).Radius(4).Background(kit.AttrColor(s.Attr))
						ui.Text(c, labels.Attr(s.Attr)).FontSize(kit.FNote).TextColor(kit.Ink2)
					})
				}
			})
			if s.Sub != "" {
				ui.Text(c, s.Sub).FontSize(kit.FNote).TextColor(kit.Ink2).MaxLines(1).Ellipsis("…")
			}
		})
		if lead {
			kit.PrimaryLook(c, "开始")
		}
	}).Clicked() {
		switch {
		case s.Run != nil:
			s.Run(a)
		case strings.HasPrefix(s.Say, "/"):
			a.submit(s.Say)
		default:
			a.Send(s.Say)
		}
	}
}
