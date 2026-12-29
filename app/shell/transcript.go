package shell

import (
	"errors"
	"fmt"
	"sort"
	"strings"

	"github.com/egoist/mygo/ui"
	"github.com/egoist/mygo/ui/markdown"

	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/labels"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

func (a *App) transcript(c *ui.Context) {
	var msgs []*Message
	if a.cur != nil {
		msgs = a.cur.Messages
	}
	n := len(msgs)
	a.ui.list.Key = func(i int) any {
		if i < len(msgs) {
			return msgs[i].ID
		}
		return "busy"
	}
	a.ui.list.FollowEnd = true
	rows := n
	if a.busy {
		rows++
	}
	ui.List(c, &a.ui.list, rows, func(i int) {
		if i < n {
			a.message(c, msgs[i])
			return
		}
		a.thinking(c)
	}).Grow(1).Padding(kit.S6, a.chatPad()).Gap(kit.S4).Children(func() {
		if rows == 0 {
			ui.Column(c).Margin(ui.Auto).Gap(kit.S3).AlignItems(ui.Center).Children(func() {
				ui.Text(c, "需要处理哪项任务？").FontSize(kit.FHead).FontWeight(600).TextColor(kit.Ink)
				ui.Text(c, "输入指令（如「用月村手毬打一把初」），或键入 / 调用命令。").FontSize(kit.FSmall).TextColor(kit.Ink3)
			})
		}
	})
}

func (a *App) chatPad() float32 {
	if a.ui.panelOpen {
		return 24
	}
	return 40
}

func (a *App) thinking(c *ui.Context) {
	ui.Column(c).Gap(kit.S2).Children(func() {
		for _, l := range a.tools {
			toolLine(c, l)
		}
		ui.Text(c, "思考中…").FontSize(kit.FSmall).TextColor(kit.Ink3)
	})
}

func toolLine(c *ui.Context, line string) {
	ui.Row(c).AlignItems(ui.Center).Gap(kit.S2).Children(func() {
		ui.Icon(c, kit.IcCheck).FontSize(kit.IconS).TextColor(kit.Ink3)
		name, rest, _ := strings.Cut(line, " · ")
		ui.Text(c, labels.Tool(name)).FontSize(kit.FNote).TextColor(kit.Ink3)
		if rest != "" {
			ui.Text(c, rest).FontSize(kit.FNote).TextColor(kit.Ink3).MaxLines(1).Ellipsis("…")
		}
	})
}

func (a *App) message(c *ui.Context, m *Message) {
	if m.Role == "user" {
		ui.Row(c).Children(func() {
			ui.Spacer(c)
			ui.Text(c, m.Text).Selectable().FontSize(kit.FBody).TextColor(kit.Ink).Padding(kit.S3, kit.S4).Radius(kit.R16 - 2).Background(kit.BrandT).MaxWidth(520).Wrap()
		})
		return
	}
	ui.Column(c).Gap(kit.S3).MaxWidth(760).Children(func() {
		for _, l := range m.Tools {
			toolLine(c, l)
		}
		if strings.TrimSpace(m.Text) != "" {
			markdown.View(c, m.Text, &a.ui.md).FontSize(kit.FBody).TextColor(kit.Ink)
		}
		for i, card := range m.Cards {
			ui.Column(c).Key(fmt.Sprintf("%s-card-%d", m.ID, i)).Children(func() { a.card(c, m, card) })
		}
	})
}

func (a *App) card(c *ui.Context, m *Message, card plugin.Card) {
	typ, _ := card["type"].(string)
	switch typ {
	case "confirm":
		if a.waiting(card) {
			a.confirmCard(c, m, card)
		} else {
			a.confirmLine(c, card)
		}
		return
	case "error":
		a.errorCard(c, m, card)
		return
	case "retry":
		a.retryCard(c, m, card)
		return
	case "next":
		a.nextCard(c, m, card)
		return
	}
	if _, v := a.reg.CardView(typ); v != nil {
		before := card["status"]
		v(c, a, card)
		if card["status"] != before { // 插件卡自己改了状态（问卡点了「取消」等）：存盘，重开程序后不再是待选择（N278 review #3）
			a.save(a.threadOf(m))
		}
		return
	}
	genericCard(c, card)
}

// confirmLine 是对话里确认卡留下的一行：等确认时指向下面的确认卡，之后写结果。
func (a *App) confirmLine(c *ui.Context, card plugin.Card) {
	status, _ := card["status"].(string)
	if status == "waiting" {
		status = "expired" // 不在等了还是 waiting，就是过期了
	}
	p, _ := card["pending"].(map[string]any)
	summary, _ := p["summary"].(string)
	text, col := "", kit.Ink3
	switch status {
	case "confirmed":
		text = "已确认开始：" + summary
		if n := len(batchOf(card)); n > 1 {
			text = fmt.Sprintf("已确认执行：%s 等 %d 项", summary, n)
		}
		if lv, _ := card["auto"].(string); lv != "" {
			text = "已自动开始：" + summary + "（" + PermName[lv] + "）"
			if n := len(batchOf(card)); n > 1 {
				text = fmt.Sprintf("已自动执行：%s 等 %d 项（%s）", summary, n, PermName[lv])
			}
		}
	case "cancelled":
		text = "已取消：" + summary
	case "expired":
		text = "确认已过期：" + summary
	case "failed":
		msg, _ := card["message"].(string)
		text, col = "启动失败："+summary+"（"+msg+"）", kit.Bad
	default:
		text = summary
	}
	ui.Row(c).AlignItems(ui.Center).Gap(kit.S2).Children(func() {
		ui.Icon(c, kit.IcShield).FontSize(kit.IconS).TextColor(kit.InkOf(col))
		ui.Text(c, text).FontSize(kit.FNote).TextColor(kit.InkOf(col)).Wrap()
	})
}

// retryCard 是任务出错后的「再试一次」：按原参数重新发起（照样走权限档 / 确认卡）；点过一次就变成一行字。
// nextCard 是任务做完后的「下一步」按钮：点了把 say 当作玩家说的话发给对话助手（N36，写完编成接着开局）。
func (a *App) nextCard(c *ui.Context, m *Message, card plugin.Card) {
	label, _ := card["label"].(string)
	say, _ := card["say"].(string)
	if used, _ := card["used"].(bool); used || say == "" {
		ui.Text(c, "已发送："+say).FontSize(kit.FNote).TextColor(kit.Ink3)
		return
	}
	if kit.Secondary(c, label).Key("next-"+m.ID).Label(label).Disabled(a.busy).Clicked() && !a.busy {
		card["used"] = true
		a.Send(say)
	}
}

func (a *App) retryCard(c *ui.Context, m *Message, card plugin.Card) {
	summary, _ := card["summary"].(string)
	var args []string
	switch x := card["args"].(type) {
	case []string:
		args = x
	case []any: // 存盘读回来是 []any
		for _, v := range x {
			if s, ok := v.(string); ok {
				args = append(args, s)
			}
		}
	}
	if used, _ := card["used"].(bool); used || len(args) == 0 {
		ui.Text(c, "已重试："+summary).FontSize(kit.FNote).TextColor(kit.Ink3)
		return
	}
	busy, _ := card["sending"].(bool)
	if kit.Secondary(c, "重试").Key("retry-"+m.ID).Label("重试").Disabled(busy).Clicked() && !busy {
		card["sending"] = true
		// #108 review：发起成功了才算用掉；没发起成（CLI 报错）就留着这个按钮，玩家还能再点
		a.runArgs("重试「"+summary+"」", args, func(ok bool) {
			delete(card, "sending")
			if ok {
				card["used"] = true
			}
		})
	}
}

// errorCardFor 把对话助手出的错变成错误卡（G1 §8 错误文案）：UserError 带白话原因、提示和按钮；
// 别的错误照原话显示，给「再试一次」。retry_text 是出错的那句话，「再试一次」把它再发一遍。
func errorCardFor(err error, text string) plugin.Card {
	e := map[string]any{"code": "agent", "message": err.Error()}
	actions := []string{plugin.ActionRetry}
	var ue *plugin.UserError
	if errors.As(err, &ue) {
		e["message"] = ue.Message
		if ue.Hint != "" {
			e["hint"] = ue.Hint
		}
		actions = ue.Actions
	}
	return plugin.Card{"type": "error", "error": e, "actions": actions, "retry_text": text}
}

// cardStrings 读卡里的字符串列表（内存里是 []string，存盘读回来是 []any）。
func cardStrings(v any) []string {
	switch x := v.(type) {
	case []string:
		return x
	case []any:
		var out []string
		for _, s := range x {
			if s, ok := s.(string); ok {
				out = append(out, s)
			}
		}
		return out
	}
	return nil
}

func (a *App) errorCard(c *ui.Context, m *Message, card plugin.Card) {
	e, _ := card["error"].(map[string]any)
	msg, _ := e["message"].(string)
	hint, _ := e["hint"].(string)
	actions := cardStrings(card["actions"])
	text, _ := card["retry_text"].(string)
	used, _ := card["used"].(bool)
	ui.Row(c).Gap(kit.S3).Padding(kit.S3, kit.S4).Radius(kit.R12).Background(kit.BadT).MaxWidth(560).Children(func() {
		ui.Icon(c, kit.IcAlert).FontSize(kit.IconM).TextColor(kit.BadInk)
		ui.Column(c).Gap(kit.S2).Shrink(1).Children(func() {
			ui.Text(c, msg).FontSize(kit.FSmall).TextColor(kit.Ink).Wrap().Selectable()
			if hint != "" {
				ui.Text(c, hint).FontSize(kit.FNote).TextColor(kit.Ink2).Wrap()
			}
			if len(actions) == 0 {
				return
			}
			ui.Row(c).Gap(kit.S3).Children(func() {
				for _, act := range actions {
					switch act {
					case plugin.ActionSettings:
						if kit.Secondary(c, "去设置").Key("err-settings-" + m.ID).Label("去设置").Clicked() {
							a.OpenPanel("settings", "model")
						}
					case plugin.ActionRetry:
						if text == "" {
							continue
						}
						if used {
							ui.Text(c, "已重新发送").FontSize(kit.FNote).TextColor(kit.Ink3)
							continue
						}
						if kit.Secondary(c, "重试").Key("err-retry-"+m.ID).Label("重试").Disabled(a.busy).Clicked() && !a.busy {
							card["used"] = true
							a.Send(text)
						}
					}
				}
			})
		})
	})
}

// genericCard 是没人认领的卡：键值列出来。
func genericCard(c *ui.Context, card plugin.Card) {
	keys := make([]string, 0, len(card))
	for k := range card {
		if k != "type" {
			keys = append(keys, k)
		}
	}
	sort.Strings(keys)
	kit.Card(c).MaxWidth(560).Children(func() {
		for _, k := range keys {
			kit.KV(c, k, fmt.Sprint(card[k]))
		}
	})
}
